"""Fixtures pytest de DARRAJII-XAMXAM (les parcours métier complets restent dans tests/smoke.py)."""
import os

import pytest

from daaradji import create_app
from daaradji.db import Session


@pytest.fixture
def app(tmp_path):
    os.environ["STORAGE_BACKEND"] = "local"
    from daaradji.services import accounting_client
    accounting_client._local_ready["url"] = None
    app = create_app(TESTING=True, SECRET_KEY="t" * 40, WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False,
                     DATABASE_URL=f"sqlite:///{tmp_path}/ops.sqlite3", ACCOUNTING_URL="",
                     ACCOUNTING_DATABASE_URL=f"sqlite:///{tmp_path}/acc.sqlite3",
                     STORAGE_PATH=str(tmp_path / "storage"), SERVICE_TOKEN="s" * 40, REDIS_URL="",
                     PAYMENTS_SANDBOX=True, YGPU_ENABLED=False, KAFKA_BROKERS="")
    with app.app_context():
        yield app
        Session.remove()


@pytest.fixture
def client(app):
    return app.test_client()
