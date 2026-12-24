from datetime import timedelta

from flask import Blueprint, g, render_template, request

from ..db import one, rows
from ..security import is_attorney, visible
from ..util import today

bp = Blueprint("dashboard", __name__)


@bp.get("/")
def home():
    now = today()
    soon = (now + timedelta(days=14)).isoformat()
    base = f"""SELECT d.*, m.number, m.title matter_title, u.name assigned FROM deadlines d
               JOIN matters m ON m.id = d.matter_id LEFT JOIN users u ON u.id = d.assigned_id
               WHERE d.done_at IS NULL AND {visible()}"""
    overdue = rows(base + " AND d.due_on < ? ORDER BY d.due_on", now.isoformat())
    upcoming = rows(base + " AND d.due_on BETWEEN ? AND ? ORDER BY d.due_on, d.due_time", now.isoformat(), soon)
    limitations = rows(base + """ AND d.kind = 'Statute of limitations' AND d.due_on > ? AND d.due_on <= ?
                       ORDER BY d.due_on""", soon, (now + timedelta(days=180)).isoformat())
    mine = rows(f"""SELECT m.*, c.name client_name FROM matters m JOIN clients c ON c.id = m.client_id
                    WHERE m.status IN ('intake','open') AND {visible()} AND (m.responsible_id = ? OR EXISTS
                    (SELECT 1 FROM matter_team t WHERE t.matter_id = m.id AND t.user_id = ?))
                    ORDER BY m.status, m.number DESC""", g.user["id"], g.user["id"])
    month = now.replace(day=1).isoformat()
    hours = one("SELECT COALESCE(SUM(hundredths), 0) h FROM time_entries WHERE user_id = ? AND worked_on >= ?",
                g.user["id"], month)["h"]
    unbilled = None
    if is_attorney():
        unbilled = one(f"""SELECT CAST(COALESCE(SUM((t.hundredths * t.rate_cents + 50) / 100), 0) AS BIGINT) c
                           FROM time_entries t JOIN matters m ON m.id = t.matter_id
                           WHERE t.billable = 1 AND t.invoice_id IS NULL AND m.fee_type = 'hourly' AND {visible()}""")["c"]
    return render_template("dashboard.html", overdue=overdue, upcoming=upcoming, limitations=limitations, mine=mine,
                           month_hours=hours, unbilled=unbilled)


@bp.route("/search", methods=["GET", "POST"])
def search():
    """Uses POST so that the names people search for stay out of server logs and browser history."""
    text = request.form.get("q", "").strip()[:100]
    matters, clients = [], []
    if text:
        like = "%" + text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

        def match(*columns):
            return "(" + " OR ".join(f"LOWER({c}) LIKE ? ESCAPE '\\'" for c in columns) + ")"

        matters = rows(f"""SELECT m.*, c.name client_name FROM matters m JOIN clients c ON c.id = m.client_id
                           WHERE {visible()} AND ({match('m.number', 'm.title', 'm.docket', 'c.name')} OR EXISTS
                           (SELECT 1 FROM parties p WHERE p.matter_id = m.id AND {match('p.name')}))
                           ORDER BY m.id DESC LIMIT 50""", *[like] * 5)
        clients = rows(f"SELECT * FROM clients WHERE {match('name', 'aliases', 'email', 'phone')} ORDER BY LOWER(name) LIMIT 50", *[like] * 4)
    return render_template("search.html", text=text, matters=matters, clients=clients)
