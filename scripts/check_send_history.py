#!/usr/bin/env python3
"""The alarm half of ROADMAP.md item 114.

send_newsletter.py now writes a positive record to
data/send_history.json on every successful Buttondown response. That
file answers "did this week's issue go out" for anyone who looks - but
nothing was looking. Today's actual failure mode (item 110's own cron
change silently dropping the occurrence it existed to protect) produced
no failing job and so no email to the owner, because there was no send
job at all in which a guard could run.

This script is that guard, run by its own scheduled workflow
(send-watchdog.yml) on a day and offset minute distinct from both
build-digest.yml's and send-newsletter.yml's crons - deliberately: a
watchdog that shares a schedule with the thing it watches would miss
exactly the failure mode that motivated it (a schedule change eating
an occurrence). It fails loudly (non-zero exit -> GitHub's own
"workflow failed" email, the same mechanism build-digest.yml already
relies on) if the newest DELIVERY_MODES record is missing or older than
MAX_SEND_GAP_DAYS - a real problem stated as itself, not inferred from
a build timestamp the way item 111 first (and wrongly) proposed.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from send_newsletter import DELIVERY_MODES, REPEAT_WINDOW, load_delivery_overrides, load_send_history, next_delivery  # noqa: E402

MAX_SEND_GAP_DAYS = 9

logger = logging.getLogger("check_send_history")


def latest_delivery(history: list[dict]) -> dict | None:
    """The most recent record whose mode is a real mail-out (`send` or
    `schedule`), not a `draft` sitting unsent in Buttondown - a draft
    nobody sent shouldn't read as "the newsletter went out". Returns
    None if there is no such record at all.
    """
    deliveries = [r for r in history if r.get("mode") in DELIVERY_MODES]
    if not deliveries:
        return None
    return max(deliveries, key=lambda r: r["timestamp"])


DUPLICATE_WINDOW = timedelta(days=4)


ALARM_FOR = timedelta(days=3)


def find_duplicate_deliveries(history: list[dict], window: timedelta = DUPLICATE_WINDOW, now: datetime | None = None, alarm_for: timedelta = ALARM_FOR) -> list[tuple[dict, dict]]:
    """ROADMAP.md item 573: pairs of uncancelled deliveries within `window`,
    for `alarm_for` after the later one (so an old pair stops failing the run)."""
    live = []
    for e in history:
        if e.get("mode") in DELIVERY_MODES and e.get("mode") != "draft" and not e.get("cancelled"):
            try:
                live.append((datetime.fromisoformat(e["timestamp"]), e))
            except (KeyError, ValueError, TypeError):
                continue
    live.sort(key=lambda pair: pair[0])
    now = now or datetime.now(timezone.utc)
    return [(a, b) for (ta, a), (tb, b) in zip(live, live[1:]) if tb - ta <= window and now - tb <= alarm_for]


# ROADMAP.md item 641: by Wednesday noon Central (19 hours before a Thursday
# 07:00 delivery) this week's issue must already be scheduled.
SCHEDULED_BY = timedelta(hours=19)


def unscheduled_delivery(history: list[dict], now: datetime, overrides: dict | None = None) -> datetime | None:
    """The coming delivery when it is within SCHEDULED_BY and nothing in the
    history is scheduled or sent for it, else None. A record names its
    delivery by `publish_date`; an older record without one counts when it
    was made in the four days before the delivery."""
    delivery = next_delivery(now, overrides or {})
    if delivery - now > SCHEDULED_BY:
        return None
    for entry in history or []:
        if entry.get("mode") not in DELIVERY_MODES or entry.get("cancelled"):
            continue
        raw = entry.get("publish_date")
        if raw:
            when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if abs(when - delivery) <= timedelta(minutes=1):
                return None
            continue
        made = datetime.fromisoformat(entry["timestamp"])
        made = made if made.tzinfo else made.replace(tzinfo=timezone.utc)
        if timedelta(0) <= delivery - made <= REPEAT_WINDOW:
            return None
    return delivery


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    history = load_send_history()
    missing = unscheduled_delivery(history, datetime.now(timezone.utc), load_delivery_overrides())
    if missing:
        logger.error(
            "Nothing is scheduled for the %s delivery, and it is less than %d hours away. "
            "Run the send now: gh workflow run send-newsletter.yml (or Actions > Send weekly "
            "newsletter > Run workflow).", missing.isoformat(), SCHEDULED_BY.seconds // 3600,
        )
        return 1
    for a, b in find_duplicate_deliveries(history):
        logger.error(
            "Two deliveries within %d days: %s (%r, %s) and %s (%r, %s). If the second is still "
            "scheduled, take it back with: gh workflow run unschedule-email.yml -f email_id=%s",
            DUPLICATE_WINDOW.days, a.get("buttondown_id"), a.get("subject"), a.get("timestamp"),
            b.get("buttondown_id"), b.get("subject"), b.get("timestamp"), b.get("buttondown_id"),
        )
        return 1
    latest = latest_delivery(history)
    if latest is None:
        logger.error(
            "No delivery (mode 'send' or 'schedule') recorded in data/send_history.json "
            "at all - either the newsletter has never gone out through this pipeline, or "
            "every record is a stale draft. Investigate before assuming this is fine."
        )
        return 1

    sent_at = datetime.fromisoformat(latest["timestamp"])
    age = datetime.now(timezone.utc) - sent_at
    if age > timedelta(days=MAX_SEND_GAP_DAYS):
        logger.error(
            "Last delivery was %s ago (older than %d days): %r on %s. "
            "The weekly send may have silently failed to run - check "
            "send-newsletter.yml's recent workflow runs.",
            age, MAX_SEND_GAP_DAYS, latest.get("subject", "?"), latest["timestamp"],
        )
        return 1

    logger.info(
        "OK: last delivery %s ago - %r (%s), Buttondown id %s.",
        age, latest.get("subject", "?"), latest["timestamp"], latest.get("buttondown_id", "?"),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
