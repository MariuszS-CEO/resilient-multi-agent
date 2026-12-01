"""Lane transitions that do not need a full graph run."""

from resilient_mas.planning import default_plan, escalate
from resilient_mas.state import WorkerResult


def _error(item, *, retryable: bool, error: str = "boom") -> WorkerResult:
    return {
        "work_id": item["id"],
        "role": item["role"],
        "lane": item["lane"],
        "attempt": item["attempt"],
        "tool": item["tool"],
        "status": "error",
        "output": "",
        "error": error,
        "retryable": retryable,
    }


def test_non_retryable_primary_failure_goes_straight_to_backup():
    item = default_plan("extract billing")[0]
    route, updated, _detail = escalate(item, _error(item, retryable=False, error="unknown tool search_api"))
    assert route == "backup"
    assert updated["lane"] == "backup"
    assert updated["tool"] == "archive_cache"
    assert updated["attempt"] == 1
    assert updated["status"] == "pending"


def test_retryable_failure_consumes_one_attempt_before_backup():
    item = default_plan("extract billing")[0]
    assert item["max_attempts"] == 2
    route, updated, _detail = escalate(item, _error(item, retryable=True))
    assert route == "retry"
    assert updated["attempt"] == 2
    assert updated["lane"] == "primary"
    route, updated, _detail = escalate(updated, _error(updated, retryable=True))
    assert route == "backup"
    assert updated["tool"] == "archive_cache"
