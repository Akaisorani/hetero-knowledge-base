WITH signals(signal_id, user_id, query_text) AS (
  VALUES
    (1, 1284, '酒店退房后，信用卡账单上出现两笔相同的押金，想退回多扣的一笔'),
    (2, 1287, '银行卡遗失挂失并补发，持卡人确认最近交易'),
    (3, 1284, '酒店退房后，信用卡账单上出现两笔相同的押金，想退回多扣的一笔')
), active AS (
  SELECT s.signal_id, s.query_text
  FROM signals AS s
  JOIN fraud.user_behavior AS owner ON owner.user_id = s.user_id
  WHERE owner.behavior_score >= 50
), case_files(user_id, filename) AS (
  VALUES (121, 'case-121.txt'), (1281, 'case-1281.txt'),
         (1284, 'case-1284.txt'), (1287, 'case-1287.txt'),
         (77, 'case-77.txt'), (91, 'case-91.txt'), (94, 'case-94.txt')
), hits AS (
  SELECT s.signal_id, h.case_object_id, h.distance, m.user_id AS root_id
  FROM active AS s
  CROSS JOIN LATERAL VECTOR_TABLE (
    fraud.support_cases QUERY TEXT (s.query_text) TOP 3
  ) AS h
  JOIN knowledge.objects AS o ON o.object_id = h.case_object_id
  JOIN case_files AS m ON ends_with(o.path, m.filename)
)
SELECT h.signal_id, h.case_object_id, h.root_id, h.distance,
       g.neighbor_id, g.hops, b.behavior_score AS neighbor_score
FROM hits AS h
LEFT JOIN LATERAL GRAPH_TABLE (
  fraud.social
  MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,2}(n:Person)
  WHERE a.id = h.root_id
  COLUMNS (n.id AS neighbor_id, PATH_LENGTH(p) AS hops)
) AS g ON TRUE
LEFT JOIN fraud.user_behavior AS b ON b.user_id = g.neighbor_id
ORDER BY h.signal_id, h.distance, h.case_object_id, g.neighbor_id;
