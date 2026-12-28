"use strict";

const { spawn, spawnSync } = require("node:child_process");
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

function linuxPython(env = process.env, runProbe = spawnSync) {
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
  const errors = [];
  for (const exe of new Set(candidates)) {
    const result = runProbe(exe, ["-I", "-c", probe], { encoding: "utf8", timeout: 4000 });
    if (result.status === 0) return exe;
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
    return [linuxPython(), "-I", path.join(__dirname, "linux", "kb-link"), ...args];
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

function run(capture, option) {
  let command, args;
  try {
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
  const child = spawn(command, args, { stdio: capture ? ["inherit", "ignore", "ignore"] : "inherit", windowsHide: true });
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

if (require.main === module) run(process.argv[2] === "capture", process.argv[2]);

module.exports = { launcher, linuxPython, capture: () => run(true) };
