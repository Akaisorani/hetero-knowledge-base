// Test-only mixed search response in the desktop WebView. No API or network calls.
async () => {
  const {bindKnowledgeGraph}=await import("./knowledge-graph.js");
  const {resultFormat}=await import("./result-format.js");
  const $=id=>document.getElementById(id);
  const graph=bindKnowledgeGraph({$,expand:async()=>[],openProof:()=>{},reveal:()=>{}});
  const rows=[
    ["01-训练课件.pptx","最大间隔与核技巧",0,"PPTX"],
    ["02-实验报告.pdf","分类器对比实验",0,"PDF"],
    ["项目计划.docx","实验设计与分工",1,"DOCX"],
    ["decision_boundary.png","分类边界示意图",1,"图片"],
    ["lecture.mp4","核函数推导",1,"视频"],
    ["classifier.cpp","训练分类器",0,"C++"],
    ["evaluate.py","验证集评估",1,"Python"],
    ["meeting.json","评审讨论",0,"聊天记录"],
    ["metrics.csv","模型评测结果",1,"表格"],
    ["audio.flac","评审录音",1,"音频"],
    ["config.json","训练参数",1,"JSON"]
  ].map(([path,summary_title,depth,label],i)=>{
    const source={version:2,path,...(i===7?{message_id:"abc"}:{})};
    const record={object_id:"r"+i,source,summary_title,depth,relation:"RELATED",
      root_id:"r"+[0,0,7,0,0,0,5,0,1,7,5][i],root_version:2};
    if(!resultFormat(record).label.includes(label)) throw Error(path+" should be "+label);
    return record;
  });
  graph.add(rows);
  const entries=["确定采用线性核","实验阶段小结","复查边界样本"].map((title,i)=>({
    row:{title,object_id:"memory:"+i,file_version:3,memory_kind:i===1?"summary":"decision",
      evidence:[{object_id:"r"+[7,1,3][i],file_version:i===2?1:2}]},
    show:()=>{},role:"记忆"
  }));
  graph.addTopics([{label:"模型选型",members:entries.slice(0,2).map(e=>e.row),show:()=>{}}],entries);
  graph.addAnswer("SVM 怎样实现分类？",[{object_id:"r0",file_version:2},{object_id:"r1",file_version:2}],()=>{});
  const picker=$("graph-node-picker");
  const chat=picker.querySelector('option[value="r7@2"]');
  if(chat?.dataset.role!=="hit" || chat.dataset.format!=="聊天记录" ||
     picker.querySelectorAll('[data-role=hit]').length!==4 ||
     picker.querySelectorAll('[data-role=related]').length!==7)throw Error("incomplete parent after path expansion");
  const select=key=>{picker.value=key;picker.dispatchEvent(new Event("change"));return $("graph-node-detail").textContent;};
  if(select("memory:2@3").includes("引用原文"))throw Error("edge to wrong version");
  if(!select("memory:1@3").includes("引用原文"))throw Error("missing memory proof");
  if(!select("topic:0@1").includes("包含记忆"))throw Error("missing members");
  if(!select("answer:current@1").includes("引用原文"))throw Error("missing answer proof");
  graph.clearAnswer();
  if(graph.has("answer:current",1)||!graph.has("r0",2))throw Error("stale answer");
  graph.addAnswer("SVM 怎样实现分类？",[{object_id:"r0",file_version:2},{object_id:"r1",file_version:2}],()=>{});
  select("r0@2");
  return [...picker.options].map(o=>[o.dataset.role,o.dataset.format]);
}