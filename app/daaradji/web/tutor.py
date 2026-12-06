"""Espace enseignant (maquette : Accueil, Demandes, Cours, Messages, Profil) : vérification, disponibilités, groupes,
demandes de cours, séances (démarrage, présence, compte rendu), besoins des apprenants, évaluations, parcours,
ressources, revenus et retraits, abonnement, statistiques, offres des établissements."""
from functools import wraps

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from ..db import Session
from ..models import Learner, TutorGroup
from ..services import (assessments, assistant, courses, curriculum, institutions, lessons, paths, payments, profiles, referentials, resources, scheduling, search, stats)
from ..utils import NotFound
from .helpers import operational_required

bp = Blueprint("tutor", __name__, url_prefix="/enseignant")


def tutor_required(fn):
    @wraps(fn)
    @operational_required
    def wrapper(*args, **kwargs):
        if not g.user.is_tutor:
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


def _my_learners():
    ids = {e.learner_id for e in courses.for_tutor(g.user, statuses=("active", "completed", "awaiting_payment"))}
    return Session.scalars(select(Learner).where(Learner.id.in_(ids or {""}))).all()


@bp.route("/")
@tutor_required
def home():
    p = g.user.profile
    return render_template("tutor/home.html", p=p, verified=profiles.is_verified(g.user),
                           requests=courses.for_tutor(g.user, statuses=("requested",)),
                           upcoming=lessons.upcoming(g.user, days=7, limit=6), weekly=payments.tutor_weekly(g.user),
                           wallet=payments.wallet(g.user), needs=search.needs_for_tutor(g.user, limit=4),
                           has_grid=scheduling.has_availability(g.user.id), missing=profiles.missing(g.user),
                           completion=profiles.completion(g.user), to_grade=len(assessments.to_grade(g.user)),
                           overview=stats.tutor_overview(g.user, 30))


# ------------------------------------------------------------------ vérification du profil
@bp.route("/verification", methods=["GET", "POST"])
@tutor_required
def verification():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "qualification":
            profiles.add_qualification(g.user, request.form, request.files)
            flash("Diplôme ajouté.", "success")
        elif action == "experience":
            profiles.add_experience(g.user, request.form)
            flash("Expérience ajoutée.", "success")
        elif action == "remove":
            profiles.remove_item(g.user, request.form.get("kind"), request.form.get("item_id"))
            flash("Élément supprimé.", "success")
        elif action == "document":
            profiles.add_document(g.user, request.form.get("kind"), request.files.get("file"))
            flash("Justificatif envoyé (stockage privé).", "success")
        elif action == "submit":
            profiles.submit_verification(g.user)
            flash("Profil envoyé en vérification. Un membre de l'équipe vous répondra sous 48 h.", "success")
        return redirect(url_for("tutor.verification"))
    return render_template("tutor/verification.html", p=g.user.profile, quals=profiles.qualifications(g.user.id),
                           exps=profiles.experiences(g.user.id), docs=profiles.documents(g.user.id),
                           doc_kinds=referentials.entries("document_kind"), missing=profiles.missing(g.user))


# ------------------------------------------------------------------ disponibilités
@bp.route("/disponibilites", methods=["GET", "POST"])
@tutor_required
def availability():
    if request.method == "POST":
        scheduling.set_grid(g.user, request.form)
        flash("Disponibilités enregistrées.", "success")
        return redirect(url_for("tutor.availability"))
    return render_template("tutor/availability.html", grid=scheduling.grid(g.user.id), DAYS=scheduling.DAYS,
                           SLOTS=scheduling.SLOTS)


# ------------------------------------------------------------------ groupes
@bp.route("/groupes", methods=["GET", "POST"])
@tutor_required
def groups():
    if request.method == "POST":
        if request.form.get("action") == "close":
            courses.close_group(g.user, request.form.get("group_id"))
            flash("Groupe fermé.", "success")
        else:
            grp = courses.save_group(g.user, request.form, request.form.get("group_id") or None)
            flash(f"Groupe « {grp.name} » enregistré.", "success")
        return redirect(url_for("tutor.groups"))
    edit = Session.get(TutorGroup, request.args.get("modifier") or "")
    if edit and edit.tutor_id != g.user.id:
        edit = None
    p = g.user.profile
    return render_template("tutor/groups.html", rows=courses.tutor_groups(g.user.id, ("open", "full", "closed")),
                           seats=courses.seats_taken, members=courses.group_members, edit=edit, p=p,
                           group_formulas=[f for f in referentials.formulas() if f.kind == "group"],
                           DAYS=scheduling.DAYS, TIMES=scheduling.GROUP_TIMES, cycles=curriculum.CYCLES,
                           communes=sorted({c for z in (p.zones or []) for c in
                                            referentials.communes(p.region, z)}) if p.region else [])


@bp.route("/groupes/<group_id>")
@tutor_required
def group(group_id):
    grp = Session.get(TutorGroup, group_id or "")
    if not grp or grp.tutor_id != g.user.id:
        raise NotFound("Groupe introuvable.")
    return render_template("tutor/group.html", grp=grp, members=courses.group_members(grp),
                           seats=courses.seats_taken(grp))


# ------------------------------------------------------------------ demandes et inscriptions
@bp.route("/demandes", methods=["GET", "POST"])
@tutor_required
def requests_():
    if request.method == "POST":
        e = courses.answer_request(g.user, request.form.get("enrollment_id"),
                                   request.form.get("decision") == "accept", request.form.get("reason", ""))
        flash("Demande acceptée : la famille est invitée à payer." if e.status == "awaiting_payment"
              else "Demande refusée.", "success")
        return redirect(url_for("tutor.requests_"))
    return render_template("tutor/requests.html", rows=courses.for_tutor(g.user, statuses=("requested",)),
                           others=courses.for_tutor(g.user, statuses=("awaiting_payment", "active")))


@bp.route("/besoins")
@tutor_required
def needs():
    subject = request.args.get("subject") or None
    return render_template("tutor/needs.html", rows=search.needs_for_tutor(g.user, subject=subject),
                           subject=subject, PROX=referentials.PROXIMITY_LABELS)


# ------------------------------------------------------------------ séances
@bp.route("/seances/<lesson_id>", methods=["GET", "POST"])
@tutor_required
def lesson(lesson_id):
    les = lessons.get(g.user, lesson_id)
    if les.tutor_id != g.user.id:
        raise NotFound("Séance introuvable.")
    if request.method == "POST":
        action = request.form.get("action")
        if action == "start":
            lessons.start(g.user, les.id)
            return redirect(url_for("classroom.room", lesson_id=les.id))
        if action == "complete":
            lessons.complete(g.user, les.id, request.form)
            flash("Séance clôturée. Votre revenu sera disponible après le délai de contestation.", "success")
        elif action == "report":
            lessons.write_report(g.user, les.id, request.form)
            flash("Compte rendu enregistré et partagé avec la famille.", "success")
        elif action == "cancel":
            lessons.cancel_session(g.user, les.id, request.form.get("reason"))
            flash("Séance reportée en fin d'abonnement.", "success")
        elif action == "assign":
            ids = [p.learner_id for p in lessons.active_parts(les)]
            assessments.assign(g.user, request.form.get("assessment_id"), ids, lesson_id=les.id,
                               due_days=request.form.get("due_days", type=int))
            flash("Évaluation assignée.", "success")
        return redirect(url_for("tutor.lesson", lesson_id=les.id))
    parts = lessons.active_parts(les)
    return render_template("tutor/lesson.html", les=les, parts=parts, place=lessons.place_for(g.user, les),
                           learners={p.learner_id: Session.get(Learner, p.learner_id) for p in parts},
                           events=lessons.events(les), skills=curriculum.skill_options(les.subject, les.class_code),
                           quizzes=[a for a in assessments.mine(g.user) if a.status == "published"])


@bp.route("/seances")
@tutor_required
def history():
    return render_template("tutor/history.html", rows=lessons.history(g.user),
                           overdue=[x for x in lessons.history(g.user, limit=100)
                                    if x.status in ("confirmed", "in_progress")])


# ------------------------------------------------------------------ évaluations
@bp.route("/evaluations", methods=["GET", "POST"])
@tutor_required
def evaluations():
    if request.method == "POST":
        if request.form.get("action") == "ai_draft":
            a = assistant.draft_exercises(g.user, request.form.get("subject"), request.form.get("class_code"),
                                          request.form.get("chapter_id") or None, request.form.get("count", type=int))
            flash("Brouillon créé : relisez et complétez chaque question avant de publier.", "info")
        else:
            a = assessments.save(g.user, request.form)
        return redirect(url_for("tutor.evaluation", assessment_id=a.id))
    return render_template("tutor/evaluations.html", rows=assessments.mine(g.user),
                           to_grade=assessments.to_grade(g.user), kinds=assessments.KINDS,
                           subjects=[s for s in referentials.subjects() if s.code in (g.user.profile.subjects or [])],
                           cycles={c: curriculum.CYCLES[c] for c in g.user.profile.cycles or []})


@bp.route("/evaluations/<assessment_id>", methods=["GET", "POST"])
@tutor_required
def evaluation(assessment_id):
    a = assessments._owned(g.user, assessment_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "save":
            assessments.save(g.user, request.form, a.id)
        elif action == "question":
            assessments.add_question(g.user, a.id, request.form)
        elif action == "remove_question":
            assessments.remove_question(g.user, a.id, request.form.get("question_id"))
        elif action == "publish":
            assessments.publish(g.user, a.id)
            flash("Évaluation publiée : vous pouvez l'assigner.", "success")
        elif action == "duplicate":
            copy = assessments.duplicate(g.user, a.id)
            return redirect(url_for("tutor.evaluation", assessment_id=copy.id))
        elif action == "assign":
            n = assessments.assign(g.user, a.id, request.form.getlist("learner_ids"),
                                   due_days=request.form.get("due_days", type=int))
            flash(f"Évaluation assignée à {len(n)} apprenant(s).", "success")
        return redirect(url_for("tutor.evaluation", assessment_id=a.id))
    return render_template("tutor/evaluation.html", a=a, qtypes=assessments.QTYPES, kinds=assessments.KINDS,
                           skills=curriculum.skill_options(a.subject, a.class_code), learners=_my_learners())


@bp.route("/copies/<attempt_id>", methods=["GET", "POST"])
@tutor_required
def grade(attempt_id):
    if request.method == "POST":
        assessments.grade_manual(g.user, attempt_id, request.form)
        flash("Correction enregistrée.", "success")
        return redirect(url_for("tutor.evaluations"))
    att, a, _ = assessments.result(g.user, attempt_id)
    if a.owner_id != g.user.id:
        raise NotFound("Copie introuvable.")
    return render_template("tutor/grade.html", att=att, a=a, lr=Session.get(Learner, att.learner_id))


# ------------------------------------------------------------------ parcours
@bp.route("/parcours", methods=["GET", "POST"])
@tutor_required
def paths_list():
    if request.method == "POST":
        p = paths.create(g.user, request.form.get("learner_id"), request.form)
        return redirect(url_for("tutor.path", path_id=p.id))
    return render_template("tutor/paths.html", rows=paths.of_tutor(g.user), learners=_my_learners())


@bp.route("/parcours/<path_id>", methods=["GET", "POST"])
@tutor_required
def path(path_id):
    p = paths.get(g.user, path_id)
    if p.tutor_id != g.user.id:
        raise NotFound("Parcours introuvable.")
    if request.method == "POST":
        action = request.form.get("action")
        if action == "update":
            paths.update(g.user, p.id, request.form, request.form.get("note", ""))
        elif action == "goal":
            paths.add_goal(g.user, p.id, request.form)
        elif action == "goal_status":
            paths.set_goal_status(g.user, p.id, request.form.get("goal_id"), request.form.get("status"))
        elif action == "item":
            paths.add_item(g.user, p.id, request.form)
        elif action == "toggle":
            paths.toggle_item(g.user, p.id, request.form.get("item_id"))
        elif action == "suggest":
            n = paths.suggest_from_results(g.user, p.id)
            flash(f"{n} objectif(s) proposé(s) d'après les résultats.", "info")
        return redirect(url_for("tutor.path", path_id=p.id))
    lr = Session.get(Learner, p.learner_id)
    return render_template("tutor/path.html", p=p, lr=lr, revisions=paths.revisions(p),
                           skills=[opt for s in (p.subjects or []) for opt in curriculum.skill_options(s, lr.class_code)],
                           quizzes=[a for a in assessments.mine(g.user) if a.status == "published"],
                           my_resources=resources.mine(g.user), ITEM_KINDS=paths.ITEM_KINDS)


# ------------------------------------------------------------------ ressources
@bp.route("/ressources", methods=["GET", "POST"])
@tutor_required
def resources_list():
    if request.method == "POST":
        action = request.form.get("action")
        if action in ("hide", "show"):
            resources.hide(g.user, request.form.get("resource_id"), action == "hide")
        else:
            resources.save(g.user, request.form, request.files, request.form.get("resource_id") or None)
            flash("Ressource enregistrée.", "success")
        return redirect(url_for("tutor.resources_list"))
    return render_template("tutor/resources.html", rows=resources.mine(g.user), kinds=resources.KINDS,
                           visibility=resources.VISIBILITY, groups=courses.tutor_groups(g.user.id, ("open", "full")),
                           subjects=[s for s in referentials.subjects() if s.code in (g.user.profile.subjects or [])],
                           cycles={c: curriculum.CYCLES[c] for c in g.user.profile.cycles or []})


# ------------------------------------------------------------------ revenus, abonnement, statistiques
@bp.route("/revenus", methods=["GET", "POST"])
@tutor_required
def earnings():
    if request.method == "POST":
        po = payments.request_payout(g.user, request.form)
        flash(f"Demande de retrait {po.reference} enregistrée.", "success")
        return redirect(url_for("tutor.earnings"))
    return render_template("tutor/earnings.html", w=payments.wallet(g.user), weekly=payments.tutor_weekly(g.user),
                           p=g.user.profile, PAYOUT=profiles.PAYOUT_METHODS)


@bp.route("/abonnement", methods=["GET", "POST"])
@tutor_required
def plan():
    if request.method == "POST":
        pay = payments.start_for_plan(g.user, request.form.get("plan"), request.form)
        from .space import _go
        return _go(pay)
    return render_template("tutor/plan.html", plans=referentials.plans("tutor"), active=payments.active_plan(g.user),
                           methods={m: payments.METHODS[m] for m in payments.available_methods()},
                           mobile=payments.MOBILE)


@bp.route("/statistiques")
@tutor_required
def statistics():
    days = request.args.get("jours", 30, type=int)
    return render_template("tutor/stats.html", o=stats.tutor_overview(g.user, days), METRICS=stats.METRICS)


# ------------------------------------------------------------------ établissements (offres et invitations)
@bp.route("/etablissements", methods=["GET", "POST"])
@tutor_required
def jobs():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "apply":
            institutions.apply_job(g.user, request.form.get("job_id"), request.form.get("message"))
            flash("Candidature envoyée.", "success")
        elif action in ("accept", "decline"):
            institutions.answer_invitation(g.user, request.form.get("member_id"), action == "accept")
            flash("Réponse enregistrée.", "success")
        return redirect(url_for("tutor.jobs"))
    return render_template("tutor/jobs.html", jobs=institutions.open_jobs(), invitations=institutions.invitations(g.user),
                           memberships=institutions.memberships(g.user))

