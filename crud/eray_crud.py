"""Raw-SQL CRUD operations for Eray Akdemir's tables: submissions, submission_files, payments, payment_logs.

Covers FR-10 (submit deliverables), FR-11 (approve / request revision), FR-12 (simulated escrow payments),
NFR-07 (every payment status change is logged) and NFR-08 (file type and 10 MB size limit).

Every function takes an open psycopg2 connection and uses parameterised SQL only (NFR-10).
The caller decides when to commit, so multi-statement operations are real transactions (NFR-05, NFR-07).
The 'held' payment and its first log row are created by accept_proposal in crud/edagul_crud.py.

Q-07 and Q-08 are loaded from sql/queries/eray_q07_q08.sql and used by the Flask pages in app/submissions.py.

Run the demo (rolls everything back, so the data stays untouched):
    python -m crud.eray_crud            # dry run
    python -m crud.eray_crud --commit   # keep the changes
"""
import sys
from pathlib import Path

import psycopg2
import psycopg2.extras

from app.db import get_conn

ALLOWED_FILE_TYPES = ("pdf", "docx", "txt", "zip", "png", "jpg")
MAX_FILE_BYTES = 10 * 1024 * 1024                        # 10 MB (NFR-08), same limit as the CHECK constraint
QUERY_FILE = Path(__file__).resolve().parent.parent / "sql" / "queries" / "eray_q07_q08.sql"


def _cur(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def _load_queries():
    """Read the named queries (-- name: xxx) from sql/queries/eray_q07_q08.sql."""
    queries, name, lines = {}, None, []
    for line in QUERY_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("-- name:"):
            if name:
                queries[name] = "\n".join(lines).strip().rstrip(";")
            name, lines = line.split(":", 1)[1].strip(), []
        elif name and not line.lstrip().startswith("--"):
            lines.append(line)
    if name:
        queries[name] = "\n".join(lines).strip().rstrip(";")
    return queries


QUERIES = _load_queries()


def _file_type(file_name):
    """NFR-08 check in Python before the INSERT; the CHECK constraints enforce the same rules again."""
    file_type = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if file_type not in ALLOWED_FILE_TYPES:
        raise ValueError(f"{file_name}: file type must be one of {', '.join(ALLOWED_FILE_TYPES)}")
    return file_type


# ───────────────────────────── submissions + submission_files (FR-10, FR-11) ─────────────────────────────
def create_submission(conn, freelancer_id, assignment_id, notes, files):                                  # C
    """FR-10: the assigned freelancer delivers a new version of the work.
    files: list of dicts with file_name, file_path, file_size_bytes (metadata only; the file itself is on disk).
    In one transaction: new submission with version_no = previous max + 1, its files, task → 'submitted'.
    Returns the new submission_id, or None if the user is not the freelancer of an ACTIVE assignment.
    Raises ValueError for an invalid file or when a version is still waiting for the client's review."""
    checked = []
    for f in files:
        file_type = _file_type(f["file_name"])
        if not 1 <= f["file_size_bytes"] <= MAX_FILE_BYTES:
            raise ValueError(f"{f['file_name']}: file size must be between 1 byte and 10 MB")
        checked.append((f["file_name"], f["file_path"], file_type, f["file_size_bytes"]))

    with _cur(conn) as cur:
        # Lock the assignment row: two parallel uploads cannot compute the same version_no.
        cur.execute(
            """SELECT a.assignment_id, a.task_id
               FROM assignments a JOIN proposals pr ON pr.proposal_id = a.proposal_id
               WHERE a.assignment_id = %s AND pr.freelancer_id = %s AND a.status = 'active'
               FOR UPDATE OF a""", (assignment_id, freelancer_id))
        row = cur.fetchone()
        if row is None:
            return None                                   # not the assigned freelancer / assignment not active
        cur.execute("SELECT 1 FROM submissions WHERE assignment_id = %s AND status = 'pending_review'", (assignment_id,))
        if cur.fetchone():
            raise ValueError("the previous version is still waiting for the client's review")
        cur.execute(
            """INSERT INTO submissions (assignment_id, version_no, notes)
               SELECT %s, COALESCE(MAX(version_no), 0) + 1, %s FROM submissions WHERE assignment_id = %s
               RETURNING submission_id""", (assignment_id, notes, assignment_id))
        submission_id = cur.fetchone()["submission_id"]
        for file_name, file_path, file_type, size in checked:
            cur.execute("INSERT INTO submission_files (submission_id, file_name, file_path, file_type, file_size_bytes) "
                        "VALUES (%s, %s, %s, %s, %s)", (submission_id, file_name, file_path, file_type, size))
        cur.execute("UPDATE tasks SET status = 'submitted', updated_at = NOW() WHERE task_id = %s", (row["task_id"],))
        return submission_id


def list_submissions(conn, assignment_id, user_id):                                                       # R
    """All versions of an assignment with their files, visible only to the client and the freelancer.
    Returns None if the user is not one of the two parties."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT 1 FROM assignments a
               JOIN tasks t      ON t.task_id      = a.task_id
               JOIN proposals pr ON pr.proposal_id = a.proposal_id
               WHERE a.assignment_id = %s AND %s IN (t.client_id, pr.freelancer_id)""", (assignment_id, user_id))
        if cur.fetchone() is None:
            return None
        cur.execute(
            """SELECT submission_id, version_no, notes, status, client_feedback, submitted_at, reviewed_at
               FROM submissions WHERE assignment_id = %s ORDER BY version_no""", (assignment_id,))
        subs = cur.fetchall()
        cur.execute(
            """SELECT f.submission_id, f.file_id, f.file_name, f.file_path, f.file_type, f.file_size_bytes, f.uploaded_at
               FROM submission_files f JOIN submissions s ON s.submission_id = f.submission_id
               WHERE s.assignment_id = %s ORDER BY f.file_id""", (assignment_id,))
        files = cur.fetchall()
    for s in subs:
        s["files"] = [f for f in files if f["submission_id"] == s["submission_id"]]
    return subs


def request_revision(conn, client_id, submission_id, feedback):                                           # U
    """FR-11: the task's client sends a pending version back with feedback; the task returns to 'in_progress'.
    Returns True, or False if the user is not the client / the version is not pending review."""
    if not feedback or not feedback.strip():
        raise ValueError("feedback is required when a revision is requested")
    with _cur(conn) as cur:
        cur.execute(
            """UPDATE submissions s SET status = 'revision_requested', client_feedback = %s, reviewed_at = NOW()
               FROM assignments a JOIN tasks t ON t.task_id = a.task_id
               WHERE s.submission_id = %s AND s.status = 'pending_review'
                 AND a.assignment_id = s.assignment_id AND a.status = 'active' AND t.client_id = %s
               RETURNING a.task_id""", (feedback.strip(), submission_id, client_id))
        row = cur.fetchone()
        if row is None:
            return False
        cur.execute("UPDATE tasks SET status = 'in_progress', updated_at = NOW() WHERE task_id = %s", (row["task_id"],))
        return True


def approve_submission(conn, client_id, submission_id):                                                   # U (one transaction)
    """FR-11 + FR-12: the task's client approves a pending version. In ONE transaction:
    submission → 'approved', assignment → 'completed', task → 'completed', payment 'held' → 'released'
    and an audit row in payment_logs (NFR-07). Returns the payment_id, or None if the user is not the client /
    the version is not pending review. Raises RuntimeError if there is no held payment (caller rolls back)."""
    with _cur(conn) as cur:
        cur.execute(
            """UPDATE submissions s SET status = 'approved', reviewed_at = NOW()
               FROM assignments a JOIN tasks t ON t.task_id = a.task_id
               WHERE s.submission_id = %s AND s.status = 'pending_review'
                 AND a.assignment_id = s.assignment_id AND a.status = 'active' AND t.client_id = %s
               RETURNING a.assignment_id, a.task_id""", (submission_id, client_id))
        row = cur.fetchone()
        if row is None:
            return None
        cur.execute("UPDATE assignments SET status = 'completed', completed_at = NOW() "
                    "WHERE assignment_id = %s AND status = 'active'", (row["assignment_id"],))
        cur.execute("UPDATE tasks SET status = 'completed', updated_at = NOW() WHERE task_id = %s", (row["task_id"],))
        cur.execute("UPDATE payments SET status = 'released', updated_at = NOW() "
                    "WHERE assignment_id = %s AND status = 'held' RETURNING payment_id", (row["assignment_id"],))
        pay = cur.fetchone()
        if pay is None:
            raise RuntimeError(f"assignment {row['assignment_id']} has no held payment to release")
        cur.execute("INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note) "
                    "VALUES (%s, 'held', 'released', %s, 'Work approved by client')", (pay["payment_id"], client_id))
        return pay["payment_id"]
    # No UPDATE of a submission's content: a change is delivered as a new version (create_submission).
    # No DELETE of submissions: they are the history of the assignment (revision rounds, Q-07).


def delete_submission_file(conn, freelancer_id, file_id):                                                 # D
    """The freelancer removes a wrongly uploaded file while the version is still pending review."""
    with conn.cursor() as cur:
        cur.execute(
            """DELETE FROM submission_files f
               USING submissions s, assignments a, proposals pr
               WHERE f.file_id = %s AND s.submission_id = f.submission_id AND s.status = 'pending_review'
                 AND a.assignment_id = s.assignment_id AND a.status = 'active'
                 AND pr.proposal_id = a.proposal_id AND pr.freelancer_id = %s""", (file_id, freelancer_id))
        return cur.rowcount                              # 1 = deleted, 0 = not the owner / already reviewed


# ───────────────────────────── payments + payment_logs (FR-12, NFR-07) ─────────────────────────────
def refund_payment(conn, actor_id, assignment_id, note):                                                  # U (one transaction)
    """An administrator refunds a held payment (e.g. when resolving a dispute) and the change is logged (NFR-07).
    Client-side cancellation refunds through cancel_assignment in crud/edagul_crud.py.
    Returns the payment_id, or None if the actor is not an active admin / there is no held payment."""
    with _cur(conn) as cur:
        cur.execute(
            """UPDATE payments SET status = 'refunded', updated_at = NOW()
               WHERE assignment_id = %s AND status = 'held'
                 AND EXISTS (SELECT 1 FROM users WHERE user_id = %s AND role = 'admin' AND account_status = 'active')
               RETURNING payment_id""", (assignment_id, actor_id))
        row = cur.fetchone()
        if row is None:
            return None
        cur.execute("INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note) "
                    "VALUES (%s, 'held', 'refunded', %s, %s)", (row["payment_id"], actor_id, note))
        return row["payment_id"]


def get_payment_history(conn, user_id, limit=None, offset=0):                                             # R
    """FR-12: payments with their audit logs. A client or freelancer sees only the payments of their own
    assignments; an active admin sees all of them (NFR-02). limit=None means no limit; offset is for paging."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT p.payment_id, p.assignment_id, t.title AS task, p.amount, p.status, p.created_at, p.updated_at,
                      CASE WHEN t.client_id = %(u)s THEN 'client'
                           WHEN pr.freelancer_id = %(u)s THEN 'freelancer' ELSE 'admin' END AS my_role
               FROM payments p
               JOIN assignments a ON a.assignment_id = p.assignment_id
               JOIN proposals pr  ON pr.proposal_id  = a.proposal_id
               JOIN tasks t       ON t.task_id       = a.task_id
               WHERE t.client_id = %(u)s OR pr.freelancer_id = %(u)s
                  OR EXISTS (SELECT 1 FROM users WHERE user_id = %(u)s AND role = 'admin' AND account_status = 'active')
               ORDER BY p.updated_at DESC, p.payment_id DESC
               LIMIT %(limit)s OFFSET %(offset)s""", {"u": user_id, "limit": limit, "offset": offset})
        payments = cur.fetchall()
        if not payments:
            return []
        cur.execute(
            """SELECT l.payment_id, l.log_id, l.old_status, l.new_status, l.changed_at, l.note,
                      l.changed_by, pf.display_name AS changed_by_name
               FROM payment_logs l LEFT JOIN profiles pf ON pf.user_id = l.changed_by
               WHERE l.payment_id = ANY(%s) ORDER BY l.changed_at, l.log_id""",
            ([p["payment_id"] for p in payments],))
        logs = cur.fetchall()
    for p in payments:
        p["logs"] = [log for log in logs if log["payment_id"] == p["payment_id"]]
    return payments
    # No DELETE for payments or payment_logs: financial history is kept (ON DELETE RESTRICT, NFR-07).


# ───────────────────────────── read helpers for the Flask pages (M3) ─────────────────────────────
def get_assignment_summary(conn, assignment_id, user_id):                                                 # R
    """Header of the submissions page: task, both parties, assignment and payment status and the viewer's role.
    Returns None if the user is not the client or the freelancer of the assignment."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT a.assignment_id, a.status, a.started_at, a.completed_at, a.task_id, t.title AS task,
                      t.status AS task_status, t.client_id, pr.freelancer_id, pr.price,
                      pc.display_name AS client_name, pf.display_name AS freelancer_name,
                      p.payment_id, p.amount, p.status AS payment_status,
                      CASE WHEN t.client_id = %(u)s THEN 'client' ELSE 'freelancer' END AS my_role
               FROM assignments a
               JOIN tasks t       ON t.task_id       = a.task_id
               JOIN proposals pr  ON pr.proposal_id  = a.proposal_id
               JOIN profiles pc   ON pc.user_id      = t.client_id
               JOIN profiles pf   ON pf.user_id      = pr.freelancer_id
               LEFT JOIN payments p ON p.assignment_id = a.assignment_id
               WHERE a.assignment_id = %(a)s AND %(u)s IN (t.client_id, pr.freelancer_id)""",
            {"a": assignment_id, "u": user_id})
        return cur.fetchone()


def get_submission_file(conn, file_id, user_id):                                                          # R
    """One deliverable file with its assignment, only for the client or the freelancer (for downloads)."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT f.file_id, f.file_name, f.file_path, f.file_type, s.assignment_id
               FROM submission_files f
               JOIN submissions s ON s.submission_id = f.submission_id
               JOIN assignments a ON a.assignment_id = s.assignment_id
               JOIN tasks t       ON t.task_id       = a.task_id
               JOIN proposals pr  ON pr.proposal_id  = a.proposal_id
               WHERE f.file_id = %s AND %s IN (t.client_id, pr.freelancer_id)""", (file_id, user_id))
        return cur.fetchone()


def revision_analysis(conn):                                                                              # Q-07
    """Q-07: assignments with more than two revision rounds, grouped by category."""
    with _cur(conn) as cur:
        cur.execute(QUERIES["q07_revision_analysis"])
        return cur.fetchall()


def monthly_payment_summary(conn, freelancer_id=None):                                                    # Q-08
    """Q-08: released / held / refunded amounts per month for one freelancer (None = all freelancers, admin view)."""
    with _cur(conn) as cur:
        cur.execute(QUERIES["q08_monthly_payment_summary"], {"freelancer_id": freelancer_id})
        return cur.fetchall()


# ───────────────────────────── demo ─────────────────────────────
def _expect_error(conn, label, sql, params):
    """Run one statement inside a SAVEPOINT, print the constraint error and undo only that statement."""
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT constraint_test")
        try:
            cur.execute(sql, params)
        except psycopg2.Error as e:
            cur.execute("ROLLBACK TO SAVEPOINT constraint_test")
            print(f"  {label}\n      -> {type(e).__name__} (SQLSTATE {e.pgcode}), constraint "
                  f"{e.diag.constraint_name}: {e.diag.message_primary}")
        else:
            cur.execute("ROLLBACK TO SAVEPOINT constraint_test")
            print(f"  {label}\n      -> UNEXPECTED: statement succeeded")
        cur.execute("RELEASE SAVEPOINT constraint_test")


def _state(conn, assignment_id):
    with _cur(conn) as cur:
        cur.execute(
            """SELECT a.status AS assignment, a.completed_at IS NOT NULL AS has_completed_at, t.status AS task,
                      p.payment_id, p.amount, p.status AS payment
               FROM assignments a JOIN tasks t ON t.task_id = a.task_id
               JOIN payments p ON p.assignment_id = a.assignment_id
               WHERE a.assignment_id = %s""", (assignment_id,))
        return dict(cur.fetchone())


def _show_subs(conn, assignment_id, user_id):
    for s in list_submissions(conn, assignment_id, user_id):
        print(f"    v{s['version_no']} id={s['submission_id']} status={s['status']} feedback={s['client_feedback']!r} "
              f"reviewed={s['reviewed_at'] is not None} files={[f['file_name'] for f in s['files']]}")


def _show_logs(logs):
    for log in logs:
        print(f"    log {log['log_id']}: {log['old_status']} -> {log['new_status']} by user {log['changed_by']} "
              f"({log['changed_by_name']}) at {log['changed_at']:%Y-%m-%d %H:%M} – {log['note']}")


def demo(commit=False):
    conn = get_conn()
    try:
        with _cur(conn) as cur:
            cur.execute(
                """SELECT a.assignment_id, t.client_id, pr.freelancer_id
                   FROM assignments a
                   JOIN tasks t      ON t.task_id      = a.task_id
                   JOIN proposals pr ON pr.proposal_id = a.proposal_id
                   JOIN payments p   ON p.assignment_id = a.assignment_id AND p.status = 'held'
                   WHERE a.status = 'active' AND t.status = 'in_progress'
                     AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.assignment_id = a.assignment_id)
                   ORDER BY a.assignment_id LIMIT 2""")
            jobs = cur.fetchall()
            cur.execute("SELECT user_id FROM users WHERE role = 'admin' AND account_status = 'active' ORDER BY user_id LIMIT 1")
            admin = cur.fetchone()["user_id"]
            cur.execute("SELECT COALESCE(MAX(payment_id), 0) + 1 AS missing FROM payments")
            missing_payment = cur.fetchone()["missing"]
        if len(jobs) < 2:
            raise RuntimeError("The demo needs two active assignments without submissions. Run seed.py first.")
        job, other = jobs
        aid, client, freelancer = job["assignment_id"], job["client_id"], job["freelancer_id"]
        print(f"Assignment {aid}: client {client}, freelancer {freelancer}, admin {admin}")
        print("  before ->", _state(conn, aid))

        print("\n== 1. freelancer submits v1 (C) ==")
        s1 = create_submission(conn, freelancer, aid, "First draft.", [
            {"file_name": "draft_v1.pdf", "file_path": f"uploads/submissions/demo/{aid}/draft_v1.pdf", "file_size_bytes": 250_000},
            {"file_name": "sources_v1.zip", "file_path": f"uploads/submissions/demo/{aid}/sources_v1.zip", "file_size_bytes": 1_200_000}])
        print("  create ->", s1)
        _show_subs(conn, aid, client)
        print("  after  ->", _state(conn, aid))
        print("  wrong user (the client) ->", create_submission(conn, client, aid, "x", []))
        for label, files in (("second version while v1 is pending", []),
                             ("file type .exe", [{"file_name": "tool.exe", "file_path": "x/tool.exe", "file_size_bytes": 10}]),
                             ("file of 11 MB", [{"file_name": "big.zip", "file_path": "x/big.zip", "file_size_bytes": 11 * 1024 * 1024}])):
            try:
                create_submission(conn, freelancer, aid, "x", files)
            except ValueError as e:
                print(f"  rejected in Python ({label}) -> ValueError: {e}")
        print("  outsider reads submissions ->", list_submissions(conn, aid, admin))

        print("\n== 2. client requests a revision (U) ==")
        try:
            request_revision(conn, client, s1, "   ")
        except ValueError as e:
            print("  empty feedback -> ValueError:", e)
        print("  freelancer tries ->", request_revision(conn, freelancer, s1, "x"))
        print("  request ->", request_revision(conn, client, s1, "Please add the summary table on page 2."))
        _show_subs(conn, aid, freelancer)
        print("  after  ->", _state(conn, aid))

        print("\n== 3. freelancer submits v2 and removes a wrong file (C, D) ==")
        s2 = create_submission(conn, freelancer, aid, "Summary table added.", [
            {"file_name": "final_v2.pdf", "file_path": f"uploads/submissions/demo/{aid}/final_v2.pdf", "file_size_bytes": 310_000},
            {"file_name": "old_notes.txt", "file_path": f"uploads/submissions/demo/{aid}/old_notes.txt", "file_size_bytes": 2_000}])
        files = {f["file_name"]: f["file_id"] for s in list_submissions(conn, aid, freelancer) for f in s["files"]}
        print("  create ->", s2)
        print("  delete old_notes.txt from pending v2  ->", delete_submission_file(conn, freelancer, files["old_notes.txt"]))
        print("  delete draft_v1.pdf from reviewed v1  ->", delete_submission_file(conn, freelancer, files["draft_v1.pdf"]))
        _show_subs(conn, aid, client)
        print("  after  ->", _state(conn, aid))

        print("\n== 4. client approves v2: submission + assignment + task + payment + log in one transaction (U) ==")
        print("  freelancer tries ->", approve_submission(conn, freelancer, s2))
        pay_id = approve_submission(conn, client, s2)
        print("  approve -> payment", pay_id)
        print("  approve again ->", approve_submission(conn, client, s2))
        _show_subs(conn, aid, client)
        print("  after  ->", _state(conn, aid))

        print("\n== 5. payment history (R) ==")
        hist = get_payment_history(conn, freelancer)
        print(f"  freelancer {freelancer}: {len(hist)} payment(s), statuses {sorted({p['status'] for p in hist})}")
        for p in hist[:3]:
            print(f"   payment {p['payment_id']} | assignment {p['assignment_id']} | {p['task'][:40]!r} | "
                  f"{p['amount']} | {p['status']} | my_role={p['my_role']}")
            _show_logs(p["logs"])
        client_hist = get_payment_history(conn, client)
        print(f"  client {client}: {len(client_hist)} payment(s), sees payment {pay_id}:",
              any(p["payment_id"] == pay_id for p in client_hist))
        with _cur(conn) as cur:          # any non-admin user who is not a party of this assignment
            cur.execute("SELECT user_id FROM users WHERE role <> 'admin' AND user_id NOT IN (%s, %s) "
                        "ORDER BY user_id LIMIT 1", (client, freelancer))
            outsider = cur.fetchone()["user_id"]
        print(f"  outsider user {outsider} sees payment {pay_id}:",
              any(p["payment_id"] == pay_id for p in get_payment_history(conn, outsider)))
        admin_hist = get_payment_history(conn, admin)
        print(f"  admin {admin}: {len(admin_hist)} payment(s) (all), first my_role = {admin_hist[0]['my_role']}")

        print("\n== 6. admin refunds a held payment (U) ==")
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT refund_demo")
        print(f"  assignment {other['assignment_id']} before ->", _state(conn, other["assignment_id"]))
        print("  client tries   ->", refund_payment(conn, other["client_id"], other["assignment_id"], "x"))
        refunded = refund_payment(conn, admin, other["assignment_id"], "Dispute resolved in favour of the client")
        print("  admin refunds  -> payment", refunded)
        print("  refund again   ->", refund_payment(conn, admin, other["assignment_id"], "x"))
        print(f"  assignment {other['assignment_id']} after  ->", _state(conn, other["assignment_id"]))
        _show_logs(next(p for p in get_payment_history(conn, admin) if p["payment_id"] == refunded)["logs"])
        with conn.cursor() as cur:        # the assignment itself stays active, so this demo step is always undone
            cur.execute("ROLLBACK TO SAVEPOINT refund_demo")
            cur.execute("RELEASE SAVEPOINT refund_demo")
        print("  (refund step rolled back to its savepoint, assignment", other["assignment_id"], "keeps its held payment)")

        print("\n== 7. constraint tests (each statement runs in a SAVEPOINT and is undone) ==")
        _expect_error(conn, "a) status 'revision_requested' with client_feedback NULL",
                      "UPDATE submissions SET status = 'revision_requested', client_feedback = NULL WHERE submission_id = %s",
                      (s2,))
        _expect_error(conn, "b) second submission with the same (assignment_id, version_no = 1)",
                      "INSERT INTO submissions (assignment_id, version_no, notes) VALUES (%s, 1, 'duplicate')", (aid,))
        _expect_error(conn, "c1) submission file larger than 10 MB (10485761 bytes)",
                      "INSERT INTO submission_files (submission_id, file_name, file_path, file_type, file_size_bytes) "
                      "VALUES (%s, 'big.zip', %s, 'zip', 10485761)", (s2, f"uploads/submissions/demo/{aid}/big.zip"))
        _expect_error(conn, "c2) submission file with a forbidden type ('exe')",
                      "INSERT INTO submission_files (submission_id, file_name, file_path, file_type, file_size_bytes) "
                      "VALUES (%s, 'tool.exe', %s, 'exe', 1000)", (s2, f"uploads/submissions/demo/{aid}/tool.exe"))
        _expect_error(conn, "d) second payment for the same assignment",
                      "INSERT INTO payments (assignment_id, amount) VALUES (%s, 100.00)", (aid,))
        _expect_error(conn, f"e) payment log for a payment that does not exist (payment_id {missing_payment})",
                      "INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by) VALUES (%s, NULL, 'held', %s)",
                      (missing_payment, client))

        print("\n== 8. complex queries loaded from sql/queries/eray_q07_q08.sql ==")
        rows = revision_analysis(conn)
        print(f"  Q-07 revision analysis: {len(rows)} assignment(s) with more than two revision rounds")
        for r in rows[:5]:
            print(f"    {r['category']} | {r['task_title'][:40]!r} | assignment {r['assignment_id']} | "
                  f"revisions {r['revision_count']} | versions {r['total_versions']} | avg days {r['avg_days_between']}")
        for label, fid in ((f"freelancer {freelancer}", freelancer), ("all freelancers (admin)", None)):
            print(f"  Q-08 monthly summary, {label}:")
            for r in monthly_payment_summary(conn, fid):
                print(f"    {r['pay_month']:%Y-%m}  released {r['released']:>10}  held {r['held']:>10}  "
                      f"refunded {r['refunded']:>9}")

        if commit:
            conn.commit(); print("\nCOMMITTED")
        else:
            conn.rollback(); print("\nRolled back (dry run). Use --commit to keep the changes.")
    finally:
        conn.close()


if __name__ == "__main__":
    demo(commit="--commit" in sys.argv)
