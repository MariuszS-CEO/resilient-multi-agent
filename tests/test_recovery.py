"""Recovery ladder: retry, backup, replan, and a judge report when nothing is left."""

from resilient_mas.runner import run_scenario
from resilient_mas.state import trace_message


def messages(execution):
    return [trace_message(line) for line in execution.state["trace"]]


def assert_order(lines: list[str], *needles: str) -> None:
    position = -1
    for needle in needles:
        position = next(
            (index for index, line in enumerate(lines) if needle in line and index > position),
            -1,
        )
        assert position >= 0, f"did not find {needle!r} after the previous marker in {lines}"


def test_retry_then_backup_then_degraded_pass():
    execution = run_scenario("recovery")
    state = execution.state
    lines = messages(execution)

    assert state["verdict"] == "degraded_pass"
    assert_order(
        lines,
        "planner.initial items=research,risk,estimate",
        "dispatcher.fan_out primary:research",
        "collector.summary ok=",
        "recovery.decision action=retry",
        "fallback.enter path=retry_loop",
        "worker.primary id=research",
        "recovery.decision action=backup",
        "fallback.enter path=backup_lane",
        "tool=archive_cache status=ok",
        "collector.summary ok=research failed=-",
        "recovery.decision action=report",
        "judge.verdict verdict=degraded_pass",
    )
    # The first wave records the research failure and the two healthy siblings
    # before any fallback edge is taken.
    first_recovery = next(index for index, line in enumerate(lines) if "recovery.decision" in line)
    head = lines[:first_recovery]
    assert any("id=research" in line and "status=error" in line for line in head)
    assert any("id=risk" in line and "status=ok" in line for line in head)
    assert any("id=estimate" in line and "status=ok" in line for line in head)
    assert "HTTP 503" in state["final_report"]
    assert "archive_cache" in state["final_report"]
    assert "Archive cache" in state["final_report"]

    calls = [(tool, status) for tool, status, _query in execution.tools.invocations]
    assert calls.count(("search_api", "error")) == 2
    assert ("archive_cache", "ok") in calls
    assert ("local_notes", "ok") not in calls


def test_replan_uses_degraded_worker_when_backup_fails():
    execution = run_scenario("replan")
    lines = messages(execution)
    assert execution.state["verdict"] == "degraded_pass"
    assert_order(
        lines,
        "recovery.decision action=retry",
        "recovery.decision action=backup",
        "tool=archive_cache status=error",
        "recovery.decision action=replan",
        "planner.replan items=research",
        "tool=local_notes status=ok",
        "judge.verdict verdict=degraded_pass",
    )
    assert "Degraded local runbook" in execution.state["final_report"]
    assert "local_notes" in execution.state["final_report"]


def test_judge_writes_failure_report_when_every_lane_fails():
    execution = run_scenario("collapse")
    state = execution.state
    assert state["verdict"] == "failed"
    assert "failure report" in state["final_report"].lower()
    assert "Unresolved roles: research" in state["final_report"]
    assert "Do not make the go/no-go decision" in state["final_report"]
    # Partial work from the workers that stayed up is still in the report.
    assert "Risk matrix" in state["final_report"]
    assert "Effort model" in state["final_report"]
    assert any(item["id"] == "research" and item["status"] == "exhausted" for item in state["plan"])


def test_round_cap_stops_escalation_and_still_reaches_the_judge():
    execution = run_scenario("recovery", max_rounds=1)
    lines = messages(execution)
    assert execution.state["verdict"] == "failed"
    assert_order(
        lines,
        "recovery.decision action=retry",
        "worker.primary id=research",
        'recovery.decision action=report round=1 reason="recovery round cap reached',
        "judge.verdict verdict=failed",
    )
    assert not any("action=backup" in line for line in lines)
    assert "round cap" in execution.state["final_report"]


def test_second_wave_dispatches_only_the_failed_item():
    execution = run_scenario("recovery")
    lines = messages(execution)
    fan_outs = [line for line in lines if line.startswith("dispatcher.fan_out")]
    assert len(fan_outs) == 3
    assert "primary:risk" in fan_outs[0] and "primary:estimate" in fan_outs[0]
    assert fan_outs[1] == "dispatcher.fan_out primary:research attempt=2 tool=search_api"
    assert fan_outs[2] == "dispatcher.fan_out backup:research attempt=1 tool=archive_cache"
