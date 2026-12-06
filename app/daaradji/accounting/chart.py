"""Plan comptable et règles d'imputation de DARRAJII-XAMXAM (README §7.3, §7.4).

La plateforme encaisse pour le compte des enseignants et établissements (mandat d'encaissement) :
- paiement confirmé : trésorerie (opérateur) contre « avances reçues des familles » (4191) — rien n'est un
  produit tant que la séance n'est pas réalisée ;
- séance réalisée : l'avance est soldée, la commission devient un produit (7061) et la part de l'enseignant une
  dette envers lui (4671) ;
- frais de l'opérateur (Wave, PayTech…) : charge (6226) ;
- retrait versé : la dette envers l'enseignant est soldée par la trésorerie ;
- remboursement : l'avance est rendue ; abonnement professionnel : produit (7065).

Livres des enseignants / établissements (scope_id « user:<id> » ou « ins:<id> ») : revenu de prestation (706)
contre créance sur la plateforme (4672), soldée par le versement reçu.

Dimension ``scope_id`` : « platform » pour les livres de DARRAJII-XAMXAM.
"""
from decimal import Decimal

from ..utils import money

CHART = {
    "101": ("Capital / apports", "equity"),
    "401": ("Fournisseurs", "liability"),
    "4191": ("Familles — avances reçues sur cours", "liability"),
    "4671": ("Enseignants et établissements — sommes à reverser", "liability"),
    "4672": ("DARRAJII-XAMXAM — sommes à recevoir", "asset"),
    "411": ("Clients", "asset"),
    "521": ("Banque (virements)", "asset"),
    "5215": ("Wave", "asset"),
    "5216": ("Orange Money", "asset"),
    "5217": ("Free Money", "asset"),
    "5218": ("Cartes bancaires (PayTech)", "asset"),
    "5219": ("Bac à sable (hors production)", "asset"),
    "571": ("Caisse", "asset"),
    "601": ("Achats (fournitures, matériel)", "expense"),
    "62": ("Charges d'exploitation", "expense"),
    "6226": ("Frais des opérateurs de paiement", "expense"),
    "706": ("Prestations d'enseignement", "revenue"),
    "7061": ("Commissions sur cours", "revenue"),
    "7065": ("Abonnements professionnels", "revenue"),
    "709": ("Remises et annulations", "revenue"),
}
REVENUE_ACCOUNTS = ("706", "7061", "7065", "709")
COST_ACCOUNTS = ("601", "6226")
EXPENSE_ACCOUNTS = ("62",)
TREASURY_ACCOUNTS = ("521", "5215", "5216", "5217", "5218", "5219", "571")
RECEIVABLE_ACCOUNTS = ("411", "4672")
PAYABLE_ACCOUNTS = ("401", "4191", "4671")
NON_NEGATIVE_ACCOUNTS = ("571",)

METHODS = {"transfer": "521", "bank": "521", "wave": "5215", "om": "5216", "free": "5217", "card": "5218",
           "sandbox": "5219", "cash": "571"}

LABELS = {
    "payment.confirmed": "Paiement reçu", "payment.fee": "Frais de l'opérateur de paiement",
    "lesson.earned": "Séance réalisée — commission et part enseignant", "lesson.earning_reversed": "Séance contestée",
    "refund.completed": "Remboursement", "payout.sent": "Versement à l'enseignant",
    "subscription.paid": "Abonnement professionnel", "pro.lesson.earned": "Prestation d'enseignement",
    "pro.lesson.reversed": "Prestation contestée", "pro.payout.received": "Versement reçu de DARRAJII-XAMXAM",
    "manual": "Écriture manuelle autorisée", "reversal": "Contre-passation",
}


def pair(debit, credit, amount):
    amount = money(amount)
    if amount == 0 or debit is None or credit is None or debit == credit:
        return []
    if amount < 0:
        debit, credit, amount = credit, debit, -amount
    return [(debit, amount, Decimal("0")), (credit, Decimal("0"), amount)]


def _d(p, key):
    return money(p.get(key) or 0)


def rules(event_type, p):
    amount = _d(p, "amount")
    method = METHODS.get(p.get("method"))
    if event_type == "payment.confirmed":
        return pair(method, "4191", amount)
    if event_type == "subscription.paid":
        return pair(method, "7065", amount)
    if event_type == "payment.fee":
        return pair("6226", method, amount)
    if event_type == "lesson.earned":
        commission, share = _d(p, "commission"), _d(p, "tutor_share")
        if commission + share != amount or commission < 0 or share < 0:
            raise ValueError("Répartition commission / part enseignant incohérente.")
        lines = [("4191", amount, Decimal("0"))]
        if commission:
            lines.append(("7061", Decimal("0"), commission))
        if share:
            lines.append(("4671", Decimal("0"), share))
        return lines if amount else []
    if event_type == "lesson.earning_reversed":
        commission, share = _d(p, "commission"), _d(p, "tutor_share")
        lines = [("4191", Decimal("0"), commission + share)]
        if commission:
            lines.append(("7061", commission, Decimal("0")))
        if share:
            lines.append(("4671", share, Decimal("0")))
        return lines if commission + share else []
    if event_type == "refund.completed":
        return pair("4191", method, amount)
    if event_type == "payout.sent":
        return pair("4671", method, amount)
    if event_type == "pro.lesson.earned":
        return pair("4672", "706", amount)
    if event_type == "pro.lesson.reversed":
        return pair("706", "4672", amount)
    if event_type == "pro.payout.received":
        return pair(method, "4672", amount)
    credit = p.get("method") == "credit"
    if event_type == "pro.sale.recorded":
        return pair("411" if credit else method, "706", amount)
    if event_type == "pro.purchase.recorded":
        return pair("601", "401" if credit else method, amount)
    if event_type == "pro.expense.recorded":
        return pair("6226" if p.get("category") == "payment_fees" else "62", "401" if credit else method, amount)
    if event_type == "pro.collection.recorded":
        return pair(method, "411", amount)
    if event_type == "pro.settlement.recorded":
        return pair("401", method, amount)
    return []


def extra_dashboard(period, position):
    s = lambda v: str(money(v))  # noqa: E731
    return {
        "commissions": s(-period["7061"]), "subscriptions": s(-period["7065"]), "teaching": s(-period["706"]),
        "provider_fees": s(period["6226"]), "advances": s(-position["4191"]), "due_to_tutors": s(-position["4671"]),
        "due_from_platform": s(position["4672"]), "purchases": s(period["601"]),
        "customer_balance": s(position["411"]), "supplier_balance": s(-position["401"]),
    }
