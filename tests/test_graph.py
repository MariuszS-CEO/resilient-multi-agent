"""The compiled graph, the checked-in diagram, and the offline model switch."""

import json
from pathlib import Path

from resilient_mas.diagram import mermaid
from resilient_mas.graph import build_graph
from resilient_mas.llm import OpenAICompatibleModel, StubLanguageModel, build_model
from resilient_mas.runner import run_scenario

ROOT = Path(__file__).resolve().parents[1]


def test_conditional_fallback_edges_are_on_the_compiled_graph():
    drawable = build_graph().get_graph()
    edges = {(edge.source, edge.target, edge.conditional, edge.data) for edge in drawable.edges}
    assert ("planner", "dispatcher", False, None) in edges
    assert ("primary_worker", "collector", False, None) in edges
    assert ("backup_worker", "collector", False, None) in edges
    assert ("degraded_worker", "collector", False, None) in edges
    assert ("collector", "recovery", False, None) in edges
    assert ("recovery", "retry_loop", True, "retry") in edges
    assert ("recovery", "backup_lane", True, "backup") in edges
    assert ("recovery", "planner", True, "replan") in edges
    assert ("recovery", "judge", True, "report") in edges
    assert ("retry_loop", "dispatcher", False, None) in edges
    assert ("backup_lane", "dispatcher", False, None) in edges
    assert ("dispatcher", "primary_worker", True, "primary") in edges
    assert ("dispatcher", "backup_worker", True, "backup") in edges
    assert ("dispatcher", "degraded_worker", True, "degraded") in edges
    assert ("judge", "__end__", False, None) in edges


def test_readme_and_docs_embed_the_compiled_mermaid():
    drawn = mermaid()
    assert drawn == (ROOT / "docs" / "graph.mmd").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert drawn.strip() in readme
    assert "retry_loop" in drawn
    assert "backup_lane" in drawn


def test_stub_is_the_default_and_openai_is_opt_in(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert isinstance(build_model(), StubLanguageModel)

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    assert isinstance(build_model(), StubLanguageModel)

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    model = build_model()
    assert isinstance(model, OpenAICompatibleModel)
    assert model.name == "openai:gpt-4o-mini"


def test_openai_provider_requires_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    try:
        build_model()
    except RuntimeError as exc:
        assert "OPENAI_API_KEY" in str(exc)
    else:
        raise AssertionError("expected a missing-key error")


def test_openai_client_posts_chat_completions(monkeypatch):
    captured = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {"choices": [{"message": {"content": "{\"verdict\": \"pass\", \"report\": \"ok\"}"}}]}
            ).encode()

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["auth"] = request.get_header("Authorization")
        captured["body"] = json.loads(request.data.decode())
        captured["timeout"] = timeout
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    model = OpenAICompatibleModel(
        api_key="test-key",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    text = model.complete("role: judge", "{}")
    assert "verdict" in text
    assert captured["url"] == "https://example.invalid/v1/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert captured["body"]["messages"][0]["content"] == "role: judge"


def test_invalid_planner_output_still_runs(monkeypatch):
    class BrokenPlanner(StubLanguageModel):
        def complete(self, system: str, user: str) -> str:
            if system.startswith("role: planner"):
                return "this is not json"
            return super().complete(system, user)

    execution = run_scenario("happy", model=BrokenPlanner())
    lines = "\n".join(execution.state["trace"])
    assert "used the built-in plan" in lines
    assert execution.state["verdict"] == "pass"
