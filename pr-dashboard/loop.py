#!/usr/bin/env python3
"""Act on what the dashboard feed says is wrong, and report every action.

Reads dist/feed.json (written by collect.py in the same run). Does only the
things that are safe without a human:

  * branch behind base   -> update the PR branch (never a default branch)
  * everything else      -> recorded as "skip" with the reason, so a case the
                            loop cannot fix is said out loud, not ignored

Writes pr-dashboard/loop-log.json, which collect.py folds into the page as
"Tindakan loop". Never merges, never pushes to a default branch, never edits
a check or a test.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.github.com"
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
HERE = Path(__file__).resolve().parent
FEED = HERE / "dist" / "feed.json"
LOG = HERE / "loop-log.json"
MAX_ENTRIES = 40


def call(path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "pr-dashboard-loop")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = resp.read().decode()
            return resp.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"message": body[:200]}
        return exc.code, parsed


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def act(pr: dict) -> tuple[str, str, str]:
    """Return (action, result, detail) for one PR."""
    repo, number = pr["repo"], pr["number"]
    failing = pr.get("failing_checks") or []
    threads = pr.get("unresolved_threads") or 0
    conflict = "rebase" in (pr.get("needs") or [])

    if pr.get("merge_state") == "BEHIND" and not failing:
        code, body = call(
            f"/repos/Abelion512/{repo}/pulls/{number}/update-branch",
            method="PUT",
            payload={"expected_head_sha": pr.get("head_sha") or None},
        )
        if code in (200, 201, 202):
            return "update branch", "ok", "branch ketinggalan base, sudah di-update"
        msg = str(body.get("message") or "")[:120]
        return "update branch", "no", f"HTTP {code} {msg}"

    if failing:
        return "cek merah", "skip", "butuh agent: " + ", ".join(failing[:3])
    if conflict:
        return "konflik", "skip", "butuh rebase manual: " + str(pr.get("base_ref") or "base")
    if threads:
        return "thread", "skip", f"{threads} thread butuh jawaban agent"
    return "tidak ada", "skip", "tidak ada yang bisa dibereskan otomatis"


def main() -> int:
    if not TOKEN:
        print("no token", flush=True)
        return 0
    if not FEED.exists():
        print("no feed; nothing to do", flush=True)
        return 0
    feed = json.loads(FEED.read_text())
    log = {"checked_at": now_iso(), "actions": []}
    if LOG.exists():
        try:
            old = json.loads(LOG.read_text())
            log["actions"] = old.get("actions") or []
        except Exception:
            pass

    fresh = []
    for pr in feed.get("prs", []):
        if pr.get("group") == "siap merge":
            continue
        action, result, detail = act(pr)
        entry = {
            "at": now_iso(),
            "repo": pr["repo"],
            "number": pr["number"],
            "action": action,
            "result": result,
            "detail": detail,
            "group": pr.get("group"),
        }
        fresh.append(entry)
        print(f"{pr['repo']}#{pr['number']} {action}: {result} - {detail}", flush=True)

    log["actions"] = (fresh + log["actions"])[:MAX_ENTRIES]
    LOG.write_text(json.dumps(log, indent=2) + "\n")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write("### Tindakan loop\n\n| PR | aksi | hasil | detail |\n| --- | --- | --- | --- |\n")
            for e in fresh:
                fh.write(f"| {e['repo']} #{e['number']} | {e['action']} | {e['result']} | {e['detail']} |\n")
            if not fresh:
                fh.write("| - | - | - | tidak ada PR yang butuh aksi |\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
