import secrets

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from ..db import commit, insert, lock, one, q, rows, set_setting, setting, update
from ..practice import ROLES
from ..security import admin_required, audit, get_child, visible
from ..util import FormError, choice, field, money_field, utcnow

bp = Blueprint("admin", __name__, url_prefix="/admin")


def temp_password():
    return "-".join(secrets.token_hex(3) for _ in range(3))


@bp.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    if request.method == "POST":
        try:
            email = field("email", "Email", True, 200).lower()
            if "@" not in email or " " in email:
                raise FormError("Enter a valid email address.")
            if one("SELECT 1 FROM users WHERE email = ?", email):
                raise FormError("Someone already has that email address.")
            password = temp_password()
            insert("users", email=email, name=field("name", "Name", True, 120), role=choice("role", "Role", ROLES),
                   rate_cents=money_field("rate", "Hourly rate") or 0, password_hash=generate_password_hash(password), created_at=utcnow())
            audit("user.created", f"Added {email} as {request.form['role']}")
            commit()
            return render_template("temp_password.html", email=email, password=password)
        except FormError as e:
            flash(str(e), "error")
    return render_template("users.html", users=rows("SELECT * FROM users ORDER BY active DESC, name"), v=request.form)


@bp.route("/users/<int:user_id>", methods=["GET", "POST"])
@admin_required
def edit_user(user_id):
    lock()
    person = one("SELECT * FROM users WHERE id = ?", user_id)
    if not person:
        abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        bump = person["session_version"] + 1
        try:
            if user_id == g.user["id"] and action != "save":
                raise FormError("Ask another administrator to do this to your own account.")
            if action == "save":
                role = choice("role", "Role", ROLES)
                if user_id == g.user["id"] and role != "admin":
                    raise FormError("You cannot remove your own administrator role.")
                if role == "staff" and one("SELECT 1 FROM matters WHERE responsible_id = ? AND status IN ('intake','open','on_hold')", user_id):
                    raise FormError("This person is the responsible attorney on active matters. Reassign those first.")
                update("users", user_id, name=field("name", "Name", True, 120), role=role, rate_cents=money_field("rate", "Hourly rate") or 0)
                audit("user.updated", f"Edited {person['email']}, role {role}")
            elif action in ("reset_password", "reset_2fa"):
                password = temp_password()
                changes = dict(password_hash=generate_password_hash(password), must_change_password=1, session_version=bump)
                if action == "reset_2fa":
                    changes.update(totp_enabled=0, totp_secret=None, totp_last_step=0)
                    q("DELETE FROM recovery_codes WHERE user_id = ?", user_id)
                update("users", user_id, **changes)
                audit(f"user.{action}", f"Reset {'two-factor and password' if action == 'reset_2fa' else 'password'} for {person['email']}")
                commit()
                return render_template("temp_password.html", email=person["email"], password=password)
            elif action == "deactivate":
                update("users", user_id, active=0, session_version=bump, feed_token_hash=None, timer_matter_id=None, timer_started_at=None)
                audit("user.deactivated", f"Deactivated {person['email']}")
                left = one("SELECT COUNT(*) n FROM matters WHERE responsible_id = ? AND status IN ('intake','open','on_hold')", user_id)["n"]
                tasks = one("SELECT COUNT(*) n FROM deadlines WHERE assigned_id = ? AND done_at IS NULL", user_id)["n"]
                if left or tasks:
                    flash(f"They still have {left} active matter(s) and {tasks} open deadline(s). Reassign these.", "error")
            elif action == "activate":
                update("users", user_id, active=1)
                audit("user.activated", f"Reactivated {person['email']}")
            else:
                abort(400)
            commit()
            flash("Saved.", "success")
            return redirect(url_for("admin.users"))
        except FormError as e:
            flash(str(e), "error")
    return render_template("user_form.html", person=person,
                           v=request.form or {**dict(person), "rate": f"{person['rate_cents'] / 100:.2f}"})


SETTINGS = [("firm_name", "Firm name"), ("firm_address", "Address"), ("firm_phone", "Phone"), ("firm_email", "Billing email"),
            ("payment_days", "Days until an invoice is due"), ("invoice_notes", "Standard text at the foot of invoices")]


@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    if request.method == "POST":
        try:
            values = {key: field(key, label, limit=2000) for key, label in SETTINGS}
            if not values["payment_days"].isdecimal() or int(values["payment_days"]) > 365:
                raise FormError("Days until due must be a whole number from 0 to 365.")
            for key, value in values.items():
                set_setting(key, value)
            audit("settings.updated", "Edited firm settings")
            commit()
            flash("Saved.", "success")
            return redirect(url_for("admin.settings"))
        except FormError as e:
            flash(str(e), "error")
    current = {key: setting(key) for key, _ in SETTINGS}
    current["payment_days"] = current["payment_days"] or "30"
    return render_template("settings.html", v=request.form or current)


@bp.get("/audit")
@admin_required
def audit_log():
    page = max(1, request.args.get("page", 1, type=int))
    person = request.args.get("user", type=int)
    # Entries for restricted matters show only to that matter's team.
    sql = f"""SELECT a.*, u.name who, m.number FROM audit_log a LEFT JOIN users u ON u.id = a.user_id
              LEFT JOIN matters m ON m.id = a.matter_id WHERE (a.matter_id IS NULL OR {visible()})"""
    args = []
    if person:
        sql += " AND a.user_id = ?"
        args.append(person)
    log = rows(sql + " ORDER BY a.id DESC LIMIT 101 OFFSET ?", *args, (min(page, 10**6) - 1) * 100)
    return render_template("audit.html", log=log[:100], more=len(log) > 100, page=page, person=person,
                           users=rows("SELECT id, name FROM users ORDER BY name"))


@bp.get("/deleted-documents")
@admin_required
def deleted_documents():
    docs = rows(f"""SELECT d.*, m.number, m.title matter_title FROM documents d JOIN matters m ON m.id = d.matter_id
                    WHERE d.deleted_at IS NOT NULL AND {visible()} ORDER BY d.deleted_at DESC""")
    return render_template("deleted_documents.html", docs=docs)


@bp.post("/deleted-documents/<int:document_id>/restore")
@admin_required
def restore_document(document_id):
    doc, matter = get_child("documents", document_id)
    update("documents", document_id, deleted_at=None)
    audit("document.restored", f"Restored {doc['title']}", matter["id"])
    commit()
    return redirect(url_for("matters.show", matter_id=matter["id"], tab="documents"))
