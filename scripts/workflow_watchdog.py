"""Open one GitHub issue for each workflow whose last two runs failed (ROADMAP.md item 406).

Run daily by .github/workflows/workflow-watchdog.yml with the default
GITHUB_TOKEN (actions: read, issues: write). For every workflow file, if its two
most recent completed runs both failed, one issue "Workflow failing: <name>
(since <date>)" is opened or updated with the last error line; when a later run
succeeds the issue is closed. Fail-soft: a GitHub error is logged, not raised.
"""

from __future__ import annotations

import logging
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule_lateness  # noqa: E402

logger = logging.getLogger(__name__)

TITLE_PREFIX = "Workflow failing:"
API = "https://api.github.com"


def failing_since(runs: list[dict]) -> str | None:
    """`runs` newest first. The date (YYYY-MM-DD) of the oldest run in the
    current run of failures when the two most recent completed runs both
    failed, else None. A single failure, or a success on top, is not flagged."""
    done = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") in ("success", "failure", "cancelled", "timed_out")]
    if len(done) < 2 or any(r["conclusion"] not in ("failure", "timed_out") for r in done[:2]):
        return None
    since = done[1]
    for r in done[2:]:
        if r["conclusion"] in ("failure", "timed_out"):
            since = r
        else:
            break
    return str(since.get("created_at") or "")[:10] or None


def issue_title(name: str, since: str) -> str:
    return f"{TITLE_PREFIX} {name} (since {since})"


def decide(workflows: dict[str, list[dict]], open_issues: list[dict]) -> dict:
    """Pure decision: {"open": [(name, since)], "close": [issue numbers]}. A workflow already
    flagged keeps its single open issue (it is updated, not duplicated)."""
    flagged = {name: since for name, runs in workflows.items() if (since := failing_since(runs))}
    close = []
    for issue in open_issues:
        title = str(issue.get("title") or "")
        if not title.startswith(TITLE_PREFIX):
            continue
        name = title[len(TITLE_PREFIX):].strip().rsplit(" (since", 1)[0].strip()
        if name not in flagged and name in workflows:
            close.append(issue["number"])
    return {"open": sorted(flagged.items()), "close": sorted(close)}


def issue_name(title: str) -> str:
    return str(title or "")[len(TITLE_PREFIX):].strip().rsplit(" (since", 1)[0].strip()


def reopen_candidate(name: str, closed_issues: list[dict]) -> dict | None:
    """ROADMAP.md item 786: a workflow that fails again reopens its most recent
    closed "Workflow failing" issue rather than filing a new one."""
    matches = [i for i in closed_issues if str(i.get("title") or "").startswith(TITLE_PREFIX) and issue_name(i["title"]) == name]
    return max(matches, key=lambda i: i.get("closed_at") or "", default=None)


def _get(url: str, headers: dict, params: dict | None = None):
    resp = requests.get(url, headers=headers, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def last_error_line(repo: str, run_id: int, headers: dict) -> str:
    try:
        jobs = _get(f"{API}/repos/{repo}/actions/runs/{run_id}/jobs", headers).get("jobs") or []
        for job in jobs:
            for step in job.get("steps") or []:
                if step.get("conclusion") == "failure":
                    return f"Failed step: {job.get('name')} / {step.get('name')}"
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read jobs for run %s: %s", run_id, exc)
    return "See the run for the error."


ALARM_TITLE = "Build data-quality alarms"
ALARMS_PATH = Path(__file__).resolve().parents[1] / "data" / "build_alarms.json"


def alarm_issue_body(data: dict) -> str | None:
    """ROADMAP.md item 782: one issue body listing the build's data-quality
    alarms, or None when there are none (the issue then closes)."""
    alarms = (data or {}).get("alarms") or []
    if not alarms:
        return None
    lines = [f"- **{a.get('kind')}**: `{a.get('source')}`" for a in alarms]
    return (f"The site build on {data.get('built_at', 'its last run')} raised {len(alarms)} data-quality alarm"
            f"{'' if len(alarms) == 1 else 's'}. They never block the send (item 782).\n\n" + "\n".join(lines)
            + "\n\nThis issue updates in place and closes by itself when the alarms clear.")


def sync_alarm_issue(repo: str, headers: dict, issues: list[dict]) -> None:
    try:
        data = json.loads(ALARMS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    body = alarm_issue_body(data)
    existing = next((i for i in issues if i.get("title") == ALARM_TITLE), None)
    if body and not existing:  # item 786: reopen rather than duplicate
        closed = [i for i in _get(f"{API}/repos/{repo}/issues", headers, {"state": "closed", "per_page": 100}) if i.get("title") == ALARM_TITLE and "pull_request" not in i]
        if closed:
            existing = max(closed, key=lambda i: i.get("closed_at") or "")
            requests.patch(f"{API}/repos/{repo}/issues/{existing['number']}", headers=headers, json={"state": "open"}, timeout=30).raise_for_status()
    if body and existing:
        requests.patch(f"{API}/repos/{repo}/issues/{existing['number']}", headers=headers, json={"body": body}, timeout=30).raise_for_status()
    elif body:
        requests.post(f"{API}/repos/{repo}/issues", headers=headers, json={"title": ALARM_TITLE, "body": body}, timeout=30).raise_for_status()
    elif existing:
        requests.post(f"{API}/repos/{repo}/issues/{existing['number']}/comments", headers=headers, json={"body": "Closing: the latest build raised no data-quality alarms."}, timeout=30).raise_for_status()
        requests.patch(f"{API}/repos/{repo}/issues/{existing['number']}", headers=headers, json={"state": "closed", "state_reason": "completed"}, timeout=30).raise_for_status()


def main() -> int:
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("No GITHUB_TOKEN/GITHUB_REPOSITORY; nothing to do.")
        return 0
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        workflows = {}
        latest_failed_run = {}
        for wf in _get(f"{API}/repos/{repo}/actions/workflows", headers, {"per_page": 100}).get("workflows") or []:
            if wf.get("state") != "active" or wf["name"].lower().startswith("pages build"):
                continue
            runs = _get(f"{API}/repos/{repo}/actions/workflows/{wf['id']}/runs", headers, {"per_page": 10, "status": "completed", "branch": "main"}).get("workflow_runs") or []  # item 786: main only
            workflows[wf["name"]] = runs
            latest_failed_run[wf["name"]] = runs[0]["id"] if runs else None
        issues = [i for i in _get(f"{API}/repos/{repo}/issues", headers, {"state": "open", "per_page": 100}) if "pull_request" not in i]
        plan = decide(workflows, issues)
        by_name = {str(i.get("title", ""))[len(TITLE_PREFIX):].strip().rsplit(" (since", 1)[0].strip(): i for i in issues if str(i.get("title", "")).startswith(TITLE_PREFIX)}
        for name, since in plan["open"]:
            body = f"The last two runs of **{name}** failed (first failure in this streak: {since}).\n\n{last_error_line(repo, latest_failed_run[name], headers)}\n\nThis issue closes by itself when a run succeeds."
            existing = by_name.get(name)
            if not existing:  # item 786: reopen the last closed issue for this workflow
                closed = [i for i in _get(f"{API}/repos/{repo}/issues", headers, {"state": "closed", "per_page": 100}) if "pull_request" not in i]
                existing = reopen_candidate(name, closed)
                if existing:
                    requests.patch(f"{API}/repos/{repo}/issues/{existing['number']}", headers=headers, json={"state": "open"}, timeout=30).raise_for_status()
            if existing:
                requests.patch(f"{API}/repos/{repo}/issues/{existing['number']}", headers=headers, json={"title": issue_title(name, since), "body": body}, timeout=30).raise_for_status()
            else:
                requests.post(f"{API}/repos/{repo}/issues", headers=headers, json={"title": issue_title(name, since), "body": body}, timeout=30).raise_for_status()
        for number in plan["close"]:
            requests.post(f"{API}/repos/{repo}/issues/{number}/comments", headers=headers,  # item 786
                          json={"body": "Closing: this workflow's latest run on main succeeded. It reopens if the workflow fails twice in a row again."}, timeout=30).raise_for_status()
            requests.patch(f"{API}/repos/{repo}/issues/{number}", headers=headers, json={"state": "closed", "state_reason": "completed"}, timeout=30).raise_for_status()
        sync_alarm_issue(repo, headers, issues)  # item 782
        print("Workflow watchdog:", plan)
    except Exception as exc:  # noqa: BLE001 - a watchdog must not fail loudly itself
        print("Workflow watchdog could not finish:", exc)
    try:  # item 642: how late the scheduler ran each workflow this week
        now = datetime.now(timezone.utc)
        since = (now - schedule_lateness.WINDOW - timedelta(days=1)).strftime("%Y-%m-%d")
        crons = schedule_lateness.workflow_crons()
        runs = {}
        for wf in _get(f"{API}/repos/{repo}/actions/workflows", headers, {"per_page": 100}).get("workflows") or []:
            name = str(wf.get("path") or "").rsplit("/", 1)[-1]
            if name in crons:
                runs[name] = _get(f"{API}/repos/{repo}/actions/workflows/{wf['id']}/runs", headers,
                                  {"per_page": 100, "event": "schedule", "created": f">={since}"}).get("workflow_runs") or []
        report = schedule_lateness.build_report(crons, runs, now)
        schedule_lateness.write_report(report)
        print("Scheduler lateness:", schedule_lateness.summary_line(report))
    except Exception as exc:  # noqa: BLE001
        print("Scheduler lateness could not be measured:", exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
