"""Classe virtuelle (README §4.6).

- Accès : l'enseignant de la séance (hôte) et les apprenants inscrits (compte personnel ou responsable), pour une
  séance en ligne confirmée ou en cours, dans la fenêtre d'ouverture ; personne d'autre.
- Vidéo / audio / partage d'écran : WebRTC pair à pair (maillage, 8 participants au plus), signalisation relayée
  par le serveur (messages courts, expirés) ; serveurs ICE fournis par la configuration (TURN : identifiants
  éphémères HMAC, jamais le secret). AUCUN enregistrement vidéo (désactivé, non paramétrable).
- Tableau blanc partagé : opérations validées (traits, formes, textes, formules, effacement) rejouées dans l'ordre,
  par page ; pages de documents (PDF converti) annotables. Le contenu est conservé : l'apprenant le relit après
  la séance.
- Chat pédagogique, quiz lancé en séance, gestion des participants (dessin, chat, micro, exclusion).
"""
import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta

from flask import current_app
from sqlalchemy import delete, func, select

from ..db import Session
from ..models import (BoardOp, ClassroomMessage, ClassroomPage, ClassroomPresence, Learner, Lesson, Resource,
                      SignalMessage, User)
from ..utils import Conflict, DomainError, Forbidden, NotFound, utcnow
from . import settings as app_settings
from .common import audit

TOOLS = {"pen", "highlighter", "line", "arrow", "rect", "ellipse", "text", "formula", "erase", "clear", "image"}
SIGNAL_KINDS = {"offer", "answer", "ice", "bye"}
COLOR_RE_CHARS = set("#0123456789abcdefABCDEF")


def _cfg():
    return app_settings.current()["classroom"]


def _lessons_cfg():
    return app_settings.current()["lessons"]


# ------------------------------------------------------------------ accès
def role_for(user, les):
    if not user or not les:
        return None
    if les.tutor_id == user.id:
        return "host"
    for p in les.participants:
        if p.status != "active" or not p.paid:
            continue
        lr = Session.get(Learner, p.learner_id)
        if lr.user_id == user.id or lr.guardian_id == user.id:
            return "learner"
    return None


def _window_ok(les):
    now = utcnow()
    return les.start_at - timedelta(minutes=int(_lessons_cfg()["room_open_before_min"])) <= now <= \
        les.end_at + timedelta(minutes=int(_lessons_cfg()["room_close_after_min"]))


def enter(user, lesson_id):
    """Entrée dans la salle ; renvoie (séance, présence). Après la séance : relecture seule (tableau, chat)."""
    les = Session.get(Lesson, lesson_id or "")
    role = role_for(user, les)
    if not role:
        raise NotFound("Classe introuvable.")
    if les.mode != "online":
        raise DomainError("Cette séance a lieu en personne.")
    from . import trust
    if trust.restricted(user.id, "classroom"):
        raise Forbidden("L'accès à la classe virtuelle est restreint sur votre compte.")
    live = les.status == "in_progress" and les.room_open and _window_ok(les)
    if not live:
        if les.status in ("completed", "no_show", "disputed"):
            return les, None  # relecture
        if role == "host" and les.status == "confirmed":
            return les, None  # l'enseignant ouvre la séance depuis la salle
        raise DomainError("La classe n'est pas ouverte. Elle ouvre quand l'enseignant démarre la séance.")
    pres = Session.scalar(select(ClassroomPresence).where(ClassroomPresence.lesson_id == les.id,
                                                          ClassroomPresence.user_id == user.id))
    if pres and pres.removed:
        raise Forbidden("Vous avez été retiré de cette séance par l'enseignant.")
    if pres is None:
        count = Session.scalar(select(func.count()).select_from(ClassroomPresence).where(
            ClassroomPresence.lesson_id == les.id, ClassroomPresence.removed.is_(False))) or 0
        if count >= int(_cfg()["max_participants"]):
            raise Conflict("La classe est complète.")
        pres = ClassroomPresence(lesson_id=les.id, user_id=user.id, role="host" if role == "host" else "learner",
                                 can_draw=role == "host", can_chat=True, can_media=True)
        Session.add(pres)
        if not Session.scalar(select(ClassroomPage.id).where(ClassroomPage.lesson_id == les.id)):
            Session.add(ClassroomPage(lesson_id=les.id, number=1, title="Tableau"))
        _system(les, f"{_name(user)} a rejoint la classe.")
    pres.last_seen_at = utcnow()
    Session.flush()
    return les, pres


def _presence(user, lesson_id, live=True):
    les = Session.get(Lesson, lesson_id or "")
    if not role_for(user, les):
        raise NotFound("Classe introuvable.")
    pres = Session.scalar(select(ClassroomPresence).where(ClassroomPresence.lesson_id == les.id,
                                                          ClassroomPresence.user_id == user.id))
    if live:
        if not pres or pres.removed or les.status != "in_progress" or not les.room_open:
            raise Conflict("La classe n'est pas active.")
        pres.last_seen_at = utcnow()
    return les, pres


def _name(user):
    lr = Session.scalar(select(Learner).where(Learner.user_id == user.id))
    if lr and lr.is_minor:
        return lr.public_name
    if user.is_tutor and user.profile and user.profile.public:
        return user.profile.public.get("display_name") or user.display_name
    return f"{user.first_name} {user.last_name[:1] + '.' if user.last_name else ''}".strip() or "Participant"


def _system(les, text):
    Session.add(ClassroomMessage(lesson_id=les.id, sender_id=les.tutor_id, content=text[:300], kind="system"))


# ------------------------------------------------------------------ ICE (STUN / TURN éphémère)
def ice_servers(user):
    c = current_app.config
    servers = []
    stun = [u.strip() for u in (c.get("WEBRTC_STUN_URLS") or "").split(",") if u.strip()]
    if stun:
        servers.append({"urls": stun})
    turn = [u.strip() for u in (c.get("TURN_URLS") or "").split(",") if u.strip()]
    if turn and c.get("TURN_SECRET"):
        username = f"{int(time.time()) + 3600}:{user.id}"
        cred = base64.b64encode(hmac.new(c["TURN_SECRET"].encode(), username.encode(), hashlib.sha1).digest()).decode()
        servers.append({"urls": turn, "username": username, "credential": cred})
    return servers


# ------------------------------------------------------------------ tableau blanc
def _num(v, lo=-10000, hi=10000):
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise DomainError("Coordonnée invalide.")
    if f != f or not lo <= f <= hi:
        raise DomainError("Coordonnée hors limites.")
    return round(f, 1)


def _clean_op(op):
    """Valide une opération de dessin (liste blanche de champs, tailles bornées)."""
    if not isinstance(op, dict) or op.get("tool") not in TOOLS:
        raise DomainError("Opération inconnue.")
    tool = op["tool"]
    color = str(op.get("color") or "#1E88E5")[:9]
    if not color.startswith("#") or not set(color) <= COLOR_RE_CHARS:
        color = "#1E88E5"
    out = {"tool": tool, "color": color, "width": max(1, min(40, int(_num(op.get("width") or 3, 1, 40)))),
           "id": str(op.get("id") or "")[:24]}
    if tool in ("pen", "highlighter"):
        pts = op.get("points") or []
        if not isinstance(pts, list) or not 1 <= len(pts) <= 2000:
            raise DomainError("Tracé invalide.")
        out["points"] = [[_num(p[0]), _num(p[1])] for p in pts if isinstance(p, (list, tuple)) and len(p) == 2]
    elif tool in ("line", "arrow", "rect", "ellipse"):
        out.update({k: _num(op.get(k)) for k in ("x1", "y1", "x2", "y2")})
    elif tool in ("text", "formula"):
        out.update({"x": _num(op.get("x")), "y": _num(op.get("y")),
                    "text": str(op.get("text") or "")[:500], "size": int(_num(op.get("size") or 18, 8, 96))})
    elif tool == "erase":
        out["target"] = str(op.get("target") or "")[:24]
    elif tool == "image":
        out.update({"x": _num(op.get("x")), "y": _num(op.get("y")), "w": _num(op.get("w"), 1, 4000),
                    "h": _num(op.get("h"), 1, 4000), "page_key": ""})
    return out


def draw(user, lesson_id, page, ops):
    les, pres = _presence(user, lesson_id)
    if not pres.can_draw:
        raise Forbidden("L'enseignant ne vous a pas donné le crayon.")
    if not isinstance(ops, list) or not 1 <= len(ops) <= 50:
        raise DomainError("Lot d'opérations invalide.")
    if len(json.dumps(ops)) > int(_cfg()["max_op_bytes"]) * 5:
        raise DomainError("Lot trop volumineux.")
    recent = Session.scalar(select(func.count()).select_from(BoardOp).where(
        BoardOp.lesson_id == les.id, BoardOp.author_id == user.id,
        BoardOp.created_at >= utcnow() - timedelta(minutes=1))) or 0
    if recent + len(ops) > int(_cfg()["max_ops_per_minute"]):
        raise DomainError("Trop d'opérations : ralentissez.")
    try:
        page = max(1, min(200, int(page)))
    except (TypeError, ValueError):
        page = 1
    if not Session.scalar(select(ClassroomPage.id).where(ClassroomPage.lesson_id == les.id,
                                                         ClassroomPage.number == page)):
        raise NotFound("Page introuvable.")
    clean = [_clean_op(o) for o in ops]
    if any(o["tool"] == "clear" for o in clean) and pres.role != "host":
        raise Forbidden("Seul l'enseignant efface la page.")
    rows = []
    for o in clean:
        r = BoardOp(lesson_id=les.id, page=page, author_id=user.id, op=o)
        Session.add(r)
        rows.append(r)
    Session.flush()
    return [r.seq for r in rows]


def add_page(user, lesson_id, title="", resource_id=None):
    les, pres = _presence(user, lesson_id)
    if pres.role != "host":
        raise Forbidden("Réservé à l'enseignant.")
    n = (Session.scalar(select(func.max(ClassroomPage.number)).where(ClassroomPage.lesson_id == les.id)) or 0)
    pages = []
    if resource_id:
        r = Session.get(Resource, resource_id)
        if not r or r.owner_id != user.id:
            raise NotFound("Ressource introuvable.")
        if r.mime == "application/pdf" and not r.pages:
            raise DomainError("Le document est en cours de conversion : réessayez dans un instant.")
        keys = r.pages or ([r.file_key] if r.mime.startswith("image/") else [])
        if not keys:
            raise DomainError("Ce document ne peut pas être affiché au tableau.")
        for i, k in enumerate(keys[:60]):
            pages.append(ClassroomPage(lesson_id=les.id, number=n + 1 + i, title=f"{r.title} — p. {i + 1}"[:120],
                                       background_key=k, resource_id=r.id))
        _system(les, f"Document partagé : {r.title}")
        Session.add(ClassroomMessage(lesson_id=les.id, sender_id=user.id, content=r.title[:300], kind="document",
                                     ref_id=r.id))
    else:
        pages.append(ClassroomPage(lesson_id=les.id, number=n + 1, title=(title or f"Page {n + 1}")[:120]))
    for p in pages:
        Session.add(p)
    Session.flush()
    return pages


def state(user, lesson_id, since_op=0, since_msg=0, since_signal=0):
    """Synchronisation par interrogation : opérations, messages, pages, participants, signaux reçus."""
    les = Session.get(Lesson, lesson_id or "")
    if not role_for(user, les):
        raise NotFound("Classe introuvable.")
    pres = Session.scalar(select(ClassroomPresence).where(ClassroomPresence.lesson_id == les.id,
                                                          ClassroomPresence.user_id == user.id))
    live = les.status == "in_progress" and les.room_open and pres is not None and not pres.removed
    if pres is not None:
        pres.last_seen_at = utcnow()
    ops = Session.scalars(select(BoardOp).where(BoardOp.lesson_id == les.id, BoardOp.seq > int(since_op or 0))
                          .order_by(BoardOp.seq).limit(2000)).all()
    msgs = Session.scalars(select(ClassroomMessage).where(ClassroomMessage.lesson_id == les.id,
                                                          ClassroomMessage.seq > int(since_msg or 0))
                           .order_by(ClassroomMessage.seq).limit(200)).all()
    pages = Session.scalars(select(ClassroomPage).where(ClassroomPage.lesson_id == les.id)
                            .order_by(ClassroomPage.number)).all()
    cutoff = utcnow() - timedelta(seconds=40)
    people = Session.scalars(select(ClassroomPresence).where(ClassroomPresence.lesson_id == les.id,
                                                             ClassroomPresence.removed.is_(False))).all()
    signals = []
    if live:
        ttl = utcnow() - timedelta(seconds=int(_cfg()["signal_ttl_seconds"]))
        signals = Session.scalars(select(SignalMessage).where(SignalMessage.lesson_id == les.id,
                                                              SignalMessage.to_user_id == user.id,
                                                              SignalMessage.seq > int(since_signal or 0),
                                                              SignalMessage.created_at >= ttl)
                                  .order_by(SignalMessage.seq).limit(200)).all()
    from .media import signed_url
    return {
        "live": live, "status": les.status, "me": user.id,
        "role": pres.role if pres else ("host" if les.tutor_id == user.id else "learner"),
        "can_draw": bool(pres and pres.can_draw), "can_chat": bool(pres and pres.can_chat),
        "can_media": bool(pres and pres.can_media),
        "ops": [{"seq": o.seq, "page": o.page, "author": o.author_id, "op": o.op} for o in ops],
        "messages": [{"seq": m.seq, "kind": m.kind, "author_id": m.sender_id if m.kind != "system" else "",
                      "author": _name(Session.get(User, m.sender_id))
                      if m.kind != "system" else "", "content": m.content, "ref": m.ref_id,
                      "at": m.created_at.isoformat()} for m in msgs],
        "pages": [{"number": p.number, "title": p.title,
                   "background": signed_url(p.background_key, 3600) if p.background_key else ""} for p in pages],
        "participants": [{"id": p.user_id, "name": _name(Session.get(User, p.user_id)), "role": p.role,
                          "online": p.last_seen_at >= cutoff, "can_draw": p.can_draw, "can_chat": p.can_chat,
                          "can_media": p.can_media} for p in people],
        "signals": [{"seq": s.seq, "from": s.from_user_id, "kind": s.kind, "payload": s.payload} for s in signals],
    }


def chat(user, lesson_id, content):
    les, pres = _presence(user, lesson_id)
    if not pres.can_chat:
        raise Forbidden("Le chat vous est fermé pour cette séance.")
    lr = Session.scalar(select(Learner).where(Learner.user_id == user.id))
    if lr and (lr.restrictions or {}).get("classroom_chat") is False:
        raise Forbidden("Le chat de classe est désactivé par ton responsable.")
    content = (content or "").strip()[:1000]
    if not content:
        raise DomainError("Message vide.")
    from .messaging import CONTACT_RE
    if CONTACT_RE.search(content):
        raise DomainError("Pas de coordonnées personnelles dans le chat de classe.")
    recent = Session.scalar(select(func.count()).select_from(ClassroomMessage).where(
        ClassroomMessage.lesson_id == les.id, ClassroomMessage.sender_id == user.id,
        ClassroomMessage.created_at >= utcnow() - timedelta(minutes=1))) or 0
    if recent >= 30:
        raise DomainError("Trop de messages : patientez.")
    m = ClassroomMessage(lesson_id=les.id, sender_id=user.id, content=content)
    Session.add(m)
    Session.flush()
    return m.seq


def launch_quiz(user, lesson_id, assessment_id):
    """L'enseignant lance un quiz publié : attribué aux apprenants présents, lien envoyé dans le chat."""
    les, pres = _presence(user, lesson_id)
    if pres.role != "host":
        raise Forbidden("Réservé à l'enseignant.")
    from . import assessments
    learner_ids = [p.learner_id for p in les.participants if p.status == "active"]
    asgs = assessments.assign(user, assessment_id, learner_ids, lesson_id=les.id)
    a = asgs[0].assessment if asgs else None
    Session.add(ClassroomMessage(lesson_id=les.id, sender_id=user.id, content=f"Quiz : {a.title if a else ''}"[:300],
                                 kind="quiz", ref_id=assessment_id))
    return len(asgs)


def set_permission(user, lesson_id, target_id, key, value):
    les, pres = _presence(user, lesson_id)
    if pres.role != "host":
        raise Forbidden("Réservé à l'enseignant.")
    if key not in ("can_draw", "can_chat", "can_media", "removed"):
        raise DomainError("Permission inconnue.")
    t = Session.scalar(select(ClassroomPresence).where(ClassroomPresence.lesson_id == les.id,
                                                       ClassroomPresence.user_id == (target_id or "")))
    if not t or t.role == "host":
        raise NotFound("Participant introuvable.")
    setattr(t, key, bool(value))
    if key == "removed" and value:
        Session.add(SignalMessage(lesson_id=les.id, from_user_id=user.id, to_user_id=t.user_id, kind="bye",
                                  payload={"reason": "removed"}))
        audit(user, "classroom.participant_removed", "lesson", les.id, after={"user": t.user_id})
    return t


def signal(user, lesson_id, to_user_id, kind, payload):
    les, pres = _presence(user, lesson_id)
    if not pres.can_media and kind in ("offer", "answer"):
        raise Forbidden("Micro et caméra désactivés par l'enseignant.")
    if kind not in SIGNAL_KINDS or not isinstance(payload, dict):
        raise DomainError("Signal invalide.")
    if len(json.dumps(payload)) > 20000:
        raise DomainError("Signal trop volumineux.")
    target = Session.scalar(select(ClassroomPresence).where(ClassroomPresence.lesson_id == les.id,
                                                            ClassroomPresence.user_id == (to_user_id or ""),
                                                            ClassroomPresence.removed.is_(False)))
    if not target or target.user_id == user.id:
        raise NotFound("Participant introuvable.")
    allowed = {"type", "sdp", "candidate", "sdpMid", "sdpMLineIndex", "usernameFragment", "screen", "reason"}
    clean = {k: v for k, v in payload.items() if k in allowed and isinstance(v, (str, int, bool, type(None)))}
    Session.add(SignalMessage(lesson_id=les.id, from_user_id=user.id, to_user_id=target.user_id, kind=kind,
                              payload=clean))
    Session.flush()


def purge_signals(now=None):
    """Tâche : les messages de signalisation n'ont aucune valeur après quelques minutes."""
    now = now or utcnow()
    res = Session.execute(delete(SignalMessage).where(
        SignalMessage.created_at < now - timedelta(seconds=int(_cfg()["signal_ttl_seconds"]) * 5)))
    return res.rowcount or 0
