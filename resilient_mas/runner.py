"""Run a scenario and format the trace that the nodes actually recorded."""

from __future__ import annotations

from dataclasses import dataclass

from resilient_mas.graph import build_graph
from resilient_mas.llm import LanguageModel, StubLanguageModel, build_model
from resilient_mas.state import GraphState, initial_state
from resilient_mas.tools import ToolRegistry

DEFAULT_TASK = (
    "Prepare a go/no-go brief for extracting the billing service "
    "from the monolith into its own deployable."
)

# Counts are how many times that tool raises HTTP 503 before it succeeds.
# The recovery demo fails live search twice, which exhausts the primary lane
# (max two attempts) and then succeeds on the backup archive.
SCENARIOS: dict[str, dict[str, int]] = {
    "happy": {},
    "recovery": {"search_api": 2},
    "replan": {"search_api": 9, "archive_cache": 9},
    "collapse": {"search_api": 9, "archive_cache": 9, "local_notes": 9},
}


@dataclass
class Execution:
    state: GraphState
    tools: ToolRegistry
    model: LanguageModel
    scenario: str
    log: str


def run_scenario(
    scenario: str = "recovery",
    *,
    task: str = DEFAULT_TASK,
    max_rounds: int = 8,
    model: LanguageModel | None = None,
    fail_times: dict[str, int] | None = None,
) -> Execution:
    if fail_times is None:
        if scenario not in SCENARIOS:
            known = ", ".join(sorted(SCENARIOS))
            raise ValueError(f"Unknown scenario {scenario!r}. Known scenarios: {known}")
        fail_times = SCENARIOS[scenario]
    model = model or build_model()
    tools = ToolRegistry(fail_times)
    graph = build_graph(model=model, tools=tools)
    state = graph.invoke(
        initial_state(task, max_rounds=max_rounds),
        {"recursion_limit": 40},
    )
    log = format_log(state, scenario=scenario, model_name=model.name, fail_times=fail_times)
    return Execution(state=state, tools=tools, model=model, scenario=scenario, log=log)


def format_log(
    state: GraphState,
    *,
    scenario: str,
    model_name: str,
    fail_times: dict[str, int],
) -> str:
    script = ",".join(f"{name}:{count}" for name, count in sorted(fail_times.items())) or "-"
    lines = [
        f"scenario={scenario}",
        f"task={state['task']}",
        f"model={model_name}",
        f"fail_times={script}",
        "---",
        *state["trace"],
        "---",
        f"verdict={state['verdict']}",
        "",
        state["final_report"].rstrip(),
        "",
    ]
    return "\n".join(lines)
