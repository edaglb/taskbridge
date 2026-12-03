"""Main routes. Every database access is a raw SQL statement (no ORM)."""
from flask import Blueprint, abort, render_template, request

from .db import query_all, query_one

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


@bp.route("/tasks")
def tasks():
    """FR-05: browse/search tasks by keyword, category, budget range and status, with pagination."""
    q = request.args.get("q", "").strip()
    category = request.args.get("category", type=int)
    status = request.args.get("status", "open")
    min_budget = request.args.get("min_budget", type=float)
    max_budget = request.args.get("max_budget", type=float)
    page = max(request.args.get("page", 1, type=int), 1)

    where, params = ["NOT t.is_removed", "t.status = %s"], [status]
    if q:
        where.append("(t.title ILIKE %s OR t.description ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    if category:
        where.append("t.category_id = %s")
        params.append(category)
    if min_budget is not None:
        where.append("t.budget >= %s")
        params.append(min_budget)
    if max_budget is not None:
        where.append("t.budget <= %s")
        params.append(max_budget)

    sql = f"""
        SELECT t.task_id, t.title, t.budget, t.deadline, t.status, c.name AS category,
               p.display_name AS client, COUNT(pr.proposal_id) AS proposal_count
        FROM tasks t
        JOIN categories c ON c.category_id = t.category_id
        JOIN profiles   p ON p.user_id     = t.client_id
        LEFT JOIN proposals pr ON pr.task_id = t.task_id
        WHERE {' AND '.join(where)}
        GROUP BY t.task_id, c.name, p.display_name
        ORDER BY t.created_at DESC
        LIMIT %s OFFSET %s
    """
    rows = query_all(sql, params + [PER_PAGE + 1, (page - 1) * PER_PAGE])
    categories = query_all("SELECT category_id, name FROM categories WHERE is_active ORDER BY name")
    return render_template("tasks.html", tasks=rows[:PER_PAGE], has_next=len(rows) > PER_PAGE, page=page,
                           categories=categories, q=q, category=category, status=status,
                           min_budget=min_budget, max_budget=max_budget)


@bp.route("/tasks/<int:task_id>")
def task_detail(task_id):
    """Task details with required skills and received proposals (FR-04, FR-07, FR-08 views)."""
    task = query_one(
        """
        SELECT t.*, c.name AS category, p.display_name AS client
        FROM tasks t
        JOIN categories c ON c.category_id = t.category_id
        JOIN profiles   p ON p.user_id     = t.client_id
        WHERE t.task_id = %s AND NOT t.is_removed
        """, (task_id,))
    if task is None:
        abort(404)
    skills = query_all(
        "SELECT s.name FROM task_skills ts JOIN skills s ON s.skill_id = ts.skill_id WHERE ts.task_id = %s ORDER BY s.name",
        (task_id,))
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
    return render_template("task_detail.html", task=task, skills=skills, proposals=proposals)
