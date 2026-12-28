"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { linuxPython, launcher } = require("../integrations/codeagent/server.cjs");

const home = path.resolve("test user");
const system = path.join(path.parse(home).root, "usr", "bin");
const conda = path.join(home, "anaconda3", "bin", "python3");

test("skip Python 3.7 and use the home Anaconda installation without activation", () => {
  const tried = [];
  const chosen = linuxPython({ HOME: home, PATH: [".", system, system].join(path.delimiter) },
    (exe, args) => {
      tried.push(exe);
      assert.deepEqual(args.slice(0, 2), ["-I", "-c"]);
      assert.match(args[2], /sys.version_info < \(3, 8\)/);
      assert.match(args[2], /cryptography/);
      return exe === conda ? { status: 0 } : { status: 1, stderr: "Python 3.7 < 3.8" };
    });
  assert.equal(chosen, conda);
  assert.deepEqual(tried, [path.join(system, "python3"), conda]);
});

test("skip incomplete environments and diagnose broken explicit overrides", () => {
  const missing = { status: 1, stderr: "ModuleNotFoundError: No module named 'cryptography'" };
  assert.equal(linuxPython({ HOME: home, VIRTUAL_ENV: home, CONDA_PREFIX: path.join(home, "anaconda3") },
    exe => exe === conda ? { status: 0 } : missing), conda);
  assert.throws(() => linuxPython({ HETEROKB_PYTHON: "python3" }), /absolute/);
  assert.throws(() => linuxPython({ HETEROKB_PYTHON: conda }, () => missing), /ModuleNotFoundError.*cryptography/);
  assert.throws(() => linuxPython({ HOME: home, PATH: system }, () => ({status: 1, stderr: "Python 3.7 < 3.8"})),
    /3\.7 < 3\.8[\s\S]*HETEROKB_PYTHON/);
});

test("MCP, hooks and headless setup use one explicit interpreter on both Linux architectures", () => {
  const python = process.env.HETEROKB_PYTHON;
  assert.ok(python, "Set HETEROKB_PYTHON to the test interpreter");
  for (const arch of ["x64", "arm64"]) {
    const mcp = launcher("linux", arch);
    assert.deepEqual(mcp.slice(0, 2), [python, "-I"]);
    assert.deepEqual(launcher("linux", arch, true), [...mcp.slice(0, 3), "capture", "--agent", "codeagent"]);
    assert.deepEqual(launcher("linux", arch, false, "--configure"),
      [...mcp.slice(0, 3), "configure", "--agent", "codeagent", "--terminal"]);
  }
});
