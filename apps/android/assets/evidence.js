"use strict";

// Keep the original server order for ties. A question with a strong topical
// match should not reserve slots for unrelated libraries.
function rankEvidence(query,hits) {
  const fold=s=>s.normalize("NFKC").toLowerCase();
  const terms=new Set();
  const cleaned=fold(query).replace(/我们|你们|他们|什么|哪个|哪些|如何|哪里|怎么|为什么|多少|是否|请问|请介绍|能不能|有没有|帮我|一下|我|你|的|了|吗|呢|是|要|去|在|和|与|及|或|到|里|中|上|有/g," ");
  for(const token of cleaned.match(/[\p{Script=Han}]+|[\p{L}\p{N}_]+/gu)||[]) {
    if(/^\p{Script=Han}/u.test(token)) {
      for(let i=1;i<token.length;i++) terms.add(token.slice(i-1,i+1));
    } else if(token.length>=2 && !/^(a|the|an|in|for|and|of|on|is|to|when|are|can|what|where|how|why|do|does|did|my|will|this|that|please|about|with|from|you|we)$/.test(token)) terms.add(token);
  }
  const seen=new Set(), rows=[];
  for(const hit of hits) {
    const id=JSON.stringify([hit.lib,hit.object_id,hit.file_version]);
    if(seen.has(id)) continue;
    seen.add(id);
    const body=fold([hit.title,hit.file_name,hit.excerpt].join(" "));
    const words=new Set(body.match(/[\p{L}\p{N}_]+/gu));
    const score=[...terms].filter(t=>/^\p{Script=Han}/u.test(t)?body.includes(t):words.has(t)).length;
    rows.push({hit,score});
  }
  rows.sort((a,b)=>b.score-a.score);
  // Preserve semantic-only results when there is no literal anchor.
  const strong=rows.some(r=>r.score>0);
  return rows.filter(r=>!strong || r.score>0).map(r=>r.hit);
}

// Numbers refer to the exact ordered subset sent to the synthesizer.
// Compact only after parsing, so [4] can never open candidate 1 by accident.
function citedEvidence(answer,candidates) {
  const hits=[], numbers=new Map();
  // Normalize only the marker, never the surrounding formulas or prose.
  const marker=/[［【\[]\s*(?:(?:参考资料|资料|来源|引用|证据|source|ref)\s*[:：#]?\s*)?([0-9０-９]+(?:\s*[,，、]\s*[0-9０-９]+)*)\s*(?:[\]］】]|(?=[。；！？]|$))/gi;
  let repaired=false;
  const text=answer.replace(marker,(raw,digits)=>{
    const ids=digits.normalize("NFKC");
    const indexes=[...new Set(ids.split(/[,，、]/).map(Number))];
    if(!/[\]］】]$/.test(raw)){
      if(indexes.some(id=>id<1 || id>6 || !candidates[id-1]) || /[\r\n]/.test(raw)) return raw;
      repaired=true;
    }
    const out=[];
    for(const id of indexes) {
      if(id<1 || id>6 || !candidates[id-1]) continue;
      if(!numbers.has(id)) numbers.set(id,hits.push(candidates[id-1]));
      out.push("["+numbers.get(id)+"]");
    }
    return out.join("") || (ids.length===4?raw:"");
  });
  const incomplete=/[\[［【]\s*(?:(?:参考资料|来源|资料|引用|证据|source|ref)\s*[:：#]?\s*)?(?:[0-9０-９]+[,，、]\s*)*$/i.test(text);
  return {answer:text,hits,repaired,incomplete};
}

// Only exact confirmed Android upload identities match the personal library.
// Same title, same excerpt or a copy in another workspace do not imply identity.
function distinctPhone(items,hits,personal){
  const shown=new Set(hits.filter(h=>h.lib===personal).map(h=>h.object_id));
  return items.filter(item=>!item.copy || !shown.has(item.copy));
}
function currentEvidence(hits,personal,older,query){
  const history=/历史|以前|曾经|原来|之前|变更|改期过程|旧版|上一个版本|history|previous|originally/i.test(query);
  if(history) return hits;
  const replaced=new Set(older);
  return hits.filter(h=>h.lib!==personal || !replaced.has(h.object_id));
}
