#!/usr/bin/env python3
"""Populate the TaskBridge database with realistic, constraint-consistent sample data.

Usage:   python seed.py --reset --scale 0.1     (≈150 users, ≈1,000 tasks – quick demo)
         python seed.py --reset --scale 1       (Milestone 2 target: 1,500 users, 10,000 tasks)

All data is generated with Faker (no real personal data). Every INSERT is raw SQL.
Primary keys are assigned explicitly so parents can be referenced without ordering assumptions;
the SERIAL sequences are re-synchronised at the end.
"""
import argparse
import random
from datetime import datetime, timedelta

import bcrypt
from faker import Faker
from psycopg2.extras import execute_values

from app.db import get_conn

fake = Faker()
Faker.seed(302)
random.seed(302)
NOW = datetime.now().replace(microsecond=0)

CATALOG = {  # category -> (description, skills)
    "Translation": ("Document and website translation", ["English–Turkish translation", "Turkish–English translation", "German–Turkish translation", "Proofreading", "Subtitling"]),
    "Graphic Design": ("Logos, posters and social media graphics", ["Logo design", "Photoshop", "Illustrator", "Poster design", "Social media graphics"]),
    "Data Entry": ("Spreadsheets, data cleaning and transcription", ["Excel", "Data cleaning", "Web research", "Transcription", "PDF to Excel"]),
    "Editing & Writing": ("Copy editing, articles and CVs", ["Copy editing", "Blog writing", "Academic editing", "CV writing", "Content writing"]),
    "Programming": ("Small programming and scripting tasks", ["Python", "JavaScript", "SQL", "Flask", "HTML/CSS", "Bug fixing"]),
    "Web Design": ("Landing pages and UI design", ["WordPress", "Landing pages", "Figma", "UI design"]),
    "Video & Audio": ("Video editing and voice work", ["Video editing", "Voice-over", "Podcast editing", "Motion graphics"]),
    "Marketing": ("SEO, social media and campaigns", ["SEO", "Social media management", "Email campaigns", "Market research"]),
}
TITLES = {
    "Translation": ["Translate a {n}-page {x} document", "Translate website text for a {x} startup", "Proofread a {n}-page {x} report"],
    "Graphic Design": ["Design a logo for a {x} shop", "Create {n} social media posts for a {x} brand", "Poster for a {x} event"],
    "Data Entry": ["Enter {n} records from scanned {x} forms into Excel", "Clean a {x} customer list", "Collect {n} {x} company contacts"],
    "Editing & Writing": ["Edit a {n}-page {x} thesis chapter", "Write {n} blog posts about {x}", "Rewrite my CV for a {x} position"],
    "Programming": ["Fix a bug in my {x} script", "Build a small {x} REST API", "Write SQL reports for a {x} database"],
    "Web Design": ["Landing page for a {x} service", "Redesign the {x} website header in Figma", "Convert a {x} mockup to HTML/CSS"],
    "Video & Audio": ["Edit a {n}-minute {x} video", "Voice-over for a {x} advert", "Clean the audio of a {x} podcast episode"],
    "Marketing": ["SEO audit for a {x} website", "Plan {n} weeks of {x} social media content", "Email campaign for a {x} launch"],
}
TOPICS = ["legal", "medical", "travel", "fashion", "fitness", "education", "finance", "gaming", "food", "real estate", "music", "e-commerce"]
MSGS = ["Hello, I have started working on the task.", "Could you share the reference files?", "I have a question about the deadline.",
        "Thanks, that is clear. I will send a draft soon.", "The first version is ready for your review.", "Please send the changes you would like.",
        "I updated the file with your comments.", "Looks good to me, thank you!", "Can we extend the deadline by one day?", "Sure, no problem."]
REVIEWS = {5: ["Excellent work, delivered early.", "Very professional and clear communication.", "Highly recommended."],
           4: ["Good quality, small revision needed.", "Reliable and polite.", "Nice work overall."],
           3: ["Average result, took longer than planned."], 2: ["Needed many revisions."], 1: ["Did not match the brief."]}
LEVELS = ["beginner", "intermediate", "expert"]
LANGS = ["Turkish", "English", "German", "French", "Spanish", "Arabic", "Russian"]
EXT = ["pdf", "docx", "txt", "zip", "png", "jpg"]
# extra revision rounds (Eray Akdemir): own generator, so the main random stream – and every other table – is unchanged
xr = random.Random(30210)
REVISION_FEEDBACK = ["Please change the header colours to match our brand.", "The logo is too small; please make it bigger.",
                     "Some figures are missing on page 2.", "Please shorten the introduction.", "Use the newer data set, please.",
                     "The file names do not match the brief.", "Almost done – please fix the typos in the last section."]
VERSION_NOTES = ["First draft for your feedback.", "Revised version with the requested changes.",
                 "Updated files as discussed.", "New version, see the changed parts in the notes."]


def rdt(lo, hi, rng=random):
    """random datetime between lo and hi (hi >= lo enforced)"""
    if hi < lo:
        hi = lo
    return lo + timedelta(seconds=rng.randint(0, int((hi - lo).total_seconds())))


def ins(cur, table, cols, rows):
    if rows:
        execute_values(cur, f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s", rows, page_size=2000)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=0.1, help="1.0 = Milestone 2 target sizes")
    ap.add_argument("--reset", action="store_true", help="TRUNCATE all tables first")
    a = ap.parse_args()
    conn = get_conn()
    cur = conn.cursor()
    if a.reset:
        cur.execute("TRUNCATE notifications, messages, reviews, payment_logs, payments, submission_files, submissions, disputes, "
                    "assignments, proposals, task_attachments, task_skills, tasks, portfolio_items, freelancer_skills, skills, "
                    "categories, user_languages, profiles, users RESTART IDENTITY CASCADE")

    # ---- categories & skills
    cat_rows, skill_rows, skill_cat, cat_skills = [], [], {}, {}
    sid = 0
    for cid, (cname, (desc, sks)) in enumerate(CATALOG.items(), 1):
        cat_rows.append((cid, cname, desc))
        cat_skills[cid] = []
        for s in sks:
            sid += 1
            skill_rows.append((sid, cid, s))
            skill_cat[sid] = cid
            cat_skills[cid].append(sid)
    ins(cur, "categories", ["category_id", "name", "description"], cat_rows)
    ins(cur, "skills", ["skill_id", "category_id", "name"], skill_rows)
    n_cat, all_skills = len(cat_rows), list(skill_cat)

    # ---- users (one shared demo password, bcrypt-hashed; every user has a profile)
    n_users = max(30, int(1500 * a.scale))
    n_admin = max(2, round(n_users * 5 / 1500))
    n_free = round((n_users - n_admin) * 1000 / 1495)
    n_client = n_users - n_admin - n_free
    pw = bcrypt.hashpw(b"Password123!", bcrypt.gensalt(rounds=10)).decode()
    users, admins, clients, freelancers, ucreated = [], [], [], [], {}
    for uid in range(1, n_users + 1):
        role = "admin" if uid <= n_admin else ("client" if uid <= n_admin + n_client else "freelancer")
        {"admin": admins, "client": clients, "freelancer": freelancers}[role].append(uid)
        created = rdt(NOW - timedelta(days=400), NOW - timedelta(days=200))
        ucreated[uid] = created
        name = fake.name()
        users.append((uid, f"user{uid}@taskbridge.example", pw, role,
                      "suspended" if role != "admin" and random.random() < 0.02 else "active", created,
                      rdt(created, NOW) if random.random() < 0.9 else None, name))
    ins(cur, "users", ["user_id", "email", "password_hash", "role", "account_status", "created_at", "last_login_at"], [u[:7] for u in users])
    ins(cur, "profiles", ["user_id", "display_name", "bio", "country"],
        [(u[0], u[7], fake.sentence(nb_words=12) if random.random() < 0.8 else None, random.choice(["Turkey", "Germany", "UK", "USA", "Netherlands", "Cyprus"])) for u in users])
    ins(cur, "user_languages", ["user_id", "language", "proficiency"],
        [(u, l, random.choice(["basic", "conversational", "fluent", "native"])) for u in range(1, n_users + 1) for l in random.sample(LANGS, random.randint(1, 3))])
    ins(cur, "freelancer_skills", ["user_id", "skill_id", "experience_level"],
        [(f, s, random.choice(LEVELS)) for f in freelancers for s in random.sample(all_skills, random.randint(2, 6))])
    ins(cur, "portfolio_items", ["user_id", "title", "description", "project_url", "created_at"],
        [(f, fake.catch_phrase()[:150], fake.sentence(nb_words=14), f"https://portfolio.example/{f}/{i}", rdt(NOW - timedelta(days=300), NOW))
         for f in freelancers for i in range(random.randint(0, 5))])

    # ---- tasks (status mix from Milestone 2: 40/20/5/30/5 %)
    n_tasks = int(10000 * a.scale)
    statuses = random.choices(["open", "in_progress", "submitted", "completed", "cancelled"], [40, 20, 5, 30, 5], k=n_tasks)
    age = {"open": (1, 25), "in_progress": (5, 40), "submitted": (8, 45), "completed": (25, 150), "cancelled": (5, 100)}
    tasks, tinfo = [], {}
    for tid, st in enumerate(statuses, 1):
        cat = random.randint(1, n_cat)
        created = rdt(NOW - timedelta(days=age[st][1]), NOW - timedelta(days=age[st][0]))
        title = random.choice(TITLES[list(CATALOG)[cat - 1]]).format(n=random.randint(2, 30), x=random.choice(TOPICS)).capitalize()
        client = random.choice(clients)
        tinfo[tid] = dict(status=st, client=client, created=created, cat=cat)
        tasks.append((tid, client, cat, title, fake.paragraph(nb_sentences=3), round(random.uniform(50, 3000), 2),
                      (created + timedelta(days=random.randint(7, 45))).date(), st, random.random() < 0.01, created))
    ins(cur, "tasks", ["task_id", "client_id", "category_id", "title", "description", "budget", "deadline", "status", "is_removed", "created_at"], tasks)
    ins(cur, "task_skills", ["task_id", "skill_id"],
        [(t, s) for t, i in tinfo.items() for s in random.sample(cat_skills[i["cat"]], random.randint(1, min(3, len(cat_skills[i["cat"]]))))])
    att = []
    for t, i in tinfo.items():
        if random.random() < 0.3:
            for k in range(random.randint(1, 2)):
                ext = random.choice(EXT)
                att.append((t, f"reference_{k + 1}.{ext}", f"uploads/tasks/{t}/reference_{k + 1}.{ext}", ext, random.randint(10_000, 5_000_000), i["created"]))
    ins(cur, "task_attachments", ["task_id", "file_name", "file_path", "file_type", "file_size_bytes", "uploaded_at"], att)

    # ---- proposals (+ accepted proposal & assignment where the task has been assigned)
    props, pid, assign_src = [], 0, {}
    for t, i in tinfo.items():
        st = i["status"]
        assigned = st in ("in_progress", "submitted", "completed") or (st == "cancelled" and random.random() < 0.6)
        n_other = random.randint(0, 8) if st == "open" else random.randint(0, 5)
        k = min(len(freelancers), n_other + (1 if assigned else 0))
        if k == 0:
            continue
        for j, f in enumerate(random.sample(freelancers, k)):
            pid += 1
            budget = float(tasks[t - 1][5])
            price = round(budget * random.uniform(0.6, 1.2), 2)
            if assigned and j == 0:
                pst = "accepted"
                assign_src[t] = (pid, f, price)
            else:
                pst = "pending" if st == "open" else "rejected"
            created = rdt(i["created"], min(i["created"] + timedelta(days=3), NOW))
            props.append((pid, t, f, price, random.randint(1, 30), fake.paragraph(nb_sentences=2), pst == "pending" and random.random() < 0.2, pst, created))
    ins(cur, "proposals", ["proposal_id", "task_id", "freelancer_id", "price", "delivery_days", "cover_letter", "is_shortlisted", "status", "created_at"], props)

    assigns, subs, sfiles, pays, logs, revs, msgs, notes, disp = [], [], [], [], [], [], [], [], []
    aid = subid = payid = 0
    for t, (p, f, price) in assign_src.items():
        i = tinfo[t]
        st = i["status"]
        aid += 1
        started = i["created"] + timedelta(days=random.randint(1, 2), hours=random.randint(0, 20))
        a_st = {"in_progress": "active", "submitted": "active", "completed": "completed", "cancelled": "cancelled"}[st]
        end = started + timedelta(days=random.randint(3, 18))
        completed_at = end if a_st == "completed" else None
        bound = min(end if a_st != "active" else NOW, NOW)
        assigns.append((aid, p, t, a_st, started, completed_at))
        client = i["client"]
        notes.append((f, t, "proposal_accepted", "Your proposal was accepted.", rdt(started, started + timedelta(hours=2)) if started < NOW else started))
        # submissions (Eray Akdemir). The random values are drawn in the same order as in the M3 version of this
        # script, so the data of all other tables stays the same. The versions are then put into time order (v1
        # first, each revision is reviewed before the next version arrives, the approval completes the assignment),
        # and the separate generator xr adds revision rounds to about 12 % of the completed assignments, so that
        # Q-07 (more than two revision rounds) has rows on freshly seeded data.
        n_ver = {"completed": random.randint(1, 3), "submitted": random.randint(1, 2), "in_progress": random.choice([0, 0, 0, 1]), "cancelled": 0}[st]
        drafts = []                                       # (submitted_at, feedback, review delay, notes, files)
        for v in range(1, n_ver + 1):
            s_at = rdt(started + timedelta(days=1), bound)
            last = v == n_ver
            if last and st == "completed":
                fb, delay = None, timedelta(hours=random.randint(1, 48))
            elif last and st == "submitted":
                fb, delay = None, None
            else:
                fb, delay = fake.sentence(nb_words=10), timedelta(hours=random.randint(1, 48))
            v_notes = fake.sentence(nb_words=8)
            files = [(random.choice(EXT), random.randint(10_000, 8_000_000)) for _k in range(random.randint(1, 3))]
            drafts.append((s_at, fb, delay, v_notes, files))
        if st == "completed" and xr.random() < 0.12:
            for _x in range(xr.choice([3, 3, 4]) - (n_ver - 1)):      # 3 or 4 revision rounds in total
                drafts.insert(0, (rdt(started + timedelta(days=1), bound, xr), xr.choice(REVISION_FEEDBACK),
                                  timedelta(hours=xr.randint(1, 48)), xr.choice(VERSION_NOTES),
                                  [(xr.choice(EXT), xr.randint(10_000, 8_000_000)) for _k in range(xr.randint(1, 3))]))
        times = sorted(d[0] for d in drafts)
        for v, ((_s, fb, delay, v_notes, files), s_at) in enumerate(zip(drafts, times), 1):
            subid += 1
            if v == len(drafts) and st == "completed":
                s_st, rev_at = "approved", completed_at        # approving the last version completes the assignment
            elif v == len(drafts) and st == "submitted":
                s_st, rev_at = "pending_review", None
            else:                                              # reviewed before the next version was submitted
                s_st, rev_at = "revision_requested", min(s_at + delay, times[v] if v < len(times) else NOW, NOW)
            subs.append((subid, aid, v, v_notes, s_st, fb, s_at, rev_at))
            for k, (ext, size) in enumerate(files, 1):
                sfiles.append((subid, f"deliverable_v{v}_{k}.{ext}", f"uploads/submissions/{aid}/deliverable_v{v}_{k}.{ext}", size, s_at))
            notes.append((client, t, "new_submission", "A new submission is ready for your review.", s_at))
            if s_st == "revision_requested":
                notes.append((f, t, "revision_requested", "The client requested a revision.", rev_at))
        # payment (+ audit log)
        payid += 1
        p_st = {"active": "held", "completed": "released", "cancelled": "refunded"}[a_st]
        p_upd = started if p_st == "held" else (completed_at if p_st == "released" else bound)
        pays.append((payid, aid, price, p_st, started, p_upd))
        logs.append((payid, None, "held", client, started, "Funds held on assignment"))
        if p_st == "released":
            logs.append((payid, "held", "released", client, completed_at, "Work approved"))
            notes.append((f, t, "payment_update", "Payment was released to you.", completed_at))
        elif p_st == "refunded":
            logs.append((payid, "held", "refunded", random.choice(admins + [client]), p_upd, "Task cancelled"))
        # reviews (completed only, one per side)
        if a_st == "completed":
            for rer, ree in ((client, f), (f, client)):
                if random.random() < 0.9:
                    r = random.choices([5, 4, 3, 2, 1], [50, 30, 12, 5, 3])[0]
                    r_at = min(completed_at + timedelta(hours=random.randint(1, 72)), NOW)
                    revs.append((aid, rer, ree, r, random.choice(REVIEWS[r]), r_at))
                    notes.append((ree, t, "review_received", "You received a new review.", r_at))
        # messages
        n_m, cur_t = random.randint(0, 10), started + timedelta(hours=1)
        for m in range(n_m):
            cur_t = min(cur_t + timedelta(hours=random.randint(1, 20)), bound)
            msgs.append((aid, client if m % 2 else f, random.choice(MSGS), random.random() < 0.8, cur_t))
        # disputes (~3 %)
        if random.random() < 0.03:
            o_at = rdt(started, bound)
            res = random.random() < 0.6 and o_at + timedelta(days=3) < NOW
            disp.append((aid, random.choice([client, f]), fake.sentence(nb_words=12),
                         random.choice(["resolved", "dismissed"]) if res else "open",
                         fake.sentence(nb_words=8) if res else None, random.choice(admins) if res else None, o_at,
                         o_at + timedelta(days=3) if res else None))
    ins(cur, "assignments", ["assignment_id", "proposal_id", "task_id", "status", "started_at", "completed_at"], assigns)
    ins(cur, "submissions", ["submission_id", "assignment_id", "version_no", "notes", "status", "client_feedback", "submitted_at", "reviewed_at"], subs)
    ins(cur, "submission_files", ["submission_id", "file_name", "file_path", "file_size_bytes", "uploaded_at"], sfiles)  # file_type is generated
    ins(cur, "payments", ["payment_id", "assignment_id", "amount", "status", "created_at", "updated_at"], pays)
    ins(cur, "payment_logs", ["payment_id", "old_status", "new_status", "changed_by", "changed_at", "note"], logs)
    ins(cur, "reviews", ["assignment_id", "reviewer_id", "reviewee_id", "rating", "comment", "created_at"], revs)
    ins(cur, "messages", ["assignment_id", "sender_id", "body", "is_read", "sent_at"], msgs)
    ins(cur, "disputes", ["assignment_id", "opened_by", "reason", "status", "resolution_note", "resolved_by", "opened_at", "resolved_at"], disp)
    # new-proposal notifications for a sample of proposals
    for (pi, t, f, *_rest, created) in props:
        if random.random() < 0.3:
            notes.append((tinfo[t]["client"], t, "new_proposal", "You received a new proposal.", created))
    ins(cur, "notifications", ["user_id", "task_id", "type", "content", "created_at"], notes)

    # tasks.updated_at = last event; re-sync sequences
    cur.execute("UPDATE tasks t SET updated_at = GREATEST(t.created_at, COALESCE((SELECT completed_at FROM assignments a WHERE a.task_id = t.task_id), "
                "(SELECT started_at FROM assignments a WHERE a.task_id = t.task_id), t.created_at))")
    for tbl, col in [("users", "user_id"), ("categories", "category_id"), ("skills", "skill_id"), ("tasks", "task_id"),
                     ("proposals", "proposal_id"), ("assignments", "assignment_id"), ("submissions", "submission_id"), ("payments", "payment_id")]:
        cur.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', '{col}'), COALESCE(MAX({col}), 1)) FROM {tbl}")
    conn.commit()
    cur.execute("SELECT relname, n_live_tup FROM pg_stat_user_tables ORDER BY relname")
    print("Seed finished.")
    for tbl in ["users", "profiles", "user_languages", "categories", "skills", "freelancer_skills", "portfolio_items", "tasks", "task_skills", "task_attachments",
                "proposals", "assignments", "disputes", "submissions", "submission_files", "payments", "payment_logs", "reviews", "messages", "notifications"]:
        cur.execute(f"SELECT COUNT(*) FROM {tbl}")
        print(f"  {tbl:<18}{cur.fetchone()[0]:>8}")
    conn.close()


if __name__ == "__main__":
    main()
