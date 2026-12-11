from contextlib import closing
from secrets import token_urlsafe

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from psycopg2.extras import RealDictCursor

from crud.yasar_crud import create_review, list_messages, send_message

from .auth import login_required
from .db import get_conn

bp = Blueprint("messages", __name__)


@bp.route("/assignments/<int:assignment_id>/messages", methods=["GET", "POST"])
@login_required
def thread(assignment_id):
    user_id = g.user["user_id"]

    try:
        if request.method == "POST":
            token = session.get("message_csrf")
            if not token or request.form.get("csrf_token") != token:
                abort(400)

            body = request.form.get("body", "").strip()
            with closing(get_conn()) as conn, conn:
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

    if "message_csrf" not in session:
        session["message_csrf"] = token_urlsafe(32)

    return render_template(
        "messages.html",
        assignment_id=assignment_id,
        messages=messages,
        assignment_completed=bool(
            review_state and review_state["assignment_completed"]
        ),
        review_submitted=bool(review_state and review_state["review_submitted"]),
        csrf_token=session["message_csrf"],
    )


@bp.post("/assignments/<int:assignment_id>/review")
@login_required
def submit_review(assignment_id):
    token = session.get("message_csrf")
    if not token or request.form.get("csrf_token") != token:
        abort(400)

    rating = request.form.get("rating", type=int)
    if rating not in range(1, 6):
        abort(400, description="Rating must be between 1 and 5.")

    comment = request.form.get("comment", "").strip() or None

    try:
        with closing(get_conn()) as conn, conn:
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