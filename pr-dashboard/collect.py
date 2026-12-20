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
REPO_TOKEN = os.environ.get("GITHUB_TOKEN") or ""
API = "https://api.github.com"
HERE = Path(__file__).resolve().parent
OUT = HERE / "dist"
LOOP_LOG = HERE / "loop-log.json"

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
          nodes {
            isResolved
            path
            comments(first: 1) { nodes { author { login } bodyText } }
          }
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
                    ... on CheckRun { name status conclusion detailsUrl startedAt completedAt }
                    ... on StatusContext { context state targetUrl createdAt }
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
    """Return (failing, pending, passing_count) from the head commit rollup.

    A re-run leaves the old failing check run on the same commit, so keep only
    the newest run per check name. Otherwise a check that failed and then
    passed still reads as red.
    """
    failing: list[str] = []
    pending: list[str] = []
    passing = 0
    commits = (pr.get("commits") or {}).get("nodes") or []
    rollup = (commits[0]["commit"].get("statusCheckRollup") if commits else None) or {}
    latest: dict[str, dict] = {}
    for ctx in (rollup.get("contexts") or {}).get("nodes") or []:
        name = ctx.get("name") or ctx.get("context") or ""
        stamp = ctx.get("completedAt") or ctx.get("startedAt") or ctx.get("createdAt") or ""
        if name not in latest or stamp > (
            latest[name].get("completedAt")
            or latest[name].get("startedAt")
            or latest[name].get("createdAt")
            or ""
        ):
            latest[name] = ctx
    for ctx in latest.values():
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


def read_threads(pr: dict) -> tuple[int, int, list]:
    threads = pr.get("reviewThreads") or {}
    nodes = threads.get("nodes") or []
    total = threads.get("totalCount") or len(nodes)
    open_threads = []
    for n in nodes:
        if n.get("isResolved"):
            continue
        first = ((n.get("comments") or {}).get("nodes") or [{}])[0]
        body = (first.get("bodyText") or "").strip().replace("\n", " ")
        open_threads.append({
            "path": n.get("path") or "",
            "author": ((first.get("author") or {}).get("login")) or "",
            "excerpt": body[:120],
        })
    return len(open_threads), total, open_threads


def shape_pr(repo: str, pr: dict, now: datetime) -> dict:
    failing, pending, passing = read_checks(pr)
    unresolved, total_threads, open_threads = read_threads(pr)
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
        "threads": open_threads,
        "priority": 0,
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
    for pr in feed["prs"]:
        pr["group"], pr["group_reason"] = group_of(pr)

    feed["loop_actions"] = []
    if LOOP_LOG.exists():
        try:
            log = json.loads(LOOP_LOG.read_text())
            feed["loop_actions"] = (log.get("actions") or [])[:12]
            feed["loop_checked_at"] = log.get("checked_at")
        except Exception as exc:  # a broken log must not take the page down
            feed["errors"].append(f"loop-log: {exc}")

    feed["summary"] = {
        "open_prs": len(feed["prs"]),
        "repos_with_prs": sum(1 for r in feed["repos"] if r.get("open_prs")),
        "failing_checks": sum(1 for p in feed["prs"] if p["failing_checks"]),
        "unresolved_threads": sum(p["unresolved_threads"] for p in feed["prs"]),
        "conflicts": sum(1 for p in feed["prs"] if "rebase" in p["needs"]),
        "drafts": sum(1 for p in feed["prs"] if p["draft"]),
        "red_check_names": sorted({c for p in feed["prs"] for c in p["failing_checks"]}),
        "groups": {g: sum(1 for p in feed["prs"] if p["group"] == g) for g in GROUPS},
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


def priority(pr: dict) -> int:
    """Higher means it needs a human sooner."""
    score = 0
    score += 40 if pr["failing_checks"] else 0
    score += 25 if "rebase" in pr["needs"] else 0
    score += 15 if pr["review_decision"] == "CHANGES_REQUESTED" else 0
    score += min(pr["unresolved_threads"], 6) * 4
    score += min(int((pr["age_hours"] or 0) / 24), 10)
    if pr["draft"]:
        score -= 10
    return score




GROUPS = ["siap merge", "antri", "perlu fix", "perlu solve comments"]


def group_of(pr: dict) -> tuple[str, str]:
    """One group and one line saying why. Every PR lands in exactly one."""
    failing = pr["failing_checks"]
    conflict = "rebase" in pr["needs"]
    pending = pr["pending_checks"]
    threads = pr["unresolved_threads"]
    review = pr["review_decision"]

    # A conflict outranks a red check: a conflicted PR cannot be merged at all,
    # so whatever its checks say is irrelevant until the conflict is gone.
    if conflict or failing:
        bits = []
        if conflict:
            bits.append("konflik dengan " + (pr.get("base_ref") or "base"))
        if failing:
            head = ", ".join(failing[:3])
            if len(failing) > 3:
                head += f" +{len(failing) - 3}"
            bits.append(f"{len(failing)} check merah: {head}")
        return "perlu fix", " + ".join(bits)

    if threads or review == "CHANGES_REQUESTED":
        if threads and review == "CHANGES_REQUESTED":
            return "perlu solve comments", f"{threads} thread belum selesai + review minta perubahan"
        if threads:
            return "perlu solve comments", f"{threads} thread belum dijawab"
        return "perlu solve comments", "review minta perubahan"

    if pending:
        return "antri", f"{len(pending)} check masih jalan"
    if pr["draft"]:
        return "antri", "masih draft"
    if pr["mergeable"] == "UNKNOWN" or pr["merge_state"] in ("", "UNKNOWN"):
        return "antri", "status merge belum dihitung GitHub"
    if review == "REVIEW_REQUIRED":
        return "antri", "nunggu review"
    return "siap merge", "semua check hijau, 0 thread, tidak konflik"


PAGE = (HERE / "page.html").read_text(encoding="utf-8")


def render(feed: dict) -> str:
    payload = json.dumps(feed, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("__FEED__", payload)


def main() -> int:
    global TOKEN
    if not TOKEN:
        print("no token", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    try:
        feed = collect(now)
    except urllib.error.HTTPError as exc:
        # A dead PAT must not leave the page frozen without saying so.
        if exc.code in (401, 403) and REPO_TOKEN and REPO_TOKEN != TOKEN:
            print(f"DASHBOARD_TOKEN rejected ({exc.code}); falling back to GITHUB_TOKEN", file=sys.stderr)
            TOKEN = REPO_TOKEN
            feed = collect(now)
            feed["auth"] = {
                "ok": False,
                "note": f"DASHBOARD_TOKEN ditolak GitHub (HTTP {exc.code}). Hanya repo ini yang terbaca.",
            }
        else:
            raise
    else:
        feed["auth"] = {"ok": True}
    for pr in feed["prs"]:
        pr["priority"] = priority(pr)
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

