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
`/payments` (payment history with audit log; admins can refund the held payment of an active assignment), `/assignments/<id>/submissions`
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
| `/admin/categories` | admin | FR-15: list (also inactive, with task and skill counts), create, rename / activate–deactivate; delete only if no task or skill uses it, otherwise deactivate |
| `/tasks/<id>/moderate` (POST) | admin | FR-15: `set_task_removed` – **Remove** / **Restore** button on the task page; a removed task is 404 for everyone else and hidden from `/tasks` and `/my-tasks` |

Uploads are stored in `uploads/tasks/` (git-ignored) under a random name; only pdf, docx, txt, zip, png, jpg up to 10 MB
(at most 5 per task), checked on the server. Seed rows have attachment metadata only, so their download links return 404.
`python -m crud.salih_crud --m3` runs a rolled-back demo of the Milestone 3 functions.
`python -m tests.task_route_tests` tests these pages through the Flask test client (access rules, post/edit/delete, uploads,
categories, moderation); everything is rolled back.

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
| `/assignments/<id>/dispute`, `/disputes` | client, freelancer, admin | open a dispute; the admin queue is paged (newest first, 50 per page) and the admin closes a dispute and may decide the payment in the same transaction: **refund** (assignment and task cancelled, payment refunded) or **release** (latest version approved, assignment and task completed, payment released); audit row in `payment_logs`, both parties notified; if the payment step is not possible nothing is saved |

Checks: `python -m crud.edagul_crud` (CRUD demo, rolled back), `python -m tests.constraint_tests` (integrity constraints,
rolled back), `python -m tests.dispute_resolution_tests` (dispute and payment-decision routes, rolled back),
`psql -d taskbridge -f sql/consistency_checks.sql` (every row must show 0 violations).

## Submissions and payments (Eray Akdemir – FR-10, FR-11, FR-12, NFR-07, NFR-08)

Routes: `app/submissions.py` (blueprint `submissions`); data access: `crud/eray_crud.py`; queries:
`sql/queries/eray_q07_q08.sql` (Q-07 and Q-08, loaded by name); templates: `submissions`, `payments`, `payment_summary`,
`revision_report`. The submissions page of an assignment is linked from `/dashboard` and `/payments`.

| Page | Who | What it does |
|---|---|---|
| `/assignments/<id>/submissions` (GET) | client, freelancer of the assignment | all versions with files, feedback and review times |
| `/assignments/<id>/submissions` (POST) | freelancer | new version with 1–5 files (pdf, docx, txt, zip, png, jpg, ≤ 10 MB); task → `submitted`; client notified |
| `/submission-files/<id>/delete` (POST) | freelancer | remove a file of the pending version (a version keeps at least one file) |
| `/submission-files/<id>` | both parties | download a deliverable |
| `/submissions/<id>/revision` (POST) | client | send the pending version back with feedback (5–2000 characters); task → `in_progress`; freelancer notified |
| `/submissions/<id>/approve` (POST) | client | one transaction: version approved, assignment and task completed, payment released, audit row, notification |
| `/payments` | everyone logged in | own payments with their audit log (admins: all, 20 per page) |
| `/payments/<assignment_id>/refund` (POST) | admin | one transaction: assignment and task cancelled, payment refunded, audit row, both parties notified |
| `/payments/summary` | freelancer, admin | Q-08: released / held / refunded amounts per month (admin: one freelancer or all) |
| `/reports/revisions` | admin | Q-07: assignments with more than two revision rounds, per category |

Database rules of these tables (sql/schema.sql): one version waiting for review per assignment (partial unique index),
`reviewed_at` set exactly when a version is reviewed, `submission_files.file_type` generated from the file name, only the
escrow transitions none→held, held→released, held→refunded in `payment_logs`, and an append-only trigger on
`payment_logs` (NFR-07). Uploads are stored in `uploads/submissions/<assignment_id>/` (git-ignored); seed rows have file
metadata only, so their download links return 404.

Checks (all of them leave the database unchanged):

```bash
python -m crud.eray_crud                                   # CRUD demo with constraint tests (rolled back)
python -m tests.submission_payment_tests                   # 47 route tests through the Flask test client (rolled back)
psql -d taskbridge -a -f tests/eray_constraint_tests.sql   # integrity-constraint tests, each inside BEGIN … ROLLBACK
psql -d taskbridge -f sql/eray_consistency_checks.sql      # business rules over several rows/tables: every row must show 0
```

## Reviews, messages, notifications and administration (Yaşar Yiğit Gelir, FR-13–FR-15)

Run `python -m tests.yasar_route_tests` on a seeded development database. The seven tests
roll back their changes (sequences may advance). The output identifies an active client,
freelancer and completed assignment that can still receive a client review, plus an admin.
Use separate browser sessions for the three roles.

| Page | Who can use it | What to try |
|---|---|---|
| Dashboard → Messages (`/assignments/<id>/messages`) | The two participants | Send a message, mark an incoming message as read, delete your own message. |
| Review on the same page (`POST /assignments/<id>/review`) | A participant after completion | Rate the other party from 1 to 5, once per side. |
| Notifications (`/notifications/view`, JSON at `/notifications`) | Signed-in recipient | Read or delete your notifications. Message and notification read states are independent. |
| Skills (`/admin/skills`) | Administrator | Create, edit, deactivate and reactivate. Delete removes an unused skill. When a task or profile uses it, the links stay and the skill becomes inactive. |
| Reviews (`/admin/reviews`) | Administrator | Filter by assignment and hide a review with `POST /admin/reviews/<id>/remove`. The original `POST /admin/reviews/<id>/hide` still works. Both keep the row to enforce one review per participant. |
| Reports (`/admin/reports`) | Administrator | Q-09 aggregates visible ratings separately from payments. Q-10 lists each flagged user once with the reasons. |

All changes use token-protected POST forms. The server takes the actor from the session and
checks the assignment ID, ownership or administrative role. A message or review and its
notification commit together. See `crud/yasar_crud.py`, the `messages`, `notifications`,
`skills` and `reports` blueprints, and `sql/queries/yasar_q09_q10.sql`.
