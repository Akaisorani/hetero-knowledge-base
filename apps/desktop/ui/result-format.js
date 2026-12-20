import { tr } from "./language.js";

// A single set of paths for both the result list and the canvas. Type is
// independent of retrieval role, score, and the currently selected node.
const paths = {
  file:"M5 2h9l5 5v15H5z M14 2v6h5M8 12h8M8 16h6",
  sheet:"M3 3h18v18H3zM3 9h18M3 15h18M10 9v12",
  image:"M2 4h20v16H2z M3 18l6-7 4 4 3-3 6 6 M15 8a1 1 0 1 0 2 0 1 1 0 1 0-2 0",
  video:"M3 4h18v16H3zM10 8l6 4-6 4z",
  audio:"M3 10v4M7 6v12M12 2v20M17 7v10M21 10v4",
  code:"M7 6l-6 6 6 6M17 6l6 6-6 6M14 3l-4 18",
  git:"M6 8v8m0 0c0-6 12-1 12-8M3 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M15 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M3 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0",
  chat:"M4 3h16q2 0 2 2v10q0 2-2 2h-9l-6 5v-5H4q-2 0-2-2V5q0-2 2-2z M7 8h10M7 12h6",
  memory:"M12 5C10 1 5 2 5 7 1 8 1 13 4 15 3 20 9 23 12 19 15 23 21 20 20 15 23 13 23 8 19 7 19 2 14 1 12 5v14M5 7q0 3 3 3M19 7q0 3-3 3M4 15q4-2 4 2M20 15q-4-2-4 2",
  topic:"M12 2l10 5-10 5L2 7zM2 12l10 5 10-5M2 17l10 5 10-5",
  summary:"M4 4h9M4 9h6M4 14h4M4 19h6M16 7q0 7 6 7-6 0-6 7 0-7-6-7 6 0 6-7z",
  claim:"M3 12l6 6L21 6",
  link:"M9 8l3-3a5 5 0 1 1 7 7l-3 3M15 16l-3 3a5 5 0 1 1-7-7l3-3M8 16l8-8",
  page:"M4 8V2h11l5 5v1M15 2v5h5M4 19v3h16v-3"
};
const types = new Map();
function register(extensions, icon, label, badge="") {
  for (const ext of extensions.split(" ")) types.set(ext,{icon,label,badge});
}
register("ppt pptx pps ppsx pptm odp","page","PowerPoint","PPT");
register("doc docx docm odt rtf","page","Word","DOC");
register("pdf","page","PDF","PDF");
register("xls xlsx xlsm ods csv tsv parquet arrow feather","sheet",tr("表格"));
register("cpp cc cxx hpp hxx c++","page","C++","C++");
register("py pyw ipynb pyi","page","Python","Py");
for (const ext of ["js","ts","css","go","rs","c","h","sql","php","jsx","tsx","md","txt"]) {
  register(ext,"page",ext.toUpperCase(),ext.toUpperCase());
}
register("java cs kotlin kt swift mjs cjs sh ps1 rb vue lua scala r html xml json jsonl yaml yml toml","code",tr("代码与数据"));
register("png jpeg jpg webp gif bmp tiff tif heif heic svg avif wmf emf","image",tr("图片"));
register("mov mp4 avi mkv m4v webm flv wmv mpg mpeg","video",tr("视频"));
register("flac wav mp3 m4a aac ogg opus wma","audio",tr("音频"));
register("chat","chat",tr("聊天记录"));

const special = {
  git: "Git", memory:tr("记忆"), topic:tr("记忆主题"), summary:tr("摘要"),
  answer:tr("本次回答"), claim:tr("记忆依据"), link:tr("关联线索"),
  chat:tr("聊天记录"), image:tr("图片"), video:tr("视频"), audio:tr("音频")
};
export function resultFormat(record) {
  const source=record?.source || {}, media=source.visual;
  const type=record?.nodeType || (record?.git ? "git"
    : record?.kind==="message" || source.message_id ? "chat"
    : media?.type==="image" ? "image"
    : media?.audio_only ? "audio" : media ? "video" : null);
  if(type && special[type])return {icon:type==="answer"?"summary":type,label:special[type]};
  const ext=source.path?.match(/\.([a-zA-Z0-9+]+)$/)?.[1].toLowerCase();
  const format=types.get(ext);
  if(!format)return {icon:"file",label:ext && ext.length<=10 ? ext.toUpperCase() : tr("文档")};
  const suffix=ext.toUpperCase();
  return {...format,label:format.label.toUpperCase()===suffix ? format.label : format.label+" · "+suffix};
}

const symbols = new Map();
export function paintFormat(ctx,format,color) {
  const {icon,badge}=format;
  if(!symbols.has(icon))symbols.set(icon,new Path2D(paths[icon]));
  ctx.strokeStyle=color;
  ctx.lineWidth=2;
  ctx.lineJoin=ctx.lineCap="round";
  ctx.stroke(symbols.get(icon));
  if(badge){
    ctx.fillStyle=color;
    ctx.font="bold 11px Arial, sans-serif";
    ctx.textAlign="center";
    ctx.fillText(badge,12,17,24);
  }
}
export function decorateResult(row,record) {
  const {icon,badge,label}=resultFormat(record);
  row.dataset.kind=icon==="sheet"?"chart":icon;
  // Only constant paths and badges enter the SVG.
  const text=badge?'<text x="12" y="17" text-anchor="middle" stroke="none" fill="currentColor" font-family="Arial" font-weight="bold" font-size="11">'+badge+'</text>':"";
  row.insertAdjacentHTML("afterbegin",'<svg class="result-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round"><title></title><path d="'+paths[icon]+'"/>'+text+'</svg>');
  row.firstElementChild.querySelector("title").textContent=label;
}
