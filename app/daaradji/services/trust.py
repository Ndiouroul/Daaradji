"""Confiance (README §8.2, §8.3, règles 11 et 16) : avis, signalements, incidents, restrictions, favoris.

- Un avis n'est possible que sur une prestation admissible : une inscription dont au moins une séance a été
  réalisée (règle 11), une seule fois par inscription, par la famille qui l'a suivie.
- Signalements : profil, établissement, ressource, message, avis, comportement, classe virtuelle, programme.
  Un signalement « sécurité d'un mineur » ouvre automatiquement un incident de gravité élevée.
- Restrictions de compte (messagerie, réservation, classe, totale) décidées et tracées par la modération.
"""
from sqlalchemy import func, select

from ..db import Session
from ..models import (Enrollment, Favorite, Incident, Institution, Lesson, LessonParticipant, Message, Offering,
                      Profile, Report, Resource, Review, TutorGroup, User, UserRestriction)
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import access, referentials
from .common import audit, emit, next_number, notify, notify_many

CRITERIA = {
    "tutor": [("pedagogy", "Pédagogie"), ("punctuality", "Ponctualité"), ("communication", "Communication"),
              ("progress", "Progrès constatés")],
    "institution": [("organization", "Organisation"), ("teaching", "Qualité de l'enseignement"),
                    ("communication", "Communication"), ("value", "Rapport qualité-prix")],
}
REPORT_TARGETS = {"profile": "Profil d'enseignant", "institution": "Établissement", "resource": "Ressource",
                  "message": "Message", "review": "Avis", "behavior": "Comportement", "classroom": "Classe virtuelle",
                  "offering": "Programme", "group": "Groupe"}
RESTRICTIONS = {"messaging": "Messagerie", "booking": "Réservations", "classroom": "Classe virtuelle",
                "all": "Compte entier"}
SEVERITIES = {"low": "Faible", "medium": "Moyenne", "high": "Élevée", "critical": "Critique"}


# ------------------------------------------------------------------ avis (règle 11)
def _completed_sessions(e):
    return Session.scalar(select(func.count()).select_from(LessonParticipant).join(
        Lesson, Lesson.id == LessonParticipant.lesson_id).where(
        LessonParticipant.enrollment_id == e.id, Lesson.status == "completed")) or 0


def review(author, enrollment_id, form):
    access.require_perm(author, "reviews.write")
    e = Session.get(Enrollment, enrollment_id or "")
    if not e or not (e.payer_id == author.id or access.manages_learner(author, e.learner)):
        raise NotFound("Cours introuvable.")
    if _completed_sessions(e) < 1:
        raise DomainError("Vous pourrez évaluer après la première séance réalisée.")
    if Session.scalar(select(Review.id).where(Review.author_id == author.id, Review.context_type == "enrollment",
                                              Review.context_id == e.id)):
        raise Conflict("Vous avez déjà évalué ce cours.")
    service = "institution" if e.institution_id else "tutor"
    target = Session.get(Institution, e.institution_id).owner_id if e.institution_id else e.tutor_id
    try:
        rating = int(form.get("rating") or 0)
    except ValueError:
        rating = 0
    if not 1 <= rating <= 5:
        raise DomainError("Note de 1 à 5 étoiles.")
    criteria = {}
    for code, _ in CRITERIA[service]:
        v = form.get(f"c_{code}")
        if v:
            try:
                n = int(v)
            except ValueError:
                continue
            if 1 <= n <= 5:
                criteria[code] = n
    comment = (form.get("comment") or "").strip()[:2000]
    from .messaging import CONTACT_RE
    if CONTACT_RE.search(comment):
        raise DomainError("Retirez les coordonnées de votre commentaire.")
    r = Review(author_id=author.id, target_user_id=target, service_type=service, context_type="enrollment",
               context_id=e.id, criteria=criteria, rating=rating, comment=comment)
    Session.add(r)
    Session.flush()
    refresh_rating(target)
    notify(target, "review", f"Nouvel avis : {rating}/5", comment[:140], link="/enseignant/statistiques")
    audit(author, "review.created", "review", r.id, after={"rating": rating})
    emit("review.created", r.id, target_user_id=target, rating=rating)
    return r


def refresh_rating(user_id):
    avg, count = Session.execute(select(func.avg(Review.rating), func.count()).where(
        Review.target_user_id == user_id, Review.status == "published")).one()
    p = Session.scalar(select(Profile).where(Profile.user_id == user_id))
    if p:
        p.rating_avg, p.rating_count = round(float(avg or 0), 2), int(count or 0)


def summary(user_id):
    rows = Session.scalars(select(Review).where(Review.target_user_id == user_id, Review.status == "published")
                           .order_by(Review.created_at.desc())).all()
    dist = {i: 0 for i in range(5, 0, -1)}
    per = {}
    for r in rows:
        dist[r.rating] = dist.get(r.rating, 0) + 1
        for k, v in (r.criteria or {}).items():
            per.setdefault(k, []).append(v)
    avg = round(sum(r.rating for r in rows) / len(rows), 2) if rows else 0
    return {"avg": avg, "count": len(rows), "distribution": dist, "reviews": rows[:50],
            "criteria": {k: round(sum(v) / len(v), 1) for k, v in per.items()}}


def reviewable(user):
    done = {r.context_id for r in Session.scalars(select(Review).where(Review.author_id == user.id,
                                                                       Review.context_type == "enrollment"))}
    from . import courses
    return [e for e in courses.for_family(user, statuses=("active", "completed"))
            if e.id not in done and _completed_sessions(e) >= 1]


def author_label(r):
    """Auteur d'un avis : prénom + initiale (jamais d'identité complète)."""
    u = Session.get(User, r.author_id)
    if not u:
        return "Membre"
    return f"{u.first_name} {u.last_name[:1] + '.' if u.last_name else ''}".strip() or "Membre"


def moderate_review(actor, review_id, action, note):
    access.require(access.can_moderate(actor), "Action réservée à la modération.")
    r = Session.get(Review, review_id or "")
    if not r:
        raise NotFound("Avis introuvable.")
    if action not in ("hide", "publish"):
        raise DomainError("Action inconnue.")
    if len((note or "").strip()) < 5:
        raise DomainError("Motif obligatoire.")
    r.status, r.moderation_note = ("hidden" if action == "hide" else "published"), note.strip()[:255]
    refresh_rating(r.target_user_id)
    audit(actor, f"review.{action}", "review", r.id, reason=note)
    return r


def all_reviews(status=None, limit=300):
    q = select(Review)
    if status:
        q = q.where(Review.status == status)
    return Session.scalars(q.order_by(Review.created_at.desc()).limit(limit)).all()


# ------------------------------------------------------------------ signalements et incidents (§8.3)
def moderators():
    from ..models import RoleAssignment
    return list(Session.scalars(select(RoleAssignment.user_id).where(
        RoleAssignment.role.in_(("admin", "moderator")), RoleAssignment.active.is_(True))).unique())


def _target_owner(target_type, target_id):
    """Vérifie l'existence de la cible ; renvoie la personne mise en cause (ou None)."""
    if target_type in ("profile", "behavior"):
        u = Session.get(User, target_id or "")
        return u.id if u else False
    model = {"institution": Institution, "resource": Resource, "message": Message, "review": Review,
             "classroom": Lesson, "offering": Offering, "group": TutorGroup}.get(target_type)
    obj = Session.get(model, target_id or "") if model else None
    if not obj:
        return False
    return getattr(obj, "owner_id", None) or getattr(obj, "sender_id", None) or getattr(obj, "author_id", None) \
        or getattr(obj, "tutor_id", None)


def report(reporter, target_type, target_id, reason, description=""):
    if target_type not in REPORT_TARGETS:
        raise DomainError("Élément inconnu.")
    if reason not in referentials.mapping("report_reason"):
        raise DomainError("Motif invalide.")
    owner = _target_owner(target_type, target_id)
    if owner is False:
        raise NotFound("Élément introuvable.")
    if owner == reporter.id:
        raise DomainError("Vous ne pouvez pas vous signaler vous-même.")
    if Session.scalar(select(Report.id).where(Report.reporter_id == reporter.id, Report.target_type == target_type,
                                              Report.target_id == target_id, Report.status.in_(("open", "in_review")))):
        raise Conflict("Vous avez déjà signalé cet élément.")
    r = Report(reporter_id=reporter.id, target_type=target_type, target_id=target_id, reason=reason,
               description=(description or "").strip()[:3000])
    Session.add(r)
    Session.flush()
    if reason == "minor_safety":
        open_incident(None, {"kind": "safety", "severity": "high", "user_id": owner or "",
                             "description": f"Signalement {REPORT_TARGETS[target_type]} : {r.description}"[:3000]},
                      report=r)
    notify_many(moderators(), "report", f"Signalement : {REPORT_TARGETS[target_type]}",
                referentials.mapping("report_reason").get(reason, reason), link="/admin/moderation")
    audit(reporter, "report.created", "report", r.id, after={"target": f"{target_type}:{target_id}"})
    emit("report.created", r.id, target_type=target_type, reason=reason)
    return r


def handle_report(actor, report_id, status, resolution):
    access.require(access.can_moderate(actor), "Action réservée à la modération.")
    r = Session.get(Report, report_id or "")
    if not r:
        raise NotFound("Signalement introuvable.")
    if status not in ("in_review", "resolved", "rejected"):
        raise DomainError("Statut invalide.")
    if status != "in_review" and len((resolution or "").strip()) < 5:
        raise DomainError("Décrivez la suite donnée.")
    r.status, r.resolution = status, (resolution or "").strip()[:3000]
    r.handled_by_id, r.handled_at = actor.id, utcnow()
    if status in ("resolved", "rejected"):
        notify(r.reporter_id, "report", "Votre signalement a été traité", r.resolution[:200])
    audit(actor, f"report.{status}", "report", r.id, reason=resolution or "")
    return r


def reports(status=None):
    q = select(Report)
    if status:
        q = q.where(Report.status == status)
    return Session.scalars(q.order_by(Report.created_at.desc()).limit(300)).all()


def open_incident(actor, form, report=None):
    if actor is not None:
        access.require(access.can_moderate(actor), "Action réservée à la modération.")
    desc = (form.get("description") or "").strip()[:5000]
    if len(desc) < 10:
        raise DomainError("Décrivez l'incident.")
    kind = form.get("kind") if form.get("kind") in ("inappropriate_behavior", "safety", "fraud", "other") else "other"
    sev = form.get("severity") if form.get("severity") in SEVERITIES else "medium"
    inc = Incident(number=next_number("INC"), report_id=getattr(report, "id", None),
                   user_id=form.get("user_id") or None, learner_id=form.get("learner_id") or None, kind=kind,
                   severity=sev, description=desc, created_by_id=getattr(actor, "id", None),
                   actions=[{"at": utcnow().isoformat(), "by": getattr(actor, "id", "system"), "action": "opened",
                             "note": ""}])
    Session.add(inc)
    Session.flush()
    if sev in ("high", "critical"):
        notify_many(moderators(), "incident", f"Incident {SEVERITIES[sev].lower()} : {inc.number}", desc[:200],
                    link="/admin/moderation?tab=incidents", email=True)
    audit(actor, "incident.opened", "incident", inc.id, after={"severity": sev, "kind": kind},
          actor_type=None if actor else "system")
    return inc


def incident_action(actor, incident_id, action, note):
    access.require(access.can_moderate(actor), "Action réservée à la modération.")
    inc = Session.get(Incident, incident_id or "")
    if not inc:
        raise NotFound("Incident introuvable.")
    note = (note or "").strip()[:1000]
    if len(note) < 5:
        raise DomainError("Note requise.")
    if action not in ("note", "close", "reopen"):
        raise DomainError("Action inconnue.")
    inc.actions = list(inc.actions or []) + [{"at": utcnow().isoformat(), "by": actor.id, "action": action,
                                              "note": note}]
    if action == "close":
        inc.status = "closed"
    elif action == "reopen":
        inc.status = "open"
    audit(actor, f"incident.{action}", "incident", inc.id, reason=note)
    return inc


def incidents(status=None):
    q = select(Incident)
    if status:
        q = q.where(Incident.status == status)
    return Session.scalars(q.order_by(Incident.created_at.desc()).limit(300)).all()


# ------------------------------------------------------------------ restrictions de compte
def restrict(actor, user_id, kind, reason, until=None):
    access.require(access.can_moderate(actor), "Action réservée à la modération.")
    if kind not in RESTRICTIONS:
        raise DomainError("Restriction inconnue.")
    u = Session.get(User, user_id or "")
    if not u or u.id == actor.id:
        raise NotFound("Compte introuvable.")
    if len((reason or "").strip()) < 5:
        raise DomainError("Motif obligatoire.")
    r = UserRestriction(user_id=u.id, kind=kind, reason=reason.strip()[:255], until=until, created_by_id=actor.id)
    Session.add(r)
    if kind == "all":
        from . import identity
        for s in identity.sessions(u):
            s.revoked_at = utcnow()
    notify(u.id, "account", f"Restriction appliquée : {RESTRICTIONS[kind]}", reason, email=True)
    audit(actor, "account.restricted", "user", u.id, after={"kind": kind}, reason=reason)
    return r


def lift(actor, restriction_id):
    access.require(access.can_moderate(actor), "Action réservée à la modération.")
    r = Session.get(UserRestriction, restriction_id or "")
    if not r or not r.active:
        raise NotFound("Restriction introuvable.")
    r.active = False
    audit(actor, "account.restriction_lifted", "user", r.user_id, after={"kind": r.kind})


def restricted(user_id, kind):
    now = utcnow()
    return bool(Session.scalar(select(UserRestriction.id).where(
        UserRestriction.user_id == user_id, UserRestriction.active.is_(True),
        UserRestriction.kind.in_((kind, "all")),
        (UserRestriction.until.is_(None)) | (UserRestriction.until > now)).limit(1)))


def restrictions_of(user_id):
    return Session.scalars(select(UserRestriction).where(UserRestriction.user_id == user_id)
                           .order_by(UserRestriction.created_at.desc())).all()


# ------------------------------------------------------------------ favoris
FAV_TARGETS = {"tutor": "Enseignant", "group": "Groupe", "offering": "Programme", "institution": "Établissement",
               "resource": "Ressource"}


def toggle_favorite(user, target_type, target_id):
    if target_type not in FAV_TARGETS:
        raise DomainError("Élément inconnu.")
    if _target_owner("profile" if target_type == "tutor" else target_type, target_id) is False:
        raise NotFound("Élément introuvable.")
    f = Session.scalar(select(Favorite).where(Favorite.user_id == user.id, Favorite.target_type == target_type,
                                              Favorite.target_id == target_id))
    if f:
        Session.delete(f)
        return False
    Session.add(Favorite(user_id=user.id, target_type=target_type, target_id=target_id))
    return True


def favorites(user, target_type=None):
    q = select(Favorite).where(Favorite.user_id == user.id)
    if target_type:
        q = q.where(Favorite.target_type == target_type)
    return Session.scalars(q.order_by(Favorite.created_at.desc())).all()


def is_favorite(user, target_type, target_id):
    return bool(user and Session.scalar(select(Favorite.id).where(
        Favorite.user_id == user.id, Favorite.target_type == target_type, Favorite.target_id == target_id)))
