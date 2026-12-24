import secrets
import time

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, session, url_for
from markupsafe import Markup
from reportlab.graphics.barcode import qrencoder
from urllib.parse import quote
from werkzeug.security import check_password_hash, generate_password_hash

from .. import security as sec
from ..db import commit, insert, lock, one, q, rows, update
from ..util import FormError, field

bp = Blueprint("auth", __name__)
_DUMMY = generate_password_hash(secrets.token_hex(16))


def safe_next():
    target = request.args.get("next", "")
    ok = target.startswith("/") and not target.startswith("//") and "\\" not in target and target.isprintable()
    return target if ok else url_for("dashboard.home")


def check_new_password(password, user):
    if len(password) < 12:
        raise FormError("Use at least 12 characters. A few unrelated words work well.")
    if len(password) > 200:
        raise FormError("That password is too long.")
    if user["email"].split("@")[0].casefold() in password.casefold() or len(set(password)) < 6:
        raise FormError("That password is too easy to guess.")


def finish_login(user):
    sec.start_session(user)
    g.user = user
    sec.clear_failures(user["email"])
    sec.audit("login", "Signed in")
    commit()
    return redirect(safe_next())


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("dashboard.home"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:200]
        if sec.too_many_failures(email):
            flash("Too many attempts. Wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        user = one("SELECT * FROM users WHERE email = ? AND active = 1", email)
        good = check_password_hash(user["password_hash"] if user else _DUMMY, request.form.get("password", ""))
        if not (user and good):
            sec.record_failure(email)
            flash("Email or password is incorrect.", "error")
            return render_template("login.html"), 401
        if user["totp_enabled"]:
            session.clear()
            session.update(pending=user["id"], pending_ver=user["session_version"], pending_at=int(time.time()))
            return redirect(url_for("auth.verify", next=request.args.get("next")))
        return finish_login(user)
    return render_template("login.html")


@bp.route("/login/code", methods=["GET", "POST"])
def verify():
    user = one("SELECT * FROM users WHERE id = ? AND active = 1", session.get("pending", 0))
    if (not user or user["session_version"] != session.get("pending_ver")
            or time.time() - session.get("pending_at", 0) > 600):
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        if sec.too_many_failures(user["email"]):
            flash("Too many attempts. Wait 15 minutes and try again.", "error")
            return render_template("verify.html"), 429
        code = request.form.get("code", "").replace(" ", "").strip().lower()[:40]
        lock()
        user = one("SELECT * FROM users WHERE id = ?", user["id"])
        step = sec.match_totp(sec.cipher().decrypt(user["totp_secret"]).decode(), code, user["totp_last_step"])
        if step:
            update("users", user["id"], totp_last_step=step)
            return finish_login(user)
        used = q("DELETE FROM recovery_codes WHERE user_id = ? AND code_hash = ?", user["id"], sec.hash_token(code))
        if used.rowcount:
            flash("Recovery code used. Each code works once.", "info")
            return finish_login(user)
        sec.record_failure(user["email"])
        flash("That code is not valid.", "error")
        return render_template("verify.html"), 401
    return render_template("verify.html")


@bp.post("/logout")
def logout():
    sec.audit("logout", "Signed out")
    commit()
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/account/password", methods=["GET", "POST"])
def password():
    if request.method == "POST":
        try:
            if sec.too_many_failures(g.user["email"]):
                raise FormError("Too many attempts. Wait 15 minutes and try again.")
            if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
                sec.record_failure(g.user["email"])
                raise FormError("Your current password is incorrect.")
            new = request.form.get("new", "")
            check_new_password(new, g.user)
            if new != request.form.get("again", ""):
                raise FormError("The new passwords do not match.")
            if check_password_hash(g.user["password_hash"], new):
                raise FormError("Choose a password you have not just been using.")
            update("users", g.user["id"], password_hash=generate_password_hash(new), must_change_password=0,
                   session_version=g.user["session_version"] + 1)
            sec.audit("password.changed", "Changed own password")
            commit()
            sec.start_session(one("SELECT * FROM users WHERE id = ?", g.user["id"]))
            flash("Password changed. Other devices were signed out.", "success")
            return redirect(url_for("dashboard.home"))
        except FormError as e:
            flash(str(e), "error")
    return render_template("password.html")


def qr_svg(text):
    qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    qr.addData(text)
    qr.make()
    n = qr.getModuleCount()
    path = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r in range(n) for c in range(n) if qr.isDark(r, c))
    return Markup(f'<svg class="qr" viewBox="0 0 {n + 8} {n + 8}" role="img" aria-label="QR code for your authenticator app">'
                  f'<rect width="100%" height="100%" fill="#fff"/><path d="{path}" fill="#000"/></svg>')


@bp.route("/account/two-factor", methods=["GET", "POST"])
def two_factor():
    if g.user["totp_enabled"]:
        left = one("SELECT COUNT(*) n FROM recovery_codes WHERE user_id = ?", g.user["id"])["n"]
        return render_template("two_factor.html", enabled=True, left=left)
    # The unconfirmed secret is stored encrypted on the user row, never in the cookie.
    if g.user["totp_secret"]:
        secret = sec.cipher().decrypt(g.user["totp_secret"]).decode()
    else:
        secret = sec.new_totp_secret()
        update("users", g.user["id"], totp_secret=sec.cipher().encrypt(secret.encode()))
        commit()
    if request.method == "POST":
        step = sec.match_totp(secret, request.form.get("code", "").replace(" ", "")[:10])
        if step:
            codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(10)]
            update("users", g.user["id"], totp_enabled=1, totp_last_step=step)
            q("DELETE FROM recovery_codes WHERE user_id = ?", g.user["id"])
            for code in codes:
                insert("recovery_codes", user_id=g.user["id"], code_hash=sec.hash_token(code))
            sec.audit("2fa.enabled", "Turned on two-factor sign-in")
            commit()
            return render_template("two_factor.html", codes=codes)
        flash("That code is not valid. Check that your phone's clock is set automatically.", "error")
    label = quote(f"Casefile:{g.user['email']}")
    uri = f"otpauth://totp/{label}?secret={secret}&issuer=Casefile"
    return render_template("two_factor.html", secret=secret, qr=qr_svg(uri))


@bp.route("/account", methods=["GET", "POST"])
def account():
    token = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "new_feed":
            token = secrets.token_urlsafe(32)
            update("users", g.user["id"], feed_token_hash=sec.hash_token(token))
            sec.audit("feed.created", "Created a calendar feed link")
        elif action == "stop_feed":
            update("users", g.user["id"], feed_token_hash=None)
            sec.audit("feed.stopped", "Turned off the calendar feed link")
            flash("Calendar link turned off.", "success")
        else:
            abort(400)
        commit()
        if action == "stop_feed":
            return redirect(url_for("auth.account"))
    feed = current_app.config["PUBLIC_URL"] + url_for("calendar.feed", token=token) if token else None
    return render_template("account.html", feed=feed)
