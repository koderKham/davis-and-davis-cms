"""Deadline emails. Safe to run as often as you like: each reminder is recorded and sent once."""
import smtplib
import ssl
from datetime import date
from email.message import EmailMessage

from flask import current_app

from .db import commit, one, q, rows
from .security import visible
from .util import fmt_date, today

THRESHOLDS = (0, 1, 3, 7, 14, 30)


def threshold_for(days_left, critical):
    """The reminder that applies now. Overdue items repeat daily; 30-day notice is for critical ones."""
    if days_left < 0:
        return days_left
    for t in THRESHOLDS:
        if days_left <= t:
            return t if t < 30 or critical else None
    return None


def recipients(d):
    """Assignee and, for critical items, the responsible attorney too. Falls back so that someone is always told."""
    def usable(user_id):
        return user_id and one(f"""SELECT u.* FROM users u, matters m WHERE u.id = ? AND u.active = 1 AND m.id = ?
                                   AND {visible(user_id=user_id)}""", user_id, d["matter_id"])

    people = {u["id"]: u for u in filter(None, [usable(d["assigned_id"])])}
    if d["critical"] or not people:
        lead = usable(d["responsible_id"])
        if lead:
            people[lead["id"]] = lead
    if not people:
        people = {u["id"]: u for u in rows("""SELECT u.* FROM users u JOIN matter_team t ON t.user_id = u.id
                                              WHERE t.matter_id = ? AND u.active = 1""", d["matter_id"])}
    if not people:
        people = {u["id"]: u for u in rows("SELECT * FROM users WHERE role = 'admin' AND active = 1")}
    return people.values()


def collect():
    batches = {}
    for d in rows("""SELECT d.*, m.number, m.responsible_id FROM deadlines d JOIN matters m ON m.id = d.matter_id
                     WHERE d.done_at IS NULL ORDER BY d.due_on, d.due_time"""):
        threshold = threshold_for((date.fromisoformat(d["due_on"]) - today()).days, d["critical"])
        if threshold is None:
            continue
        for u in recipients(d):
            if not one("SELECT 1 FROM reminders_sent WHERE deadline_id = ? AND user_id = ? AND due_on = ? AND threshold = ?",
                       d["id"], u["id"], d["due_on"], threshold):
                batches.setdefault(u["id"], (u, []))[1].append((d, threshold))
    return batches.values()


def smtp():
    c = current_app.config
    context = ssl.create_default_context()
    if c["SMTP_PORT"] == 465:
        server = smtplib.SMTP_SSL(c["SMTP_HOST"], 465, timeout=30, context=context)
    else:
        server = smtplib.SMTP(c["SMTP_HOST"], c["SMTP_PORT"], timeout=30)
        server.starttls(context=context)
    if c["SMTP_USER"]:
        server.login(c["SMTP_USER"], c["SMTP_PASSWORD"])
    return server


def build(user, items):
    lines = []
    for d, _ in items:
        days = (date.fromisoformat(d["due_on"]) - today()).days
        when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days" if days > 0 else f"{-days} day(s) OVERDUE"
        lines.append(f"{'[CRITICAL] ' if d['critical'] else ''}{fmt_date(d['due_on'])} ({when}): {d['kind']}, matter {d['number']}")
    worst = min((date.fromisoformat(d["due_on"]) - today()).days for d, _ in items)
    msg = EmailMessage()
    msg["Subject"] = f"{'OVERDUE: ' if worst < 0 else ''}{len(items)} deadline{'s' if len(items) != 1 else ''} to check"
    msg["From"], msg["To"] = current_app.config["MAIL_FROM"], user["email"]
    msg.set_content("\n".join(lines) + f"\n\nDetails: {current_app.config['PUBLIC_URL']}/\n\n"
                    "Client names are left out because email is not a secure channel.\n")
    return msg


def send_all(connect=smtp):
    batches = list(collect())
    if not batches:
        return 0
    sent = 0
    server = connect()
    try:
        for user, items in batches:
            try:
                server.send_message(build(user, items))
            except smtplib.SMTPException:
                current_app.logger.exception("Reminder to user %s failed; it will be retried", user["id"])
                continue
            for d, threshold in items:
                q("INSERT INTO reminders_sent (deadline_id, user_id, due_on, threshold) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                  d["id"], user["id"], d["due_on"], threshold)
            commit()
            sent += 1
    finally:
        server.quit()
    return sent
