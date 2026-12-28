"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { linuxPython, launcher, capture } = require("../integrations/codeagent/server.cjs");

test("CodeAgent metadata uses the stable heterokb namespace for settings and lookup", () => {
  const dir = path.join(__dirname, "..", "integrations", "codeagent");
  const read = name => fs.readFileSync(path.join(dir, name), "utf8");
  const manifest = JSON.parse(read("codeagent-extension.json"));
  assert.deepEqual(manifest, JSON.parse(read(".cac-plugin/plugin.json")));
  assert.equal(manifest.name, "heterokb");
  const docs = read("README.md");
  assert.ok(docs.includes(manifest.version));
  assert.ok(docs.includes("codeagent-heterokb.zip"));
  for (const name of ["hkb", "hkb-settings"]) {
    assert.ok(docs.includes(`/${manifest.name}:${name}`));
    assert.ok(read("commands/" + name + ".md").includes("$ARGUMENTS"));
  }
  const skill = read("skills/heterokb-query/SKILL.md");
  assert.match(skill, /^description: .*主动检索.*已授权/m);
  assert.ok(skill.includes("/heterokb:hkb-settings"));
  assert.doesNotMatch(docs + skill + read("commands/hkb.md"), /\/codeagent-heterokb:/);
});

function tmpHome(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "hkb-hook-"));
  t.after(() => fs.rmSync(root, {recursive:true, force:true}));
  return root;
}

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

test("MCP, hooks and headless setup use one explicit interpreter on both Linux architectures", (t) => {
  const original = process.env.HOME;
  process.env.HOME = tmpHome(t);
  t.after(() => { if (original === undefined) delete process.env.HOME; else process.env.HOME = original; });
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

test("hook probe cache respects interpreter order, replacement, expiration and full MCP startup", t => {
  const root = tmpHome(t);
  const first = path.join(root, "bin", "python3");
  const env = { HOME:root, VIRTUAL_ENV:root, CONDA_PREFIX:path.join(root, "second") };
  const second = path.join(env.CONDA_PREFIX, "bin", "python3");
  fs.mkdirSync(path.dirname(second), { recursive:true });
  fs.writeFileSync(second, "fixture");
  let calls = 0;
  const probe = exe => {
    calls++;
    return {status: fs.existsSync(exe) ? 0 : 1};
  };
  assert.equal(linuxPython(env, probe, true), second);
  const file = path.join(root, ".cache", "heterokb", "codeagent-python");
  const ahead = new Date(Date.now() + 500);
  fs.utimesSync(file, ahead, ahead);
  assert.equal(linuxPython(env, probe, true), second);
  assert.equal(calls, 2);
  fs.mkdirSync(path.dirname(first));
  fs.writeFileSync(first, "fixture");
  assert.equal(linuxPython(env, probe, true), first);
  assert.equal(calls, 3);
  fs.appendFileSync(first, "replacement");
  assert.equal(linuxPython(env, probe, true), first);
  assert.equal(calls, 4);
  fs.utimesSync(file, 10, 10);
  assert.equal(linuxPython(env, probe, true), first);
  assert.equal(linuxPython(env, probe), first);
  assert.equal(calls, 6);
  fs.writeFileSync(file, "a".repeat(64));
  assert.equal(linuxPython(env, probe, true), first);
  assert.equal(calls, 7);
});

test("hook prefilter skips unrelated shell events but preserves test, failure, edit and opt-out receipts", async () => {
  const sample = {session_id:"test", tool_use_id:"use", tool_name:"Bash", hook_event_name:"PreToolUse"};
  async function event(fields, expected) {
    const bytes = Buffer.from(JSON.stringify({...sample, ...fields}));
    const calls = [];
    await capture([bytes.subarray(0, 33), bytes.subarray(33)], (...args)=>calls.push(args));
    assert.deepEqual(calls, expected ? [[true,"capture",bytes]] : []);
  }
  for (const command of ["cat a", "rg query", "git status"]) {
    await event({tool_input:{command}}, false);
    await event({hook_event_name:"PostToolUse", tool_input:{command}}, false);
  }
  for (const command of ["cargo test", "pytest -q", "python -m pytest", "python3 -m pytest",
                         "go test", "npm test", "node --test", "dotnet test"]) {
    await event({tool_input:{command}}, true);
    await event({hook_event_name:"PostToolUse", tool_input:{command}}, true);
  }
  await event({hook_event_name:"PostToolUseFailure",tool_input:{command:"cat a"}},true);
  await event({hook_event_name:"PostToolUse",tool_name:"Edit"},true);
  await event({hook_event_name:"UserPromptSubmit",prompt:"不要记录"},true);
  await event({hook_event_name:"Stop"},true);
  await event({hook_event_name:"Stop",agent_id:"child"},false);
  await event({hook_event_name:"Stop",pad:"x".repeat(512 * 1024)},false);
  let started = false;
  await capture([Buffer.from("{")], () => { started = true; });
  assert.equal(started,false);
});
