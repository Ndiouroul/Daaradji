"""Point d'entrée WSGI Daaradji (reconstruction avec données réelles)."""
from __future__ import annotations

import logging
import os

from flask import Flask, jsonify, render_template

from layers.bootstrap.config.settings import Settings
from layers.bootstrap.init_bootstrap.init import initialize

logger = logging.getLogger(__name__)


def create_app() -> Flask:
    settings = Settings.from_env()
    try:
        initialize(settings)
    except Exception as exc:  # noqa: BLE001 - démarrage tolérant
        logger.warning("Bootstrap incomplet : %s", exc)
        if os.getenv("BOOTSTRAP_STRICT", "false").lower() == "true":
            raise

    app = Flask(__name__,
                template_folder="../../templates",
                static_folder="../../static")

    @app.get("/health")
    def health() -> tuple[dict, int]:
        return {"status": "ok", "project": settings.project, "placeholder": False}, 200

    @app.get("/")
    def index() -> tuple[str, int]:
        return render_template("index.html", project=settings.project)

    @app.get("/api/v1/entites")
    def list_entites() -> tuple[dict, int]:
        """Liste des entités depuis ArangoDB."""
        try:
            from arango import ArangoClient
            client = ArangoClient(hosts=settings.arango.url)
            db = client.db(
                settings.arango.database,
                username=settings.arango.username,
                password=settings.arango.password
            )
            collection = db.collection("entites")
            documents = list(collection)
            return {"entites": documents, "count": len(documents)}, 200
        except Exception as e:
            logger.warning("Impossible de récupérer les entités: %s", e)
            return {"entites": [], "count": 0, "error": str(e)}, 200

    @app.get("/api/v1/buckets")
    def list_buckets() -> tuple[dict, int]:
        """Informations sur les buckets SeaweedFS."""
        try:
            from containers.bootstrap.factory.clients import create_seaweed_client
            s3 = create_seaweed_client(settings)
            buckets = [{"name": b["Name"], "size": b.get("Meta", {}).get("x-amz-size", 0)} 
                      for b in s3.list_buckets()["Buckets"]]
            return {"buckets": buckets}, 200
        except Exception as e:
            logger.warning("Impossible de récupérer les buckets: %s", e)
            return {"buckets": [], "error": str(e)}, 200

    return app


app = create_app()