-- Data consistency checks for the seeded database (Milestone 3, Section 4.3). Every row must show 0 violations.
-- Run:  psql -d taskbridge -f sql/consistency_checks.sql
SELECT 'accepted proposals whose task has no assignment' AS check_name, COUNT(*) AS violations
FROM proposals p WHERE p.status='accepted' AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.proposal_id=p.proposal_id)
UNION ALL SELECT 'assignments whose proposal is not accepted', COUNT(*)
FROM assignments a JOIN proposals p ON p.proposal_id=a.proposal_id WHERE p.status<>'accepted'
UNION ALL SELECT 'tasks with more than one accepted proposal', COUNT(*) FROM
 (SELECT task_id FROM proposals WHERE status='accepted' GROUP BY task_id HAVING COUNT(*)>1) x
UNION ALL SELECT 'proposals made by a non-freelancer', COUNT(*)
FROM proposals p JOIN users u ON u.user_id=p.freelancer_id WHERE u.role<>'freelancer'
UNION ALL SELECT 'tasks posted by a non-client', COUNT(*)
FROM tasks t JOIN users u ON u.user_id=t.client_id WHERE u.role<>'client'
UNION ALL SELECT 'proposals on an open task that are accepted/rejected', COUNT(*)
FROM proposals p JOIN tasks t ON t.task_id=p.task_id WHERE t.status='open' AND p.status IN ('accepted','rejected')
UNION ALL SELECT 'payment status inconsistent with assignment status', COUNT(*)
FROM assignments a JOIN payments p ON p.assignment_id=a.assignment_id
WHERE (a.status='completed' AND p.status<>'released') OR (a.status='cancelled' AND p.status<>'refunded') OR (a.status='active' AND p.status<>'held')
UNION ALL SELECT 'assignment status inconsistent with task status', COUNT(*)
FROM assignments a JOIN tasks t ON t.task_id=a.task_id
WHERE (a.status='completed' AND t.status<>'completed') OR (a.status='cancelled' AND t.status<>'cancelled')
   OR (a.status='active' AND t.status NOT IN ('in_progress','submitted'))
UNION ALL SELECT 'payment amount different from accepted price', COUNT(*)
FROM payments p JOIN assignments a ON a.assignment_id=p.assignment_id JOIN proposals pr ON pr.proposal_id=a.proposal_id WHERE p.amount<>pr.price
UNION ALL SELECT 'reviews whose reviewee is not the other party of the assignment', COUNT(*)
FROM reviews r JOIN assignments a ON a.assignment_id=r.assignment_id JOIN proposals pr ON pr.proposal_id=a.proposal_id JOIN tasks t ON t.task_id=a.task_id
WHERE r.reviewee_id <> CASE WHEN r.reviewer_id=t.client_id THEN pr.freelancer_id ELSE t.client_id END
UNION ALL SELECT 'reviews on assignments that are not completed', COUNT(*)
FROM reviews r JOIN assignments a ON a.assignment_id=r.assignment_id WHERE a.status<>'completed'
UNION ALL SELECT 'messages sent by someone outside the assignment', COUNT(*)
FROM messages m JOIN assignments a ON a.assignment_id=m.assignment_id JOIN proposals pr ON pr.proposal_id=a.proposal_id JOIN tasks t ON t.task_id=a.task_id
WHERE m.sender_id NOT IN (t.client_id, pr.freelancer_id)
UNION ALL SELECT 'disputes opened by someone outside the assignment', COUNT(*)
FROM disputes d JOIN assignments a ON a.assignment_id=d.assignment_id JOIN proposals pr ON pr.proposal_id=a.proposal_id JOIN tasks t ON t.task_id=a.task_id
WHERE d.opened_by NOT IN (t.client_id, pr.freelancer_id)
UNION ALL SELECT 'payment logs whose last new_status differs from payment status', COUNT(*)
FROM payments p WHERE p.status <> (SELECT l.new_status FROM payment_logs l WHERE l.payment_id=p.payment_id ORDER BY l.changed_at DESC, l.log_id DESC LIMIT 1)
UNION ALL SELECT 'users without a profile', COUNT(*) FROM users u WHERE NOT EXISTS (SELECT 1 FROM profiles p WHERE p.user_id=u.user_id)
UNION ALL SELECT 'proposals from the task owner', COUNT(*) FROM proposals p JOIN tasks t ON t.task_id=p.task_id WHERE t.client_id=p.freelancer_id;
