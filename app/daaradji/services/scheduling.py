"""Calendrier (maquette + README §4.5, règle 7) : jours, horaires, disponibilités, conflits, génération des séances.

- Horaires proposés : séances de groupe (2 h) à 08:00, 10:00, 15:00, 17:00, 19:00 ; séances individuelles
  (1 h 30) à 08:00, 09:30, 11:00, 15:00, 16:30, 18:00, 19:30.
- Disponibilités de l'enseignant : grille jours × créneaux (08h-10h … 19h-21h). Une réservation doit tenir
  entièrement dans ses créneaux disponibles (règle 7).
- Conflits : un même enseignant ou un même apprenant ne peut pas avoir deux cours qui se chevauchent.
- Les heures saisies sont locales (Africa/Dakar) ; elles sont stockées en UTC naïf.
"""
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import current_app, has_app_context
from sqlalchemy import select

from ..db import Session
from ..models import AvailabilityRule, Enrollment, Lesson, LessonParticipant, TutorGroup
from ..utils import DomainError

DAYS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
DAYS_S = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]
SLOTS = [("08:00", "10:00"), ("10:00", "12:00"), ("15:00", "17:00"), ("17:00", "19:00"), ("19:00", "21:00")]
GROUP_TIMES = ["08:00", "10:00", "15:00", "17:00", "19:00"]
SOLO_TIMES = ["08:00", "09:30", "11:00", "15:00", "16:30", "18:00", "19:30"]
OPEN_STATUSES = ("requested", "awaiting_payment", "active")


def tz():
    name = current_app.config.get("TIMEZONE", "Africa/Dakar") if has_app_context() else "Africa/Dakar"
    return ZoneInfo(name)


def to_min(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def add_min(hhmm, minutes):
    t = to_min(hhmm) + minutes
    return f"{t // 60:02d}:{t % 60:02d}"


def slot_label(start, end):
    return f"{start[:2]}h-{end[:2]}h"


def days_label(days):
    return " · ".join(DAYS_S[d] for d in sorted(days or []))


def read_days(form, maximum, exact=None, key="days"):
    raw = form.getlist(key) if hasattr(form, "getlist") else (form.get(key) or [])
    days = []
    for d in raw:
        try:
            n = int(d)
        except (TypeError, ValueError):
            continue
        if 0 <= n <= 6 and n not in days:
            days.append(n)
    days.sort()
    if exact and len(days) != exact:
        raise DomainError(f"Choisissez exactement {exact} jour{'s' if exact > 1 else ''}.")
    if not days:
        raise DomainError("Choisissez au moins un jour.")
    if len(days) > maximum:
        raise DomainError(f"{maximum} jour{'s' if maximum > 1 else ''} au maximum.")
    return days


def read_time(value, allowed=None):
    v = (value or "").strip()
    if allowed is not None and v not in allowed:
        raise DomainError("Choisissez un horaire proposé.")
    try:
        h, m = v.split(":")
        h, m = int(h), int(m)
    except ValueError:
        raise DomainError("Horaire invalide.")
    if not (6 <= h <= 21 and m in (0, 15, 30, 45)):
        raise DomainError("Horaire invalide (entre 06:00 et 21:45, par quart d'heure).")
    return f"{h:02d}:{m:02d}"


def read_start(value, earliest=None):
    try:
        d = date.fromisoformat((value or "").strip())
    except ValueError:
        raise DomainError("Date de début invalide.")
    earliest = earliest or local_today()
    if d < earliest:
        raise DomainError("La date de début ne peut pas être passée.")
    if d > earliest + timedelta(days=120):
        raise DomainError("Date de début trop lointaine (120 jours au maximum).")
    return d


def local_today():
    return datetime.now(tz()).date()


def to_utc(d, hhmm):
    local = datetime.combine(d, dtime(*map(int, hhmm.split(":"))), tzinfo=tz())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def to_local(dt):
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(tz())


def occurrences(days, start, count):
    """``count`` dates à partir de ``start`` tombant sur les jours donnés (0 = lundi)."""
    out, d = [], start
    guard = 0
    while len(out) < count and guard < 3660:
        if d.weekday() in days:
            out.append(d)
        d += timedelta(days=1)
        guard += 1
    return out


# ------------------------------------------------------------------ disponibilités (règle 7)
def grid(tutor_id):
    """{weekday: {"08:00", …}} des créneaux disponibles."""
    out = {i: set() for i in range(7)}
    for r in Session.scalars(select(AvailabilityRule).where(AvailabilityRule.tutor_id == tutor_id)):
        out[r.weekday].add(r.start)
    return out


def has_availability(tutor_id):
    return bool(Session.scalar(select(AvailabilityRule.id).where(AvailabilityRule.tutor_id == tutor_id).limit(1)))


def set_grid(user, form):
    from . import access
    from .common import audit
    access.require_perm(user, "availability.manage")
    valid = {s for s, _ in SLOTS}
    wanted = set()
    for raw in (form.getlist("slots") if hasattr(form, "getlist") else form.get("slots") or []):
        try:
            day, start = raw.split("|", 1)
            day = int(day)
        except ValueError:
            continue
        if 0 <= day <= 6 and start in valid:
            wanted.add((day, start))
    ends = dict(SLOTS)
    current = {(r.weekday, r.start): r for r in Session.scalars(
        select(AvailabilityRule).where(AvailabilityRule.tutor_id == user.id))}
    for key, r in current.items():
        if key not in wanted:
            Session.delete(r)
    for day, start in wanted - set(current):
        Session.add(AvailabilityRule(tutor_id=user.id, weekday=day, start=start, end=ends[start]))
    Session.flush()
    audit(user, "availability.updated", "user", user.id, after={"slots": len(wanted)})
    return grid(user.id)


def fits_availability(tutor_id, days, hhmm, minutes):
    """Chaque séance doit tenir dans l'union des créneaux disponibles du jour."""
    g = grid(tutor_id)
    s, e = to_min(hhmm), to_min(hhmm) + minutes
    for d in days:
        spans = sorted((to_min(a), to_min(b)) for a, b in SLOTS if a in g[d])
        merged = []
        for a, b in spans:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        if not any(a <= s and e <= b for a, b in merged):
            return False, d
    return True, None


def require_availability(tutor_id, days, hhmm, minutes):
    if not has_availability(tutor_id):
        raise DomainError("Cet enseignant n'a pas encore publié ses disponibilités.")
    ok, day = fits_availability(tutor_id, days, hhmm, minutes)
    if not ok:
        raise DomainError(f"L'enseignant n'est pas disponible le {DAYS[day].lower()} de {hhmm} à "
                          f"{add_min(hhmm, minutes)}. Consultez ses disponibilités.")


# ------------------------------------------------------------------ conflits
def _patterns_tutor(tutor_id, exclude_enrollment=None, exclude_group=None):
    out = []
    for g in Session.scalars(select(TutorGroup).where(TutorGroup.tutor_id == tutor_id,
                                                      TutorGroup.status == "open")):
        if g.id != exclude_group:
            out.append({"days": g.days, "time": g.time, "minutes": g.minutes, "label": g.name})
    for e in Session.scalars(select(Enrollment).where(Enrollment.tutor_id == tutor_id, Enrollment.group_id.is_(None),
                                                      Enrollment.status.in_(OPEN_STATUSES))):
        if e.id != exclude_enrollment:
            out.append({"days": e.days, "time": e.time, "minutes": e.minutes,
                        "label": f"Cours avec {e.learner.public_name}"})
    return out


def _patterns_learner(learner_id, exclude_enrollment=None):
    from . import referentials
    out = []
    for e in Session.scalars(select(Enrollment).where(Enrollment.learner_id == learner_id,
                                                      Enrollment.status.in_(OPEN_STATUSES))):
        if e.id != exclude_enrollment and e.days and e.time:
            out.append({"days": e.days, "time": e.time, "minutes": e.minutes,
                        "label": referentials.subject_name(e.subject)})
    return out


def find_conflict(patterns, days, hhmm, minutes):
    s, e = to_min(hhmm), to_min(hhmm) + minutes
    for p in patterns:
        shared = [d for d in days if d in (p["days"] or [])]
        if not shared or not p["time"]:
            continue
        ps = to_min(p["time"])
        pe = ps + p["minutes"]
        if s < pe and ps < e:
            return f"{p['label']} ({DAYS[shared[0]]} {p['time']}–{add_min(p['time'], p['minutes'])})"
    return None


def check_conflicts(days, hhmm, minutes, tutor_id=None, learner_id=None, exclude_enrollment=None,
                    exclude_group=None):
    if tutor_id:
        c = find_conflict(_patterns_tutor(tutor_id, exclude_enrollment, exclude_group), days, hhmm, minutes)
        if c:
            raise DomainError(f"Conflit d'horaire pour l'enseignant : {c}.")
    if learner_id:
        c = find_conflict(_patterns_learner(learner_id, exclude_enrollment), days, hhmm, minutes)
        if c:
            raise DomainError(f"Conflit d'horaire avec : {c}.")


# ------------------------------------------------------------------ séances
def lessons_for_tutor(tutor_id, start, end):
    return Session.scalars(select(Lesson).where(Lesson.tutor_id == tutor_id, Lesson.start_at >= start,
                                                Lesson.start_at < end).order_by(Lesson.start_at)).all()


def lessons_for_learners(learner_ids, start, end):
    if not learner_ids:
        return []
    return Session.scalars(select(Lesson).join(LessonParticipant, LessonParticipant.lesson_id == Lesson.id).where(
        LessonParticipant.learner_id.in_(learner_ids), LessonParticipant.status == "active",
        Lesson.start_at >= start, Lesson.start_at < end).order_by(Lesson.start_at)).unique().all()


def week_bounds(day=None):
    d = day or local_today()
    monday = d - timedelta(days=d.weekday())
    return to_utc(monday, "00:00"), to_utc(monday + timedelta(days=7), "00:00"), monday
