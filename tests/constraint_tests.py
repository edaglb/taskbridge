"""Integrity-constraint verification (Milestone 3, Section 3.3).

Every test runs ONE statement that must be rejected by the database (or, for the CASCADE test, must succeed) inside a
savepoint; at the end the whole transaction is rolled back, so no test record is ever left in the database.

    python -m tests.constraint_tests            # prints: test, SQL, expected, actual database message
"""
import psycopg2

from app.db import get_conn

TESTS = []


def test(label, sql, params=(), expected="rejected"):
    TESTS.append((label, sql, params, expected))


def first(cur, sql, params=()):
    cur.execute(sql, params)
    return cur.fetchone()[0]


def main():
    conn = get_conn()
    cur = conn.cursor()
    uid_client = first(cur, "SELECT user_id FROM users WHERE role='client' ORDER BY user_id LIMIT 1")
    uid_free = first(cur, "SELECT user_id FROM users WHERE role='freelancer' ORDER BY user_id LIMIT 1")
    email = first(cur, "SELECT email FROM users ORDER BY user_id LIMIT 1")
    # a task that already has an accepted proposal and at least one other proposal
    acc_task, acc_prop, other_prop = None, None, None
    cur.execute("""SELECT a.task_id, a.proposal_id,
                          (SELECT p2.proposal_id FROM proposals p2 WHERE p2.task_id = a.task_id AND p2.proposal_id <> a.proposal_id LIMIT 1)
                   FROM assignments a WHERE EXISTS (SELECT 1 FROM proposals p2 WHERE p2.task_id = a.task_id AND p2.proposal_id <> a.proposal_id)
                   ORDER BY a.task_id LIMIT 1""")
    acc_task, acc_prop, other_prop = cur.fetchone()
    # proposal of a different task (for the composite-FK test)
    foreign_task = first(cur, "SELECT task_id FROM tasks WHERE task_id <> %s ORDER BY task_id LIMIT 1", (acc_task,))
    free_pending = first(cur, "SELECT proposal_id FROM proposals WHERE task_id <> %s AND status = 'pending' ORDER BY proposal_id LIMIT 1", (acc_task,))
    # an open task without assignment that is NOT the task of that pending proposal
    no_assign_task = first(cur, """SELECT t.task_id FROM tasks t WHERE t.status = 'open'
                                   AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.task_id = t.task_id)
                                   AND t.task_id <> (SELECT task_id FROM proposals WHERE proposal_id = %s) ORDER BY t.task_id LIMIT 1""", (free_pending,))
    open_dispute = first(cur, "SELECT dispute_id FROM disputes WHERE status = 'open' ORDER BY dispute_id LIMIT 1")
    assignment_with_pay = first(cur, "SELECT assignment_id FROM payments ORDER BY payment_id LIMIT 1")
    review_row = first(cur, "SELECT review_id FROM reviews ORDER BY review_id LIMIT 1")
    task_free_of_proposals = first(cur, """SELECT t.task_id FROM tasks t WHERE NOT EXISTS (SELECT 1 FROM proposals p WHERE p.task_id = t.task_id)
                                           AND EXISTS (SELECT 1 FROM task_skills s WHERE s.task_id = t.task_id)
                                           AND EXISTS (SELECT 1 FROM task_attachments a WHERE a.task_id = t.task_id) ORDER BY t.task_id LIMIT 1""")
    user_with_history = first(cur, "SELECT client_id FROM tasks ORDER BY task_id LIMIT 1")
    freelancer_with_bids = first(cur, "SELECT freelancer_id FROM proposals ORDER BY proposal_id LIMIT 1")
    dup_freelancer, dup_task = None, None
    cur.execute("SELECT task_id, freelancer_id FROM proposals ORDER BY proposal_id LIMIT 1")
    dup_task, dup_freelancer = cur.fetchone()

    test("users.email UNIQUE",
         "INSERT INTO users (email, password_hash, role) VALUES (%s, 'x', 'client')", (email,))
    test("users.role CHECK",
         "INSERT INTO users (email, password_hash, role) VALUES ('new.user@example.com', 'x', 'superuser')")
    test("proposals.task_id FK (nonexistent task)",
         "INSERT INTO proposals (task_id, freelancer_id, price, delivery_days, cover_letter) VALUES (999999, %s, 100, 3, 'test')", (uid_free,))
    test("proposals.price CHECK (price > 0)",
         "INSERT INTO proposals (task_id, freelancer_id, price, delivery_days, cover_letter) VALUES (%s, %s, 0, 3, 'test')", (foreign_task, uid_free))
    test("proposals UNIQUE (task_id, freelancer_id)",
         "INSERT INTO proposals (task_id, freelancer_id, price, delivery_days, cover_letter) VALUES (%s, %s, 50, 2, 'second bid')", (dup_task, dup_freelancer))
    test("one accepted proposal per task (partial unique index)",
         "UPDATE proposals SET status = 'accepted' WHERE proposal_id = %s", (other_prop,))
    test("assignments composite FK (proposal belongs to another task)",
         "INSERT INTO assignments (proposal_id, task_id) VALUES (%s, %s)", (free_pending, no_assign_task))
    test("assignments.task_id UNIQUE (second assignment for a task)",
         "INSERT INTO assignments (proposal_id, task_id) VALUES (%s, %s)", (other_prop, acc_task))
    test("disputes CHECK (closed dispute needs admin and date)",
         "UPDATE disputes SET status = 'resolved' WHERE dispute_id = %s", (open_dispute,))
    test("payments.assignment_id UNIQUE (one payment per assignment)",
         "INSERT INTO payments (assignment_id, amount) VALUES (%s, 10)", (assignment_with_pay,))
    test("reviews.rating CHECK (1..5)",
         "UPDATE reviews SET rating = 6 WHERE review_id = %s", (review_row,))
    test("reviews CHECK (reviewer <> reviewee)",
         "UPDATE reviews SET reviewee_id = reviewer_id WHERE review_id = %s", (review_row,))
    test("task_attachments.file_size CHECK (<= 10 MB)",
         "INSERT INTO task_attachments (task_id, file_name, file_path, file_type, file_size_bytes) VALUES (%s, 'big.zip', '/tmp/test-big.zip', 'zip', 20000000)", (acc_task,))
    test("ON DELETE RESTRICT (user with tasks)",
         "DELETE FROM users WHERE user_id = %s", (user_with_history,))
    test("ON DELETE RESTRICT (user with proposals)",
         "DELETE FROM users WHERE user_id = %s", (freelancer_with_bids,))

    print(f"{'#':>2}  {'Constraint / test':<62} {'Expected':<9} Actual result")
    print("-" * 150)
    for i, (label, sql, params, expected) in enumerate(TESTS, 1):
        cur.execute("SAVEPOINT t")
        try:
            cur.execute(sql, params)
            actual = f"NOT REJECTED ({cur.rowcount} row)"
        except psycopg2.Error as e:
            actual = f"{type(e).__name__} [{e.pgcode}] " + e.diag.message_primary + (
                f" (constraint {e.diag.constraint_name})" if e.diag.constraint_name else "")
        cur.execute("ROLLBACK TO SAVEPOINT t")
        print(f"{i:>2}  {label:<62} {expected:<9} {actual}")

    # CASCADE: deleting a task without proposals removes its skills and attachments
    cur.execute("SELECT (SELECT COUNT(*) FROM task_skills WHERE task_id=%s), (SELECT COUNT(*) FROM task_attachments WHERE task_id=%s)",
                (task_free_of_proposals, task_free_of_proposals))
    before = cur.fetchone()
    cur.execute("DELETE FROM tasks WHERE task_id = %s", (task_free_of_proposals,))
    cur.execute("SELECT (SELECT COUNT(*) FROM task_skills WHERE task_id=%s), (SELECT COUNT(*) FROM task_attachments WHERE task_id=%s)",
                (task_free_of_proposals, task_free_of_proposals))
    after = cur.fetchone()
    print(f"{len(TESTS) + 1:>2}  {'ON DELETE CASCADE (task without proposals)':<62} {'cascades':<9} "
          f"task {task_free_of_proposals}: task_skills/attachments before = {before[0]}/{before[1]}, after DELETE = {after[0]}/{after[1]}")
    conn.rollback()                                     # nothing is kept
    conn.close()
    print("\nTransaction rolled back – no test data left in the database.")


if __name__ == "__main__":
    main()
