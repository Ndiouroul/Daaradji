"""API REST versionnée /api/v1 (§30). Aucun cookie de session : CSRF exempté, chaque route a sa propre
authentification (jeton d'API obtenu par /auth/login, jeton de service, ou signature HMAC pour les webhooks
de paiement et les rappels Y-GPU).

Les routes appellent les MÊMES services que l'interface web (mêmes permissions, mêmes contrôles d'appartenance).
Enveloppe unique : {success, code, message, data, error, request_id}. Contrat détaillé : docs/api/openapi.yaml.
"""
import hashlib
import hmac
import json
import time
import uuid

from flask import Blueprint, Response, current_app, g, jsonify, request
from sqlalchemy import func, select

from ..db import Session
from ..models import (ApiRequestLog, Enrollment, Learner, Lesson, Notification, OutboxEvent, User,
                      ValidationRequest)
from ..services import (access, assessments, assistant, courses, curriculum, identity, institutions,
                        learners as learners_svc, lessons, messaging, payments, profiles, referentials, scheduling,
                        search, stats, trust, validation)
from ..utils import DomainError, Forbidden, NotFound, utcnow
from .helpers import RateLimiter, auth_limiter, base_url, client_ip, login_account_limiter, login_ip_limiter

bp = Blueprint("api", __name__, url_prefix="/api/v1")
anon_limiter = RateLimiter("api_anon", limit=240, window=60)
ai_limiter = RateLimiter("api_ai", limit=30, window=300)


class JForm(dict):
    """Corps JSON présenté comme un formulaire (``get`` / ``getlist``) pour réutiliser les services."""

    def get(self, key, default=None):
        value = super().get(key, default)
        if isinstance(value, (list, dict)):
            return value
        return default if value is None else str(value) if not isinstance(value, str) else value

    def getlist(self, key):
        value = super().get(key)
        if value is None:
            return []
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _rid():
    if not getattr(g, "request_id", None):
        g.request_id = "req_" + uuid.uuid4().hex[:20]
    return g.request_id


def envelope(data=None, code="ok", message="", status=200):
    return jsonify({"success": status < 400, "code": code, "message": message, "data": data, "error": None,
                    "request_id": _rid()}), status


def envelope_error(status, code, message, details=None):
    return jsonify({"success": False, "code": code, "message": message, "data": None,
                    "error": {"code": code, "message": message, "details": details or {}},
                    "request_id": _rid()}), status


@bp.before_request
def _start():
    g.t0 = time.monotonic()
    g.api_client = ""
    g.api_user = None
    if anon_limiter.blocked(client_ip()):
        return envelope_error(429, "rate_limited", "Trop de requêtes.")
    anon_limiter.hit(client_ip())
    return None


@bp.after_request
def _log(resp):
    resp.headers["X-Request-ID"] = _rid()
    resp.headers["Cache-Control"] = "no-store"
    try:
        if resp.status_code < 400:
            Session.commit()
        else:
            Session.rollback()
        Session.add(ApiRequestLog(request_id=_rid(), client=g.get("api_client", "")[:40], method=request.method,
                                  path=request.path[:160], status_code=resp.status_code,
                                  duration_ms=int((time.monotonic() - g.get("t0", time.monotonic())) * 1000)))
        Session.commit()
    except Exception:
        Session.rollback()
    return resp


def _bearer():
    auth = request.headers.get("Authorization", "")
    return auth[7:].strip() if auth.startswith("Bearer ") else ""


def _service():
    expected = current_app.config.get("SERVICE_TOKEN") or ""
    if not expected or not hmac.compare_digest(_bearer().encode(), expected.encode()):
        raise Forbidden("Jeton de service invalide.")
    g.api_client = "service"


def _user(optional=False):
    tok, user = identity.api_user(_bearer())
    if not user:
        if optional:
            return None
        raise Forbidden("Jeton d'accès manquant, expiré ou révoqué.")
    g.api_client, g.api_user, g.api_token = f"user:{user.id}", user, tok
    return user


def _active():
    user = _user()
    if user.state != "active":
        raise DomainError("Complétez d'abord votre profil.")
    return user


def _staff(*roles):
    user = _active()
    if not access.has_role(user, *roles):
        raise Forbidden("Action réservée à l'administration.")
    return user


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise DomainError("Corps JSON (objet) attendu.")
    return JForm(data)


def _form():
    """JSON ou formulaire."""
    return _body() if request.is_json else request.form



# ------------------------------------------------------------------ sérialisation (données publiques seulement)
def _iso(dt):
    return dt.isoformat() if dt else None


def ser_learner(lr):
    info = curriculum.class_info(lr.class_code) or {}
    return {"id": lr.id, "first_name": lr.first_name, "last_name": lr.last_name, "birth_year": lr.birth_year,
            "is_minor": lr.is_minor, "cycle": lr.cycle, "class_code": lr.class_code, "class": info.get("short"),
            "series": lr.series, "needs": lr.needs or [], "goal": lr.goal, "need_note": lr.need_note,
            "region": lr.region, "departement": lr.departement, "commune": lr.commune,
            "needs_visible": lr.needs_visible, "guardian_consent": bool(lr.guardian_consent_at),
            "status": lr.status}


def ser_enrollment(e):
    return {"id": e.id, "number": e.number, "status": e.status, "learner_id": e.learner_id, "tutor_id": e.tutor_id,
            "institution_id": e.institution_id, "group_id": e.group_id, "offering_id": e.offering_id,
            "formula": e.formula_code, "subject": e.subject, "class_code": e.class_code, "days": e.days,
            "time": e.time, "minutes": e.minutes, "mode": e.mode, "start_date": _iso(e.start_date),
            "weeks": e.weeks, "sessions_total": e.sessions_total, "sessions_paid": e.sessions_paid,
            "unit_price": str(e.unit_price), "total_amount": str(e.total_amount),
            "remaining_due": str(courses.remaining_due(e)), "hold_until": _iso(e.hold_until),
            "status_reason": e.status_reason}


def ser_lesson(les, viewer):
    out = {"id": les.id, "number": les.number, "status": les.status, "subject": les.subject,
           "class_code": les.class_code, "formula": les.formula_code, "start_at": _iso(les.start_at),
           "end_at": _iso(les.end_at), "mode": les.mode, "tutor_id": les.tutor_id, "room_open": les.room_open,
           "role": lessons.role_in(viewer, les)}
    if out["role"]:
        out["place"] = lessons.place_for(viewer, les)
        out["report"] = les.report or None
    return out


def ser_payment(p):
    return {"reference": p.reference, "status": p.status, "purpose": p.purpose, "amount": str(p.amount),
            "currency": p.currency, "method": p.method, "sessions": p.sessions, "enrollment_id": p.enrollment_id,
            "redirect_url": p.redirect_url if p.status == "pending" else None, "receipt_number": p.receipt_number,
            "confirmed_at": _iso(p.confirmed_at), "expires_at": _iso(p.expires_at),
            "failure_reason": p.failure_reason}


def ser_group(grp):
    return {"id": grp.id, "tutor_id": grp.tutor_id, "name": grp.name, "formula": grp.formula_code,
            "subject": grp.subject, "cycle": grp.cycle, "class_code": grp.class_code, "days": grp.days,
            "time": grp.time, "minutes": grp.minutes, "mode": grp.mode, "commune": grp.commune,
            "capacity": grp.capacity, "seats_taken": courses.seats_taken(grp), "status": grp.status}


# ------------------------------------------------------------------ santé
@bp.route("/health")
def health():
    Session.execute(select(1))
    from ..services import ygpu
    return envelope({"status": "ok", "ygpu": ygpu.enabled()})


# ------------------------------------------------------------------ authentification
@bp.route("/auth/register", methods=["POST"])
def register():
    """Même contrôle que le formulaire web : profil (classe, besoins, matières…) validé avant la création."""
    auth_limiter.check(f"signup:{client_ip()}")
    f = _body()
    identity.register(f.get("email"), f.get("username"), f.get("password"), f.get("password2"), f.get("role"),
                      base_url(), form=f, consent_origin=client_ip())
    return envelope(None, "verification_sent", "Si l'adresse est valide, un lien de vérification a été envoyé.", 202)


@bp.route("/auth/verify-email", methods=["POST"])
def verify_email():
    auth_limiter.check(f"verify:{client_ip()}")
    user = identity.verify_email(_body().get("token"))
    _, raw = identity.issue_api_token(user, "Vérification")
    return envelope({"token": raw, "state": user.state}, "verified")


@bp.route("/auth/login", methods=["POST"])
def login():
    f = _body()
    ip = client_ip()
    key = f"{ip}:{(f.get('identifier') or '').strip().lower()[:120]}"
    if login_ip_limiter.blocked(ip) or login_account_limiter.blocked(key):
        return envelope_error(429, "rate_limited", "Trop de tentatives.")
    try:
        user = identity.authenticate(f.get("identifier"), f.get("password"))
    except DomainError:
        login_ip_limiter.hit(ip)
        login_account_limiter.hit(key)
        raise
    login_account_limiter.reset(key)
    tok, raw = identity.issue_api_token(user, (f.get("device") or "Application")[:80])
    return envelope({"token": raw, "expires_at": tok.expires_at.isoformat(), "state": user.state}, "logged_in")


@bp.route("/auth/logout", methods=["POST"])
def logout():
    user = _user()
    identity.revoke_api_token(user, g.api_token.id)
    return envelope(None, "logged_out")


@bp.route("/auth/forgot-password", methods=["POST"])
def forgot_password():
    auth_limiter.check(f"reset:{client_ip()}")
    identity.request_password_reset(_body().get("identifier"), base_url())
    return envelope(None, "sent", "Si le compte existe, un lien a été envoyé.", 202)


@bp.route("/auth/me")
def me():
    user = _user()
    return envelope({"id": user.id, "username": user.pseudo, "email": user.email, "role": user.role,
                     "state": user.state, "first_name": user.first_name, "last_name": user.last_name,
                     "staff_roles": sorted(access.role_names(user)),
                     "permissions": sorted(p for p in access.PERMISSIONS if access.can(user, p)),
                     "completion": profiles.completion(user), "missing": profiles.missing(user)})


# ------------------------------------------------------------------ référentiels
@bp.route("/referentials")
def referentials_all():
    return envelope({
        "cycles": {code: {"name": n, "color": c, "classes": curriculum.classes(code)}
                   for code, (n, c, _) in curriculum.CYCLES.items()},
        "subjects": [{"code": s.code, "name": s.name, "icon": (s.data or {}).get("icon"),
                      "cycles": (s.data or {}).get("cycles", [])} for s in referentials.subjects()],
        "formulas": [{"code": f.code, "label": f.label, "kind": f.kind, "delivery": f.delivery,
                      "price": str(f.price), "minutes": f.minutes, "per_week": f.per_week,
                      "max_learners": f.max_learners} for f in referentials.formulas()],
        "goals": {k: v[1] for k, v in curriculum.GOALS.items()},
        "languages": referentials.mapping("language"), "regions": referentials.regions(),
        "days": scheduling.DAYS, "solo_times": scheduling.SOLO_TIMES, "group_times": scheduling.GROUP_TIMES})


@bp.route("/referentials/regions/<region>")
def region_detail(region):
    if region not in referentials.regions():
        raise NotFound("Région inconnue.")
    return envelope({"departements": referentials.departements(region), "communes": referentials.communes(region)})


@bp.route("/curriculum/<subject>/<class_code>")
def curriculum_detail(subject, class_code):
    return envelope([{"id": c.id, "name": c.name,
                      "skills": [{"id": s.id, "name": s.name} for s in curriculum.children(c.id, "skill")]}
                     for c in curriculum.chapters(subject, class_code)])


# ------------------------------------------------------------------ recherche
@bp.route("/tutors")
def tutors():
    viewer = _user(optional=True)
    a = request.args
    lr = None
    if viewer and a.get("learner_id"):
        lr = learners_svc.get(viewer, a.get("learner_id"), manage=True)
    rows = search.tutors(viewer, learner=lr, subject=a.get("subject") or None, cycle=a.get("cycle") or None,
                         class_code=a.get("class_code") or None, formula=a.get("formula") or None,
                         region=a.get("region") or None, commune=a.get("commune") or None,
                         language=a.get("language") or None, q=a.get("q"), limit=60)
    for c in rows:
        c.pop("photo_key", None)
    return envelope(rows)


@bp.route("/tutors/<tutor_id>")
def tutor(tutor_id):
    u = profiles.public_tutor(tutor_id)
    pub = dict(u.profile.public or {})
    pub.pop("photo_key", None)
    return envelope({**profiles.card(u), "profile": pub, "rating": trust.summary(u.id),
                     "groups": [ser_group(x) for x in courses.tutor_groups(u.id)],
                     "availability": {str(d): sorted(v) for d, v in scheduling.grid(u.id).items()}})


@bp.route("/groups")
def groups():
    a = request.args
    return envelope([ser_group(x) for x in courses.open_groups(a.get("cycle") or None, a.get("class_code") or None,
                                                               a.get("subject") or None, a.get("region") or None)])


@bp.route("/institutions")
def institutions_list():
    return envelope([{"slug": i.slug, "name": i.name, "kind": i.kind, "region": i.region, "commune": i.commune}
                     for i in institutions.listed(request.args.get("kind"), request.args.get("region"))])


# ------------------------------------------------------------------ apprenants (famille)
@bp.route("/learners", methods=["GET", "POST"])
def learners():
    user = _active()
    if request.method == "POST":
        lr = learners_svc.add_child(user, _body(), client_ip())
        return envelope(ser_learner(lr), "created", status=201)
    return envelope([ser_learner(x) for x in learners_svc.of(user)])


@bp.route("/learners/<learner_id>", methods=["GET", "PUT"])
def learner(learner_id):
    user = _active()
    if request.method == "PUT":
        return envelope(ser_learner(learners_svc.update(user, learner_id, _body())), "updated")
    return envelope(ser_learner(learners_svc.get(user, learner_id)))


@bp.route("/learners/<learner_id>/progress")
def learner_progress(learner_id):
    user = _active()
    d = assessments.progress(user, learner_id)
    return envelope({"sessions": d["sessions"], "hours": d["hours"], "average": d["average"],
                     "evaluations": d["evaluations"], "goals_done": d["goals_done"], "goals_open": d["goals_open"],
                     "series": [{**s, "date": _iso(s["date"])} for s in d["series"]],
                     "acquired": [{"skill": n.name, "level": m.level} for n, m in d["acquired"]],
                     "to_improve": [{"skill": n.name, "level": m.level} for n, m in d["to_improve"]],
                     "recommendations": d["recommendations"]})


# ------------------------------------------------------------------ inscriptions et séances
@bp.route("/enrollments", methods=["GET", "POST"])
def enrollments():
    user = _active()
    if request.method == "POST":
        f = _body()
        kind = f.get("type")
        if kind == "private":
            e = courses.request_private(user, f.get("tutor_id"), f)
        elif kind == "group":
            e = courses.join_group(user, f.get("group_id"), f)
        elif kind == "offering":
            e = courses.enroll_offering(user, f.get("offering_id"), f)
        else:
            raise DomainError("type : private, group ou offering.")
        return envelope(ser_enrollment(e), "created", status=201)
    rows = courses.for_tutor(user) if user.is_tutor else courses.for_family(user)
    return envelope([ser_enrollment(e) for e in rows])


@bp.route("/enrollments/<enrollment_id>")
def enrollment(enrollment_id):
    return envelope(ser_enrollment(courses.get(_active(), enrollment_id)))


@bp.route("/enrollments/<enrollment_id>/<action>", methods=["POST"])
def enrollment_action(enrollment_id, action):
    user = _active()
    f = _body()
    if action == "accept" or action == "reject":
        e = courses.answer_request(user, enrollment_id, action == "accept", f.get("reason", ""))
    elif action == "cancel":
        e = courses.cancel_enrollment(user, enrollment_id, f.get("reason"))
    elif action == "pay":
        return envelope(ser_payment(payments.start_for_enrollment(user, enrollment_id, f)), "payment_started",
                        status=201)
    elif action == "review":
        trust.review(user, enrollment_id, f)
        return envelope(None, "review_submitted", status=201)
    else:
        raise NotFound("Action inconnue.")
    return envelope(ser_enrollment(e) if isinstance(e, Enrollment) else None, action)


@bp.route("/lessons")
def lessons_list():
    user = _active()
    days = max(1, min(60, request.args.get("days", 14, type=int)))
    now = utcnow()
    from datetime import timedelta
    rows = lessons.calendar(user, now - timedelta(days=1), now + timedelta(days=days))
    return envelope([ser_lesson(x, user) for x in rows])


@bp.route("/lessons/<lesson_id>")
def lesson(lesson_id):
    user = _active()
    return envelope(ser_lesson(lessons.get(user, lesson_id), user))


@bp.route("/lessons/<lesson_id>/<action>", methods=["POST"])
def lesson_action(lesson_id, action):
    user = _active()
    f = _body()
    if action == "cancel":
        lessons.cancel_session(user, lesson_id, f.get("reason"))
    elif action == "dispute":
        lessons.dispute(user, lesson_id, f.get("reason"))
    elif action == "start":
        lessons.start(user, lesson_id)
    elif action == "complete":
        lessons.complete(user, lesson_id, f)
    elif action == "report":
        lessons.write_report(user, lesson_id, f)
    else:
        raise NotFound("Action inconnue.")
    return envelope(ser_lesson(Session.get(Lesson, lesson_id), user), action)


# ------------------------------------------------------------------ paiements
@bp.route("/payments")
def payments_list():
    return envelope([ser_payment(p) for p in payments.of_user(_active())])


@bp.route("/payments/<reference>")
def payment(reference):
    return envelope(ser_payment(payments.get_for_payer(_active(), reference)))


@bp.route("/payments/webhooks/wave", methods=["POST"])
def wave_webhook():
    g.api_client = "wave"
    raw = request.get_data(cache=False)
    if len(raw) > 64 * 1024:
        raise DomainError("Notification trop volumineuse.")
    return envelope({"result": payments.wave_webhook(raw, request.headers.get("Wave-Signature", ""))}, "received")


@bp.route("/payments/webhooks/paytech", methods=["POST"])
def paytech_ipn():
    g.api_client = "paytech"
    if (request.content_length or 0) > 64 * 1024:
        raise DomainError("Notification trop volumineuse.")
    form = request.form if request.form else _body()
    return envelope({"result": payments.paytech_ipn(form)}, "received")


@bp.route("/payments/webhooks/sandbox", methods=["POST"])
def sandbox_webhook():
    g.api_client = "sandbox"
    raw = request.get_data(cache=False)
    if len(raw) > 16 * 1024:
        raise DomainError("Notification trop volumineuse.")
    return envelope({"result": payments.sandbox_webhook(raw, request.headers.get("X-Sandbox-Signature", ""))},
                    "received")


# ------------------------------------------------------------------ évaluations
@bp.route("/assignments")
def assignments():
    user = _active()
    return envelope([{"id": a.id, "assessment_id": a.assessment_id, "title": a.assessment.title,
                      "subject": a.assessment.subject, "learner_id": a.learner_id, "status": a.status,
                      "due_at": _iso(a.due_at)} for a in assessments.assignments_for(user)])


@bp.route("/assignments/<assignment_id>/start", methods=["POST"])
def assignment_start(assignment_id):
    user = _active()
    att = assessments.start(user, assignment_id)
    from ..models import AssessmentAssignment
    a = Session.get(AssessmentAssignment, att.assignment_id).assessment
    return envelope({"attempt_id": att.id, "deadline_at": _iso(att.deadline_at), "title": a.title,
                     "instructions": a.instructions, "questions": assessments.public_questions(a)}, "started")


@bp.route("/attempts/<attempt_id>", methods=["PUT", "POST"])
def attempt(attempt_id):
    user = _active()
    f = _body()
    if request.method == "PUT":
        assessments.save_answers(user, attempt_id, f)
        return envelope(None, "saved")
    assessments.submit(user, attempt_id, f)
    return attempt_result(attempt_id)


@bp.route("/attempts/<attempt_id>/result")
def attempt_result(attempt_id):
    att, a, show = assessments.result(_active(), attempt_id)
    return envelope({"status": att.status, "score": str(att.score) if att.score is not None else None,
                     "max_score": str(att.max_score) if att.max_score is not None else None,
                     "score_pct": att.score_pct, "feedback": att.feedback,
                     "per_question": att.per_question if show else None})


# ------------------------------------------------------------------ messagerie
@bp.route("/conversations", methods=["GET", "POST"])
def conversations():
    user = _active()
    if request.method == "POST":
        f = _body()
        conv = messaging.start(user, f.get("context_type"), f.get("context_id"), f.get("content"),
                               f.get("recipient_id") or None)
        return envelope({"id": conv.id}, "created", status=201)
    return envelope([{"id": r["conv"].id, "subject": r["conv"].subject, "unread": r["unread"],
                      "with": [messaging.display_name(user, o) for o in r["others"]],
                      "last": r["last"].content if r["last"] and not r["last"].deleted_at else None,
                      "last_at": _iso(r["conv"].last_message_at)} for r in messaging.inbox(user)])


@bp.route("/conversations/<conv_id>/messages", methods=["GET", "POST"])
def conversation_messages(conv_id):
    user = _active()
    if request.method == "POST":
        m = messaging.send(user, conv_id, _body().get("content"))
        return envelope({"id": m.id}, "sent", status=201)
    _, msgs, _, _, _ = messaging.thread(user, conv_id)
    return envelope([{"id": m.id, "mine": m.sender_id == user.id, "type": m.message_type,
                      "content": "" if m.deleted_at else m.content, "sent_at": _iso(m.sent_at)} for m in msgs])


# ------------------------------------------------------------------ notifications
@bp.route("/notifications")
def notifications():
    user = _user()
    rows = Session.scalars(select(Notification).where(Notification.user_id == user.id)
                           .order_by(Notification.created_at.desc()).limit(100)).all()
    return envelope([{"id": n.id, "category": n.category, "title": n.title, "body": n.body, "link": n.link,
                      "read": bool(n.read_at), "created_at": n.created_at.isoformat()} for n in rows])


@bp.route("/notifications/<notif_id>/read", methods=["POST"])
def notification_read(notif_id):
    user = _user()
    n = Session.get(Notification, notif_id)
    if not n or n.user_id != user.id:
        raise NotFound("Notification introuvable.")
    n.read_at = n.read_at or utcnow()
    return envelope(None, "read")


# ------------------------------------------------------------------ assistant pédagogique
@bp.route("/ai/conversations", methods=["GET", "POST"])
def ai_conversations():
    user = _active()
    if request.method == "POST":
        conv = assistant.start(user, (_body() if request.data else {}).get("learner_id") or None)
        return envelope({"id": conv.id}, "created", status=201)
    return envelope([{"id": c.id, "title": c.title, "status": c.status, "updated_at": c.updated_at.isoformat()}
                     for c in assistant.conversations(user)])


@bp.route("/ai/conversations/<conv_id>")
def ai_conversation(conv_id):
    user = _active()
    conv = assistant.get(conv_id, user)
    return envelope({"id": conv.id, "title": conv.title, "status": conv.status, "model": conv.model,
                     "messages": [{"role": m.role, "content": m.content, "results": m.results, "engine": m.engine,
                                   "created_at": m.created_at.isoformat()} for m in assistant.messages(conv)]})


@bp.route("/ai/conversations/<conv_id>/messages", methods=["POST"])
def ai_message(conv_id):
    user = _active()
    if ai_limiter.blocked(user.id):
        return envelope_error(429, "rate_limited", "Trop de messages à l'assistant : patientez quelques minutes.")
    ai_limiter.hit(user.id)
    m = assistant.send(assistant.get(conv_id, user), _body().get("content"), user)
    return envelope({"role": m.role, "content": m.content, "results": m.results, "engine": m.engine}, "answered")


# ------------------------------------------------------------------ administration
@bp.route("/admin/statistics")
def admin_statistics():
    _staff("admin", "accountant", "moderator")
    return envelope(stats.platform(request.args.get("days", 30, type=int)))


# ------------------------------------------------------------------ Y-GPU : rappel asynchrone signé
@bp.route("/ygpu/callback", methods=["POST"])
def ygpu_callback():
    g.api_client = "ygpu"
    secret = current_app.config.get("YGPU_CALLBACK_SECRET") or ""
    raw = request.get_data(cache=False)
    if not secret:
        raise NotFound("Rappels Y-GPU non configurés.")
    if len(raw) > 256 * 1024:
        raise DomainError("Résultat trop volumineux.")
    ts = request.headers.get("X-YGPU-Timestamp", "")
    sig = request.headers.get("X-YGPU-Signature", "")
    try:
        if abs(time.time() - int(ts)) > 300:
            raise Forbidden("Rappel expiré.")
    except ValueError:
        raise Forbidden("Horodatage invalide.")
    expected = hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig.strip()):
        raise Forbidden("Signature invalide.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise DomainError("JSON invalide.")
    if not isinstance(data, dict):
        raise DomainError("Objet JSON attendu.")
    return envelope({"result": validation.callback(data)}, "received")


# ------------------------------------------------------------------ métriques (jeton de service)
@bp.route("/metrics")
def metrics():
    _service()
    lines = []
    for model, name in ((Enrollment, "enrollments"), (Lesson, "lessons"), (ValidationRequest, "validation_requests")):
        for status, n in Session.execute(select(model.status, func.count()).group_by(model.status)):
            lines.append(f'daaradji_{name}_total{{status="{status}"}} {n}')
    for role, n in Session.execute(select(User.role, func.count()).where(User.state == "active").group_by(User.role)):
        lines.append(f'daaradji_active_users_total{{role="{role}"}} {n}')
    lines.append(f"daaradji_learners_total {Session.scalar(select(func.count()).select_from(Learner)) or 0}")
    lines.append(f"daaradji_outbox_events_total {Session.scalar(select(func.count()).select_from(OutboxEvent)) or 0}")
    from ..services import platform
    return Response(platform.metrics(lines), mimetype="text/plain; version=0.0.4")
