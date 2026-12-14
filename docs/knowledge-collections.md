# 分片、Office、记忆图与联邦查询

## 主题和事实

`kb search --retrieval-mode prepared` 能取出独立可定位的正文段落和相邻聊天消息。主题片段保留每段引文的对象 ID、文件版本及 UTF-8 字节区间。主题片段从已授权来源的当前对象构建。对既有工作区运行 `kb repair --data-dir WORKSPACE` 可重建派生检索索引。

事实提取仍通过经过核对的原文短引句发布。SQLite 按实体名首词、关系端点缩小候选，再检查连续全名、来源权限和引用原文。启用图扩展后，Prepared 可以按查询相关度和关系置信度寻找至多双跳的原文路径。已发布事实会随同一个证据版本继承。旧事实库可以直接读，后续发布、生成新代或修复时会补建索引。 [关系权重](adaptive-retrieval-graph.md)

## 大库扫描

Windows 桌面可在「数据源 → 添加目录」勾选「分批建索引」。桌面按文件数量和预计抽取量分批，支持后台继续、重启续扫和知识检索归并。以下固定散列分片命令仍适用于独立 CLI 集合。[桌面容量与检查点](workspace-scale.md)

```powershell
kb scan-shards .local/collection ./fixtures/feature-trace 32 .local/models/multilingual-e5-small --steps 4
kb scan-shards .local/collection ./fixtures/feature-trace 32 .local/models/multilingual-e5-small
kb federate .local/collection search "项目上线验收" prepared
```

首次扫描冻结文件清单，按相对路径散列分到 2 至 256 个独立工作区。已发布分片立即可查。中断后，原命令继续处理第一个未确认的分片。一个分片内部仍使用常规扫描和索引预算。文件内容读取过程继续使用原路径，并执行引用核验。源目录由用户保留，集合目录需在源目录之外。

完成后加 `--refresh` 重新枚举并增量维护分片。清单中的路径在扫描前消失时，也可用 `--refresh` 开新一轮。跨分片移动可能产生新的对象 ID。分片之间的图边、跨分片原子快照和分片内恢复仍待实现。初次大批量使用前，按实际文件大小选择分片数量。超过单片上限时，可选另一目录以更多分片重新建立集合。

## Office 和 PDF OCR

DOCX 提取正文和表格的段落文本，引文保留提取文本的行号。PPTX 按演示文稿的实际放映顺序提取幻灯片文本，并保留幻灯片序号。单文件采用 32 MiB 容器预算。旧式 Office、嵌入文件、演讲者备注、版面坐标属于后续范围。

扫描 PDF 的 OCR 当前通过本机 [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) 启用。为运行扫描的进程提供两个环境变量：

```powershell
$env:KB_OCR_TESSERACT = (Get-Command tesseract -ErrorAction Stop).Source
$env:KB_OCR_LANG = 'chi_sim+eng'
kb ingest --root ./pdf-sources --data-dir .local/workspace
```

必须先安装所选语言包并将 Tesseract 加入 PATH。把示例中的 PDF 来源目录换成已授权的目录。每份 PDF 最多试识别前 32 个无文本页，每页有独立的像素、输出和执行时间预算。OCR 引用保留页码，`offset_basis` 为 `tesseract-page-utf8-v1`。出现进程错误时当前扫描停止发布，可修复语言包或路径后重试。

## 原生记忆图

仅向允许记忆和 SQL 的会话提供 `knowledge.memory_graph`。LadybugDB 在会话级临时工作区中建立当前可见的记忆节点和 `CITES` 边，引用目标也必须通过原始来源的权限和版本核验。引用了同一对象版本的可见记忆之间可生成 `SHARES_EVIDENCE` 边。查询结果确认会话权限和记忆版本后返回。可从 `knowledge.memories` 出发，经过记忆图到证据，再用证据 ID 参数化驱动 `knowledge.graph`。

```sql
SELECT g.object_id, g.relation
FROM GRAPH_TABLE (
  knowledge.memory_graph MATCH (a:Object)-[e:Link]->(b:Object)
  WHERE a.id=$1 COLUMNS (b.id AS object_id, e.relation AS relation)
) AS g
```

绑定 `$1` 为当前的 `memory:<id>`。继续用 `knowledge.memory_evidence` 取证据版本，并调用 `get_evidence` 回读。

## 二进制同步和联邦查询

使用现有 `kb-agent-bridge push` 和 `put` 清单项即可推送 PDF、DOCX、PPTX。需要已配对设备，以及该设备的写权限和对应来源授权。用相同清单、预期版本、幂等键和文件内容重试会续传。当前每个二进制文件上限 32 MiB，单个已发布来源的二进制内容上限 128 MiB。未完成的分块不参与检索。配置原生索引后，已发布的二进制可以按正常文件方式解析和建立索引。

联邦查询入口接受集合目录或显式叶子清单，路径相对清单解析。远端叶子使用现有绑定凭据和只读查询接口，由远端执行它自己的授权检查。

```json
[
  {"id":"local", "workspace":"workspace"},
  {"id":"linux", "credential":"linux.credential"}
]
```

```powershell
kb federate .local/libraries.json search "项目上线验收" prepared
kb federate .local/libraries.json sql "SELECT count(*) FROM knowledge.current_objects"
kb federate .local/libraries.json evidence linux OBJECT_ID VERSION
```

搜索按各库的排名归并，返回叶子 ID、代际及可回读的原引用。SQL 返回每个叶子的独立结果和错误。叶子只接收直接查询，无配置嵌套或递归转发入口。跨库 JOIN、服务端树形转发和跨库一致性快照留待下一阶段。

## 本轮验收

- 2,400 份合成文件分成 8 片。先完成 3 片，再续跑余下 5 片。联邦 SQL 汇总到全部 2,400 个正文对象。另验证来源内容哈希、分片刷新和失联叶子的部分结果。[集合测试](../scripts/verify-knowledge-collection.py)
- 通过两个独立配对凭据在本机回环环境验证二进制分块、乱序拒绝、重传、不可见的暂存、幂等发布和原文回读。Office 样本确认 Word 正文与 PowerPoint 的实际幻灯片顺序。[设备测试](../crates/agent-bridge/tests/remote_host.py)
- 验证记忆图命中、跨项目访问隔离、无记忆权限的拒绝、过期原文失效和备份恢复。[记忆测试](../crates/agent-bridge/tests/memory_lifecycle.py)
- 用纯图片 PDF 确认识别器收到保留字形的图像，使用测试识别器验证了输出索引、页码和回读。实际 Tesseract 识别质量留待安装可用环境后验证。
- Rust 默认测试通过 49 项，另通过本地 E5 与独立 SQLite 插件两个环境测试。Clippy 和格式检查通过。PostgreSQL 实例验收沿用单独环境。
