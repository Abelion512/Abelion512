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


PAGE = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>PR · Abelion512</title>
<style>
  :root {
    --bg: #0b0b0d;
    --surface: #141416;
    --line: #232326;
    --text: #f2f2f4;
    --dim: #9a9aa1;
    --faint: #6b6b72;
    --accent: #0a84ff;
    --red: #ff453a;
    --amber: #ff9f0a;
    --green: #30d158;
    --radius: 14px;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body { margin: 0; background: var(--bg); color: var(--text); }
  body {
    font: 15px/1.45 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif;
    padding: 0 0 40px;
    -webkit-font-smoothing: antialiased;
  }
  .wrap { max-width: 1180px; margin: 0 auto; padding: 0 20px; }
  header {
    position: sticky; top: 0; z-index: 5;
    background: color-mix(in srgb, var(--bg) 88%, transparent);
    backdrop-filter: saturate(160%) blur(18px);
    -webkit-backdrop-filter: saturate(160%) blur(18px);
    border-bottom: 1px solid var(--line);
    padding: 16px 0 12px;
  }
  .topline { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
  h1 { font-size: 21px; letter-spacing: -0.02em; margin: 0; font-weight: 650; }
  .stamp { color: var(--faint); font-size: 12px; }
  .stats { display: flex; gap: 18px; margin: 10px 0 14px; flex-wrap: wrap; }
  .stat { font-size: 12px; color: var(--dim); }
  .stat b { display: block; font-size: 19px; color: var(--text); font-weight: 620; letter-spacing: -0.01em; }
  .stat.hot b { color: var(--red); }
  .controls { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .search { position: relative; flex: 1 1 220px; min-width: 160px; }
  .search input {
    width: 100%; background: var(--surface); border: 1px solid transparent; color: var(--text);
    border-radius: 11px; padding: 10px 12px 10px 34px; font-size: 15px; outline: none;
    -webkit-appearance: none;
  }
  .search input:focus { border-color: #3a3a3f; }
  .search svg { position: absolute; left: 11px; top: 11px; opacity: .5; }
  .repoChips { display: flex; gap: 6px; overflow-x: auto; padding: 2px 0; scrollbar-width: none; }
  .repoChips::-webkit-scrollbar { display: none; }
  .chipbtn {
    border: 0; background: var(--surface); color: var(--dim); border-radius: 999px;
    padding: 8px 13px; font-size: 13px; white-space: nowrap; cursor: pointer;
    font-family: inherit; transition: color .15s, background .15s;
  }
  .chipbtn[aria-pressed="true"] { background: #2a2a2e; color: var(--text); }
  .toggle { display: inline-flex; align-items: center; gap: 7px; font-size: 13px; color: var(--dim); cursor: pointer; user-select: none; }
  .toggle input { appearance: none; -webkit-appearance: none; width: 38px; height: 22px; border-radius: 999px;
    background: #2a2a2e; position: relative; cursor: pointer; transition: background .18s; margin: 0; }
  .toggle input::after { content: ""; position: absolute; top: 2px; left: 2px; width: 18px; height: 18px;
    border-radius: 50%; background: #fff; transition: transform .18s; }
  .toggle input:checked { background: var(--accent); }
  .toggle input:checked::after { transform: translateX(16px); }
  .head { display: grid; gap: 10px; padding: 14px 4px 8px; color: var(--faint); font-size: 11px;
    letter-spacing: .06em; text-transform: uppercase;
    grid-template-columns: 108px 56px minmax(0,1fr) 280px 74px 34px;
  }
  .row {
    display: grid; gap: 4px 10px; align-items: start;
    padding: 15px 4px; border-bottom: 1px solid var(--line);
    grid-template-columns: 108px 56px minmax(0,1fr) 280px 74px 34px;
    grid-template-areas: "repo num title state age copy";
  }
  .row:hover { background: #101013; }
  .repo { grid-area: repo; color: var(--dim); font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .num { grid-area: num; color: var(--faint); font-size: 13px; font-variant-numeric: tabular-nums; }
  .num a { color: inherit; text-decoration: none; }
  .title { grid-area: title; color: var(--text); text-decoration: none; font-size: 15px; line-height: 1.35; overflow-wrap: anywhere; }
  .title:hover { color: #fff; text-decoration: underline; text-underline-offset: 3px; }
  .state { grid-area: state; display: flex; flex-wrap: wrap; gap: 6px; }
  .age { grid-area: age; color: var(--faint); font-size: 13px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .copy { grid-area: copy; }
  .copy button {
    border: 0; background: transparent; color: var(--faint); cursor: pointer; padding: 2px 4px;
    border-radius: 8px; font-size: 12px; font-family: inherit;
  }
  .copy button:hover { color: var(--text); background: #232326; }
  .tag { font-size: 12px; padding: 3px 9px; border-radius: 999px; background: #232326; color: var(--dim);
    max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tag.red { background: rgba(255,69,58,.16); color: #ff8a80; }
  .tag.amber { background: rgba(255,159,10,.16); color: #ffc266; }
  .tag.green { background: rgba(48,209,88,.14); color: #6fe28b; }
  .tag.blue { background: rgba(10,132,255,.16); color: #7cb8ff; }
  .detail { grid-column: 3 / 5; color: var(--faint); font-size: 12.5px; line-height: 1.5; margin-top: 2px; }
  .detail span { color: var(--dim); }
  .empty { padding: 56px 0; text-align: center; color: var(--faint); }
  footer { margin-top: 22px; color: var(--faint); font-size: 12px; }
  footer a { color: var(--dim); }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
  @media (max-width: 780px) {
    header { position: static; backdrop-filter: none; -webkit-backdrop-filter: none; }
    .wrap { padding: 0 14px; }
    header { padding: 12px 0 10px; }
    h1 { font-size: 19px; }
    .stats { gap: 14px; margin: 8px 0 12px; }
    .stat b { font-size: 17px; }
    .head { display: none; }
    .row {
      grid-template-columns: minmax(0,1fr) auto;
      grid-template-areas: "repo num" "title title" "state state" "age copy";
      padding: 16px 2px; row-gap: 7px;
    }
    .title { font-size: 15.5px; }
    .detail { grid-column: 1 / -1; }
    .state { gap: 5px; }
    .tag { font-size: 11.5px; padding: 3px 8px; }
  }
  @media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
</style>
</head>
<body>
<header>
  <div class="wrap">
    <div class="topline">
      <h1>Daftar PR</h1>
      <span class="stamp" id="stamp"></span>
    </div>
    <div class="stats" id="stats"></div>
    <div class="controls">
      <label class="search">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"></circle><path d="M20 20l-3.5-3.5"></path></svg>
        <input id="q" type="search" placeholder="Cari nomor atau judul" autocomplete="off" spellcheck="false">
        <span class="sr">Cari pull request</span>
      </label>
      <label class="toggle"><input type="checkbox" id="redonly"><span>Merah saja</span></label>
      <div class="repoChips" id="repos"></div>
    </div>
  </div>
</header>
<main class="wrap">
  <div class="head"><span>repo</span><span>pr</span><span>judul</span><span>butuh</span><span>menggantung</span><span></span></div>
  <div id="list"></div>
  <footer>Feed yang sama dipakai loop perbaikan: <a href="feed.json">feed.json</a></footer>
</main>
<script id="feedData" type="application/json">__FEED__</script>
<script>
(function () {
  var feed = JSON.parse(document.getElementById("feedData").textContent);
  var state = { q: "", repo: "all", redOnly: false };
  var listEl = document.getElementById("list");
  var statsEl = document.getElementById("stats");
  var stampEl = document.getElementById("stamp");
  var reposEl = document.getElementById("repos");

  function hours(h) {
    if (h == null) return "?";
    if (h < 1) return Math.max(1, Math.round(h * 60)) + " menit";
    if (h < 48) return Math.round(h) + " jam";
    return Math.round(h / 24) + " hari";
  }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function sortKey(p) { return -(p.priority || 0); }

  function matches(p) {
    if (state.repo !== "all" && p.repo !== state.repo) return false;
    if (state.redOnly && !(p.failing_checks && p.failing_checks.length)) return false;
    if (state.q) {
      var q = state.q.toLowerCase();
      if (String(p.number).indexOf(q) < 0 && p.title.toLowerCase().indexOf(q) < 0) return false;
    }
    return true;
  }

  function isGate(n) { return /required checks pass/i.test(n); }
  function gateTag(n) {
    return '<span class="tag red" title="' + esc(n) + ' — gerbang wajib: agregat dari semua check wajib, bukan check yang lolos">gerbang wajib</span>';
  }

  function chips(p) {
    var out = [];
    (p.failing_checks || []).slice(0, 3).forEach(function (n) {
      out.push(isGate(n) ? gateTag(n) : '<span class="tag red" title="' + esc(n) + '">' + esc(n) + "</span>");
    });
    if ((p.failing_checks || []).length > 3) {
      out.push('<span class="tag red">+' + (p.failing_checks.length - 3) + "</span>");
    }
    if (p.pending_checks && p.pending_checks.length) out.push('<span class="tag">' + p.pending_checks.length + " check jalan</span>");
    if (p.unresolved_threads) out.push('<span class="tag amber">' + p.unresolved_threads + " thread</span>");
    if ((p.needs || []).indexOf("rebase") >= 0) out.push('<span class="tag red">konflik</span>');
    if (p.review_decision === "CHANGES_REQUESTED") out.push('<span class="tag amber">minta revisi</span>');
    if (p.review_decision === "APPROVED") out.push('<span class="tag green">approved</span>');
    if (p.draft) out.push('<span class="tag">draft</span>');
    if (!out.length) out.push('<span class="tag green">bersih</span>');
    return out.join("");
  }

  function detail(p) {
    var parts = [];
    var threads = p.threads || [];
    if (threads.length) {
      var t = threads.slice(0, 2).map(function (x) {
        return (x.path ? esc(x.path) : "review") + (x.author ? " · " + esc(x.author) : "");
      });
      parts.push("<span>thread:</span> " + t.join(", ") + (threads.length > 2 ? " +" + (threads.length - 2) : ""));
    }
    var rest = (p.failing_checks || []).slice(3, 7).map(function (n) { return isGate(n) ? "gerbang wajib" : n; });
    if (rest.length) {
      parts.push("<span>check merah:</span> " + esc(rest.join(", ")));
    }
    if (!parts.length) return "";
    return '<div class="detail">' + parts.join(" &nbsp;·&nbsp; ") + "</div>";
  }

  function row(p) {
    var red = p.failing_checks && p.failing_checks.length;
    return '<div class="row">' +
      '<span class="repo" title="' + esc(p.repo) + '">' + esc(p.repo) + "</span>" +
      '<span class="num"><a href="' + esc(p.url) + '">#' + p.number + "</a></span>" +
      '<a class="title" href="' + esc(p.url) + '" target="_blank" rel="noopener">' + esc(p.title) + "</a>" +
      '<span class="state">' + chips(p) + "</span>" +
      '<span class="age" title="dibuka ' + esc(p.created_at) + '">' + hours(p.age_hours) + "</span>" +
      '<span class="copy"><button data-url="' + esc(p.url) + '" aria-label="Salin link PR #' + p.number + '">⧉</button></span>' +
      detail(p) +
    "</div>";
  }

  function renderStats(prs) {
    var red = prs.filter(function (p) { return p.failing_checks && p.failing_checks.length; }).length;
    var threads = prs.reduce(function (a, p) { return a + (p.unresolved_threads || 0); }, 0);
    var conflicts = prs.filter(function (p) { return (p.needs || []).indexOf("rebase") >= 0; }).length;
    var repos = {}; prs.forEach(function (p) { repos[p.repo] = 1; });
    statsEl.innerHTML =
      '<div class="stat"><b>' + prs.length + "</b>PR terbuka</div>" +
      '<div class="stat hot"><b>' + red + "</b>check merah</div>" +
      '<div class="stat"><b>' + threads + "</b>thread terbuka</div>" +
      '<div class="stat"><b>' + conflicts + "</b>konflik</div>" +
      '<div class="stat"><b>' + Object.keys(repos).length + "</b>repo</div>";
  }

  function renderRepos(prs) {
    var counts = { all: prs.length };
    prs.forEach(function (p) { counts[p.repo] = (counts[p.repo] || 0) + 1; });
    var names = Object.keys(counts).filter(function (n) { return n === "all" || counts[n]; });
    names.sort(function (a, b) { return a === "all" ? -1 : b === "all" ? 1 : counts[b] - counts[a]; });
    reposEl.innerHTML = names.map(function (n) {
      return '<button class="chipbtn" data-repo="' + esc(n) + '" aria-pressed="' + (state.repo === n) + '">' +
        (n === "all" ? "Semua" : esc(n)) + " " + counts[n] + "</button>";
    }).join("");
  }

  function render() {
    var prs = feed.prs.slice().sort(function (a, b) { return (b.priority || 0) - (a.priority || 0); });
    renderStats(prs);
    renderRepos(prs);
    var shown = prs.filter(matches);
    listEl.innerHTML = shown.length ? shown.map(row).join("") : '<div class="empty">Tidak ada PR yang cocok.</div>';
    stampEl.textContent = "diperbarui " + new Date(feed.generated_at).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" });
  }

  document.getElementById("q").addEventListener("input", function (e) {
    state.q = e.target.value.trim(); render();
  });
  document.getElementById("redonly").addEventListener("change", function (e) {
    state.redOnly = e.target.checked; render();
  });
  reposEl.addEventListener("click", function (e) {
    var b = e.target.closest("button[data-repo]");
    if (!b) return;
    state.repo = b.getAttribute("data-repo"); render();
  });
  listEl.addEventListener("click", function (e) {
    var b = e.target.closest("button[data-url]");
    if (!b) return;
    var url = b.getAttribute("data-url");
    function done() { b.textContent = "✓"; setTimeout(function () { b.textContent = "⧉"; }, 1200); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(done, done);
    } else {
      var t = document.createElement("textarea"); t.value = url; document.body.appendChild(t);
      t.select(); try { document.execCommand("copy"); } catch (err) {} document.body.removeChild(t); done();
    }
  });

  render();

  setInterval(function () {
    fetch("feed.json?ts=" + Date.now(), { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (next) {
        if (next && next.generated_at && next.generated_at !== feed.generated_at) {
          feed = next; render();
        }
      })
      .catch(function () {});
  }, 60000);
})();
</script>
</body>
</html>
"""


def render(feed: dict) -> str:
    payload = json.dumps(feed, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("__FEED__", payload)


def main() -> int:
    if not TOKEN:
        print("no token", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    feed = collect(now)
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
