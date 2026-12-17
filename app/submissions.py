"""Submissions, revisions, payments and payment reports (Eray Akdemir – FR-10, FR-11, FR-12, NFR-07, NFR-08).

Routes only validate input and call crud/eray_crud.py (raw, parameterised SQL, NFR-10). Every write runs in one
transaction (app.auth.transaction), so approving a version, completing the assignment and the task, releasing the
payment and writing its audit row (NFR-07) succeed or fail together. The notification for the other party
(new_submission, revision_requested, payment_update – FR-14) is written in the same transaction, so it exists exactly
when the event it describes was saved. Deliverable files are stored under
uploads/submissions/<assignment_id>/ with a random unique name; if the database part fails, the files written to
disk are removed again. Access: guest → 401, wrong role → 403, not a party of the assignment → 403, unknown → 404.
"""
import uuid
from pathlib import Path

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for

from crud import eray_crud as ec
from crud.yasar_crud import create_notification

from .auth import login_required, role_required, transaction
from .db import get_conn, query_one

bp = Blueprint("submissions", __name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIR = PROJECT_ROOT / "uploads" / "submissions"
MAX_FILES = 5
PER_PAGE = 20


def _read(fn, *args, **kwargs):
    """Run one read-only crud function on its own connection."""
    conn = get_conn()
    try:
        return fn(conn, *args, **kwargs)
    finally:
        conn.close()


def _deny(assignment_id):
    """404 for an unknown assignment, 403 when it exists but the user is not one of its two parties."""
    if query_one("SELECT 1 FROM assignments WHERE assignment_id = %s", (assignment_id,)) is None:
        abort(404)
    abort(403)


def _clean_name(name):
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return "".join(ch for ch in name if ch >= " ")[:120]


def _check_uploads(files):
    """NFR-08 on the server before anything is written: at least one and at most MAX_FILES files, allowed type by
    extension, size between 1 byte and 10 MB. Returns ([(FileStorage, clean_name, size)], error_or_None)."""
    picked = [f for f in files if f and f.filename]
    if not picked:
        return [], "Attach at least one deliverable file."
    if len(picked) > MAX_FILES:
        return [], f"A version can have at most {MAX_FILES} files."
    checked = []
    for f in picked:
        name = _clean_name(f.filename)
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in ec.ALLOWED_FILE_TYPES:
            return [], f"{name}: file type must be one of {', '.join(ec.ALLOWED_FILE_TYPES)}."
        f.stream.seek(0, 2)
        size = f.stream.tell()
        f.stream.seek(0)
        if not 1 <= size <= ec.MAX_FILE_BYTES:
            return [], f"{name}: file size must be between 1 byte and 10 MB."
        checked.append((f, name, size))
    return checked, None


def _notify(conn, assignment_id, recipient, kind, text):
    """Notification for the client or the freelancer of an assignment, inside the caller's transaction."""
    parties = ec.get_assignment_parties(conn, assignment_id)
    user_id = parties["client_id"] if recipient == "client" else parties["freelancer_id"]
    create_notification(conn, user_id, kind, f"{text} – {parties['title']}"[:255], parties["task_id"])


def _disk_path(file_path):
    """Absolute path of a stored file, only if it lies inside uploads/submissions/."""
    path = (PROJECT_ROOT / file_path).resolve()
    return path if path.is_relative_to(UPLOAD_DIR.resolve()) else None


# ───────────────────────────── submissions (FR-10, FR-11) ─────────────────────────────
@bp.route("/assignments/<int:assignment_id>/submissions")
@login_required
def assignment_submissions(assignment_id):
    """All versions of an assignment with their files; the forms shown depend on the viewer's role and the state."""
    uid = g.user["user_id"]
    conn = get_conn()
    try:
        info = ec.get_assignment_summary(conn, assignment_id, uid)
        versions = ec.list_submissions(conn, assignment_id, uid) if info else None
    finally:
        conn.close()
    if info is None:
        _deny(assignment_id)
    pending = next((v for v in versions if v["status"] == "pending_review"), None)
    can_submit = info["my_role"] == "freelancer" and info["status"] == "active" and pending is None
    return render_template("submissions.html", info=info, versions=versions, pending=pending,
                           can_submit=can_submit, allowed=ec.ALLOWED_FILE_TYPES, max_files=MAX_FILES)


@bp.route("/assignments/<int:assignment_id>/submissions", methods=["POST"])
@role_required("freelancer")
def submit(assignment_id):
    """FR-10: the assigned freelancer uploads a new version (notes + files); the task becomes 'submitted'."""
    notes = request.form.get("notes", "").strip()
    back = redirect(url_for("submissions.assignment_submissions", assignment_id=assignment_id))
    if len(notes) > 5000:
        flash("Notes must be at most 5000 characters.", "error")
        return back
    checked, error = _check_uploads(request.files.getlist("files"))
    if error:
        flash(error, "error")
        return back

    folder = UPLOAD_DIR / str(assignment_id)
    folder.mkdir(parents=True, exist_ok=True)
    written, files = [], []
    for f, name, size in checked:
        stored = f"{uuid.uuid4().hex}_{name}"
        f.save(folder / stored)
        written.append(folder / stored)
        files.append({"file_name": name, "file_path": f"uploads/submissions/{assignment_id}/{stored}",
                      "file_size_bytes": size})
    try:
        with transaction() as conn:          # submission + files + task status + notification in one transaction
            submission_id = ec.create_submission(conn, g.user["user_id"], assignment_id, notes or None, files)
            if submission_id is not None:
                _notify(conn, assignment_id, "client", "new_submission", "A new version is ready for your review")
    except ValueError as e:                  # pending version exists / invalid file (rolled back)
        submission_id, error = None, str(e)
    except Exception:
        for p in written:
            p.unlink(missing_ok=True)
        raise
    if submission_id is None:
        for p in written:
            p.unlink(missing_ok=True)
        flash(error or "You can only submit to your own active assignment.", "error")
        return back
    flash("Your new version was submitted for review.")
    return back


def _assignment_of_submission(submission_id):
    row = query_one("SELECT assignment_id FROM submissions WHERE submission_id = %s", (submission_id,))
    if row is None:
        abort(404)
    return row["assignment_id"]


@bp.route("/submissions/<int:submission_id>/revision", methods=["POST"])
@role_required("client")
def request_revision(submission_id):
    """FR-11: the client sends the pending version back with required feedback; the task returns to 'in_progress'."""
    assignment_id = _assignment_of_submission(submission_id)
    feedback = request.form.get("feedback", "").strip()
    if not 5 <= len(feedback) <= 2000:
        flash("Feedback must be 5–2000 characters so the freelancer knows what to change.", "error")
    else:
        with transaction() as conn:
            ok = ec.request_revision(conn, g.user["user_id"], submission_id, feedback)
            if ok:
                _notify(conn, assignment_id, "freelancer", "revision_requested", "The client requested a revision")
        flash("Revision requested." if ok else "Only the client can review a version that is pending review.",
              "message" if ok else "error")
    return redirect(url_for("submissions.assignment_submissions", assignment_id=assignment_id))


@bp.route("/submissions/<int:submission_id>/approve", methods=["POST"])
@role_required("client")
def approve(submission_id):
    """FR-11 + FR-12: approve → submission, assignment and task completed, payment released and logged (one
    transaction; any error rolls everything back)."""
    assignment_id = _assignment_of_submission(submission_id)
    try:
        with transaction() as conn:
            payment_id = ec.approve_submission(conn, g.user["user_id"], submission_id)
            if payment_id is not None:
                _notify(conn, assignment_id, "freelancer", "payment_update",
                        "Your work was approved and the payment was released to you")
    except RuntimeError as e:                # no held payment → whole transaction rolled back
        flash(f"Approval cancelled: {e}.", "error")
    else:
        if payment_id is None:
            flash("Only the client can approve a version that is pending review.", "error")
        else:
            flash("Work approved. The assignment is completed and the payment was released to the freelancer.")
    return redirect(url_for("submissions.assignment_submissions", assignment_id=assignment_id))


@bp.route("/submission-files/<int:file_id>/delete", methods=["POST"])
@role_required("freelancer")
def delete_file(file_id):
    """The freelancer removes a wrongly uploaded file while the version is still pending review."""
    f = _read(ec.get_submission_file, file_id, g.user["user_id"])
    if f is None:
        abort(404)
    with transaction() as conn:
        n = ec.delete_submission_file(conn, g.user["user_id"], file_id)
    if n:
        path = _disk_path(f["file_path"])
        if path:
            path.unlink(missing_ok=True)
        flash(f"{f['file_name']} was removed.")
    else:
        flash("Files can only be removed while the version is pending review, and a version keeps at least one file.",
              "error")
    return redirect(url_for("submissions.assignment_submissions", assignment_id=f["assignment_id"]))


@bp.route("/submission-files/<int:file_id>")
@login_required
def download_file(file_id):
    f = _read(ec.get_submission_file, file_id, g.user["user_id"])
    if f is None:
        abort(404)
    path = _disk_path(f["file_path"])
    if path is None or not path.is_file():
        abort(404)                           # seed rows only have metadata, no file on disk
    return send_file(path, as_attachment=True, download_name=f["file_name"])


# ───────────────────────────── payments (FR-12, NFR-02, NFR-07) ─────────────────────────────
@bp.route("/payments")
@login_required
def payments():
    """Payment history with the audit log of every payment: own assignments only, admins see all (NFR-02)."""
    page = max(request.args.get("page", 1, type=int), 1)
    rows = _read(ec.get_payment_history, g.user["user_id"], PER_PAGE + 1, (page - 1) * PER_PAGE)
    return render_template("payments.html", rows=rows[:PER_PAGE], has_next=len(rows) > PER_PAGE, page=page)


@bp.route("/payments/<int:assignment_id>/refund", methods=["POST"])
@role_required("admin")
def refund(assignment_id):
    """Admin refunds the held payment of an active assignment: assignment and task are cancelled, the payment is
    refunded and logged, and both parties are notified – all in one transaction."""
    note = request.form.get("note", "").strip()
    if not 5 <= len(note) <= 255:
        flash("Write a reason of 5–255 characters for the refund.", "error")
    else:
        try:
            with transaction() as conn:
                payment_id = ec.refund_payment(conn, g.user["user_id"], assignment_id, note)
                if payment_id is not None:
                    for party in ("client", "freelancer"):
                        _notify(conn, assignment_id, party, "payment_update",
                                "The payment was refunded and the assignment was cancelled by an administrator")
        except RuntimeError as e:            # active assignment without a held payment → nothing is saved
            flash(f"Refund cancelled: {e}.", "error")
        else:
            flash(f"Payment {payment_id} was refunded and logged; the assignment and the task were cancelled."
                  if payment_id else "Only the held payment of an active assignment can be refunded.",
                  "message" if payment_id else "error")
    return redirect(url_for("submissions.payments"))


@bp.route("/payments/summary")
@role_required("freelancer", "admin")
def payment_summary():
    """Q-08: released / held / refunded amounts per month. A freelancer sees their own; an admin chooses one
    freelancer or leaves the filter empty for all freelancers."""
    if g.user["role"] == "freelancer":
        freelancer_id = g.user["user_id"]
    else:
        freelancer_id = request.args.get("freelancer_id", type=int)
    rows = _read(ec.monthly_payment_summary, freelancer_id)
    totals = {k: sum(r[k] for r in rows) for k in ("released", "held", "refunded")}
    return render_template("payment_summary.html", rows=rows, totals=totals, freelancer_id=freelancer_id)


@bp.route("/reports/revisions")
@role_required("admin")
def revision_report():
    """Q-07: assignments that needed more than two revision rounds, grouped by category."""
    return render_template("revision_report.html", rows=_read(ec.revision_analysis))
