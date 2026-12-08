# RelaySync 中继协议

确认边界为 journal 的持久化提交（durable journal commit）。发送端只有收到确认才删除出站记录。
早期评审曾讨论用 HTTP 返回作为边界。压测只模拟网关，无法覆盖重启窗口。
