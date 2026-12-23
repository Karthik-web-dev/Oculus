# Oculus capabilities and differentiators

This note summarizes capabilities implemented in this repository. It describes the project’s engineering approach and does not claim academic priority or independent validation.

## Product focus

Oculus is an evidence-first QA agent for web applications. It combines controlled browser exploration, deterministic test execution, bounded model assistance, evidence review, and defect lifecycle tracking in one workflow.

## Distinctive capabilities in this codebase

- **Evidence-linked defect decisions.** Findings are reviewed against captured browser evidence, can be challenged by a Red Team step, and are exported with reproducible evidence references.
- **Bounded browser autonomy.** Target policy, domain checks, action budgets, destructive-action controls, isolated browser contexts, and explicit fault-profile authorization constrain what a run may do.
- **Conservative incremental QA.** A case is skipped only when its dependency surfaces and a matching deployment baseline are known. Unknown or changed surfaces fall back to a full run.
- **Role and profile isolation.** Named test roles reference runtime credentials, with role session storage kept in memory. Browser engine, viewport, and device profiles use separate execution contexts and stable case identities.
- **Opt-in advanced checks.** The system supports an axe-core accessibility audit, operator-driven visual baseline comparison, bounded hosted visual hypotheses, adaptive case augmentation, and explicit offline, 3G, and deterministic race campaigns.
- **Durable product operations.** PostgreSQL and Alembic back application, deployment, run, bug, verification, schedule, and integration state. Redis is used as an optional disposable cache. Transactional outbox workers support Slack, Jira, and Linear delivery.
- **Evidence-labelled explanations.** Bug reports may include a cause hypothesis with supporting and contradicting evidence references. Optional source locations are accepted only for an exact registered deployment and revision.
- **MCP access through the existing API.** A local stdio MCP server reuses Oculus API authentication and validation instead of creating a second run-control boundary.

## Validation caveats

Some visual and model-assisted capabilities are opt-in and were tested with local fixtures or fake gateways. The live-provider and held-out benchmark results are not established. Source locations currently use a bounded, pre-resolved line mapping manifest. See [PROGRESS.md](PROGRESS.md) and [IMPLEMENTATION_LEFT.md](IMPLEMENTATION_LEFT.md).
