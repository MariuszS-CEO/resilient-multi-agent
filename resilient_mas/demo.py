"""Command line entry for a local run. No API key is required."""

from __future__ import annotations

import argparse
from pathlib import Path

from resilient_mas.diagram import mermaid
from resilient_mas.runner import DEFAULT_TASK, SCENARIOS, run_scenario


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the resilient multi-agent graph locally."
    )
    parser.add_argument(
        "--scenario",
        choices=sorted(SCENARIOS),
        default="recovery",
        help="Which tool-failure script to inject. Default: recovery.",
    )
    parser.add_argument("--task", default=DEFAULT_TASK, help="Task text handed to the planner.")
    parser.add_argument(
        "--log",
        type=Path,
        help="Write the trace log to this path as well as stdout.",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=8,
        help="Maximum recovery decisions before the judge writes a report anyway.",
    )
    parser.add_argument(
        "--mermaid",
        action="store_true",
        help="Print the Mermaid diagram of the compiled graph and exit.",
    )
    args = parser.parse_args(argv)
    if args.mermaid:
        print(mermaid(), end="")
        return 0
    execution = run_scenario(
        args.scenario,
        task=args.task,
        max_rounds=args.max_rounds,
    )
    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        args.log.write_text(execution.log, encoding="utf-8")
    print(execution.log, end="" if execution.log.endswith("\n") else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
