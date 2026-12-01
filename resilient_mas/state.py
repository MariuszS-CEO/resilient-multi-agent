"""Graph state. Reducers concatenate worker output from a parallel wave."""

from __future__ import annotations

import operator
from datetime import datetime, timezone
from typing import Annotated, Literal, TypedDict

Lane = Literal["primary", "backup", "degraded"]
WorkStatus = Literal["pending", "done", "failed", "needs_replan", "exhausted"]
ResultStatus = Literal["ok", "error"]
RecoveryAction = Literal["retry", "backup", "replan", "report"]


class WorkItem(TypedDict):
    id: str
    role: str
    objective: str
    tool: str
    lane: Lane
    attempt: int
    max_attempts: int
    status: WorkStatus


class WorkerResult(TypedDict):
    work_id: str
    role: str
    lane: Lane
    attempt: int
    tool: str
    status: ResultStatus
    output: str
    error: str
    retryable: bool


class FailureRecord(TypedDict):
    work_id: str
    role: str
    lane: Lane
    attempt: int
    tool: str
    error: str
    retryable: bool


class GraphState(TypedDict):
    task: str
    plan: list[WorkItem]
    results: Annotated[list[WorkerResult], operator.add]
    failures: Annotated[list[FailureRecord], operator.add]
    trace: Annotated[list[str], operator.add]
    recovery_action: str
    recovery_reason: str
    round: int
    max_rounds: int
    verdict: str
    final_report: str


def initial_state(task: str, *, max_rounds: int = 8) -> GraphState:
    return {
        "task": task,
        "plan": [],
        "results": [],
        "failures": [],
        "trace": [],
        "recovery_action": "",
        "recovery_reason": "",
        "round": 0,
        "max_rounds": max_rounds,
        "verdict": "",
        "final_report": "",
    }


def event(message: str) -> str:
    """One trace line stamped at the moment the node records it."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return f"{stamp} {message}"


def latest_by_id(results: list[WorkerResult]) -> dict[str, WorkerResult]:
    latest: dict[str, WorkerResult] = {}
    for result in results:
        latest[result["work_id"]] = result
    return latest


def trace_message(line: str) -> str:
    """Drop the timestamp so tests can match events from any run."""
    _stamp, _sep, message = line.partition(" ")
    return message or line
