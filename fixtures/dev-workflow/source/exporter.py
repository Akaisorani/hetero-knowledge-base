"""Synthetic exporter used as a citeable source in the workflow benchmark."""


def retry_allowed(status, attempts):
    return status == "queued" and attempts < 3


def resume_action(status, receipt_id):
    if status == "accepted" and receipt_id:
        return "reconcile"
    return "enqueue"
