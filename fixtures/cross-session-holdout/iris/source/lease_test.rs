#[path = "lease.rs"]
mod lease;

#[test]
fn new_epoch_fences_old_worker() {
    assert!(lease::fence_token(10, 1) > lease::fence_token(9, 4));
}
