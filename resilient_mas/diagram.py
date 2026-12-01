"""Mermaid export taken from the compiled LangGraph graph."""

from __future__ import annotations

from resilient_mas.graph import build_graph


def mermaid() -> str:
    """Return draw_mermaid() for the graph the demo runs.

    Compilation does not call a model. The drawing pass reads the edges that
    were registered, including the conditional recovery edges.
    """
    graph = build_graph()
    return graph.get_graph().draw_mermaid()


def main() -> int:
    print(mermaid(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
