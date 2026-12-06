"""Graphe pédagogique (README §10.1, ArangoDB) — projection FACULTATIVE, reconstruite depuis l'outbox.

PostgreSQL reste la source de vérité. Le graphe relie apprenants, enseignants, matières, compétences et
inscriptions pour les recommandations et analyses ; il peut être supprimé et reconstruit à tout moment
(curseur remis à zéro). Sans ARANGO_URL, la synchronisation est simplement désactivée.

Aucune donnée d'identité n'y est copiée : uniquement des identifiants techniques, classes, matières, niveaux de
maîtrise.
"""
import logging

from flask import current_app
from sqlalchemy import select

from ..db import Session
from ..models import Counter, OutboxEvent

log = logging.getLogger("daaradji.graph")
CURSOR = "graph_cursor"
VERTICES = ("learners", "tutors", "subjects", "skills", "enrollments")
EDGES = ("enrolled_in", "taught_by", "about", "masters")


def _db():
    c = current_app.config
    if not c.get("ARANGO_URL"):
        return None
    from arango import ArangoClient
    client = ArangoClient(hosts=c["ARANGO_URL"])
    sys_db = client.db("_system", username=c.get("ARANGO_USER") or "root", password=c.get("ARANGO_PASSWORD") or "")
    name = c.get("ARANGO_DB") or "daaradji"
    if not sys_db.has_database(name):
        sys_db.create_database(name)
    db = client.db(name, username=c.get("ARANGO_USER") or "root", password=c.get("ARANGO_PASSWORD") or "")
    for v in VERTICES:
        if not db.has_collection(v):
            db.create_collection(v)
    for e in EDGES:
        if not db.has_collection(e):
            db.create_collection(e, edge=True)
    return db


def _cursor():
    c = Session.get(Counter, CURSOR)
    if c is None:
        c = Counter(name=CURSOR, value=0)
        Session.add(c)
        Session.flush()
    return c


def _key(value):
    return "".join(ch for ch in str(value) if ch.isalnum() or ch in "_-")[:60] or "x"


def _upsert(db, coll, key, doc):
    db.collection(coll).insert({"_key": _key(key), **doc}, overwrite=True)


def _edge(db, coll, a, b, doc=None):
    key = _key(f"{a.split('/')[-1]}-{b.split('/')[-1]}")
    db.collection(coll).insert({"_key": key, "_from": a, "_to": b, **(doc or {})}, overwrite=True)


def apply(db, ev):
    p = ev.payload or {}
    t = ev.event_type
    if t == "booking.created":
        enr = f"enrollments/{_key(ev.entity_id)}"
        _upsert(db, "enrollments", ev.entity_id, {"formula": p.get("formula", ""), "subject": p.get("subject", "")})
        if p.get("learner_id"):
            _upsert(db, "learners", p["learner_id"], {})
            _edge(db, "enrolled_in", f"learners/{_key(p['learner_id'])}", enr)
        if p.get("tutor_id"):
            _upsert(db, "tutors", p["tutor_id"], {})
            _edge(db, "taught_by", enr, f"tutors/{_key(p['tutor_id'])}")
        if p.get("subject"):
            _upsert(db, "subjects", p["subject"], {})
            _edge(db, "about", enr, f"subjects/{_key(p['subject'])}")
    elif t == "learner.updated":
        _upsert(db, "learners", ev.entity_id, {"class": p.get("class_code", ""), "needs": p.get("needs", [])})
    elif t == "lesson.report_written":
        for sk in p.get("skills") or []:
            _upsert(db, "skills", sk, {})
    elif t == "assessment.submitted" and p.get("learner_id"):
        _upsert(db, "learners", p["learner_id"], {"last_score": p.get("score_pct")})


def sync(batch=500):
    db = _db()
    if db is None:
        return "disabled"
    cur = _cursor()
    rows = Session.scalars(select(OutboxEvent).where(OutboxEvent.seq > cur.value)
                           .order_by(OutboxEvent.seq).limit(batch)).all()
    for ev in rows:
        try:
            apply(db, ev)
        except Exception:
            log.exception("Projection du graphe interrompue à l'événement %s", ev.seq)
            break
        cur.value = ev.seq
    return len(rows)


def rebuild():
    """Supprime la projection et la reconstruit depuis le début de l'outbox."""
    db = _db()
    if db is None:
        return "disabled"
    for coll in VERTICES + EDGES:
        db.collection(coll).truncate()
    _cursor().value = 0
    return sync(batch=100000)
