"""Messagerie interne (README §6, §8.3, règles 16 et 17).

Une conversation est toujours rattachée à un contexte vérifié et réservée à ses participants :
- ``tutor``      : une famille (ou un apprenant majeur) pose une question à un enseignant vérifié ;
- ``need``       : un enseignant vérifié propose son aide à un besoin publié (maquette « proposer mon aide ») ;
- ``enrollment`` : échanges liés à un cours (famille, apprenant, enseignant) ;
- ``institution``: question à un établissement publié ; ``job`` : candidature ; ``support`` : équipe support.

Protection des mineurs :
- le compte personnel d'un mineur n'écrit qu'à SES enseignants (inscription), avec l'accord de son responsable
  et si celui-ci n'a pas restreint sa messagerie ;
- le responsable légal est ajouté à toute conversation de son enfant (lecture et écriture) ;
- les coordonnées (téléphone, email, liens, réseaux sociaux) sont refusées dans toute conversation impliquant
  un mineur, et entre une famille et un enseignant tant qu'aucune inscription ne les lie.
"""
import re
from datetime import timedelta

from sqlalchemy import func, select

from ..db import Session
from ..models import (Conversation, ConversationParticipant, Enrollment, Institution, JobApplication, JobPosting,
                      Learner, Message, User)
from ..utils import DomainError, Forbidden, NotFound, utcnow
from . import access, learners as learners_svc, settings as app_settings
from .common import audit, notify

CONTEXTS = {"tutor": "Enseignant", "need": "Besoin d'accompagnement", "enrollment": "Cours",
            "institution": "Établissement", "job": "Candidature", "support": "Support"}
CONTACT_RE = re.compile(
    r"(\+?\d[\d .\-]{6,}\d|[\w.+-]+@[\w-]+\.[\w.]+|https?://|www\.|\b(whats\s?app|wa\.me|telegram|t\.me|snap(chat)?|"
    r"insta(gram)?|facebook|fb\.com|tiktok|signal)\b)", re.I)


def _minor_account(user):
    """Profil d'apprenant mineur attaché à ce compte (s'il s'agit d'un mineur inscrit seul)."""
    if not user or user.role != "learner":
        return None
    lr = learners_svc.own_learner(user)
    return lr if lr and lr.is_minor else None


def _linked(tutor_id, family_user):
    """Une inscription (même en attente) lie-t-elle cet enseignant et cette famille ?"""
    ids = [lr.id for lr in learners_svc.of(family_user)]
    return bool(Session.scalar(select(Enrollment.id).where(
        Enrollment.tutor_id == tutor_id, (Enrollment.payer_id == family_user.id) | Enrollment.learner_id.in_(
            ids or [""]), Enrollment.status.in_(("requested", "awaiting_payment", "active", "completed")))))


def _counterparts(user, context_type, context_id, recipient_id=None):
    """(destinataires, sujet, apprenant concerné) en vérifiant le contexte et les droits."""
    from . import profiles
    minor = _minor_account(user)
    if context_type == "tutor":
        tutor = Session.get(User, context_id or "")
        if not profiles.is_listed(tutor):
            raise NotFound("Enseignant introuvable.")
        if minor and not _linked(tutor.id, user):
            raise Forbidden("Pour ta sécurité, demande à ton responsable de contacter l'enseignant.")
        return [tutor.id], f"Question à {tutor.profile.public.get('display_name', tutor.display_name)}", minor
    if context_type == "need":
        lr = Session.get(Learner, context_id or "")
        if not lr or lr.status != "active" or not lr.needs_visible or not lr.needs:
            raise NotFound("Besoin introuvable.")
        if not profiles.is_verified(user):
            raise Forbidden("Seuls les enseignants vérifiés peuvent proposer leur aide.")
        if lr.is_minor and not lr.guardian_id:
            raise Forbidden("Ce besoin n'est pas encore ouvert aux propositions.")
        to = [lr.guardian_id] if lr.is_minor else [x for x in (lr.user_id, lr.guardian_id) if x]
        return to, f"Proposition d'aide pour {lr.public_name}", lr
    if context_type == "enrollment":
        e = Session.get(Enrollment, context_id or "")
        from . import courses
        if not e or not courses.can_view(user, e) or user.id not in set(
                learners_svc.contacts_for(e.learner) + [e.payer_id, e.tutor_id]):
            raise NotFound("Cours introuvable.")
        others = {e.tutor_id, e.payer_id, *learners_svc.contacts_for(e.learner)} - {user.id, None}
        if e.learner.is_minor and e.learner.user_id and (e.learner.restrictions or {}).get("messaging") is False:
            others.discard(e.learner.user_id)
        return sorted(others), f"Cours {e.number}", e.learner
    if context_type == "institution":
        ins = Session.get(Institution, context_id or "")
        if not ins or ins.status != "active":
            raise NotFound("Établissement introuvable.")
        if minor:
            raise Forbidden("Pour ta sécurité, demande à ton responsable de contacter l'établissement.")
        return [ins.owner_id], f"Question à {ins.name}", None
    if context_type == "job":
        a = Session.get(JobApplication, context_id or "")
        j = Session.get(JobPosting, a.job_id) if a else None
        ins = Session.get(Institution, j.institution_id) if j else None
        if not a or (user.id != a.tutor_id and user.id != ins.owner_id):
            raise NotFound("Candidature introuvable.")
        return [ins.owner_id if user.id == a.tutor_id else a.tutor_id], f"Candidature : {j.title}", None
    if context_type == "support":
        from .payments import _finance_team
        from .profiles import _moderators
        staff = [u.id for u in _moderators()] or [u.id for u in _finance_team()]
        if not staff:
            raise DomainError("Support indisponible pour le moment.")
        return staff[:3], "Demande au support", minor
    raise DomainError("Contexte de conversation invalide.")


def start(user, context_type, context_id, content, recipient_id=None):
    access.require_perm(user, "messages.use")
    minor = _minor_account(user)
    if minor:
        learners_svc.require_act(user, minor)
        if (minor.restrictions or {}).get("messaging") is False:
            raise Forbidden("Ta messagerie est désactivée par ton responsable.")
    others, subject, learner = _counterparts(user, context_type, context_id, recipient_id)
    others = [o for o in others if o and o != user.id]
    if not others:
        raise DomainError("Aucun destinataire.")
    conv = find(user.id, others[0], context_type, context_id)
    if conv is None:
        conv = Conversation(context_type=context_type, context_id=context_id, subject=subject[:200],
                            created_by_id=user.id)
        Session.add(conv)
        Session.flush()
        members = {user.id, *others}
        if learner is not None and learner.guardian_id and \
                app_settings.current()["privacy"]["guardian_can_read_minor_messages"] and learner.is_minor:
            members.add(learner.guardian_id)
        for uid in members:
            Session.add(ConversationParticipant(conversation_id=conv.id, user_id=uid))
        Session.flush()
        Session.refresh(conv)
    send(user, conv.id, content)
    return conv


def find(a, b, context_type, context_id):
    pa = select(ConversationParticipant.conversation_id).where(ConversationParticipant.user_id == a)
    pb = select(ConversationParticipant.conversation_id).where(ConversationParticipant.user_id == b)
    return Session.scalar(select(Conversation).where(Conversation.context_type == context_type,
                                                     Conversation.context_id == context_id,
                                                     Conversation.id.in_(pa), Conversation.id.in_(pb)).limit(1))


def check_participant(user, conversation_id):
    part = Session.scalar(select(ConversationParticipant).where(
        ConversationParticipant.conversation_id == (conversation_id or ""),
        ConversationParticipant.user_id == getattr(user, "id", "")))
    if not part:
        raise NotFound("Conversation introuvable.")
    return part


def _involves_minor(conv):
    if conv.context_type in ("need", "enrollment"):
        lr = Session.get(Learner, conv.context_id) if conv.context_type == "need" else \
            getattr(Session.get(Enrollment, conv.context_id), "learner", None)
        if lr is not None and lr.is_minor:
            return True
    for p in conv.participants:
        if _minor_account(Session.get(User, p.user_id)):
            return True
    return False


def contact_allowed(conv):
    """Coordonnées autorisées ? Jamais avec un mineur ; entre famille et enseignant, seulement après inscription."""
    cfg = app_settings.current()["privacy"]
    if cfg["block_contact_details_with_minors"] and _involves_minor(conv):
        return False
    if cfg["block_contact_details_before_enrollment"] and conv.context_type in ("tutor", "need"):
        users = [Session.get(User, p.user_id) for p in conv.participants]
        tutors = [u for u in users if u.is_tutor]
        families = [u for u in users if not u.is_tutor]
        return any(_linked(t.id, f) for t in tutors for f in families)
    return True


def send(user, conversation_id, content, system=False):
    cfg = app_settings.current()["messaging"]
    me = check_participant(user, conversation_id)
    conv = Session.get(Conversation, conversation_id)
    content = (content or "").strip()
    if not content:
        raise DomainError("Message vide.")
    if len(content) > int(cfg["max_length"]):
        raise DomainError(f"{cfg['max_length']} caractères au plus.")
    if not system:
        access.require_perm(user, "messages.use")
        minor = _minor_account(user)
        if minor and (minor.restrictions or {}).get("messaging") is False:
            raise Forbidden("Ta messagerie est désactivée par ton responsable.")
        if CONTACT_RE.search(content) and not contact_allowed(conv):
            audit(user, "message.contact_blocked", "conversation", conv.id)
            raise DomainError("Pour la sécurité de tous, les coordonnées personnelles (téléphone, email, liens, "
                              "réseaux sociaux) ne peuvent pas être échangées ici. Utilisez la messagerie "
                              "DARRAJII-XAMXAM.")
    others = Session.scalars(select(ConversationParticipant).where(
        ConversationParticipant.conversation_id == conversation_id, ConversationParticipant.user_id != user.id)).all()
    if any(o.blocked for o in others) or me.blocked:
        raise Forbidden("Cette conversation est bloquée.")
    recent = Session.scalar(select(func.count()).select_from(Message).where(
        Message.sender_id == user.id, Message.sent_at >= utcnow() - timedelta(minutes=1))) or 0
    if recent >= int(cfg["rate_per_minute"]):
        raise DomainError("Trop de messages en peu de temps : patientez une minute.")
    m = Message(conversation_id=conversation_id, sender_id=user.id, content=content,
                message_type="system" if system else "text")
    Session.add(m)
    conv.last_message_at = utcnow()
    me.last_read_at, me.archived = utcnow(), False
    for o in others:
        o.archived = False
        notify(o.user_id, "message", f"Nouveau message — {conv.subject}", content[:140], link=f"/messages/{conv.id}",
               dedup_key=f"msg:{conv.id}:{o.user_id}:{utcnow():%Y%m%d%H}")
    Session.flush()
    return m


def inbox(user, archived=False):
    rows = Session.execute(select(Conversation, ConversationParticipant).join(
        ConversationParticipant, ConversationParticipant.conversation_id == Conversation.id).where(
        ConversationParticipant.user_id == user.id, ConversationParticipant.archived.is_(archived))
        .order_by(Conversation.last_message_at.desc()).limit(200)).all()
    out = []
    for conv, part in rows:
        unread = Session.scalar(select(func.count()).select_from(Message).where(
            Message.conversation_id == conv.id, Message.sender_id != user.id, Message.deleted_at.is_(None),
            Message.sent_at > func.coalesce(part.last_read_at, part.joined_at))) or 0
        others = [Session.get(User, p.user_id) for p in conv.participants if p.user_id != user.id]
        last = Session.scalar(select(Message).where(Message.conversation_id == conv.id)
                              .order_by(Message.sent_at.desc()).limit(1))
        out.append({"conv": conv, "unread": unread, "others": others, "other": others[0] if others else None,
                    "last": last})
    return out


def unread_total(user):
    return Session.scalar(select(func.count()).select_from(Message).join(
        ConversationParticipant, ConversationParticipant.conversation_id == Message.conversation_id).where(
        ConversationParticipant.user_id == user.id, ConversationParticipant.archived.is_(False),
        Message.sender_id != user.id, Message.deleted_at.is_(None),
        Message.sent_at > func.coalesce(ConversationParticipant.last_read_at, ConversationParticipant.joined_at))) or 0


def display_name(viewer, other):
    """Nom affiché d'un participant : prénom + initiale pour un apprenant mineur."""
    if other is None:
        return ""
    minor = _minor_account(other)
    if minor:
        return minor.public_name
    if other.is_tutor and other.profile and other.profile.public:
        return other.profile.public.get("display_name") or other.display_name
    return other.display_name


def thread(user, conversation_id):
    part = check_participant(user, conversation_id)
    conv = Session.get(Conversation, conversation_id)
    msgs = Session.scalars(select(Message).where(Message.conversation_id == conv.id)
                           .order_by(Message.sent_at).limit(500)).all()
    others = [p for p in conv.participants if p.user_id != user.id]
    read_by_other = max((p.last_read_at for p in others if p.last_read_at), default=None)
    part.last_read_at = utcnow()
    return conv, msgs, read_by_other, part, [Session.get(User, p.user_id) for p in others]


def set_archived(user, conversation_id, archived):
    check_participant(user, conversation_id).archived = bool(archived)


def set_blocked(user, conversation_id, blocked):
    check_participant(user, conversation_id).blocked = bool(blocked)


def delete_message(user, message_id):
    m = Session.get(Message, message_id or "")
    if not m or m.sender_id != user.id:
        raise NotFound("Message introuvable.")
    m.deleted_at, m.content = utcnow(), ""
