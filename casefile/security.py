"""Sessions, CSRF, two-factor codes, encryption at rest, permissions and the audit log."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from functools import wraps

from cryptography.fernet import Fernet, MultiFernet
from flask import abort, current_app, flash, g, redirect, request, session, url_for

from .db import commit, insert, one, q
from .util import utcnow

PUBLIC = {"static", "auth.login", "auth.verify", "calendar.feed", "healthz"}
FAIL_WINDOW = 15 * 60


# --- encryption -----------------------------------------------------------
def cipher():
    """DATA_KEY may list several comma-separated keys: the first encrypts, all can decrypt."""
    return MultiFernet([Fernet(k.strip()) for k in current_app.config["DATA_KEY"].split(",")])


# --- time-based one-time passwords (RFC 6238) -------------------------------
def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def totp_code(secret, step):
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def match_totp(secret, code, last_step=0):
    """Return the matching time step, or None. Steps already used are refused."""
    now = int(time.time()) // 30
    for step in (now, now - 1, now + 1):
        if step > last_step and hmac.compare_digest(totp_code(secret, step).encode(), code.encode()):
            return step
    return None


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


# --- login throttling -------------------------------------------------------
def too_many_failures(email):
    since = int(time.time()) - FAIL_WINDOW
    ip = request.remote_addr or ""
    row = one("""SELECT COUNT(*) FILTER (WHERE email = ? AND ip = ?) pair_count, COUNT(*) FILTER (WHERE email = ?) email_count,
                 COUNT(*) FILTER (WHERE ip = ?) ip_count FROM login_failures WHERE at > ?""", email, ip, email, ip, since)
    return row["pair_count"] >= 5 or row["email_count"] >= 20 or row["ip_count"] >= 40


def record_failure(email):
    now = int(time.time())
    q("DELETE FROM login_failures WHERE at < ?", now - 86400)
    insert("login_failures", email=email, ip=request.remote_addr or "", at=now)
    audit("login.failed", f"Failed sign-in for {email[:120]}", user_id=None)
    commit()


def clear_failures(email):
    q("DELETE FROM login_failures WHERE email = ? AND ip = ?", email, request.remote_addr or "")


# --- audit ------------------------------------------------------------------
_CURRENT = object()


def audit(action, summary, matter_id=None, user_id=_CURRENT):
    if user_id is _CURRENT:
        user_id = g.user["id"] if g.get("user") else None
    insert("audit_log", at=utcnow(), user_id=user_id, ip=request.remote_addr or "" if request else "cli",
           action=action, summary=summary, matter_id=matter_id)


# --- request guards ---------------------------------------------------------
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def start_session(user):
    session.clear()
    session.permanent = True
    session.update(uid=user["id"], ver=user["session_version"], seen=int(time.time()))


def guard():
    """Runs before every request: CSRF first, then sign-in."""
    g.user = None
    if current_app.config["FORCE_HTTPS"] and not request.is_secure and request.endpoint != "healthz":
        return redirect(current_app.config["PUBLIC_URL"] + request.full_path.rstrip("?"), 308)
    if request.endpoint == "static":
        return None
    if any("\x00" in v for v in request.values.values()) or any(
            isinstance(v, int) and v > 2**31 - 1 for v in (request.view_args or {}).values()):
        abort(404)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.form.get("csrf", "")
        if not session.get("csrf") or not hmac.compare_digest(sent.encode(), session["csrf"].encode()):
            abort(400, "This form expired. Go back, reload the page and try again.")

    uid = session.get("uid")
    if uid:
        user = one("SELECT * FROM users WHERE id = ? AND active = 1", uid)
        idle = int(time.time()) - session.get("seen", 0)
        if user and user["session_version"] == session.get("ver") and idle < current_app.config["IDLE_MINUTES"] * 60:
            g.user = user
            session["seen"] = int(time.time())
        else:
            session.clear()
            if user:
                flash("You were signed out. Please sign in again.", "info")
    if g.user is None:
        if request.endpoint in PUBLIC:
            return None
        nxt = request.full_path.rstrip("?") if request.method == "GET" else None
        return redirect(url_for("auth.login", next=nxt if nxt != "/" else None))
    if g.user["must_change_password"]:
        if request.endpoint not in ("auth.password", "auth.logout"):
            return redirect(url_for("auth.password"))
    elif current_app.config["REQUIRE_2FA"] and not g.user["totp_enabled"]:
        if request.endpoint not in ("auth.two_factor", "auth.logout"):
            return redirect(url_for("auth.two_factor"))
    return None


def is_attorney():
    return g.user["role"] in ("attorney", "admin")


def attorney_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_attorney():
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# --- matter access ------------------------------------------------------------
def visible(alias="m", user_id=None):
    """SQL condition: restricted matters are visible only to their team, administrators included.

    Every query that touches matter data must use this or get_matter().
    """
    uid = int(user_id if user_id is not None else g.user["id"])
    return (f"({alias}.restricted = 0 OR EXISTS (SELECT 1 FROM matter_team mt "
            f"WHERE mt.matter_id = {alias}.id AND mt.user_id = {uid}))")


def get_matter(matter_id):
    matter = one(f"""SELECT m.*, c.name client_name, u.name responsible_name FROM matters m
                     JOIN clients c ON c.id = m.client_id JOIN users u ON u.id = m.responsible_id
                     WHERE m.id = ? AND {visible()}""", matter_id)
    if matter is None:
        abort(404)
    return matter


def get_child(table, row_id):
    """Fetch a row that hangs off a matter, plus that matter, enforcing access."""
    row = one(f"SELECT * FROM {table} WHERE id = ?", row_id)
    if row is None:
        abort(404)
    return row, get_matter(row["matter_id"])


def matter_users(matter):
    """Active people who may be assigned work on this matter."""
    limit = "AND id IN (SELECT user_id FROM matter_team WHERE matter_id = ?)" if matter["restricted"] else "AND ? > 0"
    return q(f"SELECT * FROM users WHERE active = 1 {limit} ORDER BY name", matter["id"]).fetchall()
