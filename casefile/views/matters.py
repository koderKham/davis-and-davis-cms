import json

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import conflicts
from ..db import commit, insert, lock, one, q, rows, update
from ..practice import AREAS, FEE_TYPES, NOTE_KINDS, PARTY_ROLES, STATUSES
from ..security import attorney_required, audit, get_child, get_matter, is_attorney, matter_users, visible
from ..util import FormError, choice, date_field, field, money_field, today, utcnow

bp = Blueprint("matters", __name__, url_prefix="/matters")


def back(matter_id, tab="overview"):
    return redirect(url_for("matters.show", matter_id=matter_id, tab=tab))


def next_number(prefix, table):
    """Next 'PREFIX-0001'. Call lock() first."""
    row = one(f"SELECT MAX(CAST(substr(number, ?) AS INTEGER)) n FROM {table} WHERE number LIKE ?",
              len(prefix) + 2, prefix + "-%")
    return f"{prefix}-{(row['n'] or 0) + 1:04d}"


def sync_limitations(matter_id, due):
    """Keep one critical deadline in step with the matter's limitations date."""
    row = one("SELECT * FROM deadlines WHERE matter_id = ? AND auto = 1", matter_id)
    if row and not due:
        q("DELETE FROM deadlines WHERE id = ?", row["id"])
    elif row and row["due_on"] != due:
        update("deadlines", row["id"], due_on=due, done_at=None, done_by=None)
    elif due and not row:
        insert("deadlines", matter_id=matter_id, kind="Statute of limitations", title="Statute of limitations expires",
               due_on=due, critical=1, auto=1, created_at=utcnow())


def read_form(existing=None):
    area = choice("practice_area", "Practice area", AREAS)
    old = json.loads(existing["details"]) if existing else {}
    details = {}
    for key, label, kind in AREAS[area]["fields"]:
        name = f"{area}__{key}"
        details[key] = (date_field(name, label) or "") if kind == "date" else field(name, label, limit=5000)
    if existing and existing["practice_area"] != area:
        details = {**old, **details}  # keep what was recorded under the previous area
    data = dict(title=field("title", "Case name", True, 200), practice_area=area,
                court=field("court", "Court"), docket=field("docket", "Docket number"), judge=field("judge", "Judge"),
                description=field("description", "Summary", limit=10000),
                limitations_date=date_field("limitations_date", "Limitations date"), details=json.dumps(details))
    if is_attorney() or existing is None:
        data.update(fee_type=choice("fee_type", "Fee type", FEE_TYPES), rate_cents=money_field("rate", "Hourly rate"),
                    fee_terms=field("fee_terms", "Fee terms", limit=1000))
    return data


def form_values(matter):
    v = dict(matter)
    v["rate"] = f"{matter['rate_cents'] / 100:.2f}" if matter["rate_cents"] is not None else ""
    v.update({f"{matter['practice_area']}__{k}": x for k, x in json.loads(matter["details"]).items()})
    return v


@bp.get("/")
def index():
    status, area = request.args.get("status", "active"), request.args.get("area", "")
    sql = f"""SELECT m.*, c.name client_name, u.name responsible_name,
              (SELECT MIN(due_on) FROM deadlines d WHERE d.matter_id = m.id AND d.done_at IS NULL) next_due
              FROM matters m JOIN clients c ON c.id = m.client_id JOIN users u ON u.id = m.responsible_id WHERE {visible()}"""
    args = []
    if status == "active":
        sql += " AND m.status IN ('intake','open','on_hold')"
    elif status in STATUSES:
        sql += " AND m.status = ?"
        args.append(status)
    if area in AREAS:
        sql += " AND m.practice_area = ?"
        args.append(area)
    return render_template("matters.html", matters=rows(sql + " ORDER BY m.id DESC", *args), status=status, area=area)


@bp.route("/new", methods=["GET", "POST"])
def new():
    if request.method == "POST":
        try:
            data = read_form()
            client = one("SELECT id FROM clients WHERE id = ?", request.form.get("client_id", type=int) or 0)
            lawyer = one("SELECT id FROM users WHERE id = ? AND active = 1 AND role != 'staff'",
                         request.form.get("responsible_id", type=int) or 0)
            if not client or not lawyer:
                raise FormError("Choose a client and a responsible attorney.")
            lock()
            matter_id = insert("matters", number=next_number(str(today().year), "matters"), client_id=client["id"],
                               responsible_id=lawyer["id"], stage=AREAS[data["practice_area"]]["stages"][0],
                               created_at=utcnow(), **data)
            for uid in {lawyer["id"], g.user["id"]}:
                insert("matter_team", matter_id=matter_id, user_id=uid)
            sync_limitations(matter_id, data["limitations_date"])
            audit("matter.created", "Created matter", matter_id)
            commit()
            flash("Matter created at intake. Add the other parties, then run the conflict check.", "success")
            return back(matter_id, "parties")
        except FormError as e:
            flash(str(e), "error")
    v = request.form or {"client_id": request.args.get("client_id", ""), "responsible_id": g.user["id"]}
    return render_template("matter_form.html", v=v, matter=None,
                           clients=rows("SELECT id, name FROM clients ORDER BY LOWER(name)"),
                           lawyers=rows("SELECT id, name FROM users WHERE active = 1 AND role != 'staff' ORDER BY name"))


@bp.route("/<int:matter_id>/edit", methods=["GET", "POST"])
def edit(matter_id):
    matter = get_matter(matter_id)
    if request.method == "POST":
        try:
            data = read_form(matter)
            if data["practice_area"] != matter["practice_area"]:
                data["stage"] = AREAS[data["practice_area"]]["stages"][0]
            update("matters", matter_id, **data)
            sync_limitations(matter_id, data["limitations_date"])
            if data["limitations_date"] != matter["limitations_date"]:
                audit("matter.limitations", f"Limitations date changed from {matter['limitations_date'] or 'none'} "
                                            f"to {data['limitations_date'] or 'none'}", matter_id)
            audit("matter.updated", "Edited case details", matter_id)
            commit()
            return back(matter_id)
        except FormError as e:
            flash(str(e), "error")
    return render_template("matter_form.html", v=request.form or form_values(matter), matter=matter)


TABS = ("overview", "parties", "deadlines", "documents", "notes", "billing", "history")


@bp.get("/<int:matter_id>")
def show(matter_id):
    matter = get_matter(matter_id)
    tab = request.args.get("tab", "overview")
    if tab not in TABS:
        abort(404)
    ctx = dict(matter=matter, tab=tab, tabs=TABS, area=AREAS[matter["practice_area"]], conflict=conflicts.state(matter),
               team=rows("SELECT u.* FROM matter_team t JOIN users u ON u.id = t.user_id WHERE t.matter_id = ? ORDER BY u.name", matter_id))
    if tab == "overview":
        ctx["details"] = json.loads(matter["details"])
        ctx["next_deadlines"] = rows("""SELECT * FROM deadlines WHERE matter_id = ? AND done_at IS NULL
                                        ORDER BY due_on, due_time LIMIT 5""", matter_id)
        ctx["others"] = rows("""SELECT * FROM users WHERE active = 1 AND id NOT IN
                                (SELECT user_id FROM matter_team WHERE matter_id = ?) ORDER BY name""", matter_id)
    elif tab == "parties":
        ctx["parties"] = rows("SELECT * FROM parties WHERE matter_id = ? ORDER BY id", matter_id)
        check = ctx["conflict"]["check"]
        ctx["hits"] = json.loads(check["results"]) if check else []
    elif tab == "deadlines":
        ctx["deadlines"] = rows("""SELECT d.*, u.name assigned, x.name finisher FROM deadlines d
                                   LEFT JOIN users u ON u.id = d.assigned_id LEFT JOIN users x ON x.id = d.done_by
                                   WHERE matter_id = ? ORDER BY d.done_at IS NOT NULL, due_on, due_time""", matter_id)
        ctx["people"] = matter_users(matter)
    elif tab == "documents":
        ctx["documents"] = rows("""SELECT d.*, v.id version_id, v.version, v.filename, v.size, v.uploaded_at, u.name uploader
                                   FROM documents d JOIN document_versions v ON v.document_id = d.id
                                   AND v.version = (SELECT MAX(version) FROM document_versions WHERE document_id = d.id)
                                   JOIN users u ON u.id = v.uploaded_by
                                   WHERE d.matter_id = ? AND d.deleted_at IS NULL ORDER BY v.uploaded_at DESC""", matter_id)
    elif tab == "notes":
        ctx["notes"] = rows("""SELECT n.*, u.name author FROM notes n JOIN users u ON u.id = n.user_id
                               WHERE matter_id = ? ORDER BY n.id DESC""", matter_id)
    elif tab == "billing":
        from .billing import matter_billing
        ctx.update(matter_billing(matter))
    elif tab == "history":
        ctx["log"] = rows("""SELECT a.*, u.name who FROM audit_log a LEFT JOIN users u ON u.id = a.user_id
                             WHERE matter_id = ? ORDER BY a.id DESC LIMIT 300""", matter_id)
    return render_template(f"matter_{tab}.html", **ctx)


@bp.post("/<int:matter_id>/status")
def set_status(matter_id):
    lock()
    matter = get_matter(matter_id)
    try:
        status = choice("status", "Status", STATUSES)
        stage = choice("stage", "Stage", AREAS[matter["practice_area"]]["stages"])
        changes = {"stage": stage, "status": status}
        if status != matter["status"]:
            if not is_attorney():
                raise FormError("Only an attorney can change a matter's status.")
            if status in ("open", "on_hold") and not conflicts.state(matter)["cleared"]:
                raise FormError("Run a conflict check covering every current name, and record a decision, before opening this matter.")
            if status in ("closed", "declined"):
                left = one("SELECT COUNT(*) n FROM deadlines WHERE matter_id = ? AND done_at IS NULL", matter_id)["n"]
                if left:
                    raise FormError(f"This matter still has {left} open deadline(s). Complete or delete them first.")
                changes["closed_on"] = today().isoformat()
            else:
                changes["closed_on"] = None
            if status == "open" and not matter["opened_on"]:
                changes["opened_on"] = today().isoformat()
        update("matters", matter_id, **changes)
        audit("matter.status", f"Status {STATUSES[status]}, stage {stage}", matter_id)
        commit()
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id)


# --- team and restriction -------------------------------------------------------
@bp.post("/<int:matter_id>/team")
@attorney_required
def team(matter_id):
    lock()
    matter = get_matter(matter_id)
    action = request.form.get("action")
    person = one("SELECT * FROM users WHERE id = ?", request.form.get("user_id", type=int) or 0)
    try:
        if action == "add" and person and person["active"]:
            q("INSERT INTO matter_team (matter_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING", matter_id, person["id"])
            audit("team.added", f"Added {person['name']} to the team", matter_id)
        elif action == "remove" and person:
            if person["id"] == matter["responsible_id"]:
                raise FormError("Choose another responsible attorney before removing this one.")
            q("DELETE FROM matter_team WHERE matter_id = ? AND user_id = ?", matter_id, person["id"])
            if matter["restricted"]:
                q("UPDATE deadlines SET assigned_id = ? WHERE matter_id = ? AND assigned_id = ? AND done_at IS NULL",
                  matter["responsible_id"], matter_id, person["id"])
            audit("team.removed", f"Removed {person['name']} from the team", matter_id)
        elif action == "lead" and person and person["active"] and person["role"] != "staff":
            q("INSERT INTO matter_team (matter_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING", matter_id, person["id"])
            update("matters", matter_id, responsible_id=person["id"])
            audit("team.lead", f"Responsible attorney is now {person['name']}", matter_id)
        elif action in ("restrict", "unrestrict"):
            if action == "restrict":
                q("INSERT INTO matter_team (matter_id, user_id) VALUES (?, ?) ON CONFLICT DO NOTHING", matter_id, matter["responsible_id"])
                q("""UPDATE deadlines SET assigned_id = ? WHERE matter_id = ? AND done_at IS NULL AND assigned_id IS NOT NULL
                     AND assigned_id NOT IN (SELECT user_id FROM matter_team WHERE matter_id = ?)""", matter["responsible_id"], matter_id, matter_id)
            update("matters", matter_id, restricted=int(action == "restrict"))
            audit("matter.restricted" if action == "restrict" else "matter.unrestricted",
                  "Limited access to the team" if action == "restrict" else "Opened access to the whole firm", matter_id)
        else:
            raise FormError("Choose a person who can take that role.")
        commit()
    except FormError as e:
        flash(str(e), "error")
    if one(f"SELECT 1 FROM matters m WHERE id = ? AND {visible()}", matter_id):
        return back(matter_id)
    return redirect(url_for("matters.index"))


# --- parties and conflicts --------------------------------------------------------
@bp.post("/<int:matter_id>/parties")
def add_party(matter_id):
    get_matter(matter_id)
    try:
        insert("parties", matter_id=matter_id, kind=choice("kind", "Type", ("person", "organization")),
               name=field("name", "Name", True, 200), role=choice("role", "Role", PARTY_ROLES),
               email=field("email", "Email"), phone=field("phone", "Phone"), notes=field("notes", "Notes", limit=2000))
        audit("party.added", f"Added party: {field('name')}", matter_id)
        commit()
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id, "parties")


@bp.post("/parties/<int:party_id>/delete")
@attorney_required
def delete_party(party_id):
    party, matter = get_child("parties", party_id)
    q("DELETE FROM parties WHERE id = ?", party_id)
    audit("party.removed", f"Removed party: {party['name']} ({party['role']})", matter["id"])
    commit()
    return back(matter["id"], "parties")


@bp.post("/<int:matter_id>/conflicts")
def run_conflicts(matter_id):
    matter = get_matter(matter_id)
    terms = conflicts.matter_terms(matter)
    hits = conflicts.search(terms, matter)
    insert("conflict_checks", matter_id=matter_id, terms=json.dumps(terms), results=json.dumps(hits),
           run_by=g.user["id"], run_at=utcnow())
    audit("conflict.run", f"Conflict check on {len(terms)} name(s): {len(hits)} possible match(es)", matter_id)
    commit()
    return back(matter_id, "parties")


@bp.post("/conflicts/<int:check_id>/decide")
@attorney_required
def decide_conflicts(check_id):
    check, matter = get_child("conflict_checks", check_id)
    try:
        latest = conflicts.state(matter)
        if latest["check"]["id"] != check_id or check["decision"] or latest["missing"]:
            raise FormError("Names have changed or a newer check exists. Run the check again.")
        decision = choice("decision", "Decision", ("clear", "waived", "conflict"))
        note = field("note", "Explanation", limit=2000)
        if not note and (decision != "clear" or json.loads(check["results"])):
            raise FormError("Explain the decision: this check found possible matches, or the matter is not simply clear.")
        update("conflict_checks", check_id, decision=decision, decision_note=note, decided_by=g.user["id"], decided_at=utcnow())
        audit("conflict.decided", f"Conflict decision: {decision}", matter["id"])
        commit()
    except FormError as e:
        flash(str(e), "error")
    return back(matter["id"], "parties")


@bp.route("/conflicts", methods=["GET", "POST"])
def conflict_search():
    """Quick search before an intake call. Logged, but not tied to a matter."""
    names, hits = [], None
    if request.method == "POST":
        names = conflicts.aliases(request.form.get("names", "")[:5000])[:50]
        if names:
            hits = conflicts.search(names)
            insert("conflict_checks", terms=json.dumps(names), results=json.dumps(hits), run_by=g.user["id"], run_at=utcnow())
            audit("conflict.search", f"Searched {len(names)} name(s): {len(hits)} possible match(es)")
            commit()
    return render_template("conflicts.html", names=names, hits=hits)


# --- notes ------------------------------------------------------------------------
@bp.post("/<int:matter_id>/notes")
def add_note(matter_id):
    get_matter(matter_id)
    try:
        insert("notes", matter_id=matter_id, user_id=g.user["id"], kind=choice("kind", "Type", NOTE_KINDS),
               body=field("body", "Note", True, 50000), created_at=utcnow())
        audit("note.added", "Added a note", matter_id)
        commit()
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id, "notes")


@bp.post("/notes/<int:note_id>/delete")
def delete_note(note_id):
    note, matter = get_child("notes", note_id)
    if note["user_id"] != g.user["id"] and not is_attorney():
        abort(403)
    q("DELETE FROM notes WHERE id = ?", note_id)
    audit("note.deleted", f"Deleted a note from {note['created_at'][:10]}", matter["id"])
    commit()
    return back(matter["id"], "notes")
