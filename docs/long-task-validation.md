# 复杂查询与长期任务验收

本轮沿用[公开数据改编实验](modal-public-validation.md)的隔离库、开发版程序、multilingual-e5-small 和 PostgreSQL 17.12。本轮没有调用外部大模型。测试中的 Agent 行为由脚本驱动，实际连接 MCP 并校验结果。

## 一、让实际执行修正估价

本机 `kb ask`、`kb sql --mode costed` 和有写权限的本地全库 MCP SQL 使用执行反馈。远端受限查询、记忆视图保留原有授权路径。只在带知识库标记的目录启用。用 `KB_SQL_LEARNING=off` 关闭。

- 依据程序版本、库路径、SQL、参数、物理计划和估计统计生成 SHA-256 指纹。SQLite 仅保存指纹、成功执行耗时、最终行数、关系算子累计耗时、进程内复用标记和时间。不会保存明文 SQL、参数和结果。指纹仍应按本地敏感数据管理。
- 同一进程首次使用和再次使用分别统计。这个标记不代表操作系统实际缓存命中。每个候选取最近九次样本，至少三次才校准，以中位数为准，限制偏离先验的幅度。进入实测比较后需要 15% 优势才能切到备用计划，并沿用传输量、结果列和授权限制。无统计的外部源不额外试算。
- 只执行被选中的计划。预览、失败、超时不写样本。锁冲突或不可写时回退。历史保存在 plan-feedback.sqlite3，最多 4096 条，七天后不参与决策，下次成功写入时清理。当前只有总执行时间参与校准，行数及关系边界耗时用于诊断，还没有直接测量网络 RTT。

[验证程序](../scripts/verify-task-planning.py)用 50 个种子、三跳最短路、去重和分组运行 12 个独立查询进程。结果与关闭反馈时逐行一致。原计划初估 40.64 ms，最后一次预测 71.83 ms，此轮实际执行中位数 72.14 ms。前三次采用全局候选，其后三次采用另一批量方案，最后六次回到全局候选。变更筛选参数后命中历史为零。该样本支持修正估价，未证明查询普遍加速。选用备用候选时，报告的总耗时现在也包含第一份计划的生成时间。

## 二、跨会话接续与策略迁移

把复杂任务拆成可以用证据复核的里程碑。例如排查一个线上回归时，先用业务编号找到范围，再查实现和决策，最后核对验收证据。让宿主在每个里程碑完成后保存以下信息。

```json
{
  "task_id": "ops-102",
  "family": "release-readiness",
  "expected_revision": 0,
  "route": "sql",
  "summary": "已定位关联的设计与测试记录",
  "next": "复核测试记录是否覆盖新版本",
  "state": "active",
  "evidence": [{"object_id": "replace-with-current-id", "file_version": 1}]
}
```

- `save_task_step` 写入一条记录，使用真实的版本化引用。下一步带上返回的 revision。结束时选 success 或 failed。写入冲突后重新读取，避免覆盖并发更新。只记录简短的工作摘要，不保存凭据、会话实录或推理过程。
- `list_active_tasks` 找回当前身份和授权范围下的未完成任务 ID。用 `resume_task` 传入 task_id 和 family，重新核验每条依赖。返回可验证的连续前缀。出现 recheck 时先检查原文或授权是否已恢复，确认需要重做时用 replace_from 指定 resume_at，替换失效步骤及其下游。临时读失败同样会暂停复用。
- 同一 family 最近六个已结束任务中，90 天内两个不同成功任务的步骤路线相同且引用仍有效，才建议复用路线。最近的失败构成分界。新任务只获得有序路线，不能继承前次结论。成功状态由宿主报告，系统校验引用存在及版本，仍需宿主判断内容是否支持结论。
- `forget_task` 在用户明确要求后按任务 ID 和当前版本删除个人记录。保存与删除要求可写，读取要求启用记忆和原文访问。按库、身份、项目范围与来源授权隔离。授权变化后有可能只能在原范围恢复。任务记录在当前库 task-progress.sqlite3，摘要为本地明文。每个范围最多 128 个进行中任务和 200 个已结束任务，每任务最多 32 步，每步 1 至 4 份引用。更长工作可分成多个相关任务。
- 已更新仓库中的宿主指引和 DSH 提示。宿主需要实际调用这些工具。安装了旧插件的会话不会自动更新。当前没有后台自主执行整个项目的调度器。

[跨进程恢复测试](../crates/agent-bridge/tests/long_task.py)通过 18 步任务、丢失 ID 后找回、并发旧版本拒绝、换身份与项目、只读拒绝、失败阻断、删除记录、原文更新后从第二步恢复。每次调用新建一个 MCP 进程。

[任务迁移测试](../crates/agent-bridge/tests/task_transfer.py)先完成 OPS-100 和 OPS-101，再让两个新工单使用建议路线 sql → prepared → verify。四个工单均找到了各自的实现、验收与决策材料，核对了编号、延迟值及团队。这是同类任务的功能验证，尚未量化宿主自主采用率和节省的 token。

## 三、多模证据定位

准备索引时记录有限数量的业务键和原文段落字节位置。支持工单号、部分带 _id 的键值、媒体文件名线索和“字段 = 值”形式的表格行导出。图扩展开启时可跨文件按业务键找相关证据。键只是检索线索，重名、同号或不相干项目仍需核实。超过 16 个对象的高频键不展开。表格行与同文件引用段落在零跳也可关联。旧索引没有相关表时降级，重新发布索引后生效。

使用 `search_knowledge` 时选择 `retrieval_mode=prepared`、`compile_context=true`，跨文件时再选 `graph=true`。受管上下文保留高相关直接结果，再给关联证据最多两个位置，总量仍受 10 条和 4800 字节限制。有效决策与工程材料已有优先规则。每份补充摘录保留对象、版本和字节范围。多模 SQL 示例见下，当前 evidence_key 列为对象的第一个匹配键，内部检索最多使用四个。location_json 表示图像区域、镜头、字幕或语音时间范围。旧的 SELECT * 会多出五列，固定格式调用者应显式列出字段。

```sql
SELECT object_id, file_version, filename, modality, location_json,
       start_offset, end_offset
FROM knowledge.current_objects
WHERE evidence_key = 'alpha-42'
ORDER BY filename, start_offset
```

[HybridQA 验收](../scripts/verify-evidence-units.py)使用原始问题，取前五个引用，每个最多 480 字符，要求属于问题对应表且包含答案字符串。与上一轮改写问题的 Top-3 混合检索口径不同。答案出现不等同于逻辑支持。

| 版本 | 索引对象 | 前三条直接命中 | 前五条编译上下文命中 |
|---|---:|---:|---:|
| 原始索引 | 1562 | 14/32 | 14/32 |
| 独立切分段落的试验版 | 3312 | 10/32 | 未采用 |
| 保留原片段、按段定位 | 1562 | 14/32 | 21/32 |

最终方案新增七题，无原命中丢失。逐项核对候选摘录与原文字节。预热与首轮合计的单次查询时间中位数 74.41 → 87.63 ms，代价增加约 13 ms。索引 generation 目录为 9,157,343 → 9,550,494 字节，增加约 4.3%。还需针对缺失网页、实体别名、分散数值计算等任务继续改进。

[跨模态测试](../scripts/verify-shared-evidence.py)生成 PNG、MP4、字幕、表格和文档，以工单号连接五种证据，核对无关键排除、图片被替换后 SQL 与关联结果均不再返回旧版本。另用原有媒体脚本验证解码、帧和分块回读、上传开关及旧证据拒绝。没有用真实会议录音或在线视觉模型做本轮效果评估。

## 复测入口

基于上轮的隔离实验目录 LAB，保留原 pages-index，在本轮程序上将相同 pages 目录重新导入 pages-units。用本地 E5 与 FFmpeg。以下示例在仓库根目录运行，按实际位置设置变量。

```powershell
$kb = 'target/debug/kb.exe'
$bridge = 'target/debug/kb-agent-bridge.exe'
& $kb ingest --root "$lab/pages" --extensions txt --data-dir "$lab/pages-units" --model-dir $model
python scripts/verify-task-planning.py $kb $lab
python scripts/verify-evidence-units.py $kb $lab
python scripts/verify-shared-evidence.py $kb $ffmpeg
python crates/agent-bridge/tests/long_task.py $bridge $kb
python crates/agent-bridge/tests/task_transfer.py $bridge $kb
```

本轮通过 48 项核心测试（含本地 E5）、10 项联邦与统一 SQL 集成测试、2 项桥接单测和上述专项验证。桌面常驻六条 SQL 回放预热后中位数 174.26 ms，不含在线生成。该结果用于回归核对，不与上轮微小差异作速度结论。
