"""Post, edit, cancel/delete tasks, attachments and the client's task overview (Salih Hafızoğlu – FR-04, FR-06),
plus the admin pages for categories and task moderation (FR-15).

Routes only validate input and call crud/salih_crud.py (raw, parameterised SQL, NFR-09/NFR-10). Every write runs in one
transaction (app.auth.transaction). Uploaded files are stored under uploads/tasks/ with a random unique name; if the
database part fails, the files written to disk are removed again. Access: guest → 401, wrong role → 403,
another client's task → 403, unknown task → 404 (NFR-01 style of app/auth.py).
"""
import os
import re
import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg2
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, url_for
from psycopg2.errors import UniqueViolation

from crud import salih_crud as sc
from crud.yasar_crud import list_skills

from .auth import role_required, transaction
from .db import get_conn

bp = Blueprint("tasks", __name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIR = PROJECT_ROOT / "uploads" / "tasks"
MAX_FILES = 5
MAX_BUDGET = Decimal("1000000")
MAX_DEADLINE_DAYS = 730


@contextmanager
def read_conn():
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


# ───────────────────────────── helpers ─────────────────────────────
def _form_choices(conn):
    return sc.list_active_categories(conn), list_skills(conn)


def _validate_task_form(form, categories, skills, original=None):
    """Server-side validation, one message per invalid field (NFR-06). Returns (values, errors)."""
    errors, v = {}, {}
    v["title"] = form.get("title", "").strip()
    if not 5 <= len(v["title"]) <= 150:
        errors["title"] = "Title must be 5–150 characters."
    v["description"] = form.get("description", "").strip()
    if not 20 <= len(v["description"]) <= 5000:
        errors["description"] = "Description must be 20–5000 characters."

    v["category_id"] = form.get("category_id", type=int)
    if v["category_id"] not in {c["category_id"] for c in categories}:
        errors["category_id"] = "Choose an active category."

    raw_skills = form.getlist("skill_ids")
    try:
        v["skill_ids"] = sorted({int(s) for s in raw_skills})
    except ValueError:
        v["skill_ids"] = []
    allowed = {s["skill_id"] for s in skills} | set((original or {}).get("skill_ids", []))
    if not v["skill_ids"]:
        errors["skill_ids"] = "Choose at least one required skill."
    elif len(v["skill_ids"]) > 10:
        errors["skill_ids"] = "Choose at most 10 skills."
    elif not set(v["skill_ids"]) <= allowed:
        errors["skill_ids"] = "One of the chosen skills is not available."

    try:
        v["budget"] = Decimal(form.get("budget", "").strip()).quantize(Decimal("0.01"))
        if not Decimal("1") <= v["budget"] <= MAX_BUDGET:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        v["budget"] = None
        errors["budget"] = "Budget must be a number between 1 and 1,000,000."

    today = date.today()
    try:
        v["deadline"] = date.fromisoformat(form.get("deadline", "").strip())
    except ValueError:
        v["deadline"] = None
        errors["deadline"] = "Enter a valid deadline (YYYY-MM-DD)."
    else:
        unchanged = original is not None and v["deadline"] == original["deadline"]
        if not unchanged and v["deadline"] < today:
            errors["deadline"] = "The deadline cannot be in the past."
        elif original is not None and v["deadline"] < original["created_at"].date():
            errors["deadline"] = "The deadline cannot be before the day the task was posted."
        elif v["deadline"] > today + timedelta(days=MAX_DEADLINE_DAYS):
            errors["deadline"] = "The deadline must be within two years."
    return v, errors


def _clean_name(name):
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return re.sub(r"[\x00-\x1f]", "", name)


def _check_uploads(files, existing=0):
    """NFR-08 on the server: type by extension, size 1 byte – 10 MB, at most MAX_FILES files per task.
    Returns ([(FileStorage, clean_name, size)], error_message_or_None). Nothing is written yet."""
    picked = [f for f in files if f and f.filename]
    if len(picked) + existing > MAX_FILES:
        return [], f"A task can have at most {MAX_FILES} attachments."
    checked = []
    for f in picked:
        name = _clean_name(f.filename)
        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)
        try:
            sc.validate_attachment(name, size)
        except sc.TaskError as e:
            return [], str(e)
        checked.append((f, name, size))
    return checked, None


def _save_files(checked):
    """Write the checked files to uploads/tasks/<random>.<ext>; returns metadata dicts for create_task_full."""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    saved = []
    try:
        for f, name, size in checked:
            ext = name.rsplit(".", 1)[-1].lower()
            rel = f"uploads/tasks/{uuid.uuid4().hex}.{ext}"
            f.save(PROJECT_ROOT / rel)
            saved.append({"file_name": name, "file_path": rel, "file_size_bytes": size})
    except OSError:
        _remove_files(s["file_path"] for s in saved)
        raise
    return saved


def _abs_upload_path(rel):
    """Absolute path of a stored file; None if the stored path would point outside uploads/."""
    path = (PROJECT_ROOT / rel).resolve()
    root = (PROJECT_ROOT / "uploads").resolve()
    return path if root in path.parents else None


def _remove_files(rel_paths):
    for rel in rel_paths:
        path = _abs_upload_path(rel)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                current_app.logger.warning("could not delete %s", rel)


def _own_task(conn, task_id):
    """The task for an owner page: 404 if it does not exist, 403 if it belongs to another client."""
    task = sc.get_task_full(conn, task_id)
    if task is None:
        abort(404)
    if task["client_id"] != g.user["user_id"]:
        abort(403)
    return task


# ───────────────────────────── FR-04: post a task ─────────────────────────────
@bp.route("/tasks/new", methods=["GET", "POST"])
@role_required("client")
def create():
    with read_conn() as conn:
        categories, skills = _form_choices(conn)
    errors = {}
    if request.method == "POST":
        values, errors = _validate_task_form(request.form, categories, skills)
        checked, file_error = _check_uploads(request.files.getlist("attachments"))
        if file_error:
            errors["attachments"] = file_error
        if not errors:
            saved = _save_files(checked)
            try:
                with transaction() as conn:          # task + task_skills + task_attachments: one transaction
                    task_id = sc.create_task_full(conn, g.user["user_id"], values["category_id"], values["title"],
                                                  values["description"], values["budget"], values["deadline"],
                                                  values["skill_ids"], saved)
            except sc.TaskError as e:
                _remove_files(s["file_path"] for s in saved)
                errors[e.field] = str(e)
            except psycopg2.Error:
                _remove_files(s["file_path"] for s in saved)
                current_app.logger.exception("create_task_full failed")
                errors["form"] = "The task could not be saved. Nothing was stored; please try again."
            else:
                flash(f"Task posted with {len(values['skill_ids'])} skill(s) and {len(saved)} attachment(s).")
                return redirect(url_for("main.task_detail", task_id=task_id))
        if request.files and any(f.filename for f in request.files.getlist("attachments")) and errors:
            errors.setdefault("attachments", "Please choose your files again.")
        flash("Please correct the marked fields.", "error")
    form = request.form
    selected = {int(s) for s in form.getlist("skill_ids") if s.isdigit()}
    return render_template("task_form.html", mode="create", task=None, form=form, selected=selected,
                           categories=categories, skills=skills, attachments=[], errors=errors,
                           allowed=sc.ALLOWED_FILE_TYPES, max_files=MAX_FILES, today=date.today().isoformat()), \
        (400 if errors else 200)


# ───────────────────────────── FR-04: edit an open task ─────────────────────────────
@bp.route("/tasks/<int:task_id>/edit", methods=["GET", "POST"])
@role_required("client")
def edit(task_id):
    with read_conn() as conn:
        task = _own_task(conn, task_id)
        categories, skills = _form_choices(conn)
        current_skills = sc.list_task_skills(conn, task_id)
        attachments = sc.list_task_attachments(conn, task_id)
    if task["status"] != "open":
        flash(f"Only open tasks can be edited; this task is {task['status']}.", "error")
        return redirect(url_for("main.task_detail", task_id=task_id))
    # a category deactivated by an admin stays selectable for the task that already uses it (not offered to others)
    if not task["category_active"]:
        categories = categories + [{"category_id": task["category_id"], "name": f"{task['category']} (inactive)"}]
    # keep skills that are linked already (even if an admin deactivated them) in the choice list
    known = {s["skill_id"] for s in skills}
    skills = skills + [s for s in current_skills if s["skill_id"] not in known]
    original = {"deadline": task["deadline"], "created_at": task["created_at"],
                "skill_ids": [s["skill_id"] for s in current_skills]}

    errors = {}
    if request.method == "POST":
        values, errors = _validate_task_form(request.form, categories, skills, original)
        checked, file_error = _check_uploads(request.files.getlist("attachments"), existing=len(attachments))
        if file_error:
            errors["attachments"] = file_error
        if not errors:
            saved = _save_files(checked)
            try:
                with transaction() as conn:          # UPDATE task + replace skills + new attachments together
                    uid = g.user["user_id"]
                    if sc.update_task(conn, task_id, uid, values["category_id"], values["title"],
                                      values["description"], values["budget"], values["deadline"]) != 1:
                        raise sc.TaskError("form", "This task can no longer be edited (it is not open any more).")
                    if sc.replace_task_skills(conn, task_id, uid, values["skill_ids"]) is None:
                        raise sc.TaskError("form", "This task can no longer be edited (it is not open any more).")
                    for a in saved:
                        if sc.add_task_attachment(conn, task_id, uid, a["file_name"], a["file_path"],
                                                  a["file_size_bytes"]) is None:
                            raise sc.TaskError("attachments", "The attachment could not be saved.")
            except (sc.TaskError, ValueError) as e:
                _remove_files(s["file_path"] for s in saved)
                errors[getattr(e, "field", "form")] = str(e)
            except psycopg2.Error:
                _remove_files(s["file_path"] for s in saved)
                current_app.logger.exception("edit task failed")
                errors["form"] = "The changes could not be saved. Nothing was changed; please try again."
            else:
                flash("Task updated." + (f" {len(saved)} attachment(s) added." if saved else ""))
                return redirect(url_for("main.task_detail", task_id=task_id))
        flash("Please correct the marked fields.", "error")
        form = request.form
        selected = {int(s) for s in form.getlist("skill_ids") if s.isdigit()}
    else:
        form = {"title": task["title"], "description": task["description"], "category_id": str(task["category_id"]),
                "budget": str(task["budget"]), "deadline": task["deadline"].isoformat()}
        selected = set(original["skill_ids"])
    return render_template("task_form.html", mode="edit", task=task, form=form, selected=selected,
                           categories=categories, skills=skills, attachments=attachments, errors=errors,
                           allowed=sc.ALLOWED_FILE_TYPES, max_files=MAX_FILES, today=date.today().isoformat()), \
        (400 if errors else 200)


@bp.route("/tasks/<int:task_id>/attachments/<int:attachment_id>/delete", methods=["POST"])
@role_required("client")
def delete_attachment(task_id, attachment_id):
    with read_conn() as conn:
        _own_task(conn, task_id)
        att = sc.get_task_attachment(conn, attachment_id)
    if att is None or att["task_id"] != task_id:
        abort(404)
    with transaction() as conn:
        n = sc.delete_task_attachment(conn, attachment_id, g.user["user_id"])
    if n:
        _remove_files([att["file_path"]])                       # after COMMIT: the row is really gone
        flash(f"Attachment “{att['file_name']}” deleted.")
    else:
        flash("Attachments can only be removed while the task is open.", "error")
    return redirect(url_for("tasks.edit", task_id=task_id) if n else url_for("main.task_detail", task_id=task_id))


# ───────────────────────────── FR-04: cancel or delete ─────────────────────────────
@bp.route("/tasks/<int:task_id>/delete", methods=["POST"])
@role_required("client")
def delete(task_id):
    with read_conn() as conn:
        task = _own_task(conn, task_id)
        files = [a["file_path"] for a in sc.list_task_attachments(conn, task_id)]
    if task["status"] != "open":
        flash(f"Only open tasks can be cancelled here; this task is {task['status']}.", "error")
        return redirect(url_for("main.task_detail", task_id=task_id))
    with transaction() as conn:          # DELETE (no proposals) or cancel + reject pending proposals: one transaction
        result = sc.delete_task(conn, task_id, g.user["user_id"])
    if result == "deleted":
        _remove_files(files)                                    # rows cascaded; remove the files too
        flash(f"Task “{task['title']}” deleted (it had no proposals).")
        return redirect(url_for("tasks.my_tasks"))
    if result == "cancelled":
        flash(f"Task “{task['title']}” cancelled; its pending proposals were rejected.")
        return redirect(url_for("main.task_detail", task_id=task_id))
    flash("This task could not be cancelled (it is no longer open).", "error")
    return redirect(url_for("main.task_detail", task_id=task_id))


# ───────────────────────────── attachment download ─────────────────────────────
@bp.route("/tasks/<int:task_id>/attachments/<int:attachment_id>")
def download_attachment(task_id, attachment_id):
    with read_conn() as conn:
        att = sc.get_task_attachment(conn, attachment_id)
    if att is None or att["task_id"] != task_id or att["is_removed"]:
        abort(404)
    path = _abs_upload_path(att["file_path"])
    if path is None or not path.is_file():
        abort(404)                       # e.g. seed rows only have metadata, no file on disk
    return send_file(path, as_attachment=True, download_name=att["file_name"])


# ───────────────────────────── FR-06: my tasks (Q-04) ─────────────────────────────
@bp.route("/my-tasks")
@role_required("client")
def my_tasks():
    status = request.args.get("status", "")
    if status not in sc.TASK_STATUSES:
        status = ""
    uid = g.user["user_id"]
    with read_conn() as conn:
        summary = sc.client_status_summary(conn, uid)                     # Q-04 (a)
        waiting = sc.client_open_tasks_without_proposals(conn, uid)       # Q-04 (b)
        rows = sc.list_tasks_for_client(conn, uid, status or None)
    return render_template("my_tasks.html", summary=summary, waiting=waiting, rows=rows, status=status,
                           statuses=sc.TASK_STATUSES)


# ───────────────────────────── FR-15: admin category management ─────────────────────────────
def _validate_category(form):
    """Name required, 1–80 characters (VARCHAR(80) UNIQUE); description optional. Returns (values, errors)."""
    v = {"name": form.get("name", "").strip(), "description": form.get("description", "").strip() or None}
    errors = {}
    if not 1 <= len(v["name"]) <= 80:
        errors["name"] = "Category name is required (at most 80 characters)."
    if v["description"] and len(v["description"]) > 1000:
        errors["description"] = "Description must be at most 1000 characters."
    return v, errors


def _render_categories(errors=None, form=None, edit_id=None):
    """The admin page; errors belong to the create form (edit_id None) or to the row of category edit_id."""
    with read_conn() as conn:
        categories = sc.list_categories(conn, include_inactive=True)
    errors = errors or {}
    return render_template("admin_categories.html", categories=categories, errors=errors, form=form or {},
                           edit_id=edit_id), (400 if errors else 200)


def _find_category(category_id):
    with read_conn() as conn:
        found = [c for c in sc.list_categories(conn, include_inactive=True) if c["category_id"] == category_id]
    if not found:
        abort(404)
    return found[0]


@bp.route("/admin/categories", methods=["GET", "POST"])
@role_required("admin")
def admin_categories():
    if request.method == "GET":
        return _render_categories()
    values, errors = _validate_category(request.form)
    if not errors:
        try:
            with transaction() as conn:
                category_id = sc.create_category(conn, g.user["user_id"], values["name"], values["description"])
        except UniqueViolation:
            errors["name"] = f"A category named “{values['name']}” already exists."
        else:
            if category_id is None:
                abort(403)
            flash(f"Category “{values['name']}” created.")
            return redirect(url_for("tasks.admin_categories"), code=303)
    flash("Please correct the marked fields.", "error")
    return _render_categories(errors, request.form)


@bp.route("/admin/categories/<int:category_id>/edit", methods=["POST"])
@role_required("admin")
def admin_edit_category(category_id):
    _find_category(category_id)
    values, errors = _validate_category(request.form)
    is_active = request.form.get("is_active") == "1"
    if not errors:
        try:
            with transaction() as conn:
                n = sc.update_category(conn, category_id, g.user["user_id"], values["name"], values["description"],
                                       is_active)
        except UniqueViolation:
            errors["name"] = f"A category named “{values['name']}” already exists."
        else:
            if n != 1:
                abort(404)
            flash(f"Category “{values['name']}” saved ({'active' if is_active else 'inactive'}).")
            return redirect(url_for("tasks.admin_categories"), code=303)
    flash("Please correct the marked fields.", "error")
    return _render_categories(errors, request.form, edit_id=category_id)


@bp.route("/admin/categories/<int:category_id>/delete", methods=["POST"])
@role_required("admin")
def admin_delete_category(category_id):
    category = _find_category(category_id)
    with transaction() as conn:          # DELETE if unused, otherwise is_active = FALSE (M2 CRUD plan)
        result = sc.delete_category(conn, category_id, g.user["user_id"])
    if result == "deleted":
        flash(f"Category “{category['name']}” deleted (no task or skill used it).")
    elif result == "deactivated":
        flash(f"Category “{category['name']}” is used by {category['task_count']} task(s) and "
              f"{category['skill_count']} skill(s), so it was deactivated instead of deleted.")
    else:
        abort(404)
    return redirect(url_for("tasks.admin_categories"), code=303)


# ───────────────────────────── FR-15: admin removes / restores a task ─────────────────────────────
@bp.route("/tasks/<int:task_id>/moderate", methods=["POST"])
@role_required("admin")
def moderate(task_id):
    action = request.form.get("action")
    if action not in ("remove", "restore"):
        abort(400, description="Unknown moderation action.")
    with transaction() as conn:
        changed = sc.set_task_removed(conn, task_id, g.user["user_id"], action == "remove")
    if not changed:
        abort(404)
    if action == "remove":
        flash("Task removed: it is hidden from search, the client's overview and the task page.")
    else:
        flash("Task restored: it is visible again.")
    return redirect(url_for("main.task_detail", task_id=task_id))
