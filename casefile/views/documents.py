import base64
import hashlib
import io
import re

from cryptography.fernet import InvalidToken
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, url_for

from ..db import commit, insert, lock, one, rows, update
from ..practice import DOC_CATEGORIES
from ..security import attorney_required, audit, cipher, get_child, get_matter
from ..util import FormError, choice, field, utcnow

bp = Blueprint("documents", __name__)
ALLOWED = {"pdf", "doc", "docx", "rtf", "txt", "odt", "xls", "xlsx", "csv", "ppt", "pptx", "jpg", "jpeg", "png", "gif",
           "tif", "tiff", "heic", "eml", "msg", "mp3", "m4a", "wav", "mp4", "mov", "zip"}


def clean_filename(name):
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", (name or "").replace("\\", "/").split("/")[-1]).strip(" .")
    return name[-150:]


def read_upload():
    upload = request.files.get("file")
    name = clean_filename(upload.filename if upload else "")
    if not name:
        raise FormError("Choose a file to upload.")
    if name.rpartition(".")[2].lower() not in ALLOWED or "." not in name:
        raise FormError("That file type is not accepted.")
    data = upload.read()
    if not data:
        raise FormError("That file is empty.")
    return name, data


def store(document_id, version, name, data):
    """Encrypt and save. Lives in the database because Heroku's disk is wiped on every restart."""
    version_id = insert("document_versions", document_id=document_id, version=version, filename=name, size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(), uploaded_by=g.user["id"], uploaded_at=utcnow())
    # Fernet output is base64 text; storing the raw bytes takes a quarter less space.
    insert("document_blobs", version_id=version_id, content=base64.urlsafe_b64decode(cipher().encrypt(data)))
    commit()


def load(version_id):
    row = one("SELECT content FROM document_blobs WHERE version_id = ?", version_id)
    return cipher().decrypt(base64.urlsafe_b64encode(row["content"]))


def back(matter_id):
    return redirect(url_for("matters.show", matter_id=matter_id, tab="documents"))


@bp.post("/matters/<int:matter_id>/documents")
def upload(matter_id):
    get_matter(matter_id)
    try:
        category = choice("category", "Category", DOC_CATEGORIES)
        name, data = read_upload()
        doc_id = insert("documents", matter_id=matter_id, title=field("title", "Title", limit=200) or name,
                        category=category, created_at=utcnow())
        audit("document.uploaded", f"Uploaded {name}", matter_id)
        store(doc_id, 1, name, data)
    except FormError as e:
        flash(str(e), "error")
    return back(matter_id)


def get_document(document_id):
    doc, matter = get_child("documents", document_id)
    if doc["deleted_at"]:
        abort(404)
    return doc, matter


@bp.route("/documents/<int:document_id>", methods=["GET", "POST"])
def show(document_id):
    doc, matter = get_document(document_id)
    if request.method == "POST":
        try:
            name, data = read_upload()
            lock()
            latest = one("SELECT MAX(version) v FROM document_versions WHERE document_id = ?", document_id)["v"]
            audit("document.version", f"Uploaded version {latest + 1} of {doc['title']}", matter["id"])
            store(document_id, latest + 1, name, data)
            return redirect(url_for("documents.show", document_id=document_id))
        except FormError as e:
            flash(str(e), "error")
    versions = rows("""SELECT v.*, u.name uploader FROM document_versions v JOIN users u ON u.id = v.uploaded_by
                       WHERE document_id = ? ORDER BY version DESC""", document_id)
    return render_template("document.html", doc=doc, matter=matter, versions=versions)


@bp.get("/documents/versions/<int:version_id>/download")
def download(version_id):
    version = one("SELECT * FROM document_versions WHERE id = ?", version_id)
    if not version:
        abort(404)
    _doc, matter = get_document(version["document_id"])
    try:
        data = load(version_id)
    except InvalidToken:
        current_app.logger.exception("Document version %s could not be read", version_id)
        abort(500)
    audit("document.downloaded", f"Downloaded {version['filename']} (version {version['version']})", matter["id"])
    commit()
    return send_file(io.BytesIO(data), as_attachment=True, download_name=version["filename"],
                     mimetype="application/octet-stream")


@bp.post("/documents/<int:document_id>/delete")
@attorney_required
def delete(document_id):
    """Hidden rather than erased: the encrypted content stays in the database."""
    doc, matter = get_document(document_id)
    update("documents", document_id, deleted_at=utcnow())
    audit("document.deleted", f"Removed {doc['title']}", matter["id"])
    commit()
    flash("Document removed from the case. An administrator can restore it.", "success")
    return back(matter["id"])
