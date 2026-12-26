# PostgreSQL 域 NOT NULL 创建成功，读取约束定义却报错

**版本**　[17.2 约束反向生成](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/ruleutils.c#L2173-L2563) → [17 分支修复 6e79358](https://github.com/postgres/postgres/commit/6e793582bc663fb7652834170be8902b982b7bcb)，收录于 [17.3](https://www.postgresql.org/docs/release/17.3/)。

**症状**　执行 `ALTER DOMAIN ticket_id ADD CONSTRAINT ticket_required NOT NULL` 成功。迁移工具随后调用 `pg_get_constraintdef(oid)` 时出现 `XX000` 和 `invalid constraint type "n"`。

**定位**　`AlterDomainAddConstraint` 调用 [domainAddNotNullConstraint](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/commands/typecmds.c#L3665-L3734)，把域 OID 和 `CONSTRAINT_NOTNULL` 写入 `pg_constraint`。先单查目录，确认 `contypid` 指向目标域、`conrelid=0`、`contype='n'`。记录存在，但 `ruleutils.c` 的 `pg_get_constraintdef_worker` 缺少这一分支，落入未知类型错误。

**判别与评审**　只补输出 `NOT NULL` 的分支，避免把域约束当作表列或读取 CHECK 的 `conbin`。比较直接建域、SET NOT NULL 和命名约束三条写入路径。原有 CHECK 应可读，NULL 转入非空域仍应被拒绝，删除限制后该记录应消失。

**证据范围**　[差分实测](../measurements/pg-blind.json) 中 `pg2/named` 的候选和上游文件对照均在普通与美化输出两种调用下得到 `NOT NULL`。仅验证 17.2 基础构建中的数据库行为，未跑迁移工具完整导出导入。
