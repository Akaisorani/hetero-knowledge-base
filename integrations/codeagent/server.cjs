"use strict";

const { spawn } = require("node:child_process");
const path = require("node:path");

function launcher(platform, arch, capture = false) {
  const args = [capture ? "capture" : "mcp", "--agent", "codeagent"];
  if (platform === "win32" && arch === "x64") {
    return [path.join(__dirname, "windows", "kb-link.exe"), ...args];
  }
  if (platform === "linux" && ["x64", "arm64"].includes(arch)) {
    return ["/usr/bin/python3", "-I", path.join(__dirname, "linux", "kb-link"), ...args];
  }
  throw new Error(`HeteroKB does not support ${platform}/${arch}`);
}

function run(capture) {
  const [command, ...args] = launcher(process.platform, process.arch, capture);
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

if (require.main === module) run(process.argv[2] === "capture");

module.exports = { launcher, capture: () => run(true) };
