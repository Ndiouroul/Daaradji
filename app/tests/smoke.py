"""Test de bout en bout DARRAJII-XAMXAM : données de démonstration, connexion de chaque profil, rendu de toutes les
pages, parcours POST (réservation, groupe, programme, paiement de démonstration, messagerie, évaluations,
établissement, administration) et classe virtuelle (dessin, chat filtré, permissions, signalisation WebRTC).

    python tests/smoke.py                                  # SQLite dans un dossier temporaire
    SMOKE_DB=postgresql+psycopg://… SMOKE_ACC_DB=… python tests/smoke.py
"""
import os, re, sys, tempfile, traceback
WORK = os.environ.get("SMOKE_DIR") or tempfile.mkdtemp(prefix="darrajii-smoke-")
os.environ.setdefault("DEMO_PASSWORD", "Demo-pass-2026")
DB = os.environ.get("SMOKE_DB") or "sqlite:///" + os.path.join(WORK, "smoke.sqlite3")
if DB.startswith("sqlite") and os.path.exists(os.path.join(WORK, "smoke.sqlite3")):
    os.remove(os.path.join(WORK, "smoke.sqlite3"))
from daaradji import create_app
from daaradji.db import Session
app = create_app(DATABASE_URL=DB, ACCOUNTING_DATABASE_URL=os.environ.get("SMOKE_ACC_DB", DB), STORAGE_PATH=os.path.join(WORK, "storage"), SECRET_KEY="x" * 40,
                 WTF_CSRF_ENABLED=False, PAYMENTS_SANDBOX=True, RATELIMIT_ENABLED=False)
from sqlalchemy import select
from daaradji import models as M
with app.app_context():
    from daaradji.seed import seed_demo
    try:
        print(seed_demo()); Session.commit()
    except Exception:
        traceback.print_exc(); sys.exit(1)
    ids = {}
    ids["enr"] = Session.scalars(select(M.Enrollment.id).join(M.User, M.User.id == M.Enrollment.payer_id).where(M.User.email == "parent@demo.darrajii.sn")).all()
    ids["les"] = Session.scalars(select(M.Lesson.id).join(M.User, M.User.id == M.Lesson.tutor_id).where(M.User.email == "moussa@demo.darrajii.sn")).all()
    ids["pay"] = Session.scalars(select(M.Payment.reference)).all()
    ids["grp"] = Session.scalars(select(M.TutorGroup.id)).all()
    ids["off"] = Session.scalars(select(M.Offering.id)).all()
    ids["ins"] = Session.scalars(select(M.Institution.slug)).all()
    ids["lrn"] = Session.scalars(select(M.Learner.id).where(M.Learner.guardian_id.is_not(None))).all()
    ids["tut2"] = Session.scalar(select(M.User.id).where(M.User.email == "fatou@demo.darrajii.sn"))
    ids["tut1"] = Session.scalar(select(M.User.id).where(M.User.email == "moussa@demo.darrajii.sn"))
    ids["asm"] = Session.scalars(select(M.Assessment.id)).all()
    ids["asg"] = Session.scalars(select(M.AssessmentAssignment.id)).all()
    ids["tut"] = [u.id for u in Session.scalars(select(M.User).where(M.User.role == "tutor"))]
    ids["vrq"] = Session.scalars(select(M.ValidationRequest.id)).all()
    ids["crn"] = Session.scalars(select(M.CurriculumNode.id).limit(3)).all()
    Session.remove()

errors = []
def check(c, who, url, method="get", data=None, ok=(200, 302)):
    try:
        r = getattr(c, method)(url, data=data)
    except Exception as exc:
        errors.append((who, url, repr(exc)[:300])); traceback.print_exc(limit=4); return None
    if r.status_code not in ok:
        body = r.get_data(as_text=True)
        m = re.search(r'class="alert[^"]*"[^>]*>([^<]+)', body)
        errors.append((who, url, r.status_code, (m.group(1) if m else body[:200]).strip()))
    return r

def login(email):
    c = app.test_client()
    r = c.post("/connexion", data={"identifier": email, "password": os.environ["DEMO_PASSWORD"]})
    assert r.status_code == 302, (email, r.status_code, r.get_data(as_text=True)[:500])
    return c

def first(k): return ids[k][0] if ids[k] else "none"

PUBLIC = ["/", "/?site=1", "/tarifs", "/enseignants", "/enseignants?subject=math", "/enseignants/annuaire",
          f"/enseignants/{first('tut')}", "/groupes", "/etablissements", f"/etablissements/{first('ins')}",
          f"/programmes/{first('off')}", "/ressources", "/pages/presentation", "/contact", "/donnees/localites?region=Dakar",
          "/donnees/classes", "/manifest.webmanifest", "/sw.js", "/robots.txt", "/hors-ligne", "/sante",
          "/connexion", "/inscription", "/mot-de-passe/oublie"]
anon = app.test_client()
for u in PUBLIC: check(anon, "anon", u)

FAMILY = ["/espace", "/espace/enfants", f"/espace/apprenants/{ids['lrn'][0]}", "/espace/cours", "/espace/cours?semaine=1",
          f"/espace/cours/{first('enr')}", f"/espace/seances/{first('les')}", f"/espace/cours/{first('enr')}/payer",
          "/espace/paiements", f"/paiement/{first('pay')}/retour", f"/paiement/{first('pay')}/recu",
          "/espace/evaluations", "/espace/progres", "/messages", "/messages?archives=1", "/assistant", "/espace/invitations",
          "/espace/annonces", "/favoris", "/compte/profil", "/compte/securite",
          "/compte/notifications", "/compte/donnees.json", f"/enseignants/{first('tut')}"]
c = login("parent@demo.darrajii.sn")
for u in FAMILY: check(c, "parent", u)
check(c, "parent", "/assistant", "post", {"content": "Comment réviser le théorème de Pythagore ?"})
check(c, "parent", "/assistant")
r = check(c, "parent", f"/espace/evaluations/{first('asg')}/commencer", "post", {})
if r is not None and r.status_code == 302:
    loc = r.headers["Location"]; check(c, "parent", loc)
    check(c, "parent", loc, "post", {"action": "submit"}); check(c, "parent", loc + "/resultat")
check(c, "parent", f"/espace/seances/{first('les')}", "get")
check(c, "parent", f"/classe/{first('les')}")

from datetime import date, timedelta
import re as _re0
start = (date.today() + timedelta(days=3)).isoformat()
# réservation en personne (adresse requise) avec l'enseignante de français
r = check(c, "parent", f"/espace/reserver/{ids['tut2']}", "post", {"learner_id": ids["lrn"][0], "formula_code": "inperson",
          "subject": "francais", "days": ["0", "2", "4"], "time": "16:30", "start_date": start, "weeks": "4",
          "address": "Rue 10, Plateau", "idempotency_key": "smoke-1"})
if r is not None: print("réservation →", r.status_code, r.headers.get("Location"))
check(c, "parent", "/espace/cours")
r = check(c, "parent", f"/espace/groupes/{first('grp')}/rejoindre", "post", {"learner_id": ids["lrn"][0], "weeks": "4", "idempotency_key": "smoke-2"})
if r is not None: print("groupe →", r.status_code, r.headers.get("Location"))
r = check(c, "parent", f"/espace/programmes/{first('off')}/inscrire", "post", {"learner_id": ids["lrn"][0], "idempotency_key": "smoke-3"})
if r is not None: print("programme →", r.status_code, r.headers.get("Location"), _re0.findall(r'class="alert[^"]*"[^>]*>([^<]+)', c.get("/espace").get_data(as_text=True)))
r = check(c, "parent", "/messages/nouveau", "post", {"context_type": "tutor", "context_id": ids["tut1"], "content": "Bonjour, merci pour le cours."})
if r is not None: print("message →", r.status_code, r.headers.get("Location"), _re0.findall(r'class="alert[^"]*"[^>]*>([^<]+)', c.get("/espace").get_data(as_text=True))); check(c, "parent", r.headers.get("Location", "/messages"))
r = check(c, "parent", f"/espace/cours/{first('enr')}/payer", "post", {"method": "sandbox", "weeks": "1", "idempotency_key": "smoke-4"})
if r is not None:
    loc = r.headers.get("Location", ""); print("paiement →", loc); check(c, "parent", loc)
    if loc.endswith("/demo"): rr = check(c, "parent", loc, "post", {"outcome": "ok"}); check(c, "parent", rr.headers.get("Location", "/espace") if rr is not None else "/espace")
check(c, "parent", "/espace/paiements")
check(c, "parent", "/favoris", "post", {"target_type": "tutor", "target_id": ids["tut1"]}); check(c, "parent", "/favoris")
check(c, "parent", "/espace/enfants", "post", {"first_name": "Aïda", "last_name": "Ba", "birth_year": "2016", "class_code": "cm1", "same_locality": "1", "guardian_consent": "1"})
check(c, "parent", "/signaler", "post", {"target_type": "profile", "target_id": ids["tut2"], "reason": "other", "description": "test", "next": "/espace"})

c = login("eleve@demo.darrajii.sn")
for u in ["/espace", "/espace/cours", "/espace/progres", "/espace/evaluations", "/assistant"]: check(c, "eleve", u)

TUTOR = ["/enseignant/", "/enseignant/verification", "/enseignant/disponibilites", "/enseignant/groupes",
         f"/enseignant/groupes?modifier={first('grp')}", f"/enseignant/groupes/{first('grp')}", "/enseignant/demandes",
         "/enseignant/besoins", f"/enseignant/seances/{first('les')}", "/enseignant/seances", "/enseignant/evaluations",
         f"/enseignant/evaluations/{first('asm')}", "/enseignant/parcours", "/enseignant/ressources", "/enseignant/revenus",
         "/enseignant/abonnement", "/enseignant/statistiques", "/enseignant/etablissements", "/comptabilite",
         "/espace/cours", f"/espace/cours/{first('enr')}", "/messages", f"/classe/{first('les')}",
         f"/classe/{first('les')}/etat"]
c = login("moussa@demo.darrajii.sn")
for u in TUTOR: check(c, "tutor", u)
check(c, "tutor", "/enseignant/evaluations", "post", {"action": "ai_draft", "subject": "math", "class_code": "3e", "count": "3"})
check(c, "tutor", "/enseignant/parcours", "post", {"learner_id": ids["lrn"][0], "title": "Objectif BFEM", "general_objective": "x"})
check(c, "tutor", "/enseignant/parcours")
check(c, "tutor", "/enseignant/disponibilites", "post", {"slots": ["0|15:00", "1|17:00", "2|19:00", "5|08:00"]})
check(c, "tutor", "/enseignant/evaluations", "post", {"title": "Fractions", "kind": "periodic", "subject": "math", "class_code": "4e"})
check(c, "tutor", "/enseignant/ressources", "post", {"title": "Fiche Thalès", "kind": "sheet", "visibility": "public", "subject": "math"})
check(c, "tutor", "/enseignant/ressources")
check(c, "tutor", "/enseignant/etablissements")
c2 = login("fatou@demo.darrajii.sn")
for u in ["/enseignant/", "/enseignant/demandes", "/enseignant/groupes"]: check(c2, "fatou", u)
import re as _re
body = c2.get("/enseignant/demandes").get_data(as_text=True)
for eid in set(_re.findall(r'name="enrollment_id" value="([^"]+)"', body)):
    check(c2, "fatou", "/enseignant/demandes", "post", {"enrollment_id": eid, "decision": "accept"})
check(c2, "fatou", "/enseignant/demandes"); check(c2, "fatou", "/enseignant/")
# politique de transport : adresse masquée à l'enseignante tant que rien n'est payé
with app.app_context():
    _eid = Session.scalar(select(M.Enrollment.id).where(M.Enrollment.address == "Rue 10, Plateau")); Session.remove()
_b = c2.get(f"/espace/cours/{_eid}").get_data(as_text=True)
if "Rue 10" in _b or "Adresse communiquée après le paiement" not in _b:
    errors.append(("fatou", "adresse visible avant paiement", _eid))
_bp = login("parent@demo.darrajii.sn").get(f"/espace/cours/{_eid}").get_data(as_text=True)
if "Rue 10" not in _bp:
    errors.append(("parent", "adresse absente pour la famille", _eid))
check(c2, "fatou", "/enseignant/groupes", "post", {"formula_code": "group", "name": "Anglais 2nde", "subject": "anglais", "class_code": "2nde", "days": ["1", "3"], "time": "17:00", "mode": "inperson", "commune": "Dakar Plateau", "place": "Salle 2"})

c = login("ecole@demo.darrajii.sn")
check(c, "ecole", "/etablissement/recrutement", "post", {"action": "post", "title": "Professeur de maths", "description": "Classes de 3e", "subjects": ["math"]})
check(c, "ecole", "/etablissement/annonces", "post", {"title": "Rentrée", "body": "Début des cours samedi."})
check(c, "ecole", "/etablissement/personnel", "post", {"action": "invite", "email": "moussa@demo.darrajii.sn", "role": "teacher"})
check(c, "ecole", "/comptabilite", "post", {"kind": "expense", "category": "transport", "label": "Taxi", "amount": "2000", "method": "cash", "scope_id": "", "idem": "smoke-x"})
for u in ["/etablissement/", "/etablissement/fiche", "/etablissement/personnel", "/etablissement/programmes",
          f"/etablissement/programmes?modifier={first('off')}", "/etablissement/inscriptions", "/etablissement/recrutement",
          "/etablissement/annonces", "/etablissement/ressources", "/comptabilite"]: check(c, "ecole", u)

c = login("admin@demo.darrajii.sn")
ADMIN = ["/admin/", "/admin/verifications", f"/admin/verifications?u={first('tut')}", "/admin/validations",
         "/admin/etablissements", "/admin/moderation"] + [f"/admin/moderation?tab={t}" for t in ("incidents", "reviews", "disputes", "restrictions")] + \
        ["/admin/comptes", "/admin/comptes?q=demo", "/admin/equipe", "/admin/finance"] + [f"/admin/finance?tab={t}" for t in ("transfers", "refunds", "payouts")] + \
        ["/admin/comptabilite", "/admin/tarifs", "/admin/referentiels", "/admin/referentiels?kind=series", "/admin/programme",
         f"/admin/programme?node={first('crn')}", "/admin/pages", "/admin/pages?slug=fonctionnement", "/admin/parametres",
         "/admin/contacts", "/admin/audit", "/admin/observabilite", "/admin/exports/enseignants.csv"]
if ids["vrq"]: ADMIN.append(f"/admin/validations/{ids['vrq'][0]}")
for u in ADMIN: check(c, "admin", u)
check(c, "admin", "/admin/pages", "post", {"slug": "presentation", "title": "Présentation", "body": "Texte mis à jour."})
check(c, "admin", "/admin/programme", "post", {"action": "draft", "note": "révision"}); check(c, "admin", "/admin/programme")
check(c, "admin", "/admin/finance?tab=payments"); check(c, "admin", "/admin/moderation")
ct = login("moussa@demo.darrajii.sn")
for u in ["/espace/invitations", "/enseignant/etablissements"]: check(ct, "tutor", u)


# ---------------------------------------------------------------- classe virtuelle : séance avancée à maintenant
import json as _json
from datetime import datetime as _dt
with app.app_context():
    from daaradji.utils import utcnow
    les = Session.get(M.Lesson, ids["les"][0])
    les.start_at = utcnow() - timedelta(minutes=5); les.end_at = les.start_at + timedelta(minutes=90)
    les.status = "confirmed"; Session.commit(); Session.remove()
ct = login("moussa@demo.darrajii.sn"); cp = login("parent@demo.darrajii.sn")
lid = ids["les"][0]
check(ct, "tutor", f"/enseignant/seances/{lid}", "post", {"action": "start"})
check(ct, "tutor", f"/classe/{lid}")
J = {"Content-Type": "application/json", "Accept": "application/json"}
def jpost(cl, who, path, body):
    r = cl.post(path, data=_json.dumps(body), headers=J)
    if r.status_code != 200: errors.append((who, path, r.status_code, r.get_data(as_text=True)[:200]))
    return r.get_json(silent=True)
print("dessin", jpost(ct, "tutor", f"/classe/{lid}/dessin", {"page": 1, "ops": [{"tool": "pen", "color": "#ff0000", "width": 3, "id": "a1", "points": [[1, 2], [30, 40]]}, {"tool": "text", "x": 10, "y": 10, "text": "x²", "size": 20, "id": "a2"}]}))
print("page", jpost(ct, "tutor", f"/classe/{lid}/page", {"title": "Exercice"}))
print("chat", jpost(ct, "tutor", f"/classe/{lid}/chat", {"content": "Bonjour à tous"}))
st = ct.get(f"/classe/{lid}/etat?op=0&msg=0&sig=0", headers={"Accept": "application/json"}).get_json()
print("état", st["live"], len(st["ops"]), len(st["messages"]), len(st["pages"]), [p["name"] for p in st["participants"]])
check(cp, "parent", f"/classe/{lid}")
st2 = cp.get(f"/classe/{lid}/etat", headers={"Accept": "application/json"}).get_json()
print("parent état", st2["live"], st2["role"], st2["can_draw"])
r = cp.post(f"/classe/{lid}/dessin", data=_json.dumps({"page": 1, "ops": [{"tool": "pen", "points": [[1, 1]]}]}), headers=J)
print("dessin sans crayon →", r.status_code, (r.get_json(silent=True) or {}).get("message"))
r = cp.post(f"/classe/{lid}/chat", data=_json.dumps({"content": "appelle-moi au 77 123 45 67"}), headers=J)
print("coordonnées dans le chat →", r.status_code, (r.get_json(silent=True) or {}).get("message"))
uid_parent = [p["id"] for p in st["participants"] if p["role"] != "host"] or [st2["me"]]
print("signal", jpost(cp, "parent", f"/classe/{lid}/signal", {"to": st["me"], "kind": "offer", "payload": {"type": "offer", "sdp": "v=0", "evil": {"x": 1}}}))
st3 = ct.get(f"/classe/{lid}/etat?op=0&msg=0&sig=0", headers={"Accept": "application/json"}).get_json()
print("signaux reçus", st3["signals"])
print("permission", jpost(ct, "tutor", f"/classe/{lid}/permission", {"user_id": st2["me"], "key": "can_draw", "value": True}))
r = cp.post(f"/classe/{lid}/dessin", data=_json.dumps({"page": 1, "ops": [{"tool": "pen", "points": [[1, 1]]}]}), headers=J)
print("dessin avec crayon →", r.status_code)
r = ct.get(f"/classe/{lid}/ice", headers={"Accept": "application/json"}); print("ice", r.status_code, r.get_json())
check(ct, "tutor", f"/enseignant/seances/{lid}", "post", {"action": "report", "summary": "Pythagore : démonstration et exercices", "homework": "Ex 3 p 42"})
r = ct.get(f"/classe/{lid}"); print("CSP", r.headers.get("Content-Security-Policy", "")[:300]); print("Permissions-Policy", r.headers.get("Permissions-Policy"))
print(f"\n{len(errors)} erreur(s) au total")
for e in errors: print(" -", e)
sys.exit(1 if errors else 0)
