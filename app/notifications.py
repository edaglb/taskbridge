from contextlib import closing

from flask import (
    Blueprint, abort, flash, g, jsonify, redirect,
    render_template, url_for,
)

from crud.yasar_crud import delete_notification, list_notifications, mark_notification_read

from .auth import login_required, transaction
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
    return render_template(
        "notifications.html",
        notifications=current_notifications(),
    )


@bp.post("/notifications/<int:notification_id>/read")
@login_required
def notification_read(notification_id):
    with transaction() as conn:
        mark_notification_read(conn, notification_id, g.user["user_id"])

    return redirect(url_for("notifications.notification_page"), code=303)


@bp.post("/notifications/<int:notification_id>/delete")
@login_required
def delete(notification_id):
    with transaction() as conn:
        if not delete_notification(conn, notification_id, g.user["user_id"]):
            abort(404)
    flash("Notification deleted.", "success")
    return redirect(url_for("notifications.notification_page"), code=303)
