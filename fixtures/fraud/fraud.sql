WITH features AS (
    SELECT
        root_id,
        own_score,
        COUNT(neighbor_id) AS neighbor_count,
        COUNT(neighbor_score) AS known_neighbors,
        COUNT(*) FILTER (WHERE neighbor_score >= 80) AS high_risk_neighbors
    FROM fraud_neighbors(70, 2, 256)
    GROUP BY root_id, own_score
), ranked AS (
    SELECT *,
        0.6 * own_score + 40.0 * COALESCE(
            CAST(high_risk_neighbors AS DOUBLE) / NULLIF(known_neighbors, 0),
            0.0
        ) AS review_score
    FROM features
)
SELECT *, review_score >= 65 AS needs_review
FROM ranked
ORDER BY review_score DESC, root_id
