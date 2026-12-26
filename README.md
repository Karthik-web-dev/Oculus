<div align="center">
  <img src="packages/ui/src/oculus-logo.jpg" alt="Oculus Logo" width="320" />

  <h1>Oculus</h1>

  <p><strong>Evidence-first autonomous QA agent for web applications.</strong></p>
  <p>
    Bounded browser exploration · Deterministic replay verification · Adversarial Red Team review · Standalone Playwright repro export
  </p>

  <p>
    <a href="https://oculusdisplay.vercel.app"><strong>🌐 Live Project Page</strong></a>
    &nbsp;·&nbsp;
    <a href="https://genhacks-open.devpost.com/"><strong>🏆 Genhacks Submission</strong></a>
    &nbsp;·&nbsp;
    <a href="docs/architecture.md"><strong>📐 Architecture</strong></a>
    &nbsp;·&nbsp;
    <a href="docs/HOW_TO_RUN.md"><strong>🚀 Runbook</strong></a>
  </p>

  <p>
    <img src="https://img.shields.io/badge/Hackathon-Genhacks_2026-b6ff3b?style=for-the-badge&labelColor=0d0f13" alt="Genhacks 2026" />
    <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+" />
    <img src="https://img.shields.io/badge/TypeScript-5.x-3178C6?style=for-the-badge&logo=typescript&logoColor=white" alt="TypeScript" />
    <img src="https://img.shields.io/badge/LangGraph-12--Node_Pipeline-1C3C3C?style=for-the-badge&logo=langchain&logoColor=white" alt="LangGraph" />
    <img src="https://img.shields.io/badge/Playwright-1.63-2EAD33?style=for-the-badge&logo=playwright&logoColor=white" alt="Playwright" />
    <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
    <img src="https://img.shields.io/badge/React-18-61DAFB?style=for-the-badge&logo=react&logoColor=black" alt="React 18" />
    <img src="https://img.shields.io/badge/Vite-646CFF?style=for-the-badge&logo=vite&logoColor=white" alt="Vite" />
    <img src="https://img.shields.io/badge/Tailwind_CSS-06B6D4?style=for-the-badge&logo=tailwindcss&logoColor=white" alt="Tailwind CSS" />
    <img src="https://img.shields.io/badge/Pydantic-v2-E92063?style=for-the-badge&logo=pydantic&logoColor=white" alt="Pydantic v2" />
    <img src="https://img.shields.io/badge/PostgreSQL-4169E1?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL" />
    <img src="https://img.shields.io/badge/Redis-DC382D?style=for-the-badge&logo=redis&logoColor=white" alt="Redis" />
    <img src="https://img.shields.io/badge/SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite" />
    <img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" />
    <img src="https://img.shields.io/badge/MCP-stdio_Server-111827?style=for-the-badge" alt="MCP" />
  </p>
</div>

---

## Why Oculus?

Modern web teams ship faster than manual QA or brittle E2E suites can keep up. Most AI testing tools fail in one of two ways:

1. **Hallucinated bug reports** that waste engineering time because they cannot be reproduced.
2. **Unbounded browser agents** that treat untrusted page text as instructions, wander off-domain, or trigger destructive actions.

**Oculus** solves both by separating untrusted browser observation from deterministic execution, fail-closed safety guards, multi-browser replay verification, and standalone Playwright test export.

> **Live Showcase:** Check out our interactive project page at **[oculusdisplay.vercel.app](https://oculusdisplay.vercel.app)** — built for the **Genhacks** hackathon.

---

## Architecture & 12-Node Pipeline

Real runs execute a sequential, checkpointed 12-node LangGraph pipeline (`oculus.graph`):

```mermaid
flowchart LR
    A[1. Parse Spec] --> B[2. Explore]
    B --> C[3. Generate Tests]
    C --> D[4. Bind]
    D --> E[5. Select]
    E --> F[6. Test]
    F --> G[7. Oracles]
    G --> H[8. Evidence Gate]
    H --> I[9. Red Team]
    I --> J[10. Deduplicate]
    J --> K[11. Report]
    K --> L[12. Export .spec.ts]
```

### Core Guarantees

- **Untrusted-page boundary:** Target DOM text, console logs, and network payloads are treated strictly as untrusted evidence, never as agent instructions.
- **Fail-closed safety:** Blocks private/loopback IPs unless `OCULUS_ALLOW_PRIVATE_TARGETS=1` is explicitly set, always blocks cloud metadata and link-local addresses, enforces `OCULUS_ALLOWED_DOMAINS`, blocks destructive controls unless opted in (`OCULUS_ALLOW_DESTRUCTIVE=1`), and applies per-host action rate limits. Docker Compose adds an internal DNS-pinning egress proxy sidecar.
- **Evidence Gate & Red Team:** Candidate bugs must reproduce deterministically across fresh browser contexts before being accepted. Eligible findings undergo adversarial Red Team review using a distinct model tier (`strong_alt`).
- **Evidence-first reporting:** Every finding includes Playwright traces, screenshots, console/network logs, `rrweb` DOM replays, and an exported Playwright repro test (`tests/repro/<bug_id>.spec.ts`).
- **Persistence & integrations:** PostgreSQL + Alembic store applications, deployments, runs, bugs, schedules, test-plan snapshots, and transactional integration outboxes (**Slack**, **Jira Cloud**, **Linear**). Redis is an optional disposable cache; SQLite stores per-run LangGraph checkpoints. A local `stdio` MCP server (`oculus mcp serve`) exposes read-only report diagnostics and run controls through the authenticated API.

See [docs/architecture.md](docs/architecture.md) for persistence boundaries, security details, and service topology.

---

## Quick Start

### Prerequisites

- **Python 3.11+** (tested with Python 3.13)
- **Playwright Chromium** (`python -m playwright install chromium`) for browser runs
- **Node.js 22+ and pnpm** only if you want to run the dashboard UI
- **Docker** only if you want to run the full containerized Compose stack or OWASP Juice Shop

### 1. Install the Python packages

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

---

## Tech Stack & Key Libraries

| Layer | Technologies |
| --- | --- |
| **Runtime & API** | Python 3.11+, FastAPI, Uvicorn, WebSockets, Typer, Rich, httpx |
| **Contracts & Schemas** | Pydantic v2 (`packages/shared`), `jsonschema`, generated JSON Schemas & TypeScript types |
| **Orchestration** | LangGraph (`langgraph`, `langgraph-checkpoint-sqlite`) |
| **Browser & Evidence** | Playwright (`1.63.0`), Pillow, vendored `rrweb` DOM replay, vendored `axe-core` `4.14.1` |
| **Persistence & Cache** | SQLAlchemy 2, Alembic, PostgreSQL (`psycopg`), Redis (optional cache), SQLite (checkpoints / local dev) |
| **Dashboard UI** | React 18, TypeScript, Vite, Tailwind CSS, Zustand, `@rrweb/replay` |
| **Model & MCP Interfaces** | OpenAI-compatible `/chat/completions` gateway (Groq, OpenRouter, NVIDIA NIM, or compatible endpoints), MCP (`mcp>=2.0.1,<2.1` over `stdio`) |
| **Quality & Tooling** | pytest, pytest-asyncio, Ruff, ESLint, GitHub Actions, Docker Compose |

---

## Verification Checks

```sh
make check-schemas                                      # verify generated JSON Schemas and UI types match Pydantic models
ruff check packages/agent/src packages/shared/src       # backend lint
python -m pytest packages/shared/tests                  # shared contract tests
pnpm --filter @oculus/ui lint                            # frontend lint
pnpm --filter @oculus/ui test                            # frontend unit tests
pnpm --filter @oculus/ui build                           # TypeScript check + Vite production build
```

After editing a contract model under `packages/shared`, regenerate schemas and frontend types with `make schemas` and verify with `make check-schemas`.

---

## Repository Map

- `packages/agent`: Python runtime, LangGraph supervisor, browser instrumentation, safety guard, CLI, FastAPI server, and MCP server.
- `packages/shared`: Shared Pydantic v2 contracts and generated JSON Schemas.
- `packages/ui`: React + TypeScript dashboard and replay viewer (`docs/ui-design.md`, bundled font license in `packages/ui/public/fonts/LICENSE.txt`).
- `apps`: Bundled demo targets (`demo-shop`, `demo-helpdesk`, `sample-realworld`, `temporal-rig`, `sample-juice-shop`).
- `fixtures`: Golden walking-skeleton fixtures and recorded-model replay tapes (`fixtures/replays/`).
- `benchmarks`: Benchmark manifest and scoring scripts (`docs/benchmark.md`).
- `docs` & `project-notes`: Architecture, runbook, progress log, and handoff notes.

---
