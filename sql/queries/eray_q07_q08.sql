-- Eray Akdemir – complex queries planned in Milestone 2 (Section 9). Named parameters are passed by psycopg2; a NULL filter means "no filter"
-- crud/eray_crud.py loads each block by its "-- name:" line (same convention as aysun_q01_q02.sql).

-- name: q07_revision_analysis
-- Q-07  Revision analysis (FR-10, FR-11)
-- Assignments that needed more than two revision rounds, with the number of revisions, the number of delivered
-- versions and the average number of days between two consecutive submissions, grouped by category.
-- Techniques: CTE, LAG() window function per assignment (gap to the previous version), JOIN assignments / tasks /
-- categories, COUNT(*) FILTER (WHERE status = 'revision_requested'), AVG of date differences, GROUP BY assignment and
-- category, HAVING count > 2.
WITH sub AS (
  SELECT s.assignment_id, s.status,
         CAST(s.submitted_at AS DATE)
           - CAST(LAG(s.submitted_at) OVER (PARTITION BY s.assignment_id ORDER BY s.version_no) AS DATE) AS gap_days
  FROM submissions s)
SELECT c.name AS category, t.title AS task_title, sub.assignment_id,
       COUNT(*) FILTER (WHERE sub.status = 'revision_requested') AS revision_count,
       COUNT(*) AS total_versions,
       ROUND(AVG(CAST(sub.gap_days AS DECIMAL(10,2))), 1) AS avg_days_between
FROM sub
JOIN assignments a ON a.assignment_id = sub.assignment_id
JOIN tasks t       ON t.task_id       = a.task_id
JOIN categories c  ON c.category_id   = t.category_id
GROUP BY c.name, t.title, sub.assignment_id
HAVING COUNT(*) FILTER (WHERE sub.status = 'revision_requested') > 2
ORDER BY c.name, revision_count DESC;

-- name: q08_monthly_payment_summary
-- Q-08  Monthly earnings and payment summary (FR-12)
-- For a freelancer (or all freelancers for admins: freelancer_id = NULL): released, held and refunded amounts per
-- month. The month is taken from the payment_logs entry of the status change (NFR-07 audit log).
-- Techniques: JOINs payment_logs → payments → assignments → proposals, DATE_TRUNC('month', changed_at),
-- SUM(amount) with CASE per status, GROUP BY month, ORDER BY month.
SELECT DATE_TRUNC('month', l.changed_at) AS pay_month,
       SUM(CASE WHEN l.new_status = 'released' THEN p.amount ELSE 0 END) AS released,
       SUM(CASE WHEN l.new_status = 'held'     THEN p.amount ELSE 0 END) AS held,
       SUM(CASE WHEN l.new_status = 'refunded' THEN p.amount ELSE 0 END) AS refunded
FROM payment_logs l
JOIN payments p    ON p.payment_id    = l.payment_id
JOIN assignments a ON a.assignment_id = p.assignment_id
JOIN proposals pr  ON pr.proposal_id  = a.proposal_id
WHERE (%(freelancer_id)s IS NULL OR pr.freelancer_id = %(freelancer_id)s)
GROUP BY DATE_TRUNC('month', l.changed_at)
ORDER BY pay_month;
