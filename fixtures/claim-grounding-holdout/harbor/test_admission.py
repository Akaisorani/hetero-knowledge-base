from types import SimpleNamespace

from admission import handle_receipt


def test_stale_receipt_requests_replay():
    assert handle_receipt(
        SimpleNamespace(active_generation=17),
        SimpleNamespace(generation=16),
    ) == "replay"
