"""Raw-SQL CRUD for Yaşar Yiğit Gelir's four TaskBridge tables.

The caller supplies the connection and the authenticated actor's ID. Changes to
a message or review and its new notification share the caller's transaction.
From the repository root, run the rollback-only demo with: python -m crud.yasar_crud
"""
from uuid import uuid4

from psycopg2.extras import RealDictCursor

from app.db import get_conn


def _cur(conn):
    return conn.cursor(cursor_factory=RealDictCursor)


def _require_admin(cur, user_id):
    cur.execute(
        """SELECT user_id FROM users
           WHERE user_id = %s AND role = 'admin' AND account_status = 'active'
           FOR SHARE""", (user_id,))
    if cur.fetchone() is None:
        raise PermissionError("An active administrator is required.")


def _assignment_for_member(cur, assignment_id, user_id):
    """Find the other party from the task owner and the contracted freelancer."""
    cur.execute(
        """SELECT a.task_id, a.status,
                  CASE WHEN u.user_id = t.client_id THEN p.freelancer_id
                       ELSE t.client_id END AS other_user_id
           FROM assignments a
           JOIN tasks t ON t.task_id = a.task_id
           JOIN proposals p ON p.proposal_id = a.proposal_id
           JOIN users u ON u.user_id IN (t.client_id, p.freelancer_id)
           WHERE a.assignment_id = %s AND u.user_id = %s
             AND u.account_status = 'active'""", (assignment_id, user_id))
    row = cur.fetchone()
    if row is None:
        raise PermissionError("Only the client or freelancer on this assignment may access it.")
    return row


# skills (FR-15)
def create_skill(conn, admin_id, name, category_id=None):
    with _cur(conn) as cur:
        _require_admin(cur, admin_id)
        cur.execute(
            "INSERT INTO skills (name, category_id) VALUES (%s, %s) RETURNING skill_id",
            (name, category_id))
        return cur.fetchone()["skill_id"]


def list_skills(conn, include_inactive=False):
    with _cur(conn) as cur:
        cur.execute(
            """SELECT s.skill_id, s.name, c.name AS category, s.category_id, s.is_active,
                      (EXISTS (SELECT 1 FROM task_skills ts WHERE ts.skill_id = s.skill_id)
                       OR EXISTS (SELECT 1 FROM freelancer_skills fs WHERE fs.skill_id = s.skill_id)) AS in_use
               FROM skills s LEFT JOIN categories c ON c.category_id = s.category_id
               WHERE s.is_active OR %s ORDER BY s.name""", (include_inactive,))
        return cur.fetchall()


def update_skill(conn, skill_id, admin_id, name, category_id, is_active=True):
    with conn.cursor() as cur:
        _require_admin(cur, admin_id)
        cur.execute(
            """UPDATE skills SET name = %s, category_id = %s, is_active = %s
               WHERE skill_id = %s""", (name, category_id, is_active, skill_id))
        return cur.rowcount


def delete_skill(conn, skill_id, admin_id):
    """Delete an unused skill. Keep a referenced skill and its links as inactive."""
    with conn.cursor() as cur:
        _require_admin(cur, admin_id)
        # Lock the parent before checking usage so new FK references cannot race deletion.
        cur.execute("SELECT skill_id FROM skills WHERE skill_id = %s FOR UPDATE", (skill_id,))
        if cur.fetchone() is None:
            return None
        cur.execute(
            """DELETE FROM skills s WHERE s.skill_id = %s
                 AND NOT EXISTS (SELECT 1 FROM task_skills ts WHERE ts.skill_id = s.skill_id)
                 AND NOT EXISTS (SELECT 1 FROM freelancer_skills fs WHERE fs.skill_id = s.skill_id)""",
            (skill_id,))
        if cur.rowcount:
            return "deleted"
        cur.execute("UPDATE skills SET is_active = FALSE WHERE skill_id = %s", (skill_id,))
        return "deactivated"


# reviews (FR-03, FR-13, FR-15)
def create_review(conn, assignment_id, reviewer_id, rating, comment=None):
    """Return the new review ID, or None if this party already reviewed the job."""
    with _cur(conn) as cur:
        job = _assignment_for_member(cur, assignment_id, reviewer_id)
        if job["status"] != "completed":
            raise ValueError("The assignment must be completed before it can be reviewed.")
        cur.execute(
            """INSERT INTO reviews (assignment_id, reviewer_id, reviewee_id, rating, comment)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (assignment_id, reviewer_id) DO NOTHING
               RETURNING review_id""",
            (assignment_id, reviewer_id, job["other_user_id"], rating, comment))
        row = cur.fetchone()
        if row is None:
            return None
        create_notification(conn, job["other_user_id"], "review_received",
                            "You received a new review.", job["task_id"])
        return row["review_id"]


def list_reviews(conn, reviewee_id):
    with _cur(conn) as cur:
        cur.execute(
            """SELECT review_id, assignment_id, reviewer_id, rating, comment, created_at
               FROM reviews WHERE reviewee_id = %s AND NOT is_removed
               ORDER BY created_at DESC, review_id DESC""", (reviewee_id,))
        return cur.fetchall()


def update_review(conn, review_id, reviewer_id, rating, comment=None):
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE reviews SET rating = %s, comment = %s
               WHERE review_id = %s AND reviewer_id = %s AND NOT is_removed""",
            (rating, comment, review_id, reviewer_id))
        return cur.rowcount


def remove_review(conn, review_id, admin_id):
    """Admin moderation uses a soft delete. The one-review-per-side rule still holds."""
    with conn.cursor() as cur:
        _require_admin(cur, admin_id)
        cur.execute(
            "UPDATE reviews SET is_removed = TRUE WHERE review_id = %s AND NOT is_removed",
            (review_id,))
        return cur.rowcount


# messages (FR-14)
def send_message(conn, assignment_id, sender_id, body):
    """Return (message_id, notification_id) for the two records created together."""
    if not body or not body.strip():
        raise ValueError("The message cannot be blank.")
    with _cur(conn) as cur:
        job = _assignment_for_member(cur, assignment_id, sender_id)
        cur.execute(
            """INSERT INTO messages (assignment_id, sender_id, body)
               VALUES (%s, %s, %s) RETURNING message_id""", (assignment_id, sender_id, body))
        message_id = cur.fetchone()["message_id"]
        notice_id = create_notification(conn, job["other_user_id"], "new_message",
                                        "You have a new assignment message.", job["task_id"])
        return message_id, notice_id


def list_messages(conn, assignment_id, user_id):
    with _cur(conn) as cur:
        _assignment_for_member(cur, assignment_id, user_id)
        cur.execute(
            """SELECT message_id, sender_id, body, is_read, sent_at
               FROM messages WHERE assignment_id = %s ORDER BY sent_at, message_id""",
            (assignment_id,))
        return cur.fetchall()


def mark_message_read(conn, message_id, reader_id, assignment_id=None):
    """Only the other party can mark a received message as read."""
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE messages m SET is_read = TRUE
               FROM assignments a
               JOIN tasks t ON t.task_id = a.task_id
               JOIN proposals p ON p.proposal_id = a.proposal_id
               WHERE m.assignment_id = a.assignment_id AND m.message_id = %s
                 AND m.assignment_id = COALESCE(%s, m.assignment_id)
                 AND %s IN (t.client_id, p.freelancer_id)
                 AND m.sender_id <> %s AND NOT m.is_read""",
            (message_id, assignment_id, reader_id, reader_id))
        return cur.rowcount


def delete_message(conn, message_id, sender_id, assignment_id=None):
    with conn.cursor() as cur:
        cur.execute("""DELETE FROM messages WHERE message_id = %s AND sender_id = %s
                         AND assignment_id = COALESCE(%s, assignment_id)""",
                    (message_id, sender_id, assignment_id))
        return cur.rowcount


# notifications (FR-14)
def create_notification(conn, user_id, notification_type, content, task_id=None):
    """Called by application events with the recipient's ID."""
    with _cur(conn) as cur:
        cur.execute(
            """INSERT INTO notifications (user_id, type, content, task_id)
               VALUES (%s, %s, %s, %s) RETURNING notification_id""",
            (user_id, notification_type, content, task_id))
        return cur.fetchone()["notification_id"]


def list_notifications(conn, user_id, unread_only=True):
    with _cur(conn) as cur:
        cur.execute(
            """SELECT notification_id, task_id, type, content, is_read, created_at
               FROM notifications WHERE user_id = %s AND (NOT %s OR NOT is_read)
               ORDER BY created_at DESC, notification_id DESC""", (user_id, unread_only))
        return cur.fetchall()


def mark_notification_read(conn, notification_id, user_id):
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE notifications SET is_read = TRUE
               WHERE notification_id = %s AND user_id = %s AND NOT is_read""",
            (notification_id, user_id))
        return cur.rowcount


def delete_notification(conn, notification_id, user_id):
    with conn.cursor() as cur:
        cur.execute("DELETE FROM notifications WHERE notification_id = %s AND user_id = %s",
                    (notification_id, user_id))
        return cur.rowcount


def moderation_reviews(conn, assignment_id, limit, offset):
    """Show both sides and keep hidden reviews identifiable to administrators."""
    with _cur(conn) as cur:
        cur.execute(
            """SELECT r.review_id, r.assignment_id, r.rating, r.comment, r.is_removed,
                      author.display_name AS reviewer, recipient.display_name AS reviewee
               FROM reviews r
               JOIN profiles author ON author.user_id = r.reviewer_id
               JOIN profiles recipient ON recipient.user_id = r.reviewee_id
               WHERE r.assignment_id = COALESCE(%s, r.assignment_id)
               ORDER BY r.created_at DESC, r.review_id DESC
               LIMIT %s OFFSET %s""", (assignment_id, limit, offset))
        return cur.fetchall()


def demo():
    """Exercise C/R/U/D with seed data and roll back the demonstration."""
    conn = get_conn()
    try:
        with _cur(conn) as cur:
            cur.execute("SELECT user_id FROM users WHERE role = 'admin' AND account_status = 'active' "
                        "ORDER BY user_id LIMIT 1")
            admin = cur.fetchone()
            cur.execute(
                """SELECT a.assignment_id, t.category_id, writer.user_id AS writer_id,
                          CASE WHEN writer.user_id = t.client_id THEN p.freelancer_id
                               ELSE t.client_id END AS peer_id
                   FROM assignments a
                   JOIN tasks t ON t.task_id = a.task_id
                   JOIN proposals p ON p.proposal_id = a.proposal_id
                   JOIN users writer ON writer.user_id IN (t.client_id, p.freelancer_id)
                   WHERE a.status = 'completed'
                     AND NOT EXISTS (SELECT 1 FROM users u WHERE u.user_id IN (t.client_id, p.freelancer_id)
                                     AND u.account_status <> 'active')
                     AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.assignment_id = a.assignment_id
                                     AND r.reviewer_id = writer.user_id)
                   ORDER BY a.assignment_id, writer.user_id LIMIT 1""")
            job = cur.fetchone()
        if admin is None or job is None:
            raise RuntimeError("The demo needs an active admin and a completed two-party job with "
                               "an unused review slot. Use the project's seeded demo database.")
        admin_id = admin["user_id"]
        aid, writer, peer = job["assignment_id"], job["writer_id"], job["peer_id"]

        def show(rows, key, value):
            return dict(next(row for row in rows if row[key] == value))

        print("=== skills ===")
        name = "Demo skill " + uuid4().hex[:8]
        skill = create_skill(conn, admin_id, name, job["category_id"])
        print("C: skill", skill)
        print("R:", show(list_skills(conn), "skill_id", skill))
        print("U: rows updated", update_skill(conn, skill, admin_id, name + " v2", job["category_id"]))
        print("D:", delete_skill(conn, skill, admin_id))

        print("=== reviews ===")
        review = create_review(conn, aid, writer, 4, "Clear communication.")
        print("C: review", review)
        print("R:", show(list_reviews(conn, peer), "review_id", review))
        print("U: rows updated", update_review(conn, review, writer, 5, "Excellent communication."))
        print("D: rows hidden by admin", remove_review(conn, review, admin_id))

        print("=== messages ===")
        message, notice = send_message(conn, aid, writer, "Thanks for working with me!")
        print("C: message", message)
        print("R:", show(list_messages(conn, aid, peer), "message_id", message))
        print("U: rows marked as read by recipient", mark_message_read(conn, message, peer))
        print("D: rows deleted by sender", delete_message(conn, message, writer))

        print("=== notifications ===")
        print("C: notification", notice, "(created when the message was sent)")
        print("R:", show(list_notifications(conn, peer), "notification_id", notice))
        print("U: rows marked as read", mark_notification_read(conn, notice, peer))
        print("D: rows deleted by recipient", delete_notification(conn, notice, peer))
    finally:
        conn.rollback()
        conn.close()
    print("Demo rolled back.")


if __name__ == "__main__":
    demo()
