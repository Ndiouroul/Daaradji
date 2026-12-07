"""Administration DARRAJII-XAMXAM /admin (README §9.6) : vérification des enseignants et établissements,
validations, comptes, mineurs et incidents, signalements, avis, litiges de séances, paiements (virements),
remboursements, retraits, grille tarifaire, abonnements, référentiels, programme scolaire, pages, paramètres
versionnés, comptabilité, équipe, audit, observabilité, exports."""
import json
from datetime import timedelta

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, or_, select

from ..db import Session
from ..models import (ApiRequestLog, AuditLog, ContactMessage, Institution, JobRun, OutboxEvent, Payment, Profile,
                      RoleAssignment, User, ValidationRequest)
from ..services import (access, accounting_client, curriculum, identity, institutions, lessons, payments,
                        profiles, referentials, search, settings, stats, trust, validation)
from ..utils import DomainError, utcnow
from .helpers import base_url

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def _staff_only():
    user = g.get("user")
    if not user:
        return redirect(url_for("auth.login", next=request.full_path))
    if user.state != "active" or not access.is_staff(user):
        abort(404)
    return None


def need(*roles):
    if not access.has_role(g.user, *roles):
        abort(403)


def render(template, **ctx):
    return render_template(template, roles=access.ROLES, **ctx)


def _like(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _users(ids):
    ids = {i for i in ids if i}
    return {u.id: u for u in Session.scalars(select(User).where(User.id.in_(ids or {""})))}


@bp.route("/")
def home():
    return render("admin/home.html", s=stats.platform(30), late=len(validation.overdue_reviews()),
                  to_verify=Session.scalar(select(func.count()).select_from(Profile).where(
                      Profile.verification_status.in_(("pending", "in_review")))) or 0,
                  disputes=len(lessons.disputes()), top=search.top_searches(),
                  refunds=len(payments.refunds("requested")), payouts=len(payments.payouts("requested")),
                  contacts=Session.scalar(select(func.count()).select_from(ContactMessage).where(
                      ContactMessage.status == "new")) or 0)


# ------------------------------------------------------------------ vérification des enseignants (§2.3)
@bp.route("/verifications", methods=["GET", "POST"])
def verifications():
    need("admin", "moderator")
    if request.method == "POST":
        profiles.decide_verification(g.user, request.form.get("user_id"), request.form.get("decision"),
                                     request.form.get("note"))
        flash("Décision enregistrée et notifiée à l'enseignant.", "success")
        return redirect(url_for("admin.verifications"))
    rows = Session.scalars(select(Profile).where(Profile.verification_status.in_(("pending", "in_review")))
                           .order_by(Profile.updated_at)).all()
    sel = Session.get(User, request.args.get("u") or "")
    detail = None
    if sel and sel.profile:
        detail = {"user": sel, "p": sel.profile, "docs": profiles.documents(sel.id),
                  "quals": profiles.qualifications(sel.id), "exps": profiles.experiences(sel.id),
                  "validation": validation.latest("profile", sel.profile.id)}
    return render("admin/verifications.html", rows=rows, users=_users(p.user_id for p in rows), detail=detail)


# ------------------------------------------------------------------ validations (analyse Y-GPU / locale)
@bp.route("/validations", methods=["GET", "POST"])
def validations():
    need("admin", "moderator")
    if request.method == "POST":
        f = request.form
        if f.get("action") == "retry":
            validation.retry(g.user, f.get("req_id"))
            flash("Demande relancée.", "success")
        else:
            validation.review(g.user, f.get("req_id"), f.get("decision"), f.get("note"))
            flash("Décision enregistrée.", "success")
        return redirect(url_for("admin.validations"))
    queue = validation.queue()
    recent = Session.scalars(select(ValidationRequest).where(ValidationRequest.status == "decided")
                             .order_by(ValidationRequest.decided_at.desc()).limit(40)).all()
    return render("admin/validations.html", queue=queue, results={r.id: validation.results_of(r) for r in queue},
                  recent=recent, late={r.id for r in validation.overdue_reviews()},
                  owners=_users([r.owner_id for r in queue] + [r.owner_id for r in recent]))


@bp.route("/validations/<req_id>")
def validation_detail(req_id):
    need("admin", "moderator")
    req = Session.get(ValidationRequest, req_id) or abort(404)
    h = validation.handler(req.entity_type)
    entity = h.load(req.entity_id)
    return render("admin/validation.html", req=req, entity=entity, results=validation.results_of(req),
                  versions=validation.versions(req.entity_type, req.entity_id),
                  payload=json.dumps(h.validation_payload(entity) if entity else {}, indent=2, ensure_ascii=False,
                                     default=str), owner=Session.get(User, req.owner_id))


# ------------------------------------------------------------------ établissements
@bp.route("/etablissements", methods=["GET", "POST"])
def institutions_page():
    need("admin", "moderator")
    if request.method == "POST":
        institutions.decide(g.user, request.form.get("institution_id"), request.form.get("decision"),
                            request.form.get("note"))
        flash("Décision enregistrée.", "success")
        return redirect(url_for("admin.institutions_page"))
    rows = Session.scalars(select(Institution).order_by(Institution.updated_at.desc()).limit(300)).all()
    return render("admin/institutions.html", rows=rows, owners=_users(i.owner_id for i in rows))


# ------------------------------------------------------------------ signalements, incidents, avis, litiges
@bp.route("/moderation", methods=["GET", "POST"])
def moderation():
    need("admin", "moderator", "support")
    if request.method == "POST":
        f = request.form
        action = f.get("action")
        if action == "report":
            trust.handle_report(g.user, f.get("report_id"), f.get("status"), f.get("resolution"))
        elif action == "incident":
            trust.open_incident(g.user, f)
        elif action == "incident_action":
            trust.incident_action(g.user, f.get("incident_id"), f.get("op"), f.get("note"))
        elif action == "restrict":
            trust.restrict(g.user, f.get("user_id"), f.get("kind"), f.get("reason"))
        elif action == "lift":
            trust.lift(g.user, f.get("restriction_id"))
        elif action == "review":
            trust.moderate_review(g.user, f.get("review_id"), f.get("op"), f.get("note"))
        elif action == "dispute":
            lessons.resolve_dispute(g.user, f.get("lesson_id"), f.get("outcome"), f.get("note"))
        flash("Action enregistrée.", "success")
        return redirect(url_for("admin.moderation", tab=f.get("tab", "")))
    reports_ = trust.reports()
    incidents_ = trust.incidents()
    reviews_ = trust.all_reviews("pending")
    disputes_ = lessons.disputes()
    ids = [r.reporter_id for r in reports_] + [i.user_id for i in incidents_] + [r.author_id for r in reviews_] + \
        [r.target_user_id for r in reviews_]
    return render("admin/moderation.html", reports=reports_, incidents=incidents_, reviews=reviews_,
                  disputes=disputes_, users=_users(ids), tab=request.args.get("tab") or "reports",
                  reasons=referentials.mapping("report_reason"))


# ------------------------------------------------------------------ comptes
@bp.route("/comptes", methods=["GET", "POST"])
def users():
    need("admin", "support", "moderator")
    if request.method == "POST":
        need("admin", "moderator")
        identity.set_account_state(g.user, request.form.get("user_id"), request.form.get("state"),
                                   request.form.get("reason"))
        flash("Compte mis à jour.", "success")
        return redirect(url_for("admin.users", q=request.form.get("q", "")))
    q = (request.args.get("q") or "").strip()[:80].lower()
    role = request.args.get("role") or None
    query = select(User).order_by(User.created_at.desc()).limit(150)
    if q:
        query = query.where(or_(func.lower(User.email).like(_like(q), escape="\\"),
                                func.lower(User.pseudo).like(_like(q), escape="\\"),
                                func.lower(User.last_name).like(_like(q), escape="\\")))
    if role:
        query = query.where(User.role == role)
    rows = Session.scalars(query).all()
    return render("admin/users.html", rows=rows, q=q, role=role or "", states=identity.STATES,
                  account_roles=access.ACCOUNT_ROLES,
                  restrictions={u.id: trust.restrictions_of(u.id) for u in rows})


@bp.route("/equipe", methods=["GET", "POST"])
def team():
    need("admin")
    if request.method == "POST":
        f = request.form
        if f.get("action") == "invite":
            expires = None
            if f.get("expires_on"):
                from datetime import datetime
                try:
                    expires = datetime.strptime(f["expires_on"], "%Y-%m-%d")
                except ValueError:
                    raise DomainError("Date d'expiration invalide.")
            identity.invite_staff(g.user, f.get("email"), f.get("role"), "global", None, base_url(), expires)
            flash("Rôle attribué.", "success")
        elif f.get("action") == "revoke":
            identity.revoke_role(g.user, f.get("assignment_id"))
            flash("Rôle retiré.", "success")
        return redirect(url_for("admin.team"))
    rows = Session.scalars(select(RoleAssignment).where(RoleAssignment.active.is_(True))
                           .order_by(RoleAssignment.created_at)).all()
    return render("admin/team.html", rows=rows, users=_users(r.user_id for r in rows))


# ------------------------------------------------------------------ finance : paiements, remboursements, retraits
@bp.route("/finance", methods=["GET", "POST"])
def finance():
    need("admin", "accountant")
    if request.method == "POST":
        f = request.form
        action = f.get("action")
        if action == "confirm_transfer":
            payments.confirm_transfer(g.user, f.get("payment_id"), f.get("bank_reference"), f.get("amount"))
            flash("Virement confirmé.", "success")
        elif action == "reject_transfer":
            payments.reject_transfer(g.user, f.get("payment_id"), f.get("reason"))
            flash("Virement rejeté.", "success")
        elif action == "refund":
            payments.decide_refund(g.user, f.get("refund_id"), f.get("decision") == "approve", f.get("note"),
                                   f.get("provider_reference", ""))
            flash("Remboursement traité.", "success")
        elif action == "payout":
            payments.decide_payout(g.user, f.get("payout_id"), f.get("op"), f.get("note", ""),
                                   f.get("provider_reference", ""))
            flash("Retrait traité.", "success")
        return redirect(url_for("admin.finance", tab=f.get("tab", "")))
    pays = payments.all_payments(request.args.get("status") or None)
    refunds_ = payments.refunds()
    payouts_ = payments.payouts()
    ids = [p.payer_id for p in pays] + [r.requested_by_id for r in refunds_] + [p.user_id for p in payouts_]
    return render("admin/finance.html", pays=pays, refunds=refunds_, payouts=payouts_, users=_users(ids),
                  METHODS=payments.METHODS, tab=request.args.get("tab") or "payments",
                  refund_payments={r.id: Session.get(Payment, r.payment_id)
                                   for r in refunds_}, now=utcnow())


@bp.route("/comptabilite", methods=["GET", "POST"])
def accounting():
    need("admin", "accountant")
    if request.method == "POST":
        f = request.form
        op = f.get("op")
        params = {"close": {"day": f.get("day")}, "integrity": {},
                  "reverse": {"seq": f.get("seq"), "reason": f.get("reason")},
                  "resolve": {"id": f.get("id"), "status": f.get("status"), "resolution": f.get("resolution")},
                  "declare": {"day": f.get("day"), "account": f.get("account"), "amount": f.get("amount")}}.get(op)
        if params is None:
            abort(400)
        accounting_client.call(op, params, g.user)
        flash("Opération comptable effectuée.", "success")
        return redirect(url_for("admin.accounting", scope_id=f.get("scope_id", "")))
    filters = accounting_client.scope_filters(g.user, {"scope_id": request.args.get("scope_id")})
    params = {"start": request.args.get("start"), "end": request.args.get("end"), **filters}
    names = {f"user:{u.id}": u.display_name for u in Session.scalars(select(User).where(
        User.role.in_(tuple(access.PRO_ROLES))))}
    names.update({f"ins:{i.id}": i.name for i in Session.scalars(select(Institution))})
    names["platform"] = "Plateforme DARRAJII-XAMXAM"
    return render("admin/accounting.html", data=accounting_client.call("dashboard", params, g.user),
                  report=accounting_client.call("report", {**params, "group_by": "scope_id"}, g.user),
                  journal=accounting_client.call("journal", {"limit": 100, **filters}, g.user),
                  anomalies=accounting_client.call("anomalies", {}, g.user),
                  closures=accounting_client.call("closures", {}, g.user), names=names, params=params,
                  status=accounting_client.call("status", {}, g.user))


# ------------------------------------------------------------------ grille tarifaire, abonnements, référentiels
@bp.route("/tarifs", methods=["GET", "POST"])
def pricing():
    need("admin", "accountant")
    if request.method == "POST":
        f = request.form
        if f.get("ref") == "plan":
            referentials.save_plan(g.user, f, f.get("id"))
        else:
            referentials.save_formula(g.user, f, f.get("id") or None)
        flash("Grille mise à jour (les inscriptions existantes gardent leurs montants).", "success")
        return redirect(url_for("admin.pricing"))
    return render("admin/pricing.html", formulas=referentials.formulas(active_only=False),
                  plans=referentials.plans(active_only=False))


@bp.route("/referentiels", methods=["GET", "POST"])
def referentials_page():
    need("admin", "moderator")
    kind = request.values.get("kind") or "subject"
    if kind not in referentials.KINDS:
        abort(404)
    if request.method == "POST":
        referentials.save_entry(g.user, kind, request.form, request.form.get("id") or None)
        flash("Référentiel mis à jour.", "success")
        return redirect(url_for("admin.referentials_page", kind=kind))
    return render("admin/referentials.html", kind=kind, kinds=referentials.KINDS,
                  rows=referentials.entries(kind, active_only=False), cycles=curriculum.CYCLES)


@bp.route("/programme", methods=["GET", "POST"])
def curriculum_page():
    """Référentiel pédagogique versionné : brouillon cloné, édition, prérequis, publication."""
    need("admin", "moderator")
    if request.method == "POST":
        f = request.form
        action = f.get("action")
        if action == "draft":
            curriculum.start_draft(g.user, f.get("note", ""))
        elif action == "add":
            curriculum.add_node(g.user, f.get("parent_id"), f.get("kind"), f.get("name"), f.get("code", ""))
        elif action == "edit":
            curriculum.edit_node(g.user, f.get("node_id"), f.get("name"), f.get("active") == "1")
        elif action == "prereq":
            curriculum.add_prerequisite(g.user, f.get("skill_id"), f.get("prerequisite_id"))
        elif action == "publish":
            curriculum.publish(g.user)
            flash("Nouvelle version du programme publiée.", "success")
        return redirect(url_for("admin.curriculum_page", node=f.get("parent_id") or f.get("node_id") or ""))
    draft = curriculum.draft()
    version = draft or curriculum.published()
    node = curriculum.node(request.args.get("node")) if request.args.get("node") else None
    if node and node.version_id != version.id:
        node = None
    return render("admin/curriculum.html", draft=draft, version=version, versions=curriculum.versions(),
                  node=node, children=curriculum.children(node.id if node else None, version=version, include_inactive=True),
                  trail=_trail(node), KINDS=curriculum.KIND_LABELS,
                  PARENTS=curriculum.PARENTS)


def _trail(node):
    out = []
    while node is not None and len(out) < 12:
        out.insert(0, node)
        node = curriculum.node(node.parent_id) if node.parent_id else None
    return out


@bp.route("/pages", methods=["GET", "POST"])
def pages():
    need("admin")
    slug = request.values.get("slug") or "presentation"
    if slug not in referentials.DEFAULT_PAGES:
        abort(404)
    if request.method == "POST":
        referentials.save_page(g.user, slug, request.form)
        flash("Page publiée.", "success")
        return redirect(url_for("admin.pages", slug=slug))
    return render("admin/pages.html", slug=slug, page=referentials.page(slug), slugs=referentials.DEFAULT_PAGES)


@bp.route("/parametres", methods=["GET", "POST"])
def settings_page():
    need("admin", "moderator", "accountant")
    if request.method == "POST":
        need("admin")
        try:
            data = json.loads(request.form.get("data") or "")
        except ValueError:
            raise DomainError("JSON invalide.")
        settings.publish(g.user, data, request.form.get("note"))
        flash("Nouvelle version des paramètres publiée.", "success")
        return redirect(url_for("admin.settings_page"))
    return render("admin/settings.html", current=json.dumps(settings.current(), indent=2, ensure_ascii=False),
                  versions=settings.versions())


# ------------------------------------------------------------------ contacts, exports, audit, observabilité
@bp.route("/contacts", methods=["GET", "POST"])
def contacts():
    need("admin", "support")
    if request.method == "POST":
        m = Session.get(ContactMessage, request.form.get("id") or "") or abort(404)
        m.status, m.handled_by_id = "handled", g.user.id
        return redirect(url_for("admin.contacts"))
    return render("admin/contacts.html", rows=Session.scalars(select(ContactMessage).order_by(
        ContactMessage.created_at.desc()).limit(200)).all())


@bp.route("/exports/<kind>.csv")
def export(kind):
    need("admin")
    if kind == "enseignants":
        data = search.export_tutors(g.user)
    elif kind == "besoins":
        data = search.export_needs(g.user)
    else:
        abort(404)
    return Response(data, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=darrajii-{kind}.csv"})


@bp.route("/audit")
def audit_log():
    need("admin", "accountant")
    return render("admin/audit.html", rows=Session.scalars(select(AuditLog).order_by(AuditLog.created_at.desc())
                                                          .limit(300)).all())


@bp.route("/observabilite", methods=["GET", "POST"])
def observability():
    need("admin", "support")
    from ..services import platform
    if request.method == "POST":
        if not g.user.is_system:  # sauvegardes : administrateur système (dashwood) uniquement
            abort(403)
        platform.request_action(g.user, request.form.get("action", ""), request.form.get("name", ""))
        flash("Demande transmise au worker de sauvegarde.", "success")
        return redirect(url_for("admin.observability"))
    since = utcnow() - timedelta(hours=24)
    api = Session.execute(select(ApiRequestLog.status_code, func.count(), func.avg(ApiRequestLog.duration_ms))
                          .where(ApiRequestLog.created_at >= since).group_by(ApiRequestLog.status_code)).all()
    vstats = Session.execute(select(ValidationRequest.status, func.count()).group_by(ValidationRequest.status)).all()
    return render("admin/observability.html", backups=platform.overview() if g.user.is_system else None, can_run_backups=g.user.is_system, acc_backups=_safe_backups() if g.user.is_system else None, api=api, validation_stats=vstats,
                  jobs=Session.scalars(select(JobRun).order_by(JobRun.started_at.desc()).limit(20)).all(),
                  outbox=Session.scalar(select(func.count()).select_from(OutboxEvent)) or 0,
                  last_events=Session.scalars(select(OutboxEvent).order_by(OutboxEvent.seq.desc()).limit(30)).all(),
                  accounting=accounting_client.call("status", {}, g.user) if access.has_role(g.user, "admin")
                  else None)



def _safe_backups():
    try:
        return accounting_client.call("backups", {}, g.user)
    except Exception:
        return None
