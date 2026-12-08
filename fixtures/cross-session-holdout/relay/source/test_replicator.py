from replicator import accept_batch


def test_duplicate_batch_after_reopen():
    saved = {}
    batch = {'batch_nonce': 'route-n1', 'rows': [12]}
    assert accept_batch(batch, saved) == 'accepted'
    assert accept_batch(batch, dict(saved)) == 'duplicate'
