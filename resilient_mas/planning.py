"""Plan shape, lane escalation, and the routing keys the graph conditions on."""

from __future__ import annotations

from typing import Literal

from langgraph.types import Send

from resilient_mas.state import Lane, RecoveryAction, WorkerResult, WorkItem

REQUIRED_ROLES: tuple[str, ...] = ("research", "risk", "estimate")

PRIMARY_TOOLS: dict[str, str] = {
    "research": "search_api",
    "risk": "risk_matrix",
    "estimate": "effort_model",
}

BACKUP_TOOLS: dict[str, str] = {
    "research": "archive_cache",
    "risk": "risk_matrix_cache",
    "estimate": "effort_model_cache",
}

DEGRADED_TOOL = "local_notes"

LANE_NODES: dict[Lane, str] = {
    "primary": "primary_worker",
    "backup": "backup_worker",
    "degraded": "degraded_worker",
}

# Keys differ from node ids so the compiled-graph diagram keeps the labels.
FAN_OUT_PATHS: dict[str, str] = {
    "primary": "primary_worker",
    "backup": "backup_worker",
    "degraded": "degraded_worker",
}

RECOVERY_PATHS: dict[str, str] = {
    "retry": "retry_loop",
    "backup": "backup_lane",
    "replan": "planner",
    "report": "judge",
}

RouteChoice = Literal["retry", "backup", "replan", "give_up"]
_ROUTE_PRIORITY: tuple[RouteChoice, ...] = ("replan", "backup", "retry", "give_up")


def primary_objective(role: str, task: str) -> str:
    prompts = {
        "research": "Find the current billing boundaries, datastore ownership, and release constraints.",
        "risk": "Score migration risks for extracting billing, including data coupling and on-call load.",
        "estimate": "Estimate the effort to extract billing into its own deployable.",
    }
    return f"{prompts[role]} Task: {task}"


def degraded_objective(role: str, task: str) -> str:
    return (
        f"Degraded {role} pass. Live and cached sources failed, so produce a local "
        f"checklist only. Task: {task}"
    )


def new_work_item(
    role: str,
    *,
    objective: str,
    tool: str,
    lane: Lane,
    max_attempts: int,
) -> WorkItem:
    return {
        "id": role,
        "role": role,
        "objective": objective,
        "tool": tool,
        "lane": lane,
        "attempt": 1,
        "max_attempts": max_attempts,
        "status": "pending",
    }


def default_plan(task: str) -> list[WorkItem]:
    return [
        new_work_item(
            role,
            objective=primary_objective(role, task),
            tool=PRIMARY_TOOLS[role],
            lane="primary",
            max_attempts=2,
        )
        for role in REQUIRED_ROLES
    ]


def normalize_initial_plan(raw_items: list[dict], task: str) -> tuple[list[WorkItem], list[str]]:
    """Keep a model plan only when it covers the required roles. Fill any gaps."""
    notes: list[str] = []
    by_role: dict[str, WorkItem] = {}
    for raw in raw_items:
        role = str(raw.get("role") or raw.get("id") or "")
        if role not in PRIMARY_TOOLS or role in by_role:
            continue
        objective = str(raw.get("objective") or "").strip() or primary_objective(role, task)
        tool = PRIMARY_TOOLS[role]
        if raw.get("tool") not in (None, "", tool):
            notes.append(f"{role} tool reset to {tool}")
        by_role[role] = new_work_item(
            role,
            objective=objective,
            tool=tool,
            lane="primary",
            max_attempts=2,
        )
    for role in REQUIRED_ROLES:
        if role not in by_role:
            by_role[role] = new_work_item(
                role,
                objective=primary_objective(role, task),
                tool=PRIMARY_TOOLS[role],
                lane="primary",
                max_attempts=2,
            )
            notes.append(f"{role} was missing from the model plan and was added")
    return [by_role[role] for role in REQUIRED_ROLES], notes


def escalate(item: WorkItem, result: WorkerResult) -> tuple[RouteChoice, WorkItem, str]:
    """Decide the next lane for one failed item. Returns a copy."""
    updated: WorkItem = dict(item)  # type: ignore[assignment]
    error = result["error"]
    if result["retryable"] and item["attempt"] < item["max_attempts"]:
        updated["attempt"] = item["attempt"] + 1
        updated["status"] = "pending"
        detail = (
            f"attempt {item['attempt']} failed ({error}); "
            f"scheduling attempt {updated['attempt']} of {item['max_attempts']}"
        )
        return "retry", updated, detail
    if item["lane"] == "primary":
        tool = BACKUP_TOOLS[item["role"]]
        updated["lane"] = "backup"
        updated["tool"] = tool
        updated["attempt"] = 1
        updated["max_attempts"] = 1
        updated["status"] = "pending"
        detail = f"primary lane exhausted ({error}); backup tool {tool}"
        return "backup", updated, detail
    if item["lane"] == "backup":
        updated["status"] = "needs_replan"
        detail = f"backup lane failed ({error}); planner will switch this item to the degraded path"
        return "replan", updated, detail
    updated["status"] = "exhausted"
    detail = f"degraded lane failed ({error}); no lane left"
    return "give_up", updated, detail


def combine_routes(routes: list[RouteChoice]) -> RecoveryAction:
    """One edge per wave. The strongest correction in the wave wins."""
    for choice in _ROUTE_PRIORITY:
        if choice in routes:
            return "report" if choice == "give_up" else choice
    return "report"


def fan_out(state: dict) -> list[Send]:
    sends: list[Send] = []
    for item in state.get("plan") or []:
        if item["status"] != "pending":
            continue
        node = LANE_NODES[item["lane"]]
        sends.append(Send(node, {"assignment": dict(item)}))
    if not sends:
        raise RuntimeError("dispatcher had no pending work to fan out")
    return sends


def route_recovery(state: dict) -> str:
    action = state.get("recovery_action") or ""
    if action not in RECOVERY_PATHS:
        return "report"
    return action
