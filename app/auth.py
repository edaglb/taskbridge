"""Authentication and authorization (Aysun Dilara Doğan – FR-01, NFR-01).

Session-based login (Milestone 1 feedback: Flask sessions instead of JWT). The signed session cookie stores only
the user_id; the role and account status are re-read from the database on every request, so a suspension takes
effect immediately. Unauthenticated access to a protected page → HTTP 401, wrong role → HTTP 403 (NFR-01).
"""
import re
from contextlib import contextmanager
from functools import wraps

from flask import (Blueprint, abort, flash, g, redirect, render_template, request, session, url_for)

from crud import aysun_crud as ac

from .db import get_conn, query_one

bp = Blueprint("auth", __name__)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@contextmanager
def transaction():
    """One connection = one transaction: COMMIT on success, ROLLBACK on any error, always close."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ───────────────────────────── access control ─────────────────────────────
@bp.before_app_request
def load_current_user():
    g.user = None
    uid = session.get("user_id")
    if uid is None:
        return
    g.user = query_one(
        """SELECT u.user_id, u.role, u.account_status, p.display_name
           FROM users u JOIN profiles p ON p.user_id = u.user_id WHERE u.user_id = %s""", (uid,))
    if g.user is None or g.user["account_status"] != "active":
        session.clear()                       # deleted or suspended account → logged out
        g.user = None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            abort(401)
        return view(*args, **kwargs)
    return wrapped


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                abort(401)
            if g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


@bp.app_errorhandler(401)
def unauthorized(_e):
    return render_template("error.html", code=401, message="Please log in to open this page."), 401


@bp.app_errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, message="Your role is not allowed to use this page."), 403


@bp.app_errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="Page or record not found."), 404


# ───────────────────────────── register / login / logout ─────────────────────────────
def validate_registration(form):
    """Server-side validation with one message per invalid field (NFR-06)."""
    errors = {}
    email = form.get("email", "").strip()
    if not EMAIL_RE.match(email) or len(email) > 255:
        errors["email"] = "Enter a valid e-mail address."
    pw = form.get("password", "")
    if len(pw) < 8 or not re.search(r"\d", pw) or not re.search(r"[A-Za-z]", pw):
        errors["password"] = "Password must be at least 8 characters and contain a letter and a digit."
    elif pw != form.get("password2", ""):
        errors["password2"] = "Passwords do not match."
    if form.get("role") not in ac.ROLES:
        errors["role"] = "Choose client or freelancer."
    name = form.get("display_name", "").strip()
    if not 2 <= len(name) <= 100:
        errors["display_name"] = "Display name must be 2–100 characters."
    if len(form.get("country", "")) > 60:
        errors["country"] = "Country must be at most 60 characters."
    return errors


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("profiles.my_profile"))
    errors = {}
    if request.method == "POST":
        errors = validate_registration(request.form)
        if not errors:
            f = request.form
            with transaction() as conn:                     # users + profiles in one transaction
                uid = ac.register_user(conn, f["email"], f["password"], f["role"],
                                       f["display_name"], f.get("country", "").strip())
            if uid is None:
                errors["email"] = "This e-mail is already registered."
            else:
                session.clear()
                session["user_id"] = uid
                flash("Welcome to TaskBridge! Complete your profile.")
                return redirect(url_for("profiles.my_profile"))
    return render_template("auth_register.html", errors=errors, form=request.form), (400 if errors else 200)


@bp.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        with transaction() as conn:                         # SELECT + UPDATE last_login_at
            user = ac.authenticate(conn, request.form.get("email", ""), request.form.get("password", ""))
        if user is None:
            error = "Wrong e-mail or password."
        elif user.get("suspended"):
            error = "This account is suspended. Please contact an administrator."
        else:
            session.clear()
            session["user_id"] = user["user_id"]
            flash(f"Logged in as {user['display_name']} ({user['role']}).")
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("main.index"))
    return render_template("auth_login.html", error=error, email=request.form.get("email", "")), (401 if error else 200)


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.")
    return redirect(url_for("main.index"))


@bp.route("/account/password", methods=["GET", "POST"])
@login_required
def change_password():
    errors = {}
    if request.method == "POST":
        new = request.form.get("new_password", "")
        if len(new) < 8 or not re.search(r"\d", new) or not re.search(r"[A-Za-z]", new):
            errors["new_password"] = "Password must be at least 8 characters and contain a letter and a digit."
        elif new != request.form.get("new_password2", ""):
            errors["new_password2"] = "Passwords do not match."
        else:
            with transaction() as conn:
                ok = ac.change_password(conn, g.user["user_id"], request.form.get("old_password", ""), new)
            if ok:
                flash("Password changed.")
                return redirect(url_for("profiles.my_profile"))
            errors["old_password"] = "Current password is wrong."
    return render_template("account_password.html", errors=errors), (400 if errors else 200)
