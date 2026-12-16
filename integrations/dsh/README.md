# HeteroKB for DeepSeek Harness

On Windows, finish the first index and open Plugin setup → DeepSeek Harness to locate the local plugin archive. The installer carries the bridge, and the desktop enables the local connection after the first index. In DSH Desktop, open Plugins and add the archive. [Windows quickstart](../../docs/get-started-windows.md#接入-deepseek-harness-桌面端)

For a separately configured profile, set `HETEROKB_BRIDGE` to the absolute path to `kb-agent-bridge`. Set `HETEROKB_PROFILE` to a read-only local connection file, or set `HETEROKB_CREDENTIAL` to an existing paired-device file. Keep the model configured in DeepSeek Harness. Normal searches return evidence for the host to interpret. The desktop option to automatically generate an answer has no effect on plugin searches.

Install the release archive using `dsh plugin --profile <name> add <absolute-path-to-dsh-heterokb.tgz>`. For a local checkout, pass the path to this directory instead. Use the same application profile for installation and startup, such as `headless` or `web`. The plugin adds an MCP entry named `heterokb`. Remove with `dsh plugin --profile <name> remove dsh-heterokb`.

Automatic recall is opt-in. Set `HETEROKB_DSH_MEMORY_MAP` to the absolute path of a JSON file such as `{"<PROJECT_ABSOLUTE_PATH>":"engine-project"}`. Replace the placeholder with the actual absolute project path. The value must match the connection's `scope_id`, and the connection must grant `allow_memory` and `allow_excerpts`. The bundle contributes recent memories as data to the next model request. It bounds the complete payload to 800 UTF-8 bytes and at most three records. A profile with no matching repository contributes no memory. Host session logs can retain admitted excerpts. Use the MCP write tool after the user explicitly asks to save, edit or withdraw a memory. Removing the map or bundle disables automatic recall.

The supported Harness version is declared in the package. Confirm the profile composition with `dsh --profile <name> --dump-config`. Check tool discovery from a running session, and keep the knowledge-base profile separate from the model configuration.

Automatic capture can be enabled on a private local connection with `auto_capture_root` and write and memory grants. The plugin records eligible user preferences and completed test results from DSH session events. [Setup and behavior](../../docs/automatic-agent-memory.md)


## Retrieval feedback

When a KB search materially affected the task and the writable report_retrieval_feedback tool is available, give one outcome per decisive item after verification. Use the original KB query and a stable opaque task_id across retries. Check get_evidence for object_id and file_version. Use helpful for verified support, irrelevant for a confirmed mismatch, missed for a verified item found by a different search, or unresolved without an ID if no evidence surfaced. Never send transcripts, secrets or guesses. Skip if read-only or the user opts out. This is a host instruction, not a transcript collector. Older bridges and read-only connections can still search.
