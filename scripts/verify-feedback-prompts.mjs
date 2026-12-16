// Offline contract test. No host configuration, credentials or model required.
import {strict as assert} from "node:assert";
import {readFileSync} from "node:fs";
import {fileURLToPath} from "node:url";
import {apply} from "../integrations/dsh/index.js";

const file = fileURLToPath(import.meta.url);
process.env.HETEROKB_BRIDGE=file;
process.env.HETEROKB_CREDENTIAL=file;
delete process.env.HETEROKB_DSH_MEMORY_MAP;
const contexts=[];
apply({systemPrompt:{ context: instruction=>contexts.push(instruction) }});
assert.equal(contexts.length,1);
const skill=readFileSync(new URL("../integrations/skills/heterokb-query/SKILL.md",import.meta.url),"utf8");
for (const prompt of [contexts[0].text({}),skill]){
  for(const field of ["write the final answer yourself in the host","Only request a separate synthesis","report_retrieval_feedback","get_evidence","task_id","missed","helpful","irrelevant","unresolved","read-only"]){
    assert.ok(prompt.includes(field),field);
  }
  assert(!prompt.includes(file));
}
console.log("PASS Codex skill and DSH prompt without project-memory mapping");
