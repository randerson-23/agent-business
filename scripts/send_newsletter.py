#!/usr/bin/env python3
"""Push the built weekly digest to Buttondown (ROADMAP.md Phase 11 #24/#31).

Reads the already-built `docs/<region-id>/email-send.html` - item 91's
annotation-free artifact, which exists precisely so an automated paste
can't ship the "PREVIEW ONLY" row the way a human copy-paste once did -
and creates an email in Buttondown from it. `send.region: "combined"`
reads `docs/combined-email-send.html` instead - the all-regions issue
(item 105), the fix for a real defect: Buttondown's free-plan list has
no per-region segmentation, so mailing one region's digest meant every
subscriber from every OTHER region's signup form got the wrong town's
weekend.

Two things this deliberately does NOT do:

- **It does not build.** It reads what `build_digest.py` already wrote.
  Building and sending in one process would make a partial build
  sendable; keeping them separate means the workflow can build, inspect
  the exit code, and only then send.
- **It does not decide whether to send.** `config/newsletter.yaml`'s
  `send.mode` does: `draft` creates the email in Buttondown and stops,
  `send` mails it immediately, `schedule` creates it with a future
  `publish_date` and lets Buttondown hold and deliver it (item 110 -
  see next paragraph for why). It shipped on `draft` (an email cannot be
  unsent, and this pipeline had just shipped a wrong subject line - item
  90), the owner set it to `send` the same day on the grounds that he
  was the only subscriber, and it moved to `schedule` once item 110
  found that reasoning didn't touch the actual problem the researched
  Thursday-morning slot exists to solve.

Why `schedule` exists (ROADMAP.md item 110): GitHub documents scheduled
Actions runs as best-effort, and this repo's own history proved it -
`build-digest.yml`'s weekly cron fired 5h27m to 6h54m late, three times
out of three measured. A workflow that runs "sometime Thursday
afternoon" cannot deliver "Thursday morning." `schedule` mode stops
asking GitHub Actions to be punctual and asks it only to run *sometime*
in a multi-hour window before the real target time, handing the actual
delivery moment to Buttondown, which is designed to hold a scheduled
send precisely. See send-newsletter.yml's cron comment for the other
half of this: it now fires the night before.

API shape note: the endpoint and field names below could not be verified
from the build sandbox by calling the live API directly (outbound HTTP to
api.buttondown.com is blocked by the egress proxy, confirmed by a failed
`requests` call and, separately, by `WebFetch` against docs.buttondown.com
itself returning `EGRESS_BLOCKED`), so they are stated once, here, rather
than scattered - and any API error is surfaced verbatim rather than
swallowed, so a wrong guess is loud and obvious on the first run rather
than silent. `about_to_send` and its confirmation header were confirmed
against a real API response from an earlier send. `publish_date`/
`STATUS_SCHEDULED` started as this session's best-documented guess,
never tried against the live API; cross-checked since against
Buttondown's own published docs via web search (the one channel that can
reach real content this sandbox's network can't fetch directly) - their
documented example is `{"status": "scheduled", "publish_date":
"2024-12-31T12:00:00Z"}`, a "Z"-suffixed UTC string. The code below now
converts to UTC and formats to match that exactly, rather than sending
`next_thursday_morning()`'s own `-05:00`/`-06:00`-offset isoformat()
string - the real moment was correct either way, but a subtly
misinterpreted offset would have been the one failure mode this
docstring's "loud and obvious" claim couldn't actually promise: if
Buttondown's parser read an unrecognized offset as UTC rather than
rejecting it, the email would go out six-or-so hours early with no
error at all. This is still an unexercised guess against the live API in
one sense - no request has actually been sent - but it is no longer an
unverified one; the first `schedule`-mode run (2026-09-23) is the actual
end-to-end test.

ROADMAP.md item 114: item 110's own cron change silently dropped the
occurrence it was meant to protect the same day it shipped, and nothing
noticed - no failed job, no email, because there was no send job in
which a guard could have run. `data/send_history.json` is the fix on
this side: a positive record, appended here on every successful
Buttondown response, so "did this week's issue actually go out" is a
question the repo can answer instead of an assumption. Read by
`scripts/check_send_history.py`, run on its own schedule, which is the
other side - the actual alarm.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan_cap import check_free_plan_cap  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = REPO_ROOT / "docs"
SEND_HISTORY_PATH = REPO_ROOT / "data" / "send_history.json"
ISSUES_DIR = REPO_ROOT / "data" / "issues"
# Written by build_digest.py's write_weekend_signal() (ROADMAP.md item 172).
WEEKEND_SIGNAL_PATH = REPO_ROOT / "data" / "weekend_signal.json"
# ROADMAP.md item 172: the fortieth research pass's own floor - "an issue
# with fewer than roughly three dated events across all regions should not
# send." Counted on a real build at the time: Arlington Heights had 5 dated
# items total and Palatine 4, for towns of ~75,000/~69,000 people, which
# pointed at broken sources rather than a genuinely quiet week. This can't
# fix a broken source by itself; it exists so a thin week teaches nobody
# to ignore the newsletter (item 155's argument for why the early sends
# matter most) while that gets fixed.
MIN_WEEKEND_EVENTS = 3
# Modes that represent a real mail-out, as opposed to "draft" (created in
# Buttondown but not sent to anyone until a human clicks send). Shared
# with check_send_history.py, which only alarms on the absence of one of
# these - a standing draft nobody ever sent shouldn't read as "the
# newsletter went out".
DELIVERY_MODES = {"send", "schedule"}
NEWSLETTER_CONFIG = REPO_ROOT / "config" / "newsletter.yaml"

# Buttondown API v1. See the module docstring: unverified from here.
BUTTONDOWN_API_URL = "https://api.buttondown.com/v1/emails"
# ROADMAP.md item 190 (forty-fifth research pass): confirmed via
# Buttondown's own published API docs (web search, same posture as the
# rest of this module's endpoint shapes - this sandbox can't reach
# api.buttondown.com to verify live). `GET /v1/subscribers?type=<type>`
# returns the standard paginated {count, next, previous, results} shape;
# only `count` is read here, never the subscriber list itself.
# `type=regular` is confirmed subscribers, `type=unactivated` is a new
# signup sitting on Buttondown's double opt-in until they click the
# confirmation link - an unconfirmed address doesn't count as a
# subscriber and won't receive a send.
BUTTONDOWN_SUBSCRIBERS_URL = "https://api.buttondown.com/v1/subscribers"
BUTTONDOWN_AUTH_SCHEME = "Token"
# Buttondown's status for "created but not sent" vs "send this now" vs
# "send it, but later, at a time Buttondown itself holds" (item 110).
STATUS_DRAFT = "draft"
STATUS_SEND = "about_to_send"
STATUS_SCHEDULED = "scheduled"
# Buttondown refuses an `about_to_send` email unless this header is
# present, deliberately: it is the interlock that stops a first API
# experiment from mailing a real list. Their error says it is "only
# required once per API key", but it is sent on every live send anyway -
# tracking which keys have been blessed would be state this script has no
# business keeping, and the header is harmless once accepted. It is NOT
# sent for drafts, which do not need it and should not imply a send. Also
# not sent for `scheduled`: it isn't an immediate send, and this is exactly
# the unverified-from-here guess the module docstring warns about - a real
# 400 on the first scheduled run would say if that's wrong.
LIVE_SEND_HEADER = "X-Buttondown-Live-Dangerously"

# ROADMAP.md item 110: the researched send slot is Thursday 07:00 Central,
# not "whenever GitHub's cron happens to fire" - this is the local weekday/
# hour `schedule` mode targets. America/Chicago (not a fixed UTC offset) so
# `next_thursday_morning()` gets CDT/CST right automatically across the
# November/March transitions.
SEND_TIMEZONE = ZoneInfo("America/Chicago")
SEND_WEEKDAY = 3  # Monday=0 .. Thursday=3, per datetime.weekday()
SEND_HOUR = 7

# ROADMAP.md item 111: a scheduled Actions run can be silently dropped
# under load, producing no job and no failure email - the one failure mode
# "a failing job emails the owner" cannot catch. A `docs/feed.xml` whose
# <lastBuildDate> is this old is the cheapest signal available that the
# regular rebuild didn't happen, without standing up separate monitoring.
MAX_BUILD_AGE = timedelta(days=4)

API_KEY_ENV = "BUTTONDOWN_API_KEY"

# ROADMAP.md Phase 11 #105: `send.region: "combined"` in
# config/newsletter.yaml selects the all-regions issue
# (docs/combined-email-send.html) instead of one region's own digest -
# the fix for a real defect, not a hypothetical one: the signup form is
# on every region page, but the send only ever mailed Mount Prospect's,
# so anyone who subscribed from another region's page got the wrong
# town's weekend.
COMBINED_REGION = "combined"

logger = logging.getLogger("send_newsletter")


def load_send_history(path: Path = SEND_HISTORY_PATH) -> list[dict]:
    """The record item 114 found missing: a small, committed JSON list
    (same pattern as data/source_health.json) of every successful
    Buttondown response this script has ever gotten. Missing or
    corrupt reads as empty, same posture load_source_health() takes in
    build_digest.py - a fresh start, not a crash.
    """
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read %s, starting fresh: %s", path, exc)
    return []


def record_send(
    history: list[dict],
    *,
    timestamp: str,
    subject: str,
    buttondown_id: str,
    region: str,
    mode: str,
    pre_send_subscriber_count: int | None = None,
    publish_date: str | None = None,
) -> list[dict]:
    """Append one entry and return the updated list - a pure function
    so the record shape is testable without touching a real file.

    `pre_send_subscriber_count` (ROADMAP.md item 190) is the confirmed
    (type=regular) Buttondown subscriber count measured immediately
    before this send, when the send path checked it - `None` for a
    draft, which never queries it. Deliberately a different fact from
    the `metrics.recipients` `backfill_send_metrics.py` (item 187)
    writes onto this same entry afterwards: one is measured before the
    send, the other after, and a disagreement between them is itself a
    signal worth being able to see.
    """
    entry = {
        "timestamp": timestamp,
        "subject": subject,
        "buttondown_id": buttondown_id,
        "region": region,
        "mode": mode,
    }
    if pre_send_subscriber_count is not None:
        entry["pre_send_subscriber_count"] = pre_send_subscriber_count
    if publish_date:  # item 641: which delivery a scheduled email is for
        entry["publish_date"] = publish_date
    return history + [entry]


def mark_refreshed(history: list[dict], buttondown_id: str, subject: str, timestamp: str,
                   region: str = "combined", publish_date: str | None = None) -> list[dict]:
    """Item 641: a refreshed email keeps its one record, with the newest
    subject and when it was last refreshed. An email Buttondown holds but the
    history lacks (its record was lost, Dec 9) gets its record here."""
    out, found = [], False
    for entry in history:
        if str(entry.get("buttondown_id")) == str(buttondown_id):
            entry, found = dict(entry, subject=subject, refreshed_at=timestamp), True
            if publish_date and not entry.get("publish_date"):
                entry["publish_date"] = publish_date
        out.append(entry)
    if not found:
        out = record_send(out, timestamp=timestamp, subject=subject, buttondown_id=str(buttondown_id), region=region, mode="schedule", publish_date=publish_date)
        out[-1]["refreshed_at"] = timestamp
    return out


def save_send_history(history: list[dict], path: Path = SEND_HISTORY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")


class SendError(RuntimeError):
    """Anything that should stop the send with a readable explanation."""


def load_send_config(path: Path = NEWSLETTER_CONFIG) -> dict:
    """Read the `send:` block from config/newsletter.yaml.

    Absent block means "not configured yet", which is a clean no-op
    rather than an error - the same posture load_newsletter_config()
    takes toward an unconfigured Buttondown username.
    """
    if not path.exists():
        raise SendError(f"No newsletter config at {path}")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    send_cfg = cfg.get("send") or {}
    region = (send_cfg.get("region") or "").strip()
    mode = (send_cfg.get("mode") or STATUS_DRAFT).strip().lower()
    if mode not in {"draft", "send", "schedule"}:
        raise SendError(
            f"config send.mode must be 'draft', 'send', or 'schedule', got {mode!r}"
        )
    return {
        "enabled": bool(send_cfg.get("enabled")),
        "region": region,
        "mode": mode,
    }


def extract_subject(html: str) -> str:
    """Pull the generated subject line out of the built email's <title>.

    build_email_subject_line() already computed it; re-deriving it here
    would let the two drift. The comment block at the top of
    email_digest.html.j2 mentions "<title>" in prose, so comments are
    stripped before matching - a naive regex picks up the prose mention
    and returns most of the file.
    """
    without_comments = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    matches = re.findall(r"<title>(.*?)</title>", without_comments, re.S)
    if len(matches) != 1:
        raise SendError(f"Expected exactly one <title>, found {len(matches)}")
    subject = unescape(matches[0]).strip()
    if not subject or "\n" in subject:
        raise SendError(f"Unusable subject line: {subject!r}")
    return subject


def read_built_email(region_id: str, docs_dir: Path = DOCS_DIR) -> tuple[str, str]:
    """Return (subject, html) from the built email-send.html - the
    combined, all-regions issue when `region_id` is the `COMBINED_REGION`
    sentinel, one region's own digest otherwise.
    """
    if region_id == COMBINED_REGION:
        path = docs_dir / "combined-email-send.html"
    else:
        path = docs_dir / region_id / "email-send.html"
    if not path.exists():
        raise SendError(
            f"No built email at {path} - run scripts/build_digest.py first"
        )
    html = path.read_text(encoding="utf-8")
    # The exact annotation text both templates emit, not just "PREVIEW
    # ONLY" - a real event title/detail containing that shorter phrase
    # (e.g. a museum's own "Preview Only Weekend") would otherwise block
    # a legitimate send with a misleading error.
    if "PREVIEW ONLY, NOT PART OF THE EMAIL" in html:
        # Item 91's whole point. If this ever trips, email-send.html has
        # regressed into being a copy of email-preview.html and would
        # send the annotation as body copy.
        raise SendError(f"{path} contains the preview annotation - refusing to send")
    return extract_subject(html), html


def html_byte_size(html: str) -> int:
    """The real payload size Gmail's ~102KB clip limit applies to - UTF-8
    bytes, not `len(html)` (character count). The templates are full of
    multi-byte characters (em dashes, arrows, curly quotes) repeated per
    event/region, so character count under-counts and would silently
    miss a real oversized build as more regions/sponsors get added.
    """
    return len(html.encode("utf-8"))


def next_thursday_morning(now: datetime) -> datetime:
    """The next Thursday 07:00 America/Chicago at or after `now` (ROADMAP.md
    item 110) - the researched send slot, not "whenever this happens to
    run". `now` may be in any timezone; the comparison and the result are
    both done in SEND_TIMEZONE so a UTC `now` a few hours after local
    midnight doesn't get treated as still being the previous local day.
    """
    local_now = now.astimezone(SEND_TIMEZONE)
    days_ahead = (SEND_WEEKDAY - local_now.weekday()) % 7
    candidate = local_now.replace(hour=SEND_HOUR, minute=0, second=0, microsecond=0)
    candidate += timedelta(days=days_ahead)
    if candidate <= local_now:
        candidate += timedelta(days=7)
    return candidate


def per_reader_verified(path: Path = NEWSLETTER_CONFIG) -> bool:
    """ROADMAP.md item 507: `per_reader_email: {verified: true}` in
    config/newsletter.yaml, set only after a test draft matched the previews."""
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError:
        return False
    return (cfg.get("per_reader_email") or {}).get("verified") is True


def load_delivery_overrides(path: Path = NEWSLETTER_CONFIG) -> dict[date, datetime]:
    """ROADMAP.md item 491: one-off moves of a Thursday delivery, from
    `delivery_overrides:` in config/newsletter.yaml ({Thursday: new local
    time}). An entry whose time has passed simply stops applying."""
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError:
        return {}
    out = {}
    for day, when in (cfg.get("delivery_overrides") or {}).items():
        try:
            thursday = day if isinstance(day, date) else date.fromisoformat(str(day))
            moved = when if isinstance(when, datetime) else datetime.fromisoformat(str(when))
        except ValueError:
            continue
        out[thursday] = moved.replace(tzinfo=SEND_TIMEZONE) if moved.tzinfo is None else moved
    return out


def next_delivery(now: datetime, overrides: dict[date, datetime] | None = None) -> datetime:
    """The next delivery moment after `now`: next_thursday_morning(), unless an
    override moves that Thursday (item 491); a moved issue that has already
    gone out hands over to the Thursday after."""
    overrides = overrides or {}
    candidate = next_thursday_morning(now)
    while candidate.date() in overrides:
        moved = overrides[candidate.date()]
        if moved > now:
            return moved.astimezone(SEND_TIMEZONE)
        candidate = next_thursday_morning(candidate + timedelta(minutes=1))
    return candidate


# Item 491, widened by item 641: a scheduled run proceeds when a delivery is
# this close. On Dec 2 the Wednesday cron fired 23 hours late, after the
# delivery; 3.5 days lets a Monday run schedule the issue with days to spare,
# and every later run before delivery refreshes it in place.
DUE_WITHIN = timedelta(hours=84)
# Item 641: no refresh within this long of the delivery; the email stays as scheduled.
REFRESH_FREEZE = timedelta(minutes=60)


# A second delivery within this window is refused (2026-11-26: removing the
# Thanksgiving override the day after its Wednesday send let the regular
# Thursday run schedule the same issue again). Weekly issues are 7+ days apart,
# moved ones at least 6.
REPEAT_WINDOW = timedelta(days=4)


def recent_delivery(history: list[dict], now: datetime, window: timedelta = REPEAT_WINDOW) -> dict | None:
    """The newest send or schedule recorded within `window` before `now`, or None."""
    for entry in reversed(history or []):
        if entry.get("mode") not in ("send", "schedule") or entry.get("cancelled"):  # item 571: an unscheduled email is no delivery
            continue
        try:
            when = datetime.fromisoformat(entry["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if timedelta(0) <= now - when <= window:
            return entry
    return None


def buttondown_conflict(api_key: str, delivery: datetime, window: timedelta = REPEAT_WINDOW, get=None) -> dict | None:
    """ROADMAP.md item 572: Buttondown is the source of truth for what reaches
    readers. Any email it holds as scheduled or sent whose publish date falls
    within `window` of `delivery` is a conflict. Raises requests.RequestException
    on a transport/API error so the caller can fall back to the local history."""
    get = get or requests.get
    headers = {"Authorization": f"{BUTTONDOWN_AUTH_SCHEME} {api_key}"}
    for status in ("scheduled", "sent"):
        resp = get(BUTTONDOWN_API_URL, headers=headers, params={"status": status, "ordering": "-publish_date"}, timeout=30)
        resp.raise_for_status()
        for email in (resp.json() or {}).get("results") or []:
            raw = email.get("publish_date")
            if not raw:
                continue
            try:
                when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if abs(when - delivery) <= window:
                return {"id": email.get("id"), "subject": email.get("subject"), "status": email.get("status") or status, "publish_date": raw}
    return None


def issue_is_due(now: datetime, overrides: dict[date, datetime] | None = None) -> bool:
    return next_delivery(now, overrides) - now <= DUE_WITHIN


def _parse_when(raw) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def refreshable(entry: dict | None, delivery: datetime, now: datetime) -> str:
    """ROADMAP.md item 641: what a later run does about an email already
    scheduled. "refresh" when it is a scheduled email for exactly this
    delivery (its recorded `publish_date`) and more than REFRESH_FREEZE away;
    "frozen" for the same email inside that hour; "clash" for anything else
    (a sent email, another delivery, or an old record without a publish
    date), which stays a refusal as before."""
    if not entry or entry.get("status", entry.get("mode")) not in ("scheduled", "schedule"):
        return "clash"
    when = _parse_when(entry.get("publish_date"))
    if when is None or abs(when - delivery) > timedelta(minutes=1) or when <= now:
        return "clash"
    return "frozen" if when - now <= REFRESH_FREEZE else "refresh"


def patch_buttondown_email(email_id: str, subject: str, html: str, api_key: str, patch=None) -> dict:
    """Item 641: replace a scheduled email's subject and body in place
    (`PATCH /v1/emails/{id}`); its status and publish date are untouched."""
    patch = patch or requests.patch
    response = patch(
        f"{BUTTONDOWN_API_URL}/{email_id}",
        headers={"Authorization": f"{BUTTONDOWN_AUTH_SCHEME} {api_key}", "Content-Type": "application/json"},
        json={"subject": subject, "body": html},
        timeout=30,
    )
    if not response.ok:
        raise SendError(f"Buttondown returned {response.status_code} refreshing {email_id}: {response.text[:600]}")
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text[:600]}


def read_build_timestamp(docs_dir: Path = DOCS_DIR) -> datetime:
    """The last real build's completion time, from `docs/feed.xml`'s
    <lastBuildDate> (written fresh by build_digest.py's build_feed_xml()
    on every run) - the cheapest signal available (ROADMAP.md item 111)
    that a build actually happened recently, without standing up separate
    monitoring for a static site.
    """
    path = docs_dir / "feed.xml"
    if not path.exists():
        raise SendError(f"No {path} - run scripts/build_digest.py first")
    match = re.search(r"<lastBuildDate>(.*?)</lastBuildDate>", path.read_text(encoding="utf-8"))
    if not match:
        raise SendError(f"{path} has no <lastBuildDate> - can't confirm the build is fresh")
    try:
        build_time = parsedate_to_datetime(match.group(1))
    except (TypeError, ValueError) as exc:
        raise SendError(f"Unparseable <lastBuildDate> in {path}: {match.group(1)!r} ({exc})")
    # parsedate_to_datetime doesn't raise on a date with no UTC offset - it
    # silently returns a naive datetime instead (e.g. "Fri, 18 Sep 2026
    # 13:00:29" with no trailing zone). build_feed_xml() always writes an
    # aware `now`, which email.utils.format_datetime always renders with
    # an offset, so this shouldn't happen through the normal pipeline -
    # but assert_build_is_fresh()'s `now - build_time` would otherwise
    # crash with a raw, uncaught TypeError (naive minus aware) instead of
    # the clean SendError this module's whole design promises on a bad
    # input, exactly the silent-vs-loud distinction item 111 exists for.
    if build_time.tzinfo is None:
        raise SendError(
            f"<lastBuildDate> in {path} has no timezone: {match.group(1)!r} - can't confirm the build is fresh"
        )
    return build_time


def assert_build_is_fresh(build_time: datetime, now: datetime, max_age: timedelta = MAX_BUILD_AGE) -> None:
    """Refuse to mail a digest older than `max_age` (ROADMAP.md item 111).

    This script always rebuilds fresh immediately before calling it (see
    send-newsletter.yml), so under the current workflow this check should
    never actually trip - it exists as insurance against exactly the
    failure mode that prompted it: a scheduled Actions run silently
    dropped rather than delayed, which produces no job and so no failure
    email either. It cannot detect that directly (nothing runs to check
    it), but it does catch anything that would otherwise let a stale
    build get mailed - a future refactor that separates build and send,
    or a manual run against a checkout whose build step didn't run as
    expected.
    """
    age = now - build_time
    if age > max_age:
        raise SendError(
            f"docs/feed.xml was last built {age} ago (older than {max_age}) - "
            "refusing to mail a possibly-stale digest. Run scripts/build_digest.py "
            "and retry, or investigate why the regular build didn't happen."
        )


def read_weekend_event_count(region_id: str, path: Path = WEEKEND_SIGNAL_PATH) -> int:
    """How many dated weekend events the just-finished build found for
    `region_id` - the total across every region when `region_id` is the
    COMBINED_REGION sentinel (what the combined issue actually mails),
    one region's own count otherwise.

    Missing or corrupt reads as 0, the same fail-loud-not-crash posture
    read_build_timestamp() takes toward a missing feed.xml: a floor this
    script can't evaluate should block a delivery mode, not skip the
    check silently.
    """
    if not path.exists():
        raise SendError(f"No {path} - run scripts/build_digest.py first")
    try:
        signal = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise SendError(f"Could not read {path}: {exc}")
    if region_id == COMBINED_REGION:
        return int(signal.get("total", 0))
    return int(signal.get("region_counts", {}).get(region_id, 0))


def assert_weekend_is_not_thin(count: int, region_id: str, min_events: int = MIN_WEEKEND_EVENTS) -> None:
    """Refuse to mail an issue with fewer than `min_events` dated events
    (ROADMAP.md item 172) - a thin issue teaches subscribers to ignore it
    (item 155's argument for why the early sends matter most), and this
    site's whole differentiation is freshness (items 162/163), not volume
    padding. Skipping a week deliberately, if the owner wants that, is a
    decision for a human, not this script - all this does is stop a thin
    issue from going out mechanically.
    """
    if count < min_events:
        raise SendError(
            f"Only {count} dated event(s) for {region_id!r} this week (floor: {min_events}) - "
            "refusing to mail a newsletter issue this thin. Check data/source_health.json for "
            "a silently broken source, or use --force-thin if this week's thinness is real and "
            "expected."
        )


def fetch_subscriber_count(api_key: str, subscriber_type: str, *, url: str = BUTTONDOWN_SUBSCRIBERS_URL) -> int:
    """How many Buttondown subscribers currently hold `subscriber_type`
    ("regular" or "unactivated") - only the `count` field of the
    standard paginated list response, never the subscriber list itself.
    Raises on any transport error, same as `post_to_buttondown` - a
    failed check here should stop a send exactly as loudly as a failed
    send itself, not be swallowed into "assume it's fine."
    """
    response = requests.get(
        url,
        headers={"Authorization": f"{BUTTONDOWN_AUTH_SCHEME} {api_key}"},
        params={"type": subscriber_type},
        timeout=30,
    )
    response.raise_for_status()
    return int(response.json().get("count", 0))


def assert_has_confirmed_subscribers(regular_count: int) -> None:
    """Refuse to mail nobody while reporting success (ROADMAP.md item
    190). Item 187's first live metrics call returned `recipients: 0`
    for this business's only send so far; Buttondown enforces double
    opt-in by default and cannot be made not to, so an address that
    never clicks its confirmation link sits in `unactivated` forever
    and never counts as a subscriber. `send_newsletter.py` already
    guards build freshness and issue thinness before every real send -
    both are about *content*. This is the first guard about *audience*,
    and the send-doesn't-use-my-name path (item 105's combined issue)
    can produce exactly this silently until now: a 2xx from Buttondown
    that mailed a list of zero, indistinguishable from a real send
    unless something checks first.
    """
    if regular_count < 1:
        raise SendError(
            "Buttondown reports 0 confirmed (type=regular) subscribers - refusing to "
            "mail a newsletter that would reach nobody while reporting success. Check "
            "whether real subscribers are stuck in `unactivated` (Buttondown's double "
            "opt-in - see item 191's confirmation-flow fix) before assuming the list is "
            "genuinely empty. Use --force-empty-audience only if sending to zero "
            "confirmed subscribers is deliberate."
        )


def post_to_buttondown(
    subject: str, html: str, api_key: str, mode: str, *, now: datetime | None = None, overrides: dict | None = None
) -> dict:
    """Create the email in Buttondown. Raises SendError with the API's own
    message on any non-2xx, so a wrong endpoint or a plan that gates API
    access fails loudly on the first run instead of looking like success.
    """
    payload = {"subject": subject, "body": html}
    if mode == "send":
        status = STATUS_SEND
    elif mode == "schedule":
        status = STATUS_SCHEDULED
        # Buttondown's own docs example is a "Z"-suffixed UTC string
        # ("2024-12-31T12:00:00Z"), not an offset like "-05:00" -
        # next_thursday_morning() returns America/Chicago-zoned (the
        # correct absolute moment either way, since isoformat() encodes
        # the offset), but sending our own offset format bets Buttondown's
        # parser treats "-05:00" as an actual offset rather than silently
        # reading it as UTC and shipping six hours early - a wrong-time
        # send that would clear as "success" and never surface the loud
        # failure this module's docstring is counting on. Converting to
        # UTC and matching their documented format exactly removes that
        # bet without changing the real moment being sent.
        payload["publish_date"] = next_delivery(now or datetime.now(timezone.utc), overrides).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        status = STATUS_DRAFT
    payload["status"] = status
    headers = {
        "Authorization": f"{BUTTONDOWN_AUTH_SCHEME} {api_key}",
        "Content-Type": "application/json",
    }
    if status == STATUS_SEND:
        headers[LIVE_SEND_HEADER] = "true"
    response = requests.post(
        BUTTONDOWN_API_URL,
        headers=headers,
        json=payload,
        timeout=30,
    )
    if not response.ok:
        raise SendError(
            f"Buttondown returned {response.status_code}: {response.text[:600]}"
        )
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text[:600]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read and validate the built email, print what would be sent, "
        "and make no network call.",
    )
    parser.add_argument(
        "--force-thin",
        action="store_true",
        help="Send/schedule anyway even if this week's issue has fewer than "
        f"{MIN_WEEKEND_EVENTS} dated events - use only when that thinness "
        "is real and deliberate, not to silence a source that broke.",
    )
    parser.add_argument(
        "--force-empty-audience",
        action="store_true",
        help="Send/schedule anyway even if Buttondown reports 0 confirmed "
        "subscribers (ROADMAP.md item 190) - use only when mailing zero "
        "confirmed subscribers is deliberate, not to bypass a real "
        "double-opt-in problem.",
    )
    parser.add_argument(
        "--force-repeat",
        action="store_true",
        help="Send/schedule even though another issue was sent or scheduled in "
        "the last four days - only for a deliberate second issue.",
    )
    parser.add_argument(
        "--check-due",
        action="store_true",
        help="Print due=true/false (and append it to $GITHUB_OUTPUT) for the "
        "scheduled runs, then exit (ROADMAP.md item 491).",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    overrides = load_delivery_overrides()
    if args.check_due:
        due = issue_is_due(datetime.now(timezone.utc), overrides)
        line = f"due={'true' if due else 'false'}"
        print(line)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return 0

    try:
        cfg = load_send_config()
    except SendError as exc:
        logger.error("%s", exc)
        return 1

    if not cfg["enabled"]:
        logger.info("send.enabled is false in config/newsletter.yaml - nothing to do.")
        return 0
    if not cfg["region"]:
        logger.error("send.region is not set in config/newsletter.yaml.")
        return 1

    try:
        subject, html = read_built_email(cfg["region"])
    except SendError as exc:
        logger.error("%s", exc)
        return 1
    # ROADMAP.md item 507: the per-reader body goes out only once a test draft
    # has been checked against the previews and recorded as verified.
    clip_html = html
    if cfg["region"] == COMBINED_REGION and per_reader_verified():
        conditional = DOCS_DIR / "combined-email-conditional.html"
        if conditional.exists():
            html = conditional.read_text(encoding="utf-8")
            logger.info("Per-reader email: sending the conditional body (each reader's town first).")

    now = datetime.now(timezone.utc)
    try:
        assert_build_is_fresh(read_build_timestamp(), now)
    except SendError as exc:
        logger.error("%s", exc)
        return 1

    # ROADMAP.md item 172: only a real delivery mode is worth blocking - a
    # thin draft is still useful to look at (it's how a human decides
    # whether to skip the week), so this only guards send/schedule. Same
    # posture as assert_build_is_fresh above: checked during --dry-run too,
    # so the floor shows up in a validation run rather than only on the
    # real attempt.
    if cfg["mode"] in DELIVERY_MODES:
        if args.force_thin:
            logger.info("--force-thin set - skipping the minimum-dated-events check.")
        else:
            try:
                assert_weekend_is_not_thin(read_weekend_event_count(cfg["region"]), cfg["region"])
            except SendError as exc:
                logger.error("%s", exc)
                return 1

    # A repeat guard: never send or schedule twice for one weekend. Item 641:
    # an email already scheduled for exactly this delivery is refreshed in
    # place instead (until an hour before it goes), never duplicated.
    refresh_id = None
    delivery_at = now if cfg["mode"] == "send" else next_delivery(now, overrides)
    if cfg["mode"] in DELIVERY_MODES and not args.dry_run and not args.force_repeat:
        key = os.environ.get(API_KEY_ENV, "").strip()
        if key:  # item 572: ask Buttondown first; the local log is the fallback
            try:
                clash = buttondown_conflict(key, delivery_at)
            except requests.RequestException as exc:
                logger.warning("Could not list Buttondown's emails (%s); checking the local send history instead.", exc)
                clash = None
            if clash:
                verdict = refreshable(clash, delivery_at, now) if cfg["mode"] == "schedule" else "clash"
                if verdict == "frozen":
                    logger.info("Email %s is scheduled for %s, within %d minutes: left as it is.", clash["id"], clash["publish_date"], REFRESH_FREEZE.seconds // 60)
                    return 0
                if verdict == "refresh":
                    refresh_id = str(clash["id"])
                else:
                    logger.error("Not sending: Buttondown already has %s email %s (%r, %s) within %d days of this delivery. Use --force-repeat only for a deliberate second issue.",
                                 clash["status"], clash["id"], clash.get("subject"), clash["publish_date"], REPEAT_WINDOW.days)
                    return 1
    if cfg["mode"] in DELIVERY_MODES:
        previous = recent_delivery(load_send_history(), now)
        recorded = _parse_when((previous or {}).get("publish_date"))
        if previous and recorded and abs(recorded - delivery_at) > REPEAT_WINDOW:
            previous = None  # item 641: a properly spaced earlier delivery, not a repeat
        if previous and not args.force_repeat:
            verdict = refreshable(previous, delivery_at, now) if cfg["mode"] == "schedule" else "clash"
            if verdict == "frozen":
                logger.info("%r is scheduled for %s, within %d minutes: left as it is.", previous.get("subject"), previous.get("publish_date"), REFRESH_FREEZE.seconds // 60)
                return 0
            if verdict == "refresh" and previous.get("buttondown_id"):
                refresh_id = refresh_id or str(previous["buttondown_id"])
            else:
                logger.error(
                    "Not sending: %r was already %s at %s (within %d days). Use --force-repeat "
                    "only for a deliberate second issue.",
                    previous.get("subject"), "scheduled" if previous.get("mode") == "schedule" else "sent",
                    previous.get("timestamp"), REPEAT_WINDOW.days,
                )
                return 1
    if refresh_id:
        logger.info("Email %s is already scheduled for %s: refreshing its subject and body (item 641).", refresh_id, delivery_at.isoformat())

    # The banner comes first and names the outcome, not the setting. An
    # earlier version printed "Mode: send" directly above "Dry run - no
    # request made", which read as a successful send in the Actions log
    # and cost a real debugging cycle.
    # `banner_verb` stays shouty for the LIVE banner; `plain_verb` is the
    # lowercase phrasing the dry-run completion message uses - built
    # separately rather than by calling .lower() on banner_verb, which
    # would also mangle the ISO timestamp's "T" separator in schedule mode.
    if cfg["mode"] == "send":
        banner_verb, plain_verb = "SEND to every subscriber", "send"
    elif cfg["mode"] == "schedule":
        scheduled_for = next_delivery(now, overrides).isoformat()
        banner_verb, plain_verb = f"SCHEDULE for {scheduled_for}", f"schedule for {scheduled_for}"
    else:
        banner_verb, plain_verb = "create a DRAFT in Buttondown", "create the draft"
    if args.dry_run:
        logger.info("=== DRY RUN - validating only, no email will be created ===")
    else:
        logger.info("=== LIVE: this will %s ===", banner_verb)
    html_bytes = html_byte_size(clip_html)  # one reader's version, not every town's at once
    logger.info("Region:  %s", cfg["region"])
    logger.info("Subject: %s", subject)
    logger.info("Size:    %d bytes", html_bytes)
    logger.info("Configured mode: %s", cfg["mode"])

    # Gmail clips HTML email over ~102KB. The template is ~6KB, so this is
    # a guard against a future regression, not a live concern.
    if html_bytes > 102_000:
        logger.warning("Email exceeds ~102KB and will be clipped by Gmail.")

    if args.dry_run:
        logger.info(
            "Dry run complete - nothing was created or sent. Re-run with the "
            "'dry run' box UNTICKED to actually %s.",
            plain_verb,
        )
        return 0

    api_key = os.environ.get(API_KEY_ENV, "").strip()
    if not api_key:
        logger.error(
            "%s is not set. Add it as a repository secret; without it there is "
            "nothing to authenticate with.",
            API_KEY_ENV,
        )
        return 1

    # ROADMAP.md item 190: the first guard about *audience* rather than
    # content - assert_build_is_fresh and assert_weekend_is_not_thin above
    # are both about content. A draft doesn't mail anyone regardless of
    # audience size, so this only runs for a real delivery mode, same
    # scoping as the thin-issue check.
    regular_subscriber_count = None
    if cfg["mode"] in DELIVERY_MODES:
        try:
            regular_subscriber_count = fetch_subscriber_count(api_key, "regular")
        except requests.RequestException as exc:
            logger.error("Network error checking Buttondown subscriber count: %s", exc)
            return 1
        logger.info("Confirmed (type=regular) subscribers: %d", regular_subscriber_count)
        # ROADMAP.md item 190's own "not done yet" note: purely
        # informational, never affects the guard decision above (which
        # only needs the regular count to decide), and a failure here
        # must never block an otherwise-valid send over a diagnostic
        # extra call - "one subscriber, zero confirmed" vs "zero
        # subscribers" is worth being able to tell apart from this log
        # alone, but it's not worth failing a send to find out.
        try:
            unactivated_count = fetch_subscriber_count(api_key, "unactivated")
            logger.info("Unconfirmed (type=unactivated) subscribers: %d", unactivated_count)
        except requests.RequestException as exc:
            logger.warning("Could not check unactivated subscriber count: %s", exc)
        if args.force_empty_audience:
            logger.info("--force-empty-audience set - skipping the confirmed-subscriber check.")
        else:
            try:
                assert_has_confirmed_subscribers(regular_subscriber_count)
            except SendError as exc:
                logger.error("%s", exc)
                return 1

    try:
        if refresh_id:  # item 641
            result = dict(patch_buttondown_email(refresh_id, subject, html, api_key) or {}, id=refresh_id)
        else:
            result = post_to_buttondown(subject, html, api_key, cfg["mode"], now=now, overrides=overrides)
    except SendError as exc:
        logger.error("%s", exc)
        return 1
    except requests.RequestException as exc:
        logger.error("Network error talking to Buttondown: %s", exc)
        return 1

    # ROADMAP.md item 114: recorded after a real 2xx from Buttondown, not
    # before - a positive record has to mean the API actually accepted
    # this, not merely that this script attempted it. If writing the
    # record itself fails, that's a real bug worth a loud failure of its
    # own next run, not swallowed here - the send already succeeded and
    # this script shouldn't report success as anything but success.
    history = load_send_history()
    if refresh_id:  # item 641: the same delivery, refreshed; no second record
        history = mark_refreshed(history, refresh_id, subject, now.isoformat(), cfg["region"], delivery_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    else:
        history = record_send(
            history,
            timestamp=now.isoformat(),
            subject=subject,
            buttondown_id=str(result.get("id", "")),
            region=cfg["region"],
            mode=cfg["mode"],
            pre_send_subscriber_count=regular_subscriber_count,
            publish_date=delivery_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if cfg["mode"] == "schedule" else None,
        )
    save_send_history(history)
    check_free_plan_cap(regular_subscriber_count)  # ROADMAP.md item 349

    # ROADMAP.md item 280: a frozen copy of what was sent, for the site's own
    # /issues/ archive. Drafts are never archived; only mail that went out or
    # is scheduled to. Written once and never overwritten, except by a refresh
    # of the same scheduled email before it goes (item 641).
    if cfg["mode"] in ("send", "schedule"):
        issue_day = now.astimezone(SEND_TIMEZONE).date() if cfg["mode"] == "send" else next_delivery(now, overrides).date()
        issue_path = ISSUES_DIR / f"{issue_day.isoformat()}.html"
        if refresh_id or not issue_path.exists():
            ISSUES_DIR.mkdir(parents=True, exist_ok=True)
            issue_path.write_text(clip_html, encoding="utf-8")  # the shared layout, never the template tags (item 507)

    if cfg["mode"] == "send":
        logger.info("Sent. Buttondown id: %s", result.get("id", "?"))
    elif refresh_id:
        logger.info("Refreshed %s, still scheduled for %s.", refresh_id, delivery_at.isoformat())
    elif cfg["mode"] == "schedule":
        logger.info(
            "Scheduled for %s. Buttondown id: %s",
            next_delivery(now, overrides).isoformat(),
            result.get("id", "?"),
        )
    else:
        logger.info(
            "Draft created (id: %s). Open Buttondown and send it when it looks right.",
            result.get("id", "?"),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
