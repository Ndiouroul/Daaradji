"""Apprenants et familles (README §2.1, §2.2, §8.3, règles 2 et 16).

- Un parent gère plusieurs enfants (profils sans compte) ; il donne l'autorisation parentale au moment de
  l'ajout, consentement horodaté.
- Un mineur qui s'inscrit seul indique l'email de son responsable : un lien d'acceptation à usage unique lui
  est envoyé. Tant que le responsable n'a pas accepté, le mineur ne peut ni réserver, ni payer, ni écrire à un
  enseignant (il peut consulter et s'auto-évaluer).
- Seul le prénom et l'initiale du nom d'un apprenant sont montrés aux personnes non autorisées.
"""
from datetime import date, timedelta

from flask import current_app
from sqlalchemy import or_, select

from ..db import Session
from ..models import Learner, User
from ..utils import Conflict, DomainError, NotFound, clean_email, sha256, token, utcnow
from . import access, mailer, referentials, settings as app_settings
from .common import audit, emit, notify


def of(user):
    """Apprenants gérés par la personne (ses enfants, ou elle-même)."""
    if not user:
        return []
    return Session.scalars(select(Learner).where(or_(Learner.guardian_id == user.id, Learner.user_id == user.id),
                                                 Learner.status == "active").order_by(Learner.created_at)).all()


def own_learner(user):
    """Profil d'apprenant attaché au compte personnel (rôle « learner »)."""
    return Session.scalar(select(Learner).where(Learner.user_id == user.id, Learner.status == "active"))


def get(user, learner_id, manage=False):
    lr = Session.get(Learner, learner_id or "")
    if not lr or lr.status != "active":
        raise NotFound("Apprenant introuvable.")
    return access.require_learner(user, lr, manage=manage)


def default_for(user):
    rows = of(user)
    return rows[0] if rows else None


def can_act(user, learner):
    """Réserver, payer, écrire : un mineur doit avoir l'accord de son responsable."""
    if not access.manages_learner(user, learner):
        return False
    if learner.user_id == user.id and learner.is_minor:
        return bool(learner.guardian_id and learner.guardian_consent_at)
    return True


def require_act(user, learner):
    if not can_act(user, learner):
        if learner and learner.user_id == user.id and learner.is_minor:
            raise DomainError("Ton responsable légal doit d'abord accepter ton inscription (lien envoyé par email).")
        raise NotFound("Apprenant introuvable.")


def _apply(lr, form, user):
    from . import profiles
    lr.first_name = profiles._name(form.get("first_name"), "Prénom")
    lr.last_name = " ".join((form.get("last_name") or "").split())[:80]
    year = profiles._year(form.get("birth_year"), "Année de naissance", 1940, date.today().year - 2)
    if year is None:
        raise DomainError("Année de naissance requise.")
    lr.birth_year = year
    lr.is_minor = date.today().year - year < app_settings.current()["privacy"]["adult_age"]
    for k, v in profiles.read_learner(form).items():
        setattr(lr, k, v)
    if form.get("same_locality") == "1" and user.profile and user.profile.commune:
        for k in ("region", "departement", "commune", "quartier", "postal_code"):
            setattr(lr, k, getattr(user.profile, k))
    else:
        for k, v in referentials.read_locality(form).items():
            setattr(lr, k, v)
    lr.needs_visible = form.get("needs_visible", "1") == "1"


def add_child(user, form, origin=""):
    """Un parent ajoute un enfant ; l'autorisation parentale explicite est obligatoire."""
    access.require_perm(user, "learners.manage")
    if user.role != "parent":
        raise DomainError("Seul un compte parent ajoute des enfants.")
    if form.get("guardian_consent") != "1":
        raise DomainError("Confirmez être le responsable légal et autoriser l'accompagnement de l'enfant.")
    if len(of(user)) >= 12:
        raise DomainError("Nombre maximal d'enfants atteint.")
    lr = Learner(guardian_id=user.id)
    _apply(lr, form, user)
    lr.guardian_consent_at = utcnow()
    Session.add(lr)
    Session.flush()
    from .profiles import record_consent
    record_consent(user, "guardian", origin, learner=lr)
    audit(user, "learner.created", "learner", lr.id)
    emit("learner.created", lr.id, guardian_id=user.id, class_code=lr.class_code)
    return lr


def update(user, learner_id, form):
    lr = get(user, learner_id, manage=True)
    _apply(lr, form, user)
    audit(user, "learner.updated", "learner", lr.id)
    emit("learner.updated", lr.id, class_code=lr.class_code, needs=list(lr.needs or []))
    return lr


def archive(user, learner_id):
    lr = get(user, learner_id, manage=True)
    if lr.user_id == user.id:
        raise DomainError("Votre propre profil d'apprenant se supprime avec votre compte.")
    from ..models import Enrollment
    if Session.scalar(select(Enrollment.id).where(Enrollment.learner_id == lr.id,
                                                  Enrollment.status.in_(("active", "awaiting_payment")))):
        raise DomainError("Des cours sont en cours pour cet enfant.")
    lr.status = "archived"
    audit(user, "learner.archived", "learner", lr.id)


def set_restriction(user, learner_id, key, allowed):
    """Le responsable peut restreindre la messagerie de l'enfant ou la visibilité de ses besoins."""
    lr = get(user, learner_id, manage=True)
    if not access.is_guardian(user, lr):
        raise DomainError("Réservé au responsable légal.")
    if key == "needs_visible":
        lr.needs_visible = bool(allowed)
    elif key in ("messaging", "classroom_chat"):
        lr.restrictions = {**(lr.restrictions or {}), key: bool(allowed)}
    else:
        raise DomainError("Réglage inconnu.")
    audit(user, "learner.restriction", "learner", lr.id, after={key: bool(allowed)})


# ------------------------------------------------------------------ responsable d'un mineur inscrit seul
def invite_guardian(user, lr, email, base_url=None):
    email = clean_email(email)
    if email == (user.email or "").lower():
        raise DomainError("L'email du responsable doit être différent du tien.")
    raw = token(32)
    lr.guardian_invite_email = email
    lr.guardian_invite_hash = sha256(raw)
    lr.guardian_invite_expires = utcnow() + timedelta(days=7)
    base = base_url or current_app.config.get("PUBLIC_BASE_URL") or ""
    link = f"{base}/responsable/{raw}"
    mailer.send_email(email, f"{lr.first_name} souhaite utiliser DARRAJII-XAMXAM", "guardian_invite", link=link,
                      child=lr.first_name, text=f"{lr.first_name} vous désigne comme responsable légal sur "
                      f"DARRAJII-XAMXAM. Pour accepter (ou refuser) : {link}")
    audit(user, "learner.guardian_invited", "learner", lr.id)


def invitation(raw):
    lr = Session.scalar(select(Learner).where(Learner.guardian_invite_hash == sha256(raw or "")))
    if not raw or not lr or not lr.guardian_invite_expires or lr.guardian_invite_expires < utcnow():
        raise DomainError("Ce lien est invalide ou expiré.")
    return lr


def accept_guardian(guardian, raw, accept, origin=""):
    """Le responsable, connecté avec un compte parent dont l'email est celui invité, accepte ou refuse."""
    lr = invitation(raw)
    if guardian.role != "parent":
        raise DomainError("Connectez-vous avec un compte parent pour accepter.")
    if (guardian.email or "").lower() != lr.guardian_invite_email:
        raise NotFound("Invitation introuvable pour ce compte.")
    if lr.guardian_id and lr.guardian_id != guardian.id:
        raise Conflict("Un autre responsable est déjà rattaché.")
    lr.guardian_invite_hash, lr.guardian_invite_expires = "", None
    from .profiles import record_consent
    if accept:
        lr.guardian_id, lr.guardian_consent_at = guardian.id, utcnow()
        record_consent(guardian, "guardian", origin, learner=lr)
        notify(lr.user_id, "family", "Ton responsable a accepté ton inscription.", link="/espace")
    else:
        record_consent(guardian, "guardian", origin, learner=lr, granted=False)
        notify(lr.user_id, "family", "Ton responsable n'a pas accepté ton inscription.", link="/espace")
    audit(guardian, f"learner.guardian_{'accepted' if accept else 'refused'}", "learner", lr.id)
    emit("learner.guardian_consent", lr.id, granted=bool(accept))
    return lr


def revoke_consent(guardian, learner_id, origin=""):
    """Retrait de l'autorisation parentale : le compte personnel du mineur ne peut plus agir."""
    lr = get(guardian, learner_id, manage=True)
    if not access.is_guardian(guardian, lr):
        raise DomainError("Réservé au responsable légal.")
    lr.guardian_consent_at = None
    from .profiles import record_consent
    record_consent(guardian, "guardian", origin, learner=lr, granted=False)
    audit(guardian, "learner.guardian_revoked", "learner", lr.id)


def anonymize(lr):
    lr.first_name, lr.last_name, lr.need_note, lr.quartier = "Apprenant", "", "", ""
    lr.guardian_invite_email, lr.guardian_invite_hash, lr.status = "", "", "archived"


def guardian_of(learner):
    return Session.get(User, learner.guardian_id) if learner and learner.guardian_id else None


def contacts_for(learner):
    """Comptes à prévenir pour un apprenant (responsable et/ou compte personnel)."""
    return [x for x in dict.fromkeys([learner.guardian_id, learner.user_id]) if x]
