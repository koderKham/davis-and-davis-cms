import logging
import os
from datetime import timedelta
from pathlib import Path

from flask import Flask, g, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from . import practice, util
from .db import close_db, is_postgres, migrate, rollback, setting


def _flag(name, default):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def create_app(overrides=None):
    app = Flask(__name__)
    data = Path(os.environ.get("DATA_DIR", "data")).resolve()
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        DATA_KEY=os.environ.get("DATA_KEY"),
        DATABASE=os.environ.get("DATABASE_URL") or str(data / "casefile.db"),
        ON_HEROKU="DYNO" in os.environ,
        FORCE_HTTPS=_flag("BEHIND_PROXY", "0"),
        TIMEZONE=os.environ.get("FIRM_TIMEZONE", "America/New_York"),
        PUBLIC_URL=os.environ.get("PUBLIC_URL", "http://localhost:5000").rstrip("/"),
        REQUIRE_2FA=_flag("REQUIRE_2FA", "1"),
        IDLE_MINUTES=int(os.environ.get("IDLE_MINUTES", "60")),
        SESSION_COOKIE_SECURE=_flag("SECURE_COOKIES", "1"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=int(os.environ.get("MAX_UPLOAD_MB", "25")) * 1024 * 1024,
        MAX_FORM_MEMORY_SIZE=2 * 1024 * 1024,
        SMTP_HOST=os.environ.get("SMTP_HOST", ""), SMTP_PORT=int(os.environ.get("SMTP_PORT", "587")),
        SMTP_USER=os.environ.get("SMTP_USER", ""), SMTP_PASSWORD=os.environ.get("SMTP_PASSWORD", ""),
        MAIL_FROM=os.environ.get("MAIL_FROM", ""),
        REMINDER_HOUR=int(os.environ.get("REMINDER_HOUR", "7")),
    )
    app.config.update(overrides or {})
    if not app.config["SECRET_KEY"] or not app.config["DATA_KEY"]:
        raise RuntimeError("SECRET_KEY and DATA_KEY are not set. See the README: run scripts/make_keys.py.")
    if not is_postgres(app.config["DATABASE"]):
        if app.config["ON_HEROKU"]:
            raise RuntimeError("DATABASE_URL is not set. Add Heroku Postgres: anything saved to a dyno's disk is lost on restart.")
        with app.app_context():
            migrate()  # on Postgres, the release step in the Procfile does this

    if _flag("BEHIND_PROXY", "0"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    if not app.debug:
        app.logger.setLevel(logging.INFO)

    from . import cli, security
    from .views import admin, auth, billing, calendar, clients, dashboard, documents, matters

    app.before_request(security.guard)
    app.teardown_appcontext(close_db)
    for module in (auth, dashboard, clients, matters, calendar, documents, billing, admin):
        app.register_blueprint(module.bp)
    cli.register(app)

    @app.get("/healthz")
    def healthz():
        return "ok"

    @app.after_request
    def headers(resp):
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; object-src 'none'; "
                                                   "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        if g.get("user"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    app.jinja_env.filters.update(money=util.fmt_money, hours=util.fmt_hours, day=util.fmt_date, clock=util.fmt_time,
                                 stamp=util.fmt_stamp, size=util.fmt_size)
    app.jinja_env.globals.update(csrf_token=security.csrf_token, practice=practice, today=lambda: util.today().isoformat())

    @app.context_processor
    def inject():
        ctx = {"user": g.get("user"), "firm_name": setting("firm_name", "Your firm")}
        if g.get("user"):
            ctx["attorney"] = security.is_attorney()
        return ctx

    messages = {400: "That request could not be accepted.", 403: "Your role does not allow this.",
                404: "Not found, or you do not have access to it.",
                413: "That file is too large.", 500: "Something went wrong. The error has been logged."}

    def failed(err):
        code = getattr(err, "code", 500) or 500
        text = err.description if code == 400 and err.description else messages.get(code, "Something went wrong.")
        try:
            rollback()  # after a database error Postgres refuses queries until this
            return render_template("error.html", code=code, text=text), code
        except Exception:
            app.logger.exception("The error page could not be shown")
            return "Something went wrong. Please try again in a few minutes.", 500

    for code in messages:
        app.register_error_handler(code, failed)
    return app
