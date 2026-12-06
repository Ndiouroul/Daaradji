"""Données de démonstration DARRAJII-XAMXAM (jamais en production).

Tout passe par les services métier — inscription, vérification, disponibilités, réservation, acceptation,
paiement de démonstration signé, groupes, établissement, évaluation — pour que la démo respecte exactement
les mêmes règles que l'usage réel. Idempotent : ne fait rien si les comptes de démonstration existent déjà.

Mot de passe commun des comptes de démonstration : DEMO_PASSWORD (variable d'environnement), sinon une valeur
aléatoire affichée une seule fois par la commande ``flask daaradji seed``.
"""
import os
import secrets
from datetime import timedelta

from flask import current_app
from sqlalchemy import select
from werkzeug.datastructures import MultiDict
from werkzeug.security import generate_password_hash

from .db import Session
from .models import RoleAssignment, User
from .utils import DomainError, utcnow

DOMAIN = "demo.darrajii.sn"
LOC = {"region": "Dakar", "commune": "Dakar Plateau", "quartier": "Plateau"}


def _form(**kw):
    md = MultiDict()
    for k, v in kw.items():
        for item in (v if isinstance(v, (list, tuple)) else [v]):
            md.add(k, str(item))
    return md


def _account(email, role, password, first, last, **extra):
    from .services import identity, profiles
    prepared = profiles.prepare_registration(role, _form(first_name=first, last_name=last, **LOC, **extra))
    user = User(email=email, pseudo=identity._free_pseudo(first), password_hash=generate_password_hash(password),
                role=role, state="active", email_verified_at=utcnow())
    Session.add(user)
    Session.flush()
    profiles.apply_registration(user, prepared, "seed")
    user.state = "active"
    Session.flush()
    return user


def _tutor(admin, email, password, first, last, specialty, subjects, bio):
    from .services import profiles, scheduling
    t = _account(email, "tutor", password, first, last, phone="771234567", specialty=specialty, subjects=subjects,
                 cycles=["middle", "high"], experience_years=6, zones=["Dakar", "Pikine"], tutor_kind="teacher")
    p = t.profile
    p.bio = bio
    p.payout_method, p.payout_phone = "wave", "771234567"
    slots = [f"{d}|{h}" for d in range(6) for h in ("15:00", "17:00", "19:00")] + \
            [f"{d}|{h}" for d in (5,) for h in ("08:00", "10:00")]
    scheduling.set_grid(t, _form(slots=slots))
    profiles.decide_verification(admin, t.id, "approved", "Justificatifs vérifiés (démonstration).")
    return t


def seed_demo(require_password=False):
    """``require_password`` : au démarrage automatique (SEED_DEMO), le mot de passe doit venir de DEMO_PASSWORD —
    un mot de passe généré ne serait visible nulle part, et l'écrire dans les journaux serait une fuite."""
    if current_app.config.get("ENV") == "production":
        raise DomainError("Données de démonstration interdites en production.")
    if Session.scalar(select(User.id).where(User.email == f"parent@{DOMAIN}")):
        return "Données de démonstration déjà présentes."
    password = os.getenv("DEMO_PASSWORD") or ""
    if not password:
        if require_password:
            return "SEED_DEMO ignoré : définissez DEMO_PASSWORD (8 caractères ou plus, lettres et chiffres)."
        password = "Demo-" + secrets.token_urlsafe(9) + "7"

    from .services import assessments, courses, institutions, learners, payments
    admin = User(email=f"admin@{DOMAIN}", pseudo="admin-demo", password_hash=generate_password_hash(password),
                 role="", state="active", first_name="Awa", last_name="Diop", email_verified_at=utcnow())
    Session.add(admin)
    Session.flush()
    Session.add(RoleAssignment(user_id=admin.id, role="admin"))
    Session.flush()

    t1 = _tutor(admin, f"moussa@{DOMAIN}", password, "Moussa", "Ndiaye", "math", ["pc"],
                "Professeur de mathématiques et de physique-chimie au collège et au lycée depuis six ans. "
                "Préparation au BFEM et au baccalauréat, méthode progressive et beaucoup d'exercices corrigés.")
    t2 = _tutor(admin, f"fatou@{DOMAIN}", password, "Fatou", "Sarr", "francais", ["anglais", "hg"],
                "Professeure de français et d'anglais : expression écrite, grammaire, commentaire de texte et "
                "préparation aux examens, en ligne ou à domicile dans la région de Dakar.")

    parent = _account(f"parent@{DOMAIN}", "parent", password, "Mariama", "Ba", phone="781234567")
    child = learners.add_child(parent, _form(first_name="Ibrahima", last_name="Ba", birth_year=utcnow().year - 15,
                                             class_code="3e", needs=["math", "pc"], goal="examen",
                                             need_note="Difficultés en géométrie", same_locality="1",
                                             needs_visible="1", guardian_consent="1"), "seed")
    adult = _account(f"eleve@{DOMAIN}", "learner", password, "Khady", "Fall", birth_year=utcnow().year - 19,
                     class_code="tle", series="", needs=["francais", "philosophie"], goal="examen")

    # Cours individuel en ligne : demande → acceptation → paiement de démonstration (webhook signé).
    start = (utcnow() + timedelta(days=2)).date().isoformat()
    e = courses.request_private(parent, t1.id, _form(learner_id=child.id, formula_code="online", subject="math",
                                                     days=[0, 2, 4], time="18:00", start_date=start, weeks=4,
                                                     objective="Réussir le BFEM", idempotency_key=secrets.token_hex(8)))
    courses.answer_request(t1, e.id, True)
    if "sandbox" in payments.available_methods():
        pay = payments.start_for_enrollment(parent, e.id, _form(method="sandbox", weeks=2,
                                                                idempotency_key=secrets.token_hex(8)))
        payments.sandbox_decide(parent, pay.reference, "ok")
    # Demande en attente pour l'enseignante de français.
    courses.request_private(adult, t2.id, _form(formula_code="online", subject="francais", days=[1, 3, 5],
                                                time="15:00", start_date=start, weeks=8,
                                                idempotency_key=secrets.token_hex(8)))

    courses.save_group(t1, _form(formula_code="group", name="Maths 3e — objectif BFEM", subject="math",
                                 class_code="3e", days=[1, 3], time="17:00", mode="online"))

    owner = _account(f"ecole@{DOMAIN}", "institution", password, "Cheikh", "Sy", institution_name="Cours Excellence Plateau")
    ins = institutions.mine(owner)[0]
    institutions.decide(admin, ins.id, "active", "")
    member = institutions.invite_member(owner, ins.id, t1.email, "teacher", "")
    institutions.answer_invitation(t1, member.id, True)
    o = institutions.save_offering(owner, _form(title="Stage intensif BFEM — mathématiques", kind="exam_prep",
                                                subject="math", class_code="3e", days=[5], time="09:00", minutes=120,
                                                capacity=20, price=30000, mode="inperson", place="Dakar Plateau", tutor_id=t1.id,
                                                start_date=(utcnow() + timedelta(days=9)).date().isoformat(),
                                                end_date=(utcnow() + timedelta(days=40)).date().isoformat(),
                                                description="Quatre samedis de révisions et d'épreuves blanches."))
    institutions.set_offering_status(owner, o.id, "published")

    a = assessments.save(t1, _form(title="Théorème de Pythagore", kind="periodic", subject="math", class_code="3e",
                                   time_limit_min=20, instructions="Réponds sans calculatrice."))
    assessments.add_question(t1, a.id, _form(qtype="mcq", prompt="Dans un triangle rectangle d'hypoténuse 5 et de "
                                             "côté 3, l'autre côté mesure :", options=["2", "4", "8"], correct=[1],
                                             points=2))
    assessments.add_question(t1, a.id, _form(qtype="numeric", prompt="Calcule 6² + 8².", value=100, tolerance=0,
                                             points=1))
    assessments.add_question(t1, a.id, _form(qtype="essay", prompt="Explique quand utiliser la réciproque du "
                                             "théorème.", guide="Vérifier qu'un triangle est rectangle.", points=2))
    assessments.publish(t1, a.id)
    assessments.assign(t1, a.id, [child.id], due_days=7)

    Session.flush()
    return (f"Comptes de démonstration créés (@{DOMAIN} : admin, moussa, fatou, parent, eleve, ecole). "
            f"Mot de passe : {password}")
