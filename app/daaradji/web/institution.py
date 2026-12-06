"""Espace établissement / centre de formation (README §8) : fiche, personnel et rôles, programmes et formations,
recrutement d'enseignants, annonces, inscriptions, ressources et statistiques."""
from functools import wraps

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..db import Session
from ..models import Offering
from ..services import (access, curriculum, institutions, referentials, resources, scheduling, stats)
from ..utils import NotFound
from .helpers import base_url, operational_required

bp = Blueprint("institution", __name__, url_prefix="/etablissement")


def member_required(fn):
    @wraps(fn)
    @operational_required
    def wrapper(*args, **kwargs):
        if not institutions.mine(g.user):
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


def _ins(roles=None):
    ins = institutions.current(g.user, roles)
    g.ins_role = institutions.member_role(g.user, ins)
    return ins


@bp.route("/")
@member_required
def home():
    ins = _ins()
    return render_template("institution/home.html", ins=ins, role=g.ins_role,
                           offerings=institutions.offerings(ins), members=institutions.members(ins),
                           overview=stats.institution_overview(ins), applications=institutions.applications(ins),
                           ROLES=access.INSTITUTION_ROLES)


@bp.route("/fiche", methods=["GET", "POST"])
@member_required
def edit():
    ins = _ins(("admin",))
    if request.method == "POST":
        if request.form.get("action") == "submit":
            institutions.submit(g.user, ins.id)
            flash("Fiche envoyée en vérification.", "success")
        else:
            institutions.update(g.user, ins.id, request.form, request.files)
            flash("Fiche enregistrée.", "success")
        return redirect(url_for("institution.edit"))
    return render_template("institution/edit.html", ins=ins, cycles=curriculum.CYCLES, regions=referentials.regions(),
                           communes=referentials.communes(ins.region) if ins.region else [])


@bp.route("/personnel", methods=["GET", "POST"])
@member_required
def staff():
    ins = _ins(("admin",))
    if request.method == "POST":
        action = request.form.get("action")
        if action == "invite":
            institutions.invite_member(g.user, ins.id, request.form.get("email"), request.form.get("role"), base_url())
            flash("Invitation envoyée.", "success")
        elif action == "revoke":
            institutions.revoke_member(g.user, ins.id, request.form.get("member_id"))
            flash("Accès retiré.", "success")
        return redirect(url_for("institution.staff"))
    return render_template("institution/staff.html", ins=ins, members=institutions.members(ins),
                           ROLES=access.INSTITUTION_ROLES)


@bp.route("/programmes", methods=["GET", "POST"])
@member_required
def offerings():
    ins = _ins()
    if request.method == "POST":
        action = request.form.get("action")
        if action in ("publish", "close", "draft"):
            institutions.set_offering_status(g.user, request.form.get("offering_id"),
                                             {"publish": "published", "close": "closed", "draft": "draft"}[action])
        else:
            institutions.save_offering(g.user, request.form, request.form.get("offering_id") or None)
            flash("Programme enregistré.", "success")
        return redirect(url_for("institution.offerings"))
    edit = Session.get(Offering, request.args.get("modifier") or "")
    if edit and edit.institution_id != ins.id:
        raise NotFound("Programme introuvable.")
    return render_template("institution/offerings.html", ins=ins, rows=institutions.offerings(ins), edit=edit,
                           enrolled=institutions.enrolled_count, KINDS=institutions.OFFERING_KINDS,
                           subjects=referentials.subjects(), cycles=curriculum.CYCLES,
                           teachers=institutions.teachers(ins), DAYS=scheduling.DAYS, role=g.ins_role)


@bp.route("/inscriptions")
@member_required
def enrollments():
    ins = _ins()
    return render_template("institution/enrollments.html", ins=ins, rows=institutions.enrollments(g.user, ins))


@bp.route("/recrutement", methods=["GET", "POST"])
@member_required
def jobs():
    ins = _ins(("admin", "coordinator"))
    if request.method == "POST":
        action = request.form.get("action")
        if action == "post":
            institutions.post_job(g.user, request.form)
            flash("Offre publiée.", "success")
        elif action == "close":
            institutions.close_job(g.user, request.form.get("job_id"))
        elif action in ("accept", "decline"):
            institutions.answer_application(g.user, request.form.get("application_id"), action == "accept")
            flash("Réponse envoyée.", "success")
        return redirect(url_for("institution.jobs"))
    from sqlalchemy import select
    from ..models import JobPosting
    jobs_ = Session.scalars(select(JobPosting).where(JobPosting.institution_id == ins.id)
                            .order_by(JobPosting.created_at.desc())).all()
    return render_template("institution/jobs.html", ins=ins, jobs=jobs_, applications=institutions.applications(ins),
                           subjects=referentials.subjects())


@bp.route("/annonces", methods=["GET", "POST"])
@member_required
def announcements():
    ins = _ins(("admin", "coordinator", "teacher"))
    if request.method == "POST":
        institutions.announce(g.user, request.form)
        flash("Annonce envoyée aux familles concernées.", "success")
        return redirect(url_for("institution.announcements"))
    from sqlalchemy import select
    from ..models import Announcement
    rows = Session.scalars(select(Announcement).where(Announcement.institution_id == ins.id)
                           .order_by(Announcement.created_at.desc()).limit(100)).all()
    return render_template("institution/announcements.html", ins=ins, rows=rows,
                           offerings=institutions.offerings(ins))


@bp.route("/ressources", methods=["GET", "POST"])
@member_required
def resources_list():
    ins = _ins(("admin", "coordinator", "teacher"))
    if request.method == "POST":
        action = request.form.get("action")
        if action in ("hide", "show"):
            resources.hide(g.user, request.form.get("resource_id"), action == "hide")
        else:
            resources.save(g.user, request.form, request.files, request.form.get("resource_id") or None)
            flash("Ressource enregistrée.", "success")
        return redirect(url_for("institution.resources_list"))
    return render_template("institution/resources.html", ins=ins, rows=resources.mine(g.user), kinds=resources.KINDS,
                           visibility=resources.VISIBILITY, offerings=institutions.offerings(ins),
                           subjects=referentials.subjects(), cycles=curriculum.CYCLES)
