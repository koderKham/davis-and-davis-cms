import calendar as cal
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, url_for

from ..db import commit, insert, one, q, rows, update
from ..practice import DEADLINE_KINDS
from ..security import audit, get_child, get_matter, hash_token, is_attorney, matter_users, visible
from ..util import FormError, choice, date_field, field, time_field, today, utcnow

bp = Blueprint("calendar", __name__)


@bp.get("/calendar")
def month():
    now = today()
    try:
        first = date.fromisoformat(request.args.get("month", "") + "-01")
        if not 1901 <= first.year <= 2199:
            raise ValueError
    except ValueError:
        first = now.replace(day=1)
    who = request.args.get("who", "all")
    weeks = cal.Calendar(firstweekday=6).monthdatescalendar(first.year, first.month)
    sql = f"""SELECT d.*, m.number, m.title matter_title, u.name assigned FROM deadlines d JOIN matters m ON m.id = d.matter_id
              LEFT JOIN users u ON u.id = d.assigned_id WHERE {visible()} AND d.due_on BETWEEN ? AND ?"""
    args = [weeks[0][0].isoformat(), weeks[-1][-1].isoformat()]
    if who == "me":
        sql += " AND d.assigned_id = ?"
        args.append(g.user["id"])
    days = {}
    for d in rows(sql + " ORDER BY d.due_on, d.due_time", *args):
        days.setdefault(d["due_on"], []).append(d)
    return render_template("calendar.html", weeks=weeks, days=days, first=first, who=who,
                           prev=(first - timedelta(days=1)).strftime("%Y-%m"),
                           next=(first + timedelta(days=32)).strftime("%Y-%m"))


def read_form(matter):
    assigned = request.form.get("assigned_id", type=int)
    if assigned and assigned not in {u["id"] for u in matter_users(matter)}:
        raise FormError("That person cannot be assigned work on this matter.")
    return dict(kind=choice("kind", "Type", DEADLINE_KINDS), title=field("title", "Title", True, 200),
                due_on=date_field("due_on", "Date", True), due_time=time_field("due_time", "Time"),
                location=field("location", "Location"), notes=field("notes", "Notes", limit=3000),
                assigned_id=assigned or None, critical=int("critical" in request.form))


def back(matter_id):
    return redirect(url_for("matters.show", matter_id=matter_id, tab="deadlines"))


@bp.post("/matters/<int:matter_id>/deadlines")
def add(matter_id):
    matter = get_matter(matter_id)
    try:
        data = read_form(matter)
        insert("deadlines", matter_id=matter_id, created_at=utcnow(), **data)
        audit("deadline.added", f"Added {data['title']} due {data['due_on']}", matter_id)
        commit()
        if date.fromisoformat(data["due_on"]).weekday() >= 5 and data["kind"] in ("Court date", "Filing deadline", "Discovery deadline"):
            flash("Saved. That date falls on a weekend, so check it against the court's rules.", "info")
        elif data["due_on"] < today().isoformat():
            flash("Saved. That date is already past.", "info")
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id)


@bp.route("/deadlines/<int:deadline_id>", methods=["GET", "POST"])
def edit(deadline_id):
    row, matter = get_child("deadlines", deadline_id)
    if request.method == "POST":
        try:
            data = read_form(matter)
            if row["auto"]:
                data.update(kind=row["kind"], due_on=row["due_on"], critical=1)
            update("deadlines", deadline_id, **data)
            moved = f", moved from {row['due_on']}" if row["due_on"] != data["due_on"] else ""
            audit("deadline.updated", f"Edited {data['title']} due {data['due_on']}{moved}", matter["id"])
            commit()
            return back(matter["id"])
        except FormError as e:
            flash(str(e), "error")
    return render_template("deadline_form.html", v=request.form or row, d=row, matter=matter, people=matter_users(matter))


@bp.post("/deadlines/<int:deadline_id>/done")
def done(deadline_id):
    row, matter = get_child("deadlines", deadline_id)
    if row["done_at"]:
        update("deadlines", deadline_id, done_at=None, done_by=None)
        audit("deadline.reopened", f"Reopened {row['title']} due {row['due_on']}", matter["id"])
    else:
        update("deadlines", deadline_id, done_at=utcnow(), done_by=g.user["id"])
        audit("deadline.done", f"Completed {row['title']} due {row['due_on']}", matter["id"])
    commit()
    return back(matter["id"])


@bp.post("/deadlines/<int:deadline_id>/delete")
def delete(deadline_id):
    row, matter = get_child("deadlines", deadline_id)
    if row["critical"] and not is_attorney():
        abort(403)
    if row["auto"]:
        flash("This follows the limitations date. Clear that date under Edit details to remove it.", "error")
        return back(matter["id"])
    q("DELETE FROM deadlines WHERE id = ?", deadline_id)
    audit("deadline.deleted", f"Deleted {row['title']} due {row['due_on']}", matter["id"])
    commit()
    return back(matter["id"])


def _ics_text(text):
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line):
    """Wrap at 75 bytes without splitting a character, as RFC 5545 requires."""
    out, chunk = [], ""
    for ch in line:
        if len((chunk + ch).encode()) > 74:
            out.append(chunk)
            chunk = " "
        chunk += ch
    return "\r\n".join([*out, chunk])


@bp.get("/calendar/feed/<token>.ics")
def feed(token):
    """Read-only feed for Outlook, Google or Apple. Client and case names are left out on purpose."""
    user = one("SELECT * FROM users WHERE feed_token_hash = ? AND active = 1", hash_token(token))
    if not user:
        abort(404)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Casefile//EN", "X-WR-CALNAME:Casefile deadlines"]
    zone = ZoneInfo(current_app.config["TIMEZONE"])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for d in rows(f"""SELECT d.*, m.number FROM deadlines d JOIN matters m ON m.id = d.matter_id
                      WHERE d.done_at IS NULL AND d.due_on >= ? AND {visible(user_id=user['id'])} ORDER BY d.due_on""",
                  (today() - timedelta(days=60)).isoformat()):
        day = date.fromisoformat(d["due_on"])
        lines += ["BEGIN:VEVENT", f"UID:deadline-{d['id']}@casefile", f"DTSTAMP:{stamp}"]
        if d["due_time"]:
            start = datetime.fromisoformat(f"{d['due_on']}T{d['due_time']}").replace(tzinfo=zone).astimezone(timezone.utc)
            lines += [f"DTSTART:{start:%Y%m%dT%H%M%SZ}", f"DTEND:{start + timedelta(hours=1):%Y%m%dT%H%M%SZ}"]
        else:
            lines += [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
        lines += [f"SUMMARY:{_ics_text(d['number'] + ' ' + d['kind'])}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(map(_fold, lines)) + "\r\n", mimetype="text/calendar", headers={"Cache-Control": "no-store"})
