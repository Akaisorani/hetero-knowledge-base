# IrisQueue 租约设计

同一任务的 fencing token 必须随租约世代严格递增（strictly increasing）。重启后的旧 worker 交付结果要被拒绝。
