from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import g, has_request_context, url_for
from markupsafe import Markup, escape
from sqlalchemy import func, select

from ..utils import fcfa, fmt_phone, mask_phone, utcnow

STATUS_MAPS = {}


def _status_maps():
    if not STATUS_MAPS:
        from ..services import courses, lessons, payments
        STATUS_MAPS.update({"enrollment": courses.STATUS, "lesson": lessons.STATUS, "payment": payments.STATUS,
                            "payout": payments.PAYOUT_STATUS})
    return STATUS_MAPS


GENERIC = {
    "active": ("Actif", "success"), "email_pending": ("Email à vérifier", "warning"),
    "profile_incomplete": ("Profil incomplet", "warning"), "suspended": ("Suspendu", "danger"),
    "deactivated": ("Désactivé", "muted"), "draft": ("Brouillon", "muted"), "published": ("Publié", "success"),
    "hidden": ("Masqué", "muted"), "archived": ("Archivé", "muted"), "pending": ("En attente", "warning"),
    "in_review": ("En vérification", "warning"), "approved": ("Vérifié", "success"), "rejected": ("Refusé", "danger"),
    "none": ("Non soumis", "muted"), "open": ("Ouvert", "info"), "closed": ("Fermé", "muted"),
    "full": ("Complet", "muted"), "resolved": ("Résolu", "success"), "dismissed": ("Classé", "muted"),
    "invited": ("Invité", "warning"), "revoked": ("Révoqué", "muted"), "accepted": ("Accepté", "success"),
    "declined": ("Refusé", "muted"), "assigned": ("À faire", "warning"), "in_progress": ("En cours", "info"),
    "submitted": ("Rendu", "info"), "graded": ("Corrigé", "success"), "to_grade": ("À corriger", "warning"),
    "done": ("Fait", "success"), "todo": ("À faire", "muted"), "reached": ("Atteint", "success"),
    "abandoned": ("Abandonné", "muted"), "requested": ("Demandé", "warning"), "decided": ("Décidée", "success"),
    "running": ("En cours", "info"), "available": ("Disponible", "success"), "void": ("Annulé", "muted"),
    "paid": ("Versé", "success"), "pending_gpu": ("Analyse en cours", "warning"),
    "analysis_completed": ("Analyse terminée", "info"), "gpu_unavailable": ("Y-GPU indisponible", "danger"),
    "dead_letter": ("En erreur", "danger"), "stale": ("Version dépassée", "muted"), "sent": ("Envoyée", "info"),
}


def register(app):
    tz = ZoneInfo(app.config.get("TIMEZONE", "Africa/Dakar"))

    @app.template_filter("fcfa")
    def _fcfa(value):
        return fcfa(value or 0)

    @app.template_filter("dt")
    def _dt(value, fmt="%d/%m/%Y %H:%M"):
        if not value:
            return "—"
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return value
        if isinstance(value, datetime):
            zone = tz
            if has_request_context() and getattr(g, "tz", None):
                try:
                    zone = ZoneInfo(g.tz)  # fuseau préféré de l'utilisateur (readme_cons §33)
                except Exception:
                    zone = tz
            value = value.replace(tzinfo=ZoneInfo("UTC")).astimezone(zone) if value.tzinfo is None \
                else value.astimezone(zone)
        elif not isinstance(value, date):
            return str(value)
        return value.strftime(fmt)

    @app.template_filter("media")
    def _media(key):
        return url_for("public.media", key=key) if key else ""

    @app.template_filter("nl2br")
    def _nl2br(text):
        return Markup("<br>".join(escape(text or "").split("\n")))

    @app.template_filter("pct")
    def _pct(value):
        return "—" if value is None else f"{float(value):.0f} %"

    @app.template_filter("initials")
    def _initials(name):
        parts = [p for p in (name or "?").replace("-", " ").split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    @app.template_filter("phone")
    def _phone(value):
        return fmt_phone(value) if value else "—"

    @app.template_filter("masked")
    def _masked(value):
        return mask_phone(value) if value else "—"

    @app.template_filter("subject")
    def _subject(code):
        from ..services import referentials
        return referentials.subject_name(code)

    @app.template_filter("subject_icon")
    def _subject_icon(code):
        from ..services import referentials
        return referentials.subject_map().get(code, {}).get("icon", "📘")

    @app.template_filter("cls")
    def _cls(code):
        from ..services import curriculum
        info = curriculum.class_info(code)
        return info["short"] if info else (code or "—")

    @app.template_filter("cycle")
    def _cycle(code):
        from ..services import curriculum
        return curriculum.CYCLES.get(code, (code or "—",))[0]

    @app.template_filter("days")
    def _days(days):
        from ..services import scheduling
        return scheduling.days_label(days or [])

    @app.template_filter("formula")
    def _formula(code):
        from ..services import referentials
        try:
            return referentials.formula(code, active_only=False).label
        except Exception:
            return code or "—"

    @app.context_processor
    def inject():
        from ..db import Session
        from ..models import Notification
        from ..services import access

        user = getattr(g, "user", None)
        unread = unread_messages = 0
        if user:
            unread = Session.scalar(select(func.count()).select_from(Notification).where(
                Notification.user_id == user.id, Notification.read_at.is_(None))) or 0
            if user.state == "active":
                from ..services import messaging
                unread_messages = messaging.unread_total(user)
        roles = access.role_names(user) if user else set()

        def status(kind, value):
            label, tone = _status_maps().get(kind, {}).get(value) or GENERIC.get(value) or (value or "—", "muted")
            return Markup('<span class="badge {}">{}</span>').format(tone, label)

        theme = ((user.preferences or {}).get("theme") if user else None) or "auto"
        from ..services import referentials, trust
        return {"current_user": user, "unread_notifications": unread, "unread_messages": unread_messages,
                "now": utcnow(), "user_roles": roles, "is_staff": bool(roles), "ROLES": access.ROLES,
                "ACCOUNT_ROLES": access.ACCOUNT_ROLES, "has_any": lambda *names: bool(roles & set(names)),
                "can": lambda perm: bool(user and access.can(user, perm)), "status": status, "theme": theme,
                "report_reasons": lambda: referentials.mapping("report_reason"), "author_label": trust.author_label}
