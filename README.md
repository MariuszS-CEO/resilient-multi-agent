# Resilient multi-agent system

A LangGraph workflow that plans a short go/no-go brief, runs the research workers in parallel, and asks a judge for a verdict. When a worker's tool fails, conditional edges retry that worker, hand the item to a backup worker, or send it back to the planner. The judge still runs. It writes the brief when every required lane has a usable result, and a failure report when one does not.

The default model is an in-process stub, so the control flow runs locally with no API key. The same prompts can be sent to an OpenAI-compatible chat endpoint by setting environment variables.

## Graph

The diagram is the string returned by `compiled.get_graph().draw_mermaid()` for the graph built in `resilient_mas/graph.py`. The same text is checked in at `docs/graph.mmd`. Solid arrows are fixed edges. Dashed arrows are conditional. Labels on the dashed arrows are the route keys.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	planner(planner)
	dispatcher(dispatcher)
	primary_worker(primary_worker)
	backup_worker(backup_worker)
	degraded_worker(degraded_worker)
	collector(collector)
	recovery(recovery)
	retry_loop(retry_loop)
	backup_lane(backup_lane)
	judge(judge)
	__end__([<p>__end__</p>]):::last
	__start__ --> planner;
	backup_lane --> dispatcher;
	backup_worker --> collector;
	collector --> recovery;
	degraded_worker --> collector;
	dispatcher -. &nbsp;backup&nbsp; .-> backup_worker;
	dispatcher -. &nbsp;degraded&nbsp; .-> degraded_worker;
	dispatcher -. &nbsp;primary&nbsp; .-> primary_worker;
	planner --> dispatcher;
	primary_worker --> collector;
	recovery -. &nbsp;backup&nbsp; .-> backup_lane;
	recovery -. &nbsp;report&nbsp; .-> judge;
	recovery -. &nbsp;replan&nbsp; .-> planner;
	recovery -. &nbsp;retry&nbsp; .-> retry_loop;
	retry_loop --> dispatcher;
	judge --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

`dispatcher` fans out with `Send`. Each pending work item goes to `primary_worker`, `backup_worker`, or `degraded_worker`. The workers join at `collector`. `recovery` then takes one edge:

| Route | Next node | What it does |
| --- | --- | --- |
| `retry` | `retry_loop` → `dispatcher` | Same worker, next attempt, while the error is retryable and the lane still has attempts left. |
| `backup` | `backup_lane` → `dispatcher` | Primary lane is exhausted. The item moves to its backup tool (`archive_cache` for research). |
| `replan` | `planner` → `dispatcher` | Backup failed. The planner rewrites the objective and the item runs on `degraded_worker` with `local_notes`. |
| `report` | `judge` | Every item is done, the degraded lane failed, or the recovery round cap was hit. |

`retry_loop` and `backup_lane` are real nodes on the loop back to `dispatcher`. A worker catches `SimulatedAPIError` and returns it as state, so the other workers in the wave still finish and the join still happens.

## Recovery ladder

For each failed item the router applies one step:

1. Retry on the same lane when the error is retryable and `attempt < max_attempts`. Primary lanes get two attempts.
2. Move a failed primary item to the backup tool.
3. After a backup failure, mark the item `needs_replan`. The planner writes a degraded objective and sets the tool to `local_notes`.
4. After a degraded failure, or when `max_rounds` is reached with work still open, take the `report` edge. The judge names the unresolved roles and keeps findings from the lanes that succeeded.

The `recovery` scenario fails `search_api` twice, which spends the primary budget, then `archive_cache` returns a stale snapshot. Risk and estimate succeed on the first wave and are not dispatched again.

## Run

From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m resilient_mas.demo --scenario recovery
pytest
```

`pip install -r requirements.txt` works too. `pytest` puts the repo root on `sys.path`, so the suite does not need an editable install.

| Scenario | Failure script | Verdict |
| --- | --- | --- |
| `recovery` | `search_api` returns HTTP 503 twice | `degraded_pass` from the archive cache |
| `replan` | `search_api` and `archive_cache` keep failing | `degraded_pass` from the local runbook |
| `collapse` | those tools plus `local_notes` fail | `failed`, with a failure report |
| `happy` | no injected failures | `pass`, and the fallback edges are not taken |

```bash
python -m resilient_mas.demo --scenario replan
python -m resilient_mas.demo --scenario collapse
python -m resilient_mas.demo --scenario happy
python -m resilient_mas.diagram
```

### Optional remote model

`LLM_PROVIDER` defaults to `stub`. A remote model is opt-in:

```bash
export LLM_PROVIDER=openai
export OPENAI_API_KEY=sk-...
export OPENAI_MODEL=gpt-4o-mini
export OPENAI_BASE_URL=https://api.openai.com/v1
```

`OPENAI_MODEL` and `OPENAI_BASE_URL` have those defaults. The planner and the judge ask for a single JSON object. If the response is not usable JSON, or the judge's verdict disagrees with the tool results, the graph keeps the built-in plan and the local verdict and writes that down in the trace.

## Sample trace

`traces/recovery-trace.log` is the stdout of:

```bash
python -m resilient_mas.demo --scenario recovery --log traces/recovery-trace.log
```

The research tool returns HTTP 503. Recovery retries it, the second call fails the same way, the backup worker reads `archive_cache`, and the judge records `degraded_pass`.

```text
2026-11-30T23:14:20.433Z planner.initial items=research,risk,estimate
2026-11-30T23:14:20.433Z dispatcher.fan_out primary:research attempt=1 tool=search_api | primary:risk attempt=1 tool=risk_matrix | primary:estimate attempt=1 tool=effort_model
2026-11-30T23:14:20.434Z worker.primary id=research thread=ThreadPoolExecutor-1_0 lane=primary attempt=1 tool=search_api status=error retryable=true error="search_api returned HTTP 503 Service Unavailable"
2026-11-30T23:14:20.434Z worker.primary id=risk thread=ThreadPoolExecutor-1_0 lane=primary attempt=1 tool=risk_matrix status=ok
2026-11-30T23:14:20.434Z worker.primary id=estimate thread=ThreadPoolExecutor-1_0 lane=primary attempt=1 tool=effort_model status=ok
2026-11-30T23:14:20.435Z collector.summary ok=risk,estimate failed=research
2026-11-30T23:14:20.435Z recovery.decision action=retry round=1 reason="research: attempt 1 failed (search_api returned HTTP 503 Service Unavailable); scheduling attempt 2 of 2"
2026-11-30T23:14:20.436Z fallback.enter path=retry_loop
2026-11-30T23:14:20.436Z dispatcher.fan_out primary:research attempt=2 tool=search_api
2026-11-30T23:14:20.436Z worker.primary id=research thread=MainThread lane=primary attempt=2 tool=search_api status=error retryable=true error="search_api returned HTTP 503 Service Unavailable"
2026-11-30T23:14:20.436Z collector.summary ok=- failed=research
2026-11-30T23:14:20.437Z recovery.decision action=backup round=2 reason="research: primary lane exhausted (search_api returned HTTP 503 Service Unavailable); backup tool archive_cache"
2026-11-30T23:14:20.437Z fallback.enter path=backup_lane
2026-11-30T23:14:20.437Z dispatcher.fan_out backup:research attempt=1 tool=archive_cache
2026-11-30T23:14:20.437Z worker.backup id=research thread=MainThread lane=backup attempt=1 tool=archive_cache status=ok
2026-11-30T23:14:20.438Z collector.summary ok=research failed=-
2026-11-30T23:14:20.438Z recovery.decision action=report round=3 reason="every work item completed"
2026-11-30T23:14:20.438Z judge.verdict verdict=degraded_pass

verdict=degraded_pass

### research (backup, attempt 1, tool archive_cache)
Archive cache (snapshot age: 14 days): billing still shares the monolith database and the weekly release train. The snapshot predates the latest refund-workflow note, so treat invoice-ownership details as stale. Matched query: Find the current billing boundaries, datastore ownership, and release constraints. Task: Prepare a go/no-go brief for extracting the billing service from the monolith into its own deployable.

- research lane=primary attempt=1 tool=search_api: search_api returned HTTP 503 Service Unavailable
- research lane=primary attempt=2 tool=search_api: search_api returned HTTP 503 Service Unavailable

Use the findings above with the backup or degraded sources named in the section headings. Re-run live search before a final go decision.
```

## Layout

```
resilient_mas/graph.py       StateGraph: nodes and edges
resilient_mas/planning.py    lanes, escalation, conditional routers
resilient_mas/tools.py       tool handlers and the failure script
resilient_mas/llm.py         stub model and the optional chat client
resilient_mas/reporting.py   verdict and the brief or failure report
resilient_mas/demo.py        command line
resilient_mas/diagram.py     Mermaid export from the compiled graph
traces/recovery-trace.log    output of the recovery demo
docs/graph.mmd               draw_mermaid() output
tests/                       recovery, replan, collapse, happy path, graph shape
```

## Tests

`pytest` runs the recovery path, the replan path, the all-lanes-failed report, the round cap, and the happy path. It also checks that the conditional edges on the compiled graph match the diagram, that `docs/graph.mmd` and the diagram in this file match `draw_mermaid()`, and that `traces/recovery-trace.log` matches a fresh recovery run (timestamps and thread names aside).

Regenerate the diagram with:

```bash
python -m resilient_mas.diagram > docs/graph.mmd
```
