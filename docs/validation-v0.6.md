# V0.6 知识摄取、构建与维护

后续版本对 `knowledge.relations` 增加来源过滤和按有效文件计数的计划。离线对照验证了 704 条已发布关系中同一来源的 56 条有效引文，并比较进程读取量与耗时。[事实表下推实测](validation-fact-pushdown.md)

桌面「索引管理」和 CLI 现在共用三个角色。模型选择工具，执行器按工作区、来源和文件类型运行。默认先生成计划。桌面对已显示的计划执行时会核对操作名，模型选择发生变化时提示重新规划。

| 角色 | 操作 | 结果 |
|---|---|---|
| 摄取 | 预览来源、扫描并索引 | 预览按实际扫描规则统计选中的文件、字节和扩展名。执行后返回新增、更新、移动、删除与发布代际。 |
| 构建 | 提取实体与关系、修复索引、重建向量 | 提取计划显示本次对象数与节选字节数。运行提取时，用户显式授权将所选已登记来源的节选送至配置的模型。 |
| 维护 | 状态、增量重扫、修复 | 规划可用当前及待修复的代际。定时维护间隔可选 1、5、15 或 60 分钟，在桌面应用打开期间生效。已有自动扫描设置继续使用本地扫描。 |

## 桌面复验

1. 在「索引管理」选择工作区及来源，保存设置。在「索引 Agent」选择「摄取」，输入“导入所选来源”，先生成任务计划，再执行。
2. 切换到「构建」，输入“提取所选来源中有原文证据的实体与关系”，生成任务计划。核对来源、模型和节选范围，勾选本次节选授权并执行。
3. 在「实体与关系」展开记录查看引句、位置和文件版本。也可切换到「统一 SQL」，选择「使用我的工作区」并执行下方 SQL。只生成 SQL 计划即可看到 `KnowledgeFactScanExec`。
4. 要周期性检查来源，在目录设置启用定时维护，选本地扫描或维护 Agent，再保存。维护 Agent 使用配置的 LLM 做工具选择。应用已有任务运行时本轮顺延。

## CLI 复验

以下 PowerShell 示例使用一个已登记的来源。首次扫描可用 `kb ingest` 或桌面摄取。将两个路径换为自己的索引工作区与来源目录。

```powershell
$workspace = '.local/kb-demo/workspace'
$source = 'fixtures/feature-trace'
$build = @('index-agent','--role','build','--data-dir',$workspace,'--root',$source,'--instruction','提取有引文的实体与关系')
.\target\debug\kb.exe @build --mode plan
.\target\debug\kb.exe @build --mode run --expect-action extract_facts --share-excerpts yes
.\target\debug\kb.exe facts --data-dir $workspace
```

提取每次选择最多 16 个待处理对象，节选合计最多 32 KiB。每个模型请求最多包含两个对象，响应通过校验后按批事务提交。`remaining` 表示这次选取后尚待处理的对象数。失败或中断后再次运行，可从尚未完成的对象继续。已有对象即使未提取出任何候选，也会记录为本次版本已处理。

## 证据与查询

每个候选保存模型名称、模型给出的置信度、原文引句、引句在对象内的 UTF-8 字节范围、来源和文件版本。实体名称须出现在引句中。关系须引用同一对象内声明的两个实体，其引句须包含两个端点。关系语义及置信度由模型提出，可用保存的引文核对。

```sql
WITH names AS (
  SELECT DISTINCT entity_id, name FROM knowledge.entities
)
SELECT s.name AS subject_name, r.predicate, t.name AS target_name,
       r.quote, r.path, r.page, r.start_line, r.end_line, r.file_version
FROM knowledge.relations AS r
JOIN names AS s ON s.entity_id = r.subject_id
JOIN names AS t ON t.entity_id = r.target_id
ORDER BY subject_name, target_name
LIMIT 100
```

两张表按证据逐条返回候选。相同类别与名称的实体共用标识。关系或实体的 `evidence_id` 可关联 `knowledge.objects.object_id`，也可与向量召回的对象键关联。查询执行时读入该代际的事实快照，同一查询内各次事实扫描共享此快照。代际的数据保存在本地 SQLite，每代最多 100,000 条候选、32 MiB 序列化记录。

## 增量更新和修复

发布前重新核对代际、来源和文件内容。新代际继承证据位置、版本和对象文本一致的记录。来源文件修改或删除后，读取时会滤去旧证据。重扫与再次提取后可查询更新的内容。显式修复检测到事实库物理损坏时，会先将损坏文件保存在工作区的 `facts-recovery-g<代际>-<UUID>` 下，再发布可重新提取的代际。

桌面取消索引 Agent 会终止本次工作进程并等候它退出。已提交的提取批次可立即读取，未完成的索引代际可通过修复接续。在 CLI 使用 Ctrl-C 时，如果原生摄取、重建或修复写入已经开始，CLI 会等待本次写入完成后退出。

## 本机验收

- 使用已配置的 DeepSeek 接口和 `deepseek-flash` 读取一份新建的合成中文短文，实际返回 3 条实体候选、2 条关系候选。统一 SQL 通过两个端点 ID 查出“云杉索引使用星河目录”，通过证据 ID 关联到来源文件及版本 1。
- 使用回环模型测试两个来源的隔离、节选授权、无效引句、批次回滚及断点续做。核心回归覆盖过期代际、增量继承、原件变更和已损坏事实库的修复。
- 在 Windows 桌面与真实 CLI 的联调中，摄取预览选中 3 个合成文件。第二批提取期间取消后，可查看首批的 4 条实体和 2 条关系。再次执行仅提交剩余 1 个对象，最终得到 6 条实体和 3 条关系。随后增量维护各定位到 1 份新增、修改、删除和未变文件，代际 2 继承了未变文件的证据。另验证了定时维护 Agent 的执行与停用。
