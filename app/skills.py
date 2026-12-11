from contextlib import closing
from secrets import token_urlsafe

from flask import (
    Blueprint, abort, flash, g, redirect,
    render_template, request, session, url_for,
)
from psycopg2.errors import ForeignKeyViolation, UniqueViolation

from crud.yasar_crud import create_skill, list_skills

from .auth import login_required
from .db import get_conn, query_all

bp = Blueprint("skills", __name__)


@bp.route("/admin/skills", methods=["GET", "POST"])
@login_required
def catalog():
    if g.user["role"] != "admin":
        abort(403)

    if request.method == "POST":
        token = session.get("skill_csrf")
        if not token or request.form.get("csrf_token") != token:
            abort(400)

        name = request.form.get("name", "").strip()
        category_id = request.form.get("category_id", type=int)
        if not 1 <= len(name) <= 80:
            flash("Enter a skill name between 1 and 80 characters.", "error")
        elif request.form.get("category_id") and category_id is None:
            flash("Select a valid category.", "error")
        else:
            try:
                with closing(get_conn()) as conn, conn:
                    create_skill(conn, g.user["user_id"], name, category_id)
            except UniqueViolation:
                flash("A skill with this name already exists.", "error")
            except ForeignKeyViolation:
                flash("Select an existing category.", "error")
            else:
                flash("Skill added.", "success")

        return redirect(url_for("skills.catalog"), code=303)

    if "skill_csrf" not in session:
        session["skill_csrf"] = token_urlsafe(32)

    with closing(get_conn()) as conn:
        skills = list_skills(conn, include_inactive=True)

    categories = query_all("SELECT category_id, name FROM categories ORDER BY name")
    return render_template(
        "admin_skills.html",
        skills=skills,
        categories=categories,
        csrf_token=session["skill_csrf"],
    )