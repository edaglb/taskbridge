"""Database access helpers (raw SQL via psycopg2 – no ORM)."""
import os
import psycopg2
import psycopg2.extras


def get_conn():
    """Open a new PostgreSQL connection from environment variables.

    Use DATABASE_URL (postgresql://user:pass@host:5432/taskbridge) or the usual
    PGHOST / PGPORT / PGDATABASE / PGUSER / PGPASSWORD variables.
    """
    url = os.environ.get("DATABASE_URL")
    if url:
        return psycopg2.connect(url)
    return psycopg2.connect(
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "taskbridge"),
        user=os.environ.get("PGUSER", "postgres"),
        password=os.environ.get("PGPASSWORD", ""),
    )


def query_all(sql, params=None):
    """Run a SELECT and return all rows as dictionaries."""
    with get_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def query_one(sql, params=None):
    rows = query_all(sql, params)
    return rows[0] if rows else None
