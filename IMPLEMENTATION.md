# DARRAJII-XAMXAM (Daaradji) — état de l'implémentation

Réécriture complète du cahier des charges `README.md` sur l'architecture commune Cons (Flask 3,
SQLAlchemy 2, PostgreSQL, service comptable indépendant). L'interface suit la maquette
`darrajii-xamxam 3.html` (palette, parcours, sélecteurs de classe, de matières et de jours, cartes
d'enseignants, calendrier), complétée par le README. Le nom affiché est **DARRAJII-XAMXAM Education Center**.
Le code est dans `app/`.

L'ancien prototype (`layers/`, `storage/`, `templates/` et `static/` à la racine, `dockerfiles/Dockerfile`,
`Dockerfile.bootstrap`, `Dockerfile.flask`, `Dockerfile.processing`, et les `requirements/*.txt` autres que
`app.txt`) n'est plus utilisé. Il est conservé avec son compose dans `docker-compose.legacy.yml` (projet
compose `daaradji`) jusqu'à son archivage.

## Démarrage

```bash
# Les secrets DX_* sont déjà générés dans .env (sinon : cp .env.example .env et les remplir)
docker compose -p daaradji stop daaradji_api   # l'ancienne API occupe le port 5005
docker compose up -d --build                    # projet compose « darrajii », distinct de l'ancien « daaradji »
# Application : http://127.0.0.1:${DX_APP_PORT:-5005}
# Placez-la derrière un reverse proxy HTTPS : la caméra et le micro de la classe virtuelle exigent HTTPS.

docker compose --profile turn up -d     # coturn (+ DX_STUN_URLS / DX_TURN_URLS) : classe virtuelle hors réseau local
docker compose --profile events up -d   # Redpanda (+ DX_KAFKA_BROKERS=redpanda:9092)
docker compose --profile graph up -d    # ArangoDB (+ DX_ARANGO_URL=http://arango:8529) : graphe pédagogique
docker compose --profile s3 up -d       # SeaweedFS (DX_STORAGE_BACKEND=s3, seaweedfs-s3.local.json)
```

### Données de démonstration (hors production)

Deux façons de les charger :
- au premier démarrage, avec `SEED_DEMO=true` **et** `DEMO_PASSWORD` ;
- à tout moment, avec `docker compose run --rm web flask --app wsgi:app daaradji seed`.

Comptes créés (`@demo.darrajii.sn`) :

| Compte | Rôle |
|---|---|
| `admin` | administration |
| `moussa` | enseignant de maths et de physique-chimie, vérifié |
| `fatou` | enseignante de français et d'anglais, vérifiée |
| `parent` | parent de Ibrahima, en 3e |
| `eleve` | apprenante majeure, en Terminale |
| `ecole` | établissement |

La démo contient un cours payé avec le paiement de démonstration, une demande en attente, un groupe, un stage
BFEM publié et une évaluation assignée.

### Services de la pile

| Service | Rôle |
|---|---|
| `bootstrap` | crée les schémas, les paramètres versionnés, les référentiels et le compte de direction (`ADMIN_*`), ainsi que le rôle `daaradji_outbox_reader` |
| `web` | application (gunicorn) |
| `worker` | tâches planifiées |
| `accounting` | API comptable interne |
| `accounting-worker` | consomme l'outbox |
| `postgres` | base opérationnelle |
| `accounting-db` | base comptable |
| `redis` | cache et limites de débit |

Durcissement :
- conteneurs en lecture seule, `cap_drop: ALL`, `no-new-privileges` ;
- bases sur des réseaux internes, sans port publié ;
- `web` lié à 127.0.0.1 uniquement ;
- les services comptables ne reçoivent que leurs propres variables.

La pile utilise ses propres secrets `DX_*`. Les valeurs historiques du `.env` (`SECRET_KEY`, `POSTGRES_*` en
`cons`/`cons`, `ARANGO_*`, `SEAWEED_*`) ne sont jamais reprises.

## Couverture fonctionnelle

| README | Implémentation |
|---|---|
| §2.1–2.5 Comptes par rôle : apprenant, parent, enseignant, établissement, centre de formation. Formulaire d'inscription unique qui s'adapte au rôle, vérification de l'email, mot de passe oublié | `services/identity.py`, `profiles.py`, `web/auth.py`, `templates/auth/signup.html` |
| §8.3 Mineurs : invitation et consentement du responsable légal, contrôle parental (messagerie, chat de classe), retrait du consentement, prénom + initiale pour les tiers | `learners.py`, `/responsable/<jeton>`, `/espace/apprenants/<id>` |
| §3.1–3.8 Cycles du préscolaire aux langues, classes, séries du lycée, examens (CFEE, BFEM, Bac…). Référentiel pédagogique versionné : brouillon, prérequis, publication | `curriculum.py`, `/admin/programme`, `/donnees/classes` |
| §4.1 Recherche d'enseignants : matière, niveau, localité, zones de déplacement, formule, note. Annuaire. Demandes des élèves visibles des enseignants de la zone | `search.py`, `/enseignants`, `/enseignant/besoins` |
| §4.2 Cours individuels en ligne ou en personne, groupes de 5 élèves au plus, programmes d'établissement. Disponibilités, détection des conflits, demande puis acceptation sous 48 h | `courses.py`, `scheduling.py`, `/espace/reserver`, `/enseignant/demandes`, `/enseignant/groupes`, `/enseignant/disponibilites` |
| §4.3 Évaluation initiale (questionnaire de positionnement tiré du programme) | `assessments.py` (diagnostic), `/espace/apprenants/<id>` |
| §4.4 Parcours personnalisés : objectifs, étapes, versions, suggestions à partir des résultats | `paths.py`, `/enseignant/parcours`, `/espace/parcours/<id>` |
| §4.5 Séances : calendrier hebdomadaire, annulation ou report (24 h), présence, compte rendu, contestation, rappels | `lessons.py`, `/espace/cours`, `/espace/seances/<id>`, `/enseignant/seances/<id>` |
| §4.6 Classe virtuelle : tableau partagé (stylo, surligneur, formes, texte, formule, gomme, pages, PDF converti en pages), chat filtré, quiz en direct, permissions de l'enseignant, audio, vidéo et partage d'écran en WebRTC (TURN éphémère), aucun enregistrement | `classroom.py`, `web/classroom.py`, `static/js/classroom.js` |
| §4.7 Ressources : PDF, fiches, exercices, corrigés, annales, vidéo, audio. Visibilité publique, inscrits, groupe, mes élèves ou programme | `resources.py`, `/ressources`, `/enseignant/ressources` |
| §5 Évaluations : QCM, réponses multiples, réponse courte, numérique, dictée, rédaction, compréhension. Chronomètre avec rendu automatique, correction automatique et manuelle, maîtrise par compétence, progression | `assessments.py`, `/espace/evaluations`, `/espace/progres`, `/enseignant/copies/<id>` |
| §6 Messagerie contextuelle : coordonnées masquées tant qu'aucune inscription n'est confirmée (et toujours avec un mineur), blocage, archives. Notifications | `messaging.py`, `/messages` |
| §7.1–7.2 Paiements : Wave, Orange Money, Free Money, carte (PayTech), virement confirmé à la main, opérateur de démonstration signé. Montant toujours recalculé par le serveur, idempotence, reçus | `payments.py`, `/espace/cours/<id>/payer`, `/paiement/<ref>/…`, webhooks `/api/v1/payments/webhooks/*` |
| §7.3 Commissions par formule : grille administrable et versionnée, montants figés à l'inscription (voir ADR 0001) | `referentials.py`, `/admin/tarifs` |
| §7.4 Portefeuille : revenus « en attente » pendant le délai de contestation, puis disponibles ; retraits Wave, Orange Money ou Free Money validés par une autre personne que le demandeur ; remboursements | `payments.py`, `/enseignant/revenus`, `/admin/finance` |
| §7.5 Abonnements professionnels (Essentiel, Pro) | `payments.start_for_plan`, `/enseignant/abonnement` |
| §8.1 Vérification des enseignants : pièce d'identité, diplômes, expérience ; décision humaine ; documents privés purgés après le délai de conservation | `profiles.py`, `/enseignant/verification`, `/admin/verifications` |
| §8.2 Avis vérifiés (après des séances réalisées) et modération, signalements, incidents, restrictions de compte | `trust.py`, `/admin/moderation` |
| §9.5 Établissements et centres : fiche validée, personnel et rôles (administration, coordination, enseignant, finance), programmes payants, inscriptions, recrutement, annonces, ressources | `institutions.py`, `web/institution.py` |
| §9.6 Administration : tableau de bord, validations, comptes, équipe (moindre privilège), finance, comptabilité, tarifs, référentiels, programme, pages, paramètres versionnés, contacts, exports CSV (protégés contre l'injection de formules), audit, observabilité | `web/admin.py` |
| §10 Événements : outbox → service comptable, relais Kafka facultatif, graphe ArangoDB facultatif (sans données d'identité) | `common.emit`, `relay.py`, `graph.py`, `accounting/` |
| §12 API REST `/api/v1` : mêmes services et contrôles d'accès que le web, enveloppe unique | `web/api.py`, `docs/api/openapi.yaml` |
| §13 IA : assistant pédagogique qui explique sans faire les devoirs (programme, ressources, enseignants réels ; Y-GPU facultatif, réponses générées marquées « à vérifier », aucune donnée personnelle transmise) et brouillons d'exercices pour les enseignants | `assistant.py`, `ygpu.py`, `/assistant`, `/enseignant/evaluations` |
| §15 Interface : PWA hors ligne (fichiers statiques et page hors ligne uniquement), thème clair, sombre ou automatique, barre d'onglets mobile | `static/css/app.css`, `static/js/app.js`, `static/js/sw.js` |

## Exigences communes Cons

- **Comptabilité de type Y-Shops** (`accounting/`, `business.py`, `/comptabilite`, `/admin/comptabilite`) :
  - partie double, journal chaîné SHA-256, clôtures journalières signées HMAC, contre-passation, rapprochement, anomalies ;
  - paiements comptabilisés en avances des familles, commission reconnue à la séance réalisée, dette envers l'enseignant, retraits ;
  - enseignants et établissements tiennent aussi leur propre comptabilité de gestion (cours hors plateforme, fournitures, transport, charges).
- **GPU et gestion locale** : non applicable à Daaradji, conformément à la décision du projet.
  Y-GPU n'est utilisé que pour l'IA, de façon facultative, avec un moteur local de repli.

## Sécurité

- **Navigateur** :
  - CSP stricte : aucun script ni style en ligne, et aucun `innerHTML` ni `eval` dans le JavaScript ;
  - `form-action` limité à l'application et aux opérateurs de paiement ;
  - `Permissions-Policy` : caméra, micro et partage d'écran uniquement sous `/classe/` ;
  - `Cache-Control: no-store` sur les pages privées.
- **Sessions et formulaires** :
  - CSRF sur tous les formulaires et appels JSON (en-tête `X-CSRFToken`) ; l'API utilise des jetons Bearer hachés ;
  - redirections internes uniquement (`safe_next`, `_go`).
- **Accès aux données** : contrôle d'appartenance dans chaque service (copies, séances, inscriptions, groupes, programmes, médias par dossier).
- **Paiements et webhooks** : montants recalculés par le serveur, webhooks signés et horodatés, idempotence, verrous `FOR UPDATE`.
- **Classe virtuelle** :
  - champs de dessin et de signalisation WebRTC sur liste blanche, bornés en taille et en débit ;
  - coordonnées interdites dans le chat ;
  - le crayon et le micro sont accordés par l'enseignant.
- **Fichiers** : conversion PDF sans shell, avec limite de temps et de pages ; clés de stockage protégées contre la traversée de répertoire.
- **Données de démonstration** : refusées en production. Au démarrage automatique, le mot de passe doit venir de `DEMO_PASSWORD` et n'est jamais écrit dans les journaux.

## Vérifications

- `pyflakes` : aucun avertissement, hormis les imports volontaires d'enregistrement des modèles dans `db.py`.
- `tests/smoke.py` (SQLite et PostgreSQL 16) : 0 erreur. Le test couvre :
  - les données de démonstration et la connexion de chaque profil ;
  - le rendu de toutes les pages (public, famille, apprenant, enseignant, établissement, administration) ;
  - les parcours : réservation en personne avec adresse, groupe, programme, paiement de démonstration, messagerie, favoris, signalement, évaluation commencée puis rendue, réponse aux demandes, création de groupe, d'évaluation et de ressource, recrutement, annonce, invitation, comptabilité, pages, brouillon du programme ;
  - la classe virtuelle : dessin, pages, chat avec filtrage des coordonnées, refus du crayon, permission, signalisation nettoyée, ICE, compte rendu.
- `jobs.tick()` sur PostgreSQL :
  - les écritures comptables sont produites, avec 45 000 F d'avances pour 2 paiements de démonstration ;
  - l'intégrité du journal est vérifiée sans problème.
- Pile Docker isolée (`docker compose -p dxverify`, port 5095), supprimée avec `down -v` :
  - tous les services sont sains ;
  - les en-têtes de sécurité sont présents ;
  - la connexion réelle via gunicorn fonctionne et les pages privées sont en `no-store` ;
  - le worker comptable a consommé l'outbox avec le rôle en lecture seule ;
  - le compte de direction est créé.
- `node --check` passe sur `app.js`, `classroom.js` et `sw.js`.

## Reste à faire / limites

- **Déploiement** : la nouvelle pile n'est pas lancée sur le port 5005, qu'occupe l'ancienne `daaradji_api`. Les anciens conteneurs publient PostgreSQL (5436, `cons`/`cons`), ArangoDB (8533) et SeaweedFS sur toutes les interfaces : il faut les arrêter (`docker compose -f docker-compose.legacy.yml down`, volumes conservés).
- **Classe virtuelle** : le maillage pair à pair convient aux petits effectifs (individuel et groupes de 5). Au-delà, il faudrait un SFU.
- **Réseaux restrictifs** : sur les réseaux mobiles, il faut activer le profil `turn` avec l'adresse IP publique.
- **Paiements réels** : les clés Wave et PayTech de production restent à renseigner. Sans elles, seuls le virement et l'opérateur de démonstration (hors production) sont proposés.
