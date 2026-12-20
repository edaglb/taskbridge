"""Proposals, proposal comparison, acceptance, dashboard, portfolio and disputes (Edagül Beğre – FR-02 portfolio part,
FR-07, FR-08, FR-09, FR-15 disputes part).

Routes only validate the form and call crud/edagul_crud.py (raw, parameterised SQL – NFR-09/NFR-10). Every write runs
inside app.auth.transaction(), so a multi-statement action is one COMMIT or one ROLLBACK (NFR-05). Access control
follows app/auth.py: guest → 401, wrong role → 403, somebody else's record → 404 (the record is simply "not found").
"""
from decimal import Decimal, InvalidOperation

import psycopg2.errors
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from crud import edagul_crud as ec
from crud.yasar_crud import create_notification

from .auth import login_required, role_required, transaction
from .db import get_conn

bp = Blueprint("proposals", __name__)

DISPUTES_PER_PAGE = 50

MAX_PRICE = Decimal("1000000")


def _read(func, *args):
    """Run one read-only CRUD function on its own short-lived connection."""
    conn = get_conn()
    try:
        return func(conn, *args)
    finally:
        conn.close()


# ───────────────────────────── validation ─────────────────────────────
def validate_proposal(form):
    """Server-side validation, one message per invalid field (NFR-06). Returns (values, errors)."""
    errors, v = {}, {}
    try:
        v["price"] = Decimal(form.get("price", "").strip().replace(",", "."))
        if not Decimal("0.01") <= v["price"] <= MAX_PRICE:
            errors["price"] = "Price must be between 0.01 and 1,000,000."
        elif v["price"].as_tuple().exponent < -2:
            errors["price"] = "Use at most two decimal places."
    except InvalidOperation:
        errors["price"] = "Enter the price as a number."
    try:
        v["delivery_days"] = int(form.get("delivery_days", "").strip())
        if not 1 <= v["delivery_days"] <= 365:
            errors["delivery_days"] = "Delivery time must be 1–365 days."
    except ValueError:
        errors["delivery_days"] = "Enter the delivery time as a whole number of days."
    v["cover_letter"] = form.get("cover_letter", "").strip()
    if not 20 <= len(v["cover_letter"]) <= 2000:
        errors["cover_letter"] = "Cover letter must be 20–2000 characters."
    return v, errors


# ───────────────────────────── freelancer: submit / edit / withdraw (FR-07) ─────────────────────────────
@bp.route("/tasks/<int:task_id>/propose", methods=["GET", "POST"])
@role_required("freelancer")
def propose(task_id):
    task = _read(ec.get_task_for_proposal, task_id)
    if task is None:
        abort(404)
    existing = _read(ec.find_my_proposal, task_id, g.user["user_id"])
    if existing:
        flash("You have already sent a proposal for this task. You can edit it while it is pending.", "error")
        return redirect(url_for("proposals.my_proposals"))
    if task["status"] != "open":
        flash("This task is no longer open for proposals.", "error")
        return redirect(url_for("main.task_detail", task_id=task_id))

    errors, values = {}, {}
    if request.method == "POST":
        values, errors = validate_proposal(request.form)
        if not errors:
            try:
                with transaction() as conn:                      # INSERT proposal + notification = one transaction
                    pid = ec.create_proposal(conn, task_id, g.user["user_id"], values["price"],
                                             values["delivery_days"], values["cover_letter"])
                    if pid is not None:
                        create_notification(conn, task["client_id"], "new_proposal",
                                            f"New proposal from {g.user['display_name']} on '{task['title']}'"[:255], task_id)
            except psycopg2.errors.UniqueViolation:             # UNIQUE (task_id, freelancer_id): double click / second tab
                flash("You have already sent a proposal for this task.", "error")
                return redirect(url_for("proposals.my_proposals"))
            if pid is None:
                flash("The task is closed or your account cannot bid on it.", "error")
                return redirect(url_for("main.task_detail", task_id=task_id))
            flash("Proposal sent.")
            return redirect(url_for("proposals.my_proposals"))
        values = request.form
    return render_template("proposal_form.html", task=task, proposal=None, errors=errors, values=values,
                           action=url_for("proposals.propose", task_id=task_id)), (400 if errors else 200)


@bp.route("/my-proposals")
@role_required("freelancer")
def my_proposals():
    rows = _read(ec.list_proposals_for_freelancer, g.user["user_id"])
    return render_template("my_proposals.html", proposals=rows)


@bp.route("/proposals/<int:proposal_id>/edit", methods=["GET", "POST"])
@role_required("freelancer")
def edit_proposal(proposal_id):
    proposal = _read(ec.get_proposal, proposal_id, g.user["user_id"])
    if proposal is None:
        abort(404)
    if proposal["status"] != "pending":
        flash("Only a pending proposal can be edited.", "error")
        return redirect(url_for("proposals.my_proposals"))
    errors, values = {}, proposal
    if request.method == "POST":
        values, errors = validate_proposal(request.form)
        if not errors:
            with transaction() as conn:
                changed = ec.update_proposal(conn, proposal_id, g.user["user_id"], values["price"],
                                             values["delivery_days"], values["cover_letter"])
            flash("Proposal updated." if changed else "The proposal is no longer pending, nothing was changed.",
                  "message" if changed else "error")
            return redirect(url_for("proposals.my_proposals"))
        values = request.form
    task = {"task_id": proposal["task_id"], "title": proposal["task_title"]}
    return render_template("proposal_form.html", task=task, proposal=proposal, errors=errors, values=values,
                           action=url_for("proposals.edit_proposal", proposal_id=proposal_id)), (400 if errors else 200)


@bp.route("/proposals/<int:proposal_id>/withdraw", methods=["POST"])
@role_required("freelancer")
def withdraw(proposal_id):
    with transaction() as conn:
        changed = ec.withdraw_proposal(conn, proposal_id, g.user["user_id"])
    flash("Proposal withdrawn." if changed else "Only your own pending proposals can be withdrawn.",
          "message" if changed else "error")
    return redirect(url_for("proposals.my_proposals"))


# ───────────────────────────── client: compare, shortlist, accept (FR-08) ─────────────────────────────
@bp.route("/tasks/<int:task_id>/proposals")
@role_required("client")
def compare(task_id):
    """Q-05 – proposals of the client's own task with rating, completed jobs and price difference."""
    task = _read(ec.get_task_for_proposal, task_id)
    if task is None or task["client_id"] != g.user["user_id"]:
        abort(404)
    rows = _read(ec.compare_proposals, task_id, g.user["user_id"])
    return render_template("task_proposals.html", task=task, rows=rows)


@bp.route("/proposals/<int:proposal_id>/shortlist", methods=["POST"])
@role_required("client")
def shortlist(proposal_id):
    flag = request.form.get("flag", "1") == "1"
    parties = _read(ec.get_proposal_parties, proposal_id)
    with transaction() as conn:
        changed = ec.shortlist_proposal(conn, proposal_id, g.user["user_id"], flag)
    if not changed:
        flash("Only pending proposals on your own tasks can be shortlisted.", "error")
    return redirect(url_for("proposals.compare", task_id=parties["task_id"]) if parties else url_for("main.tasks"))


@bp.route("/proposals/<int:proposal_id>/accept", methods=["POST"])
@role_required("client")
def accept(proposal_id):
    """One transaction: proposal accepted, others rejected, assignment created, task in progress, payment held + log."""
    parties = _read(ec.get_proposal_parties, proposal_id)
    if parties is None or parties["client_id"] != g.user["user_id"]:
        abort(404)
    with transaction() as conn:
        assignment_id = ec.accept_proposal(conn, proposal_id, g.user["user_id"])
        if assignment_id is not None:
            create_notification(conn, parties["freelancer_id"], "proposal_accepted",
                                f"Your proposal on '{parties['title']}' was accepted."[:255], parties["task_id"])
    if assignment_id is None:
        flash("This proposal can no longer be accepted (it is not pending or the task is not open).", "error")
        return redirect(url_for("proposals.compare", task_id=parties["task_id"]))
    flash(f"Proposal accepted. Assignment #{assignment_id} started and the payment is held.")
    return redirect(url_for("proposals.dashboard"))


# ───────────────────────────── dashboard (FR-09) ─────────────────────────────
@bp.route("/dashboard")
@login_required
def dashboard():
    """Q-06 – active and past assignments of the logged-in client or freelancer."""
    rows = _read(ec.dashboard, g.user["user_id"])
    return render_template("dashboard.html", rows=rows)


# ───────────────────────────── portfolio (FR-02) ─────────────────────────────
def validate_portfolio(form):
    errors, v = {}, {}
    v["title"] = form.get("title", "").strip()
    if not 2 <= len(v["title"]) <= 150:
        errors["title"] = "Title must be 2–150 characters."
    v["description"] = form.get("description", "").strip() or None
    if v["description"] and len(v["description"]) > 2000:
        errors["description"] = "Description must be at most 2000 characters."
    v["project_url"] = form.get("project_url", "").strip() or None
    if v["project_url"] and (not v["project_url"].lower().startswith(("http://", "https://")) or len(v["project_url"]) > 500):
        errors["project_url"] = "The link must start with http:// or https:// (max 500 characters)."
    return v, errors


@bp.route("/portfolio", methods=["GET", "POST"])
@role_required("freelancer")
def portfolio():
    errors, values = {}, {}
    if request.method == "POST":
        values, errors = validate_portfolio(request.form)
        if not errors:
            with transaction() as conn:
                ec.create_portfolio_item(conn, g.user["user_id"], values["title"], values["description"], values["project_url"])
            flash("Portfolio item added.")
            return redirect(url_for("proposals.portfolio"))
        values = request.form
    items = _read(ec.list_portfolio_items, g.user["user_id"])
    return render_template("portfolio.html", items=items, errors=errors, values=values), (400 if errors else 200)


@bp.route("/portfolio/<int:item_id>/edit", methods=["POST"])
@role_required("freelancer")
def portfolio_edit(item_id):
    values, errors = validate_portfolio(request.form)
    if errors:
        flash(" ".join(errors.values()), "error")
    else:
        with transaction() as conn:
            changed = ec.update_portfolio_item(conn, item_id, g.user["user_id"], values["title"],
                                               values["description"], values["project_url"])
        flash("Portfolio item updated." if changed else "Portfolio item not found.", "message" if changed else "error")
    return redirect(url_for("proposals.portfolio"))


@bp.route("/portfolio/<int:item_id>/delete", methods=["POST"])
@role_required("freelancer")
def portfolio_delete(item_id):
    with transaction() as conn:
        changed = ec.delete_portfolio_item(conn, item_id, g.user["user_id"])
    flash("Portfolio item deleted." if changed else "Portfolio item not found.", "message" if changed else "error")
    return redirect(url_for("proposals.portfolio"))


# ───────────────────────────── disputes (FR-15, assignments of FR-08/FR-09) ─────────────────────────────
@bp.route("/assignments/<int:assignment_id>/dispute", methods=["GET", "POST"])
@login_required
def open_dispute(assignment_id):
    assignment = _read(ec.get_assignment_for_party, assignment_id, g.user["user_id"])
    if assignment is None:
        abort(404)                                              # not a party of this assignment
    error = None
    if request.method == "POST":
        reason = request.form.get("reason", "").strip()
        if not 20 <= len(reason) <= 2000:
            error = "Describe the problem in 20–2000 characters."
        else:
            with transaction() as conn:
                dispute_id = ec.open_dispute(conn, assignment_id, g.user["user_id"], reason)
            flash(f"Dispute #{dispute_id} opened. An administrator will review it." if dispute_id
                  else "The dispute could not be opened.", "message" if dispute_id else "error")
            return redirect(url_for("proposals.disputes"))
    return render_template("dispute_form.html", assignment=assignment, error=error,
                           reason=request.form.get("reason", "")), (400 if error else 200)


@bp.route("/disputes")
@login_required
def disputes():
    """Admins see the queue (newest first, 50 per page), everybody else sees the disputes of their own assignments."""
    status = request.args.get("status", "open")
    page = max(request.args.get("page", 1, type=int), 1)
    has_next = False
    if g.user["role"] == "admin":
        if status not in ("open", "resolved", "dismissed"):
            abort(404)
        rows = _read(ec.list_disputes, status, DISPUTES_PER_PAGE + 1, (page - 1) * DISPUTES_PER_PAGE)
        has_next, rows = len(rows) > DISPUTES_PER_PAGE, rows[:DISPUTES_PER_PAGE]
    else:
        rows = _read(ec.list_disputes_for_user, g.user["user_id"])
    return render_template("disputes.html", rows=rows, status=status, page=page, has_next=has_next)


@bp.route("/disputes/<int:dispute_id>/resolve", methods=["POST"])
@role_required("admin")
def resolve_dispute(dispute_id):
    """Close a dispute. The administrator may also decide the money in the SAME transaction: "refund" cancels the active
    assignment and refunds the held payment (client wins), "release" approves the latest version, completes the
    assignment and releases the payment (freelancer wins). payment_logs gets an audit row and both parties are
    notified – either everything is saved or nothing (a failed payment step leaves the dispute open)."""
    status = request.form.get("status")
    note = request.form.get("resolution_note", "").strip()
    payment = request.form.get("payment", "")
    if status not in ("resolved", "dismissed") or not 5 <= len(note) <= 2000:
        flash("Choose resolved or dismissed and write a resolution note of at least 5 characters.", "error")
        return redirect(url_for("proposals.disputes"))
    if payment not in ("", "refund", "release") or (payment and status != "resolved"):
        flash("A payment decision (refund or release) is only possible when the dispute is marked as resolved.", "error")
        return redirect(url_for("proposals.disputes"))
    dispute = _read(ec.get_dispute, dispute_id)
    if dispute is None:
        abort(404)
    changed = done = False
    try:
        with transaction() as conn:
            changed = ec.resolve_dispute(conn, dispute_id, g.user["user_id"], status, note)
            if changed and payment == "refund":
                done = ec.cancel_assignment_as_admin(conn, dispute["assignment_id"], g.user["user_id"],
                                                     f"Refund after dispute #{dispute_id}")
            elif changed and payment == "release":
                done = ec.release_payment_as_admin(conn, dispute["assignment_id"], g.user["user_id"],
                                                   f"Released after dispute #{dispute_id}") is not None
            if changed and payment and not done:
                raise ValueError("payment step not possible")            # rolls the whole transaction back
    except (ValueError, RuntimeError):
        flash("Nothing was saved: the payment can only be changed while the assignment is active "
              "(releasing it also needs a submitted version).", "error")
        return redirect(url_for("proposals.disputes"))
    if not changed:
        flash("The dispute was not found or is already closed.", "error")
    elif payment == "refund":
        flash("Dispute closed. The assignment was cancelled and the payment refunded to the client.")
    elif payment == "release":
        flash("Dispute closed. The latest version was approved, the assignment completed and the payment released to the freelancer.")
    else:
        flash("Dispute closed.")
    return redirect(url_for("proposals.disputes"))
