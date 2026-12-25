"""Frozen v1 input corpus. See docs/enterprise-validation.md for provenance."""

RECORDS = {
    "postmortems/gh-timeline.md":
        "GitHub 2018-10-21 事故复盘。22:52 UTC 更换光设备时美国东部网络断开 43 秒。"
        "多组数据库的写入转向西部。服务降级持续 24 小时 11 分钟。",
    "postmortems/gh-queue.md":
        "GitHub 2018-10-22 恢复日志。16:24 UTC 副本追平，切回原拓扑，继续保持红色。"
        "16:45 UTC 积压超过 500 万条钩子事件和 8 万个 Pages 构建任务。清理时需控制通知速率。",
    "postmortems/gl-impact.md":
        "GitLab.com 2017-01-31 数据库事故复盘。约 5000 个项目、5000 条评论及 700 个新账户受到数据损失影响。"
        "代码仓库和 Wiki 暂时不可用，但没有丢失其内容。自托管客户不受影响。",
    "postmortems/gl-backup.md":
        "GitLab.com 2017-01-31 恢复日志。pg_dump 9.2 与 PostgreSQL 9.6 主版本不匹配，"
        "定时备份未成功生成，检查时 S3 存储桶里没有可用的近期副本。",
    "wiki/settlement.md":
        "精密件采购三单匹配规则。付款审核需核对发票与订单净单价、发票与收货数量。"
        "本厂精密件净单价上浮容差为 2%，数量不得超过实际收货量。",
    "erp/po-6741.txt": "采购单 PO-6741，精密件联轴器 80 套，未税净单价 125 元，仓库收货单 GR-8893。",
    "warehouse/gr-8893.txt": "到货登记 GR-8893，验收 76 套，另外 4 套仍在运输途中。",
    "finance/inv-3721.txt": "供应商发票 INV-3721，关联采购单 PO-6741，联轴器 80 套，净单价 127 元。",
    "erp/po-6742.txt": "采购单 PO-6742，精密件联轴器 90 套，未税净单价 125 元，仓库收货单 GR-8894。",
    "warehouse/gr-8894.txt": "到货登记 GR-8894，验收 90 套。",
    "finance/inv-3722.txt": "供应商发票 INV-3722，关联采购单 PO-6742，联轴器 90 套，净单价 127 元。",
    "wiki/inspection.md":
        "北厂质检规程。检验中的库存整批冻结，复检通过并由质量经理签发放行单后才允许出库。聊天记录无效。",
    "mes/work-332.txt": "北厂工单 WO-332 已完工，物料密封圈，入库批次 LOT-0186，数量 420 件。",
    "mes/work-333.txt": "北厂工单 WO-333 已完工，物料密封圈，入库批次 LOT-0187，数量 240 件。",
    "qms/q-12.txt": "批次 LOT-0186，质量单 Q-12，硬度超上限，复检中。仓库状态为冻结。",
    "qms/q-13.txt": "批次 LOT-0187，质量单 Q-13，硬度复检通过。质量经理签发放行单，允许出库。",
    "im/shift.md": "北厂交接群有人建议 WO-332 先出库后补质检手续，未获批。",
    "policy/deploy-v1.md":
        "2025-01-01 起生产环境发布规则 v1。发布发起人可自行审批，订单系统适用。",
    "policy/deploy-v2.md":
        "2026-04-01 起生产环境发布规则 v2 取代 v1。订单系统禁止发起人自审，必须取得其他指定审阅者批准。",
    "github/run-704.txt": "订单系统生产环境发布流水 RUN-704，2026-04-02，发起人沐青，关联变更单 CHG-108。",
    "github/run-705.txt": "订单系统生产环境发布流水 RUN-705，2026-04-02，发起人沐青，关联变更单 CHG-109。",
    "itsm/change-108.txt": "变更单 CHG-108，指定审阅者沐青与陶宁。仅沐青已批准，陶宁待审。",
    "itsm/change-109.txt": "变更单 CHG-109，指定审阅者沐青与陶宁。陶宁已批准，沐青待审。",
    "support/mail-0064.txt": "售后邮件 MAIL-0064，辽海客户申请本周上门排障，对应支持合同 SVC-0159。",
    "support/mail-064.txt": "售后邮件 MAIL-064，南洲客户申请本周上门排障，对应支持合同 SVC-01590。",
    "crm/contract-159.txt": "支持合同 SVC-0159 按创建工单扣减权益，关联台账 ENT-512。",
    "crm/contract-1590.txt": "支持合同 SVC-01590 按解决工单扣减权益，关联台账 ENT-5120。",
    "billing/ledger-512.txt": "台账 ENT-512，剩余 1 次，今日创建后取消 1 张，净扣减 0 次。",
    "billing/ledger-5120.txt": "台账 ENT-5120，剩余 0 次，今日解决了最后一张。",
    "finance/结算流水.csv":
        "交易号,状态,日期,金额\n"
        "T107,入账,2026-04-30,120.25\n"
        "T108,入账,2026-04-30,120.25\n"
        "T109,撤销,2026-04-30,900.00\n"
        "T110,入账,2026-05-01,-40.50\n"
        "T111,撤销,2026-05-01,-15.00\n"
        "T112,入账,2026-05-02,0.00\n",
}

OTHER_TENANT = "售后邮件 MAIL-0064，另一团队支持合同 SVC-0159，台账 ENT-512 还有 89 次，专用标记黄枝。"


def write_corpus(root):
    root.mkdir()
    for name, body in RECORDS.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(body.encode("utf-8"))
