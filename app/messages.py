from contextlib import closing

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)
from psycopg2.extras import RealDictCursor

from crud.yasar_crud import (
    create_review, delete_message, list_messages, mark_message_read, send_message,
)

from .auth import login_required, transaction
from .db import get_conn

bp = Blueprint("messages", __name__)


@bp.route("/assignments/<int:assignment_id>/messages", methods=["GET", "POST"])
@login_required
def thread(assignment_id):
    user_id = g.user["user_id"]

    try:
        if request.method == "POST":
            body = request.form.get("body", "").strip()
            with transaction() as conn:
                send_message(conn, assignment_id, user_id, body)

            return redirect(
                url_for("messages.thread", assignment_id=assignment_id),
                code=303,
            )

        with closing(get_conn()) as conn:
            messages = list_messages(conn, assignment_id, user_id)

            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT a.status = 'completed' AS assignment_completed,
                           EXISTS (
                               SELECT 1
                               FROM reviews r
                               WHERE r.assignment_id = a.assignment_id
                                 AND r.reviewer_id = %s
                           ) AS review_submitted
                    FROM assignments a
                    WHERE a.assignment_id = %s
                    """,
                    (user_id, assignment_id),
                )
                review_state = cur.fetchone()

    except PermissionError:
        abort(403)
    except ValueError as error:
        abort(400, description=str(error))

    return render_template(
        "messages.html",
        assignment_id=assignment_id,
        messages=messages,
        assignment_completed=bool(
            review_state and review_state["assignment_completed"]
        ),
        review_submitted=bool(review_state and review_state["review_submitted"]),
    )


@bp.post("/assignments/<int:assignment_id>/review")
@login_required
def submit_review(assignment_id):
    rating = request.form.get("rating", type=int)
    if rating not in range(1, 6):
        abort(400, description="Rating must be between 1 and 5.")

    comment = request.form.get("comment", "").strip() or None

    try:
        with transaction() as conn:
            review_id = create_review(
                conn, assignment_id, g.user["user_id"], rating, comment
            )
    except PermissionError:
        abort(403)
    except ValueError as error:
        abort(400, description=str(error))

    if review_id is None:
        flash("You already reviewed this assignment.", "error")
    else:
        flash("Review submitted.", "success")

    return redirect(
        url_for("messages.thread", assignment_id=assignment_id),
        code=303,
    )


@bp.post("/assignments/<int:assignment_id>/messages/<int:message_id>/read")
@login_required
def read(assignment_id, message_id):
    with transaction() as conn:
        if not mark_message_read(conn, message_id, g.user["user_id"], assignment_id):
            abort(404)
    return redirect(url_for("messages.thread", assignment_id=assignment_id), code=303)


@bp.post("/assignments/<int:assignment_id>/messages/<int:message_id>/delete")
@login_required
def delete(assignment_id, message_id):
    with transaction() as conn:
        if not delete_message(conn, message_id, g.user["user_id"], assignment_id):
            abort(404)
    flash("Message deleted.", "success")
    return redirect(url_for("messages.thread", assignment_id=assignment_id), code=303)
