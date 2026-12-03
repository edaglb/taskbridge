-- Salih Hafızoğlu – complex queries planned in Milestone 2 (Section 9). Named parameters are passed by psycopg2; a NULL filter means "no filter"

-- Q-03  Filtered task search with proposal statistics (FR-05, NFR-03)
-- Open tasks filtered by category, required skill, budget range and deadline, each with its number of proposals
-- and average proposed price, 20 per page.
-- Techniques: JOIN categories, EXISTS subquery on task_skills (skill filter without duplicate rows),
-- LEFT JOIN proposals with COUNT / AVG (tasks with 0 proposals stay), GROUP BY, COUNT(*) OVER () for the pager,
-- ORDER BY, LIMIT 20 OFFSET n.
SELECT t.task_id,
       t.title,
       c.name                                                                AS category,
       t.budget,
       t.deadline,
       COUNT(pr.proposal_id)                                                 AS proposal_count,
       ROUND(AVG(pr.price), 2)                                               AS avg_proposed_price,
       COUNT(*) OVER ()                                                      AS total_matches
FROM tasks t
JOIN categories     c  ON c.category_id = t.category_id
LEFT JOIN proposals pr ON pr.task_id    = t.task_id AND pr.status <> 'withdrawn'
WHERE t.status = 'open'
  AND NOT t.is_removed
  AND (%(category_id)s IS NULL OR t.category_id = %(category_id)s)
  AND (%(skill_id)s    IS NULL OR EXISTS (SELECT 1
                                            FROM task_skills ts
                                           WHERE ts.task_id = t.task_id AND ts.skill_id = %(skill_id)s))
  AND (%(min_budget)s  IS NULL OR t.budget   >= %(min_budget)s)
  AND (%(max_budget)s  IS NULL OR t.budget   <= %(max_budget)s)
  AND (%(deadline_before)s IS NULL OR t.deadline <= %(deadline_before)s)
GROUP BY t.task_id, c.name
ORDER BY t.created_at DESC, t.task_id DESC
LIMIT 20 OFFSET %(offset)s;

-- Q-04  Client task overview (FR-06)
-- (a) For the logged-in client: number of tasks and total budget per status – every status is listed, also with 0 tasks.
-- Techniques: LEFT JOIN from a VALUES list, GROUP BY with COUNT / SUM, COALESCE.
SELECT s.status,
       COUNT(t.task_id)                                                      AS task_count,
       COALESCE(SUM(t.budget), 0)                                            AS total_budget
FROM (VALUES ('open', 1), ('in_progress', 2), ('submitted', 3), ('completed', 4), ('cancelled', 5)) AS s(status, sort_order)
LEFT JOIN tasks t ON t.status = s.status AND t.client_id = %(client_id)s AND NOT t.is_removed
GROUP BY s.status, s.sort_order
ORDER BY s.sort_order;

-- (b) The client's open tasks that have received no proposal for more than 7 days.
-- Techniques: NOT EXISTS subquery on proposals, date arithmetic.
SELECT t.task_id,
       t.title,
       t.budget,
       t.deadline,
       t.created_at::date                                                    AS posted_on,
       CURRENT_DATE - t.created_at::date                                     AS days_waiting
FROM tasks t
WHERE t.client_id = %(client_id)s
  AND t.status = 'open'
  AND NOT t.is_removed
  AND t.created_at < NOW() - INTERVAL '7 days'
  AND NOT EXISTS (SELECT 1 FROM proposals pr WHERE pr.task_id = t.task_id)
ORDER BY t.created_at;
