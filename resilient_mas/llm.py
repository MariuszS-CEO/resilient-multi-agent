"""Language-model boundary.

The default model is a deterministic stub so the graph runs with no API key.
Set LLM_PROVIDER=openai and OPENAI_API_KEY to send the same prompts to an
OpenAI-compatible chat endpoint.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Protocol

from resilient_mas.planning import (
    REQUIRED_ROLES,
    degraded_objective,
    primary_objective,
    PRIMARY_TOOLS,
)
from resilient_mas.reporting import decide

PLANNER_SYSTEM = """role: planner
You plan work for a three-lane research brief. Reply with one JSON object and no other text.
When mode is "initial", return:
{"items": [{"id": "research"|"risk"|"estimate", "role": same as id, "objective": string, "tool": "search_api"|"risk_matrix"|"effort_model"}]}
Cover every role exactly once. Use search_api for research, risk_matrix for risk, and effort_model for estimate.
When mode is "replan", return:
{"items": [{"id": string, "role": string, "objective": string, "tool": "local_notes"}]}
Include only the ids in failed_ids. Each objective must say that the live and cached sources failed and that the worker should produce a local checklist.
"""

JUDGE_SYSTEM = """role: judge
You judge a multi-agent brief. Reply with one JSON object and no other text:
{"verdict": "pass"|"degraded_pass"|"failed", "report": string}
Rules you must follow:
- pass: every required role has a latest result with status ok on the primary lane.
- degraded_pass: every required role has a latest result with status ok, and at least one of those results used the backup or degraded lane.
- failed: any required role is missing a usable result. The report must be a failure report that names the unresolved roles.
The report is markdown. Include the task, the verdict, the worker findings, the tool failures, and a recommendation.
"""


class LanguageModel(Protocol):
    name: str

    def complete(self, system: str, user: str) -> str:
        """Return the model text for a system prompt and a user message."""


class StubLanguageModel:
    """Reads the JSON user payload and returns schema-valid JSON.

    Planner and judge nodes call this through the same `complete` method a
    remote model implements, so the graph path does not special-case the stub.
    """

    name = "stub"

    def complete(self, system: str, user: str) -> str:
        payload = json.loads(user)
        if system.startswith("role: planner"):
            return json.dumps(_plan(payload))
        if system.startswith("role: judge"):
            return json.dumps(decide(payload))
        raise ValueError("stub model received an unknown system prompt")


class OpenAICompatibleModel:
    """Minimal chat-completions client. Used only when LLM_PROVIDER=openai."""

    def __init__(self, *, api_key: str, model: str, base_url: str, timeout: float = 60.0) -> None:
        self.name = f"openai:{model}"
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def complete(self, system: str, user: str) -> str:
        body = json.dumps(
            {
                "model": self._model,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
        ).encode()
        request = urllib.request.Request(
            f"{self._base_url}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                data = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise RuntimeError(f"chat completion failed with HTTP {exc.code}: {detail}") from exc
        try:
            return str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"chat completion returned an unexpected body: {data}") from exc


def build_model() -> LanguageModel:
    provider = os.environ.get("LLM_PROVIDER", "stub").strip().lower() or "stub"
    if provider == "stub":
        return StubLanguageModel()
    if provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("LLM_PROVIDER=openai requires OPENAI_API_KEY")
        return OpenAICompatibleModel(
            api_key=api_key,
            model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
            base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
            or "https://api.openai.com/v1",
        )
    raise RuntimeError(
        f"Unknown LLM_PROVIDER {provider!r}. Use 'stub' or 'openai'."
    )


def _plan(payload: dict) -> dict:
    task = str(payload.get("task") or "")
    mode = payload.get("mode")
    if mode == "replan":
        items = []
        for role in payload.get("failed_ids") or []:
            items.append(
                {
                    "id": role,
                    "role": role,
                    "objective": degraded_objective(str(role), task),
                    "tool": "local_notes",
                }
            )
        return {"items": items}
    return {
        "items": [
            {
                "id": role,
                "role": role,
                "objective": primary_objective(role, task),
                "tool": PRIMARY_TOOLS[role],
            }
            for role in REQUIRED_ROLES
        ]
    }
