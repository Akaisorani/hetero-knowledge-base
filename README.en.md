# Hetero Knowledge Base

[简体中文](README.md) · [Install from Microsoft Store](https://apps.microsoft.com/detail/9NRRD306XKD9) · [GitHub installers](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Windows quick start (Chinese)](docs/get-started-windows.md)

Hetero Knowledge Base is a local-first, multi-engine knowledge base for documents, code, and chat history. You and your agents can retrieve related records across sources and verify findings against the originals.

## Trace an answer to its sources

Ask why Atlas indexes files in batches and how it recovers after an interruption. Numbered citations take you to the design note and the recovery test.

![Search with inline citations, source excerpts and a relationship graph](docs/screenshots/search.png)

## Query more than one engine in SQL

The example reads user IDs from SQLite and finds shortest paths in LadybugDB. Select an operator in the plan to inspect how DataFusion passes parameters and batches work.

![An executed cross-engine query and its interactive plan with GraphApplyExec selected](docs/screenshots/query-plan.png)

Both screenshots show the Windows development build with synthetic data. The first uses a mock model to demonstrate citation navigation. The second shows an executed query plan.

## Features

The current source includes [ten editable workspace guides](docs/domain-guides.md) for domain vocabulary and evidence fields. [Project memory](docs/memory-organization.md) uses local E5 embeddings to shortlist older notes. Once a model is configured, curation is on by default and may send titles and excerpts from your private notes to that provider. You can turn it off per workspace in LLM settings.

- **Search with citations.** Index text, Markdown, code, PDFs, Office documents, and supported chat exports. Combine keyword, semantic, and graph retrieval and revisit files, pages, lines, or messages.
- **Multimodal SQL.** Combine relational filters, vector search, and graph traversal in one query. Inspect the interactive query plan in the desktop app.
- **Agent access and memory.** Connect DeepSeek Harness or ChatGPT desktop through local plugins, or connect Codex and Claude Code through MCP. Grant workspace-level permissions and save project memories with evidence.
- **Workspace management.** Add multiple source folders, index changes incrementally, inspect disk usage, and migrate or back up a workspace.

**GitHub 1.2.0** adds scoped projects, verified citation collections, reusable evidence review methods, revision checks, and spreadsheet and bibliography ingestion. The Windows storage panel can publish a dedicated workspace to private OSS or S3, monitor usage, switch snapshots and verify citations. Cloud credentials are optional. Teams can issue project-scoped credentials and co-edit handoff notes with versioned citations. See [team setup](docs/team-collaboration.md), [S3 / OSS shards and read-only cloud MCP](docs/object-storage.md), the [guide](docs/adaptive-projects.md) and [evaluation](docs/validation-v12.md) in Chinese.

The application also supports resumable indexing for large folders, image and audiovisual search, and optional LLM-assisted query planning and reranking. Check Microsoft Store for the Store version. [Multimodal search (Chinese)](docs/multimodal-retrieval.md) · [Media setup (Chinese)](docs/visual-evidence.md)

## Install and use on Windows

1. Install **Hetero Knowledge Base** from Microsoft Store, or choose the Windows x64 online or full offline installer from GitHub Releases.
2. Add a folder you already use for documents or code. Preview the files, then scan and index them. The online edition downloads the local E5 model when it first builds a semantic index and reuses the verified model on later runs.
3. Search for a topic and open a result's source. Use the query page to run SQL and inspect its execution plan.
4. To connect an agent, open Agent Integration and follow the steps for the host plugin or copy its remote MCP configuration. A remote Codex or Claude Code instance needs the server URL and a device credential.

The default workspace is under the current Windows user's AppData folder. Local search and SQL work without an LLM. Features configured to use a remote model may send authorized excerpts to that model. In development builds, desktop text searches request an answer by default when a model is configured and natural language queries are enabled. Turn this off in the workspace’s answer settings to keep ordinary searches local. A host plugin can use the host's existing model to process retrieved results.

## Build and learn more

- [Build on Windows](docs/windows-development.md) · [Deploy the CLI or service on Linux](docs/linux-deployment.md)
- [Agent integrations](docs/agent-integrations.md) · [Remote MCP](docs/streamable-http-mcp.md) · [Automatic project memory](docs/automatic-agent-memory.md)
- [Multimodal SQL reference](docs/multimodal-sql-agent.md) · [Architecture](docs/architecture.md) · [Documentation index](docs/README.md)
