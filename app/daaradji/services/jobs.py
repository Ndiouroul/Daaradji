"""Tâches planifiées (worker DARRAJII-XAMXAM).

À chaque tick : validations, emails, expiration des demandes et places non payées, paiements en attente
expirés, rappels de cours, relances des séances non clôturées, revenus libérés après le délai de contestation,
conversion des PDF en pages (classe virtuelle), relais de l'outbox, projection du graphe, comptabilisation.
Une fois par jour (verrou JobRun) : inscriptions terminées, purge des justificatifs d'identité échus, des
conversations IA, de la signalisation WebRTC et des journaux techniques, alertes de revue en retard.
"""
import logging
import os
import shutil
import subprocess
import tempfile
from datetime import timedelta

from sqlalchemy import delete, select

from ..db import Session
from ..models import ApiRequestLog, JobRun, Resource
from ..utils import utcnow
from . import assistant, classroom, courses, lessons, mailer, payments, profiles, validation
from .common import claim_job, finish_job, notify_many

log = logging.getLogger("daaradji.jobs")
PDF_MAX_PAGES = 60
PDF_TIMEOUT = 120


def _step(report, name, fn):
    try:
        report[name] = fn()
        Session.commit()
    except Exception:
        Session.rollback()
        log.exception("Tâche %s en échec", name)
        report[name] = "error"


def alert_overdue_reviews():
    late = validation.overdue_reviews()
    if late:
        from .trust import moderators
        notify_many(moderators(), "moderation", f"{len(late)} vérification(s) en attente au-delà du délai",
                    link="/admin/verifications", dedup_key=f"late-reviews:{utcnow():%Y%m%d}")
    return len(late)


# ------------------------------------------------------------------ conversion des PDF (classe virtuelle)
def enqueue_pdf(resource_id):
    """La conversion est faite par le worker (``convert_pdfs``) : rien de lourd dans la requête web."""
    r = Session.get(Resource, resource_id)
    if r:
        r.pages = []


def convert_pdfs(limit=3):
    """Pages PDF → PNG (pdftoppm, sans shell, délai et nombre de pages bornés) ; stockées en privé."""
    from . import storage
    exe = shutil.which("pdftoppm")
    if not exe:
        return "pdftoppm absent"
    rows = Session.scalars(select(Resource).where(Resource.mime == "application/pdf", Resource.file_key.is_not(None),
                                                  Resource.status == "published")).all()
    done = 0
    for r in rows:
        if r.pages or done >= limit:
            continue
        data = storage.get_bytes(r.file_key)
        if not data:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "in.pdf")
            with open(src, "wb") as fh:
                fh.write(data)
            try:
                subprocess.run([exe, "-png", "-r", "110", "-f", "1", "-l", str(PDF_MAX_PAGES), src,
                                os.path.join(tmp, "p")], check=True, timeout=PDF_TIMEOUT,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (subprocess.SubprocessError, OSError):
                log.warning("Conversion PDF impossible pour %s", r.id)
                r.pages = ["__error__"]
                continue
            keys = []
            for name in sorted(f for f in os.listdir(tmp) if f.startswith("p") and f.endswith(".png")):
                with open(os.path.join(tmp, name), "rb") as fh:
                    keys.append(storage.put_bytes(f"classroom/{r.id}/{name}", fh.read(), "image/png"))
            r.pages = keys
            done += 1
    return done


def tick():
    report = {}
    _step(report, "validations", validation.process_queue)
    _step(report, "mails", mailer.process_queue)
    _step(report, "bookings_expired", courses.expire_stale)
    _step(report, "payments_expired", payments.expire_pending)
    _step(report, "reminders", lessons.reminders)
    _step(report, "lessons_overdue", lessons.overdue_for_tutors)
    _step(report, "earnings_released", lessons.release_earnings)
    _step(report, "pdf_pages", convert_pdfs)
    try:
        from . import relay
        _step(report, "relay", relay.publish_pending)
    except ImportError:
        pass
    try:
        from . import graph
        _step(report, "graph", graph.sync)
    except ImportError:
        pass
    from . import platform
    _step(report, "backups", platform.scheduled)
    day = utcnow().date()
    run = claim_job("daily", f"daily:{day.isoformat()}")
    Session.commit()
    if run:
        daily = {}
        _step(daily, "enrollments_completed", courses.complete_finished)
        _step(daily, "documents_purged", profiles.purge_documents)
        _step(daily, "reviews_late", alert_overdue_reviews)
        _step(daily, "assistant_purged", assistant.purge)
        _step(daily, "signals_purged", classroom.purge_signals)
        _step(daily, "api_logs_purged", lambda: Session.execute(delete(ApiRequestLog).where(
            ApiRequestLog.created_at < utcnow() - timedelta(days=30))).rowcount)
        _step(daily, "accounting_backups", platform.check_accounting_backups)
        finish_job(run, **{k: str(v) for k, v in daily.items()})
        Session.commit()
        report["daily"] = daily
    try:
        from . import accounting_client
        report["accounting"] = accounting_client.sync()
    except Exception:
        Session.rollback()
        log.exception("Comptabilisation locale en échec")
    return report


def last_runs(limit=20):
    return Session.scalars(select(JobRun).order_by(JobRun.started_at.desc()).limit(limit)).all()
