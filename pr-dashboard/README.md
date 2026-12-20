# PR dashboard

One page with every open pull request across the public Abelion512 repos:
which group each PR is in and why, failing check names, unresolved review
threads, conflicts, drafts and how long each one has been waiting.

- Page: https://abelion512.github.io/Abelion512/
- Feed (same data, used by the loop): https://abelion512.github.io/Abelion512/feed.json

## Groups

Each PR is in exactly one group, with one line of reason under its title:
`siap merge`, `antri`, `perlu fix`, `perlu solve comments`. A conflict is a
`konflik` marker plus a counter, not a group of its own.

## How it updates

| Trigger | Where | Delay |
| --- | --- | --- |
| `pull_request`, reviews, review comments | this repo, and the repo with the PR via ping | seconds |
| `check_suite` completed | same | seconds |
| `issue_comment` | same | seconds |
| `repository_dispatch` (`pr-status`) | pinged by every watched repo | seconds |
| `schedule` `*/10 * * * *` | this repo | minutes; safety net only |

The schedule is a net, not the mechanism: the page is normally rebuilt within
seconds of a check finishing or a review landing. If the page is ever older
than 45 minutes it says so in a banner instead of showing stale numbers as if
they were current.

## If the page goes stale

Read the banner. Two cases:

1. **"Data tidak lengkap"** — `DASHBOARD_TOKEN` was rejected by GitHub. The
   page still builds, but only this repo is visible. Replace the
   `DASHBOARD_TOKEN` secret with a live PAT (needs `repo`/`read:org` for the
   GraphQL reads, plus `contents: write` on the watched repos so the loop can
   update a branch that is behind).
2. **"Data basi"** — no successful build for over 45 minutes. Open the Actions
   tab; the failing step names the reason, and the token check prints the
   HTTP code it got.

GitHub disables a schedule after 60 days without repository activity, so the
workflow commits a heartbeat when the repo has been quiet for 30 days. Pushes
made with `GITHUB_TOKEN` do not trigger other workflows, which is why the
build and the deploy live in the same workflow.

## Setup in another repo

1. Copy `ping-workflow.yml` to `.github/workflows/pr-dashboard-ping.yml`.
2. Add the repository secret `DASHBOARD_TOKEN`: the same token the dashboard
   repo uses, able to write to `Abelion512/Abelion512`.

No merge, label or ruleset changes. Read-only against every repo apart from
the loop's `update-branch` call.

## Collecting

`collect.py` walks the viewer's public repos, one GraphQL query per repo:
open PRs, head-commit check rollup, review threads, mergeable state. No
dependencies beyond the Python standard library. The page is `page.html`,
rendered with the feed embedded in it.

_Last verified: 2026-12-20 19:0x WIB — token diganti, grup aktif._
