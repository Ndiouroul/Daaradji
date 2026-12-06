"""Ressources pédagogiques (README §4.7, règle 14).

Types : PDF, fiche de cours, exercice, corrigé, présentation, vidéo, audio, annales, quiz.
Visibilité : publique, inscrits, apprenants d'un groupe, apprenants de l'enseignant, programme payant.
Le fichier n'est jamais servi par une URL publique : chaque téléchargement vérifie les droits
(``can_access``) et passe par l'application. Les PDF sont convertis en pages image par le worker (annotation en
classe virtuelle).
"""
from sqlalchemy import select

from ..db import Session
from ..models import Enrollment, Institution, Offering, Resource, TutorGroup
from ..utils import DomainError, NotFound
from . import access, curriculum, learners as learners_svc, referentials
from .common import audit, emit

KINDS = {"pdf": "Document PDF", "sheet": "Fiche de cours", "exercise": "Exercice", "correction": "Corrigé",
         "presentation": "Présentation", "video": "Vidéo", "audio": "Audio", "annals": "Annales", "quiz": "Quiz"}
VISIBILITY = {"public": "Publique", "registered": "Utilisateurs inscrits", "group": "Apprenants d'un groupe",
              "my_learners": "Mes apprenants", "offering": "Programme payant"}
EXTENSIONS = {"pdf": {"pdf"}, "image": {"png", "jpg", "jpeg", "webp"}, "audio": {"mp3", "ogg", "m4a"},
              "video": {"mp4", "webm"}}
MAX_MB = {"video": 200, "audio": 40}


def save(user, form, files=None, resource_id=None):
    access.require_perm(user, "resources.publish")
    r = Session.get(Resource, resource_id) if resource_id else None
    if resource_id and (not r or r.owner_id != user.id):
        raise NotFound("Ressource introuvable.")
    title = (form.get("title") or "").strip()[:160]
    if len(title) < 3:
        raise DomainError("Titre requis.")
    kind = form.get("kind") if form.get("kind") in KINDS else "pdf"
    vis = form.get("visibility") if form.get("visibility") in VISIBILITY else "my_learners"
    subject = form.get("subject") if form.get("subject") in referentials.subject_map() else ""
    class_code = form.get("class_code") if curriculum.class_info(form.get("class_code") or "") else ""
    group_id = offering_id = None
    if vis == "group":
        g = Session.get(TutorGroup, form.get("group_id") or "")
        if not g or g.tutor_id != user.id:
            raise DomainError("Choisissez l'un de vos groupes.")
        group_id = g.id
    if vis == "offering":
        o = Session.get(Offering, form.get("offering_id") or "")
        from . import institutions
        ins = Session.get(Institution, o.institution_id) if o and o.institution_id else None
        if not o or not (o.tutor_id == user.id or institutions.member_role(user, ins) in ("admin", "coordinator")):
            raise DomainError("Choisissez un programme dont vous êtes responsable.")
        offering_id = o.id
    if r is None:
        r = Resource(owner_id=user.id, title=title, kind=kind)
        Session.add(r)
        Session.flush()
    upload = files.get("file") if files else None
    if upload and upload.filename:
        from . import storage
        from ..models import MediaFile
        family = "video" if kind == "video" else "audio" if kind == "audio" else None
        allowed = EXTENSIONS[family] if family else EXTENSIONS["pdf"] | EXTENSIONS["image"]
        key = storage.save_upload(upload, f"resources/{r.id}", allowed=allowed, max_mb=MAX_MB.get(family, 25))
        data_size = storage.size(key)
        ext = key.rsplit(".", 1)[-1]
        from .media import MIME
        r.file_key, r.mime, r.size, r.pages = key, MIME.get(ext, storage.mime_of(key)), data_size, []
        Session.add(MediaFile(owner_id=user.id, storage_key=key, original_filename=upload.filename[:160],
                              mime_type=r.mime, size=data_size, visibility="private"))
        if ext == "pdf":
            from .jobs import enqueue_pdf
            enqueue_pdf(r.id)
    elif r.file_key is None and kind not in ("quiz",) and not (form.get("description") or "").strip():
        raise DomainError("Ajoutez un fichier ou un contenu.")
    r.title, r.kind, r.visibility, r.subject, r.class_code = title, kind, vis, subject, class_code
    r.description = (form.get("description") or "").strip()[:8000]
    r.group_id, r.offering_id = group_id, offering_id
    Session.flush()
    audit(user, "resource.saved", "resource", r.id, after={"visibility": vis})
    emit("resource.published", r.id, owner_id=user.id, subject=subject, visibility=vis)
    return r


def hide(user, resource_id, hidden=True):
    r = Session.get(Resource, resource_id or "")
    if not r or (r.owner_id != user.id and not access.can_moderate(user)):
        raise NotFound("Ressource introuvable.")
    r.status = "hidden" if hidden else "published"
    audit(user, f"resource.{'hidden' if hidden else 'published'}", "resource", r.id)


def can_access(user, r):
    if not r:
        return False
    if user and (r.owner_id == user.id or access.can_moderate(user)):
        return True
    if r.status != "published":
        return False
    if r.visibility == "public":
        return True
    if not user or user.state != "active":
        return False
    if r.visibility == "registered":
        return True
    learner_ids = [lr.id for lr in learners_svc.of(user)]
    if not learner_ids:
        return False
    q = select(Enrollment.id).where(Enrollment.learner_id.in_(learner_ids),
                                    Enrollment.status.in_(("active", "completed")))
    if r.visibility == "group":
        q = q.where(Enrollment.group_id == r.group_id)
    elif r.visibility == "my_learners":
        q = q.where(Enrollment.tutor_id == r.owner_id)
    elif r.visibility == "offering":
        q = q.where(Enrollment.offering_id == r.offering_id, Enrollment.sessions_paid > 0)
    else:
        return False
    return bool(Session.scalar(q.limit(1)))


def get(user, resource_id):
    r = Session.get(Resource, resource_id or "")
    if not can_access(user, r):
        raise NotFound("Ressource introuvable.")
    return r


def mine(user):
    return Session.scalars(select(Resource).where(Resource.owner_id == user.id)
                           .order_by(Resource.created_at.desc())).all()


def library(user, subject=None, class_code=None, kind=None, limit=100):
    """Ressources accessibles à la personne (publiques + celles de ses enseignants / groupes / programmes)."""
    q = select(Resource).where(Resource.status == "published")
    if subject:
        q = q.where(Resource.subject == subject)
    if class_code:
        q = q.where(Resource.class_code == class_code)
    if kind in KINDS:
        q = q.where(Resource.kind == kind)
    rows = Session.scalars(q.order_by(Resource.created_at.desc()).limit(500)).all()
    return [r for r in rows if can_access(user, r)][:limit]


def downloaded(r):
    r.downloads = (r.downloads or 0) + 1
