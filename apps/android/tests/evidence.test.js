const assert=require("node:assert/strict");
const vm=require("node:vm");
const fs=require("node:fs");
const path=require("node:path");
const {rankEvidence,citedEvidence,distinctPhone,currentEvidence}=vm.runInNewContext(
  fs.readFileSync(path.join(__dirname,"../assets/evidence.js"),"utf8")+"\n({rankEvidence,citedEvidence,distinctPhone,currentEvidence})");
function item(lib,id,excerpt) {return {lib,object_id:String(id),file_version:1,excerpt};}
const note=item(1,0,"我们1月份要去日本旅行，正在计划去日本的哪个城市。");
const courses=Array.from({length:12},(_,i)=>item(2+i%2,i,
  i%2?"注意：在使用析取词表达合取命题时，需要注意与我们通常所说的异或。":"抽象代数中群、环、域的性质。"));
const all=[...courses,note,note];
assert.equal(rankEvidence("我1月份要去哪里旅行？",all).length,1);
assert.equal(rankEvidence("我一月份要去哪里旅行？",all)[0],note);
assert.equal(rankEvidence("什么是抽象代数中的群？",all).length,6);
assert.equal(rankEvidence("落脚点",all).length,13); // semantic fallback
const refs=[note,...courses];
const {answer,hits}=citedEvidence("甲[4]，乙[1, 4]。再查【4】和[9]。",refs);
assert.equal(answer,"甲[1]，乙[2][1]。再查[1]和。");
assert.equal(hits.length,2);
assert.equal(hits[0],refs[3]);
assert.equal(hits[1],note);
assert.equal(citedEvidence("无充分证据",refs).hits.length,0);
assert.equal(citedEvidence("不在入模范围[7]",refs).hits.length,0);
assert.equal(citedEvidence(answer,hits).answer,answer);
console.log("PASS travel distractors, cross-library IDs, semantic fallback and citation mapping");

const partial=citedEvidence("结论【来源：３】，补充[2",refs);
assert.equal(partial.answer,"结论[1]，补充[2]");
assert.equal(partial.hits[0],refs[2]);
assert.equal(partial.hits[1],refs[1]);
assert.ok(partial.repaired);
assert.ok(citedEvidence("依据[资料",refs).incomplete);
assert.equal(citedEvidence("年份[2026",refs).hits.length,0);
assert.equal(citedEvidence("未知[7",refs).hits.length,0);
assert.equal(citedEvidence("分段[2。",refs).hits[0],refs[1]);

const here=[{copy:"memory:one"},{copy:"memory:two"},{}];
const remote=[item(1,"memory:one","白鹭会议"),item(2,"memory:two","白鹭会议")];
assert.deepEqual(distinctPhone(here,remote,1),here.slice(1));
assert.deepEqual(distinctPhone(here,[],1),here);
assert.deepEqual(currentEvidence(remote,1,["memory:one","memory:two"],"白鹭会议时间"),remote.slice(1));
assert.equal(currentEvidence(remote,1,["memory:one"],"白鹭会议历史"),remote);
