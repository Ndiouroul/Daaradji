"""Gestion de l'activité des enseignants et établissements → comptabilité (modèle Y-Shops).

Chaque enseignant tient la comptabilité de son activité dans le grand livre commun, périmètre ``user:<id>`` ;
un établissement dans ``ins:<id>`` (accessible à ses membres « administration » et « finance »). Les opérations
proviennent :
- des actions de la plateforme (séance réalisée, versement reçu — services/lessons.py, services/payments.py) ;
- de saisies déclarées (cours donnés hors plateforme, achats de fournitures, charges : transport, internet…).
Chaque opération est idempotente (référence unique) et produit un événement comptable.
"""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import Session
from ..models import BusinessEntry, Institution
from ..utils import DomainError, NotFound, money
from . import access
from .common import audit, emit, next_number

KINDS = {"sale": "Recette (cours, formation)", "purchase": "Achat", "expense": "Charge",
         "collection": "Encaissement d'une créance", "settlement": "Règlement d'une dette"}
METHODS = {"cash": "Espèces", "wave": "Wave", "om": "Orange Money", "free": "Free Money", "bank": "Banque",
           "credit": "À crédit (créance / dette)"}
CATEGORIES = {
    "sale": {"private_lesson": "Cours hors plateforme", "training": "Formation", "registration": "Frais d'inscription",
             "other_sale": "Autre recette"},
    "purchase": {"supplies": "Fournitures et manuels", "equipment": "Matériel (ordinateur, tableau…)",
                 "other_purchase": "Autre achat"},
    "expense": {"transport": "Transport (cours à domicile)", "internet": "Internet et téléphone", "rent": "Loyer",
                "salaries": "Salaires", "utilities": "Eau / électricité", "marketing": "Publicité",
                "payment_fees": "Frais bancaires et mobiles", "other": "Autre charge"},
    "collection": {"receivable": "Créance"}, "settlement": {"payable": "Dette fournisseur"},
}


def scopes(user):
    """Périmètres comptables : son activité propre + les établissements où la personne est admin / finance."""
    from . import institutions
    rows = [(f"user:{user.id}", "Mon activité")]
    for m in institutions.memberships(user, roles=("admin", "finance")):
        ins = Session.get(Institution, m.institution_id)
        rows.append((f"ins:{ins.id}", ins.name))
    return rows


def _check_scope(user, scope_id):
    if scope_id in (None, "", f"user:{user.id}"):
        return f"user:{user.id}"
    if scope_id in {s for s, _ in scopes(user)}:
        return scope_id
    raise NotFound("Périmètre introuvable.")


def record(user, kind, amount, method, label, category="", scope_id=None, resource=("", ""), reference=None):
    access.require_perm(user, "accounting.view")
    if kind not in KINDS:
        raise DomainError("Nature d'opération invalide.")
    if method not in METHODS or (method == "credit" and kind in ("collection", "settlement")):
        raise DomainError("Moyen de règlement invalide.")
    amount = money(amount)
    if amount <= 0:
        raise DomainError("Montant positif attendu.")
    label = (label or "").strip()[:160]
    if len(label) < 3:
        raise DomainError("Libellé requis.")
    if category and category not in CATEGORIES[kind]:
        raise DomainError("Catégorie invalide.")
    scope = _check_scope(user, scope_id)
    if reference and Session.scalar(select(BusinessEntry.id).where(BusinessEntry.reference == reference)):
        return None
    entry = BusinessEntry(number=next_number("OPE"), user_id=user.id, scope_id=scope, kind=kind,
                          category=category or next(iter(CATEGORIES[kind])), label=label, amount=amount,
                          method=method, resource_type=resource[0], resource_id=resource[1], reference=reference)
    try:
        with Session.begin_nested():
            Session.add(entry)
            Session.flush()
    except IntegrityError:
        return None
    emit(f"pro.{kind}.recorded", entry.id, amount=amount, method=method, category=entry.category, label=label,
         dims={"scope_id": scope, "party_id": user.id, "item_id": resource[1] or entry.id, "category": entry.category})
    audit(user, f"business.{kind}", "business_entry", entry.id, after={"amount": str(amount), "scope": scope})
    return entry


def entries(user, scope_id=None, limit=300):
    allowed = [s for s, _ in scopes(user)]
    q = select(BusinessEntry).where(BusinessEntry.scope_id.in_([scope_id] if scope_id in allowed else allowed))
    return Session.scalars(q.order_by(BusinessEntry.created_at.desc()).limit(limit)).all()
