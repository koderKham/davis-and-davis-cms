"""Tests use a temporary SQLite file, or Postgres if TEST_DATABASE_URL names a database with "test" in it (it is wiped)."""
import os
import re

import pytest
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

from casefile import create_app
from casefile.db import commit, connect, insert, is_postgres, migrate
from casefile.util import utcnow

PASSWORD = "correct horse battery"


class Browser:
    """Test client that carries the CSRF token like a real form does."""

    def __init__(self, app):
        self.c = app.test_client()

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, data=None, follow=True, **kw):
        self.c.get("/login")
        with self.c.session_transaction() as s:
            token = s.get("csrf") or s.setdefault("csrf", "test-token")
        return self.c.post(url, data={"csrf": token, **(data or {})}, follow_redirects=follow, **kw)

    def login(self, email):
        r = self.post("/login", {"email": email, "password": PASSWORD})
        assert r.status_code == 200
        return self


def make_app(tmp_path, **config):
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        assert is_postgres(url) and "test" in url.rsplit("/", 1)[1], "TEST_DATABASE_URL must name a test database"
    app = create_app({"TESTING": True, "SECRET_KEY": "x" * 40, "DATA_KEY": Fernet.generate_key().decode(), "ON_HEROKU": False,
                      "DATABASE": url or str(tmp_path / "t.db"), "SESSION_COOKIE_SECURE": False, "FORCE_HTTPS": False,
                      "PUBLIC_URL": "http://localhost:5000", "REQUIRE_2FA": False, "MAIL_FROM": "app@example.com", "TIMEZONE": "UTC", **config})
    if url:
        with app.app_context():
            db = connect(url)
            db.execute("DROP SCHEMA public CASCADE")
            db.execute("CREATE SCHEMA public")
            db.commit()
            db.close()
            assert migrate() >= 1 and migrate() == 0
    return app


@pytest.fixture
def app(tmp_path):
    app = make_app(tmp_path)
    with app.app_context():
        for email, role, rate in [("admin@x.com", "admin", 40000), ("att@x.com", "attorney", 30000), ("staff@x.com", "staff", 12000)]:
            insert("users", email=email, name=email.split("@")[0].title(), role=role, rate_cents=rate,
                   password_hash=generate_password_hash(PASSWORD), must_change_password=0, created_at=utcnow())
        commit()
    return app


@pytest.fixture
def att(app):
    return Browser(app).login("att@x.com")


@pytest.fixture
def staff(app):
    return Browser(app).login("staff@x.com")


@pytest.fixture
def admin(app):
    return Browser(app).login("admin@x.com")


@pytest.fixture
def anon(app):
    return Browser(app)


def new_client(b, name="Elena Marchetti", **kw):
    r = b.post("/clients/new", {"name": name, "kind": "person", **kw}, follow=False)
    return int(r.location.rsplit("/", 1)[1])


def new_matter(b, client_id, lawyer=2, **kw):
    r = b.post("/matters/new", {"title": "Marchetti v. Northgate", "practice_area": "litigation", "client_id": client_id,
                                "responsible_id": lawyer, "fee_type": "hourly", **kw}, follow=False)
    assert r.status_code == 302, r.text
    return int(re.search(r"/matters/(\d+)", r.location)[1])


@pytest.fixture
def matter(att):
    return new_matter(att, new_client(att))
