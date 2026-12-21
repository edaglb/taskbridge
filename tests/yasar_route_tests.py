"""Flask + PostgreSQL checks for FR-13 to FR-15. Run with python -m tests.yasar_route_tests.

Use a seeded development database. All test rows roll back, but sequences can advance.
"""
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2
from psycopg2.extras import RealDictCursor

from app import create_app
from app.db import get_conn
from app.reports import QUERY_FILE
from crud.yasar_crud import list_reviews
from tests.submission_payment_tests import SharedConnection, login, one, post


class YasarRoutes(unittest.TestCase):
    def setUp(self):
        self.db = get_conn()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        self.cur = self.db.cursor(cursor_factory=RealDictCursor)
        self.addCleanup(self.cur.close)
        shared = SharedConnection(self.db)
        connect = patch.object(psycopg2, "connect", side_effect=lambda *a, **kw: shared.start())
        connect.start()
        self.addCleanup(connect.stop)
        app = create_app()
        app.config["TESTING"] = True
        self.c = app.test_client()
        self.admin = one(self.cur, """SELECT user_id, email FROM users
                            WHERE role='admin' AND account_status='active' ORDER BY user_id LIMIT 1""")
        self.job = one(self.cur, """SELECT a.assignment_id, a.task_id, t.client_id, p.freelancer_id,
                                           c.email AS client, f.email AS freelancer
                         FROM assignments a JOIN tasks t ON t.task_id=a.task_id
                         JOIN proposals p ON p.proposal_id=a.proposal_id
                         JOIN users c ON c.user_id=t.client_id JOIN users f ON f.user_id=p.freelancer_id
                         WHERE a.status='completed' AND c.account_status='active' AND f.account_status='active'
                           AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.assignment_id=a.assignment_id
                                           AND r.reviewer_id=t.client_id)
                         ORDER BY a.assignment_id LIMIT 1""")
        self.assertTrue(self.admin and self.job, "Need an active admin and a completed job awaiting a client review.")
        self.aid = self.job["assignment_id"]
        self.thread = f"/assignments/{self.aid}/messages"
        self.review = f"/assignments/{self.aid}/review"
        self.admin_id = self.admin["user_id"]
        self.client_id = self.job["client_id"]
        self.freelancer = self.job["freelancer_id"]

    def value(self, sql, *args):
        row = one(self.cur, sql, args)
        return next(iter(row.values())) if row else None

    def test_access_and_forms(self):
        for path in ("/admin/skills", "/admin/reviews", "/admin/reports", "/notifications/view", self.thread):
            self.assertEqual(self.c.get(path).status_code, 401)
        login(self.c, self.client_id)
        for path in ("/admin/skills", "/admin/reviews", "/admin/reports"):
            self.assertEqual(self.c.get(path).status_code, 403)
        review_paths = ("/admin/reviews/1/remove", "/admin/reviews/1/hide")
        for path in ("/admin/skills/1/edit", "/admin/skills/1/delete", *review_paths):
            self.assertEqual(post(self.c, path).status_code, 403)
        login(self.c, self.admin_id)
        self.assertEqual(self.c.get(self.thread).status_code, 403)
        self.assertEqual(post(self.c, self.thread, {"body": "unauthorized"}).status_code, 403)
        self.assertEqual(self.c.post("/admin/skills/1/delete").status_code, 400)
        for path in review_paths:
            self.assertEqual(self.c.get(path).status_code, 405)
            self.assertEqual(self.c.post(path).status_code, 400)
        self.assertEqual(self.c.get("/admin/reviews?assignment_id=abc").status_code, 400)
        self.assertEqual(self.c.get("/admin/reviews?page=no").status_code, 400)
        self.assertIn(b"Previous", self.c.get("/admin/reviews?page=2").data)
        # Forms opened before the route change can still post to /hide.
        rid = self.value("SELECT min(review_id) FROM reviews WHERE NOT is_removed")
        self.assertIn(b"Review hidden", post(self.c, f"/admin/reviews/{rid}/hide").data)
        self.assertTrue(self.value("SELECT is_removed FROM reviews WHERE review_id=%s", rid))

    def test_skill_lifecycle_and_validation(self):
        login(self.c, self.admin_id)
        name = "M4 " + uuid4().hex
        path = "/admin/skills"
        self.assertEqual(post(self.c, path, {"name": " "}).status_code, 400)
        self.assertEqual(post(self.c, path, {"name": "x"*81}).status_code, 400)
        self.assertIn(name.encode(), post(self.c, path, {"name": name}).data)
        sid = self.value("SELECT skill_id FROM skills WHERE name=%s", name)
        edit = f"{path}/{sid}/edit"
        self.assertIn(b"Save changes", self.c.get(edit).data)
        data = {"name": name+" v2", "is_active": "0", "category_id": "-1"}
        self.assertEqual(post(self.c, edit, data).status_code, 400)
        self.assertEqual(self.value("SELECT name FROM skills WHERE skill_id=%s", sid), name)
        data["category_id"] = self.value("SELECT min(category_id) FROM categories")
        self.assertEqual(post(self.c, edit, data).status_code, 200)
        self.assertTrue(self.value("SELECT NOT is_active AND category_id=%s AND name=%s FROM skills WHERE skill_id=%s",
                                   data["category_id"], data["name"], sid))
        self.assertEqual(post(self.c, path, data).status_code, 400)
        self.assertIn(b"Unused skill deleted", post(self.c, f"{path}/{sid}/delete").data)
        self.assertIsNone(self.value("SELECT skill_id FROM skills WHERE skill_id=%s", sid))

    def test_referenced_skill_keeps_links(self):
        login(self.c, self.admin_id)
        sid = self.value("""SELECT skill_id FROM skills JOIN task_skills USING(skill_id)
                            WHERE is_active ORDER BY skill_id LIMIT 1""")
        count = """SELECT (SELECT count(*) FROM task_skills WHERE skill_id=%s) +
                          (SELECT count(*) FROM freelancer_skills WHERE skill_id=%s)"""
        before = self.value(count, sid, sid)
        self.assertGreater(before, 0)
        self.assertIn(b"Skill deactivated", post(self.c, f"/admin/skills/{sid}/delete").data)
        self.assertIs(self.value("SELECT is_active FROM skills WHERE skill_id=%s", sid), False)
        self.assertEqual(self.value(count, sid, sid), before)

    def test_message_and_notification_ownership(self):
        login(self.c, self.client_id)
        body = "M4 <test> " + uuid4().hex
        self.assertEqual(post(self.c, self.thread, {"body": "   "}).status_code, 400)
        self.assertIn(b"&lt;test&gt;", post(self.c, self.thread, {"body": body}).data)
        mid = self.value("SELECT message_id FROM messages WHERE body=%s AND sender_id=%s", body, self.client_id)
        nid = self.value("""SELECT notification_id FROM notifications WHERE user_id=%s AND task_id=%s
                            AND type='new_message' ORDER BY notification_id DESC LIMIT 1""",
                         self.freelancer, self.job["task_id"])
        msg, notice = f"{self.thread}/{mid}", f"/notifications/{nid}"
        self.assertEqual(post(self.c, msg+"/read").status_code, 404)
        self.assertEqual(post(self.c, notice+"/delete").status_code, 404)
        post(self.c, notice+"/read")
        self.assertIs(self.value("SELECT is_read FROM notifications WHERE notification_id=%s", nid), False)
        self.assertEqual(post(self.c, f"/assignments/0/messages/{mid}/delete").status_code, 404)
        login(self.c, self.freelancer)
        self.assertEqual(post(self.c, msg+"/delete").status_code, 404)
        self.assertEqual(post(self.c, f"/assignments/0/messages/{mid}/read").status_code, 404)
        self.assertIn(b"Mark as read", self.c.get(self.thread).data)
        self.assertEqual(post(self.c, msg+"/read").status_code, 200)
        self.assertTrue(self.value("SELECT is_read FROM messages WHERE message_id=%s", mid))
        self.assertIs(self.value("SELECT is_read FROM notifications WHERE notification_id=%s", nid), False)
        self.assertEqual(post(self.c, notice+"/read").status_code, 200)
        notices = self.c.get("/notifications").get_json()
        self.assertTrue(any(n["notification_id"] == nid and n["is_read"] for n in notices))
        self.assertIn(b"Notification deleted", post(self.c, notice+"/delete").data)
        self.assertIsNone(self.value("SELECT notification_id FROM notifications WHERE notification_id=%s", nid))
        login(self.c, self.client_id)
        self.assertIn(b"Message deleted", post(self.c, msg+"/delete").data)
        self.assertIsNone(self.value("SELECT message_id FROM messages WHERE message_id=%s", mid))

    def test_failed_notification_rolls_back_message(self):
        login(self.c, self.client_id)
        body = uuid4().hex
        with patch("crud.yasar_crud.create_notification", side_effect=ValueError("simulated write failure")):
            self.assertEqual(post(self.c, self.thread, {"body": body}).status_code, 400)
        self.assertEqual(self.value("SELECT count(*) FROM messages WHERE body=%s", body), 0)

    def test_review_once_and_moderation(self):
        login(self.c, self.client_id)
        count = """SELECT count(*) FROM notifications WHERE task_id=%s AND type='review_received'
                   AND user_id=%s"""
        args = self.job["task_id"], self.freelancer
        before = self.value(count, *args)
        self.assertEqual(post(self.c, self.review, {"rating": "6"}).status_code, 400)
        unfinished = self.value("""SELECT a.assignment_id FROM assignments a JOIN tasks t USING(task_id)
                                  WHERE t.client_id=%s AND a.status <> 'completed' LIMIT 1""", self.client_id)
        if unfinished is not None:
            self.assertEqual(post(self.c, f"/assignments/{unfinished}/review", {"rating": "3"}).status_code, 400)
        data = {"rating": "4", "comment": "M4 review " + uuid4().hex}
        self.assertIn(b"Review submitted", post(self.c, self.review, data).data)
        rid = self.value("SELECT review_id FROM reviews WHERE comment=%s AND reviewee_id=%s",
                         data["comment"], self.freelancer)
        self.assertIn(rid, [r["review_id"] for r in list_reviews(self.db, self.freelancer)])
        url = f"/admin/reviews/{rid}/remove?assignment_id={self.aid}"
        self.assertEqual(post(self.c, url).status_code, 403)
        login(self.c, self.admin_id)
        queue = self.c.get(f"/admin/reviews?assignment_id={self.aid}").data
        self.assertIn(data["comment"].encode(), queue)
        self.assertIn(f'action="/admin/reviews/{rid}/remove?'.encode(), queue)
        result = post(self.c, url)
        self.assertIn(b"Review hidden", result.data)
        self.assertEqual(result.history[0].status_code, 303)
        self.assertEqual(result.request.args["assignment_id"], str(self.aid))
        self.assertTrue(self.value("SELECT is_removed FROM reviews WHERE review_id=%s", rid))
        self.assertNotIn(rid, [r["review_id"] for r in list_reviews(self.db, self.freelancer)])
        self.assertEqual(post(self.c, url).status_code, 404)
        login(self.c, self.client_id)
        self.assertIn(b"already reviewed", post(self.c, self.review, data).data)
        self.assertEqual(self.value(count, *args), before+1)

    def test_reports_match_database(self):
        login(self.c, self.admin_id)
        response = self.c.get("/admin/reports")
        self.assertEqual(response.status_code, 200)
        q9, marker, q10 = QUERY_FILE.read_text(encoding="utf-8-sig").partition("\n-- Q-10 ")
        self.cur.execute(q9)
        categories = self.cur.fetchall()
        self.assertEqual(len(categories), self.value("SELECT count(*) FROM categories"))
        self.assertEqual(sum(c["task_count"] for c in categories), self.value("SELECT count(*) FROM tasks"))
        self.assertEqual(sum(c["released_volume"] for c in categories),
                         self.value("SELECT coalesce(sum(amount),0) FROM payments WHERE status='released'"))
        self.cur.execute(marker+q10)
        queue = self.cur.fetchall()
        self.assertEqual(len(queue), len({r["user_id"] for r in queue}))
        self.assertEqual(response.data.count(b"<tr>"), len(categories)+len(queue)+2)
        print(f"\nQ-09: {len(categories)} categories. Q-10: {len(queue)} distinct users.")
        print(f"Demo: assignment #{self.aid}, task #{self.job['task_id']}, admin {self.admin['email']}, "
              f"client {self.job['client']}, freelancer {self.job['freelancer']}.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
