"""In-process tools. A registry can fail the next N calls to imitate an API outage."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping

from resilient_mas.errors import SimulatedAPIError

ToolHandler = Callable[[str], str]


def _search_api(query: str) -> str:
    return (
        "Live documentation: the billing module shares the monolith schema, "
        "the weekly release train, and the payments on-call rotation. "
        "Invoices and refunds do not have a separate datastore. "
        "A split needs an explicit data-ownership cut and a freeze on cross-module writes. "
        f"Matched query: {query}"
    )


def _archive_cache(query: str) -> str:
    return (
        "Archive cache (snapshot age: 14 days): billing still shares the monolith "
        "database and the weekly release train. The snapshot predates the latest "
        "refund-workflow note, so treat invoice-ownership details as stale. "
        f"Matched query: {query}"
    )


def _risk_matrix(query: str) -> str:
    return (
        "Risk matrix: high coupling through the shared invoice tables, medium "
        "operational risk from splitting the on-call rotation, and a migration "
        "window that must avoid the monthly billing close. "
        f"Matched query: {query}"
    )


def _risk_matrix_cache(query: str) -> str:
    return (
        "Cached risk matrix (snapshot age: 14 days): shared invoice tables are "
        "the dominant coupling. The on-call split is listed as medium risk. "
        "The snapshot does not include risks filed in the last two weeks. "
        f"Matched query: {query}"
    )


def _effort_model(query: str) -> str:
    return (
        "Effort model: large, about two quarters for a schema cut, a dual-write "
        "period, and a separate deploy pipeline. Staffing assumption is one "
        "senior engineer plus part-time reviews from payments. "
        f"Matched query: {query}"
    )


def _effort_model_cache(query: str) -> str:
    return (
        "Cached effort model (snapshot age: 14 days): still a large change, "
        "previously scored at two quarters. Staffing notes may be out of date. "
        f"Matched query: {query}"
    )


def _local_notes(query: str) -> str:
    return (
        "Degraded local runbook only. Live search and the archive cache were both "
        "unavailable. Checklist before any go decision: name a schema owner for "
        "invoices, freeze cross-module writes, and confirm the on-call handover. "
        f"Task context: {query}"
    )


HANDLERS: dict[str, ToolHandler] = {
    "search_api": _search_api,
    "archive_cache": _archive_cache,
    "risk_matrix": _risk_matrix,
    "risk_matrix_cache": _risk_matrix_cache,
    "effort_model": _effort_model,
    "effort_model_cache": _effort_model_cache,
    "local_notes": _local_notes,
}


class ToolRegistry:
    """Callable tools with a deterministic failure script.

    `fail_times` counts how many of the next calls to that tool raise
    `SimulatedAPIError` before the tool starts returning data. The counter is
    shared across workers and guarded by a lock because a wave runs concurrently.
    """

    def __init__(self, fail_times: Mapping[str, int] | None = None) -> None:
        self.fail_times = {name: int(count) for name, count in (fail_times or {}).items()}
        self._remaining = dict(self.fail_times)
        self._lock = threading.Lock()
        self.invocations: list[tuple[str, str, str]] = []

    def call(self, tool: str, query: str) -> str:
        handler = HANDLERS.get(tool)
        if handler is None:
            raise SimulatedAPIError(
                tool,
                f"unknown tool {tool}",
                retryable=False,
            )
        with self._lock:
            remaining = self._remaining.get(tool, 0)
            if remaining > 0:
                self._remaining[tool] = remaining - 1
                self.invocations.append((tool, "error", query))
                status_code = 503
            else:
                status_code = None
                self.invocations.append((tool, "ok", query))
        if status_code is not None:
            raise SimulatedAPIError(
                tool,
                f"{tool} returned HTTP {status_code} Service Unavailable",
                status_code=status_code,
                retryable=True,
            )
        return handler(query)
