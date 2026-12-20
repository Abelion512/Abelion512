# Fix loop contract

The loop reads `pr-dashboard/dist/feed.json` — the same feed the page renders.
No scraping, no second source. `pr-dashboard/loop.py` runs inside the dashboard
workflow on every schedule, dispatch and ping, right after the collector.

## What the loop does by itself

| Case | Action | Where it shows |
| --- | --- | --- |
| branch is `BEHIND` its base and has no red checks | `PUT /pulls/{n}/update-branch` | page → Tindakan loop → `update branch · ok` |
| red checks | nothing automatic; the exact check names go in the log | `cek merah · skip · butuh agent: …` |
| conflict with base | nothing automatic; needs a rebase decision | `konflik · skip · butuh rebase manual` |
| unresolved threads | nothing automatic; each thread needs an answer | `thread · skip · N thread butuh jawaban agent` |
| nothing wrong | not logged | — |

Everything the loop could not do is written down with its reason. A silent
skip is a bug.

## What needs the agent (not the workflow)

Reading a failing check's log and pushing a real fix, answering a review
thread, and resolving a conflict all need judgement, so they belong to the
agent loop, not to `loop.py`. Order of work stays:

1. `failing_checks` not empty: read the failing check's log, fix the cause.
2. conflict: rebase the PR branch on its base.
3. `unresolved_threads` > 0: answer or fix the thread, then resolve it.
4. Nothing left in those three: leave the PR alone.

Never work on a draft PR unless its red checks are on a branch someone needs.

## Groups on the page

Each PR lands in exactly one, with one line saying why:

- **siap merge** — every check green, no pending run, no open thread, no conflict, not a draft.
- **antri** — nothing to fix; waiting on checks to finish, on a review, or it is still a draft.
- **perlu fix** — a red check or a conflict with its base.
- **perlu solve comments** — an unresolved thread or a review asking for changes.

Conflicts are a marker (`konflik` tag + counter), not a fifth group.

## Rules

- Fix on the PR's own branch (`head_ref`). Never push to a default branch.
- Never merge. Merging stays with Abelion. Stellarium is never merged.
- Never change rulesets or branch protection.
- Never weaken, skip or delete a test to make a check green.
- A red check caused by another bot's finding (Kilo, SonarCloud, Socket) is a
  real finding: fix the code, do not dismiss the bot.
- If the fix needs a product decision, comment on the PR with the finding and
  what you would do, and move on.
- After pushing, re-read the feed for that PR. A check is only fixed when the
  feed shows it gone from `failing_checks`.

## Reporting

One line per PR touched: repo, number, what was red, what changed, what the
feed says now. Anything left red goes in the same report with its reason. The
same lines are on the page under **Tindakan loop** and in the run's job
summary.
