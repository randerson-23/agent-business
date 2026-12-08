#!/usr/bin/env python3
"""Backfill archived issues the site never stored (ROADMAP.md item 637).

`data/issues/<date>.html` began with the Oct 15 issue (item 280), so the
four sent before it (Sep 17 - Oct 8) have no archive page, while /issues/
says "every weekly email". Each sent entry in `data/send_history.json`
keeps its Buttondown id, and `GET /v1/emails/{id}` returns the email's
`subject` and `body`, the HTML that went out. This writes that body,
unchanged, for any sent entry with no stored copy.

Only for entries whose weekend has no archived file already (a delivery
moved for a holiday is stored under the moved day), never overwriting a
file, and never storing a body that still carries Buttondown template
tags. Runs in backfill-send-metrics.yml, where the API key lives.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from send_newsletter import (  # noqa: E402
    BUTTONDOWN_API_URL,
    BUTTONDOWN_AUTH_SCHEME,
    ISSUES_DIR,
    SEND_TIMEZONE,
    load_send_history,
)

logger = logging.getLogger("backfill_issues")

THURSDAY = 3
NEARBY_DAYS = 3  # a stored file this close to the computed Thursday is the same issue


def issue_day(timestamp: str) -> date:
    """The Thursday an entry was for: the first Thursday on or after the
    local day it was sent or scheduled (a Wednesday-night schedule is that
    Thursday's issue)."""
    local = datetime.fromisoformat(timestamp).astimezone(SEND_TIMEZONE).date()
    return local + timedelta(days=(THURSDAY - local.weekday()) % 7)


def missing_entries(history: list[dict], stored: list[date]) -> list[tuple[date, dict]]:
    """Sent entries (send or schedule, with a Buttondown id) whose issue has
    no stored file within NEARBY_DAYS. One per day, the first entry wins."""
    out: dict[date, dict] = {}
    for entry in history:
        if entry.get("mode") not in ("send", "schedule") or not entry.get("buttondown_id"):
            continue
        day = issue_day(entry["timestamp"])
        if day in out or any(abs((day - s).days) <= NEARBY_DAYS for s in stored):
            continue
        out[day] = entry
    return sorted(out.items())


def archive_html(subject: str, body: str) -> str | None:
    """The body to store, or None when it isn't one to keep: empty, not
    HTML, or still holding Buttondown template tags. A body without a
    <title> gets one with the subject, which is what the archive lists."""
    if not body or "<" not in body or "{%" in body or "{{" in body:
        return None
    if "<title>" in body:
        return body
    title = f"<title>{escape(subject)}</title>"
    if "<head>" in body:
        return body.replace("<head>", "<head>" + title, 1)
    return title + "\n" + body


def stored_days(directory: Path) -> list[date]:
    days = []
    for path in directory.glob("*.html") if directory.is_dir() else []:
        try:
            days.append(date.fromisoformat(path.stem))
        except ValueError:
            continue
    return days


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    api_key = os.environ.get("BUTTONDOWN_API_KEY", "")
    if not api_key:
        logger.info("BUTTONDOWN_API_KEY is not set - nothing to backfill.")
        return 0
    todo = missing_entries(load_send_history(), stored_days(ISSUES_DIR))
    if not todo:
        logger.info("Every sent issue is archived.")
        return 0
    headers = {"Authorization": f"{BUTTONDOWN_AUTH_SCHEME} {api_key}"}
    for day, entry in todo:
        path = ISSUES_DIR / f"{day.isoformat()}.html"
        try:
            resp = requests.get(f"{BUTTONDOWN_API_URL}/{entry['buttondown_id']}", headers=headers, timeout=30)
            resp.raise_for_status()
            email = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("%s: could not fetch %s (%s)", day, entry["buttondown_id"], exc)
            continue
        html = archive_html(email.get("subject") or entry.get("subject") or "", email.get("body") or "")
        if html is None:
            logger.warning("%s: Buttondown's body for %s isn't one to store; skipped", day, entry["buttondown_id"])
            continue
        ISSUES_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
        logger.info("%s: archived %s", day, entry["buttondown_id"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
