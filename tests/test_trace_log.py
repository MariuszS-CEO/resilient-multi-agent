"""The checked-in trace is the recovery demo, not a hand-written log."""

import re
from pathlib import Path

from resilient_mas.runner import run_scenario

ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = ROOT / "traces" / "recovery-trace.log"
STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z ")
THREAD = re.compile(r" thread=[^\s]+")


def _normalize(text: str) -> str:
    lines = []
    for line in text.splitlines():
        line = STAMP.sub("", line)
        line = THREAD.sub(" thread=<thread>", line)
        lines.append(line)
    return "\n".join(lines).rstrip() + "\n"


def test_checked_in_recovery_trace_matches_a_fresh_run():
    execution = run_scenario("recovery")
    checked = LOG_PATH.read_text(encoding="utf-8")
    # Worker lines in one wave can finish in either order. Compare the events,
    # not the incidental order or the thread the pool happened to use.
    assert sorted(_normalize(checked).splitlines()) == sorted(_normalize(execution.log).splitlines())
    assert "recovery.decision action=retry" in checked
    assert "recovery.decision action=backup" in checked
    assert "fallback.enter path=retry_loop" in checked
    assert "fallback.enter path=backup_lane" in checked
    assert "search_api returned HTTP 503" in checked
    assert "verdict=degraded_pass" in checked


def test_readme_trace_excerpt_is_taken_from_the_log():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    log = LOG_PATH.read_text(encoding="utf-8")
    start = readme.index("```text\n")
    excerpt = readme[start + len("```text\n") : readme.index("```", start + len("```text\n"))]
    for line in excerpt.splitlines():
        if line.strip():
            assert line in log, line
