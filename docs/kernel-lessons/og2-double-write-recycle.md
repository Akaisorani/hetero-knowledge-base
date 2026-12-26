# openGauss 检查点期间双写文件的恢复起点推进过头

**版本**　[修前 0b7220f 的 double_write.cpp](https://github.com/opengauss-mirror/openGauss-server/blob/0b7220f4659a10fdb265b59556ccd114bb65bec9/src/gausskernel/storage/access/transam/double_write.cpp#L775-L850) → [上游修复 32a99d1](https://github.com/opengauss-mirror/openGauss-server/commit/32a99d1c40598d2c74dfd6b0b475439c35859881)。范围按提交界定。

**症状**　持续刷脏时，检查点写回的批量双写文件头可能跳过同步期间新追加的批次。无并发时很难重现。

**定位**　`dw_batch_file_recycle` 的 `trunc_file` 分支在锁内取得 `min_idx=0`，释放 `flush_lock` 后调用 `PageWriterSync`。期间 `dw_batch_flush` 能增加 `cxt->flush_page` 而不改变 `org_start` 对应的起点或 `org_dwn` 对应的代次。重获锁后若用最新页数推进起点并清零，就把追加页也算入本轮同步。

**判别与评审**　让起点为 11、原页数为 8，同步期间另一个线程净追加 3 页。修前写回 22、剩余 0，正确应为 19、剩余 3。上游在释放锁前保存 `last_flush_page`，无在刷批次时只推进并扣除该快照。保留非零 `min_idx` 的保护、重获锁失败及起点或代次变化时退出。另测空区间新增、无追加和连续追加。

**证据范围**　提取原函数，用真实互斥量和第二线程控制交错，文件写入和同步接口用替身。修前 6/9、候选 9/9。观测到的是恢复区间状态，未验证真实介质、断电重启或数据丢失。
