# KiteGateway 会话准入设计

KiteGateway 的路由世代来自 control-plane acknowledgement。
客户端重连不能根据本地墙钟自行递增 route_epoch。
