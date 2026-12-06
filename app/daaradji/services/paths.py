"""Parcours pédagogiques personnalisés (README §4.4, règle 13).

Un parcours appartient à un apprenant et à l'enseignant qui le suit : objectif général, objectifs
intermédiaires (compétences, chapitres, échéance), matières, fréquence, durée estimée, éléments (chapitres,
ressources, évaluations, exercices). Chaque modification crée une révision (instantané complet + note) : l'historique
de progression est conservé et consultable par la famille.
"""
from datetime import date

from sqlalchemy import func, select

from ..db import Session
from ..models import (Assessment, CurriculumNode, LearningPath, Learner, PathGoal, PathItem, PathRevision, Resource,
                      SkillMastery)
from ..utils import DomainError, NotFound, utcnow
from . import access, curriculum, learners as learners_svc, referentials
from .common import audit, emit, notify_many

ITEM_KINDS = {"chapter": "Chapitre", "resource": "Ressource", "assessment": "Évaluation", "exercise": "Exercice"}
GOAL_STATUS = {"todo": "À faire", "in_progress": "En cours", "reached": "Atteint"}


def _snapshot(p):
    return {"title": p.title, "objective": p.general_objective, "subjects": list(p.subjects or []),
            "frequency": p.frequency, "weeks": p.estimated_weeks, "status": p.status,
            "goals": [{"id": g.id, "title": g.title, "status": g.status, "skills": g.skills, "chapters": g.chapters,
                       "target": g.target_date.isoformat() if g.target_date else None} for g in p.goals],
            "items": [{"kind": i.kind, "ref": i.ref_id, "title": i.title, "status": i.status} for i in p.items]}


def _revise(p, author, note):
    p.version += 1
    Session.flush()
    Session.refresh(p)
    Session.add(PathRevision(path_id=p.id, version=p.version, snapshot=_snapshot(p), note=(note or "")[:255],
                             author_id=getattr(author, "id", None)))
    emit("path.revised", p.id, learner_id=p.learner_id, version=p.version)


def _owned(tutor, path_id):
    p = Session.get(LearningPath, path_id or "")
    if not p or p.tutor_id != tutor.id:
        raise NotFound("Parcours introuvable.")
    return p


def create(tutor, learner_id, form):
    access.require_perm(tutor, "paths.manage")
    lr = Session.get(Learner, learner_id or "")
    if not lr or not access.tutor_of(tutor, lr):
        raise NotFound("Apprenant introuvable.")
    title = (form.get("title") or "").strip()[:160]
    if len(title) < 3:
        raise DomainError("Titre requis.")
    smap = referentials.subject_map()
    subjects = [s for s in (form.getlist("subjects") if hasattr(form, "getlist") else []) if s in smap] or \
        [s for s in (lr.needs or [])[:2] if s in smap]
    try:
        weeks = max(0, min(104, int(form.get("estimated_weeks") or 0)))
    except ValueError:
        raise DomainError("Durée invalide.")
    p = LearningPath(learner_id=lr.id, tutor_id=tutor.id, title=title,
                     general_objective=(form.get("general_objective") or "").strip()[:3000], subjects=subjects,
                     frequency=(form.get("frequency") or "").strip()[:80], estimated_weeks=weeks, version=0)
    Session.add(p)
    Session.flush()
    _revise(p, tutor, "Création du parcours")
    notify_many(learners_svc.contacts_for(lr), "path", f"Nouveau parcours : {title}", link=f"/espace/parcours/{p.id}")
    audit(tutor, "path.created", "learning_path", p.id)
    return p


def update(tutor, path_id, form, note=""):
    p = _owned(tutor, path_id)
    title = (form.get("title") or p.title).strip()[:160]
    p.title = title
    p.general_objective = (form.get("general_objective") or p.general_objective).strip()[:3000]
    p.frequency = (form.get("frequency") or p.frequency or "").strip()[:80]
    if form.get("status") in ("active", "paused", "completed", "archived"):
        p.status = form["status"]
    _revise(p, tutor, note or form.get("note") or "Mise à jour")
    return p


def add_goal(tutor, path_id, form):
    p = _owned(tutor, path_id)
    title = (form.get("title") or "").strip()[:200]
    if len(title) < 3:
        raise DomainError("Intitulé de l'objectif requis.")
    lr = Session.get(Learner, p.learner_id)
    allowed = set()
    for s in p.subjects or []:
        allowed |= {sid for sid, _ in curriculum.skill_options(s, lr.class_code)}
    skills = [x for x in (form.getlist("skills") if hasattr(form, "getlist") else []) if x in allowed][:10]
    target = None
    if form.get("target_date"):
        try:
            target = date.fromisoformat(form["target_date"])
        except ValueError:
            raise DomainError("Date invalide.")
    Session.add(PathGoal(path_id=p.id, title=title, skills=skills, target_date=target, position=len(p.goals)))
    Session.flush()
    _revise(p, tutor, f"Objectif ajouté : {title}")
    return p


def set_goal_status(tutor, path_id, goal_id, status):
    p = _owned(tutor, path_id)
    g = Session.get(PathGoal, goal_id or "")
    if not g or g.path_id != p.id or status not in GOAL_STATUS:
        raise NotFound("Objectif introuvable.")
    g.status = status
    g.reached_at = utcnow() if status == "reached" else None
    _revise(p, tutor, f"Objectif « {g.title} » : {GOAL_STATUS[status].lower()}")
    if status == "reached":
        lr = Session.get(Learner, p.learner_id)
        notify_many(learners_svc.contacts_for(lr), "path", f"Objectif atteint : {g.title} 🎉",
                    link=f"/espace/parcours/{p.id}")
    return g


def add_item(tutor, path_id, form):
    p = _owned(tutor, path_id)
    kind = form.get("kind")
    if kind not in ITEM_KINDS:
        raise DomainError("Type d'élément inconnu.")
    ref, title = form.get("ref_id") or "", (form.get("title") or "").strip()[:200]
    if kind == "chapter":
        n = Session.get(CurriculumNode, ref)
        if not n or n.kind != "chapter":
            raise NotFound("Chapitre introuvable.")
        title = title or curriculum.path(n)
    elif kind == "resource":
        r = Session.get(Resource, ref)
        if not r or r.owner_id != tutor.id:
            raise NotFound("Ressource introuvable.")
        title = title or r.title
    elif kind == "assessment":
        a = Session.get(Assessment, ref)
        if not a or a.owner_id != tutor.id:
            raise NotFound("Évaluation introuvable.")
        title = title or a.title
    if len(title) < 3:
        raise DomainError("Intitulé requis.")
    goal_id = form.get("goal_id") or None
    if goal_id and not any(g.id == goal_id for g in p.goals):
        raise NotFound("Objectif introuvable.")
    Session.add(PathItem(path_id=p.id, goal_id=goal_id, kind=kind, ref_id=ref[:32], title=title,
                         position=len(p.items)))
    Session.flush()
    _revise(p, tutor, f"{ITEM_KINDS[kind]} ajouté(e) : {title}")
    return p


def toggle_item(user, path_id, item_id):
    """L'enseignant (ou la famille) coche un élément réalisé."""
    p = Session.get(LearningPath, path_id or "")
    lr = Session.get(Learner, p.learner_id) if p else None
    if not p or not (p.tutor_id == user.id or access.manages_learner(user, lr)):
        raise NotFound("Parcours introuvable.")
    it = Session.get(PathItem, item_id or "")
    if not it or it.path_id != p.id:
        raise NotFound("Élément introuvable.")
    it.status = "todo" if it.status == "done" else "done"
    _revise(p, user, f"« {it.title} » : {'fait' if it.status == 'done' else 'à refaire'}")
    return it


def get(user, path_id):
    p = Session.get(LearningPath, path_id or "")
    lr = Session.get(Learner, p.learner_id) if p else None
    if not p or not (p.tutor_id == user.id or access.manages_learner(user, lr) or access.institution_of(user, lr)):
        raise NotFound("Parcours introuvable.")
    return p


def for_learner(user, learner_id):
    lr = Session.get(Learner, learner_id or "")
    if not lr or not access.can_view_learner(user, lr):
        raise NotFound("Apprenant introuvable.")
    q = select(LearningPath).where(LearningPath.learner_id == lr.id, LearningPath.status != "archived")
    if user.is_tutor and not access.manages_learner(user, lr):
        q = q.where(LearningPath.tutor_id == user.id)
    return Session.scalars(q.order_by(LearningPath.updated_at.desc())).all()


def of_tutor(tutor):
    return Session.scalars(select(LearningPath).where(LearningPath.tutor_id == tutor.id,
                                                      LearningPath.status != "archived")
                           .order_by(LearningPath.updated_at.desc())).all()


def revisions(p):
    return Session.scalars(select(PathRevision).where(PathRevision.path_id == p.id)
                           .order_by(PathRevision.version.desc())).all()


def goal_counts(lr):
    ids = select(LearningPath.id).where(LearningPath.learner_id == lr.id)
    done = Session.scalar(select(func.count()).select_from(PathGoal).where(PathGoal.path_id.in_(ids),
                                                                           PathGoal.status == "reached")) or 0
    open_ = Session.scalar(select(func.count()).select_from(PathGoal).where(PathGoal.path_id.in_(ids),
                                                                            PathGoal.status != "reached")) or 0
    return done, open_


def suggest_from_results(tutor, path_id):
    """Proposition d'ajustement : ajoute un objectif pour les compétences les plus faibles (à valider)."""
    p = _owned(tutor, path_id)
    weak = Session.scalars(select(SkillMastery).where(SkillMastery.learner_id == p.learner_id,
                                                      SkillMastery.level < 0.5)
                           .order_by(SkillMastery.level).limit(3)).all()
    if not weak:
        raise DomainError("Aucune compétence en difficulté détectée dans les résultats.")
    names = [curriculum.path(Session.get(CurriculumNode, m.skill_id)) for m in weak]
    Session.add(PathGoal(path_id=p.id, title=f"Consolider : {', '.join(names)}"[:200],
                         skills=[m.skill_id for m in weak], position=len(p.goals)))
    Session.flush()
    _revise(p, tutor, "Ajustement d'après les résultats des évaluations")
    return p
