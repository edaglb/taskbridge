"""TaskBridge Flask application factory (raw SQL via psycopg2, Jinja templates)."""
import os
from flask import Flask


def create_app():
    app = Flask(__name__)
    # Session-based login (Milestone 1 feedback: sessions instead of JWT) will use this key.
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")

    from . import auth, profiles, routes, submissions
    app.register_blueprint(routes.bp)
    app.register_blueprint(submissions.bp) # submissions, revisions, payments, Q-07/Q-08 reports (FR-10–FR-12)
    app.register_blueprint(auth.bp)        # register / login / logout, access control (FR-01, NFR-01)
    app.register_blueprint(profiles.bp)    # profiles, languages, skills, freelancer search (FR-02, FR-03)
    from . import tasks
    app.register_blueprint(tasks.bp)       # post / edit / cancel tasks, attachments, my tasks (FR-04, FR-06)
    from . import proposals
    app.register_blueprint(proposals.bp)   # proposals, comparison, acceptance, dashboard, portfolio, disputes (FR-07, FR-08, FR-09)
    from . import notifications
    app.register_blueprint(notifications.bp)
    from . import messages
    app.register_blueprint(messages.bp)
    from . import reports
    app.register_blueprint(reports.bp)
    from . import skills
    app.register_blueprint(skills.bp)
    from . import security
    security.init_app(app)             # CSRF tokens on every POST, malformed input -> 400
    return app