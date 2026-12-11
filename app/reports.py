from pathlib import Path

from flask import Blueprint, abort, g, render_template

from .auth import login_required
from .db import query_all

bp = Blueprint("reports", __name__)

QUERY_FILE = (
    Path(__file__).resolve().parents[1]
    / "sql" / "queries" / "yasar_q09_q10.sql"
)


@bp.get("/admin/reports")
@login_required
def admin_reports():
    if g.user["role"] != "admin":
        abort(403)

    sql = QUERY_FILE.read_text(encoding="utf-8-sig")
    category_sql, marker, moderation_sql = sql.partition("\n-- Q-10 ")
    if not marker:
        raise RuntimeError("Q-10 header is missing from yasar_q09_q10.sql")

    return render_template(
        "admin_reports.html",
        categories=query_all(category_sql),
        flagged_users=query_all(marker + moderation_sql),
    )