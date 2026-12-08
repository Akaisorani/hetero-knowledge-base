def should_retry(attempts_completed: int, outcome: str) -> bool:
    """Return whether to send the same receipt again after a completed attempt."""
    return outcome == "timeout" and 0 < attempts_completed < 3
