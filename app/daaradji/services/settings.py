"""Paramètres de la plateforme, versionnés en base (modifiables sans redéploiement, historisés).

Les règles que le cahier des charges laisse ouvertes sont ici, avec une valeur par défaut documentée
(docs/decisions) : elles se changent sans code. Chaque décision de validation enregistre la version appliquée.
"""
import copy

from sqlalchemy import func, select

from ..db import Session
from ..models import SettingsVersion
from ..utils import DomainError
from . import access
from .common import audit

DEFAULTS = {
    # Validation des profils, établissements et ressources (§8.1) : manuelle au lancement, assistée ensuite.
    "validation": {
        "auto_approve_min_confidence": 0.8,
        "auto_reject_min_confidence": 0.85,
        "blocking_severity": "HIGH",
        "local_engine_can_auto_approve": False,  # le moteur local ne valide jamais seul un enseignant
        "max_attempts": 6,
        "retry_base_seconds": 60,
        "review_sla_hours": 48,
        "media_url_ttl_seconds": 900,
    },
    # Réservations et séances (§4.5, règles 7 et 8).
    "lessons": {
        "weeks_choices": [4, 8, 12],          # durées d'abonnement proposées (maquette)
        "request_ttl_hours": 48,              # une demande de cours sans réponse de l'enseignant expire
        "payment_hold_hours": 48,             # place réservée en attente de paiement
        "free_cancel_hours": 24,              # annulation gratuite (séance reportée) jusqu'à 24 h avant
        "reminder_hours": [24, 1],            # rappels de cours
        "room_open_before_min": 15,           # ouverture de la classe virtuelle avant le début
        "room_close_after_min": 60,
        "auto_complete_after_hours": 24,      # séance non clôturée : l'enseignant est relancé, rien n'est payé
        "max_weeks": 26,
        "dispute_hours": 48,                  # délai de contestation après la séance (revenu « en attente »)
    },
    # Paiements, commissions, versements (§7).
    "payments": {
        "pending_ttl_minutes": 30,            # un paiement non confirmé expire
        "provider_fee_pct": {"wave": 1.0, "om": 1.5, "free": 1.5, "card": 3.0, "transfer": 0, "sandbox": 0},
        "min_payout": 1000,                   # maquette : retrait possible à partir de 1 000 F
        "payout_requires_verified_tutor": True,
        "webhook_tolerance_seconds": 300,     # fenêtre anti-rejeu des signatures horodatées
    },
    # Protection des mineurs et des données (§8.3, §14).
    "privacy": {
        "adult_age": 18,
        "identity_document_retention_days": 90,  # pièces d'identité supprimées après la décision
        "block_contact_details_with_minors": True,
        "block_contact_details_before_enrollment": True,
        "guardian_can_read_minor_messages": True,
        "consent_version": "2026-12",
    },
    "search": {"page_size": 20, "needs_page_size": 30},
    "messaging": {"max_length": 4000, "rate_per_minute": 20},
    "assistant": {"history_messages": 12, "retention_days": 90, "max_results": 6},
    "classroom": {"max_participants": 8, "max_ops_per_minute": 600, "max_op_bytes": 20000,
                  "signal_ttl_seconds": 120, "recording_enabled": False},
}


def current():
    row = Session.scalar(select(SettingsVersion).where(SettingsVersion.active.is_(True))
                         .order_by(SettingsVersion.version.desc()))
    data = copy.deepcopy(DEFAULTS)
    if row:
        for k, v in (row.data or {}).items():
            if isinstance(v, dict) and isinstance(data.get(k), dict):
                data[k].update(v)
            else:
                data[k] = v
    return data


def version_number():
    return Session.scalar(select(func.max(SettingsVersion.version))) or 0


def ensure_default():
    if not Session.scalar(select(SettingsVersion.id).limit(1)):
        Session.add(SettingsVersion(version=1, data=copy.deepcopy(DEFAULTS), note="Paramètres initiaux", active=True))
        Session.flush()


def _validate(data):
    try:
        v, ls, pay, pv = data["validation"], data["lessons"], data["payments"], data["privacy"]
        approve, reject = float(v["auto_approve_min_confidence"]), float(v["auto_reject_min_confidence"])
        attempts = int(v["max_attempts"])
        weeks = [int(w) for w in ls["weeks_choices"]]
        hold, free_cancel = int(ls["payment_hold_hours"]), int(ls["free_cancel_hours"])
        min_payout, adult = int(pay["min_payout"]), int(pv["adult_age"])
        fees = {k: float(x) for k, x in pay["provider_fee_pct"].items()}
        retention = int(pv["identity_document_retention_days"])
    except (KeyError, TypeError, ValueError, AttributeError):
        raise DomainError("Structure des paramètres invalide.")
    if not (0 < approve <= 1 and 0 < reject <= 1) or not 1 <= attempts <= 50:
        raise DomainError("Seuils de confiance entre 0 et 1, tentatives entre 1 et 50.")
    if not weeks or any(w < 1 or w > int(ls["max_weeks"]) for w in weeks):
        raise DomainError("Durées d'abonnement entre 1 semaine et la durée maximale.")
    if not 1 <= hold <= 168 or not 0 <= free_cancel <= 168:
        raise DomainError("Délais hors limites (réservation 1–168 h, annulation 0–168 h).")
    if min_payout < 0 or any(f < 0 or f > 20 for f in fees.values()):
        raise DomainError("Retrait minimal positif, frais d'opérateur entre 0 et 20 %.")
    if not 15 <= adult <= 21 or not 1 <= retention <= 3650:
        raise DomainError("Âge de la majorité entre 15 et 21 ans, conservation entre 1 et 3 650 jours.")
    if data["classroom"].get("recording_enabled"):
        raise DomainError("L'enregistrement vidéo n'est pas proposé (§4.6) : laissez-le désactivé.")
    if v.get("blocking_severity") not in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
        raise DomainError("Gravité bloquante : LOW, MEDIUM, HIGH ou CRITICAL.")


def publish(actor, data, note):
    access.require(access.has_role(actor, "admin"), "Seul un administrateur publie des paramètres.")
    if not isinstance(data, dict):
        raise DomainError("Objet JSON attendu.")
    merged = copy.deepcopy(DEFAULTS)
    for k, v in data.items():
        if k in merged and isinstance(merged[k], dict) and isinstance(v, dict):
            merged[k].update(v)
        elif k in merged:
            merged[k] = v
    _validate(merged)
    if len((note or "").strip()) < 5:
        raise DomainError("Décrivez la modification.")
    for row in Session.scalars(select(SettingsVersion).where(SettingsVersion.active.is_(True))):
        row.active = False
    row = SettingsVersion(version=version_number() + 1, data=merged, note=note.strip()[:255], active=True,
                          created_by_id=actor.id)
    Session.add(row)
    Session.flush()
    audit(actor, "settings.published", "settings", row.id, after={"version": row.version}, reason=note)
    return row


def versions():
    return Session.scalars(select(SettingsVersion).order_by(SettingsVersion.version.desc()).limit(50)).all()
