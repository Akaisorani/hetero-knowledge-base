"use strict";

const { spawn, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

// Use the same isolated interpreter for MCP, hooks and terminal setup. The
// zipapp's shebang is only consulted when executing it directly.
const probe = `
import sys
if sys.version_info < (3, 8):
    sys.exit("Python %s.%s < 3.8" % sys.version_info[:2])
import sqlite3, ssl
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
`;

// Separate hooks run in separate Node processes. Reuse a recent successful
// probe only while the interpreter and all earlier candidates are unchanged.
// Cache a fingerprint, never a command that could be executed from disk.
function probeCache(home, ordered) {
  const {createHash} = require("node:crypto");
  const file = path.join(home, ".cache", "heterokb", "codeagent-python");
  const hash = createHash("sha256").update(probe);
  let previous;
  try {
    const stat = fs.lstatSync(file);
    const age = Date.now() - stat.mtimeMs;
    // A newly written file can be slightly ahead of the process clock.
    if (stat.isFile() && stat.size === 64 && age >= -1000 && age < 300000) previous = fs.readFileSync(file, "utf8");
  } catch {}
  const fingerprints = new Map();
  for (const exe of ordered) {
    let identity;
    try {
      const {dev, ino, size, mtimeMs} = fs.statSync(exe);
      identity = [dev, ino, size, mtimeMs];
    } catch {}
    hash.update(JSON.stringify([exe,identity]));
    const fingerprint = hash.copy().digest("hex");
    if (previous === fingerprint) return { hit: exe };
    fingerprints.set(exe, fingerprint);
  }
  return {
    save(exe) {
      const tmp = file + "." + process.pid;
      try {
        fs.mkdirSync(path.dirname(file), {recursive:true, mode:0o700});
        fs.writeFileSync(tmp, fingerprints.get(exe), {flag:"wx", mode:0o600});
        try { fs.renameSync(tmp,file); } catch { fs.unlinkSync(tmp); }
      } catch {} // Read-only home. Fall back to normal discovery.
    },
  };
}

function linuxPython(env = process.env, runProbe = spawnSync, capture = false) {
  const explicit = env.HETEROKB_PYTHON;
  if (explicit && !path.isAbsolute(explicit)) {
    throw new Error("HETEROKB_PYTHON must be an absolute path to a Python executable.");
  }
  const home = env.HOME || os.homedir();
  const dirs = [
    ...[env.VIRTUAL_ENV, env.CONDA_PREFIX].filter(Boolean).map(p => path.join(p, "bin")),
    ...(env.PATH || "").split(path.delimiter),
    ...["anaconda3", "miniconda3", "miniforge3"].map(p => path.join(home, p, "bin")),
    "/usr/local/bin", "/usr/bin",
  ];
  const candidates = explicit ? [explicit] : dirs.filter(p => path.isAbsolute(p)).map(p => path.join(p, "python3"));
  const ordered = [...new Set(candidates)];
  const cache = capture && path.isAbsolute(home) ? probeCache(home, ordered) : null;
  if (cache?.hit) return cache.hit;
  const errors = [];
  for (const exe of ordered) {
    const result = runProbe(exe, ["-I", "-c", probe], { encoding: "utf8", timeout: 4000 });
    if (result.status === 0) {
      cache?.save(exe);
      return exe;
    }
    if (!explicit && result.error?.code === "ENOENT") continue;
    const reason = result.error?.code || result.stderr?.trim().split("\n").pop() || "probe failed";
    errors.push(`${exe}: ${reason}`);
  }
  throw new Error(["No usable Python 3.8+ with sqlite3, ssl and cryptography in isolated mode.",
    ...errors, "Set HETEROKB_PYTHON to an absolute executable path before starting CodeAgent."].join("\n"));
}

function launcher(platform, arch, capture = false, option) {
  const terminal = option === "--configure";
  const args = [terminal ? "configure" : capture ? "capture" : "mcp", "--agent", "codeagent"];
  if (terminal) args.push("--terminal");
  if (platform === "win32" && arch === "x64") {
    return [path.join(__dirname, "windows", "kb-link.exe"), ...args];
  }
  if (platform === "linux" && ["x64", "arm64"].includes(arch)) {
    return [linuxPython(process.env, spawnSync, capture), "-I", path.join(__dirname, "linux", "kb-link"), ...args];
  }
  throw new Error(`HeteroKB does not support ${platform}/${arch}`);
}

function check(command, args) {
  const input = [
    { id: 1, method: "initialize", params: { protocolVersion: "2025-03-26", capabilities: {},
      clientInfo: { name: "heterokb-check", version: "1" } } },
    { method: "notifications/initialized" },
    { id: 2, method: "tools/list", params: {} },
  ].map(msg => JSON.stringify({ jsonrpc: "2.0", ...msg }) + "\n").join("");
  console.log("HeteroKB launcher:", command);
  const result = spawnSync(command, args, { input, timeout: 30000, encoding: "utf8", windowsHide: true });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(result.stderr.trim() || "MCP process exited early");
  const replies = result.stdout.trim().split("\n").map(line => JSON.parse(line));
  const tools = replies.find(r => r.id === 2)?.result?.tools || [];
  if (!replies.find(r => r.id === 1)?.result?.protocolVersion ||
      !["open_settings", "list_libraries", "search_knowledge"].every(name => tools.some(t => t.name === name))) {
    throw new Error("MCP initialization or tool discovery failed");
  }
  console.log("MCP OK: open_settings, list_libraries, search_knowledge");
}

function run(capture, option, input) {
  let command, args;
  try {
    if (capture) {
      // No explicit grant is possible before the first kb-link configuration.
      const base = process.env.LOCALAPPDATA ?? path.join(process.env.HOME || os.homedir(), ".local", "share");
      if (!fs.existsSync(path.join(base, "com.heterokb.desktop", "knowledge-links.bin"))) return;
    }
    [command, ...args] = launcher(process.platform, process.arch, capture, option);
    if (option === "--check") return check(command, args);
  } catch (error) {
    if (!capture) {
      console.error("HeteroKB failed to start:", error.message);
      process.exitCode = 1;
    }
    return;
  }
  // Inherit the MCP pipes directly. Only kb-link writes protocol messages to stdout.
  const child = spawn(command, args, { stdio: capture ? ["pipe", "ignore", "ignore"] : "inherit", windowsHide: true });
  if (capture) {
    child.stdin.on("error", () => {});
    child.stdin.end(input);
  }
  for (const signal of ["SIGTERM", "SIGINT"]) {
    process.once(signal, () => child.kill(signal));
  }
  child.on("error", (error) => {
    if (capture) return;
    console.error("HeteroKB failed to start:", error.message);
    process.exitCode = 1;
  });
  child.on("exit", (code) => { process.exitCode = capture ? 0 : (code ?? 1); });
}

// Only discard events that cannot contribute to codeagent_capture.observe.
// In particular, a failure always invalidates a previous test receipt.
function relevant(event) {
  if (!event || typeof event.session_id !== "string" || !event.session_id ||
      event.agent_id || event.subagent_id) return false;
  const {hook_event_name: kind, tool_name: tool} = event;
  if (["UserPromptSubmit", "Stop", "PostToolUseFailure"].includes(kind)) return true;
  if (kind === "PostToolUse" && ["Edit", "Write", "MultiEdit"].includes(tool)) return true;
  if (!["PreToolUse", "PostToolUse"].includes(kind) ||
      !["Bash", "PowerShell", "Shell", "exec_command"].includes(tool)) return false;
  const cmd = event.tool_input?.command;
  return !!event.tool_use_id && typeof cmd === "string" &&
    /^(cargo|python3?|pytest|go|npm|node|dotnet)\b/.test(cmd.trimStart());
}

async function capture(stream = process.stdin, start = run) {
  try {
    const chunks = [];
    let size = 0;
    for await (const chunk of stream) {
      size += chunk.length;
      if (size > 512 * 1024) return;
      chunks.push(chunk);
    }
    const input = Buffer.concat(chunks);
    if (relevant(JSON.parse(input.toString("utf8")))) start(true, "capture", input);
  } catch {} // Malformed hooks must never interfere with the host session.
}

if (require.main === module) {
  if (process.argv[2] === "capture") capture();
  else run(false, process.argv[2]);
}

module.exports = { launcher, linuxPython, capture };
