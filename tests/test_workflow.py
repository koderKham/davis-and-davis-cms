import re
from datetime import datetime, timedelta, timezone

import pytest
from conftest import PASSWORD, new_client, new_matter

from casefile import conflicts, reminders
from casefile.db import commit, one, rows, update
from casefile.util import line_amount, today


def utc_today():
    return datetime.now(timezone.utc).date()


@pytest.mark.parametrize("a,b,expected", [
    ("Robert Smith", "Bob Smith", "strong"), ("Smith, Robert", "Robert Smith", "strong"), ("Harbor Lane, LLC", "The Harbor Lane Inc.", "strong"),
    ("José Muñoz", "Jose Munoz", "strong"), ("Jon Andersen", "John Anderson", "likely"), ("Katherine Meyer", "Katharine Mayer", "likely"),
    ("Robert J. Smith", "Robert Smith", "strong"), ("J. Smith", "John Smith", "likely"), ("Ann Oyelaran", "Marcus Oyelaran", "possible"),
    ("HarborLane", "Harbor Lane", "strong"), ("Pier Nine Properties", "Lakeside Properties LLC", None), ("Elena Marchetti", "Tobias Finch", None),
])
def test_name_matching(a, b, expected):
    assert conflicts.compare(a, b) == expected
    assert conflicts.compare(b, a) == expected


def clear(b, matter_id, app, note="Reviewed"):
    b.post(f"/matters/{matter_id}/conflicts")
    with app.app_context():
        check = one("SELECT MAX(id) i FROM conflict_checks")["i"]
    return b.post(f"/matters/conflicts/{check}/decide", {"decision": "clear", "note": note})


def status(app, matter_id):
    with app.app_context():
        return one("SELECT * FROM matters WHERE id = ?", matter_id)["status"]


def test_matter_cannot_open_without_current_conflict_check(app, att, staff, matter):
    go = {"status": "open", "stage": "Pleadings"}
    assert "Run a conflict check" in att.post(f"/matters/{matter}/status", go).text
    att.post(f"/matters/{matter}/conflicts")
    att.post(f"/matters/{matter}/status", go)
    assert status(app, matter) == "intake"  # run, but not decided
    assert staff.post("/matters/conflicts/1/decide", {"decision": "clear"}).status_code == 403
    clear(att, matter, app)
    att.post(f"/matters/{matter}/parties", {"name": "Late Addition", "kind": "person", "role": "Witness"})
    att.post(f"/matters/{matter}/status", go)
    assert status(app, matter) == "intake"  # a new name makes the check stale
    clear(att, matter, app)
    att.post(f"/matters/{matter}/status", go)
    assert status(app, matter) == "open"


def test_conflict_finds_adverse_party_who_is_a_client_and_requires_explanation(app, att):
    a = new_client(att, "Harbor Lane Bakery LLC", aliases="Harbor Foods")
    new_matter(att, a)
    m2 = new_matter(att, new_client(att, "Tobias Finch"))
    att.post(f"/matters/{m2}/parties", {"name": "Harbor Foods Inc", "kind": "organization", "role": "Opposing party"})
    att.post(f"/matters/{m2}/conflicts")
    page = att.get(f"/matters/{m2}?tab=parties").text
    assert "Harbor Lane Bakery LLC" in page and "Strong" in page
    assert "Explain the decision" in att.post("/matters/conflicts/1/decide", {"decision": "clear"}).text


def test_limitations_deadline_follows_matter(app, att, matter):
    base = {"title": "T", "practice_area": "litigation", "fee_type": "hourly"}
    get = lambda: rows("SELECT * FROM deadlines WHERE matter_id = ?", matter)
    att.post(f"/matters/{matter}/edit", {**base, "limitations_date": "2027-05-01"})
    with app.app_context():
        assert [(d["due_on"], d["critical"]) for d in get()] == [("2027-05-01", 1)]
    att.post("/deadlines/1/done")
    att.post(f"/matters/{matter}/edit", {**base, "limitations_date": "2027-04-01"})
    with app.app_context():
        assert [(d["due_on"], d["done_at"]) for d in get()] == [("2027-04-01", None)]
    assert "still has 1 open deadline" in att.post(f"/matters/{matter}/status", {"status": "closed", "stage": "Trial"}).text
    att.post(f"/matters/{matter}/edit", base)
    with app.app_context():
        assert get() == []


def test_practice_fields_round_trip(att):
    m = new_matter(att, new_client(att), practice_area="criminal", criminal__charges="Count one", criminal__arrest_date="2026-03-04")
    assert "Count one" in att.get(f"/matters/{m}").text and "Mar 4, 2026" in att.get(f"/matters/{m}").text
    assert "Count one" in att.get(f"/matters/{m}/edit").text


def add_deadline(b, m, days, **kw):
    b.post(f"/matters/{m}/deadlines", {"kind": "Filing deadline", "title": "Answer", "due_on": (utc_today() + timedelta(days=days)).isoformat(), **kw})


class Mail:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def __call__(self):
        return self

    def send_message(self, msg):
        if self.fail:
            import smtplib
            raise smtplib.SMTPRecipientsRefused({})
        self.sent.append(msg)

    def quit(self):
        pass


def test_reminders_once_with_escalation_and_retry(app, att, matter):
    add_deadline(att, matter, 5, assigned_id=3, critical="1")
    with app.app_context():
        assert reminders.send_all(Mail(fail=True)) == 0
        mail = Mail()
        assert reminders.send_all(mail) == 2
        assert {m["To"] for m in mail.sent} == {"staff@x.com", "att@x.com"}
        assert "Marchetti" not in mail.sent[0].get_content()
        assert reminders.send_all(mail) == 0
        update("deadlines", 1, due_on=(today() - timedelta(days=1)).isoformat())
        update("users", 3, active=0)
        commit()
        late = Mail()
        assert reminders.send_all(late) == 1 and late.sent[0]["Subject"].startswith("OVERDUE")


def test_calendar_and_feed(app, att, matter, anon):
    add_deadline(att, matter, 3, due_time="09:30")
    assert "Answer" in att.get("/calendar?month=" + (utc_today() + timedelta(days=3)).strftime("%Y-%m")).text
    for bad in ("nonsense", "0001-01", "9999-12"):
        assert att.get("/calendar?month=" + bad).status_code == 200
    link = re.search(r"/calendar/feed/[^<]+\.ics", att.post("/account", {"action": "new_feed"}).text)[0]
    r = anon.get(link)
    assert r.status_code == 200 and "Filing deadline" in r.text and "Marchetti" not in r.text
    att.post("/account", {"action": "stop_feed"})
    assert anon.get(link).status_code == 404


def test_rounding():
    assert line_amount(33, 32550) == 10742  # 107.415 rounds half up
    assert line_amount(125, 30000) == 37500


def bill(app, att, matter):
    for hours, rate in (("1.5", ""), ("0.33", "325.50")):
        att.post("/time", {"matter_id": matter, "worked_on": "2026-01-05", "hours": hours, "rate": rate, "description": "Work Łukasz", "billable": "1"})
    att.post("/time", {"matter_id": matter, "worked_on": "2026-01-05", "hours": "2", "description": "Free"})
    att.post(f"/matters/{matter}/expenses", {"spent_on": "2026-01-06", "amount": "85.10", "description": "Filing", "billable": "1"})
    assert "$557.42" in att.get(f"/matters/{matter}?tab=billing").text
    att.post(f"/matters/{matter}/invoices", {"through": "2026-01-31", "include_time": "1"})


def test_invoice_life_cycle(app, att, matter):
    bill(app, att, matter)
    page = att.get("/invoices/1").text
    assert "$642.52" in page and "Free" not in page
    assert "locked" in att.post("/time/1", {"action": "delete"}).text
    att.post("/invoices/1", {"action": "save", "bill_to": "Elena", "discount": "42.52"})
    att.post("/invoices/1", {"action": "issue"})
    number = f"INV-{utc_today().year}-0001"
    assert number in att.get("/invoices/1").text
    assert "not available" in att.post("/invoices/1", {"action": "add_fee", "description": "x", "amount": "5"}).text
    pdf = att.get("/invoices/1/pdf")
    assert pdf.data.startswith(b"%PDF")
    pay = {"action": "pay", "paid_on": "2026-02-01", "method": "Check"}
    assert "no more than the balance" in att.post("/invoices/1", {**pay, "amount": "600.01"}).text
    att.post("/invoices/1", {**pay, "amount": "100"})
    assert "$500.00" in att.get("/billing").text
    assert "Remove the payments" in att.post("/invoices/1", {"action": "void"}).text
    att.post("/invoices/1", {"action": "remove_payment", "payment_id": 1})
    att.post("/invoices/1", {"action": "void"})
    with app.app_context():
        assert one("SELECT COUNT(*) n FROM time_entries WHERE invoice_id IS NULL")["n"] == 3
    att.post(f"/matters/{matter}/invoices", {"through": "2026-01-31", "include_time": "1"})
    att.post("/invoices/2", {"action": "issue"})
    assert f"INV-{utc_today().year}-0002" in att.get("/invoices/2").text
    assert number in att.get("/billing/export.csv").text


def test_remove_line_and_delete_draft_release_work(app, att, matter):
    bill(app, att, matter)
    att.post("/invoices/1", {"action": "remove_line", "line_id": 1})
    with app.app_context():
        assert one("SELECT invoice_id i FROM time_entries WHERE id = 1")["i"] is None
        assert one("SELECT invoice_id i FROM time_entries WHERE id = 2")["i"] == 1
    att.post("/invoices/1", {"action": "delete"})
    with app.app_context():
        assert not rows("SELECT 1 FROM time_entries WHERE invoice_id IS NOT NULL") and not rows("SELECT 1 FROM invoice_lines")


def test_staff_time_uses_set_rate_and_own_entries_only(app, att, staff, matter):
    staff.post("/time", {"matter_id": matter, "worked_on": "2026-01-05", "hours": "1", "rate": "999", "description": "x", "billable": "1"})
    att.post("/time", {"matter_id": matter, "worked_on": "2026-01-05", "hours": "1", "description": "y", "billable": "1"})
    with app.app_context():
        assert one("SELECT rate_cents r FROM time_entries WHERE id = 1")["r"] == 12000
    assert staff.get("/time/2").status_code == 403


def test_timer(app, att, matter):
    att.post(f"/timer/start/{matter}")
    with app.app_context():
        update("users", 2, timer_started_at=(datetime.now(timezone.utc) - timedelta(minutes=13)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        commit()
    r = att.post("/timer/stop", follow=False)
    assert "hours=0.3" in r.location
    assert 'value="0.3"' in att.get(r.location).text


@pytest.mark.parametrize("hours", ["0", "-1", "25", "abc", "NaN", "Infinity", ""])
def test_bad_hours_are_refused(app, att, matter, hours):
    assert att.post("/time", {"matter_id": matter, "worked_on": "2026-01-05", "hours": hours, "description": "x"}).status_code == 200
    with app.app_context():
        assert not rows("SELECT 1 FROM time_entries")


def test_demo_data_renders_every_page(tmp_path):
    from conftest import Browser, make_app
    app = make_app(tmp_path)
    r = app.test_cli_runner().invoke(args=["seed-demo"])
    assert r.exit_code == 0, r.output
    b = Browser(app)
    b.post("/login", {"email": "admin@example.com", "password": "demo-password-123"})
    urls = ["/", "/matters/", "/matters/new", "/clients/", "/clients/1", "/clients/1/edit", "/clients/new", "/calendar", "/time", "/time/1", "/billing",
            "/matters/conflicts", "/admin/users", "/admin/users/2", "/admin/settings", "/admin/audit", "/admin/deleted-documents", "/account",
            "/account/password", "/account/two-factor", "/deadlines/1", "/search"]
    urls += [f"/matters/{m}?tab={t}" for m in range(1, 5) for t in ("overview", "parties", "deadlines", "documents", "notes", "billing", "history")]
    urls += [f"/matters/{m}/edit" for m in range(1, 5)]
    for url in urls:
        assert b.get(url).status_code == 200, url


def test_search_ignores_case_and_treats_wildcards_literally(att, matter):
    new_client(att, "Zoë Ünal")
    find = lambda text: att.post("/search", {"q": text}).text
    assert "Marchetti v. Northgate" in find("mARCHETTI")
    assert "Zoë Ünal" in find("ZOË ünal")
    assert "Nothing matched" in find("100%") and "Nothing matched" in find("_____x")


def test_large_amounts_fit(att, matter):
    att.post(f"/matters/{matter}/invoices", {"through": "2030-01-01"})
    att.post("/invoices/1", {"action": "add_fee", "description": "One third of recovery", "amount": "90,000,000.00"})
    att.post("/invoices/1", {"action": "issue"})
    assert "$90,000,000.00" in att.get("/billing").text
