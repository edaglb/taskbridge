from contextlib import closing
from secrets import token_urlsafe

from flask import (
    Blueprint, abort, g, jsonify, redirect,
    render_template, request, session, url_for,
)

from crud.yasar_crud import list_notifications, mark_notification_read

from .auth import login_required
from .db import get_conn

bp = Blueprint("notifications", __name__)


def current_notifications():
    with closing(get_conn()) as conn:
        return list_notifications(conn, g.user["user_id"], unread_only=False)


@bp.get("/notifications")
@login_required
def notification_list():
    return jsonify(current_notifications())


@bp.get("/notifications/view")
@login_required
def notification_page():
    if "notification_csrf" not in session:
        session["notification_csrf"] = token_urlsafe(32)

    return render_template(
        "notifications.html",
        notifications=current_notifications(),
        csrf_token=session["notification_csrf"],
    )


@bp.post("/notifications/<int:notification_id>/read")
@login_required
def notification_read(notification_id):
    csrf_token = session.get("notification_csrf")
    if not csrf_token or request.form.get("csrf_token") != csrf_token:
        abort(400)

    with closing(get_conn()) as conn, conn:
        mark_notification_read(conn, notification_id, g.user["user_id"])

    return redirect(url_for("notifications.notification_page"), code=303)