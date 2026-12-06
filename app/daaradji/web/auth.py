"""Compte : inscription (formulaire unique de la maquette), vérification d'email, connexion, profil, sécurité,
notifications, données personnelles, invitation du responsable légal, activation des comptes d'exploitation."""
from flask import current_app, Blueprint, Response, abort, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import select, update

from ..db import Session
from ..models import Notification
from ..services import (access, curriculum, identity, institutions, learners as learners_svc, profiles,
                        referentials, scheduling)
from ..utils import DomainError, utcnow
from .helpers import (auth_limiter, base_url, client_ip, login_account_limiter, login_ip_limiter, login_required,
                      safe_next)

bp = Blueprint("auth", __name__)


def login_session(user):
    session.clear()
    session.permanent = True
    s = identity.open_session(user, client_ip(), request.headers.get("User-Agent"))
    session["uid"], session["sid"], session["pwd"] = user.id, s.id, user.password_hash[-16:]


def home_for(user):
    if user.state == "profile_incomplete":
        return url_for("auth.profile")
    if access.is_staff(user) and not user.role:
        return url_for("admin.home")
    if user.is_tutor:
        return url_for("tutor.home")
    if user.role in ("institution", "training_center"):
        return url_for("institution.home")
    return url_for("space.home")


def _form_context():
    return {"roles": access.ACCOUNT_ROLES, "cycles": curriculum.CYCLES, "need_cycles": curriculum.NEED_CYCLES,
            "goals": curriculum.GOALS, "subjects": referentials.subjects(), "regions": referentials.regions(),
            "series": referentials.entries("series"), "tutor_kinds": referentials.entries("tutor_kind"),
            "languages": referentials.entries("language"), "formulas": referentials.formulas()}


@bp.route("/connexion", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(home_for(g.user))
    if request.method == "POST":
        ip = client_ip()
        account_key = f"{ip}:{(request.form.get('identifier') or '').strip().lower()[:120]}"
        if login_ip_limiter.blocked(ip) or login_account_limiter.blocked(account_key):
            abort(429)
        try:
            user = identity.authenticate(request.form.get("identifier"), request.form.get("password"))
        except DomainError:
            login_ip_limiter.hit(ip)
            login_account_limiter.hit(account_key)
            raise
        login_account_limiter.reset(account_key)
        login_session(user)
        flash(f"Bienvenue, {user.first_name or user.pseudo} !", "success")
        return redirect(safe_next(request.form.get("next")) or home_for(user))
    return render_template("auth/login.html", next=request.args.get("next", ""))


@bp.route("/deconnexion", methods=["POST"])
def logout():
    if g.user and session.get("sid"):
        try:
            identity.revoke_session(g.user, session["sid"])
        except DomainError:
            pass
    session.clear()
    flash("Vous êtes déconnecté.", "info")
    return redirect(url_for("public.home"))


@bp.route("/inscription", methods=["GET", "POST"])
def signup():
    """Formulaire unique (maquette) : type de compte, identité, localité, données scolaires ou d'enseignement."""
    if g.user:
        return redirect(home_for(g.user))
    if request.method == "POST":
        auth_limiter.check(f"signup:{client_ip()}")
        try:
            identity.register(request.form.get("email"), request.form.get("username"), request.form.get("password"),
                              request.form.get("password2"), request.form.get("role"), base_url(),
                              form=request.form, consent_origin=client_ip())
        except DomainError as exc:
            Session.rollback()
            flash(str(exc), "error")
            return render_template("auth/signup.html", form=request.form, role=request.form.get("role", ""),
                                   **_form_context()), 400
        return render_template("auth/check_email.html", signup=True)
    role = request.args.get("role", "")
    return render_template("auth/signup.html", form={}, role=role if role in access.ACCOUNT_ROLES else "",
                           **_form_context())


@bp.route("/verification/<token>")
def verify(token):
    auth_limiter.check(f"verify:{client_ip()}")
    try:
        user = identity.verify_email(token)
    except DomainError as exc:
        return render_template("auth/link_invalid.html", message=str(exc), resend=True), 400
    login_session(user)
    flash("Adresse email vérifiée. Bienvenue sur DARRAJII-XAMXAM !", "success")
    return redirect(home_for(user))


@bp.route("/verification/renvoyer", methods=["GET", "POST"])
def resend():
    if request.method == "POST":
        auth_limiter.check(f"resend:{client_ip()}")
        identity.resend_verification(request.form.get("identifier"), base_url())
        return render_template("auth/check_email.html", signup=True)
    return render_template("auth/forgot.html", resend=True)


@bp.route("/activation/<token>", methods=["GET", "POST"])
def activate(token):
    """Comptes d'exploitation invités (administration, modération, comptabilité, support)."""
    try:
        _, user = identity.get_activation(token)
    except DomainError as exc:
        return render_template("auth/link_invalid.html", message=str(exc)), 400
    if request.method == "POST":
        auth_limiter.check(f"activate:{client_ip()}")
        user = identity.activate(token, request.form.get("pseudo"), request.form.get("password"),
                                 request.form.get("password2"), request.form.get("phone"))
        login_session(user)
        flash("Compte activé.", "success")
        return redirect(home_for(user))
    return render_template("auth/activate.html", email=user.email)


@bp.route("/mot-de-passe/oublie", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        auth_limiter.check(f"reset:{client_ip()}")
        identity.request_password_reset(request.form.get("identifier"), base_url())
        return render_template("auth/check_email.html")
    return render_template("auth/forgot.html")


@bp.route("/mot-de-passe/reinitialiser/<token>", methods=["GET", "POST"])
def reset(token):
    if request.method == "POST":
        auth_limiter.check(f"reset-do:{client_ip()}")
        try:
            identity.reset_password(token, request.form.get("password"), request.form.get("password2"))
        except DomainError as exc:
            if "lien" in str(exc):
                return render_template("auth/link_invalid.html", message=str(exc)), 400
            raise
        session.clear()
        flash("Mot de passe modifié. Vous pouvez vous connecter.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/reset.html")


# ------------------------------------------------------------------ responsable légal (mineurs)
@bp.route("/responsable/<token>", methods=["GET", "POST"])
def guardian(token):
    """Invitation envoyée par un mineur : le parent se connecte (ou crée un compte parent) puis accepte."""
    try:
        lr = learners_svc.invitation(token)
    except DomainError as exc:
        return render_template("auth/link_invalid.html", message=str(exc)), 400
    if request.method == "POST":
        if not g.user:
            abort(401)
        auth_limiter.check(f"guardian:{client_ip()}")
        learners_svc.accept_guardian(g.user, token, request.form.get("decision") == "accept", client_ip())
        flash("Réponse enregistrée.", "success")
        return redirect(url_for("space.home"))
    return render_template("auth/guardian.html", lr=lr, token=token)


# ------------------------------------------------------------------ profil
@bp.route("/compte/profil", methods=["GET", "POST"])
@login_required
def profile():
    user = g.user
    if request.method == "POST":
        was_incomplete = user.state == "profile_incomplete"
        action = request.form.get("action", "general")
        if action == "general":
            profiles.update(user, request.form, request.files)
        elif action == "tutor":
            profiles.update_tutor(user, request.form)
        elif action == "payout":
            profiles.set_payout(user, request.form)
        elif action == "learner":
            lr = learners_svc.own_learner(user)
            if not lr:
                raise DomainError("Aucune fiche apprenant associée.")
            learners_svc.update(user, lr.id, request.form)
        elif action == "guardian":
            lr = learners_svc.own_learner(user)
            if not lr or not lr.is_minor:
                raise DomainError("Réservé aux apprenants mineurs.")
            learners_svc.invite_guardian(user, lr, request.form.get("guardian_email"), base_url())
            flash("Invitation envoyée à ton responsable.", "success")
            return redirect(url_for("auth.profile"))
        if was_incomplete and user.state == "active":
            flash("Profil complété : votre compte est actif.", "success")
            return redirect(home_for(user))
        missing = profiles.missing(user)
        flash("Profil enregistré." + (f" Il manque : {', '.join(missing)}." if missing else ""),
              "success" if not missing else "info")
        return redirect(url_for("auth.profile"))
    p = profiles.get(user)
    ctx = _form_context()
    return render_template("auth/profile.html", p=p, missing=profiles.missing(user),
                           completion=profiles.completion(user), learner=learners_svc.own_learner(user),
                           departements=referentials.departements(p.region) if p.region else [],
                           communes=referentials.communes(p.region) if p.region else [],
                           payout_methods={"wave": "Wave", "om": "Orange Money", "free": "Free Money"},
                           institution=institutions.mine(user) if user.role in ("institution", "training_center")
                           else None, DAYS=scheduling.DAYS, **ctx)


@bp.route("/compte/securite", methods=["GET", "POST"])
@login_required
def security():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "password":
            identity.change_password(g.user, request.form.get("current"), request.form.get("password"),
                                     request.form.get("password2"))
            flash("Mot de passe modifié.", "success")
        elif action == "revoke":
            identity.revoke_session(g.user, request.form.get("session_id"))
            flash("Appareil déconnecté.", "success")
        elif action == "regional":
            identity.set_regional(g.user, request.form.get("language"), request.form.get("timezone"),
                                  current_app.config.get("LANGUAGES"))
            flash("Préférences enregistrées.", "success")
        elif action == "token":
            _, raw = identity.issue_api_token(g.user, request.form.get("name"))
            Session.commit()
            # Affiché une seule fois dans la réponse (jamais dans un flash : il transiterait par le cookie).
            return render_template("auth/security.html", sessions=identity.sessions(g.user),
                                   current_sid=session.get("sid"), tokens=identity.api_tokens(g.user), new_token=raw)
        elif action == "revoke_token":
            identity.revoke_api_token(g.user, request.form.get("token_id"))
            flash("Jeton révoqué.", "success")
        elif action == "delete":
            profiles.delete_account(g.user, request.form.get("password"))
            Session.commit()
            session.clear()
            flash("Votre compte a été supprimé et vos données personnelles anonymisées.", "success")
            return redirect(url_for("public.home"))
        return redirect(url_for("auth.security"))
    return render_template("auth/security.html", sessions=identity.sessions(g.user), current_sid=session.get("sid"),
                           tokens=identity.api_tokens(g.user))


@bp.route("/compte/theme", methods=["POST"])
@login_required
def theme():
    prefs = dict(g.user.preferences or {})
    prefs["theme"] = request.form.get("theme") if request.form.get("theme") in ("light", "dark", "auto") else "auto"
    g.user.preferences = prefs
    return redirect(safe_next(request.form.get("next")) or home_for(g.user))


@bp.route("/compte/donnees.json")
@login_required
def export():
    data = profiles.export_data(g.user)
    return Response(data, mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=mes-donnees-darrajii.json"})


@bp.route("/compte/notifications", methods=["GET", "POST"])
@login_required
def notifications():
    if request.method == "POST":
        Session.execute(update(Notification).where(Notification.user_id == g.user.id,
                                                   Notification.read_at.is_(None)).values(read_at=utcnow()))
        return redirect(url_for("auth.notifications"))
    rows = Session.scalars(select(Notification).where(Notification.user_id == g.user.id)
                           .order_by(Notification.created_at.desc()).limit(100)).all()
    return render_template("auth/notifications.html", rows=rows)


@bp.context_processor
def _regional_choices():
    """Langues et fuseaux proposés sur la page Sécurité (readme_cons §33)."""
    from ..socle import regional
    return {"languages": {c: regional.LANGUAGE_NAMES.get(c, c) for c in
                          regional.available(current_app.config.get("LANGUAGES"))},
            "timezones": identity.TIMEZONES}
