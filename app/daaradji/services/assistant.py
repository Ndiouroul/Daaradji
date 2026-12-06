"""Intelligence artificielle facultative (README §13).

- Assistant pédagogique (apprenant / parent) : explications, méthode, exercices d'entraînement, orientation vers
  les chapitres du programme, les ressources accessibles et des enseignants vérifiés.
- Analyse des performances : synthèse des résultats réels (services/assessments.progress).
- Assistant pour enseignants : brouillons d'exercices / quiz rattachés au référentiel.

Frontières :
- l'IA (modèle hébergé par Y-GPU) est FACULTATIVE ; sans elle, un moteur local répond uniquement à partir des
  données réelles (programme, ressources, enseignants publiés) — jamais de contenu inventé ;
- aucune donnée d'identité n'est transmise au modèle (seulement classe, matière, besoins, résultats agrégés) ;
- l'IA ne déclenche aucune action (réservation, paiement, message) ; tout contenu généré est un BROUILLON marqué
  « à vérifier » que l'enseignant relit avant publication ;
- conversations purgées après ``assistant.retention_days``.
"""
from datetime import timedelta

from sqlalchemy import select

from ..db import Session
from ..models import AIConversation, AIMessage, Assessment, Learner, Question
from ..utils import DomainError, NotFound, utcnow
from . import access, curriculum, learners as learners_svc, referentials, settings as app_settings, ygpu

SUGGESTIONS = ["Explique-moi le théorème de Pythagore avec un exemple",
               "Comment préparer le BFEM en mathématiques ?", "Donne-moi des exercices sur les fractions",
               "Je n'arrive pas à faire une dissertation, par où commencer ?"]
DISCLAIMER = "Réponse générée automatiquement : à vérifier avec ton enseignant."


def _cfg():
    return app_settings.current()["assistant"]


def conversations(user):
    return Session.scalars(select(AIConversation).where(AIConversation.user_id == user.id)
                           .order_by(AIConversation.updated_at.desc()).limit(30)).all()


def get(conv_id, user):
    c = Session.get(AIConversation, conv_id or "")
    if not c or c.user_id != user.id:
        raise NotFound("Conversation introuvable.")
    return c


def start(user, learner_id=None):
    ctx = {}
    if learner_id:
        lr = learners_svc.get(user, learner_id, manage=True)
        ctx = {"learner_id": lr.id}
    c = AIConversation(user_id=user.id, context=ctx)
    Session.add(c)
    Session.flush()
    return c


def messages(conv):
    return Session.scalars(select(AIMessage).where(AIMessage.conversation_id == conv.id)
                           .order_by(AIMessage.created_at)).all()


def _learner_context(user, conv):
    lr = None
    if (conv.context or {}).get("learner_id"):
        lr = Session.get(Learner, conv.context["learner_id"])
        if lr and not access.manages_learner(user, lr):
            lr = None
    lr = lr or learners_svc.default_for(user)
    if not lr:
        return None, {}
    info = curriculum.class_info(lr.class_code) or {}
    return lr, {"class": info.get("short", ""), "cycle": lr.cycle, "exam": info.get("exam", ""),
                "needs": [referentials.subject_name(s) for s in (lr.needs or [])], "goal": lr.goal}


def _detect_subject(text, lr):
    t = text.lower()
    for code, s in referentials.subject_map().items():
        if s["name"].lower() in t or code in t.split():
            return code
    return (lr.needs or [None])[0] if lr else None


def _local_reply(user, text, lr):
    """Orientation à partir des données réelles : chapitres du programme, ressources, enseignants."""
    from . import resources, search
    subject = _detect_subject(text, lr)
    if not subject:
        return ("Je peux t'orienter vers les bons chapitres, des ressources et des enseignants. De quelle matière "
                "s'agit-il (mathématiques, français, physique-chimie…) ?", {})
    words = {w for w in text.lower().replace("'", " ").split() if len(w) > 3}
    chapters = curriculum.chapters(subject, lr.class_code) if lr else []
    matched = [c for c in chapters if words & set(c.name.lower().replace("'", " ").split())] or chapters[:5]
    res = resources.library(user, subject=subject, class_code=lr.class_code if lr else None, limit=5)
    tutors = search.tutors(user, learner=lr, subject=subject, limit=3, log=False)
    name = referentials.subject_name(subject)
    parts = [f"Voici ce que je te propose en {name}."]
    if matched:
        parts.append("Chapitres du programme à revoir : " + "; ".join(c.name for c in matched[:5]) + ".")
    parts.append("Pour progresser : relis la leçon, refais les exemples du cours sans regarder la solution, puis "
                 "entraîne-toi sur des exercices de difficulté croissante et note tes erreurs.")
    if not res and not tutors:
        parts.append("Je n'ai pas encore de ressource ni d'enseignant à te proposer pour cette matière.")
    results = {"chapters": [{"id": c.id, "title": c.name} for c in matched[:5]],
               "resources": [{"id": r.id, "title": r.title, "url": f"/ressources/{r.id}"} for r in res],
               "tutors": [{"id": t["id"], "name": t["name"], "url": f"/enseignants/{t['id']}"} for t in tutors]}
    return " ".join(parts), results


def send(conv, text, user):
    text = (text or "").strip()
    if not text:
        raise DomainError("Message vide.")
    if len(text) > 2000:
        raise DomainError("2000 caractères au plus.")
    if conv.status != "open":
        raise DomainError("Conversation close : recommencez-en une nouvelle.")
    Session.add(AIMessage(conversation_id=conv.id, role="user", content=text))
    if conv.title == "Nouvelle conversation":
        conv.title = text[:120]
    lr, profile = _learner_context(user, conv)
    history = messages(conv)[-int(_cfg()["history_messages"]):]
    reply, results, engine = None, {}, "local"
    if ygpu.enabled():
        try:
            data = ygpu.send_conversation_message(conv.id, {
                "message": text, "history": [{"role": m.role, "content": m.content} for m in history],
                "context": {"role": "pedagogical_assistant", "learner": profile, "language": "fr",
                            "rules": ["Ne jamais demander ni divulguer de données personnelles.",
                                      "Guider l'élève vers la solution plutôt que donner la réponse d'un devoir.",
                                      "Rester dans le programme scolaire sénégalais."]}})
            reply = str(data.get("reply") or "")[:6000]
            conv.model = str(data.get("model") or "")[:60]
            engine = "ygpu"
        except (ygpu.YGPUUnavailable, ygpu.YGPURefused):
            reply = None
    if reply:
        reply = f"{reply}\n\n— {DISCLAIMER}"
        _, results = _local_reply(user, text, lr)
    else:
        reply, results = _local_reply(user, text, lr)
        conv.model = "local"
    m = AIMessage(conversation_id=conv.id, role="assistant", content=reply, results=results, engine=engine)
    Session.add(m)
    conv.updated_at = utcnow()
    return m


def close(conv):
    conv.status = "closed"


def purge():
    limit = utcnow() - timedelta(days=int(_cfg()["retention_days"]))
    old = Session.scalars(select(AIConversation).where(AIConversation.updated_at < limit)).all()
    for c in old:
        for m in messages(c):
            Session.delete(m)
        Session.delete(c)
    return len(old)


# ------------------------------------------------------------------ assistant enseignant (§13.3)
def draft_exercises(tutor, subject, class_code, chapter_id=None, count=5):
    """Brouillon d'évaluation (``ai_generated``) : questions proposées par le modèle si disponible ; sinon une trame
    par chapitre (énoncés à compléter). Toujours en brouillon, à relire et compléter par l'enseignant."""
    access.require_perm(tutor, "assessments.manage")
    allowed = (tutor.profile.subjects or []) if tutor.is_tutor else list(referentials.subject_map())
    if subject not in allowed:
        raise DomainError("Matière hors de votre profil.")
    if not curriculum.class_info(class_code):
        raise DomainError("Classe inconnue.")
    chapters = curriculum.chapters(subject, class_code)
    if chapter_id:
        chapters = [c for c in chapters if c.id == chapter_id]
    if not chapters:
        raise DomainError("Aucun chapitre au programme pour cette sélection.")
    count = max(1, min(15, int(count or 5)))
    questions = []
    if ygpu.enabled():
        try:
            data = ygpu.send_conversation_message(f"draft-{tutor.id}", {
                "task": "generate_exercises", "language": "fr", "subject": referentials.subject_name(subject),
                "class": curriculum.class_info(class_code)["short"], "chapters": [c.name for c in chapters[:5]],
                "count": count, "format": {"qtype": ["mcq", "short", "numeric", "essay"],
                                           "fields": ["prompt", "options", "correct", "accepted", "value",
                                                      "explanation"]}})
            for q in (data.get("questions") or [])[:count]:
                if isinstance(q, dict) and isinstance(q.get("prompt"), str):
                    questions.append(q)
        except (ygpu.YGPUUnavailable, ygpu.YGPURefused):
            questions = []
    a = Assessment(owner_id=tutor.id, title=f"Exercices — {chapters[0].name}"[:160], kind="quiz", subject=subject,
                   class_code=class_code, status="draft", ai_generated=True,
                   instructions="Brouillon généré automatiquement : relisez, corrigez et complétez chaque question "
                                "avant de publier.")
    Session.add(a)
    Session.flush()
    if questions:
        for i, q in enumerate(questions):
            qtype = q.get("qtype") if q.get("qtype") in ("mcq", "short", "numeric", "essay") else "essay"
            opts = [str(o)[:300] for o in (q.get("options") or [])][:6] if qtype == "mcq" else []
            ans = {}
            if qtype == "mcq":
                try:
                    c = int(q.get("correct"))
                except (TypeError, ValueError):
                    c = -1
                if len(opts) < 2 or not 0 <= c < len(opts):
                    qtype, opts = "essay", []
                else:
                    ans = {"correct": [c]}
            elif qtype == "short":
                ans = {"accepted": [str(x)[:200] for x in (q.get("accepted") or [])][:5]} or {"accepted": []}
                if not ans["accepted"]:
                    qtype, ans = "essay", {}
            elif qtype == "numeric":
                try:
                    ans = {"value": float(q.get("value")), "tolerance": 0}
                except (TypeError, ValueError):
                    qtype, ans = "essay", {}
            Session.add(Question(assessment_id=a.id, position=i, qtype=qtype, prompt=str(q["prompt"])[:4000],
                                 options=opts, answer=ans, points=1,
                                 explanation=str(q.get("explanation") or "")[:2000]))
    else:
        for i, ch in enumerate(chapters[:count]):
            skills = [s.id for s in curriculum.children(ch.id, "skill")][:1]
            Session.add(Question(assessment_id=a.id, position=i, qtype="essay",
                                 prompt=f"[À compléter] Exercice sur « {ch.name} » : rédigez l'énoncé.",
                                 answer={"guide": "Barème à préciser."}, points=2, skills=skills))
    Session.flush()
    Session.refresh(a)
    return a
