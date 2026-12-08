pub fn fence_token(epoch: u64, worker: u16) -> u64 {
    (epoch << 16) | u64::from(worker)
}
