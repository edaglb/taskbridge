-- TaskBridge – Freelance Task Marketplace (BBF 302E, Milestone 2 relational schema)
-- DBMS: PostgreSQL 16.  Run:  psql -d taskbridge -f sql/schema.sql
-- Tables are created in dependency order; DROP order is the reverse.

DROP TABLE IF EXISTS notifications, messages, reviews, payment_logs, payments,
    submission_files, submissions, disputes, assignments, proposals,
    task_attachments, task_skills, tasks, portfolio_items, freelancer_skills,
    skills, categories, user_languages, profiles, users CASCADE;

-- 1. users (Aysun Dilara Doğan)
CREATE TABLE users (
    user_id        SERIAL       PRIMARY KEY,
    email          VARCHAR(255) NOT NULL UNIQUE,
    password_hash  VARCHAR(255) NOT NULL,                       -- salted bcrypt hash only (NFR-01)
    role           VARCHAR(20)  NOT NULL CHECK (role IN ('client','freelancer','admin')),
    account_status VARCHAR(20)  NOT NULL DEFAULT 'active' CHECK (account_status IN ('active','suspended')),
    created_at     TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login_at  TIMESTAMP
);

-- 2. profiles (Aysun) – shared primary key enforces 1:1 with users
CREATE TABLE profiles (
    user_id      INTEGER      PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    display_name VARCHAR(100) NOT NULL,
    bio          TEXT,
    country      VARCHAR(60),
    updated_at   TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 3. user_languages (Aysun)
CREATE TABLE user_languages (
    user_id     INTEGER     NOT NULL REFERENCES profiles(user_id) ON DELETE CASCADE,
    language    VARCHAR(40) NOT NULL,
    proficiency VARCHAR(20) NOT NULL DEFAULT 'fluent'
                CHECK (proficiency IN ('basic','conversational','fluent','native')),
    PRIMARY KEY (user_id, language)
);

-- 6. categories (Salih Hafızoğlu)
CREATE TABLE categories (
    category_id SERIAL      PRIMARY KEY,
    name        VARCHAR(80) NOT NULL UNIQUE,
    description TEXT,
    is_active   BOOLEAN     NOT NULL DEFAULT TRUE                -- inactive categories are hidden, not deleted
);

-- 17. skills (Yaşar Yiğit Gelir)
CREATE TABLE skills (
    skill_id    SERIAL      PRIMARY KEY,
    category_id INTEGER     REFERENCES categories(category_id) ON DELETE SET NULL,
    name        VARCHAR(80) NOT NULL UNIQUE,
    is_active   BOOLEAN     NOT NULL DEFAULT TRUE
);

-- 4. freelancer_skills (Aysun) – M:N freelancers <-> skills
CREATE TABLE freelancer_skills (
    user_id          INTEGER     NOT NULL REFERENCES users(user_id)   ON DELETE CASCADE,
    -- RESTRICT (M2 feedback): a skill that freelancers still use cannot be deleted, only deactivated (is_active)
    skill_id         INTEGER     NOT NULL REFERENCES skills(skill_id) ON DELETE RESTRICT,
    experience_level VARCHAR(20) NOT NULL CHECK (experience_level IN ('beginner','intermediate','expert')),
    PRIMARY KEY (user_id, skill_id)
);

-- 5. portfolio_items (Edagül Beğre)
CREATE TABLE portfolio_items (
    item_id     SERIAL       PRIMARY KEY,
    user_id     INTEGER      NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    title       VARCHAR(150) NOT NULL,
    description TEXT,
    project_url VARCHAR(500),
    created_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 7. tasks (Salih)
CREATE TABLE tasks (
    task_id     SERIAL        PRIMARY KEY,
    client_id   INTEGER       NOT NULL REFERENCES users(user_id)           ON DELETE RESTRICT,
    category_id INTEGER       NOT NULL REFERENCES categories(category_id)  ON DELETE RESTRICT,
    title       VARCHAR(150)  NOT NULL,
    description TEXT          NOT NULL,
    budget      NUMERIC(10,2) NOT NULL CHECK (budget > 0),
    deadline    DATE          NOT NULL,
    status      VARCHAR(20)   NOT NULL DEFAULT 'open'
                CHECK (status IN ('open','in_progress','submitted','completed','cancelled')),
    is_removed  BOOLEAN       NOT NULL DEFAULT FALSE,               -- admin moderation, soft delete
    created_at  TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (deadline >= created_at::date)
);

-- 8. task_skills (Salih) – M:N tasks <-> skills
CREATE TABLE task_skills (
    task_id  INTEGER NOT NULL REFERENCES tasks(task_id)   ON DELETE CASCADE,
    skill_id INTEGER NOT NULL REFERENCES skills(skill_id) ON DELETE RESTRICT,
    PRIMARY KEY (task_id, skill_id)
);

-- 9. task_attachments (Salih)
CREATE TABLE task_attachments (
    attachment_id   SERIAL       PRIMARY KEY,
    task_id         INTEGER      NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    file_name       VARCHAR(255) NOT NULL,
    file_path       VARCHAR(500) NOT NULL UNIQUE,
    file_type       VARCHAR(10)  NOT NULL CHECK (file_type IN ('pdf','docx','txt','zip','png','jpg')),
    file_size_bytes INTEGER      NOT NULL CHECK (file_size_bytes BETWEEN 1 AND 10485760),  -- 10 MB (NFR-08)
    uploaded_at     TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 10. proposals (Edagül)
CREATE TABLE proposals (
    proposal_id    SERIAL        PRIMARY KEY,
    task_id        INTEGER       NOT NULL REFERENCES tasks(task_id) ON DELETE RESTRICT,
    freelancer_id  INTEGER       NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    price          NUMERIC(10,2) NOT NULL CHECK (price > 0),
    delivery_days  SMALLINT      NOT NULL CHECK (delivery_days > 0),
    cover_letter   TEXT          NOT NULL,
    is_shortlisted BOOLEAN       NOT NULL DEFAULT FALSE,
    status         VARCHAR(20)   NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending','accepted','rejected','withdrawn')),
    created_at     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (proposal_id, task_id),                 -- target of the composite FK in assignments
    UNIQUE (task_id, freelancer_id)                -- one proposal per freelancer per task
);
-- At most one accepted proposal per task (NFR-05)
CREATE UNIQUE INDEX ux_proposals_one_accepted_per_task ON proposals (task_id) WHERE status = 'accepted';

-- 11. assignments (Edagül)
CREATE TABLE assignments (
    assignment_id SERIAL      PRIMARY KEY,
    proposal_id   INTEGER     NOT NULL UNIQUE,
    task_id       INTEGER     NOT NULL UNIQUE,     -- at most one assignment per task
    status        VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active','completed','cancelled')),
    started_at    TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at  TIMESTAMP,
    CHECK (completed_at IS NULL OR completed_at >= started_at),
    FOREIGN KEY (proposal_id, task_id) REFERENCES proposals (proposal_id, task_id) ON DELETE RESTRICT
);

-- 12. disputes (Edagül)
CREATE TABLE disputes (
    dispute_id      SERIAL      PRIMARY KEY,
    assignment_id   INTEGER     NOT NULL REFERENCES assignments(assignment_id) ON DELETE RESTRICT,
    opened_by       INTEGER     NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    reason          TEXT        NOT NULL,
    status          VARCHAR(20) NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved','dismissed')),
    resolution_note TEXT,
    resolved_by     INTEGER     REFERENCES users(user_id) ON DELETE RESTRICT,          -- administrator
    opened_at       TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at     TIMESTAMP,
    CHECK (status = 'open' OR (resolved_by IS NOT NULL AND resolved_at IS NOT NULL))
);

-- 13. submissions (Eray Akdemir)
CREATE TABLE submissions (
    submission_id   SERIAL      PRIMARY KEY,
    assignment_id   INTEGER     NOT NULL REFERENCES assignments(assignment_id) ON DELETE RESTRICT,
    version_no      SMALLINT    NOT NULL CHECK (version_no >= 1),
    notes           TEXT,
    status          VARCHAR(25) NOT NULL DEFAULT 'pending_review'
                    CHECK (status IN ('pending_review','approved','revision_requested')),
    client_feedback TEXT,
    submitted_at    TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_at     TIMESTAMP,
    UNIQUE (assignment_id, version_no),
    CHECK (status <> 'revision_requested' OR client_feedback IS NOT NULL),
    CONSTRAINT submissions_review_state_check CHECK ((status = 'pending_review') = (reviewed_at IS NULL)),
    CONSTRAINT submissions_review_time_check  CHECK (reviewed_at IS NULL OR reviewed_at >= submitted_at)
);

-- 14. submission_files (Eray)
-- file_type is derived from the extension of file_name by PostgreSQL itself (stored generated column), so it can
-- never disagree with the file name; the CHECK on it enforces the allowed types of NFR-08.
CREATE TABLE submission_files (
    file_id         SERIAL       PRIMARY KEY,
    submission_id   INTEGER      NOT NULL REFERENCES submissions(submission_id) ON DELETE CASCADE,
    file_name       VARCHAR(255) NOT NULL,
    file_path       VARCHAR(500) NOT NULL UNIQUE,
    file_type       VARCHAR(10)  NOT NULL
                    GENERATED ALWAYS AS (lower(substring(file_name FROM '\.([^.]+)$'))::VARCHAR(10)) STORED
                    CHECK (file_type IN ('pdf','docx','txt','zip','png','jpg')),
    file_size_bytes INTEGER      NOT NULL CHECK (file_size_bytes BETWEEN 1 AND 10485760),
    uploaded_at     TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 15. payments (Eray)
CREATE TABLE payments (
    payment_id    SERIAL        PRIMARY KEY,
    assignment_id INTEGER       NOT NULL UNIQUE REFERENCES assignments(assignment_id) ON DELETE RESTRICT,
    amount        NUMERIC(10,2) NOT NULL CHECK (amount > 0),        -- escrow amount fixed at acceptance (= accepted price)
    status        VARCHAR(20)   NOT NULL DEFAULT 'held' CHECK (status IN ('held','released','refunded')),
    created_at    TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT payments_time_check CHECK (updated_at >= created_at)
);

-- 16. payment_logs (Eray) – audit log (NFR-07)
-- Allowed transitions of the simulated escrow: (none) → held, held → released, held → refunded.
CREATE TABLE payment_logs (
    log_id     SERIAL       PRIMARY KEY,
    payment_id INTEGER      NOT NULL REFERENCES payments(payment_id) ON DELETE RESTRICT,
    old_status VARCHAR(20),                                         -- NULL for the first 'held' entry
    new_status VARCHAR(20)  NOT NULL CHECK (new_status IN ('held','released','refunded')),
    changed_by INTEGER      NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    changed_at TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note       VARCHAR(255),
    CONSTRAINT payment_logs_transition_check CHECK (
        (old_status IS NULL AND new_status = 'held')
        OR (old_status = 'held' AND new_status IN ('released','refunded')))
);

-- The audit log is append-only (NFR-07): a written row can never be changed or removed.
CREATE OR REPLACE FUNCTION payment_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'payment_logs is an append-only audit log (NFR-07): % is not allowed', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE TRIGGER trg_payment_logs_append_only BEFORE UPDATE OR DELETE ON payment_logs
    FOR EACH ROW EXECUTE FUNCTION payment_logs_append_only();

-- 18. reviews (Yaşar Yiğit Gelir)
CREATE TABLE reviews (
    review_id     SERIAL    PRIMARY KEY,
    assignment_id INTEGER   NOT NULL REFERENCES assignments(assignment_id) ON DELETE RESTRICT,
    reviewer_id   INTEGER   NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    reviewee_id   INTEGER   NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    rating        SMALLINT  NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment       TEXT,
    is_removed    BOOLEAN   NOT NULL DEFAULT FALSE,                 -- admin moderation
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (assignment_id, reviewer_id),                            -- one review per side
    CHECK (reviewer_id <> reviewee_id)
);

-- 19. messages (Yaşar)
CREATE TABLE messages (
    message_id    SERIAL    PRIMARY KEY,
    assignment_id INTEGER   NOT NULL REFERENCES assignments(assignment_id) ON DELETE CASCADE,
    sender_id     INTEGER   NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    body          TEXT      NOT NULL CHECK (length(body) > 0),
    is_read       BOOLEAN   NOT NULL DEFAULT FALSE,
    sent_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 20. notifications (Yaşar)
CREATE TABLE notifications (
    notification_id SERIAL       PRIMARY KEY,
    user_id         INTEGER      NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    task_id         INTEGER      REFERENCES tasks(task_id) ON DELETE SET NULL,
    type            VARCHAR(30)  NOT NULL CHECK (type IN ('new_proposal','proposal_accepted','new_submission',
                                  'revision_requested','payment_update','new_message','review_received')),
    content         VARCHAR(255) NOT NULL,
    is_read         BOOLEAN      NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Indexes for the main search / join paths (FR-05, FR-06, FR-09)
CREATE INDEX ix_tasks_status_category ON tasks (status, category_id);
CREATE INDEX ix_tasks_client          ON tasks (client_id);
CREATE INDEX ix_proposals_freelancer  ON proposals (freelancer_id);
CREATE INDEX ix_reviews_reviewee      ON reviews (reviewee_id);
CREATE INDEX ix_notifications_user    ON notifications (user_id, is_read);
CREATE INDEX ix_messages_assignment   ON messages (assignment_id, sent_at);

-- Salih Hafızoğlu – indexes for task search filters and joins (FR-05, NFR-03)
CREATE INDEX ix_tasks_deadline              ON tasks (deadline);
CREATE INDEX ix_tasks_budget                ON tasks (budget);
CREATE INDEX ix_task_skills_skill           ON task_skills (skill_id);
CREATE INDEX ix_task_attachments_task       ON task_attachments (task_id);

-- Edagül Beğre – remaining foreign-key indexes (M2 promised an index on every FK column; also used by the admin
-- dispute queue and by ON DELETE RESTRICT checks)
CREATE INDEX ix_portfolio_user              ON portfolio_items (user_id);
CREATE INDEX ix_disputes_assignment         ON disputes (assignment_id);
CREATE INDEX ix_disputes_status             ON disputes (status, opened_at);
CREATE INDEX ix_submission_files_submission ON submission_files (submission_id);
CREATE INDEX ix_payment_logs_payment        ON payment_logs (payment_id);
CREATE INDEX ix_freelancer_skills_skill     ON freelancer_skills (skill_id);
CREATE INDEX ix_skills_category             ON skills (category_id);
CREATE INDEX ix_tasks_category              ON tasks (category_id);
CREATE INDEX ix_disputes_opened_by          ON disputes (opened_by);
CREATE INDEX ix_disputes_resolved_by        ON disputes (resolved_by);
CREATE INDEX ix_messages_sender             ON messages (sender_id);
CREATE INDEX ix_payment_logs_changed_by     ON payment_logs (changed_by);
CREATE INDEX ix_reviews_reviewer            ON reviews (reviewer_id);
CREATE INDEX ix_notifications_task          ON notifications (task_id);

-- Eray Akdemir – at most one version waiting for the client's review per assignment. create_submission already locks
-- the assignment row and refuses a second pending version; this partial unique index is the database guarantee.
CREATE UNIQUE INDEX ux_submissions_one_pending ON submissions (assignment_id) WHERE status = 'pending_review';
-- Each payment has exactly one opening audit row (none -> held) and at most one closing row (held -> released or
-- held -> refunded), so (payment_id, new_status) is a candidate key of payment_logs and a payment cannot be both
-- released and refunded.
CREATE UNIQUE INDEX ux_payment_logs_one_opening ON payment_logs (payment_id) WHERE old_status IS NULL;
CREATE UNIQUE INDEX ux_payment_logs_one_closing ON payment_logs (payment_id) WHERE old_status IS NOT NULL;
