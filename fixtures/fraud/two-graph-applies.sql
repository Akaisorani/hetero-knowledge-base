WITH requests(request_id, source_id, target_id) AS (
  VALUES (1, 2, 73), (2, 2, 73), (3, 1, 73), (4, NULL, 73)
)
SELECT r.request_id, p.hops, g.back_hops
FROM requests AS r
CROSS JOIN LATERAL GRAPH_TABLE (
  fraud.social
  MATCH route = ANY SHORTEST (a:Person)-[:Knows]->{1,8}(b:Person)
  WHERE a.id = r.source_id AND b.id = r.target_id
  COLUMNS (b.id AS target_id, PATH_LENGTH(route) AS hops)
) AS p
LEFT JOIN LATERAL GRAPH_TABLE (
  fraud.social
  MATCH back = ANY SHORTEST (c:Person)-[:Knows]->{1,8}(d:Person)
  WHERE c.id = p.target_id AND d.id = r.source_id
  COLUMNS (PATH_LENGTH(back) AS back_hops)
) AS g ON TRUE
ORDER BY r.request_id
LIMIT 16;
