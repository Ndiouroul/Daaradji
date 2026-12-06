"""Groupes, réservations et inscriptions (maquette + README §4.2, §7.2, règles 3, 6, 7).

Parcours :
- cours individuel (en personne ou en ligne) : la famille DEMANDE (formule, matière, 3 jours, horaire, date de
  début, 4 / 8 / 12 semaines) → l'enseignant ACCEPTE ou REFUSE (délai : ``lessons.request_ttl_hours``) →
  la famille PAIE (tout ou partie des semaines) → les séances payées sont confirmées ;
- groupe (5 élèves max.) : la famille rejoint un groupe ouvert → place réservée ``payment_hold_hours`` en
  attente de paiement → paiement ;
- programme d'établissement : inscription → paiement du prix total.

Les montants (prix par séance, part de l'enseignant) sont figés sur l'inscription au moment de la demande ;
le navigateur ne fournit jamais de montant. Un enseignant doit être vérifié (règle 6) et la réservation doit
respecter ses disponibilités (règle 7) et ne créer aucun conflit d'horaire (enseignant et apprenant).
"""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select

from ..db import Session, lock_row
from ..models import Enrollment, Lesson, LessonEvent, LessonParticipant, Learner, Offering, TutorGroup, User
from ..utils import Conflict, DomainError, Forbidden, NotFound, utcnow
from . import access, curriculum, learners as learners_svc, profiles, referentials, scheduling
from . import settings as app_settings
from .common import audit, emit, next_number, notify, notify_many

STATUS = {"requested": ("Demande envoyée", "info"), "awaiting_payment": ("En attente de paiement", "warning"),
          "active": ("En cours", "success"), "completed": ("Terminé", "muted"), "cancelled": ("Annulé", "danger"),
          "rejected": ("Refusé", "danger"), "expired": ("Expiré", "muted")}
SEAT_STATUSES = ("awaiting_payment", "active")


def _cfg():
    return app_settings.current()["lessons"]


def _weeks(value):
    try:
        w = int(value)
    except (TypeError, ValueError):
        raise DomainError("Durée invalide.")
    if w not in _cfg()["weeks_choices"]:
        raise DomainError("Choisissez une durée proposée (" + ", ".join(f"{x} semaines" for x in _cfg()["weeks_choices"])
                          + ").")
    return w


def _money(x):
    return Decimal(x).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _require_teacher(tutor):
    if not profiles.is_verified(tutor):
        raise DomainError("Cet enseignant n'est pas (ou plus) vérifié : il ne peut pas proposer de cours payants.")


# ------------------------------------------------------------------ groupes (enseignant)
def tutor_groups(tutor_id, statuses=("open",)):
    return Session.scalars(select(TutorGroup).where(TutorGroup.tutor_id == tutor_id, TutorGroup.status.in_(statuses))
                           .order_by(TutorGroup.created_at)).all()


def seats_taken(group, now=None):
    now = now or utcnow()
    return Session.scalar(select(func.count()).select_from(Enrollment).where(
        Enrollment.group_id == group.id,
        (Enrollment.status == "active") | ((Enrollment.status == "awaiting_payment") & (Enrollment.hold_until > now)))) or 0


def group_members(group):
    return Session.scalars(select(Enrollment).where(Enrollment.group_id == group.id,
                                                    Enrollment.status.in_(SEAT_STATUSES))).all()


def _group_limit(user):
    from . import payments
    plan = payments.active_plan(user)
    return plan.max_groups if plan else 3


def save_group(user, form, group_id=None):
    """Création / modification d'un groupe. Jours, horaire et lieu ne changent plus une fois des inscrits."""
    access.require_perm(user, "teach")
    _require_teacher(user)
    f = referentials.formula(form.get("formula_code") or "group")
    if f.kind != "group":
        raise DomainError("Formule de groupe attendue.")
    p = user.profile
    subject = form.get("subject") or ""
    class_code = form.get("class_code") or ""
    info = curriculum.class_info(class_code)
    if not info:
        raise DomainError("Choisissez la classe du groupe.")
    if subject not in (p.subjects or []):
        raise DomainError("Vous ne pouvez créer un groupe que dans vos matières.")
    if subject not in {s.code for s in referentials.subjects(info["cycle"])}:
        raise DomainError("Cette matière n'est pas enseignée dans cette classe.")
    if info["cycle"] not in (p.cycles or []):
        raise DomainError("Ce niveau ne fait pas partie de vos niveaux enseignés.")
    days = scheduling.read_days(form, f.per_week, exact=f.per_week)
    hhmm = scheduling.read_time(form.get("time"), scheduling.GROUP_TIMES)
    mode = "inperson" if form.get("mode") == "inperson" else "online"
    if f.delivery in ("online", "inperson") and mode != f.delivery:
        raise DomainError("Mode incompatible avec la formule.")
    commune, dept, place = "", "", ""
    if mode == "inperson":
        commune = form.get("commune") or ""
        dept = referentials.find_departement(p.region, commune)
        if not dept or dept not in (p.zones or []):
            raise DomainError("Choisissez une commune de vos zones de déplacement.")
        place = (form.get("place") or "").strip()[:160]
        if len(place) < 3:
            raise DomainError("Précisez le lieu du cours (communiqué aux seuls inscrits).")
    g = None
    if group_id:
        g = Session.get(TutorGroup, group_id)
        if not g or g.tutor_id != user.id or g.status == "archived":
            raise NotFound("Groupe introuvable.")
        if group_members(g) and (g.days != days or g.time != hhmm or g.mode != mode or g.commune != commune):
            raise Conflict("Des élèves sont inscrits : les jours, l'horaire et le lieu ne se modifient plus.")
    else:
        limit = _group_limit(user)
        if limit is not None and len(tutor_groups(user.id)) >= limit:
            raise DomainError(f"Votre abonnement permet {limit} groupes ouverts. Passez à l'abonnement Pro pour plus.")
    scheduling.require_availability(user.id, days, hhmm, f.minutes)
    scheduling.check_conflicts(days, hhmm, f.minutes, tutor_id=user.id, exclude_group=getattr(g, "id", None))
    name = (form.get("name") or "").strip()[:120] or \
        f"{referentials.subject_name(subject)} {info['short']} — {scheduling.days_label(days)} {hhmm}"
    if g is None:
        g = TutorGroup(tutor_id=user.id, subject=subject, time=hhmm, name=name)
        Session.add(g)
    g.name, g.formula_code, g.subject, g.cycle, g.class_code = name, f.code, subject, info["cycle"], class_code
    g.days, g.time, g.minutes, g.mode, g.capacity = days, hhmm, f.minutes, mode, f.max_learners
    g.region, g.departement, g.commune, g.place = (p.region if mode == "inperson" else ""), dept, commune, place
    Session.flush()
    audit(user, "group.saved", "group", g.id, after={"subject": subject, "class": class_code, "days": days})
    emit("group.saved", g.id, tutor_id=user.id, subject=subject, class_code=class_code)
    return g


def close_group(user, group_id):
    g = Session.get(TutorGroup, group_id or "")
    if not g or g.tutor_id != user.id:
        raise NotFound("Groupe introuvable.")
    if Session.scalar(select(Enrollment.id).where(Enrollment.group_id == g.id, Enrollment.status == "active")):
        g.status = "closed"  # plus de nouvelles inscriptions ; les inscrits terminent leurs séances
    else:
        g.status = "archived"
    audit(user, "group.closed", "group", g.id)
    return g


def open_groups(cycle=None, class_code=None, subject=None, region=None):
    q = select(TutorGroup).where(TutorGroup.status == "open")
    if class_code:
        q = q.where(TutorGroup.class_code == class_code)
    elif cycle:
        q = q.where(TutorGroup.cycle == cycle)
    if subject:
        q = q.where(TutorGroup.subject == subject)
    rows = Session.scalars(q.order_by(TutorGroup.created_at.desc())).all()
    out = []
    for g in rows:
        tutor = Session.get(User, g.tutor_id)
        if not profiles.is_listed(tutor):
            continue
        if region and g.mode == "inperson" and g.region != region:
            continue
        out.append(g)
    return out


# ------------------------------------------------------------------ inscriptions
def _learner_for(user, learner_id):
    lr = learners_svc.get(user, learner_id, manage=True) if learner_id else learners_svc.default_for(user)
    if not lr:
        raise DomainError("Ajoutez d'abord l'enfant concerné.")
    learners_svc.require_act(user, lr)
    return lr


def _payer_for(user, lr):
    """Le payeur est le responsable légal si l'apprenant est mineur, sinon la personne qui réserve."""
    if lr.is_minor and lr.guardian_id:
        return lr.guardian_id
    return user.id


def _idem(key):
    key = (key or "").strip()[:80]
    if key:
        existing = Session.scalar(select(Enrollment).where(Enrollment.idempotency_key == key))
        if existing:
            return key, existing
    return key or None, None


def request_private(user, tutor_id, form):
    """Demande de cours individuel ; montants figés, enseignant notifié."""
    access.require_perm(user, "lessons.book")
    key, existing = _idem(form.get("idempotency_key"))
    if existing:
        if existing.payer_id != user.id and existing.learner.user_id != user.id:
            raise Conflict("Clé d'idempotence déjà utilisée.")
        return existing
    lr = _learner_for(user, form.get("learner_id"))
    tutor = Session.get(User, tutor_id or "")
    if not profiles.is_listed(tutor):
        raise NotFound("Enseignant introuvable.")
    if tutor.id == user.id:
        raise DomainError("Vous ne pouvez pas réserver vos propres cours.")
    f = referentials.formula(form.get("formula_code"))
    if f.kind != "individual" or f.code not in (tutor.profile.formulas or []):
        raise DomainError("Cet enseignant ne propose pas cette formule.")
    subject = form.get("subject") or ""
    if subject not in (tutor.profile.subjects or []):
        raise DomainError("Cet enseignant n'enseigne pas cette matière.")
    if lr.cycle and subject not in {s.code for s in referentials.subjects(lr.cycle)}:
        raise DomainError("Matière non enseignée dans la classe de l'apprenant.")
    if lr.cycle and lr.cycle not in (tutor.profile.cycles or []):
        raise DomainError("Cet enseignant n'intervient pas à ce niveau.")
    address = ""
    if f.delivery == "inperson":
        if not referentials.covers(tutor.profile, referentials.loc_of(lr)):
            raise DomainError(f"{tutor.profile.public.get('display_name', 'Cet enseignant')} ne se déplace pas à "
                              f"{lr.commune or 'votre commune'}. Choisissez le cours en ligne ou un enseignant plus proche.")
        address = (form.get("address") or "").strip()[:255]
        if len(address) < 5:
            raise DomainError("Indiquez l'adresse du cours (quartier, rue, repère).")
    days = scheduling.read_days(form, f.per_week, exact=f.per_week)
    hhmm = scheduling.read_time(form.get("time"), scheduling.SOLO_TIMES)
    start = scheduling.read_start(form.get("start_date"))
    weeks = _weeks(form.get("weeks"))
    scheduling.require_availability(tutor.id, days, hhmm, f.minutes)
    scheduling.check_conflicts(days, hhmm, f.minutes, tutor_id=tutor.id, learner_id=lr.id)
    total = weeks * f.per_week
    e = Enrollment(number=next_number("INS"), learner_id=lr.id, payer_id=_payer_for(user, lr), tutor_id=tutor.id,
                   formula_code=f.code, subject=subject, class_code=lr.class_code,
                   objective=(form.get("objective") or lr.need_note or "")[:255], days=days, time=hhmm,
                   minutes=f.minutes, mode=f.delivery, address=address, start_date=start, weeks=weeks,
                   sessions_total=total, unit_price=f.price, unit_tutor_earn=f.tutor_earn,
                   total_amount=_money(f.price * total), status="requested", idempotency_key=key,
                   hold_until=utcnow() + timedelta(hours=int(_cfg()["request_ttl_hours"])))
    Session.add(e)
    Session.flush()
    notify(tutor.id, "booking", f"Nouvelle demande de cours : {referentials.subject_name(subject)} "
           f"({lr.public_name}, {curriculum.class_info(lr.class_code)['short'] if lr.class_code else ''})",
           f"{scheduling.days_label(days)} à {hhmm}, {weeks} semaines.", link="/enseignant/demandes",
           email=True)
    audit(user, "booking.created", "enrollment", e.id, after={"tutor": tutor.id, "total": str(e.total_amount)})
    emit("booking.created", e.id, number=e.number, tutor_id=tutor.id, learner_id=lr.id, formula=f.code,
         subject=subject, amount=e.total_amount)
    return e


def answer_request(tutor, enrollment_id, accept, reason=""):
    """L'enseignant accepte (séances créées « en attente » de paiement) ou refuse la demande."""
    access.require_perm(tutor, "teach")
    e = Session.scalar(lock_row(select(Enrollment).where(Enrollment.id == (enrollment_id or ""))))
    if not e or e.tutor_id != tutor.id:
        raise NotFound("Demande introuvable.")
    if e.status != "requested":
        raise Conflict("Cette demande a déjà été traitée.")
    if e.hold_until and e.hold_until < utcnow():
        e.status = "expired"
        raise Conflict("Cette demande a expiré.")
    if accept:
        _require_teacher(tutor)
        if e.start_date < scheduling.local_today():
            raise DomainError("La date de début est passée : demandez à la famille de refaire sa demande.")
        scheduling.check_conflicts(e.days, e.time, e.minutes, tutor_id=tutor.id, exclude_enrollment=e.id)
        e.status, e.accepted_at = "awaiting_payment", utcnow()
        e.hold_until = utcnow() + timedelta(hours=int(_cfg()["payment_hold_hours"]))
        generate_lessons(e)
        msg = "Demande acceptée : vous pouvez payer pour confirmer les séances."
    else:
        reason = (reason or "").strip()[:255]
        if len(reason) < 3:
            raise DomainError("Indiquez un motif (créneau, niveau…).")
        e.status, e.status_reason = "rejected", reason
        msg = f"Demande refusée : {reason}"
    notify_many(learners_svc.contacts_for(e.learner) + [e.payer_id], "booking", msg,
                link=f"/espace/cours/{e.id}", email=True)
    audit(tutor, f"booking.{'accepted' if accept else 'rejected'}", "enrollment", e.id, reason=reason)
    emit(f"booking.{'accepted' if accept else 'rejected'}", e.id, number=e.number, tutor_id=tutor.id)
    return e


def join_group(user, group_id, form):
    """Rejoindre un groupe : place réservée en attente de paiement (``payment_hold_hours``)."""
    access.require_perm(user, "lessons.book")
    key, existing = _idem(form.get("idempotency_key"))
    if existing:
        return existing
    lr = _learner_for(user, form.get("learner_id"))
    g = Session.scalar(lock_row(select(TutorGroup).where(TutorGroup.id == (group_id or ""))))
    if not g or g.status != "open":
        raise NotFound("Groupe introuvable ou complet.")
    tutor = Session.get(User, g.tutor_id)
    _require_teacher(tutor)
    if tutor.id == user.id:
        raise DomainError("Vous animez ce groupe.")
    if lr.class_code and g.class_code and lr.class_code != g.class_code:
        raise DomainError("Ce groupe est destiné à une autre classe.")
    if Session.scalar(select(Enrollment.id).where(Enrollment.group_id == g.id, Enrollment.learner_id == lr.id,
                                                  Enrollment.status.in_(SEAT_STATUSES))):
        raise Conflict("Cet apprenant est déjà inscrit dans ce groupe.")
    if seats_taken(g) >= g.capacity:
        raise Conflict("Ce groupe est complet.")
    if g.mode == "inperson" and lr.region != g.region:
        raise DomainError("Ce groupe se réunit en personne dans une autre région.")
    scheduling.check_conflicts(g.days, g.time, g.minutes, learner_id=lr.id)
    f = referentials.formula(g.formula_code, active_only=False)
    start = scheduling.read_start(form.get("start_date") or scheduling.local_today().isoformat())
    weeks = _weeks(form.get("weeks"))
    total = weeks * len(g.days)
    e = Enrollment(number=next_number("INS"), learner_id=lr.id, payer_id=_payer_for(user, lr), tutor_id=tutor.id,
                   group_id=g.id, formula_code=f.code, subject=g.subject, class_code=g.class_code,
                   objective=lr.need_note[:255], days=list(g.days), time=g.time, minutes=g.minutes, mode=g.mode,
                   start_date=start, weeks=weeks, sessions_total=total, unit_price=f.price,
                   unit_tutor_earn=f.tutor_earn, total_amount=_money(f.price * total), status="awaiting_payment",
                   accepted_at=utcnow(), idempotency_key=key,
                   hold_until=utcnow() + timedelta(hours=int(_cfg()["payment_hold_hours"])))
    Session.add(e)
    Session.flush()
    generate_lessons(e)
    notify(tutor.id, "booking", f"{lr.public_name} rejoint « {g.name} »", "Place réservée en attente de paiement.",
           link=f"/enseignant/groupes/{g.id}")
    audit(user, "booking.created", "enrollment", e.id, after={"group": g.id})
    emit("booking.created", e.id, number=e.number, tutor_id=tutor.id, learner_id=lr.id, formula=f.code,
         group_id=g.id, amount=e.total_amount)
    return e


def enroll_offering(user, offering_id, form):
    """Inscription à un programme / une formation d'établissement : prix total, paiement en une fois."""
    access.require_perm(user, "lessons.book")
    key, existing = _idem(form.get("idempotency_key"))
    if existing:
        return existing
    lr = _learner_for(user, form.get("learner_id"))
    o = Session.scalar(lock_row(select(Offering).where(Offering.id == (offering_id or ""))))
    if not o or o.status != "published":
        raise NotFound("Programme introuvable.")
    from . import institutions
    if institutions.enrolled_count(o) >= o.capacity:
        raise Conflict("Ce programme est complet.")
    if Session.scalar(select(Enrollment.id).where(Enrollment.offering_id == o.id, Enrollment.learner_id == lr.id,
                                                  Enrollment.status.in_(SEAT_STATUSES))):
        raise Conflict("Cet apprenant est déjà inscrit.")
    if not o.start_date or o.start_date < scheduling.local_today():
        raise DomainError("Les inscriptions à ce programme sont closes.")
    if not o.tutor_id:
        raise DomainError("Aucun enseignant n'est encore affecté à ce programme.")
    end = o.end_date or (o.start_date + timedelta(weeks=4))
    dates = [d for d in scheduling.occurrences(o.days, o.start_date, 400) if d <= end]
    if not dates:
        raise DomainError("Ce programme n'a aucune séance planifiée.")
    unit = (o.price / len(dates)).quantize(Decimal("0.01"))
    earn = (unit * (Decimal(100) - o.commission_rate) / Decimal(100)).quantize(Decimal("0.01"))
    weeks = max(1, (end - o.start_date).days // 7 + 1)
    e = Enrollment(number=next_number("INS"), learner_id=lr.id, payer_id=_payer_for(user, lr), tutor_id=o.tutor_id,
                   institution_id=o.institution_id, offering_id=o.id, formula_code="offering", subject=o.subject,
                   class_code=o.class_code or lr.class_code, objective=o.title[:255], days=list(o.days), time=o.time,
                   minutes=o.minutes, mode=o.mode, address="", start_date=o.start_date, weeks=weeks,
                   sessions_total=len(dates), unit_price=unit, unit_tutor_earn=earn, total_amount=o.price,
                   status="awaiting_payment", accepted_at=utcnow(), idempotency_key=key,
                   hold_until=utcnow() + timedelta(hours=int(_cfg()["payment_hold_hours"])))
    Session.add(e)
    Session.flush()
    generate_lessons(e, dates=dates)
    audit(user, "booking.created", "enrollment", e.id, after={"offering": o.id})
    emit("booking.created", e.id, number=e.number, institution_id=o.institution_id, learner_id=lr.id,
         amount=e.total_amount)
    return e


# ------------------------------------------------------------------ séances générées
def _lesson_for_slot(e, start_at, end_at):
    """Séance partagée d'un groupe / programme à cet horaire, ou nouvelle séance individuelle."""
    if e.group_id or e.offering_id:
        col = Lesson.group_id if e.group_id else Lesson.offering_id
        ref = e.group_id or e.offering_id
        les = Session.scalar(select(Lesson).where(col == ref, Lesson.start_at == start_at,
                                                  Lesson.status.notin_(("cancelled", "postponed"))))
        if les:
            return les
    g = Session.get(TutorGroup, e.group_id) if e.group_id else None
    o = Session.get(Offering, e.offering_id) if e.offering_id else None
    place = e.address if e.mode == "inperson" and not g and not o else (g.place if g else (o.place if o else ""))
    les = Lesson(number=next_number("SEA"), tutor_id=e.tutor_id, group_id=e.group_id,
                 enrollment_id=None if (g or o) else e.id, offering_id=e.offering_id, formula_code=e.formula_code,
                 subject=e.subject, class_code=e.class_code, objective=e.objective, start_at=start_at, end_at=end_at,
                 mode=e.mode, place=place, status="pending")
    Session.add(les)
    Session.flush()
    Session.add(LessonEvent(lesson_id=les.id, from_status="", to_status="pending", reason="Séance planifiée"))
    return les


def generate_lessons(e, dates=None, count=None):
    """Crée les séances de l'inscription (et la participation de l'apprenant)."""
    count = count or e.sessions_total
    if dates is None:
        dates = scheduling.occurrences(e.days, e.start_date, count)
    for d in dates[:count]:
        start_at = scheduling.to_utc(d, e.time)
        les = _lesson_for_slot(e, start_at, start_at + timedelta(minutes=e.minutes))
        if not Session.scalar(select(LessonParticipant.id).where(LessonParticipant.lesson_id == les.id,
                                                                 LessonParticipant.learner_id == e.learner_id)):
            Session.add(LessonParticipant(lesson_id=les.id, learner_id=e.learner_id, enrollment_id=e.id,
                                          unit_price=e.unit_price, tutor_earn=e.unit_tutor_earn))
    Session.flush()


def participants_of(e, statuses=("active",)):
    return Session.scalars(select(LessonParticipant).join(Lesson, Lesson.id == LessonParticipant.lesson_id).where(
        LessonParticipant.enrollment_id == e.id, LessonParticipant.status.in_(statuses))
        .order_by(Lesson.start_at)).all()


def append_session(e, reason=""):
    """Ajoute une séance à la fin de l'inscription (report d'une séance annulée à temps)."""
    last = Session.scalar(select(func.max(Lesson.start_at)).join(
        LessonParticipant, LessonParticipant.lesson_id == Lesson.id).where(LessonParticipant.enrollment_id == e.id))
    base = (scheduling.to_local(last).date() + timedelta(days=1)) if last else e.start_date
    d = scheduling.occurrences(e.days, base, 1)[0]
    start_at = scheduling.to_utc(d, e.time)
    les = _lesson_for_slot(e, start_at, start_at + timedelta(minutes=e.minutes))
    part = LessonParticipant(lesson_id=les.id, learner_id=e.learner_id, enrollment_id=e.id, unit_price=e.unit_price,
                             tutor_earn=e.unit_tutor_earn)
    Session.add(part)
    Session.flush()
    return les, part


# ------------------------------------------------------------------ consultation
def get(user, enrollment_id):
    e = Session.get(Enrollment, enrollment_id or "")
    if not e or not can_view(user, e):
        raise NotFound("Inscription introuvable.")
    return e


def can_view(user, e):
    if not user or not e:
        return False
    if e.payer_id == user.id or e.tutor_id == user.id or access.manages_learner(user, e.learner):
        return True
    if e.institution_id:
        from . import institutions
        from ..models import Institution
        if institutions.member_role(user, Session.get(Institution, e.institution_id)):
            return True
    return access.has_role(user, "admin", "support", "accountant")


def for_family(user, statuses=None):
    ids = [lr.id for lr in learners_svc.of(user)]
    q = select(Enrollment).where((Enrollment.payer_id == user.id) | (Enrollment.learner_id.in_(ids or [""])))
    if statuses:
        q = q.where(Enrollment.status.in_(statuses))
    return Session.scalars(q.order_by(Enrollment.created_at.desc())).unique().all()


def for_tutor(user, statuses=None):
    q = select(Enrollment).where(Enrollment.tutor_id == user.id)
    if statuses:
        q = q.where(Enrollment.status.in_(statuses))
    return Session.scalars(q.order_by(Enrollment.created_at.desc())).all()


def remaining_due(e):
    return max(0, e.sessions_total - e.sessions_paid)


def weekly_price(e):
    return _money(e.unit_price * len(e.days or [1]))


def cancel_enrollment(user, enrollment_id, reason):
    """Annulation d'une inscription : avant paiement, libre ; après, les séances futures non réalisées sont
    annulées et les séances payées non consommées ouvrent droit à un remboursement (services/payments.py)."""
    e = Session.scalar(lock_row(select(Enrollment).where(Enrollment.id == (enrollment_id or ""))))
    if not e or not can_view(user, e):
        raise NotFound("Inscription introuvable.")
    is_family = e.payer_id == user.id or access.manages_learner(user, e.learner)
    is_tutor = e.tutor_id == user.id
    if not (is_family or is_tutor or access.has_role(user, "admin", "support")):
        raise Forbidden("Action non autorisée.")
    if e.status not in ("requested", "awaiting_payment", "active"):
        raise Conflict("Cette inscription n'est plus en cours.")
    reason = (reason or "").strip()[:255]
    if len(reason) < 3:
        raise DomainError("Indiquez un motif.")
    from . import lessons as lessons_svc
    now = utcnow()
    for part in participants_of(e):
        les = Session.get(Lesson, part.lesson_id)
        if les.start_at > now and les.status in ("pending", "confirmed"):
            part.status = "cancelled"
            lessons_svc.refresh_status(les, user, f"Inscription annulée : {reason}")
    e.status, e.status_reason = "cancelled", reason
    from . import payments
    refundable = payments.unused_paid_sessions(e)
    if refundable and is_tutor:
        # Annulation par l'enseignant : remboursement intégral des séances payées non réalisées.
        payments.request_refund(user, e, refundable, f"Annulation par l'enseignant : {reason}", auto=True)
    contacts = set(learners_svc.contacts_for(e.learner) + [e.payer_id, e.tutor_id]) - {user.id}
    notify_many(sorted(contacts), "booking", f"Inscription {e.number} annulée", reason, link=f"/espace/cours/{e.id}")
    audit(user, "booking.cancelled", "enrollment", e.id, reason=reason, after={"refundable_sessions": refundable})
    emit("booking.cancelled", e.id, number=e.number, by=user.id)
    return e


def expire_stale(now=None):
    """Tâche : demandes sans réponse expirées ; places de groupe non payées libérées."""
    now = now or utcnow()
    n = 0
    for e in Session.scalars(lock_row(select(Enrollment).where(
            Enrollment.status.in_(("requested", "awaiting_payment")), Enrollment.hold_until < now,
            Enrollment.sessions_paid == 0), skip_locked=True)):
        e.status = "expired"
        e.status_reason = "Sans réponse dans le délai" if e.accepted_at is None else "Non payée dans le délai"
        from . import lessons as lessons_svc
        for part in participants_of(e):
            part.status = "cancelled"
            lessons_svc.refresh_status(Session.get(Lesson, part.lesson_id), None, "Réservation expirée")
        notify_many(sorted(set(learners_svc.contacts_for(e.learner) + [e.payer_id])), "booking",
                    f"Réservation {e.number} expirée", e.status_reason, link=f"/espace/cours/{e.id}")
        emit("booking.expired", e.id, number=e.number)
        n += 1
    return n


def complete_finished(now=None):
    """Inscription terminée quand toutes ses séances sont closes."""
    n = 0
    for e in Session.scalars(select(Enrollment).where(Enrollment.status == "active")):
        open_parts = [p for p in participants_of(e)
                      if Session.get(Lesson, p.lesson_id).status in ("pending", "confirmed", "in_progress")]
        if not open_parts and e.sessions_paid >= e.sessions_total:
            e.status = "completed"
            emit("booking.completed", e.id, number=e.number)
            n += 1
    return n


def address_for(viewer, e):
    """Adresse d'un cours individuel à domicile : visible de l'enseignant après le premier paiement seulement."""
    if not e.address:
        return ""
    if viewer and viewer.id == e.tutor_id and not e.sessions_paid:
        return "Adresse communiquée après le paiement"
    return e.address


def learner_of(e):
    return Session.get(Learner, e.learner_id)
