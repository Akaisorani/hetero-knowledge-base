一次 schema 迁移中，管理工具读约束定义时出错，DDL 单独执行能成功。简化输入如下。分析故障如何从 DDL 落到后续工具调用，给出最小候选补丁并设计正反向验证。
CREATE DOMAIN ticket_id AS integer;
ALTER DOMAIN ticket_id ADD CONSTRAINT ticket_required NOT NULL;
SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE contypid='ticket_id'::regtype;
