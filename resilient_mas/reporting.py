"""Deterministic judge. The stub model returns this; a remote model is checked against it."""

from __future__ import annotations

from resilient_mas.planning import REQUIRED_ROLES
from resilient_mas.state import WorkerResult, latest_by_id


def decide(payload: dict) -> dict[str, str]:
    results: list[WorkerResult] = payload.get("results") or []
    failures: list[dict] = payload.get("failures") or []
    latest = latest_by_id(results)
    unresolved: list[str] = []
    used_fallback = False
    for role in REQUIRED_ROLES:
        result = latest.get(role)
        if result is None or result["status"] != "ok":
            unresolved.append(role)
            continue
        if result["lane"] != "primary":
            used_fallback = True
    if unresolved:
        verdict = "failed"
    elif used_fallback:
        verdict = "degraded_pass"
    else:
        verdict = "pass"
    report = render_report(
        task=str(payload.get("task") or ""),
        verdict=verdict,
        latest=latest,
        failures=failures,
        unresolved=unresolved,
        recovery_reason=str(payload.get("recovery_reason") or ""),
    )
    return {"verdict": verdict, "report": report}


def render_report(
    *,
    task: str,
    verdict: str,
    latest: dict[str, WorkerResult],
    failures: list[dict],
    unresolved: list[str],
    recovery_reason: str,
) -> str:
    lines = [
        "# Go/no-go brief",
        "",
        f"Task: {task}",
        "",
        f"Verdict: {verdict.replace('_', ' ')}",
        "",
    ]
    if verdict == "pass":
        lines.append(
            "All required lanes finished on the primary workers. "
            "The brief uses live tool output."
        )
    elif verdict == "degraded_pass":
        lines.append(
            "Every required lane produced a usable result. At least one lane "
            "recovered through a backup or degraded path, so this brief is fit "
            "to read and still needs a live-source confirmation before a final decision."
        )
    else:
        lines.append(
            "The judge is returning a failure report. Unresolved roles: "
            + ", ".join(unresolved)
            + "."
        )
        if "round cap" in recovery_reason:
            lines.append(f"Recovery stopped early: {recovery_reason}")
    lines.extend(["", "## Findings"])
    for role in REQUIRED_ROLES:
        result = latest.get(role)
        lines.append("")
        if result is None or result["status"] != "ok":
            lines.append(f"### {role}")
            lines.append("No usable output.")
            continue
        lines.append(
            f"### {role} ({result['lane']}, attempt {result['attempt']}, tool {result['tool']})"
        )
        lines.append(result["output"])
    if failures:
        lines.extend(["", "## Tool failures"])
        for failure in failures:
            lines.append(
                f"- {failure['work_id']} lane={failure['lane']} "
                f"attempt={failure['attempt']} tool={failure['tool']}: {failure['error']}"
            )
    lines.extend(["", "## Recommendation"])
    if verdict == "failed":
        lines.append(
            "Do not make the go/no-go decision from this run. "
            "Restore the failed tool path and execute the graph again."
        )
    elif verdict == "degraded_pass":
        lines.append(
            "Use the findings above with the backup or degraded sources named "
            "in the section headings. Re-run live search before a final go decision."
        )
    else:
        lines.append("The primary sources are complete enough to take this brief into review.")
    return "\n".join(lines).rstrip() + "\n"
