-- Aysun Dilara Doğan – complex queries planned in Milestone 2 (Section 9).
-- Named parameters (%(name)s) are passed by psycopg2; crud/aysun_crud.py loads each block by its "-- name:" line.
-- Received ratings are derived from the assignment (the review written by the task's client is the freelancer's
-- rating), so the queries do not depend on reviews.reviewee_id (M2 feedback: reviewee_id is derivable).

-- name: q01_search_freelancers
-- Q-01  Freelancer search with rating (FR-03, FR-13)
-- Active freelancers filtered by skill, skill category, spoken language and name, with their average received
-- rating, number of reviews, completed jobs and skill list; only those whose average rating >= the minimum.
-- Techniques: JOINs + LEFT JOINs, EXISTS subqueries for the filters, GROUP BY freelancer, HAVING AVG(rating),
--             COUNT(DISTINCT … ) FILTER, scalar subquery with string_agg, ORDER BY, LIMIT/OFFSET.
SELECT u.user_id,
       p.display_name,
       p.country,
       ROUND(AVG(r.rating), 2)                                                     AS avg_rating,
       COUNT(r.review_id)                                                          AS review_count,
       COUNT(DISTINCT a.assignment_id) FILTER (WHERE a.status = 'completed')       AS completed_jobs,
       (SELECT string_agg(s.name, ', ' ORDER BY s.name)
          FROM freelancer_skills fs JOIN skills s ON s.skill_id = fs.skill_id
         WHERE fs.user_id = u.user_id)                                             AS skills
FROM users u
JOIN profiles p          ON p.user_id = u.user_id
LEFT JOIN proposals pr   ON pr.freelancer_id = u.user_id AND pr.status = 'accepted'
LEFT JOIN assignments a  ON a.proposal_id = pr.proposal_id
LEFT JOIN tasks t        ON t.task_id = a.task_id
LEFT JOIN reviews r      ON r.assignment_id = a.assignment_id
                        AND r.reviewer_id = t.client_id          -- written by the client → about the freelancer
                        AND NOT r.is_removed
WHERE u.role = 'freelancer'
  AND u.account_status = 'active'
  AND (%(skill_id)s::int IS NULL OR EXISTS (
          SELECT 1 FROM freelancer_skills fs WHERE fs.user_id = u.user_id AND fs.skill_id = %(skill_id)s::int))
  AND (%(category_id)s::int IS NULL OR EXISTS (
          SELECT 1 FROM freelancer_skills fs JOIN skills s ON s.skill_id = fs.skill_id
           WHERE fs.user_id = u.user_id AND s.category_id = %(category_id)s::int))
  AND (%(language)s::text IS NULL OR EXISTS (
          SELECT 1 FROM user_languages ul WHERE ul.user_id = u.user_id AND ul.language = %(language)s::text))
  AND (%(q)s::text IS NULL OR p.display_name ILIKE %(q)s::text)
GROUP BY u.user_id, p.display_name, p.country
HAVING %(min_rating)s::numeric IS NULL OR AVG(r.rating) >= %(min_rating)s::numeric
ORDER BY avg_rating DESC NULLS LAST, review_count DESC, p.display_name
LIMIT %(limit)s OFFSET %(offset)s;

-- name: q02_top_freelancer_per_category
-- Q-02  Top freelancer per category (FR-03, FR-13, FR-15)
-- For every category: the freelancer with the highest average rating among freelancers who received at least
-- %(min_reviews)s reviews for tasks of that category (ties are all listed).
-- Techniques: nested query – the inner query (CTE) groups by (category, freelancer) with HAVING COUNT(*) >= n;
--             the outer query keeps the maximum per category with a correlated subquery.
WITH category_ratings AS (
    SELECT t.category_id,
           pr.freelancer_id,
           AVG(r.rating) AS avg_rating,
           COUNT(*)      AS review_count
    FROM reviews r
    JOIN assignments a ON a.assignment_id = r.assignment_id
    JOIN proposals  pr ON pr.proposal_id  = a.proposal_id
    JOIN tasks       t ON t.task_id       = a.task_id
    WHERE r.reviewer_id = t.client_id
      AND NOT r.is_removed
    GROUP BY t.category_id, pr.freelancer_id
    HAVING COUNT(*) >= %(min_reviews)s
)
SELECT c.category_id,
       c.name                      AS category,
       cr.freelancer_id            AS user_id,
       p.display_name,
       ROUND(cr.avg_rating, 2)     AS avg_rating,
       cr.review_count
FROM category_ratings cr
JOIN categories c ON c.category_id = cr.category_id
JOIN profiles   p ON p.user_id     = cr.freelancer_id
WHERE cr.avg_rating = (SELECT MAX(cr2.avg_rating)
                         FROM category_ratings cr2
                        WHERE cr2.category_id = cr.category_id)
ORDER BY c.name, cr.review_count DESC, p.display_name;

-- name: freelancer_rating
-- Helper for the public profile page: average rating and review count received by one freelancer (derived).
SELECT ROUND(AVG(r.rating), 2) AS avg_rating,
       COUNT(r.review_id)      AS review_count
FROM reviews r
JOIN assignments a ON a.assignment_id = r.assignment_id
JOIN proposals  pr ON pr.proposal_id  = a.proposal_id
JOIN tasks       t ON t.task_id       = a.task_id
WHERE pr.freelancer_id = %(uid)s
  AND r.reviewer_id = t.client_id
  AND NOT r.is_removed;
