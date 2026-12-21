"""Administrator skill catalogue (FR-15)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from psycopg2.errors import ForeignKeyViolation, UniqueViolation

from crud.yasar_crud import create_skill, delete_skill, list_skills, update_skill

from .auth import role_required, transaction
from .db import query_all

bp = Blueprint("skills", __name__)


def _catalog_page(edit_id=None, error=None):
    with transaction() as conn:
        skills = list_skills(conn, include_inactive=True)
    editing = next((s for s in skills if s["skill_id"] == edit_id), None)
    if edit_id is not None and editing is None:
        abort(404)
    categories = query_all("SELECT category_id, name FROM categories ORDER BY name")
    return render_template(
        "admin_skills.html", skills=skills, categories=categories, editing=editing,
        error=error, form=request.form if error else (editing or {}),
    ), 400 if error else 200


def _save_skill(skill_id=None):
    name = request.form.get("name", "").strip()
    category_id = request.form.get("category_id", type=int)
    if not 1 <= len(name) <= 80:
        return _catalog_page(skill_id, "Enter a skill name between 1 and 80 characters.")
    if request.form.get("category_id") and category_id is None:
        return _catalog_page(skill_id, "Select a valid category.")

    try:
        with transaction() as conn:
            if skill_id is None:
                create_skill(conn, g.user["user_id"], name, category_id)
            else:
                state = request.form.get("is_active")
                if state not in ("1", "0"):
                    abort(400, description="Select an active or inactive status.")
                if not update_skill(conn, skill_id, g.user["user_id"], name, category_id, state == "1"):
                    abort(404)
    except UniqueViolation:
        return _catalog_page(skill_id, "A skill with this name already exists.")
    except ForeignKeyViolation:
        return _catalog_page(skill_id, "Select an existing category.")
    except PermissionError:
        abort(403)
    flash("Skill added." if skill_id is None else "Skill updated.", "success")
    return redirect(url_for("skills.catalog"), code=303)


@bp.route("/admin/skills", methods=["GET", "POST"])
@role_required("admin")
def catalog():
    if request.method == "POST":
        return _save_skill()
    return _catalog_page()


@bp.route("/admin/skills/<int:skill_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def edit(skill_id):
    if request.method == "POST":
        return _save_skill(skill_id)
    return _catalog_page(skill_id)


@bp.post("/admin/skills/<int:skill_id>/delete")
@role_required("admin")
def delete(skill_id):
    try:
        with transaction() as conn:
            result = delete_skill(conn, skill_id, g.user["user_id"])
    except PermissionError:
        abort(403)
    if result is None:
        abort(404)
    if result == "deleted":
        flash("Unused skill deleted.", "success")
    else:
        flash("Skill deactivated. Existing task and profile links were kept.", "success")
    return redirect(url_for("skills.catalog"), code=303)
