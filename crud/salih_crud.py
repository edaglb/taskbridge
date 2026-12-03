"""Raw-SQL CRUD operations for Salih Hafızoğlu's tables: categories, tasks, task_skills, task_attachments.

Every function takes an open psycopg2 connection and uses parameterised SQL only (NFR-10).
The caller decides when to commit, so multi-statement operations are real transactions (NFR-05).

Run the demo (rolls everything back, so the data stays untouched):
    python -m crud.salih_crud            # dry run
    python -m crud.salih_crud --commit   # keep the changes
"""
import sys

import psycopg2.extras

from app.db import get_conn


def _cur(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


# ───────────────────────────── categories (FR-15, admin only) ─────────────────────────────
def create_category(conn, admin_id, name, description=None):                                               # C
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO categories (name, description)
               SELECT %s, %s WHERE EXISTS (SELECT 1 FROM users WHERE user_id = %s AND role = 'admin')
               RETURNING category_id""",
            (name, description, admin_id))
        row = cur.fetchone()
        return row["category_id"] if row else None      # None → user is not an admin


def list_categories(conn, include_inactive=False):                                                        # R
    with _cur(conn) as cur:
        cur.execute(
            """SELECT c.category_id, c.name, c.description, c.is_active, COUNT(t.task_id) AS task_count
               FROM categories c LEFT JOIN tasks t ON t.category_id = c.category_id
               WHERE c.is_active OR %s
               GROUP BY c.category_id ORDER BY c.name""", (include_inactive,))
        return cur.fetchall()


def update_category(conn, category_id, admin_id, name, description, is_active=True):                     # U
    with conn.cursor() as cur:
        cur.execute("UPDATE categories SET name = %s, description = %s, is_active = %s WHERE category_id = %s "
                    "AND EXISTS (SELECT 1 FROM users WHERE user_id = %s AND role = 'admin')",
                    (name, description, is_active, category_id, admin_id))
        return cur.rowcount                              # 1 = updated, 0 = not an admin / not found


def delete_category(conn, category_id, admin_id):                                                         # D (or deactivate)
    """M2 plan: DELETE only if no task uses the category (tasks → categories is RESTRICT), otherwise is_active = FALSE.
    Returns 'deleted', 'deactivated' or None (not an admin / not found)."""
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM users WHERE user_id = %s AND role = 'admin'", (admin_id,))
        if cur.fetchone() is None:
            return None
        cur.execute("DELETE FROM categories c WHERE c.category_id = %s "
                    "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.category_id = c.category_id)", (category_id,))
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


def list_tasks_for_client(conn, client_id):                                                               # R
    """FR-06: the client's own tasks with status and proposal counts."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT t.task_id, t.title, t.status, t.budget, t.deadline, COUNT(pr.proposal_id) AS proposal_count
               FROM tasks t LEFT JOIN proposals pr ON pr.task_id = t.task_id
               WHERE t.client_id = %s AND NOT t.is_removed
               GROUP BY t.task_id ORDER BY t.created_at DESC""", (client_id,))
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


if __name__ == "__main__":
    demo(commit="--commit" in sys.argv)
