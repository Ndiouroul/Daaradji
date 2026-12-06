"""Contrôle d'accès (README §9, §14, règles 16 à 18), vérifié côté serveur à chaque action.

Deux familles indépendantes :
- rôle principal du compte : apprenant, parent, enseignant, établissement scolaire, centre de formation ;
- rôles d'exploitation (globaux, tracés) : admin, moderator (vérifications, pédagogie, modération),
  accountant (finance), support.
Les membres d'un établissement (administration, coordination, enseignants, finance) ont en plus un rôle dans le
périmètre de cet établissement (InstitutionMember) : un établissement ne voit que ses propres données (règle 18).

Une ressource étrangère répond « introuvable » (404) plutôt que « interdit », pour ne pas révéler son existence.
"""
from ..utils import DomainError, Forbidden, NotFound, utcnow

ACCOUNT_ROLES = {"learner": "Apprenant", "parent": "Parent / responsable légal", "tutor": "Enseignant",
                 "institution": "Établissement scolaire", "training_center": "Centre de formation"}
PRO_ROLES = {k: ACCOUNT_ROLES[k] for k in ("tutor", "institution", "training_center")}
ROLES = {"admin": "Administration", "moderator": "Vérifications, pédagogie et modération",
         "accountant": "Finance et comptabilité", "support": "Support"}
ROLE_SCOPES = {r: ("global",) for r in ROLES}
INSTITUTION_ROLES = {"admin": "Administration", "coordinator": "Coordination pédagogique", "teacher": "Enseignant",
                     "finance": "Finance"}

PERMISSIONS = {
    "profile.edit": "Gérer son profil", "messages.use": "Messagerie", "learners.manage": "Gérer des apprenants",
    "lessons.book": "Réserver et payer des cours", "reviews.write": "Évaluer une prestation",
    "assessments.take": "Passer des évaluations", "teach": "Enseigner (profil, groupes, séances)",
    "availability.manage": "Disponibilités", "assessments.manage": "Créer des évaluations",
    "resources.publish": "Publier des ressources", "paths.manage": "Parcours pédagogiques",
    "earnings.view": "Revenus et retraits", "institution.manage": "Gérer un établissement",
    "offerings.manage": "Programmes et formations", "accounting.view": "Comptabilité de son activité",
}
ROLE_PERMISSIONS = {
    "learner": ["profile.edit", "messages.use", "learners.manage", "lessons.book", "reviews.write",
                "assessments.take"],
    "parent": ["profile.edit", "messages.use", "learners.manage", "lessons.book", "reviews.write"],
    "tutor": ["profile.edit", "messages.use", "teach", "availability.manage", "assessments.manage",
              "resources.publish", "paths.manage", "earnings.view", "offerings.manage", "accounting.view"],
    "institution": ["profile.edit", "messages.use", "institution.manage", "offerings.manage", "resources.publish",
                    "assessments.manage", "earnings.view", "accounting.view"],
    "training_center": ["profile.edit", "messages.use", "institution.manage", "offerings.manage",
                        "resources.publish", "assessments.manage", "earnings.view", "accounting.view"],
}


def active_roles(user):
    if not user:
        return []
    now = utcnow()
    return [r for r in user.roles if r.active and (r.expires_at is None or r.expires_at > now)]


def role_names(user):
    return {r.role for r in active_roles(user)}


def has_role(user, *roles):
    return bool(role_names(user) & set(roles))


def is_staff(user):
    return bool(role_names(user))


def require(condition, message="Action non autorisée."):
    if not condition:
        raise Forbidden(message)


def can_moderate(user):
    return has_role(user, "admin", "moderator")


def can_finance(user):
    return has_role(user, "admin", "accountant")


def operational(user):
    return bool(user and user.state == "active")


def can(user, perm):
    if not user or user.state not in ("active", "profile_incomplete"):
        return False
    if user.state == "profile_incomplete" and perm != "profile.edit":
        return False
    if perm in ROLE_PERMISSIONS.get(user.role, ()):
        return True
    # Un enseignant membre actif d'un établissement enseigne aussi pour lui ; un membre « coordination » ou
    # « administration » gère les programmes de son établissement.
    if perm in ("offerings.manage", "resources.publish", "assessments.manage") and user.role != "learner":
        from . import institutions
        return bool(institutions.memberships(user, roles=("admin", "coordinator")))
    return False


def require_perm(user, perm):
    if not user:
        raise Forbidden("Connexion requise.")
    if user.state == "profile_incomplete" and perm != "profile.edit":
        raise DomainError("Complétez d'abord votre profil.")
    if not can(user, perm):
        raise Forbidden("Votre type de compte ne permet pas cette action.")
    from . import trust
    kind = {"messages.use": "messaging", "lessons.book": "booking"}.get(perm)
    if kind and trust.restricted(user.id, kind):
        raise Forbidden("Cette fonctionnalité est restreinte sur votre compte. Contactez le support.")


def owned(user, obj, field="owner_id"):
    """Ressource appartenant à la personne, sinon « introuvable » (pas d'énumération)."""
    if obj is None or getattr(obj, field, None) != getattr(user, "id", None):
        raise NotFound("Élément introuvable.")
    return obj


# ------------------------------------------------------------------ apprenants (règles 2, 16, 17)
def manages_learner(user, learner):
    """Le parent responsable ou l'apprenant lui-même (compte personnel)."""
    if not user or not learner:
        return False
    return learner.guardian_id == user.id or learner.user_id == user.id


def is_guardian(user, learner):
    return bool(user and learner and learner.guardian_id == user.id)


def tutor_of(user, learner):
    """Un enseignant n'accède qu'aux apprenants qu'il suit (inscription active ou passée) — règle 17."""
    if not user or not learner or user.role != "tutor":
        return False
    from sqlalchemy import select

    from ..db import Session
    from ..models import Enrollment
    return bool(Session.scalar(select(Enrollment.id).where(
        Enrollment.learner_id == learner.id, Enrollment.tutor_id == user.id,
        Enrollment.status.in_(("active", "completed", "awaiting_payment")))))


def institution_of(user, learner):
    """Un membre d'établissement n'accède qu'aux apprenants inscrits dans son établissement — règle 18."""
    from sqlalchemy import select

    from ..db import Session
    from ..models import Enrollment
    from . import institutions
    ids = [m.institution_id for m in institutions.memberships(user)]
    if not ids:
        return False
    return bool(Session.scalar(select(Enrollment.id).where(Enrollment.learner_id == learner.id,
                                                           Enrollment.institution_id.in_(ids))))


def can_view_learner(user, learner):
    if not user or not learner:
        return False
    return (manages_learner(user, learner) or tutor_of(user, learner) or institution_of(user, learner)
            or has_role(user, "admin", "moderator", "support"))


def require_learner(user, learner, manage=False):
    ok = manages_learner(user, learner) if manage else can_view_learner(user, learner)
    if not ok:
        raise NotFound("Apprenant introuvable.")
    return learner
