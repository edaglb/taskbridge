"""Raw-SQL CRUD for Aysun Dilara Doğan's tables: users, profiles, user_languages, freelancer_skills.

Requirements: FR-01 (register / log in), FR-02 (profile, languages, skills), FR-03 (freelancer search),
NFR-01 (salted bcrypt hashes), NFR-02 (e-mail is never returned by public functions), NFR-10 (parameterised SQL).

Every function takes an open psycopg2 connection; the caller decides when to commit, so multi-statement
operations (register, replace languages) run as one transaction.

Run the demo (rolls everything back, so the data stays untouched):
    python -m crud.aysun_crud            # dry run
    python -m crud.aysun_crud --commit   # keep the changes
"""
import sys
from pathlib import Path

import bcrypt
import psycopg2
import psycopg2.extras

from app.db import get_conn

ROLES = ("client", "freelancer")                       # admins are not created through registration
LEVELS = ("beginner", "intermediate", "expert")
PROFICIENCIES = ("basic", "conversational", "fluent", "native")
QUERY_FILE = Path(__file__).resolve().parent.parent / "sql" / "queries" / "aysun_q01_q02.sql"


def _cur(conn):
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def _load_queries():
    """Read the named queries (-- name: xxx) from sql/queries/aysun_q01_q02.sql."""
    queries, name, lines = {}, None, []
    for line in QUERY_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("-- name:"):
            if name:
                queries[name] = "\n".join(lines).strip().rstrip(";")
            name, lines = line.split(":", 1)[1].strip(), []
        elif name and not line.startswith("--"):
            lines.append(line)
    if name:
        queries[name] = "\n".join(lines).strip().rstrip(";")
    return queries


QUERIES = _load_queries()


# ───────────────────────────── users (FR-01) ─────────────────────────────
def register_user(conn, email, password, role, display_name, country=None):                            # C
    """Create the account and its 1:1 profile in one transaction.
    Returns the new user_id, or None if the e-mail is already registered (UNIQUE(email))."""
    if role not in ROLES:
        raise ValueError("role must be 'client' or 'freelancer'")
    pw_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()       # salted hash (NFR-01)
    with _cur(conn) as cur:
        cur.execute("SAVEPOINT register")
        try:
            cur.execute("INSERT INTO users (email, password_hash, role) VALUES (%s, %s, %s) RETURNING user_id",
                        (email.strip().lower(), pw_hash, role))
        except psycopg2.errors.UniqueViolation:
            cur.execute("ROLLBACK TO SAVEPOINT register")
            return None
        user_id = cur.fetchone()["user_id"]
        cur.execute("INSERT INTO profiles (user_id, display_name, country) VALUES (%s, %s, %s)",
                    (user_id, display_name.strip(), country or None))
        cur.execute("RELEASE SAVEPOINT register")
        return user_id


def authenticate(conn, email, password):                                                               # R + U
    """Check the password; only active accounts may log in. Updates last_login_at.
    Returns {'user_id', 'role', 'display_name'} or None. The same None is returned for a wrong e-mail
    and a wrong password, so the page does not reveal which accounts exist."""
    with _cur(conn) as cur:
        cur.execute("""SELECT u.user_id, u.password_hash, u.role, u.account_status, p.display_name
                       FROM users u JOIN profiles p ON p.user_id = u.user_id
                       WHERE u.email = %s""", (email.strip().lower(),))
        row = cur.fetchone()
        if row is None or not bcrypt.checkpw(password.encode(), row["password_hash"].encode()):
            return None
        if row["account_status"] != "active":
            return {"suspended": True}
        cur.execute("UPDATE users SET last_login_at = NOW() WHERE user_id = %s", (row["user_id"],))
        return {"user_id": row["user_id"], "role": row["role"], "display_name": row["display_name"]}


def get_account(conn, user_id):                                                                        # R (owner only)
    """Private account data (includes e-mail) – only for the owner's own pages (NFR-02)."""
    with _cur(conn) as cur:
        cur.execute("""SELECT u.user_id, u.email, u.role, u.account_status, u.created_at, u.last_login_at,
                              p.display_name, p.bio, p.country, p.updated_at
                       FROM users u JOIN profiles p ON p.user_id = u.user_id WHERE u.user_id = %s""", (user_id,))
        return cur.fetchone()


def change_password(conn, user_id, old_password, new_password):                                        # U
    with _cur(conn) as cur:
        cur.execute("SELECT password_hash FROM users WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
        if row is None or not bcrypt.checkpw(old_password.encode(), row["password_hash"].encode()):
            return False
        cur.execute("UPDATE users SET password_hash = %s WHERE user_id = %s",
                    (bcrypt.hashpw(new_password.encode(), bcrypt.gensalt()).decode(), user_id))
        return True


def delete_account(conn, user_id):                                                                     # D
    """Delete an account that has no history. profiles, user_languages and freelancer_skills cascade;
    users that own tasks, proposals, reviews, payments … are protected by ON DELETE RESTRICT / NO ACTION
    (M2: users with history are never physically deleted). Returns True if deleted, False if protected."""
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT del_user")
        try:
            cur.execute("DELETE FROM users WHERE user_id = %s AND role <> 'admin'", (user_id,))
            deleted = cur.rowcount == 1
        except psycopg2.errors.ForeignKeyViolation:
            cur.execute("ROLLBACK TO SAVEPOINT del_user")
            return False
        cur.execute("RELEASE SAVEPOINT del_user")
        return deleted


# ───────────────────────────── administration ─────────────────────────────
def list_users(conn, q=None, role=None, status=None, limit=20, offset=0):                              # R (admin)
    """Accounts for the admin page, with each account's task / proposal counts and open disputes."""
    pattern = None
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with _cur(conn) as cur:
        cur.execute("""
            SELECT u.user_id, u.email, u.role, u.account_status, u.last_login_at, p.display_name,
                   (SELECT COUNT(*) FROM tasks t WHERE t.client_id = u.user_id)          AS task_count,
                   (SELECT COUNT(*) FROM proposals pr WHERE pr.freelancer_id = u.user_id) AS proposal_count,
                   COUNT(*) OVER ()                                                       AS total_count
            FROM users u
            JOIN profiles p ON p.user_id = u.user_id
            WHERE (%(pattern)s::text IS NULL OR p.display_name ILIKE %(pattern)s OR u.email ILIKE %(pattern)s)
              AND (%(role)s::text IS NULL OR u.role = %(role)s)
              AND (%(status)s::text IS NULL OR u.account_status = %(status)s)
            ORDER BY u.user_id
            LIMIT %(limit)s OFFSET %(offset)s""",
            {"pattern": pattern, "role": role, "status": status, "limit": limit, "offset": offset})
        return cur.fetchall()


def set_account_status(conn, user_id, status):                                                         # U (admin)
    """Suspend or reactivate a client / freelancer. Admin accounts cannot be changed here.
    Returns True if exactly one account changed."""
    if status not in ("active", "suspended"):
        return False
    with conn.cursor() as cur:
        cur.execute("""UPDATE users SET account_status = %s
                       WHERE user_id = %s AND role <> 'admin' AND account_status <> %s""",
                    (status, user_id, status))
        return cur.rowcount == 1


# ───────────────────────────── profiles (FR-02) ─────────────────────────────
def get_public_profile(conn, user_id):                                                                 # R (public)
    """Public profile: no e-mail, no account status (NFR-02). Suspended users are hidden."""
    with _cur(conn) as cur:
        cur.execute("""SELECT u.user_id, u.role, u.created_at AS member_since, p.display_name, p.bio, p.country
                       FROM users u JOIN profiles p ON p.user_id = u.user_id
                       WHERE u.user_id = %s AND u.account_status = 'active' AND u.role <> 'admin'""", (user_id,))
        return cur.fetchone()


def update_profile(conn, user_id, display_name, bio, country):                                        # U
    with conn.cursor() as cur:
        cur.execute("""UPDATE profiles SET display_name = %s, bio = %s, country = %s, updated_at = NOW()
                       WHERE user_id = %s""", (display_name.strip(), bio or None, country or None, user_id))
        return cur.rowcount


# ───────────────────────────── user_languages (FR-02, FR-03) ─────────────────────────────
def list_languages(conn, user_id):                                                                     # R
    with _cur(conn) as cur:
        cur.execute("SELECT language, proficiency FROM user_languages WHERE user_id = %s ORDER BY language", (user_id,))
        return cur.fetchall()


def upsert_language(conn, user_id, language, proficiency):                                            # C / U
    if proficiency not in PROFICIENCIES:
        raise ValueError("invalid proficiency")
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO user_languages (user_id, language, proficiency) VALUES (%s, %s, %s)
                       ON CONFLICT (user_id, language) DO UPDATE SET proficiency = EXCLUDED.proficiency""",
                    (user_id, language.strip().title(), proficiency))
        return cur.rowcount


def replace_languages(conn, user_id, languages):                                                       # D + C (one transaction)
    """M2 CRUD plan: replace the whole language list (DELETE + INSERT) inside the caller's transaction."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM user_languages WHERE user_id = %s", (user_id,))
        for language, proficiency in languages:
            if proficiency not in PROFICIENCIES:
                raise ValueError("invalid proficiency")
            cur.execute("INSERT INTO user_languages (user_id, language, proficiency) VALUES (%s, %s, %s)",
                        (user_id, language.strip().title(), proficiency))
        return len(languages)


def delete_language(conn, user_id, language):                                                          # D
    with conn.cursor() as cur:
        cur.execute("DELETE FROM user_languages WHERE user_id = %s AND language = %s", (user_id, language))
        return cur.rowcount


# ───────────────────────────── freelancer_skills (FR-02) ─────────────────────────────
def list_freelancer_skills(conn, user_id):                                                             # R
    with _cur(conn) as cur:
        cur.execute("""SELECT s.skill_id, s.name, c.name AS category, fs.experience_level
                       FROM freelancer_skills fs
                       JOIN skills s          ON s.skill_id = fs.skill_id
                       LEFT JOIN categories c ON c.category_id = s.category_id
                       WHERE fs.user_id = %s ORDER BY s.name""", (user_id,))
        return cur.fetchall()


def add_freelancer_skill(conn, user_id, skill_id, level):                                              # C / U
    """Only freelancers can have skills, and only active skills can be added.
    Returns 1 if inserted/updated, 0 if the user is not a freelancer or the skill is inactive."""
    if level not in LEVELS:
        raise ValueError("invalid experience level")
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO freelancer_skills (user_id, skill_id, experience_level)
                       SELECT u.user_id, s.skill_id, %s
                       FROM users u, skills s
                       WHERE u.user_id = %s AND u.role = 'freelancer' AND s.skill_id = %s AND s.is_active
                       ON CONFLICT (user_id, skill_id) DO UPDATE SET experience_level = EXCLUDED.experience_level""",
                    (level, user_id, skill_id))
        return cur.rowcount


def remove_freelancer_skill(conn, user_id, skill_id):                                                  # D
    with conn.cursor() as cur:
        cur.execute("DELETE FROM freelancer_skills WHERE user_id = %s AND skill_id = %s", (user_id, skill_id))
        return cur.rowcount


# ───────────────────────────── complex queries (FR-03, FR-13) ─────────────────────────────
def search_freelancers(conn, skill_id=None, category_id=None, language=None, min_rating=None,
                       q=None, page=1, per_page=20):                                                   # Q-01
    params = {"skill_id": skill_id, "category_id": category_id, "language": language,
              "min_rating": min_rating, "q": f"%{q}%" if q else None,
              "limit": per_page + 1, "offset": (max(page, 1) - 1) * per_page}
    with _cur(conn) as cur:
        cur.execute(QUERIES["q01_search_freelancers"], params)
        rows = cur.fetchall()
    return rows[:per_page], len(rows) > per_page


def top_freelancer_per_category(conn, min_reviews=3):                                                  # Q-02
    with _cur(conn) as cur:
        cur.execute(QUERIES["q02_top_freelancer_per_category"], {"min_reviews": min_reviews})
        return cur.fetchall()


def freelancer_rating(conn, user_id):
    """Average rating and number of reviews a freelancer received (derived, not stored – M2 DR-12)."""
    with _cur(conn) as cur:
        cur.execute(QUERIES["freelancer_rating"], {"uid": user_id})
        return cur.fetchone()


# ───────────────────────────── demo ─────────────────────────────
def demo(commit=False):
    conn = get_conn()
    try:
        print("== users + profiles (register = one transaction) ==")
        uid = register_user(conn, "demo.aysun@taskbridge.example", "Secret123!", "freelancer", "Demo Freelancer", "Turkey")
        print("register ->", uid)
        print("duplicate e-mail ->", register_user(conn, "demo.aysun@taskbridge.example", "x", "client", "Dup"))
        print("login ok ->", authenticate(conn, "demo.aysun@taskbridge.example", "Secret123!"))
        print("login wrong pw ->", authenticate(conn, "demo.aysun@taskbridge.example", "wrong"))
        print("update profile ->", update_profile(conn, uid, "Demo Freelancer", "Logo and UI designer.", "Turkey"))
        print("public profile (no e-mail) ->", dict(get_public_profile(conn, uid)))
        print("change password ->", change_password(conn, uid, "Secret123!", "NewSecret123!"))

        print("== user_languages ==")
        print("replace ->", replace_languages(conn, uid, [("Turkish", "native"), ("English", "fluent")]))
        print("upsert ->", upsert_language(conn, uid, "German", "basic"))
        print("read ->", [(r["language"], r["proficiency"]) for r in list_languages(conn, uid)])
        print("delete ->", delete_language(conn, uid, "German"))

        print("== freelancer_skills ==")
        with _cur(conn) as cur:
            cur.execute("SELECT skill_id FROM skills WHERE is_active ORDER BY skill_id LIMIT 2")
            s1, s2 = [r["skill_id"] for r in cur.fetchall()]
        print("add ->", add_freelancer_skill(conn, uid, s1, "expert"), add_freelancer_skill(conn, uid, s2, "beginner"))
        print("update level ->", add_freelancer_skill(conn, uid, s2, "intermediate"))
        print("read ->", [(r["name"], r["experience_level"]) for r in list_freelancer_skills(conn, uid)])
        print("remove ->", remove_freelancer_skill(conn, uid, s2))

        print("== Q-01 search: skill", s1, "+ English, min rating 4 ==")
        rows, has_next = search_freelancers(conn, skill_id=s1, language="English", min_rating=4, per_page=5)
        for r in rows:
            print("  ", r["display_name"], r["avg_rating"], r["review_count"], r["completed_jobs"])
        print("== Q-02 top freelancer per category ==")
        for r in top_freelancer_per_category(conn):
            print("  ", r["category"], "->", r["display_name"], r["avg_rating"], f"({r['review_count']} reviews)")

        print("== delete account ==")
        print("new account without history ->", delete_account(conn, uid))
        with _cur(conn) as cur:
            cur.execute("SELECT freelancer_id FROM proposals LIMIT 1")
            busy = cur.fetchone()["freelancer_id"]
        print("account with proposals (RESTRICT) ->", delete_account(conn, busy))

        if commit:
            conn.commit(); print("\nCOMMITTED")
        else:
            conn.rollback(); print("\nRolled back (dry run). Use --commit to keep the changes.")
    finally:
        conn.close()


if __name__ == "__main__":
    demo(commit="--commit" in sys.argv)
