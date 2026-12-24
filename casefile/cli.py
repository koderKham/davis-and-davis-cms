from datetime import timedelta

import click
from flask import current_app
from flask.cli import with_appcontext
from werkzeug.security import generate_password_hash

from .db import commit, insert, migrate, one, set_setting
from .security import audit
from .util import local_now, today, utcnow


@click.command("create-admin")
@click.option("--email", prompt=True)
@click.option("--name", prompt=True)
@click.option("--rate", prompt="Hourly rate in dollars", type=click.FloatRange(0, 100000), default=0)
@click.password_option(help="At least 12 characters.")
@with_appcontext
def create_admin(email, name, rate, password):
    """Create an administrator account."""
    if len(password) < 12:
        raise click.ClickException("Use at least 12 characters.")
    email = email.strip().lower()
    if one("SELECT 1 FROM users WHERE email = ?", email):
        raise click.ClickException("That email address already has an account.")
    insert("users", email=email, name=name.strip(), role="admin", rate_cents=round(rate * 100),
           password_hash=generate_password_hash(password), must_change_password=0, created_at=utcnow())
    audit("user.created", f"Added {email} as admin from the command line")
    commit()
    click.echo(f"Created administrator {email}.")


@click.command("send-reminders")
@click.option("--force", is_flag=True, help="Ignore REMINDER_HOUR.")
@with_appcontext
def send_reminders(force):
    """Email deadline reminders. Run hourly from Heroku Scheduler."""
    from .reminders import send_all
    if not current_app.config["SMTP_HOST"]:
        click.echo("SMTP_HOST is not set, so no reminders were sent.")
        return
    if not force and local_now().hour < current_app.config["REMINDER_HOUR"]:
        return
    click.echo(f"Sent {send_all()} reminder email(s).")


@click.command("migrate")
@with_appcontext
def migrate_command():
    """Create or update the database tables. Heroku runs this on every release."""
    click.echo(f"Database is up to date ({migrate()} step(s) applied).")


@click.command("seed-demo")
@with_appcontext
def seed_demo():
    """Fill an empty installation with fictional data to explore."""
    import json
    if one("SELECT 1 FROM users"):
        raise click.ClickException("This installation already has data.")
    if current_app.config["SESSION_COOKIE_SECURE"]:
        raise click.ClickException("Demo accounts have a public password, so this only runs in local (--dev) mode.")
    now, day = utcnow(), lambda n: (today() + timedelta(days=n)).isoformat()
    pw = generate_password_hash("demo-password-123")
    people = [insert("users", email=e, name=n, role=r, rate_cents=c, password_hash=pw, must_change_password=0, created_at=now)
              for e, n, r, c in [("admin@example.com", "Dana Whitlock", "admin", 40000), ("attorney@example.com", "Marcus Oyelaran", "attorney", 32500),
                                 ("staff@example.com", "Priya Nair", "staff", 14000)]]
    set_setting("firm_name", "Whitlock Oyelaran (demo)")
    set_setting("firm_address", "100 Example Street\nSpringfield")
    set_setting("payment_days", "30")
    clients = [insert("clients", kind=k, name=n, aliases=a, email=e, phone=p, address="1 Sample Road\nSpringfield", created_at=now) for k, n, a, e, p in [
        ("person", "Elena Marchetti", "Elena Ross", "elena@example.com", "555-0101"), ("organization", "Harbor Lane Bakery LLC", "Harbor Lane Foods", "owner@example.com", "555-0102"),
        ("person", "Tobias Finch", "", "tobias@example.com", "555-0103"), ("person", "Ruth Abernathy", "", "ruth@example.com", "555-0104")]]
    specs = [(0, "Marchetti v. Northgate Transit", "personal_injury", "Demand", "contingency", None, day(75), 1,
              {"incident_date": day(-655), "insurer": "Keystone Mutual, J. Alder", "claim_number": "KM-48213"}, "One third of recovery"),
             (1, "Harbor Lane lease dispute", "litigation", "Discovery", "hourly", None, None, 0, {"our_side": "Defendant"}, ""),
             (2, "People v. Finch", "criminal", "Pretrial motions", "flat", None, None, 1, {"charges": "Demo charge", "custody_status": "Released"}, "$6,500 through trial setting"),
             (3, "Estate of Walter Abernathy", "estates", "Administration", "hourly", 30000, None, 0, {"decedent": "Walter Abernathy", "fiduciary": "Ruth Abernathy"}, "")]
    ids = []
    for n, (c, title, area, stage, fee, rate, sol, lead, details, terms) in enumerate(specs, 1):
        mid = insert("matters", number=f"{today().year}-{n:04d}", client_id=clients[c], title=title, practice_area=area, stage=stage, status="open",
                     responsible_id=people[lead], fee_type=fee, rate_cents=rate, fee_terms=terms, limitations_date=sol, details=json.dumps(details),
                     opened_on=day(-60), created_at=now)
        ids.append(mid)
        for u in {people[lead], people[2]}:
            insert("matter_team", matter_id=mid, user_id=u)
        if sol:
            insert("deadlines", matter_id=mid, kind="Statute of limitations", title="Statute of limitations expires", due_on=sol, critical=1, auto=1, created_at=now)
    for m, k, n, r in [(0, "organization", "Northgate Transit Authority", "Opposing party"), (0, "organization", "Keystone Mutual Insurance", "Insurer"),
                       (1, "organization", "Pier Nine Properties Inc.", "Opposing party"), (1, "person", "Bill Hargrove", "Witness"), (3, "person", "Thomas Abernathy", "Beneficiary")]:
        insert("parties", matter_id=ids[m], kind=k, name=n, role=r)
    for m, k, t, d, tm, who, crit in [(1, "Discovery deadline", "Serve interrogatory responses", 3, "", 2, 1), (2, "Court date", "Suppression hearing", 6, "09:30", 1, 1),
                                      (0, "Task", "Collect final treatment records", -2, "", 2, 0), (3, "Filing deadline", "File inventory and appraisal", 11, "", 0, 1),
                                      (1, "Meeting", "Witness preparation: B. Hargrove", 8, "14:00", 0, 0)]:
        insert("deadlines", matter_id=ids[m], kind=k, title=t, due_on=day(d), due_time=tm, assigned_id=people[who], critical=crit, created_at=now)
    for m, u, d, h, rate, t in [(1, 0, -9, 240, 40000, "Review lease and tenant correspondence"), (1, 2, -7, 350, 14000, "Organize and number document production"),
                                (1, 0, -4, 130, 40000, "Call with client about settlement range"), (3, 0, -5, 180, 30000, "Prepare inventory schedule")]:
        insert("time_entries", matter_id=ids[m], user_id=people[u], worked_on=day(d), hundredths=h, rate_cents=rate, description=t, created_at=now)
    insert("expenses", matter_id=ids[1], user_id=people[2], spent_on=day(-6), amount_cents=8500, description="Process server", created_at=now)
    insert("notes", matter_id=ids[1], user_id=people[0], kind="Phone call", body="Client will accept a payment plan if the landlord drops the fee claim.", created_at=now)
    audit("demo.seeded", "Loaded demo data")
    commit()
    click.echo("Demo accounts: admin@example.com, attorney@example.com, staff@example.com. Password: demo-password-123")


def register(app):
    for command in (migrate_command, create_admin, send_reminders, seed_demo):
        app.cli.add_command(command)
