"""Route tests for the task pages and the admin category / moderation pages
(Salih Hafızoğlu – FR-04, FR-05, FR-06, FR-15, NFR-01, NFR-08).

Same approach as tests/submission_payment_tests.py: the real Flask app is driven with its test client against the
configured PostgreSQL database; every connection the app opens is one shared connection, each request transaction is a
savepoint, and the whole run is rolled back at the end. Uploaded files go to a temporary folder that is removed.

    python -m tests.task_route_tests          # prints PASS/FAIL per check, exit code 1 if anything failed
"""
import io
import shutil
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

import psycopg2
import psycopg2.extras

import app.tasks as tasks_module
from app import create_app
from app.db import get_conn
from tests.submission_payment_tests import RESULTS, SharedConnection, check, login, one, post

TITLE = "Route test: translate a product sheet"
DESCRIPTION = "Translate a two-page product sheet from English to Turkish."


def main():
    real = get_conn()
    shared = SharedConnection(real)
    original_connect = psycopg2.connect
    psycopg2.connect = lambda *a, **k: shared.start()         # app.db.get_conn → the shared connection
    tmp = Path(tempfile.mkdtemp(prefix="taskbridge_task_test_"))
    tasks_module.PROJECT_ROOT, tasks_module.UPLOAD_DIR = tmp, tmp / "uploads" / "tasks"
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()
    cur = real.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        def column(sql, params=()):
            cur.execute(sql, params)
            return [list(r.values())[0] for r in cur.fetchall()]

        active = "account_status = 'active'"
        admin = one(cur, f"SELECT user_id FROM users WHERE role = 'admin' AND {active} ORDER BY user_id LIMIT 1")["user_id"]
        client_a, client_b = column(f"SELECT user_id FROM users WHERE role = 'client' AND {active} ORDER BY user_id LIMIT 2")
        freelancer = one(cur, f"SELECT user_id FROM users WHERE role = 'freelancer' AND {active} "
                              "ORDER BY user_id LIMIT 1")["user_id"]
        category = one(cur, "SELECT category_id FROM categories WHERE is_active ORDER BY category_id LIMIT 1")["category_id"]
        skills = column("SELECT skill_id FROM skills WHERE is_active ORDER BY skill_id LIMIT 3")
        deadline = (date.today() + timedelta(days=30)).isoformat()
        print(f"admin {admin}, clients {client_a}/{client_b}, freelancer {freelancer}, category {category}\n")

        def task_form(**over):
            data = {"title": TITLE, "description": DESCRIPTION, "category_id": str(category),
                    "skill_ids": [str(s) for s in skills[:2]], "budget": "250.00", "deadline": deadline}
            data.update(over)
            return data

        print("Access control (NFR-01)")
        login(c, None)
        check("guest opens /tasks -> 200", c.get("/tasks").status_code == 200)
        check("guest opens /tasks/new -> 401", c.get("/tasks/new").status_code == 401)
        login(c, freelancer)
        check("freelancer opens /tasks/new -> 403", c.get("/tasks/new").status_code == 403)
        login(c, client_a)
        check("client opens /tasks/new -> 200", c.get("/tasks/new").status_code == 200)
        r = c.post("/tasks/new", data=task_form())
        check("POST without csrf_token -> 400", r.status_code == 400)

        print("\nFR-04 – post, edit, download, delete")
        r = post(c, "/tasks/new", task_form(attachments=(io.BytesIO(b"glossary: product = urun"), "glossary.txt")),
                 content_type="multipart/form-data")
        task = one(cur, "SELECT task_id, status FROM tasks WHERE title = %s AND client_id = %s", (TITLE, client_a))
        check("client posts a task with 2 skills and a txt file", r.status_code == 200 and task is not None
              and b"2 skill(s) and 1 attachment(s)" in r.data, r.data[:300])
        tid = task["task_id"]
        n_skills = one(cur, "SELECT COUNT(*) AS n FROM task_skills WHERE task_id = %s", (tid,))["n"]
        att = one(cur, "SELECT attachment_id, file_path, file_type FROM task_attachments WHERE task_id = %s", (tid,))
        check("task_skills and task_attachments rows written", n_skills == 2 and att and att["file_type"] == "txt", att)
        check("the file is stored on disk", (tmp / att["file_path"]).is_file())
        r = post(c, "/tasks/new", task_form(title="Bad file task", attachments=(io.BytesIO(b"MZ"), "tool.exe")),
                 content_type="multipart/form-data")
        check(".exe attachment rejected (400), nothing stored", r.status_code == 400 and one(
            cur, "SELECT COUNT(*) AS n FROM tasks WHERE title = 'Bad file task'")["n"] == 0)

        check("owner opens the edit page -> 200", c.get(f"/tasks/{tid}/edit").status_code == 200)
        r = post(c, f"/tasks/{tid}/edit", task_form(title=TITLE + " (v2)", budget="300",
                                                     skill_ids=[str(skills[2])]))
        row = one(cur, "SELECT title, budget FROM tasks WHERE task_id = %s", (tid,))
        skill_now = column("SELECT skill_id FROM task_skills WHERE task_id = %s", (tid,))
        check("owner edits title, budget and skills", b"Task updated" in r.data and row["title"].endswith("(v2)")
              and str(row["budget"]) == "300.00" and skill_now == [skills[2]], (row, skill_now))

        login(c, None)
        r = c.get(f"/tasks/{tid}/attachments/{att['attachment_id']}")
        check("attachment download -> 200 with the same bytes", r.status_code == 200
              and r.data == b"glossary: product = urun")
        r.close()                                   # release the file handle (Windows cannot delete an open file)
        login(c, client_b)
        check("another client opens the edit page -> 403", c.get(f"/tasks/{tid}/edit").status_code == 403)
        check("another client posts the edit form -> 403", post(c, f"/tasks/{tid}/edit", task_form()).status_code == 403)
        check("another client deletes -> 403", post(c, f"/tasks/{tid}/delete").status_code == 403)

        login(c, client_a)
        r = post(c, f"/tasks/{tid}/delete")
        check("owner deletes the task without proposals (rows and file gone)",
              b"deleted (it had no proposals)" in r.data
              and one(cur, "SELECT COUNT(*) AS n FROM tasks WHERE task_id = %s", (tid,))["n"] == 0
              and not (tmp / att["file_path"]).exists())
        busy = one(cur, f"""SELECT t.task_id, t.client_id FROM tasks t JOIN users u ON u.user_id = t.client_id AND u.{active}
                            WHERE t.status = 'open' AND NOT t.is_removed
                              AND EXISTS (SELECT 1 FROM proposals p WHERE p.task_id = t.task_id AND p.status = 'pending')
                            ORDER BY t.task_id LIMIT 1""")
        login(c, busy["client_id"])
        r = post(c, f"/tasks/{busy['task_id']}/delete")
        st = one(cur, """SELECT t.status, (SELECT COUNT(*) FROM proposals p WHERE p.task_id = t.task_id
                                           AND p.status = 'pending') AS pending FROM tasks t WHERE t.task_id = %s""",
                 (busy["task_id"],))
        check("owner cancels a task with proposals (pending proposals rejected)",
              b"cancelled" in r.data and st["status"] == "cancelled" and st["pending"] == 0, st)

        print("\nFR-15 – admin category management")
        for who, uid in (("client", client_a), ("freelancer", freelancer)):
            login(c, uid)
            check(f"{who} opens /admin/categories -> 403", c.get("/admin/categories").status_code == 403)
        login(c, admin)
        check("admin opens /admin/categories -> 200", c.get("/admin/categories").status_code == 200)
        r = post(c, "/admin/categories", {"name": "Route Test Category", "description": "Created by the route test"})
        new_cat = one(cur, "SELECT category_id, is_active FROM categories WHERE name = 'Route Test Category'")
        check("admin creates a category", r.status_code == 200 and new_cat and new_cat["is_active"])
        r = post(c, "/admin/categories", {"name": "Route Test Category"})
        check("duplicate name -> 400 with a field message", r.status_code == 400 and b"already exists" in r.data)
        r = post(c, "/admin/categories", {"name": ""})
        check("empty name -> 400", r.status_code == 400)
        cid = new_cat["category_id"]
        r = post(c, f"/admin/categories/{cid}/edit", {"name": "Route Test Category 2", "description": ""})
        row = one(cur, "SELECT name, description, is_active FROM categories WHERE category_id = %s", (cid,))
        check("admin renames and deactivates it (checkbox off)", b"saved (inactive)" in r.data
              and row["name"] == "Route Test Category 2" and row["description"] is None and not row["is_active"], row)
        login(c, client_a)
        check("inactive category is not offered in the post-task form",
              b"Route Test Category 2" not in c.get("/tasks/new").data)
        login(c, admin)
        post(c, f"/admin/categories/{cid}/edit", {"name": "Route Test Category 2", "is_active": "1"})
        check("admin activates it again", one(cur, "SELECT is_active FROM categories WHERE category_id = %s", (cid,))["is_active"])
        other = one(cur, "SELECT name FROM categories WHERE category_id <> %s LIMIT 1", (cid,))["name"]
        r = post(c, f"/admin/categories/{cid}/edit", {"name": other, "is_active": "1"})
        check("rename to an existing name -> 400", r.status_code == 400 and b"already exists" in r.data)
        r = post(c, f"/admin/categories/{cid}/delete")
        check("delete unused category -> deleted", b"deleted (no task or skill used it)" in r.data
              and one(cur, "SELECT COUNT(*) AS n FROM categories WHERE category_id = %s", (cid,))["n"] == 0)
        r = post(c, f"/admin/categories/{category}/delete")
        check("delete used category -> deactivated, not deleted", b"deactivated instead of deleted" in r.data
              and one(cur, "SELECT is_active FROM categories WHERE category_id = %s", (category,))["is_active"] is False)
        used = one(cur, f"""SELECT t.task_id, t.client_id FROM tasks t JOIN users u ON u.user_id = t.client_id AND u.{active}
                            WHERE t.category_id = %s AND t.status = 'open' AND NOT t.is_removed
                            ORDER BY t.task_id LIMIT 1""", (category,))
        login(c, None)
        check("a task of the deactivated category still opens -> 200",
              c.get(f"/tasks/{used['task_id']}").status_code == 200)
        login(c, used["client_id"])
        check("its owner can still edit it (category kept, marked inactive)",
              b"(inactive)" in c.get(f"/tasks/{used['task_id']}/edit").data)
        login(c, admin)
        check("unknown category -> 404", post(c, "/admin/categories/999999/delete").status_code == 404)

        print("\nFR-15 – admin removes / restores a task")
        target = one(cur, f"""SELECT t.task_id, t.title, t.client_id FROM tasks t
                              JOIN users u ON u.user_id = t.client_id AND u.{active}
                              WHERE t.status = 'open' AND NOT t.is_removed ORDER BY t.task_id DESC LIMIT 1""")
        tid, link = target["task_id"], f'/tasks/{target["task_id"]}"'.encode()
        search = "/tasks?" + urlencode({"q": target["title"], "status": "all"})
        login(c, None)
        check("before: the task is found by search", link in c.get(search).data)
        for who, uid in (("client", target["client_id"]), ("freelancer", freelancer)):
            login(c, uid)
            check(f"{who} cannot moderate -> 403", post(c, f"/tasks/{tid}/moderate", {"action": "remove"}).status_code == 403)
        login(c, admin)
        check("unknown action -> 400", post(c, f"/tasks/{tid}/moderate", {"action": "delete"}).status_code == 400)
        r = post(c, f"/tasks/{tid}/moderate", {"action": "remove"})
        check("admin removes the task (is_removed = TRUE)", b"Removed by an administrator" in r.data
              and one(cur, "SELECT is_removed FROM tasks WHERE task_id = %s", (tid,))["is_removed"])
        login(c, None)
        check("guest opens the removed task -> 404", c.get(f"/tasks/{tid}").status_code == 404)
        check("the removed task disappears from /tasks (Q-03)", link not in c.get(search).data)
        login(c, target["client_id"])
        check("owner gets 404 and it is gone from My tasks (Q-04)", c.get(f"/tasks/{tid}").status_code == 404
              and link not in c.get("/my-tasks").data)
        login(c, admin)
        r = post(c, f"/tasks/{tid}/moderate", {"action": "restore"})
        check("admin restores it", b"Task restored" in r.data
              and not one(cur, "SELECT is_removed FROM tasks WHERE task_id = %s", (tid,))["is_removed"])
        login(c, None)
        check("visible again for guests (detail 200 and in search)",
              c.get(f"/tasks/{tid}").status_code == 200 and link in c.get(search).data)
        login(c, admin)
        check("moderating an unknown task -> 404",
              post(c, "/tasks/999999/moderate", {"action": "remove"}).status_code == 404)

        print("\nConsistency after all requests (sql/consistency_checks.sql)")
        root = Path(__file__).resolve().parent.parent
        cur.execute((root / "sql" / "consistency_checks.sql").read_text(encoding="utf-8"))
        bad = [row for row in cur.fetchall() if row["violations"]]
        check("consistency_checks.sql: every check shows 0 violations", not bad, bad)
    finally:
        cur.close()
        real.rollback()                                        # nothing of the test run stays in the database
        real.close()
        psycopg2.connect = original_connect
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed; all changes rolled back.")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
