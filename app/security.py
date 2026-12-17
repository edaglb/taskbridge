"""App-wide request protection: CSRF tokens and rejection of malformed input.

Every POST form needs:
    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
The check runs before every POST, so new routes are protected automatically.
"""
import secrets

import psycopg2
from flask import abort, current_app, render_template, request, session

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def csrf_token():
    """Return the token of this session, creating it on first use."""
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def _check_request():
    # PostgreSQL text cannot contain NUL characters.
    for data in (request.args, request.form):
        if any("\x00" in value for _key, values in data.lists() for value in values):
            abort(400, description="The request contains characters that are not allowed.")

    if request.method not in SAFE_METHODS:
        expected = session.get("csrf_token", "")
        sent = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
            abort(400, description="This form has expired. Reload the page and try again.")


def _bad_request(error):
    return render_template("error.html", code=400, message=error.description), 400


def _bad_value(error):
    """A value PostgreSQL cannot accept (number out of range, text too long, bad date)."""
    current_app.logger.warning("Rejected value on %s %s: %s", request.method, request.path, error)
    return render_template("error.html", code=400,
                           message="One of the values is out of range or not valid."), 400


def init_app(app):
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.before_request(_check_request)
    app.register_error_handler(400, _bad_request)
    app.register_error_handler(psycopg2.DataError, _bad_value)
