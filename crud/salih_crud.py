"""Raw-SQL CRUD operations for Salih Hafızoğlu's tables: categories, tasks, task_skills, task_attachments.

Every function takes an open psycopg2 connection and uses parameterised SQL only (NFR-10).
The caller decides when to commit, so multi-statement operations are real transactions (NFR-05).

Run the demo (rolls everything back, so the data stays untouched):
    python -m crud.salih_crud            # dry run
    python -m crud.salih_crud --commit   # keep the changes
"""
import sys
from pathlib import Path

import psycopg2.extras
from psycopg2 import sql

from app.db import get_conn

TASK_STATUSES = ("open", "in_progress", "submitted", "completed", "cancelled")
ALLOWED_FILE_TYPES = ("pdf", "docx", "txt", "zip", "png", "jpg")       # NFR-08, same list as the CHECK constraint
MAX_FILE_BYTES = 10 * 1024 * 1024                                       # 10 MB (NFR-08)
PER_PAGE = 20                                                           # NFR-03: at most 20 results per page

# Q-03 sort whitelist: the key comes from the URL, the value is fixed SQL text written here.
# User input never reaches the SQL string; an unknown key falls back to DEFAULT_SORT (NFR-10).
SORTS = {
    "newest":        ("Newest first",          "t.created_at DESC, t.task_id DESC"),
    "oldest":        ("Oldest first",          "t.created_at ASC, t.task_id ASC"),
    "budget_desc":   ("Budget: high to low",   "t.budget DESC, t.task_id DESC"),
    "budget_asc":    ("Budget: low to high",   "t.budget ASC, t.task_id ASC"),
    "deadline_asc":  ("Deadline: soonest",     "t.deadline ASC, t.task_id ASC"),
    "deadline_desc": ("Deadline: latest",      "t.deadline DESC, t.task_id DESC"),
}
DEFAULT_SORT = "newest"
QUERY_FILE = Path(__file__).resolve().parent.parent / "sql" / "queries" / "salih_q03_q04.sql"


def _cur(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


# SQL condition used by every admin-only write: the acting user must be an active admin.
ACTIVE_ADMIN = "EXISTS (SELECT 1 FROM users WHERE user_id = %s AND role = 'admin' AND account_status = 'active')"


def _load_queries():
    """Read the named queries (-- name: xxx) from sql/queries/salih_q03_q04.sql."""
    queries, name, lines = {}, None, []
    for line in QUERY_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("-- name:"):
            if name:
                queries[name] = "\n".join(lines).strip().rstrip(";")
            name, lines = line.split(":", 1)[1].strip(), []
        elif name and not line.startswith("--"):
            lines.append(line)
    if name:
        queries[name] = "\n".join(lines).strip().rstrip(";")
    return queries


QUERIES = _load_queries()


# ───────────────────────────── categories (FR-15, admin only) ─────────────────────────────
def create_category(conn, admin_id, name, description=None):                                               # C
    with _cur(conn) as cur:
        cur.execute(
            f"""INSERT INTO categories (name, description)
               SELECT %s, %s WHERE {ACTIVE_ADMIN}
               RETURNING category_id""",
            (name, description, admin_id))
        row = cur.fetchone()
        return row["category_id"] if row else None      # None → user is not an active admin


def list_categories(conn, include_inactive=False):                                                        # R
    """Categories with the number of tasks and skills that use them (admin page shows inactive ones too)."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT c.category_id, c.name, c.description, c.is_active, COUNT(t.task_id) AS task_count,
                      (SELECT COUNT(*) FROM skills s WHERE s.category_id = c.category_id) AS skill_count
               FROM categories c LEFT JOIN tasks t ON t.category_id = c.category_id
               WHERE c.is_active OR %s
               GROUP BY c.category_id ORDER BY c.name""", (include_inactive,))
        return cur.fetchall()


def update_category(conn, category_id, admin_id, name, description, is_active=True):                     # U
    with conn.cursor() as cur:
        cur.execute("UPDATE categories SET name = %s, description = %s, is_active = %s WHERE category_id = %s "
                    f"AND {ACTIVE_ADMIN}",
                    (name, description, is_active, category_id, admin_id))
        return cur.rowcount                              # 1 = updated, 0 = not an active admin / not found


def delete_category(conn, category_id, admin_id):                                                         # D (or deactivate)
    """M2 plan: DELETE only if the category is unused, otherwise is_active = FALSE. Unused = no task (tasks →
    categories is RESTRICT) and no skill (skills → categories is SET NULL, so a DELETE would silently detach them).
    Returns 'deleted', 'deactivated' or None (not an active admin / not found)."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT 1 WHERE {ACTIVE_ADMIN}", (admin_id,))
        if cur.fetchone() is None:
            return None
        cur.execute("DELETE FROM categories c WHERE c.category_id = %s "
                    "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.category_id = c.category_id) "
                    "AND NOT EXISTS (SELECT 1 FROM skills s WHERE s.category_id = c.category_id)", (category_id,))
        if cur.rowcount:
            return "deleted"
        cur.execute("UPDATE categories SET is_active = FALSE WHERE category_id = %s", (category_id,))
        return "deactivated" if cur.rowcount else None


# ───────────────────────────── tasks (FR-04, FR-06) ─────────────────────────────
def create_task(conn, client_id, category_id, title, description, budget, deadline):                      # C
    """An active client posts a task in an active category; it starts as 'open'."""
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO tasks (client_id, category_id, title, description, budget, deadline)
               SELECT u.user_id, c.category_id, %s, %s, %s, %s
               FROM users u, categories c
               WHERE u.user_id = %s AND u.role = 'client' AND u.account_status = 'active'
                 AND c.category_id = %s AND c.is_active
               RETURNING task_id""",
            (title, description, budget, deadline, client_id, category_id))
        row = cur.fetchone()
        return row["task_id"] if row else None          # None → not an active client / inactive category


def get_task(conn, task_id):                                                                              # R
    with _cur(conn) as cur:
        cur.execute(
            """SELECT t.task_id, t.client_id, t.title, t.description, t.budget, t.deadline, t.status,
                      t.created_at, t.updated_at, c.name AS category
               FROM tasks t JOIN categories c ON c.category_id = t.category_id
               WHERE t.task_id = %s AND NOT t.is_removed""", (task_id,))
        return cur.fetchone()


def list_tasks_for_client(conn, client_id, status=None):                                                  # R
    """FR-06: the client's own tasks with status and proposal counts (optionally only one status)."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT t.task_id, t.title, t.status, t.budget, t.deadline, COUNT(pr.proposal_id) AS proposal_count
               FROM tasks t LEFT JOIN proposals pr ON pr.task_id = t.task_id
               WHERE t.client_id = %s AND NOT t.is_removed AND (%s::varchar IS NULL OR t.status = %s)
               GROUP BY t.task_id ORDER BY t.created_at DESC""", (client_id, status, status))
        return cur.fetchall()


def update_task(conn, task_id, client_id, category_id, title, description, budget, deadline):            # U
    """Only the owner may edit, and only while the task is still open."""
    with conn.cursor() as cur:
        cur.execute("UPDATE tasks SET category_id = %s, title = %s, description = %s, budget = %s, deadline = %s, "
                    "updated_at = NOW() WHERE task_id = %s AND client_id = %s AND status = 'open' AND NOT is_removed",
                    (category_id, title, description, budget, deadline, task_id, client_id))
        return cur.rowcount


def delete_task(conn, task_id, client_id):                                                                # D (or cancel)
    """M2 plan: an open task without proposals is DELETEd (task_skills and task_attachments cascade).
    With proposals it is cancelled instead and its pending proposals are rejected (one transaction).
    Assigned tasks are cancelled through cancel_assignment (refunds the payment). is_removed is left to admins.
    Returns 'deleted', 'cancelled' or None (not the owner / not open)."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM tasks t WHERE t.task_id = %s AND t.client_id = %s AND t.status = 'open' "
                    "AND NOT EXISTS (SELECT 1 FROM proposals pr WHERE pr.task_id = t.task_id)", (task_id, client_id))
        if cur.rowcount:
            return "deleted"
        cur.execute("UPDATE tasks SET status = 'cancelled', updated_at = NOW() "
                    "WHERE task_id = %s AND client_id = %s AND status = 'open'", (task_id, client_id))
        if cur.rowcount == 0:
            return None
        cur.execute("UPDATE proposals SET status = 'rejected', updated_at = NOW() "
                    "WHERE task_id = %s AND status = 'pending'", (task_id,))
        return "cancelled"


# ───────────────────────────── task_skills (FR-04) ─────────────────────────────
def add_task_skill(conn, task_id, client_id, skill_id):                                                   # C
    """PK (task_id, skill_id) blocks duplicates; ON CONFLICT turns a duplicate into 0 rows."""
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO task_skills (task_id, skill_id)
               SELECT t.task_id, s.skill_id FROM tasks t, skills s
               WHERE t.task_id = %s AND t.client_id = %s AND t.status = 'open' AND NOT t.is_removed
                 AND s.skill_id = %s AND s.is_active
               ON CONFLICT DO NOTHING""",
            (task_id, client_id, skill_id))
        return cur.rowcount


def list_task_skills(conn, task_id):                                                                      # R
    with _cur(conn) as cur:
        cur.execute("SELECT s.skill_id, s.name FROM task_skills ts JOIN skills s ON s.skill_id = ts.skill_id "
                    "WHERE ts.task_id = %s ORDER BY s.name", (task_id,))
        return cur.fetchall()


def remove_task_skill(conn, task_id, client_id, skill_id):                                                # D
    with conn.cursor() as cur:
        cur.execute("DELETE FROM task_skills ts USING tasks t WHERE ts.task_id = %s AND ts.skill_id = %s "
                    "AND t.task_id = ts.task_id AND t.client_id = %s AND t.status = 'open'",
                    (task_id, skill_id, client_id))
        return cur.rowcount
    # No UPDATE for task_skills: the row is only the (task_id, skill_id) key, so a change is remove + add.


# ───────────────────────────── task_attachments (FR-04, NFR-08) ─────────────────────────────
def add_task_attachment(conn, task_id, client_id, file_name, file_path, file_size_bytes):                # C
    """Metadata of a reference file; the file itself is stored on disk. Type and size are checked first (NFR-08),
    the CHECK constraints in the schema enforce the same rules again."""
    file_type = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if file_type not in ("pdf", "docx", "txt", "zip", "png", "jpg"):
        raise ValueError("file type must be pdf, docx, txt, zip, png or jpg")
    if not 1 <= file_size_bytes <= 10 * 1024 * 1024:
        raise ValueError("file size must be between 1 byte and 10 MB")
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO task_attachments (task_id, file_name, file_path, file_type, file_size_bytes)
               SELECT t.task_id, %s, %s, %s, %s FROM tasks t
               WHERE t.task_id = %s AND t.client_id = %s AND t.status = 'open' AND NOT t.is_removed
               RETURNING attachment_id""",
            (file_name, file_path, file_type, file_size_bytes, task_id, client_id))
        row = cur.fetchone()
        return row["attachment_id"] if row else None


def list_task_attachments(conn, task_id):                                                                 # R
    with _cur(conn) as cur:
        cur.execute("SELECT attachment_id, file_name, file_path, file_type, file_size_bytes, uploaded_at "
                    "FROM task_attachments WHERE task_id = %s ORDER BY uploaded_at", (task_id,))
        return cur.fetchall()


def delete_task_attachment(conn, attachment_id, client_id):                                               # D
    with conn.cursor() as cur:
        cur.execute("DELETE FROM task_attachments a USING tasks t WHERE a.attachment_id = %s "
                    "AND t.task_id = a.task_id AND t.client_id = %s AND t.status = 'open'", (attachment_id, client_id))
        return cur.rowcount
    # No UPDATE for task_attachments: a new file version is uploaded as a new row.


# ───────────────────────────── Milestone 3: web pages (FR-04, FR-05, FR-06) ─────────────────────────────
class TaskError(ValueError):
    """A rule of a task operation was broken. `field` names the form field the message belongs to."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def list_active_categories(conn):                                                                         # R
    """Categories offered in the task forms and filters (inactive ones are hidden)."""
    with _cur(conn) as cur:
        cur.execute("SELECT category_id, name FROM categories WHERE is_active ORDER BY name")
        return cur.fetchall()


def get_task_full(conn, task_id, include_removed=False):                                                  # R
    """Task detail page: every column plus category, client name and number of proposals.
    Removed tasks → None, unless include_removed (only for admins, FR-15 moderation)."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT t.*, c.name AS category, c.is_active AS category_active, p.display_name AS client,
                      (SELECT COUNT(*) FROM proposals pr WHERE pr.task_id = t.task_id) AS proposal_count
               FROM tasks t
               JOIN categories c ON c.category_id = t.category_id
               JOIN profiles   p ON p.user_id     = t.client_id
               WHERE t.task_id = %s AND (NOT t.is_removed OR %s)""", (task_id, include_removed))
        return cur.fetchone()


def set_task_removed(conn, task_id, admin_id, removed):                                                   # U (FR-15)
    """Admin moderation (M2: 'Remove inappropriate content – UPDATE is_removed'). Removed tasks are hidden from
    search (Q-03), the client's overview (Q-04) and the detail page; restore makes them visible again.
    Returns True if the task was changed, False if it does not exist or the user is not an active admin."""
    with conn.cursor() as cur:
        cur.execute(f"UPDATE tasks SET is_removed = %s, updated_at = NOW() WHERE task_id = %s AND {ACTIVE_ADMIN}",
                    (bool(removed), task_id, admin_id))
        return cur.rowcount == 1


def get_task_attachment(conn, attachment_id):                                                             # R
    """One attachment with the owner and status of its task (download / delete checks)."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT a.attachment_id, a.task_id, a.file_name, a.file_path, a.file_type, a.file_size_bytes,
                      t.client_id, t.status AS task_status, t.is_removed
               FROM task_attachments a JOIN tasks t ON t.task_id = a.task_id
               WHERE a.attachment_id = %s""", (attachment_id,))
        return cur.fetchone()


def validate_attachment(file_name, file_size_bytes):
    """NFR-08 check done before any SQL: returns the file type or raises TaskError."""
    file_type = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if file_type not in ALLOWED_FILE_TYPES:
        raise TaskError("attachments", f"“{file_name}”: only {', '.join(ALLOWED_FILE_TYPES)} files are allowed.")
    if not 1 <= file_size_bytes <= MAX_FILE_BYTES:
        raise TaskError("attachments", f"“{file_name}”: a file must be between 1 byte and 10 MB.")
    if len(file_name) > 255:
        raise TaskError("attachments", "A file name must be at most 255 characters.")
    return file_type


def create_task_full(conn, client_id, category_id, title, description, budget, deadline,                  # C (one transaction)
                     skill_ids=(), attachments=()):
    """FR-04 'Post a task' (M2 Section 8): the task, its task_skills rows and the attachment metadata are inserted
    together. attachments = [{'file_name', 'file_path', 'file_size_bytes'}]. Type and size of every file are checked
    first (NFR-08); if any step fails, a savepoint is rolled back so nothing of the task remains, and TaskError
    (or the database error) is raised. Returns the new task_id."""
    attachments = list(attachments)
    for a in attachments:
        validate_attachment(a["file_name"], a["file_size_bytes"])
    skills = sorted({int(s) for s in skill_ids})
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT create_task_full")
    try:
        task_id = create_task(conn, client_id, category_id, title, description, budget, deadline)
        if task_id is None:
            raise TaskError("category_id", "Only an active client can post, and the category must be active.")
        for skill_id in skills:
            if add_task_skill(conn, task_id, client_id, skill_id) != 1:
                raise TaskError("skill_ids", "One of the chosen skills is not available.")
        for a in attachments:
            if add_task_attachment(conn, task_id, client_id, a["file_name"], a["file_path"], a["file_size_bytes"]) is None:
                raise TaskError("attachments", "The attachment could not be saved.")
    except Exception:
        with conn.cursor() as cur:
            cur.execute("ROLLBACK TO SAVEPOINT create_task_full")
        raise
    with conn.cursor() as cur:
        cur.execute("RELEASE SAVEPOINT create_task_full")
    return task_id


def replace_task_skills(conn, task_id, client_id, skill_ids):                                             # D + C (one transaction)
    """FR-04 'Edit a task': replace the whole skill list of an open task of this client (DELETE + INSERT).
    A skill must be active, or already be linked to the task. Returns the number of skills now linked,
    or None if the task is not this client's open task. Raises TaskError for an unknown / inactive skill."""
    skills = sorted({int(s) for s in skill_ids})
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM tasks WHERE task_id = %s AND client_id = %s AND status = 'open' AND NOT is_removed "
                    "FOR UPDATE", (task_id, client_id))                     # lock: no status change in between
        if cur.fetchone() is None:
            return None
        cur.execute("""SELECT COUNT(*) FROM skills s WHERE s.skill_id = ANY(%s)
                       AND (s.is_active OR EXISTS (SELECT 1 FROM task_skills ts
                                                   WHERE ts.task_id = %s AND ts.skill_id = s.skill_id))""",
                    (skills, task_id))
        if cur.fetchone()[0] != len(skills):
            raise TaskError("skill_ids", "One of the chosen skills is not available.")
        cur.execute("SAVEPOINT replace_task_skills")
        try:
            cur.execute("DELETE FROM task_skills WHERE task_id = %s", (task_id,))
            cur.execute("INSERT INTO task_skills (task_id, skill_id) SELECT %s, UNNEST(%s::int[])", (task_id, skills))
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT replace_task_skills")
            raise
        cur.execute("RELEASE SAVEPOINT replace_task_skills")
        return len(skills)


def _like(text):
    """Keyword for ILIKE: %, _ and \\ typed by the user are matched literally (still passed as a parameter)."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_tasks(conn, q=None, category_id=None, skill_id=None, min_budget=None, max_budget=None,          # R (Q-03)
                 deadline_from=None, deadline_before=None, status="open", sort=DEFAULT_SORT, page=1,
                 per_page=PER_PAGE):
    """Q-03 (FR-05, NFR-03). None = no filter; status=None = every status. The ORDER BY text is taken from the
    SORTS whitelist by key only. Returns (rows, total_matches); at most 20 rows per page."""
    order_by = SORTS.get(sort, SORTS[DEFAULT_SORT])[1]
    query = sql.SQL(QUERIES["q03_search_tasks"]).format(order_by=sql.SQL(order_by))
    per_page = max(1, min(int(per_page), PER_PAGE))
    params = {"q": _like(q) if q else None, "category_id": category_id, "skill_id": skill_id,
              "min_budget": min_budget, "max_budget": max_budget, "deadline_from": deadline_from,
              "deadline_before": deadline_before, "status": status,
              "limit": per_page, "offset": (max(int(page), 1) - 1) * per_page}
    with _cur(conn) as cur:
        cur.execute(query, params)
        rows = cur.fetchall()
        if not rows and params["offset"]:                   # page past the end: still report the total
            cur.execute(query, params | {"offset": 0, "limit": 1})
            first = cur.fetchone()
            return [], (first["total_matches"] if first else 0)
    return rows, (rows[0]["total_matches"] if rows else 0)


def client_status_summary(conn, client_id):                                                               # R (Q-04 a)
    """Q-04 (a): number of tasks and total budget per status for one client; all five statuses are listed."""
    with _cur(conn) as cur:
        cur.execute(QUERIES["q04a_status_summary"], {"client_id": client_id})
        return cur.fetchall()


def client_open_tasks_without_proposals(conn, client_id):                                                 # R (Q-04 b)
    """Q-04 (b): the client's open tasks that have had no proposal for more than 7 days."""
    with _cur(conn) as cur:
        cur.execute(QUERIES["q04b_open_without_proposals"], {"client_id": client_id})
        return cur.fetchall()


# ───────────────────────────── demo ─────────────────────────────
def demo(commit=False):
    conn = get_conn()
    try:
        with _cur(conn) as cur:
            cur.execute("SELECT user_id FROM users WHERE role = 'admin' LIMIT 1")
            admin = cur.fetchone()["user_id"]
            cur.execute("SELECT user_id FROM users WHERE role = 'client' AND account_status = 'active' ORDER BY user_id LIMIT 1")
            client = cur.fetchone()["user_id"]
            cur.execute("SELECT category_id FROM categories WHERE name = 'Programming'")
            category = cur.fetchone()["category_id"]
            cur.execute("SELECT skill_id FROM skills WHERE category_id = %s ORDER BY skill_id LIMIT 2", (category,))
            skill_a, skill_b = [r["skill_id"] for r in cur.fetchall()]
            cur.execute("""SELECT t.task_id, t.client_id FROM tasks t JOIN proposals p ON p.task_id = t.task_id AND p.status = 'pending'
                           WHERE t.status = 'open' AND NOT t.is_removed GROUP BY t.task_id ORDER BY t.task_id LIMIT 1""")
            busy = cur.fetchone()

        print("== categories ==")
        cid = create_category(conn, admin, "Demo Category", "Created by the CRUD demo")
        print("create ->", cid, "| update ->", update_category(conn, cid, admin, "Demo Category v2", "Updated", True))
        print("read   ->", [(r["name"], r["task_count"]) for r in list_categories(conn)][:3])
        print("delete unused ->", delete_category(conn, cid, admin))

        print("== tasks ==")
        tid = create_task(conn, client, category, "Demo: write a Python CSV cleaner", "Clean and merge two CSV files.", 300.00, "2027-01-15")
        print("create ->", tid, "| update ->", update_task(conn, tid, client, category, "Demo: Python CSV cleaner", "Clean, merge, export.", 350.00, "2027-01-20"))
        print("read   ->", dict(get_task(conn, tid)) | {"description": "..."})
        print("client tasks ->", len(list_tasks_for_client(conn, client)))

        print("== task_skills ==")
        print("add ->", add_task_skill(conn, tid, client, skill_a), add_task_skill(conn, tid, client, skill_b),
              "| duplicate ->", add_task_skill(conn, tid, client, skill_a))
        print("remove ->", remove_task_skill(conn, tid, client, skill_b), "| read ->", [r["name"] for r in list_task_skills(conn, tid)])

        print("== task_attachments ==")
        att = add_task_attachment(conn, tid, client, "sample.csv.zip", f"uploads/tasks/{tid}/sample.csv.zip", 120_000)
        att2 = add_task_attachment(conn, tid, client, "brief.pdf", f"uploads/tasks/{tid}/brief.pdf", 80_000)
        print("create ->", att, att2, "| read ->", [r["file_name"] for r in list_task_attachments(conn, tid)])
        print("delete ->", delete_task_attachment(conn, att2, client))

        print("== delete task ==")
        print("no proposals   ->", delete_task(conn, tid, client), "| skills/attachments left:",
              len(list_task_skills(conn, tid)), len(list_task_attachments(conn, tid)))
        print("with proposals ->", delete_task(conn, busy["task_id"], busy["client_id"]), "task", busy["task_id"],
              "| status:", get_task(conn, busy["task_id"])["status"])
        print("delete used category ->", delete_category(conn, category, admin), "(category", category, "has tasks)")

        if commit:
            conn.commit(); print("\nCOMMITTED")
        else:
            conn.rollback(); print("\nRolled back (dry run). Use --commit to keep the changes.")
    finally:
        conn.close()


def demo_m3():
    """Milestone 3 functions (one-transaction create, skill replacement, Q-03 sorting, Q-04). Always rolled back."""
    conn = get_conn()
    try:
        with _cur(conn) as cur:
            cur.execute("SELECT user_id FROM users WHERE role = 'client' AND account_status = 'active' ORDER BY user_id LIMIT 1")
            client = cur.fetchone()["user_id"]
            cur.execute("SELECT category_id FROM categories WHERE is_active ORDER BY category_id LIMIT 1")
            category = cur.fetchone()["category_id"]
            cur.execute("SELECT skill_id FROM skills WHERE is_active ORDER BY skill_id LIMIT 3")
            s1, s2, s3 = [r["skill_id"] for r in cur.fetchall()]

        print("== create_task_full (task + skills + attachments in one transaction) ==")
        tid = create_task_full(conn, client, category, "Demo M3: translate a menu", "Translate a 2-page menu.",
                               120, "2027-02-01", [s1, s2], [{"file_name": "menu.pdf", "file_path": "uploads/tasks/demo-menu.pdf",
                                                              "file_size_bytes": 2048}])
        print("task", tid, "| skills:", [r["skill_id"] for r in list_task_skills(conn, tid)],
              "| attachments:", [r["file_name"] for r in list_task_attachments(conn, tid)])
        try:
            create_task_full(conn, client, category, "Demo M3: bad file", "x" * 20, 50, "2027-02-01", [s1],
                             [{"file_name": "virus.exe", "file_path": "uploads/tasks/virus.exe", "file_size_bytes": 10}])
        except TaskError as e:
            print("bad file type rejected before any INSERT ->", e)
        try:
            create_task_full(conn, client, category, "Demo M3: bad skill", "x" * 20, 50, "2027-02-01", [s1, 999999])
        except TaskError as e:
            with _cur(conn) as cur:
                cur.execute("SELECT COUNT(*) AS n FROM tasks WHERE title = 'Demo M3: bad skill'")
                print("unknown skill -> rolled back to savepoint:", e, "| task rows left:", cur.fetchone()["n"])

        print("== replace_task_skills ==")
        print("replace ->", replace_task_skills(conn, tid, client, [s2, s3]), "| now:",
              [r["skill_id"] for r in list_task_skills(conn, tid)], "| other client ->", replace_task_skills(conn, tid, -1, [s1]))

        print("== Q-03 search_tasks (sorted, 20 per page) ==")
        for key in ("budget_desc", "deadline_asc", "'; DROP TABLE tasks; --"):
            rows, total = search_tasks(conn, sort=key, page=1)
            print(f"sort={key!r:30} total={total} first={[(r['task_id'], str(r['budget']), str(r['deadline'])) for r in rows[:2]]}")
        rows, total = search_tasks(conn, category_id=category, skill_id=s1, min_budget=10, max_budget=5000, status=None)
        print("category + skill + budget, any status -> total", total, "| page rows", len(rows))

        print("== Q-04 ==")
        print("(a)", [(r["status"], r["task_count"], str(r["total_budget"])) for r in client_status_summary(conn, client)])
        print("(b)", [(r["task_id"], r["days_waiting"]) for r in client_open_tasks_without_proposals(conn, client)][:5])
    finally:
        conn.rollback()
        conn.close()
    print("\nRolled back (demo only).")


if __name__ == "__main__":
    if "--m3" in sys.argv:
        demo_m3()
    else:
        demo(commit="--commit" in sys.argv)
