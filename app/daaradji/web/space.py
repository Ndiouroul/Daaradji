"""Espace apprenant / parent (maquette : onglets Accueil, Cours, Progrès, Messages, Profil) et pages partagées par
tous les comptes connectés : messagerie, paiements (retour, démonstration, virement, reçu), assistant, favoris,
signalements."""
from datetime import timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..db import Session
from ..models import AssessmentAssignment, Attempt, Enrollment, Lesson, TutorGroup, User
from ..services import (access, assessments, assistant, courses, curriculum, institutions, learners as learners_svc,
                        lessons, messaging, paths, payments, referentials, scheduling, search, trust)
from ..utils import NotFound, utcnow
from .helpers import RateLimiter, client_ip, operational_required, safe_next

bp = Blueprint("space", __name__)
ai_limiter = RateLimiter("ai_web", limit=30, window=300)
msg_limiter = RateLimiter("msg_web", limit=30, window=60)


def _family():
    return learners_svc.of(g.user)


def _back(endpoint="space.home", **kw):
    return redirect(safe_next(request.form.get("next")) or url_for(endpoint, **kw))


def _week(offset=0):
    start, end, monday = scheduling.week_bounds(scheduling.local_today() + timedelta(weeks=offset))
    return monday, monday + timedelta(days=6), start, end


# ------------------------------------------------------------------ accueil
@bp.route("/espace")
@operational_required
def home():
    if g.user.is_tutor:
        return redirect(url_for("tutor.home"))
    fam = _family()
    own = learners_svc.own_learner(g.user)
    enrollments = courses.for_family(g.user)
    pending_consent = own and own.is_minor and not learners_svc.can_act(g.user, own)
    todo = [a for a in assessments.assignments_for(g.user) if a.status in ("assigned", "in_progress")]
    lr = own or (fam[0] if fam else None)
    suggestions = search.tutors(g.user, learner=lr, limit=4, log=False) if lr and lr.needs else []
    return render_template("space/home.html", family=fam, own=own, enrollments=enrollments,
                           upcoming=lessons.upcoming(g.user, days=14, limit=6), todo=todo[:5],
                           pending_consent=pending_consent, suggestions=suggestions, learner=lr,
                           groups=courses.open_groups(cycle=lr.cycle if lr else None)[:4])


# ------------------------------------------------------------------ enfants (parent) et fiche apprenant
@bp.route("/espace/enfants", methods=["GET", "POST"])
@operational_required
def children():
    access.require_perm(g.user, "learners.manage")
    if request.method == "POST":
        lr = learners_svc.add_child(g.user, request.form, client_ip())
        flash(f"{lr.first_name} a été ajouté(e).", "success")
        return redirect(url_for("space.learner", learner_id=lr.id))
    return render_template("space/children.html", family=_family(), cycles=curriculum.CYCLES,
                           goals=curriculum.GOALS, subjects=referentials.subjects(),
                           series=referentials.entries("series"), regions=referentials.regions(),
                           need_cycles=curriculum.NEED_CYCLES)


@bp.route("/espace/apprenants/<learner_id>", methods=["GET", "POST"])
@operational_required
def learner(learner_id):
    lr = learners_svc.get(g.user, learner_id, manage=True)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "update":
            learners_svc.update(g.user, lr.id, request.form)
            flash("Fiche mise à jour.", "success")
        elif action == "restriction":
            learners_svc.set_restriction(g.user, lr.id, request.form.get("key"), request.form.get("allowed") == "1")
            flash("Réglage enregistré.", "success")
        elif action == "revoke":
            learners_svc.revoke_consent(g.user, lr.id, client_ip())
            flash("Autorisation retirée.", "success")
        elif action == "archive":
            learners_svc.archive(g.user, lr.id)
            flash("Fiche archivée.", "success")
            return redirect(url_for("space.children"))
        elif action == "diagnostic":
            asg = assessments.initial_diagnostic(g.user, lr.id, request.form.get("subject"))
            att = assessments.start(g.user, asg.id)
            return redirect(url_for("space.attempt", attempt_id=att.id))
        return redirect(url_for("space.learner", learner_id=lr.id))
    return render_template("space/learner.html", lr=lr, cycles=curriculum.CYCLES, goals=curriculum.GOALS,
                           subjects=referentials.subjects(), series=referentials.entries("series"),
                           regions=referentials.regions(), need_cycles=curriculum.NEED_CYCLES,
                           communes=referentials.communes(lr.region) if lr.region else [],
                           is_guardian=access.is_guardian(g.user, lr),
                           class_subjects=referentials.subjects(lr.cycle))


# ------------------------------------------------------------------ réservations
@bp.route("/espace/reserver/<tutor_id>", methods=["POST"])
@operational_required
def book(tutor_id):
    e = courses.request_private(g.user, tutor_id, request.form)
    flash("Demande envoyée à l'enseignant : il a "
          f"{courses._cfg()['request_ttl_hours']} h pour l'accepter. Vous paierez ensuite.", "success")
    return redirect(url_for("space.enrollment", enrollment_id=e.id))


@bp.route("/espace/groupes/<group_id>/rejoindre", methods=["POST"])
@operational_required
def join(group_id):
    e = courses.join_group(g.user, group_id, request.form)
    flash("Place réservée : réglez le paiement pour la confirmer.", "success")
    return redirect(url_for("space.pay", enrollment_id=e.id))


@bp.route("/espace/programmes/<offering_id>/inscrire", methods=["POST"])
@operational_required
def enroll(offering_id):
    e = courses.enroll_offering(g.user, offering_id, request.form)
    return redirect(url_for("space.pay", enrollment_id=e.id))


@bp.route("/espace/cours")
@operational_required
def enrollments():
    rows = courses.for_tutor(g.user) if g.user.is_tutor else courses.for_family(g.user)
    offset = max(-52, min(52, request.args.get("semaine", 0, type=int)))
    d0, d1, s, e = _week(offset)
    week = lessons.calendar(g.user, s, e)
    return render_template("space/enrollments.html", rows=rows, week=week, d0=d0, d1=d1, offset=offset,
                           DAYS=scheduling.DAYS, to_local=scheduling.to_local, today=scheduling.local_today(),
                           timedelta_days=lambda n: timedelta(days=n))


@bp.route("/espace/cours/<enrollment_id>", methods=["GET", "POST"])
@operational_required
def enrollment(enrollment_id):
    e = courses.get(g.user, enrollment_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "cancel":
            courses.cancel_enrollment(g.user, e.id, request.form.get("reason"))
            flash("Inscription annulée.", "success")
        elif action == "review":
            trust.review(g.user, e.id, request.form)
            flash("Merci pour votre avis : il sera publié après modération.", "success")
        elif action == "refund":
            payments.request_refund(g.user, e, request.form.get("sessions", type=int), request.form.get("reason"))
            flash("Demande de remboursement envoyée à la finance.", "success")
        elif action == "message":
            conv = messaging.start(g.user, "enrollment", e.id, request.form.get("content"))
            return redirect(url_for("space.conversation", conversation_id=conv.id))
        return redirect(url_for("space.enrollment", enrollment_id=e.id))
    tutor = Session.get(User, e.tutor_id) if e.tutor_id else None
    return render_template("space/enrollment.html", e=e, tutor=tutor, lessons=_lessons_of(e),
                           address=courses.address_for(g.user, e),
                           payments=payments.for_enrollment(e), due=courses.remaining_due(e),
                           group=Session.get(TutorGroup, e.group_id) if e.group_id else None,
                           refundable=payments.unused_paid_sessions(e) if e.payer_id == g.user.id else 0,
                           reviewable=e.id in {x.id for x in trust.reviewable(g.user)},
                           criteria=trust.CRITERIA["tutor"], is_payer=e.payer_id == g.user.id,
                           is_tutor=e.tutor_id == g.user.id)


def _lessons_of(e):
    from sqlalchemy import select
    from ..models import LessonParticipant
    return Session.scalars(select(Lesson).join(LessonParticipant, LessonParticipant.lesson_id == Lesson.id)
                           .where(LessonParticipant.enrollment_id == e.id).order_by(Lesson.start_at)).all()


# ------------------------------------------------------------------ séances
@bp.route("/espace/seances/<lesson_id>", methods=["GET", "POST"])
@operational_required
def lesson(lesson_id):
    les = lessons.get(g.user, lesson_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "cancel":
            lessons.cancel_session(g.user, les.id, request.form.get("reason"))
            flash("Séance annulée.", "success")
        elif action == "dispute":
            lessons.dispute(g.user, les.id, request.form.get("reason"))
            flash("Contestation transmise : la rémunération est suspendue pendant l'examen.", "success")
        return redirect(url_for("space.lesson", lesson_id=les.id))
    role = lessons.role_in(g.user, les)
    if role == "tutor":
        return redirect(url_for("tutor.lesson", lesson_id=les.id))
    return render_template("space/lesson.html", les=les, role=role, parts=lessons.my_parts(g.user, les),
                           events=lessons.events(les), tutor=Session.get(User, les.tutor_id), place=lessons.place_for(g.user, les),
                           now=utcnow(), dispute_hours=lessons._cfg()["dispute_hours"])


# ------------------------------------------------------------------ paiements
@bp.route("/espace/cours/<enrollment_id>/payer", methods=["GET", "POST"])
@operational_required
def pay(enrollment_id):
    e = courses.get(g.user, enrollment_id)
    if request.method == "POST":
        p = payments.start_for_enrollment(g.user, e.id, request.form)
        return _go(p)
    return render_template("space/pay.html", e=e, due=courses.remaining_due(e), weekly=courses.weekly_price(e),
                           methods={m: payments.METHODS[m] for m in payments.available_methods()},
                           mobile=payments.MOBILE, phone=g.user.phone)


def _go(p):
    url = p.redirect_url or url_for("space.payment_return", reference=p.reference)
    if url.startswith("https://") or (url.startswith("/") and not url.startswith("//")):
        return redirect(url)
    abort(400)


@bp.route("/paiement/<reference>/retour")
@operational_required
def payment_return(reference):
    p = payments.get_for_payer(g.user, reference)
    return render_template("space/payment.html", p=p, METHODS=payments.METHODS,
                           e=Session.get(Enrollment, p.enrollment_id) if p.enrollment_id else None)


@bp.route("/paiement/<reference>/demo", methods=["GET", "POST"])
@operational_required
def payment_demo(reference):
    """Paiement de démonstration (hors production) : passe par le même webhook signé qu'un opérateur réel."""
    p = payments.get_for_payer(g.user, reference)
    if request.method == "POST":
        payments.sandbox_decide(g.user, reference, request.form.get("outcome"))
        return redirect(url_for("space.payment_return", reference=reference))
    return render_template("space/payment_demo.html", p=p)


@bp.route("/paiement/<reference>/virement", methods=["GET", "POST"])
@operational_required
def payment_transfer(reference):
    p = payments.get_for_payer(g.user, reference)
    if request.method == "POST":
        payments.declare_transfer(g.user, reference, request.form.get("bank_reference"))
        flash("Virement déclaré : il sera confirmé à réception par la finance.", "success")
        return redirect(url_for("space.payment_return", reference=reference))
    from flask import current_app
    return render_template("space/payment_transfer.html", p=p, iban=current_app.config.get("BANK_IBAN", ""),
                           bank=current_app.config.get("BANK_NAME", ""))


@bp.route("/paiement/<reference>/annuler", methods=["POST"])
@operational_required
def payment_cancel(reference):
    payments.cancel(g.user, reference)
    flash("Paiement annulé.", "info")
    return redirect(url_for("space.payments_list"))


@bp.route("/paiement/<reference>/recu")
@operational_required
def receipt(reference):
    return render_template("space/receipt.html", r=payments.receipt(g.user, reference))


@bp.route("/espace/paiements")
@operational_required
def payments_list():
    return render_template("space/payments.html", rows=payments.of_user(g.user), METHODS=payments.METHODS)


# ------------------------------------------------------------------ évaluations et progrès
@bp.route("/espace/evaluations")
@operational_required
def evaluations():
    rows = assessments.assignments_for(g.user, request.args.get("learner") or None)
    return render_template("space/evaluations.html", rows=rows, family=_family())


@bp.route("/espace/evaluations/<assignment_id>/commencer", methods=["POST"])
@operational_required
def start_evaluation(assignment_id):
    att = assessments.start(g.user, assignment_id)
    return redirect(url_for("space.attempt", attempt_id=att.id))


@bp.route("/espace/copies/<attempt_id>", methods=["GET", "POST"])
@operational_required
def attempt(attempt_id):
    att = Session.get(Attempt, attempt_id or "")
    asg = Session.get(AssessmentAssignment, att.assignment_id) if att else None
    if not att or not access.manages_learner(g.user, learners_svc.get(g.user, att.learner_id)):
        raise NotFound("Copie introuvable.")
    if att.status != "in_progress":
        return redirect(url_for("space.result", attempt_id=att.id))
    if request.method == "POST":
        if request.form.get("action") == "submit":
            assessments.submit(g.user, att.id, request.form)
            flash("Copie rendue.", "success")
            return redirect(url_for("space.result", attempt_id=att.id))
        assessments.save_answers(g.user, att.id, request.form)
        flash("Réponses enregistrées.", "info")
        return redirect(url_for("space.attempt", attempt_id=att.id))
    return render_template("space/attempt.html", att=att, a=asg.assessment,
                           questions=assessments.public_questions(asg.assessment), answers=att.answers or {},
                           scale=assessments.SCALE)


@bp.route("/espace/copies/<attempt_id>/resultat")
@operational_required
def result(attempt_id):
    att, a, show = assessments.result(g.user, attempt_id)
    return render_template("space/result.html", att=att, a=a, show=show)


@bp.route("/espace/progres")
@operational_required
def progress():
    fam = _family()
    lid = request.args.get("learner") or (fam[0].id if fam else None)
    if not lid:
        return render_template("space/progress.html", data=None, family=fam)
    data = assessments.progress(g.user, lid)
    return render_template("space/progress.html", data=data, family=fam, lr=data["learner"],
                           paths=paths.for_learner(g.user, lid), curriculum=curriculum)


@bp.route("/espace/parcours/<path_id>", methods=["GET", "POST"])
@operational_required
def path(path_id):
    p = paths.get(g.user, path_id)
    if request.method == "POST":
        paths.toggle_item(g.user, p.id, request.form.get("item_id"))
        return redirect(url_for("space.path", path_id=p.id))
    return render_template("space/path.html", p=p, can_edit=p.tutor_id == g.user.id)


# ------------------------------------------------------------------ messagerie (tous les comptes)
@bp.route("/messages")
@operational_required
def messages():
    archived = request.args.get("archives") == "1"
    return render_template("space/messages.html", rows=messaging.inbox(g.user, archived), archived=archived,
                           name=lambda u: messaging.display_name(g.user, u))


@bp.route("/messages/nouveau", methods=["POST"])
@operational_required
def new_message():
    msg_limiter.check(f"start:{g.user.id}")
    conv = messaging.start(g.user, request.form.get("context_type"), request.form.get("context_id"),
                           request.form.get("content"), request.form.get("recipient_id") or None)
    return redirect(url_for("space.conversation", conversation_id=conv.id))


@bp.route("/messages/<conversation_id>", methods=["GET", "POST"])
@operational_required
def conversation(conversation_id):
    if request.method == "POST":
        action = request.form.get("action", "send")
        if action == "send":
            msg_limiter.check(f"send:{g.user.id}")
            messaging.send(g.user, conversation_id, request.form.get("content"))
        elif action in ("archive", "unarchive"):
            messaging.set_archived(g.user, conversation_id, action == "archive")
        elif action in ("block", "unblock"):
            messaging.set_blocked(g.user, conversation_id, action == "block")
        elif action == "delete":
            messaging.delete_message(g.user, request.form.get("message_id"))
        return redirect(url_for("space.conversation", conversation_id=conversation_id))
    conv, msgs, read_by_other, part, others = messaging.thread(g.user, conversation_id)
    return render_template("space/conversation.html", conv=conv, msgs=msgs, read_by_other=read_by_other, part=part,
                           others=others, name=lambda u: messaging.display_name(g.user, u),
                           allowed=messaging.contact_allowed(conv))


# ------------------------------------------------------------------ assistant pédagogique
@bp.route("/assistant", methods=["GET", "POST"])
@bp.route("/assistant/<conv_id>", methods=["GET", "POST"])
@operational_required
def ai(conv_id=None):
    conv = assistant.get(conv_id, g.user) if conv_id else None
    if request.method == "POST":
        if request.form.get("action") == "new" or conv is None:
            conv = assistant.start(g.user, request.form.get("learner_id") or None)
        if request.form.get("content"):
            ai_limiter.check(f"ai:{g.user.id}")
            assistant.send(conv, request.form.get("content"), g.user)
        return redirect(url_for("space.ai", conv_id=conv.id))
    return render_template("space/assistant.html", conv=conv, msgs=assistant.messages(conv) if conv else [],
                           convs=assistant.conversations(g.user), suggestions=assistant.SUGGESTIONS,
                           family=_family() if not g.user.is_tutor else [], disclaimer=assistant.DISCLAIMER)


# ------------------------------------------------------------------ établissements : invitations et annonces
@bp.route("/espace/invitations", methods=["GET", "POST"])
@operational_required
def invitations():
    if request.method == "POST":
        institutions.answer_invitation(g.user, request.form.get("member_id"),
                                       request.form.get("decision") == "accept")
        flash("Réponse enregistrée.", "success")
        return redirect(url_for("space.invitations"))
    return render_template("space/invitations.html", rows=institutions.invitations(g.user))


@bp.route("/espace/annonces")
@operational_required
def announcements():
    return render_template("space/announcements.html", rows=institutions.announcements_for(g.user))


# ------------------------------------------------------------------ favoris et signalements
@bp.route("/favoris", methods=["GET", "POST"])
@operational_required
def favorites():
    if request.method == "POST":
        on = trust.toggle_favorite(g.user, request.form.get("target_type"), request.form.get("target_id"))
        flash("Ajouté aux favoris." if on else "Retiré des favoris.", "success")
        return _back("space.favorites")
    return render_template("space/favorites.html", rows=trust.favorites(g.user))


@bp.route("/signaler", methods=["POST"])
@operational_required
def report():
    trust.report(g.user, request.form.get("target_type"), request.form.get("target_id"),
                 request.form.get("reason"), request.form.get("description"))
    flash("Signalement transmis à l'équipe de modération. Merci.", "success")
    return _back()

