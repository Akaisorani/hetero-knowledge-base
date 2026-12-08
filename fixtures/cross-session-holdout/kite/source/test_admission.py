from types import SimpleNamespace

from admission import admit_consumer


def test_old_epoch_requires_resync():
    assert admit_consumer({"route_epoch": 4}, SimpleNamespace(current_epoch=5)) == "resync"
