"""Route tests for the submission and payment pages (Eray Akdemir – FR-10, FR-11, FR-12, FR-14, NFR-07, NFR-08).

The real Flask application is driven with its test client against the configured PostgreSQL database
(same PG* / DATABASE_URL variables as the app). Every request runs through the normal routes, CSRF check, role
decorators, transaction() and raw SQL. To leave the database unchanged, all requests share ONE connection: each
transaction of a request becomes a savepoint (commit keeps the work, rollback undoes only that request), and the whole
run is rolled back at the end. Uploaded files are written to a temporary folder that is removed afterwards.

    python -m tests.submission_payment_tests          # prints PASS/FAIL per check, exit code 1 if anything failed
"""
import io
import shutil
import sys
import tempfile
from pathlib import Path

import psycopg2
import psycopg2.extras

import app.submissions as subm
from app import create_app
from app.db import get_conn

TOKEN = "test-csrf-token"
RESULTS = []


class SharedConnection:
    """Stands in for every connection the app opens during the test run (see the module docstring)."""

    def __init__(self, real):
        self.real = real

    def start(self):
        with self.real.cursor() as cur:
            cur.execute("SAVEPOINT tb_request")
        return self

    def cursor(self, *args, **kwargs):
        return self.real.cursor(*args, **kwargs)

    def commit(self):                       # the work stays inside the outer transaction (rolled back at the end)
        pass

    def rollback(self):                     # undo only the current request's transaction
        with self.real.cursor() as cur:
            cur.execute("ROLLBACK TO SAVEPOINT tb_request")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type:
            self.rollback()
        return False


def check(label, condition, detail=""):
    RESULTS.append(bool(condition))
    print(f"  {'PASS' if condition else 'FAIL'}  {label}{'' if condition else f'  ({detail})'}")


def one(cur, sql, params=()):
    cur.execute(sql, params)
    return cur.fetchone()


def login(client, user_id):
    with client.session_transaction() as s:
        s.clear()
        if user_id is not None:
            s["user_id"] = user_id
        s["csrf_token"] = TOKEN


def post(client, url, data=None, **kwargs):
    data = dict(data or {})
    data.setdefault("csrf_token", TOKEN)
    return client.post(url, data=data, follow_redirects=True, **kwargs)


def upload(*files):
    """Multipart field 'files' with (name, bytes) pairs."""
    return [(io.BytesIO(content), name) for name, content in files]


def main():
    real = get_conn()
    shared = SharedConnection(real)
    original_connect = psycopg2.connect
    psycopg2.connect = lambda *a, **k: shared.start()         # app.db.get_conn → the shared connection
    tmp = Path(tempfile.mkdtemp(prefix="taskbridge_test_"))
    subm.PROJECT_ROOT, subm.UPLOAD_DIR = tmp, tmp / "uploads" / "submissions"
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()
    cur = real.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur.execute("""SELECT a.assignment_id, a.task_id, t.client_id, pr.freelancer_id
                              FROM assignments a JOIN tasks t ON t.task_id = a.task_id
                              JOIN proposals pr ON pr.proposal_id = a.proposal_id
                              JOIN payments p ON p.assignment_id = a.assignment_id AND p.status = 'held'
                              JOIN users uc ON uc.user_id = t.client_id AND uc.account_status = 'active'
                              JOIN users uf ON uf.user_id = pr.freelancer_id AND uf.account_status = 'active'
                              WHERE a.status = 'active' AND t.status = 'in_progress'
                                AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = a.assignment_id)
                              ORDER BY a.assignment_id LIMIT 2""")
        jobs = cur.fetchall()
        if len(jobs) < 2:
            raise SystemExit("Needs two active assignments without submissions – run seed.py first.")
        job, other = jobs
        aid, client_id, free_id = job["assignment_id"], job["client_id"], job["freelancer_id"]
        admin = one(cur, "SELECT user_id FROM users WHERE role = 'admin' AND account_status = 'active' "
                         "ORDER BY user_id LIMIT 1")["user_id"]
        outsider = one(cur, "SELECT user_id FROM users WHERE role = 'client' AND account_status = 'active' "
                            "AND user_id NOT IN (%s, %s) ORDER BY user_id LIMIT 1", (client_id, other["client_id"]))["user_id"]
        print(f"Assignment {aid}: client {client_id}, freelancer {free_id}; refund test on assignment "
              f"{other['assignment_id']}; admin {admin}; outsider {outsider}\n")

        def state(a):
            return one(cur, """SELECT a.status AS a_st, a.completed_at, t.status AS t_st, p.payment_id, p.status AS p_st,
                                      (SELECT COUNT(*) FROM payment_logs l WHERE l.payment_id = p.payment_id) AS logs
                               FROM assignments a JOIN tasks t ON t.task_id = a.task_id
                               JOIN payments p ON p.assignment_id = a.assignment_id WHERE a.assignment_id = %s""", (a,))

        def versions(a):
            cur.execute("""SELECT s.submission_id, s.version_no, s.status, s.client_feedback, s.reviewed_at,
                                  (SELECT COUNT(*) FROM submission_files f WHERE f.submission_id = s.submission_id) AS files
                           FROM submissions s WHERE s.assignment_id = %s ORDER BY s.version_no""", (a,))
            return cur.fetchall()

        def notes(user_id, kind, task_id):
            return one(cur, "SELECT COUNT(*) AS n FROM notifications WHERE user_id = %s AND type = %s AND task_id = %s",
                       (user_id, kind, task_id))["n"]

        page = f"/assignments/{aid}/submissions"
        print("Access control")
        login(c, None)
        check("guest opens the submissions page -> 401", c.get(page).status_code == 401)
        login(c, outsider)
        check("a client who is not a party -> 403", c.get(page).status_code == 403)
        login(c, free_id)
        check("unknown assignment -> 404", c.get("/assignments/999999/submissions").status_code == 404)
        check("the freelancer of the assignment -> 200", c.get(page).status_code == 200)
        r = c.post(page, data={"notes": "x"})
        check("POST without CSRF token -> 400", r.status_code == 400)
        login(c, client_id)
        check("the client cannot upload a version -> 403", post(c, page, {"notes": "x"}).status_code == 403)

        print("\nFR-10 / NFR-08 – submit a version")
        login(c, free_id)
        r = post(c, page, {"notes": "x", "files": upload(("tool.exe", b"MZ"))}, content_type="multipart/form-data")
        check(".exe file rejected with a message, nothing written",
              b"file type must be one of" in r.data and not versions(aid), r.data[:200])
        r = post(c, page, {"notes": "x", "files": upload(*[(f"f{i}.txt", b"x") for i in range(6)])},
                 content_type="multipart/form-data")
        check("6 files rejected (at most 5)", b"at most 5 files" in r.data and not versions(aid))
        r = post(c, page, {"notes": "x", "files": upload(("empty.txt", b""))}, content_type="multipart/form-data")
        check("empty file rejected (1 byte – 10 MB)", b"file size must be between" in r.data and not versions(aid))
        r = post(c, page, {"notes": "First draft", "files": upload(("draft_v1.pdf", b"%PDF-1.4 test"), ("notes.txt", b"old"))},
                 content_type="multipart/form-data")
        v = versions(aid)
        check("valid upload creates version 1 (pending_review) with 2 files",
              b"submitted for review" in r.data and len(v) == 1 and v[0]["status"] == "pending_review" and v[0]["files"] == 2, v)
        check("task status becomes 'submitted'", state(aid)["t_st"] == "submitted")
        check("the client gets a new_submission notification", notes(client_id, "new_submission", job["task_id"]) >= 1)
        stored = list((tmp / "uploads" / "submissions" / str(aid)).glob("*"))
        check("both files are stored on disk", len(stored) == 2, stored)
        r = post(c, page, {"notes": "again", "files": upload(("again.txt", b"x"))}, content_type="multipart/form-data")
        check("a second version while v1 is pending is refused",
              b"still waiting for the client" in r.data and len(versions(aid)) == 1)
        check("the refused upload left no file on disk",
              len(list((tmp / "uploads" / "submissions" / str(aid)).glob("*"))) == 2)

        print("\nFR-10 – remove a file of the pending version")
        cur.execute("""SELECT f.file_id, f.file_name, f.file_type FROM submission_files f
                       JOIN submissions s ON s.submission_id = f.submission_id
                       WHERE s.assignment_id = %s ORDER BY f.file_id""", (aid,))
        files = cur.fetchall()
        check("file_type is generated from the file name (pdf, txt)", [f["file_type"] for f in files] == ["pdf", "txt"], files)
        r = post(c, f"/submission-files/{files[1]['file_id']}/delete")
        check("the freelancer removes notes.txt", b"was removed" in r.data and versions(aid)[0]["files"] == 1)
        r = post(c, f"/submission-files/{files[0]['file_id']}/delete")
        check("the last file of a version cannot be removed", b"at least one file" in r.data and versions(aid)[0]["files"] == 1)
        login(c, client_id)
        r = c.get(f"/submission-files/{files[0]['file_id']}")
        check("the client downloads the file (same bytes)", r.status_code == 200 and r.data == b"%PDF-1.4 test")
        login(c, outsider)
        check("an outsider cannot download it -> 404", c.get(f"/submission-files/{files[0]['file_id']}").status_code == 404)

        print("\nFR-11 – request a revision")
        sub1 = versions(aid)[0]["submission_id"]
        login(c, free_id)
        check("the freelancer cannot review -> 403", post(c, f"/submissions/{sub1}/revision", {"feedback": "x" * 10}).status_code == 403)
        login(c, client_id)
        r = post(c, f"/submissions/{sub1}/revision", {"feedback": "abc"})
        check("feedback shorter than 5 characters is refused", b"Feedback must be" in r.data and versions(aid)[0]["status"] == "pending_review")
        r = post(c, f"/submissions/{sub1}/revision", {"feedback": "Please add the summary table on page 2."})
        v = versions(aid)[0]
        check("version 1 -> revision_requested with feedback and reviewed_at",
              v["status"] == "revision_requested" and v["client_feedback"].startswith("Please add") and v["reviewed_at"])
        check("task back to 'in_progress'", state(aid)["t_st"] == "in_progress")
        check("the freelancer gets a revision_requested notification", notes(free_id, "revision_requested", job["task_id"]) >= 1)

        print("\nFR-11 + FR-12 + NFR-07 – approve version 2 (one transaction)")
        login(c, free_id)
        post(c, page, {"notes": "Summary table added", "files": upload(("final_v2.pdf", b"%PDF final"))},
             content_type="multipart/form-data")
        sub2 = versions(aid)[1]["submission_id"]
        check("version 2 is pending_review", versions(aid)[1]["status"] == "pending_review")
        check("the freelancer cannot approve -> 403", post(c, f"/submissions/{sub2}/approve").status_code == 403)
        login(c, outsider)
        r = post(c, f"/submissions/{sub2}/approve")
        check("another client cannot approve (nothing changes)",
              b"Only the client can approve" in r.data and state(aid)["p_st"] == "held")
        login(c, client_id)
        r = post(c, f"/submissions/{sub2}/approve")
        st, v2 = state(aid), versions(aid)[1]
        check("approved: version, assignment and task completed, payment released",
              b"Work approved" in r.data and v2["status"] == "approved" and st["a_st"] == "completed"
              and st["t_st"] == "completed" and st["p_st"] == "released", st)
        check("approval time = completion time of the assignment", v2["reviewed_at"] == st["completed_at"])
        log = one(cur, "SELECT old_status, new_status, changed_by FROM payment_logs WHERE payment_id = %s "
                       "ORDER BY log_id DESC LIMIT 1", (st["payment_id"],))
        check("audit row held -> released by the client", st["logs"] == 2 and log["old_status"] == "held"
              and log["new_status"] == "released" and log["changed_by"] == client_id, log)
        check("the freelancer gets a payment_update notification", notes(free_id, "payment_update", job["task_id"]) >= 1)
        r = post(c, f"/submissions/{sub2}/approve")
        check("approving twice changes nothing", b"Only the client can approve" in r.data and state(aid)["logs"] == 2)

        print("\nFR-12 / NFR-02 – payment history")
        login(c, free_id)
        r = c.get("/payments")
        check("the freelancer sees the released payment", r.status_code == 200 and f"#{st['payment_id']}<".encode() in r.data)
        login(c, outsider)
        check("an outsider does not see it", f"#{st['payment_id']}<".encode() not in c.get("/payments").data)

        print("\nFR-12 / NFR-07 – admin refund (assignment and task cancelled, payment refunded, logged)")
        b = other["assignment_id"]
        login(c, other["client_id"])
        check("a client cannot refund -> 403", post(c, f"/payments/{b}/refund", {"note": "Refund please"}).status_code == 403)
        login(c, admin)
        r = post(c, f"/payments/{b}/refund", {"note": "abc"})
        check("a reason shorter than 5 characters is refused", b"Write a reason" in r.data and state(b)["p_st"] == "held")
        r = post(c, f"/payments/{b}/refund", {"note": "Dispute resolved in favour of the client"})
        sb = state(b)
        check("refunded: assignment and task cancelled, payment refunded, 2 audit rows",
              b"was refunded and logged" in r.data and sb["a_st"] == "cancelled" and sb["t_st"] == "cancelled"
              and sb["p_st"] == "refunded" and sb["logs"] == 2, sb)
        check("both parties get a payment_update notification",
              notes(other["client_id"], "payment_update", other["task_id"]) >= 1
              and notes(other["freelancer_id"], "payment_update", other["task_id"]) >= 1)
        r = post(c, f"/payments/{b}/refund", {"note": "second refund"})
        check("refunding twice is refused", b"Only the held payment of an active assignment" in r.data and state(b)["logs"] == 2)

        print("\nQ-07 / Q-08 pages")
        login(c, client_id)
        check("a client opening /payments/summary -> 403", c.get("/payments/summary").status_code == 403)
        login(c, free_id)
        r = c.get("/payments/summary")
        check("the freelancer sees the monthly summary (Q-08)", r.status_code == 200 and b"Monthly payment summary" in r.data)
        check("the freelancer cannot open the revision report -> 403", c.get("/reports/revisions").status_code == 403)
        login(c, admin)
        r = c.get("/reports/revisions")
        check("the admin opens the revision report (Q-07)", r.status_code == 200 and b"Revision analysis" in r.data)
        r = c.get(f"/payments/summary?freelancer_id={free_id}")
        check("the admin can filter Q-08 by freelancer", r.status_code == 200 and f"Freelancer #{free_id}".encode() in r.data)

        print("\nConsistency after all requests (sql/eray_consistency_checks.sql and sql/consistency_checks.sql)")
        root = Path(__file__).resolve().parent.parent
        for name in ("eray_consistency_checks.sql", "consistency_checks.sql"):
            cur.execute((root / "sql" / name).read_text(encoding="utf-8"))
            bad = [row for row in cur.fetchall() if row["violations"]]
            check(f"{name}: every check shows 0 violations", not bad, bad)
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
