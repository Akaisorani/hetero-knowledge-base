WITH case_users(user_id, case_filename) AS (
    VALUES
        (121, 'case-121.txt'), (1281, 'case-1281.txt'),
        (1284, 'case-1284.txt'), (1287, 'case-1287.txt'),
        (77, 'case-77.txt'), (91, 'case-91.txt'), (94, 'case-94.txt')
), semantic_hits AS (
    SELECT
        c.user_id,
        e.object_id AS case_object_id,
        e.score AS semantic_score,
        e.path AS case_path
    FROM knowledge_evidence('酒店退房后，信用卡账单上出现两笔相同的押金，想退回多扣的一笔', 3, 0, 3) e
    JOIN case_users c ON ends_with(e.path, c.case_filename)
    WHERE e.relation = 'MATCH'
), cases AS (
    SELECT *,
        ROW_NUMBER() OVER (
            PARTITION BY user_id ORDER BY semantic_score DESC, case_object_id
        ) AS case_rank
    FROM semantic_hits
), features AS (
    SELECT
        root_id,
        own_score,
        COUNT(neighbor_id) AS neighbor_count,
        COUNT(neighbor_score) AS known_neighbors,
        COUNT(*) FILTER (WHERE neighbor_score >= 80) AS high_risk_neighbors
    FROM fraud_neighbors(70, 2, 256)
    GROUP BY root_id, own_score
), scored AS (
    SELECT *,
        0.6 * own_score + 40.0 * COALESCE(
            CAST(high_risk_neighbors AS DOUBLE) / NULLIF(known_neighbors, 0), 0.0
        ) AS review_score
    FROM features
)
SELECT
    c.user_id, c.case_object_id, c.case_path, c.semantic_score,
    s.root_id IS NOT NULL AS behavior_gate_passed,
    s.own_score, s.neighbor_count, s.known_neighbors, s.high_risk_neighbors,
    s.review_score, s.review_score >= 65 AS needs_review
FROM cases c
LEFT JOIN scored s ON c.user_id = s.root_id
WHERE c.case_rank = 1
ORDER BY c.semantic_score DESC, c.user_id
