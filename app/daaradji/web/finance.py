"""Comptabilité de gestion des enseignants et établissements (même modèle que Y-Shops) : opérations saisies
(recettes de cours, achats de fournitures, transport, charges), écritures automatiques des cours réalisés et des
retraits, tableau de bord, journal chaîné. Périmètres : son activité + les établissements où l'on est
admin / finance (services/business.py)."""
import secrets

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from ..services import access, accounting_client, business
from .helpers import operational_required

bp = Blueprint("finance", __name__)


@bp.route("/comptabilite", methods=["GET", "POST"])
@operational_required
def accounting():
    access.require_perm(g.user, "accounting.view")
    if request.method == "POST":
        business.record(g.user, request.form.get("kind"), request.form.get("amount"), request.form.get("method"),
                        request.form.get("label"), request.form.get("category") or "",
                        request.form.get("scope_id") or None,
                        reference=f"web:{request.form.get('idem')}" if request.form.get("idem") else None)
        flash("Opération enregistrée et comptabilisée.", "success")
        return redirect(url_for("finance.accounting", scope_id=request.form.get("scope_id") or ""))
    requested = {"scope_id": request.args.get("scope_id"), "start": request.args.get("start"),
                 "end": request.args.get("end")}
    filters = accounting_client.pro_filters(g.user, requested)
    data = accounting_client.call("dashboard", {"start": requested["start"], "end": requested["end"], **filters},
                                  g.user)
    journal = accounting_client.call("journal", {"limit": 100, **filters}, g.user)
    return render_template("finance/accounting.html", data=data, journal=journal, params=requested,
                           scopes=business.scopes(g.user), KINDS=business.KINDS, METHODS=business.METHODS,
                           CATEGORIES=business.CATEGORIES, entries=business.entries(g.user, requested["scope_id"]),
                           idem=secrets.token_hex(12))
