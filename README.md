# Oculus

Oculus is an evidence-first autonomous QA agent for web applications. It combines bounded browser exploration, deterministic test execution, an evidence-backed verification gate, adversarial Red Team review, Playwright reproduction export, and a live React dashboard in one workflow.

## Architecture and pipeline

Real runs execute a sequential, checkpointed 12-node LangGraph pipeline (`oculus.graph`):

`parse spec -> explore -> generate tests -> bind -> select -> test -> oracles -> evidence gate -> Red Team -> deduplicate -> report -> export`

- **Untrusted-page boundary:** Target DOM text, console logs, and network payloads are treated strictly as untrusted evidence, never as agent instructions.
- **Fail-closed safety:** Target authorization blocks private/loopback IPs unless `OCULUS_ALLOW_PRIVATE_TARGETS=1` is explicitly set, always blocks cloud metadata and link-local addresses, enforces `OCULUS_ALLOWED_DOMAINS`, blocks destructive controls unless opted in (`OCULUS_ALLOW_DESTRUCTIVE=1`), and applies per-host action rate limits. Docker Compose adds an internal DNS-pinning egress proxy sidecar.
- **Evidence-first reporting:** Findings are backed by Playwright traces, screenshots, console/network logs, DOM replays (`rrweb`), and exported Playwright repro tests (`tests/repro/<bug_id>.spec.ts`).
- **Persistence & integrations:** PostgreSQL + Alembic store applications, deployments, runs, bugs, schedules, test-plan snapshots, and transactional integration outboxes (Slack, Jira Cloud, Linear). Redis is an optional disposable cache; SQLite is used for per-run LangGraph checkpoints and local development fallback. A local `stdio` MCP server (`oculus mcp serve`) exposes read-only report diagnostics and run controls through the existing authenticated API.

See [docs/architecture.md](docs/architecture.md) for persistence boundaries, security details, and service topology.

## Quick start

### Prerequisites

- **Python 3.11+** (tested with Python 3.13)
- **Playwright Chromium** (`python -m playwright install chromium`) for browser runs
- **Node.js 22+ and pnpm** only if you want to run the dashboard UI
- **Docker** only if you want to run the full containerized Compose stack or OWASP Juice Shop

### 1. Install the Python packages

From the repository root:

**macOS / Linux:**

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./packages/shared
python -m pip install -e "./packages/agent[dev]"
python -m playwright install chromium
```

**Windows PowerShell:**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .\packages\shared
python -m pip install -e ".\packages\agent[dev]"
python -m playwright install chromium
```

`make setup` runs the two `pip install -e` steps inside an active virtual environment.

### 2. Run the offline walking skeleton (no browser, no API keys)

```sh
oculus --stubs --output artifacts
oculus run --stubs --output artifacts
```

`make skeleton` runs the top-level stub smoke check. To exercise built-in demo role replacements over the same contracts, run `oculus --stubs --real explorer,tester`. See [packages/agent/README.md](packages/agent/README.md) for role Protocols and component registration.

### 3. Run the verified live-browser demo (`demo-shop` with `SH-03`, no API keys)

Oculus includes a recorded-model demo mode where the target app (`apps/demo-shop/app.py` with `BUGS=DEMO`, including P0 silent order failure `SH-03`), Playwright Chromium browser, test execution, oracles, Evidence Gate, and report generation are all live while model responses come from `fixtures/replays/demo-shop.json`:

**macOS / Linux:**

```sh
OCULUS_ALLOW_PRIVATE_TARGETS=1 oculus replay play demo-shop --speed 0 --output artifacts/demo
```

**Windows PowerShell:**

```powershell
$env:OCULUS_ALLOW_PRIVATE_TARGETS = "1"
oculus replay play demo-shop --speed 0 --output artifacts/demo
```

This writes verified bug reports (`reports/bug_reports.json`, `reports/bug_report.html`), exported Playwright repro tests (`tests/repro/*.spec.ts`), gzipped DOM replays (`replays/*.json.gz`), and `events.ndjson` under `artifacts/demo/runs/<run_id>/`.

### 4. Run the interactive dashboard (API + Vite UI)

Open three terminals at the repository root (activate `.venv` in Terminals 1 and 2):

```sh
# Terminal 1: start demo-shop on http://localhost:3101
oculus replay serve demo-shop

# Terminal 2: start the FastAPI backend on http://127.0.0.1:8000
OCULUS_ALLOW_PRIVATE_TARGETS=1 uvicorn oculus.api:app --app-dir packages/agent/src --host 127.0.0.1 --port 8000

# Terminal 3: install and start the React/Vite dashboard on http://localhost:5173
pnpm install
pnpm dev
```

Open `http://localhost:5173/dashboard`, choose **Recorded runs** in the sidebar, and press **Play** on **Demo shop**.

For full CLI options, red-to-green `SH-03` verification (`oculus verify`), live LLM configuration (`OCULUS_MODEL_CHEAP_*`), Docker Compose, PostgreSQL backup/restore drills, and MCP setup, see [docs/HOW_TO_RUN.md](docs/HOW_TO_RUN.md).

## Tech stack and key libraries

| Layer | Technologies |
| --- | --- |
| Runtime & API | Python 3.11+, FastAPI, Uvicorn, WebSockets, Typer, Rich, httpx |
| Contracts & schemas | Pydantic v2 (`packages/shared`), `jsonschema`, generated JSON Schemas & TypeScript types |
| Orchestration | LangGraph (`langgraph`, `langgraph-checkpoint-sqlite`) |
| Browser & evidence | Playwright (`1.63.0`), Pillow, vendored `rrweb` DOM replay, vendored `axe-core` `4.14.1` |
| Persistence & cache | SQLAlchemy 2, Alembic, PostgreSQL (`psycopg`), Redis (optional cache), SQLite (checkpoints / local dev) |
| Dashboard UI | React 18, TypeScript, Vite, Tailwind CSS, Zustand, `@rrweb/replay` |
| Model & MCP interfaces | OpenAI-compatible `/chat/completions` gateway (Groq, OpenRouter, NVIDIA NIM, or compatible endpoints), MCP (`mcp>=2.0.1,<2.1` over `stdio`) |
| Quality & tooling | pytest, pytest-asyncio, Ruff, ESLint, GitHub Actions, Docker Compose |

## Verification checks

```sh
make check-schemas                                      # verify generated JSON Schemas and UI types match Pydantic models
ruff check packages/agent/src packages/shared/src       # backend lint
python -m pytest packages/shared/tests                  # shared contract tests
pnpm --filter @oculus/ui lint                            # frontend lint
pnpm --filter @oculus/ui test                            # frontend unit tests
pnpm --filter @oculus/ui build                           # TypeScript check + Vite production build
```

After editing a contract model under `packages/shared`, regenerate schemas and frontend types with `make schemas` and verify with `make check-schemas`.

## AI and tool disclosure

- **Runtime AI usage:** Live exploration, spec parsing, ambiguous-step binding, optional adaptive route assertions, and Red Team spec re-checks call configured OpenAI-compatible LLM endpoints through `oculus.models.ModelGateway` (strict JSON Schema validation, rate limits, and token/call budgets). Optional hosted visual hypotheses (`OCULUS_VISUAL_INSPECTION=1`) use a separate `vlm` tier. Offline `--stubs` and `oculus replay play` runs make zero external model calls.
- **Development assistance & provenance:** Source provenance is documented in [UPSTREAM_ATTRIBUTION.md](UPSTREAM_ATTRIBUTION.md), including earlier upstream commits that carry `Co-Authored-By` trailers for Claude Sonnet 5.5. AI coding assistants were also used during repository hardening, verification, and documentation updates, with all commands and tests verified locally against this checkout.

## Known limitations

- Recorded-model demos (`oculus replay play demo-shop`) exercise real browsers, oracles, and the Evidence Gate against checked-in model answers; live LLM detection, latency, and token/cost benchmarks require configured provider credentials and an independent held-out evaluation.
- Slack, Jira Cloud, and Linear integrations are verified with mocked provider test suites unless dedicated sandbox accounts and credentials are configured.
- Optional features (axe-core WCAG audits, hosted VLM visual inspection, adaptive route cases, and fault-injection profiles) are disabled by default and require explicit opt-in.
- Source-location attribution requires a pre-resolved, deployment-matched `source_map_manifest` (raw Source Map v3 VLQ parsing is not yet included).

See [project-notes/NOVELTY.md](project-notes/NOVELTY.md), [project-notes/PROGRESS.md](project-notes/PROGRESS.md), [project-notes/IMPLEMENTATION_LEFT.md](project-notes/IMPLEMENTATION_LEFT.md), and [docs/submission-copy.md](docs/submission-copy.md) for detailed status and submission copy.

## Repository map

- `packages/agent`: Python runtime, LangGraph supervisor, browser instrumentation, safety guard, CLI, FastAPI server, and MCP server.
- `packages/shared`: Shared Pydantic v2 contracts and generated JSON Schemas.
- `packages/ui`: React + TypeScript dashboard and replay viewer (`docs/ui-design.md`, bundled font license in `packages/ui/public/fonts/LICENSE.txt`).
- `apps`: Bundled demo targets (`demo-shop`, `demo-helpdesk`, `sample-realworld`, `temporal-rig`, `sample-juice-shop`).
- `fixtures`: Golden walking-skeleton fixtures and recorded-model replay tapes (`fixtures/replays/`).
- `benchmarks`: Benchmark manifest and scoring scripts (`docs/benchmark.md`).
- `docs` & `project-notes`: Architecture, runbook, progress log, and handoff notes.
