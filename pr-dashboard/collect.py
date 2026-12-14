#!/usr/bin/env python3
"""Build the cross-repo PR dashboard feed and static page.

Reads every open pull request across Abelion512's public repos and records
the failing checks, unresolved review threads, conflicts, draft state and
waiting time. Writes dist/feed.json and dist/index.html.

Auth: GH_TOKEN (a token that can read the repos). Without it the run falls
back to the workflow token, which only sees the dashboard repo itself.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

OWNER = os.environ.get("DASHBOARD_OWNER", "Abelion512")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
API = "https://api.github.com"
HERE = Path(__file__).resolve().parent
OUT = HERE / "dist"

# A cancelled run is concurrency, not a defect: never report it as red.
FAILING = {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR", "STALE"}
NEUTRAL = {"SUCCESS", "NEUTRAL", "SKIPPED", "CANCELLED"}

REPOS_QUERY = """
query {
  viewer {
    login
    repositories(first: 100, ownerAffiliations: [OWNER], affiliations: [OWNER], isArchived: false) {
      nodes { nameWithOwner isPrivate isFork }
    }
  }
}
"""

PRS_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    pullRequests(states: OPEN, first: 100, orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount
      nodes {
        number
        title
        url
        isDraft
        createdAt
        updatedAt
        reviewDecision
        mergeable
        mergeStateStatus
        headRefName
        baseRefName
        author { login }
        labels(first: 20) { nodes { name } }
        reviewThreads(first: 100) {
          totalCount
          nodes { isResolved }
        }
        commits(last: 1) {
          nodes {
            commit {
              oid
              committedDate
              statusCheckRollup {
                state
                contexts(first: 100) {
                  nodes {
                    __typename
                    ... on CheckRun { name status conclusion detailsUrl }
                    ... on StatusContext { context state targetUrl }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def call(path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method="POST" if data else "GET")
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "pr-dashboard")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode())


def graphql(query: str, variables: dict) -> tuple[dict, list]:
    body = call("/graphql", {"query": query, "variables": variables})
    return body.get("data") or {}, body.get("errors") or []


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def hours_since(value: str | None, now: datetime) -> float | None:
    ts = parse_ts(value)
    return round((now - ts).total_seconds() / 3600, 1) if ts else None


def read_checks(pr: dict) -> tuple[list, list, int]:
    """Return (failing, pending, passing_count) from the head commit rollup."""
    failing: list[str] = []
    pending: list[str] = []
    passing = 0
    commits = (pr.get("commits") or {}).get("nodes") or []
    rollup = (commits[0]["commit"].get("statusCheckRollup") if commits else None) or {}
    for ctx in (rollup.get("contexts") or {}).get("nodes") or []:
        if ctx.get("__typename") == "CheckRun":
            name = ctx.get("name") or "check"
            status = (ctx.get("status") or "").upper()
            conclusion = (ctx.get("conclusion") or "").upper()
            if status != "COMPLETED":
                pending.append(name)
            elif conclusion in FAILING:
                failing.append(name)
            elif conclusion in NEUTRAL:
                passing += 1
            else:
                failing.append(name)
        else:
            name = ctx.get("context") or "status"
            state = (ctx.get("state") or "").upper()
            if state in ("PENDING", ""):
                pending.append(name)
            elif state in ("FAILURE", "ERROR"):
                failing.append(name)
            else:
                passing += 1
    return failing, pending, passing


def read_threads(pr: dict) -> tuple[int, int]:
    threads = pr.get("reviewThreads") or {}
    nodes = threads.get("nodes") or []
    total = threads.get("totalCount") or len(nodes)
    unresolved = sum(1 for n in nodes if not n.get("isResolved"))
    return unresolved, total


def shape_pr(repo: str, pr: dict, now: datetime) -> dict:
    failing, pending, passing = read_checks(pr)
    unresolved, total_threads = read_threads(pr)
    mergeable = (pr.get("mergeable") or "").upper()
    state = (pr.get("mergeStateStatus") or "").upper()
    review = (pr.get("reviewDecision") or "").upper()
    draft = bool(pr.get("isDraft"))
    age = hours_since(pr.get("createdAt"), now) or 0.0
    idle = hours_since(pr.get("updatedAt"), now) or 0.0
    commits = (pr.get("commits") or {}).get("nodes") or []
    head_sha = commits[0]["commit"].get("oid") if commits else ""
    last_commit = hours_since(commits[0]["commit"].get("committedDate"), now) if commits else None

    needs: list[str] = []
    if failing:
        needs.append("fix checks")
    if unresolved:
        needs.append("answer threads")
    if review == "CHANGES_REQUESTED":
        needs.append("changes requested")
    if mergeable == "CONFLICTING" or state == "DIRTY":
        needs.append("rebase")
    if pending:
        needs.append("checks running")
    if draft:
        needs.append("draft")
    if not needs:
        needs.append("review + merge")

    return {
        "repo": repo,
        "number": pr.get("number"),
        "title": pr.get("title") or "",
        "url": pr.get("url"),
        "author": ((pr.get("author") or {}).get("login")) or "",
        "draft": draft,
        "created_at": pr.get("createdAt"),
        "updated_at": pr.get("updatedAt"),
        "age_hours": age,
        "idle_hours": idle,
        "last_commit_hours": last_commit,
        "head_sha": head_sha,
        "head_ref": pr.get("headRefName"),
        "base_ref": pr.get("baseRefName"),
        "mergeable": mergeable,
        "merge_state": state,
        "review_decision": review,
        "labels": [n.get("name") for n in (pr.get("labels") or {}).get("nodes") or []],
        "failing_checks": failing,
        "pending_checks": pending,
        "passing_checks": passing,
        "unresolved_threads": unresolved,
        "total_threads": total_threads,
        "needs": needs,
    }


def collect(now: datetime) -> dict:
    data, errors = graphql(REPOS_QUERY, {})
    viewer = (data.get("viewer") or {})
    login = viewer.get("login") or OWNER
    repos = []
    for node in (viewer.get("repositories") or {}).get("nodes") or []:
        full = node.get("nameWithOwner") or ""
        if not full.startswith(OWNER + "/"):
            continue
        if node.get("isPrivate"):
            continue
        repos.append(full.split("/", 1)[1])
    repos.sort()

    feed = {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "owner": OWNER,
        "viewer": login,
        "repos_scanned": len(repos),
        "repos": [],
        "prs": [],
        "errors": [str(e.get("message")) for e in errors],
    }

    for repo in repos:
        data, errs = graphql(PRS_QUERY, {"owner": OWNER, "name": repo})
        entry = {"name": repo, "url": f"https://github.com/{OWNER}/{repo}", "errors": []}
        if errs:
            entry["errors"] = [str(e.get("message")) for e in errs]
            entry["open_prs"] = 0
            feed["repos"].append(entry)
            continue
        prs = ((data.get("repository") or {}).get("pullRequests") or {})
        nodes = prs.get("nodes") or []
        entry["open_prs"] = len(nodes)
        shaped = [shape_pr(repo, pr, now) for pr in nodes]
        entry["failing"] = sum(1 for p in shaped if p["failing_checks"])
        entry["threads"] = sum(p["unresolved_threads"] for p in shaped)
        entry["conflicts"] = sum(1 for p in shaped if "rebase" in p["needs"])
        feed["repos"].append(entry)
        feed["prs"].extend(shaped)

    feed["prs"].sort(key=lambda p: (-(p["age_hours"] or 0), p["repo"], p["number"]))
    feed["summary"] = {
        "open_prs": len(feed["prs"]),
        "repos_with_prs": sum(1 for r in feed["repos"] if r.get("open_prs")),
        "failing_checks": sum(1 for p in feed["prs"] if p["failing_checks"]),
        "unresolved_threads": sum(p["unresolved_threads"] for p in feed["prs"]),
        "conflicts": sum(1 for p in feed["prs"] if "rebase" in p["needs"]),
        "drafts": sum(1 for p in feed["prs"] if p["draft"]),
        "red_check_names": sorted({c for p in feed["prs"] for c in p["failing_checks"]}),
    }
    return feed


def esc(value) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def ago(hours: float | None) -> str:
    if hours is None:
        return "?"
    if hours < 1:
        return f"{int(hours * 60)}m"
    if hours < 48:
        return f"{hours:.0f}h"
    return f"{hours / 24:.0f}d"


def render(feed: dict) -> str:
    s = feed["summary"]
    rows = []
    for p in feed["prs"]:
        chips = []
        shown = p["failing_checks"][:3]
        for name in shown:
            chips.append(f'<span class="chip red" title="{esc(name)}">{esc(name)}</span>')
        extra = len(p["failing_checks"]) - len(shown)
        if extra > 0:
            chips.append(
                f'<span class="chip red" title="{esc("; ".join(p["failing_checks"]))}">+{extra} more</span>'
            )
        if p["pending_checks"]:
            chips.append(f'<span class="chip wait">{len(p["pending_checks"])} running</span>')
        if p["unresolved_threads"]:
            chips.append(f'<span class="chip amber">{p["unresolved_threads"]} thread</span>')
        if "rebase" in p["needs"]:
            chips.append('<span class="chip red">conflict</span>')
        if p["draft"]:
            chips.append('<span class="chip mute">draft</span>')
        if p["review_decision"] == "CHANGES_REQUESTED":
            chips.append('<span class="chip amber">changes req</span>')
        if p["review_decision"] == "APPROVED":
            chips.append('<span class="chip green">approved</span>')
        if not chips:
            chips.append('<span class="chip green">clean</span>')
        rows.append(
            "<tr>"
            f'<td class="repo">{esc(p["repo"])}</td>'
            f'<td class="num"><a href="{esc(p["url"])}" target="_blank" rel="noopener">#{p["number"]}</a></td>'
            f'<td class="title"><a href="{esc(p["url"])}" target="_blank" rel="noopener">{esc(p["title"])}</a></td>'
            f'<td class="chips">{" ".join(chips)}</td>'
            f'<td class="age" title="opened {esc(p["created_at"])}">{ago(p["age_hours"])}</td>'
            f'<td class="age" title="last update {esc(p["updated_at"])}">{ago(p["idle_hours"])}</td>'
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="6" class="empty">No open pull requests.</td></tr>')

    repo_summary = " · ".join(
        f'<a href="{esc(r["url"])}" target="_blank" rel="noopener">{esc(r["name"])}</a> {r.get("open_prs", 0)}'
        for r in feed["repos"]
        if r.get("open_prs")
    ) or "none"

    generated = feed["generated_at"]
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>PR dashboard · {esc(feed["owner"])}</title>
<style>
:root {{ color-scheme: dark; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 24px; background: #0d1117; color: #e6edf3;
  font: 14px/1.45 ui-sans-serif, -apple-system, "Segoe UI", Roboto, sans-serif; }}
h1 {{ font-size: 18px; margin: 0 0 4px; font-weight: 600; }}
.sub {{ color: #8b949e; font-size: 12px; margin-bottom: 18px; }}
.cards {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 18px; }}
.card {{ background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 10px 14px; min-width: 110px; }}
.card b {{ display: block; font-size: 22px; font-weight: 650; }}
.card span {{ color: #8b949e; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }}
.card.red b {{ color: #f85149; }}
.card.amber b {{ color: #d29922; }}
table {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
th {{ text-align: left; color: #8b949e; font-size: 11px; text-transform: uppercase;
  letter-spacing: .04em; font-weight: 600; padding: 8px 10px; border-bottom: 1px solid #30363d; }}
td {{ padding: 9px 10px; border-bottom: 1px solid #21262d; vertical-align: top; }}
tr:hover td {{ background: #161b22; }}
a {{ color: #58a6ff; text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
.repo {{ color: #8b949e; font-size: 12px; white-space: nowrap; }}
.num a {{ font-variant-numeric: tabular-nums; color: #8b949e; }}
.title {{ overflow-wrap: anywhere; }}
.chips {{ white-space: normal; }}
.chip {{ display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 999px;
  border: 1px solid #30363d; margin: 0 4px 4px 0; max-width: 260px; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; vertical-align: top; }}
.chip.red {{ color: #ff7b72; border-color: #6e2b28; background: #2d1214; }}
.chip.amber {{ color: #e3b341; border-color: #5c4416; background: #2b2111; }}
.chip.green {{ color: #56d364; border-color: #22502e; background: #11251a; }}
.chip.wait {{ color: #8b949e; }}
.chip.mute {{ color: #6e7681; }}
.age {{ color: #8b949e; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.empty {{ color: #8b949e; text-align: center; padding: 30px; }}
.foot {{ margin-top: 16px; color: #6e7681; font-size: 12px; }}
</style>
</head>
<body>
<h1>Pull requests · {esc(feed["owner"])}</h1>
<div class="sub">Generated {esc(generated)} · rebuilt on every PR, check and review event · <a href="feed.json">feed.json</a></div>
<div class="cards">
  <div class="card"><b>{s["open_prs"]}</b><span>open PRs</span></div>
  <div class="card red"><b>{s["failing_checks"]}</b><span>with red checks</span></div>
  <div class="card amber"><b>{s["unresolved_threads"]}</b><span>open threads</span></div>
  <div class="card"><b>{s["conflicts"]}</b><span>conflicts</span></div>
  <div class="card"><b>{s["drafts"]}</b><span>drafts</span></div>
  <div class="card"><b>{s["repos_with_prs"]}</b><span>repos</span></div>
</div>
<table>
<colgroup><col style="width:104px"><col style="width:56px"><col><col style="width:330px"><col style="width:64px"><col style="width:64px"></colgroup>
<thead><tr><th>repo</th><th>PR</th><th>title</th><th>state</th><th>open</th><th>idle</th></tr></thead>
<tbody>
{chr(10).join(rows)}
</tbody>
</table>
<div class="foot">Repos with PRs: {repo_summary}</div>
</body>
</html>
"""


def main() -> int:
    if not TOKEN:
        print("no token", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    feed = collect(now)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "feed.json").write_text(json.dumps(feed, indent=2) + "\n")
    (OUT / "index.html").write_text(render(feed))
    print(
        f"{feed['summary']['open_prs']} open PRs across "
        f"{feed['summary']['repos_with_prs']} repos, "
        f"{feed['summary']['failing_checks']} with red checks"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
