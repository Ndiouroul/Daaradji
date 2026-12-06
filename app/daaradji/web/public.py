"""Pages publiques DARRAJII-XAMXAM : accueil (maquette), tarifs, recherche d'enseignants, groupes ouverts,
établissements et programmes, ressources, pages éditoriales, médias (contrôle d'accès), PWA, santé."""
import json

from flask import Blueprint, Response, abort, current_app, g, redirect, render_template, request, send_file, url_for
from sqlalchemy import select

from ..db import Session
from ..models import ContactMessage, Institution, MediaFile, Profile, Resource, TutorDocument, User
from ..services import (access, courses, curriculum, institutions, learners as learners_svc, lessons,
                        media as media_svc, profiles, referentials, resources, scheduling, search, stats, storage,
                        trust)
from ..utils import DomainError, clean_email
from .helpers import auth_limiter, client_ip

bp = Blueprint("public", __name__)


def _viewer_learner():
    u = g.get("user")
    if not u or u.state != "active":
        return None
    lid = request.args.get("learner")
    if lid:
        try:
            return learners_svc.get(u, lid, manage=True)
        except DomainError:
            return None
    return learners_svc.default_for(u)


@bp.route("/")
def home():
    from .auth import home_for
    if g.user and request.args.get("site") is None:
        return redirect(home_for(g.user))
    return render_template("public/home.html", formulas=referentials.formulas(), subjects=referentials.subjects(),
                           cycles=curriculum.CYCLES, directory=search.directory()[:8])


@bp.route("/tarifs")
def pricing():
    return render_template("public/pricing.html", formulas=referentials.formulas(),
                           plans=referentials.plans(), cfg_weeks=_weeks())


def _weeks():
    from ..services import settings as app_settings
    return app_settings.current()["lessons"]["weeks_choices"]


@bp.route("/enseignants")
def tutors():
    lr = _viewer_learner()
    a = request.args
    subject = a.get("subject") or None
    cycle = a.get("cycle") or None
    if subject and subject not in referentials.subject_map():
        subject = None
    if cycle and cycle not in curriculum.CYCLES:
        cycle = None
    results = search.tutors(g.user, learner=lr, subject=subject, cycle=cycle, formula=a.get("formula") or None,
                            region=a.get("region") or None, commune=a.get("commune") or None,
                            language=a.get("language") or None, q=a.get("q"), limit=60)
    return render_template("public/tutors.html", results=results, learner=lr, args=a,
                           subjects=referentials.subjects(), formulas=referentials.formulas(),
                           regions=referentials.regions(), cycles=curriculum.CYCLES,
                           languages=referentials.entries("language"), PROX=referentials.PROXIMITY_LABELS)


@bp.route("/enseignants/annuaire")
def directory():
    return render_template("public/directory.html", directory=search.directory())


@bp.route("/enseignants/<tutor_id>")
def tutor(tutor_id):
    u = profiles.public_tutor(tutor_id)
    card = profiles.card(u)
    if not g.user or g.user.id != u.id:
        stats.bump(u.id, "profile_view")
    lr = _viewer_learner()
    family = learners_svc.of(g.user) if g.user and g.user.state == "active" else []
    groups = [x for x in courses.tutor_groups(u.id) if x.status == "open"]
    return render_template("public/tutor.html", t=u, card=card, pub=u.profile.public or {},
                           quals=profiles.qualifications(u.id), exps=profiles.experiences(u.id),
                           rating=trust.summary(u.id), groups=groups, seats=courses.seats_taken,
                           formulas=[f for f in referentials.formulas() if f.code in card["formulas"]],
                           grid=scheduling.grid(u.id), DAYS=scheduling.DAYS, SLOTS=scheduling.SOLO_TIMES,
                           learner=lr, family=family, weeks=_weeks(),
                           covers=referentials.covers(u.profile, referentials.loc_of(lr)) if lr else None,
                           favorite=trust.is_favorite(g.user, "tutor", u.id) if g.user else False,
                           today=scheduling.local_today())


@bp.route("/groupes")
def groups():
    lr = _viewer_learner()
    a = request.args
    rows = courses.open_groups(cycle=a.get("cycle") or (lr.cycle if lr else None),
                               class_code=a.get("class_code") or None, subject=a.get("subject") or None,
                               region=a.get("region") or None)
    tutors = {u.id: profiles.card(u) for u in Session.scalars(select(User).where(
        User.id.in_({x.tutor_id for x in rows} or {""})))}
    return render_template("public/groups.html", rows=rows, tutors=tutors, seats=courses.seats_taken, args=a,
                           learner=lr, subjects=referentials.subjects(), cycles=curriculum.CYCLES,
                           regions=referentials.regions())


@bp.route("/etablissements")
def institutions_list():
    kind = request.args.get("kind") if request.args.get("kind") in ("institution", "training_center") else None
    return render_template("public/institutions.html", rows=institutions.listed(kind, request.args.get("region")),
                           regions=referentials.regions(), kind=kind)


@bp.route("/etablissements/<slug>")
def institution(slug):
    ins = institutions.public(slug)
    return render_template("public/institution.html", ins=ins, pub=ins.public or {},
                           offerings=institutions.offerings(ins, published_only=True),
                           rating=trust.summary(ins.owner_id))


@bp.route("/programmes/<offering_id>")
def offering(offering_id):
    o = institutions.offering_public(offering_id)
    ins = Session.get(Institution, o.institution_id)
    family = learners_svc.of(g.user) if g.user and g.user.state == "active" else []
    return render_template("public/offering.html", o=o, ins=ins, enrolled=institutions.enrolled_count(o),
                           family=family)


@bp.route("/ressources")
def library():
    a = request.args
    rows = resources.library(g.user, subject=a.get("subject") or None, class_code=a.get("class_code") or None,
                             kind=a.get("kind") or None)
    return render_template("public/resources.html", rows=rows, args=a, subjects=referentials.subjects(),
                           kinds=resources.KINDS)


@bp.route("/ressources/<resource_id>")
def resource(resource_id):
    r = resources.get(g.user, resource_id)
    return render_template("public/resource.html", r=r, kinds=resources.KINDS)


@bp.route("/ressources/<resource_id>/fichier")
def resource_file(resource_id):
    r = resources.get(g.user, resource_id)
    if not r.file_key:
        abort(404)
    resources.downloaded(r)
    Session.commit()
    return _send(r.file_key, private=r.visibility != "public", download=r.title)


@bp.route("/pages/<slug>")
def page(slug):
    p = referentials.page(slug)
    if not p:
        abort(404)
    return render_template("public/page.html", page=p)


@bp.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        auth_limiter.check(f"contact:{client_ip()}")
        name = " ".join((request.form.get("name") or "").split())[:120]
        body = (request.form.get("body") or "").strip()[:4000]
        if len(name) < 2 or len(body) < 10:
            raise DomainError("Nom et message (10 caractères au moins) requis.")
        Session.add(ContactMessage(name=name, email=clean_email(request.form.get("email")),
                                   subject=(request.form.get("subject") or "")[:160], body=body))
        return render_template("public/contact.html", sent=True)
    return render_template("public/contact.html", sent=False)


# ------------------------------------------------------------------ données de formulaires (localités, classes)
@bp.route("/donnees/localites")
def localities():
    region = request.args.get("region") or ""
    if region not in referentials.regions():
        return {"regions": referentials.regions()}
    return {"region": region, "departements": referentials.departements(region),
            "communes": referentials.communes(region)}


@bp.route("/donnees/classes")
def classes_data():
    out = {}
    for code, (name, color, classes) in curriculum.CYCLES.items():
        out[code] = {"name": name, "color": color, "needs": code in curriculum.NEED_CYCLES,
                     "classes": [{"code": k, "short": short, "exam": exam} for k, short, _, exam in classes],
                     "subjects": [{"code": s.code, "name": s.name, "icon": (s.data or {}).get("icon", "")}
                                  for s in referentials.subjects(code)]}
    resp = current_app.response_class(json.dumps(out), mimetype="application/json")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


# ------------------------------------------------------------------ médias
def _media_allowed(key, user):
    bits = key.split("/")
    if len(bits) < 3 or ".." in bits:
        return False
    folder, entity_id = bits[0], bits[1]
    if folder == "classroom":
        from ..models import Lesson
        r = Session.get(Resource, entity_id)
        if r is not None:
            return resources.can_access(user, r) or _in_classroom_with(user, r)
        les = Session.get(Lesson, entity_id)
        return bool(les and user and lessons.role_in(user, les))
    mf = Session.scalar(select(MediaFile).where(MediaFile.storage_key == key))
    if not mf:
        return False
    if user and (mf.owner_id == user.id or access.can_moderate(user)):
        return True
    if folder == "documents":
        doc = Session.scalar(select(TutorDocument).where(TutorDocument.file_key == key))
        return profiles.can_read_document(user, doc)
    if folder == "resources":
        return resources.can_access(user, Session.get(Resource, entity_id))
    if mf.visibility == "private":
        return False
    if folder == "profiles":
        p = Session.scalar(select(Profile).where(Profile.user_id == entity_id))
        return bool(p and (p.public or {}).get("photo_key") == key)
    if folder == "institutions":
        ins = Session.get(Institution, entity_id)
        return bool(ins and ins.status == "active" and (ins.public or {}).get("logo_key") == key)
    return False


def _in_classroom_with(user, r):
    """Une page PDF projetée en classe est visible des participants de la séance où elle est affichée."""
    if not user:
        return False
    from ..models import ClassroomPage, Lesson
    for cp in Session.scalars(select(ClassroomPage).where(ClassroomPage.resource_id == r.id)):
        les = Session.get(Lesson, cp.lesson_id)
        if les and lessons.role_in(user, les):
            return True
    return False


def _send(key, private, download=None):
    try:
        stream, mimetype = storage.open_stream(key)
    except (DomainError, FileNotFoundError):
        abort(404)
    if stream is None:
        abort(404)
    kwargs = {}
    if download:
        ext = key.rsplit(".", 1)[-1] if "." in key else ""
        safe = "".join(c for c in download if c.isalnum() or c in " -_")[:60].strip() or "ressource"
        kwargs = {"as_attachment": True, "download_name": f"{safe}.{ext}" if ext else safe}
    resp = send_file(stream, mimetype=mimetype, **kwargs)
    resp.headers["Cache-Control"] = "private, no-store" if private else "public, max-age=86400"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@bp.route("/media/<path:key>")
def media(key):
    if not _media_allowed(key, g.get("user")):
        abort(404)
    return _send(key, private=not _media_allowed(key, None))


@bp.route("/media/t/<path:key>")
def media_signed(key):
    """Lien temporaire signé transmis à Y-GPU : aucun accès permanent aux fichiers."""
    if ".." in key or not media_svc.check_signature(key, request.args.get("exp"), request.args.get("sig")):
        abort(404)
    return _send(key, private=True)


# ------------------------------------------------------------------ PWA, robots, santé
@bp.route("/manifest.webmanifest")
def manifest():
    data = {"name": "DARRAJII-XAMXAM", "short_name": "DARRAJII", "lang": "fr", "start_url": "/",
            "display": "standalone", "background_color": "#FFFFFF", "theme_color": "#1E88E5",
            "description": "Tutorat et soutien scolaire au Sénégal",
            "icons": [{"src": url_for("static", filename="img/favicon.png"), "sizes": "64x64", "type": "image/png"},
                      {"src": url_for("static", filename="img/logo.jpg"), "sizes": "400x400",
                       "type": "image/jpeg", "purpose": "any"}]}
    return current_app.response_class(json.dumps(data), mimetype="application/manifest+json")


@bp.route("/sw.js")
def service_worker():
    resp = send_file(current_app.static_folder + "/js/sw.js", mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.route("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /espace\nDisallow: /enseignant\nDisallow: /etablissement\n"
                    "Disallow: /admin\nDisallow: /api/\nDisallow: /media/\nDisallow: /classe\n",
                    mimetype="text/plain")


@bp.route("/hors-ligne")
def offline():
    return render_template("public/offline.html")


@bp.route("/sante")
def health():
    Session.execute(select(1))
    return {"status": "ok"}

