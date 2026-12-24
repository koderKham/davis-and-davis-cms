from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..db import commit, insert, one, rows, update
from ..security import audit, visible
from ..util import FormError, choice, field, utcnow

bp = Blueprint("clients", __name__, url_prefix="/clients")


def read_form():
    return dict(kind=choice("kind", "Type", ("person", "organization")), name=field("name", "Name", True, 200),
                aliases=field("aliases", "Other names", limit=2000), email=field("email", "Email", limit=200),
                phone=field("phone", "Phone", limit=60), address=field("address", "Address", limit=500),
                notes=field("notes", "Notes", limit=5000))


def get_client(client_id):
    client = one("SELECT * FROM clients WHERE id = ?", client_id)
    if client is None:
        abort(404)
    return client


@bp.get("/")
def index():
    clients = rows(f"""SELECT c.*, (SELECT COUNT(*) FROM matters m WHERE m.client_id = c.id AND m.status IN ('intake','open','on_hold')
                       AND {visible()}) active FROM clients c ORDER BY LOWER(c.name)""")
    return render_template("clients.html", clients=clients)


@bp.route("/new", methods=["GET", "POST"])
def new():
    if request.method == "POST":
        try:
            client_id = insert("clients", created_at=utcnow(), **read_form())
            audit("client.created", f"Added client #{client_id}")
            commit()
            return redirect(url_for("clients.show", client_id=client_id))
        except FormError as e:
            flash(str(e), "error")
    return render_template("client_form.html", v=request.form, client=None)


@bp.get("/<int:client_id>")
def show(client_id):
    client = get_client(client_id)
    matters = rows(f"SELECT m.* FROM matters m WHERE m.client_id = ? AND {visible()} ORDER BY m.id DESC", client_id)
    return render_template("client.html", client=client, matters=matters)


@bp.route("/<int:client_id>/edit", methods=["GET", "POST"])
def edit(client_id):
    client = get_client(client_id)
    if request.method == "POST":
        try:
            update("clients", client_id, **read_form())
            audit("client.updated", f"Edited client #{client_id}")
            commit()
            return redirect(url_for("clients.show", client_id=client_id))
        except FormError as e:
            flash(str(e), "error")
    return render_template("client_form.html", v=request.form or client, client=client)
