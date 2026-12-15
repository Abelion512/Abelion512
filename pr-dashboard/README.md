# PR dashboard

One page with every open pull request across the public Abelion512 repos:
failing checks, unresolved review threads, conflicts, drafts and how long
each one has been waiting.

- Page: https://abelion512.github.io/Abelion512/
- Feed (same data, for the fix loop): https://abelion512.github.io/Abelion512/feed.json

## How it updates

| Trigger | Where | Delay |
| --- | --- | --- |
| `pull_request_review` | repo with the PR | seconds |
| `check_suite` completed | repo with the PR | seconds |
| `workflow_run` completed (PR-triggered) | repo with the PR | seconds |
| `pull_request` opened/sync/closed | repo with the PR | seconds |
| `schedule` `*/5 * * * *` | this repo | not delivering in this repo (verified 15 Dec) |

Each watched repo runs `pr-dashboard-ping.yml`, which posts a
`repository_dispatch` (`pr-status`) here. That run collects state and
republishes the page.

## If the page goes stale

GitHub has not delivered schedule events to this repo's workflows, so the
cron is not a safety net here. The fix loop checks `feed.json`'s
`generated_at` and dispatches a rebuild when it is older than 20 minutes.
See `loop.md`.

## Setup in another repo

1. Copy `ping-workflow.yml` to `.github/workflows/pr-dashboard-ping.yml`.
2. Add the repository secret `DASHBOARD_TOKEN`: a token that can write to
   `Abelion512/Abelion512`.

No merge, label or ruleset changes. Read-only against every repo.

## Collecting

`collect.py` walks the viewer's public repos, one GraphQL query per repo:
open PRs, head-commit check rollup, review threads, mergeable state. No
dependencies beyond the Python standard library.
