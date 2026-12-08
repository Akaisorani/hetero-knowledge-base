WITH hits AS (
    SELECT v.object_id
    FROM VECTOR_TABLE (knowledge.chunks QUERY TEXT ('线上回执重试上限的设计和测试') TOP 6) AS v
), symbols AS (
    SELECT h.object_id AS root_id, s.symbol_id
    FROM hits AS h
    CROSS JOIN LATERAL GRAPH_TABLE (
        knowledge.graph MATCH (a:Object)-[e:Link]->(b:Object)
        WHERE a.id = h.object_id
        COLUMNS (b.id AS symbol_id, b.kind AS target_kind, e.relation AS relation)
    ) AS s
    WHERE s.target_kind = 'symbol' AND s.relation = 'MENTIONS'
)
SELECT s.root_id, s.symbol_id, m.message_id, m.file_version, m.excerpt
FROM symbols AS s
CROSS JOIN LATERAL GRAPH_TABLE (
    knowledge.graph MATCH (a:Object)<-[e:Link]-(b:Object)
    WHERE a.id = s.symbol_id
    COLUMNS (b.id AS message_key, e.relation AS relation)
) AS g
JOIN knowledge.current_objects AS m ON m.object_id = g.message_key
WHERE g.relation = 'MENTIONS' AND m.kind = 'message'
ORDER BY s.root_id, s.symbol_id, m.message_id
