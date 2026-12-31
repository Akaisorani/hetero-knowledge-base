// Native DSH settings section. Only the authenticated local Web UI can use the admin route.
window.__ModuleLoader__.load({
  id:"dsh-heterokb",
  factory(require) {
    const {createElement:h,useState,useEffect}=require("react");
    async function call(action,data={}) {
      const response=await fetch("/api/heterokb/settings",{
        method:"POST",headers:{"Content-Type":"application/json","X-HeteroKB":location.protocol==="dsh-app:" && location.hostname==="app"?"desktop-settings":"settings"},
        body:JSON.stringify({action,...data}),cache:"no-store",redirect:"error"
      });
      const result=await response.json();
      if(!response.ok||result.error)throw Error(result.error||"请检查知识库连接程序");
      return result;
    }
    const styles='.hkb-panel{font:14px/1.55 system-ui;color:inherit;padding:0 2px 24px;overflow-wrap:anywhere}.hkb-panel h2{font-size:20px;margin:0}.hkb-panel h3{font-size:15px;margin:0 0 8px}.hkb-panel small{display:block;opacity:.7;font-size:12px}.hkb-panel section{padding:16px 0;border-bottom:1px solid #8595ab44}.hkb-panel label{display:flex;align-items:center;gap:10px;padding:7px 0;cursor:pointer}.hkb-panel label:has(input:not([type=checkbox])),.hkb-panel label:has(select){display:grid;gap:4px}.hkb-panel input:not([type=checkbox]),.hkb-panel select,.hkb-panel button{border:1px solid #8595ab77;border-radius:8px;padding:7px 12px;background:transparent;color:inherit;min-width:0}.hkb-panel input[type=checkbox]{accent-color:#3564de;flex-shrink:0}.hkb-panel select option{color:CanvasText;background:Canvas}.hkb-panel button{cursor:pointer}.hkb-panel button:disabled{opacity:.5;cursor:progress}.hkb-panel .accent{background:#3464de;color:white;border-color:transparent}.hkb-panel .row{display:flex;align-items:center;gap:10px;justify-content:space-between;flex-wrap:wrap}.hkb-panel summary{cursor:pointer;margin:6px 0}.hkb-panel span,.hkb-panel small,.hkb-panel code{min-width:0;overflow-wrap:anywhere}.hkb-panel code{user-select:all;display:block;padding:12px 0;white-space:normal}';
    const inEnglish=()=>localStorage.getItem("heterokb.lang")==="en";
    const english={
      "有未保存的更改":"Unsaved changes",
      "保存后将暂停知识库检索":"Saving will pause knowledge retrieval",
      "已复制身份密钥":"Identity key copied",
      "已保留未保存的更改":"Unsaved changes preserved",
      "请检查知识库连接程序": "Check your connection helper",
      "此服务器暂无共享知识库": "This server shares no libraries.",
      "请选择知识库并填写身份信息": "Select libraries and enter your identity.",
      "已加入，请核对检索范围。": "Joined. Review your search scope.",
      "已保存。工具列表有变化时，请重新打开会话。": "Saved. Reopen the chat if tools changed.",
      "刷新": "Refresh",
      "请保存身份密钥 · 仅显示一次": "Save this identity key · Shown once",
      "复制密钥": "Copy key",
      "已保存": "Saved",
      "检索范围": "Search scope",
      "收起": "Collapse",
      "＋ 加入服务器": "＋ Join server",
      "服务器 ID（可粘贴整段邀请）": "Server ID or full invitation",
      "加入码": "Join code",
      "自建网关": "Custom gateway",
      "网关地址": "Gateway address",
      "共享读写": "Shared read/write",
      "共享只读": "Shared read-only",
      "用户名": "Username",
      "创建用户名": "Create username",
      "使用已有身份": "Use existing identity",
      "身份密钥": "Identity key",
      "加入所选知识库": "Join selected libraries",
      "查看共享知识库": "View shared libraries",
      "尚未连接知识库。可直接加入服务器，或在本机建立索引。": "Join a server or index local files to begin.",
      "本机已暂停访问": "Local access paused",
      "本机 · ": "Local · ",
      "仅自己可见": "Private",
      "检索与记忆": "Search & memory",
      "检索相关记忆": "Recall related memories",
      "允许保存个人记忆": "Allow saving personal memories",
      "只写入已选择的当前本机库或自己的个人库。项目自动沉淀由桌面版另行授权。": "Writes only to your selected current local or personal library. Automatic project memory requires separate authorization.",
      "默认检索方式": "Default search",
      "混合检索": "Hybrid",
      "关键词": "Keyword",
      "默认结果条数": "Results per search",
      "正在处理…": "Working…",
      "根据问题和命中内容自动调整结果数量":"Result count adapts to the question and evidence",
      "保存设置": "Save settings",
      "知识库": "Knowledge base"
};
    function Panel(){
      const [en,language]=useState(inEnglish);
      const t=key=>en ? english[key]||key : key;

      const [libs,setLibs]=useState(null),[prefs,setPrefs]=useState({notes:true,recall:true,mode:"hybrid"});
      const [busy,wait]=useState(false),[notice,msg]=useState(""),[join,show]=useState(false);
      const [login,set]=useState({server_id:"",code:"",username:"",proof:"",gateway:""});
      const [spaces,options]=useState(null),[existing,restore]=useState(false),[secret,key]=useState("");
      const [dirty,markDirty]=useState(false);
      const changed=next=>{
        markDirty(true);
        msg(t(next?.length&&!next.some(x=>x.enabled&&!x.paused)?"保存后将暂停知识库检索":"有未保存的更改"));
      };
      const changePrefs=patch=>{setPrefs({...prefs,...patch});changed(libs)};
      const choose=(lib,v)=>{
        const next=libs.map(x=>x===lib?{...x,enabled:v}:x);
        setLibs(next);changed(next);
      };
      const run=async fn=>{
        wait(true);msg("");
        try{await fn()}catch(e){msg(e.message)}finally{wait(false)}
      };
      async function load(keep=false){
        const r=await call("load");
        if(r.warning)msg(r.warning);
        if(!keep)setPrefs(v=>({...v,...r.preferences}));
        const old=new Map(keep?libs.map(l=>[l.id,l.enabled]):[]);
        setLibs(r.libraries.map(l=>({...l,enabled:old.get(l.id)??l.enabled})));
      }
      useEffect(()=>{run(()=>load())},[]);
      const button=(title,fn,primary=false)=>h("button",{type:"button",disabled:busy,className:primary?"accent":"",onClick:()=>run(fn)},title);
      const check=(label,checked,fn,extra="",disabled=false)=>h("label",{key:label+extra},
        h("input",{type:"checkbox",disabled:busy||disabled,checked,onChange:e=>fn(e.target.checked)}),
        h("span",null,label,extra&&h("small",null,extra)));
      const field=(label,id,password=false)=>h("label",null,label,h("input",{value:login[id],autoComplete:"off",disabled:busy,
        type:password?"password":"text",onChange:e=>{if(["server_id","code","gateway"].includes(id))options(null);set({...login,[id]:e.target.value})},
        onPaste:e=>{
          if(id!=="server_id")return;
          const m=e.clipboardData.getData("text").trim().match(/^(?:服务器 ID|Server ID) (.+)\r?\n(?:加入码|Join code) (.+)(?:\r?\n(?:网关地址|网关|协调服务器|Gateway) (.+))?$/);
          if(m){e.preventDefault();options(null);set({...login,server_id:m[1],code:m[2],gateway:m[3]||""})}
        }}));
      const creds={server_id:login.server_id.trim(),code:login.code.trim(),gateway:login.gateway.trim()};
      const discover=async()=>{
        const {workspaces}=await call("discover",creds);
        if(!workspaces.length)throw Error(t("此服务器暂无共享知识库"));
        options(workspaces.map(w=>({...w,enabled:true})));
      };
      const enroll=async()=>{
        const ids=spaces.filter(s=>s.enabled).map(s=>s.workspace_id);
        if(!ids.length||!login.username.trim()||existing&&!login.proof.trim())throw Error(t("请选择知识库并填写身份信息"));
        const user=login.username.trim().toLowerCase();
        if([...user].length>48||(!existing&&!/^[\p{L}\p{N}_. -]+$/u.test(user)))throw Error("用户名需为 1–48 个字符，可用字母、数字、空格和 - _ . / Use 1–48 letters, numbers, spaces, hyphens, underscores or periods.");
        const r=await call("enroll",{...creds,username:login.username.trim(),proof:existing?login.proof.trim():"",ids});
        key(r.recovery_key||"");set({server_id:"",code:"",gateway:"",username:"",proof:""});
        options(null);restore(false);show(false);await load(true);msg(t("已加入，请核对检索范围。"));
      };
      const save=async()=>{
        const {mode,notes,recall}=prefs;
        await call("save",{ids:libs.filter(l=>l.enabled).map(l=>l.id),mode,notes,recall});
        markDirty(false);msg(t("已保存。工具列表有变化时，请重新打开会话。"));
      };
      return h("div",{className:"hkb-panel"},
        h("style",null,styles),
        h("div",{className:"row"},h("h2",null,"Hetero KB"),h("div",{className:"row"},
          button(en?"简体中文":"English",()=>{localStorage.setItem("heterokb.lang",en?"zh":"en");language(!en)}),
          button(t("刷新"),async()=>{await load(dirty);if(dirty)msg(t("已保留未保存的更改"))}))),
        secret&&h("section",null,h("h3",null,t("请保存身份密钥 · 仅显示一次")),h("code",null,secret),
          button(t("复制密钥"),async()=>{await navigator.clipboard.writeText(secret);msg(t("已复制身份密钥"))}),button(t("已保存"),()=>key(""))),
        libs&&h("section",null,
          h("div",{className:"row"},h("h3",null,t("检索范围")),!secret&&button(join?t("收起"):t("＋ 加入服务器"),()=>show(!join))),
          join&&h("section",null,
            field(t("服务器 ID（可粘贴整段邀请）"),"server_id"),field(t("加入码"),"code",true),
            h("details",null,h("summary",null,t("自建网关")),field(t("网关地址"),"gateway")),
            spaces?h("div",null,...spaces.map(s=>check(s.name,s.enabled,v=>options(spaces.map(x=>x===s?{...x,enabled:v}:x)),s.write?t("共享读写"):t("共享只读"))),
              field(existing?t("用户名"):t("创建用户名"),"username"),check(t("使用已有身份"),existing,v=>{restore(v);set({...login,proof:""})}),
              existing&&field(t("身份密钥"),"proof",true),button(t("加入所选知识库"),enroll,true)):button(t("查看共享知识库"),discover,true)),
          !libs.length&&h("small",null,t("尚未连接知识库。可直接加入服务器，或在本机建立索引。")),
          ...libs.map(l=>check(l.name,l.enabled,v=>choose(l,v),l.local?
            (l.paused?t("本机已暂停访问"):t("本机 · ")+l.path):[l.federated?(en?"Federated":"联邦"):"",l.username,l.server_id,l.personal?t("仅自己可见"):l.write?t("共享读写"):t("共享只读")].filter(Boolean).join(" · "),l.paused))),
        libs&&h("section",null,h("h3",null,t("检索与记忆")),
          check(t("检索相关记忆"),prefs.recall,v=>changePrefs({recall:v})),
          check(t("允许保存个人记忆"),prefs.notes,v=>changePrefs({notes:v}),t("只写入已选择的当前本机库或自己的个人库。项目自动沉淀由桌面版另行授权。")),
          h("div",{className:"row"},h("label",null,t("默认检索方式"),h("select",{value:prefs.mode,disabled:busy,onChange:e=>changePrefs({mode:e.target.value})},
            h("option",{value:"hybrid"},t("混合检索")),h("option",{value:"lexical"},t("关键词")))),
            h("small",null,t("根据问题和命中内容自动调整结果数量")))),
        h("div",{className:"row",style:{paddingTop:16}},h("span",{role:"status"},busy?t("正在处理…"):notice),libs&&button(t("保存设置"),save,true)));
    }
    return {__esModule:true,name:"heterokb-settings",inject:["slots"],apply(ctx){
      ctx.effect(()=>ctx.slots.inject("settings.section",()=>ctx.slots.register({
        name:"settings.section",id:"heterokb",order:22,label:()=>inEnglish()?"Knowledge base":"知识库",inject:()=>({})
      },()=>h(Panel))),"heterokb settings");
    }};
  }
});
