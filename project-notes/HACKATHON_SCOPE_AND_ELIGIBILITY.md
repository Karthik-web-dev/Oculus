# Hackathon eligibility and demo scope

## Eligibility record

- **Project start date supplied by Person A:** November 15, 2026.
- **Organizer permission:** Person A reports that the organizer granted permission to use the November 15 start date. The permission was reported in the team planning conversation. No organizer email, message link, or other evidence URL has been supplied for this note.
- **Submission status:** Keep the permission evidence with the team and attach a link here when available. Do not imply that this note itself is organizer confirmation.

## Frozen submission scope

The December 25 submission sprint is limited to a reproducible Oculus QA demonstration and accurate submission materials. It does not claim completion of the larger 48-issue product roadmap.

### Demonstration outcome

Show one end-to-end QA journey using the included local demo application and Oculus. The audience should be able to see the target behavior, the Oculus run result, and the associated evidence or reproducible test. Prefer the existing `SH-03` demo-shop bug and its documented red-to-green verification path when the clean-start run confirms it works. Person B validated the demo path in issue #3.

### In scope

- Start the documented local demo environment from a clean checkout.
- Run one representative QA journey against the included demo target.
- Show an evidence-backed finding or test result and, where the verified path supports it, demonstrate repro verification after the bug is fixed.
- Document exact prerequisites, commands, expected output, and known limitations.
- Prepare the short demo video and a truthful Devpost project page.

### Out of scope for this submission sprint

- Completing all remaining items in the original implementation dossier or the 48-issue product roadmap.
- Adding product features solely for the presentation.
- Requiring a public deployment if the verified local demo is reliable.
- Claiming live Slack, Jira, Linear, model-provider, or benchmark acceptance without corresponding real-service evidence.
- Presenting mocked integrations, fixture-only runs, or unmeasured benchmark results as live production validation.

## Ownership and review mapping

| Role | GitHub identity known here | Sprint responsibility |
| --- | --- | --- |
| Person A | `EmberFalls` | Baseline, scope record, demo safety, final technical acceptance |
| Person B | `developmentwithparth1311` | Clean demo path and runbook, setup/submission documentation |
| Person C | Not supplied | CI/test evidence and project-page copy |
| Person D | Not supplied | Demo environment, recording, and handoff |

The issue tracker uses these A–D role labels. Person B acknowledged the frozen scope in [issue #2](https://github.com/Karthik-web-dev/Oculus/issues/2#issuecomment-7961230781). Confirm the remaining teammates' identities and acknowledgements before treating the team-agreement check as complete.

## Demo validation update

Person B reported a successful clean-start `demo-shop` run, including `SH-03`, in [issue #3](https://github.com/Karthik-web-dev/Oculus/issues/3#issuecomment-7961271732). The runbook and submission-copy changes were merged through PRs #12 and #13. The demo scope remains one verified journey using recorded model responses. Live model-provider performance is outside the demonstrated scope.

## Verification notes for C0

The original baseline was `02ec840`, followed by `10590da`. The local checkout at the time of that check had tracked ignore rules and source attribution, with `.env` ignored and `.env.example` tracked. GitHub's shared `main` was observed at `ae91ca0` before this scope record was published. The shared merges were fetched before publishing this scope record.
