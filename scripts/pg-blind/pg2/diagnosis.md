# pg2　域上 NOT NULL 的约束反向生成

## 结论与证据

DDL 能生成合法的域非空约束。查询约束定义时缺少相同类型的输出分支。

- backend/tcop/utility.c 1365 行把 ALTER DOMAIN ADD CONSTRAINT 转给 AlterDomainAddConstraint。backend/commands/typecmds.c 2933 行接受 CONSTR_NOTNULL，3004–3020 行调用 domainAddNotNullConstraint，校验现有值并设置 typnotnull。
- 同文件 3668–3734 行构造 pg_constraint，传入 CONSTRAINT_NOTNULL、domainOid，而关系和索引均是 InvalidOid，没有 CHECK 表达式。include/catalog/pg_constraint.h 186 行将此类型定义为字符 n。创建域时直接声明非空、已有域 SET NOT NULL 也使用相同写入函数。
- backend/utils/adt/ruleutils.c 2134、2152 行两个 SQL 入口汇入 pg_get_constraintdef_worker。其 2173 行后按 OID 找到记录并读取 contype，2242 行附近开始分派。现有分支没有 CONSTRAINT_NOTNULL，最终在 2547 行附近抛出 invalid constraint type "n"。失败在读取后生成文本阶段，没有证据表明建域失败或约束丢失。

排查竞争解释时，先只查 conname、contype、conrelid、contypid 验证属于目标域。若 OID 不存在，SQL 入口使用 missing_ok，会返回 NULL。若是重复名称或现有 NULL 值，失败应先发生在 DDL。把它当 CHECK 读取 conbin 会错误假设有表达式，把它当表级列约束会错误读取 conkey。

## 最小变更与边界

只给反向生成的 switch 增加 CONSTRAINT_NOTNULL，输出 NOT NULL 后沿用通用属性尾部和清理。名称与 ALTER DOMAIN 前缀仍由 fullCommand 分支控制，SQL 入口只返回约束定义，不附带名称。其他约束类型和未知类型错误保持原样。当前修前树非空类型的写入点在域上。如果后续版本增加关系级非空约束，须独立考虑列名，不能无条件套用到该版本。

## 回归建议

1. 原样例先查目录，预期 ticket_required 对应 n 与域 OID、conrelid 为 0。分别执行 pg_get_constraintdef(oid)、pg_get_constraintdef(oid,true)，均应精确为 NOT NULL。
2. 同时测建域时直接定义 NOT NULL 与 ALTER DOMAIN SET NOT NULL。对同一域加入 CHECK (VALUE > 0)，验证分别输出 NOT NULL 和原 CHECK。单独验证 NULL 转为非空域失败，正整数成功。
3. DROP NOT NULL 或按名称删除后重新查目录，确认 n 行消失，旧 OID 返回 NULL。用定义文本在临时副本域上重新加入约束，比对语义。以上为执行前断言。

## HKB 实测

仅复制 5 个修前 .c 和 .h 输入，E5 small，top-k 与 limit 均为 8，hops 为 0。查询 ALTER DOMAIN ADD CONSTRAINT NOT NULL pg_get_constraintdef 的 lexical 和 hybrid 首条均到达 ruleutils.c 2119–2140。hybrid 第三条直接到达 typecmds.c 3664–3734 的写入，lexical 第二条给出 AlterDomainAddConstraint 的注释。domain not null constraint definition 的 lexical 首条和 hybrid 第二条命中写入函数。pg_get_constraintdef_worker CONSTRAINT_NOTNULL 两者首条均是类型宏，随后只命中声明或签名等片段。检索有助于连接写入与读取，确认缺少分支仍需顺着完整 switch 审核。