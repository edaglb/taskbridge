"""Profiles, languages, freelancer skills and freelancer search (Aysun Dilara Doğan – FR-02, FR-03, NFR-02).

All database work goes through crud/aysun_crud.py (raw, parameterised SQL). The owner's pages show the e-mail;
public pages never select it (NFR-02).
"""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for

from crud import aysun_crud as ac
from crud.edagul_crud import list_portfolio_items

from .auth import login_required, role_required, transaction
from .db import get_conn, query_all

bp = Blueprint("profiles", __name__)
PER_PAGE = 20


def _skills_and_categories():
    skills = query_all("SELECT skill_id, name FROM skills WHERE is_active ORDER BY name")
    categories = query_all("SELECT category_id, name FROM categories WHERE is_active ORDER BY name")
    return skills, categories


# ───────────────────────────── own profile (FR-02) ─────────────────────────────
@bp.route("/profile", methods=["GET", "POST"])
@login_required
def my_profile():
    uid = g.user["user_id"]
    errors = {}
    if request.method == "POST":
        name = request.form.get("display_name", "").strip()
        bio = request.form.get("bio", "").strip()
        country = request.form.get("country", "").strip()
        if not 2 <= len(name) <= 100:
            errors["display_name"] = "Display name must be 2–100 characters."
        if len(country) > 60:
            errors["country"] = "Country must be at most 60 characters."
        if len(bio) > 2000:
            errors["bio"] = "Bio must be at most 2000 characters."
        if not errors:
            with transaction() as conn:
                ac.update_profile(conn, uid, name, bio, country)
            flash("Profile updated.")
            return redirect(url_for("profiles.my_profile"))

    conn = get_conn()
    try:
        account = ac.get_account(conn, uid)
        languages = ac.list_languages(conn, uid)
        my_skills = ac.list_freelancer_skills(conn, uid) if g.user["role"] == "freelancer" else []
    finally:
        conn.close()
    skills, _ = _skills_and_categories()
    return render_template("profile_edit.html", account=account, languages=languages, my_skills=my_skills,
                           skills=skills, levels=ac.LEVELS, proficiencies=ac.PROFICIENCIES,
                           errors=errors, form=request.form), (400 if errors else 200)


@bp.route("/profile/languages", methods=["POST"])
@login_required
def add_language():
    language = request.form.get("language", "").strip()
    proficiency = request.form.get("proficiency", "")
    if not 2 <= len(language) <= 40 or proficiency not in ac.PROFICIENCIES:
        flash("Enter a language (2–40 characters) and choose a proficiency.", "error")
    else:
        with transaction() as conn:
            ac.upsert_language(conn, g.user["user_id"], language, proficiency)
        flash(f"Language saved: {language.title()} ({proficiency}).")
    return redirect(url_for("profiles.my_profile"))


@bp.route("/profile/languages/delete", methods=["POST"])
@login_required
def delete_language():
    with transaction() as conn:
        n = ac.delete_language(conn, g.user["user_id"], request.form.get("language", ""))
    flash("Language removed." if n else "Language not found.", "message" if n else "error")
    return redirect(url_for("profiles.my_profile"))


@bp.route("/profile/skills", methods=["POST"])
@role_required("freelancer")
def add_skill():
    skill_id = request.form.get("skill_id", type=int)
    level = request.form.get("experience_level", "")
    if skill_id is None or level not in ac.LEVELS:
        flash("Choose a skill and an experience level.", "error")
        return redirect(url_for("profiles.my_profile"))
    with transaction() as conn:
        n = ac.add_freelancer_skill(conn, g.user["user_id"], skill_id, level)
    flash("Skill saved." if n else "This skill is not available.", "message" if n else "error")
    return redirect(url_for("profiles.my_profile"))


@bp.route("/profile/skills/<int:skill_id>/delete", methods=["POST"])
@role_required("freelancer")
def delete_skill(skill_id):
    with transaction() as conn:
        n = ac.remove_freelancer_skill(conn, g.user["user_id"], skill_id)
    flash("Skill removed." if n else "Skill not found.", "message" if n else "error")
    return redirect(url_for("profiles.my_profile"))


@bp.route("/account/delete", methods=["POST"])
@login_required
def delete_account():
    with transaction() as conn:
        deleted = ac.delete_account(conn, g.user["user_id"])
    if not deleted:
        flash("Your account has tasks, proposals or payments, so it cannot be deleted "
              "(history is kept). An administrator can suspend it instead.", "error")
        return redirect(url_for("profiles.my_profile"))
    session.clear()
    flash("Your account has been deleted.")
    return redirect(url_for("main.index"))


# ───────────────────────────── public pages (FR-03) ─────────────────────────────
@bp.route("/freelancers")
def search():
    """Q-01: search freelancers by name, skill, category, language and minimum average rating."""
    f = {
        "q": request.args.get("q", "").strip() or None,
        "skill_id": request.args.get("skill", type=int),
        "category_id": request.args.get("category", type=int),
        "language": request.args.get("language", "").strip().title() or None,
        "min_rating": request.args.get("min_rating", type=float),
    }
    if f["min_rating"] is not None and not 1 <= f["min_rating"] <= 5:
        f["min_rating"] = None
    page = max(request.args.get("page", 1, type=int), 1)
    conn = get_conn()
    try:
        rows, has_next = ac.search_freelancers(conn, page=page, per_page=PER_PAGE, **f)
    finally:
        conn.close()
    skills, categories = _skills_and_categories()
    languages = query_all("SELECT DISTINCT language FROM user_languages ORDER BY language")
    return render_template("freelancers.html", rows=rows, has_next=has_next, page=page, f=f,
                           skills=skills, categories=categories, languages=languages)


@bp.route("/freelancers/top")
def top():
    """Q-02: best-rated freelancer of every category (nested query)."""
    min_reviews = min(max(request.args.get("min_reviews", 3, type=int), 1), 50)
    conn = get_conn()
    try:
        rows = ac.top_freelancer_per_category(conn, min_reviews)
    finally:
        conn.close()
    return render_template("freelancers_top.html", rows=rows, min_reviews=min_reviews)


@bp.route("/freelancers/<int:user_id>")
def detail(user_id):
    conn = get_conn()
    try:
        profile = ac.get_public_profile(conn, user_id)
        if profile is None or profile["role"] != "freelancer":
            abort(404)
        rating = ac.freelancer_rating(conn, user_id)
        languages = ac.list_languages(conn, user_id)
        skills = ac.list_freelancer_skills(conn, user_id)
        portfolio = list_portfolio_items(conn, user_id)            # Edagül's table (FR-02 portfolio part)
    finally:
        conn.close()
    return render_template("freelancer_detail.html", p=profile, rating=rating, languages=languages,
                           skills=skills, portfolio=portfolio)


# ───────────────────────────── administration ─────────────────────────────
@bp.route("/admin/users")
@role_required("admin")
def admin_users():
    """List and search accounts; suspend or reactivate them."""
    q = request.args.get("q", "").strip()
    role = request.args.get("role") if request.args.get("role") in ("client", "freelancer", "admin") else None
    status = request.args.get("status") if request.args.get("status") in ("active", "suspended") else None
    page = max(request.args.get("page", 1, type=int), 1)
    conn = get_conn()
    try:
        rows = ac.list_users(conn, q or None, role, status, PER_PAGE, (page - 1) * PER_PAGE)
    finally:
        conn.close()
    total = rows[0]["total_count"] if rows else 0
    return render_template("admin_users.html", rows=rows, total=total, page=page,
                           has_next=page * PER_PAGE < total, q=q, role=role, status=status)


@bp.route("/admin/users/<int:user_id>/status", methods=["POST"])
@role_required("admin")
def admin_set_status(user_id):
    status = request.form.get("status")
    if status not in ("active", "suspended"):
        abort(400)
    with transaction() as conn:
        changed = ac.set_account_status(conn, user_id, status)
    if changed:
        flash("Account suspended." if status == "suspended" else "Account reactivated.")
    else:
        flash("This account cannot be changed.", "error")
    return redirect(url_for("profiles.admin_users", q=request.form.get("q") or None,
                            page=request.form.get("page", type=int)))
