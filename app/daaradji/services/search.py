"""Recherche et mise en relation (README §4.1, maquette).

- Enseignants : filtrés par matière, niveau, formule, localité, langue, mot-clé ; classés comme dans la maquette :
  adéquation aux besoins de l'apprenant (spécialité = besoin prioritaire → 4 … simple recouvrement → 1),
  déplacement possible chez l'apprenant, proximité (commune, département, région), mise en avant (abonnement
  Pro), note.
- Besoins des apprenants (« demandes ») pour un enseignant : besoins publiés dans ses matières et niveaux,
  classés spécialité > matière prioritaire > zone couverte > proximité. Seuls le prénom + initiale, la classe,
  la commune et l'objectif sont montrés — jamais d'adresse, téléphone ou email.
- Annuaire par matière et exports (administration uniquement, sans coordonnées d'apprenants).
"""
import csv
import io

from sqlalchemy import select

from ..db import Session
from ..models import Learner, Profile, SearchLog, User
from ..utils import DomainError
from . import access, curriculum, profiles, referentials


def need_score(card, learner):
    needs = list(getattr(learner, "needs", None) or [])
    if not needs:
        return 0
    if card["specialty"] == needs[0]:
        return 4
    if card["specialty"] in needs:
        return 3
    if needs[0] in card["subjects"]:
        return 2
    return 1 if set(card["subjects"]) & set(needs) else 0


def _featured_ids():
    from ..models import Plan, ProSubscription
    from ..utils import utcnow
    return set(Session.scalars(select(ProSubscription.user_id).join(Plan, Plan.id == ProSubscription.plan_id).where(
        ProSubscription.status == "active", ProSubscription.ends_at > utcnow(), Plan.featured.is_(True))))


def tutors(viewer=None, learner=None, subject=None, cycle=None, class_code=None, formula=None, region=None,
           commune=None, language=None, q=None, limit=60, log=True):
    rows = Session.scalars(select(User).join(Profile, Profile.user_id == User.id).where(
        User.role == "tutor", User.state == "active", Profile.verification_status == "approved")).all()
    loc = referentials.loc_of(learner) if learner is not None else (
        referentials.loc_of(viewer.profile) if viewer is not None and viewer.profile else None)
    if commune and not (loc and loc.get("commune")):
        for reg in referentials.regions():
            dept = referentials.find_departement(reg, commune)
            if dept:
                loc = {"region": reg, "departement": dept, "commune": commune}
                break
    if learner is not None and not cycle:
        cycle = learner.cycle
    featured = _featured_ids()
    terms = (q or "").strip().lower()[:80]
    out = []
    for u in rows:
        if not profiles.is_listed(u):
            continue
        c = profiles.card(u)
        if subject and subject not in c["subjects"]:
            continue
        if cycle and cycle not in c["cycles"]:
            continue
        if class_code and u.profile.classes and class_code not in u.profile.classes:
            continue
        if formula and formula not in c["formulas"]:
            continue
        if region and c["region"] != region and not (formula == "online" or "online" in c["formulas"]):
            continue
        if language and language not in (c["languages"] or ["fr"]):
            continue
        if terms and terms not in " ".join([c["name"], c["headline"], u.profile.public.get("bio", "")]).lower():
            continue
        c["covers"] = referentials.covers(u.profile, loc) if loc else False
        c["proximity"] = referentials.proximity(loc, referentials.loc_of(u.profile)) if loc else None
        c["need_score"] = need_score(c, learner)
        c["featured"] = u.id in featured
        out.append(c)
    out.sort(key=lambda c: (-c["need_score"], -int(c["covers"]),
                            c["proximity"] if c["proximity"] is not None else 9, -int(c["featured"]),
                            -c["rating"], c["name"]))
    if log:
        Session.add(SearchLog(domain="tutor", terms=" ".join(x for x in (subject or "", cycle or "", terms) if x)[:160],
                              results=len(out)))
    return out[:limit]


def needs_for_tutor(tutor, subject=None, limit=None):
    """Demandes d'apprenants correspondant aux matières et niveaux de l'enseignant."""
    p = tutor.profile
    mine, cycles = set(p.subjects or []), set(p.cycles or [])
    if not mine:
        return []
    rows = Session.scalars(select(Learner).where(Learner.status == "active", Learner.needs_visible.is_(True),
                                                 Learner.cycle.in_(cycles or [""]))).all()
    me = referentials.loc_of(p)
    out = []
    for lr in rows:
        needs = list(lr.needs or [])
        if not needs or not (mine & set(needs)) or (subject and subject not in needs):
            continue
        if lr.guardian_id == tutor.id or lr.user_id == tutor.id:
            continue
        if lr.is_minor and not lr.guardian_id:
            continue  # mineur sans responsable rattaché : besoin non diffusé
        loc = referentials.loc_of(lr)
        info = curriculum.class_info(lr.class_code) or {}
        out.append({"learner": lr, "name": lr.public_name, "class": info.get("short", ""), "needs": needs,
                    "goal": curriculum.goal_label(lr.goal, lr.class_code), "note": lr.need_note,
                    "commune": lr.commune, "departement": lr.departement,
                    "spec": p.specialty in needs, "prio": needs[0] in mine, "covers": referentials.covers(p, loc),
                    "proximity": referentials.proximity(me, loc)})
    out.sort(key=lambda d: (-int(d["spec"]), -int(d["prio"]), -int(d["covers"]),
                            d["proximity"] if d["proximity"] is not None else 9))
    return out[:limit] if limit else out


def directory():
    """Annuaire par matière (enseignants publiés) avec le nombre de demandes ouvertes."""
    listed = [u for u in Session.scalars(select(User).where(User.role == "tutor", User.state == "active"))
              if profiles.is_listed(u)]
    cards = [profiles.card(u) for u in listed]
    open_needs = Session.scalars(select(Learner).where(Learner.status == "active",
                                                       Learner.needs_visible.is_(True))).all()
    out = []
    for s in referentials.subjects():
        ts = sorted([c for c in cards if s.code in c["subjects"]],
                    key=lambda c: (c["specialty"] != s.code, c["name"]))
        out.append({"subject": s, "tutors": ts, "specialists": sum(c["specialty"] == s.code for c in ts),
                    "needs": sum(s.code in (lr.needs or []) for lr in open_needs)})
    return out


def _csv(head, rows):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL)
    w.writerow(head)
    for r in rows:
        # Neutralise l'injection de formules dans les tableurs.
        w.writerow([("'" + str(v)) if str(v)[:1] in ("=", "+", "-", "@", "\t", "\r") else v for v in r])
    return "﻿" + buf.getvalue()


def export_tutors(actor):
    access.require(access.has_role(actor, "admin", "moderator"), "Export réservé à l'administration.")
    rows = []
    for g in directory():
        for c in g["tutors"]:
            u = Session.get(User, c["id"])
            rows.append([g["subject"].name, "oui" if c["specialty"] == g["subject"].code else "non", c["name"],
                         " / ".join(curriculum.CYCLES[x][0] for x in c["cycles"] if x in curriculum.CYCLES),
                         c["experience_years"], c["region"], c["departement"], c["commune"],
                         " / ".join(c["zones"]), u.email, u.phone])
    from .common import audit
    audit(actor, "export.tutors", "export", "", after={"rows": len(rows)})
    return _csv(["matiere", "specialite_principale", "nom", "niveaux", "experience_ans", "region", "departement",
                 "commune", "zones_deplacement", "email", "telephone"], rows)


def export_needs(actor):
    """Demandes par matière — sans nom complet, adresse ni coordonnées (données d'apprenants, souvent mineurs)."""
    access.require(access.has_role(actor, "admin", "moderator"), "Export réservé à l'administration.")
    rows = []
    learners = Session.scalars(select(Learner).where(Learner.status == "active", Learner.needs_visible.is_(True))).all()
    for s in referentials.subjects():
        for lr in learners:
            if s.code in (lr.needs or []):
                info = curriculum.class_info(lr.class_code) or {}
                rows.append([s.name, lr.needs.index(s.code) + 1, info.get("short", ""), info.get("cycle_name", ""),
                             curriculum.GOALS.get(lr.goal, ("", ""))[1], lr.region, lr.departement, lr.commune])
    from .common import audit
    audit(actor, "export.needs", "export", "", after={"rows": len(rows)})
    return _csv(["matiere", "priorite", "classe", "cycle", "objectif", "region", "departement", "commune"], rows)


def top_searches(limit=20):
    from sqlalchemy import func
    return Session.execute(select(SearchLog.terms, func.count()).where(SearchLog.terms != "")
                           .group_by(SearchLog.terms).order_by(func.count().desc()).limit(limit)).all()


def check_filters(subject, cycle):
    if subject and subject not in referentials.subject_map():
        raise DomainError("Matière inconnue.")
    if cycle and cycle not in curriculum.CYCLES:
        raise DomainError("Niveau inconnu.")
