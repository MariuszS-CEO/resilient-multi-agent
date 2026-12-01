"""Compile the planner → workers → judge graph.

Topology, also drawn by `graph.get_graph().draw_mermaid()`:

    planner → dispatcher → primary_worker  → collector → recovery
                        → backup_worker   ↗             ├─ retry_loop  → dispatcher
                        → degraded_worker ↗             ├─ backup_lane → dispatcher
                                                        ├─ planner     (replan loop)
                                                        └─ judge → END

`recovery` is a conditional edge. A failed worker does not abort the wave.
The collector joins whatever finished, and recovery either loops or asks the
judge for a brief or a failure report.
"""

from __future__ import annotations

import threading

from langgraph.graph import END, START, StateGraph

from resilient_mas.errors import SimulatedAPIError
from resilient_mas.jsonutil import parse_json_object
from resilient_mas.llm import (
    JUDGE_SYSTEM,
    PLANNER_SYSTEM,
    LanguageModel,
    StubLanguageModel,
)
from resilient_mas.planning import (
    FAN_OUT_PATHS,
    RECOVERY_PATHS,
    combine_routes,
    default_plan,
    degraded_objective,
    escalate,
    fan_out,
    normalize_initial_plan,
    route_recovery,
)
from resilient_mas.reporting import decide
from resilient_mas.state import GraphState, WorkItem, event, latest_by_id
from resilient_mas.tools import ToolRegistry


def build_graph(
    model: LanguageModel | None = None,
    tools: ToolRegistry | None = None,
):
    """Compile a graph closed over its model and tool registry."""
    # The compiled graph defaults to the stub. The CLI resolves LLM_PROVIDER.
    model = StubLanguageModel() if model is None else model
    tools = tools or ToolRegistry()

    def planner(state: GraphState) -> dict:
        if state.get("recovery_action") == "replan":
            return _replan(state, model)
        return _plan_initial(state, model)

    def dispatcher(state: GraphState) -> dict:
        pending = [
            (
                f"{item['lane']}:{item['id']} attempt={item['attempt']} "
                f"tool={item['tool']}"
            )
            for item in state["plan"]
            if item["status"] == "pending"
        ]
        detail = " | ".join(pending) if pending else "none"
        return {"trace": [event(f"dispatcher.fan_out {detail}")]}

    def collector(state: GraphState) -> dict:
        latest = latest_by_id(state["results"])
        plan: list[WorkItem] = []
        ok_ids: list[str] = []
        failed_ids: list[str] = []
        for raw in state["plan"]:
            item: WorkItem = dict(raw)  # type: ignore[assignment]
            result = latest.get(item["id"])
            if item["status"] in {"done", "exhausted", "needs_replan"} or result is None:
                plan.append(item)
                continue
            if result["lane"] != item["lane"] or result["attempt"] != item["attempt"]:
                plan.append(item)
                continue
            if result["status"] == "ok":
                item["status"] = "done"
                ok_ids.append(item["id"])
            else:
                item["status"] = "failed"
                failed_ids.append(item["id"])
            plan.append(item)
        summary = (
            f"collector.summary ok={','.join(ok_ids) or '-'} "
            f"failed={','.join(failed_ids) or '-'}"
        )
        return {"plan": plan, "trace": [event(summary)]}

    def recovery(state: GraphState) -> dict:
        plan = [dict(item) for item in state["plan"]]
        latest = latest_by_id(state["results"])
        failed = [item for item in plan if item["status"] == "failed"]
        nxt = state["round"] + 1
        if not failed:
            reason = "every work item completed"
            return {
                "plan": plan,
                "round": nxt,
                "recovery_action": "report",
                "recovery_reason": reason,
                "trace": [event(f"recovery.decision action=report round={nxt} reason=\"{reason}\"")],
            }
        if state["round"] >= state["max_rounds"]:
            reason = (
                "recovery round cap reached before the failed work was cleared "
                f"({', '.join(item['id'] for item in failed)})"
            )
            for item in plan:
                if item["status"] == "failed":
                    item["status"] = "exhausted"
            return {
                "plan": plan,
                "recovery_action": "report",
                "recovery_reason": reason,
                "trace": [event(f"recovery.decision action=report round={state['round']} reason=\"{reason}\"")],
            }

        routes = []
        details = []
        updated: dict[str, WorkItem] = {item["id"]: item for item in plan}  # type: ignore[misc]
        for item in failed:
            result = latest[item["id"]]
            route, revised, detail = escalate(item, result)  # type: ignore[arg-type]
            routes.append(route)
            details.append(f"{item['id']}: {detail}")
            updated[item["id"]] = revised
        action = combine_routes(routes)
        reason = "; ".join(details)
        return {
            "plan": [updated[item["id"]] for item in plan],
            "round": nxt,
            "recovery_action": action,
            "recovery_reason": reason,
            "trace": [
                event(
                    f"recovery.decision action={action} round={nxt} reason=\"{reason}\""
                )
            ],
        }

    def retry_loop(state: GraphState) -> dict:
        del state
        return {"trace": [event("fallback.enter path=retry_loop")]}

    def backup_lane(state: GraphState) -> dict:
        del state
        return {"trace": [event("fallback.enter path=backup_lane")]}

    def judge(state: GraphState) -> dict:
        payload = {
            "task": state["task"],
            "results": state["results"],
            "failures": state["failures"],
            "recovery_reason": state.get("recovery_reason", ""),
        }
        note = ""
        try:
            parsed = parse_json_object(model.complete(JUDGE_SYSTEM, _dump(payload)))
            verdict = str(parsed.get("verdict") or "")
            report = str(parsed.get("report") or "")
            local = decide(payload)
            if verdict not in {"pass", "degraded_pass", "failed"} or not report.strip():
                raise ValueError(f"invalid judge payload verdict={verdict!r}")
            if verdict != local["verdict"]:
                verdict = local["verdict"]
                report = local["report"]
                note = " judge.kept_local_verdict reason=\"model verdict contradicted the results\""
        except Exception as exc:
            local = decide(payload)
            verdict = local["verdict"]
            report = local["report"]
            note = f" judge.used_local_renderer reason=\"{_short(exc)}\""
        return {
            "verdict": verdict,
            "final_report": report,
            "trace": [event(f"judge.verdict verdict={verdict}{note}")],
        }

    builder = StateGraph(GraphState)
    builder.add_node("planner", planner)
    builder.add_node("dispatcher", dispatcher)
    builder.add_node("primary_worker", _make_worker("primary", tools))
    builder.add_node("backup_worker", _make_worker("backup", tools))
    builder.add_node("degraded_worker", _make_worker("degraded", tools))
    builder.add_node("collector", collector)
    builder.add_node("recovery", recovery)
    builder.add_node("retry_loop", retry_loop)
    builder.add_node("backup_lane", backup_lane)
    builder.add_node("judge", judge)

    builder.add_edge(START, "planner")
    builder.add_edge("planner", "dispatcher")
    builder.add_conditional_edges("dispatcher", fan_out, FAN_OUT_PATHS)
    builder.add_edge("primary_worker", "collector")
    builder.add_edge("backup_worker", "collector")
    builder.add_edge("degraded_worker", "collector")
    builder.add_edge("collector", "recovery")
    builder.add_conditional_edges("recovery", route_recovery, RECOVERY_PATHS)
    builder.add_edge("retry_loop", "dispatcher")
    builder.add_edge("backup_lane", "dispatcher")
    builder.add_edge("judge", END)
    return builder.compile()


def _plan_initial(state: GraphState, model: LanguageModel) -> dict:
    task = state["task"]
    payload = {"mode": "initial", "task": task}
    notes: list[str] = []
    try:
        parsed = parse_json_object(model.complete(PLANNER_SYSTEM, _dump(payload)))
        items, notes = normalize_initial_plan(list(parsed.get("items") or []), task)
    except Exception as exc:
        items = default_plan(task)
        notes = [f"model call failed ({_short(exc)}); used the built-in plan"]
    suffix = f" notes={'; '.join(notes)}" if notes else ""
    ids = ",".join(item["id"] for item in items)
    return {"plan": items, "trace": [event(f"planner.initial items={ids}{suffix}")]}


def _replan(state: GraphState, model: LanguageModel) -> dict:
    task = state["task"]
    failed_ids = [item["id"] for item in state["plan"] if item["status"] == "needs_replan"]
    payload = {
        "mode": "replan",
        "task": task,
        "failed_ids": failed_ids,
        "failure_summary": state.get("recovery_reason", ""),
    }
    objectives: dict[str, str] = {}
    note = ""
    try:
        parsed = parse_json_object(model.complete(PLANNER_SYSTEM, _dump(payload)))
        for raw in parsed.get("items") or []:
            role = str(raw.get("id") or raw.get("role") or "")
            objective = str(raw.get("objective") or "").strip()
            if role and objective:
                objectives[role] = objective
    except Exception as exc:
        note = f" notes=model call failed ({_short(exc)}); used built-in degraded objectives"
    plan: list[WorkItem] = []
    for raw in state["plan"]:
        item: WorkItem = dict(raw)  # type: ignore[assignment]
        if item["status"] != "needs_replan":
            plan.append(item)
            continue
        item["objective"] = objectives.get(item["id"]) or degraded_objective(item["role"], task)
        item["lane"] = "degraded"
        item["tool"] = "local_notes"
        item["attempt"] = 1
        item["max_attempts"] = 1
        item["status"] = "pending"
        plan.append(item)
    ids = ",".join(failed_ids) or "-"
    return {"plan": plan, "trace": [event(f"planner.replan items={ids}{note}")]}


def _make_worker(lane: str, tools: ToolRegistry):
    def worker(state: dict) -> dict:
        item: WorkItem = state["assignment"]
        thread = threading.current_thread().name
        try:
            output = tools.call(item["tool"], item["objective"])
        except SimulatedAPIError as exc:
            return _failure_update(item, thread, str(exc), exc.retryable)
        except Exception as exc:
            return _failure_update(item, thread, f"unexpected tool error: {_short(exc)}", False)
        result = {
            "work_id": item["id"],
            "role": item["role"],
            "lane": item["lane"],
            "attempt": item["attempt"],
            "tool": item["tool"],
            "status": "ok",
            "output": output,
            "error": "",
            "retryable": False,
        }
        line = (
            f"worker.{lane} id={item['id']} thread={thread} "
            f"lane={item['lane']} attempt={item['attempt']} tool={item['tool']} status=ok"
        )
        return {"results": [result], "trace": [event(line)]}

    worker.__name__ = f"{lane}_worker"
    return worker


def _failure_update(item: WorkItem, thread: str, error: str, retryable: bool) -> dict:
    result = {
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
    failure = {
        "work_id": item["id"],
        "role": item["role"],
        "lane": item["lane"],
        "attempt": item["attempt"],
        "tool": item["tool"],
        "error": error,
        "retryable": retryable,
    }
    line = (
        f"worker.{item['lane']} id={item['id']} thread={thread} "
        f"lane={item['lane']} attempt={item['attempt']} tool={item['tool']} "
        f"status=error retryable={str(retryable).lower()} error=\"{error}\""
    )
    return {"results": [result], "failures": [failure], "trace": [event(line)]}


def _dump(payload: dict) -> str:
    import json

    return json.dumps(payload)


def _short(exc: BaseException) -> str:
    text = str(exc).replace('"', "'").replace("\n", " ")
    return text[:240]


__all__ = ["build_graph"]
