# daaradji — démarrage local (reconstruction)

> ⚠️ **Configuration déduite de l'arborescence.** Les fichiers source étaient
> absents. Les noms de modules, collections ArangoDB, buckets SeaweedFS et
> topics Kafka restent à confirmer.

## Ce que le projet contient

- `layers/bootstrap/` : bootstrap cœur (config, factory, init_bootstrap)
- `layers/flask_app/` : application Flask
- `layers/processing/` : worker de traitement
- `storage/airflow/`, `storage/grafana/`, `storage/promtheus/` : outils

## Bases de données

| Service | Rôle | Port hôte |
|---|---|---|
| PostgreSQL | transactions et données relationnelles | `5436` |
| ArangoDB | graphe métier (collections + arêtes) | `8533` |
| SeaweedFS (S3) | images, documents, médias | `8337` |
| Application | API / interface web | `8004` |

## Fichiers ajoutés

```
Daaradji/
├── docker-compose.yml          # PostgreSQL + ArangoDB + SeaweedFS + application
├── dockerfiles/
│   └── Dockerfile              # image Python 3.12, requirements/prod.txt
├── requirements/
│   ├── base.txt                # socle commun (SQLAlchemy, Arango, boto3, Kafka, ...)
│   └── prod.txt                # -r base.txt
├── .env.example
├── .dockerignore
├── seaweedfs-s3.json           # identifiants S3 de développement
└── README.md
```

## Démarrage

```bash
cd Daaradji
cp .env.example .env
docker compose up -d --build
```

Vérifications :

```bash
docker compose ps
curl http://localhost:8004/health
docker compose logs -f flask
```

Arrêt :

```bash
docker compose down          # conserve les volumes
docker compose down -v       # supprime les données locales
```

## Bootstrap

Le module `layers/bootstrap/` initialise, dans cet ordre :

1. attente de PostgreSQL, ArangoDB et SeaweedFS ;
2. migrations PostgreSQL (Alembic si `alembic.ini`, sinon scripts SQL) ;
3. base, collections et graphe ArangoDB ;
4. buckets SeaweedFS ;
5. topics Kafka ;
6. fabrique de sessions SQLAlchemy.

Le point d'entrée appelle `initialize()` au démarrage. En cas d'échec, le
démarrage reste tolérant sauf si `BOOTSTRAP_STRICT=true`.

## Hypothèses à confirmer

- Aucun broker Kafka n'est activé (pas d'indice fort dans l'arborescence).
- Le graphe ArangoDB `daaradji` est optionnel et reste une hypothèse.
- Airflow, Grafana et Prometheus ne sont pas démarrés par défaut.

## Identifiants de développement

- PostgreSQL : `cons` / `cons` ; SeaweedFS : `cons` / `cons-secret`.
- Ces valeurs sont dupliquées dans `docker-compose.yml`, `.env.example` et
  `seaweedfs-s3.json` : les modifier ensemble.
- Si `POSTGRES_PASSWORD` change, mettre aussi `POSTGRES_DSN` à jour.

## État attendu aujourd'hui

- PostgreSQL, ArangoDB, SeaweedFS démarrent.
- L'application et le worker démarrent avec un point d'entrée **placeholder**
  (`/health` seulement).
- Les collections, buckets et topics réels ne seront créés qu'après
  confirmation des noms et raccordement du vrai code métier.
