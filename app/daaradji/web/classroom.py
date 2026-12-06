"""Classe virtuelle (README §4.6) : page de la salle + points JSON (session + jeton CSRF en en-tête).

Synchronisation par interrogation (``state``) ; audio / vidéo / partage d'écran en WebRTC pair à pair, la
signalisation passant par le serveur ; TURN avec identifiants éphémères. Aucun enregistrement."""
from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import Session
from ..services import assessments, classroom, lessons, resources
from ..utils import DomainError
from .helpers import RateLimiter, operational_required

bp = Blueprint("classroom", __name__, url_prefix="/classe")
room_limiter = RateLimiter("classroom", limit=900, window=60)


def _json():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise DomainError("Requête invalide.")
    room_limiter.check(f"room:{g.user.id}")
    return data


@bp.route("/<lesson_id>", methods=["GET", "POST"])
@operational_required
def room(lesson_id):
    if request.method == "POST":  # démarrage par l'enseignant depuis la salle
        lessons.start(g.user, lesson_id)
        return redirect(url_for("classroom.room", lesson_id=lesson_id))
    try:
        les, pres = classroom.enter(g.user, lesson_id)
    except DomainError as exc:
        flash(str(exc), "error")
        return redirect(url_for("space.lesson", lesson_id=lesson_id))
    host = les.tutor_id == g.user.id
    quizzes = [a for a in assessments.mine(g.user) if a.status == "published"] if host else []
    docs = [r for r in resources.mine(g.user) if r.status == "published" and (r.pages or r.mime.startswith("image/"))] \
        if host else []
    return render_template("classroom/room.html", les=les, pres=pres, host=host, quizzes=quizzes, resources=docs,
                           live=pres is not None)


@bp.route("/<lesson_id>/etat")
@operational_required
def state(lesson_id):
    a = request.args
    data = classroom.state(g.user, lesson_id, a.get("op", 0, type=int), a.get("msg", 0, type=int),
                           a.get("sig", 0, type=int))
    Session.commit()
    return jsonify(data)


@bp.route("/<lesson_id>/ice")
@operational_required
def ice(lesson_id):
    les = lessons.get(g.user, lesson_id)
    if not classroom.role_for(g.user, les):
        return jsonify({"servers": []}), 404
    return jsonify({"servers": classroom.ice_servers(g.user)})


@bp.route("/<lesson_id>/dessin", methods=["POST"])
@operational_required
def draw(lesson_id):
    d = _json()
    return jsonify({"seq": classroom.draw(g.user, lesson_id, d.get("page", 1), d.get("ops"))})


@bp.route("/<lesson_id>/page", methods=["POST"])
@operational_required
def page(lesson_id):
    d = _json()
    pages = classroom.add_page(g.user, lesson_id, str(d.get("title") or "")[:80], d.get("resource_id") or None)
    return jsonify({"added": len(pages), "first": pages[0].number if pages else None})


@bp.route("/<lesson_id>/chat", methods=["POST"])
@operational_required
def chat(lesson_id):
    d = _json()
    return jsonify({"seq": classroom.chat(g.user, lesson_id, d.get("content"))})


@bp.route("/<lesson_id>/quiz", methods=["POST"])
@operational_required
def quiz(lesson_id):
    d = _json()
    return jsonify({"assigned": classroom.launch_quiz(g.user, lesson_id, d.get("assessment_id"))})


@bp.route("/<lesson_id>/permission", methods=["POST"])
@operational_required
def permission(lesson_id):
    d = _json()
    classroom.set_permission(g.user, lesson_id, d.get("user_id"), d.get("key"), bool(d.get("value")))
    return jsonify({"ok": True})


@bp.route("/<lesson_id>/signal", methods=["POST"])
@operational_required
def signal(lesson_id):
    d = _json()
    classroom.signal(g.user, lesson_id, d.get("to"), d.get("kind"), d.get("payload"))
    return jsonify({"ok": True})
