from resilient_mas.runner import run_scenario
from resilient_mas.state import trace_message


def test_happy_path_skips_the_fallback_loop():
    execution = run_scenario("happy")
    state = execution.state
    lines = [trace_message(line) for line in state["trace"]]

    assert state["verdict"] == "pass"
    assert any("judge.verdict verdict=pass" in line for line in lines)
    assert not any("fallback.enter" in line for line in lines)
    assert not any("action=retry" in line or "action=backup" in line or "action=replan" in line for line in lines)
    assert state["failures"] == []
    assert "Live documentation" in state["final_report"]
    assert "Risk matrix" in state["final_report"]
    assert "Effort model" in state["final_report"]
    calls = [(tool, status) for tool, status, _query in execution.tools.invocations]
    assert sorted(calls) == [
        ("effort_model", "ok"),
        ("risk_matrix", "ok"),
        ("search_api", "ok"),
    ]
