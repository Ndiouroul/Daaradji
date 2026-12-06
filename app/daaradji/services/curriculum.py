"""Référentiel pédagogique versionné (README §3.8).

Hiérarchie : système éducatif → cycle → niveau → classe → série → matière → chapitre → leçon → compétence →
objectif pédagogique. Les évaluations, cours, ressources et résultats s'y rattachent par l'identifiant d'un nœud.

Versionnement : une version publiée n'est jamais modifiée. L'administration clone la version publiée en brouillon,
la fait évoluer, puis la publie (la précédente est archivée, ses nœuds restent lisibles pour l'historique).
Chaque nœud cloné garde ``data.lineage`` (identifiant du nœud d'origine) pour suivre une compétence d'une version
à l'autre.
"""
from flask import g, has_app_context
from sqlalchemy import func, select

from ..data.senegal import CURRICULUM_TOPICS
from ..db import Session
from ..models import CurriculumNode, CurriculumVersion, SkillPrerequisite
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import access
from .common import audit, emit

KINDS = ["system", "cycle", "level", "class", "series", "subject", "chapter", "lesson", "skill", "objective"]
KIND_LABELS = {"system": "Système éducatif", "cycle": "Cycle", "level": "Niveau", "class": "Classe",
               "series": "Série / spécialité", "subject": "Matière", "chapter": "Chapitre", "lesson": "Leçon",
               "skill": "Compétence", "objective": "Objectif pédagogique"}
# Parents autorisés pour chaque type de nœud (on peut sauter un niveau facultatif).
PARENTS = {"cycle": {"system"}, "level": {"cycle"}, "class": {"cycle", "level"}, "series": {"class"},
           "subject": {"class", "series"}, "chapter": {"subject"}, "lesson": {"chapter"},
           "skill": {"chapter", "lesson"}, "objective": {"skill", "lesson"}}

# Cycles (README §3.1–3.7, couleurs de la maquette). Classes : (code, libellé court, libellé, examen préparé).
CYCLES = {
    "preschool": ("Préscolaire", "#00BCD4", [("ps", "PS", "Petite section", ""), ("ms", "MS", "Moyenne section", ""),
                                            ("gs", "GS", "Grande section", "")]),
    "elementary": ("Élémentaire", "#4CAF50", [("ci", "CI", "Cours d'initiation", ""),
                                             ("cp", "CP", "Cours préparatoire", ""),
                                             ("ce1", "CE1", "Cours élémentaire 1", ""),
                                             ("ce2", "CE2", "Cours élémentaire 2", ""),
                                             ("cm1", "CM1", "Cours moyen 1", ""),
                                             ("cm2", "CM2", "Cours moyen 2", "CFEE et entrée en sixième")]),
    "middle": ("Enseignement moyen", "#FF9800", [("6e", "6e", "Sixième", ""), ("5e", "5e", "Cinquième", ""),
                                                ("4e", "4e", "Quatrième", ""), ("3e", "3e", "Troisième", "BFEM")]),
    "high": ("Lycée", "#9C27B0", [("2nde", "2nde", "Seconde", ""), ("1ere", "1ère", "Première", ""),
                                  ("tle", "Tle", "Terminale", "Baccalauréat")]),
    "university": ("Enseignement supérieur", "#3F51B5", [("l1", "L1", "Licence 1", ""), ("l2", "L2", "Licence 2", ""),
                                                        ("l3", "L3", "Licence 3", ""), ("m1", "M1", "Master 1", ""),
                                                        ("m2", "M2", "Master 2", "")]),
    "professional": ("Enseignement professionnel", "#795548", [("cap", "CAP", "CAP", "CAP"),
                                                              ("bep", "BEP", "BEP", "BEP"),
                                                              ("bt", "BT", "Brevet de technicien", "BT"),
                                                              ("bts", "BTS", "BTS", "BTS")]),
    "languages": ("Langues", "#607D8B", [("debutant", "Déb.", "Débutant", ""), ("inter", "Int.", "Intermédiaire", ""),
                                         ("avance", "Av.", "Avancé", "")]),
}
SCHOOL_CYCLES = ("elementary", "middle", "high")  # cycles de la maquette (besoins détaillés au collège / lycée)
NEED_CYCLES = ("middle", "high")
GOALS = {"retard": ("📉", "Rattraper mon retard"), "notes": ("📈", "Améliorer mes notes"),
         "examen": ("🎯", "Préparer mon examen"), "avance": ("🚀", "Prendre de l'avance")}


# ------------------------------------------------------------------ structure (constantes, pour l'affichage rapide)
def cycle_of(class_code):
    for cyc, (_, _, classes) in CYCLES.items():
        if any(c[0] == class_code for c in classes):
            return cyc
    return ""


def class_info(class_code):
    for cyc, (cname, color, classes) in CYCLES.items():
        for code, short, name, exam in classes:
            if code == class_code:
                return {"code": code, "short": short, "name": name, "exam": exam, "cycle": cyc, "cycle_name": cname,
                        "color": color}
    return None


def classes(cycle):
    return [{"code": c[0], "short": c[1], "name": c[2], "exam": c[3]} for c in CYCLES.get(cycle, ("", "", []))[2]]


def exam_for(class_code):
    info = class_info(class_code)
    return info["exam"] if info else ""


def goal_label(goal, class_code=""):
    if goal == "examen" and exam_for(class_code):
        return f"🎯 Préparer le {exam_for(class_code)}"
    icon, label = GOALS.get(goal, ("", ""))
    return f"{icon} {label}".strip() or "—"


def needs_asked(cycle):
    return cycle in NEED_CYCLES


# ------------------------------------------------------------------ versions
def published():
    if has_app_context() and getattr(g, "_curriculum_version", None) is not None:
        return g._curriculum_version
    v = Session.scalar(select(CurriculumVersion).where(CurriculumVersion.status == "published")
                       .order_by(CurriculumVersion.number.desc()))
    if has_app_context():
        g._curriculum_version = v
    return v


def draft():
    return Session.scalar(select(CurriculumVersion).where(CurriculumVersion.status == "draft"))


def versions():
    return Session.scalars(select(CurriculumVersion).order_by(CurriculumVersion.number.desc())).all()


def _add(version, parent, kind, code, name, position=0, data=None):
    n = CurriculumNode(version_id=version.id, parent_id=parent.id if parent else None, kind=kind, code=code,
                       name=name, position=position, data=data or {})
    Session.add(n)
    Session.flush()
    return n


def ensure_default():
    """Version 1 du référentiel sénégalais : cycles, classes, matières par classe, chapitres de la maquette et une
    compétence par chapitre (affinable ensuite par l'administration)."""
    if Session.scalar(select(CurriculumVersion.id).limit(1)):
        return
    from .referentials import DEFAULT_SUBJECTS
    v = CurriculumVersion(number=1, status="published", note="Programme sénégalais — version initiale",
                          published_at=utcnow())
    Session.add(v)
    Session.flush()
    root = _add(v, None, "system", "senegal", "Système éducatif sénégalais")
    names = {code: (name, icon) for code, name, icon, _ in DEFAULT_SUBJECTS}
    for ci, (cyc, (cname, color, cls)) in enumerate(CYCLES.items()):
        cnode = _add(v, root, "cycle", cyc, cname, ci, {"color": color})
        subs = [code for code, _, _, cycles in DEFAULT_SUBJECTS if cyc in cycles]
        for k, (code, short, name, exam) in enumerate(cls):
            knode = _add(v, cnode, "class", code, name, k, {"short": short, "exam": exam})
            for si, sub in enumerate(subs):
                snode = _add(v, knode, "subject", sub, names[sub][0], si, {"icon": names[sub][1]})
                for ti, topic in enumerate(CURRICULUM_TOPICS.get(cyc, {}).get(sub, {}).get(code, [])):
                    ch = _add(v, snode, "chapter", f"ch{ti + 1}", topic, ti)
                    _add(v, ch, "skill", "sk1", f"Maîtriser : {topic}", 0)
    Session.flush()


def _version_of(node_or_id):
    node = node_or_id if isinstance(node_or_id, CurriculumNode) else Session.get(CurriculumNode, node_or_id or "")
    return node


def node(node_id):
    n = Session.get(CurriculumNode, node_id or "")
    if not n:
        raise NotFound("Élément du référentiel introuvable.")
    return n


def children(parent_id, kind=None, version=None, include_inactive=False):
    q = select(CurriculumNode).where(CurriculumNode.parent_id == parent_id)
    if not include_inactive:
        q = q.where(CurriculumNode.active.is_(True))
    if version is not None:
        q = q.where(CurriculumNode.version_id == version.id)
    if kind:
        q = q.where(CurriculumNode.kind == kind)
    return Session.scalars(q.order_by(CurriculumNode.position, CurriculumNode.name)).all()


def _class_node(class_code, version=None):
    v = version or published()
    if not v:
        return None
    return Session.scalar(select(CurriculumNode).where(CurriculumNode.version_id == v.id,
                                                       CurriculumNode.kind == "class",
                                                       CurriculumNode.code == (class_code or "")))


def subject_node(subject, class_code, version=None):
    k = _class_node(class_code, version)
    if not k:
        return None
    return Session.scalar(select(CurriculumNode).where(CurriculumNode.parent_id == k.id,
                                                       CurriculumNode.kind == "subject",
                                                       CurriculumNode.code == (subject or "")))


def chapters(subject, class_code):
    s = subject_node(subject, class_code)
    return children(s.id, "chapter") if s else []


def skills(subject, class_code):
    """Compétences d'une matière pour une classe (chapitres et leçons), dans l'ordre du programme."""
    out = []
    for ch in chapters(subject, class_code):
        out += children(ch.id, "skill")
        for le in children(ch.id, "lesson"):
            out += children(le.id, "skill")
    return out


def skill_options(subject, class_code):
    return [(s.id, s.name) for s in skills(subject, class_code)]


def lineage(n):
    return (n.data or {}).get("lineage") or n.id


def path(n):
    """Chemin lisible d'un nœud : « 3e › Mathématiques › Théorème de Pythagore »."""
    parts, cur, guard = [], n, 0
    while cur is not None and guard < 12:
        if cur.kind not in ("system", "cycle"):
            parts.append((cur.data or {}).get("short") or cur.name)
        cur = Session.get(CurriculumNode, cur.parent_id) if cur.parent_id else None
        guard += 1
    return " › ".join(reversed(parts))


def prerequisites(skill_id):
    rows = Session.scalars(select(SkillPrerequisite).where(SkillPrerequisite.skill_id == skill_id)).all()
    return [Session.get(CurriculumNode, r.prerequisite_id) for r in rows]


# ------------------------------------------------------------------ administration (brouillon → publication)
def _require_admin(actor):
    access.require(access.has_role(actor, "admin", "moderator"), "Action réservée à l'administration pédagogique.")


def start_draft(actor, note=""):
    """Clone la version publiée en brouillon (une seule à la fois)."""
    _require_admin(actor)
    if draft():
        raise Conflict("Un brouillon existe déjà.")
    src = published()
    number = (Session.scalar(select(func.max(CurriculumVersion.number))) or 0) + 1
    v = CurriculumVersion(number=number, status="draft", note=(note or f"Version {number}")[:255],
                          created_by_id=actor.id)
    Session.add(v)
    Session.flush()
    mapping = {}
    if src:
        nodes = Session.scalars(select(CurriculumNode).where(CurriculumNode.version_id == src.id)
                                .order_by(CurriculumNode.kind)).all()
        by_parent = {}
        for n in nodes:
            by_parent.setdefault(n.parent_id, []).append(n)
        stack = [(None, n) for n in by_parent.get(None, [])]
        while stack:
            new_parent, n = stack.pop()
            c = CurriculumNode(version_id=v.id, parent_id=new_parent, kind=n.kind, code=n.code, name=n.name,
                               position=n.position, active=n.active, data={**(n.data or {}), "lineage": lineage(n)})
            Session.add(c)
            Session.flush()
            mapping[n.id] = c.id
            stack += [(c.id, ch) for ch in by_parent.get(n.id, [])]
        for p in Session.scalars(select(SkillPrerequisite).where(SkillPrerequisite.version_id == src.id)):
            if p.skill_id in mapping and p.prerequisite_id in mapping:
                Session.add(SkillPrerequisite(version_id=v.id, skill_id=mapping[p.skill_id],
                                              prerequisite_id=mapping[p.prerequisite_id]))
    Session.flush()
    audit(actor, "curriculum.draft", "curriculum", v.id, after={"number": number, "nodes": len(mapping)})
    return v


def _draft_node(node_id):
    n = node(node_id)
    v = Session.get(CurriculumVersion, n.version_id)
    if v.status != "draft":
        raise Conflict("Une version publiée ne se modifie pas : créez un brouillon.")
    return n, v


def add_node(actor, parent_id, kind, name, code=""):
    _require_admin(actor)
    parent, v = _draft_node(parent_id)
    if kind not in PARENTS or parent.kind not in PARENTS[kind]:
        raise DomainError(f"Un élément « {KIND_LABELS.get(kind, kind)} » ne peut pas être placé sous "
                          f"« {KIND_LABELS.get(parent.kind)} ».")
    name = (name or "").strip()[:200]
    if len(name) < 2:
        raise DomainError("Libellé requis.")
    from ..utils import slugify
    code = slugify(code or name, "element").replace("-", "_")[:60]
    if Session.scalar(select(CurriculumNode.id).where(CurriculumNode.version_id == v.id,
                                                      CurriculumNode.parent_id == parent.id,
                                                      CurriculumNode.kind == kind, CurriculumNode.code == code)):
        raise DomainError("Ce code existe déjà à cet endroit.")
    pos = Session.scalar(select(func.count()).select_from(CurriculumNode)
                         .where(CurriculumNode.parent_id == parent.id)) or 0
    n = _add(v, parent, kind, code, name, pos)
    audit(actor, "curriculum.node_added", "curriculum_node", n.id, after={"kind": kind, "name": name})
    return n


def edit_node(actor, node_id, name, active=True):
    _require_admin(actor)
    n, _ = _draft_node(node_id)
    name = (name or "").strip()[:200]
    if len(name) < 2:
        raise DomainError("Libellé requis.")
    n.name, n.active = name, bool(active)
    audit(actor, "curriculum.node_edited", "curriculum_node", n.id, after={"name": name, "active": n.active})
    return n


def add_prerequisite(actor, skill_id, prerequisite_id):
    _require_admin(actor)
    s, v = _draft_node(skill_id)
    p, v2 = _draft_node(prerequisite_id)
    if s.kind != "skill" or p.kind != "skill" or v.id != v2.id or s.id == p.id:
        raise DomainError("Deux compétences distinctes du même brouillon sont attendues.")
    # Pas de cycle de prérequis.
    seen, todo = set(), [p.id]
    while todo:
        cur = todo.pop()
        if cur == s.id:
            raise DomainError("Ce prérequis créerait une boucle.")
        if cur in seen:
            continue
        seen.add(cur)
        todo += [r.prerequisite_id for r in Session.scalars(select(SkillPrerequisite)
                                                             .where(SkillPrerequisite.skill_id == cur))]
    if not Session.scalar(select(SkillPrerequisite.id).where(SkillPrerequisite.skill_id == s.id,
                                                             SkillPrerequisite.prerequisite_id == p.id)):
        Session.add(SkillPrerequisite(version_id=v.id, skill_id=s.id, prerequisite_id=p.id))
    audit(actor, "curriculum.prerequisite", "curriculum_node", s.id, after={"prerequisite": p.id})


def publish(actor):
    access.require(access.has_role(actor, "admin"), "Seul un administrateur publie le référentiel.")
    v = draft()
    if not v:
        raise Conflict("Aucun brouillon à publier.")
    for old in Session.scalars(select(CurriculumVersion).where(CurriculumVersion.status == "published")):
        old.status = "archived"
    v.status, v.published_at = "published", utcnow()
    if has_app_context():
        g._curriculum_version = None
    emit("curriculum.published", v.id, number=v.number)
    audit(actor, "curriculum.published", "curriculum", v.id, after={"number": v.number})
    return v


def tree(version, max_depth=4):
    """Arbre (liste à plat avec profondeur) pour l'écran d'administration."""
    rows = Session.scalars(select(CurriculumNode).where(CurriculumNode.version_id == version.id)
                           .order_by(CurriculumNode.position, CurriculumNode.name)).all()
    by_parent = {}
    for n in rows:
        by_parent.setdefault(n.parent_id, []).append(n)
    out, stack = [], [(n, 0) for n in reversed(by_parent.get(None, []))]
    while stack:
        n, depth = stack.pop()
        out.append((n, depth))
        if depth < max_depth:
            stack += [(c, depth + 1) for c in reversed(by_parent.get(n.id, []))]
    return out
