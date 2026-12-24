import csv
import io
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, send_file, url_for

from ..db import commit, insert, lock, one, q, rows, setting, update
from ..pdf import invoice_pdf
from ..practice import PAYMENT_METHODS
from ..security import attorney_required, audit, get_child, get_matter, is_attorney, visible
from ..util import FormError, choice, date_field, field, hours_field, line_amount, money_field, today, utcnow
from .matters import next_number

bp = Blueprint("billing", __name__)

TOTALS = """(SELECT CAST(COALESCE(SUM(amount_cents), 0) AS BIGINT) FROM invoice_lines l WHERE l.invoice_id = i.id) - i.discount_cents total,
            (SELECT CAST(COALESCE(SUM(amount_cents), 0) AS BIGINT) FROM payments p WHERE p.invoice_id = i.id) paid"""


def matter_billing(matter):
    time = [dict(t, amount=line_amount(t["hundredths"], t["rate_cents"])) for t in
            rows("""SELECT t.*, u.name who, i.number invoice FROM time_entries t JOIN users u ON u.id = t.user_id
                    LEFT JOIN invoices i ON i.id = t.invoice_id WHERE t.matter_id = ?
                    ORDER BY worked_on DESC, t.id DESC""", matter["id"])]
    expenses = rows("""SELECT e.*, u.name who, i.number invoice FROM expenses e JOIN users u ON u.id = e.user_id
                       LEFT JOIN invoices i ON i.id = e.invoice_id WHERE e.matter_id = ? ORDER BY spent_on DESC, e.id DESC""", matter["id"])
    return dict(time=time, expenses=expenses,
                invoices=rows(f"SELECT i.*, {TOTALS} FROM invoices i WHERE matter_id = ? ORDER BY i.id DESC", matter["id"]),
                unbilled_time=sum(t["amount"] for t in time if t["billable"] and not t["invoice_id"]),
                unbilled_expenses=sum(e["amount_cents"] for e in expenses if e["billable"] and not e["invoice_id"]))


def back(matter_id):
    return redirect(url_for("matters.show", matter_id=matter_id, tab="billing"))


# --- time and timer ----------------------------------------------------------------
@bp.route("/time", methods=["GET", "POST"])
def time():
    if request.method == "POST":
        try:
            matter = get_matter(request.form.get("matter_id", type=int) or 0)
            rate = money_field("rate", "Rate") if is_attorney() else None
            if rate is None:
                rate = matter["rate_cents"] if matter["rate_cents"] is not None else g.user["rate_cents"]
            insert("time_entries", matter_id=matter["id"], user_id=g.user["id"], worked_on=date_field("worked_on", "Date", True),
                   hundredths=hours_field("hours", "Hours"), rate_cents=rate, billable=int("billable" in request.form),
                   description=field("description", "Description", True, 2000), created_at=utcnow())
            audit("time.added", f"Recorded {field('hours')} hours", matter["id"])
            commit()
            flash("Time recorded.", "success")
            return back(matter["id"]) if request.form.get("from") == "matter" else redirect(url_for("billing.time"))
        except FormError as e:
            flash(str(e), "error")
    start = today() - timedelta(days=30)
    entries = rows(f"""SELECT t.*, m.number, m.title FROM time_entries t JOIN matters m ON m.id = t.matter_id
                       WHERE t.user_id = ? AND t.worked_on >= ? AND {visible()} ORDER BY worked_on DESC, t.id DESC""",
                   g.user["id"], start.isoformat())
    matters = rows(f"SELECT m.id, m.number, m.title FROM matters m WHERE m.status IN ('intake','open','on_hold') AND {visible()} ORDER BY m.id DESC")
    v = request.form or {**request.args.to_dict(), "worked_on": today().isoformat(), "billable": "1"}
    return render_template("time.html", entries=entries, matters=matters, v=v,
                           total=sum(e["hundredths"] for e in entries))


@bp.route("/time/<int:entry_id>", methods=["GET", "POST"])
def edit_time(entry_id):
    lock()
    entry, matter = get_child("time_entries", entry_id)
    if entry["user_id"] != g.user["id"] and not is_attorney():
        abort(403)
    if entry["invoice_id"]:
        flash("This entry is on an invoice, so it is locked.", "error")
        return back(matter["id"])
    if request.method == "POST":
        try:
            if request.form.get("action") == "delete":
                q("DELETE FROM time_entries WHERE id = ?", entry_id)
                audit("time.deleted", f"Deleted {entry['hundredths'] / 100:.2f} hours from {entry['worked_on']}", matter["id"])
            else:
                data = dict(worked_on=date_field("worked_on", "Date", True), hundredths=hours_field("hours", "Hours"),
                            billable=int("billable" in request.form), description=field("description", "Description", True, 2000))
                if is_attorney():
                    data["rate_cents"] = money_field("rate", "Rate", True)
                update("time_entries", entry_id, **data)
                audit("time.updated", f"Edited time from {entry['worked_on']}: {entry['hundredths'] / 100:.2f} to {data['hundredths'] / 100:.2f} hours", matter["id"])
            commit()
            return back(matter["id"])
        except FormError as e:
            flash(str(e), "error")
    v = request.form or {**dict(entry), "hours": f"{entry['hundredths'] / 100:.2f}", "rate": f"{entry['rate_cents'] / 100:.2f}"}
    return render_template("time_form.html", v=v, entry=entry, matter=matter)


@bp.post("/timer/start/<int:matter_id>")
def timer_start(matter_id):
    get_matter(matter_id)
    if g.user["timer_started_at"]:
        flash("A timer is already running. Stop it first.", "error")
    else:
        update("users", g.user["id"], timer_matter_id=matter_id, timer_started_at=utcnow())
        commit()
    return redirect(url_for("matters.show", matter_id=matter_id))


@bp.post("/timer/stop")
def timer_stop():
    if not g.user["timer_started_at"]:
        return redirect(url_for("billing.time"))
    started = datetime.strptime(g.user["timer_started_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    seconds = (datetime.now(timezone.utc) - started).total_seconds()
    tenths = max(1, -int(-seconds // 360))  # six-minute increments, rounded up
    if tenths > 240:
        tenths = 240
        flash("The timer ran for more than a day. Correct the hours below.", "error")
    matter_id = g.user["timer_matter_id"]
    update("users", g.user["id"], timer_matter_id=None, timer_started_at=None)
    commit()
    flash("Timer stopped. Add a description to save the time.", "info")
    return redirect(url_for("billing.time", matter_id=matter_id, hours=f"{tenths / 10:.1f}"))


# --- expenses ------------------------------------------------------------------------
@bp.post("/matters/<int:matter_id>/expenses")
def add_expense(matter_id):
    get_matter(matter_id)
    try:
        amount = money_field("amount", "Amount", True)
        if not amount:
            raise FormError("Amount must be more than zero.")
        insert("expenses", matter_id=matter_id, user_id=g.user["id"], spent_on=date_field("spent_on", "Date", True),
               amount_cents=amount, billable=int("billable" in request.form),
               description=field("description", "Description", True, 1000), created_at=utcnow())
        audit("expense.added", "Recorded an expense", matter_id)
        commit()
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id)


@bp.post("/expenses/<int:expense_id>/delete")
def delete_expense(expense_id):
    lock()
    expense, matter = get_child("expenses", expense_id)
    if expense["user_id"] != g.user["id"] and not is_attorney():
        abort(403)
    if expense["invoice_id"]:
        flash("This expense is on an invoice, so it is locked.", "error")
    else:
        q("DELETE FROM expenses WHERE id = ?", expense_id)
        audit("expense.deleted", f"Deleted an expense from {expense['spent_on']}", matter["id"])
        commit()
    return back(matter["id"])


# --- invoices ---------------------------------------------------------------------------
@bp.get("/billing")
@attorney_required
def overview():
    invoices = rows(f"""SELECT i.*, m.number matter_number, m.title, c.name client_name, {TOTALS} FROM invoices i
                        JOIN matters m ON m.id = i.matter_id JOIN clients c ON c.id = m.client_id
                        WHERE {visible()} AND i.status != 'void' ORDER BY i.id DESC""")
    owed = sorted((i for i in invoices if i["status"] == "issued" and i["total"] > i["paid"]), key=lambda i: i["due_on"])
    unbilled = rows(f"""SELECT * FROM (SELECT m.id, m.number, m.title, m.fee_type, c.name client_name,
        CASE WHEN m.fee_type = 'hourly' THEN (SELECT CAST(COALESCE(SUM((t.hundredths * t.rate_cents + 50) / 100), 0) AS BIGINT) FROM time_entries t
          WHERE t.matter_id = m.id AND t.billable = 1 AND t.invoice_id IS NULL) ELSE 0 END time_cents,
        (SELECT CAST(COALESCE(SUM(amount_cents), 0) AS BIGINT) FROM expenses e WHERE e.matter_id = m.id AND e.billable = 1 AND e.invoice_id IS NULL) expense_cents
        FROM matters m JOIN clients c ON c.id = m.client_id WHERE {visible()}) work
        WHERE time_cents + expense_cents > 0 ORDER BY time_cents + expense_cents DESC""")
    return render_template("billing.html", owed=owed, unbilled=unbilled, invoices=invoices,
                           owed_total=sum(i["total"] - i["paid"] for i in owed),
                           overdue_total=sum(i["total"] - i["paid"] for i in owed if i["due_on"] < today().isoformat()),
                           unbilled_total=sum(u["time_cents"] + u["expense_cents"] for u in unbilled))


@bp.get("/billing/export.csv")
@attorney_required
def export():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Invoice", "Matter", "Client", "Status", "Issued", "Due", "Total", "Paid", "Balance"])
    safe = lambda s: "'" + s if s[:1] in "=+-@\t\r" and s else s  # noqa: E731  stop spreadsheets running it as a formula
    for i in rows(f"""SELECT i.*, m.number mn, c.name cn, {TOTALS} FROM invoices i JOIN matters m ON m.id = i.matter_id
                      JOIN clients c ON c.id = m.client_id WHERE {visible()} AND i.status != 'draft' ORDER BY i.id"""):
        due = 0 if i["status"] == "void" else i["total"] - i["paid"]
        w.writerow([i["number"], i["mn"], safe(i["cn"]), i["status"], i["issued_on"], i["due_on"],
                    f"{i['total'] / 100:.2f}", f"{i['paid'] / 100:.2f}", f"{due / 100:.2f}"])
    audit("billing.exported", "Exported the invoice list")
    commit()
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=invoices.csv"})


@bp.post("/matters/<int:matter_id>/invoices")
@attorney_required
def create_invoice(matter_id):
    lock()
    matter = get_matter(matter_id)
    try:
        through = date_field("through", "Through date", True)
        client = one("SELECT * FROM clients WHERE id = ?", matter["client_id"])
        invoice_id = insert("invoices", matter_id=matter_id, bill_to=f"{client['name']}\n{client['address']}".strip(),
                            notes=setting("invoice_notes"), created_by=g.user["id"], created_at=utcnow())
        if "include_time" in request.form:
            for t in rows("""SELECT t.*, u.name who FROM time_entries t JOIN users u ON u.id = t.user_id WHERE matter_id = ?
                             AND billable = 1 AND invoice_id IS NULL AND worked_on <= ? ORDER BY worked_on, t.id""", matter_id, through):
                insert("invoice_lines", invoice_id=invoice_id, kind="time", time_id=t["id"], line_date=t["worked_on"], who=t["who"],
                       description=t["description"], hundredths=t["hundredths"], rate_cents=t["rate_cents"],
                       amount_cents=line_amount(t["hundredths"], t["rate_cents"]))
                update("time_entries", t["id"], invoice_id=invoice_id)
        for e in rows("""SELECT * FROM expenses WHERE matter_id = ? AND billable = 1 AND invoice_id IS NULL
                         AND spent_on <= ? ORDER BY spent_on, id""", matter_id, through):
            insert("invoice_lines", invoice_id=invoice_id, kind="expense", expense_id=e["id"], line_date=e["spent_on"],
                   description=e["description"], amount_cents=e["amount_cents"])
            update("expenses", e["id"], invoice_id=invoice_id)
        audit("invoice.drafted", "Drafted an invoice", matter_id)
        commit()
        return redirect(url_for("billing.invoice", invoice_id=invoice_id))
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id)


def load_invoice(invoice_id):
    row, matter = get_child("invoices", invoice_id)
    lines = rows("SELECT * FROM invoice_lines WHERE invoice_id = ? ORDER BY kind = 'expense', kind = 'time', line_date, id", invoice_id)
    payments = rows("SELECT p.*, u.name who FROM payments p JOIN users u ON u.id = p.recorded_by WHERE invoice_id = ? ORDER BY paid_on, p.id", invoice_id)
    subtotal = sum(x["amount_cents"] for x in lines)
    paid = sum(p["amount_cents"] for p in payments)
    total = subtotal - row["discount_cents"]
    return dict(invoice=row, matter=matter, lines=lines, payments=payments, subtotal=subtotal, total=total, paid=paid, balance=total - paid)


@bp.get("/invoices/<int:invoice_id>")
def invoice(invoice_id):
    return render_template("invoice.html", **load_invoice(invoice_id))


@bp.get("/invoices/<int:invoice_id>/pdf")
def pdf(invoice_id):
    data = load_invoice(invoice_id)
    firm = {k: setting(k) for k in ("firm_name", "firm_address", "firm_phone", "firm_email")}
    audit("invoice.downloaded", f"Downloaded invoice {data['invoice']['number'] or 'draft'}", data["matter"]["id"])
    commit()
    return send_file(io.BytesIO(invoice_pdf(data, firm)), mimetype="application/pdf", as_attachment=True,
                     download_name=f"{data['invoice']['number'] or 'Draft invoice'}.pdf")


def release(invoice_id):
    q("UPDATE time_entries SET invoice_id = NULL WHERE invoice_id = ?", invoice_id)
    q("UPDATE expenses SET invoice_id = NULL WHERE invoice_id = ?", invoice_id)


@bp.post("/invoices/<int:invoice_id>")
@attorney_required
def act(invoice_id):
    lock()
    d = load_invoice(invoice_id)
    inv, matter, action = d["invoice"], d["matter"], request.form.get("action")
    draft, issued = inv["status"] == "draft", inv["status"] == "issued"
    try:
        if draft and action == "save":
            discount = money_field("discount", "Discount") or 0
            if discount > d["subtotal"]:
                raise FormError("The discount is larger than the invoice.")
            update("invoices", invoice_id, bill_to=field("bill_to", "Bill to", True, 1000), notes=field("notes", "Notes", limit=2000),
                   discount_cents=discount)
        elif draft and action == "add_fee":
            amount = money_field("amount", "Amount", True)
            if not amount:
                raise FormError("Amount must be more than zero.")
            insert("invoice_lines", invoice_id=invoice_id, kind="fee", line_date=today().isoformat(),
                   description=field("description", "Description", True, 1000), amount_cents=amount)
        elif draft and action == "remove_line":
            line = one("SELECT * FROM invoice_lines WHERE id = ? AND invoice_id = ?", request.form.get("line_id", type=int) or 0, invoice_id)
            if line:
                if d["subtotal"] - line["amount_cents"] < inv["discount_cents"]:
                    raise FormError("Lower the discount before removing this line.")
                q("DELETE FROM invoice_lines WHERE id = ?", line["id"])
                q("UPDATE time_entries SET invoice_id = NULL WHERE id = ?", line["time_id"])
                q("UPDATE expenses SET invoice_id = NULL WHERE id = ?", line["expense_id"])
        elif draft and action == "issue":
            if d["total"] <= 0:
                raise FormError("An invoice needs a total above zero.")
            number = next_number(f"INV-{today().year}", "invoices")
            update("invoices", invoice_id, status="issued", number=number, issued_on=today().isoformat(),
                   due_on=(today() + timedelta(days=int(setting("payment_days", "30")))).isoformat())
            audit("invoice.issued", f"Issued {number}", matter["id"])
        elif draft and action == "delete":
            release(invoice_id)
            q("DELETE FROM invoices WHERE id = ?", invoice_id)
            audit("invoice.draft_deleted", "Deleted a draft invoice", matter["id"])
            commit()
            return back(matter["id"])
        elif issued and action == "void":
            if d["payments"]:
                raise FormError("Remove the payments before voiding this invoice.")
            release(invoice_id)
            update("invoices", invoice_id, status="void")
            audit("invoice.voided", f"Voided {inv['number']}", matter["id"])
        elif issued and action == "pay":
            amount = money_field("amount", "Amount", True)
            if not amount or amount > d["balance"]:
                raise FormError("The payment must be more than zero and no more than the balance due.")
            insert("payments", invoice_id=invoice_id, paid_on=date_field("paid_on", "Date", True), amount_cents=amount,
                   method=choice("method", "Method", PAYMENT_METHODS), reference=field("reference", "Reference", limit=200),
                   recorded_by=g.user["id"], created_at=utcnow())
            audit("payment.recorded", f"Recorded a payment on {inv['number']}", matter["id"])
        elif issued and action == "remove_payment":
            q("DELETE FROM payments WHERE id = ? AND invoice_id = ?", request.form.get("payment_id", type=int) or 0, invoice_id)
            audit("payment.removed", f"Removed a payment from {inv['number']}", matter["id"])
        else:
            raise FormError("That action is not available for this invoice.")
        commit()
    except FormError as e:
        flash(str(e), "error")
    return redirect(url_for("billing.invoice", invoice_id=invoice_id))
