WITH seeds AS (SELECT user_id AS seed FROM fraud.user_behavior WHERE behavior_score>=96 AND user_id%17=1),
distances AS (SELECT s.seed,g.dst,g.hops FROM seeds s CROSS JOIN LATERAL GRAPH_TABLE (fraud.social MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,2}(n:Person) WHERE a.id=s.seed COLUMNS (n.id AS dst, PATH_LENGTH(p) AS hops)) AS g WHERE s.seed<>g.dst),
sales AS (SELECT owner_id,SUM(amount) AS revenue FROM remote.sales WHERE month_id=12 AND amount IS NOT NULL GROUP BY owner_id)
SELECT seed, COUNT(CASE WHEN hops=1 THEN 1 END) AS direct,COUNT(CASE WHEN hops=2 THEN 1 END) AS indirect,SUM(revenue) AS total FROM distances d JOIN sales s ON d.dst=s.owner_id GROUP BY seed ORDER BY total DESC,seed LIMIT 5
