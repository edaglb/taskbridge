"""Main routes. Every database access is a raw SQL statement (no ORM)."""
from datetime import date

from flask import Blueprint, abort, g, render_template, request

from crud import edagul_crud as ec
from crud import salih_crud as sc
from crud.yasar_crud import list_skills

from .db import get_conn, query_all, query_one

bp = Blueprint("main", __name__)
PER_PAGE = 20


@bp.route("/")
def index():
    stats = query_one(
        """
        SELECT (SELECT COUNT(*) FROM users)                                  AS users,
               (SELECT COUNT(*) FROM tasks WHERE status = 'open' AND NOT is_removed) AS open_tasks,
               (SELECT COUNT(*) FROM proposals)                              AS proposals,
               (SELECT COUNT(*) FROM assignments WHERE status = 'completed') AS completed_jobs
        """
    )
    return render_template("index.html", stats=stats)


@bp.route("/db-check")
def db_check():
    """Milestone 3 requirement: prove the app talks to PostgreSQL through raw SQL."""
    row = query_one("SELECT version() AS version, current_database() AS db, NOW() AS server_time")
    return render_template("db_check.html", row=row)


def _date_arg(name):
    """A YYYY-MM-DD query parameter, or None if it is missing or invalid."""
    try:
        return date.fromisoformat(request.args.get(name, "").strip())
    except ValueError:
        return None


@bp.route("/tasks")
def tasks():
    """FR-05 (Salih Hafızoğlu): browse/search tasks by keyword, category, skill, budget range, deadline and status,
    with sorting and pagination (20 per page). The search itself is Q-03 in crud/salih_crud.py (NFR-09)."""
    q = request.args.get("q", "").strip()[:100]
    category = request.args.get("category", type=int)
    skill = request.args.get("skill", type=int)
    status = request.args.get("status", "open")
    if status not in sc.TASK_STATUSES and status != "all":
        status = "open"
    min_budget = request.args.get("min_budget", type=float)
    max_budget = request.args.get("max_budget", type=float)
    min_budget = min_budget if min_budget is not None and 0 <= min_budget < 1e9 else None
    max_budget = max_budget if max_budget is not None and 0 <= max_budget < 1e9 else None
    deadline_from, deadline_to = _date_arg("deadline_from"), _date_arg("deadline_to")
    sort = request.args.get("sort", sc.DEFAULT_SORT)
    if sort not in sc.SORTS:
        sort = sc.DEFAULT_SORT
    page = max(request.args.get("page", 1, type=int), 1)

    warnings = []
    if min_budget is not None and max_budget is not None and min_budget > max_budget:
        warnings.append("Minimum budget was larger than maximum budget, so the two values were swapped.")
        min_budget, max_budget = max_budget, min_budget
    if deadline_from and deadline_to and deadline_from > deadline_to:
        warnings.append("The deadline range was reversed, so the two dates were swapped.")
        deadline_from, deadline_to = deadline_to, deadline_from

    conn = get_conn()
    try:
        rows, total = sc.search_tasks(conn, q=q or None, category_id=category, skill_id=skill,
                                      min_budget=min_budget, max_budget=max_budget, deadline_from=deadline_from,
                                      deadline_before=deadline_to, status=None if status == "all" else status,
                                      sort=sort, page=page, per_page=PER_PAGE)
        categories = sc.list_active_categories(conn)
        skills = list_skills(conn)
    finally:
        conn.close()
    pages = max((total + PER_PAGE - 1) // PER_PAGE, 1)
    filters = {"q": q or None, "category": category, "skill": skill, "status": status, "min_budget": min_budget,
               "max_budget": max_budget, "deadline_from": deadline_from, "deadline_to": deadline_to,
               "sort": sort if sort != sc.DEFAULT_SORT else None}
    return render_template("tasks.html", tasks=rows, has_next=page < pages, page=page, pages=pages, total=total,
                           categories=categories, skills=skills, sorts=sc.SORTS, statuses=sc.TASK_STATUSES,
                           filters=filters, warnings=warnings, q=q, category=category, skill=skill, status=status,
                           min_budget=min_budget, max_budget=max_budget, deadline_from=deadline_from,
                           deadline_to=deadline_to, sort=sort)


@bp.route("/tasks/<int:task_id>")
def task_detail(task_id):
    """Task details with required skills and received proposals (FR-04, FR-07, FR-08 views).
    Task, skills and attachments come from crud/salih_crud.py (Salih Hafızoğlu)."""
    conn = get_conn()
    try:
        task = sc.get_task_full(conn, task_id, include_removed=g.user is not None and g.user["role"] == "admin")
        if task is None:
            abort(404)
        skills = sc.list_task_skills(conn, task_id)
        attachments = sc.list_task_attachments(conn, task_id)
    finally:
        conn.close()
    proposals = query_all(
        """
        SELECT pr.proposal_id, pr.price, pr.delivery_days, pr.status, pr.is_shortlisted,
               p.display_name AS freelancer,
               ROUND(AVG(r.rating), 2) AS avg_rating, COUNT(r.review_id) AS review_count
        FROM proposals pr
        JOIN profiles p ON p.user_id = pr.freelancer_id
        LEFT JOIN reviews r ON r.reviewee_id = pr.freelancer_id AND NOT r.is_removed
        WHERE pr.task_id = %s
        GROUP BY pr.proposal_id, p.display_name
        ORDER BY pr.price
        """, (task_id,))
    # Proposal prices are private (NFR-02): only the task's client (and admins) see the list; a freelancer sees only
    # the number of proposals and the status of his or her own proposal.
    proposal_count = len(proposals)
    my_proposal = None
    if g.user is not None and g.user["role"] == "freelancer":
        conn = get_conn()
        try:
            my_proposal = ec.find_my_proposal(conn, task_id, g.user["user_id"])
        finally:
            conn.close()
    if g.user is None or (g.user["role"] != "admin" and g.user["user_id"] != task["client_id"]):
        proposals = []
    return render_template("task_detail.html", task=task, skills=skills, proposals=proposals, attachments=attachments,
                           proposal_count=proposal_count, my_proposal=my_proposal)
