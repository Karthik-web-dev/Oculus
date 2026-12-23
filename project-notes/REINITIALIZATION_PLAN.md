# Git reinitialization plan

## Scope and safeguards

The recreated `EmberFalls/Oculus` remote is empty. The local checkout is clean. The `.gitignore` excludes `.env`, dependency caches, build output, and runtime artifacts, and `.env` is currently untracked. The local author identity will be `EmberFalls <aaryan.patil.professional@gmail.com>`, which is linked to the GitHub account.

The old Git history will be replaced by a clean, phased import history. Every new commit will have the same author and committer. Commit messages will contain no co-author trailers or bot signatures. `UPSTREAM_ATTRIBUTION.md` will document the existing source repository and the original contribution history so the new commit graph does not imply that the imported code was originally written by the importer.

## Ordered commit plan

1. **Repository ignore rules** — `.gitignore` only. Commit this before other files so local secrets, dependency folders, caches, and build output stay out of the index.
2. **Workspace and build configuration** — `.dockerignore`, `.env.example`, `.gitattributes`, `.pre-commit-config.yaml`, `AGENTS.md`, `alembic.ini`, `docker-compose.yml`, `Makefile`, root package manifests and lockfiles, Python package manifests, and Docker/UI build configuration.
3. **Shared contracts** — `CONTRACTS.md`, `packages/shared/src`, and `packages/shared/schemas`. These define the types consumed by the backend and dashboard.
4. **Backend foundations and safety** — root modules under `packages/agent/src/oculus`, plus `browser`, `safety`, `perception`, and `state`. This establishes configuration, data types, browser lifecycle, target policy, and low-level page observations.
5. **QA planning and execution** — `agents`, `spec`, `oracles`, and `evidence`. These depend on shared contracts and backend foundations.
6. **Orchestration and replay** — `graph`, `supervisor`, `recorded`, `replay`, `cancellation.py`, `coverage.py`, and `incremental.py`.
7. **Persistence and API runtime** — Alembic migrations, `persistence.py`, `run_store.py`, `api`, `worker.py`, `verification_worker.py`, and PostgreSQL operations scripts.
8. **Integrations, reports, and advanced inspection** — `integrations`, `mcp`, `reporter`, `vision`, `webhooks.py`, and `cli.py`.
9. **Dashboard application shell** — `packages/ui/src`, `packages/ui/public`, and `packages/ui/index.html`.
10. **Dashboard features** — `packages/ui/components` and non-test modules in `packages/ui/lib`.
11. **Sample targets and fixtures** — `apps` and `fixtures`. The localhost-only self-signed demo certificate stays with its sample app because it is explicitly labeled for local testing and is not a production credential.
12. **Benchmark and development tools** — `benchmarks` and the remaining repository scripts.
13. **Automated tests** — `packages/agent/tests`, `packages/shared/tests`, and dashboard `*.test.ts` files.
14. **Documentation and CI** — `README.md`, `CONTRIBUTING.md`, package and operator documentation, `docs`, `project-notes`, `.github`, and `UPSTREAM_ATTRIBUTION.md`.

## Shared paths and conflict checks

- Contract changes affect backend models, generated schemas, API payloads, dashboard types, and contract tests. They are grouped before the modules that consume them.
- Persistence models and Alembic migrations must remain together, with API and worker wiring immediately afterward.
- UI source imports shared contracts and API client modules. Dashboard commits follow contracts and runtime APIs.
- Sample apps and fixtures are dependencies of integration tests, so they precede the test commit.
- `.gitignore` is committed first. No `.env`, `node_modules`, `.venv`, `.tmp`, `artifacts`, or generated build output is staged.
- No `LICENSE` file exists in the current source tree. This reinitialization will not add or invent a license.

## Acceptance checks

- New branch is `main` and has no inherited parent commit.
- `git config --local user.name` and `user.email` match the account above.
- `git log --format="%h | %an <%ae> | %s"` shows only the account as author, and `git log --format=%B` has no `Co-authored-by:` trailers.
- `.env` is ignored and absent from `git ls-files`.
- `git status` is clean after all commits.
- Push to the empty remote succeeds, then the remote branch points at local `main`.
