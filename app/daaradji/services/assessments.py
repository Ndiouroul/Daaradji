"""Évaluations, résultats et maîtrise des compétences (README §4.3, §5.1, §5.2, règle 12).

Types de questions : mcq (choix unique), multi (choix multiples), short (réponse courte), numeric (exercice
mathématique, tolérance), essay (rédaction), comprehension (texte + question ouverte), dictation (dictée :
score automatique proportionnel aux mots justes, ajustable), practical (évaluation pratique, notée par
l'enseignant), scale (auto-positionnement de l'évaluation initiale).

- La bonne réponse (``Question.answer``) n'est jamais envoyée à l'apprenant avant la correction.
- Évaluation chronométrée : échéance fixée côté serveur ; après l'échéance, seules les réponses enregistrées à
  temps sont corrigées.
- Une copie soumise est immuable ; la correction manuelle est tracée (correcteur, date) et l'historique des
  résultats est conservé (une nouvelle tentative crée une nouvelle copie).
- La maîtrise d'une compétence est une moyenne glissante de plusieurs résultats — jamais une note isolée (§5.3).
"""
import re
import unicodedata
from datetime import timedelta

from sqlalchemy import select

from ..db import Session, lock_row
from ..models import (Assessment, AssessmentAssignment, Attempt, CurriculumNode, Learner, Question, SkillMastery,
                      User)
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import access, curriculum, learners as learners_svc, referentials
from .common import audit, emit, notify, notify_many

QTYPES = {"mcq": "Choix unique", "multi": "Choix multiples", "short": "Réponse courte",
          "numeric": "Exercice mathématique", "essay": "Rédaction", "comprehension": "Compréhension de texte",
          "dictation": "Dictée", "practical": "Évaluation pratique", "scale": "Auto-positionnement"}
MANUAL = ("essay", "comprehension", "practical")
KINDS = {"initial": "Évaluation initiale", "periodic": "Évaluation", "quiz": "Quiz", "exam_prep": "Examen blanc"}
SCALE = ["Je ne connais pas", "Je connais un peu", "Je sais faire", "Je sais l'expliquer"]
GRACE_SECONDS = 60


def _norm(text):
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s,.-]", " ", t)).strip()


# ------------------------------------------------------------------ création (enseignant / établissement)
def _owned(user, assessment_id):
    a = Session.get(Assessment, assessment_id or "")
    if not a or a.owner_id != user.id:
        raise NotFound("Évaluation introuvable.")
    return a


def save(user, form, assessment_id=None):
    access.require_perm(user, "assessments.manage")
    a = _owned(user, assessment_id) if assessment_id else Assessment(owner_id=user.id, title="")
    if a.id and a.status == "published" and _has_attempts(a):
        raise Conflict("Des copies existent : dupliquez l'évaluation pour la modifier.")
    title = (form.get("title") or "").strip()[:160]
    if len(title) < 3:
        raise DomainError("Titre requis.")
    subject = form.get("subject") or ""
    if subject not in referentials.subject_map():
        raise DomainError("Matière requise.")
    class_code = form.get("class_code") or ""
    if class_code and not curriculum.class_info(class_code):
        raise DomainError("Classe inconnue.")
    a.title, a.subject, a.class_code = title, subject, class_code
    a.kind = form.get("kind") if form.get("kind") in KINDS else "periodic"
    a.instructions = (form.get("instructions") or "").strip()[:4000]
    try:
        a.time_limit_min = max(0, min(240, int(form.get("time_limit_min") or 0)))
    except ValueError:
        raise DomainError("Durée invalide.")
    if not a.id:
        Session.add(a)
    Session.flush()
    audit(user, "assessment.saved", "assessment", a.id)
    return a


def _has_attempts(a):
    return bool(Session.scalar(select(Attempt.id).join(AssessmentAssignment,
                                                       AssessmentAssignment.id == Attempt.assignment_id)
                               .where(AssessmentAssignment.assessment_id == a.id).limit(1)))


def _getlist(form, key):
    return form.getlist(key) if hasattr(form, "getlist") else list(form.get(key) or [])


def add_question(user, assessment_id, form):
    a = _owned(user, assessment_id)
    if a.status != "draft":
        raise Conflict("Une évaluation publiée ne se modifie plus.")
    qtype = form.get("qtype")
    if qtype not in QTYPES or qtype == "scale":
        raise DomainError("Type de question inconnu.")
    prompt = (form.get("prompt") or "").strip()[:4000]
    if len(prompt) < 3:
        raise DomainError("Énoncé requis.")
    options = [o.strip()[:300] for o in _getlist(form, "options") if o and o.strip()][:8]
    answer = {}
    if qtype in ("mcq", "multi"):
        if len(options) < 2:
            raise DomainError("Au moins deux propositions.")
        correct = sorted({int(x) for x in _getlist(form, "correct") if str(x).isdigit() and int(x) < len(options)})
        if not correct or (qtype == "mcq" and len(correct) != 1):
            raise DomainError("Indiquez la (ou les) bonne(s) réponse(s).")
        answer = {"correct": correct}
    elif qtype == "short":
        accepted = [x.strip()[:200] for x in (form.get("accepted") or "").split("|") if x.strip()]
        if not accepted:
            raise DomainError("Indiquez la ou les réponses acceptées (séparées par |).")
        answer = {"accepted": accepted}
    elif qtype == "numeric":
        try:
            answer = {"value": float(str(form.get("value")).replace(",", ".")),
                      "tolerance": abs(float(str(form.get("tolerance") or 0).replace(",", ".")))}
        except ValueError:
            raise DomainError("Valeur numérique attendue.")
    elif qtype == "dictation":
        text = (form.get("reference_text") or "").strip()[:4000]
        if len(text.split()) < 3:
            raise DomainError("Texte de référence de la dictée requis.")
        answer = {"text": text}
    else:
        answer = {"guide": (form.get("guide") or "").strip()[:2000]}  # barème / éléments attendus
    try:
        points = max(0.5, min(20.0, float(str(form.get("points") or 1).replace(",", "."))))
    except ValueError:
        raise DomainError("Barème invalide.")
    allowed = {sid for sid, _ in curriculum.skill_options(a.subject, a.class_code)} if a.class_code else set()
    skills = [s for s in _getlist(form, "skills") if s in allowed][:5]
    q = Question(assessment_id=a.id, position=len(a.questions), qtype=qtype, prompt=prompt,
                 passage=(form.get("passage") or "").strip()[:8000] if qtype == "comprehension" else "",
                 options=options if qtype in ("mcq", "multi") else [], answer=answer, points=points, skills=skills,
                 explanation=(form.get("explanation") or "").strip()[:2000])
    Session.add(q)
    Session.flush()
    Session.refresh(a)
    return q


def remove_question(user, assessment_id, question_id):
    a = _owned(user, assessment_id)
    if a.status != "draft":
        raise Conflict("Une évaluation publiée ne se modifie plus.")
    q = Session.get(Question, question_id or "")
    if not q or q.assessment_id != a.id:
        raise NotFound("Question introuvable.")
    Session.delete(q)
    Session.flush()


def publish(user, assessment_id):
    a = _owned(user, assessment_id)
    if not a.questions:
        raise DomainError("Ajoutez au moins une question.")
    a.status = "published"
    audit(user, "assessment.published", "assessment", a.id)
    return a


def duplicate(user, assessment_id):
    src = _owned(user, assessment_id)
    a = Assessment(owner_id=user.id, institution_id=src.institution_id, title=f"{src.title} (copie)"[:160],
                   kind=src.kind, subject=src.subject, class_code=src.class_code, instructions=src.instructions,
                   time_limit_min=src.time_limit_min)
    Session.add(a)
    Session.flush()
    for q in src.questions:
        Session.add(Question(assessment_id=a.id, position=q.position, qtype=q.qtype, prompt=q.prompt,
                             passage=q.passage, options=list(q.options or []), answer=dict(q.answer or {}),
                             points=q.points, skills=list(q.skills or []), explanation=q.explanation))
    Session.flush()
    return a


def mine(user):
    return Session.scalars(select(Assessment).where(Assessment.owner_id == user.id, Assessment.status != "archived")
                           .order_by(Assessment.updated_at.desc())).all()


# ------------------------------------------------------------------ attribution
def assign(user, assessment_id, learner_ids, lesson_id=None, due_days=None):
    a = _owned(user, assessment_id)
    if a.status != "published":
        raise DomainError("Publiez d'abord l'évaluation.")
    out = []
    for lid in dict.fromkeys(learner_ids or []):
        lr = Session.get(Learner, lid)
        if not lr or not (access.tutor_of(user, lr) or access.institution_of(user, lr)):
            raise NotFound("Apprenant introuvable.")
        due = utcnow() + timedelta(days=int(due_days)) if due_days else None
        asg = AssessmentAssignment(assessment_id=a.id, learner_id=lr.id, assigned_by_id=user.id,
                                   lesson_id=lesson_id or None, due_at=due)
        Session.add(asg)
        out.append(asg)
        notify_many(learners_svc.contacts_for(lr), "assessment", f"Nouvelle évaluation : {a.title}",
                    link="/espace/evaluations")
    Session.flush()
    audit(user, "assessment.assigned", "assessment", a.id, after={"learners": len(out)})
    return out


def assignments_for(user, learner_id=None):
    ids = [learner_id] if learner_id else [lr.id for lr in learners_svc.of(user)]
    if learner_id:
        learners_svc.get(user, learner_id)
    return Session.scalars(select(AssessmentAssignment).where(AssessmentAssignment.learner_id.in_(ids or [""]))
                           .order_by(AssessmentAssignment.created_at.desc())).all()


def _assignment(user, assignment_id):
    asg = Session.get(AssessmentAssignment, assignment_id or "")
    lr = Session.get(Learner, asg.learner_id) if asg else None
    if not asg or not access.manages_learner(user, lr):
        raise NotFound("Évaluation introuvable.")
    return asg, lr


# ------------------------------------------------------------------ passage
def start(user, assignment_id):
    asg, lr = _assignment(user, assignment_id)
    open_att = Session.scalar(select(Attempt).where(Attempt.assignment_id == asg.id,
                                                    Attempt.status == "in_progress"))
    if open_att:
        return open_att
    if asg.due_at and asg.due_at < utcnow():
        raise DomainError("La date limite est dépassée.")
    a = asg.assessment
    att = Attempt(assignment_id=asg.id, learner_id=lr.id,
                  deadline_at=utcnow() + timedelta(minutes=a.time_limit_min) if a.time_limit_min else None,
                  max_score=sum(q.points for q in a.questions))
    Session.add(att)
    Session.flush()
    return att


def public_questions(a):
    """Questions SANS les réponses (ce qui est envoyé au navigateur)."""
    return [{"id": q.id, "qtype": q.qtype, "prompt": q.prompt, "passage": q.passage, "options": q.options,
             "points": q.points, "scale": SCALE if q.qtype == "scale" else None} for q in a.questions]


def _read_answers(a, form):
    out = {}
    for q in a.questions:
        key = f"q_{q.id}"
        if q.qtype == "multi":
            v = [int(x) for x in _getlist(form, key) if str(x).isdigit()]
        else:
            v = (form.get(key) or "").strip()[:8000]
        if v not in ("", []):
            out[q.id] = v
    return out


def _attempt(user, attempt_id):
    att = Session.scalar(lock_row(select(Attempt).where(Attempt.id == (attempt_id or ""))))
    lr = Session.get(Learner, att.learner_id) if att else None
    if not att or not access.manages_learner(user, lr):
        raise NotFound("Copie introuvable.")
    return att


def save_answers(user, attempt_id, form):
    """Enregistrement intermédiaire (autorisé jusqu'à l'échéance)."""
    att = _attempt(user, attempt_id)
    if att.status != "in_progress":
        raise Conflict("Copie déjà rendue.")
    if att.deadline_at and utcnow() > att.deadline_at + timedelta(seconds=GRACE_SECONDS):
        raise Conflict("Temps écoulé : vos réponses enregistrées à temps seront corrigées.")
    a = Session.get(AssessmentAssignment, att.assignment_id).assessment
    att.answers = {**(att.answers or {}), **_read_answers(a, form)}
    return att


def submit(user, attempt_id, form):
    att = _attempt(user, attempt_id)
    if att.status != "in_progress":
        raise Conflict("Copie déjà rendue.")
    asg = Session.get(AssessmentAssignment, att.assignment_id)
    a = asg.assessment
    now = utcnow()
    if not att.deadline_at or now <= att.deadline_at + timedelta(seconds=GRACE_SECONDS):
        att.answers = {**(att.answers or {}), **_read_answers(a, form)}
    att.submitted_at = now
    att.time_spent_s = int((now - att.started_at).total_seconds())
    if att.deadline_at:
        att.time_spent_s = min(att.time_spent_s, a.time_limit_min * 60 + GRACE_SECONDS)
    _grade(att, a)
    asg.status = "graded" if att.status == "graded" else "submitted"
    if att.needs_manual:
        notify(a.owner_id, "assessment", f"Copie à corriger : {a.title}", link=f"/enseignant/copies/{att.id}")
    emit("assessment.submitted", att.id, learner_id=att.learner_id, assessment_id=a.id, score_pct=att.score_pct)
    return att


def _score_question(q, given):
    """(score, correct | None si correction manuelle)."""
    ans = q.answer or {}
    if given in (None, "", []):
        return 0.0, False
    if q.qtype == "mcq":
        try:
            ok = int(given) in ans.get("correct", [])
        except (TypeError, ValueError):
            ok = False
        return (q.points if ok else 0.0), ok
    if q.qtype == "multi":
        ok = sorted(set(given)) == sorted(ans.get("correct", []))
        return (q.points if ok else 0.0), ok
    if q.qtype == "short":
        ok = _norm(given) in {_norm(x) for x in ans.get("accepted", [])}
        return (q.points if ok else 0.0), ok
    if q.qtype == "numeric":
        try:
            v = float(str(given).replace(",", ".").replace(" ", ""))
        except ValueError:
            return 0.0, False
        ok = abs(v - float(ans.get("value", 0))) <= float(ans.get("tolerance", 0)) + 1e-9
        return (q.points if ok else 0.0), ok
    if q.qtype == "dictation":
        ref, got = _norm(ans.get("text")).split(), _norm(given).split()
        if not ref:
            return 0.0, False
        right = sum(1 for i, w in enumerate(ref) if i < len(got) and got[i] == w)
        ratio = right / max(len(ref), len(got))
        return round(q.points * ratio, 2), ratio >= 0.9
    if q.qtype == "scale":
        try:
            lvl = max(0, min(3, int(given)))
        except (TypeError, ValueError):
            return 0.0, False
        return round(q.points * lvl / 3, 2), lvl >= 2
    return 0.0, None


def _grade(att, a, update_mastery=True):
    per, errors, manual = {}, [], False
    for q in a.questions:
        given = (att.answers or {}).get(q.id)
        score, ok = _score_question(q, given)
        auto = ok is not None
        manual = manual or (not auto and given not in (None, "", []))
        prev = (att.per_question or {}).get(q.id, {})
        if not auto and "score" in prev and prev.get("auto") is False and prev.get("graded"):
            score, ok = prev["score"], prev.get("correct")
        per[q.id] = {"score": score, "max": q.points, "correct": ok, "auto": auto,
                     "graded": auto or prev.get("graded", False)}
        if ok is False:
            errors.append({"question": q.id, "prompt": q.prompt[:200], "given": str(given)[:300] if given else "",
                           "explanation": q.explanation[:500]})
    att.per_question, att.errors = per, errors
    att.score = round(sum(v["score"] for v in per.values()), 2)
    att.max_score = round(sum(v["max"] for v in per.values()), 2)
    att.score_pct = round(100 * att.score / att.max_score, 1) if att.max_score else 0
    att.needs_manual = any(not v["graded"] for v in per.values() if not v["auto"]) and manual
    att.status = "submitted" if att.needs_manual else "graded"
    if att.status == "graded":
        att.graded_at = att.graded_at or utcnow()
        if update_mastery:
            _update_mastery(att, a)


def grade_manual(tutor, attempt_id, form):
    att = Session.scalar(lock_row(select(Attempt).where(Attempt.id == (attempt_id or ""))))
    if not att:
        raise NotFound("Copie introuvable.")
    asg = Session.get(AssessmentAssignment, att.assignment_id)
    a = asg.assessment
    if a.owner_id != tutor.id:
        raise NotFound("Copie introuvable.")
    if att.status == "in_progress":
        raise Conflict("Copie non rendue.")
    per = dict(att.per_question or {})
    for q in a.questions:
        if q.qtype not in MANUAL + ("dictation",) or f"score_{q.id}" not in form:
            continue
        try:
            s = float(str(form.get(f"score_{q.id}")).replace(",", "."))
        except ValueError:
            raise DomainError("Note invalide.")
        if not 0 <= s <= q.points:
            raise DomainError(f"Note entre 0 et {q.points}.")
        per[q.id] = {**per.get(q.id, {}), "score": s, "max": q.points, "correct": s >= q.points / 2,
                     "auto": False, "graded": True, "comment": (form.get(f"comment_{q.id}") or "")[:500]}
    att.per_question = per
    already = att.status == "graded"  # correction révisée : la maîtrise n'est pas comptée deux fois
    _grade(att, a, update_mastery=not already)
    att.feedback = (form.get("feedback") or att.feedback or "").strip()[:4000]
    att.graded_by_id, att.graded_at = tutor.id, utcnow()
    asg.status = "graded" if att.status == "graded" else asg.status
    lr = Session.get(Learner, att.learner_id)
    notify_many(learners_svc.contacts_for(lr), "assessment", f"Évaluation corrigée : {a.title}",
                f"{att.score_pct:.0f} %", link=f"/espace/copies/{att.id}/resultat")
    audit(tutor, "assessment.graded", "attempt", att.id, after={"score_pct": att.score_pct})
    return att


def _update_mastery(att, a):
    """Moyenne glissante pondérée par compétence (évite qu'une note isolée résume le niveau)."""
    weight = 0.5 if a.kind == "initial" else 1.0
    by_skill = {}
    for q in a.questions:
        r = (att.per_question or {}).get(q.id)
        if not r or not r.get("graded"):
            continue
        for sid in q.skills or []:
            e, p = by_skill.get(sid, (0.0, 0.0))
            by_skill[sid] = (e + r["score"], p + r["max"])
    mastered, difficult = [], []
    for sid, (earned, possible) in by_skill.items():
        if not possible:
            continue
        ratio = earned / possible
        m = Session.scalar(select(SkillMastery).where(SkillMastery.learner_id == att.learner_id,
                                                      SkillMastery.skill_id == sid))
        if m is None:
            m = SkillMastery(learner_id=att.learner_id, skill_id=sid, attempts=0, earned=0, possible=0, level=0)
            Session.add(m)
        alpha = 0.6 * weight if m.attempts else 1.0
        m.level = round(alpha * ratio + (1 - alpha) * (m.level or 0), 3)
        m.attempts += 1
        m.earned, m.possible = (m.earned or 0) + earned, (m.possible or 0) + possible
        (mastered if ratio >= 0.75 else difficult if ratio < 0.5 else []).append(sid)
    att.skills_mastered, att.skills_difficult = mastered, difficult
    Session.flush()


def result(user, attempt_id):
    att = Session.get(Attempt, attempt_id or "")
    lr = Session.get(Learner, att.learner_id) if att else None
    asg = Session.get(AssessmentAssignment, att.assignment_id) if att else None
    if not att or not (access.can_view_learner(user, lr) or (asg and asg.assessment.owner_id == user.id)):
        raise NotFound("Copie introuvable.")
    show_answers = att.status == "graded"
    return att, asg.assessment, show_answers


def to_grade(tutor):
    return Session.scalars(select(Attempt).join(AssessmentAssignment, AssessmentAssignment.id == Attempt.assignment_id)
                           .join(Assessment, Assessment.id == AssessmentAssignment.assessment_id)
                           .where(Assessment.owner_id == tutor.id, Attempt.status == "submitted")
                           .order_by(Attempt.submitted_at)).all()


# ------------------------------------------------------------------ évaluation initiale automatisée (§4.3)
def initial_diagnostic(user, learner_id, subject):
    """Questionnaire d'auto-positionnement généré depuis le référentiel : une question par compétence du
    programme de la classe, échelle « Je ne connais pas … Je sais l'expliquer ». Résultat indicatif (poids réduit
    dans la maîtrise), à compléter par l'évaluation d'un enseignant."""
    lr = learners_svc.get(user, learner_id, manage=True)
    if subject not in referentials.subject_map():
        raise DomainError("Matière inconnue.")
    skills = curriculum.skills(subject, lr.class_code)
    if not skills:
        raise DomainError("Le programme de cette matière n'est pas encore détaillé pour cette classe.")
    a = Assessment(owner_id=user.id, title=f"Évaluation initiale — {referentials.subject_name(subject)}",
                   kind="initial", subject=subject, class_code=lr.class_code, status="published",
                   instructions="Pour chaque notion, indique honnêtement où tu en es. Il n'y a pas de mauvaise "
                                "réponse : cela aide ton enseignant à préparer ton parcours.")
    Session.add(a)
    Session.flush()
    for i, s in enumerate(skills[:30]):
        chapter = Session.get(CurriculumNode, s.parent_id)
        Session.add(Question(assessment_id=a.id, position=i, qtype="scale", prompt=chapter.name if chapter else s.name,
                             answer={}, points=1, skills=[s.id]))
    asg = AssessmentAssignment(assessment_id=a.id, learner_id=lr.id, assigned_by_id=user.id)
    Session.add(asg)
    Session.flush()
    Session.refresh(a)
    return asg


# ------------------------------------------------------------------ tableau de progression (§5.3)
def progress(user, learner_id):
    from ..models import Lesson, LessonParticipant
    lr = Session.get(Learner, learner_id or "")
    if not lr or not access.can_view_learner(user, lr):
        raise NotFound("Apprenant introuvable.")
    rows = Session.execute(select(Lesson.end_at, Lesson.start_at).join(
        LessonParticipant, LessonParticipant.lesson_id == Lesson.id).where(
        LessonParticipant.learner_id == lr.id, Lesson.status == "completed",
        LessonParticipant.attendance == "present")).all()
    hours = round(sum((e - s).total_seconds() for e, s in rows) / 3600, 1)
    attempts = Session.scalars(select(Attempt).where(Attempt.learner_id == lr.id, Attempt.status == "graded")
                               .order_by(Attempt.graded_at)).all()
    series = []
    for att in attempts:
        asg = Session.get(AssessmentAssignment, att.assignment_id)
        series.append({"date": att.graded_at, "pct": att.score_pct, "title": asg.assessment.title,
                       "subject": asg.assessment.subject, "kind": asg.assessment.kind, "id": att.id})
    real = [s["pct"] for s in series if s["kind"] != "initial"]
    mastery = Session.scalars(select(SkillMastery).where(SkillMastery.learner_id == lr.id)).all()
    names = {n.id: n for n in Session.scalars(select(CurriculumNode).where(
        CurriculumNode.id.in_([m.skill_id for m in mastery] or [""])))}
    acquired = [(names[m.skill_id], m) for m in mastery if m.skill_id in names and m.level >= 0.75 and m.attempts >= 2]
    to_improve = sorted([(names[m.skill_id], m) for m in mastery if m.skill_id in names and m.level < 0.5],
                        key=lambda x: x[1].level)
    from . import paths
    goals_done, goals_open = paths.goal_counts(lr)
    recos = []
    for node, m in to_improve[:3]:
        recos.append(f"Retravailler « {curriculum.path(node)} » (maîtrise {int(m.level * 100)} %).")
    if len(real) >= 2 and real[-1] < real[-2] - 10:
        recos.append("Les derniers résultats baissent : en parler avec l'enseignant et revoir le rythme.")
    if not series:
        recos.append("Faire une évaluation initiale pour établir un point de départ.")
    return {"learner": lr, "sessions": len(rows), "hours": hours,
            "average": round(sum(real) / len(real), 1) if real else None, "series": series,
            "acquired": acquired, "to_improve": to_improve[:10], "goals_done": goals_done, "goals_open": goals_open,
            "recommendations": recos, "evaluations": len(real)}


def owner(a):
    return Session.get(User, a.owner_id)

