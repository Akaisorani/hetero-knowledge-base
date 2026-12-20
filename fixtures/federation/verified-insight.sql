WITH hits AS (
 SELECT v.rank, o.object_id, o.path,o.filename, o.file_version, o.start_line, o.end_line
 FROM VECTOR_TABLE(knowledge.chunks QUERY TEXT ($1) TOP 5) AS v
 JOIN knowledge.current_objects o ON o.object_id=v.object_id
), monthly AS (
 SELECT region_id, month_id, SUM(amount) AS revenue
 FROM remote.sales WHERE month_id BETWEEN 11 AND 12
 GROUP BY region_id, month_id
), changes AS (
 SELECT region_id,month_id,revenue,revenue-LAG(revenue) OVER(PARTITION BY region_id ORDER BY month_id) AS delta
 FROM monthly
)
SELECT c.region_id,c.revenue,c.delta,h.rank,h.object_id,h.file_version,h.path,h.start_line,h.end_line
FROM hits h JOIN changes c ON h.filename=concat('region_id-',cast(c.region_id AS VARCHAR),'.md')
WHERE c.month_id=12 AND c.delta>0
ORDER BY c.delta DESC,h.rank ASC LIMIT 1
