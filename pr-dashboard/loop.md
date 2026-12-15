# Fix loop contract

The loop reads https://abelion512.github.io/Abelion512/feed.json — the same
feed the page renders. No scraping, no second source.

## Keep the page fresh

GitHub's `*/5` schedule has not fired once in this repo (verified 2026-12-15:
run numbers 1-17 contiguous, every run from push, review, PR or dispatch).
Do not trust the cron as the safety net. Instead, every time the loop wakes:

    curl -s https://abelion512.github.io/Abelion512/feed.json | jq -r .generated_at

If that timestamp is older than 20 minutes, dispatch a rebuild:

    curl -sS -X POST -H "Authorization: Bearer $TOKEN" \
      -H "Accept: application/vnd.github+json" \
      https://api.github.com/repos/Abelion512/Abelion512/dispatches \
      -d '{"event_type":"pr-status","client_payload":{"repo":"loop","event":"stale"}}'

## Order of work

1. `failing_checks` not empty: read the failing check's log, fix the cause.
2. `needs` contains `rebase`: rebase the PR branch on its base.
3. `unresolved_threads` > 0: answer or fix the thread, then resolve it.
4. Nothing left in those three: leave the PR alone.

Never work on a PR in the `draft` state unless its red checks are on a branch
someone else needs.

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
feed says now. Anything left red goes in the same report with its reason.
