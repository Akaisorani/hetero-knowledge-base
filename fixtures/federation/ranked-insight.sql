-- Whole-table question. Bind an integer month. Only ingest the trusted
-- region_id-N.md snapshot into this test library.
WITH monthly AS (
  SELECT region_id, month_id, SUM(amount) AS revenue
  FROM remote.sales WHERE month_id = $1 GROUP BY region_id, month_id
), winner AS (
  SELECT region_id, month_id, revenue FROM monthly
  WHERE revenue IS NOT NULL ORDER BY revenue DESC, region_id ASC LIMIT 1
)
SELECT w.region_id, w.month_id, w.revenue, o.object_id, o.file_version, o.path,
       o.start_line, o.end_line
FROM winner w LEFT JOIN knowledge.current_objects o
ON o.filename=concat('region_id-', CAST(w.region_id AS VARCHAR), '.md')
ORDER BY o.start_line LIMIT 32
