-- Consistency checks for submissions, submission_files, payments and payment_logs (Eray Akdemir, FR-10–FR-12,
-- NFR-07). They cover the business rules that a single CHECK or FOREIGN KEY cannot express (rules over several rows
-- or several tables). Every row must show 0 violations, both after seed.py and after any use of the web pages.
-- Run:  psql -d taskbridge -f sql/eray_consistency_checks.sql
SELECT 'versions of an assignment not numbered 1..n' AS check_name, COUNT(*) AS violations
FROM (SELECT assignment_id FROM submissions GROUP BY assignment_id HAVING MAX(version_no) <> COUNT(*)) x
UNION ALL SELECT 'version submitted before the previous version was reviewed', COUNT(*)
FROM submissions s JOIN submissions p ON p.assignment_id = s.assignment_id AND p.version_no = s.version_no - 1
WHERE p.reviewed_at IS NULL OR s.submitted_at < p.reviewed_at
UNION ALL SELECT 'earlier version that is not revision_requested', COUNT(*)
FROM submissions s
WHERE s.status <> 'revision_requested'
  AND EXISTS (SELECT 1 FROM submissions n WHERE n.assignment_id = s.assignment_id AND n.version_no > s.version_no)
UNION ALL SELECT 'version without a file', COUNT(*)
FROM submissions s WHERE NOT EXISTS (SELECT 1 FROM submission_files f WHERE f.submission_id = s.submission_id)
UNION ALL SELECT 'version with more than 5 files', COUNT(*)
FROM (SELECT submission_id FROM submission_files GROUP BY submission_id HAVING COUNT(*) > 5) x
UNION ALL SELECT 'completed assignment without exactly one approved version', COUNT(*)
FROM assignments a
WHERE a.status = 'completed'
  AND (SELECT COUNT(*) FROM submissions s WHERE s.assignment_id = a.assignment_id AND s.status = 'approved') <> 1
UNION ALL SELECT 'approved version of an assignment that is not completed', COUNT(*)
FROM submissions s JOIN assignments a ON a.assignment_id = s.assignment_id
WHERE s.status = 'approved' AND a.status <> 'completed'
UNION ALL SELECT 'approval time different from the completion time', COUNT(*)
FROM submissions s JOIN assignments a ON a.assignment_id = s.assignment_id
WHERE s.status = 'approved' AND s.reviewed_at <> a.completed_at
UNION ALL SELECT 'active assignment: task submitted <> a version is pending', COUNT(*)
FROM assignments a JOIN tasks t ON t.task_id = a.task_id
WHERE a.status = 'active'
  AND (t.status = 'submitted') <> EXISTS (SELECT 1 FROM submissions s
                                          WHERE s.assignment_id = a.assignment_id AND s.status = 'pending_review')
UNION ALL SELECT 'payment created at another time than its assignment', COUNT(*)
FROM payments p JOIN assignments a ON a.assignment_id = p.assignment_id WHERE p.created_at <> a.started_at
UNION ALL SELECT 'payment whose first audit row is not (none -> held)', COUNT(*)
FROM payments p
WHERE NOT EXISTS (SELECT 1 FROM payment_logs l
                  WHERE l.payment_id = p.payment_id AND l.old_status IS NULL AND l.new_status = 'held'
                    AND l.changed_at = p.created_at)
UNION ALL SELECT 'audit row whose old_status is not the previous new_status', COUNT(*)
FROM (SELECT old_status, LAG(new_status) OVER (PARTITION BY payment_id ORDER BY changed_at, log_id) AS prev
      FROM payment_logs) x
WHERE old_status IS DISTINCT FROM prev
UNION ALL SELECT 'payment whose number of audit rows does not match its status', COUNT(*)
FROM payments p
WHERE (SELECT COUNT(*) FROM payment_logs l WHERE l.payment_id = p.payment_id)
      <> CASE p.status WHEN 'held' THEN 1 ELSE 2 END
UNION ALL SELECT 'payment updated_at <> time of its last audit row', COUNT(*)
FROM payments p
WHERE p.updated_at <> (SELECT MAX(l.changed_at) FROM payment_logs l WHERE l.payment_id = p.payment_id)
UNION ALL SELECT 'audit row written by someone who is neither a party nor an admin', COUNT(*)
FROM payment_logs l
JOIN payments p     ON p.payment_id     = l.payment_id
JOIN assignments a  ON a.assignment_id  = p.assignment_id
JOIN tasks t        ON t.task_id        = a.task_id
JOIN proposals pr   ON pr.proposal_id   = a.proposal_id
JOIN users u        ON u.user_id        = l.changed_by
WHERE l.changed_by NOT IN (t.client_id, pr.freelancer_id) AND u.role <> 'admin';
