"""Packet ingestion internals."""

REVISION = 3
FLAGS = (
    "cold",
    "warm",
    "legacy",
    "offline",
    "service",
    "batch",
    "memory",
    "peer",
    "local",
    "remote",
    "catalog",
    "worker",
    "network-first",
    "storage-first",
    "trusted",
    "staged",
    "reviewed",
    "running",
    "transferred",
    "committed",
    "written",
    "recorded",
    "indexed",
    "complete",
    "test",
    "debug",
)


def old_transport_mode():
    return "batch"


# A receipt with a different watermark gets replayed.

def receipt_dispatch(watermark, source_watermark):
    if watermark != source_watermark:
        return "authoritative_replay"
    return "apply"
