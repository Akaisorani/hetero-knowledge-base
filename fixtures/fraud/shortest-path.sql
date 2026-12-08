WITH requests(request_id, source_id, target_id) AS (
  VALUES (1, 2, 73), (2, 2, 73), (3, 1, 73), (4, NULL, 73)
)
SELECT r.request_id, p.hops, u.behavior_score AS target_score
FROM requests AS r
LEFT JOIN LATERAL GRAPH_TABLE (
  fraud.social
  MATCH route = ANY SHORTEST (a:Person)-[:Knows]->{1,8}(b:Person)
  WHERE a.id = r.source_id AND b.id = r.target_id
  COLUMNS (b.id AS target_id, PATH_LENGTH(route) AS hops)
) AS p ON TRUE
LEFT JOIN fraud.user_behavior AS u ON u.user_id = p.target_id
ORDER BY r.request_id;
