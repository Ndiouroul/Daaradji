"""Paiements, commissions, remboursements, portefeuille et retraits (README §7, règles 9 et 10).

Fournisseurs (abstraction ``PROVIDERS``) :
- ``wave``    : Wave Checkout — session de paiement, redirection vers Wave, webhook signé
                (en-tête ``Wave-Signature: t=<horodatage>,v1=<HMAC-SHA256(secret, t + corps)>``) ;
- ``paytech`` : Orange Money, Free Money, carte bancaire — demande de paiement, IPN contrôlée (empreintes
                SHA-256 des clés, ou HMAC ``hmac_compute``) ;
- ``transfer``: virement bancaire — la famille déclare sa référence, la finance confirme (jamais le payeur) ;
- ``sandbox`` : opérateur simulé (développement, démonstration) — signé et traité EXACTEMENT comme un webhook
                réel ; refusé en production (config.check_production).

Garanties :
- le montant est toujours recalculé côté serveur (séances × prix figé) ; le navigateur ne confirme jamais ;
- un webhook n'est traité qu'une fois (WebhookEvent unique) et seulement si signature, horodatage, référence et
  montant concordent ;
- chaque paiement distingue montant payé, commission, part de l'enseignant, frais de l'opérateur et montant
  remboursé ; chaque mouvement produit un événement comptable (comptabilité indépendante) ;
- un remboursement est approuvé par une autre personne que celle qui l'a demandé.
"""
import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..db import Session, lock_row
from ..models import (EarningEntry, Enrollment, Lesson, LessonParticipant, Payment, Payout, Plan, ProSubscription,
                      Refund, User, WebhookEvent)
from ..utils import Conflict, DomainError, Forbidden, NotFound, fmt_phone, money, sn_phone, utcnow
from . import access, settings as app_settings
from .common import audit, emit, next_number, notify, notify_many

METHODS = {"wave": "Wave", "om": "Orange Money", "free": "Free Money", "card": "Carte bancaire",
           "transfer": "Virement bancaire", "sandbox": "Paiement de démonstration"}
PROVIDER_OF = {"wave": "wave", "om": "paytech", "free": "paytech", "card": "paytech", "transfer": "transfer",
               "sandbox": "sandbox"}
MOBILE = ("wave", "om", "free")
PAYTECH_TARGET = {"om": "Orange Money", "free": "Free Money", "card": "Carte Bancaire"}
STATUS = {"pending": ("En attente", "warning"), "succeeded": ("Payé", "success"), "failed": ("Échoué", "danger"),
          "expired": ("Expiré", "muted"), "cancelled": ("Annulé", "muted"), "refunded": ("Remboursé", "info"),
          "partially_refunded": ("Remboursé en partie", "info")}
PAYOUT_STATUS = {"requested": ("Demandé", "warning"), "approved": ("Approuvé", "info"), "sent": ("Versé", "success"),
                 "failed": ("Échoué", "danger"), "rejected": ("Refusé", "danger")}


class ProviderError(DomainError):
    pass


def _cfg():
    return app_settings.current()["payments"]


def _xof(x):
    return Decimal(x).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def available_methods():
    c = current_app.config
    out = []
    if c.get("WAVE_API_KEY"):
        out.append("wave")
    if c.get("PAYTECH_API_KEY") and c.get("PAYTECH_API_SECRET"):
        out += ["om", "free", "card"]
    out.append("transfer")
    if c.get("PAYMENTS_SANDBOX") and c.get("ENV") != "production":
        out = ["sandbox"] + out
    return out


def _base_url():
    return current_app.config.get("PUBLIC_BASE_URL") or ""


# ------------------------------------------------------------------ fournisseurs
def _http_post(url, headers, payload, form=False):
    import requests
    try:
        r = requests.post(url, headers=headers, timeout=20, **({"data": payload} if form else {"json": payload}))
    except requests.RequestException as exc:
        raise ProviderError(f"Opérateur injoignable : {exc.__class__.__name__}.")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400:
        raise ProviderError(f"Paiement refusé par l'opérateur (HTTP {r.status_code}).")
    return data


def _wave_create(pay):
    c = current_app.config
    payload = {"amount": str(int(pay.amount)), "currency": "XOF", "client_reference": pay.reference,
               "success_url": f"{_base_url()}/paiement/{pay.reference}/retour",
               "error_url": f"{_base_url()}/paiement/{pay.reference}/retour"}
    if pay.payer_phone:
        payload["restrict_payer_mobile"] = "+221" + pay.payer_phone
    data = _http_post(f"{c['WAVE_API_URL']}/v1/checkout/sessions",
                      {"Authorization": f"Bearer {c['WAVE_API_KEY']}", "Idempotency-Key": pay.reference}, payload)
    url = data.get("wave_launch_url") or ""
    if not data.get("id") or not url.startswith("https://"):
        raise ProviderError("Réponse inattendue de Wave.")
    pay.provider_session_id, pay.redirect_url = str(data["id"])[:120], url[:500]


def _paytech_create(pay, label):
    c = current_app.config
    payload = {"item_name": label[:100], "item_price": str(int(pay.amount)), "currency": "XOF",
               "ref_command": pay.reference, "command_name": label[:150],
               "env": "prod" if c.get("PAYTECH_ENV") == "prod" else "test",
               "ipn_url": f"{_base_url()}/api/v1/payments/webhooks/paytech",
               "success_url": f"{_base_url()}/paiement/{pay.reference}/retour",
               "cancel_url": f"{_base_url()}/paiement/{pay.reference}/retour",
               "target_payment": PAYTECH_TARGET[pay.method],
               "custom_field": json.dumps({"reference": pay.reference})}
    data = _http_post(f"{c['PAYTECH_API_URL']}/api/payment/request-payment",
                      {"API_KEY": c["PAYTECH_API_KEY"], "API_SECRET": c["PAYTECH_API_SECRET"]}, payload)
    url = data.get("redirect_url") or data.get("redirectUrl") or ""
    if str(data.get("success")) != "1" or not url.startswith("https://"):
        raise ProviderError("Réponse inattendue de PayTech.")
    pay.provider_session_id, pay.redirect_url = str(data.get("token") or "")[:120], url[:500]


def _launch(pay, label):
    if pay.provider == "wave":
        _wave_create(pay)
    elif pay.provider == "paytech":
        _paytech_create(pay, label)
    elif pay.provider == "sandbox":
        pay.redirect_url = f"/paiement/{pay.reference}/demo"
    else:  # virement : instructions affichées, la finance confirme
        pay.redirect_url = f"/paiement/{pay.reference}/virement"


# ------------------------------------------------------------------ création
def _idem_payment(user, key):
    key = (key or "").strip()[:80]
    if not key:
        return None, None
    existing = Session.scalar(select(Payment).where(Payment.idempotency_key == key))
    if existing and existing.payer_id != user.id:
        raise Conflict("Clé d'idempotence déjà utilisée.")
    return key, existing


def _read_method(form):
    method = form.get("method") or ""
    if method not in available_methods():
        raise DomainError("Moyen de paiement indisponible.")
    phone = ""
    if method in MOBILE:
        phone = sn_phone(form.get("phone"), method=method)
    return method, phone


def start_for_enrollment(user, enrollment_id, form):
    """Paiement de tout ou partie (en semaines) d'une inscription. Montant calculé ici uniquement."""
    access.require_perm(user, "lessons.book")
    key, existing = _idem_payment(user, form.get("idempotency_key"))
    if existing:
        return existing
    e = Session.scalar(lock_row(select(Enrollment).where(Enrollment.id == (enrollment_id or ""))))
    from . import courses, learners, profiles
    if not e or not courses.can_view(user, e) or not (e.payer_id == user.id or
                                                       access.manages_learner(user, e.learner)):
        raise NotFound("Inscription introuvable.")
    learners.require_act(user, e.learner)
    if e.status not in ("awaiting_payment", "active"):
        raise Conflict("Cette inscription ne peut pas être payée (" + courses.STATUS[e.status][0].lower() + ").")
    if e.status == "awaiting_payment" and e.hold_until and e.hold_until < utcnow() and e.sessions_paid == 0:
        raise Conflict("Le délai de paiement est dépassé : refaites la réservation.")
    tutor = Session.get(User, e.tutor_id) if e.tutor_id else None
    if tutor and not e.institution_id and not profiles.is_verified(tutor):
        raise Conflict("L'enseignant n'est plus vérifié : le paiement est suspendu.")
    remaining = courses.remaining_due(e)
    if remaining <= 0:
        raise Conflict("Cette inscription est entièrement payée.")
    per_week = len(e.days or []) or 1
    if e.offering_id:
        sessions = remaining
    else:
        try:
            weeks = int(form.get("weeks") or 0)
        except ValueError:
            raise DomainError("Nombre de semaines invalide.")
        weeks = weeks or -(-remaining // per_week)
        sessions = min(remaining, max(1, weeks) * per_week)
    pending = Session.scalar(select(Payment).where(Payment.enrollment_id == e.id, Payment.status == "pending",
                                                   Payment.expires_at > utcnow()))
    if pending:
        if pending.payer_id != user.id:
            raise Conflict("Un paiement est déjà en cours pour cette inscription.")
        return pending
    method, phone = _read_method(form)
    amount = money(e.unit_price * sessions) if not e.offering_id or sessions != e.sessions_total \
        else money(e.total_amount)
    share = money(e.unit_tutor_earn * sessions)
    pay = Payment(reference=next_number("DX"), payer_id=user.id, purpose="enrollment", enrollment_id=e.id,
                  sessions=sessions, amount=amount, method=method, provider=PROVIDER_OF[method], payer_phone=phone,
                  commission=amount - share, tutor_share=share, idempotency_key=key,
                  expires_at=utcnow() + timedelta(minutes=int(_cfg()["pending_ttl_minutes"])))
    if method == "transfer":
        pay.expires_at = utcnow() + timedelta(days=5)
    Session.add(pay)
    Session.flush()
    from . import referentials
    label = f"{referentials.subject_name(e.subject)} — {e.number}"
    _launch(pay, label)
    audit(user, "payment.created", "payment", pay.id, after={"amount": str(amount), "method": method,
                                                             "sessions": sessions})
    emit("payment.initiated", pay.id, reference=pay.reference, amount=amount, method=method)
    return pay


def active_plan(user):
    sub = Session.scalar(select(ProSubscription).where(ProSubscription.user_id == user.id,
                                                       ProSubscription.status == "active",
                                                       ProSubscription.ends_at > utcnow())
                         .order_by(ProSubscription.ends_at.desc()))
    if sub:
        return sub.plan
    return Session.scalar(select(Plan).where(Plan.audience == ("institution" if user.role in (
        "institution", "training_center") else "tutor"), Plan.price_month == 0, Plan.active.is_(True))
        .order_by(Plan.rank))


def start_for_plan(user, plan_code, form):
    access.require_perm(user, "earnings.view")
    plan = Session.scalar(select(Plan).where(Plan.code == (plan_code or ""), Plan.active.is_(True)))
    if not plan or plan.price_month <= 0:
        raise NotFound("Abonnement introuvable.")
    try:
        months = max(1, min(12, int(form.get("months") or 1)))
    except ValueError:
        raise DomainError("Durée invalide.")
    key, existing = _idem_payment(user, form.get("idempotency_key"))
    if existing:
        return existing
    method, phone = _read_method(form)
    amount = money(plan.price_month * months)
    sub = ProSubscription(user_id=user.id, plan_id=plan.id, status="pending", ends_at=None)
    Session.add(sub)
    Session.flush()
    pay = Payment(reference=next_number("DX"), payer_id=user.id, purpose="plan", subscription_id=sub.id,
                  sessions=months, amount=amount, method=method, provider=PROVIDER_OF[method], payer_phone=phone,
                  commission=amount, tutor_share=Decimal(0), idempotency_key=key,
                  expires_at=utcnow() + timedelta(minutes=int(_cfg()["pending_ttl_minutes"])))
    Session.add(pay)
    Session.flush()
    _launch(pay, f"Abonnement {plan.name} ({months} mois)")
    audit(user, "payment.created", "payment", pay.id, after={"amount": str(amount), "plan": plan.code})
    return pay


# ------------------------------------------------------------------ confirmation (serveur uniquement)
def _lock_payment(reference):
    return Session.scalar(lock_row(select(Payment).where(Payment.reference == (reference or ""))))


def _apply_enrollment(pay):
    from . import courses, lessons, learners
    e = Session.scalar(lock_row(select(Enrollment).where(Enrollment.id == pay.enrollment_id)))
    if e.status not in ("awaiting_payment", "active"):
        # Inscription annulée ou expirée entre-temps : l'argent est reçu, il est remboursé intégralement.
        request_refund(None, e, pay.sessions, "Paiement reçu après l'annulation de l'inscription", auto=True,
                       payment=pay)
        return e
    unpaid = [p for p in courses.participants_of(e) if not p.paid]
    for part in unpaid[:pay.sessions]:
        part.paid = True
        lessons.refresh_status(Session.get(Lesson, part.lesson_id), None, f"Paiement {pay.reference}")
    e.sessions_paid = min(e.sessions_total, e.sessions_paid + pay.sessions)
    e.status, e.hold_until = "active", None
    notify(e.tutor_id, "payment", f"Paiement reçu pour {e.learner.public_name} ({pay.sessions} séances)",
           link=f"/espace/cours/{e.id}")
    notify_many(learners.contacts_for(e.learner), "payment", f"Séances confirmées ({e.number})",
                link=f"/espace/cours/{e.id}")
    return e


def _apply_plan(pay):
    sub = Session.get(ProSubscription, pay.subscription_id)
    current_sub = Session.scalar(select(ProSubscription).where(
        ProSubscription.user_id == sub.user_id, ProSubscription.status == "active",
        ProSubscription.plan_id == sub.plan_id, ProSubscription.ends_at > utcnow()))
    start = current_sub.ends_at if current_sub else utcnow()
    if current_sub:
        current_sub.status = "ended"
    sub.status, sub.starts_at, sub.ends_at = "active", utcnow(), start + timedelta(days=30 * pay.sessions)


def confirm(pay, source, provider_reference=None, actor=None, amount=None):
    """Applique un paiement réussi (verrouillé, idempotent)."""
    if pay.status == "succeeded":
        return pay
    if amount is not None and money(amount) != money(pay.amount):
        pay.failure_reason = f"Montant notifié {amount} ≠ montant attendu {pay.amount}"
        audit(None, "payment.amount_mismatch", "payment", pay.id, reason=pay.failure_reason, actor_type="system")
        emit("payment.anomaly", pay.id, reference=pay.reference, reason=pay.failure_reason)
        raise Conflict("Montant incohérent : paiement mis de côté pour vérification.")
    if provider_reference:
        provider_reference = str(provider_reference)[:80]
        other = Session.scalar(select(Payment.id).where(Payment.provider_reference == provider_reference,
                                                        Payment.id != pay.id))
        if other:
            raise Conflict("Cette référence de transaction est déjà utilisée.")
        pay.provider_reference = provider_reference
    pay.status, pay.confirmation_source, pay.confirmed_at = "succeeded", source, utcnow()
    pay.confirmed_by_id = getattr(actor, "id", None)
    pay.receipt_number = next_number("REC")
    pct = Decimal(str(_cfg()["provider_fee_pct"].get(pay.method, 0)))
    pay.provider_fee = _xof(pay.amount * pct / 100)
    dims = {"scope_id": "platform", "party_id": pay.payer_id, "item_id": pay.id, "category": pay.purpose}
    if pay.purpose == "plan":
        _apply_plan(pay)
        emit("subscription.paid", pay.id, reference=pay.reference, amount=pay.amount, method=pay.method, dims=dims)
    else:
        emit("payment.confirmed", pay.id, reference=pay.reference, amount=pay.amount, method=pay.method,
             commission=pay.commission, tutor_share=pay.tutor_share, dims=dims)
        _apply_enrollment(pay)
    if pay.provider_fee:
        emit("payment.fee", f"fee:{pay.id}", reference=pay.reference, amount=pay.provider_fee, method=pay.method,
             dims={**dims, "category": "payment_fees"})
    notify(pay.payer_id, "payment", f"Paiement confirmé — reçu {pay.receipt_number}",
           f"{int(pay.amount)} FCFA ({METHODS[pay.method]}).", link=f"/paiement/{pay.reference}/recu", email=True)
    audit(actor, "payment.confirmed", "payment", pay.id, after={"source": source, "amount": str(pay.amount)},
          actor_type=None if actor else "system")
    return pay


def fail(pay, reason, status="failed"):
    if pay.status != "pending":
        return pay
    pay.status, pay.failure_reason = status, (reason or "")[:255]
    notify(pay.payer_id, "payment", f"Paiement {STATUS[status][0].lower()} ({pay.reference})", pay.failure_reason,
           link="/espace/paiements")
    emit(f"payment.{status}", pay.id, reference=pay.reference)
    return pay


def _record_webhook(provider, key, reference, outcome):
    """Anti-rejeu : une notification (fournisseur, clé) n'est traitée qu'une fois."""
    try:
        with Session.begin_nested():
            Session.add(WebhookEvent(provider=provider, event_key=key[:128], payment_reference=reference[:24],
                                     outcome=outcome[:20]))
            Session.flush()
        return True
    except IntegrityError:
        return False


def _check_timestamped(secret, header, raw_body):
    """``t=<ts>,v1=<sig>[,v1=<sig>]`` ; signature = HMAC-SHA256(secret, f"{t}{corps}")."""
    parts = [p.strip().split("=", 1) for p in (header or "").split(",") if "=" in p]
    ts = next((v for k, v in parts if k == "t"), "")
    sigs = [v for k, v in parts if k == "v1"]
    try:
        ts_i = int(ts)
    except ValueError:
        return False
    if abs(time.time() - ts_i) > int(_cfg()["webhook_tolerance_seconds"]) or not sigs:
        return False
    expected = hmac.new(secret.encode(), ts.encode() + raw_body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)


def wave_webhook(raw_body, signature_header):
    secret = current_app.config.get("WAVE_WEBHOOK_SECRET") or ""
    if not secret or not _check_timestamped(secret, signature_header, raw_body):
        raise Forbidden("Signature invalide.")
    try:
        event = json.loads(raw_body.decode("utf-8"))
        data = event.get("data") or {}
        etype, ref = str(event.get("type") or ""), str(data.get("client_reference") or "")
        key = str(event.get("id") or f"{data.get('id')}:{etype}")
    except (ValueError, AttributeError):
        raise DomainError("Notification illisible.")
    return _process("wave", key, ref, etype, data)


def _process(provider, key, ref, etype, data):
    pay = _lock_payment(ref)
    if not pay or pay.provider != provider:
        _record_webhook(provider, key, ref, "unknown_payment")
        return "ignored"
    if not _record_webhook(provider, key, ref, etype[:20]):
        return "duplicate"
    succeeded = etype in ("checkout.session.completed", "sale_complete", "sandbox.succeeded") and \
        str(data.get("payment_status") or "succeeded") == "succeeded"
    if succeeded:
        if pay.status in ("pending", "expired", "failed", "cancelled"):
            pay.status = "pending"  # un paiement réellement reçu après expiration reste appliqué
            confirm(pay, "webhook" if provider != "sandbox" else "sandbox",
                    provider_reference=data.get("transaction_id") or data.get("token") or data.get("id"),
                    amount=data.get("amount") if data.get("amount") is not None else data.get("item_price"))
        return "confirmed"
    if etype in ("checkout.session.payment_failed", "sale_canceled", "sandbox.failed", "checkout.session.expired"):
        fail(pay, data.get("last_payment_error", {}).get("message") if isinstance(
            data.get("last_payment_error"), dict) else "Paiement refusé ou annulé chez l'opérateur")
        return "failed"
    return "ignored"


def paytech_ipn(form):
    c = current_app.config
    key, secret = c.get("PAYTECH_API_KEY") or "", c.get("PAYTECH_API_SECRET") or ""
    if not key or not secret:
        raise Forbidden("PayTech non configuré.")
    ref = str(form.get("ref_command") or "")
    ok = False
    if form.get("hmac_compute"):
        msg = f"{form.get('item_price') or form.get('final_item_price') or ''}|{ref}|{key}".encode()
        ok = hmac.compare_digest(hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest(),
                                 str(form.get("hmac_compute")))
    else:
        ok = hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), str(form.get("api_key_sha256") or "")) \
            and hmac.compare_digest(hashlib.sha256(secret.encode()).hexdigest(),
                                    str(form.get("api_secret_sha256") or ""))
    if not ok:
        raise Forbidden("Signature invalide.")
    etype = str(form.get("type_event") or "")
    data = {"token": form.get("token"), "item_price": form.get("item_price") or form.get("final_item_price"),
            "transaction_id": form.get("token")}
    return _process("paytech", f"{form.get('token')}:{etype}", ref, etype, data)


# Bac à sable : la « réponse de l'opérateur » est une notification signée traitée par le même circuit.
def _sandbox_secret():
    return hashlib.sha256(("sandbox-webhook:" + current_app.config["SECRET_KEY"]).encode()).hexdigest()


def sandbox_signature(raw_body, ts=None):
    ts = str(int(ts or time.time()))
    sig = hmac.new(_sandbox_secret().encode(), ts.encode() + raw_body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def sandbox_webhook(raw_body, signature_header):
    if not current_app.config.get("PAYMENTS_SANDBOX") or current_app.config.get("ENV") == "production":
        raise NotFound("Introuvable.")
    if not _check_timestamped(_sandbox_secret(), signature_header, raw_body):
        raise Forbidden("Signature invalide.")
    event = json.loads(raw_body.decode("utf-8"))
    data = event.get("data") or {}
    return _process("sandbox", str(event.get("id")), str(data.get("client_reference") or ""),
                    str(event.get("type")), data)


def sandbox_decide(user, reference, outcome):
    """Écran « opérateur de démonstration » : le payeur choisit d'accepter ou de refuser."""
    pay = Session.scalar(select(Payment).where(Payment.reference == (reference or "")))
    if not pay or pay.payer_id != user.id or pay.provider != "sandbox":
        raise NotFound("Paiement introuvable.")
    if pay.status != "pending":
        return pay.status
    body = json.dumps({"id": f"sbx_{pay.reference}_{outcome}", "type": f"sandbox.{'succeeded' if outcome == 'ok' else 'failed'}",
                       "data": {"client_reference": pay.reference, "amount": str(int(pay.amount)),
                                "transaction_id": f"SBX-{pay.reference}", "payment_status":
                                    "succeeded" if outcome == "ok" else "failed"}}).encode()
    return sandbox_webhook(body, sandbox_signature(body))


# ------------------------------------------------------------------ virement (confirmation humaine)
def declare_transfer(user, reference, bank_reference):
    pay = Session.scalar(select(Payment).where(Payment.reference == (reference or "")))
    if not pay or pay.payer_id != user.id or pay.provider != "transfer" or pay.status != "pending":
        raise NotFound("Paiement introuvable.")
    ref = (bank_reference or "").strip()[:80]
    if len(ref) < 4:
        raise DomainError("Indiquez la référence de votre virement.")
    pay.provider_session_id = ref
    from .profiles import _moderators
    notify_many([u.id for u in _finance_team()] or [u.id for u in _moderators()], "payment",
                f"Virement déclaré : {pay.reference}", link="/admin/finance")
    audit(user, "payment.transfer_declared", "payment", pay.id)
    return pay


def _finance_team():
    from ..models import RoleAssignment
    return Session.scalars(select(User).join(RoleAssignment, RoleAssignment.user_id == User.id).where(
        RoleAssignment.role.in_(("admin", "accountant")), RoleAssignment.active.is_(True))).unique().all()


def confirm_transfer(actor, payment_id, bank_reference, received_amount):
    access.require(access.can_finance(actor), "Réservé à la finance.")
    pay = Session.scalar(lock_row(select(Payment).where(Payment.id == (payment_id or ""))))
    if not pay or pay.provider != "transfer":
        raise NotFound("Paiement introuvable.")
    if pay.payer_id == actor.id:
        raise Forbidden("Vous ne pouvez pas confirmer votre propre paiement.")
    if pay.status not in ("pending", "expired"):
        raise Conflict("Ce paiement n'est plus en attente.")
    ref = (bank_reference or "").strip()[:80]
    if len(ref) < 4:
        raise DomainError("Référence bancaire requise.")
    pay.status = "pending"
    return confirm(pay, "staff", provider_reference=f"VIR-{ref}", actor=actor, amount=money(received_amount))


def reject_transfer(actor, payment_id, reason):
    access.require(access.can_finance(actor), "Réservé à la finance.")
    pay = Session.scalar(lock_row(select(Payment).where(Payment.id == (payment_id or ""))))
    if not pay or pay.provider != "transfer" or pay.status != "pending":
        raise NotFound("Paiement introuvable.")
    if len((reason or "").strip()) < 5:
        raise DomainError("Motif requis.")
    audit(actor, "payment.transfer_rejected", "payment", pay.id, reason=reason)
    return fail(pay, reason)


def cancel(user, reference):
    pay = _lock_payment(reference)
    if not pay or pay.payer_id != user.id:
        raise NotFound("Paiement introuvable.")
    if pay.status != "pending":
        raise Conflict("Ce paiement n'est plus en attente.")
    return fail(pay, "Annulé par le payeur", status="cancelled")


def expire_pending(now=None):
    now = now or utcnow()
    n = 0
    for pay in Session.scalars(lock_row(select(Payment).where(Payment.status == "pending", Payment.expires_at < now),
                                        skip_locked=True)):
        fail(pay, "Délai de paiement dépassé", status="expired")
        n += 1
    return n


# ------------------------------------------------------------------ consultation
def get_for_payer(user, reference):
    pay = Session.scalar(select(Payment).where(Payment.reference == (reference or "")))
    if not pay or (pay.payer_id != user.id and not access.can_finance(user)):
        raise NotFound("Paiement introuvable.")
    return pay


def of_user(user, limit=200):
    return Session.scalars(select(Payment).where(Payment.payer_id == user.id)
                           .order_by(Payment.created_at.desc()).limit(limit)).all()


def for_enrollment(e):
    return Session.scalars(select(Payment).where(Payment.enrollment_id == e.id)
                           .order_by(Payment.created_at.desc())).all()


def all_payments(status=None, limit=300):
    q = select(Payment)
    if status:
        q = q.where(Payment.status == status)
    return Session.scalars(q.order_by(Payment.created_at.desc()).limit(limit)).all()


def receipt(user, reference):
    pay = get_for_payer(user, reference)
    if pay.status not in ("succeeded", "refunded", "partially_refunded"):
        raise NotFound("Reçu indisponible : paiement non confirmé.")
    e = Session.get(Enrollment, pay.enrollment_id) if pay.enrollment_id else None
    from . import referentials
    label = f"{referentials.subject_name(e.subject)} — {e.number}" if e else "Abonnement professionnel"
    return {"pay": pay, "enrollment": e, "label": label, "method": METHODS[pay.method],
            "phone": fmt_phone(pay.payer_phone)}


# ------------------------------------------------------------------ remboursements
def unused_paid_sessions(e):
    parts = Session.scalars(select(LessonParticipant).where(LessonParticipant.enrollment_id == e.id)).all()
    earned = Session.scalar(select(func.count()).select_from(EarningEntry).where(
        EarningEntry.participant_id.in_([p.id for p in parts] or [""]), EarningEntry.status != "void")) or 0
    refunded = Session.scalar(select(func.coalesce(func.sum(Refund.sessions), 0)).join(
        Payment, Payment.id == Refund.payment_id).where(Payment.enrollment_id == e.id,
                                                       Refund.status.in_(("requested", "done")))) or 0
    held = 0
    for p in parts:
        if p.status == "active" and p.paid:
            les = Session.get(Lesson, p.lesson_id)
            if les.status in ("pending", "confirmed", "in_progress", "disputed"):
                held += 1
    return max(0, e.sessions_paid - earned - int(refunded) - held)


def request_refund(actor, e, sessions, reason, auto=False, payment=None):
    """Demande de remboursement de séances payées non consommées (montant au prix figé)."""
    if not auto:
        if not actor or not (e.payer_id == actor.id or access.has_role(actor, "admin", "support")):
            raise NotFound("Inscription introuvable.")
        if e.status not in ("cancelled", "completed", "expired"):
            raise DomainError("Annulez d'abord l'inscription.")
    sessions = int(sessions)
    available = unused_paid_sessions(e) if payment is None else sessions
    if sessions <= 0 or sessions > available:
        raise DomainError(f"Séances remboursables : {available}.")
    pay = payment or Session.scalar(select(Payment).where(
        Payment.enrollment_id == e.id, Payment.status.in_(("succeeded", "partially_refunded")))
        .order_by(Payment.confirmed_at.desc()))
    if not pay:
        raise Conflict("Aucun paiement à rembourser.")
    amount = money(min(pay.amount - pay.refunded_amount, e.unit_price * sessions))
    if amount <= 0:
        raise Conflict("Rien à rembourser sur ce paiement.")
    r = Refund(number=next_number("RMB"), payment_id=pay.id, amount=amount, sessions=sessions,
               reason=(reason or "")[:255], requested_by_id=getattr(actor, "id", None) or pay.payer_id)
    Session.add(r)
    Session.flush()
    notify_many([u.id for u in _finance_team()], "refund", f"Remboursement à traiter : {r.number}",
                f"{int(amount)} FCFA — {reason}"[:200], link="/admin/finance")
    audit(actor, "refund.requested", "refund", r.id, after={"amount": str(amount), "sessions": sessions},
          reason=reason, actor_type=None if actor else "system")
    return r


def decide_refund(actor, refund_id, approve, note, provider_reference=""):
    """Approuvé par la finance (autre personne que le demandeur) après remboursement effectif chez l'opérateur."""
    access.require(access.can_finance(actor), "Réservé à la finance.")
    r = Session.scalar(lock_row(select(Refund).where(Refund.id == (refund_id or ""))))
    if not r or r.status != "requested":
        raise NotFound("Remboursement introuvable.")
    if r.requested_by_id == actor.id:
        raise Forbidden("Un remboursement est approuvé par une autre personne que son demandeur.")
    pay = Session.scalar(lock_row(select(Payment).where(Payment.id == r.payment_id)))
    note = (note or "").strip()[:255]
    r.approved_by_id, r.decided_at = actor.id, utcnow()
    if not approve:
        if len(note) < 5:
            raise DomainError("Motif requis.")
        r.status = "rejected"
        notify(pay.payer_id, "refund", f"Remboursement {r.number} refusé", note, link="/espace/paiements")
        audit(actor, "refund.rejected", "refund", r.id, reason=note)
        return r
    if len((provider_reference or "").strip()) < 3:
        raise DomainError("Référence du remboursement chez l'opérateur requise.")
    if pay.refunded_amount + r.amount > pay.amount:
        raise Conflict("Le total remboursé dépasserait le montant payé.")
    r.status = "done"
    pay.refunded_amount = pay.refunded_amount + r.amount
    pay.status = "refunded" if pay.refunded_amount >= pay.amount else "partially_refunded"
    emit("refund.completed", r.id, number=r.number, amount=r.amount, method=pay.method,
         dims={"scope_id": "platform", "party_id": pay.payer_id, "item_id": pay.id})
    notify(pay.payer_id, "refund", f"Remboursement effectué : {int(r.amount)} FCFA", note, link="/espace/paiements",
           email=True)
    audit(actor, "refund.completed", "refund", r.id, after={"amount": str(r.amount),
                                                            "reference": provider_reference[:80]})
    return r


def refunds(status=None):
    q = select(Refund)
    if status:
        q = q.where(Refund.status == status)
    return Session.scalars(q.order_by(Refund.created_at.desc()).limit(300)).all()


# ------------------------------------------------------------------ portefeuille et retraits (§7.4)
def wallet(user):
    rows = Session.scalars(select(EarningEntry).where(EarningEntry.beneficiary_id == user.id)
                           .order_by(EarningEntry.created_at.desc())).all()
    available = sum((r.amount for r in rows if r.status == "available"), Decimal(0))
    pending = sum((r.amount for r in rows if r.status == "pending"), Decimal(0))
    earned = sum((r.amount for r in rows if r.kind == "lesson" and r.status != "void"), Decimal(0))
    payouts = Session.scalars(select(Payout).where(Payout.user_id == user.id)
                              .order_by(Payout.created_at.desc())).all()
    return {"available": money(available), "pending": money(pending), "earned": money(earned), "entries": rows[:200],
            "payouts": payouts, "min_payout": int(_cfg()["min_payout"])}


def request_payout(user, form):
    access.require_perm(user, "earnings.view")
    from . import profiles
    if _cfg().get("payout_requires_verified_tutor") and user.is_tutor and not profiles.is_verified(user):
        raise DomainError("Votre profil doit être vérifié pour demander un retrait.")
    p = profiles.get(user)
    if not p.payout_method or not p.payout_phone:
        raise DomainError("Renseignez d'abord votre moyen de versement.")
    Session.scalar(lock_row(select(User).where(User.id == user.id)))  # sérialise les demandes d'une personne
    amount = money(form.get("amount"))
    w = wallet(user)
    if amount < Decimal(_cfg()["min_payout"]):
        raise DomainError(f"Retrait minimal : {_cfg()['min_payout']} FCFA.")
    if amount > w["available"]:
        raise DomainError("Montant supérieur à votre solde disponible.")
    if amount != amount.to_integral_value():
        raise DomainError("Montant en francs entiers.")
    po = Payout(reference=next_number("PO"), user_id=user.id, amount=amount, method=p.payout_method,
                phone=p.payout_phone)
    Session.add(po)
    Session.flush()
    Session.add(EarningEntry(beneficiary_id=user.id, kind="payout", payout_id=po.id, amount=-amount,
                             status="available", available_at=utcnow(), label=f"Retrait {po.reference}"))
    notify_many([u.id for u in _finance_team()], "payout", f"Retrait demandé : {po.reference}",
                f"{int(amount)} FCFA", link="/admin/finance?tab=payouts")
    audit(user, "withdrawal.requested", "payout", po.id, after={"amount": str(amount), "method": po.method})
    emit("withdrawal.requested", po.id, reference=po.reference, amount=amount, method=po.method)
    return po


def _wave_payout(po):
    c = current_app.config
    data = _http_post(f"{c['WAVE_API_URL']}/v1/payout",
                      {"Authorization": f"Bearer {c['WAVE_API_KEY']}", "Idempotency-Key": po.reference},
                      {"currency": "XOF", "receive_amount": str(int(po.amount)), "mobile": "+221" + po.phone,
                       "client_reference": po.reference})
    status = str(data.get("status") or "")
    if status not in ("succeeded", "processing"):
        raise ProviderError(f"Versement Wave non accepté ({status or 'statut inconnu'}).")
    return str(data.get("id") or "")[:80]


def decide_payout(actor, payout_id, action, note="", provider_reference=""):
    """approve (versement automatique Wave si activé, sinon à verser manuellement), sent (versement manuel
    effectué, référence obligatoire), reject / failed (montant restitué au solde)."""
    access.require(access.can_finance(actor), "Réservé à la finance.")
    po = Session.scalar(lock_row(select(Payout).where(Payout.id == (payout_id or ""))))
    if not po:
        raise NotFound("Retrait introuvable.")
    if po.user_id == actor.id:
        raise Forbidden("Vous ne pouvez pas traiter votre propre retrait.")
    note = (note or "").strip()[:255]
    if action == "approve":
        if po.status != "requested":
            raise Conflict("Retrait déjà traité.")
        po.status, po.approved_by_id, po.decided_at = "approved", actor.id, utcnow()
        if po.method == "wave" and current_app.config.get("WAVE_PAYOUT_ENABLED"):
            try:
                ref = _wave_payout(po)
            except ProviderError as exc:
                _restore(po, f"Échec du versement : {exc}")
                po.status = "failed"
                audit(actor, "withdrawal.failed", "payout", po.id, reason=str(exc))
                return po
            _sent(po, ref or po.reference)
    elif action == "sent":
        if po.status not in ("requested", "approved"):
            raise Conflict("Retrait déjà traité.")
        ref = (provider_reference or "").strip()[:80]
        if len(ref) < 3:
            raise DomainError("Référence de la transaction requise.")
        po.approved_by_id, po.decided_at = po.approved_by_id or actor.id, po.decided_at or utcnow()
        _sent(po, ref)
    elif action in ("reject", "failed"):
        if po.status not in ("requested", "approved"):
            raise Conflict("Retrait déjà traité.")
        if len(note) < 5:
            raise DomainError("Motif requis.")
        po.status, po.note, po.decided_at = ("rejected" if action == "reject" else "failed"), note, utcnow()
        _restore(po, note)
        notify(po.user_id, "payout", f"Retrait {po.reference} {PAYOUT_STATUS[po.status][0].lower()}", note,
               link="/enseignant/revenus", email=True)
    else:
        raise DomainError("Action inconnue.")
    audit(actor, f"withdrawal.{action}", "payout", po.id, reason=note)
    return po


def _restore(po, reason):
    Session.add(EarningEntry(beneficiary_id=po.user_id, kind="payout_cancel", payout_id=po.id, amount=po.amount,
                             status="available", available_at=utcnow(), label=f"Retrait {po.reference} annulé"))


def _sent(po, ref):
    po.status, po.provider_reference = "sent", ref
    emit("payout.sent", po.id, reference=po.reference, amount=po.amount, method=po.method,
         dims={"scope_id": "platform", "party_id": po.user_id, "item_id": po.id})
    emit("pro.payout.received", f"pro:{po.id}", reference=po.reference, amount=po.amount, method=po.method,
         dims={"scope_id": f"user:{po.user_id}", "party_id": "daaradji", "item_id": po.id})
    notify(po.user_id, "payout", f"Retrait versé : {int(po.amount)} FCFA ({METHODS[po.method]})",
           link="/enseignant/revenus", email=True)
    emit("withdrawal.sent", po.id, reference=po.reference)


def payouts(status=None):
    q = select(Payout)
    if status:
        q = q.where(Payout.status == status)
    return Session.scalars(q.order_by(Payout.created_at.desc()).limit(300)).all()


def tutor_weekly(user):
    """Revenus hebdomadaires prévisionnels (maquette « tutorWeekly ») d'après les inscriptions actives."""
    from . import courses
    rows = courses.for_tutor(user, statuses=("active",))
    total = sum((r.unit_tutor_earn * len(r.days or []) for r in rows), Decimal(0))
    sessions = len({(tuple(r.days), r.time, r.group_id or r.id) for r in rows})
    return {"weekly": money(total), "enrollments": len(rows), "slots": sessions}
