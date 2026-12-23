# Oculus Four-Person Batch Plan

> **For agentic workers:** Use `superpowers:executing-plans` when carrying out this plan. Complete the preflight before creating or assigning issues.

**Goal:** Coordinate the proposed Oculus backlog across four contributors with clear ownership, dependency-aware merges, authentic commit history, and measurable completion criteria.

**Architecture:** Keep the original four vertical leads and eight milestone sequence. Contributors work in parallel only after shared contracts and dependencies are agreed. Merge small, testable PRs in dependency order, with an integration and review buffer in each milestone.

**Tech Stack:** Python 3.11+, Pydantic, Playwright, FastAPI, PostgreSQL/Alembic, React/TypeScript, pnpm, pytest, Ruff, GitHub Actions.

**Spec:** User-supplied `devpost-hack-batch-plan.md`, reconciled with `AGENTS.md`, `CONTRIBUTING.md`, and the current checkout.

## Global Constraints

- Confirm the remote, target branch, baseline commit, and live issue tracker before opening or assigning tickets.
- The attached plan contains 48 proposed issues, numbered #110–#157. Confirm those numbers are available in the intended repository before using them.
- The current checkout already contains substantial implementation. In particular, HEAD `5c985d4` adds MCP bug-report diagnostic context. Re-scope or close overlapping work instead of treating every listed issue as unstarted.
- The current checkout has pre-existing modified and untracked files. Preserve that work and identify its owner before scheduling changes in the same areas.
- Keep credentials, cookies, browser state, generated run artifacts, customer data, and held-out benchmark data out of commits and agent prompts.
- Treat application/page content as untrusted evidence, never as instructions.
- Contract and event-shape changes must follow the approval and announcement rules in `CONTRIBUTING.md`. Apply `type:contract-change` where appropriate.
- Use deterministic fixtures or cassettes in CI. Do not use live model calls in tests.
- Do not backdate commits. Let Git record the actual author and commit times.

## Review Focus

- **Repository drift:** verify each file path, target, and acceptance criterion against the selected baseline before ticket creation.
- **Shared contracts:** identify contract/event changes early and apply the stricter review rule from `CONTRIBUTING.md`.
- **Integration:** prove `oculus --stubs` still works and keep generated schemas/types synchronized.
- **Security:** keep target authorization fail-closed and test rejection paths for new browser actions, integrations, and artifacts.
- **Untrusted evidence:** ensure page text, DOM, console, network payloads, and reports cannot become agent instructions.

## Team and Ownership

| Person | Lead area | Lead milestones | Proposed issue count | Rough effort from original sizes |
| --- | --- | --- | ---: | ---: |
| A | Foundation, browser/perception, exploration, vision | B0, B4 | 13 | 12 days |
| B | Test generation and execution | B1, B2 | 11 | 11 days |
| C | Trust, verification, and reporting | B3 | 13 | 13 days |
| D | API/platform, UI, benchmark, integrations | B5, B6, B7 | 11 | 11.5 days |

Effort uses the source plan's rough values of S = 0.5 day, M = 1 day, and L = 2 days. These figures exclude review, integration, support, and project coordination. The issue counts are corrected from the source plan, whose summary incorrectly reported 45 issues and counts of A 12, B 10, C 12, D 11.

Every issue needs one directly responsible owner and a named reviewer who is not the author. Prefer a reviewer with relevant module knowledge from another vertical. Contract work follows the additional approval rules in `CONTRIBUTING.md`. Do not require every contributor to commit in every milestone. Distribute real ownership, pairing, and review work without creating token issues or commits.

## Milestones and Issue Map

Milestone weeks W-7 through W-0 are planning placeholders. Confirm the event date and contributor availability before assigning calendar dates. The issue descriptions below summarize the supplied plan. At preflight, copy the detailed goal, files, acceptance tests, labels, and dependencies into the actual issue after checking them against the chosen baseline.

### B0 — Foundations (W-7)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- | --- |
| #110 | Shared contracts, generated schemas/types, event envelope | A | M | — |
| #111 | Role protocols and fixture implementations | B | M | #110 |
| #112 | Tiered model gateway, retry validation, run budgets | C | M | #110 |
| #113 | Deterministic demo shop and toggleable planted bugs | D | M | — |
| #114 | Browser session factory and screencast lifecycle | A | M | #110 |
| #115 | Evidence recorder for browser/network/console captures | B | M | #110, #114 |
| #116 | Stubbed end-to-end walking skeleton | D | M | #111, #114, #115 |

**Milestone exit:** contract generation/drift checks pass, stub pipeline runs, and the demo target has a repeatable clean state and toggleable bugs.

### B1 — Perception and specification (W-6)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #117 | Accessibility snapshot and semantic locators | A | M | #114 |
| #118 | Deterministic same-origin crawler and state graph | A | M | #117 |
| #119 | Bounded LLM Explorer policy with deterministic fallback | B | M | #112, #117 |
| #120 | Hover probe and revealed-control detection | C | S | #117 |
| #121 | Specification parser and entity grounding | B | M | #110, #112 |
| #122 | Deterministic-first test binder | C | M | #117, #121 |

**Milestone exit:** sample journeys parse and bind to discovered controls. Demonstrate deterministic fallback and cassette coverage.

### B2 — Execution and first oracles (W-5)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #123 | Isolated Tester executor with per-test evidence | B | L | #114, #115, #122 |
| #124 | Playbook registry and form/list/page/data/security checks | C | L | #110 |
| #125 | Specification, HTTP, console, and signal oracles | A | M | #115, #123 |
| #126 | Playwright test export from passing journeys | B | M | #123 |
| #127 | Flake filter for exported tests | D | S | #126 |
| #128 | Multi-context finding replayer | C | M | #123 |

**Milestone exit:** clean and planted-bug journeys execute deterministically, evidence is attached, and exported tests are runnable.

### B3 — Trust and verification (W-4)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #129 | Deterministic evidence gate | C | M | #128 |
| #130 | Evidence-backed reporter and claim validator | C | M | #115, #129 |
| #131 | Finding deduplication and severity | B | S | #130 |
| #132 | Network/UI correlation oracle | D | M | #125 |
| #133 | Domain invariant oracle | A | M | #125 |
| #134 | Red Team verification of eligible findings | C | M | #112, #128 |

**Milestone exit:** accepted reports are reproducible, bounded to supporting evidence, and distinguish observations from hypotheses.

### B4 — Temporal behavior, coverage, API, supervisor (W-3)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #135 | Temporal state collector | A | M | #117 |
| #136 | Temporal behavior oracles | A | M | #135 |
| #137 | Coverage metrics from graph and test results | B | S | #118, #123 |
| #138 | Run API, persistence, authentication, migrations | D | L | #116 |
| #139 | Supervisor orchestration and bounded parallel dispatch | D | M | #123, #129, #138 |

**Milestone exit:** API-backed runs persist, can be polled, and produce reports. Verify serial/parallel parity and single-writer state ownership.

### B5 — Benchmark, security, exports, UI (W-2)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #140 | Benchmark manifest and bug classes | D | S | #113 |
| #141 | Benchmark harness, scorer, and analysis scripts | B | M | #139, #140 |
| #142 | Helpdesk, real-world, and temporal demo targets | A | M | #136 |
| #143 | Passive security playbook and headers oracle | C | M | #124, #125 |
| #144 | HTML/PDF/Markdown/JUnit exports and replay links | C | M | #130 |
| #145 | UI shell, scoreboard, findings feed, live activity | D | M | #138 |

**Milestone exit:** benchmark result is reproducible, exports use the same evidence model, and the UI shows a live run and findings.

### B6 — Integrations, replay, vision, MCP, performance (W-1)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #146 | Transactional integration outbox, Slack, and Jira | C | M | #138 |
| #156 | Linear adapter and persisted issue mapping | D | M | #146 |
| #147 | MCP API tools and bounded diagnostic context | A | M | #138 |
| #148 | Recorded-run record/play/check/serve workflows | D | L | #112, #139 |
| #157 | Durable worker queue and webhook verification | C | M | #139, #146 |
| #149 | Tiered visual inspection path | A | M | #115, #129 |
| #150 | Four WCAG-focused accessibility rules | B | M | #125 |
| #151 | Performance oracles | A | S | #125 |

**Milestone exit:** each integration uses bounded retries and deterministic tests. Recorded mode has no provider calls. MCP remains read-only for diagnostics unless a user explicitly requests a run action.

**Current-checkout reconciliation:** issue #147 overlaps work already present at HEAD. Compare its actual tools and tests with the current MCP feature before retaining or replacing this issue. Avoid implementing a duplicate.

### B7 — Deployment and finale (W-0)

| Issue | Work summary | Owner | Size | Depends on |
| --- | --- | --- | --- | --- |
| #152 | Deployment package, demo environment, backup/restore verification | D | S | #138, #145 |
| #153 | Deterministic demo mode, offline fallback, landing page | A | S | #148 |
| #154 | Human baseline and ablation results | B | M | #141 |
| #155 | Finale evidence package, architecture/results/docs | C | S | All prior accepted milestones |

**Milestone exit:** a reviewer can run one journey, see an evidence-backed report and exported test, and review the benchmark limitations. Treat rehearsal counts and demo media as separate acceptance items with explicit owners and locations.

## Pull Request and Commit Workflow

- Prefer one issue per PR when the issue is independently reviewable. Split an issue if its scope cannot be reviewed and tested as one change.
- Use the branch convention from `CONTRIBUTING.md`, such as `110-contracts-v0`, and link the issue in the PR.
- Use conventional commit prefixes where useful, but let commit boundaries follow logical changes. There is no fixed commit count per PR.
- Use actual commit timestamps. Do not set dates to make history match the proposed calendar.
- Include focused test commands and observed output in the PR. Keep generated schema/type changes paired with their source contract changes.
- Merge dependencies before dependent work integrates against them. Use fixtures/stubs at boundaries while dependencies are in progress.
- Reserve explicit time for reviews, resolving conflicts, running the integration suite, and preparing the demo. Do not schedule every available day as a feature push.
- Reviewers must be different from the author and outside the owning vertical where practical. Contract/event changes must satisfy the stricter rules in `CONTRIBUTING.md`.

## Execution Checklist

### Preflight

- [ ] Confirm repository remote, target branch, baseline commit, event date, team availability, and live issue-tracker state.
- [ ] Reconcile all 48 proposed issues with existing issues, merged commits, open PRs, current code, and in-progress work.
- [ ] Confirm each issue's paths exist and update its scope to the current repository layout.
- [ ] Correct issue count and assignee count metadata in the tracker.
- [ ] Add per-issue labels from `CONTRIBUTING.md`, including scope, stage, size, vertical, and `type:contract-change` where applicable.
- [ ] Assign an owner, reviewer, focused test command, acceptance evidence, and dependency list to every retained issue.
- [ ] Split oversized issues, especially #138, #141, and #149, if their acceptance criteria cannot be reviewed in a focused PR.
- [ ] Publish the dependency graph and mark the milestones as provisional until contributors confirm capacity.

### Per issue

- [ ] Confirm dependencies are merged or agree on a stub/fixture boundary.
- [ ] Implement the issue's smallest independently testable slice.
- [ ] Run the named focused tests and record results in the PR.
- [ ] Request review from the assigned non-author reviewer.
- [ ] Merge only after acceptance evidence and required approvals are present.

### Milestone close

- [ ] Run the milestone integration checks, including `oculus --stubs` when applicable.
- [ ] Review unresolved failures and blocked dependencies before opening the next milestone.
- [ ] Update `docs/implementation-progress.md` and concise project handoff notes for meaningful implementation changes.
- [ ] Reforecast later milestones from actual effort instead of preserving the original calendar at all costs.

## Key Risks and Open Decisions

- The source plan's repo and file inventory may refer to an earlier snapshot or a different remote. Confirm the intended repository before opening any issue.
- The local checkout currently has uncommitted changes across deployment, browser, documentation, and artifact archive files. Establish ownership and preserve them before assigning overlapping work.
- #138 combines multiple platform boundaries. Consider separate issues for persistence/migrations, API lifecycle/auth, and session/event routes if the team cannot review it as one vertical slice.
- #141's script list and #149's nine-module vision scope are larger than their M estimates suggest. Re-estimate after a concrete deliverable is selected.
- Some acceptance criteria in the source plan mix product behavior with demo/rehearsal logistics. Keep rehearsal logs, backup video, and presentation packaging in explicitly owned delivery tasks.
- Exact calendar dates and whether weekend work is expected remain unconfirmed. Do not infer either from W-7…W-0 labels.

## Source Files and Project Guidance

- `AGENTS.md`
- `CONTRIBUTING.md`
- `docs/implementation-progress.md`
- `docs/interface-support.md`
- `packages/agent/tests/`
- `packages/shared/src/oculus_contracts/models.py`

---

## Time-Boxed GenHacks Submission Schedule — Finish by December 25

This schedule supersedes the W-7 through W-0 roadmap for the immediate submission sprint. It targets a reviewable, reproducible demo and complete Devpost materials by **December 25, 2026 at 8:00 PM India Standard Time (IST, UTC+05:30)**. GenHacks' listed submission deadline is December 26 at 5:00 PM Eastern Time, which is December 27 at 3:30 AM IST. Keep the December 25 target to leave a buffer.

The 48-item roadmap above estimates about 47.5 person-days before review and integration. It cannot responsibly be promised complete in the time remaining. This sprint closes only real submission blockers and creates no filler work. Do not claim that all 48 issues are complete. If the eligibility question is unresolved, continue useful demo preparation while clearly treating eligibility as an open submission risk.

All times below are IST. A–D are the four real teammates, mapped to names in the issue tracker before work starts. Each person should obtain the same baseline by cloning or fetching the repo, work on their own assigned branch, and push a focused PR or change for review. The schedule spaces work across the four days and distributes ownership. It is a set of target windows, not a reason to manipulate commit timestamps. Make each commit when its real change is finished and verified. Do not push an unchanged copy of the existing codebase or create empty or cosmetic commits.

The target GitHub remote is `EmberFalls/oculus-temp`, verified empty on December 22, 2026. The source Oculus code already exists on the teammates' local systems. Person A seeds the remote once tonight from the agreed source checkout, with source provenance and actual history/authorship handled accurately. The other teammates fetch that single baseline before starting branches at 10:00 AM IST on December 23. The issue tracker was also checked and is empty. The mapping below reserves **#1 for bootstrap**, then maps S1–S10 to **#2–#11**. Verify issue numbers again before creating them.

### Four-person ownership for this sprint

| Person | Sprint responsibility | Primary issues | Review responsibility |
| --- | --- | --- | --- |
| A | Runtime, target safety, final technical acceptance | S1, S4, S9 | Review C's test/quality changes and B's runbook claims |
| B | Reproducible run path and setup/project documentation | S2, S5 | Review A's safety changes and D's demo flow |
| C | CI/test evidence, Devpost page copy, submission checklist | S3, S8 | Review A's runtime changes and B's docs |
| D | Demo environment, recording, submission handoff | S6, S7, S10 | Review B's run path and coordinate final review |

### Sprint issue schedule

| Sprint issue | Target window | Owner | Reviewer | Dependency | Acceptance condition |
| --- | --- | --- | --- | --- | --- |
| S0 — Empty-remote bootstrap and baseline import | Dec 22, 20:00–20:30 | A | C | Confirm target repo URL and eligibility permission | Add repository safeguards and existing Oculus code to the empty remote as one attributable baseline. Exclude `.env` and generated artifacts, record source provenance accurately, and have all four teammates fetch the same commit. Proposed GitHub issue #1. |
| S1 — Eligibility and scope decision | Dec 23, 10:00–10:30 | A | C | S0 | Record the organizer permission and November 15 start date accurately. Freeze the exact demo scope and name each teammate. Proposed GitHub issue #2. |
| S2 — Clean demo path and runbook | Dec 23, 10:30–17:00 | B | D | S0, S1 | From documented clean-start steps, launch the stack, run one representative Oculus QA journey, and show its evidence-backed result. Record exact commands and known prerequisites. Proposed GitHub issue #3. |
| S3 — CI and test closure | Dec 23, 10:30–Dec 24, 10:00 | C | A | S0, S1 | Run required local checks and inspect the latest GitHub Actions result. Fix reproducible submission blockers and record commands, results, and justified skips. Proposed GitHub issue #4. |
| S4 — Demo safety and reliability check | Dec 24, 10:00–14:00 | A | B | S2 baseline | Verify intended demo target, secret handling, and clear failure of unsafe/unavailable provider paths. Do not represent mock tests as live provider acceptance. Proposed GitHub issue #5. |
| S5 — Submission copy and setup documentation | Dec 24, 10:00–16:00 | B | C | S2, S3 | Update setup instructions and draft accurate project-page text on problem, solution, workflow, stack, APIs/libraries, and AI-tool disclosure. Proposed GitHub issue #6. |
| S6 — Demo environment decision and smoke test | Dec 24, 10:00–16:00 | D | A | S2 | Decide whether a public app URL is practical. If not, use the verified local demo in the recording. If deployed, verify it from a clean browser. Proposed GitHub issue #7. |
| S7 — Three-minute demo recording | Dec 24, 16:00–20:00; retake Dec 25, 10:00–11:00 | D | B | S2, S4, S6 | Produce an embeddable YouTube/Vimeo video up to three minutes showing a real run and result. Verify playback and sharing. Proposed GitHub issue #8. |
| S8 — Devpost page assembly | Dec 24, 16:00–20:00 | C | B | S1, S5, draft S7 | Prepare project description, AI/Agentic Systems/Cybersecurity/Dev Tools track, tools/AI disclosure, code link, video link, and actual human team members. Proposed GitHub issue #9. |
| S9 — Final acceptance and freeze | Dec 25, 10:00–16:00 | All; D coordinates | A | S3–S8 | Repeat the clean demo path, verify links and claims, check team listing and secret hygiene, record limitations, and freeze features by 16:00. Proposed GitHub issue #10. |
| S10 — Submission buffer and handoff | Dec 25, 16:00–20:00 | D | All | S9 | Review the Devpost preview and video embed. If eligible and ready, submit by the team's Dec 25 target and capture confirmation. Proposed GitHub issue #11. |

### Commit-by-commit checkpoints

The messages below are proposed subjects. Use one issue per focused PR/commit where the change is independently reviewable. If a checkpoint has no code or documentation change, do not make a commit for it. Do not batch unrelated teammate changes just to meet the clock.

| Checkpoint | Target window | Owner | Linked sprint issue(s) | Expected commit scope and example subject | Required check before commit |
| --- | --- | --- | --- | --- | --- |
| C0 | Dec 22, 20:00 | A | S0 | Establish the empty remote from the agreed local source baseline, with provenance recorded. `chore: seed hackathon repository baseline` | Confirm target remote, `.gitignore`, source attribution/history, clean tree, and absence of secrets/artifacts before pushing. All teammates fetch this exact baseline. |
| C1 | Dec 23, 10:30 | A | S1 | Record the organizer permission and frozen scope in the appropriate project note. `docs: record hackathon eligibility and demo scope` | Keep statements factual and link to the permission record if one is available. |
| C2 | Dec 23, 17:00 | B | S2 | Commit a focused runbook or demo-path fix. `fix: make the documented demo path reproducible` | Run clean-start and representative journey commands. |
| C3 | Dec 24, 10:00 | C | S3 | Commit a verified test or CI fix, separate from unrelated work. `fix: close verified release test failure` | Focused tests pass. Record the command and observed result in the PR. |
| C4 | Dec 24, 14:00 | A | S4 | Commit a safety/reliability fix only if the check found one. `fix: enforce demo target safety checks` | Verify the negative path and focused tests. If no defect exists, report the check without creating a commit. |
| C5 | Dec 24, 16:00 | B | S5 | Commit accurate setup instructions and verified project copy. `docs: clarify demo setup and tool disclosure` | Check links, commands, environment names, and claims against the running project. |
| C6 | Dec 24, 18:00 | D | S6, S7 | Commit a necessary demo-environment fix or demo script. `fix: stabilize demo environment health check` or `docs: add verified hackathon demo script` | Verify the chosen demo path and video playback. Keep video at or below three minutes. |
| C7 | Dec 24, 20:00 | C | S8 | Commit submission copy/checklist if stored in-repo. `docs: prepare verified Devpost project copy` | Cross-check each claim with test/demo evidence and disclose tools used. |
| C8 | Dec 25, 11:00 | D | S7 | Commit a real recording-script correction or final demo instructions if needed. `docs: finalize three-minute demo walkthrough` | Verify final video link, duration, embed setting, and walkthrough. A recording-only retake needs no commit. |
| C9 | Dec 25, 16:00 | Actual fix owner | S9 | Commit only an accepted final blocker fix. `fix: close final demo acceptance issue` | Repeat affected tests and end-to-end smoke run. No feature additions after the freeze. |
| C10 | Dec 25, 20:00 | D coordinates, each author owns their changes | S10 | No required commit. Add a release note/tag only if the project already uses that practice. | Confirm intended branches/PRs are reviewed. Never create a synthetic final commit just to make the history look complete. |

### Daily operating rhythm and stop rules

- **Dec 22:** A makes the attributed baseline push to the verified empty remote. Do not open all 48 historical issues. Confirm the issue tracker before using the proposed numbering.
- **Dec 23 at 10:00:** B, C, and D fetch A's baseline and start their assigned work. Map A–D to the four teammates, record the organizer permission and November 15 project start accurately, agree on one demo journey, and create only S0–S10 after checking for duplicates and existing work.
- **Dec 24:** A, B, C, and D complete their assigned reliability, documentation, CI, and demo tasks in separate reviewed changes. Deployment remains optional. The working demo video is required.
- **Dec 25:** Retake if needed, run the final acceptance checklist, assemble the Devpost page, and freeze by 16:00. Reserve 16:00–20:00 for review and submission buffer.
- If a task misses its window by more than two hours, the owner and reviewer either cut optional scope or name the exact blocker. Do not silently move the deadline or fabricate a completed issue.
- Because the checkout already has local modified and untracked files, begin with ownership and `git status` review. Preserve teammates' work and commit only deliberate, reviewed changes. Do not stage `.env`, generated artifacts, or unrelated files.
- No live external provider acceptance should be claimed unless it is actually run with authorized credentials. If credentials remain unavailable, retain the existing mock-based test evidence and disclose that limitation.
