"""Séances (README §4.5, règles 8, 10, 12) : transitions de statut contrôlées et historisées, annulation d'une
séance (maquette « annuler cette séance »), compte rendu, présence, litiges, revenus des enseignants.

États : pending (en attente de paiement) → confirmed (payée) → in_progress → completed ; cancelled, postponed,
no_show (absence constatée), disputed (litige). Toute transition passe par ``_transition`` (règle 8).

Revenus : à la clôture d'une séance, chaque participation payée crée un revenu « en attente » pour
l'enseignant (ou l'établissement) ; il devient « disponible » après le délai de contestation
(``lessons.dispute_hours``). Une contestation gèle le revenu jusqu'à la décision de l'administration.
"""
from datetime import timedelta

from sqlalchemy import select

from ..db import Session, lock_row
from ..models import EarningEntry, Enrollment, Institution, Lesson, LessonEvent, LessonParticipant, Learner, User
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import access, learners as learners_svc, referentials, scheduling, settings as app_settings
from .common import audit, emit, notify_many

STATUS = {"pending": ("En attente de paiement", "warning"), "confirmed": ("Confirmée", "info"),
          "in_progress": ("En cours", "primary"), "completed": ("Terminée", "success"),
          "cancelled": ("Annulée", "danger"), "postponed": ("Reportée", "muted"),
          "no_show": ("Absence constatée", "danger"), "disputed": ("Litige", "danger")}
TRANSITIONS = {
    "pending": {"confirmed", "cancelled", "postponed"},
    "confirmed": {"pending", "in_progress", "completed", "cancelled", "postponed", "no_show"},
    "in_progress": {"completed", "no_show", "disputed"},
    "completed": {"disputed"},
    "no_show": {"disputed"},
    "disputed": {"completed", "cancelled"},
    "cancelled": set(),
    "postponed": set(),
}
CLOSED = ("completed", "cancelled", "postponed", "no_show")


def _cfg():
    return app_settings.current()["lessons"]


def _transition(les, to, actor=None, reason=""):
    if les.status == to:
        return les
    if to not in TRANSITIONS.get(les.status, set()):
        raise Conflict(f"Transition impossible : {STATUS[les.status][0]} → {STATUS[to][0]}.")
    Session.add(LessonEvent(lesson_id=les.id, from_status=les.status, to_status=to,
                            actor_id=getattr(actor, "id", None), reason=(reason or "")[:255]))
    les.status, les.status_reason = to, (reason or les.status_reason or "")[:255]
    if to in CLOSED or to == "disputed":
        les.room_open = False
    emit(f"lesson.{to}", les.id, number=les.number, tutor_id=les.tutor_id)
    return les


def active_parts(les):
    return [p for p in les.participants if p.status == "active"]


def refresh_status(les, actor=None, reason=""):
    """Statut d'une séance à venir selon ses participations : plus personne → annulée (ou reportée) ;
    au moins une participation payée → confirmée ; sinon en attente."""
    if les is None or les.status not in ("pending", "confirmed"):
        return les
    parts = active_parts(les)
    if not parts:
        moved = any(p.status == "moved" for p in les.participants)
        return _transition(les, "postponed" if moved else "cancelled", actor, reason or "Plus de participant")
    target = "confirmed" if any(p.paid for p in parts) else "pending"
    return _transition(les, target, actor, reason or ("Paiement confirmé" if target == "confirmed" else ""))


# ------------------------------------------------------------------ accès
def role_in(user, les):
    """'tutor' | 'family' | 'staff' | None — et les participations que la personne peut voir."""
    if not user or not les:
        return None
    if les.tutor_id == user.id:
        return "tutor"
    for p in les.participants:
        lr = Session.get(Learner, p.learner_id)
        if access.manages_learner(user, lr):
            return "family"
    if les.offering_id:
        from ..models import Offering
        from . import institutions
        o = Session.get(Offering, les.offering_id)
        if o and o.institution_id and institutions.member_role(user, Session.get(Institution, o.institution_id)):
            return "institution"
    if access.has_role(user, "admin", "moderator", "support"):
        return "staff"
    return None


def get(user, lesson_id):
    les = Session.get(Lesson, lesson_id or "")
    if not les or not role_in(user, les):
        raise NotFound("Séance introuvable.")
    return les


def my_parts(user, les):
    return [p for p in les.participants if access.manages_learner(user, Session.get(Learner, p.learner_id))]


# ------------------------------------------------------------------ déroulement
def start(tutor, lesson_id):
    les = Session.scalar(lock_row(select(Lesson).where(Lesson.id == (lesson_id or ""))))
    if not les or les.tutor_id != tutor.id:
        raise NotFound("Séance introuvable.")
    if les.status == "in_progress":
        les.room_open = True
        return les
    if les.status != "confirmed":
        raise Conflict("Seule une séance confirmée (payée) peut commencer.")
    now = utcnow()
    if now < les.start_at - timedelta(minutes=int(_cfg()["room_open_before_min"])):
        raise DomainError(f"La séance s'ouvre {_cfg()['room_open_before_min']} minutes avant son début.")
    if now > les.end_at + timedelta(minutes=int(_cfg()["room_close_after_min"])):
        raise DomainError("L'horaire de cette séance est dépassé : clôturez-la.")
    _transition(les, "in_progress", tutor, "Séance commencée")
    les.room_open = les.mode == "online"
    notify_many(_family_ids(les), "lesson", f"La séance de {referentials.subject_name(les.subject)} commence",
                link=f"/classe/{les.id}" if les.mode == "online" else f"/espace/seances/{les.id}")
    return les


def complete(tutor, lesson_id, form):
    """Clôture par l'enseignant (après le début) avec la présence de chaque apprenant ; revenus créés."""
    les = Session.scalar(lock_row(select(Lesson).where(Lesson.id == (lesson_id or ""))))
    if not les or les.tutor_id != tutor.id:
        raise NotFound("Séance introuvable.")
    if les.status not in ("confirmed", "in_progress"):
        raise Conflict("Cette séance ne peut pas être clôturée.")
    if utcnow() < les.start_at:
        raise DomainError("Une séance ne peut être déclarée réalisée avant son début.")
    parts = active_parts(les)
    present = 0
    for p in parts:
        att = form.get(f"attendance_{p.id}") or form.get("attendance") or "present"
        p.attendance = att if att in ("present", "absent", "excused") else "present"
        present += p.attendance == "present"
    target = "completed" if present or not parts else "no_show"
    _transition(les, target, tutor, "Séance réalisée" if target == "completed" else "Aucun apprenant présent")
    for p in parts:
        if p.paid and p.attendance != "excused":
            _earn(les, p, "Séance réalisée" if p.attendance == "present" else "Absence de l'apprenant")
    if form.get("summary"):
        write_report(tutor, les.id, form)
    notify_many(_family_ids(les), "lesson", f"Séance de {referentials.subject_name(les.subject)} terminée",
                "Le compte rendu est consultable dans votre espace.", link=f"/espace/seances/{les.id}")
    audit(tutor, f"lesson.{target}", "lesson", les.id, after={"present": present, "participants": len(parts)})
    return les


def _beneficiary(les):
    if les.offering_id:
        from ..models import Offering
        o = Session.get(Offering, les.offering_id)
        if o and o.institution_id:
            ins = Session.get(Institution, o.institution_id)
            return ins.owner_id, ins.id
    return les.tutor_id, None


def _earn(les, part, label):
    if Session.scalar(select(EarningEntry.id).where(EarningEntry.participant_id == part.id)):
        return None  # une seule fois par participation (idempotence)
    who, ins_id = _beneficiary(les)
    hold = int(_cfg()["dispute_hours"])
    entry = EarningEntry(beneficiary_id=who, institution_id=ins_id, kind="lesson", participant_id=part.id,
                         amount=part.tutor_earn, status="pending", available_at=les.end_at + timedelta(hours=hold),
                         label=f"{referentials.subject_name(les.subject)} — {les.number} ({label})")
    Session.add(entry)
    Session.flush()
    commission = part.unit_price - part.tutor_earn
    emit("lesson.earned", part.id, number=les.number, amount=part.unit_price, commission=commission,
         tutor_share=part.tutor_earn, dims={"scope_id": "platform", "party_id": who, "item_id": les.id,
                                            "category": les.formula_code})
    scope = f"ins:{ins_id}" if ins_id else f"user:{who}"
    emit("pro.lesson.earned", f"pro:{part.id}", number=les.number, amount=part.tutor_earn,
         dims={"scope_id": scope, "party_id": "daaradji", "item_id": les.id, "category": les.formula_code})
    return entry


def _reverse_earnings(les, reason):
    for p in les.participants:
        e = Session.scalar(select(EarningEntry).where(EarningEntry.participant_id == p.id))
        if not e or e.status == "void":
            continue
        if e.status == "available" and e.payout_id:
            # Déjà versé : écriture négative sur le solde de l'enseignant (régularisation suivie par la finance).
            Session.add(EarningEntry(beneficiary_id=e.beneficiary_id, institution_id=e.institution_id,
                                     kind="reversal", amount=-e.amount, status="available", available_at=utcnow(),
                                     label=f"Régularisation {les.number} : {reason}"[:160]))
        else:
            e.status = "void"
        commission = p.unit_price - p.tutor_earn
        emit("lesson.earning_reversed", f"rev:{p.id}", number=les.number, commission=commission,
             tutor_share=p.tutor_earn, dims={"scope_id": "platform", "party_id": e.beneficiary_id,
                                             "item_id": les.id, "category": les.formula_code})
        scope = f"ins:{e.institution_id}" if e.institution_id else f"user:{e.beneficiary_id}"
        emit("pro.lesson.reversed", f"prorev:{p.id}", number=les.number, amount=p.tutor_earn,
             dims={"scope_id": scope, "party_id": "daaradji", "item_id": les.id, "category": les.formula_code})


def release_earnings(now=None):
    """Tâche : revenus en attente devenus disponibles (délai de contestation écoulé, pas de litige)."""
    now = now or utcnow()
    n = 0
    for e in Session.scalars(select(EarningEntry).where(EarningEntry.status == "pending",
                                                        EarningEntry.available_at <= now)):
        part = Session.get(LessonParticipant, e.participant_id) if e.participant_id else None
        les = Session.get(Lesson, part.lesson_id) if part else None
        if les is not None and les.status == "disputed":
            continue
        e.status = "available"
        n += 1
    return n


# ------------------------------------------------------------------ annulations
def cancel_session(user, lesson_id, reason=""):
    """« Annuler cette séance ».
    - Famille, au moins ``free_cancel_hours`` avant : la séance est reportée à la fin de l'abonnement.
    - Famille, plus tard : annulation tardive, la séance est due (l'enseignant est rémunéré si elle est payée).
    - Enseignant : toujours reportée (séance ajoutée en fin d'abonnement pour chaque apprenant)."""
    les = Session.scalar(lock_row(select(Lesson).where(Lesson.id == (lesson_id or ""))))
    role = role_in(user, les)
    if not les or role not in ("tutor", "family"):
        raise NotFound("Séance introuvable.")
    if les.status not in ("pending", "confirmed"):
        raise Conflict("Cette séance ne peut plus être annulée.")
    now = utcnow()
    if les.start_at <= now:
        raise DomainError("La séance a déjà commencé.")
    reason = (reason or "").strip()[:200]
    late = les.start_at - now < timedelta(hours=int(_cfg()["free_cancel_hours"]))
    if role == "tutor":
        if len(reason) < 3:
            raise DomainError("Indiquez un motif aux familles.")
        parts = active_parts(les)
        for p in parts:
            _move(p, f"Report demandé par l'enseignant : {reason}")
        les.status_reason = reason
        refresh_status(les, user, f"Reportée par l'enseignant : {reason}")
        notify_many(_family_ids(les), "lesson", f"Séance du {_when(les)} reportée par l'enseignant",
                    f"{reason} — une séance est ajoutée en fin d'abonnement.", link="/espace/cours", email=True)
    else:
        parts = my_parts(user, les)
        parts = [p for p in parts if p.status == "active"]
        if not parts:
            raise NotFound("Séance introuvable.")
        for p in parts:
            if late:
                p.status = "cancelled"
                if p.paid:
                    _earn(les, p, "Annulation tardive")
            else:
                _move(p, "Annulée à temps par la famille")
        refresh_status(les, user, ("Annulation tardive" if late else "Annulée par la famille")
                       + (f" : {reason}" if reason else ""))
        notify_many([les.tutor_id], "lesson", f"Séance du {_when(les)} annulée par la famille",
                    "Annulation tardive : séance due." if late else "La séance est reportée en fin d'abonnement.",
                    link="/espace/cours")
    audit(user, "lesson.cancel_requested", "lesson", les.id, reason=reason,
          after={"by": role, "late": bool(late and role == "family")})
    return {"late": bool(late and role == "family"), "lesson": les}


def _move(part, reason):
    from . import courses
    e = Session.get(Enrollment, part.enrollment_id) if part.enrollment_id else None
    part.status = "moved"
    if e is None or e.status not in ("awaiting_payment", "active"):
        return None
    les, new = courses.append_session(e, reason)
    new.paid = part.paid
    refresh_status(les, None, reason)
    return new


def _when(les):
    d = scheduling.to_local(les.start_at)
    return f"{scheduling.DAYS[d.weekday()].lower()} {d.strftime('%d/%m à %H:%M')}"


def _family_ids(les):
    ids = []
    for p in les.participants:
        if p.status == "active":
            ids += learners_svc.contacts_for(Session.get(Learner, p.learner_id))
    return sorted(set(ids))


# ------------------------------------------------------------------ litiges
def dispute(user, lesson_id, reason):
    les = Session.scalar(lock_row(select(Lesson).where(Lesson.id == (lesson_id or ""))))
    if not les or role_in(user, les) != "family":
        raise NotFound("Séance introuvable.")
    if les.status not in ("completed", "no_show", "in_progress"):
        raise Conflict("Seule une séance réalisée ou déclarée peut être contestée.")
    if utcnow() > les.end_at + timedelta(hours=int(_cfg()["dispute_hours"])):
        raise DomainError("Le délai de contestation est dépassé.")
    reason = (reason or "").strip()[:255]
    if len(reason) < 10:
        raise DomainError("Décrivez le problème (10 caractères minimum).")
    _transition(les, "disputed", user, reason)
    from .profiles import _moderators
    notify_many([u.id for u in _moderators()] + [les.tutor_id], "dispute", f"Litige sur la séance {les.number}",
                reason, link="/admin/moderation?tab=disputes")
    audit(user, "lesson.disputed", "lesson", les.id, reason=reason)
    return les


def resolve_dispute(actor, lesson_id, outcome, note):
    """Décision : « completed » (séance due, revenus libérés), « replace » (séance offerte en fin
    d'abonnement, revenus annulés) ou « refund » (séance remboursée, revenus annulés)."""
    access.require(access.has_role(actor, "admin", "moderator", "support"), "Réservé à l'administration.")
    les = Session.scalar(lock_row(select(Lesson).where(Lesson.id == (lesson_id or ""))))
    if not les or les.status != "disputed":
        raise NotFound("Litige introuvable.")
    note = (note or "").strip()[:255]
    if len(note) < 5:
        raise DomainError("Motivez la décision.")
    if outcome == "completed":
        _transition(les, "completed", actor, f"Litige clos : {note}")
        for p in les.participants:
            e = Session.scalar(select(EarningEntry).where(EarningEntry.participant_id == p.id))
            if e and e.status == "pending":
                e.available_at = utcnow()
    elif outcome in ("replace", "refund"):
        _reverse_earnings(les, note)
        _transition(les, "cancelled", actor, f"Litige : {note}")
        from . import payments
        for p in les.participants:
            if p.status != "active" or not p.paid:
                continue
            e = Session.get(Enrollment, p.enrollment_id) if p.enrollment_id else None
            if outcome == "replace" and e and e.status in ("active", "awaiting_payment"):
                _move(p, f"Séance remplacée après litige : {note}")
            elif e:
                p.status = "cancelled"
                payments.request_refund(actor, e, 1, f"Litige {les.number} : {note}", auto=True)
    else:
        raise DomainError("Décision inconnue.")
    notify_many(_family_ids(les) + [les.tutor_id], "dispute", f"Litige {les.number} : décision rendue", note,
                link=f"/espace/seances/{les.id}")
    audit(actor, f"lesson.dispute_{outcome}", "lesson", les.id, reason=note)
    return les


def disputes():
    return Session.scalars(select(Lesson).where(Lesson.status == "disputed").order_by(Lesson.updated_at)).all()


# ------------------------------------------------------------------ compte rendu (§4.5) et présence
def write_report(tutor, lesson_id, form):
    les = Session.get(Lesson, lesson_id or "")
    if not les or les.tutor_id != tutor.id:
        raise NotFound("Séance introuvable.")
    if les.status not in ("in_progress", "completed", "no_show"):
        raise Conflict("Le compte rendu se rédige pendant ou après la séance.")
    summary = (form.get("summary") or "").strip()[:4000]
    if len(summary) < 10:
        raise DomainError("Résumé de la séance requis (notions travaillées).")
    from . import curriculum
    allowed = {sid for sid, _ in curriculum.skill_options(les.subject, les.class_code)}
    skills = [s for s in (form.getlist("skills") if hasattr(form, "getlist") else []) if s in allowed][:20]
    previous = dict(les.report or {})
    history = list(previous.pop("history", []))[-9:]
    if previous:
        history.append(previous)
    les.report = {"summary": summary, "homework": (form.get("homework") or "").strip()[:2000],
                  "observations": (form.get("observations") or "").strip()[:2000],
                  "difficulties": (form.get("difficulties") or "").strip()[:2000],
                  "next_steps": (form.get("next_steps") or "").strip()[:2000], "skills": skills,
                  "at": utcnow().isoformat(), "history": history}
    les.report_at = utcnow()
    notify_many(_family_ids(les), "lesson", f"Compte rendu disponible — {referentials.subject_name(les.subject)}",
                summary[:180], link=f"/espace/seances/{les.id}")
    emit("lesson.report_written", les.id, number=les.number, skills=skills)
    audit(tutor, "lesson.report", "lesson", les.id)
    return les


# ------------------------------------------------------------------ calendrier
def calendar(user, start, end, learner_ids=None):
    """Séances visibles par la personne entre deux instants (UTC)."""
    if user.is_tutor:
        rows = scheduling.lessons_for_tutor(user.id, start, end)
    else:
        ids = learner_ids if learner_ids is not None else [lr.id for lr in learners_svc.of(user)]
        rows = scheduling.lessons_for_learners(ids, start, end)
    return rows


def upcoming(user, days=14, limit=None):
    now = utcnow()
    rows = [r for r in calendar(user, now - timedelta(hours=3), now + timedelta(days=days))
            if r.status in ("pending", "confirmed", "in_progress")]
    return rows[:limit] if limit else rows


def history(user, learner_id=None, limit=200):
    now = utcnow()
    if user.is_tutor:
        q = select(Lesson).where(Lesson.tutor_id == user.id, Lesson.start_at < now)
        return Session.scalars(q.order_by(Lesson.start_at.desc()).limit(limit)).all()
    ids = [learner_id] if learner_id else [lr.id for lr in learners_svc.of(user)]
    return list(reversed(scheduling.lessons_for_learners(ids, now - timedelta(days=3650), now)))[:limit]


def events(les):
    return Session.scalars(select(LessonEvent).where(LessonEvent.lesson_id == les.id)
                           .order_by(LessonEvent.created_at)).all()


def overdue_for_tutors(now=None):
    """Tâche : relance des enseignants dont des séances passées ne sont pas clôturées (aucun paiement automatique)."""
    now = now or utcnow()
    limit = now - timedelta(hours=int(_cfg()["auto_complete_after_hours"]))
    rows = Session.scalars(select(Lesson).where(Lesson.status.in_(("confirmed", "in_progress")),
                                                Lesson.end_at < limit)).all()
    from .common import notify
    for les in rows:
        notify(les.tutor_id, "lesson", f"Séance {les.number} à clôturer",
               "Indiquez si elle a eu lieu et rédigez le compte rendu.", link=f"/enseignant/seances/{les.id}",
               dedup_key=f"overdue:{les.id}:{now.date()}")
    # Séances jamais payées dont l'horaire est passé : annulées.
    for les in Session.scalars(select(Lesson).where(Lesson.status == "pending", Lesson.start_at < now)):
        for p in active_parts(les):
            p.status = "cancelled"
        refresh_status(les, None, "Non payée avant la séance")
    return len(rows)


def reminders(now=None):
    """Tâche : rappels avant les séances confirmées (``lessons.reminder_hours``)."""
    now = now or utcnow()
    from .common import notify
    n = 0
    for h in _cfg()["reminder_hours"]:
        window_end = now + timedelta(hours=int(h))
        for les in Session.scalars(select(Lesson).where(Lesson.status == "confirmed", Lesson.start_at > now,
                                                        Lesson.start_at <= window_end)):
            for uid in _family_ids(les) + [les.tutor_id]:
                notify(uid, "reminder", f"Rappel : {referentials.subject_name(les.subject)} le {_when(les)}",
                       link=f"/espace/seances/{les.id}", dedup_key=f"rem:{les.id}:{h}:{uid}")
                n += 1
    return n


def place_for(viewer, les):
    """Adresse d'un cours à domicile : l'enseignant ne la voit qu'une fois au moins une participation payée
    (politique de transport, ADR 0001) ; la famille la voit toujours."""
    if les.mode != "inperson" or not les.place:
        return les.place or ""
    if viewer and viewer.id == les.tutor_id and not any(p.paid for p in les.participants if p.status == "active"):
        return "Adresse communiquée après le paiement"
    return les.place


def tutor_user(les):
    return Session.get(User, les.tutor_id)

