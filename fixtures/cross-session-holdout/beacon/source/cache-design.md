# BeaconCache 灯塔缓存

BeaconCache 用单调时钟（monotonic clock）计算缓存年龄，避免系统时钟向后跳时延长缓存有效期。
缓存刷新与读路径隔离，写操作没有跨节点事务。
