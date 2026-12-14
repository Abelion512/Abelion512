# Fix loop contract

The loop reads https://abelion512.github.io/Abelion512/feed.json — the same
feed the page renders. No scraping, no second source.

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
