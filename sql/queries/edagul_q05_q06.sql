-- Edagül Beğre – complex queries planned in Milestone 2 (Section 9). Named parameters (task_id, uid) are passed by psycopg2

-- Q-05  Proposal comparison (FR-08)
-- For one task: every proposal with the freelancer's average rating, completed jobs, and price difference
-- to the task's average proposal price.  Techniques: JOINs, correlated subqueries, AVG(...) OVER, ORDER BY.
SELECT pr.proposal_id,
       p.display_name                                                        AS freelancer,
       pr.price,
       pr.delivery_days,
       pr.is_shortlisted,
       pr.status,
       (SELECT ROUND(AVG(r.rating), 2)
          FROM reviews r
         WHERE r.reviewee_id = pr.freelancer_id AND NOT r.is_removed)        AS avg_rating,
       (SELECT COUNT(*)
          FROM assignments a
          JOIN proposals pr2 ON pr2.proposal_id = a.proposal_id
         WHERE pr2.freelancer_id = pr.freelancer_id AND a.status = 'completed') AS completed_jobs,
       ROUND(pr.price - AVG(pr.price) OVER (PARTITION BY pr.task_id), 2)     AS diff_from_task_avg
FROM proposals pr
JOIN profiles  p ON p.user_id = pr.freelancer_id
WHERE pr.task_id = %(task_id)s
  AND pr.status <> 'withdrawn'
ORDER BY pr.is_shortlisted DESC, pr.price;

-- Q-06  Personal dashboard (FR-09)
-- Active and past assignments of the current user (as client or freelancer): task title, the other party,
-- latest submission status and payment status.
-- Techniques: JOINs, CASE to pick the other party, subquery for the submission with MAX(version_no).
SELECT a.assignment_id,
       t.title,
       a.status                                                          AS assignment_status,
       CASE WHEN t.client_id = %(uid)s THEN 'client' ELSE 'freelancer' END AS my_role,
       CASE WHEN t.client_id = %(uid)s THEN pf.display_name
            ELSE pc.display_name END                                      AS other_party,
       (SELECT s.status
          FROM submissions s
         WHERE s.assignment_id = a.assignment_id
           AND s.version_no = (SELECT MAX(s2.version_no) FROM submissions s2 WHERE s2.assignment_id = a.assignment_id)
       )                                                                 AS latest_submission_status,
       pay.status                                                        AS payment_status,
       a.started_at
FROM assignments a
JOIN proposals pr ON pr.proposal_id = a.proposal_id
JOIN tasks     t  ON t.task_id      = a.task_id
JOIN profiles  pc ON pc.user_id     = t.client_id
JOIN profiles  pf ON pf.user_id     = pr.freelancer_id
LEFT JOIN payments pay ON pay.assignment_id = a.assignment_id
WHERE t.client_id = %(uid)s OR pr.freelancer_id = %(uid)s
ORDER BY a.started_at DESC;
