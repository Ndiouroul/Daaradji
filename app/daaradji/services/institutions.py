"""Établissements scolaires et centres de formation (README §2.4, §2.5, règle 18).

- Un compte « établissement » ou « centre de formation » crée sa fiche (brouillon) ; elle est publiée après
  vérification par l'administration (justificatifs), comme un enseignant.
- Personnel : membres invités par email (administration, coordination, enseignants, finance). Un membre ne voit
  que les données de son établissement.
- Programmes et formations (Offering) : publication, inscriptions (réservation + paiement), groupes associés.
- Offres de recrutement (enseignants vérifiés), annonces aux inscrits.
"""
from datetime import date

from sqlalchemy import select

from ..db import Session
from ..models import (Announcement, Enrollment, Institution, InstitutionMember, JobApplication, JobPosting, Offering,
                      TutorGroup, User)
from ..utils import Conflict, DomainError, Forbidden, NotFound, clean_email, money, slugify
from . import access, curriculum, referentials, validation
from .common import audit, emit, notify, notify_many

KINDS = {"school": "Établissement scolaire", "training_center": "Centre de formation"}
STATUS = {"draft": ("Brouillon", "muted"), "pending": ("En vérification", "warning"), "active": ("Publié", "success"),
          "suspended": ("Suspendu", "danger")}
OFFERING_KINDS = {"program": "Programme scolaire", "training": "Formation", "intensive": "Stage intensif",
                  "exam_prep": "Préparation aux examens", "support": "Soutien scolaire"}
MEMBER_ROLES = access.INSTITUTION_ROLES


# ------------------------------------------------------------------ fiche
def create_for_owner(user, name, loc):
    kind = "training_center" if user.role == "training_center" else "school"
    base = slugify(name, "etablissement")[:70]
    slug, n = base, 1
    while Session.scalar(select(Institution.id).where(Institution.slug == slug)):
        n += 1
        slug = f"{base}-{n}"
    ins = Institution(kind=kind, owner_id=user.id, slug=slug, name=name, **loc)
    Session.add(ins)
    Session.flush()
    Session.add(InstitutionMember(institution_id=ins.id, user_id=user.id, role="admin", status="active"))
    Session.flush()
    return ins


def memberships(user, roles=None):
    if not user:
        return []
    q = select(InstitutionMember).where(InstitutionMember.user_id == user.id, InstitutionMember.status == "active")
    if roles:
        q = q.where(InstitutionMember.role.in_(roles))
    return Session.scalars(q).all()


def mine(user):
    """Établissements dont la personne est membre active (le sien en premier)."""
    ids = [m.institution_id for m in memberships(user)]
    if not ids:
        return []
    return sorted(Session.scalars(select(Institution).where(Institution.id.in_(ids))).all(),
                  key=lambda i: i.owner_id != user.id)


def member_role(user, ins):
    if not user or not ins:
        return None
    m = Session.scalar(select(InstitutionMember).where(InstitutionMember.institution_id == ins.id,
                                                       InstitutionMember.user_id == user.id,
                                                       InstitutionMember.status == "active"))
    return m.role if m else None


def get(user, institution_id, roles=("admin",)):
    """Établissement accessible à ce membre avec l'un des rôles donnés ; sinon « introuvable »."""
    ins = Session.get(Institution, institution_id or "")
    role = member_role(user, ins)
    if not ins or not role or (roles and role not in roles):
        raise NotFound("Établissement introuvable.")
    return ins


def current(user, roles=None):
    rows = mine(user)
    if not rows:
        raise NotFound("Aucun établissement.")
    if roles:
        rows = [i for i in rows if member_role(user, i) in roles]
        if not rows:
            raise Forbidden("Votre rôle dans l'établissement ne permet pas cette action.")
    return rows[0]


def update(user, institution_id, form, files=None):
    ins = get(user, institution_id)
    name = (form.get("name") or "").strip()[:160]
    if len(name) < 3:
        raise DomainError("Nom requis.")
    ins.name = name
    ins.description = (form.get("description") or "").strip()[:5000]
    ins.programs_text = (form.get("programs_text") or "").strip()[:5000]
    ins.cycles = [c for c in dict.fromkeys(form.getlist("cycles") if hasattr(form, "getlist") else [])
                  if c in curriculum.CYCLES]
    for k, v in referentials.read_locality(form).items():
        setattr(ins, k, v)
    ins.address = (form.get("address") or "").strip()[:255]
    from ..utils import sn_phone
    ins.phone = sn_phone(form.get("phone"), required=False) if form.get("phone") else ins.phone
    if files and files.get("logo") and files["logo"].filename:
        from . import media
        ins.logo_key = media.save(files["logo"], user, "institutions", ins.id, min_size=(80, 80), max_mb=3)
    validation.record_version("institution", ins, user, snapshot(ins), changed=None)
    if ins.status == "active":
        validation.submit("institution", ins, ins.owner_id, "UPDATE")
    audit(user, "institution.updated", "institution", ins.id)
    return ins


def submit(user, institution_id):
    ins = get(user, institution_id)
    if ins.status in ("pending", "active"):
        raise Conflict("Fiche déjà soumise ou publiée.")
    if len(ins.description or "") < 50 or not ins.commune:
        raise DomainError("Complétez la présentation (50 caractères minimum) et la localité.")
    from .profiles import documents
    if not any(d.file_key for d in documents(user.id)):
        raise DomainError("Transmettez un justificatif (autorisation d'ouverture, registre, attestation).")
    ins.status = "pending"
    validation.record_version("institution", ins, user, snapshot(ins), changed=None)
    validation.submit("institution", ins, ins.owner_id, "CREATE")
    audit(user, "institution.submitted", "institution", ins.id)
    return ins


def decide(actor, institution_id, decision, note):
    access.require(access.can_moderate(actor), "Réservé à la modération.")
    ins = Session.get(Institution, institution_id or "")
    if not ins:
        raise NotFound("Établissement introuvable.")
    if decision not in ("active", "suspended", "draft"):
        raise DomainError("Décision invalide.")
    if decision != "active" and len((note or "").strip()) < 5:
        raise DomainError("Motivez la décision.")
    ins.status = decision
    if decision == "active":
        ins.public = snapshot(ins)
        ins.validated_version, ins.validation_status = ins.version, "approved"
    else:
        ins.public = {}
    notify(ins.owner_id, "verification", f"Établissement {STATUS[decision][0].lower()} : {ins.name}", note or "",
           link="/etablissement", email=True)
    audit(actor, f"institution.{decision}", "institution", ins.id, reason=note or "")
    emit(f"institution.{decision}", ins.id)
    return ins


def snapshot(ins):
    return {"name": ins.name, "kind": ins.kind, "description": ins.description, "programs_text": ins.programs_text,
            "cycles": list(ins.cycles or []), "region": ins.region, "departement": ins.departement,
            "commune": ins.commune, "logo_key": ins.logo_key}


# Interface du pipeline de validation (services/validation.py)
def load(entity_id):
    return Session.get(Institution, entity_id)


def owner_link(ins):
    return "/etablissement"


def validation_payload(ins):
    s = snapshot(ins)
    return {"owner_type": ins.kind, "data": s, "description": s["description"],
            "texts": [s["name"], s["description"], s["programs_text"]],
            "images": [s["logo_key"]] if s["logo_key"] else [], "publication": {"public_profile": True}}


def local_checks(ins):
    return [] if ins.description else [{"category": "MISSING_DESCRIPTION", "severity": "MEDIUM",
                                        "description": "Présentation absente."}]


def on_decision(ins, decision, req):
    if decision == "approved" and ins.status == "active":
        ins.public = snapshot(ins)


def public(slug):
    ins = Session.scalar(select(Institution).where(Institution.slug == (slug or "")))
    if not ins or ins.status != "active" or not ins.public:
        raise NotFound("Établissement introuvable.")
    return ins


def listed(kind=None, region=None):
    q = select(Institution).where(Institution.status == "active")
    if kind in KINDS:
        q = q.where(Institution.kind == kind)
    if region:
        q = q.where(Institution.region == region)
    return Session.scalars(q.order_by(Institution.name)).all()


# ------------------------------------------------------------------ personnel
def invite_member(user, institution_id, email, role, base_url):
    ins = get(user, institution_id)
    if role not in MEMBER_ROLES:
        raise DomainError("Rôle inconnu.")
    email = clean_email(email)
    target = Session.scalar(select(User).where(User.email == email))
    if not target:
        raise DomainError("Aucun compte n'utilise cet email : la personne doit d'abord s'inscrire.")
    if role == "teacher" and not target.is_tutor:
        raise DomainError("Un enseignant de l'établissement doit avoir un compte enseignant.")
    m = Session.scalar(select(InstitutionMember).where(InstitutionMember.institution_id == ins.id,
                                                       InstitutionMember.user_id == target.id))
    if m and m.status in ("invited", "active"):
        raise Conflict("Cette personne est déjà membre ou invitée.")
    if m:
        m.role, m.status, m.invited_by_id = role, "invited", user.id
    else:
        m = InstitutionMember(institution_id=ins.id, user_id=target.id, role=role, status="invited",
                              invited_by_id=user.id)
        Session.add(m)
    Session.flush()
    notify(target.id, "institution", f"Invitation de {ins.name} ({MEMBER_ROLES[role]})",
           link="/espace/invitations", email=True)
    audit(user, "institution.member_invited", "institution", ins.id, after={"user": target.id, "role": role})
    return m


def invitations(user):
    return Session.scalars(select(InstitutionMember).where(InstitutionMember.user_id == user.id,
                                                           InstitutionMember.status == "invited")).all()


def answer_invitation(user, member_id, accept):
    m = Session.get(InstitutionMember, member_id or "")
    if not m or m.user_id != user.id or m.status != "invited":
        raise NotFound("Invitation introuvable.")
    m.status = "active" if accept else "revoked"
    audit(user, f"institution.invitation_{'accepted' if accept else 'declined'}", "institution", m.institution_id)
    return m


def revoke_member(user, institution_id, member_id):
    ins = get(user, institution_id)
    m = Session.get(InstitutionMember, member_id or "")
    if not m or m.institution_id != ins.id:
        raise NotFound("Membre introuvable.")
    if m.user_id == ins.owner_id:
        raise DomainError("Le compte titulaire ne peut pas être retiré.")
    m.status = "revoked"
    audit(user, "institution.member_revoked", "institution", ins.id, after={"user": m.user_id})


def members(ins):
    return Session.scalars(select(InstitutionMember).where(InstitutionMember.institution_id == ins.id,
                                                           InstitutionMember.status != "revoked")).all()


def teachers(ins):
    ids = [m.user_id for m in members(ins) if m.role in ("teacher", "admin", "coordinator") and m.status == "active"]
    return Session.scalars(select(User).where(User.id.in_(ids), User.role == "tutor")).all() if ids else []


# ------------------------------------------------------------------ programmes et formations
def _offering_form(o, form, ins, user):
    title = (form.get("title") or "").strip()[:160]
    if len(title) < 4:
        raise DomainError("Titre requis.")
    o.title, o.description = title, (form.get("description") or "").strip()[:5000]
    o.kind = form.get("kind") if form.get("kind") in OFFERING_KINDS else "support"
    smap = referentials.subject_map()
    o.subject = form.get("subject") if form.get("subject") in smap else ""
    o.class_code = form.get("class_code") if curriculum.class_info(form.get("class_code") or "") else ""
    o.cycle = curriculum.cycle_of(o.class_code) or (form.get("cycle") if form.get("cycle") in curriculum.CYCLES
                                                    else "")
    try:
        o.start_date = date.fromisoformat(form.get("start_date")) if form.get("start_date") else None
        o.end_date = date.fromisoformat(form.get("end_date")) if form.get("end_date") else None
    except ValueError:
        raise DomainError("Dates invalides.")
    if o.start_date and o.end_date and o.end_date < o.start_date:
        raise DomainError("La date de fin précède la date de début.")
    from .scheduling import read_days, read_time
    o.days, o.time = read_days(form, 7), read_time(form.get("time"))
    try:
        o.minutes = max(30, min(480, int(form.get("minutes") or 120)))
        o.capacity = max(1, min(500, int(form.get("capacity") or 20)))
    except ValueError:
        raise DomainError("Durée ou capacité invalide.")
    o.mode = "online" if form.get("mode") == "online" else "inperson"
    o.place = (form.get("place") or ins.commune or "")[:160]
    o.price = money(form.get("price") or 0)
    if o.price < 0:
        raise DomainError("Prix invalide.")
    o.certification = form.get("certification") == "1"
    tutor_id = form.get("tutor_id") or ""
    if tutor_id and tutor_id not in {t.id for t in teachers(ins)}:
        raise DomainError("Enseignant non membre de l'établissement.")
    o.tutor_id = tutor_id or None


def save_offering(user, form, offering_id=None):
    ins = current(user, roles=("admin", "coordinator"))
    if offering_id:
        o = Session.get(Offering, offering_id)
        if not o or o.institution_id != ins.id:
            raise NotFound("Programme introuvable.")
        if Session.scalar(select(Enrollment.id).where(Enrollment.offering_id == o.id,
                                                      Enrollment.status.in_(("active", "awaiting_payment")))):
            old = (o.price, o.start_date)
            _offering_form(o, form, ins, user)
            if (o.price, o.start_date) != old:
                raise Conflict("Des inscrits ont déjà payé : le prix et la date de début ne se modifient plus.")
        else:
            _offering_form(o, form, ins, user)
    else:
        o = Offering(institution_id=ins.id, kind="support", title="")
        _offering_form(o, form, ins, user)
        Session.add(o)
    Session.flush()
    audit(user, "offering.saved", "offering", o.id, after={"title": o.title, "price": str(o.price)})
    return o


def set_offering_status(user, offering_id, status):
    ins = current(user, roles=("admin", "coordinator"))
    o = Session.get(Offering, offering_id or "")
    if not o or o.institution_id != ins.id:
        raise NotFound("Programme introuvable.")
    if status not in ("draft", "published", "closed"):
        raise DomainError("Statut invalide.")
    if status == "published":
        if ins.status != "active":
            raise DomainError("L'établissement doit être vérifié avant de publier un programme.")
        if o.price <= 0 or not o.start_date or not o.days or not o.time:
            raise DomainError("Prix, date de début, jours et heure sont requis pour publier.")
    o.status = status
    emit(f"offering.{status}", o.id, institution_id=ins.id)
    audit(user, f"offering.{status}", "offering", o.id)
    return o


def offerings(ins=None, published_only=False, subject=None, cycle=None):
    q = select(Offering)
    if ins is not None:
        q = q.where(Offering.institution_id == ins.id)
    if published_only:
        q = q.where(Offering.status == "published")
    if subject:
        q = q.where(Offering.subject == subject)
    if cycle:
        q = q.where(Offering.cycle == cycle)
    return Session.scalars(q.order_by(Offering.start_date.desc().nullslast(), Offering.created_at.desc())).all()


def offering_public(offering_id):
    o = Session.get(Offering, offering_id or "")
    if not o or o.status != "published":
        raise NotFound("Programme introuvable.")
    return o


def enrolled_count(o):
    return Session.query(Enrollment).filter(Enrollment.offering_id == o.id,
                                            Enrollment.status.in_(("active", "awaiting_payment",
                                                                   "completed"))).count()


def enrollments(user, ins):
    if not member_role(user, ins):
        raise NotFound("Établissement introuvable.")
    return Session.scalars(select(Enrollment).where(Enrollment.institution_id == ins.id)
                           .order_by(Enrollment.created_at.desc())).all()


# ------------------------------------------------------------------ recrutement
def post_job(user, form):
    ins = current(user, roles=("admin", "coordinator"))
    if ins.status != "active":
        raise DomainError("L'établissement doit être vérifié pour recruter.")
    title = (form.get("title") or "").strip()[:160]
    desc = (form.get("description") or "").strip()[:5000]
    if len(title) < 4 or len(desc) < 20:
        raise DomainError("Titre et description requis.")
    smap = referentials.subject_map()
    subjects = [s for s in (form.getlist("subjects") if hasattr(form, "getlist") else []) if s in smap]
    j = JobPosting(institution_id=ins.id, title=title, description=desc, subjects=subjects)
    Session.add(j)
    Session.flush()
    audit(user, "job.posted", "job", j.id)
    return j


def close_job(user, job_id):
    ins = current(user, roles=("admin", "coordinator"))
    j = Session.get(JobPosting, job_id or "")
    if not j or j.institution_id != ins.id:
        raise NotFound("Offre introuvable.")
    j.status = "closed"


def open_jobs(subject=None):
    q = select(JobPosting).join(Institution, Institution.id == JobPosting.institution_id).where(
        JobPosting.status == "open", Institution.status == "active")
    rows = Session.scalars(q.order_by(JobPosting.created_at.desc())).all()
    return [j for j in rows if not subject or subject in (j.subjects or [])]


def apply_job(user, job_id, message):
    from .profiles import is_verified
    if not is_verified(user):
        raise DomainError("Seuls les enseignants vérifiés peuvent postuler.")
    j = Session.get(JobPosting, job_id or "")
    if not j or j.status != "open":
        raise NotFound("Offre introuvable.")
    if Session.scalar(select(JobApplication.id).where(JobApplication.job_id == j.id,
                                                      JobApplication.tutor_id == user.id)):
        raise Conflict("Vous avez déjà postulé.")
    a = JobApplication(job_id=j.id, tutor_id=user.id, message=(message or "").strip()[:3000])
    Session.add(a)
    Session.flush()
    ins = Session.get(Institution, j.institution_id)
    notify_many([m.user_id for m in members(ins) if m.role in ("admin", "coordinator") and m.status == "active"],
                "institution", f"Nouvelle candidature : {j.title}", link="/etablissement/recrutement")
    return a


def answer_application(user, application_id, accept):
    ins = current(user, roles=("admin", "coordinator"))
    a = Session.get(JobApplication, application_id or "")
    j = Session.get(JobPosting, a.job_id) if a else None
    if not a or not j or j.institution_id != ins.id:
        raise NotFound("Candidature introuvable.")
    a.status = "accepted" if accept else "declined"
    if accept and not member_role(Session.get(User, a.tutor_id), ins):
        m = Session.scalar(select(InstitutionMember).where(InstitutionMember.institution_id == ins.id,
                                                           InstitutionMember.user_id == a.tutor_id))
        if m:
            m.role, m.status = "teacher", "invited"
        else:
            Session.add(InstitutionMember(institution_id=ins.id, user_id=a.tutor_id, role="teacher",
                                          status="invited", invited_by_id=user.id))
    notify(a.tutor_id, "institution", f"Candidature {'retenue' if accept else 'non retenue'} : {j.title}",
           link="/espace/invitations" if accept else "/enseignant")
    return a


def applications(ins):
    return Session.scalars(select(JobApplication).join(JobPosting, JobPosting.id == JobApplication.job_id)
                           .where(JobPosting.institution_id == ins.id)
                           .order_by(JobApplication.created_at.desc())).all()


# ------------------------------------------------------------------ annonces
def announce(user, form):
    """Annonce aux inscrits d'un établissement ou d'un groupe (enseignant)."""
    title = (form.get("title") or "").strip()[:160]
    body = (form.get("body") or "").strip()[:5000]
    if len(title) < 3 or len(body) < 5:
        raise DomainError("Titre et message requis.")
    group_id = form.get("group_id") or None
    ins_id, tutor_id, recipients = None, None, set()
    if group_id:
        g = Session.get(TutorGroup, group_id)
        if not g or g.tutor_id != user.id:
            raise NotFound("Groupe introuvable.")
        tutor_id = user.id
        rows = Session.scalars(select(Enrollment).where(Enrollment.group_id == g.id,
                                                        Enrollment.status == "active")).all()
    else:
        ins = current(user, roles=("admin", "coordinator"))
        ins_id = ins.id
        rows = Session.scalars(select(Enrollment).where(Enrollment.institution_id == ins.id,
                                                        Enrollment.status == "active")).all()
    from .learners import contacts_for
    for e in rows:
        recipients.update(contacts_for(e.learner))
    a = Announcement(institution_id=ins_id, tutor_id=tutor_id, group_id=group_id, title=title, body=body,
                     created_by_id=user.id)
    Session.add(a)
    Session.flush()
    notify_many(sorted(recipients), "announcement", title, body[:200], link="/espace/annonces")
    audit(user, "announcement.sent", "announcement", a.id, after={"recipients": len(recipients)})
    return a


def announcements_for(user):
    from .learners import of
    ids = [lr.id for lr in of(user)]
    if not ids:
        return []
    rows = Session.scalars(select(Enrollment).where(Enrollment.learner_id.in_(ids),
                                                    Enrollment.status.in_(("active", "completed")))).all()
    ins_ids = {e.institution_id for e in rows if e.institution_id}
    grp_ids = {e.group_id for e in rows if e.group_id}
    if not ins_ids and not grp_ids:
        return []
    q = select(Announcement).where((Announcement.institution_id.in_(ins_ids or {""})) |
                                   (Announcement.group_id.in_(grp_ids or {""})))
    return Session.scalars(q.order_by(Announcement.created_at.desc()).limit(50)).all()

