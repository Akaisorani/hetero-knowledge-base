WITH review AS (
    SELECT object_id, source_id, author_id, message_id
    FROM knowledge.messages
    WHERE provider = 'fixture-im' AND tenant_id = 'demo-team' AND account_id = 'reader-a'
      AND raw_conversation_id = 'group-17' AND message_id = '102'
)
SELECT m.message_id, m.author_id, g.relation, g.proof_id,
       target.object_id, target.message_id AS target_message_id, target.path, target.file_version
FROM review AS m
CROSS JOIN LATERAL GRAPH_TABLE (
    knowledge.graph MATCH (a:Object)-[e:Link]->(b:Object)
    WHERE a.id = m.object_id
    COLUMNS (b.id AS target_id, e.relation AS relation, e.evidence AS proof_id)
) AS g
JOIN knowledge.current_objects AS target ON target.object_id = g.target_id
WHERE target.source_id = m.source_id AND g.relation IN ('HAS_ATTACHMENT','REPLIES_TO','IN_THREAD')
ORDER BY g.relation
