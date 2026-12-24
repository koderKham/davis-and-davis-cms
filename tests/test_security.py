import io
import re
import time

import pytest
from conftest import PASSWORD, Browser, new_client, new_matter

from casefile import security as sec
from casefile.db import commit, one, q, rows, update


def test_totp_matches_rfc_vector():
    assert sec.totp_code("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59 // 30) == "287082"


def test_every_page_needs_sign_in(app, anon):
    for rule in app.url_map.iter_rules():
        if rule.endpoint in sec.PUBLIC or "GET" not in rule.methods:
            continue
        r = anon.get(re.sub(r"<[^>]+>", "1", rule.rule))
        assert r.status_code == 302 and "/login" in r.location, rule.rule


def test_post_without_token_is_refused(att):
    assert att.c.post("/clients/new", data={"name": "X", "kind": "person"}).status_code == 400


def test_lockout_after_failures(anon):
    for _ in range(5):
        assert anon.post("/login", {"email": "att@x.com", "password": "nope"}).status_code == 401
    assert anon.post("/login", {"email": "att@x.com", "password": PASSWORD}).status_code == 429


@pytest.mark.parametrize("bad", ["//evil.com", "https://evil.com", "/\\evil.com"])
def test_no_open_redirect(anon, bad):
    r = anon.post("/login?next=" + bad, {"email": "att@x.com", "password": PASSWORD}, follow=False)
    assert r.location == "/"


def test_two_factor_flow(app, anon):
    app.config["REQUIRE_2FA"] = True
    b = anon.login("att@x.com")
    assert b.get("/matters/").location == "/account/two-factor"
    page = b.get("/account/two-factor").text
    secret = re.search(r"<code>(\w+)</code>", page)[1]
    step = int(time.time()) // 30
    r = b.post("/account/two-factor", {"code": sec.totp_code(secret, step)})
    codes = re.findall(r"<li>([0-9a-f]{6}-[0-9a-f]{6})</li>", r.text)
    assert len(codes) == 10
    with app.app_context():
        assert secret.encode() not in one("SELECT totp_secret s FROM users WHERE id = 2")["s"]
    other = Browser(app)
    r = other.post("/login", {"email": "att@x.com", "password": PASSWORD})
    assert "Enter your code" in r.text and other.get("/matters/").status_code == 302
    assert other.post("/login/code", {"code": sec.totp_code(secret, step)}).status_code == 401  # replay refused
    assert other.post("/login/code", {"code": codes[0]}).status_code == 200
    assert other.get("/matters/").status_code == 200
    third = Browser(app)
    third.post("/login", {"email": "att@x.com", "password": PASSWORD})
    assert third.post("/login/code", {"code": codes[0]}).status_code == 401  # recovery codes work once


def test_new_user_must_replace_password_and_deactivation_signs_out(app, admin):
    r = admin.post("/admin/users", {"name": "New", "email": "new@x.com", "role": "staff"})
    temp = re.search(r'class="big">([^<]+)', r.text)[1]
    b = Browser(app)
    b.post("/login", {"email": "new@x.com", "password": temp})
    assert b.get("/matters/").location == "/account/password"
    b.post("/account/password", {"current": temp, "new": "seven purple lanterns", "again": "seven purple lanterns"})
    assert b.get("/matters/").status_code == 200
    admin.post("/admin/users/4", {"action": "deactivate"})
    assert b.get("/matters/").status_code == 302


def test_staff_limits(staff, matter):
    for url in ("/billing", "/admin/users", "/admin/audit", "/billing/export.csv"):
        assert staff.get(url).status_code == 403
    for url in (f"/matters/{matter}/team", f"/matters/{matter}/invoices"):
        assert staff.post(url, {}).status_code == 403


def test_restricted_matter_is_invisible_everywhere(app, att, admin, staff, matter):
    att.post(f"/matters/{matter}/edit", {"title": "Zebra secret", "practice_area": "litigation", "fee_type": "hourly", "limitations_date": "2030-01-02"})
    att.post(f"/matters/{matter}/parties", {"name": "Quentin Zanzibar", "kind": "person", "role": "Witness"})
    att.post(f"/matters/{matter}/notes", {"kind": "Note", "body": "hidden"})
    att.post(f"/matters/{matter}/documents", {"category": "Other", "file": (io.BytesIO(b"hi"), "a.txt")})
    att.post("/time", {"matter_id": matter, "worked_on": "2026-01-01", "hours": "1", "description": "w", "billable": "1"})
    att.post(f"/matters/{matter}/invoices", {"through": "2030-01-01", "include_time": "1"})
    att.post(f"/matters/{matter}/team", {"action": "restrict"})
    for b in (admin, staff):
        for url in (f"/matters/{matter}", f"/matters/{matter}/edit", "/deadlines/1", "/documents/1", "/documents/versions/1/download", "/invoices/1",
                    "/invoices/1/pdf", "/time/1"):
            assert b.get(url).status_code == 404, url
        for url in (f"/matters/{matter}/notes", f"/timer/start/{matter}", f"/matters/{matter}/status", "/deadlines/1/done", "/notes/1/delete"):
            assert b.post(url, {}).status_code == 404, url
        for url in ("/", "/matters/?status=all", "/calendar?month=2030-01", "/clients/1", "/time"):
            assert "Zebra secret" not in b.get(url).text, url
        assert "Nothing matched" in b.post("/search", {"q": "zebra"}).text
    for url in ("/billing", "/admin/audit", "/billing/export.csv"):
        text = admin.get(url).text
        assert "Zebra" not in text and "Zanzibar" not in text
    # Conflict search must still raise the hit, without the case name.
    text = staff.post("/matters/conflicts", {"names": "Quentin Zanzibar"}).text
    assert "Restricted matter: ask Att" in text and "Zebra" not in text
    assert att.get(f"/matters/{matter}").status_code == 200


def test_documents_encrypted_versioned_and_safe(app, att, admin, matter):
    body = bytes(range(256)) * 9000 + b"privileged and confidential"
    att.post(f"/matters/{matter}/documents", {"category": "Evidence", "file": (io.BytesIO(body), "../../etc/mém<o>.pdf")})
    with app.app_context():
        stored = bytes(one("SELECT content FROM document_blobs")["content"])
    assert b"privileged" not in stored and len(stored) < len(body) + 200
    r = att.get("/documents/versions/1/download")
    assert r.data == body and r.headers["Content-Disposition"].startswith("attachment") and r.headers["X-Content-Type-Options"] == "nosniff"
    att.post("/documents/1", {"file": (io.BytesIO(b"v2"), "memo.pdf")})
    assert att.get("/documents/versions/2/download").data == b"v2"
    assert "not accepted" in att.post(f"/matters/{matter}/documents", {"category": "Other", "file": (io.BytesIO(b"x"), "run.exe")}).text
    att.post("/documents/1/delete")
    assert att.get("/documents/versions/1/download").status_code == 404
    admin.post("/admin/deleted-documents/1/restore")
    assert att.get("/documents/versions/1/download").data == body


def test_audit_log_is_append_only_and_text_is_escaped(app, att, matter):
    att.post(f"/matters/{matter}/notes", {"kind": "Note", "body": "<script>alert(1)</script>"})
    assert "<script>alert" not in att.get(f"/matters/{matter}?tab=notes").text
    with app.app_context():
        assert rows("SELECT * FROM audit_log WHERE action = 'note.added'")
        with pytest.raises(Exception, match="append-only"):
            q("DELETE FROM audit_log")


def test_idle_session_expires(app, att):
    with att.c.session_transaction() as s:
        s["seen"] -= 3601
    assert att.get("/matters/").status_code == 302


def test_no_inline_script_or_style_that_csp_would_block(app, admin, matter):
    for tab in ("overview", "parties", "deadlines", "documents", "notes", "billing", "history"):
        html = admin.get(f"/matters/{matter}?tab={tab}").text
        assert not re.search(r'<script>|\sstyle="|\son\w+="', html)


def test_heroku_rules(tmp_path, monkeypatch):
    from conftest import make_app
    app = make_app(tmp_path, FORCE_HTTPS=True, PUBLIC_URL="https://cases.example.com", SESSION_COOKIE_SECURE=True)
    c = app.test_client()
    r = c.get("/login?next=/time", headers={"Host": "evil.example"})
    assert r.status_code == 308 and r.location == "https://cases.example.com/login?next=/time"
    assert c.get("/login", base_url="https://cases.example.com").status_code == 200
    assert c.get("/healthz").status_code == 200
    with pytest.raises(RuntimeError, match="DATABASE_URL"):  # never write client data to a disk that is about to be wiped
        make_app_without_database(tmp_path)


def make_app_without_database(tmp_path):
    from casefile import create_app
    return create_app({"SECRET_KEY": "x", "DATA_KEY": "x", "ON_HEROKU": True, "DATABASE": str(tmp_path / "x.db")})


def test_odd_input_is_not_a_server_error(att):
    assert att.post("/search", {"q": "a\x00b"}).status_code == 404
    assert att.get("/clients/99999999999999999999").status_code == 404


def test_error_page_survives_a_database_error(app, att):
    from casefile.db import rows as run
    app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
    app.view_functions["clients.index"] = lambda: run("SELECT * FROM no_such_table")
    r = att.get("/clients/")
    assert r.status_code == 500 and "Something went wrong" in r.text and "Sign out" in r.text
