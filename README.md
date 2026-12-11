# TaskBridge – Freelance Task Marketplace

BBF 302E Database Systems, Fall 2026. A web platform where clients publish small tasks (translation, design, data entry,
editing, programming), freelancers send proposals, and the platform tracks assignments, submissions, payments and reviews.

**Stack:** Python · Flask (Jinja templates) · PostgreSQL 16 · psycopg2 with **raw SQL only (no ORM)**.

## Team and table ownership (Milestone 2)

| Member | Tables |
|---|---|
| Aysun Dilara Doğan | users, profiles, user_languages, freelancer_skills |
| Salih Hafızoğlu | categories, tasks, task_skills, task_attachments |
| Edagül Beğre | portfolio_items, proposals, assignments, disputes |
| Eray Akdemir | submissions, submission_files, payments, payment_logs |
| Yaşar Yiğit Gelir | skills, reviews, messages, notifications |

## Setup

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

createdb taskbridge                                        # or create the database in pgAdmin
psql -d taskbridge -f sql/schema.sql                       # creates the 20 tables with all constraints

cp .env.example .env                                       # edit the values, then export them
export PGHOST=localhost PGPORT=5432 PGDATABASE=taskbridge PGUSER=postgres PGPASSWORD=...
python seed.py --reset --scale 0.1                         # sample data (use --scale 1 for the full 1,500 users / 10,000 tasks)

flask --app app run --debug                                # http://127.0.0.1:5000
```

Windows PowerShell: use `$env:PGPASSWORD="..."` instead of `export`.

Useful pages: `/db-check` (connection test), `/tasks` (search with filters and pagination), `/tasks/<id>` (task with proposals),
`/register`, `/login` (seed users: `user<N>@taskbridge.example` / `Password123!`), `/profile` (own profile, languages, skills),
`/freelancers` (Q-01 search), `/freelancers/top` (Q-02), `/freelancers/<id>` (public profile).

## Project layout

```
app/            Flask application (routes.py, auth.py = login/roles, profiles.py = profiles & freelancer search, db.py, templates/)
sql/schema.sql  Relational schema from Milestone 2 (PostgreSQL)
sql/queries/    Complex SQL queries planned in Milestone 2 (one file per member)
crud/           Raw-SQL CRUD functions per member (each member works on own tables)
seed.py         Faker-based, constraint-consistent sample data
```

## Rules we follow

- No ORM; every statement is parameterised raw SQL (NFR-10).
- Passwords are stored only as salted bcrypt hashes (NFR-01); the login uses Flask sessions.
- Each member commits their own work with their own GitHub account.
