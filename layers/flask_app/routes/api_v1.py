"""
Daaradji API v1 - Implements core platform features described in README.
This module provides REST endpoints for auth, users, tutors, students, parents,
subjects/curriculum, bookings, lessons, payments, messages, notifications,
resources, assessments, learning paths, reviews, and admin.
"""
from __future__ import annotations
import os, json, uuid, hashlib, hmac, time
from datetime import datetime, timedelta
from functools import wraps
from flask import Blueprint, request, jsonify, session, g

api_v1 = Blueprint("api_v1", __name__, url_prefix="/api/v1")

DATA_DIR = os.environ.get("DAARADJI_DATA_DIR", "/app/storage/daaradji")
os.makedirs(DATA_DIR, exist_ok=True)
DB_FILE = os.path.join(DATA_DIR, "db.json")

# -------------------------
# Simple JSON persistence
# -------------------------
DEFAULT_DB = {
    "users": [],            # all accounts
    "tutors": [],           # tutor profiles
    "students": [],         # student profiles
    "parents": [],          # parent profiles
    "parent_children": [],  # links
    "institutions": [],     # schools/centers
    "subjects": [],         # subject catalog
    "curriculum": [],       # curriculum nodes
    "bookings": [],
    "lessons": [],
    "payments": [],
    "payouts": [],
    "messages": [],
    "threads": [],
    "notifications": [],
    "resources": [],
    "assessments": [],
    "assessment_results": [],
    "learning_paths": [],
    "reviews": [],
    "availability": [],     # tutor availability slots
    "verification_requests": [],
    "events": [],
}

SEED_SUBJECTS = [
    {"id":"math","name":"Mathématiques","icon":"calculator","levels":["elementary","middle","high"]},
    {"id":"francais","name":"Français","icon":"book","levels":["elementary","middle","high"]},
    {"id":"pc","name":"Physique-Chimie","icon":"flask","levels":["middle","high"]},
    {"id":"svt","name":"SVT","icon":"leaf","levels":["middle","high"]},
    {"id":"hg","name":"Histoire-Géographie","icon":"globe","levels":["elementary","middle","high"]},
    {"id":"anglais","name":"Anglais","icon":"language","levels":["middle","high"]},
    {"id":"philosophie","name":"Philosophie","icon":"lightbulb","levels":["high"]},
    {"id":"sciences","name":"Sciences","icon":"flask","levels":["elementary"]},
    {"id":"langue_nationale","name":"Langue Nationale","icon":"language","levels":["elementary"]},
    {"id":"eps","name":"EPS","icon":"running","levels":["middle"]},
    {"id":"espagnol","name":"Espagnol","icon":"language","levels":["high"]},
    {"id":"allemand","name":"Allemand","icon":"language","levels":["high"]},
]


def _load_db():
    if not os.path.exists(DB_FILE):
        db = json.loads(json.dumps(DEFAULT_DB))
        db["subjects"] = SEED_SUBJECTS
        _save_db(db)
        return db
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
        # ensure keys
        for k, v in DEFAULT_DB.items():
            db.setdefault(k, json.loads(json.dumps(v)))
        if not db["subjects"]:
            db["subjects"] = SEED_SUBJECTS
        return db
    except Exception:
        db = json.loads(json.dumps(DEFAULT_DB))
        db["subjects"] = SEED_SUBJECTS
        return db


def _save_db(db):
    tmp = DB_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DB_FILE)


def db():
    if not hasattr(g, "_db"):
        g._db = _load_db()
    return g._db


def save():
    if hasattr(g, "_db"):
        _save_db(g._db)


def uid(prefix="id"):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now_iso():
    return datetime.utcnow().isoformat() + "Z"


def hash_password(password: str, salt: str = None) -> str:
    salt = salt or uuid.uuid4().hex
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$", 2)
    except Exception:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


def current_user():
    uid_ = session.get("user_id")
    if not uid_:
        return None
    for u in db()["users"]:
        if u["id"] == uid_:
            return u
    return None


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()
        if not u:
            return jsonify({"error": "Authentication required"}), 401
        g.user = u
        return fn(*args, **kwargs)
    return wrapper


def require_roles(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            u = current_user()
            if not u:
                return jsonify({"error": "Authentication required"}), 401
            if u.get("role") not in roles and u.get("role") != "admin":
                return jsonify({"error": "Forbidden"}), 403
            g.user = u
            return fn(*args, **kwargs)
        return wrapper
    return deco


def emit_event(event_type, payload):
    evt = {"id": uid("evt"), "type": event_type, "payload": payload, "created_at": now_iso()}
    db()["events"].append(evt)
    # also create notification hooks for certain events
    return evt


def notify(user_id, title, body, kind="info", data=None):
    n = {"id": uid("ntf"), "user_id": user_id, "title": title, "body": body, "kind": kind,
         "data": data or {}, "read": False, "created_at": now_iso()}
    db()["notifications"].append(n)
    return n


def sanitize_user(u):
    return {k: v for k, v in u.items() if k != "password_hash"}


def find_by_id(collection, id_):
    for item in db()[collection]:
        if item.get("id") == id_:
            return item
    return None


def paginate(items, default_limit=20):
    try:
        page = max(1, int(request.args.get("page", 1)))
        limit = min(100, max(1, int(request.args.get("limit", default_limit))))
    except Exception:
        page, limit = 1, default_limit
    total = len(items)
    start = (page - 1) * limit
    return {
        "items": items[start:start+limit],
        "page": page,
        "limit": limit,
        "total": total,
        "pages": (total + limit - 1) // limit
    }


# -------------------------
# Health
# -------------------------
@api_v1.get("/health")
def health():
    return jsonify({"status": "ok", "service": "daaradji-api", "time": now_iso()})


# -------------------------
# Auth
# -------------------------
@api_v1.post("/auth/register")
def register():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    role = data.get("role") or data.get("userType") or "student"
    if role not in ("student", "parent", "tutor", "institution", "admin"):
        return jsonify({"error": "Invalid role"}), 400
    if not name or not email or not password:
        return jsonify({"error": "name, email, password are required"}), 400
    if any(u["email"] == email for u in db()["users"]):
        return jsonify({"error": "Email already exists"}), 409

    user = {
        "id": uid("usr"),
        "name": name,
        "email": email,
        "phone": (data.get("phone") or "").strip(),
        "role": role,
        "password_hash": hash_password(password),
        "status": "active",
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    db()["users"].append(user)

    # create role profile
    profile = {"id": uid("prf"), "user_id": user["id"], "role": role, "created_at": now_iso()}
    if role == "tutor":
        profile.update({
            "bio": data.get("bio", ""),
            "subjects": data.get("subjects", []),
            "levels": data.get("levels", []),
            "specialty": (data.get("subjects") or [None])[0],
            "experience_years": int(data.get("experience_years") or 0),
            "localite": data.get("localite", {}),
            "zones": data.get("zones", []),
            "rate_group": 2500,
            "rate_inperson": 5000,
            "rate_online": 2500,
            "verification_status": "not_submitted",
            "available": True,
        })
        db()["tutors"].append(profile)
    elif role == "student":
        profile.update({
            "school_level": data.get("school_level", ""),
            "grade": data.get("grade", ""),
            "localite": data.get("localite", {}),
            "parent_id": data.get("parent_id"),
            "goals": [],
            "needs": [],
        })
        db()["students"].append(profile)
    elif role == "parent":
        profile.update({
            "localite": data.get("localite", {}),
        })
        db()["parents"].append(profile)
    elif role == "institution":
        profile.update({
            "institution_type": data.get("institution_type", "school"),
            "name": name,
            "description": data.get("description", ""),
            "localite": data.get("localite", {}),
            "levels": data.get("levels", []),
            "verified": False,
        })
        db()["institutions"].append(profile)

    emit_event("user.registered", {"user_id": user["id"], "role": role})
    notify(user["id"], "Bienvenue sur Daaradji", "Votre compte a été créé avec succès.", "welcome")
    session["user_id"] = user["id"]
    save()
    return jsonify({"user": sanitize_user(user), "profile": profile}), 201


@api_v1.post("/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    if not email or not password:
        return jsonify({"error": "email and password are required"}), 400
    user = next((u for u in db()["users"] if u["email"] == email), None)
    if not user or not verify_password(password, user["password_hash"]):
        return jsonify({"error": "Invalid credentials"}), 401
    if user.get("status") != "active":
        return jsonify({"error": "Account is not active"}), 403
    session["user_id"] = user["id"]
    return jsonify({"user": sanitize_user(user)})


@api_v1.post("/auth/logout")
def logout():
    session.pop("user_id", None)
    return jsonify({"ok": True})


@api_v1.get("/auth/me")
def me():
    u = current_user()
    if not u:
        return jsonify({"user": None}), 200
    # attach profile
    profile = None
    role = u.get("role")
    coll = {"tutor":"tutors","student":"students","parent":"parents","institution":"institutions"}.get(role)
    if coll:
        profile = next((p for p in db()[coll] if p.get("user_id") == u["id"]), None)
    return jsonify({"user": sanitize_user(u), "profile": profile})

# -------------------------
# Users
# -------------------------
@api_v1.get("/users")
@require_roles("admin")
def list_users():
    role = request.args.get("role")
    items = [sanitize_user(u) for u in db()["users"] if not role or u.get("role") == role]
    return jsonify(paginate(items))


@api_v1.get("/users/<user_id>")
@require_auth
def get_user(user_id):
    u = find_by_id("users", user_id)
    if not u:
        return jsonify({"error": "Not found"}), 404
    return jsonify({"user": sanitize_user(u)})


# -------------------------
# Tutors
# -------------------------
@api_v1.get("/tutors")
def list_tutors():
    items = []
    subject = request.args.get("subject")
    level = request.args.get("level")
    city = (request.args.get("city") or "").lower()
    q = (request.args.get("q") or "").lower()
    verified_only = request.args.get("verified") == "true"
    for t in db()["tutors"]:
        user = find_by_id("users", t.get("user_id"))
        if not user:
            continue
        if subject and subject not in t.get("subjects", []):
            continue
        if level and level not in t.get("levels", []):
            continue
        if city and city not in ((t.get("localite") or {}).get("commune","").lower()):
            continue
        if q and q not in user.get("name","").lower() and q not in (t.get("bio","").lower()):
            continue
        if verified_only and t.get("verification_status") != "verified":
            continue
        items.append({**t, "user": sanitize_user(user)})
    # sort by verified then name
    items.sort(key=lambda x: (0 if x.get("verification_status") == "verified" else 1, x.get("user",{}).get("name","")))
    return jsonify(paginate(items))


@api_v1.get("/tutors/<tutor_id>")
def get_tutor(tutor_id):
    t = find_by_id("tutors", tutor_id)
    if not t:
        # maybe user_id
        t = next((x for x in db()["tutors"] if x.get("user_id") == tutor_id), None)
    if not t:
        return jsonify({"error": "Not found"}), 404
    user = find_by_id("users", t.get("user_id"))
    reviews = [r for r in db()["reviews"] if r.get("tutor_id") == t["id"]]
    avg = round(sum(r.get("rating",0) for r in reviews)/len(reviews), 2) if reviews else None
    return jsonify({"tutor": {**t, "user": sanitize_user(user) if user else None}, "reviews": reviews, "rating_avg": avg, "reviews_count": len(reviews)})


@api_v1.put("/tutors/<tutor_id>")
@require_auth
def update_tutor(tutor_id):
    t = find_by_id("tutors", tutor_id)
    if not t:
        return jsonify({"error": "Not found"}), 404
    u = g.user
    if u["id"] != t.get("user_id") and u.get("role") != "admin":
        return jsonify({"error": "Forbidden"}), 403
    data = request.get_json(silent=True) or {}
    for field in ["bio","subjects","levels","specialty","experience_years","localite","zones","rate_group","rate_inperson","rate_online","available"]:
        if field in data:
            t[field] = data[field]
    t["updated_at"] = now_iso()
    save()
    return jsonify({"tutor": t})


@api_v1.get("/tutors/<tutor_id>/availability")
def get_availability(tutor_id):
    items = [a for a in db()["availability"] if a.get("tutor_id") == tutor_id]
    return jsonify({"items": items})


@api_v1.post("/tutors/<tutor_id>/availability")
@require_auth
def set_availability(tutor_id):
    t = find_by_id("tutors", tutor_id)
    if not t:
        return jsonify({"error": "Not found"}), 404
    if g.user["id"] != t.get("user_id") and g.user.get("role") != "admin":
        return jsonify({"error": "Forbidden"}), 403
    data = request.get_json(silent=True) or {}
    slots = data.get("slots", [])
    # replace
    db()["availability"] = [a for a in db()["availability"] if a.get("tutor_id") != tutor_id]
    for s in slots:
        db()["availability"].append({
            "id": uid("av"), "tutor_id": tutor_id,
            "day": s.get("day"), "start": s.get("start"), "end": s.get("end"),
            "mode": s.get("mode", "both"), "created_at": now_iso()
        })
    save()
    return jsonify({"ok": True, "items": [a for a in db()["availability"] if a.get("tutor_id") == tutor_id]})


# -------------------------
# Students
# -------------------------
@api_v1.get("/students")
@require_roles("admin", "tutor", "parent")
def list_students():
    items = []
    for s in db()["students"]:
        user = find_by_id("users", s.get("user_id"))
        items.append({**s, "user": sanitize_user(user) if user else None})
    return jsonify(paginate(items))


@api_v1.get("/students/<student_id>")
@require_auth
def get_student(student_id):
    s = find_by_id("students", student_id)
    if not s:
        s = next((x for x in db()["students"] if x.get("user_id") == student_id), None)
    if not s:
        return jsonify({"error": "Not found"}), 404
    user = find_by_id("users", s.get("user_id"))
    return jsonify({"student": {**s, "user": sanitize_user(user) if user else None}})


@api_v1.put("/students/<student_id>")
@require_auth
def update_student(student_id):
    s = find_by_id("students", student_id)
    if not s:
        return jsonify({"error": "Not found"}), 404
    u = g.user
    if u["id"] != s.get("user_id") and u.get("role") not in ("admin","parent"):
        return jsonify({"error": "Forbidden"}), 403
    data = request.get_json(silent=True) or {}
    for field in ["school_level","grade","localite","goals","needs","need_note"]:
        if field in data:
            s[field] = data[field]
    s["updated_at"] = now_iso()
    save()
    return jsonify({"student": s})


# -------------------------
# Parents
# -------------------------
@api_v1.get("/parents/<parent_id>/children")
@require_auth
def parent_children(parent_id):
    p = find_by_id("parents", parent_id)
    if not p:
        p = next((x for x in db()["parents"] if x.get("user_id") == parent_id), None)
    if not p:
        return jsonify({"error": "Not found"}), 404
    if g.user["id"] != p.get("user_id") and g.user.get("role") != "admin":
        return jsonify({"error": "Forbidden"}), 403
    links = [l for l in db()["parent_children"] if l.get("parent_id") == p["id"]]
    children = []
    for l in links:
        s = find_by_id("students", l.get("student_id"))
        if s:
            user = find_by_id("users", s.get("user_id"))
            children.append({**s, "user": sanitize_user(user) if user else None})
    return jsonify({"items": children})


@api_v1.post("/parents/<parent_id>/children")
@require_auth
def add_child(parent_id):
    p = find_by_id("parents", parent_id)
    if not p:
        p = next((x for x in db()["parents"] if x.get("user_id") == parent_id), None)
    if not p:
        return jsonify({"error": "Not found"}), 404
    if g.user["id"] != p.get("user_id") and g.user.get("role") != "admin":
        return jsonify({"error": "Forbidden"}), 403
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name required"}), 400
    # create a child student account/profile (no login required for child MVP)
    child_user = {
        "id": uid("usr"), "name": name, "email": data.get("email") or f"child-{uuid.uuid4().hex[:8]}@daaradji.local",
        "phone": "", "role": "student", "password_hash": hash_password(uuid.uuid4().hex),
        "status": "active", "created_at": now_iso(), "updated_at": now_iso(), "is_child": True
    }
    db()["users"].append(child_user)
    student = {
        "id": uid("stu"), "user_id": child_user["id"], "role": "student",
        "school_level": data.get("school_level",""), "grade": data.get("grade",""),
        "localite": data.get("localite", {}), "parent_id": p["id"], "goals": [], "needs": [],
        "created_at": now_iso()
    }
    db()["students"].append(student)
    db()["parent_children"].append({"id": uid("lnk"), "parent_id": p["id"], "student_id": student["id"], "created_at": now_iso()})
    save()
    return jsonify({"student": {**student, "user": sanitize_user(child_user)}}), 201

# -------------------------
# Subjects / Curriculum
# -------------------------
@api_v1.get("/subjects")
def list_subjects():
    level = request.args.get("level")
    items = db()["subjects"]
    if level:
        items = [s for s in items if level in s.get("levels", [])]
    return jsonify({"items": items})


@api_v1.get("/curriculum")
def get_curriculum():
    # static curriculum structure (can be expanded / stored in DB)
    curriculum = {
        "levels": [
            {"id":"elementary","name":"Élémentaire","grades":[
                {"id":"ci","name":"CI"},{"id":"cp","name":"CP"},{"id":"ce1","name":"CE1"},
                {"id":"ce2","name":"CE2"},{"id":"cm1","name":"CM1"},{"id":"cm2","name":"CM2"}]},
            {"id":"middle","name":"Moyen","grades":[
                {"id":"6e","name":"6ème"},{"id":"5e","name":"5ème"},{"id":"4e","name":"4ème"},{"id":"3e","name":"3ème"}]},
            {"id":"high","name":"Lycée","grades":[
                {"id":"2nde","name":"2nde"},{"id":"1ere","name":"1ère"},{"id":"tle","name":"Terminale"}]},
        ],
        "subjects": db()["subjects"]
    }
    return jsonify(curriculum)


# -------------------------
# Bookings / Sessions
# -------------------------
def _booking_payload(data, user):
    return {
        "id": uid("bk"),
        "student_user_id": data.get("student_user_id") or user["id"],
        "tutor_id": data.get("tutor_id"),
        "subject_id": data.get("subject_id"),
        "formula": data.get("formula", "online"),  # group | inperson | online
        "mode": data.get("mode", "online"),
        "date": data.get("date"),
        "time": data.get("time"),
        "duration_min": int(data.get("duration_min") or 90),
        "weeks": int(data.get("weeks") or 4),
        "price_per_session": int(data.get("price_per_session") or 2500),
        "status": "pending",
        "notes": data.get("notes", ""),
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }


@api_v1.get("/bookings")
@require_auth
def list_bookings():
    u = g.user
    items = db()["bookings"]
    role = u.get("role")
    if role == "student":
        items = [b for b in items if b.get("student_user_id") == u["id"]]
    elif role == "tutor":
        tutor = next((t for t in db()["tutors"] if t.get("user_id") == u["id"]), None)
        tid = tutor["id"] if tutor else None
        items = [b for b in items if b.get("tutor_id") == tid]
    elif role == "parent":
        # show children's bookings
        parent = next((p for p in db()["parents"] if p.get("user_id") == u["id"]), None)
        if parent:
            child_ids = [l["student_id"] for l in db()["parent_children"] if l.get("parent_id") == parent["id"]]
            child_user_ids = [s.get("user_id") for s in db()["students"] if s["id"] in child_ids]
            items = [b for b in items if b.get("student_user_id") in child_user_ids or b.get("student_user_id") == u["id"]]
    # admin sees all
    return jsonify(paginate(items))


@api_v1.post("/bookings")
@require_auth
def create_booking():
    data = request.get_json(silent=True) or {}
    b = _booking_payload(data, g.user)
    if not b["tutor_id"] or not b["subject_id"]:
        return jsonify({"error": "tutor_id and subject_id are required"}), 400
    db()["bookings"].append(b)
    emit_event("booking.created", {"booking_id": b["id"], "tutor_id": b["tutor_id"], "student_user_id": b["student_user_id"]})
    # notify tutor
    tutor = find_by_id("tutors", b["tutor_id"])
    if tutor:
        notify(tutor.get("user_id"), "Nouvelle réservation", f"Une nouvelle demande de cours a été reçue.", "booking", {"booking_id": b["id"]})
    save()
    return jsonify({"booking": b}), 201


@api_v1.get("/bookings/<booking_id>")
@require_auth
def get_booking(booking_id):
    b = find_by_id("bookings", booking_id)
    if not b:
        return jsonify({"error": "Not found"}), 404
    return jsonify({"booking": b})


@api_v1.post("/bookings/<booking_id>/confirm")
@require_auth
def confirm_booking(booking_id):
    b = find_by_id("bookings", booking_id)
    if not b: return jsonify({"error":"Not found"}), 404
    b["status"] = "confirmed"
    b["updated_at"] = now_iso()
    emit_event("booking.confirmed", {"booking_id": b["id"]})
    notify(b.get("student_user_id"), "Réservation confirmée", "Votre réservation a été confirmée.", "booking", {"booking_id": b["id"]})
    save()
    return jsonify({"booking": b})


@api_v1.post("/bookings/<booking_id>/cancel")
@require_auth
def cancel_booking(booking_id):
    b = find_by_id("bookings", booking_id)
    if not b: return jsonify({"error":"Not found"}), 404
    b["status"] = "cancelled"
    b["updated_at"] = now_iso()
    emit_event("booking.cancelled", {"booking_id": b["id"]})
    save()
    return jsonify({"booking": b})


# -------------------------
# Lessons (sessions)
# -------------------------
@api_v1.get("/lessons")
@require_auth
def list_lessons():
    u = g.user
    items = db()["lessons"]
    if u.get("role") == "student":
        items = [l for l in items if l.get("student_user_id") == u["id"]]
    elif u.get("role") == "tutor":
        tutor = next((t for t in db()["tutors"] if t.get("user_id") == u["id"]), None)
        tid = tutor["id"] if tutor else None
        items = [l for l in items if l.get("tutor_id") == tid]
    return jsonify(paginate(items))


@api_v1.post("/lessons")
@require_auth
def create_lesson():
    data = request.get_json(silent=True) or {}
    lesson = {
        "id": uid("lsn"),
        "booking_id": data.get("booking_id"),
        "tutor_id": data.get("tutor_id"),
        "student_user_id": data.get("student_user_id"),
        "subject_id": data.get("subject_id"),
        "title": data.get("title", "Séance"),
        "scheduled_at": data.get("scheduled_at"),
        "duration_min": int(data.get("duration_min") or 90),
        "mode": data.get("mode", "online"),
        "status": "scheduled",
        "meeting_url": data.get("meeting_url"),
        "notes": "",
        "created_at": now_iso(),
    }
    db()["lessons"].append(lesson)
    save()
    return jsonify({"lesson": lesson}), 201


@api_v1.post("/lessons/<lesson_id>/complete")
@require_auth
def complete_lesson(lesson_id):
    l = find_by_id("lessons", lesson_id)
    if not l: return jsonify({"error":"Not found"}), 404
    data = request.get_json(silent=True) or {}
    l["status"] = "completed"
    l["notes"] = data.get("notes", l.get("notes",""))
    l["completed_at"] = now_iso()
    emit_event("lesson.completed", {"lesson_id": l["id"]})
    save()
    return jsonify({"lesson": l})

# -------------------------
# Payments
# -------------------------
PRICING = {
    "group":    {"price": 2500, "earn": 1500, "per_week": 2},
    "inperson": {"price": 5000, "earn": 3500, "per_week": 3},
    "online":   {"price": 2500, "earn": 1500, "per_week": 3},
}


@api_v1.get("/payments")
@require_auth
def list_payments():
    u = g.user
    items = db()["payments"]
    if u.get("role") != "admin":
        items = [p for p in items if p.get("user_id") == u["id"]]
    return jsonify(paginate(items))


@api_v1.post("/payments/checkout")
def payment_checkout():
    """
    Creates a payment intent. In production this should call Wave/PayTech server-side.
    For the MVP we record the intent and return a simulated checkout response.
    """
    data = request.get_json(silent=True) or {}
    method = data.get("method", "wave")
    formula = data.get("formula", "online")
    weeks = int(data.get("weeks") or 1)
    pricing = PRICING.get(formula, PRICING["online"])
    amount = int(data.get("amount") or (pricing["price"] * pricing["per_week"] * weeks))
    reference = data.get("reference") or f"DX-{uuid.uuid4().hex[:8].upper()}"

    p = {
        "id": uid("pay"),
        "reference": reference,
        "user_id": (current_user() or {}).get("id"),
        "booking_id": data.get("booking_id"),
        "method": method,
        "formula": formula,
        "weeks": weeks,
        "amount": amount,
        "currency": "XOF",
        "status": "pending",
        "provider": "wave" if method == "wave" else "paytech",
        "phone": data.get("phone"),
        "label": data.get("label", "Cours Daaradji"),
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    db()["payments"].append(p)
    save()

    # In demo/dev mode we return a local confirmation URL; in production the frontend
    # should be pointed at the real payment server configured via PAYMENT_BACKEND_URL.
    mode = os.environ.get("PAYMENT_MODE", "demo")
    if mode == "production":
        # The real server should create the checkout session. Here we return a placeholder.
        return jsonify({
            "paymentId": p["id"],
            "reference": reference,
            "status": "pending",
            "redirectUrl": None,
            "message": "Configure PAYMENT_BACKEND_URL server-side integration for real checkout."
        }), 202

    # demo: auto-succeed
    p["status"] = "success"
    p["transaction_id"] = f"SIM-{uuid.uuid4().hex[:8].upper()}"
    p["updated_at"] = now_iso()
    emit_event("payment.confirmed", {"payment_id": p["id"], "reference": reference, "amount": amount})
    save()
    return jsonify({"paymentId": p["id"], "reference": reference, "status": "success", "transactionId": p["transaction_id"]})


@api_v1.get("/payments/<payment_id>")
def get_payment(payment_id):
    p = find_by_id("payments", payment_id)
    if not p:
        # try by reference
        p = next((x for x in db()["payments"] if x.get("reference") == payment_id), None)
    if not p:
        return jsonify({"error": "Not found"}), 404
    return jsonify({"status": p["status"], "transactionId": p.get("transaction_id"), "payment": p})


@api_v1.post("/payments/wave/webhook")
def wave_webhook():
    # Signature verification should be done here in production using WAVE_WEBHOOK_SECRET
    payload = request.get_json(silent=True) or {}
    ref = ((payload.get("data") or {}).get("client_reference"))
    status = ((payload.get("data") or {}).get("status"))
    p = next((x for x in db()["payments"] if x.get("reference") == ref), None)
    if p:
        if status in ("successful", "succeeded", "completed"):
            p["status"] = "success"
            p["transaction_id"] = (payload.get("data") or {}).get("id")
            emit_event("payment.confirmed", {"payment_id": p["id"], "reference": ref})
        elif status in ("failed",):
            p["status"] = "failed"
        p["updated_at"] = now_iso()
        save()
    return jsonify({"ok": True})


@api_v1.post("/payments/paytech/ipn")
def paytech_ipn():
    payload = request.form.to_dict() or request.get_json(silent=True) or {}
    ref = payload.get("ref_command") or payload.get("custom_field")
    status = payload.get("type_event")
    p = next((x for x in db()["payments"] if x.get("reference") == ref), None)
    if p:
        if status == "sale_complete":
            p["status"] = "success"
            p["transaction_id"] = payload.get("transaction_id") or payload.get("ref_command")
            emit_event("payment.confirmed", {"payment_id": p["id"], "reference": ref})
        elif status == "sale_canceled":
            p["status"] = "failed"
        p["updated_at"] = now_iso()
        save()
    return jsonify({"ok": True})


@api_v1.post("/payouts")
@require_roles("admin", "tutor")
def create_payout():
    data = request.get_json(silent=True) or {}
    p = {
        "id": uid("pout"),
        "user_id": g.user["id"],
        "amount": int(data.get("amount") or 0),
        "method": data.get("method", "wave"),
        "phone": data.get("phone"),
        "status": "pending",
        "reference": data.get("reference") or f"PO-{uuid.uuid4().hex[:8].upper()}",
        "created_at": now_iso(),
    }
    if p["amount"] <= 0:
        return jsonify({"error": "amount must be > 0"}), 400
    db()["payouts"].append(p)
    save()
    return jsonify({"payout": p}), 201

# -------------------------
# Messaging
# -------------------------
@api_v1.get("/threads")
@require_auth
def list_threads():
    u = g.user
    items = [t for t in db()["threads"] if u["id"] in t.get("participant_ids", [])]
    # attach last message
    for t in items:
        msgs = [m for m in db()["messages"] if m.get("thread_id") == t["id"]]
        t["last_message"] = msgs[-1] if msgs else None
    items.sort(key=lambda x: (x.get("last_message") or {}).get("created_at",""), reverse=True)
    return jsonify({"items": items})


@api_v1.post("/threads")
@require_auth
def create_thread():
    data = request.get_json(silent=True) or {}
    participant_ids = list(set([g.user["id"]] + (data.get("participant_ids") or [])))
    if len(participant_ids) < 2:
        return jsonify({"error": "At least 2 participants required"}), 400
    # reuse existing thread if same pair
    for t in db()["threads"]:
        if set(t.get("participant_ids", [])) == set(participant_ids):
            return jsonify({"thread": t})
    t = {"id": uid("thr"), "participant_ids": participant_ids, "created_at": now_iso(), "subject": data.get("subject","")}
    db()["threads"].append(t)
    save()
    return jsonify({"thread": t}), 201


@api_v1.get("/threads/<thread_id>/messages")
@require_auth
def list_messages(thread_id):
    t = find_by_id("threads", thread_id)
    if not t or g.user["id"] not in t.get("participant_ids", []):
        return jsonify({"error": "Not found"}), 404
    items = [m for m in db()["messages"] if m.get("thread_id") == thread_id]
    items.sort(key=lambda x: x.get("created_at",""))
    return jsonify({"items": items})


@api_v1.post("/threads/<thread_id>/messages")
@require_auth
def send_message(thread_id):
    t = find_by_id("threads", thread_id)
    if not t or g.user["id"] not in t.get("participant_ids", []):
        return jsonify({"error": "Not found"}), 404
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text required"}), 400
    m = {"id": uid("msg"), "thread_id": thread_id, "sender_id": g.user["id"], "text": text, "created_at": now_iso()}
    db()["messages"].append(m)
    # notify others
    for pid in t.get("participant_ids", []):
        if pid != g.user["id"]:
            notify(pid, "Nouveau message", text[:80], "message", {"thread_id": thread_id})
    save()
    return jsonify({"message": m}), 201


# -------------------------
# Notifications
# -------------------------
@api_v1.get("/notifications")
@require_auth
def list_notifications():
    items = [n for n in db()["notifications"] if n.get("user_id") == g.user["id"]]
    items.sort(key=lambda x: x.get("created_at",""), reverse=True)
    return jsonify({"items": items[:100], "unread": sum(1 for n in items if not n.get("read"))})


@api_v1.post("/notifications/<notif_id>/read")
@require_auth
def read_notification(notif_id):
    n = find_by_id("notifications", notif_id)
    if not n or n.get("user_id") != g.user["id"]:
        return jsonify({"error": "Not found"}), 404
    n["read"] = True
    save()
    return jsonify({"notification": n})


@api_v1.post("/notifications/read-all")
@require_auth
def read_all_notifications():
    for n in db()["notifications"]:
        if n.get("user_id") == g.user["id"]:
            n["read"] = True
    save()
    return jsonify({"ok": True})


# -------------------------
# Resources
# -------------------------
@api_v1.get("/resources")
def list_resources():
    subject = request.args.get("subject")
    level = request.args.get("level")
    items = db()["resources"]
    if subject:
        items = [r for r in items if r.get("subject_id") == subject]
    if level:
        items = [r for r in items if r.get("level") == level]
    # only public or owned (simple)
    u = current_user()
    visible = []
    for r in items:
        if r.get("visibility", "public") == "public":
            visible.append(r)
        elif u and (r.get("owner_user_id") == u["id"] or u.get("role") == "admin"):
            visible.append(r)
    return jsonify(paginate(visible))


@api_v1.post("/resources")
@require_auth
def create_resource():
    data = request.get_json(silent=True) or {}
    r = {
        "id": uid("res"),
        "owner_user_id": g.user["id"],
        "title": (data.get("title") or "").strip(),
        "description": data.get("description",""),
        "type": data.get("type", "document"), # document, video, quiz, link
        "url": data.get("url",""),
        "subject_id": data.get("subject_id"),
        "level": data.get("level"),
        "visibility": data.get("visibility", "public"),
        "created_at": now_iso(),
    }
    if not r["title"]:
        return jsonify({"error":"title required"}), 400
    db()["resources"].append(r)
    save()
    return jsonify({"resource": r}), 201


# -------------------------
# Assessments / Learning paths
# -------------------------
@api_v1.get("/assessments")
@require_auth
def list_assessments():
    items = db()["assessments"]
    subject = request.args.get("subject")
    if subject:
        items = [a for a in items if a.get("subject_id") == subject]
    return jsonify({"items": items})


@api_v1.post("/assessments")
@require_auth
def create_assessment():
    data = request.get_json(silent=True) or {}
    a = {
        "id": uid("asm"),
        "owner_user_id": g.user["id"],
        "title": data.get("title","Évaluation"),
        "subject_id": data.get("subject_id"),
        "level": data.get("level"),
        "questions": data.get("questions", []),  # [{q, choices, answer}]
        "created_at": now_iso(),
    }
    db()["assessments"].append(a)
    save()
    return jsonify({"assessment": a}), 201


@api_v1.post("/assessments/<assessment_id>/submit")
@require_auth
def submit_assessment(assessment_id):
    a = find_by_id("assessments", assessment_id)
    if not a: return jsonify({"error":"Not found"}), 404
    data = request.get_json(silent=True) or {}
    answers = data.get("answers", [])
    questions = a.get("questions", [])
    correct = 0
    for i, q in enumerate(questions):
        if i < len(answers) and answers[i] == q.get("answer"):
            correct += 1
    score = round((correct / len(questions)) * 100, 2) if questions else 0
    result = {
        "id": uid("resu"),
        "assessment_id": assessment_id,
        "user_id": g.user["id"],
        "answers": answers,
        "score": score,
        "correct": correct,
        "total": len(questions),
        "created_at": now_iso(),
    }
    db()["assessment_results"].append(result)
    emit_event("assessment.completed", {"assessment_id": assessment_id, "user_id": g.user["id"], "score": score})
    save()
    return jsonify({"result": result})


@api_v1.get("/learning-paths")
@require_auth
def list_learning_paths():
    u = g.user
    items = db()["learning_paths"]
    if u.get("role") == "student":
        items = [p for p in items if p.get("student_user_id") == u["id"]]
    elif u.get("role") == "tutor":
        tutor = next((t for t in db()["tutors"] if t.get("user_id") == u["id"]), None)
        tid = tutor["id"] if tutor else None
        items = [p for p in items if p.get("tutor_id") == tid]
    return jsonify({"items": items})


@api_v1.post("/learning-paths")
@require_auth
def create_learning_path():
    data = request.get_json(silent=True) or {}
    p = {
        "id": uid("lp"),
        "student_user_id": data.get("student_user_id"),
        "tutor_id": data.get("tutor_id"),
        "subject_id": data.get("subject_id"),
        "title": data.get("title", "Parcours personnalisé"),
        "goals": data.get("goals", []),
        "steps": data.get("steps", []),
        "status": "active",
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    db()["learning_paths"].append(p)
    save()
    return jsonify({"learning_path": p}), 201


# -------------------------
# Reviews
# -------------------------
@api_v1.get("/reviews")
def list_reviews():
    tutor_id = request.args.get("tutor_id")
    items = db()["reviews"]
    if tutor_id:
        items = [r for r in items if r.get("tutor_id") == tutor_id]
    return jsonify({"items": items})


@api_v1.post("/reviews")
@require_auth
def create_review():
    data = request.get_json(silent=True) or {}
    r = {
        "id": uid("rev"),
        "tutor_id": data.get("tutor_id"),
        "student_user_id": g.user["id"],
        "booking_id": data.get("booking_id"),
        "rating": max(1, min(5, int(data.get("rating") or 5))),
        "comment": data.get("comment", ""),
        "created_at": now_iso(),
    }
    if not r["tutor_id"]:
        return jsonify({"error":"tutor_id required"}), 400
    db()["reviews"].append(r)
    save()
    return jsonify({"review": r}), 201


# -------------------------
# Admin / Stats
# -------------------------
@api_v1.get("/admin/stats")
@require_roles("admin")
def admin_stats():
    d = db()
    return jsonify({
        "users": len(d["users"]),
        "tutors": len(d["tutors"]),
        "students": len(d["students"]),
        "parents": len(d["parents"]),
        "bookings": len(d["bookings"]),
        "lessons": len(d["lessons"]),
        "payments": len(d["payments"]),
        "revenue_xof": sum(p.get("amount",0) for p in d["payments"] if p.get("status") == "success"),
        "reviews": len(d["reviews"]),
        "events": len(d["events"]),
    })


@api_v1.get("/admin/events")
@require_roles("admin")
def admin_events():
    items = list(reversed(db()["events"]))[:200]
    return jsonify({"items": items})


@api_v1.post("/admin/verification/<tutor_id>")
@require_roles("admin")
def verify_tutor(tutor_id):
    t = find_by_id("tutors", tutor_id)
    if not t: return jsonify({"error":"Not found"}), 404
    data = request.get_json(silent=True) or {}
    status = data.get("status", "verified")
    if status not in ("not_submitted","pending","in_review","verified","rejected","suspended"):
        return jsonify({"error":"invalid status"}), 400
    t["verification_status"] = status
    t["updated_at"] = now_iso()
    if t.get("user_id"):
        notify(t["user_id"], "Statut de vérification", f"Votre profil est maintenant: {status}.", "verification")
    emit_event("tutor.verification_updated", {"tutor_id": tutor_id, "status": status})
    save()
    return jsonify({"tutor": t})

# -------------------------
# Institutions / Training Centers
# -------------------------
@api_v1.get("/institutions")
def list_institutions():
    items = [i for i in db()["institutions"] if i.get("institution_type") != "training_center"]
    return jsonify({"items": items})


@api_v1.post("/institutions")
@require_auth
def create_institution():
    data = request.get_json(silent=True) or {}
    inst = {
        "id": uid("inst"),
        "owner_user_id": g.user["id"],
        "institution_type": data.get("institution_type", "school"),
        "name": data.get("name", ""),
        "description": data.get("description", ""),
        "localite": data.get("localite", {}),
        "levels": data.get("levels", []),
        "verified": False,
        "created_at": now_iso(),
    }
    db()["institutions"].append(inst)
    save()
    return jsonify({"institution": inst}), 201


@api_v1.get("/institutions/<inst_id>")
def get_institution(inst_id):
    inst = find_by_id("institutions", inst_id)
    if not inst:
        return jsonify({"error":"Not found"}), 404
    return jsonify({"institution": inst})


@api_v1.get("/training-centers")
def list_training_centers():
    items = [i for i in db()["institutions"] if i.get("institution_type") == "training_center"]
    return jsonify({"items": items})


# -------------------------
# Commissions / Subscriptions (configurables)
# -------------------------
@api_v1.get("/commissions")
@require_roles("admin")
def list_commissions():
    # default commission rules
    rules = db().setdefault("commission_rules", [
        {"id":"default_course","type":"course","rate_percent":15,"active":True},
        {"id":"group_course","type":"group","rate_percent":15,"active":True},
    ])
    save()
    return jsonify({"items": rules})


@api_v1.get("/subscriptions")
def list_subscriptions():
    plans = [
        {"id":"free","name":"Gratuit","price":0,"currency":"XOF","features":["Profil de base","Réservations"]},
        {"id":"pro","name":"Pro","price":5000,"currency":"XOF","period":"monthly","features":["Profil vérifié","Statistiques","Mise en avant","Support prioritaire"]},
        {"id":"institution","name":"Institution","price":25000,"currency":"XOF","period":"monthly","features":["Multi-utilisateurs","Groupes","Rapports","Gestion des programmes"]},
    ]
    return jsonify({"items": plans})


# -------------------------
# Education reference
# -------------------------
@api_v1.get("/education")
def education_reference():
    return jsonify({
        "cycles": [
            {"id":"prescolaire","name":"Préscolaire","levels":["ps","ms","gs"]},
            {"id":"elementaire","name":"Élémentaire","levels":["ci","cp","ce1","ce2","cm1","cm2"]},
            {"id":"moyen","name":"Moyen","levels":["6e","5e","4e","3e"]},
            {"id":"secondaire","name":"Secondaire","levels":["2nde","1ere","tle"]},
            {"id":"superieur","name":"Supérieur","levels":[]},
            {"id":"professionnel","name":"Professionnel","levels":[]},
        ],
        "exams": ["CFEE","Entrée en 6ème","BFEM","Baccalauréat"],
    })


# -------------------------
# API index
# -------------------------
@api_v1.get("/")
def api_index():
    return jsonify({
        "name": "Daaradji API",
        "version": "v1",
        "endpoints": [
            "/api/v1/health","/api/v1/auth/register","/api/v1/auth/login","/api/v1/auth/me",
            "/api/v1/tutors","/api/v1/students","/api/v1/parents","/api/v1/subjects",
            "/api/v1/curriculum","/api/v1/bookings","/api/v1/lessons","/api/v1/payments/checkout",
            "/api/v1/messages","/api/v1/notifications","/api/v1/resources","/api/v1/assessments",
            "/api/v1/learning-paths","/api/v1/reviews","/api/v1/admin/stats","/api/v1/institutions",
            "/api/v1/training-centers","/api/v1/commissions","/api/v1/subscriptions","/api/v1/education"
        ]
    })
