# Hetero Knowledge Base

[简体中文](README.md) · [Install from Microsoft Store](https://apps.microsoft.com/detail/9NRRD306XKD9) · [GitHub installers](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Windows quick start (Chinese)](docs/get-started-windows.md)

Hetero Knowledge Base is a local-first, multi-engine knowledge base for documents, code, and chat history. You and your agents can retrieve related records across sources and verify findings against the originals.

In v1.8.0, open Library management → Knowledge center to manage members and storage. [Optional OSS archiving (Chinese)](docs/center-storage.md) uses the same center identity and search interface.

Full Windows and Linux packages include federation with read-only upstream sharing, offline replicas, hybrid search and cross-library evidence paths. [Deployment and verification (Chinese)](docs/federation.md)

## Trace an answer to its sources

Ask why Atlas indexes files in batches and how it recovers after an interruption. Numbered citations take you to the design note and the recovery test.

![Search with inline citations, source excerpts and a relationship graph](docs/screenshots/search.png)

## Query more than one engine in SQL

The example reads user IDs from SQLite and finds shortest paths in LadybugDB. Select an operator in the plan to inspect how DataFusion passes parameters and batches work.

![An executed cross-engine query and its interactive plan with GraphApplyExec selected](docs/screenshots/query-plan.png)

See the [v1.5.0 federated planner, aggregate summaries and source verification examples](docs/federated-cost-optimizer.md) (Chinese). [Graph, NL2SQL, automatic insights and event replay validation](docs/multimodal-planning-validation.md) (Chinese) [Adapted public workloads, retrieval feedback and incremental rollups (Chinese)](docs/modal-public-validation.md) [Long-running tasks, plan feedback and multimodal citations (Chinese)](docs/long-task-validation.md)

Both screenshots show the Windows development build with synthetic data. The first uses a mock model to demonstrate citation navigation. The second shows an executed query plan.

## Features

The current source includes [ten editable workspace guides](docs/domain-guides.md) for domain vocabulary and evidence fields. [Project memory](docs/memory-organization.md) uses local E5 embeddings to shortlist older notes. Once a model is configured, curation is on by default and may send titles and excerpts from your private notes to that provider. You can turn it off per workspace in LLM settings.

- **Search with citations.** Index text, Markdown, code, PDFs, Office documents, and supported chat exports. Combine keyword, semantic, and graph retrieval and revisit files, pages, lines, or messages.
- **Multimodal SQL.** Combine relational filters, vector search, and graph traversal in one query. Inspect the interactive query plan in the desktop app.
- **Agent access and memory.** Connect DeepSeek Harness or ChatGPT desktop through local plugins, or connect Codex and Claude Code through MCP. Grant workspace-level permissions and save project memories with evidence.
- **Workspace management.** Add multiple source folders, index changes incrementally, inspect disk usage, and migrate or back up a workspace.

**Tables and presentations.** Check [source totals and cell citations](docs/table-query.md) or inspect [slide text, charts and formulas](docs/slide-multimodal-index.md). Image recognition requires optional models. Check exact symbols against the original slide.

**Sharing and storage.** [Cross-device access](docs/remote-link.md) shares a whole library. Keep private files in a separate, unshared library. You can also publish a dedicated workspace to [S3 or OSS](docs/object-storage.md). The [earlier project collaboration guide](docs/team-collaboration.md) covers older versions.

The application also supports resumable indexing for large folders, image and audiovisual search, and optional LLM-assisted query planning and reranking. Check Microsoft Store for the Store version. [Multimodal search (Chinese)](docs/multimodal-retrieval.md) · [Media setup (Chinese)](docs/visual-evidence.md)

## Install and use on Windows

1. Install **Hetero Knowledge Base** from Microsoft Store, or choose the Windows x64 online or full offline installer from GitHub Releases.
2. The Windows online installer selects E5, vision and speech by default. E5 is required. Install or disable optional models later under **General**. Preview a folder and scan it. All supported types are included by default. Use the file type checklist in advanced scan settings to adjust the selection.
3. Folders take turns after each batch. Search as soon as a batch is published. Use **Choose libraries** to select the libraries to search. Inspect the graph and check the sources cited in a synthesized answer.
4. To switch languages, open **通用设置 → 界面语言 / Language** and select **English**. Metadata handling for large datasets applies per file. Text and code files can be up to 16 MiB. PDF, Office, CSV and TSV files can be up to 128 MiB. Code above 2 MiB is split as text with line numbers.

The default workspace is under the current Windows user's AppData folder. Local search and SQL work without an LLM. Features configured to use a remote model may send authorized excerpts to that model. Desktop text searches request an answer by default when a model is configured and natural language queries are enabled. Turn this off in the workspace’s answer settings to keep ordinary searches local. A host plugin can use the host's existing model to process retrieved results.

Starting with Windows desktop 1.7.1, install a trusted [model authentication plugin](docs/model-auth-plugins.md) from a ZIP in the plugin market. Verify the publisher and digest before installation. From 1.8.8, plugins are enabled by default across libraries. Select the plugin in LLM settings to sign in. You can switch back to your existing API key.

In v1.8.6, open the [managed connector workflow](docs/managed-connectors.md) under Data Sources to describe a website, JSON feed, chat event stream or Wiki. Review a sample before enabling it. For custom adapters, export a task for CodeAgent or explicitly run Codex or DSH locally. Review the resulting code and permissions before use.

## Downloads and updates

The [latest release](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) includes Windows x64 online and offline installers, full Linux x86_64 and aarch64 bundles and an Android APK. Standalone Windows builds from 1.5.0 onward support General settings → App updates. For older builds, install the current release manually once. Store installations update through Microsoft Store.

Extract Linux into a dedicated directory and run `./kb update`, or `./kb-link update` for the client alone. Android updates are under Settings. Automatic mode tries sas207 first and falls back to GitHub Releases. [Update instructions in Chinese](docs/updates.md)

## Connect devices and configure agents

For CodeAgent install [codeagent-heterokb.zip](https://github.com/Akaisorani/hetero-knowledge-base/releases/download/v1.8.10/codeagent-heterokb.zip) and select libraries with `/heterokb:hkb-settings`. CodeAgent, Codex, Claude and DSH can look up project decisions, documents and test evidence without a slash command. The host model decides when to search. You can limit a lookup to one library or ask to skip it.

These steps apply to [GitHub v1.8.10](https://github.com/Akaisorani/hetero-knowledge-base/releases/tag/v1.8.10). The Store version can differ.

1. **On the host**, open **Device sharing → Share local libraries**, choose libraries, and select **Share and create code**. Keep the app running. Share the invitation privately. Sharing includes entire libraries. Keep sensitive files in a separate unshared library.
2. **On another computer**, choose **Device sharing → Join server**. Paste the invitation, select libraries and create a username. Keep the one-time display of your identity key safe. Choose **Use existing identity** on later devices. Select **Search → Choose libraries** to search across devices.
3. **Agent only** works without the desktop app. In DSH, remove earlier versions, add `dsh-heterokb-1.3.6-windows-x64.tgz`, restart, then go to **Settings → 知识库** and select English. For Codex or Claude Code, extract the matching `heterokb-agent` archive into a permanent folder. Run the following there. Replace codex with claude for Claude Code. Use `.\kb-link.exe` on Windows. Add `--terminal` to the second command on headless Linux. Linux needs Python 3 and cryptography.

```sh
./kb-link install --agent codex
./kb-link configure --agent codex
```

Each host has separate search and memory settings. Desktop connections are available without rejoining. Try “Search only my authorized Engineering library in hybrid mode with up to 8 results.” **Join codes remain valid until replaced and cover all shared libraries.** Replacing a code leaves existing devices connected. Revoke their grants separately. Keep invitation codes and identity keys out of chats. [Connection and gateway guide (Chinese)](docs/remote-link.md)

## Build and learn more

- [Build on Windows](docs/windows-development.md) · [Deploy the CLI or service on Linux](docs/linux-deployment.md)
- [Agent integrations](docs/agent-integrations.md) · [Remote MCP](docs/streamable-http-mcp.md) · [Automatic project memory](docs/automatic-agent-memory.md)
- [Multimodal SQL reference](docs/multimodal-sql-agent.md) · [Architecture](docs/architecture.md) · [Documentation index](docs/README.md)
