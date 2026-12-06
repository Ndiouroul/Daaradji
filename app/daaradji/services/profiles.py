"""Profils (README §2, §8.1) : informations générales, profil enseignant (matières, cycles, zones, formules),
justificatifs privés, qualifications, expériences, vérification et instantané public.

Règles :
- le téléphone et l'adresse ne sont jamais publiés ; seule la commune (et le quartier pour les enseignants qui le
  choisissent) apparaît ;
- un enseignant n'est visible et réservable qu'une fois « approved » (vérification humaine des justificatifs) ;
  toute modification de son profil public crée une version et repasse en revue avant publication, la version
  validée précédente restant affichée ;
- les pièces d'identité sont privées (jamais d'URL publique) et purgées après la décision (délai paramétrable).
"""
import json
from datetime import date, timedelta

from sqlalchemy import select

from ..db import Session
from ..models import (Consent, Enrollment, Learner, Profile, Qualification, Review, TutorDocument, TutorExperience,
                      User)
from ..utils import DomainError, Forbidden, NotFound, sha256, sn_phone, utcnow
from . import access, curriculum, referentials, settings as app_settings, validation
from .common import audit, emit, notify_many

VERIFICATION = {"not_submitted": ("Non soumis", "muted"), "pending": ("En attente", "warning"),
                "in_review": ("En cours d'examen", "info"), "approved": ("Vérifié", "success"),
                "rejected": ("Refusé", "danger"), "suspended": ("Suspendu", "danger")}
PAYOUT_METHODS = {"wave": "Wave", "om": "Orange Money", "free": "Free Money"}
INSTITUTION_ROLES = ("institution", "training_center")


def get(user):
    if user.profile is None:
        p = Profile(user_id=user.id)
        Session.add(p)
        Session.flush()
        Session.refresh(user)
    return user.profile


def _getlist(form, key):
    if hasattr(form, "getlist"):
        return [v for v in form.getlist(key) if v]
    v = form.get(key)
    return [x for x in (v if isinstance(v, (list, tuple)) else ([v] if v else []))]


def _name(value, field):
    v = " ".join((value or "").split())[:80]
    if len(v) < 2:
        raise DomainError(f"{field} requis.")
    return v


def _year(value, field, lo=1940, hi=None):
    if value in (None, ""):
        return None
    hi = hi or date.today().year
    try:
        y = int(str(value).strip())
    except ValueError:
        raise DomainError(f"{field} invalide.")
    if not lo <= y <= hi:
        raise DomainError(f"{field} : entre {lo} et {hi}.")
    return y


# ------------------------------------------------------------------ lecture des besoins / matières (maquette)
def read_needs(form, cycle, class_code, prefix=""):
    """Matières où l'apprenant a besoin d'aide (collège / lycée). La première est prioritaire (``need_priority``
    ou ordre de saisie). Objectif « examen » seulement si la classe prépare un examen."""
    if not curriculum.needs_asked(cycle):
        return {"needs": [], "goal": "", "need_note": ""}
    allowed = {s.code for s in referentials.subjects(cycle)}
    needs = [n for n in dict.fromkeys(_getlist(form, prefix + "needs")) if n in allowed]
    prio = form.get(prefix + "need_priority")
    if prio in needs:
        needs = [prio] + [n for n in needs if n != prio]
    if not needs:
        raise DomainError("Indiquez au moins une matière où l'apprenant a besoin d'aide.")
    goal = form.get(prefix + "goal") if form.get(prefix + "goal") in curriculum.GOALS else "notes"
    if goal == "examen" and not curriculum.exam_for(class_code):
        goal = "notes"
    return {"needs": needs[:8], "goal": goal, "need_note": (form.get(prefix + "need_note") or "").strip()[:255]}


def read_subjects(form, prefix=""):
    """Spécialité + matières + cycles enseignés, cohérents entre eux (maquette ``readSubj``)."""
    smap = referentials.subject_map()
    spec = form.get(prefix + "specialty") or ""
    if spec not in smap:
        raise DomainError("Choisissez votre spécialité (matière principale).")
    cycles = [c for c in dict.fromkeys(_getlist(form, prefix + "cycles")) if c in curriculum.CYCLES]
    if not cycles:
        raise DomainError("Choisissez au moins un niveau enseigné.")
    subjects = [spec] + [s for s in dict.fromkeys(_getlist(form, prefix + "subjects")) if s in smap and s != spec]
    bad = [smap[s]["name"] for s in subjects if not set(smap[s]["cycles"]) & set(cycles)]
    if bad:
        raise DomainError(f"{', '.join(bad)} : matière non enseignée aux niveaux choisis. Ajoutez le niveau ou "
                          "retirez la matière.")
    classes = [k for k in dict.fromkeys(_getlist(form, prefix + "classes"))
               if curriculum.cycle_of(k) in cycles]
    try:
        exp = max(0, min(60, int(form.get(prefix + "experience_years") or 0)))
    except ValueError:
        raise DomainError("Années d'expérience invalides.")
    return {"specialty": spec, "subjects": subjects[:12], "cycles": cycles, "classes": classes, "experience_years": exp}


def read_learner(form, prefix=""):
    """Données scolaires d'un apprenant (classe → cycle, série au lycée, besoins)."""
    class_code = form.get(prefix + "class_code") or ""
    info = curriculum.class_info(class_code)
    if not info:
        raise DomainError("Choisissez la classe de l'apprenant.")
    series = form.get(prefix + "series") or ""
    if info["cycle"] != "high" or series not in referentials.mapping("series"):
        series = ""
    out = {"cycle": info["cycle"], "class_code": class_code, "series": series}
    out.update(read_needs(form, info["cycle"], class_code, prefix))
    return out


# ------------------------------------------------------------------ inscription (formulaire unique)
def prepare_registration(role, form):
    """Contrôle toutes les données de l'inscription avant la création du compte."""
    first = _name(form.get("first_name"), "Prénom")
    last = (" ".join((form.get("last_name") or "").split()))[:80]
    if role in INSTITUTION_ROLES:
        last = last or ""
    elif len(last) < 2:
        raise DomainError("Nom requis.")
    out = {"first_name": first, "last_name": last, "phone": sn_phone(form.get("phone"), required=role == "tutor"),
           "loc": referentials.read_locality(form)}
    if role == "learner":
        out["learner"] = read_learner(form)
        out["birth_year"] = _year(form.get("birth_year"), "Année de naissance", 1940, date.today().year - 3)
        if out["birth_year"] is None:
            raise DomainError("Année de naissance requise (protection des mineurs).")
        adult = app_settings.current()["privacy"]["adult_age"]
        out["is_minor"] = date.today().year - out["birth_year"] < adult
        if out["is_minor"]:
            from ..utils import clean_email
            out["guardian_email"] = clean_email(form.get("guardian_email"))
    elif role == "tutor":
        out["subjects"] = read_subjects(form)
        out["zones"] = referentials.read_zones(form, out["loc"]["region"])
        if not out["zones"]:
            raise DomainError("Choisissez au moins un département où vous pouvez vous déplacer.")
        out["tutor_kind"] = form.get("tutor_kind") if form.get("tutor_kind") in referentials.mapping("tutor_kind") \
            else "tutor"
    elif role in INSTITUTION_ROLES:
        out["institution_name"] = (form.get("institution_name") or "").strip()[:160]
        if len(out["institution_name"]) < 3:
            raise DomainError("Nom de l'établissement requis.")
    return out


def record_consent(user, kind, origin="", learner=None, granted=True):
    version = app_settings.current()["privacy"]["consent_version"]
    Session.add(Consent(user_id=user.id, learner_id=getattr(learner, "id", None), kind=kind, version=str(version),
                        granted=granted, origin_hash=sha256(origin) if origin else ""))


def apply_registration(user, prepared, origin=""):
    user.first_name, user.last_name, user.phone = prepared["first_name"], prepared["last_name"], prepared["phone"]
    p = get(user)
    for k, v in prepared["loc"].items():
        setattr(p, k, v)
    record_consent(user, "terms", origin)
    record_consent(user, "privacy", origin)
    if user.role == "learner":
        data = prepared["learner"]
        lr = Learner(user_id=user.id, first_name=user.first_name, last_name=user.last_name,
                     birth_year=prepared["birth_year"], is_minor=prepared["is_minor"], **prepared["loc"], **data)
        Session.add(lr)
        Session.flush()
        if lr.is_minor:
            from . import learners
            learners.invite_guardian(user, lr, prepared["guardian_email"])
    elif user.role == "tutor":
        s = prepared["subjects"]
        p.specialty, p.subjects, p.cycles, p.classes = s["specialty"], s["subjects"], s["cycles"], s["classes"]
        p.experience_years, p.zones, p.tutor_kind = s["experience_years"], prepared["zones"], prepared["tutor_kind"]
        p.formulas = [f.code for f in referentials.formulas()]
        p.languages = ["fr"]
    elif user.role in INSTITUTION_ROLES:
        from . import institutions
        institutions.create_for_owner(user, prepared["institution_name"], prepared["loc"])
    p.completion = completion(user)
    Session.flush()


# ------------------------------------------------------------------ complétude
def missing(user):
    p = get(user)
    out = []
    if not user.first_name:
        out.append("Prénom")
    if user.role not in INSTITUTION_ROLES and not user.last_name:
        out.append("Nom")
    if not p.commune:
        out.append("Localité")
    if user.role == "tutor":
        if not user.phone:
            out.append("Téléphone")
        if not p.specialty:
            out.append("Spécialité")
        if not p.zones:
            out.append("Zones de déplacement")
    if user.role == "learner" and not Session.scalar(select(Learner.id).where(Learner.user_id == user.id)):
        out.append("Classe")
    return out


def is_complete(user):
    return not missing(user)


def completion(user):
    p = get(user)
    checks = [bool(user.first_name), bool(user.last_name or user.role in INSTITUTION_ROLES), bool(user.phone),
              bool(p.commune), bool(p.photo_key)]
    if user.role == "tutor":
        checks += [bool(p.headline), len(p.bio or "") >= 80, bool(p.methods), bool(p.specialty), bool(p.zones),
                   bool(p.formulas), bool(p.payout_phone),
                   bool(Session.scalar(select(Qualification.id).where(Qualification.user_id == user.id).limit(1))),
                   bool(Session.scalar(select(TutorDocument.id).where(TutorDocument.user_id == user.id,
                                                                      TutorDocument.kind == "identity").limit(1))),
                   bool(Session.scalar(select(TutorDocument.id).where(TutorDocument.user_id == user.id,
                                                                      TutorDocument.kind == "diploma").limit(1)))]
    return int(round(100 * sum(checks) / len(checks)))


def _activate_if_complete(user):
    if user.state == "profile_incomplete" and user.email_verified_at and is_complete(user):
        user.state = "active"
        emit("account.activated", user.id, user_id=user.id, role=user.role)


# ------------------------------------------------------------------ modification
def update(user, form, files=None):
    """Informations générales (tous les comptes)."""
    access.require_perm(user, "profile.edit")
    p = get(user)
    before = snapshot(user) if user.is_tutor else None
    user.first_name = _name(form.get("first_name"), "Prénom")
    last = " ".join((form.get("last_name") or "").split())[:80]
    if user.role not in INSTITUTION_ROLES and len(last) < 2:
        raise DomainError("Nom requis.")
    user.last_name = last
    if form.get("phone") is not None:
        phone = sn_phone(form.get("phone"), required=user.is_tutor)
        if phone != user.phone:
            user.phone, user.phone_verified_at = phone, None
    for k, v in referentials.read_locality(form).items():
        setattr(p, k, v)
    if user.is_tutor and p.region:
        p.zones = [z for z in p.zones or [] if z in referentials.departements(p.region)]
    if files and files.get("photo") and files["photo"].filename:
        from . import media
        p.photo_key = media.save(files["photo"], user, "profiles", user.id, min_size=(120, 120), max_mb=5)
    prefs = dict(user.preferences or {})
    if form.get("theme") in ("light", "dark", "auto"):
        prefs["theme"] = form["theme"]
    user.preferences = prefs
    p.completion = completion(user)
    _activate_if_complete(user)
    if user.is_tutor:
        _maybe_resubmit(user, before)
    audit(user, "profile.updated", "profile", p.id)
    return p


def update_tutor(user, form):
    """Profil d'enseignant : présentation, méthodes, matières, cycles, zones, formules, langues."""
    access.require_perm(user, "teach")
    p = get(user)
    before = snapshot(user)
    s = read_subjects(form)
    p.specialty, p.subjects, p.cycles, p.classes = s["specialty"], s["subjects"], s["cycles"], s["classes"]
    p.experience_years = s["experience_years"]
    zones = referentials.read_zones(form, p.region)
    if not zones:
        raise DomainError("Choisissez au moins un département où vous pouvez vous déplacer.")
    p.zones = zones
    codes = {f.code for f in referentials.formulas()}
    formulas = [f for f in dict.fromkeys(_getlist(form, "formulas")) if f in codes]
    if not formulas:
        raise DomainError("Choisissez au moins une formule de cours.")
    p.formulas = formulas
    langs = referentials.mapping("language")
    p.languages = [x for x in dict.fromkeys(_getlist(form, "languages")) if x in langs][:9] or ["fr"]
    if form.get("tutor_kind") in referentials.mapping("tutor_kind"):
        p.tutor_kind = form["tutor_kind"]
    p.headline = (form.get("headline") or "").strip()[:160]
    p.bio = (form.get("bio") or "").strip()[:4000]
    p.methods = (form.get("methods") or "").strip()[:3000]
    p.travel_note = (form.get("travel_note") or "").strip()[:255]
    p.completion = completion(user)
    _activate_if_complete(user)
    _maybe_resubmit(user, before)
    audit(user, "profile.tutor_updated", "profile", p.id)
    return p


def set_payout(user, form):
    """Moyen de versement (Wave / Orange Money / Free Money) ; numéro contrôlé selon l'opérateur."""
    access.require_perm(user, "earnings.view")
    method = form.get("payout_method")
    if method not in PAYOUT_METHODS:
        raise DomainError("Choisissez un moyen de versement.")
    p = get(user)
    before = (p.payout_method, p.payout_phone)
    p.payout_method, p.payout_phone = method, sn_phone(form.get("payout_phone"), method=method)
    if before != (p.payout_method, p.payout_phone):
        audit(user, "profile.payout_changed", "profile", p.id,
              before={"method": before[0], "phone": before[1][-2:] if before[1] else ""},
              after={"method": method, "phone": p.payout_phone[-2:]})
        emit("payout_method.changed", user.id, user_id=user.id, method=method)
    return p


# ------------------------------------------------------------------ qualifications, expériences
def add_qualification(user, form, files=None):
    access.require_perm(user, "teach")
    title = (form.get("title") or "").strip()[:160]
    if len(title) < 3:
        raise DomainError("Intitulé du diplôme requis.")
    doc = None
    if files and files.get("document") and files["document"].filename:
        doc = add_document(user, "diploma", files["document"])
    q = Qualification(user_id=user.id, title=title, institution=(form.get("institution") or "").strip()[:160],
                      year=_year(form.get("year"), "Année d'obtention"), document_id=getattr(doc, "id", None))
    Session.add(q)
    Session.flush()
    _changed(user)
    return q


def add_experience(user, form):
    access.require_perm(user, "teach")
    title = (form.get("title") or "").strip()[:160]
    if len(title) < 3:
        raise DomainError("Intitulé du poste requis.")
    start, end = _year(form.get("start_year"), "Année de début"), _year(form.get("end_year"), "Année de fin")
    if start and end and end < start:
        raise DomainError("L'année de fin précède l'année de début.")
    e = TutorExperience(user_id=user.id, title=title, organization=(form.get("organization") or "").strip()[:160],
                        start_year=start, end_year=end, description=(form.get("description") or "").strip()[:2000])
    Session.add(e)
    Session.flush()
    _changed(user)
    return e


def remove_item(user, kind, item_id):
    model = {"qualification": Qualification, "experience": TutorExperience}.get(kind)
    if not model:
        raise NotFound("Élément introuvable.")
    obj = access.owned(user, Session.get(model, item_id or ""), "user_id")
    Session.delete(obj)
    Session.flush()
    _changed(user)


def qualifications(user_id):
    return Session.scalars(select(Qualification).where(Qualification.user_id == user_id)
                           .order_by(Qualification.year.desc())).all()


def experiences(user_id):
    return Session.scalars(select(TutorExperience).where(TutorExperience.user_id == user_id)
                           .order_by(TutorExperience.start_year.desc())).all()


def _changed(user):
    get(user).completion = completion(user)
    if get(user).verification_status == "approved":
        submit_for_validation(user, ["cv"])


# ------------------------------------------------------------------ justificatifs privés et vérification (§8.1)
def add_document(user, kind, file_storage):
    access.require_perm(user, "teach") if user.is_tutor else access.require_perm(user, "institution.manage")
    if kind not in referentials.mapping("document_kind"):
        raise DomainError("Type de justificatif inconnu.")
    from . import media
    key = media.save(file_storage, user, "documents", user.id, kind="document", max_mb=8)
    if not key:
        raise DomainError("Fichier requis.")
    doc = TutorDocument(user_id=user.id, kind=kind, file_key=key,
                        original_name=(getattr(file_storage, "filename", "") or "")[:160],
                        mime=media.MIME.get(key.rsplit(".", 1)[-1], ""))
    Session.add(doc)
    Session.flush()
    audit(user, "document.uploaded", "tutor_document", doc.id, after={"kind": kind})
    p = get(user)
    if p.verification_status in ("approved", "rejected"):
        p.verification_status = "pending" if p.verification_status == "rejected" else p.verification_status
    p.completion = completion(user)
    return doc


def documents(user_id):
    return Session.scalars(select(TutorDocument).where(TutorDocument.user_id == user_id)
                           .order_by(TutorDocument.created_at.desc())).all()


def can_read_document(viewer, doc):
    return bool(viewer and doc and doc.file_key and
                (doc.user_id == viewer.id or access.has_role(viewer, "admin", "moderator")))


def submit_verification(user):
    """Demande de vérification : profil complet, pièce d'identité et au moins un diplôme ou attestation."""
    access.require_perm(user, "teach")
    p = get(user)
    if p.verification_status in ("pending", "in_review"):
        raise DomainError("Votre demande est déjà en cours d'examen.")
    if p.verification_status == "suspended":
        raise Forbidden("Profil suspendu : contactez le support.")
    miss = missing(user)
    if len((p.bio or "").strip()) < 80:
        miss.append("Présentation (80 caractères minimum)")
    docs = documents(user.id)
    if not any(d.kind == "identity" and d.file_key for d in docs):
        miss.append("Pièce d'identité")
    if not any(d.kind in ("diploma", "attestation") and d.file_key for d in docs):
        miss.append("Diplôme ou attestation")
    if miss:
        raise DomainError("Pour demander la vérification, complétez : " + ", ".join(miss) + ".")
    p.verification_status, p.verification_note = "pending", ""
    submit_for_validation(user, None, force=True)
    notify_many([u.id for u in _moderators()], "verification", f"Vérification à examiner : {user.display_name}",
                link="/admin/verifications")
    emit("tutor.verification_requested", user.id, user_id=user.id)
    audit(user, "tutor.verification_requested", "profile", p.id)
    return p


def _moderators():
    from ..models import RoleAssignment
    return Session.scalars(select(User).join(RoleAssignment, RoleAssignment.user_id == User.id).where(
        RoleAssignment.role.in_(("admin", "moderator")), RoleAssignment.active.is_(True))).unique().all()


def decide_verification(actor, user_id, decision, note):
    """Décision humaine : approuvé, refusé (motif) ou suspendu. Les documents examinés sont marqués et leur
    purge programmée (pièce d'identité : délai de conservation paramétrable)."""
    access.require(access.can_moderate(actor), "Vérification réservée à la modération.")
    user = Session.get(User, user_id or "")
    if not user or not user.is_tutor:
        raise NotFound("Enseignant introuvable.")
    if user.id == actor.id:
        raise Forbidden("Vous ne pouvez pas vérifier votre propre profil.")
    if decision not in ("approved", "rejected", "suspended"):
        raise DomainError("Décision invalide.")
    note = (note or "").strip()[:255]
    if decision != "approved" and len(note) < 5:
        raise DomainError("Motivez la décision.")
    p = get(user)
    before = p.verification_status
    p.verification_status, p.verification_note = decision, note
    keep = app_settings.current()["privacy"]["identity_document_retention_days"]
    for d in documents(user.id):
        if d.status == "pending":
            d.status = "approved" if decision == "approved" else "rejected"
            d.reviewed_by_id, d.reviewed_at = actor.id, utcnow()
        if d.kind == "identity" and d.purge_after is None:
            d.purge_after = utcnow() + timedelta(days=keep)
    if decision == "approved":
        for q in qualifications(user.id):
            if q.document_id:
                q.verified = True
        p.public = public_snapshot(user)
        p.validated_version, p.validation_status = p.version, "approved"
    elif decision == "suspended":
        p.public = {}
    # Une demande de validation automatique en cours n'a plus d'objet : la décision humaine prévaut.
    from ..models import ValidationRequest
    for req in Session.scalars(select(ValidationRequest).where(
            ValidationRequest.entity_type == "profile", ValidationRequest.entity_id == p.id,
            ValidationRequest.status.notin_(("decided", "stale")))):
        req.status, req.decision, req.decided_at, req.decided_by_id = "decided", decision, utcnow(), actor.id
    from .common import notify
    label = {"approved": "Votre profil est vérifié : vous pouvez recevoir des réservations.",
             "rejected": "Votre demande de vérification a été refusée.",
             "suspended": "Votre profil enseignant est suspendu."}[decision]
    notify(user.id, "verification", label, note, link="/enseignant/verification", email=True)
    audit(actor, f"tutor.verification_{decision}", "profile", p.id, before={"status": before},
          after={"status": decision}, reason=note)
    emit(f"tutor.verification_{decision}", user.id, user_id=user.id)
    return p


def purge_documents(now=None):
    """Tâche planifiée : supprime le fichier des justificatifs arrivés à échéance (la trace reste)."""
    from . import storage
    now = now or utcnow()
    n = 0
    for d in Session.scalars(select(TutorDocument).where(TutorDocument.purge_after.is_not(None),
                                                         TutorDocument.purge_after <= now,
                                                         TutorDocument.file_key.is_not(None))):
        storage.delete(d.file_key)
        d.file_key = None
        n += 1
    return n


def is_verified(user):
    return bool(user and user.is_tutor and user.state == "active" and user.profile
                and user.profile.verification_status == "approved")


# ------------------------------------------------------------------ instantané, versions et validation
def snapshot(user):
    p = get(user)
    return {"first_name": user.first_name, "last_name": user.last_name, "photo_key": p.photo_key,
            "tutor_kind": p.tutor_kind, "headline": p.headline, "bio": p.bio, "methods": p.methods,
            "experience_years": p.experience_years, "specialty": p.specialty, "subjects": list(p.subjects or []),
            "cycles": list(p.cycles or []), "classes": list(p.classes or []), "zones": list(p.zones or []),
            "formulas": list(p.formulas or []), "languages": list(p.languages or []), "travel_note": p.travel_note,
            "region": p.region, "departement": p.departement, "commune": p.commune,
            "qualifications": [{"title": q.title, "institution": q.institution, "year": q.year,
                                "verified": q.verified} for q in qualifications(user.id)],
            "experiences": [{"title": e.title, "organization": e.organization, "start": e.start_year,
                             "end": e.end_year, "description": e.description} for e in experiences(user.id)]}


def public_snapshot(user):
    """Ce qui est publié : nom affiché « Prénom N. », jamais téléphone, email ni quartier."""
    s = snapshot(user)
    s["display_name"] = f"{s['first_name']} {s['last_name'][:1] + '.' if s['last_name'] else ''}".strip()
    s.pop("last_name", None)
    s["approved_at"] = utcnow().isoformat()
    return s


def _maybe_resubmit(user, before):
    if before is None:
        return
    after = snapshot(user)
    changed = [k for k, v in after.items() if before.get(k) != v]
    if changed and get(user).verification_status == "approved":
        submit_for_validation(user, changed)


def submit_for_validation(user, changed, force=False):
    """Nouvelle version ; si le profil est déjà publié, la nouvelle version passe en revue avant d'être affichée
    (l'ancienne reste visible entre-temps)."""
    if not user.is_tutor:
        return
    p = get(user)
    validation.record_version("profile", p, user, snapshot(user), changed=None)
    if force or p.verification_status == "approved":
        validation.submit("profile", p, user.id, "UPDATE" if p.validated_version else "CREATE")


def load(entity_id):
    return Session.get(Profile, entity_id)


def owner_link(profile):
    return "/enseignant/profil"


def validation_payload(profile):
    user = profile.user
    snap = snapshot(user)
    texts = [snap["headline"], snap["bio"], snap["methods"], snap["travel_note"]] + \
        [f"{q['title']} — {q['institution']} ({q['year']})" for q in snap["qualifications"]] + \
        [f"{e['title']} chez {e['organization']} : {e['description']}" for e in snap["experiences"]]
    return {"owner_type": user.role, "data": {k: v for k, v in snap.items() if k != "photo_key"},
            "description": snap["bio"], "texts": [t for t in texts if t],
            "images": [snap["photo_key"]] if snap["photo_key"] else [],
            "publication": {"public_profile": True, "role": "tutor", "works_with_minors": True}}


def local_checks(profile):
    user, findings = profile.user, []
    exps = experiences(user.id)
    years = [e.start_year for e in exps if e.start_year]
    if years and profile.experience_years > (date.today().year - min(years)) + 3 and profile.experience_years > 3:
        findings.append({"category": "EXPERIENCE_DURATION_MISMATCH", "severity": "MEDIUM",
                         "description": f"{profile.experience_years} ans déclarés, expériences depuis {min(years)}."})
    if not profile.photo_key:
        findings.append({"category": "MISSING_PHOTO", "severity": "LOW", "description": "Pas de photo de profil."})
    if not any(d.kind == "identity" for d in documents(user.id)):
        findings.append({"category": "MISSING_IDENTITY", "severity": "HIGH",
                         "description": "Aucune pièce d'identité transmise."})
    if not qualifications(user.id):
        findings.append({"category": "MISSING_QUALIFICATION", "severity": "MEDIUM",
                         "description": "Aucun diplôme déclaré."})
    return findings


def on_decision(profile, decision, req):
    """Mise à jour d'un profil déjà vérifié : la nouvelle version n'est publiée qu'une fois approuvée."""
    if decision == "approved" and profile.verification_status == "approved":
        profile.public = {**public_snapshot(profile.user), "version": req.entity_version}


# ------------------------------------------------------------------ profil public
def public_tutor(user_id_or_pseudo):
    user = Session.get(User, user_id_or_pseudo or "") or \
        Session.scalar(select(User).where(User.pseudo == (user_id_or_pseudo or "")))
    if not is_listed(user):
        raise NotFound("Enseignant introuvable.")
    return user


def is_listed(user):
    return bool(is_verified(user) and user.profile.public)


def card(user):
    """Résumé public d'un enseignant (annuaire, résultats, réservation) — données validées uniquement."""
    p = user.profile
    pub = p.public or {}
    return {"id": user.id, "name": pub.get("display_name") or user.display_name, "photo_key": pub.get("photo_key"),
            "headline": pub.get("headline", ""), "specialty": pub.get("specialty", ""),
            "subjects": pub.get("subjects", []), "cycles": pub.get("cycles", []), "zones": pub.get("zones", []),
            "formulas": [f for f in pub.get("formulas", []) if f in (p.formulas or [])],
            "experience_years": pub.get("experience_years", 0), "rating": round(p.rating_avg or 0, 1),
            "rating_count": p.rating_count, "region": p.region, "departement": p.departement,
            "commune": p.commune, "languages": pub.get("languages", [])}


# ------------------------------------------------------------------ données personnelles (loi 2008-12)
def export_data(user):
    from . import learners as learners_svc
    p = get(user)
    data = {"compte": {"email": user.email, "nom_utilisateur": user.pseudo, "role": user.role, "etat": user.state,
                       "cree_le": user.created_at.isoformat(), "telephone": user.phone},
            "profil": {**snapshot(user), "quartier": p.quartier, "code_postal": p.postal_code,
                       "verification": p.verification_status, "versement": p.payout_method},
            "apprenants": [{"prenom": lr.first_name, "nom": lr.last_name, "classe": lr.class_code,
                            "besoins": lr.needs, "objectif": lr.goal} for lr in learners_svc.of(user)],
            "consentements": [{"type": c.kind, "version": c.version, "accorde": c.granted,
                               "le": c.created_at.isoformat()}
                              for c in Session.scalars(select(Consent).where(Consent.user_id == user.id))],
            "inscriptions": [e.number for e in Session.scalars(select(Enrollment).where(
                (Enrollment.payer_id == user.id) | (Enrollment.tutor_id == user.id)))],
            "avis_rediges": [r.comment for r in Session.scalars(select(Review).where(Review.author_id == user.id))],
            "justificatifs": [{"type": d.kind, "statut": d.status, "conserve": bool(d.file_key)}
                              for d in documents(user.id)]}
    from ..models import Message
    data["messages_envoyes"] = Session.query(Message).filter(Message.sender_id == user.id).count()
    audit(user, "account.data_exported", "user", user.id)
    emit("privacy.exported", user.id, user_id=user.id)
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def delete_account(user, password):
    """Suppression demandée : refusée tant qu'une prestation payée est en cours (obligations comptables) ;
    sinon anonymisation, profils retirés, justificatifs supprimés, sessions fermées. Les écritures comptables
    et l'historique des paiements sont conservés (obligation légale), sans données identifiantes."""
    from werkzeug.security import check_password_hash
    if not check_password_hash(user.password_hash or "", password or ""):
        raise DomainError("Mot de passe incorrect.")
    active = Session.scalar(select(Enrollment.id).where(
        (Enrollment.payer_id == user.id) | (Enrollment.tutor_id == user.id),
        Enrollment.status.in_(("active", "awaiting_payment"))).limit(1))
    if active:
        raise DomainError("Des cours sont en cours : terminez-les ou annulez-les avant de supprimer le compte.")
    from . import identity, learners as learners_svc, storage
    for lr in learners_svc.of(user):
        learners_svc.anonymize(lr)
    p = get(user)
    for f in ("headline", "bio", "methods", "travel_note", "quartier", "payout_phone"):
        setattr(p, f, "")
    p.photo_key, p.public, p.zones, p.verification_status = None, {}, [], "not_submitted"
    for d in documents(user.id):
        if d.file_key:
            storage.delete(d.file_key)
        d.file_key = None
    for q in qualifications(user.id):
        Session.delete(q)
    for e in experiences(user.id):
        Session.delete(e)
    anon = f"supprime-{user.id[-10:]}"
    user.email, user.pseudo, user.first_name, user.last_name, user.phone = f"{anon}@supprime.invalid", anon, "", "", ""
    user.password_hash, user.state, user.state_reason = None, "deactivated", "Suppression demandée par l'utilisateur"
    for s in identity.sessions(user):
        s.revoked_at = utcnow()
    audit(user, "account.deleted", "user", user.id)
    emit("privacy.deleted", user.id, user_id=user.id)

