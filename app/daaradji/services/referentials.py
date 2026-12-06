"""Référentiels administrables : localités, matières, langues, formules (grille tarifaire), abonnements, motifs.

La hiérarchie pédagogique versionnée (cycle → classe → matière → chapitre → compétence) est dans
services/curriculum.py ; ce module fournit les listes plates et les règles de localité / proximité de la maquette.
"""
from decimal import Decimal

from sqlalchemy import select

from ..data.senegal import CODES_POSTAUX, LOCALITES
from ..db import Session
from ..models import Formula, Page, Plan, RefEntry
from ..utils import DomainError, NotFound, money, slugify
from . import access
from .common import audit

KINDS = {"subject": "Matières", "language": "Langues d'enseignement", "tutor_kind": "Profils d'enseignants",
         "report_reason": "Motifs de signalement", "document_kind": "Justificatifs", "series": "Séries du lycée"}

# Matières (maquette + README §3.5–3.7). data.cycles : cycles où la matière existe ; data.icon : pictogramme.
DEFAULT_SUBJECTS = [
    ("math", "Mathématiques", "🧮", ["elementary", "middle", "high", "university", "professional"]),
    ("francais", "Français", "📖", ["preschool", "elementary", "middle", "high"]),
    ("sciences", "Sciences", "🧪", ["elementary"]),
    ("hg", "Histoire-Géographie", "🌍", ["elementary", "middle", "high"]),
    ("langue_nationale", "Langue nationale", "🗣️", ["preschool", "elementary"]),
    ("pc", "Physique-Chimie", "🧪", ["middle", "high"]),
    ("svt", "SVT", "🌿", ["middle", "high"]),
    ("anglais", "Anglais", "🗣️", ["middle", "high", "university", "languages"]),
    ("eps", "EPS", "🏃", ["middle"]),
    ("philosophie", "Philosophie", "💡", ["high"]),
    ("allemand", "Allemand", "🗣️", ["high", "languages"]),
    ("espagnol", "Espagnol", "🗣️", ["high", "languages"]),
    ("arabe", "Arabe", "🗣️", ["elementary", "middle", "high", "languages"]),
    ("informatique", "Informatique", "💻", ["high", "university", "professional"]),
    ("physique", "Physique", "⚛️", ["university"]),
    ("chimie", "Chimie", "⚗️", ["university"]),
    ("economie", "Économie", "📊", ["high", "university"]),
    ("gestion", "Gestion", "🗂️", ["university", "professional"]),
    ("droit", "Droit", "⚖️", ["university"]),
    ("comptabilite", "Comptabilité", "🧾", ["professional", "university"]),
    ("electricite", "Électricité", "🔌", ["professional"]),
    ("electronique", "Électronique", "📟", ["professional"]),
    ("mecanique", "Mécanique", "⚙️", ["professional"]),
    ("commerce", "Commerce", "🛒", ["professional"]),
    ("agriculture", "Agriculture", "🌾", ["professional"]),
    ("artisanat", "Artisanat", "🧵", ["professional"]),
    ("wolof", "Wolof", "🗣️", ["languages"]),
    ("pulaar", "Pulaar", "🗣️", ["languages"]),
    ("serere", "Sérère", "🗣️", ["languages"]),
    ("joola", "Joola", "🗣️", ["languages"]),
    ("mandingue", "Mandingue", "🗣️", ["languages"]),
    ("soninke", "Soninké", "🗣️", ["languages"]),
    ("francais_fle", "Français langue étrangère", "🗣️", ["languages"]),
]
DEFAULT_LANGUAGES = [("fr", "Français"), ("en", "Anglais"), ("ar", "Arabe"), ("wo", "Wolof"), ("ff", "Pulaar"),
                     ("srr", "Sérère"), ("dyo", "Joola"), ("mnk", "Mandingue"), ("snk", "Soninké")]
DEFAULT_TUTOR_KINDS = [("active_teacher", "Enseignant en activité"), ("retired", "Enseignant retraité"),
                       ("student", "Étudiant avancé"), ("tutor", "Répétiteur"), ("trainer", "Formateur spécialisé"),
                       ("language", "Professeur de langues"), ("professional", "Professionnel (formation technique)")]
DEFAULT_REPORT_REASONS = [("inappropriate", "Comportement inapproprié"), ("minor_safety", "Sécurité d'un mineur"),
                          ("fraud", "Fraude ou arnaque"), ("fake_profile", "Faux profil ou faux diplôme"),
                          ("harassment", "Harcèlement"), ("content", "Contenu inapproprié"),
                          ("payment", "Problème de paiement"), ("other", "Autre")]
DEFAULT_DOCUMENT_KINDS = [("identity", "Pièce d'identité"), ("diploma", "Diplôme"), ("attestation", "Attestation"),
                          ("experience", "Justificatif d'expérience"), ("other", "Autre justificatif")]
DEFAULT_SERIES = [("L1", "L1 — lettres, langues"), ("L2", "L2 — lettres, sciences humaines"),
                  ("S1", "S1 — mathématiques, physique"), ("S2", "S2 — sciences expérimentales"),
                  ("S3", "S3 — sciences et techniques"), ("G", "G — sciences économiques et de gestion"),
                  ("T1", "T1 — techniques industrielles"), ("T2", "T2 — techniques industrielles")]

# Grille tarifaire officielle (fournie par la direction, décembre 2026) : prix payé par apprenant et par séance,
# rémunération de l'enseignant. Individuel en ligne 5 000 F / 2 000 F (60 % retenus), en personne
# 10 000 F / 5 000 F (50 % retenus), 90 min, 3 séances par semaine. Le groupe, absent de cette grille, garde le
# tarif de la maquette (2 500 F / 1 500 F par élève). Modifiable par l'administration (versionné).
DEFAULT_FORMULAS = [
    dict(code="group", label="Cours en groupe", short="Groupe", icon="👥", color="#9C27B0", kind="group",
         delivery="any", price=2500, tutor_earn=1500, minutes=120, per_week=2, max_learners=5,
         note="5 élèves maximum", position=0),
    dict(code="inperson", label="Individuel en personne", short="En personne", icon="🏠", color="#4CAF50",
         kind="individual", delivery="inperson", price=10000, tutor_earn=5000, minutes=90, per_week=3,
         max_learners=1, note="déplacement inclus", position=1),
    dict(code="online", label="Individuel en ligne", short="En ligne", icon="💻", color="#00BCD4",
         kind="individual", delivery="online", price=5000, tutor_earn=2000, minutes=90, per_week=3,
         max_learners=1, note="", position=2),
]
DEFAULT_PLANS = [
    dict(code="essentiel", name="Essentiel", audience="tutor", price_month=0, max_groups=3, featured=False, rank=1,
         description="Profil, réservations, 3 groupes, classe virtuelle, évaluations et ressources."),
    dict(code="pro", name="Pro", audience="tutor", price_month=5000, max_groups=None, featured=True, rank=2,
         description="Groupes illimités et mise en avant dans les résultats de recherche."),
    dict(code="etablissement", name="Établissement", audience="institution", price_month=0, max_groups=None,
         featured=False, rank=1, description="Espace institutionnel : personnel, groupes, programmes, inscriptions."),
]
DEFAULT_PAGES = {
    "presentation": ("Présentation", "DARRAJII-XAMXAM Education Center met en relation apprenants, parents, "
                     "enseignants, établissements et centres de formation au Sénégal.\n\nNotre ambition : organiser toute "
                     "la chaîne de l'accompagnement pédagogique — besoins, évaluation, recherche d'un enseignant, "
                     "programme, séances, suivi des progrès et communication avec les parents."),
    "fonctionnement": ("Fonctionnement", "1. Créez votre compte et, pour un enfant, son profil.\n2. Indiquez les "
                       "matières à renforcer.\n3. Choisissez un enseignant vérifié près de chez vous ou en ligne.\n"
                       "4. Réservez une formule de 4, 8 ou 12 semaines.\n5. Payez par Wave, Orange Money, Free Money "
                       "ou carte : le paiement est confirmé par l'opérateur.\n6. Suivez les séances, les comptes "
                       "rendus et la progression."),
    "faq": ("Questions fréquentes", "Comment les enseignants sont-ils vérifiés ?\nChaque enseignant transmet une "
            "pièce d'identité et ses diplômes, examinés par notre équipe avant toute prestation payante.\n\n"
            "Puis-je annuler une séance ?\nOui : jusqu'à 24 h avant, la séance est reportée sans frais.\n\n"
            "Mes coordonnées sont-elles publiques ?\nNon. Téléphone et adresse ne sont jamais publiés."),
    "conditions": ("Conditions générales d'utilisation", "Les présentes conditions régissent l'utilisation de la "
                   "plateforme DARRAJII-XAMXAM. (Texte à compléter et faire valider juridiquement avant ouverture.)"),
    "confidentialite": ("Politique de confidentialité", "Traitements conformes à la loi n° 2008-12 relative à la "
                        "protection des données à caractère personnel. Données des mineurs : accès limité au "
                        "responsable légal et aux enseignants autorisés. Pièces d'identité supprimées après "
                        "vérification. Export et suppression depuis votre espace « Sécurité ». (Texte à compléter, "
                        "formalités CDP à accomplir.)"),
}


def ensure_defaults():
    if Session.scalar(select(RefEntry.id).limit(1)) is None:
        for i, (code, name, icon, cycles) in enumerate(DEFAULT_SUBJECTS):
            Session.add(RefEntry(kind="subject", code=code, name=name, position=i,
                                 data={"icon": icon, "cycles": cycles}))
        for kind, rows in (("language", DEFAULT_LANGUAGES), ("tutor_kind", DEFAULT_TUTOR_KINDS),
                           ("report_reason", DEFAULT_REPORT_REASONS), ("document_kind", DEFAULT_DOCUMENT_KINDS),
                           ("series", DEFAULT_SERIES)):
            for i, (code, name) in enumerate(rows):
                Session.add(RefEntry(kind=kind, code=code, name=name, position=i))
    if Session.scalar(select(Formula.id).limit(1)) is None:
        for f in DEFAULT_FORMULAS:
            Session.add(Formula(**{**f, "price": Decimal(f["price"]), "tutor_earn": Decimal(f["tutor_earn"])}))
    if Session.scalar(select(Plan.id).limit(1)) is None:
        for p in DEFAULT_PLANS:
            Session.add(Plan(**{**p, "price_month": Decimal(p["price_month"])}))
    for slug, (title, body) in DEFAULT_PAGES.items():
        if not Session.scalar(select(Page.id).where(Page.slug == slug)):
            Session.add(Page(slug=slug, title=title, body=body))
    Session.flush()
    from . import curriculum
    curriculum.ensure_default()


# ------------------------------------------------------------------ lecture
def entries(kind, active_only=True):
    q = select(RefEntry).where(RefEntry.kind == kind)
    if active_only:
        q = q.where(RefEntry.active.is_(True))
    return Session.scalars(q.order_by(RefEntry.position, RefEntry.name)).all()


def mapping(kind, active_only=False):
    return {e.code: e.name for e in entries(kind, active_only)}


def subjects(cycle=None):
    rows = entries("subject")
    return [s for s in rows if not cycle or cycle in (s.data or {}).get("cycles", [])]


def subject_map():
    return {s.code: {"name": s.name, "icon": (s.data or {}).get("icon", "📘"), "cycles": (s.data or {}).get("cycles", [])}
            for s in entries("subject", active_only=False)}


def subject_name(code):
    return subject_map().get(code, {}).get("name", code or "")


def formulas(active_only=True):
    q = select(Formula)
    if active_only:
        q = q.where(Formula.active.is_(True))
    return Session.scalars(q.order_by(Formula.position)).all()


def formula(code, active_only=True):
    f = Session.scalar(select(Formula).where(Formula.code == (code or "")))
    if not f or (active_only and not f.active):
        raise DomainError("Formule inconnue.")
    return f


def plans(audience=None, active_only=True):
    q = select(Plan)
    if audience:
        q = q.where(Plan.audience == audience)
    if active_only:
        q = q.where(Plan.active.is_(True))
    return Session.scalars(q.order_by(Plan.rank)).all()


def page(slug):
    p = Session.scalar(select(Page).where(Page.slug == slug))
    if not p:
        raise NotFound("Page introuvable.")
    return p


# ------------------------------------------------------------------ localités (maquette : Région → Département → Commune)
def regions():
    return list(LOCALITES)


def departements(region):
    return list(LOCALITES.get(region or "", {}))


def communes(region, departement=None):
    depts = LOCALITES.get(region or "", {})
    if departement:
        return list(depts.get(departement, []))
    return [c for cs in depts.values() for c in cs]


def find_departement(region, commune):
    for d, cs in LOCALITES.get(region or "", {}).items():
        if commune in cs:
            return d
    return ""


def postal_code(commune):
    return CODES_POSTAUX.get(commune or "", "")


def read_locality(form, prefix="", required=True):
    """Localité saisie (listes liées) : contrôlée contre le référentiel, le département et le code postal sont
    déduits de la commune — une valeur inventée n'est jamais enregistrée."""
    region = (form.get(prefix + "region") or "").strip()
    commune = (form.get(prefix + "commune") or "").strip()
    quartier = (form.get(prefix + "quartier") or "").strip()[:120]
    if not region and not commune and not required:
        return {"region": "", "departement": "", "commune": "", "quartier": quartier, "postal_code": ""}
    if region not in LOCALITES:
        raise DomainError("Choisissez une région du Sénégal.")
    dept = find_departement(region, commune)
    if not dept:
        raise DomainError("Choisissez une commune de la région sélectionnée.")
    return {"region": region, "departement": dept, "commune": commune, "quartier": quartier,
            "postal_code": postal_code(commune)}


def read_zones(form, region, key="zones"):
    zones = [z for z in dict.fromkeys(form.getlist(key) if hasattr(form, "getlist") else form.get(key) or [])
             if z in LOCALITES.get(region or "", {})]
    return zones


def loc_of(obj):
    return {"region": getattr(obj, "region", "") or "", "departement": getattr(obj, "departement", "") or "",
            "commune": getattr(obj, "commune", "") or ""}


def proximity(a, b):
    """Proximité (maquette) : 0 même commune, 1 même département, 2 même région, 3 autre région, None inconnu."""
    if not a or not b or not a.get("commune") or not b.get("commune"):
        return None
    if a["commune"] == b["commune"]:
        return 0
    if a.get("departement") and a["departement"] == b.get("departement"):
        return 1
    if a.get("region") and a["region"] == b.get("region"):
        return 2
    return 3


PROXIMITY_LABELS = {0: ("Même commune", "success"), 1: ("À proximité", "success"), 2: ("Même région", "info"),
                    3: ("Autre région", "muted")}


def covers(tutor_profile, loc):
    """L'enseignant se déplace-t-il chez cet apprenant ? Même région et département dans ses zones."""
    if not tutor_profile or not loc or not loc.get("departement"):
        return False
    return tutor_profile.region == loc.get("region") and loc["departement"] in (tutor_profile.zones or [])


# ------------------------------------------------------------------ administration
def save_entry(actor, kind, form, entry_id=None):
    access.require(access.has_role(actor, "admin", "moderator"), "Action réservée à l'administration.")
    if kind not in KINDS:
        raise DomainError("Référentiel inconnu.")
    name = (form.get("name") or "").strip()[:120]
    if len(name) < 2:
        raise DomainError("Libellé requis.")
    if entry_id:
        e = Session.get(RefEntry, entry_id)
        if not e or e.kind != kind:
            raise NotFound("Entrée introuvable.")
    else:
        code = slugify(form.get("code") or name, "entree").replace("-", "_")[:40]
        if Session.scalar(select(RefEntry.id).where(RefEntry.kind == kind, RefEntry.code == code)):
            raise DomainError("Ce code existe déjà.")
        e = RefEntry(kind=kind, code=code, name=name)
        Session.add(e)
    e.name = name
    e.active = form.get("active", "1") == "1"
    try:
        e.position = max(0, min(int(form.get("position") or e.position or 0), 9999))
    except ValueError:
        raise DomainError("Position invalide.")
    if kind == "subject":
        from .curriculum import CYCLES
        cycles = [c for c in (form.getlist("cycles") if hasattr(form, "getlist") else []) if c in CYCLES]
        icon = (form.get("icon") or (e.data or {}).get("icon") or "📘").strip()[:4]
        e.data = {**(e.data or {}), "cycles": cycles or (e.data or {}).get("cycles", []), "icon": icon}
    Session.flush()
    audit(actor, "referential.saved", "referential", e.id, after={"kind": kind, "code": e.code, "name": name})
    return e


def _int(value, field, lo, hi):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise DomainError(f"{field} invalide.")
    if not lo <= n <= hi:
        raise DomainError(f"{field} : entre {lo} et {hi}.")
    return n


def save_formula(actor, form, formula_id=None):
    """Grille tarifaire (§7.3 : taux configurables par type de prestation). Les inscriptions existantes
    conservent les montants figés à leur création ; chaque changement est versionné et audité."""
    access.require(access.has_role(actor, "admin"), "Seul un administrateur modifie la grille tarifaire.")
    f = Session.get(Formula, formula_id) if formula_id else None
    if formula_id and not f:
        raise NotFound("Formule introuvable.")
    before = None
    if f is None:
        code = slugify(form.get("code") or form.get("label") or "", "formule").replace("-", "_")[:20]
        if Session.scalar(select(Formula.id).where(Formula.code == code)):
            raise DomainError("Ce code de formule existe déjà.")
        f = Formula(code=code, label="", price=Decimal(0), tutor_earn=Decimal(0))
        Session.add(f)
    else:
        before = {"price": str(f.price), "tutor_earn": str(f.tutor_earn), "minutes": f.minutes,
                  "per_week": f.per_week, "max_learners": f.max_learners}
    label = (form.get("label") or "").strip()[:80]
    if len(label) < 3:
        raise DomainError("Libellé requis.")
    price, earn = money(form.get("price")), money(form.get("tutor_earn"))
    if price <= 0 or earn < 0 or earn > price:
        raise DomainError("Le prix doit être positif et la rémunération comprise entre 0 et le prix.")
    kind = form.get("kind") if form.get("kind") in ("individual", "group") else "individual"
    delivery = form.get("delivery") if form.get("delivery") in ("online", "inperson", "any") else "online"
    f.label, f.kind, f.delivery, f.price, f.tutor_earn = label, kind, delivery, price, earn
    f.short = (form.get("short") or label)[:30]
    f.icon = (form.get("icon") or f.icon or "📘")[:4]
    f.minutes = _int(form.get("minutes"), "Durée (minutes)", 30, 480)
    f.per_week = _int(form.get("per_week"), "Séances par semaine", 1, 7)
    f.max_learners = 1 if kind == "individual" else _int(form.get("max_learners"), "Effectif maximal", 2, 40)
    f.note = (form.get("note") or "")[:120]
    f.active = form.get("active", "1") == "1"
    if before is not None:
        f.version += 1
    Session.flush()
    audit(actor, "formula.saved", "formula", f.id, before=before,
          after={"code": f.code, "price": str(price), "tutor_earn": str(earn), "version": f.version})
    return f


def save_plan(actor, form, plan_id):
    access.require(access.has_role(actor, "admin"), "Seul un administrateur modifie les abonnements.")
    p = Session.get(Plan, plan_id or "")
    if not p:
        raise NotFound("Abonnement introuvable.")
    price = money(form.get("price_month"))
    if price < 0:
        raise DomainError("Prix invalide.")
    mg = (form.get("max_groups") or "").strip()
    p.price_month, p.max_groups = price, (_int(mg, "Groupes maximum", 0, 1000) if mg else None)
    p.featured = form.get("featured") == "1"
    p.description = (form.get("description") or "")[:2000]
    p.active = form.get("active", "1") == "1"
    Session.flush()
    audit(actor, "plan.saved", "plan", p.id, after={"price_month": str(price), "max_groups": p.max_groups})
    return p


def save_page(actor, slug, form):
    access.require(access.has_role(actor, "admin"), "Seul un administrateur modifie les contenus.")
    p = page(slug)
    title, body = (form.get("title") or "").strip()[:160], (form.get("body") or "").strip()[:30000]
    if len(title) < 3 or len(body) < 10:
        raise DomainError("Titre et contenu requis.")
    from .validation import record_version
    before = {"title": p.title, "version": p.version}
    p.title, p.body, p.version, p.updated_by_id = title, body, p.version + 1, actor.id
    record_version("page", p, actor, {"title": title, "body": body}, operation="UPDATE")
    audit(actor, "page.saved", "page", p.id, before=before, after={"version": p.version})
    return p
