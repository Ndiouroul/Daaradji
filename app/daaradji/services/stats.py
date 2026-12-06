"""Statistiques (README §9.4, §9.5, §9.6) : par enseignant / établissement et pour la plateforme.

Compteurs quotidiens incrémentés atomiquement ; aucune identité de visiteur conservée. Les indicateurs financiers
distinguent les formules (en ligne / en personne / groupe / programme) pour mesurer la rentabilité de chacune.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from ..db import Session
from ..models import (DailyStat, EarningEntry, Enrollment, Incident, Institution, Learner, Lesson, LessonParticipant,
                      Payment, Payout, Profile, Report, User, ValidationRequest)
from ..utils import money, utcnow

METRICS = {"profile_view": "Vues du profil", "contact": "Prises de contact", "favorite": "Ajouts en favori",
           "booking_request": "Demandes de réservation", "resource_download": "Téléchargements de ressources"}


def bump(owner_id, metric, subject_id="", n=1):
    day = utcnow().date()
    cond = (DailyStat.owner_id == owner_id, DailyStat.subject_id == subject_id, DailyStat.day == day,
            DailyStat.metric == metric)
    if Session.execute(update(DailyStat).where(*cond).values(value=DailyStat.value + n)).rowcount:
        return
    try:
        with Session.begin_nested():
            Session.add(DailyStat(owner_id=owner_id, subject_id=subject_id, day=day, metric=metric, value=n))
            Session.flush()
    except IntegrityError:
        Session.execute(update(DailyStat).where(*cond).values(value=DailyStat.value + n))


def tutor_overview(user, days=30):
    days = max(1, min(366, int(days)))
    since = utcnow() - timedelta(days=days)
    series = defaultdict(lambda: defaultdict(int))
    for row in Session.scalars(select(DailyStat).where(DailyStat.owner_id == user.id,
                                                       DailyStat.day >= since.date())):
        series[row.metric][row.day.isoformat()] += row.value
    lessons = Session.execute(select(Lesson.status, func.count()).where(
        Lesson.tutor_id == user.id, Lesson.start_at >= since).group_by(Lesson.status)).all()
    learners = Session.scalar(select(func.count(func.distinct(Enrollment.learner_id))).where(
        Enrollment.tutor_id == user.id, Enrollment.status.in_(("active", "completed")))) or 0
    earned = Session.scalar(select(func.coalesce(func.sum(EarningEntry.amount), 0)).where(
        EarningEntry.beneficiary_id == user.id, EarningEntry.kind == "lesson", EarningEntry.status != "void",
        EarningEntry.created_at >= since)) or 0
    by_formula = Session.execute(select(Lesson.formula_code, func.count()).where(
        Lesson.tutor_id == user.id, Lesson.status == "completed", Lesson.start_at >= since)
        .group_by(Lesson.formula_code)).all()
    return {"days": days, "series": {k: dict(v) for k, v in series.items()},
            "totals": {k: sum(v.values()) for k, v in series.items()}, "lessons": dict(lessons),
            "learners": learners, "earned": money(earned), "by_formula": dict(by_formula)}


def institution_overview(ins, days=30):
    since = utcnow() - timedelta(days=days)
    enrollments = Session.execute(select(Enrollment.status, func.count()).where(
        Enrollment.institution_id == ins.id).group_by(Enrollment.status)).all()
    revenue = Session.scalar(select(func.coalesce(func.sum(EarningEntry.amount), 0)).where(
        EarningEntry.institution_id == ins.id, EarningEntry.status != "void", EarningEntry.created_at >= since)) or 0
    return {"enrollments": dict(enrollments), "revenue": money(revenue)}


def platform(days=30):
    since = utcnow() - timedelta(days=days)

    def count(model, *cond):
        return Session.scalar(select(func.count()).select_from(model).where(*cond)) or 0

    paid = Session.execute(select(Payment.method, func.count(), func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.status.in_(("succeeded", "partially_refunded", "refunded")), Payment.confirmed_at >= since)
        .group_by(Payment.method)).all()
    commission_by_formula = defaultdict(Decimal)
    rows = Session.execute(select(Lesson.formula_code, LessonParticipant.unit_price, LessonParticipant.tutor_earn)
                           .join(LessonParticipant, LessonParticipant.lesson_id == Lesson.id)
                           .join(EarningEntry, EarningEntry.participant_id == LessonParticipant.id)
                           .where(EarningEntry.status != "void", EarningEntry.created_at >= since)).all()
    revenue_by_formula = defaultdict(Decimal)
    for code, price, earn in rows:
        commission_by_formula[code or "?"] += (price or 0) - (earn or 0)
        revenue_by_formula[code or "?"] += price or 0
    return {
        "users": count(User, User.state == "active"),
        "new_users": count(User, User.created_at >= since),
        "tutors_verified": count(Profile, Profile.verification_status == "approved"),
        "tutors_pending": count(Profile, Profile.verification_status.in_(("pending", "in_review"))),
        "learners": count(Learner, Learner.status == "active"),
        "minors": count(Learner, Learner.status == "active", Learner.is_minor.is_(True)),
        "institutions": count(Institution, Institution.status == "active"),
        "enrollments_active": count(Enrollment, Enrollment.status == "active"),
        "requests_open": count(Enrollment, Enrollment.status == "requested"),
        "lessons_done": count(Lesson, Lesson.status == "completed", Lesson.start_at >= since),
        "lessons_disputed": count(Lesson, Lesson.status == "disputed"),
        "payments": {m: {"count": n, "amount": money(a)} for m, n, a in paid},
        "collected": money(sum((a for _, _, a in paid), Decimal(0))),
        "commission_by_formula": {k: money(v) for k, v in commission_by_formula.items()},
        "revenue_by_formula": {k: money(v) for k, v in revenue_by_formula.items()},
        "payouts_pending": count(Payout, Payout.status.in_(("requested", "approved"))),
        "reports_open": count(Report, Report.status.in_(("open", "in_review"))),
        "incidents_open": count(Incident, Incident.status == "open"),
        "validations_waiting": count(ValidationRequest, ValidationRequest.status.notin_(("decided", "stale"))),
    }
