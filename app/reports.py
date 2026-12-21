from pathlib import Path

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from crud.yasar_crud import moderation_reviews, remove_review

from .auth import role_required, transaction
from .db import query_all

bp = Blueprint("reports", __name__)

QUERY_FILE = (
    Path(__file__).resolve().parents[1]
    / "sql" / "queries" / "yasar_q09_q10.sql"
)


@bp.get("/admin/reports")
@role_required("admin")
def admin_reports():
    sql = QUERY_FILE.read_text(encoding="utf-8-sig")
    category_sql, marker, moderation_sql = sql.partition("\n-- Q-10 ")
    if not marker:
        raise RuntimeError("Q-10 header is missing from yasar_q09_q10.sql")

    return render_template(
        "admin_reports.html",
        categories=query_all(category_sql),
        flagged_users=query_all(marker + moderation_sql),
    )


def _review_filter():
    page = request.args.get("page", type=int) if "page" in request.args else 1
    assignment_id = request.args.get("assignment_id", type=int)
    if request.args.get("assignment_id") and (not assignment_id or assignment_id < 1):
        abort(400, description="Enter a positive assignment number.")
    if not page or page < 1:
        abort(400, description="Invalid page number.")
    return page, assignment_id


@bp.get("/admin/reviews")
@role_required("admin")
def review_queue():
    page, assignment_id = _review_filter()
    size = 20
    with transaction() as conn:
        rows = moderation_reviews(conn, assignment_id, size + 1, (page - 1) * size)
    return render_template("admin_reviews.html", reviews=rows[:size], page=page,
                           assignment_id=assignment_id, has_next=len(rows) > size)


@bp.post("/admin/reviews/<int:review_id>/hide")
@bp.post("/admin/reviews/<int:review_id>/remove", endpoint="remove_review")
@role_required("admin")
def hide_review(review_id):
    page, assignment_id = _review_filter()
    try:
        with transaction() as conn:
            changed = remove_review(conn, review_id, g.user["user_id"])
    except PermissionError:
        abort(403)
    if not changed:
        abort(404, description="No visible review found.")
    flash("Review hidden. It no longer counts toward ratings.", "success")
    return redirect(url_for("reports.review_queue", page=page, assignment_id=assignment_id), code=303)
