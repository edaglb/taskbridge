"""Raw-SQL CRUD operations for Edagül Beğre's tables: portfolio_items, proposals, assignments, disputes.

Every function takes an open psycopg2 connection and uses parameterised SQL only (NFR-10).
The caller decides when to commit, so multi-statement operations are real transactions (NFR-05).

Run the demo (rolls everything back, so the data stays untouched):
    python -m crud.edagul_crud            # dry run
    python -m crud.edagul_crud --commit   # keep the changes
"""
import sys
from pathlib import Path

import psycopg2.extras

from app.db import get_conn

QUERY_FILE = Path(__file__).resolve().parent.parent / "sql" / "queries" / "edagul_q05_q06.sql"


def _load_queries():
    """Split sql/queries/edagul_q05_q06.sql at its '-- Q-05' / '-- Q-06' marker lines: {'Q-05': sql, 'Q-06': sql}."""
    queries, name, lines = {}, None, []
    for line in QUERY_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("-- Q-0"):
            if name:
                queries[name] = "\n".join(lines).strip().rstrip(";")
            name, lines = line[3:7], []
        if name:
            lines.append(line)
    if name:
        queries[name] = "\n".join(lines).strip().rstrip(";")
    return queries


QUERIES = _load_queries()


def _cur(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


# ───────────────────────────── portfolio_items (FR-02) ─────────────────────────────
def create_portfolio_item(conn, user_id, title, description=None, project_url=None):                      # C
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO portfolio_items (user_id, title, description, project_url)
               SELECT u.user_id, %s, %s, %s FROM users u WHERE u.user_id = %s AND u.role = 'freelancer'
               RETURNING item_id""",
            (title, description, project_url, user_id))
        row = cur.fetchone()
        return row["item_id"] if row else None          # None → user is not a freelancer


def list_portfolio_items(conn, user_id):                                                                  # R
    with _cur(conn) as cur:
        cur.execute("SELECT item_id, title, description, project_url, created_at FROM portfolio_items "
                    "WHERE user_id = %s ORDER BY created_at DESC", (user_id,))
        return cur.fetchall()


def update_portfolio_item(conn, item_id, user_id, title, description, project_url):                       # U
    with conn.cursor() as cur:
        cur.execute("UPDATE portfolio_items SET title = %s, description = %s, project_url = %s "
                    "WHERE item_id = %s AND user_id = %s", (title, description, project_url, item_id, user_id))
        return cur.rowcount                              # 1 = updated, 0 = not the owner / not found


def delete_portfolio_item(conn, item_id, user_id):                                                        # D
    with conn.cursor() as cur:
        cur.execute("DELETE FROM portfolio_items WHERE item_id = %s AND user_id = %s", (item_id, user_id))
        return cur.rowcount


# ───────────────────────────── proposals (FR-07, FR-08) ─────────────────────────────
def create_proposal(conn, task_id, freelancer_id, price, delivery_days, cover_letter):                    # C
    """A freelancer bids on an OPEN task. UNIQUE(task_id, freelancer_id) blocks duplicate bids."""
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO proposals (task_id, freelancer_id, price, delivery_days, cover_letter)
               SELECT t.task_id, u.user_id, %s, %s, %s
               FROM tasks t, users u
               WHERE t.task_id = %s AND t.status = 'open' AND NOT t.is_removed
                 AND u.user_id = %s AND u.role = 'freelancer' AND u.account_status = 'active'
               RETURNING proposal_id""",
            (price, delivery_days, cover_letter, task_id, freelancer_id))
        row = cur.fetchone()
        return row["proposal_id"] if row else None


def list_proposals_for_task(conn, task_id):                                                               # R
    with _cur(conn) as cur:
        cur.execute(
            """SELECT pr.proposal_id, pr.price, pr.delivery_days, pr.status, pr.is_shortlisted, pr.created_at,
                      p.display_name AS freelancer
               FROM proposals pr JOIN profiles p ON p.user_id = pr.freelancer_id
               WHERE pr.task_id = %s ORDER BY pr.price, pr.created_at""", (task_id,))
        return cur.fetchall()


def update_proposal(conn, proposal_id, freelancer_id, price, delivery_days, cover_letter):                # U
    """Only the owner may edit, and only while the proposal is still pending."""
    with conn.cursor() as cur:
        cur.execute("UPDATE proposals SET price = %s, delivery_days = %s, cover_letter = %s, updated_at = NOW() "
                    "WHERE proposal_id = %s AND freelancer_id = %s AND status = 'pending'",
                    (price, delivery_days, cover_letter, proposal_id, freelancer_id))
        return cur.rowcount


def shortlist_proposal(conn, proposal_id, client_id, flag=True):                                          # U
    with conn.cursor() as cur:
        cur.execute("UPDATE proposals pr SET is_shortlisted = %s, updated_at = NOW() FROM tasks t "
                    "WHERE pr.proposal_id = %s AND t.task_id = pr.task_id AND t.client_id = %s AND pr.status = 'pending'",
                    (flag, proposal_id, client_id))
        return cur.rowcount


def withdraw_proposal(conn, proposal_id, freelancer_id):                                                  # U (soft delete)
    with conn.cursor() as cur:
        cur.execute("UPDATE proposals SET status = 'withdrawn', updated_at = NOW() "
                    "WHERE proposal_id = %s AND freelancer_id = %s AND status = 'pending'", (proposal_id, freelancer_id))
        return cur.rowcount


def delete_proposal(conn, proposal_id, freelancer_id):                                                    # D
    """Physical delete is allowed only for pending proposals; assignments reference accepted ones (RESTRICT)."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM proposals WHERE proposal_id = %s AND freelancer_id = %s AND status = 'pending'",
                    (proposal_id, freelancer_id))
        return cur.rowcount


def get_proposal(conn, proposal_id, freelancer_id):                                                       # R (owner only)
    """One proposal of this freelancer with its task title (used to pre-fill the edit form)."""
    with _cur(conn) as cur:
        cur.execute("""SELECT pr.proposal_id, pr.task_id, pr.price, pr.delivery_days, pr.cover_letter, pr.status,
                              t.title AS task_title
                       FROM proposals pr JOIN tasks t ON t.task_id = pr.task_id
                       WHERE pr.proposal_id = %s AND pr.freelancer_id = %s""", (proposal_id, freelancer_id))
        return cur.fetchone()


def list_proposals_for_freelancer(conn, freelancer_id):                                                   # R
    """FR-07: all proposals of one freelancer (newest first) with the task they were made on."""
    with _cur(conn) as cur:
        cur.execute("""SELECT pr.proposal_id, pr.task_id, pr.price, pr.delivery_days, pr.status, pr.is_shortlisted,
                              pr.created_at, t.title AS task_title, t.status AS task_status,
                              a.assignment_id
                       FROM proposals pr
                       JOIN tasks t ON t.task_id = pr.task_id
                       LEFT JOIN assignments a ON a.proposal_id = pr.proposal_id
                       WHERE pr.freelancer_id = %s
                       ORDER BY pr.created_at DESC""", (freelancer_id,))
        return cur.fetchall()


def get_task_for_proposal(conn, task_id):                                                                 # R
    """The few task columns the proposal pages need (title, owner, status)."""
    with _cur(conn) as cur:
        cur.execute("""SELECT t.task_id, t.title, t.budget, t.deadline, t.status, t.client_id,
                              (SELECT COUNT(*) FROM proposals p WHERE p.task_id = t.task_id AND p.status <> 'withdrawn') AS proposal_count
                       FROM tasks t WHERE t.task_id = %s AND NOT t.is_removed""", (task_id,))
        return cur.fetchone()


def find_my_proposal(conn, task_id, freelancer_id):                                                       # R
    with _cur(conn) as cur:
        cur.execute("SELECT proposal_id, status FROM proposals WHERE task_id = %s AND freelancer_id = %s",
                    (task_id, freelancer_id))
        return cur.fetchone()


def compare_proposals(conn, task_id, client_id):                                                          # R  (Q-05)
    """FR-08: Q-05 for the owner of the task only (None for anyone else)."""
    with _cur(conn) as cur:
        cur.execute("SELECT 1 FROM tasks WHERE task_id = %s AND client_id = %s", (task_id, client_id))
        if cur.fetchone() is None:
            return None
        cur.execute(QUERIES["Q-05"], {"task_id": task_id})
        return cur.fetchall()


def get_proposal_parties(conn, proposal_id):                                                              # R
    """Freelancer, client and task of a proposal (needed to address notifications)."""
    with _cur(conn) as cur:
        cur.execute("""SELECT pr.freelancer_id, t.client_id, t.task_id, t.title, p.display_name AS freelancer_name
                       FROM proposals pr JOIN tasks t ON t.task_id = pr.task_id
                       JOIN profiles p ON p.user_id = pr.freelancer_id
                       WHERE pr.proposal_id = %s""", (proposal_id,))
        return cur.fetchone()


# ───────────────────────────── assignments (FR-08, FR-09) ─────────────────────────────
def accept_proposal(conn, proposal_id, client_id):                                                        # C + U (one transaction)
    """FR-08: accept exactly one proposal.
    In ONE transaction: accept it, reject the other pending ones, create the assignment, move the task to
    'in_progress', hold the (simulated) payment and write the first audit-log row (payments/payment_logs belong to
    Eray's tables but are part of the same acceptance transaction in the Milestone 2 design)."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT pr.task_id, pr.price FROM proposals pr JOIN tasks t ON t.task_id = pr.task_id
               WHERE pr.proposal_id = %s AND pr.status = 'pending' AND t.client_id = %s AND t.status = 'open'
               FOR UPDATE OF pr, t""", (proposal_id, client_id))
        row = cur.fetchone()
        if row is None:
            return None                                   # not the task owner / not pending / task not open
        task_id, price = row["task_id"], row["price"]
        cur.execute("UPDATE proposals SET status = 'accepted', updated_at = NOW() WHERE proposal_id = %s", (proposal_id,))
        cur.execute("UPDATE proposals SET status = 'rejected', updated_at = NOW() "
                    "WHERE task_id = %s AND proposal_id <> %s AND status = 'pending'", (task_id, proposal_id))
        cur.execute("INSERT INTO assignments (proposal_id, task_id) VALUES (%s, %s) RETURNING assignment_id", (proposal_id, task_id))
        assignment_id = cur.fetchone()["assignment_id"]
        cur.execute("UPDATE tasks SET status = 'in_progress', updated_at = NOW() WHERE task_id = %s", (task_id,))
        cur.execute("INSERT INTO payments (assignment_id, amount) VALUES (%s, %s) RETURNING payment_id", (assignment_id, price))
        payment_id = cur.fetchone()["payment_id"]
        cur.execute("INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note) "
                    "VALUES (%s, NULL, 'held', %s, 'Funds held on assignment')", (payment_id, client_id))
        return assignment_id


def list_assignments_for_user(conn, user_id):                                                             # R
    """FR-09 dashboard: the user's active and past assignments, whether they are the client or the freelancer."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT a.assignment_id, a.status, a.started_at, a.completed_at, t.title, pr.price,
                      CASE WHEN t.client_id = %(u)s THEN 'client' ELSE 'freelancer' END AS my_role
               FROM assignments a
               JOIN proposals pr ON pr.proposal_id = a.proposal_id
               JOIN tasks     t  ON t.task_id      = a.task_id
               WHERE t.client_id = %(u)s OR pr.freelancer_id = %(u)s
               ORDER BY a.started_at DESC""", {"u": user_id})
        return cur.fetchall()


def dashboard(conn, user_id):                                                                              # R  (Q-06)
    """FR-09: Q-06 – active and past assignments of the user with the other party, latest submission and payment status."""
    with _cur(conn) as cur:
        cur.execute(QUERIES["Q-06"], {"uid": user_id})
        return cur.fetchall()


def get_assignment_for_party(conn, assignment_id, user_id):                                               # R (parties only)
    """Assignment header for the client or the freelancer of it; None for anybody else."""
    with _cur(conn) as cur:
        cur.execute("""SELECT a.assignment_id, a.status, t.title, t.client_id, pr.freelancer_id
                       FROM assignments a JOIN proposals pr ON pr.proposal_id = a.proposal_id
                       JOIN tasks t ON t.task_id = a.task_id
                       WHERE a.assignment_id = %s AND %s IN (t.client_id, pr.freelancer_id)""", (assignment_id, user_id))
        return cur.fetchone()


def cancel_assignment(conn, assignment_id, client_id):                                                    # U (one transaction)
    """Client cancels an active assignment: task → cancelled, held payment → refunded (with audit row)."""
    with _cur(conn) as cur:
        cur.execute(
            """UPDATE assignments a SET status = 'cancelled' FROM tasks t
               WHERE a.assignment_id = %s AND a.status = 'active' AND t.task_id = a.task_id AND t.client_id = %s
               RETURNING a.task_id""", (assignment_id, client_id))
        row = cur.fetchone()
        if row is None:
            return False
        cur.execute("UPDATE tasks SET status = 'cancelled', updated_at = NOW() WHERE task_id = %s", (row["task_id"],))
        cur.execute("UPDATE payments SET status = 'refunded', updated_at = NOW() "
                    "WHERE assignment_id = %s AND status = 'held' RETURNING payment_id", (assignment_id,))
        pay = cur.fetchone()
        if pay:
            cur.execute("INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note) "
                        "VALUES (%s, 'held', 'refunded', %s, 'Assignment cancelled by client')", (pay["payment_id"], client_id))
        return True
    # No DELETE for assignments: they are referenced by submissions, payments and reviews (ON DELETE RESTRICT).


def _notify_parties(cur, assignment_id, text):
    """payment_update notification for the client AND the freelancer of an assignment (FR-14), inside the caller's
    transaction. One INSERT … SELECT; the task title is appended to the text."""
    cur.execute(
        """INSERT INTO notifications (user_id, task_id, type, content)
           SELECT v.uid, t.task_id, 'payment_update', LEFT(%s || ' – ' || t.title, 255)
           FROM assignments a
           JOIN tasks t      ON t.task_id      = a.task_id
           JOIN proposals pr ON pr.proposal_id = a.proposal_id
           CROSS JOIN LATERAL (VALUES (t.client_id), (pr.freelancer_id)) AS v(uid)
           WHERE a.assignment_id = %s""", (text, assignment_id))


def cancel_assignment_as_admin(conn, assignment_id, admin_id, note):                                      # U (one transaction)
    """FR-15 / FR-12: an administrator closes an active assignment while resolving a dispute in favour of the client:
    assignment and task → cancelled, held payment → refunded with an audit row (NFR-07), both parties notified.
    Returns True/False like cancel_assignment()."""
    with _cur(conn) as cur:
        cur.execute(
            """UPDATE assignments a SET status = 'cancelled' FROM tasks t
               WHERE a.assignment_id = %s AND a.status = 'active' AND t.task_id = a.task_id
                 AND EXISTS (SELECT 1 FROM users WHERE user_id = %s AND role = 'admin' AND account_status = 'active')
               RETURNING a.task_id""", (assignment_id, admin_id))
        row = cur.fetchone()
        if row is None:
            return False
        cur.execute("UPDATE tasks SET status = 'cancelled', updated_at = NOW() WHERE task_id = %s", (row["task_id"],))
        cur.execute("UPDATE payments SET status = 'refunded', updated_at = NOW() "
                    "WHERE assignment_id = %s AND status = 'held' RETURNING payment_id", (assignment_id,))
        pay = cur.fetchone()
        if pay:
            cur.execute("INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note) "
                        "VALUES (%s, 'held', 'refunded', %s, %s)", (pay["payment_id"], admin_id, note[:255]))
        _notify_parties(cur, assignment_id, "The dispute was decided in favour of the client: the payment was refunded")
        return True


def release_payment_as_admin(conn, assignment_id, admin_id, note):                                        # U (one transaction)
    """FR-15 / FR-12: an administrator decides a dispute in favour of the freelancer. In the caller's transaction:
    the latest version is approved, assignment and task → completed, the held payment → released with an audit row
    (NFR-07) and both parties are notified. The approved version and the assignment get the same time stamp, so the
    consistency rule "a completed assignment has exactly one approved version" holds (sql/eray_consistency_checks.sql).
    Returns the payment_id, or None if the user is not an active admin, the assignment is not active or it has no
    submitted version (nothing is changed then). Raises RuntimeError if an active assignment has no held payment."""
    with _cur(conn) as cur:
        cur.execute(
            """UPDATE submissions s SET status = 'approved', reviewed_at = NOW()
               WHERE s.submission_id = (SELECT s2.submission_id FROM submissions s2
                                        WHERE s2.assignment_id = %(a)s ORDER BY s2.version_no DESC LIMIT 1)
                 AND EXISTS (SELECT 1 FROM assignments WHERE assignment_id = %(a)s AND status = 'active')
                 AND EXISTS (SELECT 1 FROM users WHERE user_id = %(u)s AND role = 'admin' AND account_status = 'active')
               RETURNING s.submission_id""", {"a": assignment_id, "u": admin_id})
        if cur.fetchone() is None:
            return None
        cur.execute("UPDATE assignments SET status = 'completed', completed_at = NOW() "
                    "WHERE assignment_id = %s RETURNING task_id", (assignment_id,))
        task_id = cur.fetchone()["task_id"]
        cur.execute("UPDATE tasks SET status = 'completed', updated_at = NOW() WHERE task_id = %s", (task_id,))
        cur.execute("UPDATE payments SET status = 'released', updated_at = NOW() "
                    "WHERE assignment_id = %s AND status = 'held' RETURNING payment_id", (assignment_id,))
        pay = cur.fetchone()
        if pay is None:
            raise RuntimeError(f"assignment {assignment_id} has no held payment to release")
        cur.execute("INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note) "
                    "VALUES (%s, 'held', 'released', %s, %s)", (pay["payment_id"], admin_id, note[:255]))
        _notify_parties(cur, assignment_id, "The dispute was decided in favour of the freelancer: the payment was released")
        return pay["payment_id"]


def get_dispute(conn, dispute_id):                                                                        # R
    with _cur(conn) as cur:
        cur.execute("SELECT dispute_id, assignment_id, status FROM disputes WHERE dispute_id = %s", (dispute_id,))
        return cur.fetchone()


# ───────────────────────────── disputes (FR-15) ─────────────────────────────
def open_dispute(conn, assignment_id, user_id, reason):                                                   # C
    """The client or the freelancer of the assignment opens a dispute."""
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO disputes (assignment_id, opened_by, reason)
               SELECT a.assignment_id, %s, %s
               FROM assignments a JOIN proposals pr ON pr.proposal_id = a.proposal_id JOIN tasks t ON t.task_id = a.task_id
               WHERE a.assignment_id = %s AND %s IN (t.client_id, pr.freelancer_id)
               RETURNING dispute_id""", (user_id, reason, assignment_id, user_id))
        row = cur.fetchone()
        return row["dispute_id"] if row else None


def list_disputes(conn, status="open", limit=50, offset=0):                                               # R (admin view)
    """One page of the dispute queue, newest first, so that a dispute that was just opened is on the first page."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT d.dispute_id, d.status, d.reason, d.resolution_note, d.opened_at, t.title AS task, p.display_name AS opened_by
               FROM disputes d
               JOIN assignments a ON a.assignment_id = d.assignment_id
               JOIN tasks t       ON t.task_id       = a.task_id
               JOIN profiles p    ON p.user_id       = d.opened_by
               WHERE d.status = %s ORDER BY d.opened_at DESC, d.dispute_id DESC LIMIT %s OFFSET %s""", (status, limit, offset))
        return cur.fetchall()


def list_disputes_for_user(conn, user_id):                                                                # R (own disputes)
    """Disputes the user opened or that concern one of the user's assignments."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT d.dispute_id, d.assignment_id, d.status, d.reason, d.resolution_note, d.opened_at, d.resolved_at,
                      t.title AS task, p.display_name AS opened_by
               FROM disputes d
               JOIN assignments a ON a.assignment_id = d.assignment_id
               JOIN proposals pr  ON pr.proposal_id  = a.proposal_id
               JOIN tasks t       ON t.task_id       = a.task_id
               JOIN profiles p    ON p.user_id       = d.opened_by
               WHERE t.client_id = %(u)s OR pr.freelancer_id = %(u)s
               ORDER BY d.opened_at DESC""", {"u": user_id})
        return cur.fetchall()


def resolve_dispute(conn, dispute_id, admin_id, new_status, note):                                        # U (admin only)
    if new_status not in ("resolved", "dismissed"):
        raise ValueError("new_status must be 'resolved' or 'dismissed'")
    with conn.cursor() as cur:
        cur.execute("UPDATE disputes SET status = %s, resolution_note = %s, resolved_by = %s, resolved_at = NOW() "
                    "WHERE dispute_id = %s AND status = 'open' "
                    "AND EXISTS (SELECT 1 FROM users WHERE user_id = %s AND role = 'admin')",
                    (new_status, note, admin_id, dispute_id, admin_id))
        return cur.rowcount


def delete_dispute(conn, dispute_id, user_id):                                                            # D
    """The user who opened a dispute may withdraw it while it is still open."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM disputes WHERE dispute_id = %s AND opened_by = %s AND status = 'open'", (dispute_id, user_id))
        return cur.rowcount


# ───────────────────────────── demo ─────────────────────────────
def demo(commit=False):
    conn = get_conn()
    try:
        with _cur(conn) as cur:
            cur.execute("""SELECT t.task_id, t.client_id FROM tasks t JOIN proposals p ON p.task_id = t.task_id AND p.status = 'pending'
                           WHERE t.status = 'open' GROUP BY t.task_id HAVING COUNT(*) >= 2 ORDER BY t.task_id LIMIT 1""")
            task = cur.fetchone()
            cur.execute("SELECT user_id FROM users WHERE role = 'freelancer' AND user_id NOT IN "
                        "(SELECT freelancer_id FROM proposals WHERE task_id = %s) ORDER BY user_id LIMIT 1", (task["task_id"],))
            freelancer = cur.fetchone()["user_id"]
            cur.execute("SELECT user_id FROM users WHERE role = 'admin' LIMIT 1")
            admin = cur.fetchone()["user_id"]

        print("== portfolio_items ==")
        item = create_portfolio_item(conn, freelancer, "Demo logo set", "Three logo concepts", "https://portfolio.example/demo")
        print("create ->", item, "| update ->", update_portfolio_item(conn, item, freelancer, "Demo logo set v2", "Updated", None))
        print("read   ->", [r["title"] for r in list_portfolio_items(conn, freelancer)][:3])
        print("delete ->", delete_portfolio_item(conn, item, freelancer))

        print("== proposals ==")
        pid = create_proposal(conn, task["task_id"], freelancer, 250.00, 5, "I can deliver this in five days.")
        print("create ->", pid, "| update ->", update_proposal(conn, pid, freelancer, 240.00, 4, "Updated offer."))
        print("shortlist ->", shortlist_proposal(conn, pid, task["client_id"]))
        print("read   ->", len(list_proposals_for_task(conn, task["task_id"])), "proposals on task", task["task_id"])

        print("== assignments (accept proposal = one transaction) ==")
        aid = accept_proposal(conn, pid, task["client_id"])
        print("accept ->", aid)
        print("status of other proposals ->", {r["status"] for r in list_proposals_for_task(conn, task["task_id"]) if r["proposal_id"] != pid})
        print("dashboard ->", [dict(r) for r in list_assignments_for_user(conn, freelancer)][:1])

        print("== disputes ==")
        did = open_dispute(conn, aid, freelancer, "Client has not answered my messages.")
        print("open   ->", did, "| open disputes:", len(list_disputes(conn)))
        print("resolve ->", resolve_dispute(conn, did, admin, "resolved", "Both sides agreed to continue."))
        did2 = open_dispute(conn, aid, task["client_id"], "Second demo dispute.")
        print("delete ->", delete_dispute(conn, did2, task["client_id"]))
        print("cancel assignment ->", cancel_assignment(conn, aid, task["client_id"]))

        if commit:
            conn.commit(); print("\nCOMMITTED")
        else:
            conn.rollback(); print("\nRolled back (dry run). Use --commit to keep the changes.")
    finally:
        conn.close()


if __name__ == "__main__":
    demo(commit="--commit" in sys.argv)
