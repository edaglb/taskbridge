-- Yaşar Yiğit Gelir | TaskBridge, Milestone 2, Section 9

-- Q-09 (FR-15). Admin statistics for every category, including empty ones.
-- All tasks count toward platform totals. Only visible reviews count toward ratings.
-- Compute ratings separately: two reviews of one job must not double its payment.
WITH category_ratings AS (
    SELECT t.category_id, ROUND(AVG(r.rating), 2) AS avg_rating
    FROM reviews r
    JOIN assignments a ON a.assignment_id = r.assignment_id
    JOIN tasks t ON t.task_id = a.task_id
    WHERE NOT r.is_removed
    GROUP BY t.category_id
)
SELECT c.category_id,
       c.name AS category,
       COUNT(t.task_id) AS task_count,
       COALESCE(ROUND(
           100.0 * SUM(CASE WHEN t.status = 'completed' THEN 1 ELSE 0 END)
           / NULLIF(COUNT(t.task_id), 0), 2
       ), 0.00) AS completion_rate_pct,
       COALESCE(SUM(pay.amount), 0.00) AS released_volume,
       cr.avg_rating
FROM categories c
LEFT JOIN tasks t ON t.category_id = c.category_id
LEFT JOIN assignments a ON a.task_id = t.task_id
LEFT JOIN payments pay ON pay.assignment_id = a.assignment_id AND pay.status = 'released'
LEFT JOIN category_ratings cr ON cr.category_id = c.category_id
GROUP BY c.category_id, c.name, cr.avg_rating
ORDER BY released_volume DESC, c.category_id;

-- Q-10 (FR-13, FR-15). Show each flagged user once, together with the reason(s).
-- A dispute involves the client and the contracted freelancer, regardless of who opened it.
WITH flags AS (
    SELECT r.reviewee_id AS user_id, 'low_rating' AS reason
    FROM reviews r
    WHERE NOT r.is_removed
    GROUP BY r.reviewee_id
    HAVING COUNT(*) >= 3 AND AVG(r.rating) < 2.5

    UNION

    SELECT party.user_id, 'repeated_disputes' AS reason
    FROM disputes d
    JOIN assignments a ON a.assignment_id = d.assignment_id
    JOIN tasks t ON t.task_id = a.task_id
    JOIN proposals p ON p.proposal_id = a.proposal_id
    JOIN users party ON party.user_id IN (t.client_id, p.freelancer_id)
    GROUP BY party.user_id
    HAVING COUNT(DISTINCT d.dispute_id) >= 2
)
SELECT u.user_id, pf.display_name, u.role,
       STRING_AGG(f.reason, ', ' ORDER BY f.reason) AS moderation_reasons
FROM flags f
JOIN users u ON u.user_id = f.user_id
LEFT JOIN profiles pf ON pf.user_id = u.user_id
GROUP BY u.user_id, pf.display_name, u.role
ORDER BY u.user_id;
