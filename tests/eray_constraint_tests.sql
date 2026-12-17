-- Integrity-constraint tests for submissions, submission_files, payments and payment_logs (Eray Akdemir).
-- Every test runs inside BEGIN … ROLLBACK, so no data is changed. Each statement marked "expected: ERROR" must be
-- rejected by PostgreSQL with the constraint named in the comment. The test rows are looked up first (\gset), so the
-- script works on any database filled by seed.py.
-- Run:  psql -d taskbridge -a -f tests/eray_constraint_tests.sql
\set ON_ERROR_STOP off
SELECT (SELECT payment_id FROM payments WHERE status = 'released' ORDER BY payment_id LIMIT 1) AS rel_pay,
       (SELECT payment_id FROM payments WHERE status = 'held'     ORDER BY payment_id LIMIT 1) AS held_pay,
       (SELECT submission_id FROM submissions WHERE status = 'approved' ORDER BY submission_id LIMIT 1) AS appr_sub,
       (SELECT assignment_id FROM submissions WHERE status = 'pending_review' ORDER BY assignment_id LIMIT 1) AS pend_a,
       (SELECT s.submission_id FROM submissions s ORDER BY (SELECT COUNT(*) FROM submission_files f
                                 WHERE f.submission_id = s.submission_id) DESC, s.submission_id LIMIT 1) AS sub,
       (SELECT user_id FROM users WHERE role = 'admin' ORDER BY user_id LIMIT 1) AS admin_id \gset
\echo test rows: released payment :rel_pay, held payment :held_pay, approved version :appr_sub, assignment with a pending version :pend_a, version with files :sub

-- f  payments.amount CHECK (amount > 0)                                        expected: ERROR payments_amount_check
BEGIN;
UPDATE payments SET amount = 0 WHERE payment_id = :rel_pay;
ROLLBACK;
-- g  payments.status CHECK (status IN ('held','released','refunded'))         expected: ERROR payments_status_check
BEGIN;
UPDATE payments SET status = 'paid' WHERE payment_id = :rel_pay;
ROLLBACK;
-- h  submissions.status CHECK (three review states)                           expected: ERROR submissions_status_check
BEGIN;
UPDATE submissions SET status = 'rejected' WHERE submission_id = :appr_sub;
ROLLBACK;
-- i  payment_logs.payment_id FK ON DELETE RESTRICT          expected: ERROR payment_logs_payment_id_fkey
BEGIN;
SELECT COUNT(*) AS audit_rows_of_the_payment FROM payment_logs WHERE payment_id = :rel_pay;
DELETE FROM payments WHERE payment_id = :rel_pay;
ROLLBACK;
-- j  payment_logs.changed_by FK ON DELETE RESTRICT (M2 feedback)  expected: ERROR payment_logs_changed_by_fkey
BEGIN;
INSERT INTO users (email, password_hash, role) VALUES ('audit.test@taskbridge.example', 'x', 'admin')
RETURNING user_id AS test_user \gset
INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note)
VALUES (:held_pay, 'held', 'refunded', :test_user, 'Constraint test');
DELETE FROM users WHERE user_id = :test_user;
ROLLBACK;
-- k  submission_files.submission_id FK ON DELETE CASCADE                       expected: files 2–3 → 0
BEGIN;
SELECT COUNT(*) AS files_before FROM submission_files WHERE submission_id = :sub;
DELETE FROM submissions WHERE submission_id = :sub;
SELECT COUNT(*) AS files_after_delete FROM submission_files WHERE submission_id = :sub;
ROLLBACK;
SELECT COUNT(*) AS version_after_rollback FROM submissions WHERE submission_id = :sub;
-- l  at most one version waiting for review per assignment            expected: ERROR ux_submissions_one_pending
BEGIN;
INSERT INTO submissions (assignment_id, version_no, notes) VALUES (:pend_a, 99, 'second pending version');
ROLLBACK;
-- m  a reviewed version must have reviewed_at                        expected: ERROR submissions_review_state_check
BEGIN;
UPDATE submissions SET reviewed_at = NULL WHERE submission_id = :appr_sub;
ROLLBACK;
-- n  a version cannot be reviewed before it was submitted             expected: ERROR submissions_review_time_check
BEGIN;
UPDATE submissions SET reviewed_at = submitted_at - INTERVAL '1 day' WHERE submission_id = :appr_sub;
ROLLBACK;
-- o  file_type is generated from file_name (NFR-08)
--    o1 allowed name: the type is derived by PostgreSQL                           expected: file_type = 'pdf'
--    o2 forbidden extension                                        expected: ERROR submission_files_file_type_check
--    o3 a type that disagrees with the name cannot be written         expected: ERROR cannot insert a non-DEFAULT value
BEGIN;
INSERT INTO submission_files (submission_id, file_name, file_path, file_size_bytes)
VALUES (:sub, 'Report.PDF', 'uploads/submissions/test/Report.PDF', 100) RETURNING file_name, file_type;
ROLLBACK;
BEGIN;
INSERT INTO submission_files (submission_id, file_name, file_path, file_size_bytes)
VALUES (:sub, 'tool.exe', 'uploads/submissions/test/tool.exe', 100);
ROLLBACK;
BEGIN;
INSERT INTO submission_files (submission_id, file_name, file_path, file_type, file_size_bytes)
VALUES (:sub, 'tool.exe', 'uploads/submissions/test/tool2.exe', 'pdf', 100);
ROLLBACK;
-- p  a payment cannot be updated before it was created                          expected: ERROR payments_time_check
BEGIN;
UPDATE payments SET updated_at = created_at - INTERVAL '1 day' WHERE payment_id = :rel_pay;
ROLLBACK;
-- q  only the escrow transitions none→held, held→released, held→refunded  expected: ERROR payment_logs_transition_check
BEGIN;
INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note)
VALUES (:rel_pay, 'released', 'held', :admin_id, 'Constraint test');
ROLLBACK;
-- r  the audit log is append-only (NFR-07)                     expected: ERROR … append-only audit log (UPDATE, DELETE)
BEGIN;
UPDATE payment_logs SET note = 'changed' WHERE payment_id = :rel_pay;
ROLLBACK;
BEGIN;
DELETE FROM payment_logs WHERE payment_id = :rel_pay;
ROLLBACK;
-- s  one opening and at most one closing audit row per payment     expected: ERROR ux_payment_logs_one_closing
--    (the released payment gets a second closing row "held -> refunded")
BEGIN;
INSERT INTO payment_logs (payment_id, old_status, new_status, changed_by, note)
VALUES (:rel_pay, 'held', 'refunded', :admin_id, 'Constraint test');
ROLLBACK;
SELECT COUNT(*) AS audit_rows_after_all_tests FROM payment_logs WHERE payment_id = :rel_pay;
