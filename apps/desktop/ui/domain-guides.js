import { tr } from "./language.js";
// Workspace-specific editable vocabulary. No profile is applied until Save.
export const guides = [
  [
    tr("文书办公"),
    tr("区分草稿、送审稿、正式发文和附件。记录文号、签发单位、适用范围及引用条款。"),
    tr("按文号和版本核对修订、废止与生效日期，未签发的草案单列。"),
    tr("差旅报销办法哪一版已经生效？"),
    tr("发文字号=文号=Document number"),
    tr("生效日期=施行日期=Effective date"),
    tr("签发人=签发者=Approved by"),
    tr("现行条款与附录、修订通知")
  ],
  [
    tr("项目管理"),
    tr("记录里程碑、责任人、截止日、阻塞原因和验收标准。区分建议与已拍板事项。"),
    tr("以明确改期、变更或取消的决议为依据，保留原计划和未决风险。"),
    tr("上线里程碑改期后谁负责验收？"),
    tr("负责人=责任人=Owner"),
    tr("截止日期=截止日=Due date"),
    tr("阻塞项=阻塞原因=Blocker"),
    tr("最新决议、任务单与验收记录")
  ],
  [
    tr("计算机科研"),
    tr("提取论文贡献、任务、数据集版本、评价指标、基线和实验设置。"),
    tr("按数据划分、硬件和预算区分实验，不把不同口径的数字合成排名。勘误关联原表。"),
    tr("消融实验中哪个模块对召回率贡献最大？"),
    tr("消融实验=消融研究=Ablation"),
    tr("基线模型=对照模型=Baseline"),
    tr("数据集版本=Dataset version"),
    tr("方法章节、结果表与复现日志")
  ],
  [
    tr("一般科研"),
    tr("记录研究问题、材料来源、观察或测量方法、变量、单位和局限。"),
    tr("区分预印本与定稿、观察与因果解释。修正和撤回需注明出处与日期。"),
    tr("样本量与排除标准在修订后有哪些变化？"),
    tr("样本量=样本数=Sample size"),
    tr("排除标准=Exclusion criteria"),
    tr("测量单位=计量单位=Unit"),
    tr("方法、原始表格、修订与局限")
  ],
  [
    tr("文学与社科"),
    tr("区分原著、译文、档案、访谈与评论。记录版本、年代、说话者、页码和叙述语境。"),
    tr("异译、异文与相反观点并列，注明作者及语境。访谈脱敏后再引用。"),
    tr("这段引文在两个译本中的措辞有何不同？"),
    tr("译者=翻译者=Translator"),
    tr("馆藏号=索书号=Call number"),
    tr("版次=Edition"),
    tr("原文、译本、页码及相反观点")
  ],
  [
    tr("美术设计"),
    tr("记录设计稿版本、画板、色彩、字体、授权范围、反馈与交付规格。"),
    tr("区分参考稿和已批准方案。按画板与版本追踪替换，保留驳回原因和授权边界。"),
    tr("定稿的品牌主色和字体授权范围是什么？"),
    tr("品牌主色=主色值=Primary color"),
    tr("字体授权=Font license"),
    tr("画板名称=Artboard"),
    tr("品牌规范、评审记录与素材授权")
  ],
  [
    tr("游戏开发"),
    tr("记录玩法规则、关卡、配置版本、资产、目标平台和性能预算。"),
    tr("区分策划设想、实装、热修和测试结果。按平台、构建版本和场景记录回归。"),
    tr("移动端这次构建在哪个关卡超出帧预算？"),
    tr("帧预算=单帧预算=Frame budget"),
    tr("关卡编号=关卡ID=Level ID"),
    tr("构建版本=Build version"),
    tr("策划案、配置变更、实机测试和缺陷单")
  ],
  [
    tr("个人助理"),
    tr("分开记录明确的偏好、临时安排、承诺和例外条件。保留人物、原话与时区。"),
    tr("区分临时例外与长期习惯，按明确变更、取消或到期时间更新安排。避免从一次活动推断永久爱好。"),
    tr("周末的提醒安排还有效吗？"),
    tr("提醒时间=提醒时刻=Reminder time"),
    tr("饮食偏好=Dietary preference"),
    tr("时区=Time zone"),
    tr("最初约定、变更消息与日历记录")
  ],
  [
    tr("软件开发"),
    tr("关联需求、设计决策、接口、符号、提交、测试与发布版本。记录具体约束。"),
    tr("区分计划、已合入、已发布与已回滚。按分支和版本核对实现与回归结果。"),
    tr("这个接口的兼容性变更由哪些回归测试覆盖？"),
    tr("回归测试=回归用例=Regression test"),
    tr("提交哈希=Commit hash"),
    tr("影响版本=Affected version"),
    tr("设计决议、实现位置、测试与发布记录")
  ],
  [
    tr("生信科研资料"),
    tr("整理公开资料的题录、数据集登录号、文件格式、注释版本和引用出处。保留数据使用许可。"),
    tr("按数据发布版本区分原始记录与更正。大文件优先记录元数据和位置，避免从文件名推断实验结论。"),
    tr("这组数据的登录号和注释版本来自哪份说明？"),
    tr("数据集登录号=登录号=Accession"),
    tr("注释版本=Annotation version"),
    tr("数据许可=Dataset license"),
    tr("数据说明、元数据清单、版本公告和论文附录")
  ]
];

export function guideText([name, extraction, maintenance, question, field1, field2, field3, evidence]) {
  const fields = [field1,field2,field3];
  return ["【"+name+"】", tr("记录重点：")+extraction, tr("更新依据：")+maintenance,
    tr("检索时交叉核对")+evidence+"。", ...fields.flatMap(f=>[tr("字段：")+f,tr("同义词：")+f])].join("\n");
}

export function bindGuides($) {
  const picker=$("domain-guide"), input=$("domain-text"), status=$("domain-status");
  for (const [i,[title]] of guides.entries()) picker.add(new Option(title, String(i)));
  picker.addEventListener("change",()=>{
    const example=guides[picker.value];
    $("guide-preview").textContent=example ? example[1]+tr(" 例如，")+example[3] : "";
  });
  $("guide-add").onclick=()=>{
    const chosen=guides[picker.value];
    if (!chosen) { status.textContent=tr("请先选择使用场景。"); picker.focus(); return; }
    const block=guideText(chosen);
    if (input.value.includes("【"+chosen[0]+"】")) {status.textContent=tr("已包含这个场景，可直接编辑。");return;}
    const updated=[input.value.trimEnd(),block].filter(Boolean).join("\n\n");
    if(new TextEncoder().encode(updated).length>8192) {
      status.textContent=tr("添加后超出 8192 字节，已保留原内容。请先精简。");return;
    }
    input.value=updated;
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.scrollTop=input.scrollHeight;
    status.textContent=tr("已追加「")+chosen[0]+tr("」，可继续选择其他场景。保存后仅对当前知识库生效。");
  };
  return () => { picker.value=""; $("guide-preview").textContent=""; };
}
