from retry_policy import should_retry


def test_budget_exhausted():
    assert should_retry(2, "timeout")
    assert not should_retry(3, "timeout")
    assert not should_retry(1, "success")
