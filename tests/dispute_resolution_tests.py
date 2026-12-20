"""Route tests for disputes and the payment decision of an administrator (Edagül Beğre – FR-15, FR-12, NFR-05, NFR-07).

The real Flask application is driven with its test client against the configured PostgreSQL database (same PG* /
DATABASE_URL variables as the app): normal routes, CSRF check, role decorators, transaction() and raw SQL. To leave the
database unchanged, all requests share ONE connection: each transaction of a request becomes a savepoint (commit keeps
the work, rollback undoes only that request) and the whole run is rolled back at the end (same method as
tests/submission_payment_tests.py).

    python -m tests.dispute_resolution_tests       # prints PASS/FAIL per check, exit code 1 if anything failed
"""
import sys

import psycopg2
import psycopg2.extras

from app import create_app
from app.db import get_conn

TOKEN = "test-csrf-token"
RESULTS = []
REASON = "The delivered work does not match the agreed description of the task."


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

    def commit(self):
        pass

    def rollback(self):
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


def post(client, url, data=None):
    data = dict(data or {})
    data.setdefault("csrf_token", TOKEN)
    return client.post(url, data=data, follow_redirects=True)


def main():
    real = get_conn()
    shared = SharedConnection(real)
    original_connect = psycopg2.connect
    psycopg2.connect = lambda *a, **k: shared.start()
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()
    cur = real.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        base = """SELECT a.assignment_id, t.client_id, pr.freelancer_id
                  FROM assignments a JOIN tasks t ON t.task_id = a.task_id JOIN proposals pr ON pr.proposal_id = a.proposal_id
                  JOIN payments p ON p.assignment_id = a.assignment_id AND p.status = 'held'
                  JOIN users uc ON uc.user_id = t.client_id AND uc.account_status = 'active'
                  JOIN users uf ON uf.user_id = pr.freelancer_id AND uf.account_status = 'active'
                  WHERE a.status = 'active' AND {cond} AND a.assignment_id NOT IN ({used}) ORDER BY a.assignment_id LIMIT 1"""
        latest = "(SELECT s.status FROM submissions s WHERE s.assignment_id = a.assignment_id ORDER BY s.version_no DESC LIMIT 1)"
        used = [0]

        def pick(cond):
            row = one(cur, base.format(cond=cond, used=",".join(map(str, used))))
            if row is None:
                raise SystemExit(f"No assignment found for: {cond} – run seed.py first.")
            used.append(row["assignment_id"])
            return row

        j_release = pick(f"{latest} = 'pending_review'")            # latest version waits for review
        j_revision = pick(f"{latest} = 'revision_requested'")       # latest version was sent back to the freelancer
        j_nosub = pick("NOT EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = a.assignment_id)")
        j_refund = pick("TRUE")
        j_plain = pick("TRUE")
        admin = one(cur, "SELECT user_id FROM users WHERE role = 'admin' AND account_status = 'active' ORDER BY user_id LIMIT 1")["user_id"]
        print(f"release {j_release['assignment_id']}, release after revision {j_revision['assignment_id']}, "
              f"no version {j_nosub['assignment_id']}, refund {j_refund['assignment_id']}, no payment change {j_plain['assignment_id']}; "
              f"admin {admin}\n")

        def open_dispute(job, who="client_id"):
            login(c, job[who])
            n0 = one(cur, "SELECT COALESCE(MAX(dispute_id), 0) AS m FROM disputes")["m"]
            post(c, f"/assignments/{job['assignment_id']}/dispute", {"reason": REASON})
            row = one(cur, "SELECT dispute_id, status FROM disputes WHERE dispute_id > %s AND assignment_id = %s",
                      (n0, job["assignment_id"]))
            return row["dispute_id"]

        def state(a):
            return one(cur, """SELECT a.status AS a_st, a.completed_at, t.status AS t_st, p.status AS p_st,
                                      (SELECT COUNT(*) FROM payment_logs l WHERE l.payment_id = p.payment_id) AS logs,
                                      (SELECT COUNT(*) FROM submissions s WHERE s.assignment_id = a.assignment_id AND s.status = 'approved') AS approved,
                                      (SELECT MAX(s.reviewed_at) FROM submissions s WHERE s.assignment_id = a.assignment_id AND s.status = 'approved') AS approved_at
                               FROM assignments a JOIN tasks t ON t.task_id = a.task_id
                               JOIN payments p ON p.assignment_id = a.assignment_id WHERE a.assignment_id = %s""", (a,))

        def dstate(d):
            return one(cur, "SELECT status, resolved_by, resolved_at FROM disputes WHERE dispute_id = %s", (d,))

        def pay_notes(job):
            return one(cur, """SELECT COUNT(*) AS n FROM notifications n JOIN assignments a ON a.task_id = n.task_id
                               WHERE a.assignment_id = %s AND n.type = 'payment_update' AND n.user_id IN (%s, %s)""",
                       (job["assignment_id"], job["client_id"], job["freelancer_id"]))["n"]

        # ---------------- access control and validation ----------------
        print("Access control and validation")
        d_plain = open_dispute(j_plain)
        url = f"/disputes/{d_plain}/resolve"
        form = {"status": "resolved", "resolution_note": "Checked both sides."}
        login(c, None)
        check("guest resolves a dispute -> 401", c.post(url, data={**form, "csrf_token": TOKEN}).status_code == 401)
        login(c, j_plain["freelancer_id"])
        check("a freelancer resolves a dispute -> 403", c.post(url, data={**form, "csrf_token": TOKEN}).status_code == 403)
        login(c, admin)
        check("POST without CSRF token -> 400", c.post(url, data=form).status_code == 400)
        r = post(c, url, {**form, "payment": "release", "status": "dismissed"})
        check("payment decision together with 'dismissed' is refused",
              b"only possible when the dispute is marked as resolved" in r.data and dstate(d_plain)["status"] == "open")
        r = post(c, url, {**form, "payment": "pay-everyone"})
        check("unknown payment value is refused", b"only possible when" in r.data and dstate(d_plain)["status"] == "open")
        r = post(c, url, {"status": "resolved", "resolution_note": "no"})
        check("note shorter than 5 characters is refused", dstate(d_plain)["status"] == "open")
        r = c.post("/disputes/999999/resolve", data={**form, "csrf_token": TOKEN})
        check("unknown dispute -> 404", r.status_code == 404)

        # ---------------- no payment change ----------------
        print("\nResolve without a payment decision")
        before = state(j_plain["assignment_id"])
        r = post(c, url, form)
        after = state(j_plain["assignment_id"])
        d = dstate(d_plain)
        check("dispute is resolved by the admin with a time stamp", d["status"] == "resolved" and d["resolved_by"] == admin and d["resolved_at"])
        check("assignment, task and payment are unchanged",
              (after["a_st"], after["t_st"], after["p_st"], after["logs"]) == (before["a_st"], before["t_st"], before["p_st"], before["logs"]))
        r = post(c, url, form)
        check("resolving it a second time is refused", b"already closed" in r.data)

        # ---------------- release: no submitted version -> nothing saved ----------------
        print("\nRelease the payment, but the freelancer never submitted a version")
        d_nosub = open_dispute(j_nosub)
        before = state(j_nosub["assignment_id"])
        login(c, admin)
        r = post(c, f"/disputes/{d_nosub}/resolve", {**form, "payment": "release"})
        after = state(j_nosub["assignment_id"])
        check("the whole request is rolled back with an explanation",
              b"Nothing was saved" in r.data and dstate(d_nosub)["status"] == "open")
        check("assignment, task, payment and audit log are unchanged",
              (after["a_st"], after["t_st"], after["p_st"], after["logs"]) == (before["a_st"], before["t_st"], before["p_st"], before["logs"]))

        # ---------------- release: freelancer wins ----------------
        for label, job in (("latest version waits for review", j_release), ("latest version was sent back for a revision", j_revision)):
            print(f"\nRelease the payment to the freelancer ({label})")
            d_rel = open_dispute(job)
            before, n_before = state(job["assignment_id"]), pay_notes(job)
            login(c, admin)
            r = post(c, f"/disputes/{d_rel}/resolve", {**form, "payment": "release"})
            s = state(job["assignment_id"])
            check("success message is shown", b"payment released to the freelancer" in r.data)
            check("dispute is resolved", dstate(d_rel)["status"] == "resolved")
            check("assignment is completed with a completion time", s["a_st"] == "completed" and s["completed_at"] is not None)
            check("task is completed", s["t_st"] == "completed")
            check("payment is released and exactly one audit row was added", s["p_st"] == "released" and s["logs"] == before["logs"] + 1)
            audit = one(cur, "SELECT old_status, new_status, changed_by, note FROM payment_logs WHERE payment_id = "
                             "(SELECT payment_id FROM payments WHERE assignment_id = %s) ORDER BY log_id DESC LIMIT 1",
                        (job["assignment_id"],))
            check("audit row: held -> released by the administrator",
                  (audit["old_status"], audit["new_status"], audit["changed_by"]) == ("held", "released", admin), audit)
            check("exactly one approved version, reviewed at the completion time (consistency rule)",
                  s["approved"] == 1 and s["approved_at"] == s["completed_at"])
            check("client and freelancer both received a payment_update notification", pay_notes(job) == n_before + 2)

        # ---------------- refund: client wins ----------------
        print("\nRefund the client")
        d_ref = open_dispute(j_refund, "freelancer_id")          # the freelancer may open a dispute too
        before, n_before = state(j_refund["assignment_id"]), pay_notes(j_refund)
        login(c, admin)
        r = post(c, f"/disputes/{d_ref}/resolve", {**form, "payment": "refund"})
        s = state(j_refund["assignment_id"])
        check("success message is shown", b"payment refunded to the client" in r.data)
        check("dispute resolved, assignment and task cancelled",
              dstate(d_ref)["status"] == "resolved" and s["a_st"] == "cancelled" and s["t_st"] == "cancelled")
        check("payment is refunded and one audit row was added", s["p_st"] == "refunded" and s["logs"] == before["logs"] + 1)
        check("client and freelancer both received a payment_update notification", pay_notes(j_refund) == n_before + 2)
        d2 = open_dispute(j_refund)
        login(c, admin)
        r = post(c, f"/disputes/{d2}/resolve", {**form, "payment": "refund"})
        check("a second payment decision on the same (cancelled) assignment is refused and nothing is saved",
              b"Nothing was saved" in r.data and dstate(d2)["status"] == "open" and state(j_refund["assignment_id"])["logs"] == s["logs"])
        r = post(c, f"/disputes/{d2}/resolve", {**form, "payment": "release"})
        check("releasing a cancelled assignment is refused as well", b"Nothing was saved" in r.data and dstate(d2)["status"] == "open")

        # ---------------- the admin page ----------------
        print("\nAdmin page")
        login(c, admin)
        r = c.get("/disputes")
        check("queue page offers the three payment choices",
              r.status_code == 200 and b'value="release"' in r.data and b'value="refund"' in r.data)
        check("the dispute that was just opened is on the first page of the queue (newest first)",
              f'<td class="num">{d2}</td>'.encode() in r.data)
        check("older disputes are reachable with the pager (page 2 -> 200, 'Newer' link shown)",
              (lambda r2: r2.status_code == 200 and b"Newer" in r2.data)(c.get("/disputes?page=2")))
        check("unknown status filter -> 404", c.get("/disputes?status=everything").status_code == 404)
    finally:
        cur.close()
        real.rollback()
        real.close()
        psycopg2.connect = original_connect
    print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed. The database was rolled back – no test data left.")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
