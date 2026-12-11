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
`/freelancers` (Q-01 search), `/freelancers/top` (Q-02), `/freelancers/<id>` (public profile),
`/payments` (payment history with audit log; admins can refund held payments), `/assignments/<id>/submissions`
(submit versions with files, request revision, approve = complete + release payment), `/payments/summary` (Q-08,
freelancer / admin), `/reports/revisions` (Q-07, admin).

## Project layout

```
app/            Flask application (routes.py, auth.py = login/roles, profiles.py = profiles & freelancer search, submissions.py = submissions & payments, db.py, templates/)
sql/schema.sql  Relational schema from Milestone 2 (PostgreSQL)
sql/queries/    Complex SQL queries planned in Milestone 2 (one file per member)
crud/           Raw-SQL CRUD functions per member (each member works on own tables)
seed.py         Faker-based, constraint-consistent sample data
```

## Rules we follow

- No ORM; every statement is parameterised raw SQL (NFR-10).
- Passwords are stored only as salted bcrypt hashes (NFR-01); the login uses Flask sessions.
- Each member commits their own work with their own GitHub account.

## Task pages (Salih Hafızoğlu – FR-04, FR-05, FR-06)

Routes: `app/tasks.py` (blueprint `tasks`) and `/tasks`, `/tasks/<id>` in `app/routes.py`; data access: `crud/salih_crud.py`;
queries: `sql/queries/salih_q03_q04.sql`; styles: `app/static/tasks.css` (all rules under `.tb-tasks`).

| Page | Who | Database work |
|---|---|---|
| `/tasks` | everyone | Q-03: filters keyword, category, skill, budget range, deadline range, status; sort by date / budget / deadline (whitelist); 20 per page with total count; removed tasks hidden |
| `/tasks/<id>` | everyone | task, skills, attachments (download links); the owner of an open task sees **Edit** and **Cancel/Delete** |
| `/tasks/new` | client | `create_task_full`: task + task_skills + task_attachments in one transaction |
| `/tasks/<id>/edit` | owner, open task | `update_task` + `replace_task_skills` + new attachments in one transaction; attachments can be deleted |
| `/tasks/<id>/delete` (POST) | owner, open task | `delete_task`: no proposals → DELETE (files removed too); otherwise status `cancelled`, pending proposals `rejected` |
| `/my-tasks` | client | Q-04 (a) tasks and budget per status, (b) open tasks without proposals for more than 7 days, task list with status filter |

Uploads are stored in `uploads/tasks/` (git-ignored) under a random name; only pdf, docx, txt, zip, png, jpg up to 10 MB
(at most 5 per task), checked on the server. Seed rows have attachment metadata only, so their download links return 404.
`python -m crud.salih_crud --m3` runs a rolled-back demo of the Milestone 3 functions.

## Proposals, dashboard, portfolio and disputes (Edagül Beğre – FR-02 portfolio, FR-07, FR-08, FR-09, FR-15 disputes)

Routes: `app/proposals.py` (blueprint `proposals`); data access: `crud/edagul_crud.py`; queries: `sql/queries/edagul_q05_q06.sql`
(Q-05 and Q-06 are loaded by `crud/edagul_crud.py` and run through Flask); templates: `proposal_form`, `my_proposals`,
`task_proposals`, `dashboard`, `portfolio`, `dispute_form`, `disputes`.

| Page | Who | What it does |
|---|---|---|
| `/tasks/<id>/propose` | freelancer | send a proposal (price, days, cover letter); the client gets a notification |
| `/my-proposals` | freelancer | own proposals; edit or withdraw while `pending` |
| `/tasks/<id>/proposals` | client (task owner) | Q-05 comparison: rating, completed jobs, price vs. task average; shortlist; **accept** (one transaction) |
| `/dashboard` | client, freelancer | Q-06: active and past assignments with the other party, latest submission and payment status |
| `/portfolio` | freelancer | add, edit, delete portfolio items (shown on the public profile) |
| `/assignments/<id>/dispute`, `/disputes` | client, freelancer, admin | open a dispute; the admin closes it and may refund the held payment |

Checks: `python -m crud.edagul_crud` (CRUD demo, rolled back), `python -m tests.constraint_tests` (integrity constraints,
rolled back), `psql -d taskbridge -f sql/consistency_checks.sql` (every row must show 0 violations).
