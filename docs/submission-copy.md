# Oculus — Devpost Project Submission Copy (Draft)

> Evidence-based project-page copy prepared for **S5 (#6)** and ready for final Devpost assembly in **S8 (#9)**. Every claim below corresponds to implemented code and verified checks in this repository.

## Tagline

Evidence-first autonomous QA for web applications: bounded browser exploration, deterministic replay verification, and ready-to-run Playwright repro tests.

## Problem

Modern web teams ship changes faster than manual QA or brittle end-to-end test suites can keep up. Existing AI testing tools often suffer from two opposite failure modes:

1. **Unverified hallucinated bug reports** that waste engineering time because failures cannot be reproduced cleanly or lack structured evidence.
2. **Unbounded browser agents** that treat untrusted page content as instructions, wander off-domain, or trigger destructive actions against staging/production targets.

Teams need autonomous QA that is both **safe by default** and **strictly evidence-backed**.

## Solution

**Oculus** is an evidence-first autonomous QA system for web applications. Instead of letting a model invent bug reports or click arbitrarily, Oculus separates untrusted browser observation from deterministic execution, policy enforcement, and multi-stage verification:

- **Controlled exploration & spec grounding:** Crawls same-origin routes using Playwright accessibility snapshots and semantic locators, parses user specifications into structured journeys, and binds steps deterministically before falling back to bounded LLM assistance.
- **Deterministic execution & rich capture:** Runs each test case in an isolated browser context, recording Playwright traces, step screenshots, console errors, network traffic, and `rrweb` DOM replays while redacting sensitive inputs.
- **Fail-closed safety guard:** Enforces target URL/IP authorization (blocking private/loopback IPs unless explicitly opted in with `OCULUS_ALLOW_PRIVATE_TARGETS=1` and always blocking cloud metadata/link-local addresses), domain allowlists, destructive-action blocks, and per-host action rate limits. Docker Compose isolates the agent behind an internal DNS-pinning egress proxy.
- **Evidence Gate & Red Team verification:** Candidate findings must pass deterministic replay verification in fresh browser contexts before being accepted. Eligible findings undergo adversarial Red Team review using a distinct model tier (`strong_alt`) and variation replays.
- **Actionable outputs:** Generates structured bug reports (JSON/HTML/Markdown/JUnit) with evidence-labelled causal hypotheses, exports standalone Playwright repro tests (`tests/repro/<bug_id>.spec.ts`) verifiable via `oculus verify`, and streams live run progress and DOM replays to a React dashboard.

## How it works (End-to-end workflow)

1. **Define target & spec:** Start a run via the CLI (`oculus run`), REST API (`POST /runs`), dashboard UI, scheduled interval, or signed deployment webhook.
2. **Sequential LangGraph pipeline:** Each run executes a checkpointed 12-node pipeline (`parse spec -> explore -> generate tests -> bind -> select -> test -> oracles -> evidence gate -> Red Team -> deduplicate -> report -> export`), writing per-run checkpoints to `checkpoints.sqlite3` so interrupted CLI runs can resume with `oculus resume <run_id>`.
3. **Conservative incremental selection:** When a matching deployment baseline and complete dependency map exist, Oculus identifies changed surfaces and skips unaffected cases; unknown or changed surfaces safely fall back to a full run.
4. **Live visibility & developer handoff:** The dashboard streams live agent activity (SSE), CDP screencasts (WebSocket), and `rrweb` DOM replays. Engineers can inspect bug reports in the dashboard, query bounded diagnostics over local `stdio` MCP (`oculus mcp serve`), or sync lifecycle events to Slack, Jira Cloud, and Linear through a transactional PostgreSQL outbox.

## Architecture & tech stack

- **Backend & runtime:** Python 3.11+, FastAPI, Uvicorn, WebSockets, Typer, Rich, httpx
- **Shared contracts:** Pydantic v2 (`packages/shared`), `jsonschema`, automated JSON Schema & TypeScript type generation (`scripts/generate_schemas.py`)
- **Agent orchestration:** LangGraph (`langgraph`, `langgraph-checkpoint-sqlite`)
- **Browser automation & capture:** Playwright `1.63.0` (Chromium, Firefox, WebKit), Pillow, vendored `rrweb` (`2.3.1`), vendored `axe-core` (`4.14.1`)
- **Persistence & caching:** PostgreSQL + SQLAlchemy 2 + Alembic migrations (authoritative product store), Redis (optional disposable cache), SQLite (per-run LangGraph checkpoints and local dev fallback)
- **Dashboard UI:** React 18, TypeScript, Vite, Tailwind CSS, Zustand, `@rrweb/replay`
- **Model & coding-agent interfaces:** OpenAI-compatible `/chat/completions` gateway (`oculus.models.ModelGateway`) supporting Groq, OpenRouter, NVIDIA NIM, or compatible endpoints with strict JSON Schema validation and per-run budgets; local `stdio` MCP server (`mcp>=2.0.1,<2.1`)
- **Infrastructure & CI:** Docker Compose (with DNS-pinning egress proxy sidecar and fixed-upstream `host-ingress`), GitHub Actions, pytest, Ruff, ESLint

## Verified demo workflow

From a clean checkout, Oculus supports two zero-API-key reproducible demo paths documented in [docs/HOW_TO_RUN.md](HOW_TO_RUN.md):

1. **Offline walking skeleton:** `oculus --stubs` and `oculus run --stubs` verify the role Protocol registry, contract boundaries, event stream, and artifact layout without launching a browser.
2. **Live-browser recorded-model demo (`demo-shop` with `SH-03`):** `OCULUS_ALLOW_PRIVATE_TARGETS=1 oculus replay play demo-shop --speed 0` (or via the dashboard's **Recorded runs -> Play** flow with `oculus replay serve demo-shop`) runs the real `demo-shop` target with planted bugs (`BUGS=DEMO`, including P0 `SH-03` where `POST /api/orders` returns HTTP 500 while the UI reports success), live Playwright Chromium execution, oracles, Evidence Gate, DOM replays, and Playwright repro test export using checked-in model answers (`fixtures/replays/demo-shop.json`). On clean-start verification, this completed in 177 s with 0 missing answers, 24 verified bug reports, 24 exported Playwright repro tests, 76 DOM replays, and 1,777 run events.

## AI and tool disclosure

- **Runtime AI models:** Live runs use configured OpenAI-compatible LLMs through `ModelGateway` (`cheap` tier for exploration/spec parsing/binding, `strong`/`strong_alt` tiers for independent Red Team spec re-checks, and optional `vlm` tier for opt-in visual hypotheses). All model outputs are validated against strict JSON Schemas with bounded call/token limits. Offline `--stubs` and recorded-model replay demos make no live model API calls.
- **Development tools:** Standard open-source tooling (Python, Node.js/pnpm, Playwright, Docker, Ruff, pytest, ESLint, GitHub Actions) was used alongside AI coding assistants for implementation, refactoring, test hardening, and documentation review. Earlier upstream commit provenance (including `Co-Authored-By` trailers for Claude Sonnet 5.5) is recorded in [UPSTREAM_ATTRIBUTION.md](../UPSTREAM_ATTRIBUTION.md).

## Known limitations and honest caveats

- **Recorded vs. live LLM runs:** The zero-key `demo-shop` demo uses recorded model responses while running live browsers, oracles, and the Evidence Gate. Live provider latency, token cost, and held-out benchmark recall/precision require configured model credentials and an independent evaluation split.
- **External integrations:** Slack, Jira Cloud, and Linear adapters and outbox workers are verified via mocked provider test suites; live delivery acceptance requires dedicated sandbox accounts and credentials.
- **Opt-in advanced checks:** `axe-core` WCAG audits, hosted VLM visual inspection, adaptive route cases, and fault-injection profiles (`offline`, `3g`, `race`) are off by default and require explicit opt-in configuration.
- **Source attribution:** Source-line locations on bug reports require a pre-resolved, deployment-matched `source_map_manifest`; raw Source Map v3 VLQ parsing is deferred.
