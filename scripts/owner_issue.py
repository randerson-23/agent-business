#!/usr/bin/env python3
"""ROADMAP.md item 615: one GitHub issue, kept current, "This week's one thing".

Reads the numbered steps of ROADMAP.md's *Needs Ryan* "whole ask" block,
works out which are done, and creates (once) or edits in place a single issue
labelled `owner` that shows only the next undone step in full, with the rest
collapsed below. Run by owner-issue.yml on Thursdays after the send.

Done, detected automatically:
  step 1: the BING_WEBMASTER_API_KEY and GOATCOUNTER_TOKEN secrets are set
          (the workflow passes only whether each is present, never the value);
  step 4: `owner_name` and `mailing_address` are filled in config/newsletter.yaml.
Every other step is done when the owner ticks its box in the issue; the next
run reads the ticks back. While the list has fewer than 20 subscribers, step 2
(send the share note to 20 parents) goes first.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
import re
import sys
from pathlib import Path

import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule_lateness  # noqa: E402  (item 642)

ROOT = Path(__file__).resolve().parents[1]
ROADMAP = ROOT / "ROADMAP.md"
NEWSLETTER = ROOT / "config" / "newsletter.yaml"
SEND_HISTORY = ROOT / "data" / "send_history.json"
DOCS = ROOT / "docs"
LABEL = "owner"
TITLE_PREFIX = "This week's one thing"
API = "https://api.github.com"
SITE = "https://withintenmiles.com/"
REPO_DEFAULT = os.environ.get("GITHUB_REPOSITORY") or "randerson-23/agent-business"
_STEP = re.compile(r"^(\d)\. (.*?)(?=^\d\. |\Z)", re.M | re.S)
_MINUTES = re.compile(r"\((?:about )?(\d+)\s*min", re.I)


_EXPIRES = re.compile(r"<!--\s*expires:\s*(\d{4}-\d{2}-\d{2})\s*-->")
_UNTIL = re.compile(r"<!--\s*until\s+(\d{4}-\d{2}-\d{2})\s*-->(.*?)<!--\s*/until\s*-->", re.S)


def apply_dates(text: str, today: date) -> str | None:
    """Item 621: a step marked `<!-- expires: YYYY-MM-DD -->` is gone after that
    day (None); text wrapped in `<!-- until YYYY-MM-DD -->...<!-- /until -->`
    is kept through that day and dropped after it. Other comments are hidden."""
    m = _EXPIRES.search(text)
    if m and today > date.fromisoformat(m.group(1)):
        return None
    text = _UNTIL.sub(lambda u: u.group(2) if today <= date.fromisoformat(u.group(1)) else "", text)
    return re.sub(r"\s*<!--.*?-->", "", text, flags=re.S)


def parse_steps(roadmap: str, today: date | None = None) -> list[dict]:
    """The numbered steps of the "whole ask" block, in order; dated steps and
    sentences drop out after their date (item 621)."""
    today = today or datetime.now(timezone.utc).date()
    start = roadmap.find("**The whole ask")
    if start < 0:
        return []
    end = roadmap.find("Everything below needs the owner", start)
    block = roadmap[start:end if end > 0 else start + 8000]
    block = block[block.find("\n1. "):] if "\n1. " in block else ""
    steps = []
    for m in _STEP.finditer(block.lstrip("\n")):
        text = apply_dates(m.group(2), today)
        if text is None:
            continue
        text = re.sub(r"\n\s+", "\n", text).strip()
        bold = re.match(r"\*\*(.+?)\*\*", text, re.S)
        title = re.sub(r"\s+", " ", bold.group(1) if bold else text.split("\n", 1)[0])
        title = re.sub(r"\s*\([^)]*\)", "", title).split(". ")[0].strip(" :.*")
        mins = _MINUTES.search(text)
        steps.append({"n": int(m.group(1)), "title": title[:120], "text": text, "minutes": int(mins.group(1)) if mins else 0})
    return steps


def auto_done(n: int, newsletter: dict, env: dict) -> bool:
    if n == 1:
        return str(env.get("HAS_BING_KEY", "")).lower() == "true" and str(env.get("HAS_GOATCOUNTER_TOKEN", "")).lower() == "true"
    if n == 4:
        return bool(str(newsletter.get("owner_name") or "").strip()) and bool(str(newsletter.get("mailing_address") or "").strip())
    return False


def ticked(body: str) -> set[int]:
    """Steps the owner ticked in the existing issue ("- [x] Step 2: ...")."""
    return {int(n) for n in re.findall(r"^- \[[xX]\] Step (\d)\b", body or "", re.M)}


def subscriber_count(path: Path = SEND_HISTORY) -> int | None:
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    counts = [h.get("pre_send_subscriber_count") for h in history if isinstance(h, dict) and isinstance(h.get("pre_send_subscriber_count"), int)]
    return counts[-1] if counts else None


def busiest_towns(docs: Path = DOCS, limit: int = 2) -> list[tuple[str, str]]:
    """(town id, weekly-summary.txt URL) for the towns with the most lines in
    this week's Facebook paste text (item 584)."""
    found = []
    for path in docs.glob("*/weekly-summary.txt"):
        text = path.read_text(encoding="utf-8")
        found.append((text.count("\n- "), path.parent.name))
    found.sort(reverse=True)
    names = town_names()
    return [(names.get(rid, rid), f"{SITE}{rid}/weekly-summary.txt") for n, rid in found[:limit] if n]


def town_names() -> dict[str, str]:
    """Item 621: region id -> town name, so the issue never shows a slug."""
    out = {}
    for path in (ROOT / "config" / "regions").glob("*.yaml"):
        if path.name.startswith("_"):
            continue
        region = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("region") or {}
        if region.get("id") and region.get("name"):
            out[str(region["id"])] = str(region["name"])
    return out


def in_winter_break(today) -> bool:
    """Item 719: Dec 19 - Jan 3, when parents look for winter-break ideas."""
    return (today.month == 12 and today.day >= 19) or (today.month == 1 and today.day <= 3)


SKIP_LINE = re.compile(r"^⚠️ This week's send was skipped:.*$", re.M)


def skipped_line(when: str, error: str) -> str:
    """ROADMAP.md item 783: the owner learns about a missed issue from #529."""
    return f"⚠️ This week's send was skipped: the site build failed at {when} ({error.strip() or 'see the run'})."


def carried_skip(body: str | None) -> str | None:
    m = SKIP_LINE.search(body or "")
    return m.group(0) if m else None


def build_issue(steps: list[dict], done: set[int], subscribers: int | None, towns: list[tuple[str, str]], today: date | None = None, skip: str | None = None) -> tuple[str, str]:
    order = sorted(steps, key=lambda s: (0 if s["n"] == 2 and (subscribers or 0) < 20 else 1, s["n"]))
    open_steps = [s for s in order if s["n"] not in done]
    minutes = sum(s["minutes"] for s in open_steps)
    title = f"{TITLE_PREFIX} ({len(open_steps)} left, about {minutes} min)" if open_steps else f"{TITLE_PREFIX} (all done)"
    lines = ["_Kept current by the build loop (ROADMAP.md item 615). Tick a box when a step is done; the next run moves on._", ""]
    if skip:  # item 783
        lines = [skip, ""] + lines
    if open_steps:
        nxt = open_steps[0]
        lines += [f"## Next: step {nxt['n']}", "", nxt["text"], ""]
        if nxt["n"] == 2 and in_winter_break(today or date.today()):  # item 719: same step, same minutes
            lines += ["Best week of the year for this: parents are looking for winter-break ideas now (one local guide gained 440 subscribers this way).", ""]
        if nxt["n"] == 2:
            lines += [f"The note, rewritten each build with this weekend's picks: https://github.com/{REPO_DEFAULT}/blob/main/SHARE_NOTE.md", ""]
        if nxt["n"] == 2 and towns:
            lines += ["**Facebook-group paste text for this week's two busiest towns** (item 584):", ""]
            lines += [f"- {rid}: {url}" for rid, url in towns] + [""]
        if subscribers is not None:
            lines += [f"Subscribers at the last send: **{subscribers}**.", ""]
    else:
        lines += ["Every step is done. Thank you.", ""]
    lines += ["<details><summary>All steps</summary>", ""]
    for s in steps:
        box = "x" if s["n"] in done else " "
        lines.append(f"- [{box}] Step {s['n']}: {s['title']} (about {s['minutes']} min)")
    lateness = schedule_lateness.summary_line(schedule_lateness.load_report())  # item 642
    if lateness:
        lines += ["", lateness]
    lines += ["", "</details>", ""]
    return title, "\n".join(lines)


def find_issue(repo: str, token: str, get=requests.get) -> dict | None:
    r = get(f"{API}/repos/{repo}/issues", headers=_headers(token), params={"labels": LABEL, "state": "open", "per_page": 50}, timeout=30)
    r.raise_for_status()
    for issue in r.json():
        if str(issue.get("title", "")).startswith(TITLE_PREFIX) and "pull_request" not in issue:
            return issue
    return None


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}


def main(env=os.environ, post=requests.post, patch=requests.patch, get=requests.get) -> int:
    repo, token = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_TOKEN", "")
    steps = parse_steps(ROADMAP.read_text(encoding="utf-8"))
    if not steps:
        print("::warning::No numbered steps found in ROADMAP.md's Needs Ryan block; nothing to post.")
        return 0
    newsletter = yaml.safe_load(NEWSLETTER.read_text(encoding="utf-8")) or {}
    existing = find_issue(repo, token, get) if repo and token else None
    done = {s["n"] for s in steps if auto_done(s["n"], newsletter, env)} | ticked((existing or {}).get("body") or "")
    argv = env.get("OWNER_ISSUE_ARGS", "") or " ".join(sys.argv[1:])
    if "--send-skipped" in argv:  # item 783: set by send-newsletter.yml when the build failed
        skip = skipped_line(env.get("RUN_AT", "")[:16].replace("T", " ") + " UTC", env.get("RUN_ERROR", ""))
    elif "--send-ok" in argv:  # cleared on the next successful send
        skip = None
    else:
        skip = carried_skip((existing or {}).get("body"))
    title, body = build_issue(steps, done, subscriber_count(), busiest_towns(), skip=skip)
    if not (repo and token):
        print(title + "\n\n" + body)
        return 0
    if existing and existing.get("title") == title and (existing.get("body") or "").strip() == body.strip():
        print("Owner issue unchanged; nothing to post.")  # item 755: an unrelated roadmap edit costs nothing
        return 0
    if existing:
        r = patch(f"{API}/repos/{repo}/issues/{existing['number']}", headers=_headers(token), json={"title": title, "body": body}, timeout=30)
    else:
        r = post(f"{API}/repos/{repo}/issues", headers=_headers(token), json={"title": title, "body": body, "labels": [LABEL]}, timeout=30)
    r.raise_for_status()
    print(f"Owner issue #{r.json().get('number')}: {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
