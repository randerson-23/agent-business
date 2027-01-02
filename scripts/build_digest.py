#!/usr/bin/env python3
"""Build the multi-region weekend/trip digest: fetch sources, tag events,
render a page per region plus a hub page listing all regions.

Usage:
    python3 scripts/build_digest.py

Designed to run unattended from a scheduled GitHub Actions workflow. Every
network call is fail-soft (see fetchers.py) so a single broken source never
blocks publication — the section just falls back to an "no live updates"
message, and the evergreen block always renders. Tagging (see tagging.py)
is best-effort in the same spirit: a missed tag never blocks a build.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import statistics
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, unquote_plus, urlencode, urlparse
from html import escape, unescape
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

import yaml
from jinja2 import Environment, FileSystemLoader
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).parent))
from fetchers import FETCHERS, MAX_ITEMS_PER_SOURCE, fetch_night_forecast, fetch_rainoutline, fetch_weather, safe_http_url, submit_bing_urls, submit_indexnow  # noqa: E402
import warm_prospects  # noqa: E402
from tagging import _ADULT_TITLE, SENSORY_FRIENDLY, infer_tags, is_family_dance, is_informational, is_online_event, is_registration_notice, merge_default_tags, parse_registration_deadline, parse_registration_opens, tag_display  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("build_digest")

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
REGIONS_DIR = CONFIG_DIR / "regions"
TEMPLATES_DIR = ROOT / "templates"
FONTS_DIR = ROOT / "assets" / "fonts"
OUTPUT_DIR = ROOT / "docs"
SOURCE_HEALTH_PATH = ROOT / "data" / "source_health.json"
SOURCE_HEALTH_HISTORY_LEN = 10

# ROADMAP.md item 209: item 51's health-regression exit(1) is correct
# for build-digest.yml, whose own "if: always()" commit step still
# publishes the site regardless and only relies on this exit code to
# email the owner. tests.yml runs this same pipeline against live
# external data as a "did the code crash" smoke test on every PR, with
# no such override - a village calendar genuinely going quiet for real
# (confirmed via real GitHub Actions run #189/#190's logs, not this
# sandbox's own blocked network) now fails that check on every push
# regardless of what the PR actually changed, which trains a reviewer
# to read a red "Tests" check as "probably just content, not code."
# Set only by tests.yml's smoke-test step.
SMOKE_TEST_ENV_VAR = "BUILD_DIGEST_SMOKE_TEST"


BUILD_ALARMS_PATH = ROOT / "data" / "build_alarms.json"


def build_alarm_list(regressions: list, truncated: list, newly_broken: list, never_recorded: list) -> list[dict]:
    """ROADMAP.md item 782: the build's data-quality alarms, for the watchdog's
    issue. They never change the build's exit code."""
    return ([{"kind": "health regression", "source": k} for k in regressions]
            + [{"kind": "truncation", "source": k} for k in truncated]
            + [{"kind": "newly broken", "source": k} for k in newly_broken]
            + [{"kind": "never recorded", "source": k} for k in never_recorded])


def write_build_alarms(alarms: list[dict], now: datetime, path: Path | None = None) -> None:
    (path or BUILD_ALARMS_PATH).write_text(json.dumps({"built_at": now.isoformat(timespec="seconds"), "alarms": alarms}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


# ROADMAP.md item 181 (forty-third research pass): a source that fails
# transport on *every* build since it was added never gets a single
# entry in source_health.json above - item 55's "skip a transport
# failure rather than record a misleading 0" is correct for a one-off
# failure, but taken to its extreme it means a permanently-403'd source
# gets no history at all, forever, rather than a forgiving gap. Tracked
# here as a separate file rather than folded into source_health.json's
# own per-key list, so item 55's schema and reasoning (a count history
# that is never polluted with transport-failure noise) stay untouched -
# this is an addition, not a rework.
TRANSPORT_FAILURE_PATH = ROOT / "data" / "source_transport_failures.json"

# ROADMAP.md item 194: the streak above answers "is it down right now" and
# can never see a source that fails every other build (its streak never
# passes 1, and the chronic threshold is 3). This is the trailing window the
# item asked for: for each source, one character per recent build, "1" for a
# transport failure and "0" for a success, oldest first. Kept in its own file
# so item 181's integer streaks, and everything that reads them, are
# untouched.
FAILURE_WINDOW_PATH = ROOT / "data" / "source_failure_window.json"
FAILURE_WINDOW_SIZE = 24
FLAPPING_MIN_BUILDS = 8
FLAPPING_MIN_RATE = 0.2
CONSECUTIVE_TRANSPORT_FAILURE_ALERT_THRESHOLD = 3

# ROADMAP.md item 185 (forty-fourth research pass): the streak above
# tells you a source is chronically failing transport but not *how* -
# "403 on every request" and "DNS does not resolve" currently record
# identically. A separate file, not a reworked source_transport_failures.json:
# that file already has real, committed history under its current flat
# {key: streak_int} shape, and this is an addition, not a schema
# migration of something another consumer already depends on.
TRANSPORT_FAILURE_DETAIL_PATH = ROOT / "data" / "source_transport_failure_details.json"

# ROADMAP.md item 197 (forty-sixth research pass): a page built from 22
# of 25 configured sources looks identical to one built from 25 - the
# "partial freshness degradation" failure mode, where the page stays
# technically fresh but is quietly incomplete. This file records the
# numerator/denominator of the build that just ran, so llms.txt, the
# About page and feed.xml can state a real completeness figure instead
# of the one timestamp this site currently makes do triple duty as
# "data as of," "loaded at" and "built at" all at once. A new file, not
# a migration of source_health.json's per-source counts: this is a
# single build-wide fact, not a per-source history.
SOURCE_COMPLETENESS_PATH = ROOT / "data" / "source_completeness.json"

# ROADMAP.md item 172: a small, committed JSON file (same pattern as
# source_health.json above) recording how many dated weekend events each
# region contributed to the build just finished - the signal
# send_newsletter.py reads to refuse mailing a thin issue, the same way
# it already refuses to mail a stale one via read_build_timestamp()'s
# feed.xml check. Regenerated by CI on every build, same as docs/.
WEEKEND_SIGNAL_PATH = ROOT / "data" / "weekend_signal.json"

# ROADMAP.md item 186 (forty-fourth research pass): every existing
# detector answers "is the source working?" - none answers "is the
# region producing?" Des Plaines proved the gap: four sources, zero
# transport failures, 37 items fetched, and still 0 weekend events for
# two builds running, because nothing it returns lands inside the
# Fri/Sat/Sun window. weekend_signal.json above only ever holds the
# latest build's snapshot (send_newsletter.py reads it that way on
# purpose), so a *trailing* history needs its own file - same pattern
# as source_transport_failures.json: an addition, not a rework of the
# file another consumer already depends on.
WEEKEND_HISTORY_PATH = ROOT / "data" / "weekend_signal_history.json"
WEEKEND_HISTORY_LEN = 10
ZERO_WEEKEND_ALERT_THRESHOLD = 3

DETAIL_MAX_LEN = 160

# The real domain, registered 2026-09-15 (ROADMAP.md Phase 9, item 39/46 -
# open since day one). Used for canonical links, the sitemap, llms.txt and
# every cross-region link. Kept as one constant precisely so this move cost
# one line; the github.io URL it replaced still works, because GitHub Pages
# redirects the old *.github.io path to a configured custom domain.
SITE_BASE_URL = "https://withintenmiles.com/"

# GitHub Pages reads the custom domain from a CNAME file in the published
# directory. docs/ is regenerated by CI on every build, so this has to be
# emitted by the build rather than committed once - otherwise the first
# rebuild after setup would silently drop the domain and the site would
# fall back to github.io.
CUSTOM_DOMAIN = "withintenmiles.com"
# Every region is in the Chicago area; event times are shown and serialised in it.
LOCAL_TZ = ZoneInfo("America/Chicago")

# IndexNow key (ROADMAP.md Phase 11 #72) - not a secret, just a value that
# has to match between this constant and the key file published at the
# site root (docs/<key>.txt), which is how IndexNow verifies the submitter
# actually controls the domain. Fixed rather than regenerated per build,
# same reasoning as CUSTOM_DOMAIN: a value CI re-derives differently every
# run would break its own verification. Any 8-128 char [A-Za-z0-9-] string
# works.
#
# ROADMAP.md item 265: the first key (f3b7799b..., generated with
# `secrets.token_hex(16)`) was bound by Bing while the site was still
# unverified, and every ping returned 403 UserForbiddedToAccessSite even
# with the key file live. Replaced 2026-10-10 by a key the owner generated
# in Bing Webmaster Tools -> IndexNow after verifying the site. The old key
# file keeps being published until RETIRED_INDEXNOW_KEYS_UNTIL, since
# submissions already made under it are checked against it.
INDEXNOW_KEY = "c0dde656278c4dbbad752d8e9475a255"
RETIRED_INDEXNOW_KEYS = ("f3b7799bed06aac4295ec9134d53b014",)
RETIRED_INDEXNOW_KEYS_UNTIL = date(2026, 11, 9)

# The site's real first launch (PR #1, 2026-08-26) - used for the honest
# "running since" line on /sponsor (ROADMAP.md Phase 11 #58). Fixed, not
# derived from git log at build time, so it can't silently drift if
# history is ever rewritten.
LAUNCH_DATE = date(2026, 8, 26)

# The one canonical name for this site, used everywhere a page names its
# own publisher - <title>, og:title, and every WebPage's schema.org name.
# Before this constant existed, region pages independently built a
# shortened "{region} — Weekend Planner" title while every other page
# said "Weekend & Trip Planner" - two different strings for what should
# read as one entity to a search/AI crawler (ROADMAP.md Phase 11 #22
# follow-up, entity-naming audit).
SITE_NAME = "Within Ten"

# The stable @id for the Organization entity every page's WebSite node
# references (ROADMAP.md Phase 11 #99) - defined fully once, on the
# About page, and pointed to by @id everywhere else rather than
# re-declared, the standard schema.org pattern for one entity spanning
# many pages.
ORGANIZATION_ID = SITE_BASE_URL + "about/#organization"


# ROADMAP.md item 255: Google's plain "preferred source" deeplink (no script),
# built from the one domain constant so it can never disagree with CNAME.
PREFERRED_SOURCE_URL = f"https://google.com/preferences/source?q={CUSTOM_DOMAIN}"

# ROADMAP.md item 254: after "Subscribe", the signup shows one button to open
# the reader's own inbox, chosen from the part of the address after "@". Each
# row is (button label, URL, domains). The same table is rendered into the page
# for the script, so Python (tested) and the browser cannot disagree.
WEBMAIL_PROVIDERS = (
    ("Open Gmail", "https://mail.google.com/mail/u/0/#search/from%3Abuttondown", ("gmail.com", "googlemail.com")),
    ("Open Yahoo Mail", "https://mail.yahoo.com/", ("yahoo.com", "ymail.com")),
    ("Open AOL Mail", "https://mail.aol.com/", ("aol.com",)),
    ("Open Outlook", "https://outlook.live.com/mail/0/", ("outlook.com", "hotmail.com", "live.com", "msn.com")),
    ("Open iCloud Mail", "https://www.icloud.com/mail/", ("icloud.com", "me.com", "mac.com")),
)


def webmail_provider(address: str) -> tuple[str, str] | None:
    """(button label, URL) for an email address's webmail, or None when the
    domain is not one we know. Only the part after the last "@" counts and
    case does not, so "Ann@GMAIL.com" matches and "ann@mail.yahoo.com" (not
    an address domain) does not."""
    domain = address.rsplit("@", 1)[-1].strip().lower() if "@" in address else ""
    for label, url, domains in WEBMAIL_PROVIDERS:
        if domain in domains:
            return label, url
    return None


LATEST_ISSUE: dict = {"url": None}  # item 626: "See this week's email" under each signup form


def latest_issue_url(issues: list[dict]) -> str | None:
    """Item 626: the newest archived issue page (repeats excluded), tagged so
    the clicks are countable."""
    kept, _ = split_repeat_issues(issues)
    return f"{SITE_BASE_URL}issues/{kept[0]['date']}/?utm_source=site&utm_content=signup-preview" if kept else None


@lru_cache(maxsize=1)
def get_template_env() -> Environment:
    """The one Jinja2 Environment every render_* function in this module
    uses. Every call site used to build its own with identical arguments
    - a code-review pass found 8 of them, none adding a filter/global the
    others lacked - which re-parses every .html.j2 file on every single
    page render for no reason a single build ever needed. `lru_cache`
    makes this a one-time cost per process.
    """
    # ROADMAP.md item 305: trim_blocks/lstrip_blocks stop every {% %} line
    # leaving a blank, indented line behind in the output.
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters["short"] = lambda text, n=70: (str(text)[: n - 1].rstrip() + "…") if len(str(text)) > n else str(text)
    env.filters["display_title"] = display_title
    env.globals["email_surfaces"] = EMAIL_SURFACES
    env.globals["email_inks"] = EMAIL_INKS
    env.globals["preferred_source_url"] = PREFERRED_SOURCE_URL
    env.globals["webmail_providers"] = [[label, url, list(domains)] for label, url, domains in WEBMAIL_PROVIDERS]
    env.globals["latest_issue"] = LATEST_ISSUE  # item 626: filled in main(), read at render time
    return env


def load_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_regions() -> list[dict]:
    # `sorted()` makes the order deterministic (alphabetical by filename:
    # Arlington Heights, Des Plaines, Mount Prospect, Palatine) rather than
    # filesystem-listing order, which matters beyond cosmetics since
    # 2026-09-17: item 108 found the combined email's signup form can't
    # tell which town a subscriber is in (no per-region segmentation on
    # Buttondown's free plan - the same constraint item 105 hit), so
    # "the reader's own region first" isn't implementable. The fallback is
    # a fixed, statable order - this one - named in
    # config/newsletter.yaml's `detail` field so the promise matches what
    # actually ships.
    regions = []
    for path in sorted(REGIONS_DIR.glob("*.yaml")):
        if path.name.startswith("_"):
            continue  # item 416: a `_candidate-*.yaml` is measured in the shadow, never published
        cfg = load_yaml(path)
        if "region" not in cfg:
            logger.warning("Skipping %s: missing top-level `region` key", path)
            continue
        regions.append(cfg)
    return regions


CANDIDATE_REGIONS_PATH = ROOT / "data" / "candidate_regions.json"
CANDIDATE_KEEP_DAYS = 30


def load_candidate_regions() -> list[dict]:
    return [load_yaml(p) for p in sorted(REGIONS_DIR.glob("_candidate-*.yaml"))]


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def candidate_week_counts(blocks: list[dict], existing_titles: set[str], today: date) -> dict:
    """ROADMAP.md item 416: what a candidate town's sources hold for the next
    seven days - dated events, attendable ones, family-tagged ones, and how
    many have a title no existing town lists - plus how many each source gave."""
    end = today + timedelta(days=7)
    dated = attendable = family = distinct = 0
    sources = {}
    for block in blocks:
        sources[block["section"]] = sources.get(block["section"], 0) + len(block.get("events") or [])
        for e in block.get("events") or []:
            day = _event_day(e)
            if day is None or not (today <= day < end):
                continue
            dated += 1
            if e.get("attendable", True):
                attendable += 1
                if "kid_friendly" in (e.get("tags") or []) or family_relevance(e) >= 1:
                    family += 1
                if _norm_title(e.get("title", "")) not in existing_titles:
                    distinct += 1
    return {"dated": dated, "attendable": attendable, "family": family, "distinct": distinct, "source_items": sources}


def record_candidate_counts(history: dict, name: str, counts: dict, today: date, keep_days: int = CANDIDATE_KEEP_DAYS) -> dict:
    """One record per candidate per day (a rebuild the same day replaces it),
    the last `keep_days` days only."""
    history = {k: list(v) for k, v in history.items()}
    rows = [r for r in history.get(name, []) if r["date"] != today.isoformat()]
    rows.append({"date": today.isoformat(), **counts})
    cutoff = (today - timedelta(days=keep_days)).isoformat()
    history[name] = sorted((r for r in rows if r["date"] >= cutoff), key=lambda r: r["date"])
    return history


def shadow_fetch_candidates(existing_titles: set[str], now: datetime) -> None:
    """Fetch every `_candidate-*.yaml`, count it, record data/candidate_regions.json, publish nothing."""
    try:
        history = json.loads(CANDIDATE_REGIONS_PATH.read_text(encoding="utf-8"))
        history = history if isinstance(history, dict) else {}
    except (OSError, ValueError):
        history = {}
    today = now.astimezone(LOCAL_TZ).date()
    for cfg in load_candidate_regions():
        blocks = fetch_region_sections(cfg, now=now)
        history = record_candidate_counts(history, cfg["region"]["id"], candidate_week_counts(blocks, existing_titles, today), today)
    CANDIDATE_REGIONS_PATH.write_text(json.dumps(history, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def load_newsletter_config(newsletter_cfg: dict) -> dict:
    """Email capture context (ROADMAP.md Phase 11 #12) - a Buttondown
    embed that only renders a live signup form once a real account's
    username is configured; otherwise the page shows the same headline/
    detail with an honest "coming soon" message instead of a form that
    would post to nothing. See config/newsletter.yaml for why: signing up
    for an email service is a human/paid action this repo can't do on its
    own, same as Stripe for the sponsor page.
    """
    username = (newsletter_cfg.get("buttondown_username") or "").strip()
    return {
        "configured": bool(username),
        "buttondown_username": username,
        "headline": newsletter_cfg.get("headline") or "Get it in your inbox",
        "detail": newsletter_cfg.get("detail") or "",
        # ROADMAP.md item 246: the no-account "Add your event" form, once the
        # owner has created it.
        "event_form_url": str(newsletter_cfg.get("event_form_url") or "").strip() or None,
    }


def load_analytics_config(analytics_cfg: dict) -> dict:
    """Privacy-first analytics context (ROADMAP.md Phase 11 #23) - a
    GoatCounter site code that only gets a tracking script embedded once
    a real account's code is configured; unconfigured means no script at
    all, not a broken one. See config/analytics.yaml for why: signing up
    for a hosted analytics account is a human action this repo can't do
    on its own, same pattern as load_newsletter_config() above.
    """
    code = (analytics_cfg.get("goatcounter_code") or "").strip()
    return {
        "configured": bool(code),
        "goatcounter_code": code,
        # ROADMAP.md item 253: Pinterest's site-claim token, rendered as a
        # <meta> on the home page only when the owner sets it.
        "pinterest_domain_verify": (analytics_cfg.get("pinterest_domain_verify") or "").strip(),
        # ROADMAP.md item 451: Bing Webmaster's XML-file verification code.
        "bing_site_auth": re.sub(r"[^A-Za-z0-9]", "", str(analytics_cfg.get("bing_site_auth") or "")),
    }


def bing_site_auth_xml(code: str) -> str | None:
    """ROADMAP.md item 451: the body of BingSiteAuth.xml, or None when no code is set."""
    return f'<?xml version="1.0"?><users><user>{code}</user></users>' if code else None


def load_maps_config(maps_cfg: dict) -> dict:
    """Which provider supplies the interactive street map layered over the
    inline-SVG region map.

    Defaults to OpenStreetMap's official export embed, which needs no API
    key and no billing account - so unlike analytics.yaml and
    newsletter.yaml, this feature is *on* out of the box rather than
    waiting on a human to sign up for something.

    Google is supported but only when a real key is present: the Maps
    Embed API returns a grey "for development purposes only" tile wash
    without one, which is worse than OSM working. An unset key therefore
    falls back rather than emitting a URL known to render broken.
    """
    provider = (maps_cfg.get("provider") or "osm").strip().lower()
    key = (maps_cfg.get("google_api_key") or "").strip()
    if provider == "google" and not key:
        provider = "osm"
    return {"provider": provider, "google_api_key": key}


# Formats seen in the wild beyond RFC 822 (pubDate) and RFC 5545 (ICS),
# most likely to show up if a source's `date` field is ever hand-set in
# config or a future fetcher extracts human-readable text ("Sat, Sep 6" /
# "September 6, 2026" / "9/6/2026") instead of a structured value. Tried
# in order; first match wins.
_EXTRA_DATE_FORMATS = (
    "%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%a, %b %d, %Y", "%a, %b %d %Y",
    "%B %d, %Y", "%b %d, %Y",
    "%m/%d/%Y", "%m/%d/%y",
)


def _try_parse_date(raw: str | None) -> datetime | None:
    """Best-effort parse of whatever date string a source hands us, tried
    against RFC 822 (RSS pubDate) first, then a fixed list of other
    formats seen in the wild. Returns None rather than guessing when
    nothing matches - callers decide what "no date" means for their
    output (a display fallback vs. omitting structured data).
    """
    if not raw:
        return None
    try:
        # An RSS pubDate's offset is not trusted: Communico library feeds
        # (MPPL, DPPL) stamp each event's local start time with "+0000" -
        # a 4:00pm program arrives as "16:00:00 +0000". Read as UTC, every
        # one moved five hours early. The wall-clock time is what the
        # feed means, so keep it and drop the offset.
        return parsedate_to_datetime(raw).replace(tzinfo=None)
    except (TypeError, ValueError):
        pass
    for fmt in _EXTRA_DATE_FORMATS:
        try:
            parsed = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        # ROADMAP.md item 238: an ICS "...Z" time is UTC, not local - left
        # naive, 19:00Z was shown and exported as 7 PM in Chicago.
        return parsed.replace(tzinfo=timezone.utc) if fmt.endswith("Z") else parsed
    return None


def format_event_date(raw: str | None) -> str | None:
    """Best-effort: turn a raw date string into "Aug 28" style display
    text. Falls back to the raw string (or None) if it can't be parsed -
    a card with an odd raw date string is still useful; one that silently
    drops the date isn't.
    """
    if not raw:
        return None
    parsed = _try_parse_date(raw)
    return parsed.strftime("%b %-d") if parsed else raw


def parse_event_date_iso(raw: str | None) -> str | None:
    """Best-effort: turn a raw date string into an ISO 8601 string for
    schema.org/Event structured data (which wants a real machine-readable
    date, unlike the "Aug 28" display text above). Returns None rather
    than a guess when the raw value can't be parsed - omitting startDate
    from structured data is valid; a wrong one isn't.
    """
    parsed = _try_parse_date(raw)
    if parsed is None:
        return None
    # ROADMAP.md item 238: a time that carries a zone is converted to the
    # site's local time, so every consumer (cards, filters, .ics exports)
    # sees the local date and hour. Naive values are already local.
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(LOCAL_TZ)
    return parsed.isoformat()


def schema_start_date(date_iso: str) -> str:
    """startDate for schema.org Event (ROADMAP.md item 238). Google asks for
    ISO 8601 with a timezone offset, or a date alone when the time is
    unknown. A midnight time is how the pipeline represents "no time
    given" (date-only sources, placeholder times), so it becomes a bare
    date - never "T00:00:00", which an agent could read as midnight."""
    dt = datetime.fromisoformat(date_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL_TZ)
    local = dt.astimezone(LOCAL_TZ)
    if local.time() == time(0, 0):
        return local.date().isoformat()
    return local.isoformat()


def json_for_script(payload: object, **kwargs) -> str:
    """JSON for a <script type="application/ld+json"> block. Every `<` becomes
    \\u003c, so no feed-supplied text can close the script tag or open an HTML
    comment inside it (`</script>`, `<!--`), whatever the Jinja `|safe` does."""
    return json.dumps(payload, ensure_ascii=False, **kwargs).replace("<", "\\u003c")


def schema_location(event: dict, region: dict | None = None) -> dict:
    """schema.org Place for an Event (ROADMAP.md item 238 - Google requires
    `location`). The source config's `venue_name` when the source's events
    happen at one known building (a library), else the town itself. Only the town
    and state go in the address: no invented street address, and no ZIP,
    since a town spans several."""
    town = event.get("town") or event.get("nearby_town") or (region or {}).get("name")  # item 584: a nearby card is in its own town
    state = event.get("state") or (region or {}).get("state")
    address = {"@type": "PostalAddress", "addressCountry": "US"}
    if town:
        address["addressLocality"] = town
    if state:
        address["addressRegion"] = state
    if event.get("street_address"):
        address["streetAddress"] = event["street_address"]
        if event.get("postal_code"):
            address["postalCode"] = event["postal_code"]
    name = event.get("venue") or (f"{town}, {state}" if town and state else town) or SITE_NAME
    return {"@type": "Place", "name": name, "address": address}


def truncate(text: str, max_len: int = DETAIL_MAX_LEN) -> str:
    text = (text or "").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rsplit(" ", 1)[0] + "…"


EVENT_PAGE_DETAIL_MAX_LEN = 600


def sentence_cut(text: str, max_len: int = EVENT_PAGE_DETAIL_MAX_LEN) -> str:
    """`text` whole if it fits, else cut at the last sentence end within
    `max_len` (ROADMAP.md item 373: a page's description never ends in the
    card's ellipsis). With no sentence end that early, cut at a word and add
    one - an honest ellipsis beats a clause cut off silently."""
    text = (text or "").strip()
    if len(text) <= max_len:
        return text
    window = text[:max_len]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", window)]
    if ends and ends[-1] >= max_len // 3:
        return window[: ends[-1]].strip()
    return truncate(text, max_len)


def _ics_escape(text: str) -> str:
    """Inverse of fetchers._unescape_ics_text - escape TEXT values per
    RFC 5545 before writing them into an .ics file we generate.

    Normalizes CRLF and a bare CR to LF *before* escaping, then escapes
    that LF the same as any other - RFC 5545 content lines are CRLF-
    terminated externally and a raw CR should never survive into a
    VALUE. Left unhandled, a title/detail containing a literal `\\r`
    (plausible from an RSS/HTML source, which - unlike fetch_ics's own
    parsing - never runs it through a line-splitting pass) would embed
    an un-escaped line break into the generated SUMMARY/DESCRIPTION
    line: many real-world calendar parsers treat a bare CR as a line
    terminator just as leniently as CRLF, letting fetched content inject
    what reads as extra ICS properties into the same VEVENT. Confirmed
    with a real crafted title before fixing it, not assumed - see the
    regression test.
    """
    return (
        (text or "")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\\", "\\\\")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("\n", "\\n")
    )


def _ics_sanitize_url(url: str) -> str:
    """Strip embedded CR/LF from a URL before writing it into a URI-typed
    ICS property (`URL:`) - a real gap _ics_escape() (above) doesn't
    cover, found by checking whether the same bare-CR injection (items
    127/134) had a third, unfixed instance: RFC 5545's TEXT-escaping
    rules only apply to TEXT-valued properties like SUMMARY/DESCRIPTION,
    but `event['url']` (a fetched RSS <link>/HTML href/ICS URL:, never
    line-split the way fetch_ics's own parsing is) flows into `URL:`
    unescaped either way, and a raw CR/LF there corrupts the .ics
    content-line structure exactly like an unescaped one in SUMMARY does
    - a lenient calendar parser reads it as extra injected properties in
    the same VEVENT. Removed outright rather than folded to visible text
    the way _ics_escape() folds a title's CR/LF to `\\n`: RFC 3986 URIs
    never legitimately contain a raw control character, so there is no
    real content to preserve, unlike a title/detail's own line break.
    """
    return re.sub(r"[\r\n]+", "", url or "")


def calendar_span(event: dict) -> tuple[bool, datetime, datetime] | None:
    """ROADMAP.md item 463: (all_day, start, end) for calendar files and links.
    A midnight start is how the pipeline marks "no time given", so it becomes
    an all-day event (end exclusive, the next day or the day after a known
    last day), never 12:00 AM. A timed event ends at the source's own end time
    when one is known and later than the start, else one hour later."""
    if not event.get("date_iso"):
        return None
    try:
        start = datetime.fromisoformat(event["date_iso"])
    except ValueError:
        return None
    if start.tzinfo is not None:
        start = start.astimezone(LOCAL_TZ).replace(tzinfo=None)
    end = None
    if event.get("end_iso"):
        try:
            end = datetime.fromisoformat(event["end_iso"])
            if end.tzinfo is not None:
                end = end.astimezone(LOCAL_TZ).replace(tzinfo=None)
        except ValueError:
            end = None
    if start.time() == time(0, 0):
        first = start.replace(hour=0, minute=0, second=0, microsecond=0)
        last_exclusive = first + timedelta(days=1)
        if end and end.date() > first.date():
            # An all-day DTEND is already exclusive; a timed end on a later day includes that day.
            last_exclusive = datetime.combine(end.date(), time(0, 0)) + (timedelta(days=1) if end.time() != time(0, 0) else timedelta(0))
        return True, first, last_exclusive
    if end is None or end <= start:
        end = start + timedelta(hours=1)
    return False, start, end


def build_ics_data_uri(event: dict) -> str | None:
    """A downloadable "add to calendar" link for an event with a
    machine-readable start date, as a data: URI - no extra output file
    needed, works with a plain <a download> link. Item 463: untimed events
    are all-day (VALUE=DATE), and the source's end time is used when known;
    otherwise a one-hour default, an approximation stated nowhere as fact.
    """
    span = calendar_span(event)
    if span is None:
        return None
    all_day, start_dt, end_dt = span
    if all_day:
        when = [f"DTSTART;VALUE=DATE:{start_dt.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{end_dt.strftime('%Y%m%d')}"]
    else:
        when = [f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}", f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}"]
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//{SITE_NAME}//EN",
        "BEGIN:VEVENT",
        *when,
        f"SUMMARY:{_ics_escape(event.get('title', ''))}",
    ]
    if event.get("detail"):
        lines.append(f"DESCRIPTION:{_ics_escape(event['detail'])}")
    if event.get("street_address"):  # item 335: only a matched venue, never a guessed place
        lines.append(f"LOCATION:{_ics_escape(event_location_text(event))}")
    if event.get("url"):
        lines.append(f"URL:{_ics_sanitize_url(event['url'])}")
    lines += ["END:VEVENT", "END:VCALENDAR", ""]
    return "data:text/calendar;charset=utf-8," + quote("\r\n".join(lines))


def build_region_calendar_ics(region: dict, blocks: list[dict], now: datetime) -> str:
    """A subscribable .ics feed for the whole region (ROADMAP.md Phase 11
    #100) - the strongest retention mechanism identified: subscribe once
    and every future event appears in the family's own calendar, with no
    email ever needing to be opened again. Same RFC 5545 serialization
    as the per-event data: URI above (_ics_escape), just written once
    per build to docs/<region-id>/calendar.ics instead of inlined per
    card, over every dated event across every source and the curated
    annual events - not weekend-filtered, since a subscription is
    supposed to be the whole calendar.

    Applies item 90's attendable split: a non-attendable event (a
    school half-day) is real and belongs in the feed, but as a
    transparent, all-day entry rather than a timed one a calendar app
    would show as "busy" for.

    UID is stable across rebuilds (region + event date + a sanitized
    slug of the title), so a re-fetch updates the same calendar entry
    instead of duplicating it - the whole point of a subscription over
    a one-time download. SEQUENCE is always 0: correctly bumping it on
    a real content change needs a persisted per-event revision counter
    this pipeline doesn't keep anywhere (source_health.json tracks
    fetch success/failure, not event content) - building that just for
    this would be new state-tracking infrastructure, not a byproduct of
    the feature. A subscribed calendar client re-fetches and diffs by
    UID + content on every refresh regardless, which covers the common
    case here; this is a documented simplification, not a silent gap.
    """
    events = [e for b in blocks for e in b["events"] if e.get("date_iso") and e.get("title")]
    calname = f"{SITE_NAME} — {region['name']}"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//{SITE_NAME}//EN",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_ics_escape(calname)}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    for event in events:
        start_dt = datetime.fromisoformat(event["date_iso"])
        slug = re.sub(r"[^a-z0-9]+", "-", event["title"].lower()).strip("-")
        uid = f"{region['id']}-{start_dt.date().isoformat()}-{slug}@withintenmiles.com"
        lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"LAST-MODIFIED:{stamp}", "SEQUENCE:0"]
        if event.get("attendable", True):
            end_dt = start_dt + timedelta(hours=1)
            lines += [
                f"DTSTART:{start_dt.strftime('%Y%m%dT%H%M%S')}",
                f"DTEND:{end_dt.strftime('%Y%m%dT%H%M%S')}",
            ]
        else:
            end_date = start_dt.date() + timedelta(days=1)
            lines += [
                f"DTSTART;VALUE=DATE:{start_dt.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{end_date.strftime('%Y%m%d')}",
                "TRANSP:TRANSPARENT",
            ]
        lines.append(f"SUMMARY:{_ics_escape(event['title'])}")
        if event.get("detail"):
            lines.append(f"DESCRIPTION:{_ics_escape(event['detail'])}")
        if event.get("url"):
            lines.append(f"URL:{_ics_sanitize_url(event['url'])}")
        lines.append("END:VEVENT")
    lines += ["END:VCALENDAR", ""]
    return "\r\n".join(lines)


GOOGLE_CALENDAR_DETAILS_MAX = 600


def build_google_calendar_url(event: dict, location: str, more_url: str | None = None) -> str | None:
    """An "add to Google Calendar" template link (ROADMAP.md item 463): the
    documented calendar.google.com host, `ctz=America/Chicago` on timed events
    so the hour is right whatever the reader's calendar zone, the all-day
    YYYYMMDD/YYYYMMDD form for untimed ones, the source's end time when known,
    and details that end with the official listing and a link back here."""
    span = calendar_span(event)
    if span is None:
        return None
    all_day, start_dt, end_dt = span
    fmt = "%Y%m%d" if all_day else "%Y%m%dT%H%M%S"
    details = truncate(str(event.get("detail_long") or event.get("detail") or ""), GOOGLE_CALENDAR_DETAILS_MAX)
    tail = []
    if event.get("url"):
        tail.append(f"Official listing: {event['url']}")
    tail.append(f"More this weekend: {more_url or SITE_BASE_URL + 'this-weekend/'}")
    params = {
        "action": "TEMPLATE",
        "text": event.get("title", ""),
        "dates": f"{start_dt.strftime(fmt)}/{end_dt.strftime(fmt)}",
        "details": (details + "\n\n" if details else "") + "\n".join(tail),
        "location": location,
    }
    if not all_day:
        params["ctz"] = "America/Chicago"
    return "https://calendar.google.com/calendar/render?" + urlencode(params)


def load_source_health() -> dict:
    """Per-source event-count history (ROADMAP.md Phase 11 #51).

    A small, committed JSON file (alongside docs/, which CI already
    commits) tracking each source's last few fetch counts. The reason it
    exists: every source here is fail-soft by design (a broken scrape
    yields an empty section, never a crash), which is exactly right for
    uptime and exactly wrong for noticing a source has silently died - a
    green build with clean logs looks identical whether a source is
    genuinely returning nothing this week or its selector broke months
    ago. Comparing each run's count against that source's own trailing
    history (detect_source_regressions) is what actually catches that,
    cheaply, with no new service or subscription.
    """
    if SOURCE_HEALTH_PATH.exists():
        try:
            return json.loads(SOURCE_HEALTH_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read %s, starting fresh: %s", SOURCE_HEALTH_PATH, exc)
    return {}


SOURCE_HORIZON_PATH = ROOT / "data" / "source_horizon.json"
SOURCE_HORIZON_KEEP = 10
SHORT_HORIZON_DAYS = 21
CALENDAR_SOURCE_TYPES = ("ics", "tribe_events")


def source_horizon_days(raw_items: list[dict], today: date) -> int | None:
    """ROADMAP.md item 468: how many days ahead a source's latest dated event
    is (its horizon). None when nothing in it carries a parseable date."""
    latest = None
    for item in raw_items:
        iso = parse_event_date_iso(item.get("date"))
        if not iso:
            continue
        day = date.fromisoformat(iso[:10])
        latest = day if latest is None or day > latest else latest
    return (latest - today).days if latest else None


def update_source_horizon(horizons: dict, source_key: str, *, source_type: str, count: int, horizon_days: int | None, route: str | None, today: date) -> None:
    history = horizons.setdefault(source_key, [])
    history.append({"date": today.isoformat(), "type": source_type, "count": count, "horizon_days": horizon_days, "route": route or source_type})
    del history[:-SOURCE_HORIZON_KEEP]


def detect_short_horizons(horizons: dict) -> list[str]:
    """Item 468: the signature of a page-capped calendar fetch. A calendar-type
    source whose horizon was under SHORT_HORIZON_DAYS on each of its last three
    builds, or any source whose count and horizon have not moved in seven."""
    flagged = []
    for key, history in sorted(horizons.items()):
        last3 = history[-3:]
        if (len(last3) == 3 and all(h.get("type") in CALENDAR_SOURCE_TYPES for h in last3)
                and all(h.get("horizon_days") is not None and h["horizon_days"] < SHORT_HORIZON_DAYS for h in last3)):
            flagged.append(f"{key}: horizon {last3[-1]['horizon_days']} days on 3 builds (route {last3[-1].get('route')})")
            continue
        last7 = history[-7:]
        if len(last7) == 7 and len({h.get("count") for h in last7}) == 1 and len({h.get("date") for h in last7}) > 1:
            latest_days = [h.get("horizon_days") for h in last7]
            dates = [date.fromisoformat(h["date"]) for h in last7]
            ends = {(d + timedelta(days=x)) if x is not None else None for d, x in zip(dates, latest_days)}
            if len(ends) == 1 and last7[-1].get("count"):
                flagged.append(f"{key}: count {last7[-1]['count']} and latest event unchanged for 7 builds")
    return flagged


SOURCE_DATED_PATH = ROOT / "data" / "source_dated.json"
SOURCE_DATED_KEEP = 84  # item 701: about four weeks at three builds a day
SOURCE_DATED: dict[str, list[int]] = {}  # item 701: {source key: [dated item counts, oldest first]}
DATED_EXEMPT: set[str] = set()  # item 701: news listings and informational sources, undated by design


def record_dated(source_key: str, items: list[dict] | None, exempt: bool = False) -> None:
    """ROADMAP.md item 701: how many of a source's items carry a date, per
    build. A total can look healthy while every item lost its date (AHML: 142
    items, 0 dated)."""
    if exempt:
        DATED_EXEMPT.add(source_key)
    history = SOURCE_DATED.setdefault(source_key, [])
    history.append(None if items is None else sum(1 for it in items if parse_event_date_iso(it.get("date"))))  # item 770: None = failed build
    del history[:-SOURCE_DATED_KEEP]


def detect_dated_drops(dated: dict[str, list[int]], exempt: set[str] | None = None) -> list[str]:
    """Item 701: sources whose latest dated count fell to zero, or below half
    their median over the stored history, from a positive median. Exempt
    sources (undated by design) are never flagged."""
    flagged = []
    for key, history in sorted(dated.items()):
        history = [h for h in history if h is not None]  # item 770: failed builds are recorded, not counted
        if key in (exempt or set()) or len(history) < 4:
            continue
        *prior, current = history
        median = statistics.median(prior)
        if median > 0 and (current == 0 or current < median / 2):
            flagged.append(f"{key}: {current} dated item(s), against a median of {median:g}")
    return flagged


def load_source_dated() -> dict:
    try:
        data = json.loads(SOURCE_DATED_PATH.read_text(encoding="utf-8"))
        return {k: [None if x is None else int(x) for x in v] for k, v in data.items() if isinstance(v, list)} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_source_horizons() -> dict:
    try:
        data = json.loads(SOURCE_HORIZON_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_source_horizons(horizons: dict) -> None:
    SOURCE_HORIZON_PATH.parent.mkdir(parents=True, exist_ok=True)
    SOURCE_HORIZON_PATH.write_text(json.dumps(horizons, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def update_source_health(health: dict, source_key: str, count: int) -> None:
    history = health.setdefault(source_key, [])
    history.append(count)
    del history[:-SOURCE_HEALTH_HISTORY_LEN]


def detect_source_regressions(health: dict) -> list[str]:
    """Source keys whose latest count is 0 despite a positive trailing
    median - the actual "this used to work and just died" signal, as
    opposed to a source that has always legitimately returned 0 (e.g. an
    unconfirmed guess still waiting on a real URL), which this correctly
    leaves alone since its own median is already 0.
    """
    regressions = []
    for key, history in sorted(health.items()):
        if len(history) < 2:
            continue
        *prior, current = history
        if current == 0 and statistics.median(prior) > 0:
            regressions.append(key)
    return regressions


SOURCE_ITEM_CAPS: dict[str, int] = {}  # item 480: per-source `max_items`, filled while fetching
# Item 703: for a source that reached its cap, the days from today to its
# latest kept dated item. A cap that only cuts a far-off tail is a warning.
SOURCE_CAP_REACH: dict[str, int | str | None] = {}
NOT_FETCHED = "not fetched"  # item 703 follow-up: a source whose fetch failed this build
FAR_ITEM_DAYS = 180  # item 703: items further out are dropped before the cap, when the cap would bite
TRUNCATION_NEAR_DAYS = 60  # item 703: a cap is an error only when it cuts inside this
FEED_FETCH_HEADROOM = 3  # item 703: feeds are read past the cap so the date cut comes first
FEED_TYPES_WITH_HEADROOM = {"rss", "ics"}


def cap_by_date(items: list[dict], cap: int, today: date, far_days: int = FAR_ITEM_DAYS) -> tuple[list[dict], int, int | None]:
    """ROADMAP.md item 703: Des Plaines' library feed reaches ~300 days out, so
    its far-off tail filled the 500-item cap and failed every build. When a
    fetch exceeds `cap`, items more than `far_days` out are dropped first, then
    the earliest `cap` are kept (feed order otherwise). Returns (items, how
    many far items were dropped, days to the latest kept dated item, or None
    when the cap wasn't reached)."""
    def day(it):
        iso = parse_event_date_iso(it.get("date"))
        try:
            return date.fromisoformat(iso[:10]) if iso else None
        except ValueError:
            return None
    if len(items) < cap:
        return items, 0, None
    days = [day(it) for it in items]
    dropped = 0
    if len(items) > cap:
        limit = today + timedelta(days=far_days)
        keep = [i for i, d in enumerate(days) if d is None or d <= limit]
        dropped = len(items) - len(keep)
        if len(keep) > cap:
            keep = sorted(sorted(keep, key=lambda i: (days[i] is None, days[i] or date.max))[:cap])
        items, days = [items[i] for i in keep], [days[i] for i in keep]
    if len(items) < cap:
        return items, dropped, None
    dated = [d for d in days if d is not None]
    return items, dropped, ((max(dated) - today).days if dated else None)



def detect_truncated_sources(health: dict, cap: int = MAX_ITEMS_PER_SOURCE, caps: dict[str, int] | None = None,
                             reach: dict[str, int | None] | None = None) -> list[str]:
    """Source keys whose last three counts all land exactly on
    MAX_ITEMS_PER_SOURCE - ROADMAP.md item 180 (forty-second research
    pass): a source pinned at exactly the cap three builds running is
    almost certainly being cut off, not coincidentally exhausted at
    exactly the runaway-guard ceiling every time. This is exactly the
    diagnostic that would have surfaced item 178 (the cap sitting at 6
    for every live source, for every recorded build) directly instead
    of needing three passes of inference to find the same fact.
    """
    truncated = []
    for key, history in sorted(health.items()):
        own = (caps or {}).get(key, cap)  # a source with its own `max_items` is judged against that
        if len(history) >= 3 and history[-3:] == [own] * 3:
            days = (reach or {}).get(key)
            if days == NOT_FETCHED:  # no new count this build: nothing new to judge
                logger.warning("Source at its cap: %s failed this build; its last counts are not judged again.", key)
                continue
            if days is not None and days >= TRUNCATION_NEAR_DAYS:  # item 703: only a far-off tail is cut
                logger.warning("Source at its cap: %s keeps items %d days out; the cap cuts only beyond that.", key, days)
                continue
            truncated.append(key)
    return truncated


def detect_newly_broken_sources(health: dict) -> list[str]:
    """Source keys where a third consecutive zero just landed -
    ROADMAP.md item 180 (forty-second research pass): the existing
    regression check above only catches the *transition* from a
    positive trailing median to a single zero, and naturally goes quiet
    again once a chronically-dead source's own history fully ages past
    that transition (its trailing median becomes 0 too, indistinguishable
    from a source that has always legitimately returned nothing). That's
    exactly right for one-off noise and exactly wrong for a source that
    dies and stays dead - it should say so once, not go silently
    unreadable again after ten builds.

    Fires exactly once, on the build where the third consecutive zero
    lands (`history[-4]` was still nonzero), not on every later build a
    source stays dead - a source already fully aged into all-zero
    history (the four known Mount Prospect village sources, items
    161/179) won't re-trigger this every build going forward, since
    that transition already happened outside this file's own tracked
    window. New sources with fewer than four recorded builds are left
    alone; there's nothing to transition from yet.
    """
    newly_broken = []
    for key, history in sorted(health.items()):
        if len(history) >= 4 and history[-3:] == [0, 0, 0] and history[-4] != 0:
            newly_broken.append(key)
    return newly_broken


def save_source_health(health: dict) -> None:
    SOURCE_HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
    SOURCE_HEALTH_PATH.write_text(
        json.dumps(health, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def load_transport_failures() -> dict:
    """Per-source consecutive-transport-failure streak (ROADMAP.md item
    181, forty-third research pass) - a source that 403s/times out on
    every build since it was added never earns a single entry in
    source_health.json (item 55's fetch loop deliberately skips
    recording a transport failure there, to keep that file's count
    history free of misleading zeros). That's correct for count
    history and it means a chronically-403'd source gets no signal at
    all, forever, rather than a forgiving gap - tracked here instead,
    separately, so item 55's own file and reasoning stay untouched.
    """
    if TRANSPORT_FAILURE_PATH.exists():
        try:
            return json.loads(TRANSPORT_FAILURE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read %s, starting fresh: %s", TRANSPORT_FAILURE_PATH, exc)
    return {}


def update_transport_failures(failures: dict, source_key: str, transport_failed: bool) -> None:
    """Increment a source's consecutive-failure streak on a transport
    failure, reset to 0 on any successful fetch (any real [] or a
    nonzero count both count as success here - only a `None` transport
    failure, item 55's own signal, increments).
    """
    failures[source_key] = failures.get(source_key, 0) + 1 if transport_failed else 0


def load_failure_window() -> dict:
    """Load FAILURE_WINDOW_PATH; a missing or damaged file starts fresh."""
    if FAILURE_WINDOW_PATH.exists():
        try:
            data = json.loads(FAILURE_WINDOW_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {k: v for k, v in data.items() if isinstance(v, str)}
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read %s, starting fresh: %s", FAILURE_WINDOW_PATH, exc)
    return {}


def update_failure_window(window: dict, source_key: str, transport_failed: bool) -> None:
    """Append this build's outcome for a source, keeping the newest
    FAILURE_WINDOW_SIZE characters."""
    window[source_key] = (window.get(source_key, "") + ("1" if transport_failed else "0"))[-FAILURE_WINDOW_SIZE:]


def save_failure_window(window: dict) -> None:
    FAILURE_WINDOW_PATH.parent.mkdir(parents=True, exist_ok=True)
    FAILURE_WINDOW_PATH.write_text(json.dumps(window, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def detect_flapping_sources(
    window: dict, min_builds: int = FLAPPING_MIN_BUILDS, min_rate: float = FLAPPING_MIN_RATE
) -> list[tuple[str, int, int]]:
    """(source key, failures, builds) for every source that fails a
    meaningful share of recent builds without being down right now:
    at least `min_builds` of history, a failure rate of `min_rate` or more,
    and not already failing its last three builds (that is the chronic
    detector's job). A source that fails every other build has a streak of
    1 forever and is invisible to every streak-based check; this finds it."""
    flapping = []
    for key, history in sorted(window.items()):
        if len(history) < min_builds or "1" not in history:
            continue
        if history.endswith("111"):
            continue
        failures = history.count("1")
        if failures / len(history) >= min_rate:
            flapping.append((key, failures, len(history)))
    return flapping


def detect_lockstep_failures(window: dict, min_builds: int = FLAPPING_MIN_BUILDS) -> list[list[str]]:
    """Groups of two or more sources whose failures fall on exactly the
    same builds, over the same stretch. Unrelated hosts failing and
    recovering together is one cause (the runner's egress, a shared CDN,
    per-IP rate limiting), not several coincidences. A history that is all
    successes or all failures says nothing about timing and is left out."""
    by_pattern: dict[str, list[str]] = {}
    for key, history in sorted(window.items()):
        if len(history) >= min_builds and "1" in history and "0" in history:
            by_pattern.setdefault(history, []).append(key)
    return [keys for keys in by_pattern.values() if len(keys) >= 2]


def save_transport_failures(failures: dict) -> None:
    TRANSPORT_FAILURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    TRANSPORT_FAILURE_PATH.write_text(
        json.dumps(failures, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def load_transport_failure_details() -> dict:
    """Load TRANSPORT_FAILURE_DETAIL_PATH (ROADMAP.md item 185) - same
    load-or-fresh-start pattern as load_transport_failures().
    """
    if TRANSPORT_FAILURE_DETAIL_PATH.exists():
        try:
            return json.loads(TRANSPORT_FAILURE_DETAIL_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read %s, starting fresh: %s", TRANSPORT_FAILURE_DETAIL_PATH, exc)
    return {}


def update_transport_failure_details(details: dict, source_key: str, failure_info: dict | None) -> None:
    """Record the most recent transport failure's exception class/status
    code for `source_key` (ROADMAP.md item 185), or clear the entry once
    the source succeeds again - a stale "last failed with a 403" entry
    sitting next to a source that's currently healthy would mislead the
    same way item 185's own stale-health-count finding did.
    """
    if failure_info:
        details[source_key] = failure_info
    else:
        details.pop(source_key, None)


def save_transport_failure_details(details: dict) -> None:
    TRANSPORT_FAILURE_DETAIL_PATH.parent.mkdir(parents=True, exist_ok=True)
    TRANSPORT_FAILURE_DETAIL_PATH.write_text(
        json.dumps(details, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


# ROADMAP.md item 262: the last good copy of each source. A source that
# alternates between answering and failing (Arlington Heights Park District
# was missing from 12 of 30 builds) used to take its town's events off the
# page for as long as the failure lasted. After every successful fetch the
# source's upcoming items are saved here; if the next fetch fails at the
# transport level, a copy under LAST_GOOD_MAX_AGE is used instead, so a
# reader sees nothing different. It never replaces finding the cause
# (item 194), and a source that has never succeeded has no copy to use.
LAST_GOOD_DIR = ROOT / "data" / "source_last_good"
LAST_GOOD_MAX_AGE = timedelta(hours=72)
LAST_GOOD_MAX_ITEMS = 60
# Rewrite an unchanged copy at most this often, so a quiet source does not
# produce a commit on every build but its age still stays well under 72 hours.
LAST_GOOD_REFRESH = timedelta(hours=6)


def last_good_path(directory: Path, region_id: str, source_name: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", source_name.lower()).strip("-") or "source"
    return directory / f"{region_id}__{slug}.json"


def select_last_good_items(raw_items: list[dict], today: date) -> list[dict]:
    """Which of a source's fetched items are worth keeping: those dated today
    or later, soonest first, then undated ones (news), capped so one large
    library calendar cannot make a large file."""
    dated, undated = [], []
    for item in raw_items:
        iso = parse_event_date_iso(item.get("date"))
        if iso is None:
            undated.append(item)
            continue
        try:
            day = datetime.fromisoformat(iso).date()
        except ValueError:
            undated.append(item)
            continue
        if day >= today:
            dated.append((iso, item))
    dated.sort(key=lambda pair: pair[0])
    return ([item for _iso, item in dated] + undated)[:LAST_GOOD_MAX_ITEMS]


def save_last_good(directory: Path, region_id: str, source_name: str, raw_items: list[dict], now: datetime, today: date) -> bool:
    """Record a successful fetch. Returns True when a file was written. An
    empty result is not recorded: it never overwrites a useful copy. An
    unchanged copy is only rewritten once it is LAST_GOOD_REFRESH old."""
    items = select_last_good_items(raw_items, today)
    if not items:
        return False
    path = last_good_path(directory, region_id, source_name)
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        age = now - datetime.fromisoformat(existing["fetched_at"])
        if existing.get("items") == items and age < LAST_GOOD_REFRESH:
            return False
    except (OSError, ValueError, KeyError, TypeError):
        pass
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"source": source_name, "fetched_at": now.isoformat(timespec="seconds"), "items": items}, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return True


# ROADMAP.md item 683: what this build left out, and why, for the preview's
# "Left out of this issue" appendix (never in the send).
BUILD_EXCLUSIONS: list[dict] = []
EXCLUSION_LABELS = {
    "source_failed": "Source failed, no saved copy",
    "source_copy": "Source failed, shown from its saved copy",
    "placeholder": "Placeholder title",
    "venue_status": "Venue status notice",
    "sold_out": "Sold out",
    "date_conflict": "Date conflict (text vs. stored date)",
    "brand_promo": "Brand promotion",
    "week_cap": "Over its town's per-week limit in the break issue (lower family relevance)",
    "email_cap": "Over its town's limit in the email (lower family relevance)",
    "no_date": "No date (its own page gave none)",
    "skipped_by_organiser": "Skipped by organiser",
    "service_hours": "Service hours, not an event",
}


def note_exclusion(rule: str, title: str, town: str = "", source: str = "", date_iso: str = "") -> None:
    """Item 683: record one thing the build kept out (de-duplicated)."""
    row = {"rule": rule, "title": str(title or ""), "town": town, "source": source, "date_iso": date_iso or ""}
    if row not in BUILD_EXCLUSIONS:
        BUILD_EXCLUSIONS.append(row)


def shown_elsewhere(rows: list[dict], *blocks) -> list[dict]:
    """ROADMAP.md item 710: a capped-out event that the email shows anyway (as a
    Don't miss pick, or in the Today box) is not left out; drop its cap row."""
    shown = set()
    for blk in blocks:
        events = blk if isinstance(blk, list) else (blk or {}).get("events") or []
        for e in events:
            if isinstance(e, dict) and e.get("title"):
                shown.add(e["title"].strip().lower())
    return [r for r in rows if not (r["rule"] in ("week_cap", "email_cap") and r["title"].strip().lower() in shown)]


EXCLUSION_GROUP_OVER = 5  # item 709: more rows than this from one source for one reason fold into one line


def exclusion_summary(rows: list[dict] | None = None) -> dict | None:
    """Item 683: counts per rule (a failed source with no copy first) and the rows, for the preview."""
    rows = BUILD_EXCLUSIONS if rows is None else rows
    if not rows:
        return None
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["rule"]] = counts.get(r["rule"], 0) + 1
    priority = list(EXCLUSION_LABELS)  # a source with no copy first: it hides the most
    order = sorted(counts, key=lambda k: (priority.index(k) if k in priority else len(priority), -counts[k], k))
    out_rows = []
    for k in order:
        mine = [r for r in rows if r["rule"] == k]
        by_source: dict[str, list[dict]] = {}
        for r in mine:
            by_source.setdefault(r.get("source") or "", []).append(r)
        done = set()
        for r in mine:
            src = r.get("source") or ""
            group = by_source[src]
            if src and len(group) > EXCLUSION_GROUP_OVER:  # item 709: one line per source, titles folded
                if src not in done:
                    done.add(src)
                    out_rows.append({"rule": k, "label": EXCLUSION_LABELS.get(k, k), "title": f"{src}, {len(group)} items", "town": r.get("town") or "",
                                     "date_iso": "", "titles": [g["title"] for g in group]})
            else:
                out_rows.append(dict(r, label=EXCLUSION_LABELS.get(k, k)))
    return {"counts": [{"label": EXCLUSION_LABELS.get(k, k), "n": counts[k]} for k in order], "rows": out_rows}


def load_promo_brands(path: Path | None = None) -> list[str]:
    """Item 690: config/franchise_brands.yaml's `promo_brands`."""
    path = path or CONFIG_DIR / "franchise_brands.yaml"
    data = (load_yaml(path) if path.exists() else {}) or {}
    return [str(b).strip() for b in data.get("promo_brands") or [] if str(b).strip()]


def is_brand_promotion(item: dict, brands: list[str] | None = None) -> bool:
    """Item 690: a regional item whose title or text names a national brand's
    store promotion. A local group's event at a mall names no such brand."""
    brands = load_promo_brands() if brands is None else brands
    text = f"{item.get('title') or ''} {item.get('detail') or ''}"
    return any(re.search(r"(?<![\w])" + re.escape(b) + r"(?![\w])", text, re.IGNORECASE) for b in brands)


def copy_clock(now: datetime) -> datetime:
    """ROADMAP.md item 682: the time a source's last good copy is aged by. A
    preview build runs with its clock set to the evening before a future
    delivery (item 553), which made every saved copy look days old: a source
    that timed out during the Dec 23 preview's build (Salt Creek, and with it
    Palatine's Noon Year's Eve Party) vanished instead of falling back to its
    copy. Copies are always aged, and stamped, by the real clock."""
    return datetime.now(timezone.utc) if os.environ.get(AS_OF_ENV, "").strip() else now


SOURCE_CHECKED_PATH = ROOT / "data" / "source_checked.json"
SOURCE_CHECKED: dict[str, str] = {}  # item 776: {source key: real time of its last successful fetch}
PREVIEW_CACHE_FIRST_ENV = "PREVIEW_CACHE_FIRST"
PREVIEW_CACHE_MAX_AGE = timedelta(hours=2)


def preview_cached_copy(last_good_dir: Path, region_id: str, source_name: str, source_key: str) -> list[dict] | None:
    """ROADMAP.md item 776: a preview (PREVIEW_CACHE_FIRST=1) reads a source from
    the build's saved copy when the build fetched it successfully under two
    hours ago by the real clock, instead of refetching minutes later (which
    failed differently from the send and doubled the load on shared hosts).
    None means fetch live as usual."""
    if os.environ.get(PREVIEW_CACHE_FIRST_ENV) != "1":
        return None
    try:
        checked = datetime.fromisoformat(SOURCE_CHECKED.get(source_key, ""))
    except ValueError:
        return None
    now = datetime.now(timezone.utc)
    if not (timedelta(0) <= now - checked < PREVIEW_CACHE_MAX_AGE):
        return None
    saved = load_last_good(last_good_dir, region_id, source_name, now)
    return saved[0] if saved else None


def load_last_good(directory: Path, region_id: str, source_name: str, now: datetime) -> tuple[list[dict], timedelta] | None:
    """(items, age) for a copy younger than LAST_GOOD_MAX_AGE, else None.
    Anything unreadable counts as no copy: this must never break a build."""
    path = last_good_path(directory, region_id, source_name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        fetched = datetime.fromisoformat(data["fetched_at"])
        items = data["items"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(items, list):
        return None
    age = now - fetched
    if age < timedelta(0) or age >= LAST_GOOD_MAX_AGE:
        return None
    return items, age


def last_good_sentence(completeness: dict | None) -> str:
    """"1 source is shown from its last update, 14 hours ago." - appended to
    the completeness line wherever it is stated, or "" when none applies."""
    used = (completeness or {}).get("last_good") or []
    if not used:
        return ""
    hours = max(1, round(max(u["age_hours"] for u in used)))
    noun = "source is" if len(used) == 1 else "sources are"
    unit = "hour" if hours == 1 else "hours"
    return f" {len(used)} {noun} shown from {'its' if len(used) == 1 else 'their'} last update, up to {hours} {unit} ago."


def write_source_completeness(reporting: int, expected: int, now: datetime) -> None:
    """Persist "N of M sources reported" for the build that just ran
    (ROADMAP.md item 197) - a single build-wide snapshot, not a history,
    since llms.txt/about/feed.xml only ever need the latest figure.
    """
    SOURCE_COMPLETENESS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SOURCE_COMPLETENESS_PATH.write_text(
        json.dumps(
            {"reporting": reporting, "expected": expected, "built_at": now.isoformat()},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def detect_chronic_transport_failures(
    failures: dict, threshold: int = CONSECUTIVE_TRANSPORT_FAILURE_ALERT_THRESHOLD
) -> list[str]:
    """Source keys whose transport-failure streak has reached the alert
    threshold - ROADMAP.md item 181. Not reset once flagged (a source
    still 403ing on build N+1 should keep saying so, same reasoning as
    detect_truncated_sources' own non-transition-gating), so this stays
    loud for as long as the failure continues rather than firing once.
    """
    return sorted(key for key, streak in failures.items() if streak >= threshold)


def expected_source_keys(regions: list[dict]) -> set[str]:
    """Every `region_id:source_name` key `config/regions/*.yaml` actually
    declares (enabled sources only - a disabled one is deliberately not
    fetched, so its absence from source_health.json is correct, not a
    gap). The set detect_missing_sources compares real health-file keys
    against.
    """
    keys = set()
    for region_cfg in regions:
        region_id = region_cfg["region"]["id"]
        for source in region_cfg.get("sources", []):
            if source.get("enabled", True):
                keys.add(f"{region_id}:{source['name']}")
    return keys


def detect_missing_sources(regions: list[dict], health: dict) -> list[str]:
    """Source keys `config/regions/*.yaml` declares that have never once
    appeared in `data/source_health.json` - ROADMAP.md item 181 (forty-
    third research pass). detect_source_regressions/detect_truncated_
    sources/detect_newly_broken_sources all iterate `health.items()`, so
    a source that fails transport on every build since it was added -
    which never gets a key at all, per item 55's own design - is
    structurally invisible to every one of them. This is the check that
    catches the absence itself, the one thing "iterate the keys" can't.
    """
    return sorted(expected_source_keys(regions) - health.keys())


def write_weekend_signal(region_counts: dict[str, int], now: datetime) -> None:
    """Write WEEKEND_SIGNAL_PATH (ROADMAP.md item 172) - a snapshot of how
    many dated weekend events this build found per region, plus the total
    across every region, which is exactly the count the combined issue
    (config send.region: "combined") actually mails. send_newsletter.py
    reads this to decide whether an issue is too thin to deliver; a
    region-specific send checks its own entry instead of the total.
    """
    WEEKEND_SIGNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEEKEND_SIGNAL_PATH.write_text(
        json.dumps(
            {
                "generated_at": now.isoformat(),
                "region_counts": region_counts,
                "total": sum(region_counts.values()),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def load_weekend_history() -> dict:
    """Load WEEKEND_HISTORY_PATH (ROADMAP.md item 186) - same
    load-or-fresh pattern as load_source_health()/load_transport_failures().
    """
    if WEEKEND_HISTORY_PATH.exists():
        try:
            return json.loads(WEEKEND_HISTORY_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read %s, starting fresh: %s", WEEKEND_HISTORY_PATH, exc)
    return {}


def update_weekend_history(history: dict, region_id: str, count: int) -> None:
    history[region_id] = (history.get(region_id) or [])[-(WEEKEND_HISTORY_LEN - 1):] + [count]


def save_weekend_history(history: dict) -> None:
    WEEKEND_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEEKEND_HISTORY_PATH.write_text(
        json.dumps(history, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def detect_zero_weekend_regions(history: dict, threshold: int = ZERO_WEEKEND_ALERT_THRESHOLD) -> list[str]:
    """Flag any region whose trailing `threshold` builds all landed zero
    weekend events (ROADMAP.md item 186) - a region can be fully healthy
    by every existing check (reachable, un-truncated, no transport
    failures) and still contribute nothing to the one number the
    combined issue's subject line is built from, because nothing it
    returns has a date inside the Fri/Sat/Sun window. Not transition-
    gated, on purpose, matching detect_truncated_sources rather than
    detect_newly_broken_sources: a region that's *still* contributing
    zero should stay loud for as long as that's true, not just on the
    build where it first crossed the threshold.
    """
    return sorted(
        region_id
        for region_id, counts in history.items()
        if len(counts) >= threshold and all(c == 0 for c in counts[-threshold:])
    )


def load_venues(region_cfg: dict) -> dict[str, dict]:
    """A region's `venues:` table (ROADMAP.md items 335 and 372), keyed by
    lower-cased name. Each row has `name`, `street_address`, optional
    `postal_code`, and `source_url` (the agency's own page the address came
    from). Rows without a name or street address are ignored. Never inferred
    from a town and never geocoded."""
    table = {}
    for row in region_cfg.get("venues") or []:
        name, street = str(row.get("name") or "").strip(), str(row.get("street_address") or "").strip()
        if name and street:
            table[name.lower()] = {"name": name, "street_address": street, "postal_code": str(row.get("postal_code") or "").strip() or None}
    return table


def match_venue(venues: dict[str, dict], venue_name: str | None, detail: str | None) -> dict | None:
    """The venue-table row for an event: the source's configured venue name
    if it is in the table, else a table name found as "at <Name>" in the
    first sentence of the description (exact name, case-insensitive, never
    fuzzy)."""
    if venue_name and venue_name.lower() in venues:
        return venues[venue_name.lower()]
    first = re.split(r"(?<=[.!?])\s", (detail or "").strip(), maxsplit=1)[0]
    for key, row in venues.items():
        if re.search(r"\bat\s+" + re.escape(row["name"]) + r"\b", first, re.IGNORECASE):
            return row
    return None


def event_location_text(event: dict) -> str:
    """"Pioneer Park, 1100 N Ridge Ave, Arlington Heights" for calendar files
    and links: venue, street address (when the table has one) and town."""
    return ", ".join(p for p in (event.get("venue"), event.get("street_address"), event.get("town")) if p)


def requires_dates(source: dict) -> bool:
    """ROADMAP.md item 741: every `html_events` source lists only dated items
    unless it opts out (`require_dates: false`, for news listings) or is
    marked `informational`. A scrape of a listing page otherwise picks up the
    site's menu ("Program Areas", "EVENT VENUES") as undated cards."""
    if "require_dates" in source:
        return bool(source["require_dates"])
    return source.get("type") == "html_events" and not source.get("informational")


SPACED_TYPES = {"tribe_events"}  # item 770: the park districts that time out together
HOST_GAP_SECONDS = 5.0
_HOST_LAST: dict[str, float] = {}
_HOST_IP: dict[str, str] = {}


def host_group_of(url: str, resolve=None) -> str:
    """Item 770: the group a source's host belongs to: its resolved IP (logged
    once per build), else its hostname without www."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if host not in _HOST_IP:
        import socket
        try:
            _HOST_IP[host] = (resolve or socket.gethostbyname)(host)
            logger.info("Host %s resolves to %s", host, _HOST_IP[host])
        except (OSError, UnicodeError):
            _HOST_IP[host] = host
    return _HOST_IP[host]


def space_shared_host(source: dict, sleep=None, clock=None, resolve=None) -> str:
    """ROADMAP.md item 770: fetch sources that share a host (an IP) at least
    HOST_GAP_SECONDS apart, before item 622's retry. Returns the group."""
    import time as _time
    sleep, clock = sleep or _time.sleep, clock or _time.monotonic
    group = host_group_of(source.get("url") or "", resolve)
    last = _HOST_LAST.get(group)
    if last is not None:
        wait = last + HOST_GAP_SECONDS - clock()
        if wait > 0:
            sleep(wait)
    _HOST_LAST[group] = clock()
    return group


def keep_dated_items(raw_items: list[dict], source_name: str, region_name: str, now: datetime | None, *, read: bool = True) -> list[dict]:
    """ROADMAP.md item 699: a `read_event_pages` (or item 700's `require_dates`)
    source's items, dated from their own pages where the listing gave none
    (with `read` False, only from pages already cached); the rest go to the preview's
    left-out appendix as "no date" and are neither saved nor listed."""
    if not raw_items:
        return raw_items
    kept = date_from_event_pages(raw_items, (copy_clock(now) if now else datetime.now(timezone.utc)).astimezone(LOCAL_TZ).date(),
                                 budget=None if read else [0])
    for it in raw_items:
        if it not in kept:
            note_exclusion("no_date", it.get("title"), region_name, source_name)
    if len(kept) < len(raw_items):
        logger.warning("%s: %d of %d item(s) had no date, even from their own pages; left out.",
                       source_name, len(raw_items) - len(kept), len(raw_items))
    return kept


def fetch_region_sections(
    region_cfg: dict,
    health: dict | None = None,
    transport_failures: dict | None = None,
    transport_failure_details: dict | None = None,
    completeness: dict | None = None,
    *,
    last_good_dir: Path | None = None,
    now: datetime | None = None,
    failure_window: dict | None = None,
    horizons: dict | None = None,
) -> list[dict]:
    region_id = region_cfg["region"]["id"]
    horizon_today = now.astimezone(LOCAL_TZ).date() if now else None
    region_name = region_cfg["region"]["name"]
    venues = load_venues(region_cfg)
    blocks = []
    for source in region_cfg.get("sources", []):
        if not source.get("enabled", True):
            continue
        if completeness is not None:
            completeness["expected"] += 1
        fetcher = FETCHERS.get(source["type"])
        if fetcher is None:
            logger.warning("Unknown source type %r for %s", source["type"], source["name"])
            raw_items = []
        else:
            logger.info("Fetching %s (%s)", source["name"], source["type"])
            failure_info: dict = {}
            item_cap = int(source.get("max_items") or MAX_ITEMS_PER_SOURCE)  # item 480
            if item_cap != MAX_ITEMS_PER_SOURCE:
                SOURCE_ITEM_CAPS[f"{region_id}:{source['name']}"] = item_cap
            cached = preview_cached_copy(last_good_dir, region_id, source["name"], f"{region_id}:{source['name']}") if last_good_dir is not None else None
            host_group = space_shared_host(source) if source["type"] in SPACED_TYPES and cached is None else None  # item 770
            raw_items = [dict(i) for i in cached] if cached is not None else fetcher(
                source["url"],
                limit=item_cap * (FEED_FETCH_HEADROOM if source["type"] in FEED_TYPES_WITH_HEADROOM else 1),  # item 703
                keywords=source.get("keywords"),
                detail_link_pattern=source.get("detail_link_pattern"),
                failure_info=failure_info,
                exclude_patterns=source.get("exclude_patterns"),
                max_per_week=source.get("max_per_week"),
                pages=source.get("pages"),  # item 471: paginated html listings
                cities=source.get("cities"),  # item 511: RunSignup races in this town only
            )
            # A fetcher returns None on a transport/parse failure (network
            # error, non-2xx status) versus a real [] (reached the page,
            # found nothing) - see fetchers.py's docstrings (ROADMAP.md
            # Phase 11 #55). Only the latter is meaningful health signal:
            # a 403 or a timeout means the scraper never got a chance to
            # work, so it's skipped from history entirely rather than
            # recorded as a 0 that looks identical to a genuinely dead
            # scraper.
            transport_failed = raw_items is None
            raw_items = raw_items or []
            if cached is not None:
                logger.info("%s: read from this build's fetch (preview, item 776)", source["name"])
            elif not transport_failed and not os.environ.get(AS_OF_ENV, "").strip():
                SOURCE_CHECKED[f"{region_id}:{source['name']}"] = datetime.now(timezone.utc).isoformat(timespec="seconds")  # item 776
            if transport_failed and host_group:  # item 770: the next lockstep failure shows whether hosts are shared
                failure_info["host_group"] = host_group
            raw_items, far_dropped, reach = cap_by_date(raw_items, item_cap, (copy_clock(now) if now else datetime.now(timezone.utc)).astimezone(LOCAL_TZ).date())  # item 703
            if far_dropped:
                logger.info("%s: %d item(s) more than %d days out dropped before the %d-item cap.", source["name"], far_dropped, FAR_ITEM_DAYS, item_cap)
            # Item 703 follow-up: a source that failed this build has no new count, so its old
            # history at the cap is not judged again (Des Plaines' 403 on Dec 21 failed the build).
            SOURCE_CAP_REACH[f"{region_id}:{source['name']}"] = NOT_FETCHED if transport_failed else reach
            if source.get("read_event_pages") or requires_dates(source):  # items 699/700/741: an undated item is dated from its page, or left out
                fetched = len(raw_items)
                raw_items = keep_dated_items(raw_items, source["name"], region_name, now, read=bool(source.get("read_event_pages")))
                if fetched and not raw_items and not transport_failed:  # item 700: nothing listable is a failure, not N healthy items
                    transport_failed = True
                    failure_info.update(exception_class="NoDatedItems", status_code=None)
                    logger.warning("%s: none of its %d item(s) has a date; recorded as failed.", source["name"], fetched)
            if last_good_dir is not None and now is not None:
                if not transport_failed:
                    try:
                        save_last_good(last_good_dir, region_id, source["name"], raw_items, copy_clock(now), region_local_date(region_cfg["region"], now))
                    except OSError as exc:
                        logger.warning("Could not save last-good copy for %s: %s", source["name"], exc)
                else:
                    saved = load_last_good(last_good_dir, region_id, source["name"], copy_clock(now))  # item 682: real time, even in a preview
                    if saved is not None and (source.get("read_event_pages") or requires_dates(source)):  # item 699: an older copy's undated items too
                        saved = (keep_dated_items(saved[0], source["name"], region_name, now, read=False), saved[1])
                        saved = saved if saved[0] else None
                    note_exclusion("source_copy" if saved is not None else "source_failed", source["name"], region_name, source["name"])  # item 683
                    if saved is not None:
                        raw_items, age = saved
                        logger.warning(
                            "%s failed; using its last good copy from %.1f hours ago (%d item(s))",
                            source["name"], age.total_seconds() / 3600, len(raw_items),
                        )
                        if completeness is not None:
                            completeness.setdefault("last_good", []).append(
                                {"source": f"{region_id}:{source['name']}", "age_hours": age.total_seconds() / 3600}
                            )
            logger.info(
                "  -> %d item(s)%s",
                len(raw_items),
                " (transport error - not counted for health)" if transport_failed else "",
            )
            source_key = f"{region_id}:{source['name']}"
            if not transport_failed and completeness is not None:
                completeness["reporting"] += 1
            if not transport_failed and OFFICIAL_SOURCE.search(source["name"]):  # item 530
                ANSWERED_SOURCES.setdefault(region_id, []).append(
                    {"name": source["name"], "url": safe_http_url(source.get("calendar_page") or source["url"])})
            if health is not None and not transport_failed:
                update_source_health(health, source_key, len(raw_items))
            if horizons is not None:  # items 701/770: dated counts beside the totals; a failed build is a None row
                record_dated(source_key, None if transport_failed else raw_items, exempt=bool(source.get("informational") or source.get("require_dates") is False))
            if horizons is not None and not transport_failed:  # item 468
                update_source_horizon(horizons, source_key, source_type=source["type"], count=len(raw_items),
                                      horizon_days=source_horizon_days(raw_items, horizon_today or datetime.now(timezone.utc).date()),
                                      route=failure_info.get("route"), today=horizon_today or datetime.now(timezone.utc).date())
            # ROADMAP.md item 181: tracked regardless of transport_failed,
            # unlike source_health.json above - a streak needs to see
            # every success too, to reset back to 0.
            if transport_failures is not None:
                update_transport_failures(transport_failures, source_key, transport_failed)
            if failure_window is not None:
                update_failure_window(failure_window, source_key, transport_failed)
            # ROADMAP.md item 185: the *kind* of transport failure, not
            # just that one happened - failure_info is only ever
            # populated when transport_failed is true (fetchers.py only
            # fills it in the except branch), so no extra guard needed.
            if transport_failure_details is not None:
                # Item 622: failure_info also carries item 468's `route` on success,
                # which used to overwrite the real error with {"route": ...}; record
                # only an actual failure, and clear the entry on success.
                update_transport_failure_details(transport_failure_details, source_key, failure_info if transport_failed else None)

        if source.get("nearest_town_only"):  # item 520: a regional source, placed by venue
            raw_items = keep_nearest_town(raw_items, region_cfg["region"]["name"], TOWN_CENTRES)
        if source.get("type") == "simpleview_rss":  # item 690: no free slots for national brands' store promotions
            kept = []
            for it in raw_items:
                if is_brand_promotion(it):
                    note_exclusion("brand_promo", it.get("title"), region_name, source["name"], str(it.get("date") or ""))
                else:
                    kept.append(it)
            raw_items = kept
        if source.get("multi_location"):  # item 646: one organiser, events at venues across the region
            raw_items = keep_nearby_venues(raw_items, source["name"], [t["name"] for t in TOWN_CENTRES] or [region_name], TOWN_CENTRES)
        _src_today = (copy_clock(now) if now else datetime.now(timezone.utc)).astimezone(LOCAL_TZ).date()
        raw_items = settle_shared_dates(raw_items, _src_today, source["name"])  # item 722
        raw_items = [tidy_ticketed_item(dict(it), _src_today) for it in raw_items]  # item 723
        events = []
        for item in raw_items:
            if is_placeholder_title(item.get("title")):  # item 565: "test", "TBD"... never an event
                logger.info("Dropped placeholder event %r from %s", item.get("title"), source["name"])
                note_exclusion("placeholder", item.get("title"), region_name, source["name"])  # item 683
                continue
            if is_venue_status_title(item.get("title")):  # item 629: a venue's closure notice, not an event
                logger.info("Dropped venue-status notice %r from %s", item.get("title"), source["name"])
                note_exclusion("venue_status", item.get("title"), region_name, source["name"])  # item 683
                continue
            tags = infer_tags(item.get("title", ""), item.get("detail", ""), section=source["section"])
            tags = merge_default_tags(source.get("default_tags"), tags)
            tags = merge_default_tags(item.get("extra_tags"), tags)  # item 723: "Family Series" / "Disney's"
            # ROADMAP.md item 354: a venue-type override (theatres and libraries are indoors).
            veto = set(source.get("veto_tags") or [])
            tags = [t for t in tags if t not in veto]
            if "kid_friendly" in tags and theatre_show_without_family_signal(item, source):  # item 567
                tags = [t for t in tags if t != "kid_friendly"]
            # ROADMAP.md Phase 11 #90: a source-level `informational: true`
            # (for a feed like D57's that's mostly closures/half-days, not
            # events) forces every item non-attendable regardless of
            # wording; otherwise it's inferred per-item from the title/detail.
            attendable = not source.get("informational") and not is_informational(
                item.get("title", ""), item.get("detail", "")
            )
            # ROADMAP.md item 603: one cleaning path. Title casing and blurb
            # cleaning happen here, once, so every page, hub, feed and export
            # shows the same text the email does.
            clean_detail = clean_blurb(item.get("display_detail") or item.get("detail") or "", item.get("title", "")) or ""  # item 723
            event = {
                "title": display_title(item.get("title", "")),
                "detail": truncate(clean_detail),
                "detail_long": sentence_cut(strip_description_header(clean_detail)),  # item 373: the /e/ page
                "url": ics_event_url(source, item),  # untrusted feed text: http(s) only; item 593
                "date": format_event_date(item.get("date")),
                "date_iso": parse_event_date_iso(item.get("date")),
                "end_iso": parse_event_date_iso(item.get("end_date")) if item.get("end_date") else None,  # item 463
                "run_end": item.get("run_end"),  # item 686: a bureau run, shown in every window it covers
                # Item 689: shown by its span ("through Thu Dec 24"), never by a date before the window.
                **({"run_label": f"through {date.fromisoformat(str(item['run_end'])[:10]).strftime('%a %b %-d')}"} if item.get("run_end") else {}),
                "event_status": detect_event_status(item),  # item 504
                "tags": tags,
                "tag_badges": [{"id": t, **tag_display(t)} for t in tags],
                "attendable": attendable,
                # ROADMAP.md item 238: where it happens, for Event markup.
                # From config only - never the feed's own LOCATION, which
                # item 115 keeps out of the parser because it can carry
                # text not meant for republication (rooms, staff entrances).
                "venue": source.get("venue_name"),
                "source": source["name"],
                "town": region_name,
                "state": region_cfg["region"].get("state"),
            }
            clean_title, sold = strip_sold_out(event["title"])  # item 655: "- SOLD OUT" is a status, not the name
            if sold:
                event.update(title=clean_title, sold_out=True)
            host = (urlparse(event["url"] or "").hostname or "").lower()
            if event["date_iso"] and (len(event["date_iso"]) <= 10 or event["date_iso"].endswith("T00:00:00")) and any(host == d or host.endswith("." + d) for d in TICKETED_VENUE_DOMAINS):
                # Item 610: a date-only show at a ticketed venue takes its first listed time that day.
                t = first_time_on_day(item.get("detail") or "", date.fromisoformat(event["date_iso"][:10]))
                if t:
                    event["date_iso"] = f"{event['date_iso'][:10]}T{t.strftime('%H:%M:%S')}"
            matched = match_venue(venues, event["venue"], item.get("detail"))
            if matched:
                event.update({"venue": matched["name"], "street_address": matched["street_address"], "postal_code": matched["postal_code"]})
            event["ics_href"] = build_ics_data_uri(event)
            event["google_calendar_url"] = build_google_calendar_url(event, event_location_text(event), SITE_BASE_URL + region_cfg["region"]["id"] + "/this-weekend/")
            # ROADMAP.md item 327: only from an explicit phrase in the source's own text.
            reg = parse_registration_opens(f"{item.get('title', '')}. {item.get('detail', '')}", _event_day(event))
            if reg is None and is_family_dance(event["title"]):  # item 636: a dance's "register by" date
                reg = parse_registration_deadline(f"{item.get('title', '')}. {item.get('detail', '')}", _event_day(event))
                if reg:
                    event["registration_kind"] = "deadline"
            event["registration_opens"] = reg.isoformat() if reg else None
            if is_registration_notice(event["title"]):  # item 541: a sign-up line, not a weekend event
                event["registration_notice"] = True
            if is_online_event(event["title"], item.get("detail")) or str(item.get("attendance_mode") or "").lower().endswith("onlineeventattendancemode"):
                event["online"] = True  # item 558: stays on the town page with a badge, leaves weekend lists
            if is_registration_only(item.get("detail")):  # item 599: a chip, not a blurb
                event.update(detail="", detail_long="", registration_required=True)
            # Item 738: a news item (an informational source, a news listing that opts out of
            # dates, or an item read as informational) never enters the date-conflict check.
            news = source.get("informational") or source.get("require_dates") is False or not attendable
            conflict = None if news else text_date_conflict(f"{item.get('title', '')} {item.get('detail', '')}", event["date_iso"], event["end_iso"])
            if conflict and resolve_date_conflict(event, conflict, datetime.now(LOCAL_TZ).date(), source.get("calendar_page")):  # item 598
                conflict = None
                event["ics_href"] = build_ics_data_uri(event)
                event["google_calendar_url"] = build_google_calendar_url(event, event_location_text(event), SITE_BASE_URL + region_cfg["region"]["id"] + "/this-weekend/")
            if conflict:  # item 594: the text and the stored date disagree
                event["date_conflict"] = conflict
                note_exclusion("date_conflict", event["title"], region_name, source["name"], event.get("date_iso") or "")  # item 683
                logger.warning("Date conflict: %r (%s) is stored for %s but its text says %s; kept out of the email until they agree.",
                               event["title"], source["name"], event["date_iso"][:10], conflict)
            if source.get("read_event_pages") and event["url"] and (event.get("date_iso") or "").endswith("T00:00:00"):  # item 611
                if enrich_from_event_page(event, datetime.now(LOCAL_TZ).date()):
                    event["ics_href"] = build_ics_data_uri(event)
                    event["google_calendar_url"] = build_google_calendar_url(event, event_location_text(event), SITE_BASE_URL + region_cfg["region"]["id"] + "/this-weekend/")
            if item.get("series_count"):  # item 521: a regional series shown once
                event["recurrence_note"] = f"{item['series_count']} dates coming up; this card shows the next"
            events.append(event)
        events = sold_out_last_in_day(events)  # item 655
        # ROADMAP.md item 473: the horizon from the parsed events, so sources whose
        # raw dates are display text (html_events) get one too.
        if horizons is not None and horizons.get(source_key) and horizons[source_key][-1].get("horizon_days") is None:
            today_h = horizon_today or datetime.now(timezone.utc).date()
            days = [date.fromisoformat(e["date_iso"][:10]) for e in events if e.get("date_iso")]
            if days:
                horizons[source_key][-1]["horizon_days"] = (max(days) - today_h).days
        # ROADMAP.md item 308: the page a dead event link falls back to.
        source_page = source.get("calendar_page") or (source["url"] if source["type"] == "html_events" else None)
        if source.get("nearest_town_only"):  # item 521
            for e in events:
                e["regional"] = True
        blocks.append({"section": source["section"], "events": events, "source_page": source_page, "regional": bool(source.get("nearest_town_only"))})
    return cap_regional_events(blocks)


# ROADMAP.md item 565: a feed's placeholder entries ("test", "TBD") are never events.
_PLACEHOLDER_TITLE = re.compile(r"^(?:test(?:ing)?|tbd|tba|placeholder|do not use|delete|.)$", re.IGNORECASE)


_VENUE_STATUS = re.compile(r"(?:^|[:–—|-]\s*)(?:closed for (?:a |the )?private (?:party|event|function|rental)|private (?:party|event|function|rental)|closed to the public|venue (?:is )?closed|no show tonight|dark(?: tonight)?)\s*[.!]?\s*$", re.IGNORECASE)


def is_venue_status_title(title: str | None) -> bool:
    """ROADMAP.md item 629: "Bourbon 'N Brass Speakeasy: Closed for a Private
    Party" says the venue is unavailable; it isn't something to go to. Holiday
    closures ("Library Closed") are handled elsewhere as notices."""
    return bool(_VENUE_STATUS.search((title or "").strip()))


def is_placeholder_title(title: str | None) -> bool:
    return bool(_PLACEHOLDER_TITLE.match((title or "").strip().strip(".!-")))


# ROADMAP.md item 567: a show at a ticketed venue (theatre, performing-arts centre)
# is kid-friendly only when its own text says so, not from a keyword match.
_FAMILY_SIGNAL = re.compile(r"family[- ]friendly|family series|for (?:the )?(?:whole )?family|families|all ages|for kids|kids'? (?:show|price|tickets?)|children'?s (?:show|theatre|theater|price|tickets?)|child(?:ren)? (?:tickets?|price)|\bages \d\b(?!\d)|\bages 1[0-2]\b|\bages \d\s*(?:-|–|to)\s*1?\d\b", re.IGNORECASE)  # item 610: "ages 17+" is not a family signal


_TEXT_DAY = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(20\d\d)?", re.IGNORECASE)
_TEXT_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m", re.IGNORECASE)  # "7:30pmMonday" has no word break


def first_time_on_day(text: str, day: date) -> time | None:
    """ROADMAP.md item 610: the first time listed right after the event's own
    date in its text ("Sunday, December 27th, 2026 | 7:30pm" -> 7:30 PM)."""
    for m in _TEXT_DAY.finditer(text or ""):
        try:
            named = datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {m.group(3) or day.year}", "%b %d %Y").date()
        except ValueError:
            continue
        if named != day:
            continue
        t = _TEXT_TIME.search((text or "")[m.end():m.end() + 30])
        if t:
            h = int(t.group(1)) % 12 + (12 if t.group(3).lower() == "p" else 0)
            if 0 <= h < 24 and int(t.group(2) or 0) < 60:
                return time(h, int(t.group(2) or 0))
    return None


_RUN_TEXT = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:,?\s+(20\d\d))?\s*[–—-]\s*"
                       r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),?\s+(20\d\d)")
_TEXT_TIME_AT = re.compile(r"^\s*:?\s*(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m", re.IGNORECASE)


def _raw_day(raw) -> date | None:
    iso = parse_event_date_iso(raw)
    try:
        return date.fromisoformat(iso[:10]) if iso else None
    except ValueError:
        return None


def settle_shared_dates(items: list[dict], today: date, source_name: str = "") -> list[dict]:
    """ROADMAP.md item 722: Metropolis's feed copied one show's date (May 24)
    onto two neighbours whose own text says "January 16, 2027: 7:30 PM" and
    "April 1, 2027". When an item's stored date is shared with another item in
    the same source, its own text names exactly one complete date with a year,
    and that date is in the future and differs, the text's date is taken (with
    the time right after it, if any). Every other mismatch is left alone."""
    by_day: dict[date, list[dict]] = {}
    for it in items:
        d = _raw_day(it.get("date"))
        if d:
            by_day.setdefault(d, []).append(it)
    for d, group in by_day.items():
        if len(group) < 2:
            continue
        for it in group:
            text = str(it.get("detail") or "")
            found = {}
            for m in _FULL_DATE.finditer(text):
                try:
                    day = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date()
                except ValueError:
                    continue
                found.setdefault(day, m)
            if len(found) != 1:
                continue
            day, m = next(iter(found.items()))
            if day == d or day < today:
                continue
            t = _TEXT_TIME_AT.match(text[m.end():])
            when = datetime.combine(day, time(int(t.group(1)) % 12 + (12 if t.group(3).lower() == "p" else 0), int(t.group(2) or 0))) if t else datetime.combine(day, time(0, 0))
            other = next((o.get("title") for o in group if o is not it), "")
            logger.warning("%s: %r date taken from text, %s (stored date shared with %r)", source_name, it.get("title"), day.isoformat(), other)
            it["date"] = when.isoformat()
    return items


_BOX_OFFICE = re.compile(
    r"^\s*(?:Tickets?:\s*[^:]*?(?=\s+[A-Z][a-z]+(?: [A-Z][a-z]+)?:|$)|Group Rate:.*?Box Office[^.]*\.?|"
    r"Call \d[\d.\- ]+.*?Box Office[^.]*\.?|Box Office[^.]*\.)\s*",
    re.IGNORECASE | re.DOTALL)


def strip_box_office(text: str) -> str:
    """ROADMAP.md item 761: a theatre description starts at the show, not at
    "Tickets: Regular $49, Students $25", "Group Rate: ..." or "Call 847... or
    come in person to the Box Office". Text that is only prices becomes ""."""
    prev = None
    while prev != text:
        prev, text = text, _BOX_OFFICE.sub("", text, count=1)
    return text.strip()


def tidy_ticketed_item(item: dict, today: date) -> dict:
    """ROADMAP.md item 723: a theatre listing whose text opens "Purchase
    Tickets" (Metropolis). A leading "<Month D[, YYYY]> – <Month D, YYYY>" is a
    run (item 686's `run_end`, listed from today while it plays); "Family
    Series" or a title starting "Disney's" adds kid_friendly; the description
    drops "Purchase Tickets" and the date text and starts at "ABOUT THE SHOW:"
    when present."""
    text = str(item.get("detail") or "")
    if not text.lstrip().lower().startswith("purchase tickets"):
        return item
    m = _RUN_TEXT.search(text[:300])
    if m:
        try:
            end = datetime.strptime(f"{m.group(4)} {m.group(5)} {m.group(6)}", "%B %d %Y").date()
            start = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3) or m.group(6)}", "%B %d %Y").date()
        except ValueError:
            start = end = None
        if start and end and start < end and end >= today:
            item["date"] = max(start, today).isoformat()
            item["end_date"] = end.isoformat()
            item["run_end"] = end.isoformat()
    if re.search(r"family series", text, re.IGNORECASE) or str(item.get("title") or "").lower().startswith("disney's"):
        item["extra_tags"] = sorted(set(item.get("extra_tags") or []) | {"kid_friendly"})
    about = re.search(r"ABOUT THE SHOW:\s*", text)
    if about or m:  # the card's description; the raw text stays for time parsing
        clean = text[about.end():] if about else re.sub(r"^\s*Purchase Tickets\s*", "", text).replace(m.group(0), " ")
        if not about:  # drop the run's trailing performance notes ("American Sign Language interpreted performance: ...")
            clean = re.sub(r"^\s*(?:[A-Z][\w ]{0,60}performance:\s*[^.]*?\d{4},?\s*[\d:]*\s*(?:[ap]\.?m\.?)?\s*)+", "", clean)
            clean = strip_box_office(clean)  # item 761
        item["display_detail"] = re.sub(r"\s+", " ", clean).strip()
    return item


def theatre_show_without_family_signal(item: dict, source: dict) -> bool:
    url = str(item.get("url") or "")
    host = (urlparse(url).hostname or "").lower()
    theatre = any(host == d or host.endswith("." + d) for d in TICKETED_VENUE_DOMAINS)
    if not theatre:
        return False
    text = f"{item.get('title') or ''} {item.get('detail') or ''}"
    return not _FAMILY_SIGNAL.search(text)


def prepare_evergreen(region_cfg: dict) -> list[dict]:
    prepared = []
    for item in region_cfg.get("evergreen", []):
        tags = item.get("tags")
        if tags is None:
            tags = infer_tags(item.get("title", ""), item.get("detail", ""))
        prepared.append(
            {**item, "tags": tags, "tag_badges": [{"id": t, **tag_display(t)} for t in tags]}
        )
    return prepared


def prepare_guides(region_cfg: dict) -> list[dict]:
    """Seasonal/evergreen guides (ROADMAP.md Phase 11 #5) - a `guides:` list
    in region YAML, same shape as `evergreen` but grouped into named,
    linkable pages (e.g. "Fall Family Guide") instead of one flat section.
    Doesn't expire every Monday the way a dated event listing does, which
    is the point: it's the placement local sponsors most want to be inside.
    """
    prepared = []
    for guide in region_cfg.get("guides", []):
        items = []
        for item in guide.get("items", []):
            tags = item.get("tags")
            if tags is None:
                tags = infer_tags(item.get("title", ""), item.get("detail", ""))
            items.append(
                {**item, "tags": tags, "tag_badges": [{"id": t, **tag_display(t)} for t in tags]}
            )
        prepared.append(
            {
                "slug": guide["slug"],
                "title": guide["title"],
                "summary": guide.get("summary", ""),
                "items": items,
            }
        )
    return prepared


def build_things_to_do_items(evergreen: list[dict], guides: list[dict]) -> list[dict]:
    """The evergreen "Things to Do in {town}" page (ROADMAP.md item 158).

    The research found the head term splits into two queries this site
    only answered one of - "what's on this Saturday" (the dated digest)
    and "what is there to do here at all" (the half Tripadvisor/Yelp
    rank for, with standing attractions rather than dated events). An
    evergreen page is the right answer for the second, and the research
    is explicit that it's also the *compounding* one: a "things to do"
    page accumulates backlinks and rank over years the way a dated
    listing never gets the chance to.

    Seeded entirely from material already curated for evergreen/guides
    (item 158's own instruction: no new prose) - deduplicated by url
    (falling back to title for the rare item with none) so a source
    that appears in several guides, the park district's mppd.org say,
    shows once here, not four or five times.
    """
    seen: set[str] = set()
    items: list[dict] = []
    for item in evergreen + [i for guide in guides for i in guide["items"]]:
        key = item.get("url") or item.get("title", "")
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    return items


def is_trick_or_treat_season(now: datetime) -> bool:
    """Whether a footer link to /trick-or-treat/ (item 101) earns its
    place right now. True September through the first few days of
    November - villages post real hours in late September/early October
    (prepare_trick_or_treat()'s own note) and a few families still want
    it in the days right after Halloween. False the rest of the year,
    when the page is real but would just be a permanent link to an
    empty "not posted yet" state - DESIGN_PRINCIPLES.md's standing
    question (does this earn its place, or is it one more thing) says a
    footer link that's irrelevant ten months a year does not.

    A real, if minor, bug this closes: the page has been live and in
    the sitemap since item 101 shipped, but no region or hub page ever
    linked to it - reachable only by a search engine crawling the
    sitemap or an AI agent reading llms.txt, not by an actual visitor.
    """
    return now.month in (9, 10) or (now.month == 11 and now.day <= 5)


def prepare_trick_or_treat(region_cfg: dict, year: int | None = None) -> dict | None:
    """A region's `trick_or_treat:` block (ROADMAP.md Phase 11 #101), if
    configured - feeds the cross-region /trick-or-treat/ page. `hours`
    is None until the village actually posts it (typically late Sept/
    early Oct); the page shows the honest "not yet posted" state until
    then rather than a guessed time, same discipline as every other
    civic source in this file.
    """
    tot = region_cfg.get("trick_or_treat")
    if not tot or not isinstance(tot, dict) or not tot.get("url"):
        return None
    hours = (tot.get("hours") or "").strip() or None
    # ROADMAP.md item 241: a town that never sets hours (Des Plaines) is a
    # different answer from one that hasn't posted them yet.
    no_official_hours = bool(tot.get("no_official_hours")) and not hours
    # ROADMAP.md item 218: a one-line caveat for hours that are a standing
    # rule rather than this year's announcement, or for what a town with
    # no official hours recommends instead.
    note = (tot.get("note") or "").strip() or None if (hours or no_official_hours) else None
    # ROADMAP.md item 292: a separate, sourced trick-or-treat in the same town
    # (Downtown Mount Prospect's merchants). Built from an ISO `date` so the
    # weekday is computed, and dropped when the date is not in `year`, so a
    # previous year's date can never be shown as this year's.
    also = []
    for extra in tot.get("also") or []:
        day = _parse_promo_day(extra.get("date"))
        if not (extra.get("label") and extra.get("url") and day) or (year is not None and day.year != year):
            continue
        when = day.strftime("%A, %B ") + str(day.day)
        if extra.get("time"):
            when += ", " + str(extra["time"]).strip()
        also.append({"label": extra["label"], "url": extra["url"], "when": when, "place": extra.get("place")})
    return {"url": tot["url"], "hours": hours, "no_official_hours": no_official_hours, "note": note, "also": also}


# ROADMAP.md item 243: the dated Halloween events a parent searching for
# trick-or-treat hours also wants. Matched on the title only - a detail
# line mentions "costume" or "pumpkin" far more loosely than a title does.
HALLOWEEN_TITLE = re.compile(
    r"\b(halloween|trick[- ]?or[- ]?treat\w*|trunk[- ]?or[- ]?treat\w*|costumes?|haunted|pumpkins?|spooky)\b",
    re.IGNORECASE,
)
HALLOWEEN_EVENTS_PER_TOWN = 12


def select_halloween_events(blocks: list[dict], local_today: date) -> list[dict]:
    """A town's dated Halloween events from today through November 1
    (ROADMAP.md item 243), soonest first, capped so one busy library
    calendar can't bury the other towns on /trick-or-treat/."""
    start = max(local_today, date(local_today.year, 10, 1))
    end = date(local_today.year, 11, 1)
    picked = []
    for block in blocks:
        for event in block.get("events", []):
            if not (event.get("title") and event.get("url") and event.get("date_iso")):
                continue
            try:
                day = datetime.fromisoformat(event["date_iso"]).date()
            except ValueError:
                continue
            if start <= day <= end and HALLOWEEN_TITLE.search(event["title"]):
                picked.append(event)
    picked.sort(key=lambda e: e["date_iso"])
    # ROADMAP.md item 272: one dealer's trunk-or-treat at four lots is four
    # cards on the source calendar; here it is one line linking each location.
    collapsed: list[dict] = []
    seen: dict[tuple, dict] = {}
    for event in picked:
        head, sep, place = event["title"].partition(" at ")
        key = (event["date_iso"][:10], head.strip().lower())
        first = seen.get(key)
        if first is None:
            seen[key] = event = dict(event)
            collapsed.append(event)
        else:
            first.setdefault("also_at", []).append(
                {"label": place.strip() if sep and place.strip() else "another location", "anchor_id": event.get("anchor_id")}
            )
    return collapsed[:HALLOWEEN_EVENTS_PER_TOWN]


TRUNK_OR_TREAT = re.compile(r"trunk[- ]?or[- ]?treat", re.IGNORECASE)


_VILLAGE_POST_TITLE = re.compile(r"trick[- ]?or[- ]?treat", re.IGNORECASE)
_VILLAGE_POST_SECTION = re.compile(r"news|village|city|calendar", re.IGNORECASE)


def find_village_post(blocks: list[dict], year: int) -> dict | None:
    """A town's own announcement about trick-or-treat, dated this year (ROADMAP.md
    item 301): a news or calendar item whose title says trick-or-treat. It is
    shown as a link beside the configured hours and never changes them, since a
    misread time on /trick-or-treat/ is the worst error this site could make.
    Items dated in any other year, or undated, are ignored."""
    best = None
    for block in blocks:
        if not _VILLAGE_POST_SECTION.search(block.get("section") or ""):
            continue
        for e in block.get("events", []):
            if not (e.get("title") and e.get("url") and e.get("date_iso") and _VILLAGE_POST_TITLE.search(e["title"])):
                continue
            if TRUNK_OR_TREAT.search(e["title"]):
                continue
            try:
                posted = datetime.fromisoformat(e["date_iso"])
            except ValueError:
                continue
            if posted.year == year and (best is None or e["date_iso"] > best["date_iso"]):
                best = e
    return {"title": best["title"].strip(), "url": best["url"]} if best else None


def build_halloween_signup_headline(now: datetime) -> str:
    """The signup heading on /trick-or-treat/ (ROADMAP.md item 251): names the
    weekday Halloween falls on this year, computed so it is right every year."""
    weekday = date(now.year, 10, 31).strftime("%A")
    return f"Halloween falls on a {weekday} this year. Get the weekend's events by email on Thursday."


def build_halloween_json_ld(entries: list[dict]) -> str | None:
    """Event markup for the Halloween events listed on /trick-or-treat/
    (ROADMAP.md item 243). Each event's `url` is its card on the town's
    own page, as in events.json."""
    graph = [
        _event_list_item(e, entry["region_url"], 0)["item"]
        for entry in entries
        for e in entry.get("events") or []
    ]
    if not graph:
        return None
    payload = {"@context": "https://schema.org", "@graph": graph}
    return json_for_script(payload)


_COUNT_WORDS = {2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six", 7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten"}


_TOT_TIMES = re.compile(
    r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?\s*[\u2013\u2014-]\s*(\d{1,2})(?::(\d{2}))?\s*(AM|PM)", re.IGNORECASE
)
_MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)}


def short_tot_hours(hours: str | None) -> str | None:
    """"3:00\u20137:00 PM, Saturday, October 31" -> "3\u20137 PM": the time range
    only, for the one-glance table (ROADMAP.md item 318)."""
    if not hours:
        return None
    return hours.split(",")[0].strip().replace(":00", "")


def tot_hours_date(hours: str | None) -> str | None:
    """The date part of a configured hours string ("Saturday, October 31")."""
    if not hours or "," not in hours:
        return None
    return hours.split(",", 1)[1].strip() or None


def parse_tot_window(hours: str | None, year: int) -> tuple[datetime, datetime] | None:
    """Start and end of a configured hours string as wall-clock datetimes, or
    None when it cannot be read with certainty (the page then offers no
    calendar link rather than a guessed one)."""
    if not hours:
        return None
    t = _TOT_TIMES.search(hours)
    d = re.search(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})\b", hours, re.IGNORECASE)
    if not (t and d):
        return None
    h1, m1, ap1, h2, m2, ap2 = t.groups()
    ap1 = (ap1 or ap2).upper()
    ap2 = ap2.upper()

    def to24(h: str, m: str | None, ap: str) -> tuple[int, int]:
        hour = int(h) % 12 + (12 if ap == "PM" else 0)
        return hour, int(m or 0)

    try:
        day = date(year, _MONTHS[d.group(1).lower()], int(d.group(2)))
        (a, am), (b, bm) = to24(h1, m1, ap1), to24(h2, m2, ap2)
        start, end = datetime(day.year, day.month, day.day, a, am), datetime(day.year, day.month, day.day, b, bm)
    except ValueError:
        return None
    return (start, end) if end > start else None


def build_tot_ics_uri(town: str, hours: str | None, url: str, year: int) -> str | None:
    """An "add to calendar" data link for a town's trick-or-treat hours, only
    when the hours parse to a real time window."""
    window = parse_tot_window(hours, year)
    if not window:
        return None
    start, end = window
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{SITE_NAME}//EN", "BEGIN:VEVENT",
        f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}", f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{_ics_escape(f'Trick-or-treat in {town}')}", f"URL:{_ics_sanitize_url(url)}",
        "END:VEVENT", "END:VCALENDAR", "",
    ]
    return "data:text/calendar;charset=utf-8," + quote("\r\n".join(lines))


TOT_WATCH_PATH = ROOT / "data" / "tot_watch.json"


def load_tot_checked(now: datetime, path: Path = TOT_WATCH_PATH, max_age_hours: int = 72) -> dict[str, str]:
    """When each village page was last compared (ROADMAP.md item 317), as
    "Oct 24", only for checks newer than `max_age_hours` so the page never
    claims a check that is days old."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    checked: dict[str, str] = {}
    for region_id, rec in (data.items() if isinstance(data, dict) else []):
        try:
            when = datetime.fromisoformat(str(rec["checked_at"]))
        except (KeyError, ValueError, TypeError):
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if timedelta(0) <= now - when <= timedelta(hours=max_age_hours):
            local = when.astimezone(LOCAL_TZ)
            checked[region_id] = local.strftime("%b ") + str(local.day)
    return checked


def build_halloween_night(forecast: dict | None, now: datetime, indoor_events: list[dict] | None = None) -> dict | None:
    """The "Halloween night" box (ROADMAP.md item 316): the 3-8 PM average
    temperature and rain chance, the sunset, and - at 60% rain or more - up
    to three indoor Halloween events from the page's own list. Only from
    Oct 24 to Oct 31; None (no box at all) outside that or when the forecast
    is missing, so a failed fetch never shows a guess.
    """
    local = now.astimezone(LOCAL_TZ)
    day = date(local.year, 10, 31)
    if not forecast or not (day - timedelta(days=7) <= local.date() <= day):
        return None
    window = [forecast["hours"][h] for h in range(15, 20) if h in forecast["hours"]]
    if not window:
        return None
    temp = round(sum(t for t, _ in window) / len(window))
    rain = round(sum(r for _, r in window) / len(window))
    try:
        sunset = datetime.fromisoformat(forecast["sunset"])
    except ValueError:
        return None
    sunset_label = f"{sunset.hour % 12 or 12}:{sunset.minute:02d} {'AM' if sunset.hour < 12 else 'PM'}"
    indoor = []
    if rain >= 60:
        indoor = [e for e in (indoor_events or []) if "indoor" in (e.get("tags") or []) and e.get("title") and e.get("url")][:3]
    return {
        "weekday": day.strftime("%A"),
        "temp": temp,
        "rain": rain,
        "sunset": sunset_label,
        "indoor": indoor,
        "updated": local.strftime("%b %-d, %-I:%M %p").replace("AM", "AM CT").replace("PM", "PM CT"),
    }


def tot_off_season(local_today: date) -> bool:
    """True from Nov 1 through Sep 14: villages post trick-or-treat hours in
    late September, so until then the page shows no current-year events."""
    return local_today.month >= 11 or local_today < date(local_today.year, 9, 15)


def short_og_title(label: str, towns: int, year: int, suffix: str = "") -> str:
    """ROADMAP.md items 437/449: an og:title of 60 characters or fewer with no
    site name, e.g. "Santa near you: 5 towns, 2026". `<title>` stays tuned for search."""
    where = f"{towns} town{'s' if towns != 1 else ''}"
    title = f"{label}: {where}, {year}{suffix}"
    return title if len(title) <= 60 else title[:59].rstrip() + "\u2026"


def render_trick_or_treat_page(
    entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None,
    checked: dict[str, str] | None = None, night_forecast: dict | None = None,
) -> str:
    """The cross-region trick-or-treat hours page (ROADMAP.md Phase 11
    #101) - the single highest-volume hyperlocal query of Q4, and one no
    competitor aggregates (Eventbrite/AllEvents list ticketed events;
    this is a municipal announcement). Villages post in late Sept/early
    Oct, so this ships now, honestly empty of real hours, for indexing
    lead time - the two-week query spike before the 31st is the reason
    this can't wait until hours actually exist.
    """
    env = get_template_env()
    template = env.get_template("trick_or_treat.html.j2")
    # ROADMAP.md item 218: the title said "Four Towns" over five entries -
    # same hardcoded-count bug item 170 fixed elsewhere.
    count = len(entries)
    # ROADMAP.md item 272: trunk-or-treats get their own section (a separate
    # query); the per-town lists keep the rest.
    trunk_events = sorted(
        (
            {**e, "region_name": entry["region_name"], "region_url": entry["region_url"]}
            for entry in entries
            for e in entry.get("events") or []
            if TRUNK_OR_TREAT.search(e["title"])
        ),
        key=lambda e: e["date_iso"],
    )
    town_entries = [
        {**entry, "events": [e for e in entry.get("events") or [] if not TRUNK_OR_TREAT.search(e["title"])]}
        for entry in entries
    ]
    # ROADMAP.md item 293: each town keeps its email colour, and events get
    # their emoji, so the page matches the homepage banner and the email.
    colored = []
    for i, entry in enumerate(entries):
        colored.append({
            **entry,
            "color": EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0],
            "hours_short": short_tot_hours(entry.get("hours")),
            "checked": (checked or {}).get(entry.get("region_id", "")),
            "ics_href": build_tot_ics_uri(entry["region_name"], entry.get("hours"), entry["url"], now.year),
        })
    entries = colored
    # ROADMAP.md item 318: when every town's hours are on the same date, say it
    # once above the table and drop it from the cards; otherwise each card
    # keeps its full string so no date is ever hidden.
    dates = {tot_hours_date(e.get("hours")) for e in entries if e.get("hours")}
    common_date = next(iter(dates)) if len(dates) == 1 and None not in dates else None
    town_colors = {e["region_name"]: e["color"] for e in entries}
    for e in trunk_events:
        e["town_color"] = town_colors.get(e["region_name"], "#605d5d")
    for lst in (trunk_events, *[t["events"] for t in town_entries]):
        for e in lst:
            e["emoji"] = email_event_emoji(e)
    local_today = now.astimezone(LOCAL_TZ).date()
    # ROADMAP.md item 366: from Nov 1 until villages usually post (mid
    # September) the page looks ahead to next Halloween, with this year's
    # hours kept as a labelled reference. The year follows the date.
    off_season = tot_off_season(local_today)
    display_year = local_today.year + 1 if local_today.month >= 11 else local_today.year
    if off_season:
        trunk_events = []
        town_entries = [{**t, "events": []} for t in town_entries]
    halloween_day = date(display_year if off_season else local_today.year, 10, 31)
    days_left = (halloween_day - local_today).days
    countdown = (
        None if days_left < 0 or off_season else "Tonight!" if days_left == 0 else "Tomorrow!" if days_left == 1 else f"{days_left} days to go"
    )
    return template.render(
        entries=entries,
        town_entries=town_entries,
        trunk_events=trunk_events,
        countdown=countdown,
        common_date=common_date,
        night=None if off_season else build_halloween_night(night_forecast, now, [e for t in town_entries for e in t["events"]]),
        off_season=off_season,
        ref_year=display_year - 1,
        halloween_weekday=halloween_day.strftime("%A"),
        year=display_year,
        title_towns=", ".join(sorted(e["region_name"] for e in entries)),
        towns_label=f"{_COUNT_WORDS.get(count, str(count))} Towns" if count != 1 else "One Town",
        town_names=_join_names([e["region_name"] for e in entries]),
        any_events=any(e.get("events") for e in entries) and not off_season,
        event_json_ld=None if off_season else build_halloween_json_ld(entries),
        newsletter=newsletter or {"configured": False},
        signup_headline=build_halloween_signup_headline(now),
        hub_url=SITE_BASE_URL,
        canonical_url=SITE_BASE_URL + "trick-or-treat/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        analytics=analytics,
        og_image_url=SITE_BASE_URL + "og/trick-or-treat.png",
        og_title=short_og_title("Trick-or-treat hours", len(entries), now.year),
    )


def _build_annual_event_dict(
    item: dict, region_name: str, *, date_display: str | None, date_iso: str | None,
    recurrence_note: str | None = None,
) -> dict:
    """Shared dict-construction for both a single dated annual_events entry
    and one expanded occurrence of a recurring one - same event-dict shape
    a fetched item gets (see prepare_annual_events' own docstring for why),
    just with the date fields supplied by the caller instead of parsed from
    a single `date:` string.
    """
    tags = item.get("tags")
    if tags is None:
        tags = infer_tags(item.get("title", ""), item.get("detail", ""), section="Annual Events")
    event = {
        "title": item.get("title", ""),
        # ROADMAP.md Phase 11 #71: an optional small kicker for entries
        # that are one day of the same multi-day event (e.g. Friday and
        # Saturday of one festival), so the grouping shows above the
        # title instead of being concatenated into it. Absent for a
        # standalone annual event.
        "series": item.get("series"),
        "detail": truncate(item.get("detail", "")),
        "url": item.get("url", ""),
        "date": date_display,
        "date_iso": date_iso,
        "tags": tags,
        "tag_badges": [{"id": t, **tag_display(t)} for t in tags],
        # ROADMAP.md item 141: a light "every Sunday through Oct 11"
        # kicker for a recurring occurrence, so it reads as a standing
        # reference rather than news repeated week after week - None for
        # a one-off annual event, same as `series` above.
        "recurrence_note": recurrence_note,
    }
    if item.get("venue"):  # item 415: an `annual_events` entry may name its place
        event["venue"] = str(item["venue"])
    if item.get("status") == "sold_out" and str(item.get("status_confirmed_via") or "").strip():  # item 618
        event["sold_out"] = True
        if not _SOLD_OUT.search(event["detail"] or ""):
            event["detail"] = truncate(f"Tickets sold out. {event['detail'] or ''}".strip())
    event["ics_href"] = build_ics_data_uri(event)
    event["google_calendar_url"] = build_google_calendar_url(event, region_name)
    return event


_WEEKDAY_NAMES = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

# ROADMAP.md item 141: bounds how far forward a recurring event expands -
# a five-month farmers-market season shouldn't inflate calendar.ics with
# occurrences nobody will see for months, and a fixed window means the
# list shrinks back down as the season plays out rather than growing
# without limit build after build.
MAX_RECURRENCE_DAYS = 120


def expand_recurring_annual_event(item: dict, region_name: str, today: date) -> list[dict]:
    """One `annual_events:` entry with a `recurrence:` block (starts, ends,
    weekday, optional time) expanded into concrete dated occurrence dicts -
    the fix ROADMAP.md item 141 asked for: a farmers market running
    Sundays 14 Jun - 11 Oct is invisible to every date-scoped view, the
    combined email, and calendar.ics today, despite being the most
    reliably knowable event a region has, because `annual_events` only
    ever understood a single `date:`.

    Every occurrence is marked `attendable: True` (it's a real event, not
    a closure notice - item 90's distinction doesn't apply here) and
    `recurring: True`, which build_email_subject_line() and
    select_editors_pick() both check and exclude from their headline
    picks - the design caveat item 141 raised explicitly: the same market
    named in twenty consecutive subject lines is exactly how a digest
    starts reading as automated filler, the failure mode item 124's
    competitors already have. A recurring item still appears normally in
    the weekend view, the email body, and calendar.ics - only the
    headline-selection logic treats it differently, via `recurrence_note`
    (see _build_annual_event_dict).

    Bounded to MAX_RECURRENCE_DAYS forward from `today` (or `ends`,
    whichever is sooner) and never includes an occurrence that's already
    passed - same "don't show what's already happened" rule every other
    dated source on this site follows.

    Takes `today` as the region's own local date (region_local_date()'s
    result), not a bare UTC `now` - confirmed as a real, not theoretical,
    bug before fixing: a build running Sunday night Central time is
    already Monday in UTC, and a UTC-dated "today" pushed the very next
    occurrence a full week past the Sunday that was, locally, still in
    progress. weekend_dates()/filter_events_by_dates() already take the
    same local-date precaution for exactly this "near midnight" class of
    error (see region_local_date()'s own docstring) - this just applies
    it here too instead of reintroducing the bug region_local_date exists
    to prevent.
    """
    rec = item.get("recurrence")
    if not rec:
        return []
    title = item.get("title", "<untitled>")
    weekday_name = str(rec.get("weekday", "")).strip().lower()
    weekday = _WEEKDAY_NAMES.get(weekday_name)
    if weekday is None:
        logger.warning("Unknown recurrence weekday %r for %r - skipping recurrence", rec.get("weekday"), title)
        return []
    try:
        starts = datetime.strptime(rec["starts"], "%Y-%m-%d").date()
        ends = datetime.strptime(rec["ends"], "%Y-%m-%d").date()
    except (KeyError, ValueError) as exc:
        logger.warning("Invalid recurrence starts/ends for %r: %s - skipping recurrence", title, exc)
        return []
    occurrence_time = time(0, 0)
    if rec.get("time"):
        try:
            occurrence_time = datetime.strptime(rec["time"], "%H:%M").time()
        except ValueError:
            logger.warning("Invalid recurrence time %r for %r - defaulting to midnight", rec.get("time"), title)

    window_end = min(ends, today + timedelta(days=MAX_RECURRENCE_DAYS))
    first = starts + timedelta(days=(weekday - starts.weekday()) % 7)
    if first < today:
        first = today + timedelta(days=(weekday - today.weekday()) % 7)

    # ROADMAP.md item 397: an optional `nth: [1, 3]` keeps only the 1st and 3rd
    # such weekday of each month ("1st and 3rd Saturdays").
    nth = sorted({int(n) for n in rec.get("nth") or [] if str(n).isdigit() and 1 <= int(n) <= 5})
    ordinal = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
    if nth:
        recurrence_note = f"{' and '.join(ordinal[n] for n in nth)} {weekday_name.capitalize()}s through {ends.strftime('%b %-d')}"
    else:
        recurrence_note = f"Every {weekday_name.capitalize()} through {ends.strftime('%b %-d')}"
    # ROADMAP.md item 711: `skip_dates: [YYYY-MM-DD]`, dates the organiser says it skips.
    skips = set()
    for raw in rec.get("skip_dates") or []:
        try:
            skips.add(date.fromisoformat(str(raw)))
        except ValueError:
            logger.warning("Invalid recurrence skip date %r for %r - ignored", raw, title)
    events = []
    d = first
    while d <= window_end:
        if nth and ((d.day - 1) // 7 + 1) not in nth:
            d += timedelta(days=7)
            continue
        if d in skips:
            note_exclusion("skipped_by_organiser", title, region_name, "config", d.isoformat())
            d += timedelta(days=7)
            continue
        event = _build_annual_event_dict(
            item, region_name,
            date_display=d.strftime("%b %-d"),
            date_iso=datetime.combine(d, occurrence_time).isoformat(),
            recurrence_note=recurrence_note,
        )
        event["attendable"] = True
        event["recurring"] = True
        events.append(event)
        d += timedelta(days=7)
    return events


_ON_SALE_SENTENCE = re.compile(r"[^.!?]*\bgo(?:es)? on sale (?:(?i:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+)?([A-Z][a-z]{2,8})\.? (\d{1,2})\b.*?[.!?](?=\s|$)")


def age_on_sale_sentence(detail: str, today: date) -> str:
    """ROADMAP.md item 605: once a curated blurb's on-sale date has passed,
    "Tickets ... go on sale Mon Nov 16 at noon ..." becomes "Tickets are on
    sale now; check the organiser's page for availability." """
    def repl(m: re.Match) -> str:
        try:
            day = datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {today.year}", "%b %d %Y").date()
        except ValueError:
            return m.group(0)
        if day > today + timedelta(days=180):
            day = day.replace(year=today.year - 1)
        return " Tickets are on sale now; check the organiser's page for availability." if day < today else m.group(0)
    return _ON_SALE_SENTENCE.sub(repl, detail).strip()


def prepare_annual_events(region_cfg: dict, now: datetime) -> dict | None:
    """Curated annual events with real dates (ROADMAP.md Phase 11 #67) -
    the missing third content type. `sources:` is fetched and best-effort;
    `evergreen:` is curated but undated; neither covers a known, dated,
    recurring event a human confirmed - a Village festival or Oktoberfest.
    That gap is exactly how a scraper returning 200-with-nothing can
    silently erase a marquee event (item 66's finding: Mount Prospect's
    own Fall Fest & Oktoberfest was invisible on the site three days
    before it happened, since `mpdowntown.com/events/` extracts zero
    items and the dedicated info page was never a configured source).

    Reuses the exact event-dict shape a fetched item gets (tags via
    infer_tags, date_iso via parse_event_date_iso, calendar links via
    build_ics_data_uri/build_google_calendar_url) so every downstream
    consumer - weekend/today/free views, JSON-LD, Editor's Pick - handles
    an `annual_events:` entry with no special-casing; it's just another
    block. Returns None (not an empty block) when a region has none
    configured, so the section never renders as an empty apology.

    An entry with a `recurrence:` block (ROADMAP.md item 141) expands
    into many dated occurrences via expand_recurring_annual_event(),
    using the region's own local date (not the build server's UTC one -
    see that function's docstring for why this matters) as "today".
    Everything else here is unchanged for a plain single-`date:` entry.
    """
    raw_items = region_cfg.get("annual_events", [])
    if not raw_items:
        return None
    region = region_cfg["region"]
    region_name = region["name"]
    today = region_local_date(region, now)
    events = []
    for item in raw_items:
        if item.get("detail"):
            item = dict(item, detail=age_on_sale_sentence(item["detail"], today))  # item 605
        if item.get("recurrence"):
            events += expand_recurring_annual_event(item, region_name, today)
            continue
        events.append(
            _build_annual_event_dict(
                item, region_name,
                date_display=format_event_date(item.get("date")),
                date_iso=parse_event_date_iso(item.get("date")),
            )
        )
    return {"section": "Annual Events", "events": events}


def resolve_sponsor(sponsors_cfg: dict, region_id: str) -> dict:
    """The active sponsor (or house ad fallback) for a region, tagged with
    `is_active_sponsor` - the region page's sponsor box only uses
    recommendation framing ("Local Recommendation", the optional `why`
    line) for a real paying sponsor, never for the house ad. Nothing has
    actually been recommended yet when the slot is empty, and pretending
    otherwise would undercut the whole point of item 18's rewrite: a
    recommendation reads as trustworthy specifically because it's genuine.
    """
    default_house_ad = sponsors_cfg.get(
        "default_house_ad", {"title": "Sponsor this spot", "detail": "", "url": ""}
    )
    region_sponsor_cfg = sponsors_cfg.get("regions", {}).get(region_id, {})
    active_id = region_sponsor_cfg.get("active")
    if active_id and active_id != "none":
        for entry in region_sponsor_cfg.get("history", []):
            if entry.get("id") == active_id:
                return {**entry, "is_active_sponsor": True}
    house_ad = region_sponsor_cfg.get("house_ad") or default_house_ad
    return {**house_ad, "is_active_sponsor": False}


def build_business_directory(sponsors_cfg: dict, region_id: str) -> list[dict]:
    """Permanent per-region business directory (ROADMAP.md Phase 11 #6) -
    built from `history` entries in config/sponsors.yaml that opted in with
    `directory: true`. This is what makes the Community Partner tier worth
    more than a footer logo that scrolls past: a business keeps its
    listing here even after its sponsored week/month ends, as long as it
    was ever a paying sponsor. No entries exist yet (no sponsor has signed
    up) - that's a fact about the business today, not something to fake
    with invented local businesses, so an empty list here is the honest
    and expected state until the first real sponsor.
    """
    region_sponsor_cfg = sponsors_cfg.get("regions", {}).get(region_id, {})
    directory = []
    for entry in region_sponsor_cfg.get("history", []):
        if not entry.get("directory"):
            continue
        detail = entry.get("detail", "")
        if entry.get("category"):
            detail = f"{entry['category']} — {detail}" if detail else entry["category"]
        directory.append(
            {
                "title": entry.get("title", ""),
                "detail": detail,
                "url": entry.get("url", ""),
                "date": None,
                "tags": [],
                "tag_badges": [],
                "ics_href": None,
            }
        )
    return directory


_TIME_RANGE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\s*(?:[-\u2013\u2014]|to)\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)", re.IGNORECASE)
_SINGLE_TIME = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)", re.IGNORECASE)


def parse_time_range(text: str | None) -> tuple[time, time | None] | None:
    """ROADMAP.md item 463: "4\u20136:30 PM" -> (16:00, 18:30); "9:30 - 11:30 AM" ->
    (09:30, 11:30); "7 p.m." -> (19:00, None). A start without its own a.m./p.m.
    takes the end's, moved to a.m. if that would put it after the end. None when
    no time is stated."""
    def to24(h: int, m: int, mer: str) -> time:
        pm = mer.lower().startswith("p")
        h = h % 12 + (12 if pm else 0)
        return time(h, m)
    if not text:
        return None
    m = _TIME_RANGE.search(text)
    if m:
        end = to24(int(m.group(4)), int(m.group(5) or 0), m.group(6))
        start = to24(int(m.group(1)), int(m.group(2) or 0), m.group(3) or m.group(6))
        if not m.group(3) and start > end:
            start = to24(int(m.group(1)), int(m.group(2) or 0), "am")
        return start, end
    m = _SINGLE_TIME.search(text)
    if m:
        return to24(int(m.group(1)), int(m.group(2) or 0), m.group(3)), None
    return None


def configured_event_calendar_url(title: str, day: date, time_text: str | None, location: str, source_url: str | None, more_url: str | None = None) -> str | None:
    """A Google Calendar link for a hand-sourced entry (tree lightings, the
    just-outside list): the stated times when they parse, else all day."""
    span = parse_time_range(time_text)
    event = {"title": title, "url": source_url or "", "date_iso": datetime.combine(day, span[0] if span else time(0, 0)).isoformat()}
    if span and span[1]:
        event["end_iso"] = datetime.combine(day, span[1]).isoformat()
    return build_google_calendar_url(event, location, more_url)


def prepare_tree_lighting(region_cfg: dict, year: int) -> dict | None:
    """A region's `tree_lighting:` block (ROADMAP.md item 274) for /holidays/.
    `label` is built from the ISO `date`, so its weekday cannot be wrong, and
    a date from any year but the current one counts as not posted - search
    results presenting last year's date as this year's is what this guards."""
    block = region_cfg.get("tree_lighting")
    if not isinstance(block, dict) or not block.get("url"):
        return None
    day = _parse_promo_day(block.get("date"))
    label = None
    if day is not None and day.year == year:
        label = day.strftime("%A, %B ") + str(day.day)
        extra = [str(block[k]).strip() for k in ("time", "place") if block.get(k)]
        label = ", ".join([label] + extra)
    google = None
    if label:
        where = ", ".join(p for p in (str(block.get("place") or "").strip(), region_cfg.get("region", {}).get("name") or "") if p)
        google = configured_event_calendar_url(f"Tree lighting ({region_cfg.get('region', {}).get('name', '')})".replace(" ()", ""), day, block.get("time"), where, block["url"], SITE_BASE_URL + "holidays/")
    return {"url": block["url"], "label": label, "date_iso": day.isoformat() if label else None, "google_calendar_url": google}


MENORAH_TITLE = re.compile(r"\bmenorah\b|\bchanukah\b.{0,30}\blight|\bhanukkah\b.{0,30}\blight|\blight\w*\b.{0,30}\b(?:chanukah|hanukkah)\b", re.IGNORECASE)  # item 533
TREE_LIGHTING_TITLE = re.compile(r"\btree[- ]lighting\b|\blighting of the (?:village |holiday )?tree\b", re.IGNORECASE)
TREE_LIGHTING_SOURCE = re.compile(r"\b(?:village|city|town) of\b|\bvillage\b|\bpark district\b", re.IGNORECASE)


def tree_lighting_from_feed(region_cfg: dict, blocks: list[dict], year: int) -> dict | None:
    """ROADMAP.md item 496: when `tree_lighting.date` is empty, the first event
    from the town's own village or park-district feed, dated Nov 15 - Dec 15,
    whose title says tree lighting or one of `tree_lighting.match` (the town's
    brand name for it, e.g. "Lights Around Wheeling"). A library craft called
    "tree lighting" is not the ceremony, so library sources never match."""
    block_cfg = region_cfg.get("tree_lighting") or {}
    names = [str(m).lower() for m in block_cfg.get("match") or []]
    start, end = date(year, 11, 15), date(year, 12, 15)
    found = []
    for block in blocks:
        for e in block.get("events", []):
            source = f"{e.get('source') or ''} {block.get('section') or ''}"
            if re.search(r"librar", source, re.IGNORECASE) or not TREE_LIGHTING_SOURCE.search(source):
                continue
            title = e.get("title") or ""
            if not (TREE_LIGHTING_TITLE.search(title) or any(n in title.lower() for n in names)):
                continue
            try:
                start_dt = datetime.fromisoformat(e.get("date_iso") or "")
            except ValueError:
                continue
            if start_dt.tzinfo is not None:
                start_dt = start_dt.astimezone(LOCAL_TZ).replace(tzinfo=None)
            if start <= start_dt.date() <= end:
                found.append((start_dt, e))
    if not found:
        return None
    start_dt, e = min(found, key=lambda pair: pair[0])
    label = start_dt.strftime("%A, %B ") + str(start_dt.day)
    clock = event_time_label(start_dt.isoformat())
    if clock:
        label += ", " + clock
    url = e.get("url") or block_cfg.get("url")
    detail = (e.get("detail") or "").strip()
    if url and "icalendar" in url.lower() and detail.startswith("http"):  # a feed URL is no page to send a reader to
        url = detail.split()[0]
    return {"url": url, "label": label, "date_iso": start_dt.date().isoformat(), "google_calendar_url": e.get("google_calendar_url"), "from_feed": e.get("source") or True}


ISSUES_DIR = ROOT / "data" / "issues"
_ISSUE_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.html$")
_PREHEADER = re.compile(r'<div style="display:none;[^>]*mso-hide:all;">.*?</div>\s*', re.DOTALL)


def load_issues(directory: Path | None = None) -> list[dict]:
    """Archived sent issues (ROADMAP.md item 280), newest first. Each is
    `data/issues/<YYYY-MM-DD>.html`, the HTML exactly as it was sent, written
    by send_newsletter.py. Never regenerated from current data."""
    directory = ISSUES_DIR if directory is None else directory
    issues = []
    for path in sorted(directory.glob("*.html"), reverse=True) if directory.is_dir() else []:
        m = _ISSUE_FILE.match(path.name)
        if not m:
            continue
        html = path.read_text(encoding="utf-8")
        title = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
        issues.append({"date": m.group(1), "subject": unescape(title.group(1)).strip() if title else m.group(1), "html": html})
    return issues


REPEAT_ISSUE_DAYS = 4  # item 613: send_newsletter's REPEAT_WINDOW


def split_repeat_issues(issues: list[dict]) -> tuple[list[dict], list[dict]]:
    """ROADMAP.md item 613: an issue sent again within four days with the same
    subject (the Nov 26 Thanksgiving duplicate) gets no archive page of its
    own: (kept, repeats), each repeat carrying `repeat_of` (the first one's
    date). Both lists keep the newest-first order."""
    kept, repeats, last = [], [], None
    for issue in sorted(issues, key=lambda i: i["date"]):
        day = date.fromisoformat(issue["date"])
        if last and issue["subject"].strip().lower() == last["subject"].strip().lower() and (day - date.fromisoformat(last["date"])).days <= REPEAT_ISSUE_DAYS:
            repeats.append(dict(issue, repeat_of=last["date"]))
            continue
        kept.append(issue)
        last = issue
    return sorted(kept, key=lambda i: i["date"], reverse=True), sorted(repeats, key=lambda i: i["date"], reverse=True)


def render_repeat_issue_page(issue: dict) -> str:
    """Item 613: the repeat's old URL forwards to the first copy: noindex,
    canonical to it, and a meta refresh."""
    target = f"{SITE_BASE_URL}issues/{issue['repeat_of']}/"
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<meta name=\"robots\" content=\"noindex, follow\"><link rel=\"canonical\" href=\"{target}\">"
            f"<meta http-equiv=\"refresh\" content=\"0; url={target}\"><title>{escape(issue['subject'])} | Within Ten</title></head>"
            f"<body><p>This issue is archived at <a href=\"{target}\">{target}</a>.</p></body></html>\n")


# ROADMAP.md item 368: the "Did you go?" poll is for subscribers; an archive
# page shows the issue without it (the stored file is left exactly as sent).
_ISSUE_POLL_ROW = re.compile(r'<tr>(?:(?!<tr>).)*?/thanks/(?:went|not-yet)/.*?</tr>\s*(?:<tr><td style="padding:0 0 16px 0;"></td></tr>)?', re.S)

_ISSUE_PICK = re.compile(r"font-size:19px[^>]*>([^<]+)</a>")


def issue_picks(html: str, limit: int = 3) -> list[str]:
    """Event titles from an archived issue's "Don't miss" block, for its meta
    description (ROADMAP.md item 357). [] when the block is absent."""
    start = html.find("DON'T MISS")
    if start < 0:
        return []
    return [unescape(m).strip() for m in _ISSUE_PICK.findall(html[start:])][:limit]


def render_issue_page(
    issue: dict, newer: dict | None = None, older: dict | None = None, newsletter: dict | None = None,
    analytics: dict | None = None, town_names: list[str] | None = None, latest: dict | None = None,
) -> str:
    """One archived issue as a page on this site (ROADMAP.md items 280, 357):
    the current site wrapper - header, a banner pointing at this weekend's
    events, an H1 naming the weekend, the signup - around the email frozen as
    it was sent (preheader removed, shown in an iframe, links opening the
    top window). Self-canonical and indexable: a real sample of the product."""
    html = _PREHEADER.sub("", issue["html"], count=1)
    html = _ISSUE_POLL_ROW.sub("", html)
    html = html.replace("<head>", '<head><base target="_top">', 1) if "<head>" in html else '<base target="_top">' + html
    issue_day = datetime.strptime(issue["date"], "%Y-%m-%d").date()
    friday, _saturday, sunday = weekend_dates(issue_day)
    weekend = format_date_range(friday, sunday)
    year = sunday.year
    issue_label = issue_day.strftime("%b ") + f"{issue_day.day}, {issue_day.year}"
    names = town_names or []
    names = sorted(names)
    towns = (", ".join(names[:-1]) + " & " + names[-1] if len(names) > 1 else names[0]) if names else "the northwest suburbs"
    picks = issue_picks(issue["html"])
    description = (
        f"The Within Ten issue of {issue_label}: " + _join_names(picks) + f". What was on in {towns}, from each town's own calendar."
        if picks else f"The Within Ten issue of {issue_label}: {issue.get('subject', '')}. What was on in {towns}, from each town's own calendar."
    )
    return get_template_env().get_template("issue.html.j2").render(
        page_title=f"Things to do {weekend}, {year} in {towns} | Within Ten",
        description=description,
        heading=f"Weekend of {weekend}, {year}",
        issue_label=issue_label,
        frozen_html=html,
        canonical_url=f"{SITE_BASE_URL}issues/{issue['date']}/",
        hub_url=SITE_BASE_URL,
        newer=newer,
        older=older,
        latest=latest,  # item 649: "See the latest issue" on older ones
        current_date=issue["date"],
        newsletter=newsletter or {"configured": False},
        analytics=analytics,
        og_image_url=SITE_BASE_URL + f"og/issues/{issue['date']}.png",
        og_title=issue_share_title(issue["date"], len(picks), len(names)),
    )


SHARE_NOTE_PATH = ROOT / "SHARE_NOTE.md"


def _join_titles(titles: list[str]) -> str:
    return titles[0] if len(titles) == 1 else ", ".join(titles[:-1]) + f" and {titles[-1]}"


def share_title(title: str, limit: int = 40) -> str:
    """Item 721: a share-note title: the subject cleaning, then cut at " - " or
    ":" when it runs over `limit` characters."""
    t = _clean_subject_title(display_title(title))
    if len(t) > limit:
        cuts = [t.find(sep) for sep in (" - ", ": ", " \u2013 ") if t.find(sep) >= 3]
        if cuts:
            return t[:min(cuts)].strip()
    return t


def weekly_share_picks(events: list[dict], limit: int = 3) -> list[str]:
    """ROADMAP.md item 721: the share note's "This weekend: A and B" picks the
    way the email does: family picks first (`is_family_pick`), ranked by
    `family_relevance`, then date; other attendable events only fill in."""
    pool = [e for e in events if e.get("title") and e.get("attendable", True) and not e.get("sponsored_by")]
    ranked = sorted(pool, key=lambda e: (not is_family_pick(e), not (_KID_TAGS & set(e.get("tags") or [])), -family_relevance(e), e.get("date_iso") or "9999"))
    out, seen = [], set()
    for e in ranked:
        t = share_title(e["title"])
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
        if len(out) == limit:
            break
    return out


def winter_break_share_picks(events: list[dict], today: date, end: date, limit: int = 2) -> list[str]:
    """ROADMAP.md item 719: a town's two family picks over the rest of the
    break, as the email picks them (`is_family_pick`, ranked by
    `family_relevance`, then date): "Harry Potter Party Wed 2 PM"."""
    found = []
    for e in events:
        try:
            start = datetime.fromisoformat(e.get("date_iso") or "")
        except ValueError:
            continue
        if start.tzinfo is not None:
            start = start.astimezone(LOCAL_TZ).replace(tzinfo=None)
        if not (today <= start.date() <= end) or e.get("attendable") is False or not is_family_pick(e):
            continue
        if e.get("run_end") or e.get("regional"):  # item 689: a bureau run or regional item is never the town's pick
            continue
        found.append((-family_relevance(e), start, e))
    found.sort(key=lambda f: (f[0], f[1]))
    out, seen = [], set()
    for _, start, e in found:
        title = _clean_subject_title(display_title(e["title"]))
        if title.lower() in seen:
            continue
        seen.add(title.lower())
        when = start.strftime("%a") + ("" if start.time() == time(0, 0) else " " + marker_time(start.isoformat()))
        out.append(f"{title} {when}")
        if len(out) == limit:
            break
    return out


def build_share_note(issues: list[dict], towns: list[str], picks: dict[str, list[str]] | None = None,
                     email_towns: list[str] | None = None, town_urls: dict[str, str] | None = None,
                     winter_picks: dict[str, list[str]] | None = None) -> str:
    """ROADMAP.md items 433/435/616: a short personal note the owner can paste
    into a text or email to someone they know, rewritten every build with that
    town's top picks this weekend. It links /this-weekend/ (or, for a town the
    email doesn't cover, that town's own page, with no promise of an email).
    UTM fields count the signups. One variant per town, that town named first."""
    link = f"{SITE_BASE_URL}this-weekend/?utm_source=friend&utm_campaign=seed"
    email_towns = towns if email_towns is None else email_towns
    lines = [
        "# Share note",
        "",
        "Rewritten every build with each town's picks for the coming weekend (item 616). Copy it fresh before you send.",
        "",
        "Paste into a text or an email. Plain text; the link carries `utm_source=friend&utm_campaign=seed` so Buttondown's tags count the signups.",
        "",
    ]
    for town in towns:
        rest = [t for t in email_towns if t != town]
        near = f"{town} and nearby" if rest else town
        titles = [t for t in (picks or {}).get(town, []) if t][:3]
        this_weekend = f"This weekend: {_join_titles(titles)}. " if titles else ""
        if winter_picks is not None and town in winter_picks:  # item 719: over the break, the break guide
            guide = ((town_urls or {}).get(town) or SITE_BASE_URL) + "winter-break/?utm_source=friend&utm_campaign=winterbreak"
            named = f": {_join_titles(winter_picks[town])}" if winter_picks[town] else ""
            text = (f"Kids home for winter break? I've been putting together a free guide to the next two weeks in {town}{named}. "
                    f"Here it is: {guide}" + (" There's a free email too." if town in email_towns else ""))
        elif town in email_towns:
            text = (f"I've been building a free weekly email of what's on this weekend in {near}. "
                    f"Library, park district and village stuff, one email on Thursdays. {this_weekend}Here's the rest: {link} "
                    "If it's useful, you can sign up near the top.")
        else:  # item 616: no Thursday email for this town; send people to its page
            page = ((town_urls or {}).get(town) or SITE_BASE_URL) + "?utm_source=friend&utm_campaign=seed"
            text = (f"I've been building a free page of what's on in {town}: library, park district and village events, "
                    f"updated several times a week. {this_weekend}See it here: {page}")
        lines += [f"## If you're writing to someone in {town}", "", "```text", text, "```", ""]
    return "\n".join(lines)


_SUBJECT_TAIL = re.compile(r"^(.*?)(\s+(?:\+|and)\s+\d+\s+more\b.*|\s+·\s+.*)$")
_ISSUE_COUNT = re.compile(r"(\d+) things to do in")


def archive_subject(subject: str) -> str:
    """ROADMAP.md item 637: an archived subject as a visitor reads it - a
    shouted lead ("ITALIAN BRED: A CELEBRATION OF FAMILY, CULTURE &… + 51
    more") goes through display_title; the "+ 51 more" / "· 45 things" tail
    is kept as sent."""
    m = _SUBJECT_TAIL.match(subject or "")
    head, tail = (m.group(1), m.group(2)) if m else (subject or "", "")
    return display_title(head) + tail


def archive_issue_line(issue: dict) -> str:
    """Item 637: the weekend an issue covered and its count, from the issue's
    own "N things to do in" line: "Dec 4–6, 2026 · 45 things"."""
    friday, _saturday, sunday = weekend_dates(date.fromisoformat(issue["date"]))
    line = f"{format_date_range(friday, sunday)}, {sunday.year}"
    count = _ISSUE_COUNT.search(issue.get("html") or "")
    return line + (f" · {count.group(1)} things" if count else "")


_COUNT_TAIL = re.compile(r"\s+·\s+\d+ things\b[^·]*$")


ARCHIVE_INDEX_SIGNUP = (
    '{% from "_signup.html.j2" import signup_css, signup_form, signup_runtime -%}'
    '{{ signup_css() }}'
    '{{ signup_form(newsletter, "newsletter-signup", "bd-email", "town:all", "archive", '
    '"Get this in your inbox every Thursday: one email, what\'s on this weekend in your town and nearby. Free.", content="archive-top") }}'
    '{{ signup_runtime(newsletter) }}'
)


def render_issues_index(issues: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None) -> str:
    """The /issues/ list; item 649 puts the signup under its heading."""
    signup = get_template_env().from_string(ARCHIVE_INDEX_SIGNUP).render(newsletter=newsletter) if newsletter and newsletter.get("configured") else ""

    def entry(i: dict) -> str:
        line = archive_issue_line(i)
        subject = archive_subject(i["subject"])
        if "things" in line:  # the count is in the line under it; don't say it twice
            subject = _COUNT_TAIL.sub("", subject)
        return f'<li><a href="{SITE_BASE_URL}issues/{i["date"]}/">{escape(subject)}</a> <span>{escape(line)}</span></li>'

    items = "\n".join(entry(i) for i in issues)
    gc = (
        f'<script data-goatcounter="https://{analytics["goatcounter_code"]}.goatcounter.com/count" async src="//gc.zgo.at/count.js"></script>'
        if analytics and analytics.get("configured")
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="max-image-preview:large">
<title>Past weekly issues — Within Ten</title>
<meta name="description" content="Every weekly Within Ten email, newest first: what was on in Arlington Heights, Des Plaines, Mount Prospect, Palatine and Wheeling.">
<link rel="canonical" href="{SITE_BASE_URL}issues/">
<style>
:root {{ --bg:#f3f2f2; --ink:#201e1d; --muted:#605d5d; --card:#eae9e9; --accent-soft:#c4280e; --accent-2-text:#ae1800; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#171615; --ink:#f3f2f2; --muted:#a9a5a5; --card:#242120; --accent-2-text:#ff8a73; }} }}
.sr-only {{ position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }}
.newsletter {{ margin: 16px 0 24px !important; }} .signup-preview {{ display: none; }}
body {{ font-family: Arial, Helvetica, sans-serif; max-width: 680px; margin: 0 auto; padding: 20px; line-height: 1.6; color: #201e1d; background: #f3f2f2; }}
h1 {{ font-family: Georgia, serif; }}
li {{ margin: 10px 0; }} li span {{ color: #605d5d; font-size: 14px; display: block; }}
a {{ color: #ae1800; font-weight: 700; }}
@media (prefers-color-scheme: dark) {{ body {{ background: #171615; color: #f3f2f2; }} li span {{ color: #a9a5a5; }} a {{ color: #ff9783; }} }}
</style>
</head>
<body>
<p><a href="{SITE_BASE_URL}">&larr; Within Ten</a></p>
<h1>Past weekly issues</h1>
<p>Every weekly email, exactly as it was sent.{"" if signup.strip() else f' <a href="{SITE_BASE_URL}join/">Get the next one by email.</a>'}</p>
{signup}
<ul>
{items}
</ul>
<p style="font-size:12.5px;color:#605d5d;">Generated {now.strftime("%Y-%m-%d %H:%M UTC")}.</p>
{gc}
</body>
</html>
"""


def build_join_picks(sections: list[dict], limit: int = 3) -> list[dict]:
    """This weekend's "Don't miss" picks for /join/ (ROADMAP.md item 277): the
    same choice the combined email makes, from the same per-region sections."""
    blocks = []
    for i, s in enumerate(sections):
        attendable = [e for e in s["weekend_events"] if e.get("attendable", True)]
        blocks.append(
            {
                "region_name": s["region_name"],
                "attendable_events": prepare_email_events(attendable, limit=email_events_per_town(len(sections))),
                "pick_pool": prepare_email_events([dict(e) for e in attendable]),  # item 484
                "series": recurring_titles(s.get("upcoming_events") or []),
                "color": EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0],
            }
        )
    tints = dict(EMAIL_TOWN_COLORS)
    return [dict(p, pick_tint=tints.get(p["pick_color"], "#f6f1ea")) for p in pick_email_top_picks(blocks, limit)]


def render_join_page(
    sections: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None,
    weekend_date_range: str = "",
    recent_issue_url: str | None = None,
) -> str:
    """The /join/ landing page (ROADMAP.md item 277), for traffic sent on
    purpose: one headline, this weekend's picks, and the signup with a town
    picker whose value becomes the subscriber's `town:` tag. noindex."""
    env = get_template_env()
    template = env.get_template("join.html.j2")
    tag_options = [("town:all", "All towns")] + [
        ("town:" + s["region_url"].rstrip("/").rsplit("/", 1)[-1], s["region_name"]) for s in sections
    ]
    return template.render(
        picks=build_join_picks(sections),
        weekend_date_range=weekend_date_range,
        recent_issue_url=recent_issue_url or SITE_BASE_URL + "combined-email-preview.html",
        event_total=sum(1 for s in sections for e in s["weekend_events"] if e.get("attendable", True)),
        town_total=sum(1 for s in sections if any(e.get("attendable", True) for e in s["weekend_events"])),
        tag_options=tag_options,
        town_names=_join_names([s["region_name"] for s in sections]),
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL,
        canonical_url=SITE_BASE_URL + "join/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        analytics=analytics,
        og_image_url=SITE_BASE_URL + "og/default.png",
    )


def build_holiday_listing_offer(now: datetime, contact_email: str | None, launch: bool = False) -> dict | None:
    """The /holidays/ page's offer box (ROADMAP.md item 294): $20 through Nov
    15, $50 after, until the guide ends on Dec 31, linking to an email to the
    owner (no Payment Link exists yet). None when there is no contact address
    or it is January through September."""
    today = now.astimezone(LOCAL_TZ).date()
    if not contact_email or today.month < 10:  # the offer runs October through December
        return None
    if launch:  # ROADMAP.md item 499: $20 through Dec 15 while the list is under 100
        return {"price": "$20", "early": False, "through": "through Dec 15 (launch price)",
                "url": f"mailto:{contact_email}?subject=Holiday%20guide%20listing"}
    early = today <= date(today.year, 11, 15)
    return {
        "price": "$20" if early else "$50",
        "early": early,
        "url": f"mailto:{contact_email}?subject=Holiday%20guide%20listing",
    }


TICKETED_VENUE_DOMAINS = ("desplainestheatre.com", "metropolisarts.com", "harpercollege.edu")


def is_ticketed_show(event: dict) -> bool:
    """Item 529: a concert or show from a venue's own feed (the Des Plaines
    Theatre, Metropolis, Harper's performing-arts calendar), not a family
    event, unless it is itself a Santa or kids' event."""
    host = (urlparse(event.get("url") or "").hostname or "").lower()
    if not any(host == d or host.endswith("." + d) for d in TICKETED_VENUE_DOMAINS):
        return False
    return not (santa_reason(event) or "kid_friendly" in (event.get("tags") or []))


def chanukah_dates(year: int) -> tuple[date, date] | None:
    """ROADMAP.md item 533: the first and last day of Chanukah, by year (the
    first candle is lit the evening before the first day). Only years we have
    checked; None otherwise, so nothing is guessed."""
    return {2026: (date(2026, 12, 4), date(2026, 12, 12)), 2027: (date(2027, 12, 24), date(2028, 1, 1))}.get(year)


def chanukah_email_line(now: datetime) -> dict | None:
    """ROADMAP.md item 587: in an issue delivered in the week before Chanukah or
    during it, one line: when it begins, then the lightings we have (nightly
    and just-outside ones from config), else a promise to list them."""
    delivery = email_delivery_time(now).date()
    window = chanukah_dates(delivery.year)
    if not window or not (window[0] - timedelta(days=7) < delivery <= window[1]):
        return None
    begins = window[0]
    lightings = [m for m in select_menorah_lightings([], {}, delivery.year) if (_parse_promo_day(m.get("until")) or _parse_promo_day(m["date_iso"][:10])) >= delivery]
    head = (f"🕎 Chanukah begins {begins.strftime('%A')} at sundown ({begins.strftime('%b')} {begins.day}\u2013{window[1].day})"
            if delivery < begins else f"🕎 Chanukah through {window[1].strftime('%a %b')} {window[1].day}")
    if lightings:
        tail = " · ".join(f"{m['place'] or m['town']} {m['label'][0].lower() + m['label'][1:]}" for m in lightings[:2])
    else:
        tail = "we'll list town menorah lightings as they're posted"
    return {"text": f"{head}: {tail}", "url": SITE_BASE_URL + "holidays/?utm_source=email&utm_campaign=chanukah#menorah"}


def select_menorah_lightings(entries: list[dict], blocks_by_town: dict[str, list[dict]], year: int) -> list[dict]:
    """Public menorah lightings, Chanukah only: config/menorah_lightings.yaml
    entries (each from its organiser's page) plus events in a town's own feeds
    titled as a menorah or Chanukah lighting. Soonest first; one per title and day."""
    window = chanukah_dates(year)
    if not window:
        return []
    start, end = window[0] - timedelta(days=1), window[1]
    out, seen = [], set()
    cfg_path = CONFIG_DIR / "menorah_lightings.yaml"
    for raw in (load_yaml(cfg_path) if cfg_path.exists() else {}).get("lightings") or []:
        url = safe_http_url(raw.get("source_url"))
        try:
            when = datetime.fromisoformat(str(raw.get("date")))
        except ValueError:
            continue
        if not (url and not is_roundup_url(url) and raw.get("town") and start <= when.date() <= end):
            continue
        entry = {"town": str(raw["town"]), "title": str(raw.get("title") or "Menorah lighting"), "date_iso": when.isoformat(),
                 "place": str(raw.get("place") or ""), "url": url}
        until = _parse_promo_day(raw.get("until"))
        if until and until > when.date():  # item 542: nightly
            entry["nightly"] = f"Nightly, {when.strftime('%a %b')} {when.day} \u2013 {until.strftime('%a %b')} {until.day}"
            entry["until"] = until.isoformat()
        if raw.get("lat") is not None and raw.get("lon") is not None:
            near = nearest_town(float(raw["lat"]), float(raw["lon"]), TOWN_CENTRES) if TOWN_CENTRES else None
            if near is None or near[1] > NEARBY_MAX_MILES:  # item 542: just outside means within ten miles
                continue
            entry["outside"] = f"Just outside: {entry['town']}, \u2248 {round(near[1])} mi from {near[0]}"
        out.append(entry)
    for town, blocks in blocks_by_town.items():
        for b in blocks:
            for e in b.get("events", []):
                if not MENORAH_TITLE.search(e.get("title") or "") or e.get("event_status"):
                    continue
                try:
                    day = datetime.fromisoformat(e.get("date_iso") or "").date()
                except ValueError:
                    continue
                if start <= day <= end and e.get("url"):
                    out.append({"town": town, "title": display_title(e["title"]), "date_iso": e["date_iso"], "place": e.get("venue") or "", "url": e["url"],
                                "google_calendar_url": e.get("google_calendar_url")})
    uniq = []
    for m in sorted(out, key=lambda m: m["date_iso"]):
        key = (m["town"], m["date_iso"][:10])
        if key not in seen:
            seen.add(key)
            m["label"] = m.get("nightly") or (event_date_label(m["date_iso"]) + (f", {event_time_label(m['date_iso'])}" if event_time_label(m["date_iso"]) else ""))
            uniq.append(m)
    return uniq


def render_holidays_page(
    entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None,
    contact_email: str | None = None, outside: list[dict] | None = None, launch: bool = False,
    lights: list[dict] | None = None,
    menorahs: list[dict] | None = None,
    shop_small: dict | None = None,
    skate: dict | None = None,
) -> str:
    """The cross-town /holidays/ page (ROADMAP.md item 274): tree lightings
    town by town (a confirmed date with its source, or an honest "not posted
    yet"), then each town's holiday events from its own feeds."""
    env = get_template_env()
    template = env.get_template("holidays.html.j2")
    # ROADMAP.md item 294: each town keeps its email colour, events get emoji.
    entries = [{**e, "color": EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]} for i, e in enumerate(entries)]
    entries = [{**e, "events": [{**ev, "emoji": email_event_emoji(ev)} for ev in e.get("events") or []]} for e in entries]
    today = now.astimezone(LOCAL_TZ).date()
    # Item 556: a lighting that has happened reads "Lit Sun, Nov 22", without a calendar link.
    entries = [{**e, "tree": {**e["tree"], "past": True}} if (e.get("tree") or {}).get("date_iso") and _parse_promo_day(e["tree"]["date_iso"]) and _parse_promo_day(e["tree"]["date_iso"]) < today else e for e in entries]
    # ROADMAP.md item 529: family events first; a venue's ticketed shows in their own group.
    entries = [{**e, "events": [ev for ev in e["events"] if not is_ticketed_show(ev)], "shows": [ev for ev in e["events"] if is_ticketed_show(ev)]} for e in entries]
    return template.render(
        entries=entries,
        on_sale=load_on_sale(now),  # item 474
        outside=outside or [],  # item 475
        year=now.year,
        listing_offer=build_holiday_listing_offer(now, contact_email, launch),
        santa_listing=santa_listing_offer(contact_email),  # item 501
        lights=lights or [],  # item 527
        menorahs=menorahs or [],  # item 533
        shop_small=shop_small,  # item 543
        skate=skate,  # item 547
        chanukah=(lambda w: f"{w[0].strftime('%b')} {w[0].day}–{w[1].day}" if w and w[0].month == w[1].month else None)(chanukah_dates(now.year)),
        town_names=_join_names([e["region_name"] for e in entries]),
        any_events=any(e.get("events") or e.get("shows") for e in entries),
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL,
        canonical_url=SITE_BASE_URL + "holidays/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        analytics=analytics,
        og_image_url=SITE_BASE_URL + "og/holidays.png",
        og_title=short_og_title("Tree lightings near you", len(entries), now.year),
    )


# ROADMAP.md item 258: the per-town /holiday/ page, live November 1 - December 31
# (or earlier once a paid listing exists, so an early-bird buyer can see
# what they bought). Paid listings are labelled; the "Holiday events"
# half is free and comes from the town's own feeds.
HOLIDAY_TITLE = re.compile(
    r"\b(tree[- ]lighting|christmas|holiday|santa|menorah|hanukkah|chanukah|kris kringle|"
    r"winter wonderland|reindeer|small business saturday|cookie walk|gingerbread|snow ?flake|"
    r"frostival|santa splash|christkindlmarket|lights around|"
    r"craft fair|holiday market|makers[\u2019' ]*s? market|bazaar|vendor fair|holiday boutique)\b",
    re.IGNORECASE,
)
HOLIDAY_EVENTS_CAP = 30


def holiday_answer_box(town: str, tree: dict | None, menorahs: list[dict], santa_count: int, lights: list[dict], today: date | None = None) -> list[dict]:
    """ROADMAP.md item 604: four lines answering "Christmas & Hanukkah events
    in <town>" from data the build already has, each with its stated fallback."""
    lines = []
    if tree and tree.get("label"):
        past = today and tree.get("date_iso") and tree["date_iso"][:10] < today.isoformat()
        lines.append({"label": "Tree lighting", "text": ("held " if past else "") + tree["label"], "url": tree.get("url")})
    else:
        lines.append({"label": "Tree lighting", "text": "date not posted yet", "url": (tree or {}).get("url")})
    own = [m for m in menorahs if m.get("town") == town and not m.get("outside")]
    near = [m for m in menorahs if m.get("outside")]
    if own:
        m = own[0]
        lines.append({"label": "Menorah lighting", "text": ", ".join(x for x in (m.get("label"), m.get("place")) if x), "url": m.get("url")})
    elif near:
        m = near[0]
        lines.append({"label": "Menorah lighting", "text": f"not posted yet; nearby: {m.get('place') or m['town']} {(m.get('label') or '').replace('Nightly, ', 'nightly, ')}".strip(), "url": m.get("url")})
    else:
        lines.append({"label": "Menorah lighting", "text": "not posted yet", "url": SITE_BASE_URL + "holidays/#menorah"})
    lines.append({"label": "Santa", "text": f"{santa_count} visit{'' if santa_count == 1 else 's'} in {town} listed" if santa_count else "no visits posted yet in town; see nearby",
                  "url": SITE_BASE_URL + "santa/"})
    centre = next((t for t in TOWN_CENTRES if t.get("name") == town and t.get("lat") is not None), None)

    def miles(d: dict) -> float | None:  # item 607: from this page's own town
        return _haversine_miles(d["lat"], d["lon"], centre["lat"], centre["lon"]) if centre and d.get("lat") is not None else None

    def where(d: dict) -> str:
        m = miles(d)
        return f" (≈ {round(m)} mi)" if m is not None else (f" ({d['distance']})" if d.get("distance") else "")
    own = [d for d in lights if d.get("town") == town]
    others = sorted((d for d in lights if d.get("town") != town), key=lambda d: miles(d) if miles(d) is not None else 99)
    ordered = own + others
    if ordered:
        lines.append({"label": "Holiday lights", "text": "; ".join(f"{d['name']}{where(d)}" for d in ordered[:2]),
                      "url": SITE_BASE_URL + "holidays/#lights"})
    else:
        lines.append({"label": "Holiday lights", "text": "none listed yet", "url": SITE_BASE_URL + "holidays/"})
    return lines


def is_holiday_season(now: datetime) -> bool:
    return now.month in (11, 12)


def format_holiday_listing(entry: dict) -> dict:
    """One holiday-page listing card from a `holiday_listings:` entry. The
    /sponsor/ page's "Example" card is built by this same function, so the
    preview cannot drift from the product (ROADMAP.md items 258 and 352)."""
    parts = [p for p in (entry.get("category"), entry.get("address")) if p]
    detail = "Local business listing" + (" · " + " · ".join(str(p) for p in parts) if parts else "")
    if entry.get("line"):
        detail += f" — {str(entry['line']).strip()}"
    return {"title": str(entry.get("name") or "").strip(), "detail": detail, "url": str(entry.get("url") or "").strip(), "date": None, "tags": [], "tag_badges": [], "ics_href": None}


def build_holiday_listings(sponsors_cfg: dict, region_id: str, local_today: date) -> list[dict]:
    """Paid "Local business listing" cards for a region's /holiday/ page, from
    `holiday_listings:` in config/sponsors.yaml (ROADMAP.md item 258). An entry
    needs `name` and `url`; optional `line`, `address`, `category`, and `until`
    (the last day it runs; default December 31). Expired entries drop off."""
    entries = sponsors_cfg.get("regions", {}).get(region_id, {}).get("holiday_listings") or []
    listings = []
    for entry in entries:
        name, url = str(entry.get("name") or "").strip(), str(entry.get("url") or "").strip()
        if not name or not url:
            continue
        until = _parse_promo_day(entry.get("until"))
        # No `until`: runs through December 31, and never shows January
        # through September, so last year's entry cannot reappear.
        if until is None and local_today.month < 10:
            continue
        if until is not None and until < local_today:
            continue
        listings.append(format_holiday_listing(entry))
    return listings


def select_holiday_events(blocks: list[dict], local_today: date) -> list[dict]:
    """A town's dated holiday events from today through December 31, soonest
    first. Title match only, like select_halloween_events."""
    start = max(local_today, date(local_today.year, 11, 1))
    end = date(local_today.year, 12, 31)
    picked = []
    for block in blocks:
        for event in block.get("events", []):
            if not (event.get("title") and event.get("url") and event.get("date_iso")):
                continue
            try:
                day = datetime.fromisoformat(event["date_iso"]).date()
            except ValueError:
                continue
            if start <= day <= end and HOLIDAY_TITLE.search(event["title"]):
                picked.append(dict(event))
    picked.sort(key=lambda e: e["date_iso"])
    return picked[:HOLIDAY_EVENTS_CAP]


# ROADMAP.md item 379: the cross-town /santa/ page. Title match only, like
# the holiday selection; the window is Nov 1 - Dec 24 of the season's year.
SANTA_TITLE = re.compile(r"\b(santa(?:['\u2019]s)?|kris kringle)\b", re.IGNORECASE)
# ROADMAP.md item 472: most park-district holiday events have a brand name and
# name Santa only in the description.
SANTA_DESCRIPTION = re.compile(
    r"\b(?:visits?|photos?|pictures?|breakfast|lunch|brunch|cookies|story ?time|storytime) with (?:santa|mrs\.? claus)\b|"
    r"\bmeet (?:santa|mrs\.? claus)\b|\bsanta(?:['\u2019]s)? (?:arrival|visit)\b|\bsanta (?:arrives|will be)\b|\bmrs\.? claus\b|"
    r"\b(?:and|with) santa\b|\bsanta and\b",  # item 498: "Join Mayor Schwantz and Santa"
    re.IGNORECASE,
)
SANTA_BRANDS = re.compile(r"\b(?:frostival|lollipop lane|winter wonderland|holly days|santa splash)\b", re.IGNORECASE)
NOT_SANTA = re.compile(r"\bsanta (?:fe|paws|cruz|clara|barbara|monica|ana|rosa)\b", re.IGNORECASE)


def santa_reason(event: dict, tree_names: list[str] | tuple = ()) -> str | None:
    """Why an event belongs on /santa/: None when it doesn't. A title naming
    Santa needs no extra line; a match from the description or a holiday brand
    shows "Santa visits" on the card. A tree lighting (or the town's own name
    for it, `tree_lighting.match`) whose description names Santa anywhere is
    "Santa at the tree lighting" (item 498)."""
    title, detail = event.get("title") or "", event.get("detail_long") or event.get("detail") or ""
    if NOT_SANTA.search(title):  # Santa Fe Trail, Santa Paws (dogs only), place names
        return None
    detail = NOT_SANTA.sub("", detail)
    if SANTA_TITLE.search(title):
        return "title"
    names_santa = re.search(r"\bsanta\b", detail, re.IGNORECASE)
    is_tree = TREE_LIGHTING_TITLE.search(title) or any(str(n).lower() in title.lower() for n in tree_names)
    if is_tree and names_santa:
        return "Santa at the tree lighting"
    if SANTA_DESCRIPTION.search(detail):
        return "Santa visits"
    if SANTA_BRANDS.search(title) and names_santa:
        return "Santa visits"
    return None
_SOLD_OUT = re.compile(r"\bsold[- ]out\b", re.IGNORECASE)
# ROADMAP.md item 503: a ticketed Santa event, worth acting on before it sells out.
_TICKETED = re.compile(r"\bregistration (?:is )?required\b|\bregister (?:in advance|online|now)\b|\btickets?\b|\bspace is limited\b|\blimited (?:space|spots|seating|capacity)\b|\breservations? required\b", re.IGNORECASE)
TICKETED_CHIP_DAYS = 30


def santa_season_year(today: date) -> int:
    """The year the page is about: this year until Dec 24, next year after."""
    return today.year if today <= date(today.year, 12, 24) else today.year + 1


def santa_in_season(today: date) -> bool:
    return date(today.year, 11, 1) <= today <= date(today.year, 12, 24)


def load_seasonal_candidates(path: Path | None = None) -> list[dict]:
    path = path or CONFIG_DIR / "seasonal_candidates.yaml"
    return [c for c in ((load_yaml(path) if path.exists() else {}).get("candidates") or []) if isinstance(c, dict)]


def confirmed_candidate_events(candidates: list[dict], region_id: str, category: str, today: date) -> list[dict]:
    """ROADMAP.md item 535: a candidate becomes a listing only when `confirmed`
    names a date (today or later, this season), a place and the organiser's own
    link: never a roundup's. Returns event dicts for one town and category."""
    out = []
    for c in candidates:
        conf = c.get("confirmed") or {}
        if c.get("town") != region_id or c.get("category") != category or not isinstance(conf, dict):
            continue
        day, url = _parse_promo_day(conf.get("date")), safe_http_url(conf.get("url"))
        if not (day and url and conf.get("place")) or is_roundup_url(url) or day < today or day.year != today.year:
            continue
        out.append({"title": str(c["name"]), "url": url, "date_iso": day.isoformat(), "date": day.strftime("%a, %b ") + str(day.day),
                    "detail": f"{conf.get('time') or ''} {conf['place']}".strip(), "source": str(c.get("organiser") or ""),
                    "confirmed_via": conf.get("confirmed_via") or "probe"})
    return out


def select_santa_events(blocks: list[dict], today: date, tree_names: list[str] | tuple = ()) -> list[dict]:
    """A town's dated Santa events from today through Dec 24 of the season's
    year (never before Nov 1), soonest first."""
    year = santa_season_year(today)
    start, end = max(today, date(year, 11, 1)), date(year, 12, 24)
    picked, seen = [], set()
    for block in blocks:
        for event in block.get("events", []):
            if not (event.get("title") and event.get("url") and event.get("date_iso")) or event.get("attendable") is False:
                continue
            try:
                day = datetime.fromisoformat(event["date_iso"]).date()
            except ValueError:
                continue
            key = (event["title"].strip().lower(), event["date_iso"])
            reason = santa_reason(event, tree_names) if start <= day <= end and key not in seen else None
            if reason:
                seen.add(key)
                picked.append(dict(event, santa_reason=None if reason == "title" else reason))
    picked.sort(key=lambda e: e["date_iso"])
    return picked


def is_leaf_pickup_season(now: datetime) -> bool:
    """ROADMAP.md item 323: Oct 15 - Dec 15, the only time the page is linked,
    in the sitemap and indexable."""
    today = now.astimezone(LOCAL_TZ).date()
    return date(today.year, 10, 15) <= today <= date(today.year, 12, 15)


def prepare_leaf_pickup(region_cfg: dict) -> dict | None:
    block = region_cfg.get("leaf_pickup")
    if not isinstance(block, dict) or not block.get("url"):
        return None
    return {"url": safe_http_url(block["url"]), "summary": str(block.get("summary") or "").strip() or None, "note": str(block.get("note") or "").strip() or None}


def render_leaf_pickup_page(entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None) -> str:
    """The /leaf-pickup/ page: one sourced line per town, never a guessed date."""
    in_season = is_leaf_pickup_season(now)
    towns = [dict(e, color=EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]) for i, e in enumerate(entries)]
    names = _join_names([e["name"] for e in entries])
    return get_template_env().get_template("leaf_pickup.html.j2").render(
        page_title=f"Leaf Pickup {now.year}: {names} | Within Ten",
        description=f"Leaf pickup in {names}: what each village says about dates and rules, linked to the village's own page.",
        heading=f"Leaf pickup {now.year}",
        subheading=f"What {names} say about fall leaf collection, each linked to the village's own page.",
        towns=towns, in_season=in_season,
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL, canonical_url=SITE_BASE_URL + "leaf-pickup/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"), analytics=analytics, og_image_url=SITE_BASE_URL + "og/leaf-pickup.png",
        og_title=short_og_title("Leaf pickup", len(entries), now.year),
    )


def santa_look_links(region_cfg: dict) -> list[dict]:
    """ROADMAP.md item 389: where to look for Santa events meanwhile, from
    the town's own `evergreen:` links (its park district and village)."""
    out = []
    for e in region_cfg.get("evergreen") or []:
        title = str(e.get("title") or "")
        if e.get("url") and re.search(r"park district|^village of|^city of", title, re.IGNORECASE):
            out.append({"title": title, "url": e["url"]})
    return out[:2]


# ROADMAP.md item 478: aggregator and roundup sites are never a source; an
# organiser's own page (or, labelled, a news report) is.
ROUNDUP_DOMAINS = ("mykidlist.com", "patch.com", "dailyherald.com", "allevents.in", "eventbrite.com", "timeout.com", "macaronikid.com", "chicagoparent.com", "bringfido", "racemob.com", "runguides.com", "findtherun.com")
JUST_OUTSIDE_MAX_MILES = 10


def is_roundup_url(url: str | None) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return any(host == d or host.endswith("." + d) or d in host for d in ROUNDUP_DOMAINS)


TOWN_CENTRES: list[dict] = []  # item 520
# ROADMAP.md item 530: the official calendars (village, city, library, park district, school district,
# forest preserve) that answered this build, by region id, for the "Compiled from" line and isBasedOn.
ANSWERED_SOURCES: dict[str, list[dict]] = {}
OFFICIAL_SOURCE = re.compile(r"\b(?:village|city|town) of\b|librar|park district|school district|\bccsd\b|\bd\d{2,3}\b|district \d+|forest preserve", re.IGNORECASE)


def add_compilation_note(html: str, region_ids: list[str], page_url: str, now: datetime, answered: dict[str, list[dict]] | None = None) -> str:
    """Item 530: a visible "Compiled from N official calendars …, checked <time>"
    line before </main>, and a CollectionPage JSON-LD with isBasedOn listing
    each official source that answered this build. Nothing when none did."""
    answered = ANSWERED_SOURCES if answered is None else answered
    seen, sources = set(), []
    for rid in region_ids:
        for src in answered.get(rid, []):
            if src["url"] and src["url"] not in seen:
                seen.add(src["url"])
                sources.append(src)
    if not sources or "</main>" not in html:
        return html
    local = now.astimezone(LOCAL_TZ)
    checked = f"{local.strftime('%a')} {local.strftime('%-I:%M %p').lower()}"
    n = len(sources)
    line = (f'<p class="note compiled">Compiled from {n} official calendar{"s" if n != 1 else ""} '
            f'(the villages, libraries and park districts of {"this town" if len(region_ids) == 1 else "these towns"}), checked {checked}.</p>')
    ld = {"@context": "https://schema.org", "@type": "CollectionPage", "url": page_url,
          "dateModified": now.isoformat(timespec="seconds"),
          "publisher": {"@type": "Organization", "name": "Within Ten", "url": SITE_BASE_URL},
          "isBasedOn": [{"@type": "WebPage", "name": s["name"], "url": s["url"]} for s in sources]}
    script = '<script type="application/ld+json">' + json_for_script(ld) + "</script>"
    return html.replace("</main>", line + "\n" + script + "\n</main>", 1)


REGIONAL_MAX_MILES = 8  # item 521: regional venues; "Just outside" keeps 10
REGIONAL_SHARE = 0.15  # item 521: a regional source's share of a town's cards
REGIONAL_NOT_FAMILY = re.compile(r"\byoga\b|forest therapy|mood booster|\bwellness\b|meditat|adults? only|\b(?:18|21)\+|volunteer workday|stewardship workday|\bworkday\b", re.IGNORECASE)


def _collapse_regional_repeats(items: list[dict]) -> list[dict]:
    """Item 521: the same title at the same venue on several dates is one card,
    its soonest date, with the other dates in the detail."""
    groups: dict[tuple, list[dict]] = {}
    for item in items:
        groups.setdefault((_norm_title(item.get("title") or ""), (item.get("venue_name") or "").lower()), []).append(item)
    out = []
    for group in groups.values():
        group.sort(key=lambda i: i.get("date") or "")
        first = dict(group[0])
        if len(group) > 1:
            later = []
            for i in group[1:]:
                try:
                    d = datetime.strptime(str(i.get("date"))[:8], "%Y%m%d")
                    later.append(f"{d.strftime('%a %b')} {d.day}")
                except ValueError:
                    continue
            shown = ", ".join(dict.fromkeys(later[:3]))
            more = len(later) - 3
            first["detail"] = (first.get("detail") or "") + f" Also {shown}" + (f" and {more} more date{'s' if more != 1 else ''}" if more > 0 else "") + "."
            first["series_count"] = len(group)
        out.append(first)
    out.sort(key=lambda i: i.get("date") or "")
    return out


def cap_regional_events(blocks: list[dict], share: float = REGIONAL_SHARE) -> list[dict]:
    """Item 521: regional events take at most `share` of a town's cards (at least
    two), the most family-relevant first; the town's own sources are untouched."""
    own = sum(len(b.get("events") or []) for b in blocks if not b.get("regional"))
    cap = max(2, int(share * own / (1 - share)))
    out = []
    for b in blocks:
        if b.get("regional") and len(b.get("events") or []) > cap:
            keep = sorted(b["events"], key=lambda e: (-family_relevance(e), e.get("date_iso") or "9999"))[:cap]
            ids = {id(e) for e in keep}
            logger.info("Regional source %s: %d events capped to %d (own sources: %d)", b.get("section"), len(b["events"]), cap, own)
            b = dict(b, events=[e for e in b["events"] if id(e) in ids])
        out.append(b)
    return out


def keep_nearest_town(items: list[dict], region_name: str, towns: list[dict], max_miles: float = REGIONAL_MAX_MILES) -> list[dict]:
    """ROADMAP.md item 520: a regional source's events go only to the nearest
    town (within `max_miles`), so nothing appears in two towns, and each says
    where it is: "Crabtree Nature Center (Barrington Hills) · ≈ 4 mi from
    Palatine". An item without coordinates is dropped, never guessed."""
    kept = []
    for item in items:
        if item.get("lat") is None or item.get("lon") is None:
            continue
        if REGIONAL_NOT_FAMILY.search(f"{item.get('title') or ''} {(item.get('detail') or '')[:160]}"):  # item 521
            continue
        near = nearest_town(float(item["lat"]), float(item["lon"]), towns)
        if not near or near[0] != region_name or near[1] > max_miles:
            continue
        place = item.get("venue_name") or ""
        if item.get("venue_city") and item["venue_city"].lower() not in place.lower():
            place = f"{place} ({item['venue_city']})" if place else item["venue_city"]
        where = f"{place} · ≈ {round(near[1])} mi from {region_name}" if place else f"≈ {round(near[1])} mi from {region_name}"
        kept.append(dict(item, detail=f"{where}. {item.get('detail') or ''}".strip(), distance_note=where))
    return _collapse_regional_repeats(kept)


# Item 646: the rotating venues are libraries; "at Some Library" that the table
# lacks is held back. Other wording (its own shop, "at home") isn't a venue claim.
_UNKNOWN_VENUE = re.compile(r"\b(?:at|@)\s+(?:the\s+)?((?:[A-Z][\w.'&-]*\s+){1,5}Library)\b")


def load_multi_location_venues(path: Path | None = None) -> list[dict]:
    """ROADMAP.md item 646: config/venues.yaml's rows, each with its names
    (name plus aliases), longest first so "Gail Borden Public Library" wins
    over "Gail Borden"."""
    path = path or CONFIG_DIR / "venues.yaml"
    rows = []
    for raw in ((load_yaml(path) if path.exists() else {}) or {}).get("venues") or []:
        name, town = str(raw.get("name") or "").strip(), str(raw.get("town") or "").strip()
        if not (name and town):
            continue
        names = sorted({name, *[str(a).strip() for a in raw.get("aliases") or [] if str(a).strip()]}, key=len, reverse=True)
        row = {"name": name, "town": town, "names": names}
        if raw.get("lat") is not None and raw.get("lon") is not None:
            row["lat"], row["lon"] = float(raw["lat"]), float(raw["lon"])
        rows.append(row)
    return rows


def find_multi_location_venue(item: dict, venues: list[dict]) -> tuple[dict | None, str | None]:
    """The venue-table row named in an event's title or description, or
    (None, text) when a venue is named ("at Something Library") that the
    table lacks, or (None, None) when none is named at all."""
    text = f"{item.get('title') or ''} {item.get('venue_name') or ''} {item.get('detail') or ''}"
    best = None
    for row in venues:
        for n in row["names"]:
            m = re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", text, re.IGNORECASE)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), row)
            if m:
                break
    if best:
        return best[1], None
    m = _UNKNOWN_VENUE.search(text)
    return None, (m.group(1).strip() if m else None)


def keep_nearby_venues(items: list[dict], source_name: str, covered_towns: list[str], towns: list[dict],
                       venues: list[dict] | None = None, max_miles: float | None = None) -> list[dict]:
    """ROADMAP.md item 646: a multi-location source (one organiser, events at
    libraries across the region) keeps an event only when its named venue is
    in a covered town, or within `max_miles` of one by the venue's own
    coordinates (item 458), with the distance noted. A venue in no covered
    town and without coordinates, or one the table doesn't know, is logged
    and dropped. An event naming no venue stays: it is at the organiser's own
    place."""
    venues = load_multi_location_venues() if venues is None else venues
    max_miles = NEARBY_MAX_MILES if max_miles is None else max_miles
    covered = {t.lower() for t in covered_towns}
    kept = []
    for item in items:
        row, unknown = find_multi_location_venue(item, venues)
        if row is None:
            if unknown:
                logger.info("Multi-location source %s: unknown venue %r for %r; left out until added to config/venues.yaml",
                            source_name, unknown, item.get("title"))
                continue
            kept.append(item)
            continue
        if row["town"].lower() in covered:
            kept.append(item)
            continue
        near = nearest_town(row["lat"], row["lon"], towns) if "lat" in row and towns else None
        if near and near[1] <= max_miles:
            where = f"{row['name']} ({row['town']}) \u00b7 \u2248 {round(near[1])} mi from {near[0]}"
            kept.append(dict(item, detail=f"{where}. {item.get('detail') or ''}".strip(), distance_note=where))
            continue
        logger.info("Multi-location source %s: dropped %r at %s (%s), outside the area", source_name, item.get("title"), row["name"], row["town"])
    return kept


SHARE_PICKS = 5  # ROADMAP.md item 582


def select_share_picks(own: list[dict], nearby: list[dict], limit: int = SHARE_PICKS) -> list[dict]:
    """The town's own pick-worthy weekend events, family score first, then
    the nearby fill (item 581) to reach `limit`."""
    mine = [e for e in own if e.get("attendable", True) and not e.get("online") and not e.get("registration_notice") and not e.get("merged_away") and not e.get("event_status") and is_pick_worthy(e)]
    mine.sort(key=lambda e: (-family_relevance(e), e.get("date_iso") or ""))
    picks = mine[:limit]
    titles = {(e.get("title") or "").lower() for e in picks}
    for e in nearby:
        if len(picks) >= limit:
            break
        if (e.get("title") or "").lower() not in titles and not (e.get("sold_out") or _SOLD_OUT.search(f"{e.get('title') or ''} {e.get('detail') or ''}")):  # item 618
            picks.append(e)
    picks.sort(key=lambda e: e.get("date_iso") or "")
    return picks


def _share_link(url: str | None, region_id: str = "", anchor: str = "") -> str:
    """Item 588: always one of our own pages (never another site's URL with our
    tags), with the share UTMs and the sharing town as utm_content."""
    url = url or SITE_BASE_URL
    tags = "utm_source=share&utm_medium=newsletter" + (f"&utm_content={region_id}" if region_id else "")
    return url + ("&" if "?" in url else "?") + tags + (f"#{anchor}" if anchor else "")


def build_share_block(town: str, region_id: str, picks: list[dict], weekend_date_range: str) -> tuple[str, str]:
    """Item 582: (html, text) for one town's credited block."""
    page = _share_link(SITE_BASE_URL + region_id + "/", region_id)
    credit = f"From Within Ten, local events from the official calendars: withintenmiles.com/{region_id}/"
    quiet = sum(1 for e in picks if e.get("nearby_town")) * 2 > len(picks)  # item 588: say so when most picks are nearby
    heading = f"Quiet in {town} this weekend; here's what's on within ten miles" if quiet else f"This weekend in {town}"
    lines = [f"{heading} ({weekend_date_range}):", ""]
    items = []
    for e in picks:
        when = event_date_label(e.get("date_iso")) or e.get("date") or ""
        clock = event_time_label(e.get("date_iso"))
        where = f" ({e['nearby_town']})" if e.get("nearby_town") else ""
        label = f"{when}{', ' + clock if clock else ''}"
        lines.append(f"- {display_title(e['title'])}{where}, {label}")
        card = _share_link(e.get("nearby_url") or SITE_BASE_URL + region_id + "/", region_id, e.get("anchor_id") or event_anchor_id(e))  # item 588: our own card
        items.append(f'<li><a href="{escape(card)}">{escape(display_title(e["title"]))}</a>{escape(where)}, {escape(label)}</li>')
    if not picks:
        lines.append("A quiet weekend on the official calendars; see the full guide for what's coming up.")
    lines += ["", credit]
    html = (f"<p><strong>{escape(heading)}</strong> ({escape(weekend_date_range)})</p>\n<ul>\n" + "\n".join(items) + "\n</ul>\n"
            f'<p><small>From <a href="{escape(page)}">Within Ten</a>, local events from the official calendars: <a href="{escape(page)}">withintenmiles.com/{escape(region_id)}/</a></small></p>')
    return html, "\n".join(lines)


NEARBY_FILL_BELOW = 3  # ROADMAP.md item 581
NEARBY_FILL_MAX = 6
NEARBY_MAX_MILES = 10.0
NEARBY_PER_TOWN = 3  # item 585


def town_hub_entries(region_cfg: dict, days: set, own_events: list[dict], lights: list[dict], candidates: list[dict]) -> list[dict]:
    """ROADMAP.md item 584: a quiet town's own dated entries from the hubs, ahead
    of the nearby cards: its downtown's Small Business Saturday (item 543), a
    light display in the town open those days (item 527), and confirmed Santa
    visits (item 535). Only what config already holds from first-party pages;
    nothing already in the town's own events."""
    if not days:
        return []
    region = region_cfg.get("region") or {}
    first, last = min(days), max(days)
    seen = {(e.get("title") or "").strip().lower() for e in own_events} | {e.get("url") for e in own_events if e.get("url")}
    out = []

    def add(entry: dict) -> None:
        if entry["title"].strip().lower() in seen or (entry.get("date_iso") and entry["url"] in seen):
            return
        seen.add(entry["title"].strip().lower())
        out.append(dict(entry, hub_entry=True, attendable=True, tags=entry.get("tags") or [],
                        anchor_id="hub-" + re.sub(r"[^a-z0-9]+", "-", entry["title"].lower()).strip("-")))

    downtown = region_cfg.get("downtown") or {}
    own = downtown.get("shop_small") or {}
    sbs = _parse_promo_day(own.get("date"))
    url = safe_http_url(downtown.get("url"))
    if sbs and sbs in days and own.get("title") and downtown.get("name") and url and sbs == small_business_saturday(sbs.year):
        add({"title": f"{own['title']} with {downtown['name']}", "url": url, "date_iso": sbs.isoformat(),
             "date": sbs.strftime("%a, %b ") + str(sbs.day), "detail": f"Shop the downtown's own businesses; see {downtown['name']}'s page."})
    for d in lights:
        if d.get("town") != region.get("name"):
            continue
        start, until = _parse_promo_day(d.get("from")), _parse_promo_day(d.get("until"))
        if (start and start > last) or (until and until < first):
            continue
        add({"title": d["name"], "url": d["url"], "date": "Holiday lights, open this weekend",
             "detail": " ".join(x for x in (d.get("line"), d.get("where"), d.get("price")) if x)})
    for e in confirmed_candidate_events(candidates, region.get("id"), "santa", first):
        day = _parse_promo_day(e["date_iso"])
        if day in days:
            add(e)
    return out


def select_nearby_events(job: dict, sections: list[dict], limit: int = NEARBY_FILL_MAX) -> list[dict]:
    """Item 581: up to `limit` events from the other covered towns on the job's
    days (attendable, in person, not a registration notice), nearest town
    first, each carrying its town and distance."""
    if job.get("lat") is None or job.get("lon") is None:
        return []
    found = []
    for sec in sections:
        if sec["region_name"] == job["name"] or sec.get("region_lat") is None:
            continue
        miles = _haversine_miles(job["lat"], job["lon"], sec["region_lat"], sec["region_lon"])
        if miles > NEARBY_MAX_MILES:
            continue
        pool = sec.get("weekend_events") if job["slug"] == "this-weekend" else sec.get("upcoming_events")
        for e in pool or []:
            day = _event_day(e)
            if day not in job["days"] or not e.get("attendable", True) or e.get("online") or e.get("registration_notice") or e.get("event_status") or e.get("merged_away") or e.get("date_conflict"):
                continue
            evening_show = is_ticketed_show(e) and (_event_start(e) or datetime.min).hour >= 20  # item 585: fills spare slots only
            found.append((evening_show, -family_relevance(e), round(miles, 1), e.get("date_iso") or "", dict(e, nearby_town=sec["region_name"], nearby_miles=round(miles), nearby_url=sec.get("region_url"))))
    found.sort(key=lambda f: f[:4])
    seen, out, per_town = set(), [], {}
    for *_, e in found:
        key = (e.get("title") or "").strip().lower()
        if key in seen or per_town.get(e["nearby_town"], 0) >= NEARBY_PER_TOWN:
            continue
        seen.add(key)
        per_town[e["nearby_town"]] = per_town.get(e["nearby_town"], 0) + 1
        out.append(e)
    return out[:limit]


def _event_start(e: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(e.get("date_iso") or "")
    except ValueError:
        return None


def nearest_town(lat: float, lon: float, towns: list[dict]) -> tuple[str, float] | None:
    """Item 479: the nearest of the covered towns' centres and its distance in miles."""
    best = None
    for t in towns:
        if t.get("lat") is None or t.get("lon") is None:
            continue
        miles = _haversine_miles(lat, lon, t["lat"], t["lon"])
        if best is None or miles < best[1]:
            best = (t["name"], miles)
    return best


LIGHTS_SEASON = ((11, 27), (1, 3))  # ROADMAP.md item 527


def lights_in_season(today: date) -> bool:
    return (today.month == 11 and today.day >= 27) or today.month == 12 or (today.month == 1 and today.day <= 3)


def load_winter_reading(today: date, path: Path | None = None) -> list[dict]:
    """ROADMAP.md item 548: library winter reading challenges from
    config/winter_reading.yaml that are running today. An entry needs a town,
    library, its own line and link, and both dates; it is shown from `starts`
    to `ends` only, never from a past season's dates."""
    cfg = load_yaml(path or CONFIG_DIR / "winter_reading.yaml") if (path or CONFIG_DIR / "winter_reading.yaml").exists() else {}
    out = []
    for c in cfg.get("challenges") or []:
        starts, ends = _parse_promo_day(c.get("starts")), _parse_promo_day(c.get("ends"))
        url = safe_http_url(c.get("url"))
        if not (c.get("town") and c.get("library") and c.get("line") and url and starts and ends) or is_roundup_url(url):
            continue
        if starts <= today <= ends:
            span = f"{starts.strftime('%b')} {starts.day} \u2013 {ends.strftime('%b')} {ends.day}"
            out.append({"town": str(c["town"]), "library": str(c["library"]), "url": url, "span": span,
                        "prize_sponsor": c.get("prize_sponsor") or None,
                        "text": f"\U0001F4DA Winter Reading at {c['library']}: {str(c['line']).strip()}, {span}"})
    return out


def winter_reading_evergreen(entries: list[dict], region_id: str) -> list[dict]:
    """Item 548: a town's running challenge as an evergreen card (so it also
    counts as a thin-weekend indoor idea)."""
    return [{"title": f"Winter Reading at {e['library']}", "detail": f"{e['text'].split(': ', 1)[1]}. Sign up on the library's page.",
             "url": e["url"], "tags": ["indoor", "free", "kid_friendly"], "tag_badges": [{"id": t, **tag_display(t)} for t in ("indoor", "free", "kid_friendly")]}
            for e in entries if e["town"] == region_id]


def build_winter_reading_email_line(entries: list[dict]) -> dict | None:
    if not entries:
        return None
    first = entries[0]
    more = f" (and {len(entries) - 1} more librar{'y' if len(entries) == 2 else 'ies'})" if len(entries) > 1 else ""
    return {"text": first["text"] + more, "url": first["url"]}


def load_light_displays(today: date, towns: list[dict] | None = None) -> list[dict]:
    """ROADMAP.md item 527: holiday light displays from config/light_displays.yaml,
    in season only (Nov 27 - Jan 3), each from an organiser's page (never a
    roundup), with a distance line for one outside the towns."""
    if not lights_in_season(today):
        return []
    path = CONFIG_DIR / "light_displays.yaml"
    cfg = load_yaml(path) if path.exists() else {}
    town_names = {t["name"] for t in towns or []}
    out = []
    for raw in cfg.get("displays") or []:
        url = safe_http_url(raw.get("source_url"))
        if not (raw.get("name") and raw.get("line") and url) or is_roundup_url(url):
            continue
        until = _parse_promo_day(raw.get("until"))
        if until and today > until:
            continue
        entry = {k: str(raw.get(k) or "").strip() for k in ("name", "town", "where", "line", "price", "from", "until")}
        entry.update(url=url, ticketed=bool(raw.get("ticketed")), distance=None)
        if not str(raw.get("price_confirmed_via") or "").strip():  # item 563: never an unconfirmed price
            entry["price"] = "Ticketed; see site for prices" if entry["ticketed"] else ""
        if entry["town"] not in town_names and raw.get("lat") is not None and towns:
            near = nearest_town(float(raw["lat"]), float(raw["lon"]), towns)
            if near:
                entry["distance"] = f"≈ {round(near[1])} mi from {near[0]}"
            entry["lat"], entry["lon"] = float(raw["lat"]), float(raw["lon"])  # item 607: for a page's own distance
        out.append(entry)
    return out


def build_lights_email_line(displays: list[dict], now: datetime) -> dict | None:
    """Item 527: one line in the issues from Dec 3 to Dec 24."""
    day = email_delivery_time(now).date()
    if not displays or not (date(day.year, 12, 3) <= day <= date(day.year, 12, 24)):
        return None
    parts = [f"{d['name']}" + (f", {d['town']}" if d.get("distance") else "") + (" (ticketed)" if d["ticketed"] else f" ({d['price'].lower()})" if d.get("price") else "") for d in displays]
    return {"text": "✨ Holiday lights: " + " · ".join(parts), "url": SITE_BASE_URL + "holidays/#lights"}


def load_just_outside(today: date, towns: list[dict] | None = None) -> list[dict]:
    """ROADMAP.md item 458: hand-sourced holiday events just outside the five towns,
    from config/just_outside.yaml. Needs a town, title, a date that has not passed
    and an http(s) source; soonest first."""
    path = CONFIG_DIR / "just_outside.yaml"
    cfg = load_yaml(path) if path.exists() else {}
    out = []
    for e in cfg.get("events") or []:
        day = _parse_promo_day(e.get("date"))
        url = safe_http_url(e.get("source_url"))
        until = _parse_promo_day(e.get("until"))  # item 654: a run of days, one entry
        until = until if until and day and until > day else None
        if not (str(e.get("town") or "").strip() and str(e.get("title") or "").strip() and url and day and (until or day) >= today):
            continue
        if is_roundup_url(url):  # item 478
            logger.warning("Just-outside entry %r refused: %s is a roundup site, not a first-party source", e.get("title"), url)
            continue
        distance = None
        if e.get("lat") is not None and e.get("lon") is not None and towns:
            near = nearest_town(float(e["lat"]), float(e["lon"]), towns)
            if near and near[1] > JUST_OUTSIDE_MAX_MILES:
                continue  # item 479: the section promises ten miles
            if near:
                distance = f"\u2248 {max(1, round(near[1]))} mi from {near[0]}"
        out.append({
            "town": str(e["town"]).strip(), "title": str(e["title"]).strip(), "date": day,
            "date_label": day.strftime("%a %b ") + str(day.day) + (f" \u2013 {until.strftime('%a %b')} {until.day}" if until else ""),
            "until": until, "short_name": str(e.get("short_name") or e["town"]).strip(),
            "time": str(e.get("time") or "").strip(), "venue": str(e.get("venue") or "").strip(), "source_url": url,
            "google_calendar_url": None if until else configured_event_calendar_url(str(e["title"]).strip(), day, e.get("time"), ", ".join(p for p in (str(e.get("venue") or "").strip(), str(e["town"]).strip()) if p), url, SITE_BASE_URL + "santa/"),
            "distance": distance,
            "source_label": str(e.get("source_label") or "").strip(),
            "give_note": str(e.get("give_note") or "").strip(),
        })
    out.sort(key=lambda e: e["date"])
    return out


def last_weekend_before_christmas(now: datetime, santa_line: dict | None, special_edition: bool = False) -> bool:
    """ROADMAP.md item 666: the regular issue delivered in the week before
    Dec 25 (Dec 17 - 24), when the information box carries the "Last chance
    for Santa" line (item 654). Never a moved special edition."""
    delivery = email_delivery_time(now).date()
    return (not special_edition and date(delivery.year, 12, 17) <= delivery <= date(delivery.year, 12, 24)
            and bool(santa_line) and "Last chance for Santa" in santa_line.get("text", ""))


def christmas_week_subject(count: int, lights_line: dict | None = None) -> str:
    """Item 666: "Last weekend before Christmas: Santa, lights & 23 things"."""
    things = f"{count} thing{'s' if count != 1 else ''}"
    return f"Last weekend before Christmas: Santa, lights & {things}" if lights_line else f"Last weekend before Christmas: Santa & {things}"


SANTA_EMAIL_WINDOW = ((11, 26), (12, 24))  # item 654: issues delivered Nov 26 - Dec 24


def build_santa_email_line(sections: list[dict], now: datetime, outside: list[dict] | None = None) -> dict | None:
    """ROADMAP.md item 654: the information box's Santa line in issues
    delivered Nov 26 - Dec 24. "🎅 Santa this weekend: 3 visits" counts the
    weekend's local Santa events (sold-out and cancelled ones aside); when
    none are left but a just-outside run is (Woodfield through Christmas Eve),
    "🎅 Last chance for Santa: Woodfield, through Thu Dec 24". Links /santa/."""
    delivery = email_delivery_time(now).date()
    (m1, d1), (m2, d2) = SANTA_EMAIL_WINDOW
    if not (date(delivery.year, m1, d1) <= delivery <= date(delivery.year, m2, d2)):
        return None
    _friday, _saturday, sunday = weekend_dates(delivery)
    visits = 0
    for sec in sections:
        for e in sec.get("weekend_events") or []:
            if e.get("attendable", True) and not e.get("event_status") and not e.get("online") and not e.get("run_end") and santa_reason(e):
                visits += 1
    outside = load_just_outside(delivery, TOWN_CENTRES) if outside is None else outside
    # A run counts from delivery day: the Wed Dec 23 issue still has Woodfield on Dec 23 - 24.
    runs = [o for o in outside if SANTA_TITLE.search(o.get("title") or "") and o["date"] <= sunday and (o.get("until") or o["date"]) >= delivery]
    url = SITE_BASE_URL + "santa/?utm_source=email&utm_campaign=santa"
    if visits:
        text = f"\U0001F385 Santa this weekend: {visits} visit{'s' if visits != 1 else ''}"
        if runs:
            last = runs[-1]
            end = last.get("until") or last["date"]
            text += f", plus {last['short_name']} through {end.strftime('%a %b')} {end.day}"
        return {"text": text, "url": url}
    if runs:
        last = max(runs, key=lambda o: o.get("until") or o["date"])
        end = last.get("until") or last["date"]
        return {"text": f"\U0001F385 Last chance for Santa: {last['short_name']}, through {end.strftime('%a %b')} {end.day}", "url": url}
    return None


# ROADMAP.md item 446: Noon Year's Eve and family New Year's Eve events, Dec 30 - Jan 1.
NYE_TITLE = re.compile(r"\b(?:noon year|new year['\u2019]?s eve|almost new year|not[- ]quite new year|countdown|balloon drop|"
                       r"new year['\u2019]?s? (?:party|dance|celebration|bash|jam))", re.IGNORECASE)  # item 668: AHML's "Not-Quite New Year's Dance Party"
NYE_ADULT = re.compile(r"\b(?:21\+|adults? only|ages 21|cocktail|champagne toast|bar crawl|open bar)\b", re.IGNORECASE)


def nye_season_year(today: date) -> int:
    """The New Year's Eve the page is about: this year's until Jan 1, then the next."""
    return today.year - 1 if (today.month, today.day) == (1, 1) else today.year


def nye_in_season(today: date) -> bool:
    """Dec 1 - Jan 1: linked, in the sitemap and indexable."""
    return (today.month == 12) or (today.month, today.day) == (1, 1)


def select_nye_events(blocks: list[dict], today: date) -> list[dict]:
    """A town's family New Year's Eve events dated Dec 30 - Jan 1 of the season,
    never past years', adults-only ones left out, soonest first."""
    year = nye_season_year(today)
    start, end = max(today, date(year, 12, 30)), date(year + 1, 1, 1)
    picked, seen = [], set()
    for block in blocks:
        for event in block.get("events", []):
            if not (event.get("title") and event.get("url") and event.get("date_iso")) or event.get("attendable") is False:
                continue
            try:
                day = datetime.fromisoformat(event["date_iso"]).date()
            except ValueError:
                continue
            key = (event["title"].strip().lower(), event["date_iso"])
            text = f"{event['title']} {event.get('detail') or ''}"
            if start <= day <= end and NYE_TITLE.search(event["title"]) and not NYE_ADULT.search(text) and key not in seen:
                seen.add(key)
                picked.append(dict(event))
    picked.sort(key=lambda e: e["date_iso"])
    return picked


def nye_candidate_events(region_id: str, today: date) -> list[dict]:
    """ROADMAP.md item 669: a confirmed `category: nye` seasonal candidate (the
    Mount Prospect Downtown Merchants' daytime party) as an event for the town's
    New Year's lists and the New Year's issue: only from the organiser's own
    2026 page, never a roundup (item 535)."""
    cands = load_seasonal_candidates()
    return [dict(e, attendable=True, tags=["kid_friendly"], detail=e.get("detail") or "")
            for cat in ("nye", "festival")  # item 788: a confirmed winter festival (Wheeling's Winterfest) joins the same lists
            for e in confirmed_candidate_events(cands, region_id, cat, today)]


SENSORY_WINDOW_DAYS = 30


def sensory_candidates(region_id: str, today: date) -> list[dict]:
    """ROADMAP.md item 627: a confirmed Santa candidate whose name says it's
    sensory-friendly ("Gentle Greeting with Santa") also belongs on
    /sensory-friendly/, the page built for the families it serves."""
    out = []
    for e in confirmed_candidate_events(load_seasonal_candidates(), region_id, "santa", today):
        if SENSORY_FRIENDLY.search(e["title"]):
            out.append(dict(e, tags=["sensory_friendly", "kid_friendly"]))
    return out


def select_sensory_events(blocks: list[dict], today: date) -> list[dict]:
    """ROADMAP.md item 502: a town's events tagged sensory_friendly in the next
    SENSORY_WINDOW_DAYS days, soonest first, one row per title and start."""
    end = today + timedelta(days=SENSORY_WINDOW_DAYS)
    picked, seen = [], set()
    for block in blocks:
        for event in block.get("events", []):
            if "sensory_friendly" not in (event.get("tags") or []) or not (event.get("title") and event.get("url") and event.get("date_iso")) or event.get("attendable") is False:
                continue
            try:
                day = datetime.fromisoformat(event["date_iso"]).date()
            except ValueError:
                continue
            key = (event["title"].strip().lower(), event["date_iso"])
            if today <= day <= end and key not in seen:
                seen.add(key)
                picked.append(dict(event))
    picked.sort(key=lambda e: e["date_iso"])
    return picked


def render_sensory_page(entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None) -> str:
    """The /sensory-friendly/ page (item 502). `entries` is [{region_name, region_url, events}]."""
    town_names = _join_names([e["region_name"] for e in entries])
    rows = []
    for i, entry in enumerate(entries):
        color = EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]
        for ev in entry.get("events") or []:
            rows.append({
                "title": display_title(ev["title"]), "town": entry["region_name"], "color": color, "date_iso": ev["date_iso"],
                "date_label": event_date_label(ev["date_iso"]), "time_label": event_time_label(ev["date_iso"]),
                "page_url": f"{entry['region_url']}#{ev.get('anchor_id') or event_anchor_id(ev)}", "google_calendar_url": ev.get("google_calendar_url"),
            })
    rows.sort(key=lambda r: r["date_iso"])
    return get_template_env().get_template("sensory_friendly.html.j2").render(
        page_title="Sensory-Friendly Events for Kids in the Northwest Suburbs | Within Ten",
        og_title="Sensory-friendly events for kids",
        description=f"Sensory-friendly storytimes, quiet hours and gentle Santa visits in {town_names}, for the next 30 days, each linked to the organiser's own listing.",
        heading="Sensory-friendly events for kids",
        subheading="Quieter, gentler sessions from the libraries, park districts and local businesses.",
        rows=rows, year=now.year, in_season=True,
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL, canonical_url=SITE_BASE_URL + "sensory-friendly/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"), analytics=analytics, og_image_url=SITE_BASE_URL + "og/default.png",
    )


def render_nye_page(entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None) -> str:
    """The /new-years-eve/ page (item 446). `entries` is [{region_name, region_url, events}]."""
    today = now.astimezone(LOCAL_TZ).date()
    year = nye_season_year(today)
    town_names = _join_names([e["region_name"] for e in entries])
    rows = []
    for i, entry in enumerate(entries):
        color = EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]
        for ev in entry.get("events") or []:
            rows.append({
                "title": display_title(ev["title"]), "town": entry["region_name"], "color": color, "date_iso": ev["date_iso"],
                "date_label": event_date_label(ev["date_iso"]), "time_label": event_time_label(ev["date_iso"]),
                "page_url": f"{entry['region_url']}#{ev.get('anchor_id') or event_anchor_id(ev)}", "google_calendar_url": ev.get("google_calendar_url"),
            })
    rows.sort(key=lambda r: r["date_iso"])
    return get_template_env().get_template("new_years_eve.html.j2").render(
        page_title=f"Noon Year's Eve {year} for Kids: {town_names} | Within Ten",
        og_title=short_og_title("Noon Year's Eve for kids", len(entries), year),
        description=f"Family Noon Year's Eve parties and New Year's Eve events in {town_names}, {year}: balloon drops and countdowns at noon, each linked to the town's own listing.",
        heading=f"Noon Year's Eve {year}",
        subheading=f"Balloon drops and countdowns at noon for kids in {town_names}, each linked to the listing it came from.",
        rows=rows, year=year, in_season=nye_in_season(today),
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL, canonical_url=SITE_BASE_URL + "new-years-eve/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"), analytics=analytics, og_image_url=SITE_BASE_URL + "og/new-years-eve.png",
    )


SUMMER_CAMPS_PATH = CONFIG_DIR / "summer_camps.yaml"


# ROADMAP.md items 328/460: park-district registration days per region YAML
# (`registration_days:`), each from the agency's own page for the season it
# names. A line shows from seven days before; nothing past ever renders.
REGISTRATION_WINDOW_DAYS = 7
_REG_DEADLINE = re.compile(r"registration\s+deadline\s*[-–—:]?\s*([A-Za-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*\d{4})?)", re.IGNORECASE)
_REG_OPENS = re.compile(r"registration\s+(?:opens|begins|starts)\s*(?:on\s+)?(?:[A-Za-z]+day,?\s+)?([A-Za-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*\d{4})?)", re.IGNORECASE)


def parse_registration_dates(text: str, season_years: set[int], today: date) -> dict:
    """Item 460: "REGISTRATION DEADLINE – Feb 20" / "registration opens Jan 5"
    from a league page. A date with no year takes the next occurrence after
    `today`; one whose year is outside `season_years` (a past season's page)
    is ignored. Returns {"opens": date|None, "deadline": date|None}."""
    out = {"opens": None, "deadline": None}
    for key, rx in (("opens", _REG_OPENS), ("deadline", _REG_DEADLINE)):
        m = rx.search(text or "")
        if not m:
            continue
        raw = re.sub(r"(\d)(st|nd|rd|th)", r"\1", m.group(1).replace(".", "")).strip()
        parsed = None
        for fmt in ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y"):
            try:
                parsed = datetime.strptime(raw, fmt).date()
                break
            except ValueError:
                continue
        if parsed is None:
            for fmt in ("%B %d", "%b %d"):
                try:
                    md = datetime.strptime(raw, fmt)
                    parsed = date(today.year, md.month, md.day)
                    if parsed < today:
                        parsed = date(today.year + 1, md.month, md.day)
                    break
                except ValueError:
                    continue
        if parsed and parsed.year in season_years:
            out[key] = parsed
    return out


def _registration_entries(region_cfg: dict, today: date) -> list[dict]:
    out = []
    for r in region_cfg.get("registration_days") or []:
        if not isinstance(r, dict) or not str(r.get("confirmed_via") or "").strip():
            continue
        url = safe_http_url(r.get("url"))
        for kind, verb in (("opens", "registration opens"), ("deadline", "registration deadline")):
            day = _parse_promo_day(r.get(kind))
            if day and url and today <= day <= today + timedelta(days=REGISTRATION_WINDOW_DAYS):
                label = f"{day.strftime('%a %b')} {day.day}"
                what = f"{r.get('agency') or 'Park district'} {r.get('program') or ''}".strip()
                out.append({"what": what, "kind": kind, "verb": verb, "day": day, "label": label, "url": url,
                            "today": day == today, "remind_url": reminder_calendar_url(f"{what}: {verb}", day, url) if day > today else None})
    out.sort(key=lambda e: e["day"])
    return out


def registration_lines_for(region_cfg: dict, today: date) -> list[dict]:
    """Item 328: the town page's line(s), from seven days before."""
    return [dict(e, text=f"{e['what']}: {'Registration opens today' if e['today'] and e['kind'] == 'opens' else ('Registration closes today' if e['today'] else ('Register by ' + e['label'] if e['kind'] == 'deadline' else e['verb'] + ' ' + e['label']))}") for e in _registration_entries(region_cfg, today)]  # item 597


def registration_signups(region_cfg: dict, today: date) -> list[dict]:
    """Item 460: the same dates as lines in the email's "Sign-ups opening this week" block."""
    return [{"title": f"{e['what']} ({e['verb']})", "url": e["url"], "opens": e["day"], "opens_label": e["day"].strftime("%a, %b ") + str(e["day"].day),
             "days": [], "sessions_label": "", "event_label": "", "remind_url": e["remind_url"], "kind": e["kind"]} for e in _registration_entries(region_cfg, today)]


def build_summer_camps(regions: list[dict], today: date, path: Path | None = None) -> dict:
    """ROADMAP.md items 574/578: per town, one or more agencies, each with its
    camp page and 2027 resident / non-resident registration dates, a date only
    from the agency's own page (`confirmed_via`). A town with no agency reads
    "Camp page coming soon"; `count` is towns with a date or a camp link."""
    path = path or SUMMER_CAMPS_PATH
    cfg = load_yaml(path) if path.exists() else {}
    season = int(cfg.get("season") or today.year + (1 if today.month >= 8 else 0))
    towns_cfg = cfg.get("towns") or {}
    towns, count = [], 0
    for rc in regions:
        rid, name = rc["region"]["id"], rc["region"]["name"]
        raw = towns_cfg.get(rid) or []
        entries = raw if isinstance(raw, list) else [raw]
        catalogues = [{"name": str(c.get("name") or "").strip(), "url": safe_http_url(c.get("url"))} for c in (rc.get("camp_catalogues") or []) if isinstance(c, dict)]
        if not entries and catalogues:
            entries = [{"agency": catalogues[0]["name"], "camp_url": catalogues[0]["url"]}]
        agencies = []
        for t in entries:
            if not isinstance(t, dict):
                continue
            url = safe_http_url(t.get("camp_url")) or next((c["url"] for c in catalogues if c["url"]), None)
            agency = str(t.get("agency") or next((c["name"] for c in catalogues if c["name"]), "") or "").strip()
            confirmed = str(t.get("confirmed_via") or "").strip()
            dates = []
            for key, label in (("resident_opens", "Residents"), ("nonresident_opens", "Non-residents")):
                day = _parse_promo_day(t.get(key))
                if day and confirmed and day.year == season:
                    dates.append({"label": label, "date": day, "date_label": f"{day.strftime('%a %b')} {day.day}, {day.year}",
                                  "remind_url": reminder_calendar_url(f"{agency or name} summer camp registration opens ({label.lower()})", day, url) if day >= today else None})
            last_year_source = safe_http_url(t.get("last_year_source"))
            last_year = str(t.get("last_year") or "").strip() if last_year_source else ""
            if agency or url:
                agencies.append({"agency": agency, "url": url, "dates": dates, "last_year": last_year, "last_year_source": last_year_source if last_year else None})
        if any(a["dates"] or a["url"] for a in agencies):
            count += 1
        first = agencies[0] if agencies else {"agency": "", "url": None, "dates": [], "last_year": "", "last_year_source": None}
        towns.append({"town": name, "region_url": SITE_BASE_URL + rid + "/", "agencies": agencies, **first})
    return {"season": season, "towns": towns, "count": count}


def camp_signups_opening(camps: dict, town: str, today: date, days: int = 7) -> list[dict]:
    """Item 574: a confirmed camp registration date opening within `days`, as a
    line in the email's "Sign-ups opening this week" block."""
    out = []
    for town_entry in camps.get("towns") or []:
        if town_entry["town"] != town:
            continue
        for t in town_entry.get("agencies") or []:
          for d in t["dates"]:
            if today <= d["date"] <= today + timedelta(days=days):
                out.append({"title": f"{t['agency'] or town} summer camps ({d['label'].lower()})", "url": t["url"] or SITE_BASE_URL + "summer-camps/",
                            "opens": d["date"], "opens_label": d["date"].strftime("%a, %b ") + str(d["date"].day), "days": [], "sessions_label": "",
                            "event_label": "", "remind_url": d["remind_url"]})
    return out


def render_summer_camps_page(camps: dict, now: datetime, analytics: dict | None = None, newsletter: dict | None = None) -> str:
    town_names = _join_names([t["town"] for t in camps["towns"]])
    season = camps["season"]
    return get_template_env().get_template("summer_camps.html.j2").render(
        page_title=f"Summer Camps {season}: Registration Dates in {town_names} | Within Ten",
        og_title=short_og_title("Summer camp sign-up dates", len(camps["towns"]), season),
        description=f"When {season} summer camp registration opens at the park districts in {town_names}, from each district's own page, with a reminder link.",
        heading=f"Summer camps {season}: when sign-ups open",
        subheading=f"Park district camp registration dates in {town_names}, from each district's own page. Residents usually get a head start.",
        towns=camps["towns"], season=season,
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL, canonical_url=SITE_BASE_URL + "summer-camps/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"), analytics=analytics, og_image_url=SITE_BASE_URL + "og/holidays.png",
    )


def santa_listing_offer(contact_email: str | None) -> dict | None:
    """ROADMAP.md item 501: "Hosting Santa at your shop or restaurant? Listing
    it is free", a mailto with the fields a curated entry needs."""
    if not contact_email:
        return None
    return {"text": "Hosting Santa at your shop or restaurant? Listing it is free", "url": build_contact_mailto_url(contact_email, "Santa event listing", SANTA_LISTING_FIELDS)}


def load_santa_mail(today: date, path: Path | None = None) -> list[dict]:
    """ROADMAP.md item 550: ways to write to Santa from config/santa_mail.yaml,
    each with a dated `last_day` from its own page; shown until that day,
    soonest first, with a Google Calendar reminder for the deadline."""
    path = path or CONFIG_DIR / "santa_mail.yaml"
    cfg = load_yaml(path) if path.exists() else {}
    out = []
    for m in cfg.get("mail") or []:
        last = _parse_promo_day(m.get("last_day"))
        url = safe_http_url(m.get("url"))
        if not (m.get("name") and m.get("how") and last and url) or is_roundup_url(url) or last < today:
            continue
        label = f"{str(m.get('last_day_label') or 'by').strip()} {last.strftime('%a %b')} {last.day}"
        out.append({"name": str(m["name"]), "town": m.get("town"), "how": str(m["how"]).strip(), "url": url, "last_day": last, "deadline": label,
                    "remind_url": reminder_calendar_url(f"Send Santa letters ({m['name']})", last - timedelta(days=1), url)})
    out.sort(key=lambda m: m["last_day"])
    return out


def render_santa_page(entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None, event_page_paths: set[str] | None = None, outside: list[dict] | None = None, on_sale: list[dict] | None = None, contact_email: str | None = None) -> str:
    """The /santa/ page. `entries` is [{region_name, region_url, events}]."""
    today = now.astimezone(LOCAL_TZ).date()
    year = santa_season_year(today)
    in_season = santa_in_season(today)
    town_names = _join_names([e["region_name"] for e in entries])
    rows = []
    for i, entry in enumerate(entries):
        color = EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]
        for ev in entry.get("events") or []:
            path = event_page_path(ev)
            page_url = SITE_BASE_URL + path if path in (event_page_paths or set()) else f"{entry['region_url']}#{ev.get('anchor_id') or event_anchor_id(ev)}"
            rows.append({
                "title": display_title(ev["title"]), "town": entry["region_name"], "color": color, "date_iso": ev["date_iso"],
                "time_label": event_time_label(ev["date_iso"]), "page_url": page_url, "reg_badge": ev.get("reg_badge"),
                "sold_out": (sold := bool(ev.get("sold_out") or _SOLD_OUT.search(f"{ev['title']} {ev.get('detail') or ''}"))),
                "ticketed": (not sold and bool(_TICKETED.search(f"{ev['title']} {ev.get('detail_long') or ev.get('detail') or ''}"))
                             and 0 <= (date.fromisoformat(ev["date_iso"][:10]) - today).days <= TICKETED_CHIP_DAYS),
                # Item 500: nothing to attend, so no calendar link for a sold-out event.
                "google_calendar_url": None if sold else ev.get("google_calendar_url"),  # item 462
                "santa_reason": ev.get("santa_reason"),  # item 472
                "sensory": "sensory_friendly" in (ev.get("tags") or []) or bool(SENSORY_FRIENDLY.search(f"{ev['title']} {ev.get('detail_long') or ev.get('detail') or ''}")),  # item 502
            })
    rows.sort(key=lambda r: (r["date_iso"][:10], r["sold_out"], r["date_iso"]))  # item 500: sold out goes last in its day
    days = []
    for r in rows:
        label = event_date_label(r["date_iso"])
        if not days or days[-1]["label"] != label:
            days.append({"label": label, "events": []})
        days[-1]["events"].append(r)
    pattern = "Breakfast with Santa & Santa Visits"
    page_title = f"{pattern} {year}: {town_names} | Within Ten"
    return get_template_env().get_template("santa.html.j2").render(
        page_title=page_title,
        description=f"Every Santa event in {town_names} in {year}: breakfast with Santa, Santa visits, photos and parades, each linked to the town's own listing.",
        heading=f"Santa near you, {year}",
        subheading=f"Breakfast with Santa, Santa visits and photos in {town_names}, each linked to the listing it came from.",
        days=days,
        places=[{"name": e["region_name"], "color": EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0], "links": e.get("links") or [], "tree": (e.get("tree") or {}).get("label") if e.get("tree") else None} for i, e in enumerate(entries)],
        empty_message="Park districts usually post Santa events in early November; they appear here as soon as they do." if year == today.year else f"Santa events for {year} are usually posted in early November. Sign up below and we'll email you when they appear.",
        outside=outside or [],
        mail=load_santa_mail(today) if in_season else [],  # item 550
        on_sale=on_sale if on_sale is not None else load_on_sale(now),  # item 474
        santa_listing=santa_listing_offer(contact_email),  # item 501
        reminder_tag=None if in_season else f"remind:santa-{year}",
        reminder_headline=f"Email me when the {year} Santa events are posted",
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL,
        canonical_url=SITE_BASE_URL + "santa/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        analytics=analytics,
        og_image_url=SITE_BASE_URL + "og/santa.png",
        og_title=short_og_title("Santa near you", len(entries), year),
    )


# ROADMAP.md items 441/442: /give/ - toy, coat and food drives and volunteering, Nov 15 - Dec 20.
GIVE_TITLE = re.compile(
    r"\b(?:toy|coat|food|clothing|blood|diaper|book|pet food|winter wear)\s+drive\b|\bgiving tree\b|\btoys? for tots\b|"
    r"\bdonation (?:drive|collection|drop[- ]?off)\b|\b(?:toy|coat|food) collection\b",
    re.IGNORECASE,
)
BLOOD_TITLE = re.compile(r"\bblood\b", re.IGNORECASE)
VOLUNTEER_TEXT = re.compile(r"\b(?:volunteer(?:s|ing)?|service hours)\b", re.IGNORECASE)


def is_give_season(today: date) -> bool:
    return date(today.year, 11, 15) <= today <= date(today.year, 12, 20)


def load_give_config() -> dict:
    path = CONFIG_DIR / "give.yaml"
    return load_yaml(path) if path.exists() else {}


def prepare_give_drives(region_id: str, give_cfg: dict, today: date) -> list[dict]:
    """A town's drives from config/give.yaml: needs a name, a source page and an
    end date that has not passed. Nothing is carried over from a past year."""
    out = []
    for d in ((give_cfg.get("regions") or {}).get(region_id) or {}).get("drives") or []:
        end = _parse_promo_day(d.get("end_date"))
        url = safe_http_url(d.get("source_url"))
        if not (str(d.get("name") or "").strip() and url and end and end >= today):
            continue
        out.append({
            "name": str(d["name"]).strip(), "organiser": str(d.get("organiser") or "").strip(), "drop_off": str(d.get("drop_off") or "").strip(),
            "end": end, "end_label": end.strftime("%a %b ") + str(end.day), "source_url": url,
        })
    out.sort(key=lambda d: d["end"])
    return out


def select_give_events(blocks: list[dict], today: date) -> tuple[list[dict], list[dict]]:
    """Dated drive/donation events and volunteering sessions from today on,
    soonest first. Matches on title only for drives (so "Driver Safety" never
    matches "drive"); volunteering also reads the description."""
    end = date(today.year, 12, 31)
    drives, volunteer, seen = [], [], set()
    for block in blocks:
        for e in block.get("events", []):
            if not (e.get("title") and e.get("url") and e.get("date_iso")) or e.get("attendable") is False:
                continue
            try:
                day = datetime.fromisoformat(e["date_iso"]).date()
            except ValueError:
                continue
            key = (e["title"].strip().lower(), e["date_iso"])
            if not (today <= day <= end) or key in seen:
                continue
            row = dict(e, date_label=day.strftime("%a %b ") + str(day.day))
            if GIVE_TITLE.search(e["title"]):
                seen.add(key)
                drives.append(row)
            elif VOLUNTEER_TEXT.search(f"{e['title']} {e.get('detail') or ''}"):
                seen.add(key)
                volunteer.append(row)
    drives.sort(key=lambda r: r["date_iso"])
    volunteer.sort(key=lambda r: r["date_iso"])
    return drives, volunteer


def giving_tuesday(year: int) -> date:
    """ROADMAP.md item 534: the Tuesday after Thanksgiving (the fourth Thursday)."""
    return _thanksgiving(year) + timedelta(days=5)


def small_business_saturday(year: int) -> date:
    """ROADMAP.md item 543: the Saturday after Thanksgiving."""
    return _thanksgiving(year) + timedelta(days=2)


SHOP_SMALL_TITLE = re.compile(r"small business saturday|shop small|holiday walk|sip (?:and|&|n) shop", re.IGNORECASE)


def build_shop_small(sections: list[dict], today: date) -> dict | None:
    """ROADMAP.md items 377/543: the Small Business Saturday block, from Nov 1
    until the day itself. Each town's own Shop Small events that day (feed
    titles only), else its downtown organisation's page from config
    (`downtown: {name, url}`); a town with neither is left out."""
    sbs = small_business_saturday(today.year)
    if not (date(today.year, 11, 1) <= today <= sbs):
        return None
    towns = []
    for sec in sections:
        events, seen = [], set()
        for e in sec.get("upcoming_events") or []:
            try:
                day = datetime.fromisoformat(e.get("date_iso") or "").date()
            except ValueError:
                continue
            key = (e.get("title") or "").strip().lower()
            if day == sbs and SHOP_SMALL_TITLE.search(e.get("title") or "") and e.get("url") and key not in seen:
                seen.add(key)
                events.append({"title": display_title(e["title"]), "url": e["url"], "time": event_time_label(e["date_iso"]), "google_calendar_url": e.get("google_calendar_url")})
        downtown = sec.get("downtown") or {}
        link = {"name": downtown["name"], "url": downtown["url"]} if downtown.get("name") and safe_http_url(downtown.get("url")) else None
        own = downtown.get("shop_small") or {}
        if not events and link and own.get("title") and str(own.get("date")) == sbs.isoformat():
            # The downtown organisation's own announcement of the day (item 543), no time unless posted.
            events.append({"title": f"{own['title']} with {downtown['name']}", "url": link["url"], "time": own.get("time"), "google_calendar_url": None})
        if events or link:
            towns.append({"town": sec["region_name"], "events": events, "downtown": link})
    if not towns:
        return None
    return {"heading": f"🛍️ Small Business Saturday · Sat {sbs.strftime('%b')} {sbs.day}", "date": sbs, "towns": towns}


def shop_small_email_block(shop_small: dict | None, now: datetime) -> dict | None:
    """Item 543: in the issue delivered in the week before Small Business Saturday."""
    if not shop_small:
        return None
    gap = (shop_small["date"] - email_delivery_time(now).date()).days
    return shop_small if 0 < gap <= 7 else None


def giving_tuesday_email_line(now: datetime) -> dict | None:
    """Item 534: one line in the issue delivered in the week before GivingTuesday."""
    day = email_delivery_time(now).date()
    gt = giving_tuesday(day.year)
    if not (0 < (gt - day).days <= 7):
        return None
    return {"text": f"🤝 GivingTuesday is {gt.strftime('%b')} {gt.day}: food drives, toy drives and family volunteer sessions in every town",
            "url": SITE_BASE_URL + "give/?utm_source=email&utm_campaign=givingtuesday"}


def build_give_email_line(entries: list[dict], now: datetime) -> dict | None:
    """ROADMAP.md item 441 step 4: one email line, from Nov 19 to Dec 20, naming
    the drives whose last day falls in the next seven days, linked to /give/."""
    today = now.astimezone(LOCAL_TZ).date()
    if not (date(today.year, 11, 19) <= today <= date(today.year, 12, 20)):
        return None
    parts = []
    for e in entries:
        for d in e.get("drives") or []:
            if today <= d["end"] <= today + timedelta(days=7):
                parts.append(f"{e['name']}: {d['name']} (last day {d['end_label']})")
    if not parts:
        return None
    return {"text": "🎁 Drives closing this week: " + " · ".join(parts[:3]), "url": SITE_BASE_URL + "give/?utm_source=email&utm_campaign=give"}


def render_give_page(entries: list[dict], now: datetime, analytics: dict | None = None, newsletter: dict | None = None, outside: list[dict] | None = None) -> str:
    """The /give/ page. `entries` is [{name, region_url, links, drives, events, volunteer}]."""
    today = now.astimezone(LOCAL_TZ).date()
    names = _join_names([e["name"] for e in entries])
    towns, volunteer, blood = [], [], []
    for i, e in enumerate(entries):
        color = EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]
        giving = [ev for ev in e.get("events") or [] if not BLOOD_TITLE.search(ev["title"])]
        blood += [dict(ev, town=e["name"], color=color) for ev in e.get("events") or [] if BLOOD_TITLE.search(ev["title"])]
        towns.append(dict(e, color=color, events=giving))
        volunteer += [dict(v, town=e["name"], color=color) for v in e.get("volunteer") or []]
    volunteer.sort(key=lambda v: v["date_iso"])
    blood.sort(key=lambda v: v["date_iso"])
    year = today.year
    has_drive = any(t["drives"] or t["events"] for t in towns)  # item 448: a toy, coat or food drive exists
    gt = giving_tuesday(today.year)
    live = sum(len(e.get("drives") or []) + len(e.get("events") or []) + len(e.get("volunteer") or []) for e in entries)
    giving_tuesday_banner = (f"GivingTuesday is {gt.strftime('%a %b')} {gt.day}: {live} drive{'s' if live != 1 else ''} and volunteer session{'s' if live != 1 else ''} near you"
                             if date(today.year, 11, 23) <= today <= gt and live else None)  # item 534
    return get_template_env().get_template("give.html.j2").render(
        giving_tuesday_banner=giving_tuesday_banner,
        page_title=(f"Toy and Coat Drives {year}: {names} | Within Ten" if has_drive else f"Giving Back This Season: Drives and Volunteering in {names} | Within Ten"),
        description=f"Toy, coat and food drives and volunteering in {names} in {year}, each linked to the town's own page.",
        heading=(f"Toy, coat and food drives, {year}" if has_drive else f"Giving back this season, {year}"),
        subheading=f"What {names} post for the holidays, each linked to its source. Drives disappear after their last day.",
        towns=towns, volunteer=volunteer, blood=blood, volunteer_first=not has_drive, year=year, in_season=is_give_season(today),
        outside=outside or [],
        newsletter=newsletter or {"configured": False},
        hub_url=SITE_BASE_URL, canonical_url=SITE_BASE_URL + "give/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"), analytics=analytics, og_image_url=SITE_BASE_URL + "og/give.png",
        og_title=short_og_title("Toy and coat drives" if has_drive else "Giving back this season", len(entries), year),
    )


def _parse_promo_day(value) -> date | None:
    """A promotion's YYYY-MM-DD field. YAML turns an unquoted date into a
    date object, so accept that as well as a string."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def build_promotion_event(sponsors_cfg: dict, region_cfg: dict, today: date) -> dict | None:
    """The one paid Event Promo featured for a region today (ROADMAP.md
    item 245), as an ordinary event dict plus `sponsored_by`, or None.

    A promotion is featured while `starts` <= today <= `ends` (default:
    from the start, until the event's own day). Anything malformed is
    skipped with a warning, never shown wrong: a missing field, an
    unreadable date, an `ends` before `starts`, an event on a day before
    `starts` (it would be featured only after it happened), or a window
    that has closed. When several are live for one region, the earliest
    event is featured and the rest are skipped with a warning - one
    paid event at the top keeps the list useful.
    """
    region = region_cfg["region"]
    live = []
    for index, promo in enumerate(sponsors_cfg.get("promotions") or []):
        if promo.get("region") != region["id"]:
            continue
        label = f"promotions[{index}] ({promo.get('title') or 'untitled'})"
        missing = [f for f in ("title", "url", "date", "sponsor") if not str(promo.get(f) or "").strip()]
        if missing:
            logger.warning("Skipping %s: missing %s", label, ", ".join(missing))
            continue
        event_day = _parse_promo_day(promo["date"])
        starts = _parse_promo_day(promo["starts"]) if promo.get("starts") else None
        ends = _parse_promo_day(promo["ends"]) if promo.get("ends") else event_day
        if event_day is None or (promo.get("starts") and starts is None) or (promo.get("ends") and ends is None):
            logger.warning("Skipping %s: a date is not YYYY-MM-DD", label)
            continue
        if starts and ends and ends < starts:
            logger.warning("Skipping %s: ends %s is before starts %s", label, ends, starts)
            continue
        if starts and event_day < starts:
            logger.warning("Skipping %s: the event (%s) is before the promotion starts (%s)", label, event_day, starts)
            continue
        if (starts and today < starts) or today > ends or event_day < today:
            continue
        live.append((event_day, index, label, promo))
    if not live:
        return None
    live.sort(key=lambda row: (row[0], row[1]))
    for _day, _index, label, _promo in live[1:]:
        logger.warning("Skipping %s: %s already has a featured promotion today", label, region["name"])
    promo = live[0][3]
    tags = promo.get("tags")
    event = _build_annual_event_dict(
        {
            "title": str(promo["title"]).strip(),
            "detail": str(promo.get("blurb") or "").strip(),
            "url": str(promo["url"]).strip(),
            "tags": tags,
        },
        region["name"],
        date_display=format_event_date(live[0][0].isoformat()),
        date_iso=live[0][0].isoformat() + "T00:00:00",
    )
    event["sponsored_by"] = str(promo["sponsor"]).strip()
    event["attendable"] = True
    return event


def apply_promotion(blocks: list[dict], promotion: dict | None) -> list[dict]:
    """A "Featured" block holding `promotion` placed FIRST, after removing
    the same event if a source also carries it (same link, or a
    near-identical title on the same day), so the labelled copy is the one
    shown rather than a bare duplicate beside it."""
    if not promotion:
        return blocks
    day = promotion["date_iso"][:10]

    def same_event(event: dict) -> bool:
        if event.get("url") and event["url"] == promotion["url"]:
            return True
        return (event.get("date_iso") or "")[:10] == day and _is_near_duplicate_title(event.get("title", ""), promotion["title"])

    kept = [{**b, "events": [e for e in b["events"] if not same_event(e)]} for b in blocks]
    return [{"section": "Featured", "events": [promotion]}] + kept


# Keep in sync with SPONSOR_KIT.md's "Placements & pricing" table - that
# file is the canonical human-facing writeup, this is the same numbers
# rendered as a live page.
#
# Repriced around annual memberships, not weekly ad slots (ROADMAP.md
# Phase 11 #29): a membership renews once a year instead of needing to
# be re-sold roughly fifty times, which is what actually keeps sponsor
# work inside BUSINESS_PLAN.md's 30-60-minutes-a-month budget as this
# scales past one sponsor. Every membership benefit below already exists
# in the product - directory listing (item 6), guide placement (items 5
# and 15), the site's own SEO work (Phase 9, item 22) - only the pricing
# packaging changed, no new code.
#
# All four tiers compete for the same one `active` slot per region (see
# resolve_sponsor()), so "Neighborhood Authority" exclusivity isn't a new
# mechanic - a single active-sponsor slot already guarantees no one else
# shares it while a business holds it, at any tier.
#
# Annual Partner priced below 7 months of the old top monthly rate
# ($175 x 12 = $2,100/yr) as a real incentive to commit annually, not a
# token discount. Neighborhood Authority is priced at the low end of the
# $500-1,500/month real-estate "farming" budget range this tier targets
# (ROADMAP.md Phase 11 #30) - deliberately introductory for an unproven,
# brand-new premium product, with room to raise it once it has sold.
#
# Ordered by commitment, low to high (ROADMAP.md Phase 11 #59) - the
# previous order ($1,200/yr, $5,000/yr, $50/wk, $20) climbed no ladder a
# reader could follow. Annual Partner is flagged `recommended` per the
# copy above the grid calling it "the flagship option."
SPONSOR_TIERS = [
    {
        "name": "Event Promo",
        "payment_key": "event_promo",
        "price": "$20 one-time",
        "gated_by": "Newsletter reach",
        "detail": (
            "Your event goes first on your town's page, and first in the weekend list and weekly email "
            "when it falls on a weekend, labelled \"Presented by [you]\" and marked as sponsored in the event "
            "data AI assistants read. Runs until the event day. We guarantee the placement, not any "
            "assistant's mention."
        ),
    },
    {
        "name": "Weekly Spot",
        "payment_key": "weekly_spot",
        "price": "$50/week or $175/month",
        "gated_by": "Newsletter reach",
        "detail": "Not ready for a year? The same top-of-page recommendation, available week-to-week or month-to-month.",
    },
    {
        # ROADMAP.md item 314: three Weekly Spots at 10% off.
        "name": "Starter: 3 weeks",
        "payment_key": "starter",
        "price": "$135 for 3 weeks",
        "gated_by": "Newsletter reach",
        "detail": "Three Weekly Spots in a row, 10% off. Long enough to see which pages and clicks your recommendation brings, short enough to be an easy yes.",
    },
    {
        # ROADMAP.md item 352: a seasonal tier, shown on /sponsor/ from Oct 15 to Dec 15 only.
        "name": "Holiday listing",
        "payment_key": "holiday",
        "price": "$20 until Nov 15, then $50",
        "gated_by": "Newsletter reach",
        "detail": (
            "Your shop on your town's holiday page, with your sale or hours, through Dec 31 - "
            "just in time for Small Business Saturday (Nov 28). Labelled \"Local business listing\"; "
            "the page is for real shops with a real sale or hours."
        ),
        "season": ((10, 15), (12, 15)),
        "anchor": "holiday",
        "mailto_subject": "Holiday listing",
    },
    {
        "name": "Annual Partner",
        "price": "$1,200/year",
        "gated_by": "Site traffic & search presence",
        "detail": "A permanent business directory listing, a spotlight placement inside one relevant seasonal guide, a live SEO backlink, and priority consideration for Editor's Pick — the flagship membership.",
        "recommended": True,
    },
    {
        # ROADMAP.md item 601: new-mover reach, the slot BeLocal-style mailers sell.
        "name": "Welcome sponsor",
        "payment_key": "welcome",
        "price": "$150 per quarter, one business per town",
        "gated_by": "Site traffic & search presence",
        "detail": (
            "\"Welcome to [town], from [you]\": your name, one line and a link on your town's New to Town "
            "guide, the page newcomers find when they search for refuse pickup, library cards and schools. "
            "One business per town. Built for agents, movers, dentists, pediatricians and home services."
        ),
    },
    {
        "name": "Neighborhood Authority",
        "price": "$5,000/year, one business per region",
        "gated_by": "Site traffic & search presence",
        "detail": "Everything in Annual Partner, held exclusively for your region year-round — built for real estate and other locally-budgeted categories seeking neighborhood-level presence, not just leads. Your name also goes on the town's free weekly share block (the events list neighbours paste into their own newsletters) and its weekend page, all year.",
    },
]


# ROADMAP.md item 247: the "Example" card on /sponsor/. Template-only: it is
# passed to render_sponsor_page and nowhere else, so it can never reach a
# region page, events.json or llms-full.txt. No real business or date.
SAMPLE_PROMOTION_EVENT = {
    "title": "Fall Open House & Pumpkin Painting",
    "detail": "Free for families. Your one-line blurb goes here.",
    "date_label": "Your event's date",
    "sponsored_by": "Your Business Name",
}


# ROADMAP.md item 352: a made-up business, template-only (never reaches a
# region page, events.json or llms-full.txt), formatted by the same function
# the real holiday-page listings use.
SAMPLE_HOLIDAY_LISTING = format_holiday_listing(
    {"name": "Your Shop Name", "url": "https://example.com/", "category": "Gifts", "address": "Your street address", "line": "Your sale or holiday hours go here."}
)


SMALL_FIRST_ORDER = ("event_promo", "starter", "welcome", "weekly_spot", "holiday")  # item 631
YEAR_ROUND_TIERS = ("Annual Partner", "Neighborhood Authority")


def order_sponsor_tiers(tiers: list[dict], small_first: bool) -> tuple[list[dict], list[dict]]:
    """ROADMAP.md item 631: while the list is small, the page leads with what a
    first sponsor buys today (Event Promo, Starter, Welcome sponsor, then Weekly
    Spot, and the Holiday listing in its window) and closes with the year-round
    memberships, unbadged. Same prices and text."""
    if not small_first:
        return tiers, []
    rank = {k: i for i, k in enumerate(SMALL_FIRST_ORDER)}
    year = [dict(t, recommended=False, detail=re.sub(r"\s*[—-]\s*the flagship membership", "", t.get("detail") or "")) for t in tiers if t["name"] in YEAR_ROUND_TIERS]
    rest = [t for t in tiers if t["name"] not in YEAR_ROUND_TIERS]
    rest.sort(key=lambda t: rank.get(t.get("payment_key") or "", len(rank)))
    return rest, year


def holiday_tier_visible(tier: dict, today: date) -> bool:
    season = tier.get("season")
    if not season:
        return True
    (m1, d1), (m2, d2) = season
    return date(today.year, m1, d1) <= today <= date(today.year, m2, d2)


FOUNDING_PROMO_SPOTS = 5
FOUNDING_PROMO_ENDS = date(2027, 1, 31)  # item 726: the default; config/sponsors.yaml's `founding_offer_ends:` overrides


def founding_offer_end(cfg: dict | None) -> date:
    """Item 726: `founding_offer_ends:` from config/sponsors.yaml, so the owner
    can end or extend the offer in one line; FOUNDING_PROMO_ENDS otherwise."""
    raw = (cfg or {}).get("founding_offer_ends")
    try:
        return date.fromisoformat(str(raw)) if raw else FOUNDING_PROMO_ENDS
    except ValueError:
        return FOUNDING_PROMO_ENDS


def founding_offer(used, today: date, ends: date | None = None) -> dict | None:
    """ROADMAP.md item 388: the founding Event Promo offer for /sponsor/, or
    None once all spots are used or after its end date (item 726: from
    config, default Jan 31). `used` comes from `founding_promos_used:` in
    config/sponsors.yaml. In the offer's own month(s) of a new year it names
    that month's buyers ("starting in January or February")."""
    ends = ends or FOUNDING_PROMO_ENDS
    used = used if isinstance(used, int) and not isinstance(used, bool) and used >= 0 else 0
    left = FOUNDING_PROMO_SPOTS - used
    if left <= 0 or today > ends:
        return None
    months = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
    for_whom = f"for a class, session or open house starting in {months[today.month - 1]} or {months[today.month % 12]}" if today.month == ends.month and today.year == ends.year else ""
    return {"left": left, "total": FOUNDING_PROMO_SPOTS, "ends": f"{ends.strftime('%b')} {ends.day}", "for_whom": for_whom}


def early_bird_line(today: date) -> str | None:
    """"Early-bird price ends Sun Nov 15 (N days left)" through Nov 15 itself."""
    end = date(today.year, 11, 15)
    if today > end:
        return None
    left = (end - today).days
    return f"Early-bird price ends {end.strftime('%a %b')} {end.day} ({'today' if left == 0 else f'{left} day' + ('s' if left != 1 else '') + ' left'})"


def build_payment_line(tiers: list[dict]) -> str:
    """The /sponsor/ page's payment sentence (ROADMAP.md item 247). Venmo,
    Zelle or check until a Stripe Payment Link is configured; once one is,
    say which tiers take a card so the sentence matches the Buy-now
    buttons actually on the page."""
    card_tiers = [t["name"] for t in tiers if t.get("buy_url")]
    if not card_tiers:
        return "Payment: Venmo/Zelle/check."
    joined = " and ".join(card_tiers)
    return f"Card (Stripe) on {joined}; Venmo, Zelle or check for anything else."


SPONSOR_INQUIRY_FIELDS = (
    "Business name: \n"
    "Region(s) of interest: \n"
    "Preferred tier: \n"
    "Preferred week (if any): \n"
    "Why should we recommend you (one sentence): "
)

FOUNDING_PROMO_FIELDS = "Business name: \nEvent name: \nDate: \nTown: \nOne-line blurb: "
# ROADMAP.md item 501: a business's own Santa visit, listed free.
SANTA_LISTING_FIELDS = "Business name: \nDate: \nTime: \nStreet address: \nCost: \nRegistration needed? \nLink to your page about it: "
CORRECTION_PROMPT = "What's wrong or missing, and which region/event: "


def build_contact_mailto_url(contact_email: str | None, subject: str, body: str) -> str:
    """Prefers a real `mailto:` to `contact_email` (config/sponsors.yaml)
    once a real contact address is configured - deliberately never
    defaults to guessing one. Falls back to a prefilled GitHub issue when
    unconfigured, so a CTA built on this never links to a dead address
    either way. Shared by every on-site "reach a real person" CTA
    (originally just the sponsor inquiry, item 57; item 132 added a
    second, the corrections link) rather than duplicating the same
    mailto/GitHub-fallback logic per caller.
    """
    # quote_via=quote: mailto: URIs (RFC 6068) need %20 for spaces, not
    # urlencode's default '+' (an application/x-www-form-urlencoded
    # convention a mail client's subject/body won't understand). Using it
    # for the GitHub fallback too is harmless - GitHub accepts %20 fine.
    if contact_email:
        params = urlencode({"subject": subject, "body": body}, quote_via=quote)
        return f"mailto:{contact_email}?{params}"
    params = urlencode({"title": subject, "body": body}, quote_via=quote)
    return f"https://github.com/randerson-23/agent-business/issues/new?{params}"


def build_sponsor_cta_url(contact_email: str | None) -> str:
    """The sponsor page's only conversion point (ROADMAP.md Phase 11 #57).

    This used to be a hardcoded link to a GitHub "New issue" form - to buy
    a $1,200-5,000/year placement, a realtor or an ice-cream shop owner
    had to create a GitHub account and file an issue in a developer bug
    tracker. Real evidence this was actually broken, not just unpolished:
    it's the *only* conversion point in the entire business.
    """
    return build_contact_mailto_url(contact_email, "Sponsor inquiry", SPONSOR_INQUIRY_FIELDS)


def build_corrections_cta_url(contact_email: str | None) -> str:
    """A real point of contact for "something here is wrong or missing"
    (ROADMAP.md Phase 11 #132) - the corrections path the site's whole
    accuracy claim (item 131) needs to actually offer, not just assert.
    Same mailto/GitHub-issue-fallback pattern as the sponsor CTA, since
    it's the same underlying need: a real address, never guessed.
    """
    return build_contact_mailto_url(contact_email, "Correction", CORRECTION_PROMPT)


def build_sponsor_availability(sponsors_cfg: dict, region_summaries: list[dict]) -> list[dict]:
    """Current sponsor status per region, for the live /sponsor page.

    v1 shows *this week's* status only ("Sponsored by X" / "Open"), not a
    multi-week calendar - config/sponsors.yaml has one active slot per
    region today, not a dated schedule of future weeks. A real rolling
    calendar is a bigger data-model change, left for when there's an
    actual sponsor to schedule around.
    """
    availability = []
    for r in region_summaries:
        sponsor = resolve_sponsor(sponsors_cfg, r["id"])
        region_cfg = sponsors_cfg.get("regions", {}).get(r["id"], {})
        is_booked = bool(region_cfg.get("active") and region_cfg["active"] != "none")
        availability.append(
            {
                "region_name": r["name"],
                "region_url": SITE_BASE_URL + r["id"] + "/",
                "booked": is_booked,
                "sponsor_title": sponsor.get("title") if is_booked else None,
            }
        )
    return availability


def render_about_page(
    now: datetime,
    analytics: dict | None = None,
    contact_email: str | None = None,
    source_completeness: dict | None = None,
) -> str:
    """A real About page (ROADMAP.md Phase 11 #99) - the entity-clarity
    work item 22's GEO strategy was missing: who publishes this, why it
    exists, and how it's built, stated plainly for a reader or a
    crawler rather than left to infer. Also the canonical page where
    the Organization JSON-LD entity is fully defined (see
    build_organization_json_ld) - every other page's WebSite node
    references it by @id instead of re-declaring it.
    """
    env = get_template_env()
    template = env.get_template("about.html.j2")
    return template.render(
        hub_url=SITE_BASE_URL,
        canonical_url=SITE_BASE_URL + "about/",
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        analytics=analytics,
        og_image_url=SITE_BASE_URL + "og/default.png",
        organization_json_ld=build_organization_json_ld(),
        corrections_cta_url=build_corrections_cta_url(contact_email),
        source_completeness=source_completeness,
        last_good_note=last_good_sentence(source_completeness).strip(),
    )


AUDIENCE_PATH = ROOT / "data" / "audience.json"
AUDIENCE_MIN_VISITS_30D = 500
AUDIENCE_MIN_SUBSCRIBERS = 50


def sponsor_issue_stats(now: datetime, path: Path | None = None) -> dict:
    """ROADMAP.md item 351: what the sponsor page can say about the email
    without inventing anything - how many issues have gone out and since
    when, counted from `data/send_history.json` (entries dated in the past)."""
    try:
        history = json.loads((path or ROOT / "data" / "send_history.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"issues_sent": 0, "issues_since": None}
    sent = sorted((h for h in history if isinstance(h, dict) and str(h.get("timestamp") or "")[:10] <= now.date().isoformat()), key=lambda h: h["timestamp"])
    days, last = [], None
    for h in sent:  # item 631: an issue sent again within four days (Nov 26) counts once
        day = date.fromisoformat(h["timestamp"][:10])
        if last and h.get("subject") == last[1] and (day - last[0]).days <= REPEAT_ISSUE_DAYS:
            continue
        days.append(day.isoformat())
        last = (day, h.get("subject"))
    since = datetime.fromisoformat(days[0]).strftime("%b %-d, %Y") if days else None
    return {"issues_sent": len(days), "issues_since": since}


def load_audience_line(path: Path = AUDIENCE_PATH) -> dict | None:
    """The sponsor page's "Audience, last 30 days" numbers (ROADMAP.md item
    266), only from a real snapshot and only above a floor (at least 500
    visits in 30 days, or at least 50 subscribers). Below it nothing is shown:
    never a number that would embarrass the pitch, never rounded up."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    visits = data.get("visits_30d")
    subscribers = data.get("subscribers")
    visits = visits if isinstance(visits, int) else None
    subscribers = subscribers if isinstance(subscribers, int) else None
    if not ((visits or 0) >= AUDIENCE_MIN_VISITS_30D or (subscribers or 0) >= AUDIENCE_MIN_SUBSCRIBERS):
        return None
    ai = data.get("ai_referrals_30d")
    return {
        "visits": visits,
        "subscribers": subscribers,
        "ai_referrals": ai if isinstance(ai, int) and ai > 0 else None,
        "as_of": str(data.get("as_of") or ""),
    }


def current_list_size(audience_path: Path | None = None, history_path: Path | None = None) -> int | None:
    """ROADMAP.md item 487: the subscriber count, from the audience snapshot
    when there is one, else Buttondown's own count recorded with the latest
    send. None when neither is known."""
    try:
        data = json.loads((audience_path or AUDIENCE_PATH).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("subscribers"), int):
            return data["subscribers"]
    except (OSError, ValueError):
        pass
    try:
        history = json.loads((history_path or ROOT / "data" / "send_history.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    counts = [h.get("pre_send_subscriber_count") for h in history if isinstance(h, dict) and isinstance(h.get("pre_send_subscriber_count"), int)]
    return counts[-1] if counts else None


def launch_rate_on(launch: dict | None, list_size: int | None) -> bool:
    """Item 487: the launch rate applies while the list is under its threshold
    (or its size is unknown) and `launch_rate` is set."""
    return bool(launch and launch.get("prices")) and (list_size is None or list_size < int(launch.get("until_subscribers") or 100))


def apply_launch_rate(tiers: list[dict], launch: dict | None, list_size: int | None) -> dict | None:
    """ROADMAP.md item 487: below `until_subscribers` (or with the size
    unknown) the Weekly Spot and Starter show the launch price with the
    regular one struck through, their buy links switch to the launch-price
    links (none means email), and no tier carries the "Recommended" badge.
    Returns the launch line to show, or None when it is off."""
    if not launch_rate_on(launch, list_size):
        return None
    links = launch.get("payment_links") or {}
    for tier in tiers:
        tier["recommended"] = False
        price = launch["prices"].get(tier.get("payment_key") or "")
        if not price:
            continue
        tier["buy_url"] = links.get(tier["payment_key"]) or None
        if tier.get("payment_key") == "holiday":  # item 499: one price through Dec 15, no countdown
            tier["price"], tier["early_line"], tier["launch_note"] = price, None, "Launch price"
        else:
            tier["regular_price"], tier["price"] = tier["price"], price
    return str(launch.get("line") or "")


def reader_rate_weekly(rate: dict | None, list_size: int | None, override=None) -> int | None:
    """ROADMAP.md item 549: the Weekly Spot's price in whole dollars: an owner
    override if set, else `per_thousand` per 1,000 readers rounded up to
    `round_to`, clamped to [floor, cap]; the floor when the size is unknown."""
    if override not in (None, ""):
        return int(override)
    if not rate:
        return None
    step, floor, cap = int(rate.get("round_to") or 5), int(rate.get("floor") or 25), int(rate.get("cap") or 75)
    raw = float(rate.get("per_thousand") or 0) * (list_size or 0) / 1000
    rounded = math.ceil(raw / step) * step if raw > 0 else 0
    return max(floor, min(cap, rounded))


def reader_rate_prices(rate: dict | None, list_size: int | None, override=None) -> dict | None:
    """Item 549: the Weekly Spot and Starter price strings for `/sponsor/` and the
    preview page. Month = `monthly_multiple` x week rounded up to $5; Starter =
    three weeks at 10% off, rounded down to $5."""
    weekly = reader_rate_weekly(rate, list_size, override)
    if weekly is None:
        return None
    monthly = math.ceil(weekly * float((rate or {}).get("monthly_multiple") or 3.5) / 5) * 5
    starter = int(weekly * 3 * 0.9 // 5 * 5)
    return {"weekly": weekly, "weekly_spot": f"${weekly}/week or ${monthly}/month", "starter": f"${starter} for 3 weeks",
            "line": str((rate or {}).get("line") or "")}


def price_anchor_line(cfg: dict | None, list_size: int | None = None) -> str | None:
    """ROADMAP.md item 733: config/sponsors.yaml's `price_anchor:`, with
    {weekly_price} filled from the live Weekly Spot price (item 549's reader
    rate, or `weekly_spot_price`). None when the line is empty or no price is
    known, so the owner can remove it in one line."""
    text = str((cfg or {}).get("price_anchor") or "").strip()
    if not text:
        return None
    if "{weekly_price}" in text:
        weekly = reader_rate_weekly((cfg or {}).get("reader_rate"), list_size, (cfg or {}).get("weekly_spot_price"))
        if weekly is None:
            return None
        text = text.replace("{weekly_price}", f"${weekly}")
    return text


def apply_reader_rate(tiers: list[dict], prices: dict | None) -> None:
    if not prices:
        return
    for tier in tiers:
        key = tier.get("payment_key")
        if key in ("weekly_spot", "starter"):
            tier["price"] = prices[key]
            if key == "weekly_spot" and prices["line"]:
                tier["rate_line"] = prices["line"]


def next_issue_line(availability: list[dict], now: datetime, overrides: dict[date, datetime] | None = None) -> str:
    """ROADMAP.md item 727: "Next issue: Thu Jan 7. Open in all six towns. Book
    by Mon Jan 4." The next delivery after now (a moved holiday issue keeps its
    own date from delivery_overrides); the booking cutoff is that week's Monday,
    when item 641 schedules the issue."""
    overrides = load_delivery_overrides() if overrides is None else overrides
    local = now.astimezone(LOCAL_TZ).replace(tzinfo=None)
    thu = local.date() + timedelta(days=(3 - local.weekday()) % 7)
    while True:
        when = overrides.get(thu, datetime.combine(thu, time(7, 0)))
        if when > local:
            break
        thu += timedelta(days=7)
    cutoff = when.date() - timedelta(days=when.weekday())
    words = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
    open_towns = [a["region_name"] for a in availability if not a.get("booked")]
    if availability and len(open_towns) == len(availability):
        slots = f"Open in all {words.get(len(availability), len(availability))} towns." if len(availability) > 1 else f"Open in {open_towns[0]}."
    elif open_towns:
        slots = f"Open in {_join_names(open_towns)}."
    else:
        slots = "Every town is booked; ask about the week after."
    book = f" Book by {cutoff.strftime('%a %b')} {cutoff.day}." if cutoff > local.date() else ""
    return f"Next issue: {when.strftime('%a %b')} {when.day}. {slots}{book}"


def render_sponsor_page(
    availability: list[dict],
    now: datetime,
    analytics: dict | None = None,
    contact_email: str | None = None,
    stats: dict | None = None,
    payment_links: dict | None = None,
    audience: dict | None = None,
    founding_promos_used: int = 0,
    founding_ends: date | None = None,
    launch_rate: dict | None = None,
    list_size: int | None = None,
    reader_rate: dict | None = None,
    weekly_spot_price=None,
    price_anchor: str | None = None,
) -> str:
    env = get_template_env()
    template = env.get_template("sponsor.html.j2")
    today = now.astimezone(LOCAL_TZ).date()
    tiers = [
        {
            **t,
            "buy_url": (payment_links or {}).get(t.get("payment_key") or "") or None,
            "mailto_url": build_contact_mailto_url(contact_email, t["mailto_subject"], SPONSOR_INQUIRY_FIELDS) if t.get("mailto_subject") else None,
            "early_line": early_bird_line(today) if t.get("payment_key") == "holiday" else None,
        }
        for t in SPONSOR_TIERS
        if holiday_tier_visible(t, today)
    ]
    apply_reader_rate(tiers, reader_rate_prices(reader_rate, list_size, weekly_spot_price))  # item 549
    launch_line = apply_launch_rate(tiers, launch_rate, list_size)  # item 487
    small_first = list_size is None or list_size < AUDIENCE_MIN_SUBSCRIBERS  # item 631
    tiers, year_round = order_sponsor_tiers(tiers, small_first)
    return template.render(
        year_round_tiers=year_round,
        small_first=small_first,
        new_year_note=(today.month in (1, 2, 3) or (today.month == 12 and today.day >= 15)),  # item 623
        price_anchor=price_anchor,  # item 733
        launch_line=launch_line,
        sample_holiday=SAMPLE_HOLIDAY_LISTING,
        founding=(dict(offer, mailto_url=build_contact_mailto_url(contact_email, "Founding Event Promo", FOUNDING_PROMO_FIELDS)) if (offer := founding_offer(founding_promos_used, today, founding_ends)) else None),
        tiers=tiers,
        payment_line=build_payment_line(tiers),
        sample_event=SAMPLE_PROMOTION_EVENT,
        availability=availability,
        next_issue=next_issue_line(availability, now),  # item 727
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        canonical_url=SITE_BASE_URL + "sponsor/",
        hub_url=SITE_BASE_URL,
        analytics=analytics,
        cta_url=build_sponsor_cta_url(contact_email),
        stats=stats,
        audience=audience,
        og_image_url=SITE_BASE_URL + "og/default.png",
        # Item 632: a pitch for each product the page offers right now (the January one in its season).
        pitches=[{"name": name, "text": text} for key, (name, text) in __import__("pitches").PRODUCTS.items()
                 if key in {t.get("payment_key") for t in tiers + year_round} or (key == "january" and (today.month in (1, 2, 3) or (today.month == 12 and today.day >= 15)))],
    )


_NOT_A_NEIGHBOUR = re.compile(r"trick[- ]or[- ]treat|leaf|hours|closed|closure|no school|holiday schedule|meeting|board", re.IGNORECASE)


PROMO_APPEARANCES_PATH = ROOT / "data" / "promo_appearances.json"


def promo_slug(promo: dict) -> str:
    """`<yyyy-mm-dd>-<title slug>` for a `promotions:` entry (item 390)."""
    day = _parse_promo_day(promo.get("date"))
    slug = re.sub(r"[^a-z0-9]+", "-", str(promo.get("title") or "").lower()).strip("-")[:50].rstrip("-") or "promo"
    return f"{day.isoformat() if day else 'undated'}-{slug}"


def record_promo_appearances(registry: dict, live: list[tuple[str, dict]], hub_titles: set[str], event_pages: list[dict], today: date) -> dict:
    """ROADMAP.md item 390: what each featured promotion REALLY rendered on
    today - its town page, the weekend hub when the hub's list carries it, and
    its `/e/` page when one exists - merged into a per-promotion registry of
    dates and pages. Nothing is recorded that was not rendered."""
    registry = {k: {**v, "appearances": [dict(a) for a in v.get("appearances", [])]} for k, v in registry.items()}
    for region_id, event in live:
        day = (event.get("date_iso") or "")[:10]
        slug = promo_slug({"title": event["title"], "date": day})
        pages = [{"label": "Town page", "url": f"{SITE_BASE_URL}{region_id}/"}]
        if event["title"] in hub_titles:
            pages.append({"label": "This weekend (all towns)", "url": f"{SITE_BASE_URL}this-weekend/"})
        for ep in event_pages:
            if ep.get("title") == event["title"]:
                pages.append({"label": "Its own event page", "url": SITE_BASE_URL + ep["path"]})
        entry = registry.setdefault(slug, {"title": event["title"], "sponsor": event.get("sponsored_by"), "appearances": []})
        entry["appearances"] = [a for a in entry["appearances"] if a["date"] != today.isoformat()] + [{"date": today.isoformat(), "pages": pages}]
        entry["appearances"].sort(key=lambda a: a["date"])
    return registry


def build_promo_receipts(sponsors_cfg: dict, registry: dict, issues: list[dict]) -> dict[str, dict]:
    """One receipt per valid `promotions:` entry (paid or founding): the pages
    and dates it appeared on, from the registry, and the sent issues whose own
    text carries it. A promotion that has not run yet gets an honest empty receipt."""
    receipts = {}
    for promo in sponsors_cfg.get("promotions") or []:
        if not all(str(promo.get(f) or "").strip() for f in ("title", "url", "date", "sponsor")):
            continue
        slug = promo_slug(promo)
        entry = registry.get(slug) or {}
        title, sponsor = str(promo["title"]).strip(), str(promo["sponsor"]).strip()
        in_issues = [
            {"date": i["date"], "url": f"{SITE_BASE_URL}issues/{i['date']}/", "subject": i["subject"]}
            for i in issues if title in unescape(i.get("html") or "") or f"Presented by {sponsor}" in unescape(i.get("html") or "")
        ]
        receipts[slug] = {"title": title, "sponsor": sponsor, "link": str(promo["url"]).strip(), "event_date": str(_parse_promo_day(promo["date"]) or promo["date"]), "appearances": entry.get("appearances", []), "issues": in_issues}
    return receipts


def render_promo_receipt(receipt: dict) -> str:
    return get_template_env().get_template("sponsor_receipt.html.j2").render(r=receipt, hub_url=SITE_BASE_URL, canonical_url=SITE_BASE_URL + "sponsor/", og_image_url=SITE_BASE_URL + "og/default.png")


def render_sponsor_preview(sections: list[dict], payment_links: dict | None, contact_email: str | None, today: date | None = None, founding_promos_used: int = 0, launch_rate: dict | None = None, list_size: int | None = None, reader_rate: dict | None = None, weekly_spot_price=None, founding_ends: date | None = None) -> str:
    """ROADMAP.md items 313 and 419: the `/sponsor/preview/` page. The template
    fills in the business, town, event, venue and kind from the address in the
    visitor's browser (textContent only); the build supplies each town's colour,
    its upcoming pick-worthy events (never notices, never past ones) and the
    founding offer's remaining spots."""
    today = today or date.today()
    towns = []
    for i, sec in enumerate(sections):
        evs = [
            e for e in sec["weekend_events"]
            if e.get("attendable", True) and e.get("title") and e.get("date_iso") and not e.get("sponsored_by")
            and e["date_iso"][:10] >= today.isoformat() and is_pick_worthy(e) and not _NOT_A_NEIGHBOUR.search(e["title"]) and not e.get("recurring")
        ][:6]
        towns.append({
            "name": sec["region_name"], "color": EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0],
            "events": [{"title": display_title(e["title"]), "when": event_date_label(e["date_iso"]) or "", "iso": e["date_iso"][:10]} for e in evs],
        })
    links = dict(payment_links or {})
    spot_price = "$50/week or $175/month"
    spot_tier = [{"payment_key": "weekly_spot", "price": spot_price, "buy_url": links.get("weekly_spot")}]
    apply_reader_rate(spot_tier, reader_rate_prices(reader_rate, list_size, weekly_spot_price))  # item 549: the same price as /sponsor/
    if apply_launch_rate(spot_tier, launch_rate, list_size) is not None:  # item 487
        links["weekly_spot"] = spot_tier[0]["buy_url"]
    spot_price = spot_tier[0]["price"]
    offer = founding_offer(founding_promos_used, today, founding_ends)
    mailto = build_contact_mailto_url(contact_email, "Sponsor preview", SPONSOR_INQUIRY_FIELDS) if contact_email else SITE_BASE_URL + "sponsor/"
    return get_template_env().get_template("sponsor_preview.html.j2").render(
        data_json=json_for_script({"towns": towns, "founding": {"left": offer["left"], "total": offer["total"]} if offer else None}),
        canonical_url=SITE_BASE_URL + "sponsor/preview/", hub_url=SITE_BASE_URL,
        featured_price="$20 one-time", spot_price=spot_price,
        event_buy_url=links.get("event_promo") or mailto, event_buy_label="Buy now" if links.get("event_promo") else "Email to claim this",
        spot_buy_url=links.get("weekly_spot") or mailto, spot_buy_label="Buy now" if links.get("weekly_spot") else "Email to claim this",
    )


def select_editors_pick(region_cfg: dict, blocks: list[dict], evergreen: list[dict]) -> dict | None:
    """One pinned "Editor's Pick" per region (ROADMAP.md Phase 11 #16) -
    makes the page read as edited rather than purely generated, and it's
    the highest-value adjacency on the page to sell a sponsor next to.

    `region.editors_pick_url` in config/regions/<id>.yaml can force a
    specific item (matched by its `url`) - falls through to the heuristic
    below if unset, or if the configured URL doesn't match anything in
    this build (a source can disappear or an evergreen entry's URL can
    change; a stale override should never crash the build, just get
    ignored with a warning).

    Heuristic: soonest dated item wins first (a "this weekend" pick beats
    an evergreen resource every time it's available); free and
    kid-friendly break ties, since those are this audience's two biggest
    filters. Returns None only when the region has nothing at all to
    pick from.

    Excludes a `recurring` occurrence (ROADMAP.md item 141) from the
    heuristic specifically - the soonest-dated tiebreak would otherwise
    pick the same standing weekly market every single build for its
    entire season, the same "reads as automated filler" risk item 141
    raised for the subject line, applied to the page's other headline
    slot. `editors_pick_url` can still target one explicitly if an owner
    ever wants to feature it - only the automatic pick avoids it.
    """
    # An Editor's Pick is an editorial choice; a paid Featured event (item
    # 245) is already labelled as one and never doubles as the other.
    candidates = [e for b in blocks for e in b["events"] if not e.get("sponsored_by")] + evergreen
    candidates = [c for c in candidates if c.get("title") and c.get("url") and not c.get("event_status")]  # item 504
    if not candidates:
        return None

    override_url = (region_cfg["region"].get("editors_pick_url") or "").strip()
    if override_url:
        for item in candidates:
            if item["url"] == override_url:
                return item
        logger.warning(
            "editors_pick_url %r not found among %s's items this build - falling back to heuristic",
            override_url, region_cfg["region"]["id"],
        )

    def sort_key(item: dict) -> tuple:
        has_date = item.get("date_iso") is not None
        date_key = item["date_iso"] if has_date else "9999"
        tags = item.get("tags", [])
        tag_bonus = -(("free" in tags) + ("kid_friendly" in tags))
        return (not has_date, date_key, tag_bonus)

    for b in blocks:  # item 490: an exhibit run is never the Editor's Pick
        merge_repeated_sessions(b.get("events", []))
    heuristic_candidates = [c for c in candidates if not c.get("recurring") and not c.get("run_through") and not c.get("merged_away")] or candidates
    return sorted(heuristic_candidates, key=sort_key)[0]


def all_tags_present(*blocks_and_evergreen: list[dict]) -> list[dict]:
    """Collect every distinct tag actually in use, for the filter bar -
    no point rendering a filter chip for a tag nothing on the page has.
    """
    seen: set[str] = set()
    for group in blocks_and_evergreen:
        for item in group:
            seen.update(item.get("tags", []))
    return [{"id": t, **tag_display(t)} for t in sorted(seen)]


def region_source_phrase(region_cfg: dict) -> str | None:
    """ROADMAP.md item 489: what a town page is actually built from, named from
    its configured, enabled sources. None when the village, library and park
    district are all there (the long-standing wording is then true)."""
    names = [str(src.get("name") or "") for src in region_cfg.get("sources") or [] if src.get("enabled", True)]
    has = lambda pat: any(re.search(pat, n, re.IGNORECASE) for n in names)  # noqa: E731
    village = has(r"\b(?:village|city|town) of\b|^village\b")
    library = has(r"librar")
    park = has(r"park district")
    if village and library and park:
        return None
    region = region_cfg["region"]
    parts = []
    if library:
        lib = next(n for n in names if re.search(r"librar", n, re.IGNORECASE))
        parts.append("the " + re.split(r"\s+[-—–]\s+", lib)[0])
    if park:
        parts.append("the park district")
    if village:
        parts.append("the village")
    elif region_cfg.get("annual_events") or region_cfg.get("tree_lighting"):
        parts.append("the Village's own big events")
    return _join_names(parts) if parts else None


def build_answer_block(region: dict, region_cfg: dict | None = None) -> str:
    """A short, plain-language paragraph literally answering "what is
    this page" (ROADMAP.md Phase 11 #22 - GEO). AI answer engines cite
    pages that state their own purpose in ~40-60 words near the top,
    separately from meta descriptions (which they don't reliably read).
    Deliberately generic/accurate rather than citing specific event
    counts or dates - those go stale the moment an AI's cached copy is a
    day old, and a wrong specific is worse than a true generality.

    Doesn't repeat the automation/frequency claim `tagline` already
    makes (item 126 rewrote every region's tagline to lead with "Pulled
    automatically from ... several times a week") - this text is always
    rendered directly after that tagline in the same on-page paragraph,
    so saying it twice read as repetitive rather than reinforcing. Adds
    only what the tagline doesn't: that each listing links back to the
    official source itself.
    """
    phrase = region_source_phrase(region_cfg) if region_cfg else None
    if phrase:  # item 489: say what this town is really built from
        return (
            f"{region['name']} ({region['zip']}), {region['state']}: {region['tagline']} "
            f"Every listing links directly to its official source, {phrase}, for full details."
        )
    return (
        f"{region['name']} ({region['zip']}), {region['state']}: {region['tagline']} "
        f"Every listing links directly to the official village, library, "
        f"and park district source for full details."
    )


def newsletter_for_region(newsletter: dict, region: dict, email_towns: list[str]) -> dict:
    """ROADMAP.md item 489: the signup box names the towns the email really
    covers, from config; a town not yet in the email says so plainly."""
    towns = _join_names(email_towns)
    if region.get("email") is False:
        detail = (f"{region['name']} is new here. Sign up and you'll get the weekend email for the "
                  f"{_COUNT_WORDS.get(len(email_towns), str(len(email_towns))).lower()} nearby towns now, "
                  f"with {region['name']}'s own section as soon as it joins.")
    else:
        detail = f"One email, Thursday mornings, covering {towns}. No spam, unsubscribe anytime."
    return dict(newsletter, detail=detail)


def build_region_map_embed_url(region: dict, maps: dict) -> str | None:
    """URL for the interactive street map iframe layered over the inline
    SVG (revisits ROADMAP.md Phase 11 #53 - the owner reported on 2026-09-15 that
    no real map was displaying on any page, which was accurate: #53 had
    removed the embed entirely, leaving only the SVG and an outbound
    link).

    That removal was well-reasoned - an iframe's `load` event fires even
    when navigation is blocked, so the "reveal only on successful load"
    fallback it replaced never caught the failure it existed to hide.
    This restores a real map while keeping that lesson: **no load
    detection is attempted at all**. The SVG sits permanently underneath
    at `.map-fallback`, so the honest floor is always painted; the iframe
    simply covers it when it renders. Nothing has to guess whether a
    cross-origin frame succeeded.

    OpenStreetMap's export embed is the default because it needs no API
    key and no billing account. Google's Maps Embed API is used instead
    only when a real key is configured - see config/maps.yaml.

    Returns None when a region has no lat/lon rather than guessing a
    location, same as build_region_map_link_url().
    """
    lat, lon = region.get("lat"), region.get("lon")
    if lat is None or lon is None:
        return None
    if maps.get("provider") == "google" and maps.get("google_api_key"):
        return (
            "https://www.google.com/maps/embed/v1/view"
            f"?key={quote(maps['google_api_key'], safe='')}"
            f"&center={lat},{lon}&zoom=13"
        )
    # A small bounding box around the village centre - roughly a 4-5 mile
    # window at this latitude, wide enough to show the neighbouring towns
    # this site actually covers rather than a single street corner.
    pad_lat, pad_lon = 0.045, 0.060
    bbox = f"{lon - pad_lon:.4f},{lat - pad_lat:.4f},{lon + pad_lon:.4f},{lat + pad_lat:.4f}"
    return (
        "https://www.openstreetmap.org/export/embed.html"
        f"?bbox={quote(bbox, safe=',')}&layer=mapnik&marker={lat},{lon}"
    )


def build_region_map_link_url(region: dict) -> str | None:
    """A plain, clickable Google Maps link centered on the region's
    coordinates - real streets, pan/zoom, no API key or Google Cloud
    billing account required.

    This used to be an `<iframe>` embed (`maps.google.com/maps?
    q=...&output=embed`) with a client-side "reveal on successful load"
    fallback (ROADMAP.md Phase 11 #53's original ask). Built and tested
    that against the real generated site with Playwright before shipping
    it, per this project's own discipline of verifying rather than
    assuming - and it doesn't work: an iframe's `load` event fires once
    the browser finishes navigating the frame *at all*, including to an
    error/blocked page, which is indistinguishable from a real map from
    the parent document (cross-origin, so its content can't be
    inspected). Confirmed directly: in this sandbox, where the request is
    proxy-blocked, the iframe still reported `loaded`, revealing the
    exact broken box the fallback was built to prevent - the fix didn't
    fix anything.
    A plain outbound link has no such failure mode: it either opens a
    real map when clicked or it doesn't, with no false-positive
    "looks fine" state in between. The reliable inline-SVG region map
    (item 17, `build_region_map`) is the primary visual now; this is a
    small link next to it, not the page's largest element.
    Returns None when a region has no lat/lon rather than guessing one.
    """
    lat, lon = region.get("lat"), region.get("lon")
    if lat is None or lon is None:
        return None
    return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"


def build_guide_faq(region: dict, region_base_url: str) -> list[dict]:
    """Real, honest FAQ content for a guide page (ROADMAP.md Phase 11 #22
    follow-up) - about how the site itself works, not fabricated facts
    about specific venues, hours, or prices. FAQPage schema requires the
    answer text to also be visible on the page (Google's own guidance),
    so this list is rendered as real HTML in region.html.j2 and the exact
    same text is what build_faq_json_ld() embeds - never two versions of
    the same answer that could drift apart.
    """
    weekend_url = region_base_url + "this-weekend/"
    submit_url = "https://github.com/randerson-23/agent-business/issues/new?template=event-submission.yml"
    sponsor_url = SITE_BASE_URL + "sponsor/"
    return [
        {
            "question": "How current is this guide?",
            "answer": (
                "It's regenerated automatically from the village, library, "
                "and park district's own listings, typically several times "
                "a week - not a one-time write-up that goes stale."
            ),
        },
        {
            "question": "Is this every event or business, or just what's listed here?",
            "answer": (
                "Only what the linked public sources publish. For full "
                "details, hours, or anything not listed here, check the "
                "official page each item links to."
            ),
        },
        {
            "question": f"How do I see what's happening in {region['name']} this specific weekend?",
            "answer": (
                f'See the <a href="{weekend_url}">weekend view</a>, which '
                f"only shows items with a known date in the coming "
                f"Friday-Sunday."
            ),
        },
        {
            "question": "Can I add an event, or suggest a business for the directory?",
            "answer": (
                f'Yes - <a href="{submit_url}">submit an event</a> and a '
                f"person reviews it before it goes live, or a business "
                f'owner can <a href="{sponsor_url}">inquire about a listing</a>.'
            ),
        },
    ]


def build_faq_json_ld(faq_items: list[dict]) -> str:
    """schema.org/FAQPage structured data for build_guide_faq()'s items.
    Answer text here must exactly match what's rendered visibly on the
    page - Google's FAQPage guidance treats hidden-only FAQ markup as
    unreliable, so this is never the only place the Q&A exists.
    """
    payload = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["question"],
                "acceptedAnswer": {"@type": "Answer", "text": item["answer"]},
            }
            for item in faq_items
        ],
    }
    return json_for_script(payload)


def build_freshness_json_ld(region: dict, canonical_url: str, now: datetime) -> str:
    """A minimal WebPage node carrying `dateModified` (ROADMAP.md Phase
    11 #28) - a freshness signal both AI citation and human trust key on;
    content updated within 30 days earns roughly 3.2x more AI citations
    per the research behind item 22, and this site rebuilds weekly at
    minimum. Deliberately independent of build_event_json_ld's Event
    graph below (which is None when nothing has a resolved date) - a
    page's freshness is worth signaling even with zero dated events.

    `isPartOf` links every region page's WebPage node back to one
    consistent WebSite entity (SITE_NAME) - entity-naming audit,
    ROADMAP.md Phase 11 #22 follow-up. Without it, a search/AI crawler
    has to infer "these are all the same site" purely from repeated
    title-string matches; this states it directly.

    The WebSite's `publisher` is a reference (`@id` only) to the
    Organization entity fully defined on the About page
    (build_organization_json_ld, item 99) - who publishes this, not
    just what the site is called, is the entity-authority signal the
    item 98 correction found actually decides AI citation.
    """
    payload = {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": f"{region['name']} — {SITE_NAME}",
        "url": canonical_url,
        "dateModified": now.isoformat(),
        "isPartOf": {
            "@type": "WebSite",
            "name": SITE_NAME,
            "url": SITE_BASE_URL,
            "publisher": {"@id": ORGANIZATION_ID},
        },
    }
    return json_for_script(payload)


def build_organization_json_ld() -> str:
    """The Organization entity every other page's WebSite node points at
    by `@id` (ROADMAP.md Phase 11 #99) - fully defined only here, on the
    About page, matching the standard schema.org pattern for one entity
    referenced across many pages rather than re-declared on each.

    Deliberately no `logo` or `sameAs`: neither exists yet (no logo
    asset in this repo, no real social/directory profile), and
    inventing either would break the same never-fabricate-a-fact
    discipline every other structured-data function in this file holds
    itself to.

    `founder` added 2026-09-22 (ROADMAP.md item 130) - the same real
    name now on the About page's own prose, not a separate invention.
    This is exactly the "who publishes this" entity-authority signal
    item 99's own docstring above says AI citation actually runs on;
    an anonymous Organization node was a weaker version of the same
    anonymity problem item 130 named for the visible page text.
    """
    payload = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "@id": ORGANIZATION_ID,
        "name": SITE_NAME,
        "url": SITE_BASE_URL,
        "founder": {"@type": "Person", "name": "Ryan Anderson"},
    }
    return json_for_script(payload)


def event_anchor_id(event: dict) -> str:
    """A stable, citable fragment id for one event card (ROADMAP.md item
    228): "ev-<title-slug>-<yyyy-mm-dd>", the same for the same event and
    date on every rebuild. An agent quoting an event can then cite this
    site's card rather than the source's page. Undated items get the slug
    alone."""
    slug = re.sub(r"[^a-z0-9]+", "-", (event.get("title") or "").lower()).strip("-")[:60].rstrip("-") or "event"
    day = (event.get("date_iso") or "")[:10]
    return f"ev-{slug}-{day}" if day else f"ev-{slug}"


def event_date_label(date_iso: str | None) -> str | None:
    """"Sat, Oct 4" for a card's visible date (ROADMAP.md item 234): the
    weekday lets a reader, or an agent quoting the card, catch a wrong
    date at a glance (item 219's lesson). The label is the date alone; the
    start time is a separate `time_label` (item 268). That used to be left
    out because ICS times parsed as naive UTC and could read five hours
    off; items 238 and the RSS fix that followed it made times local and
    checked, so the card now shows them."""
    if not date_iso:
        return None
    try:
        day = date.fromisoformat(date_iso[:10])
    except ValueError:
        return None
    return day.strftime("%a, %b %-d")


def prepare_event_cards(blocks: list[dict]) -> None:
    """Set `anchor_id` and `date_label` on every event card about to be
    rendered on one page. Ids are deduplicated within the page (a repeat
    gets "-2", "-3"), since an HTML id must be unique there; recomputed on
    every render, so the same event object can appear on several pages."""
    seen: dict[str, int] = {}
    for block in blocks:
        for event in block.get("events", []):
            base = event_anchor_id(event)
            seen[base] = seen.get(base, 0) + 1
            event["anchor_id"] = base if seen[base] == 1 else f"{base}-{seen[base]}"
            event["date_label"] = event_date_label(event.get("date_iso"))
            # ROADMAP.md item 268: the start time beside the date, and the
            # card text without the date-and-time header that library feeds
            # put at the start of a description (it would repeat both).
            event["time_label"] = event_time_label(event.get("date_iso"))
            event["card_detail"] = strip_description_header(event.get("detail"))
        merge_repeated_sessions(block.get("events", []))


SESSION_MERGE_DAYS = 7


# ROADMAP.md item 467: local abbreviations expanded before titles are compared.
TITLE_ABBREVIATIONS = {
    "fol": "friends of the library",
    "ahml": "arlington heights memorial library",
    "mppl": "mount prospect public library",
    "dppl": "des plaines public library",
    "ppl": "palatine public library",
    "itpl": "indian trails public library",
    "pd": "park district",
}
_TITLE_FILLER = {"the", "of", "a", "an", "and", "at", "in", "on", "for", "with", "book", "books", "annual", "day", "2026"}


def _title_words(title: str, keep_order: bool = False) -> list[str]:
    words = re.sub(r"[^a-z0-9]+", " ", title.lower()).split()
    expanded = " ".join(TITLE_ABBREVIATIONS.get(w, w) for w in words).split()
    if keep_order:
        return expanded
    return [w for w in expanded if w not in _TITLE_FILLER]


def _merge_consecutive_day_listings(events: list[dict]) -> None:
    """Item 467: the same event listed under two titles on consecutive days at
    the same venue ("Friends of the Library Fall Sale" Sat, "FOL Fall Book
    Sale" Sun) becomes one card. Matches only when, after expanding local
    abbreviations and dropping filler words, one title's words are all in the
    other's and at least three words remain."""
    live = [e for e in events if e.get("date_iso") and e.get("attendable") is not False and not e.get("sponsored_by") and not e.get("merged_away")]
    live.sort(key=lambda e: e["date_iso"])
    for i, first in enumerate(live):
        if first.get("merged_away"):
            continue
        words_a = set(_title_words(first.get("title") or ""))
        venue = (first.get("venue") or first.get("source") or "").lower()
        if len(words_a) < 3 or not venue:
            continue
        for second in live[i + 1:]:
            if second.get("merged_away") or second is first:
                continue
            try:
                gap = (date.fromisoformat(second["date_iso"][:10]) - date.fromisoformat(first["date_iso"][:10])).days
            except ValueError:
                continue
            if gap > 1:
                break
            if gap != 1 or (second.get("venue") or second.get("source") or "").lower() != venue:
                continue
            words_b = set(_title_words(second.get("title") or ""))
            if len(words_b) >= 3 and (words_a <= words_b or words_b <= words_a):
                sessions = first.get("sessions") or [{
                    "label": " ".join(p for p in (datetime.fromisoformat(first["date_iso"]).strftime("%a"), first.get("time_label")) if p),
                    "ics_href": first.get("ics_href"), "google_calendar_url": first.get("google_calendar_url"), "anchor_id": first.get("anchor_id"), "date_iso": first["date_iso"],
                }]
                sessions.append({
                    "label": " ".join(p for p in (datetime.fromisoformat(second["date_iso"]).strftime("%a"), second.get("time_label")) if p),
                    "ics_href": second.get("ics_href"), "google_calendar_url": second.get("google_calendar_url"), "anchor_id": second.get("anchor_id"), "date_iso": second["date_iso"],
                })
                first["sessions"] = sessions
                second["merged_away"] = True


RUN_MIN_DAYS = 4  # ROADMAP.md item 490


def _merge_as_run(group: list[dict]) -> bool:
    """Item 490: the same title at the same venue on RUN_MIN_DAYS or more
    consecutive days, or on consecutive days with no time at all (an all-day
    listing), is one card "through Sat Nov 28" with one all-day calendar
    entry spanning the dates. True when the group was merged this way."""
    try:
        days = sorted({date.fromisoformat(e["date_iso"][:10]) for e in group})
    except ValueError:
        return False
    run = [days[0]]
    for d in days[1:]:
        if (d - run[-1]).days != 1:
            break
        run.append(d)
    members = [e for e in group if date.fromisoformat(e["date_iso"][:10]) in run]
    all_day = all(e["date_iso"][11:16] in ("", "00:00") for e in members)
    if not (len(run) >= RUN_MIN_DAYS or (len(run) >= 2 and all_day)):
        return False
    primary = members[0]
    last = run[-1]
    span = dict(primary, date_iso=f"{run[0].isoformat()}T00:00:00", end_iso=f"{(last + timedelta(days=1)).isoformat()}T00:00:00")
    primary["_own_cal"] = (primary.get("ics_href"), primary.get("google_calendar_url"))
    primary["ics_href"] = build_ics_data_uri(span)
    primary["google_calendar_url"] = build_google_calendar_url(span, event_location_text(primary))
    primary["run_through"] = last.isoformat()
    primary["run_label"] = f"through {last.strftime('%a %b %-d')}"
    for e in members[1:]:
        e["merged_away"] = True
    return True


def merge_repeated_sessions(events: list[dict]) -> None:
    """ROADMAP.md item 381: events with the same normalised title and venue
    inside one week render as ONE card listing every session. The first
    session keeps the card and gets `sessions` (label, calendar link, anchor
    for each); the rest are flagged `merged_away` so the template skips
    them. Nothing is removed, so JSON-LD, events.json and the calendar feed
    still carry one Event per session. Flags are reset on every call because
    one event object is rendered on several pages."""
    groups: dict[tuple, list[dict]] = {}
    for event in events:
        event.pop("merged_away", None)
        event.pop("sessions", None)
        if "run_through" in event:  # item 490: restore the listing's own calendar links before re-merging
            event.pop("run_through")
            event.pop("run_label", None)
            event["ics_href"], event["google_calendar_url"] = event.pop("_own_cal", (event.get("ics_href"), event.get("google_calendar_url")))
        if not event.get("date_iso") or event.get("attendable") is False or event.get("sponsored_by"):
            continue
        key = (" ".join(_title_words(event.get("title") or "", keep_order=True)), (event.get("venue") or event.get("source") or "").lower())
        groups.setdefault(key, []).append(event)
    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda e: e["date_iso"])
        try:
            first_day = date.fromisoformat(group[0]["date_iso"][:10])
            members = [e for e in group if (date.fromisoformat(e["date_iso"][:10]) - first_day).days < SESSION_MERGE_DAYS]
        except ValueError:
            continue
        if _merge_as_run(group):  # item 490: an exhibit or month-long challenge
            continue
        if len(members) < 2:
            continue
        primary = members[0]
        primary["sessions"] = [
            {
                "label": " ".join(p for p in (datetime.fromisoformat(e["date_iso"]).strftime("%a"), e.get("time_label")) if p),
                "ics_href": e.get("ics_href"),
                "google_calendar_url": e.get("google_calendar_url"),  # item 462
                "anchor_id": e.get("anchor_id"),
                "date_iso": e["date_iso"],
            }
            for e in members
        ]
        for e in members[1:]:
            e["merged_away"] = True
    _merge_consecutive_day_listings(events)



def build_event_json_ld(blocks: list[dict], page_url: str | None = None, region: dict | None = None) -> str | None:
    """schema.org/Event structured data for fetched events that have a
    real date (not the evergreen resource listings, and not an
    undated item - an "Event" with no date isn't a meaningful event,
    and some of these blocks are filtered views like /free that merge
    evergreen entries in alongside real events; date_iso is what tells
    them apart here). Returns None when there's nothing to embed rather
    than emitting an empty, pointless script block.

    `location` comes from schema_location() (ROADMAP.md item 238): the
    source's configured venue, else the town, never an invented address.
    """
    events = [e for b in blocks for e in b["events"] if e.get("title") and e.get("url") and e.get("date_iso")]
    if not events:
        return None
    graph = []
    for e in events:
        entry = {
            "@type": "Event",
            "name": e["title"],
            "url": e["url"],
            "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
        }
        # ROADMAP.md item 228: point `url` at this page's own card so a
        # citation lands here, and keep the source's page in `sameAs` -
        # it still gets the credit and the click-out stays one tap away.
        if page_url and e.get("anchor_id"):
            entry["url"] = f"{page_url}#{e['anchor_id']}"
            entry["sameAs"] = e["url"]
        if e.get("detail"):
            entry["description"] = e["detail"]
        if e.get("date_iso"):
            entry["startDate"] = schema_start_date(e["date_iso"])
        entry["location"] = schema_location(e, region)
        if "free" in (e.get("tags") or []):
            entry["isAccessibleForFree"] = True
        if e.get("sponsored_by"):
            entry["sponsor"] = {"@type": "Organization", "name": e["sponsored_by"]}
        graph.append(entry)
    payload = {"@context": "https://schema.org", "@graph": graph}
    # Escape "</" so an event title/description containing it can't break
    # out of the <script> tag it's embedded in.
    return json_for_script(payload)


TITLE_LIMIT = 65
DESCRIPTION_LIMIT = 160


def top_pick_titles(events: list[dict], limit: int = 3) -> list[str]:
    """Up to `limit` distinct real titles from attendable, unpaid events, the
    most family-relevant first, soonest on ties (ROADMAP.md item 310)."""
    ranked = sorted(
        (e for e in events if e.get("title") and e.get("attendable", True) and not e.get("sponsored_by")),
        key=lambda e: (-family_relevance(e), e.get("date_iso") or "9999"),
    )
    titles: list[str] = []
    for e in ranked:
        title = e["title"].strip()
        if title not in titles:
            titles.append(title)
        if len(titles) == limit:
            break
    return titles


def build_search_meta(name: str, state: str, events: list[dict], *, when: str, date_range: str | None = None) -> dict | None:
    """Title and description that match how people search (ROADMAP.md item
    310): "Things to Do in Mount Prospect, IL This Weekend (Oct 16-18)" and
    "23 things to do Oct 16-18: A, B, C and more, from the village, library and
    park district." The title is at most TITLE_LIMIT characters before the brand
    (the date range goes first when it is too long), the description at most
    DESCRIPTION_LIMIT (picks are dropped from the end), and None when there is
    nothing to count so the caller keeps its plain wording."""
    plain = [e for e in events if e.get("attendable", True) and not e.get("sponsored_by")]
    count = len(plain)
    if count == 0:
        return None
    base = f"Things to Do in {name}, {state}{': ' if when.startswith('Events') else ' '}{when}"
    title = f"{base} ({date_range})" if date_range and len(base) + len(date_range) + 3 <= TITLE_LIMIT else base
    span = date_range or ("this week" if "Week" in when else "this weekend")
    lead = f"{count} thing{'s' if count != 1 else ''} to do {span}"
    tail = ", from the village, library and park district."
    picks = top_pick_titles(plain)
    while True:
        body = ", ".join(picks) + (" and more" if len(plain) > len(picks) else "")
        desc = f"{lead}: {body}{tail}" if picks else f"{lead}{tail}"
        if len(desc) <= DESCRIPTION_LIMIT or not picks:
            break
        picks = picks[:-1]
    if len(desc) > DESCRIPTION_LIMIT:
        desc = desc[: DESCRIPTION_LIMIT - 1].rstrip(" ,;") + "…"
    return {"title": title, "description": desc, "h1": f"Things to do in {name} {when.lower()}"}


def build_hub_weekend_description(town_names: list[str], sections: list[dict], date_range: str) -> str:
    """The hub weekend page's meta description (item 310): the real count, the
    towns and the date range, at most DESCRIPTION_LIMIT characters; plain
    wording when nothing is dated."""
    count = sum(1 for s in sections for e in s["events"] if e.get("attendable", True) and not e.get("sponsored_by"))
    towns = _join_names(sorted(town_names)) if town_names else "the northwest suburbs"
    if count == 0:
        return f"Things to do this weekend in {towns}: everything with a known date, across every town, in one place."[:DESCRIPTION_LIMIT]
    desc = f"{count} things to do this weekend{f' ({date_range})' if date_range else ''} in {towns}, from the village, library and park district calendars."
    return desc if len(desc) <= DESCRIPTION_LIMIT else desc[: DESCRIPTION_LIMIT - 1].rstrip(" ,;") + "…"


LOCAL_OFFERS_PATH = CONFIG_DIR / "local_offers.yaml"
OFFER_FORM_URL = "https://github.com/randerson-23/agent-business/issues/new?template=local-offer.yml"  # item 774


def local_offers(region_id: str, today: date, path: Path | None = None) -> list[dict]:
    """ROADMAP.md item 772: a town's merged, still-valid local offers from
    config/local_offers.yaml, soonest-ending first. Never picks."""
    path = path or LOCAL_OFFERS_PATH
    data = (load_yaml(path) if path.exists() else {}) or {}
    out = []
    for o in data.get("offers") or []:
        if not isinstance(o, dict) or o.get("region_id") != region_id:
            continue
        try:
            until = date.fromisoformat(str(o.get("until")))
        except ValueError:
            continue
        url = safe_http_url(str(o.get("url") or ""))
        if until >= today and url and o.get("business") and o.get("offer"):
            out.append({"business": str(o["business"]), "offer": str(o["offer"])[:120], "url": url,
                        "until": until, "until_label": f"{until.strftime('%b')} {until.day}"})
    out.sort(key=lambda o: o["until"])
    return out


def render_region_page(
    region_cfg: dict,
    blocks: list[dict],
    sponsor: dict,
    evergreen: list[dict],
    now: datetime,
    *,
    heading: str | None = None,
    subheading: str | None = None,
    search_meta: dict | None = None,
    empty_message: str | None = None,
    empty_cta_url: str | None = None,
    empty_cta_label: str | None = None,
    nav_current: str = "all",
    canonical_suffix: str = "",
    og_title: str | None = None,
    guides_url: str | None = None,
    directory_url: str | None = None,
    things_to_do_url: str | None = None,
    weather: list[dict] | None = None,
    newsletter: dict | None = None,
    editors_pick: dict | None = None,
    analytics: dict | None = None,
    answer_block: str | None = None,
    include_faq: bool = False,
    map_link_url: str | None = None,
    map_embed_url: str | None = None,
    nearby_regions: list[dict] | None = None,
    region_map: dict | None = None,
    days_off: list[dict] | None = None,
    days_off_sponsor: dict | None = None,
    camp_links: list[dict] | None = None,
    nye_events: list[dict] | None = None,
    closures: list[dict] | None = None,
    live_status: list[dict] | None = None,
    registration_lines: list[dict] | None = None,
    build_scope_end_iso: str | None = None,
    stale_empty_message: str | None = None,
    empty_follow_url: str | None = None,
    empty_follow_label: str | None = None,
    coming_up: list[dict] | None = None,
    welcome_guide: bool = False,
    answer_box: list[dict] | None = None,
    winter_panel: dict | None = None,
) -> str:
    env = get_template_env()
    template = env.get_template("region.html.j2")
    all_events_flat = [e for b in blocks for e in b["events"]] + evergreen
    region = region_cfg["region"]
    region_base_url = SITE_BASE_URL + region["id"] + "/"
    canonical_url = region_base_url + canonical_suffix
    faq = build_guide_faq(region, region_base_url) if include_faq else None
    # Distinct <title>/description per view (not just per region) so
    # search engines don't see four near-duplicate pages - the whole
    # point of shipping linkable date/price-scoped views in the first
    # place. Computed here rather than with string concatenation in the
    # template, which gets unreadable fast once quotes have to nest.
    page_title = f"{heading} — {SITE_NAME}" if heading else f"{region['name']} ({region['zip']}) — {SITE_NAME}"
    page_description = subheading or f"What's happening in {region['name']}, {region['state']} ({region['zip']}): {region['tagline']}"
    if search_meta:
        page_title = f"{search_meta['title']} | {SITE_NAME}"
        page_description = search_meta["description"]
    # ROADMAP.md item 163: dateModified below is machine-only; this is the
    # human-readable half of the same freshness claim, in the region's own
    # local date rather than a UTC timestamp - "last checked" (what's
    # actually true - this build did run) rather than "last updated"
    # (which would imply content changed, unverified here).
    last_checked_label = region_local_date(region, now).strftime("%A, %B %-d")
    prepare_event_cards(blocks)
    return template.render(
        region=region,
        issue_date=now.strftime("%B %d, %Y"),
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        sponsor=sponsor,
        blocks=blocks,
        evergreen=evergreen,
        available_tags=all_tags_present(all_events_flat),
        canonical_url=canonical_url,
        event_json_ld=build_event_json_ld(blocks, page_url=canonical_url, region=region),
        events_json_url=region_base_url + "events.json",
        feed_url=region_base_url + "feed.xml",
        freshness_json_ld=build_freshness_json_ld(region, canonical_url, now),
        answer_block=answer_block,
        last_checked_label=last_checked_label,
        coming_up=coming_up or [],  # item 600
        answer_box=answer_box or [],  # item 604
        local_offers=local_offers(region["id"], now.astimezone(LOCAL_TZ).date()),  # item 772
        offer_form_url=OFFER_FORM_URL,
        winter_panel=winter_panel,  # item 311
        winter_outdoors_in_season=winter_outdoors_season(now) and bool(region_cfg.get("winter_outdoors")),
        welcome_guide=welcome_guide,
        map_link_url=map_link_url,
        map_embed_url=map_embed_url,
        nearby_regions=nearby_regions,
        region_map=region_map,
        days_off=days_off,
        days_off_sponsor=days_off_sponsor,
        camp_links=camp_links or [],
        nye_events=nye_events,
        nye_hub_url=SITE_BASE_URL + "new-years-eve/",
        now_year=nye_season_year(now.astimezone(LOCAL_TZ).date()),
        og_title=og_title,
        closures=closures,
        registration_lines=registration_lines or [],  # items 328/460
        live_status=live_status or [],
        election_line=election_day_line(now),
        faq=faq,
        faq_json_ld=build_faq_json_ld(faq) if faq else None,
        heading=heading,
        subheading=subheading,
        empty_message=empty_message,
        empty_cta_url=empty_cta_url,
        empty_cta_label=empty_cta_label,
        nav_current=nav_current,
        region_base_url=region_base_url,
        calendar_ics_url=region_base_url + "calendar.ics",
        page_title=page_title,
        page_description=page_description,
        hub_url=SITE_BASE_URL,
        guides_url=guides_url,
        directory_url=directory_url,
        things_to_do_url=things_to_do_url,
        weather=weather,
        newsletter=newsletter,
        editors_pick=editors_pick,
        analytics=analytics,
        og_image_url=SITE_BASE_URL + "og/" + region["id"] + ".png",
        trick_or_treat_in_season=is_trick_or_treat_season(now),
        leaf_pickup_in_season=is_leaf_pickup_season(now),
        give_in_season=is_give_season(now.astimezone(LOCAL_TZ).date()),
        nye_in_season=nye_in_season(now.astimezone(LOCAL_TZ).date()),
        holiday_in_season=is_holiday_season(now),
        winter_in_season=winter_break_season(now),
        january_in_season=january_season(now),  # item 754
        build_scope_end_iso=build_scope_end_iso,
        stale_empty_message=stale_empty_message,
        empty_follow_url=empty_follow_url,
        empty_follow_label=empty_follow_label,
    )


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in miles - region-to-region distance is fixed
    (unlike the client-side "distance from you" feature), so it's safe to
    compute once at build time and bake the result into the page.
    """
    r = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def build_region_map(region_summaries: list[dict]) -> dict | None:
    """Region-level inline-SVG map for the hub (ROADMAP.md Phase 11 #17) -
    a simple equirectangular projection of each region's lat/lon (already
    in config for the "distance from you" feature) onto a small canvas.
    Not a real map - good enough to show relative position/spacing
    between covered towns without a tile provider, API key, JS library,
    or rate limit. Needs at least 2 regions with real coordinates to mean
    anything; returns None otherwise so the hub omits the block instead
    of drawing a single dot.
    """
    points = [r for r in region_summaries if r.get("lat") is not None and r.get("lon") is not None]
    if len(points) < 2:
        return None

    lats = [p["lat"] for p in points]
    lons = [p["lon"] for p in points]
    lat_min, lat_max = min(lats), max(lats)
    lon_min, lon_max = min(lons), max(lons)
    # Guard divide-by-zero if every region happens to share a lat or lon.
    lat_span = max(lat_max - lat_min, 0.01)
    lon_span = max(lon_max - lon_min, 0.01)

    width, height, pad = 320, 220, 55
    pins = []
    for p in points:
        x = pad + (p["lon"] - lon_min) / lon_span * (width - 2 * pad)
        # Invert: higher latitude (further north) draws higher on screen.
        y = pad + (lat_max - p["lat"]) / lat_span * (height - 2 * pad)
        pins.append({"name": p["name"], "path": p["path"], "x": round(x, 1), "y": round(y, 1)})

    lines = []
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            miles = _haversine_miles(points[i]["lat"], points[i]["lon"], points[j]["lat"], points[j]["lon"])
            lines.append(
                {
                    "x1": pins[i]["x"], "y1": pins[i]["y"],
                    "x2": pins[j]["x"], "y2": pins[j]["y"],
                    "mid_x": round((pins[i]["x"] + pins[j]["x"]) / 2, 1),
                    "mid_y": round((pins[i]["y"] + pins[j]["y"]) / 2, 1),
                    "miles": round(miles, 1),
                }
            )

    return {"width": width, "height": height, "pins": pins, "lines": lines}


def build_nearby_regions(current: dict, all_regions: list[dict], limit: int = 3) -> list[dict]:
    """Distances from one region to every other region, nearest first
    (ROADMAP.md Phase 11 #52). Multi-location IA best practice is hub ->
    all locations, each location -> hub, *and* cross-links between nearby
    locations - this site already had the first two; a region page's only
    navigation was "back to the hub", so a reader in one town had to
    return to the hub and guess which one was close. Computed once here
    at build time (region-to-region distance is fixed, unlike the
    client-side "distance from you" feature) using the same haversine
    already used for the hub map, then baked into the page as plain
    links - real, crawlable internal links, not client-side JS, which is
    also what actually distributes link equity across region pages
    instead of pooling it all at the hub.
    Returns [] (template omits the block) with fewer than 2 regions
    total, or if a region is missing real coordinates - same "don't draw
    something meaningless" discipline as build_region_map.
    """
    if current.get("lat") is None or current.get("lon") is None:
        return []
    others = [
        r
        for r in all_regions
        if r["id"] != current["id"] and r.get("lat") is not None and r.get("lon") is not None
    ]
    if not others:
        return []
    with_distance = [
        (r, _haversine_miles(current["lat"], current["lon"], r["lat"], r["lon"])) for r in others
    ]
    with_distance.sort(key=lambda pair: pair[1])
    return [
        {"name": r["name"], "path": f"{r['id']}/", "miles": round(miles, 1)}
        for r, miles in with_distance[:limit]
    ]


def weekend_season_banner(halloween: dict | None) -> dict | None:
    """The one-line seasonal link at the top of /this-weekend/ (ROADMAP.md
    item 360): the hub's Halloween banner in miniature, shown exactly when
    that banner is."""
    if not halloween:
        return None
    return {"emoji": "🎃", "text": "Trick-or-treat hours by town", "url": SITE_BASE_URL + "trick-or-treat/"}


def build_halloween_banner(entries: list[dict], now: datetime) -> dict | None:
    """The homepage's Halloween banner (owner request, 2026-10-13: the
    trick-or-treat link sat in the footer, and in October it belongs at the
    very top). Shown from the start of trick-or-treat season through
    Halloween itself, then hidden, since the page's job is done by Nov 1
    even though the footer link stays a few more days. Each town's hours are
    shortened to the time range ("3–7 PM"), with Des Plaines' "no official
    hours" and a not-yet-posted town stated as such, never guessed."""
    if not entries or not is_trick_or_treat_season(now):
        return None
    today = now.astimezone(LOCAL_TZ).date()
    halloween = date(today.year, 10, 31)
    if today > halloween:
        return None
    days = (halloween - today).days
    towns = []
    for e in entries:
        if e.get("hours"):
            short = short_tot_hours(e["hours"])
        elif e.get("no_official_hours"):
            short = "No set hours"
        else:
            short = "Not posted yet"
        note = (e.get("note") or "").lower() if e.get("hours") else ""
        qualifier = "standing" if "standing" in note else "recommended" if "recommended" in note else None
        towns.append({"name": e["region_name"], "hours": short, "post": e.get("village_post"), "qualifier": qualifier})
    if days == 0:
        countdown = "Tonight!"
    elif days == 1:
        countdown = "Tomorrow!"
    else:
        countdown = f"{days} days to go"
    return {"weekday": halloween.strftime("%A"), "countdown": countdown, "towns": towns}


def build_winter_banner(region_summaries: list[dict], now: datetime) -> dict | None:
    """The homepage's small "Kids off school?" strip, Dec 15 - Jan 3 (ROADMAP.md
    item 285's third window), linking each town's winter-break page. It sits
    under the holiday banner while that runs (to Dec 24) and alone after."""
    today = now.astimezone(LOCAL_TZ).date()
    start, end = date(today.year, 12, 15), date(today.year, 1, 3)
    in_window = today >= start or today <= end
    links = [{"name": r["name"], "url": r["path"] + "winter-break/"} for r in region_summaries if r.get("winter_break")]
    return {"links": links} if in_window and links else None


def build_holiday_banner(entries: list[dict], now: datetime) -> dict | None:
    """The homepage's holiday banner (ROADMAP.md item 285): Nov 1 - Dec 24,
    after the Halloween banner's last day, so there is at most one banner at a
    time. Each town shows its confirmed tree-lighting date ("Sat Nov 21") or
    "date TBA", never a guess. `offer` is True through Nov 15, the early-bird
    deadline for holiday-guide business listings."""
    today = now.astimezone(LOCAL_TZ).date()
    if not entries or not (date(today.year, 11, 1) <= today <= date(today.year, 12, 24)):
        return None
    towns, upcoming = [], []
    for e in entries:
        day = _parse_promo_day((e.get("tree") or {}).get("date_iso"))
        if day and day < today:  # item 544: a lighting that has happened leaves the banner
            continue
        towns.append({"name": e["region_name"], "date": day.strftime("%a %b ") + str(day.day) if day else "date TBA"})
        if day:
            upcoming.append((day, e["region_name"]))
    # Item 544: the phone banner's one line, from the soonest upcoming lighting(s).
    nxt = None
    if upcoming:
        first = min(d for d, _ in upcoming)
        names = [n for d, n in upcoming if d == first]
        when = "Today" if first == today else first.strftime("%a %b ") + str(first.day)
        nxt = {"names": _join_names(names), "date": when}
    if nxt:
        compact = f"Tree lightings in {len(entries)} towns, next: {nxt['names']}, {nxt['date']}"
    else:
        compact = f"Holiday events in all {len(entries)} towns"
    return {"towns": towns, "offer": today <= date(today.year, 11, 15), "next": nxt, "compact": compact}


_NOTICE_TITLE = re.compile(
    r"\b(meetings?|board of|meet the board|school board|board agenda|hearing|committee|budget workshop|"
    r"trick[- ]or[- ]treat hours|holiday hours|hours of operation|hours change|modified hours|new hours|special hours|extended hours|"
    r"closed|closure|closing|leaf (?:pickup|collection)|garbage|refuse|collection schedule)\b",
    re.IGNORECASE,
)


def is_notice_title(title: str) -> bool:
    """ROADMAP.md item 425: hours, closures, collection schedules and board
    meetings are notices, never a town's "pick"."""
    return bool(_NOTICE_TITLE.search(title or ""))


def is_homepage_pick(event: dict) -> bool:
    return bool(event.get("title")) and is_pick_worthy(event) and not is_notice_title(event["title"])


def hub_next_up(blocks: list[dict], today: date, limit: int = 2, days: int = 14) -> list[dict]:
    """ROADMAP.md item 342: a town with nothing in the current weekend window
    shows its next dated events (any day in the next `days` days) instead of
    an empty card. Earliest first, attendable, never a paid promotion."""
    end = today + timedelta(days=days)
    found = []
    for block in blocks:
        for e in block["events"]:
            day = _event_day(e)
            if day is None or not (today <= day <= end) or not e.get("attendable", True) or e.get("sponsored_by") or not e.get("title"):
                continue
            if not is_homepage_pick(e):  # item 425: the same floor as the weekend picks
                continue
            found.append(e)
    found.sort(key=lambda e: (e["date_iso"], e["title"]))
    picks = prepare_email_events(found[:limit])
    return [{"emoji": email_event_emoji(e), "title": e["title"], "when": e.get("email_when") or e.get("date") or ""} for e in picks]


def hub_town_picks(weekend_events: list[dict], limit: int = 2) -> list[dict]:
    """ROADMAP.md item 339: a town's next two picks for its homepage card,
    chosen the way the email's "Don't miss" is (most family-relevant
    attendable event, ties to the earlier one), never a paid promotion."""
    pool = [e for e in weekend_events if e.get("attendable", True) and not e.get("sponsored_by") and is_homepage_pick(e)]
    best = sorted(pool, key=lambda e: (-family_relevance(e), e.get("date_iso") or "9999"))[:limit]
    picks = prepare_email_events(best)
    picks.sort(key=lambda e: e.get("date_iso") or "9999")
    return [{"emoji": email_event_emoji(e), "title": e["title"], "when": e.get("email_when") or e.get("date") or ""} for e in picks]


def render_hub_page(
    regions: list[dict],
    region_summaries: list[dict],
    now: datetime,
    newsletter: dict | None = None,
    analytics: dict | None = None,
    stats: dict | None = None,
    contact_email: str | None = None,
    halloween: dict | None = None,
    holiday: dict | None = None,
    winter: dict | None = None,
    picks: list[dict] | None = None,
) -> str:
    env = get_template_env()
    template = env.get_template("hub.html.j2")
    return template.render(
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        region_summaries=region_summaries,
        canonical_url=SITE_BASE_URL,
        newsletter=newsletter,
        analytics=analytics,
        stats=stats,
        og_image_url=SITE_BASE_URL + "og/default.png",
        trick_or_treat_in_season=is_trick_or_treat_season(now),
        leaf_pickup_in_season=is_leaf_pickup_season(now),
        give_in_season=is_give_season(now.astimezone(LOCAL_TZ).date()),
        nye_in_season=nye_in_season(now.astimezone(LOCAL_TZ).date()),
        corrections_cta_url=build_corrections_cta_url(contact_email),
        halloween=halloween,
        holiday=holiday,
        winter=winter,
        picks=picks or [],
        contact_email=contact_email,
    )


def build_celebration_block(region_sections: list[dict]) -> list[dict]:
    """The weekend hub's "Celebrations" block (item 295): events the feeds
    carry that match an open celebration, grouped by celebration name, with
    their town. [] (and no block) when none match."""
    groups: dict[str, list[dict]] = {}
    for section in region_sections:
        for e in section["events"]:
            if e.get("celebration"):
                groups.setdefault(e["celebration"], []).append(
                    {"title": e["title"], "url": e.get("url"), "town": section["region_name"], "date": e.get("date_label") or e.get("date"), "anchor": e.get("anchor_id"), "region_url": section["region_url"]}
                )
    return [{"name": name, "events": events} for name, events in groups.items()]


def render_merged_hub_page(
    region_sections: list[dict],
    now: datetime,
    analytics: dict | None = None,
    *,
    slug: str = "this-weekend",
    heading: str = "This Weekend Near You",
    subheading: str,
    meta_description: str,
    empty_message: str,
    build_scope_end_iso: str | None = None,
    stale_empty_message: str | None = None,
    empty_follow_url: str | None = None,
    empty_follow_label: str | None = None,
    newsletter: dict | None = None,
    signup_headline: str | None = None,
    event_pages: list[dict] | None = None,
    picks: list[dict] | None = None,
    season_banner: dict | None = None,
    og_image_url: str | None = None,
    og_title: str | None = None,
) -> str:
    """A hub-level page merging one date/price-scoped view across every
    region, grouped by region so it's still clear where each one is.
    Originally built for /this-weekend only (ROADMAP.md Phase 11 #26);
    ROADMAP.md item 149 generalized it to also drive /free and /today,
    the same code path with a different predicate feeding
    `region_sections` - see the three call sites in main().
    """
    env = get_template_env()
    template = env.get_template("merged_hub.html.j2")
    prepare_event_cards([{"events": s["events"]} for s in region_sections])
    return template.render(
        region_sections=region_sections,
        celebrations=build_celebration_block(region_sections) if slug == "this-weekend" else None,
        heading=heading,
        subheading=subheading,
        page_title=heading,
        meta_description=meta_description,
        generated_at=now.strftime("%Y-%m-%d %H:%M UTC"),
        canonical_url=SITE_BASE_URL + slug + "/",
        hub_url=SITE_BASE_URL,
        analytics=analytics,
        og_image_url=og_image_url or SITE_BASE_URL + "og/default.png",
        og_title=og_title,
        empty_message=empty_message,
        build_scope_end_iso=build_scope_end_iso,
        stale_empty_message=stale_empty_message,
        empty_follow_url=empty_follow_url,
        empty_follow_label=empty_follow_label,
        slug=slug,
        newsletter=newsletter or {"configured": False},
        signup_headline=signup_headline,
        event_pages=event_pages or [],
        picks=picks or [],
        season_banner=season_banner,
    )


# Open Graph raster size crawlers actually respect (ROADMAP.md Phase 11
# #75) - an SVG won't do here, unlike the favicon/map elsewhere on the
# site, so this is the one place the build needs real image rendering.
OG_IMAGE_SIZE = (1200, 630)

# Mirrors :root's light-mode palette in templates/hub.html.j2 - kept as
# plain RGB tuples here rather than re-parsed from CSS, since this is the
# only other place in the build that needs them.
OG_BG = (246, 239, 225)  # --bg
OG_INK = (43, 35, 24)  # --ink
OG_MUTED = (118, 106, 88)  # --muted
OG_ACCENT = (82, 107, 63)  # --accent
OG_ACCENT_2 = (193, 122, 61)  # --accent-2
OG_CARD = (234, 233, 233)


def _wrap_og_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


@lru_cache(maxsize=None)
def _og_font(filename: str, size: int) -> ImageFont.FreeTypeFont:
    """Cached so build_og_images()'s one-call-per-region loop doesn't
    re-read and re-parse the same ~1.5MB of font files from disk on every
    region - the font objects themselves are read-only once loaded, so
    reuse across calls is safe.
    """
    return ImageFont.truetype(str(FONTS_DIR / filename), size)


def render_og_image(title: str, subtitle: str) -> Image.Image:
    """A build-time 1200x630 Open Graph image, one per region plus one
    default, rendered from the same palette as the site's own CSS so a
    link post into a local Facebook group doesn't show up as the grey box
    a missing og:image renders as. Uses the DejaVu Sans bundled under
    assets/fonts/ (see LICENSE-DejaVu.txt there) rather than a system font,
    so the result doesn't depend on what happens to be installed on
    whichever runner builds the site.
    """
    width, height = OG_IMAGE_SIZE
    img = Image.new("RGB", (width, height), OG_BG)
    draw = ImageDraw.Draw(img)

    wordmark_font = _og_font("DejaVuSans-Bold.ttf", 30)
    title_font = _og_font("DejaVuSans-Bold.ttf", 64)
    subtitle_font = _og_font("DejaVuSans.ttf", 32)

    margin = 80
    draw.ellipse([margin, 66, margin + 26, 92], fill=OG_ACCENT)
    draw.text((margin + 40, 60), "WITHIN TEN", font=wordmark_font, fill=OG_ACCENT)
    draw.rectangle([margin, 122, margin + 90, 126], fill=OG_ACCENT_2)

    y = 220
    for line in _wrap_og_text(draw, title, title_font, width - 2 * margin)[:2]:
        draw.text((margin, y), line, font=title_font, fill=OG_INK)
        y += 78

    y += 16
    for line in _wrap_og_text(draw, subtitle, subtitle_font, width - 2 * margin)[:2]:
        draw.text((margin, y), line, font=subtitle_font, fill=OG_MUTED)
        y += 44

    draw.rectangle([0, height - 14, width, height], fill=OG_ACCENT)
    return img


WEEKLY_CARD_SIZES: dict[str, tuple[int, int]] = {
    "weekly-square": (1080, 1080),
    "weekly-portrait": (1080, 1350),
    "weekly-pin": (1000, 1500),
}


def _hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def render_weekly_card(size: tuple[int, int], date_range: str, picks: list[dict]) -> Image.Image:
    """The weekly ad and social image (ROADMAP.md items 278 and 216): the
    email's red hero, a yellow date pill and up to three pick cards with the
    email's town colours, drawn with the bundled DejaVu fonts (no emoji, no
    external services). Rendered at 1080x1080, 1080x1350 and 1000x1500."""
    width, height = size
    k = width / 1080
    img = Image.new("RGB", size, _hex_rgb("#ec3013"))
    d = ImageDraw.Draw(img)
    f = lambda name, px: _og_font(name, max(10, round(px * k)))
    m = round(64 * k)
    d.text((m, round(54 * k)), "WITHIN TEN  ·  WEEKEND GUIDE", font=f("DejaVuSans-Bold.ttf", 26), fill=_hex_rgb("#ffe9b3"))
    y = round(104 * k)
    d.text((m, y), "This weekend near you", font=f("DejaVuSans-Bold.ttf", 68), fill=(255, 255, 255))
    y += round(92 * k)
    pill_font = f("DejaVuSans-Bold.ttf", 34)
    pill_w = int(d.textlength(date_range, font=pill_font)) + round(52 * k)
    pill_h = round(58 * k)
    d.rounded_rectangle([m, y + round(6 * k), m + pill_w, y + round(6 * k) + pill_h], radius=pill_h // 2, fill=_hex_rgb("#ffd23f"))
    d.text((m + round(26 * k), y + round(6 * k) + round(9 * k)), date_range, font=pill_font, fill=_hex_rgb("#201e1d"))
    y += pill_h + round(40 * k)

    footer_h = round(96 * k)
    shown = picks[:3]
    if shown:
        gap = round(22 * k)
        card_h = min(round((230 if height / width < 1.2 else 330) * k), (height - footer_h - y - gap * (len(shown) - 1) - round(24 * k)) // len(shown))
        for pick in shown:
            d.rounded_rectangle([m, y, width - m, y + card_h], radius=round(22 * k), fill=(255, 255, 255))
            chip_w, chip_x, chip_y = round(124 * k), m + round(28 * k), y + (card_h - round(138 * k)) // 2
            d.rounded_rectangle([chip_x, chip_y, chip_x + chip_w, chip_y + round(138 * k)], radius=round(16 * k), fill=_hex_rgb(pick["pick_tint"]))
            d.rounded_rectangle([chip_x, chip_y, chip_x + chip_w, chip_y + round(46 * k)], radius=round(16 * k), fill=_hex_rgb(pick["pick_color"]))
            d.rectangle([chip_x, chip_y + round(30 * k), chip_x + chip_w, chip_y + round(46 * k)], fill=_hex_rgb(pick["pick_color"]))
            dow = (pick.get("email_dow") or "WKND")
            d.text((chip_x + chip_w // 2, chip_y + round(23 * k)), dow, font=f("DejaVuSans-Bold.ttf", 24), fill=(255, 255, 255), anchor="mm")
            d.text((chip_x + chip_w // 2, chip_y + round(94 * k)), str(pick.get("email_daynum") or ""), font=f("DejaVuSans-Bold.ttf", 54), fill=_hex_rgb("#201e1d"), anchor="mm")
            tx = chip_x + chip_w + round(32 * k)
            title_font = f("DejaVuSans-Bold.ttf", 38)
            lines = _wrap_og_text(d, pick["title"], title_font, width - m - round(28 * k) - tx)
            if len(lines) > 2:
                lines = lines[:2]
                lines[1] = lines[1].rstrip(".,; ") + "…"
            block_h = len(lines) * round(46 * k) + round(44 * k)
            ty = y + (card_h - block_h) // 2
            for line in lines:
                d.text((tx, ty), line, font=title_font, fill=_hex_rgb("#201e1d"))
                ty += round(46 * k)
            meta = pick["pick_town"] + (f" · {pick['email_clock']}" if pick.get("email_clock") else "")
            d.text((tx, ty + round(4 * k)), meta, font=f("DejaVuSans-Bold.ttf", 28), fill=_hex_rgb(pick["pick_color"]))
            y += card_h + gap
    d.text((width // 2, height - footer_h // 2), "withintenmiles.com", font=f("DejaVuSans-Bold.ttf", 36), fill=(255, 255, 255), anchor="mm")
    return img


TOT_AD_SIZES: dict[str, tuple[int, int]] = {
    "tot-square": (1080, 1080),
    "tot-portrait": (1080, 1350),
    "tot-story": (1080, 1920),
}


def tot_ad_rows(entries: list[dict]) -> tuple[list[dict], str | None]:
    """ROADMAP.md item 344: one row per town for the Halloween ad image -
    the posted or standing hours exactly as the page shows them (short form
    when every town shares one date), "standing" when the region config
    carries a note, and the shared date line. Only what the configs say."""
    dates = {tot_hours_date(e.get("hours")) for e in entries if e.get("hours")}
    common = next(iter(dates)) if len(dates) == 1 and None not in dates else None
    rows = []
    for e in entries:
        if e.get("hours"):
            hours = short_tot_hours(e["hours"]) if common else e["hours"]
        else:
            hours = "No set hours" if e.get("no_official_hours") else "Not posted yet"
        note = (e.get("note") or "").lower() if e.get("hours") else ""
        qualifier = "standing" if "standing" in note else "recommended" if "recommended" in note else None
        rows.append({"town": e["region_name"], "hours": hours, "qualifier": qualifier})
    return rows, common


def render_tot_ad(size: tuple[int, int], rows: list[dict], common_date: str | None) -> Image.Image:
    """The trick-or-treat ad creative: a night gradient, a pumpkin, the five
    towns' hours as a mini table and "Hours from each village's own page".
    Drawn with the bundled DejaVu fonts - no stock photos, no emoji."""
    width, height = size
    k = width / 1080
    img = Image.new("RGB", size)
    d = ImageDraw.Draw(img)
    top, bottom = _hex_rgb("#0b0613"), _hex_rgb("#3a1a63")
    for y in range(height):
        t = y / max(1, height - 1)
        d.line([(0, y), (width, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    f = lambda name, px: _og_font(name, max(10, round(px * k)))
    m = round(64 * k)
    # Pumpkin: orange body, stem and a plain face.
    cx, cy, r = width - m - round(110 * k), round(150 * k), round(86 * k)
    d.ellipse([cx - r, cy - round(r * 0.85), cx + r, cy + round(r * 0.85)], fill=_hex_rgb("#ff7a00"))
    d.rectangle([cx - round(8 * k), cy - round(r * 0.85) - round(26 * k), cx + round(8 * k), cy - round(r * 0.85) + round(6 * k)], fill=_hex_rgb("#4a7a1a"))
    for ex in (-1, 1):
        d.polygon([(cx + ex * round(34 * k), cy - round(18 * k)), (cx + ex * round(14 * k), cy - round(18 * k)), (cx + ex * round(24 * k), cy - round(46 * k))], fill=_hex_rgb("#0b0613"))
    d.polygon([(cx - round(40 * k), cy + round(22 * k)), (cx + round(40 * k), cy + round(22 * k)), (cx + round(20 * k), cy + round(52 * k)), (cx - round(20 * k), cy + round(52 * k))], fill=_hex_rgb("#0b0613"))

    d.text((m, round(60 * k)), "TRICK-OR-TREAT", font=f("DejaVuSans-Bold.ttf", 60), fill=(255, 255, 255))
    d.text((m, round(134 * k)), "HOURS", font=f("DejaVuSans-Bold.ttf", 60), fill=_hex_rgb("#ffb347"))
    sub = common_date or "Halloween"
    d.text((m, round(212 * k)), sub, font=f("DejaVuSans.ttf", 34), fill=_hex_rgb("#e8dcff"))

    footer_h = round(150 * k)
    table_top = round(290 * k)
    table_bottom = height - footer_h
    n = max(1, len(rows))
    row_h = min(round(150 * k), (table_bottom - table_top) // n)
    for i, row in enumerate(rows):
        y = table_top + i * row_h
        d.rounded_rectangle([m, y + round(6 * k), width - m, y + row_h - round(6 * k)], radius=round(18 * k), fill=_hex_rgb("#1d1033"), outline=_hex_rgb("#6b4aa8"), width=max(1, round(2 * k)))
        d.text((m + round(28 * k), y + row_h // 2), row["town"], font=f("DejaVuSans-Bold.ttf", 38), fill=(255, 255, 255), anchor="lm")
        label = row["hours"] + (f"  ({row['qualifier']})" if row["qualifier"] else "")
        d.text((width - m - round(28 * k), y + row_h // 2), label, font=f("DejaVuSans-Bold.ttf", 36 if not row["qualifier"] else 30), fill=_hex_rgb("#ffb347"), anchor="rm")
    d.text((m, height - footer_h + round(34 * k)), "Hours from each village's own page", font=f("DejaVuSans.ttf", 30), fill=_hex_rgb("#e8dcff"))
    d.text((m, height - footer_h + round(84 * k)), "withintenmiles.com/trick-or-treat", font=f("DejaVuSans-Bold.ttf", 34), fill=(255, 255, 255))
    return img


def build_tot_ads(entries: list[dict], now: datetime) -> dict[str, Image.Image]:
    """The three Halloween ad creatives, in trick-or-treat season only and
    only when at least two towns have hours to show."""
    if not is_trick_or_treat_season(now) or sum(1 for e in entries if e.get("hours")) < 2:
        return {}
    rows, common = tot_ad_rows(entries)
    return {name: render_tot_ad(size, rows, common) for name, size in TOT_AD_SIZES.items()}


def build_weekly_cards(sections: list[dict], date_range: str) -> dict[str, Image.Image]:
    """One image per size from this weekend's picks; {} when there are not
    enough picks to show (fewer than two towns with something to pick)."""
    picks = build_join_picks(sections)
    if not picks or not date_range:
        return {}
    return {name: render_weekly_card(size, date_range, picks) for name, size in WEEKLY_CARD_SIZES.items()}


def _og_size_check(img: Image.Image) -> Image.Image:
    assert img.size == OG_IMAGE_SIZE
    return img


def render_event_og_image(entry: dict, color: str | None = None) -> Image.Image:
    """The share image for one `/e/` page (ROADMAP.md item 412): the town's
    colour bar and a date chip on the left, the title in display case, the
    place and town, and the wordmark."""
    width, height = OG_IMAGE_SIZE
    img = Image.new("RGB", (width, height), OG_BG)
    draw = ImageDraw.Draw(img)
    town_rgb = _hex_rgb(color or EMAIL_TOWN_COLORS[0][0])
    draw.rectangle([0, 0, 24, height], fill=town_rgb)
    margin = 90
    day = datetime.fromisoformat(entry["date_iso"])
    chip_x, chip_y, chip_w = margin, 70, 170
    draw.rectangle([chip_x, chip_y, chip_x + chip_w, chip_y + 56], fill=town_rgb)
    draw.text((chip_x + chip_w // 2, chip_y + 28), day.strftime("%a").upper(), font=_og_font("DejaVuSans-Bold.ttf", 34), fill=(255, 255, 255), anchor="mm")
    draw.rectangle([chip_x, chip_y + 56, chip_x + chip_w, chip_y + 56 + 110], fill=OG_CARD)
    draw.text((chip_x + chip_w // 2, chip_y + 56 + 55), str(day.day), font=_og_font("DejaVuSans-Bold.ttf", 78), fill=OG_INK, anchor="mm")
    draw.text((chip_x + chip_w + 40, chip_y + 12), day.strftime("%B"), font=_og_font("DejaVuSans-Bold.ttf", 44), fill=OG_MUTED)
    clock = event_time_label(entry["date_iso"])
    if clock:
        draw.text((chip_x + chip_w + 40, chip_y + 72), clock, font=_og_font("DejaVuSans.ttf", 36), fill=OG_MUTED)
    title_font = _og_font("DejaVuSans-Bold.ttf", 68)
    y = 270
    for line in _wrap_og_text(draw, display_title(entry["title"]), title_font, width - margin - 80)[:3]:
        draw.text((margin, y), line, font=title_font, fill=OG_INK)
        y += 80
    where = ", ".join(p for p in (entry.get("venue"), entry.get("town")) if p)
    if where:
        draw.text((margin, min(y + 14, height - 110)), where, font=_og_font("DejaVuSans.ttf", 36), fill=OG_MUTED)
    draw.text((margin, height - 62), "WITHIN TEN", font=_og_font("DejaVuSans-Bold.ttf", 28), fill=OG_ACCENT)
    draw.rectangle([24, height - 14, width, height], fill=town_rgb)
    return _og_size_check(img)


def render_weekend_og_image(date_range: str, picks: list[dict], count: int = 0, town_count: int = 0) -> Image.Image:
    """The share card for /this-weekend/ and each archived issue (ROADMAP.md
    item 436): the weekend's dates large, up to three picks each with its town
    colour dot, the wordmark small in a corner. Each pick is {"title",
    "pick_town"?, "pick_color"?}."""
    width, height = OG_IMAGE_SIZE
    img = Image.new("RGB", (width, height), OG_BG)
    draw = ImageDraw.Draw(img)
    margin = 80
    draw.rectangle([0, 0, 24, height], fill=OG_ACCENT)
    draw.text((margin, 56), "THIS WEEKEND", font=_og_font("DejaVuSans-Bold.ttf", 30), fill=OG_MUTED)
    draw.text((width - margin, 56), "WITHIN TEN", font=_og_font("DejaVuSans-Bold.ttf", 30), fill=OG_ACCENT, anchor="ra")
    draw.text((margin, 104), date_range, font=_og_font("DejaVuSans-Bold.ttf", 116), fill=OG_INK)
    y = 262
    title_font = _og_font("DejaVuSans-Bold.ttf", 40)
    town_font = _og_font("DejaVuSans.ttf", 26)
    for pick in picks[:3]:
        color = _hex_rgb(pick.get("pick_color") or EMAIL_TOWN_COLORS[0][0])
        draw.ellipse([margin, y + 10, margin + 30, y + 40], fill=color)
        lines = _wrap_og_text(draw, display_title(pick["title"]), title_font, width - margin - (margin + 56))
        line = lines[0] if lines else ""
        if len(lines) > 1:
            line = line.rstrip(".,; ") + "…"
        draw.text((margin + 56, y), line, font=title_font, fill=OG_INK)
        if pick.get("pick_town"):
            draw.text((margin + 56, y + 50), pick["pick_town"], font=town_font, fill=OG_MUTED)
        y += 106
    footer = weekend_card_footer(count, town_count)
    if footer:
        draw.text((margin, height - 62), footer, font=_og_font("DejaVuSans-Bold.ttf", 28), fill=OG_ACCENT)
    draw.rectangle([24, height - 14, width, height], fill=OG_ACCENT)
    return _og_size_check(img)


def weekend_card_footer(count: int, town_count: int) -> str:
    """Item 443: the reason to tap, from the live counts; "" when there is no count."""
    if count <= 0:
        return ""
    towns = f" in {town_count} town{'s' if town_count != 1 else ''}" if town_count > 0 else ""
    return f"{count} thing{'s' if count != 1 else ''}{towns} \u00b7 free email every Thursday"


_COUNT_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}


def weekend_share_title(first_town: str, count: int, date_range: str) -> str:
    """og:title for /this-weekend/ (item 437): under 60 characters, no site
    name (the card and the domain already say it)."""
    dates = date_range.replace("-", "\u2013")
    title = f"This weekend near {first_town}: {count} things, {dates}"
    if len(title) > 60:
        title = f"This weekend near {first_town}: {count} things"
    if len(title) > 60:
        title = f"This weekend: {count} things, {dates}"
    return title


def issue_share_title(issue_date: str, pick_count: int, town_count: int) -> str:
    """og:title for an archived issue (item 437): "Oct 30\u2013Nov 1: 3 picks
    in five suburbs", under 60 characters."""
    day = datetime.strptime(issue_date, "%Y-%m-%d").date()
    friday, _sat, sunday = weekend_dates(day)
    dates = format_date_range(friday, sunday).replace("-", "\u2013")
    towns = _COUNT_WORDS.get(town_count)
    where = f"in {towns} suburbs" if towns else "in the northwest suburbs"
    what = f"{pick_count} picks " if pick_count else "what\u2019s on "
    return f"{dates}: {what}{where}"


def write_frozen_issue_card(path: Path, date_range: str, picks: list[dict]) -> bool:
    """Item 436: an issue's share card is written once, at its first build, and
    never overwritten, so an old link keeps showing that week's card."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    render_weekend_og_image(date_range, picks).save(path, "PNG", optimize=True)
    return True


def build_page_og_images(towns: list[str], tree_lines: list[str], now: datetime) -> dict[str, Image.Image]:
    """Share images for the seasonal pages (item 412), regenerated each build
    from the same data the pages show."""
    names = _join_names(towns) if towns else "five northwest-suburb towns"
    year = now.year
    return {
        "trick-or-treat": render_og_image(f"Trick-or-Treat Hours {year}", f"Hours, trunk-or-treats and Halloween events in {names}"),
        "santa": render_og_image(f"Santa Near You, {year}", f"Breakfast with Santa and Santa visits in {names}"),
        "holidays": render_og_image(f"Holiday Tree Lightings {year}", " · ".join(tree_lines)[:120] or f"Tree lightings and holiday events in {names}"),
        "give": render_og_image(f"Toy and Coat Drives {year}", f"Drives and volunteering in {names}"),
        "new-years-eve": render_og_image(f"Noon Year's Eve {year}", f"Balloon drops and countdowns at noon in {names}"),
        "leaf-pickup": render_og_image(f"Leaf Pickup {year}", f"What {names} say about fall leaf collection"),
    }


def build_og_images(region_summaries: list[dict]) -> dict[str, Image.Image]:
    images = {"default": render_og_image(SITE_NAME, "Everything worth doing, ten miles out")}
    for r in region_summaries:
        # "several times a week" (not "updated weekly") - matches the
        # cadence every other on-page/GEO surface states (tagline, the
        # answer block, llms.txt), since this image is what a link
        # preview actually shows when a region page is shared - the same
        # inconsistency item 128 just fixed in prose, one rendering
        # surface over.
        images[r["id"]] = render_og_image(r["name"], f"What's happening in {r['name']} — updated several times a week")
    return images


# ROADMAP.md item 205: the same dark-bg/red-"W" mark every template's own
# inline-SVG favicon already draws (viewBox 100, rect fill #201e1d, text
# fill #ec3013, font-weight 800) - rendered as real PNGs here because a
# Web App Manifest's `icons` list needs raster files at fixed sizes, not
# a data URI. Deliberately not reusing OG_BG/OG_ACCENT above: those mirror
# an older palette than the current Modernist one (item 174) the favicon
# and every template's CSS actually use now.
APP_ICON_BG = (0x20, 0x1E, 0x1D)
APP_ICON_ACCENT = (0xEC, 0x30, 0x13)
APP_ICON_SIZES = (192, 512)


def render_app_icon(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size), APP_ICON_BG)
    draw = ImageDraw.Draw(img)
    font = _og_font("DejaVuSans-Bold.ttf", round(size * 0.58))
    bbox = draw.textbbox((0, 0), "W", font=font)
    x = (size - (bbox[2] - bbox[0])) / 2 - bbox[0]
    y = (size - (bbox[3] - bbox[1])) / 2 - bbox[1]
    draw.text((x, y), "W", font=font, fill=APP_ICON_ACCENT)
    return img


def build_app_icons() -> dict[int, Image.Image]:
    return {size: render_app_icon(size) for size in APP_ICON_SIZES}


def build_web_manifest() -> str:
    """docs/manifest.webmanifest (ROADMAP.md item 205) - lets a returning
    reader add the site to their phone's Home Screen as a standalone app.
    Deliberately no service worker: a cache-first one would reintroduce
    the exact stale-/today/ problem items 199/200 just fixed, in a form
    harder to notice, because the reader's device would keep serving an
    old build after the server had a new one.
    """
    manifest = {
        "name": SITE_NAME,
        "short_name": SITE_NAME,
        "start_url": SITE_BASE_URL,
        "display": "standalone",
        "background_color": "#f3f2f2",
        "theme_color": "#ec3013",
        "icons": [
            {"src": f"icons/icon-{size}.png", "sizes": f"{size}x{size}", "type": "image/png"}
            for size in APP_ICON_SIZES
        ],
    }
    return json.dumps(manifest, indent=2) + "\n"


# ROADMAP.md item 321: short paths a person can type from a flyer. GitHub
# Pages has no server redirects, so each is a tiny static page (meta refresh,
# canonical to the region page, noindex) and none is in the sitemap.
SHORT_PATHS = {
    "mount-prospect-60056": "mp",
    "arlington-heights-60005": "ah",
    "des-plaines-60016": "dp",
    "palatine-60067": "pal",
    "wheeling-60090": "wh",
    "elk-grove-village-60007": "eg",
}


def short_redirect_target(region_id: str) -> str:
    return f"{SITE_BASE_URL}{region_id}/?utm_source=print&utm_campaign=short"


def render_short_redirect(region_id: str) -> str:
    target = short_redirect_target(region_id)
    canonical = f"{SITE_BASE_URL}{region_id}/"
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Within Ten</title>"
        '<meta name="robots" content="noindex">'
        f'<link rel="canonical" href="{canonical}">'
        f'<meta http-equiv="refresh" content="0; url={escape(target)}">'
        f'</head><body><p><a href="{escape(target)}">Continue to this weekend\'s events</a></p></body></html>\n'
    )


LINK_HEALTH_PATH = ROOT / "data" / "link_health.json"
LINK_CANDIDATES_PATH = ROOT / "data" / "link_candidates.json"
LINK_CHECK_DAYS = 14


def load_link_health(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or LINK_HEALTH_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _event_day(event: dict) -> date | None:
    try:
        return datetime.fromisoformat(event["date_iso"]).date() if event.get("date_iso") else None
    except ValueError:
        return None


def annotate_registration(blocks: list[dict], today: date) -> None:
    """ROADMAP.md item 327: `reg_badge` on an event whose registration-opens
    date is known - "Sign-up opens Wed, Oct 21" until that date, then
    "Sign-up open" until the event."""
    for block in blocks:
        for event in block["events"]:
            opens = event.get("registration_opens")
            day = _event_day(event)
            if not opens or day is None or today > day:
                event.pop("reg_badge", None)
                if event.get("registration_required") and (day is None or today <= day):  # item 599
                    event["reg_badge"] = "Registration required"
                continue
            opens_date = date.fromisoformat(opens)
            if event.get("registration_kind") == "deadline":  # item 636: "Register by", gone once it passes
                if opens_date >= today:
                    event["reg_badge"] = f"Register by {opens_date.strftime('%a, %b %-d')}"
                else:
                    event.pop("reg_badge", None)
                continue
            event["reg_badge"] = f"Sign-up opens {opens_date.strftime('%a, %b %-d')}" if opens_date > today else "Sign-up open"


# ROADMAP.md item 334: publishers' ALL-CAPS titles read as shouting in an email
# or on a card. Title-cased for display only; the stored title and the
# JSON-LD name keep the publisher's own text.
_KEEP_UPPER = frozenset({"ESL", "STEM", "STEAM", "LEGO", "AARP", "DIY", "CPR", "PTA", "PTO", "MS", "AI", "USA", "HS", "DJ", "LGBTQ", "ASL", "GED", "IL",
                         # item 529: local acronyms
                         "MPCB", "TSO", "AHML", "MPPL", "DPPL", "PPL", "ITPL", "AHPD", "MPPD", "DPPD", "WPD", "EGPD", "NSSEO", "MPAC", "DJ", "AMC", "CPKC"})
_SMALL_WORDS = frozenset({"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "with"})
_TITLE_WORD = re.compile(r"[A-Za-z][A-Za-z'\u2019]*")  # item 768: a curly apostrophe stays inside the word


def cap_word(word: str) -> str:
    """ROADMAP.md item 764: one word in title case: the first letter capital,
    a letter after an apostrophe lower-case ("Year's", "Rockin'", "Don't"),
    except after a single leading capital ("O'Brien")."""
    low = word.lower()
    m = re.search(r"[a-z]", low)
    if not m:
        return word
    out = low[:m.start()] + low[m.start()].upper() + low[m.start() + 1:]
    om = re.match(r"^(\W*)([a-z])(['\u2019])([a-z])", low)
    if om and len(low) > 3:  # O'Brien, D'Angelo
        i = len(om.group(1)) + 2
        out = out[:i] + out[i].upper() + out[i + 1:]
    return out


def display_title(title: str | None) -> str:
    """Title case for a shouting title: more than 70% of its letters are
    capitals and it is longer than 12 characters. Known acronyms stay."""
    title = title or ""
    # ROADMAP.md item 570: a shouted leading word glued to a mixed-case name
    # ("CLOSED-New Year's Eve", "CLOSED - Thanksgiving") reads "Closed: ...".
    glued = re.match(r"^([A-Z]{5,})\s*(?:-|–|—|:)\s*(?=\S)(.+)$", title)
    if glued and not glued.group(2).isupper() and glued.group(1) not in _KEEP_UPPER:
        return f"{glued.group(1).capitalize()}: {glued.group(2)}"
    # ROADMAP.md item 586: an ALL-CAPS series prefix of two or more words before a
    # colon ("$1 CHRISTMAS CLASSIC FILM SERIES: ...") is title-cased; the rest stays.
    head, sep, tail = title.partition(":")
    head_letters = [c for c in head if c.isalpha()]
    if sep and len(head.split()) >= 2 and head_letters and all(c.isupper() for c in head_letters) and any(c.islower() for c in tail):
        words = []
        for i, w in enumerate(head.split()):
            core = re.sub(r"[^A-Za-z]", "", w)
            if not core or core in _KEEP_UPPER or (len(core) <= 4 and not re.search(r"[AEIOUY]", core)):
                words.append(w)
            elif core.lower() in _SMALL_WORDS and i:
                words.append(w.lower())
            else:
                words.append(cap_word(w))  # item 764: "Year's", not "Year'S"
        return " ".join(words) + sep + tail
    letters = [c for c in title if c.isalpha()]
    if len(title) <= 12 or not letters or sum(c.isupper() for c in letters) / len(letters) <= 0.7:
        return title
    first = True

    def fix(m: re.Match) -> str:
        nonlocal first
        word = m.group(0)
        is_first, first = first or bool(re.search(r"[:–—-]\s*$", title[:m.start()])), False  # a subtitle starts again
        if m.start() and title[m.start() - 1].isdigit():  # item 785: "50th", "1st", "2nd"; "3D" keeps its lone capital
            return word.lower() if len(word) > 1 else word
        if word.upper() in _KEEP_UPPER or (word.isupper() and len(word) <= 4 and not re.search(r"[AEIOUY]", word)):  # item 529: an unlisted short acronym
            return word.upper()
        low = word.lower()
        return low if low in _SMALL_WORDS and not is_first else cap_word(word)  # item 764: O'Brien's, Year's

    return _TITLE_WORD.sub(fix, title)


def format_session_dates(days: list[date]) -> str:
    """"Wed Nov 4, 11 & 18" for sessions in one month on one weekday; the
    weekday is dropped when they differ, and a month change repeats the
    month ("Nov 25 & Dec 2")."""
    days = sorted(set(days))
    same_weekday = len({d.weekday() for d in days}) == 1
    parts, last_month = [], None
    for d in days:
        parts.append(f"{d.strftime('%b')} {d.day}" if d.month != last_month else str(d.day))
        last_month = d.month
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " & " + parts[-1]
    return (days[0].strftime("%a ") if same_weekday else "") + text


def reminder_calendar_url(title: str, opens, url: str | None) -> str | None:
    """ROADMAP.md item 476: a Google Calendar reminder for a sale or sign-up
    moment. A known time gives a 15-minute entry starting five minutes early
    (ctz=America/Chicago); a date alone gives an all-day entry, never an
    invented hour. The ticket or sign-up link goes in details."""
    if isinstance(opens, datetime):
        start = opens.replace(tzinfo=None) - timedelta(minutes=5)
        event = {"title": title, "url": url or "", "date_iso": start.isoformat(), "end_iso": (start + timedelta(minutes=15)).isoformat()}
    elif isinstance(opens, date):
        event = {"title": title, "url": url or "", "date_iso": datetime.combine(opens, time(0, 0)).isoformat()}
    else:
        return None
    return build_google_calendar_url(event, "", url or None)


ON_SALE_PATH = CONFIG_DIR / "on_sale.yaml"


def load_on_sale(now: datetime, region_ids: set[str] | None = None) -> list[dict]:
    """ROADMAP.md item 474: hand-sourced "on sale" moments from config/on_sale.yaml,
    shown until the sale opens. Each needs a title, an `on_sale` local time, a
    first-party `source_url` and a `line`; `towns` limits where it is relevant."""
    cfg = load_yaml(ON_SALE_PATH) if ON_SALE_PATH.exists() else {}
    local_now = now.astimezone(LOCAL_TZ).replace(tzinfo=None)
    items = []
    for raw in cfg.get("items") or []:
        try:
            opens = datetime.fromisoformat(str(raw.get("on_sale")))
        except ValueError:
            continue
        url = safe_http_url(raw.get("source_url"))
        if is_roundup_url(url):  # item 478
            continue
        if not (raw.get("title") and raw.get("line") and url) or opens <= local_now:
            continue
        towns = [str(t) for t in raw.get("towns") or []]
        if region_ids is not None and towns and not set(towns) & region_ids:
            continue
        items.append({
            "title": str(raw["title"]), "emoji": str(raw.get("emoji") or "⏰"), "line": str(raw["line"]).strip(), "url": url,
            "short": str(raw.get("short") or "").strip(),
            "opens": opens, "towns": towns,
            "remind_url": reminder_calendar_url(f"{raw['title']}: tickets on sale", opens, url),
        })
    items.sort(key=lambda i: i["opens"])
    return items


_DEADLINE_WORDS = re.compile(r"\bdeadline\b|\bregister by\b|\bregistration (?:closes|ends)\b|\blast day to (?:register|sign up)\b|\bsign[- ]?ups? close", re.IGNORECASE)


_OPENING_TITLE = re.compile(r"^\s*(?:registration opens(?: for)?|sign[- ]?ups? open(?: for)?)\b[\s:–—-]*", re.IGNORECASE)  # item 790


def signup_kind(text: str) -> str:
    """ROADMAP.md item 597: "deadline" when the text says the date is a
    deadline ("Registration Deadline", "register by", "last day"), else "opens"."""
    return "deadline" if _DEADLINE_WORDS.search(text or "") else "opens"


def signups_heading(signups: list[dict], delivery: date) -> str:
    """Item 597: "this week and next" when any date falls after the delivery's Sunday."""
    sunday = delivery + timedelta(days=(6 - delivery.weekday()) % 7)
    later = any(e.get("opens") and e["opens"] > sunday for e in signups)
    if all(e.get("kind") == "deadline" for e in signups):
        return "📝 SIGN-UP DEADLINES THIS WEEK AND NEXT" if later else "📝 SIGN-UP DEADLINES THIS WEEK"
    return "📝 SIGN-UPS THIS WEEK AND NEXT" if later else "📝 SIGN-UPS THIS WEEK"


_GENERIC_SIGNUP = re.compile(r"^\s*(?:(non[- ]?)?residents?\s+)?registration(?:\s+(?:opens?|begins?|day))?\s*$", re.IGNORECASE)
_SIGNUP_PROGRAM = re.compile(r"\bfor (?:all |our |the )?((?:[A-Z][a-z]+(?:,? (?:and|&) |, | )?){1,4}(?:programs?|classes|camps?|leagues?|sessions?))", re.IGNORECASE)


def signup_title(event: dict) -> str:
    """ROADMAP.md item 605: a generic sign-up title ("Non-Resident
    Registration") names the agency (from the source) and the program (from
    the event's own text): "Arlington Heights Park District winter & spring
    programs · non-residents"."""
    title = display_title(event.get("title") or "")
    if is_family_dance(title):  # item 636: the line already gives the date
        return re.sub(r"\s*[—–:-]\s*(?:registration|register|sign[- ]?ups?)\b.*$", "", title, flags=re.IGNORECASE) or title
    m = _GENERIC_SIGNUP.match(event.get("title") or "")
    if not m:
        return title
    prog = _SIGNUP_PROGRAM.search(event.get("detail") or "")
    agency = re.split(r"\s+[—–-]\s+", event.get("source") or "")[0].strip()
    if not (prog and agency):
        return title
    program = prog.group(1).lower().replace(" and ", " & ")
    who = "non-residents" if m.group(1) else ("residents" if re.match(r"\s*residents?\b", event.get("title") or "", re.IGNORECASE) else "")
    return f"{agency} {program}" + (f" · {who}" if who else "")


def build_signups_opening(blocks: list[dict], today: date, days: int = 7, per_town: int = 2) -> list[dict]:
    """Events whose registration opens within the next `days` days (today
    included), sessions of the same title at the same venue grouped into one
    line, soonest first, at most `per_town` lines (item 334)."""
    groups: dict[tuple, dict] = {}
    for block in blocks:
        for event in block["events"]:
            notice = bool(event.get("registration_notice"))  # item 541: the listing is the opening itself
            day = _event_day(event)
            opens = day.isoformat() if notice and day else event.get("registration_opens")
            if not opens or day is None or not event.get("attendable", True) or event.get("sponsored_by"):
                continue
            if (event.get("sold_out") or _SOLD_OUT.search(f"{event.get('title') or ''} {event.get('detail') or ''}")):  # item 636: nothing left to sign up for
                continue
            opens_date = date.fromisoformat(opens)
            if not (today <= opens_date <= today + timedelta(days=days) and (notice or day > opens_date)):
                continue
            key = ((event["title"] or "").strip().lower(), event.get("venue") or event.get("source") or "", opens_date)
            title_shown = signup_title(event)  # item 605
            kind = event.get("registration_kind") or signup_kind(f"{event.get('title') or ''} {event.get('detail') or ''}" if notice else event.get("title") or "")  # items 597, 636
            if _OPENING_TITLE.match(event.get("title") or ""):  # item 790: an opening, whatever the body says
                kind = "opens"
                title_shown = _OPENING_TITLE.sub("", title_shown).strip(" :–—-") or title_shown
            group = groups.setdefault(key, {"title": title_shown, "url": event.get("url"), "opens": opens_date, "opens_label": opens_date.strftime("%a, %b %-d"), "days": [], "kind": kind,
                                            "remind_url": reminder_calendar_url(f"{display_title(event['title'])} {'registration deadline' if kind == 'deadline' else 'sign-up opens'}", opens_date, event.get("url"))})  # item 476
            if not notice:
                group["days"].append(day)
    found = []
    for group in groups.values():
        group["sessions_label"] = format_session_dates(group["days"]) if group["days"] else ""
        group["event_label"] = group["sessions_label"]
        found.append(group)
    found.sort(key=lambda e: (e["opens"], e["title"]))
    return found[:per_town]


def signup_row_ok(row: dict, delivery: date) -> bool:
    """ROADMAP.md item 790: never a date before the issue arrives, and never a
    pick-up kit or service (767)."""
    opens = row.get("opens")
    if isinstance(opens, str):
        try:
            opens = date.fromisoformat(opens[:10])
        except ValueError:
            opens = None
    title = row.get("title") or ""
    return bool(opens and opens >= delivery) and not _TAKE_HOME.search(title) and not re.search(r"\bkits?\s*$", title, re.IGNORECASE) and not is_service_hours(title)


def pick_signups_across_towns(sections: list[dict], limit: int = 4) -> list[dict]:
    """Up to `limit` sign-up lines for the email, one from each town before
    any town gets a second."""
    queues = [list(s.get("signups") or []) for s in sections]
    picked, rank = [], 0
    while len(picked) < limit and any(rank < len(q) for q in queues):
        for q in queues:
            if rank < len(q) and len(picked) < limit:
                picked.append(q[rank])
        rank += 1
    return picked


def apply_link_health(blocks: list[dict], health: dict) -> int:
    """ROADMAP.md item 308: an event link that returned 404 or 410 on two
    consecutive weekly checks is replaced by its source's calendar page and
    flagged `link_moved`. Anything else (403, a timeout, one strike) is left
    alone - a bot wall is not a dead page. Returns how many were replaced."""
    replaced = 0
    for block in blocks:
        page = block.get("source_page")
        if not page:
            continue
        for event in block["events"]:
            entry = health.get(event.get("url") or "")
            if entry and entry.get("status") in (404, 410) and entry.get("strikes", 0) >= 2:
                logger.warning("Dead link on two checks, using %s instead of %s", page, event["url"])
                event["url"] = page
                event["link_moved"] = True
                event["ics_href"] = build_ics_data_uri(event)
                event["google_calendar_url"] = build_google_calendar_url(event, event.get("town", ""))
                replaced += 1
    return replaced


def collect_link_candidates(blocks: list[dict], today: date, region_id: str) -> list[dict]:
    """Event links dated within the next LINK_CHECK_DAYS days, for the weekly
    link check to read."""
    end = today + timedelta(days=LINK_CHECK_DAYS)
    found = []
    for block in blocks:
        for event in block["events"]:
            url, iso = event.get("url") or "", event.get("date_iso")
            if not url.startswith("http") or not iso:
                continue
            try:
                when = datetime.fromisoformat(iso).date()
            except ValueError:
                continue
            if today <= when <= end:
                found.append({"url": url, "region": region_id})
    return found


THANKS_PAGES = {
    "went": ("Thanks, that helps us keep this useful.", "Glad you got out. Knowing that readers go to the events we list is how we decide what to keep."),
    "not-yet": ("Thanks, that helps us keep this useful.", "No problem. There is another list every Thursday, and the towns below have this weekend's events right now."),
}


def poll_links(issue_date: date) -> dict:
    """ROADMAP.md item 331: the two "Did you go?" links for an issue, counted
    as page views of /thanks/went/ and /thanks/not-yet/ and as per-link
    clicks in Buttondown."""
    w = issue_date.isoformat()
    return {"went": f"{SITE_BASE_URL}thanks/went/?w={w}", "not_yet": f"{SITE_BASE_URL}thanks/not-yet/?w={w}"}


def render_thanks_page(kind: str, regions: list[dict], analytics: dict | None = None) -> str:
    headline, body = THANKS_PAGES[kind]
    towns = [
        {"name": r["name"], "url": SITE_BASE_URL + r["id"] + "/", "color": EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0]}
        for i, r in enumerate(regions)
    ]
    forward = "mailto:?subject=" + quote("What's on this weekend near us") + "&body=" + quote(
        f"A free weekly email with what's on this weekend in our towns: {SITE_BASE_URL}join/?utm_source=forward"
    )
    return get_template_env().get_template("thanks.html.j2").render(
        headline=headline, body=body, towns=towns, forward_href=forward,
        canonical_url=f"{SITE_BASE_URL}thanks/{kind}/", analytics=analytics,
    )


def flyer_url(region_id: str, campaign: str) -> str:
    """The URL a flyer's QR code encodes (ROADMAP.md item 320)."""
    return f"{SITE_BASE_URL}{region_id}/?utm_source=print&utm_campaign={campaign}#newsletter-signup"


def flyer_variants(placements: list[dict] | None) -> list[dict]:
    """One generic flyer plus one per configured print placement, each with
    its own counted campaign (`flyer-<place id>`)."""
    variants = [{"id": "", "campaign": "flyer-general"}]
    for p in placements or []:
        if p.get("id"):
            variants.append({"id": str(p["id"]), "campaign": f"flyer-{p['id']}"})
    return variants


def render_flyer(region_id: str, town: str, examples: list[str], campaign: str, copies: int = 1, color: str = "#0f766e") -> str:
    import segno

    url = flyer_url(region_id, campaign)
    qr = segno.make(url, error="m").svg_inline(scale=8, border=2, dark="#000", light="#fff", omitsize=True)
    template = get_template_env().get_template("flyer.html.j2")
    return template.render(
        town=town, examples=examples[:3], qr=qr, url=url, copies=copies, color=color, short=SHORT_PATHS.get(region_id, region_id)
    )


EVENT_PAGES_PATH = ROOT / "data" / "event_pages.json"
EVENT_PAGE_CAP = 20
EVENT_PAGE_NOINDEX_DAYS = 7
EVENT_PAGE_DELETE_DAYS = 60
_EVENT_PAGE_FIELDS = ("title", "date_iso", "detail", "detail_long", "venue", "street_address", "postal_code", "town", "state", "source", "url", "tags", "region_id", "region_url", "sponsored_by", "ics_href")


def event_page_path(event: dict) -> str:
    """`e/<yyyy-mm-dd>-<slug>/` (ROADMAP.md item 369): dated, so the same
    title on another day is another page."""
    slug = re.sub(r"[^a-z0-9]+", "-", (event.get("title") or "").lower()).strip("-")[:60].rstrip("-") or "event"
    return f"e/{(event.get('date_iso') or '')[:10]}-{slug}/"


def select_event_page_events(sections: list[dict], tot_entries: list[dict] | None = None, limit: int = EVENT_PAGE_CAP, santa_entries: list[dict] | None = None) -> list[dict]:
    """The few events that get their own page (ROADMAP.md item 369), at most
    `limit`: paid Featured/Event Promo events, the week's "Don't miss" picks
    and the weekend's trunk-or-treats, in that order. Never all events (that
    would be hundreds of thin copies of publishers' listings), and never an
    event with no first-party link to point at."""
    region_of = {s["region_name"]: s for s in sections}
    chosen: list[dict] = []
    seen: set[str] = set()

    def add(event: dict, section: dict | None):
        url = event.get("url") or ""
        if len(chosen) >= limit or not url.startswith(("http://", "https://")) or not event.get("date_iso") or not event.get("title"):
            return
        entry = {k: event.get(k) for k in _EVENT_PAGE_FIELDS}
        entry["region_url"] = (section or {}).get("region_url") or event.get("region_url")
        entry["region_id"] = ((entry["region_url"] or "").rstrip("/").rsplit("/", 1)[-1]) or None
        path = event_page_path(event)
        if path not in seen:
            seen.add(path)
            chosen.append({"path": path, **entry})

    for s in sections:
        for e in s["weekend_events"]:
            if e.get("sponsored_by"):
                add(e, s)
    for pick in build_join_picks(sections, limit=3):
        add(pick, region_of.get(pick.get("pick_town")))
    for entry in tot_entries or []:
        for e in entry.get("events") or []:
            if TRUNK_OR_TREAT.search(e.get("title", "")):
                add(dict(e, town=e.get("town") or entry["region_name"]), {"region_url": entry.get("region_url")})
    for entry in santa_entries or []:  # item 379: every Santa event, within the cap
        for e in entry.get("events") or []:
            add(dict(e, town=e.get("town") or entry["region_name"]), {"region_url": entry.get("region_url")})
    return chosen


def update_event_pages(registry: dict, selected: list[dict], today: date) -> tuple[dict, list[dict], list[dict], list[str]]:
    """Merge this build's selection into the stored registry and apply the
    lifetime rules: indexable until the event is `EVENT_PAGE_NOINDEX_DAYS`
    days past (then noindex and out of the sitemap), deleted after
    `EVENT_PAGE_DELETE_DAYS`. Returns (registry, active pages, expired pages,
    deleted paths)."""
    registry = dict(registry)
    for entry in selected:
        registry.setdefault(entry["path"], {**entry, "first_seen": today.isoformat()})
        registry[entry["path"]].update({k: v for k, v in entry.items() if k != "path" and v is not None})
    active, expired, deleted = [], [], []
    for path, entry in sorted(registry.items()):
        try:
            age = (today - date.fromisoformat(entry["date_iso"][:10])).days
        except (KeyError, ValueError):
            age = EVENT_PAGE_DELETE_DAYS + 1
        entry["path"] = path
        if age > EVENT_PAGE_DELETE_DAYS:
            deleted.append(path)
        elif age > EVENT_PAGE_NOINDEX_DAYS:
            expired.append(entry)
        else:
            active.append(entry)
    for path in deleted:
        registry.pop(path, None)
    return registry, active, expired, deleted


def render_event_page(entry: dict, *, expired: bool = False, more: list[dict] | None = None, more_heading: str | None = None, newsletter: dict | None = None, analytics: dict | None = None) -> str:
    day = datetime.fromisoformat(entry["date_iso"])
    time_label = event_time_label(entry["date_iso"])
    when_label = day.strftime("%a %b ") + str(day.day) + (f", {time_label}" if time_label else "")
    town, state = entry.get("town") or "", entry.get("state") or ""
    venue = entry.get("venue")
    where_label = ", ".join(p for p in (venue, entry.get("street_address"), town) if p)
    page_url = SITE_BASE_URL + entry["path"]
    title = entry["title"]
    short_when = day.strftime("%a %b ") + str(day.day)
    page_title = f"{display_title(title)}, {short_when}, {', '.join(p for p in (venue, town) if p)} | Within Ten"
    detail = entry.get("detail_long") or sentence_cut(strip_description_header(entry.get("detail")))
    source_name = short_district(entry.get("source") or "") or "the organiser"
    tags = [tag_display(t)["label"] for t in (entry.get("tags") or [])]
    ld = {"@context": "https://schema.org", **event_jsonld({**entry, "detail": detail}, page_url)}
    return get_template_env().get_template("event.html.j2").render(
        page_title=page_title,
        description=truncate(f"{display_title(title)} on {short_when} in {town}. {detail}", 200),
        canonical_url=page_url,
        og_image_url=SITE_BASE_URL + "og/" + entry["path"].rstrip("/") + ".png",  # item 412: its own image
        json_ld=json_for_script(ld),
        hub_url=SITE_BASE_URL,
        region_url=entry.get("region_url") or SITE_BASE_URL,
        region_id=entry.get("region_id") or "all",
        town=town,
        title=display_title(title),
        emoji=email_event_emoji(entry),
        town_color=entry.get("town_color") or EMAIL_TOWN_COLORS[0][0],
        dow=day.strftime("%a").upper(),
        daynum=str(day.day),
        when_label=when_label,
        where_label=where_label,
        detail=detail,
        tags=tags,
        source_url=entry["url"],
        source_name=source_name,
        ics_href=build_ics_data_uri(entry) or entry.get("ics_href"),  # item 463: rebuilt so stored entries get the all-day/end fixes
        google_calendar_url=build_google_calendar_url(entry, where_label or entry.get("town") or "", (entry.get("region_url") or SITE_BASE_URL) + "this-weekend/"),  # item 462
        more=more or [],
        more_heading=more_heading or "More this weekend",
        expired=expired,
        newsletter=newsletter or {"configured": False},
        analytics=analytics,
    )


def load_event_page_registry() -> dict:
    try:
        stored = json.loads(EVENT_PAGES_PATH.read_text(encoding="utf-8"))
        return stored if isinstance(stored, dict) else {}
    except (OSError, ValueError):
        return {}


def prime_event_page_paths(now: datetime) -> None:
    """Load which `/e/` pages are active before any listing is rendered, so
    the region pages' markup can point an event at its own page (item 375)."""
    global ACTIVE_EVENT_PAGE_PATHS
    _, active, _, _ = update_event_pages(load_event_page_registry(), [], now.astimezone(LOCAL_TZ).date())
    ACTIVE_EVENT_PAGE_PATHS = {e["path"] for e in active}


def _sections_by_distance(entry: dict, sections: list[dict]) -> tuple[dict | None, list[dict]]:
    home = next((s for s in sections if s["region_url"] == entry.get("region_url")), None)
    ordered = [home] if home else []
    rest = [s for s in sections if s is not home]
    if home and home.get("region_lat") is not None and home.get("region_lon") is not None:
        rest.sort(key=lambda s: _haversine_miles(home["region_lat"], home["region_lon"], s["region_lat"], s["region_lon"]) if s.get("region_lat") is not None and s.get("region_lon") is not None else 1e9)
    return home, ordered + rest


def _more_link(e: dict, section: dict, home: dict | None) -> dict:
    return {"title": display_title(e["title"]), "town": section["region_name"], "url": f"{section['region_url']}#{e.get('anchor_id') or event_anchor_id(e)}", "same_town": section is home}


def event_page_more_links(entry: dict, sections: list[dict], limit: int = 3, today: date | None = None) -> list[dict]:
    """Up to `limit` other attendable events for an `/e/` page (ROADMAP.md
    items 373, 214, 470): the event's own town first, then the nearest towns.
    An event in the current weekend lists this weekend's events; a later one
    lists events from ITS weekend (or its day, midweek), never earlier ones,
    and falls back to the next events after it. One link per title."""
    return event_page_more(entry, sections, limit, today)[1]


def _format_span(first: date, last: date) -> str:
    one = lambda d: d.strftime("%a %b ") + str(d.day)
    return one(first) if first == last else f"{one(first)} \u2013 {one(last)}"


def event_page_more(entry: dict, sections: list[dict], limit: int = 3, today: date | None = None) -> tuple[str, list[dict]]:
    """(heading, links) for an `/e/` page's related list (item 470)."""
    home, ordered = _sections_by_distance(entry, sections)
    seen = {entry["title"]}
    try:
        day = datetime.fromisoformat(entry["date_iso"]).date()
    except (KeyError, ValueError):
        day = None
    this_sunday = weekend_dates(today)[2] if today else None
    if day is None or this_sunday is None or day <= this_sunday:
        more = []
        for section in ordered:
            for e in section["weekend_events"]:
                if len(more) >= limit:
                    return "More this weekend", more
                if e.get("title") and e["title"] not in seen and e.get("attendable", True):
                    seen.add(e["title"])
                    more.append(_more_link(e, section, home))
        return "More this weekend", more
    if day.weekday() >= 4:
        friday, _sat, sunday = weekend_dates(day)
        first, last, label = max(friday, day), sunday, "More that weekend"
    else:
        first, last, label = day, day, "More that day"

    def pick(lo: date, hi: date | None) -> list[dict]:
        found, names = [], set(seen)
        candidates = []
        for rank, section in enumerate(ordered):
            for e in section.get("upcoming_events") or []:
                try:
                    d = datetime.fromisoformat(e["date_iso"]).date()
                except (KeyError, ValueError, TypeError):
                    continue
                if d >= lo and (hi is None or d <= hi) and e.get("title") and e.get("attendable", True):
                    candidates.append((d if hi is None else date.min, rank, e["date_iso"], e, section))
        for _d, _rank, _iso, e, section in sorted(candidates, key=lambda c: (c[0], c[1], c[2])):
            if len(found) >= limit:
                break
            if e["title"] not in names:
                names.add(e["title"])
                found.append(_more_link(e, section, home))
        return found

    more = pick(first, last)
    if more:
        return f"{label} \u00b7 {_format_span(first, last)}", more
    town = (home or {}).get("region_name") or entry.get("town") or "here"
    return f"Coming up near {town}", pick(day + timedelta(days=1), None)


def write_event_pages(sections: list[dict], tot_entries: list[dict], now: datetime, newsletter: dict | None, analytics: dict | None, santa_entries: list[dict] | None = None) -> list[dict]:
    """Select, store and write the `/e/` pages; returns the active (indexable,
    in-sitemap) ones. Expired pages are rewritten noindex; pages past the
    delete age are removed from disk and the registry."""
    today = now.astimezone(LOCAL_TZ).date()
    registry, active, expired, deleted = update_event_pages(load_event_page_registry(), select_event_page_events(sections, tot_entries, santa_entries=santa_entries), today)
    colors = {s["region_url"]: EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0] for i, s in enumerate(sections)}
    for group, is_expired in ((active, False), (expired, True)):
        for entry in group:
            more_heading, more = ("", []) if is_expired else event_page_more(entry, sections, today=today)
            entry = {**entry, "town_color": colors.get((entry.get("region_url") or ""), EMAIL_TOWN_COLORS[0][0])}
            page_dir = OUTPUT_DIR / entry["path"]
            page_dir.mkdir(parents=True, exist_ok=True)
            (page_dir / "index.html").write_text(
                render_event_page(entry, expired=is_expired, more=more, more_heading=more_heading, newsletter=newsletter, analytics=analytics), encoding="utf-8"
            )
    for path in deleted:
        shutil.rmtree(OUTPUT_DIR / path, ignore_errors=True)
    EVENT_PAGES_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVENT_PAGES_PATH.write_text(json.dumps(registry, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    logger.info("Event pages: %d active, %d expired (noindex), %d deleted", len(active), len(expired), len(deleted))
    return active


THIN_PAGE_MIN = 3  # ROADMAP.md item 516
_ROBOTS_META = re.compile(r'<meta name="robots" content="[^"]*">')


def hub_entry_count(entries: list[dict], *keys: str) -> int:
    """Dated (or sourced) entries on a cross-town hub page: the sum of each
    town's lists under `keys` (default "events"), plus a confirmed tree
    lighting where the entry has one."""
    keys = keys or ("events",)
    return sum(len(e.get(k) or []) for e in entries for k in keys) + sum(1 for e in entries if (e.get("tree") or {}).get("label"))


def apply_thin_page(html: str, path: str, count: int, thin_paths: set[str]) -> str:
    """ROADMAP.md item 516: a hub page with fewer than THIN_PAGE_MIN entries is
    kept out of the index (noindex, follow) and out of sitemap.xml, but stays
    reachable by link. Crossing the threshold puts it back in the sitemap,
    which IndexNow then submits as a changed URL."""
    if count >= THIN_PAGE_MIN:
        return html
    thin_paths.add(path)
    logger.info("Thin page: /%s has %d entr%s (under %d), noindex and out of the sitemap", path, count, "y" if count == 1 else "ies", THIN_PAGE_MIN)
    meta = '<meta name="robots" content="noindex, follow, max-image-preview:large">'
    return _ROBOTS_META.sub(meta, html, count=1) if _ROBOTS_META.search(html) else html.replace("<head>", "<head>\n" + meta, 1)


def collect_sitemap_urls(region_summaries: list[dict], issues: list[dict] | None = None, event_pages: list[dict] | None = None, leaf_pickup_in_season: bool = False, give_in_season: bool = False, nye_in_season_flag: bool = False, thin_paths: set[str] | None = None) -> list[str]:
    urls = [
        SITE_BASE_URL,
        SITE_BASE_URL + "this-weekend/",
        SITE_BASE_URL + "today/",
        SITE_BASE_URL + "free/",
        SITE_BASE_URL + "sponsor/",
        SITE_BASE_URL + "about/",
        SITE_BASE_URL + "trick-or-treat/",
        SITE_BASE_URL + "holidays/",
        SITE_BASE_URL + "santa/",
    ]
    if leaf_pickup_in_season:
        urls.append(SITE_BASE_URL + "leaf-pickup/")
    if give_in_season:
        urls.append(SITE_BASE_URL + "give/")
    if nye_in_season_flag:
        urls.append(SITE_BASE_URL + "new-years-eve/")
    urls.append(SITE_BASE_URL + "sensory-friendly/")  # item 502
    urls.append(SITE_BASE_URL + "share/")  # item 582
    for r in region_summaries:
        base = SITE_BASE_URL + r["path"]
        urls += [
            base,
            base + "this-weekend/",
            base + "today/",
            base + "free/",
            base + "directory/",
            base + "things-to-do/",
        ]
        if r.get("holiday"):
            urls.append(base + "holiday/")
        if r.get("winter_break"):
            urls.append(base + "winter-break/")
        if r.get("january"):  # item 754
            urls.append(base + "january/")
        if r.get("winter_outdoors"):
            urls.append(base + "winter-outdoors/")
        if r.get("guide_slugs"):
            urls.append(base + "guides/")
            urls += [base + f"guides/{slug}/" for slug in r["guide_slugs"]]
    if issues:
        urls.append(SITE_BASE_URL + "issues/")
        urls += [SITE_BASE_URL + f"issues/{i['date']}/" for i in issues]
    urls += [SITE_BASE_URL + e["path"] for e in event_pages or []]  # item 369: active event pages only
    if thin_paths:  # item 516
        urls = [u for u in urls if u[len(SITE_BASE_URL):] not in thin_paths]
    return urls


def build_sitemap_xml(region_summaries: list[dict], now: datetime, issues: list[dict] | None = None, event_pages: list[dict] | None = None, thin_paths: set[str] | None = None) -> str:
    lastmod = now.strftime("%Y-%m-%d")
    urls = collect_sitemap_urls(region_summaries, issues, event_pages, is_leaf_pickup_season(now), is_give_season(now.astimezone(LOCAL_TZ).date()), nye_in_season(now.astimezone(LOCAL_TZ).date()), thin_paths)
    entries = "\n".join(
        f"  <url>\n    <loc>{u}</loc>\n    <lastmod>{lastmod}</lastmod>\n  </url>" for u in urls
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n"
        "</urlset>\n"
    )


FEED_MAX_ITEMS = 50


WEEKLY_FEED_HISTORY_PATH = ROOT / "data" / "weekly_feed_history.json"
WEEKLY_FEED_KEEP = 8


def load_weekly_feed_history(path: Path = WEEKLY_FEED_HISTORY_PATH) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_weekly_feed_item(history: dict, region_id: str, item: dict, keep: int = WEEKLY_FEED_KEEP) -> list[dict]:
    """Add this weekend's item to a town's history (newest first, one per
    guid, last `keep` weekends). The same weekend rebuilt many times replaces
    its own item, so a feed reader never sees it twice."""
    items = [i for i in history.get(region_id, []) if i.get("guid") != item["guid"]]
    items.insert(0, item)
    items = sorted(items, key=lambda i: i["weekend"], reverse=True)[:keep]
    history[region_id] = items
    return items


def build_weekly_item(
    region_id: str, region_name: str, events: list[dict], friday: date, date_range: str, now: datetime, image: dict | None
) -> dict | None:
    """One Nextdoor-ready item per town per weekend (ROADMAP.md item 304): the
    town's top picks as a short article. Sponsored and promoted events are
    left out, as Nextdoor requires, and a town with nothing to pick gets no
    item rather than an empty post."""
    plain = [e for e in events if e.get("attendable", True) and not e.get("sponsored_by")]
    if not plain:
        return None
    prepared = prepare_email_events(plain, limit=6)
    link = f"{SITE_BASE_URL}{region_id}/this-weekend/?utm_source=nextdoor&utm_campaign=weekly"
    parts = [f"<p>What's on in {escape(region_name)} this weekend ({escape(date_range)}), from the village, library and park district calendars.</p>"]
    for e in prepared:
        when = " · ".join(x for x in (e.get("email_when"), e.get("email_where")) if x)
        blurb = f" {escape(e['email_blurb'])}" if e.get("email_blurb") else ""
        title = escape(e["title"])
        parts.append(f'<h3><a href="{escape(e["url"])}">{title}</a></h3><p>{escape(when)}.{blurb}</p>')
    parts.append(f'<p><a href="{escape(link)}">See everything happening this weekend in {escape(region_name)}</a></p>')
    return {
        "guid": f"{SITE_BASE_URL}{region_id}/this-weekend/#weekly-{friday.isoformat()}",
        "weekend": friday.isoformat(),
        "title": f"This weekend in {region_name}: {len(plain)} thing{'s' if len(plain) != 1 else ''} to do ({date_range})",
        "link": link,
        "pub_date": format_datetime(now.astimezone(timezone.utc)),
        "html": "\n".join(parts),
        "image": image,
    }


def build_weekly_feed_xml(region_name: str, region_id: str, items: list[dict], now: datetime) -> str:
    """RSS 2.0 for Nextdoor News Accounts (item 304): full article HTML in
    content:encoded and the featured image as both an enclosure and
    media:content."""
    out = []
    for it in items:
        img = it.get("image")
        media = ""
        if img:
            media = (
                f'    <enclosure url="{xml_escape(img["url"])}" type="image/png" length="{img["length"]}"/>\n'
                f'    <media:content url="{xml_escape(img["url"])}" type="image/png" medium="image"/>\n'
            )
        out.append(
            "  <item>\n"
            f"    <title>{xml_escape(it['title'])}</title>\n"
            f"    <link>{xml_escape(it['link'])}</link>\n"
            f'    <guid isPermaLink="false">{xml_escape(it["guid"])}</guid>\n'
            f"    <pubDate>{it['pub_date']}</pubDate>\n"
            f"    <description>{xml_escape(it['title'])}</description>\n"
            f"    <content:encoded><![CDATA[{it['html'].replace(']]>', ']]]]><![CDATA[>')}]]></content:encoded>\n"
            + media
            + "  </item>\n"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:media="http://search.yahoo.com/mrss/">\n<channel>\n'
        f"  <title>{xml_escape(SITE_NAME)} · {xml_escape(region_name)} weekly</title>\n"
        f"  <link>{xml_escape(SITE_BASE_URL + region_id + '/this-weekend/')}</link>\n"
        f"  <description>One post a week: what's on this weekend in {xml_escape(region_name)}.</description>\n"
        f"  <lastBuildDate>{format_datetime(now.astimezone(timezone.utc))}</lastBuildDate>\n"
        + "".join(out)
        + "</channel>\n</rss>\n"
    )


def build_pins_xml(
    groups: list[tuple[str, str, str, list[dict]]],
    friday: date,
    weekend_date_range: str,
    now: datetime,
    image_sizes: dict[str, int],
    trick_or_treat_in_season: bool = False,
) -> str:
    """A small RSS 2.0 feed at /pins.xml for Pinterest's auto-publish
    (ROADMAP.md item 253), separate from /feed.xml on purpose: Pinterest
    rejects a feed whose item links are not on the claimed domain, and
    /feed.xml links every event to its publisher. Here every link is a page
    on this site and every item has an image.

    `groups` is [(region_id, region_name, region_page_url, weekend_events)].
    One item per town that actually has events this weekend (a Pin for an
    empty weekend would send people to nothing), guid'd by the Friday so each
    week is a new Pin. Plus one /trick-or-treat/ item while that page's
    season runs. `image_sizes` maps an OG image name ("default" or a region
    id) to its byte size, for the <enclosure>.
    """
    def enclosure(name: str) -> str:
        return (
            f'    <enclosure url="{xml_escape(SITE_BASE_URL + "og/" + name + ".png")}" '
            f'type="image/png" length="{image_sizes.get(name, 0)}"/>\n'
        )

    pub_date = format_datetime(now.astimezone(timezone.utc))
    items = []
    for region_id, region_name, page_url, events in groups:
        dated = [e for e in events if e.get("title") and e.get("date_iso")]
        if not dated or region_id not in image_sizes:
            continue
        titles = [e["title"] for e in sorted(dated, key=lambda e: e["date_iso"])]
        shown = titles[:3]
        more = f" and {len(titles) - 3} more" if len(titles) > 3 else ""
        description = f"{weekend_date_range} in {region_name}: " + "; ".join(shown) + more + "."
        items.append(
            "  <item>\n"
            f"    <title>{xml_escape(f'This weekend in {region_name} ({weekend_date_range})')}</title>\n"
            f"    <link>{xml_escape(page_url + 'this-weekend/')}</link>\n"
            f'    <guid isPermaLink="false">{xml_escape(page_url + "this-weekend/#" + friday.isoformat())}</guid>\n'
            f"    <description>{xml_escape(description)}</description>\n"
            f"    <pubDate>{pub_date}</pubDate>\n"
            + enclosure(region_id)
            + "  </item>\n"
        )
    if trick_or_treat_in_season:
        items.append(
            "  <item>\n"
            "    <title>Trick-or-treat hours in every town</title>\n"
            f"    <link>{xml_escape(SITE_BASE_URL + 'trick-or-treat/')}</link>\n"
            f'    <guid isPermaLink="false">{xml_escape(SITE_BASE_URL + "trick-or-treat/#" + str(now.year))}</guid>\n'
            "    <description>Each village's official trick-or-treat hours, plus the Halloween events nearby.</description>\n"
            f"    <pubDate>{pub_date}</pubDate>\n"
            + enclosure("default")
            + "  </item>\n"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n<channel>\n'
        f"  <title>{xml_escape(SITE_NAME)} - weekend Pins</title>\n"
        f"  <link>{xml_escape(SITE_BASE_URL)}</link>\n"
        "  <description>One weekend guide per town, for Pinterest.</description>\n"
        f"  <lastBuildDate>{pub_date}</lastBuildDate>\n"
        + "".join(items)
        + "</channel>\n</rss>\n"
    )


def build_feed_xml(
    feed_items: list[dict],
    now: datetime,
    source_completeness: dict | None = None,
    *,
    title: str | None = None,
    scope: str = "every",
    self_url: str | None = None,
) -> str:
    """A real RSS 2.0 feed at /feed.xml (ROADMAP.md Phase 11 #79) - the
    site syndicating its *own* aggregated events, not republishing onto
    a third-party platform (that's item 48, correctly skipped for a
    different reason). Zero-dependency distribution: a feed reader,
    local-news aggregator, or AI crawler that polls this learns about
    new events without re-scraping the whole site, feeding the same
    freshness/GEO strategy item 22 already bets on.

    Honesty note: this pipeline has no "date first seen" for an event -
    every build re-fetches from scratch - so this isn't a conventional
    "recently published" feed. It's an upcoming-events calendar feed,
    ordered soonest-first, with each item's <pubDate> set to the event's
    own date rather than an invented publish timestamp.

    feed_items: dicts with title/url/detail/date_iso/region_name, already
    filtered to only real events with a resolved date (same filter every
    other structured-data feature in this file uses).

    A real bug, found and fixed the same day it was noticed (ROADMAP.md
    item 145): a `<guid>` must be unique per item - RSS readers and
    aggregators use it for deduplication, many treating a repeat as "the
    same item again" rather than a new one. Multiple events sharing one
    `url` (a recurring event's every occurrence links the same organiser
    page - item 141 - and even a pre-existing case: a multi-day festival
    like Oktoberfest/Fall Festival, item 71's `series`, already linked
    both days to the same info page) used to emit the identical
    `<guid isPermaLink="true">` for every one of them - confirmed against
    a real build's `docs/feed.xml`, which had 6 items for one farmers
    market, all six with byte-identical guids. A feed reader that dedupes
    by guid would surface at most one of six real, distinct occurrences,
    and `isPermaLink="true"` was doubly wrong regardless - one URL cannot
    truthfully be six different dates' "permanent link" at once. Only a
    `url` that's actually unique among this build's items keeps the
    simple `isPermaLink="true"` guid; a shared one gets the date folded
    in and `isPermaLink="false"`, the RFC-documented way to say "this
    guid is a stable identifier, not a dereferenceable page of its own."
    """
    dated = sorted(feed_items, key=lambda e: e["date_iso"])[:FEED_MAX_ITEMS]
    url_counts = Counter(e["url"] for e in dated)
    # ROADMAP.md item 269: an item may carry `site_url`, its card on this site
    # (the same URL events.json uses). Then <link> and <guid> point there, so
    # anything built on the feed cites Within Ten, and the publisher moves to
    # the description ("Official listing: ...") and <source url>. Without it
    # (older callers) the item links to the publisher as before.
    where = f"across every {SITE_NAME} region" if scope == "every" else f"in {scope}"
    description = (
        f"Upcoming events {where}, soonest first - "
        "aggregated automatically from village, library, park district and school-district calendars."
    )
    if source_completeness:
        description += (
            f" This build reached {source_completeness.get('reporting', 0)} of "
            f"{source_completeness.get('expected', 0)} configured sources."
            + last_good_sentence(source_completeness)
        )
    items = []
    for e in dated:
        pub_dt = datetime.fromisoformat(e["date_iso"])
        if pub_dt.tzinfo is None:
            pub_dt = pub_dt.replace(tzinfo=timezone.utc)
        item_title = xml_escape(f"{e['region_name']}: {e['title']}")
        site_url = e.get("site_url")
        if site_url:
            link, guid_value, is_permalink = site_url, site_url, "true"
            body = (e.get("detail") or "").strip()
            body = (body + " " if body else "") + f"Official listing: {e['url']}"
            source = f'    <source url="{xml_escape(e["url"])}">{xml_escape(e.get("source") or e["region_name"])}</source>\n'
        else:
            link = e["url"]
            if url_counts[e["url"]] > 1:
                guid_value, is_permalink = f"{e['url']}#{e['date_iso']}", "false"
            else:
                guid_value, is_permalink = e["url"], "true"
            body = e.get("detail") or ""
            source = ""
        items.append(
            "  <item>\n"
            f"    <title>{item_title}</title>\n"
            f"    <link>{xml_escape(link)}</link>\n"
            f"    <guid isPermaLink=\"{is_permalink}\">{xml_escape(guid_value)}</guid>\n"
            f"    <description>{xml_escape(body)}</description>\n"
            f"    <pubDate>{format_datetime(pub_dt)}</pubDate>\n"
            + source
            + "  </item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "<channel>\n"
        f"  <title>{xml_escape(title or f'{SITE_NAME} — Upcoming Local Events')}</title>\n"
        f"  <link>{SITE_BASE_URL}</link>\n"
        f"  <description>{xml_escape(description)}</description>\n"
        f"  <lastBuildDate>{format_datetime(now)}</lastBuildDate>\n"
        + "\n".join(items)
        + ("\n" if items else "")
        + "</channel>\n"
        "</rss>\n"
    )


# ROADMAP.md item 230: how far ahead the machine-readable event index looks.
EVENTS_JSON_DAYS = 14


# Paths of `/e/` pages that exist (ROADMAP.md items 369 and 375), loaded from the
# stored registry at the start of a build, so a listing's markup can point at
# the event's own page when it has one.
ACTIVE_EVENT_PAGE_PATHS: set[str] = set()


def event_image_url(event: dict, url: str) -> str:
    """ROADMAP.md item 412: the Event's `image`: its own `/e/` share image when
    the markup points at an event page, else its town's image, else the default."""
    page = re.match(re.escape(SITE_BASE_URL) + r"e/([^/]+)/", url or "")
    if page:
        return f"{SITE_BASE_URL}og/e/{page.group(1)}.png"
    town = re.match(re.escape(SITE_BASE_URL) + r"([a-z-]+-\d{5})/", url or "") or re.match(r"([a-z-]+-\d{5})$", event.get("region_id") or "")
    return f"{SITE_BASE_URL}og/{town.group(1) if town else 'default'}.png"


# ROADMAP.md item 504: a title or description that says the event is off.
_STATUS_WORD = r"(cancel+ed|postponed|rescheduled)"
_STATUS_TITLE = re.compile(r"^\s*[\[(]?\s*" + _STATUS_WORD + r"\s*[\])]?\s*[:!\-–—]?\s+|\s+[\-–—(\[]?\s*" + _STATUS_WORD + r"\s*[\])]?\s*$", re.IGNORECASE)
_STATUS_DETAIL = re.compile(r"^\s*\**\s*" + _STATUS_WORD + r"\b(?!\s+(?:policy|polic(?:ies)|fee|fees|refund))", re.IGNORECASE)
EVENT_STATUS_SCHEMA = {"cancelled": "EventCancelled", "postponed": "EventPostponed", "rescheduled": "EventRescheduled"}


_SOLD_OUT_TITLE = re.compile(
    r"^\s*[\[(]?\s*sold[- ]out\s*!?\s*[\])]?\s*[:!\-\u2013\u2014|]\s*|\s*(?:[\-\u2013\u2014:|]\s*|[(\[]\s*)sold[- ]out\s*!?\s*[\])]?\s*$",
    re.IGNORECASE)


def strip_sold_out(title: str) -> tuple[str, bool]:
    """ROADMAP.md item 655: "Family Gingerbread House Decorating - SOLD OUT",
    "(Sold Out)" or "SOLD OUT: ..." -> the plain title and True. A title that
    merely mentions selling out mid-sentence is left alone."""
    cleaned = _SOLD_OUT_TITLE.sub("", title or "").strip()
    return (cleaned, True) if cleaned and cleaned != (title or "").strip() else (title, False)


def is_sold_out(event: dict) -> bool:
    """Item 655: marked sold out (title tail, item 618's status) or saying so."""
    return bool(event.get("sold_out") or _SOLD_OUT.search(event.get("title") or ""))


def sold_out_last_in_day(events: list[dict]) -> list[dict]:
    """Item 655: within each day, sold-out events after the ones still open;
    otherwise the source's order is kept."""
    first: dict[str, int] = {}
    for i, e in enumerate(events):
        first.setdefault((e.get("date_iso") or "")[:10], i)
    return sorted(events, key=lambda e: (first[(e.get("date_iso") or "")[:10]], is_sold_out(e)))


def detect_event_status(item: dict) -> str | None:
    """"cancelled", "postponed", "rescheduled" or None, from the source's own
    status field (ICS STATUS:CANCELLED, The Events Calendar's event status),
    a title prefix or suffix ("CANCELLED: ...", "... (Postponed)"), or a
    description whose first line starts with the word. "Cancellation policy"
    never counts; TENTATIVE is not treated as off (it says nothing either way)."""
    raw = str(item.get("status") or "").strip().upper()
    if raw in ("CANCELLED", "CANCELED"):
        return "cancelled"
    if raw in ("POSTPONED", "RESCHEDULED"):
        return raw.lower()
    for text, pattern in ((item.get("title") or "", _STATUS_TITLE), ((item.get("detail") or "").strip().splitlines()[0] if (item.get("detail") or "").strip() else "", _STATUS_DETAIL)):
        m = pattern.search(text)
        if m:
            word = next(g for g in m.groups() if g).lower()
            return "cancelled" if word.startswith("cancel") else word
    return None


def event_jsonld(event: dict, url: str) -> dict:
    """The one schema.org Event builder (ROADMAP.md item 375), used by the
    region pages, events.json, /trick-or-treat/ and the /e/ pages so they
    cannot disagree: `location` through schema_location() (the venue table,
    items 335 and 372), `organizer`, `eventStatus`, `isAccessibleForFree`,
    `sponsor` and no `offers` (no price is known; add `priceCurrency` with
    any future `offers`). Only `url` differs per output."""
    entry = {
        "@type": "Event",
        "name": display_title(event["title"]),  # item 529: no shouting titles in events.json either
        "startDate": schema_start_date(event["date_iso"]),
        "url": url,
        "eventStatus": "https://schema.org/" + EVENT_STATUS_SCHEMA.get(event.get("event_status") or "", "EventScheduled"),  # item 504
        "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
        "location": schema_location(event),
    }
    if event.get("url"):
        entry["sameAs"] = event["url"]
        origin = re.match(r"https?://[^/]+", event["url"])
        organizer = {"@type": "Organization", "name": short_district(event.get("source") or "") or "the organiser"}
        if origin:
            organizer["url"] = origin.group(0)
        entry["organizer"] = organizer
    entry["image"] = event_image_url(event, url)
    if event.get("detail"):
        entry["description"] = event["detail"]
    if "free" in (event.get("tags") or []):
        entry["isAccessibleForFree"] = True
    if event.get("sponsored_by"):
        entry["sponsor"] = {"@type": "Organization", "name": event["sponsored_by"]}
    if event.get("registration_opens") and event.get("registration_kind") != "deadline":  # a deadline is not an opening (item 636)
        entry["registrationOpens"] = event["registration_opens"]  # extension key (item 327)
    return entry


def _event_list_item(event: dict, page_url: str, position: int) -> dict:
    """One schema.org ListItem wrapping an Event. `url` is the event's own
    `/e/` page when it has one (item 369), else its card on this site (item
    228's anchor), with the source in `sameAs`."""
    own_page = event_page_path(event) if event.get("date_iso") else None
    url = SITE_BASE_URL + own_page if own_page in ACTIVE_EVENT_PAGE_PATHS else f"{page_url}#{event.get('anchor_id') or event_anchor_id(event)}"
    return {"@type": "ListItem", "position": position, "item": event_jsonld(event, url)}


def count_next_seven_days(groups: list[tuple[str, str, list[dict]]], today: date) -> int:
    """ROADMAP.md item 384: attendable, dated events in the next 7 days
    (today included) across every group, one per title and start time. The
    sponsor page's proof number: a rolling window, so it doesn't shrink as
    the weekend passes."""
    end = today + timedelta(days=7)
    seen = set()
    for _name, _url, events in groups:
        for e in events:
            if not e.get("title") or not e.get("date_iso") or e.get("attendable") is False:
                continue
            try:
                day = date.fromisoformat(e["date_iso"][:10])
            except ValueError:
                continue
            if today <= day < end:
                seen.add((e["title"].strip().lower(), e["date_iso"]))
    return len(seen)


def build_events_json(groups: list[tuple[str, str, list[dict]]], name: str, now: datetime) -> str:
    """A schema.org ItemList of upcoming Events (ROADMAP.md item 230) - the
    clean machine-readable index agents and NLWeb-style tools read most
    easily. `groups` is [(region_name, region_page_url, events)]; events
    are ordered by start date across groups."""
    rows = [(e, page_url) for _name, page_url, events in groups for e in events if e.get("title") and e.get("date_iso")]
    rows.sort(key=lambda r: r[0]["date_iso"])
    payload = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": name,
        "dateModified": now.isoformat(timespec="seconds"),
        "numberOfItems": len(rows),
        "itemListElement": [_event_list_item(e, page_url, i) for i, (e, page_url) in enumerate(rows, start=1)],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def build_llms_full_txt(groups: list[tuple[str, str, list[dict]]], weekend_date_range: str) -> str:
    """llms-full.txt (ROADMAP.md item 230): this weekend's events as plain
    text, grouped by town, so an agent fetching the llms.txt family gets
    the content itself and not only links. Each line links to the
    event's card on this site."""
    lines = [f"# {SITE_NAME} — this weekend ({weekend_date_range})", ""]
    for region_name, page_url, events in groups:
        lines.append(f"## {region_name}")
        dated = [e for e in events if e.get("title") and e.get("date_iso")]
        if not dated:
            lines.append("- Nothing dated yet this weekend.")
        for e in sorted(dated, key=lambda e: e["date_iso"]):
            label = event_date_label(e["date_iso"]) or ""
            featured = f" (Featured, presented by {e['sponsored_by']})" if e.get("sponsored_by") else ""
            lines.append(f"- {label}: {e['title']}{featured} — {page_url}#{event_anchor_id(e)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_llms_txt(region_summaries: list[dict], source_completeness: dict | None = None, issues: list[dict] | None = None) -> str:
    """llms.txt (llmstxt.org convention, ROADMAP.md Phase 11 #22 - GEO):
    a plain-language map of the site for an AI agent/crawler to read
    directly, generated at build time from the same region_summaries the
    sitemap uses - so it can never drift out of sync with what's actually
    live the way a hand-written one would.
    """
    lines = [
        f"# {SITE_NAME}",
        "",
        "> A hyperlocal weekend/trip planner for Chicago-area ZIP codes. "
        "Aggregates village news, public library events, and park "
        "district programs per town, rebuilt automatically (usually "
        "multiple times a week), so it stays current without a human "
        "keeping it that way.",
        "",
    ]
    if source_completeness:
        lines += [
            f"As of this build, {source_completeness.get('reporting', 0)} of "
            f"{source_completeness.get('expected', 0)} configured sources reported "
            "successfully; the rest is a source that didn't answer this time, not "
            "missing coverage." + last_good_sentence(source_completeness),
            "",
        ]
    lines.append("## Regions")
    for r in region_summaries:
        base = SITE_BASE_URL + r["path"]
        lines.append(f"- [{r['name']} ({r['zip']})]({base}): {r['tagline']}")
    lines += ["", "## This weekend", f"- [Across every region]({SITE_BASE_URL}this-weekend/)"]
    for r in region_summaries:
        base = SITE_BASE_URL + r["path"]
        lines.append(f"- [{r['name']} — this weekend]({base}this-weekend/)")
    # ROADMAP.md item 149: same GEO discoverability as the "This weekend"
    # section above, for the two hub-level views it added.
    lines += ["", "## Today", f"- [Across every region]({SITE_BASE_URL}today/)"]
    for r in region_summaries:
        base = SITE_BASE_URL + r["path"]
        lines.append(f"- [{r['name']} — today]({base}today/)")
    lines += ["", "## Free things to do", f"- [Across every region]({SITE_BASE_URL}free/)"]
    for r in region_summaries:
        base = SITE_BASE_URL + r["path"]
        lines.append(f"- [{r['name']} — free]({base}free/)")
    # ROADMAP.md item 158: the evergreen counterpart to the dated sections
    # above - "what is there to do here at all", not tied to a weekend.
    lines += ["", "## Things to do (evergreen)"]
    for r in region_summaries:
        base = SITE_BASE_URL + r["path"]
        lines.append(f"- [{r['name']} — things to do]({base}things-to-do/)")
    guide_lines = [
        f"- [{g['title']} — {r['name']}]({SITE_BASE_URL}{r['path']}guides/{g['slug']}/)"
        for r in region_summaries
        for g in r.get("guides", [])
    ]
    if guide_lines:
        lines += ["", "## Guides"] + guide_lines
    calendar_lines = [
        f"- [{r['name']} — subscribable calendar (.ics)]({SITE_BASE_URL}{r['path']}calendar.ics)"
        for r in region_summaries
    ]
    lines += ["", "## Calendars"] + calendar_lines
    lines += ["", "## Sponsorship", f"- [Sponsor a region]({SITE_BASE_URL}sponsor/)"]
    lines += ["", "## About", f"- [Who publishes this, and why]({SITE_BASE_URL}about/)"]
    lines += ["", "## Seasonal", f"- [Trick-or-treat hours, all {len(region_summaries)} towns]({SITE_BASE_URL}trick-or-treat/)"]
    lines += ["", "## Feed", f"- [RSS: upcoming events across every region]({SITE_BASE_URL}feed.xml)"]
    lines += [f"- [RSS: {r['name']}]({SITE_BASE_URL}{r['path']}feed.xml)" for r in region_summaries]
    lines += ["", "## Weekly posts (one article a week per town)"]
    lines += [f"- [RSS: {r['name']} this weekend]({SITE_BASE_URL}{r['path']}weekly.xml)" for r in region_summaries]
    # ROADMAP.md item 230: the machine-readable index, and the plain-text
    # content itself, for agents that read this file family.
    lines += [
        "",
        f"## Machine-readable events (schema.org JSON-LD, next {EVENTS_JSON_DAYS} days)",
        f"- [Every region]({SITE_BASE_URL}events.json)",
    ]
    lines += [f"- [{r['name']}]({SITE_BASE_URL}{r['path']}events.json)" for r in region_summaries]
    lines += ["", "## Full text", f"- [This weekend's events, as plain text]({SITE_BASE_URL}llms-full.txt)"]
    if issues:
        lines += ["", "## Past weekly issues", f"- [All issues, newest first]({SITE_BASE_URL}issues/)"]
        lines += [f"- [{i['subject']}]({SITE_BASE_URL}issues/{i['date']}/)" for i in issues[:10]]
    return "\n".join(lines) + "\n"


# AI crawlers worth naming explicitly (ROADMAP.md Phase 11 #22 - GEO).
# `Allow: /` under `User-agent: *` already covers these; naming them is a
# deliberate signal, not a behavior change - fewer than 10% of sources
# cited by AI answer engines rank in Google's organic top 10 for the same
# query, so leaving crawler access unstated costs a channel the existing
# SEO work (Phase 9) doesn't buy on its own.
_AI_CRAWLERS = (
    "GPTBot", "ChatGPT-User", "OAI-SearchBot",  # OpenAI
    "ClaudeBot", "Claude-Web", "anthropic-ai",  # Anthropic
    "PerplexityBot", "Perplexity-User",  # Perplexity
    "Google-Extended",  # Google Gemini / AI Overviews training+grounding
    "CCBot",  # Common Crawl, widely used to train/ground other models
    # ROADMAP.md item 230: published Meta and Apple agent/crawler names.
    "Meta-ExternalAgent", "Meta-ExternalFetcher",  # Meta (incl. Muse fetches)
    "Applebot-Extended",  # Apple Intelligence
)


# ROADMAP.md item 592: the email artifacts (preview, send, conditional; shared
# and per town) and the issue previews are for reading, not search.
ROBOTS_DISALLOW = ["/*email-preview", "/*email-send", "/*email-conditional", "/previews/"]


def build_robots_txt() -> str:
    block = ["Allow: /"] + [f"Disallow: {p}" for p in ROBOTS_DISALLOW]
    lines = ["User-agent: *", *block, ""]
    for bot in _AI_CRAWLERS:
        lines += [f"User-agent: {bot}", *block, ""]
    lines.append(f"Sitemap: {SITE_BASE_URL}sitemap.xml")
    return "\n".join(lines) + "\n"


def structured_date_coverage(blocks: list[dict]) -> tuple[int, int]:
    """(events with a machine-readable date, total events) - an event
    without date_iso is invisible to schema.org/Event rich results and
    can't be added to a calendar, so this is worth watching for silent
    regressions as sources change, not just a one-time check.
    """
    events = [e for b in blocks for e in b["events"]]
    dated = sum(1 for e in events if e.get("date_iso"))
    return dated, len(events)


def region_local_date(region: dict, now_utc: datetime) -> date:
    """"Today" in a region's own timezone, not the build server's -
    matters for what counts as "today"/"this weekend" near midnight.
    Falls back to the UTC date if the configured timezone is missing or
    invalid rather than failing the whole build over it.
    """
    tz_name = region.get("timezone")
    if tz_name:
        try:
            return now_utc.astimezone(ZoneInfo(tz_name)).date()
        except Exception:
            logger.warning("Invalid timezone %r for region %s, using UTC", tz_name, region.get("id"))
    return now_utc.date()


def format_date_range(start: date, end: date) -> str:
    """"Aug 29–30" when both dates share a month, "Aug 29–Sep 1" when
    they don't - avoids the redundant "Aug 29–Aug 30" a naive per-date
    format would produce.
    """
    if start == end:
        return start.strftime("%b %-d")
    if start.month == end.month:
        return f"{start.strftime('%b %-d')}–{end.day}"
    return f"{start.strftime('%b %-d')}–{end.strftime('%b %-d')}"


BREAK_SUMMARY: dict = {"on": False}  # item 719: set each build, Dec 19 - Jan 3 while the break pages are live


def build_weekly_summary_txt(
    region: dict, weekend_events: list[dict], evergreen: list[dict], region_url: str, weekend_date_range: str, nearby: list[dict] | None = None,
    hub_entries: list[dict] | None = None,
) -> str:
    """A short, plain-text block the owner can paste into an existing
    local Facebook group in about thirty seconds (ROADMAP.md Phase 11
    #33) - distribution without taking on a managed community's
    moderation duty, which the near-zero-owner-time constraint rules out.
    Built from the same real, already-fetched data every other view
    uses - never invents an event to fill space. Honest empty state when
    nothing's dated this weekend, same philosophy as every other view.

    Split into a post body and a separate first-comment block (ROADMAP.md
    Phase 11 #76) rather than one block with the link inline - Facebook
    has down-weighted posts containing an external link since 2017, and
    a reply to your own post is worth roughly 27x a like, so the link
    belongs in the first comment, not the post, and the post should end
    on a real question rather than a parenthetical to invite exactly
    that reply.

    Leads with a `SUBJECT:` line (ROADMAP.md Phase 11 #91) matching this
    file's own `POST`/`FIRST COMMENT` convention - a label for whoever's
    reading, not text to paste into Facebook, same distinction that
    landed the subject line in the wrong place in the email template.
    """
    subject_line = f"SUBJECT: {build_email_subject_line(region, weekend_events)}\n\n"
    post_lines = [f"What's happening in {region['name']} this weekend ({weekend_date_range}):", ""]
    if BREAK_SUMMARY.get("on"):  # item 719: over the break, the break guide leads and is the link
        post_lines = [f"Kids home for winter break? A free guide to the next two weeks in {region['name']} is in the first comment.", ""] + post_lines
        region_url = region_url.rstrip("/") + "/winter-break/?utm_source=facebook&utm_campaign=winterbreak"
    for event in hub_entries or []:  # item 584: the town's own hub entries lead
        prefix = f"{event['date']} — " if event.get("date") else ""
        post_lines.append(f"- {prefix}{event['title']}")
    if nearby:  # item 584: the same fill as the page
        for event in weekend_events[:6]:
            prefix = f"{event['date']} — " if event.get("date") else ""
            post_lines.append(f"- {prefix}{event['title']}")
        post_lines.append("Also within ten miles:" if weekend_events or hub_entries else f"Quiet in {region['name']} this weekend; here's what's on within ten miles:")
        for event in nearby[:6]:
            prefix = f"{event['date']} — " if event.get("date") else ""
            post_lines.append(f"- {prefix}{display_title(event['title'])} ({event['nearby_town']})")
    elif weekend_events or hub_entries:
        for event in weekend_events[:6]:
            prefix = f"{event['date']} — " if event.get("date") else ""
            featured = f" (Featured, presented by {event['sponsored_by']})" if event.get("sponsored_by") else ""
            post_lines.append(f"- {prefix}{event['title']}{featured}")
    else:
        highlights = [e for e in evergreen if "free" in e.get("tags", [])][:3]
        if highlights:
            post_lines.append("Nothing new dated for this weekend yet, but a few things worth knowing about:")
            for item in highlights:
                post_lines.append(f"- {item['title']}")
        else:
            post_lines.append("Nothing dated for this weekend yet - the full guide has what's coming up.")
    post_lines.append("")
    post_lines.append("Anything I've missed this weekend?")

    return (
        subject_line
        + "POST (paste this as your post - no link, so Facebook doesn't downrank it):\n\n"
        + "\n".join(post_lines)
        + "\n\n"
        "FIRST COMMENT (reply to your own post with this right after - the link goes here instead):\n\n"
        f"See everything: {region_url}\n"
        "(Pulled automatically from the village, library, and park district — several times a week.)\n"
    )


_SUBJECT_LINE_STOPWORDS = {"and", "the", "a", "an", "of"}


def _significant_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return {w for w in words if w not in _SUBJECT_LINE_STOPWORDS}


def _is_near_duplicate_title(a: str, b: str) -> bool:
    """Two titles that would read as "the same thing" named twice in one
    subject line - e.g. "Oktoberfest" and "Fall Festival & Oktoberfest"
    (ROADMAP.md Phase 11 #86, a real pair this shipped with). Neither
    title is wrong and neither should be dropped from the digest itself
    - this only decides which two get *named* in the subject line.
    One title's significant words being a subset of the other's (after
    lowercasing and dropping stopwords/"&") is close enough to collide.
    """
    tokens_a, tokens_b = _significant_tokens(a), _significant_tokens(b)
    if not tokens_a or not tokens_b:
        return False
    return tokens_a <= tokens_b or tokens_b <= tokens_a


def build_email_subject_line(region: dict, weekend_events: list[dict]) -> str:
    """ROADMAP.md Phase 11 #80: settle the subject-line format before
    there's a list whose open rates become a trend somebody judges,
    since the habit calcifies the moment sending starts. Format: name
    the town, lead with the specific, state the count - "This weekend
    in Mount Prospect: Oktoberfest, a free fall fest, and 6 more."
    is the pass's own example, but real event titles are used here
    rather than inventing descriptive phrasing not grounded in the
    actual data - clarity over cleverness stays true either way, and a
    real title is never wrong the way a guessed paraphrase could be.

    A selection rule, not a filter (item 86): the second title named is
    the first one that doesn't read as a near-duplicate of the first,
    so two real, distinct events never collapse into what looks like
    one event named twice. If every remaining title collides, name just
    the first and let the count carry the rest.

    Only picks from `attendable` events (item 90, found from a real send
    that headlined "Half-Day Student Attendance" as a weekend plan): a
    school closure or office closure is real and worth knowing, but
    nobody drives somewhere for one, so it must never win the subject
    line. Falls back to the honest "what's coming up" empty state if a
    weekend has no attendable events at all, same as having none at all.

    Also never picks a `recurring` event (ROADMAP.md item 141) - the same
    farmers market named in twenty consecutive subject lines is exactly
    how a digest starts reading as automated filler, the design caveat
    item 141 raised explicitly. A recurring event still counts toward
    the "and N more" tally, same as a non-attendable one doesn't count
    at all - two different kinds of "real, but not the headline."
    """
    name = region["name"]
    # A paid Featured event never decides the subject line (item 245).
    attendable = [e for e in weekend_events if e.get("attendable", True) and not e.get("sponsored_by")]
    if not attendable:
        return f"This weekend in {name}: what's coming up"

    headline_candidates = [e for e in attendable if not e.get("recurring")]
    if not headline_candidates:
        return f"This weekend in {name}: what's coming up"

    total = len(attendable)
    first = headline_candidates[0]["title"]
    if total == 1:
        return f"This weekend in {name}: {first}"

    second = next(
        (e["title"] for e in headline_candidates[1:] if not _is_near_duplicate_title(first, e["title"])),
        None,
    )
    if second is None:
        remaining = total - 1
        return f"This weekend in {name}: {first}, and {remaining} more"

    more = total - 2
    if more == 0:
        return f"This weekend in {name}: {first} and {second}"
    return f"This weekend in {name}: {first}, {second}, and {more} more"


# ROADMAP.md item 207: preview text shows 35-140 characters depending
# on the mail client, with 40-90 the reported safe zone across major
# clients. 90 keeps every client's truncation point inside real content
# rather than mid-word in a client with a shorter window.
PREHEADER_MAX_LEN = 90


def _pick_preheader_titles(attendable_events: list[dict], limit: int = 2) -> list[str]:
    """First `limit` distinct, non-recurring titles for the preheader -
    the same near-duplicate/recurring exclusion build_email_subject_line()
    already uses for the subject line, reused here since it is the same
    "what is actually distinctive about this issue" question, just
    feeding the preheader instead.
    """
    candidates = [e for e in attendable_events if not e.get("recurring") and not occasion_far(e) and not e.get("run_end")]  # items 670, 689
    picked: list[str] = []
    for e in candidates:
        title = e["title"]
        if any(_is_near_duplicate_title(title, p) for p in picked):
            continue
        picked.append(title)
        if len(picked) >= limit:
            break
    return picked


def build_email_preheader(count: int, titles: list[str]) -> str:
    """Hidden inbox preview text (ROADMAP.md item 207). Without one,
    every client falls back to whatever visible text comes first in
    <body>, which on this template is the wordmark and issue date -
    largely repeating the subject line rather than complementing it.
    Deliberately never names a region: the subject line already does,
    and item 207's own finding was a preview that mostly restated the
    subject rather than adding something new.
    """
    if count == 0:
        return "Nothing new dated yet this week — see what's evergreen and coming up"
    if not titles:
        body = f"{count} thing{'s' if count != 1 else ''} this weekend"
    elif len(titles) == 1:
        body = f"{count} thing{'s' if count != 1 else ''} this weekend — incl. {titles[0]}"
    else:
        body = f"{count} things this weekend — incl. {titles[0]} and {titles[1]}"
    return truncate(body, PREHEADER_MAX_LEN)


def render_email_digest(
    region: dict,
    weekend_events: list[dict],
    evergreen: list[dict],
    region_url: str,
    weekend_date_range: str,
    sponsor: dict | None,
    newsletter: dict | None = None,
    *,
    preview: bool = False,
    now: datetime | None = None,
) -> str:
    """The actual email HTML (ROADMAP.md Phase 11 #36) - a gate on items
    24/31, not a standalone feature, since nothing sends yet without
    SPF/DKIM/DMARC (item 47). Built from scratch in templates/
    email_digest.html.j2 rather than reusing region.html.j2, which uses
    flexbox/grid, web fonts and CSS the mail clients this has to render
    in (especially Outlook's Word engine) don't support. Reuses the same
    already-fetched weekend_events/evergreen data as
    build_weekly_summary_txt - never invents content to fill space.

    `preview=True` adds the "PREVIEW ONLY" annotation row naming the
    subject line to paste; `preview=False` (the default, used for the
    file that actually gets sent) omits it. ROADMAP.md Phase 11 #91: a
    real send shipped that row as the first line of body copy, because
    the intended workflow - select all, copy, paste into Buttondown -
    pastes the whole file including the warning about itself. A warning
    inside the thing it warns about gets pasted along with it every
    time, so the two files are now byte-identical except for this row.
    """
    env = get_template_env()
    template = env.get_template("email_digest.html.j2")
    evergreen_highlights = [e for e in evergreen if "free" in e.get("tags", [])][:3]
    # ROADMAP.md Phase 11 #90: a school half-day or office closure is real
    # and belongs on the site, but must never be presented as a weekend
    # event to attend - split it into its own "Also this week" line
    # instead of interleaving it with attendable events as an equal.
    attendable_events = [e for e in weekend_events if e.get("attendable", True)]
    informational_events = [e for e in weekend_events if not e.get("attendable", True)]
    return template.render(
        text_friend_url=text_friend_url(),
        region=region,
        weekend_events=prepare_email_events(attendable_events, limit=6),
        informational_events=informational_events,
        evergreen_highlights=evergreen_highlights,
        region_url=region_url,
        weekend_date_range=weekend_date_range,
        sponsor=sponsor,
        subject_line=build_email_subject_line(region, weekend_events),
        preheader=build_email_preheader(len(attendable_events), _pick_preheader_titles(attendable_events)),
        newsletter=newsletter or {"configured": False},
        preview=preview,
        seasonal_link=seasonal_email_link(now or datetime.now(timezone.utc)),
    )


def _join_names(names: list[str], conjunction: str = "and") -> str:
    """"X", "X and Y", or "X, Y, and Z" - natural-language joining for the
    combined email's subject line and headline. `conjunction` defaults
    to "and" (those two call sites); item 177's collapsed-empty-regions
    line passes "or" instead, since it's naming alternatives ("nothing
    dated yet in A, B, or C") rather than a set that's all true at once.
    """
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} {conjunction} {names[1]}"
    return ", ".join(names[:-1]) + f", {conjunction} {names[-1]}"


# ROADMAP.md item 217: most clients show roughly 40-60 subject
# characters before truncating, and the subject now carries event
# titles that vary in length week to week.
SUBJECT_MAX_LEN = 50  # ROADMAP.md item 363: about 33 characters show on a phone, 30-50 recommended
HALLOWEEN_SUBJECT_MAX_LEN = 60  # item 348's fixed Halloween subject is exempt


def _round_robin_attendable(sections: list[dict]) -> list[dict]:
    """Every attendable event, interleaved across regions (first from
    each region, then second from each, ...), so the titles a subject
    line picks aren't all from whichever town sorts first."""
    # A paid Featured event never decides the subject line (item 245).
    per_region = [[e for e in s["weekend_events"] if e.get("attendable", True) and not e.get("sponsored_by")] for s in sections]
    interleaved = []
    for i in range(max((len(r) for r in per_region), default=0)):
        interleaved.extend(r[i] for r in per_region if i < len(r))
    return interleaved


# ROADMAP.md item 222: words that mark a one-off community occasion -
# the kind of thing a subject line should lead with - versus a routine
# programme, which shouldn't, even when it happens to sort first.
_OCCASION_WORDS = re.compile(
    r"\b(?:fest|festival|oktoberfest|fair|parade|market|concert|tree lighting|"
    r"trick[- ]or[- ]treat|carnival|celebration|halloween|harvest|holiday|"
    r"fireworks|craft show|art show|block party|5k|fun run|kwanzaa|first day hikes?|new year['\u2019]?s day hikes?)\b",  # item 644
    re.I,
)
_ROUTINE_WORDS = re.compile(
    r"\b(?:class|classes|lesson|lessons|workshop|meeting|board|council|session|"
    r"practice|club|drawing|tutoring|lab|open gym|registration|closed|closure)\b",
    re.I,
)
_TRAILING_YEAR = re.compile(r"\s*[-–—:,]?\s*\(?\b(?:19|20)\d\d\b\)?\s*$")
_TRAILING_SESSION = re.compile(
    r"\s*\((?:(?:week|session|part|day|class)\s*\d+(?:\s*of\s*\d+)?|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\)\s*$", re.I
)


def _clean_subject_title(title: str) -> str:
    """A title as it should read in a subject line (item 222): no trailing
    year or edition token ("Life Drawing at the Library 2026") and no
    session suffix ("(Week 5 of 5)"). Card titles stay as published -
    this only shapes the subject."""
    cleaned = _TRAILING_SESSION.sub("", title).strip()
    # "Class of 2026" names a cohort, not an edition - keep that year.
    if not re.search(r"\bof\s+(?:19|20)\d\d\s*$", cleaned, re.I):
        cleaned = _TRAILING_YEAR.sub("", cleaned).strip()
    cleaned = _TRAILING_SESSION.sub("", cleaned).strip()
    return cleaned or title


def _occasion_score(event: dict) -> int:
    """How strongly an event should lead a subject line (item 222). A
    festival beats a library class even when the class sorts first."""
    title = event.get("title", "")
    tags = set(event.get("tags") or [])
    score = 0
    if _OCCASION_WORDS.search(title):
        score += 3
    if _ROUTINE_WORDS.search(title):
        score -= 2
    if "free" in tags:
        score += 1
    if "kid_friendly" in tags:
        score += 1
    return score


def subject_lead_form(title: str, total: int) -> str:
    """Item 698: the first pick's title as the subject can carry it. When the
    whole title doesn't fit with "and N more this weekend", a leading series
    label is dropped ("Movie at the Branch: Paw Patrol: The Dino Movie" ->
    "Paw Patrol: The Dino Movie"); the event's own name is never cut."""
    suffix = f" and {max(total - 1, 0)} more this weekend"
    if len(title) + len(suffix) <= SUBJECT_MAX_LEN or ": " not in title:
        return title
    rest = title.split(": ", 1)[1].strip()
    return rest if len(rest.split()) >= 2 else title


def _fit_subject(titles: list[str], total: int, lone_leads: list[str] | None = None, towns: int = 0) -> str:
    """'{A}, {B} and N more this weekend' within SUBJECT_MAX_LEN.

    Never cuts a title (items 363 and 225): the first form that fits whole
    wins - two titles with the count, the lead alone with the count, the
    next-ranked titles alone, two titles without the count - and the last
    resort is the plain "N things to do this weekend in M towns". No "…" and
    no "+ N more". "and" rather than "&" because real titles contain "&"
    themselves.
    """
    def compose(named: list[str]) -> str:
        more = total - len(named)
        if len(named) == 1:
            return f"{named[0]} this weekend" if more == 0 else f"{named[0]} and {more} more this weekend"
        lead = f"{named[0]}, {named[1]}" if more else f"{named[0]} and {named[1]}"
        return f"{lead} and {more} more this weekend" if more else f"{lead} this weekend"

    leads = lone_leads if lone_leads is not None else titles
    candidates = [compose(titles[:2])] if len(titles) >= 2 else []
    candidates += [compose([t]) for t in leads]
    if lone_leads and total > 1:  # item 698: the lead without the count, before another title takes its place
        candidates += [f"{t} and more this weekend" for t in lone_leads]
    candidates += [compose([t]) for t in titles if t not in leads]
    if len(titles) >= 2:
        candidates.append(f"{titles[0]} and {titles[1]}")
    for subject in candidates:
        if len(subject) <= SUBJECT_MAX_LEN:
            return subject
    places = f" in {towns} towns" if towns > 1 else ""
    return f"{total} thing{'s' if total != 1 else ''} to do this weekend{places}"


def load_delivery_overrides() -> dict[date, datetime]:
    """ROADMAP.md item 491: config/newsletter.yaml's `delivery_overrides`
    ({Thursday: naive local time}), the same entries the send job reads."""
    cfg = load_yaml(CONFIG_DIR / "newsletter.yaml") if (CONFIG_DIR / "newsletter.yaml").exists() else {}
    out = {}
    for day, when in (cfg.get("delivery_overrides") or {}).items():
        try:
            out[date.fromisoformat(str(day))] = datetime.fromisoformat(str(when)).replace(tzinfo=None)
        except ValueError:
            continue
    return out


def email_delivery_time(now: datetime, overrides: dict[date, datetime] | None = None) -> datetime:
    """ROADMAP.md item 486: the Thursday 07:00 Central the scheduled send
    delivers at (send_newsletter.next_thursday_morning), as naive local time.
    The build on a Thursday itself counts from now (the issue is out or
    going out today), never from the next week's Thursday."""
    local_now = now.astimezone(LOCAL_TZ).replace(tzinfo=None)
    candidate = local_now.replace(hour=7, minute=0, second=0, microsecond=0) + timedelta(days=(3 - local_now.weekday()) % 7)
    overrides = load_delivery_overrides() if overrides is None else overrides
    if candidate.date() in overrides:  # item 491: a moved issue (Thanksgiving's Wednesday)
        candidate = overrides[candidate.date()]
    return max(candidate, local_now)


def on_sale_subject(on_sale: list[dict] | None, now: datetime | None, count: int) -> str | None:
    """ROADMAP.md item 483: the week's time-critical item leads the subject when
    a sale opens within 4 days of the send: "🚂 Holiday Train tickets go on sale
    Monday · 38 things this weekend"."""
    if not on_sale or now is None:
        return None
    # Item 486: measured from the Thursday the issue is delivered, not the
    # (often Wednesday-evening) build, so a Monday sale still leads.
    ref = email_delivery_time(now)
    soon = [o for o in on_sale if o.get("short") and o["opens"] > ref and (o["opens"].date() - ref.date()).days <= 4]  # calendar days: a Thursday send covers Monday
    if not soon:
        return None
    o = soon[0]
    day = o["opens"].strftime("%A")
    tail = f" · {count} things this weekend" if count else ""
    return f"{o['emoji']} {o['short']} go on sale {day}{tail}"


def is_weekday_daytime(event: dict) -> bool:
    """ROADMAP.md item 667: Monday - Friday, starting before 3 PM (most
    readers are at work). A date-only event isn't."""
    iso = event.get("date_iso") or ""
    if len(iso) < 16 or iso[11:16] == "00:00":
        return False
    try:
        start = datetime.fromisoformat(iso)
    except ValueError:
        return False
    return start.weekday() < 5 and start.time() < time(15, 0)


def build_combined_email_subject_line(sections: list[dict], now: datetime | None = None, top_picks: list[dict] | None = None, on_sale: list[dict] | None = None) -> str:
    """ROADMAP.md Phase 11 #105: one subject line for every region, since
    Buttondown's free-plan list has no per-region segmentation and every
    subscriber receives the same issue.

    ROADMAP.md item 217: leads with what is happening, not which towns.
    The town-list version read "This weekend across Arlington Heights,
    Mount Prospect, and Wheeling" on three sends in a row - identical
    each week, no reason to open, and it left out every town with
    nothing dated. Same selection rules as the single-region subject
    (item 83): attendable only (item 90), never a recurring event (item
    141), no near-duplicate second title (item 86). The towns move to
    the preheader (build_combined_email_preheader), so subject and
    preview never repeat each other.
    """
    # ROADMAP.md item 348: the Halloween-weekend issue has one fixed subject.
    if now is not None and email_edition(now) == "halloween":
        count = _COUNT_WORDS.get(len(sections), str(len(sections))).lower()
        return truncate(f"Trick-or-treat hours, all {count} towns, plus Halloween weekend", HALLOWEEN_SUBJECT_MAX_LEN)
    # ROADMAP.md item 393: so does the Thanksgiving-weekend issue (the Wednesday
    # before); the longer wording is 66 characters, so the short form is used.
    if now is not None and email_edition(now) == "holiday":
        return "Thanksgiving weekend: lights, shops & more"
    attendable = _round_robin_attendable(sections)
    lead = on_sale_subject(on_sale, now, len(attendable))  # item 483
    if lead:
        return lead
    if not attendable:
        return f"This week across {_join_names([s['region_name'] for s in sections])}: what's coming up"
    # Item 222: lead with the most notable occasion, not whichever event
    # round-robin order puts first. sorted() is stable, so ties keep the
    # round-robin spread across towns.
    ranked = sorted(attendable, key=lambda e: (not is_weekday_daytime(e), _occasion_score(e)), reverse=True)  # item 667
    # ROADMAP.md item 364: lead with the email's first "Don't miss" pick and
    # name a pick from a different town second; the occasion score only
    # orders what is left.
    ordered = ranked
    lead_first = bool(top_picks)
    if top_picks and top_picks[0].get("_headliner"):  # item 524: the season's headliner leads the subject
        return headliner_subject(top_picks[0], len(attendable))
    if lead_first:
        # Item 667: a weekday-morning or -afternoon pick doesn't lead the subject when an evening or weekend one can.
        first = next((p for p in top_picks if not is_weekday_daytime(p)), top_picks[0])
        rest = [p for p in top_picks if p is not first]
        second = next((p for p in rest if p.get("pick_town") != first.get("pick_town")), None) or (rest[0] if rest else None)
        chosen = [p for p in (first, second) if p]
        keys = {(p.get("title"), p.get("url")) for p in chosen}
        ordered = chosen + [e for e in ranked if (e.get("title"), e.get("url")) not in keys]
    cleaned = [dict(e, title=display_title(_clean_subject_title(e["title"]))) for e in ordered]
    titles = _pick_preheader_titles(cleaned, limit=5)
    if lead_first and cleaned and not cleaned[0].get("run_end"):
        # ROADMAP.md item 698: the subject leads with the email's own first pick, even
        # one the preheader filter would skip as a series ("Build and Watch: The Lorax").
        lead = cleaned[0]["title"]
        others = [t for t in titles if t != lead and not _is_near_duplicate_title(t, lead)]
        titles = [subject_lead_form(lead, len(attendable))] + others[:4]
    if not titles:
        with_events = [s["region_name"] for s in sections if any(e.get("attendable", True) for e in s["weekend_events"])]
        return f"{len(attendable)} things to do this weekend in {len(with_events)} towns"
    scores = {e["title"]: _occasion_score(e) for e in cleaned}
    best = max((scores.get(title, 0) for title in titles), default=0)
    lone_leads = [titles[0]] if lead_first else [title for title in titles if scores.get(title, 0) == best]
    towns = sum(1 for s in sections if any(e.get("attendable", True) and not e.get("sponsored_by") for e in s["weekend_events"]))
    return _fit_subject(titles, len(attendable), lone_leads, towns)


def build_combined_email_preheader(sections: list[dict]) -> str:
    """ROADMAP.md item 217 swaps roles with item 207: once the subject
    carries the event titles, the preview names every covered town -
    including the ones with nothing dated this weekend, which the old
    subject silently dropped - and never repeats a title."""
    if not any(e.get("attendable", True) for s in sections for e in s["weekend_events"]):
        return build_email_preheader(0, [])
    return truncate(f"Across {_join_names([s['region_name'] for s in sections])}", PREHEADER_MAX_LEN)


# ROADMAP.md item 257: an email entry a reader can act on without clicking.
# Communico library feeds (MPPL, DPPL) start their description with the
# event's own date and time ("Sunday, October 04 2026 12:15pm - 1:15pm"),
# which the email already shows in its own line, so it is dropped here.
_DESCRIPTION_DATE_PREFIX = re.compile(
    r"^\s*(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,?\s+[A-Za-z]+\s+\d{1,2},?\s+\d{4}"
    r"(?:\s+\d{1,2}(?::\d{2})?\s*[ap]m(?:\s*[-–]\s*\d{1,2}(?::\d{2})?\s*[ap]m)?)?\s*",
    re.I,
)
EMAIL_BLURB_MAX_LEN = 90


def event_time_label(date_iso: str | None) -> str | None:
    """"10:00 AM" for a timed event, None for an all-day or untimed one. A
    midnight time is how the pipeline represents "no time given" (the same
    rule as schema_start_date), so it is never shown as 12:00 AM."""
    if not date_iso or "T" not in date_iso:
        return None
    try:
        dt = datetime.fromisoformat(date_iso)
    except ValueError:
        return None
    if dt.time() == time(0, 0):
        return None
    return dt.strftime("%-I:%M %p")


_LEADING_CONTACT_TOKEN = re.compile(r"^(?:[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://\S+|www\.\S+)\s+(?=\S)")


def strip_description_header(detail: str | None) -> str:
    """A description with its leading Communico date/time header removed and
    whitespace collapsed - what a card shows beneath the date and time it
    already displays."""
    text = _DESCRIPTION_DATE_PREFIX.sub("", detail or "")
    text = re.sub(r"\s+", " ", text).strip(" -–:")
    # ROADMAP.md item 333: a bare contact email or URL ahead of the first sentence.
    return _LEADING_CONTACT_TOKEN.sub("", text)


# ROADMAP.md item 566: a blurb never opens with ticket boilerplate and the
# run of dates and times after it, and never ends on a stray staff code ("TR").
_TICKET_LEAD = re.compile(r"^\s*(?i:purchase|buy|get)\s+(?i:tickets)(?:\b|(?=[A-Z]))[\s:.-]*")  # item 595: "Purchase TicketsHoliday"
# Item 595: "December 6, 2026: 7:00 PM" runs with no weekday, after a repeated title.
_PLAIN_DATE_RUN = re.compile(r"^(?:\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s*(?:\d{4})?\s*[:,|]?\s*(?:\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?(?:\s*&\s*\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?)*)?\s*)+", re.IGNORECASE)
_PHONE_ONLY = re.compile(r"^(?:please\s+)?(?:call|contact|phone)\b[^.]{0,120}?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}[^.]{0,40}\.?$", re.IGNORECASE)
_DATE_RUN = re.compile(r"^(?:\s*(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)[a-z]*,?\s+[a-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s*(?:\d{4})?\s*(?:\|\s*)?(?:\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?(?:\s*&\s*\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?)*)?\s*)+", re.IGNORECASE)
_TRAILING_CODE = re.compile(r"([.!?])\s+[A-Z]{1,2}\s*$")


def clean_blurb(text: str | None, title: str = "") -> str | None:
    if not text:
        return text
    if _TICKET_LEAD.match(text):
        text = _TICKET_LEAD.sub("", text, count=1)
        t = (title or "").strip()
        if t and text.lower().startswith(t.lower()):  # item 595: the title repeated after the boilerplate
            text = _PLAIN_DATE_RUN.sub("", text[len(t):], count=1)
        text = _DATE_RUN.sub("", text, count=1)
        text = _PLAIN_DATE_RUN.sub("", text, count=1)
        text = re.sub(r"^\s*tickets?:\s*(?:(?:standard|regular|general(?:\s+admission)?)\s*[–-]?\s*(?=\$))?[^A-Za-z]*(?:\|[^A-Za-z]*)*(?:for\s+\w+\s*)?", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^\s*about the show:\s*", "", text, flags=re.IGNORECASE)
    text = _TRAILING_CODE.sub(r"\1", text.strip())
    if _PHONE_ONLY.match(text.strip()):  # item 595: no blurb rather than a phone instruction
        return None
    return text.strip() or None


_ONE_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?", re.IGNORECASE)


def single_time_in_text(text: str | None) -> str | None:
    """Item 566: the event's own single start time from its text ("7:30pm"), or
    None when there is none or more than one distinct time."""
    found = {(int(h) % 12 + (12 if ap.lower() == "p" else 0), int(m or 0)) for h, m, ap in _ONE_TIME.findall(text or "")}
    if len(found) != 1:
        return None
    h, m = found.pop()
    return time(h, m).strftime("%-I:%M %p")


def email_blurb(detail: str | None, title: str = "", max_len: int = EMAIL_BLURB_MAX_LEN) -> str | None:
    """One line of description for an email entry: whitespace collapsed, a
    leading Communico date/time header removed, trimmed to `max_len` at a
    word boundary. None when nothing useful is left, or the text only
    repeats the title - never a placeholder."""
    text = clean_blurb(strip_description_header(detail), title)
    if not text or text.lower().rstrip(".…") == (title or "").strip().lower():
        return None
    if len(text) <= max_len:
        return text
    cut = text[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–")
    return (cut or text[: max_len - 1]) + "…"


def email_event_where(event: dict) -> str | None:
    """Where the event is, as plainly as we know: the configured venue (a
    library's events happen at the library), else the publishing source's
    short name ("Village of Palatine" from "Village of Palatine — News")."""
    where = event.get("venue") or (event.get("source") or "").split(" — ")[0].strip()
    return where or None


# ROADMAP.md item 268: which events lead a family-facing weekend list. Words
# and tags live in config/relevance.yaml so a wrong call is a one-line fix.
RELEVANCE_PATH = CONFIG_DIR / "relevance.yaml"


@lru_cache(maxsize=1)
def load_relevance_config() -> dict:
    try:
        data = load_yaml(RELEVANCE_PATH)
    except OSError:
        data = {}
    boost = [str(t) for t in data.get("boost_tags") or []]
    words = [str(w).lower() for w in data.get("adult_title_keywords") or []]
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.I) if words else None
    def phrases(key: str):
        items = [str(w).lower() for w in data.get(key) or []]
        return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in items) + r")(?!\w)", re.I) if items else None

    return {
        "boost_tags": boost, "adult_pattern": pattern, "partisan_pattern": phrases("exclude_partisan"), "civic_pattern": phrases("keep_civic"),
        "pick_min_score": int(data.get("pick_min_score") or 0), "not_a_pick_pattern": phrases("not_a_pick"),
    }


def filter_partisan_events(blocks: list[dict], config: dict | None = None) -> tuple[list[dict], list[dict]]:
    """ROADMAP.md item 361: drop party and campaign meetings from a region's
    fetched blocks (matched whole-word on title and description), keeping
    civic information - an event that also matches a `keep_civic` phrase
    stays. Returns (blocks, the excluded events); every exclusion is logged
    with its source so a wrong call is visible and fixable in the YAML."""
    config = config if config is not None else load_relevance_config()
    partisan, civic = config.get("partisan_pattern"), config.get("civic_pattern")
    if partisan is None:
        return blocks, []
    kept_blocks, excluded = [], []
    for block in blocks:
        kept = []
        for event in block["events"]:
            text = f"{event.get('title') or ''}. {event.get('detail') or ''}"
            if partisan.search(text) and not (civic and civic.search(text)):
                excluded.append(event)
                logger.info("Excluded partisan listing %r from %s", event.get("title"), event.get("source") or block.get("section"))
            else:
                kept.append(event)
        kept_blocks.append({**block, "events": kept})
    return kept_blocks, excluded


CELEBRATIONS_PATH = CONFIG_DIR / "celebrations.yaml"


@lru_cache(maxsize=1)
def load_celebrations() -> list[dict]:
    try:
        data = load_yaml(CELEBRATIONS_PATH)
    except OSError:
        data = {}
    return [c for c in (data.get("celebrations") or []) if c.get("name") and c.get("keywords")]


def active_celebrations(day: date, celebrations: list[dict] | None = None) -> list[dict]:
    """Celebrations whose window includes `day` (ROADMAP.md item 295)."""
    active = []
    for c in load_celebrations() if celebrations is None else celebrations:
        if c.get("date"):
            center = _parse_promo_day(c["date"])
            if center and center - timedelta(days=int(c.get("days_before", 0))) <= day <= center + timedelta(days=int(c.get("days_after", 0))):
                active.append(c)
        elif c.get("start") and c.get("end"):
            md = (day.month, day.day)
            start = tuple(int(x) for x in str(c["start"]).split("-"))
            end = tuple(int(x) for x in str(c["end"]).split("-"))
            if start <= md <= end:
                active.append(c)
    return active


def annotate_celebrations(blocks: list[dict], day: date, celebrations: list[dict] | None = None) -> None:
    """Set `celebration` on every event that matches an open celebration's
    keywords, in place. Matched on the title and description."""
    active = active_celebrations(day, celebrations)
    if not active:
        return
    for block in blocks:
        for e in block.get("events", []):
            text = f"{e.get('title') or ''} {e.get('detail') or ''}".lower()
            for c in active:
                if any(str(k).lower() in text for k in c["keywords"]):
                    e["celebration"] = c["name"]
                    break


def family_relevance(event: dict) -> int:
    """A small score for ordering: +1 for each boost tag the event carries
    (kid-friendly, free, outdoor), +1 for a celebration the feeds carry (item
    295), -2 for each adult-programme word in the title. Reorders only;
    nothing is ever hidden by it."""
    cfg = load_relevance_config()
    tags = set(event.get("tags") or [])
    score = sum(1 for t in cfg["boost_tags"] if t in tags) + (1 if event.get("celebration") else 0)
    if cfg["adult_pattern"] is not None:
        score -= 2 * len(cfg["adult_pattern"].findall(event.get("title") or ""))
    return score


_SERVICE_LISTING = re.compile(r"resource table|clerk'?s office|\btax (?:help|assistance|prep(?:aration)?)\b|\bnotary\b|benefits? (?:help|enrollment)|\boffice hours\b", re.IGNORECASE)


def is_service_listing(title: str | None) -> bool:
    """ROADMAP.md item 596: an agency's service session ("Cook County Clerk's
    Office - Resource Table", tax help, a notary) stays on the town page but
    out of the email's weekend lists and the counts in its subject and hero."""
    return bool(_SERVICE_LISTING.search(title or ""))


_REG_SENTENCE = re.compile(r"^(?:please\s+)?(?:register|registration(?:\s+is)?\s+(?:required|recommended)|pre-?registration(?:\s+is)?\s+required|rsvp|sign\s*up|space is limited|seating is limited)\b[^.!?]{0,160}[.!?]?$", re.IGNORECASE)


def is_registration_only(detail: str | None) -> bool:
    """ROADMAP.md item 599: a description that is only a registration
    instruction ("Please register online or by calling 4th Floor desk at
    847-...") says nothing a "Registration required" chip doesn't."""
    text = re.sub(r"\s+", " ", detail or "").strip()
    if not text or len(text) > 240:
        return False
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", text) if x]
    return all(_REG_SENTENCE.match(x) for x in sentences)


def ics_event_url(source: dict, item: dict) -> str | None:
    """The card's link: the item's own URL, unless an ICS item's "URL" is the
    feed file itself (older fetches and cached last-good copies)."""
    url = safe_http_url(item.get("url"))
    if source.get("type") == "ics" and url and (url == source.get("url") or "icalendar.aspx" in url.lower() or url.lower().split("?")[0].endswith(".ics")):
        url = None
    return url or ics_fallback_url(source, item) or ""


def ics_fallback_url(source: dict, item: dict) -> str | None:
    """ROADMAP.md item 593: an ICS event with no URL of its own links the
    source's `event_page_url` (with `{uid}`) when config has one, else its
    public `calendar_page`; never the feed file itself."""
    if source.get("type") != "ics":
        return None
    pattern, uid = source.get("event_page_url"), str(item.get("uid") or "").strip()
    if pattern and uid and "{uid}" in pattern:
        return safe_http_url(pattern.replace("{uid}", quote(uid, safe="")))
    return safe_http_url(source.get("calendar_page"))


_FULL_DATE = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)\b")


DATE_CHECKS_PATH = ROOT / "data" / "date_checks.json"
DATE_CHECKS: dict = {}  # item 598: {event url: {"checked": "YYYY-MM-DD", "dates": [ISO dates on the page]}}


def _page_dates(url: str, today: date, fetch=None) -> list[str] | None:
    """Item 598: the full dates an event's own page names, fetched at most once
    a day (cached in data/date_checks.json). None when the page can't be read."""
    entry = DATE_CHECKS.get(url)
    if entry and entry.get("checked") == today.isoformat():
        return entry.get("dates")
    try:
        if fetch is None:
            import fetchers
            fetch = lambda u: fetchers._get(u).text  # noqa: E731
        html = fetch(url)
    except Exception as exc:  # noqa: BLE001 - a page we can't read changes nothing
        logger.info("Date check: could not read %s (%s)", url, exc)
        return None
    text = re.sub(r"<[^>]+>", " ", html or "")
    dates = set()
    for m in _FULL_DATE.finditer(text):
        try:
            dates.add(datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat())
        except ValueError:
            continue
    DATE_CHECKS[url] = {"checked": today.isoformat(), "dates": sorted(dates)}
    return DATE_CHECKS[url]["dates"]


# Item 611, from the live markup (probe, 2026-12-04): the date range is text,
# "Saturday, Dec. 5, 2026, 9 a.m.&ndash;4 p.m.", and the description follows its
# "Event Description" label in the next field-item.
# Item 699: the field's whole text, tags stripped, so nested <time> or <span>
# markup inside the field-item still gives its date.
_PAGE_START = re.compile(r'field--name-field-start-end-date-range.{0,300}?class="field-item">(.{0,600}?)</div>', re.S)
_PAGE_DATETIME = re.compile(r'datetime="(20\d\d-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:?\d\d)?)"')
_PAGE_BODY = re.compile(r'>\s*Event Description\s*</div>\s*<div class="field-item">(.{0,3000}?)</div>', re.S)
# Item 699: a range with one meridiem ("10–11 a.m.", "11–1 p.m.") takes it from
# the range's end; a page with no readable time still gives its date.
_PAGE_WHEN = re.compile(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)"
                        r"(?:,?\s+(?:(\d{1,2})(?::(\d{2}))?\s*(?:([ap])\.?\s*m\.?|[–—-]\s*(\d{1,2})(?::\d{2})?\s*([ap])\.?\s*m\.?)|(noon)))?",
                        re.IGNORECASE)


def page_start_iso(text: str) -> str:
    """"Saturday, Dec. 5, 2026, 9 a.m.–4 p.m." -> "2026-12-05T09:00:00";
    "Monday, Dec. 14, 2026, 10–11 a.m." -> "2026-12-14T10:00:00" (item 699);
    a date with no readable time -> "2026-12-14"; "" if unreadable."""
    dt = _PAGE_DATETIME.search(text or "")
    if dt:  # a machine-readable start beats the display text
        try:
            return datetime.fromisoformat(dt.group(1).replace("Z", "+00:00")).isoformat(timespec="seconds")
        except ValueError:
            pass
    text = re.sub(r"<[^>]+>", " ", text or "")
    for m in _PAGE_WHEN.finditer(re.sub(r"\s+", " ", unescape(text)).replace(" –", "–").replace("– ", "–")):
        try:
            day = datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {m.group(3)}", "%b %d %Y").date()
        except ValueError:
            continue
        break
    else:
        return ""
    if m.group(9):
        h, mi = 12, 0
    elif m.group(4) and m.group(6):
        h, mi = int(m.group(4)) % 12 + (12 if m.group(6).lower() == "p" else 0), int(m.group(5) or 0)
    elif m.group(4) and m.group(8):  # "10–11 a.m.": the end's meridiem; "11–1 p.m." starts in the morning
        start12, end12 = int(m.group(4)), int(m.group(7))
        pm = m.group(8).lower() == "p" and not (start12 > end12 and start12 != 12)
        h, mi = start12 % 12 + (12 if pm else 0), int(m.group(5) or 0)
    else:
        return day.isoformat()
    if not (0 <= h < 24 and 0 <= mi < 60):
        return ""
    return datetime.combine(day, time(h, mi)).isoformat(timespec="seconds")


EVENT_PAGE_DAYS = 14


PAGE_READ_GAP_SECONDS = 1.0  # item 704
_LAST_PAGE_READ = [0.0]


def pace_page_read(sleep=None, clock=None) -> float:
    """ROADMAP.md item 704: AHML began answering the runner with 403 after a
    build sent it dozens of page reads back to back. Waits until at least
    PAGE_READ_GAP_SECONDS have passed since the last live page read; returns
    the seconds waited."""
    import time as _time
    sleep, clock = sleep or _time.sleep, clock or _time.monotonic
    wait = max(0.0, _LAST_PAGE_READ[0] + PAGE_READ_GAP_SECONDS - clock())
    if wait:
        sleep(wait)
    _LAST_PAGE_READ[0] = clock()
    return wait


def read_event_page(url: str, today: date, fetch=None) -> dict | None:
    """ROADMAP.md item 611: an event's own detail page (AHML's
    /scheduling/reservation/<id>), read at most once a day and cached with item
    598's checks: its start time (the date-range field's first <time>) and the
    first sentence of its description. None when it can't be read."""
    entry = DATE_CHECKS.get(url)
    if entry and entry.get("checked") == today.isoformat() and "start" in entry:
        return entry
    try:
        if fetch is None:
            import fetchers
            pace_page_read()  # item 704: at least a second between a site's page reads
            fetch = lambda u: fetchers._get(u).text  # noqa: E731
        html = fetch(url) or ""
    except Exception as exc:  # noqa: BLE001
        logger.info("Event page: could not read %s (%s)", url, exc)
        return None
    m = _PAGE_START.search(html)
    b = _PAGE_BODY.search(html)
    blurb = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", b.group(1)))).strip() if b else ""
    DATE_CHECKS[url] = {"checked": today.isoformat(), "start": page_start_iso(m.group(1)) if m else "", "blurb": sentence_cut(blurb)[:240] if blurb else ""}
    return DATE_CHECKS[url]


_PAGE_LABEL = re.compile(r"^(?:event\s+)?(?:description|details|summary|about this event)[:.]?$", re.IGNORECASE)


def usable_page_blurb(text: str | None) -> bool:
    """Item 611 hotfix (Dec 3): the first live read took AHML's field label
    ("Event Description") for the description. A blurb must be a sentence:
    not a bare label, at least 40 characters and three words."""
    t = (text or "").strip()
    return bool(t) and not _PAGE_LABEL.match(t) and len(t) >= 40 and len(t.split()) >= 3


def enrich_from_event_page(event: dict, today: date, fetch=None) -> bool:
    """Item 611: fill a date-only event's time, and an empty blurb, from its own
    page, only when the page's date is the event's own date. Events more than
    two weeks out are left for later days. Returns True when the time changed."""
    day = _event_day(event)
    if day is None or not (today <= day <= today + timedelta(days=EVENT_PAGE_DAYS)):
        return False
    page = read_event_page(event["url"], today, fetch)
    if not page:
        return False
    if usable_page_blurb(page.get("blurb")) and not event.get("detail"):
        event["detail"] = truncate(page["blurb"])
        event["detail_long"] = page["blurb"]
    start = page.get("start") or ""
    try:
        when = datetime.fromisoformat(start)
    except ValueError:
        return False
    local = when.astimezone(LOCAL_TZ) if when.tzinfo else when
    if local.date() != day or local.time() == time(0, 0):
        return False
    event["date_iso"] = local.replace(tzinfo=None).isoformat(timespec="seconds")
    return True


EVENT_PAGE_DATE_READS = 20  # item 699, lowered by item 704: new page reads per build for undated items
EVENT_PAGE_DATE_REUSE_DAYS = 7  # a reservation page's date is reused this long
_PAGE_READS_LEFT = [EVENT_PAGE_DATE_READS]


def date_from_event_pages(items: list[dict], today: date, fetch=None, budget: list[int] | None = None) -> list[dict]:
    """ROADMAP.md item 699: AHML's calendar listing stopped carrying dates on
    Dec 14, so its items reached the site undated. For a `read_event_pages`
    source, an item with no date takes the start its own page gives (item
    611's cache: reused for a week once found, read at most once a day, and
    at most `budget` new reads per build), and an empty blurb from the page.
    Returns the items that end up with a date; the rest can't be listed."""
    budget = _PAGE_READS_LEFT if budget is None else budget
    dated = []
    for item in items:
        if not item.get("date") and item.get("url"):
            entry = DATE_CHECKS.get(item["url"]) or {}
            fresh = entry.get("checked") == today.isoformat() and "start" in entry
            try:
                recent = bool(entry.get("start")) and (today - date.fromisoformat(entry.get("checked", ""))).days <= EVENT_PAGE_DATE_REUSE_DAYS
            except ValueError:
                recent = False
            page = entry if (fresh or recent) else None
            if page is None and budget[0] > 0:
                budget[0] -= 1
                page = read_event_page(item["url"], today, fetch)
            if page and page.get("start"):
                item["date"] = page["start"]
                if not item.get("detail") and usable_page_blurb(page.get("blurb")):
                    item["detail"] = page["blurb"]
        if item.get("date"):
            dated.append(item)
    return dated


def resolve_date_conflict(event: dict, conflict: str, today: date, calendar_page: str | None = None, fetch=None) -> bool:
    """ROADMAP.md item 598: for an event `text_date_conflict` flagged, and only
    then, read its own page. When the page names the text's date and not the
    stored one, the event moves to the text's date (with the text's single
    time, if any) and the flag is cleared. Returns True when it moved."""
    url = event.get("url")
    if not url or url == calendar_page:
        return False
    found = _page_dates(url, today, fetch)
    stored = (event.get("date_iso") or "")[:10]
    if not found or conflict not in found or stored in found:
        return False
    t = single_time_in_text(event.get("detail"))
    new_iso = f"{conflict}T{datetime.strptime(t, '%I:%M %p').strftime('%H:%M:%S')}" if t else conflict
    logger.warning("Date check: %r moved from %s to %s (its own page names %s).", event.get("title"), stored, new_iso, conflict)
    event.update(date_iso=new_iso, date=format_event_date(new_iso), end_iso=None, date_moved_from=stored)
    event.pop("date_conflict", None)
    return True


_SIGNATURE = re.compile(r"festival|\bfest\b|parade|tree lighting|lighting ceremony|santa|holiday|farmers'? market|oktoberfest|concert in the park|fireworks|frostival|winter wonderland", re.IGNORECASE)


def select_coming_up(blocks: list[dict], today: date, limit: int = 3) -> list[dict]:
    """ROADMAP.md item 600: a town's next signature dated events for its New to
    Town guide: its curated annual events and the season's headliners or
    community celebrations from its own feeds, soonest first, one per title."""
    found, seen = [], set()
    for block in blocks:
        annual = block.get("section") == "Annual Events"
        for e in block.get("events") or []:
            day = _event_day(e)
            if day is None or day < today or not e.get("title") or not e.get("attendable", True):
                continue
            if e.get("online") or e.get("registration_notice") or e.get("date_conflict") or e.get("event_status") or is_service_listing(e.get("title")):
                continue
            if not (annual or is_headliner(e, today) or _SIGNATURE.search(e["title"])):
                continue
            key = display_title(e["title"]).strip().lower()
            if key in seen:
                continue
            seen.add(key)
            found.append((day, e))
    found.sort(key=lambda x: (x[0], x[1].get("date_iso") or ""))
    return [{"title": display_title(e["title"]), "url": e.get("url"), "google_calendar_url": e.get("google_calendar_url"),
             "date_label": f"{day.strftime('%a %b')} {day.day}"} for day, e in found[:limit]]


def text_date_conflict(text: str, date_iso: str | None, end_iso: str | None = None) -> str | None:
    """ROADMAP.md item 594: when an event's own text names exactly one full date
    ("December 30, 2026") and the stored date run doesn't include it, return
    that date (ISO); the event then stays out of the email and its picks until
    the two agree. Ranges and lists of dates are left alone."""
    if not date_iso:
        return None
    found = set()
    for m in _FULL_DATE.finditer(text or ""):
        try:
            found.add(datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y").date())
        except ValueError:
            continue
    if len(found) != 1:
        return None
    named = found.pop()
    try:
        start = date.fromisoformat(date_iso[:10])
        end = date.fromisoformat(end_iso[:10]) if end_iso else start
    except ValueError:
        return None
    # An ICS all-day DTEND is exclusive, so a one-day event's end_iso is the next day.
    return None if start <= named <= max(start, end) else named.isoformat()


_NOT_AN_OUTING = re.compile(r"\b(?:donation drive|food drive|toy drive|coat drive|collection|drop[- ]off)\b", re.IGNORECASE)


def is_pick_worthy(event: dict) -> bool:
    """ROADMAP.md item 380: only an event that reaches the minimum family
    score and is not a class, service or pick-up kit may be a "pick". Weak
    events stay on every list; they just never lead one."""
    if (event.get("sold_out") or _SOLD_OUT.search(f"{event.get('title') or ''} {event.get('detail') or ''}")):  # item 500
        return False
    if occasion_far(event):  # item 670
        return False
    if event.get("run_end"):  # item 689: a bureau run fills a town list, never leads
        return False
    if _NOT_AN_OUTING.search(event.get("title") or ""):  # item 691: a collection bin is not an outing
        return False
    if event.get("event_status"):  # item 504: never pick what isn't happening as listed
        return False
    if event.get("registration_notice") or is_registration_notice(event.get("title")):  # item 541
        return False
    if event.get("online") or is_online_event(event.get("title"), event.get("detail")):  # item 558
        return False
    if event.get("date_conflict"):  # item 594
        return False
    cfg = load_relevance_config()
    pattern = cfg.get("not_a_pick_pattern")
    if pattern is not None and pattern.search(event.get("title") or ""):
        return False
    return family_relevance(event) >= cfg.get("pick_min_score", 0)


def weekend_display_key(event: dict) -> tuple:
    """Featured first, then date and start time, then the more family-relevant
    of two events at the same moment. One key for the weekend hub, the
    region weekend pages and both emails, so they cannot disagree."""
    return (not event.get("sponsored_by"), event.get("date_iso") or "9999", -family_relevance(event))


def order_weekend_events(events: list[dict]) -> list[dict]:
    return sorted(events, key=weekend_display_key)


def group_weekend_by_day(events: list[dict], fallback_heading: str) -> list[dict]:
    """ROADMAP.md item 555: the town weekend page grouped under one heading per
    day ("Friday, Nov 27"), in date order, keeping each day's existing order.
    A day with nothing is omitted; undated items close the page under
    "Any time this weekend". With nothing dated, one block under the page's
    own heading, as before."""
    days: dict[date, list[dict]] = {}
    undated = []
    for e in events:
        day = _event_day(e)
        (days.setdefault(day, []) if day else undated).append(e)
    if not days:
        return [{"section": fallback_heading, "events": events}]
    blocks = [{"section": f"{d.strftime('%A, %b')} {d.day}", "events": days[d], "day_heading": True} for d in sorted(days)]
    if undated:
        blocks.append({"section": "Any time this weekend", "events": undated, "day_heading": True})
    return blocks


# The weekly email's visual layer: an emoji per event, a day/date chip and up
# to two badges. Emoji are chosen from the title first (what the event *is*),
# then from its tags, so a "Spooky Scary Studio" reads as Halloween rather
# than as a generic indoor programme. Plain Unicode, so every client renders
# it with no images to block.
_EMAIL_EMOJI_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    # ROADMAP.md item 528: the season's headliners lead the email; their icons come first.
    (("tree lighting", "tree-lighting", "lights around", "holiday lights", "light show", "christkindl"), "🎄"),
    (("santa", "mrs. claus", "mrs claus", "north pole"), "🎅"),
    (("halloween", "spooky", "trick-or-treat", "trick or treat", "costume", "haunted", "monster", "boo "), "🎃"),
    (("pumpkin", "harvest", "hayride", "apple", "fall fest", "autumn", "scarecrow"), "🍂"),
    (("farmers market", "market"), "🧺"),
    (("fishing", "derby"), "🎣"),
    (("concert", "music", "band", "jazz", "orchestra", "choir", "sing"), "🎵"),
    (("movie", "film", "screening", "cinema"), "🎬"),
    (("storytime", "story time", "book", "read", "author", "library"), "📚"),
    (("craft", "paint", "art", "studio", "draw"), "🎨"),
    (("lego", "stem", "science", "robot", "tinker", "coding", "tech"), "🔬"),
    (("game", "trivia", "bingo", "wii"), "🎲"),
    (("baby", "toddler", "tots", "babytime", "walkers"), "👶"),
    (("dog", "pet", "puppy"), "🐕"),
    (("run", "5k", "walk", "bike", "hike", "yoga", "fitness", "swim"), "🏃"),
    (("food", "taste", "pancake", "breakfast", "dinner", "cook", "bake", "wine", "beer"), "🍽️"),
    (("festival", "fest", "fair", "parade", "carnival", "celebration", "re-opening", "grand opening"), "🎉"),
    (("sale", "shop"), "🛍️"),
    (("photo", "photoshoot", "pictures", "portrait"), "📸"),  # item 528: before the device rule
    (("computer", "digital", "device", "tablet", "phone"), "💻"),
)
_EMAIL_TAG_EMOJI_ORDER = ("kid_friendly", "outdoor", "food", "art_culture", "toddler", "dog_friendly", "elementary", "teen", "free", "indoor")
_EMAIL_BADGE_ORDER = ("free", "kid_friendly", "outdoor", "dog_friendly")


def email_event_emoji(event: dict) -> str:
    """One emoji that says what the event is, for the weekly email."""
    title = " " + (event.get("title") or "").lower() + " "
    for keywords, emoji in _EMAIL_EMOJI_RULES:
        if any(k in title for k in keywords):
            return emoji
    tags = set(event.get("tags") or [])
    for tag in _EMAIL_TAG_EMOJI_ORDER:
        if tag in tags:
            return tag_display(tag).get("emoji") or "📍"
    return "📍"


def email_visuals(event: dict) -> dict:
    """Display-only fields for the email's event row: `email_emoji`, a date
    chip (`email_dow` "SAT", `email_daynum` "10"), `email_clock` ("10:00 AM"
    or None) and up to two `email_badges` (label + emoji) from the tags that
    matter most when choosing a weekend plan. Nothing here is invented: an
    untimed event has no clock, an untagged one has no badges."""
    dow = daynum = None
    if event.get("date_iso"):
        try:
            d = datetime.fromisoformat(event["date_iso"])
            dow, daynum = d.strftime("%a").upper(), str(d.day)
        except ValueError:
            pass
    tags = set(event.get("tags") or [])
    badges = [{"label": tag_display(t).get("label", t), "emoji": tag_display(t).get("emoji", "")} for t in _EMAIL_BADGE_ORDER if t in tags][:2]
    return {
        "email_emoji": email_event_emoji(event),
        "email_dow": dow,
        "email_daynum": daynum,
        "email_clock": event_time_label(event.get("date_iso")),
        "email_badges": badges,
    }


# Town colours for the email's region headers and date chips: dark enough for
# white text (all at or above 4.5:1 on white), cycled in section order so the
# same town keeps the same colour from week to week.
# ROADMAP.md item 330: one class per surface colour the emails actually use.
# Feeds the dark-mode override include (_email_dark_mode.css.j2); a test
# checks every `wt-*` surface class in the built send file against its
# element's inline background-color, so the two can't drift apart again.
EMAIL_SURFACES: dict[str, str] = {
    "wt-bg": "#f3f2f2",  # single-town email page
    "wt-card": "#eae9e9",  # single-town email card
    "wt-card-sponsor": "#fff2ef",
    "wt-cta-bg": "#ec3013",
    "wt-page": "#f4f3f1",  # combined email page (owner request 2026-11-07: neutral)
    "wt-paper": "#ffffff",  # combined email cards
    "wt-season": "#fffaf2",
    "wt-pick": "#fff4d6",
    "wt-sky": "#eaf4ff",
    "wt-sponsor": "#fff2ef",
}
EMAIL_INKS: dict[str, str] = {"wt-ink": "#201e1d", "wt-muted": "#605d5d", "wt-accent": "#ae1800", "wt-brand": "#ae1800"}

EMAIL_TOWN_COLORS: tuple[tuple[str, str], ...] = (
    ("#0f766e", "#effaf8"),  # teal
    ("#6d28d9", "#f6f3fe"),  # violet
    ("#c2410c", "#fff6ef"),  # burnt orange
    ("#1d4ed8", "#f0f5ff"),  # blue
    ("#be185d", "#fdf2f7"),  # raspberry
    ("#4d7c0f", "#f4f9e8"),  # olive (the sixth town, item 418)
)


# ROADMAP.md item 484: weekly programmes stay in the town sections but yield
# "Don't miss" to one-off events.
RECURRING_TITLE = re.compile(r"\b(?:story ?time|storytime|playgroup|play group|family time|baby ?time|toddler time|lapsit|wonderful walkers)\b", re.IGNORECASE)


def recurring_titles(upcoming: list[dict], days: int = 28) -> set[str]:
    """Normalised titles that occur on 3 or more dates within `days` of the first."""
    by_title: dict[str, set] = {}
    for e in upcoming or []:
        try:
            d = datetime.fromisoformat(e["date_iso"]).date()
        except (KeyError, TypeError, ValueError):
            continue
        by_title.setdefault(" ".join(_title_words(e.get("title") or "", keep_order=True)), set()).add(d)
    out = set()
    for title, dates in by_title.items():
        ordered = sorted(dates)
        if any(len([d for d in ordered if first <= d <= first + timedelta(days=days)]) >= 3 for first in ordered):
            out.add(title)
    return out


TITLE_HISTORY_PATH = ROOT / "data" / "title_history.json"
RECURRING_TITLES_PATH = CONFIG_DIR / "recurring_titles.yaml"
TITLE_HISTORY_DAYS = 42  # item 665: six weeks of builds
TITLE_HISTORY_MIN_DATES = 3
HISTORY_RECURRING: set[str] = set()  # item 665: "<town>|<title words>" or "*|<title words>", set by main()
_ARCHIVE_GCAL = re.compile(r"action=TEMPLATE&(?:amp;)?text=([^&\"]+)&(?:amp;)?dates=(\d{8})")


def _history_title(title: str) -> str:
    return " ".join(_title_words(title or "", keep_order=True))


def update_title_history(history: dict, sections: list[dict], today: date) -> dict:
    """Item 665: each town's event titles and the dates they were listed for,
    kept for six weeks: {"Palatine|tales for tots": ["2026-12-04", ...]}."""
    out = {k: set(v) for k, v in (history or {}).items()}
    for sec in sections:
        town = sec.get("region_name") or ""
        for e in (sec.get("upcoming_events") or []) + (sec.get("weekend_events") or []):
            key = _history_title(e.get("title") or "")
            if key and (e.get("date_iso") or "")[:10]:
                out.setdefault(f"{town}|{key}", set()).add(e["date_iso"][:10])
    oldest = (today - timedelta(days=TITLE_HISTORY_DAYS)).isoformat()
    return {k: sorted(d for d in v if d >= oldest) for k, v in sorted(out.items()) if any(d >= oldest for d in v)}


def archive_title_dates(directory: Path | None = None) -> dict[str, set[str]]:
    """Item 665: event titles and dates from the archived issues' Google
    Calendar links, keyed by title words (the archive doesn't say which town)."""
    out: dict[str, set[str]] = {}
    for path in sorted((directory or ROOT / "data" / "issues").glob("*.html")):
        for raw, ymd in _ARCHIVE_GCAL.findall(path.read_text(encoding="utf-8", errors="ignore")):
            key = _history_title(unquote_plus(raw))
            if key:
                out.setdefault(key, set()).add(f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}")
    return out


def history_recurring(history: dict, archive: dict[str, set[str]], today: date, config_path: Path | None = None) -> set[str]:
    """Item 665: the titles listed on three or more dates in the last six
    weeks (by town from the build's history, by title from the archive and
    the two together), plus config/recurring_titles.yaml."""
    oldest = (today - timedelta(days=TITLE_HISTORY_DAYS)).isoformat()
    out = set()
    by_title: dict[str, set[str]] = {}
    for key, dates in (history or {}).items():
        town, _, words = key.partition("|")
        recent = {d for d in dates if d >= oldest}
        if len(recent) >= TITLE_HISTORY_MIN_DATES:
            out.add(key)
        by_title.setdefault(words, set()).update(recent)
    for words, dates in archive.items():
        by_title.setdefault(words, set()).update(d for d in dates if d >= oldest)
    out |= {f"*|{w}" for w, dates in by_title.items() if len(dates) >= TITLE_HISTORY_MIN_DATES}
    path = config_path or RECURRING_TITLES_PATH
    for row in ((load_yaml(path) if path.exists() else {}) or {}).get("recurring") or []:
        words = _history_title(str(row.get("title") or ""))
        if words:
            out.add(f"{str(row.get('town') or '*').strip() or '*'}|{words}")
    return out


def mark_history_recurring(sections: list[dict], recurring: set[str] | None = None) -> list[dict]:
    """Item 665: flag events whose title recurs by history as `recurring`, so
    they don't lead the subject or Don't miss; they stay in the town lists."""
    recurring = HISTORY_RECURRING if recurring is None else recurring
    if not recurring:
        return sections
    out = []
    for sec in sections:
        town = sec.get("region_name") or ""

        def mark(e: dict) -> dict:
            key = _history_title(e.get("title") or "")
            return dict(e, recurring=True) if key and (f"{town}|{key}" in recurring or f"*|{key}" in recurring) else e
        out.append(dict(sec, weekend_events=[mark(e) for e in sec.get("weekend_events") or []],
                        upcoming_events=[mark(e) for e in sec.get("upcoming_events") or []]))
    return out


def is_recurring_programme(event: dict, series: set[str] | None = None) -> bool:
    title = event.get("title") or ""
    return bool(RECURRING_TITLE.search(title) or event.get("recurring") or event.get("sessions") or event.get("recurrence_note") or event.get("run_through")
                or (series and " ".join(_title_words(title, keep_order=True)) in series))


TONIGHT_FROM = time(15, 0)
TODAY_FROM = time(12, 0)  # item 707: a school-break delivery day, from noon
_KID_TAGS = {"kid_friendly", "toddler", "elementary"}
_FAMILY_WORDS = re.compile(r"\b(?:famil(?:y|ies)|kids?|children|party|storytimes?|story time|tweens?|lego|puppets?|magic|movie|christkindl\w*|\w+fest)\b", re.IGNORECASE)


def is_family_pick(event: dict) -> bool:
    """ROADMAP.md item 707: the Tonight/Today box takes only a family pick: a
    kid tag, a family word or an occasion word in the title, and no adult
    programme words. An adult sewing circle at 6:30 is not one."""
    title = event.get("title") or ""
    if family_relevance(event) < 0:
        return False
    from tagging import ADULT_TEXT
    if ADULT_TEXT.search(f"{title} {event.get('detail') or ''} {event.get('detail_long') or ''}"):  # item 766: open bar, 21+...
        return False
    return bool(_KID_TAGS & set(event.get("tags") or []) or _FAMILY_WORDS.search(title) or _OCCASION_WORDS.search(title)
                or event.get("celebration") or TREE_LIGHTING_TITLE.search(title))


def select_tonight(sections: list[dict], now: datetime, limit: int = 3, school_break: bool = False) -> dict | None:
    """ROADMAP.md item 497: an issue delivered before its weekend window (the
    Wednesday Thanksgiving issue, item 491) gets a short "Tonight" block: up to
    `limit` family events that evening (from 3 PM) on the delivery day, tree
    lightings first. None on a normal Thursday delivery. Item 707: in a school
    break edition the kids are home all day, so it reads "Today" from noon;
    either way only family picks enter, and with none the block is left out."""
    delivery = email_delivery_time(now)
    day = delivery.date()
    # Only an issue moved off its regular Thursday slot (item 491): a Thursday
    # delivery always precedes its Friday-to-Sunday window and needs no block.
    if day.weekday() == 3 or day >= weekend_window(*weekend_dates(day))[0]:
        return None
    seen, found = set(), []
    for sec in sections:
        for e in sec.get("upcoming_events") or []:
            try:
                start = datetime.fromisoformat(e.get("date_iso") or "")
            except ValueError:
                continue
            if start.tzinfo is not None:
                start = start.astimezone(LOCAL_TZ).replace(tzinfo=None)
            if start.date() != day or start.time() < (TODAY_FROM if school_break else TONIGHT_FROM) or e.get("attendable") is False or e.get("sponsored_by") or e.get("event_status"):
                continue
            if is_notice_title(e.get("title") or ""):  # item 553's first preview: "EARLY CLOSING - Thanksgiving Holiday" is not an outing
                continue
            if is_ticketed_show(e) or e.get("online"):  # the CI preview: a cover-band concert at a theatre is not a family "Tonight"
                continue
            tree = bool(TREE_LIGHTING_TITLE.search(e.get("title") or ""))
            if not is_family_dont_miss(e):  # items 707/765: the one family guard for headline sections
                continue
            key = (sec["region_name"], (e.get("title") or "").strip().lower())
            if key in seen:
                continue
            seen.add(key)
            found.append((not tree, -family_relevance(e), start, dict(e, town=sec["region_name"], tonight_when=event_time_label(start.isoformat()), email_emoji="🎄" if tree else email_event_emoji(e))))
    if not found:
        return None
    found.sort(key=lambda f: f[:3])
    return {"label": f"{'TODAY' if school_break else 'TONIGHT'} ({day.strftime('%a %b')} {day.day})".upper(), "events": [f[3] for f in found[:limit]]}


def select_new_years_eve(sections: list[dict], now: datetime, limit: int = 4) -> dict | None:
    """ROADMAP.md item 538: an issue whose window opens on a Thursday New Year's
    Eve (the Dec 30 delivery) leads with that day: Noon Year's Eve parties
    (item 446's title match, adults-only left out) first, then family events
    from 3 PM, each with its calendar link. None in any other week."""
    delivery = email_delivery_time(now).date()
    nye = new_years_eve_in_window(now)
    if nye is None:
        return None
    seen, found = set(), []
    for sec in sections:
        for e in sec.get("upcoming_events") or []:
            try:
                start = datetime.fromisoformat(e.get("date_iso") or "")
            except ValueError:
                continue
            if start.tzinfo is not None:
                start = start.astimezone(LOCAL_TZ).replace(tzinfo=None)
            if start.date() not in (nye, delivery) or e.get("attendable") is False or e.get("sponsored_by") or e.get("event_status") or is_notice_title(e.get("title") or ""):
                continue
            text = f"{e.get('title') or ''} {e.get('detail') or ''}"
            party = bool(NYE_TITLE.search(e.get("title") or "")) and not NYE_ADULT.search(text)
            if start.date() == delivery and start.date() != nye:  # item 568: the delivery day's own Noon Year's parties, "Today"
                if not party:
                    continue
            if not party and (start.time() < TONIGHT_FROM or family_relevance(e) < 0 or NYE_ADULT.search(text)):
                continue
            if not is_family_dont_miss(e):  # item 765: a ticketed or adult show stays in its town list
                continue
            key = (sec["region_name"], (e.get("title") or "").strip().lower())
            if key in seen:
                continue
            seen.add(key)
            when = event_time_label(start.isoformat())
            if start.date() == delivery and start.date() != nye:
                when = "Today" + (f" · {when}" if when else "")
            found.append((start.date() != delivery, not party, start, -family_relevance(e), dict(e, town=sec["region_name"], tonight_when=when, email_emoji="🎉" if party else email_event_emoji(e))))
    found.sort(key=lambda f: f[:4])
    # Item 568: the block always shows in the New Year's issue; with nothing
    # listed yet it says so and links /new-years-eve/.
    empty = None if found else {"text": "Noon Year's Eve parties for kids: we'll list each one as the libraries and park districts post them",
                                "url": SITE_BASE_URL + "new-years-eve/?utm_source=email&utm_campaign=nye"}
    return {"label": "THURSDAY: NEW YEAR'S EVE", "events": [f[4] for f in found[:limit]], "empty_line": empty}


def new_years_eve_in_window(now: datetime) -> date | None:
    """Item 538/568: Dec 31 when it is a Thursday inside the issue's window (the
    moved Dec 30 delivery), else None."""
    delivery = email_delivery_time(now).date()
    nye = next((d for d in weekend_window(*weekend_dates(delivery)) if (d.month, d.day) == (12, 31)), None)
    return nye if nye is not None and nye.weekday() == 3 else None


NEW_YEARS_SUBJECT = "New Year's Eve & the long weekend"


def new_years_subject(event_total: int) -> str:
    return f"{NEW_YEARS_SUBJECT}: {event_total} idea{'' if event_total == 1 else 's'}" if event_total else NEW_YEARS_SUBJECT


def build_conditional_email_body(by_town: dict[str, str], fallback: str) -> str:
    """ROADMAP.md item 507: Buttondown renders its email body with Django
    templating per subscriber, so one body can carry every town's version:
    {% if "town:<id>" in subscriber.tags %} ... {% elif ... %} ... {% else %}
    today's shared layout {% endif %}. Each version sits in {% verbatim %} so
    event text that happens to contain template syntax is sent as written.
    The signup forms tag readers "town:<region id>" (item 252)."""
    def literal(html: str) -> str:
        return "{% verbatim %}" + html.replace("{% endverbatim %}", "{ % endverbatim % }") + "{% endverbatim %}"
    parts = []
    for i, (town_id, html) in enumerate(by_town.items()):
        parts.append(("{% if " if i == 0 else "{% elif ") + f'"town:{town_id}" in subscriber.tags %}}' + literal(html))
    if not parts:
        return fallback
    parts.append("{% else %}" + literal(fallback) + "{% endif %}")
    return "".join(parts)


_RACE_TITLE = re.compile(r"\b(?:trot|run|5k|10k|mile|dash|race)\b", re.IGNORECASE)  # item 513(a): a race, not "turkey"


RAINOUT_WANT = re.compile(r"\bice\b|\brinks?\b|\bsled|toboggan|\bevents?\b", re.IGNORECASE)
_RAINOUT_RINK = re.compile(r"\bice\b|\brinks?\b|\bsled|toboggan", re.IGNORECASE)
_RAINOUT_OFF_SEASON = re.compile(r"for the (?:season|winter|year)|see you (?:in|next)", re.IGNORECASE)
_RAINOUT_OPEN = re.compile(r"\bgo\b|\bopen\b", re.IGNORECASE)
_RAINOUT_CLOSED = re.compile(r"cancel|closed", re.IGNORECASE)


def rink_season(today: date) -> bool:
    """ROADMAP.md item 514: rink status lines run Dec 15 to the end of February."""
    return (today.month == 12 and today.day >= 15) or today.month in (1, 2)


def rainout_status_lines(entries: list[dict] | None, today: date, checked: datetime, organiser: str) -> list[dict]:
    """Rink and sled-hill lines from a park district's Rainout Line (item 514):
    "Skate on Eastman Ice Rink: open ✓" or "closed, <note>", in season only,
    and never an off-season line ("closed for the season")."""
    if not entries or not rink_season(today):
        return []
    lines = []
    for e in entries:
        if not _RAINOUT_RINK.search(e["name"]) or _RAINOUT_OFF_SEASON.search(e.get("note") or ""):
            continue
        if _RAINOUT_OPEN.search(e["status"]):
            state = "open ✓"
        elif _RAINOUT_CLOSED.search(e["status"]):
            state = "closed" + (f", {e['note']}" if e.get("note") else "")
        else:
            state = e["status"] + (f", {e['note']}" if e.get("note") else "")
        lines.append({"text": f"{e['name']}: {state}", "url": e["url"],
                      "source": f"From the {organiser}'s weather line, checked {checked.strftime('%-I:%M %p').lower()}"})
    return lines


# ROADMAP.md item 547: one "Skate this weekend" line, Dec through Feb.
SKATE_TITLE = re.compile(r"\b(?:public|open|family|holiday|winter)\s+(?:ice\s+)?skat(?:e|ing)\b|\bskate\s+with\s+santa\b", re.IGNORECASE)
_RINK_LINE = re.compile(r"\bice\b|\brinks?\b|\bskat", re.IGNORECASE)
_CHECKED = re.compile(r"checked\s+(.+)$")


def skate_season(today: date) -> bool:
    return today.month in (12, 1, 2)


def indoor_skate_links(regions: list[dict]) -> list[dict]:
    """Item 545's indoor public-skate cards (a town's evergreen entry whose
    title is a public skate), linked to the rink's own page; no times copied."""
    out = []
    for rc in regions:
        for e in rc.get("evergreen") or []:
            url = safe_http_url(e.get("url"))
            if url and SKATE_TITLE.search(str(e.get("title") or "")):
                out.append({"text": f"{e['title']}, times on its page", "url": url, "town": rc["region"]["name"]})
    return out


def rink_status_parts(live_status: list[dict] | None) -> list[dict]:
    """Item 547: the Rainout Line's rink lines (not sled hills), each carrying
    its "checked <time>" stamp."""
    parts = []
    for line in live_status or []:
        if not _RINK_LINE.search(line.get("text") or ""):
            continue
        checked = _CHECKED.search(line.get("source") or "")
        parts.append({"text": line["text"] + (f" (checked {checked.group(1)})" if checked else ""), "url": line.get("url")})
    return parts


def build_skate_line(sections: list[dict], today: date, outdoor: list[dict] | None = None, regions: list[dict] | None = None, limit: int = 4) -> dict | None:
    """ROADMAP.md item 547: "⛸ Skate this weekend": public-skate sessions in
    the towns' own feeds this weekend, the indoor arena's page (item 545), then
    outdoor rink status with its check time (items 514/546). None out of
    season or when nothing is known."""
    if not skate_season(today):
        return None
    sessions, seen = [], set()
    for s in sections:
        for e in s.get("weekend_events") or []:
            title = display_title(e.get("title") or "")
            day = _event_day(e)
            if not SKATE_TITLE.search(title) or not e.get("attendable", True) or e.get("online") or day is None:
                continue
            key = (title.lower(), s.get("region_name"))
            if key in seen:
                continue
            seen.add(key)
            sessions.append({"text": f"{title}, {s.get('region_name')} {day.strftime('%a')}", "url": e.get("url"), "_day": day})
    sessions.sort(key=lambda p: p["_day"])
    parts = [{"text": p["text"], "url": p["url"]} for p in sessions[:2]]
    parts += [{"text": p["text"], "url": p["url"]} for p in indoor_skate_links(regions if regions is not None else load_regions())]
    parts += outdoor or []
    parts = parts[:limit]
    return {"text": "⛸ Skate this weekend", "parts": parts} if parts else None


def apply_rainout_event_status(entries: list[dict] | None, blocks: list[dict], today: date) -> int:
    """Item 514: a "Canceled" status on the district's events line marks the
    events it names (today or tomorrow) cancelled under item 504's rules. An
    event matches only when every significant word of its title is in the
    note; nothing is inferred otherwise."""
    marked = 0
    for e in entries or []:
        if not re.search(r"\bevents?\b", e["name"], re.IGNORECASE) or not _RAINOUT_CLOSED.search(e["status"]):
            continue
        note = set(_title_words(e.get("note") or ""))
        if not note:
            continue
        for block in blocks:
            for ev in block.get("events", []):
                words = set(_title_words(ev.get("title") or ""))
                try:
                    day = datetime.fromisoformat(ev.get("date_iso") or "").date()
                except ValueError:
                    continue
                if len(words) >= 2 and words <= note and 0 <= (day - today).days <= 1 and not ev.get("event_status"):
                    ev["event_status"] = "cancelled"
                    ev["status_source"] = "Status from the park district's weather line"
                    marked += 1
    return marked


def thanksgiving_morning(sections: list[dict], now: datetime, limit: int = 3) -> dict | None:
    """ROADMAP.md items 510 and 512: Thanksgiving-morning family events (before
    noon), races first. In the issue delivered the week before, a "register
    now" line (online registration closes before race day); in the issue
    delivered the day before (item 491's Wednesday), a "Thanksgiving morning"
    line. None in every other issue."""
    delivery = email_delivery_time(now)
    day = _thanksgiving(delivery.year)
    gap = (day - delivery.date()).days
    if not 1 <= gap <= 8:
        return None
    found, seen = [], set()
    for sec in sections:
        for e in sec.get("upcoming_events") or []:
            try:
                start = datetime.fromisoformat(e.get("date_iso") or "")
            except ValueError:
                continue
            start = start.astimezone(LOCAL_TZ).replace(tzinfo=None) if start.tzinfo else start
            if start.date() != day or not (time(0, 1) <= start.time() < time(12, 0)) or e.get("event_status") or e.get("attendable") is False:
                continue
            race = bool(_RACE_TITLE.search(e.get("title") or "")) or "runsignup.com" in (e.get("url") or "")
            if not race:  # item 513(a): "Free! Triple Turkey Burner" is a class, not a trot
                continue
            key = (sec["region_name"], (e.get("title") or "").lower())
            if key in seen:
                continue
            seen.add(key)
            found.append((not race, start, {"town": sec["region_name"], "title": display_title(e["title"]).replace("🦃", "").strip(),
                                             "when": event_time_label(start.isoformat()), "url": e.get("url"), "google_calendar_url": e.get("google_calendar_url")}))
    if not found:
        return None
    found.sort(key=lambda f: f[:2])
    items = [f[2] for f in found[:limit]]
    if gap == 1:
        return {"label": "🦃 Thanksgiving morning", "rows": items}
    return {"label": "🦃 Turkey trots on Thanksgiving morning: register online before race day", "rows": items}


def town_one_liner(block: dict) -> str:
    """ROADMAP.md item 481: "Mount Prospect: Diwali Party, MPCB Fall Concert and 3 more"
    from the town's first two titles and a count of the rest."""
    # Item 488: the two titles follow the picks' family ranking (item 484), so
    # no senior or adult title leads when a family one exists.
    pool = [e for e in (block.get("pick_pool") or block.get("attendable_events") or []) if e.get("title") and not e.get("merged_away")]
    series = block.get("series") or set()
    pool.sort(key=lambda e: (is_recurring_programme(e, series), -family_relevance(e), e.get("date_iso") or "9999"))
    titles = []
    for e in pool:
        t = display_title(e["title"])
        if t not in titles:
            titles.append(t)
        if len(titles) == 2:
            break
    total = max(block.get("weekend_count") or 0, len(titles))
    if not titles:
        return f"{block['region_name']}: nothing dated this weekend yet"
    rest = total - len(titles)
    listed = titles[0] if len(titles) == 1 else f"{titles[0]}, {titles[1]}"
    return f"{block['region_name']}: {listed}" + (f" and {rest} more" if rest > 0 else "")


HOLIDAY_MARKET = re.compile(r"christkindl|holiday market|craft fair|holiday bazaar|winter market|makers[\u2019' ]*s? market|holiday boutique", re.IGNORECASE)
SEASONAL_HEADLINER = re.compile(r"holiday train|frostival|lights around|winter wonderland|holiday parade|santa run|tree lighting", re.IGNORECASE)
HEADLINER_NAMES: list[str] = []  # item 524: each town's own name for its lighting (tree_lighting.match), set in main()


def _pick_today(event: dict) -> date | None:
    """The season check runs against the event's own date (a pick is always
    this weekend's), so no clock is needed in the ranking."""
    try:
        return datetime.fromisoformat(event.get("date_iso") or "").date()
    except ValueError:
        return None


# ROADMAP.md item 644: winter-break occasions, from the feeds only (nothing invented).
KWANZAA_TITLE = re.compile(r"\bkwanzaa\b", re.IGNORECASE)
FIRST_DAY_HIKE = re.compile(r"\bfirst day hikes?\b|\bnew year['\u2019]?s day (?:hike|walk)s?\b", re.IGNORECASE)


def winter_break_occasion(event: dict, day: date | None) -> bool:
    """Item 644: Kwanzaa (Dec 26 - Jan 1) and a First Day / New Year's Day hike
    (Jan 1), on their own dates."""
    if day is None:
        return False
    title = event.get("title") or ""
    if KWANZAA_TITLE.search(title):
        return (day.month, day.day) >= (12, 26) or (day.month, day.day) == (1, 1)
    if NYE_TITLE.search(title) and not NYE_ADULT.search(f"{title} {event.get('detail') or ''}"):  # item 668: Dec 30 - Jan 1
        return (day.month, day.day) in ((12, 30), (12, 31), (1, 1))
    return bool(FIRST_DAY_HIKE.search(title)) and (day.month, day.day) == (1, 1)


# ROADMAP.md item 670: a holiday-named event dated far from its holiday (a "Lunar
# New Year Party" four weeks early) stays in its town list but doesn't lead.
LUNAR_NEW_YEAR = {2026: date(2026, 2, 17), 2027: date(2027, 2, 6), 2028: date(2028, 1, 26), 2029: date(2029, 2, 13), 2030: date(2030, 2, 3)}
_DATED_OCCASIONS = (
    (re.compile(r"\b(?:lunar new year|chinese new year|year of the)\b", re.IGNORECASE), lambda y: LUNAR_NEW_YEAR.get(y)),
    (re.compile(r"\bchristmas\b", re.IGNORECASE), lambda y: date(y, 12, 25)),
    (re.compile(r"\bhalloween\b", re.IGNORECASE), lambda y: date(y, 10, 31)),
    (re.compile(r"\bvalentine", re.IGNORECASE), lambda y: date(y, 2, 14)),
    (re.compile(r"\b(?:st\.?|saint) patrick", re.IGNORECASE), lambda y: date(y, 3, 17)),
)
OCCASION_FAR_DAYS = 21


_OWN_CELEBRATION_SOURCE = re.compile(r"\blibrary\b|\bpark district\b", re.IGNORECASE)


def _occasion_name(title: str) -> str | None:
    for pattern, _when in _DATED_OCCASIONS:
        m = pattern.search(title or "")
        if m:
            return pattern.pattern
    return None


def mark_own_celebrations(events: list[dict]) -> None:
    """ROADMAP.md item 752: a library's or park district's own celebration can
    lead before its holiday: timed, described, and that source's only event
    with that holiday name in the feed (MPPL's Jan 9 Lunar New Year Party).
    A second, same-named event keeps item 670's rule."""
    counts: dict[tuple, int] = {}
    for e in events:
        name = _occasion_name(e.get("title") or "")
        if name:
            key = (e.get("source") or "", name)
            counts[key] = counts.get(key, 0) + 1
    for e in events:
        name = _occasion_name(e.get("title") or "")
        e["own_celebration"] = bool(name and counts.get((e.get("source") or "", name)) == 1
                                    and _OWN_CELEBRATION_SOURCE.search(e.get("source") or "")
                                    and "T" in (e.get("date_iso") or "") and len((e.get("detail") or "").strip()) >= 20)


def occasion_far(event: dict) -> bool:
    """Item 670: the title names a dated occasion and the event is more than
    three weeks from it (in either direction, nearest year). Item 752: never
    for a library's or park district's own celebration (mark_own_celebrations)."""
    if event.get("own_celebration"):
        return False
    title = event.get("title") or ""
    try:
        day = datetime.fromisoformat((event.get("date_iso") or "")[:10]).date()
    except ValueError:
        return False
    for pattern, when in _DATED_OCCASIONS:
        if pattern.search(title):
            dates = [d for d in (when(day.year - 1), when(day.year), when(day.year + 1)) if d]
            if dates and min(abs((d - day).days) for d in dates) > OCCASION_FAR_DAYS:
                logger.info("Occasion check: %r on %s is far from its holiday; kept out of the subject and Don't miss", title, day)
                return True
            return False
    return False


def is_headliner(event: dict, today: date | None = None) -> bool:
    """ROADMAP.md item 524: Nov 15 - Dec 24, the season's headliners (a tree
    lighting, a Santa visit, a holiday market, a confirmed seasonal event) lead
    "Don't miss". Never one that is sold out, cancelled or recurring weekly."""
    title = event.get("title") or ""
    if event.get("run_end"):  # item 689: a bureau run never headlines
        return False
    occasion = winter_break_occasion(event, today)  # item 644
    if today is not None and not occasion and not (date(today.year, 11, 15) <= today <= date(today.year, 12, 24)):
        return False
    if event.get("event_status") or event.get("sold_out") or _SOLD_OUT.search(f"{title} {event.get('detail') or ''}") or RECURRING_TITLE.search(title):
        return False
    return bool(occasion or TREE_LIGHTING_TITLE.search(title) or MENORAH_TITLE.search(title) or SEASONAL_HEADLINER.search(title) or HOLIDAY_MARKET.search(title)
                or any(n.lower() in title.lower() for n in HEADLINER_NAMES) or santa_reason(event))


def headliner_subject(pick: dict, count: int, limit: int = 50) -> str:
    """Item 524: "Palatine tree lighting with Santa · 33 things this weekend",
    shortened to fit `limit`."""
    title = display_title(_clean_subject_title(pick.get("title") or "")).replace("🦃", "").strip()
    town = pick.get("pick_town") or ""
    tail = f" · {count} things this weekend"
    detail = f"{pick.get('title') or ''} {pick.get('detail') or ''}"
    if TREE_LIGHTING_TITLE.search(pick.get("title") or "") or any(n.lower() in (pick.get("title") or "").lower() for n in HEADLINER_NAMES):
        candidates = [f"{town} tree lighting with Santa", f"{town} tree lighting"] if re.search(r"\bsanta\b", detail, re.IGNORECASE) else [f"{town} tree lighting"]
    else:
        candidates = [f"{title} in {town}", title]
    for lead in candidates:
        for t in (tail, f" · {count} things", ""):
            if len(lead + t) <= limit:
                return lead + t
    return truncate(candidates[-1], limit)


_NEW_PROGRAM = re.compile(r"\b(?:class(?:es)?|lessons?|session|series|league|club|course|workshop series|program begins|bootcamp)\b", re.IGNORECASE)
NEW_PROGRAMS_WINDOW = ((1, 7), (1, 28))  # item 623: issues delivered Jan 7 - Jan 28
NEW_PROGRAMS_DAYS = 14


# Item 647: who a January programme is for. Family first; adult ones capped and
# labelled; adult-education classes stay on town pages, out of this block.
_PROGRAM_FAMILY = re.compile(r"\b(?:story|stories|club|grades?|kids?|children|child|teens?|tweens?|family|families|ages?|youth|toddlers?|preschool(?:ers)?|babies|baby|junior|jr\.?|k-\d|\d+-\d+\s*(?:yrs|years))\b", re.IGNORECASE)
_PROGRAM_ADULT = re.compile(r"\b(?:seniors?|adults?|55\+|grown[- ]ups?|older adults|retirees?|21\+)\b|\b55\s*(?:and|&)\s*(?:up|over|older)\b", re.IGNORECASE)
_PROGRAM_ADULT_ED = re.compile(r"\b(?:ESL|English as a Second Language|literacy|GED|citizenship|ELL)\b", re.IGNORECASE)
NEW_PROGRAMS_MAX_ADULT = 2


def program_audience(event: dict) -> str:
    """Item 647: "family", "adult" or "any" for a "Start something new" row,
    from its title (an adult word wins over "club")."""
    title = event.get("title") or ""
    if _PROGRAM_ADULT.search(title):
        return "adult"
    if _PROGRAM_FAMILY.search(title) or "kid_friendly" in (event.get("tags") or []):
        return "family"
    return "any"


_NOT_A_PROGRAM = re.compile(r"\bmeetings?\b|\bboard\b|\bcouncil\b|\blions club\b|\brotary\b|\bgarden club\b|\bcommission\b", re.IGNORECASE)  # item 791
NEW_PROGRAM_KID_TAGS = {"kid_friendly", "toddler", "elementary", "teen"}
_PROGRAM_AGE = re.compile(r"\b(?:grades?\s*(?:K|\d{1,2})(?:\s*(?:-|–|to)\s*\d{1,2})?|ages?\s*\d{1,2}(?:\s*(?:-|–|to)\s*\d{1,2}|\+)?)", re.IGNORECASE)


def program_age(event: dict) -> str:
    """Item 791: "Grades 2–3" or "Ages 5–8" when the event's own text says so."""
    m = _PROGRAM_AGE.search(f"{event.get('title') or ''} {event.get('detail') or ''}")
    if not m:
        return ""
    txt = re.sub(r"\s*(?:-|to)\s*", "–", m.group(0).strip())
    return txt[0].upper() + txt[1:]


def select_new_programs(sections: list[dict], now: datetime, limit: int = 6, per_town: int = 2) -> list[dict]:
    """ROADMAP.md item 623: "Start something new" in the January issues: winter
    programs (class, lessons, session, series, league, club...) whose first
    listed date falls in the two weeks after delivery, one row per program
    (its earliest date), up to `per_town` per town and `limit` in all. Empty
    outside Jan 7 - Jan 28 deliveries. Item 647: family programmes lead, then
    the rest; at most two adult ones, each marked `for_adults`; ESL and
    literacy classes are left to the town pages."""
    delivery = email_delivery_time(now).date()
    (m1, d1), (m2, d2) = NEW_PROGRAMS_WINDOW
    if not (date(delivery.year, m1, d1) <= delivery <= date(delivery.year, m2, d2)):
        return []
    end = delivery + timedelta(days=NEW_PROGRAMS_DAYS)
    rank = {"family": 0, "any": 1, "adult": 2}
    out = []
    for sec in sections:
        firsts: dict[str, tuple] = {}
        counts: dict[str, int] = {}
        for e in sec.get("upcoming_events") or []:  # item 791: a series has 2+ future dates under one title
            d0 = _event_day(e)
            if d0 is not None and d0 >= delivery:
                k0 = " ".join(_title_words(e.get("title") or "", keep_order=True))
                counts[k0] = counts.get(k0, 0) + 1
        for e in sec.get("upcoming_events") or []:
            title = e.get("title") or ""
            if not _NEW_PROGRAM.search(title) or e.get("online") or e.get("date_conflict") or not e.get("url") or is_service_listing(title):
                continue
            if _NOT_A_PROGRAM.search(title) or _ADULT_TITLE.search(title):  # item 791: meetings and adult clubs
                continue
            if not (is_family_pick(e) or set(e.get("tags") or []) & NEW_PROGRAM_KID_TAGS):
                continue
            if _PROGRAM_ADULT_ED.search(title):
                continue
            day = _event_day(e)
            if day is None or day < delivery:
                continue
            key = " ".join(_title_words(title, keep_order=True))
            if key not in firsts or day < firsts[key][0]:
                firsts[key] = (day, e)
        found = [(rank[program_audience(e)], d, e) for k, (d, e) in firsts.items() if d <= end and counts.get(k, 0) >= 2]
        picked = sorted(found, key=lambda v: (v[0], v[1], v[2].get("title") or ""))[:per_town]
        out += [{"town": sec["region_name"], "title": display_title(e["title"]), "url": e["url"], "age": program_age(e),  # item 791
                 "date_label": f"{d.strftime('%a %b')} {d.day}" + (f", {event_time_label(e.get('date_iso'))}" if event_time_label(e.get("date_iso")) else ""),
                 "for_adults": r == rank["adult"], "_rank": r, "_day": d} for r, d, e in picked]
    out.sort(key=lambda r: (r["_rank"], r["_day"], r["town"]))
    rows, adults = [], 0
    for r in out:
        if r["for_adults"]:
            if adults >= NEW_PROGRAMS_MAX_ADULT:
                continue
            adults += 1
        rows.append(r)
    return rows[:limit]


NEXT_UP_DAYS = 14  # item 748


def empty_town_entry(block: dict, sections: list[dict], now: datetime, winter_break: bool = False, busy_towns: list[str] | None = None) -> dict:
    """ROADMAP.md item 748: an empty town's line says what's open, then what's
    next, rather than linking its empty sources: its winter outdoors links
    (sled hills, rinks) in season; its next dated event within 14 days ("Next
    up in Arlington Heights: Mulberry Street, Sat Jan 16, Metropolis"); and,
    when neither applies, the nearest town that has events this issue."""
    name = block["region_name"]
    sec = next((x for x in sections if x.get("region_name") == name), {})
    open_links = winter_open_links(name, now) if (winter_break or winter_outdoors_season(now)) else []
    delivery = email_delivery_time(now)
    after = weekend_window(*weekend_dates(delivery.date()))[-1]
    nxt = None
    for e in sorted(sec.get("upcoming_events") or [], key=lambda e: e.get("date_iso") or "9999"):
        try:
            day = datetime.fromisoformat(e.get("date_iso") or "").date()
        except ValueError:
            continue
        if not (after < day <= after + timedelta(days=NEXT_UP_DAYS)) or e.get("attendable") is False or e.get("online") \
                or e.get("registration_notice") or e.get("run_end") or e.get("event_status") or not e.get("url"):
            continue
        if not is_family_pick(e) or is_service_hours(e.get("title")):  # item 767
            continue
        nxt = {"title": display_title(e.get("title") or ""), "url": e["url"], "when": f"{day.strftime('%a %b')} {day.day}",
               "venue": str(e.get("venue") or "").strip()}
        break
    nearest = None
    if not open_links and not nxt and busy_towns:
        here = next((t for t in TOWN_CENTRES if t["name"] == name), None)
        others = [t for t in TOWN_CENTRES if t["name"] in busy_towns and t["name"] != name and t.get("lat") is not None]
        if here and here.get("lat") is not None and others:
            pick = nearest_town(here["lat"], here["lon"], others)
            if pick:
                nearest = {"name": pick[0], "anchor": "#town-" + re.sub(r"[^a-z0-9]+", "-", pick[0].lower()).strip("-")}
    return {
        "region_name": name,
        "region_url": block["region_url"],
        "highlight": [] if (open_links or nxt or nearest) else block.get("evergreen_highlights", [])[:1],
        "open_links": open_links,
        "open_label": "Open over the break" if winter_break else "Open now",
        "next_up": nxt,
        "nearest": nearest,
    }


def winter_open_links(town: str, now: datetime, limit: int = 3) -> list[dict]:
    """ROADMAP.md item 685: what's open over the break in a town with nothing
    dated, from links the site already holds (first-party only, nothing new):
    its sledding-and-rinks page, an indoor public skate, its light displays."""
    links = [{"text": "Sledding hills and outdoor rinks", "url": l["url"]} for l in winter_outdoors_email_links(now) if l["name"] == town]
    regions = load_regions()
    if winter_outdoors_season(now):  # item 778: a probed indoor pool, beside the sled hills
        links += [{"text": e["title"], "url": e["url"]} for c in regions if c["region"]["name"] == town
                  for e in c.get("evergreen") or [] if e.get("open_now") and e.get("url")]
    links += [{"text": l["text"], "url": l["url"]} for l in indoor_skate_links(regions) if l["town"] == town]
    delivery = email_delivery_time(now).date()
    links += [{"text": f"{d['name']} (lights)", "url": d["url"]} for d in load_light_displays(delivery, TOWN_CENTRES) if d.get("town") == town]
    return links[:limit]


def winter_outdoors_email_links(now: datetime) -> list[dict]:
    """ROADMAP.md item 634: in the winter-break and New Year's issues, one line
    linking each town's sledding-and-rinks page (item 311) while it's live."""
    if not winter_outdoors_season(now):
        return []
    return [{"name": c["region"]["name"], "url": f"{SITE_BASE_URL}{c['region']['id']}/winter-outdoors/?utm_source=email&utm_campaign=winter"}
            for c in load_regions() if prepare_winter_outdoors(c, [], now.astimezone(LOCAL_TZ).date())]


def is_moved_delivery(now: datetime) -> bool:
    """Item 633: this issue is a special edition, delivered on a date moved by
    config/newsletter.yaml's delivery_overrides (Thanksgiving, winter break,
    New Year's)."""
    delivery = email_delivery_time(now)
    return any(moved == delivery for moved in load_delivery_overrides().values())


def event_host(event: dict) -> str:
    """Item 716: who runs an event, for telling twins apart: its venue, else its
    source's organisation ("Salt Creek Park District — Events" -> "Salt Creek
    Park District")."""
    venue = str(event.get("venue") or "").strip()
    if venue:
        return venue
    return re.split(r"\s+[—–-]\s+", str(event.get("source") or ""))[0].strip()


def name_twin_hosts(*lists) -> int:
    """ROADMAP.md item 716: when the email shows two cards with the same (or
    near-duplicate) title, each names its host: "Palatine · 11:30 AM ·
    Palatine Public Library District". Marks `twin_host` on each, and fills an
    empty `email_where` on town-list cards. A lone card is unchanged. Returns
    how many cards were marked."""
    shown = [e for lst in lists for e in (lst or []) if isinstance(e, dict) and e.get("title")]
    marked = 0
    for i, a in enumerate(shown):
        for b in shown[i + 1:]:
            if a is b or (a.get("url") and a.get("url") == b.get("url")):
                continue
            ha, hb = event_host(a), event_host(b)
            if not ha or not hb or ha == hb or not _is_near_duplicate_title(a["title"], b["title"]):
                continue
            for e, h in ((a, ha), (b, hb)):
                if not e.get("twin_host"):
                    e["twin_host"] = h
                    marked += 1
                if not e.get("email_where"):
                    e["email_where"] = h
    return marked


def build_schedule_line(now: datetime, overrides: dict[date, datetime] | None = None) -> str | None:
    """ROADMAP.md item 705: a moved (holiday) issue says when the next ones
    come, from config/newsletter.yaml's delivery_overrides and the regular
    Thursday: "This one's a Wednesday. Next: the New Year's issue, Wed Dec 30,
    then Thursdays again from Jan 7." The last of a run of moved issues says
    "Back to Thursdays from Jan 7." None for a regular Thursday issue."""
    overrides = load_delivery_overrides() if overrides is None else overrides
    delivery = email_delivery_time(now, overrides)
    thursday = next((thu for thu, moved in overrides.items() if moved == delivery), None)
    if thursday is None:
        return None
    upcoming = []
    nxt = thursday + timedelta(days=7)
    while nxt in overrides:
        upcoming.append((nxt, overrides[nxt]))
        nxt += timedelta(days=7)
    back = f"{nxt.strftime('%b')} {nxt.day}"
    first_of_run = (thursday - timedelta(days=7)) not in overrides
    if not upcoming:
        return (f"This one's a {delivery.strftime('%A')}. " if first_of_run else "") + f"Back to Thursdays from {back}."
    names = []
    for thu, moved in upcoming:
        label = f"{moved.strftime('%a %b')} {moved.day}"
        names.append(f"the New Year's issue, {label}" if (thu.month, thu.day) >= (12, 28) or (thu.month, thu.day) <= (1, 3) else label)
    lead = f"This one's a {delivery.strftime('%A')}. " if first_of_run else ""
    return f"{lead}Next: {', '.join(names)}, then Thursdays again from {back}."


def is_family_dont_miss(event: dict) -> bool:
    """ROADMAP.md item 762: Don't miss takes family picks only, as Today/Tonight
    does (707): `is_family_pick`, and a ticketed show only with a kid tag
    (723's family-series shows). Adult theatre and concert nights stay in
    their town lists and Night out."""
    if not is_family_pick(event):
        return False
    return not is_ticketed_show(event) or bool(_KID_TAGS & set(event.get("tags") or []))


def is_thin_pick(event: dict) -> bool:
    """ROADMAP.md item 730: a Don't miss pick needs a start time or a description
    of at least 40 characters; a thin one is chosen only when nothing else is."""
    iso = event.get("date_iso") or ""
    timed = len(iso) > 10 and not iso[10:].startswith("T00:00")
    return not timed and len((event.get("detail") or "").strip()) < 40 and not event.get("email_clock")


def pick_email_top_picks(blocks: list[dict], limit: int = 3, min_towns: int = 2, prefer_holiday: bool = False) -> list[dict]:
    """Up to `limit` "Don't miss" events for the top of the combined email,
    at most one per town: the most family-relevant attendable event in each
    town (paid promotions excluded, since they already lead their own town's
    list and must never be presented as an editorial pick), then the
    strongest of those across towns. Ties go to the earlier event. Needs at
    least two towns with something to pick, or the section is skipped."""
    candidates, spare = [], []
    for block in blocks:
        pool = [e for e in (block.get("pick_pool") or block.get("attendable_events") or []) if not e.get("sponsored_by") and (is_pick_worthy(e) or is_headliner(e, _pick_today(e)))
                and is_family_dont_miss(e)]  # item 762
        if not pool:
            continue  # item 380: a town with nothing good contributes no pick
        series = block.get("series") or set()
        for e in pool:
            e["_recurring"] = is_recurring_programme(e, series)  # item 484
        for e in pool:
            e["_headliner"] = is_headliner(e, _pick_today(e))  # item 524
        hol = (lambda e: not HOLIDAY_TITLE.search(e.get("title") or "")) if prefer_holiday else (lambda e: False)  # item 666
        ranked = sorted(pool, key=lambda e: (not e["_headliner"], is_thin_pick(e), hol(e), e["_recurring"], bool(e.get("regional")), -family_relevance(e), e.get("date_iso") or "9999"))  # item 521
        color = block.get("color", EMAIL_TOWN_COLORS[0][0])
        candidates.append(dict(ranked[0], pick_town=block["region_name"], pick_color=color))
        spare += [dict(e, pick_town=block["region_name"], pick_color=color) for e in ranked[1:]]
    # Item 784: a thin candidate (730) is taken only when no other town has a family pick.
    def _thin_ok(e: dict) -> bool:
        return not is_thin_pick(e) or all(c["pick_town"] == e["pick_town"] for c in candidates + spare)
    candidates = [c for c in candidates if _thin_ok(c)]
    spare = [e for e in spare if _thin_ok(e)]
    if len(candidates) < min_towns or not candidates:  # item 633: a special edition needs only one town
        return []
    key = lambda e: (not e.get("_headliner", False), is_thin_pick(e), prefer_holiday and not HOLIDAY_TITLE.search(e.get("title") or ""), e.get("_recurring", False), bool(e.get("regional")), -family_relevance(e), e.get("date_iso") or "9999")  # noqa: E731
    candidates.sort(key=key)
    if len(candidates) < limit:  # item 784: fewer than three towns with a pick; second picks go round the strip's towns in order
        order = [b["region_name"] for b in blocks]
        by_town = {t: sorted([e for e in spare if e["pick_town"] == t], key=key) for t in order}
        while len(candidates) < limit and any(by_town.values()):
            for t in order:
                if by_town[t] and len(candidates) < limit:
                    candidates.append(by_town[t].pop(0))
    return candidates[:limit]


def email_events_per_town(town_count: int) -> int:
    """ROADMAP.md item 418: four events a town while there are five towns or
    fewer, three at six or more, so the issue stays under Gmail's clip."""
    return 4 if town_count <= 5 else 3


def town_strength(block: dict) -> int:
    """A town's week for ordering email sections: the family score of its best
    pick-worthy event (-1 when it has none)."""
    return max([family_relevance(e) for e in block.get("attendable_events") or [] if is_pick_worthy(e)] or [-1])


def prepare_email_events(events: list[dict], limit: int | None = None, town: str | None = None, cap_rule: str = "email_cap") -> list[dict]:
    """Copies of `events` ready for an email (ROADMAP.md item 257): a paid
    Featured event first (item 245), then by date and start time, each with
    `email_when` ("Sat Oct 10 · 10:00 AM", or the date alone when untimed),
    `email_where` and `email_blurb`. Sorted before the per-town cap is
    applied, so the entries shown are the soonest ones. Item 710: with `town`,
    each entry the cap leaves out is recorded for the preview's appendix."""
    merge_repeated_sessions(events)  # items 381/467: one entry per event in the email too
    prepared = []
    for e in events:
        if e.get("merged_away") or e.get("event_status"):  # item 504: not an email item
            continue
        when = None
        if e.get("date_iso"):
            try:
                when = datetime.fromisoformat(e["date_iso"]).strftime("%a %b %-d")
            except ValueError:
                when = None
        when = when or e.get("date")
        clock = event_time_label(e.get("date_iso"))
        if when and clock:
            when = f"{when} · {clock}"
        if e.get("run_label"):  # item 490
            when = e["run_label"][0].upper() + e["run_label"][1:]
        if e.get("sessions"):
            parts = []
            for sess in e["sessions"][:3]:
                try:
                    dt = datetime.fromisoformat(sess.get("date_iso") or "")
                except ValueError:
                    continue
                t = event_time_label(sess["date_iso"])
                parts.append(dt.strftime("%a %b %-d") + (f" · {t}" if t else ""))
            if parts:
                when = " & ".join(parts)
        prepared.append(
            dict(
                e,
                email_when=when,
                email_where=email_event_where(e),
                email_blurb=email_blurb(e.get("detail"), e.get("title", "")),
                **email_visuals(e),
            )
        )
        if not prepared[-1].get("email_clock") and not e.get("run_label") and not e.get("sessions"):
            own = single_time_in_text(e.get("detail"))  # item 566: the event's own single time
            if own:
                prepared[-1]["email_clock"] = own
    if limit is not None and len(prepared) > limit:
        # Which entries make the cap: Featured, then the most family-relevant,
        # then the soonest. They are then shown in date order like the rest.
        chosen = sorted(prepared, key=lambda e: (not e.get("sponsored_by"), -family_relevance(e), e.get("date_iso") or "9999"))[:limit]
        chosen_ids = {id(e) for e in chosen}
        if town is not None:  # item 710: a capped-out event is accounted for
            for e in prepared:
                if id(e) not in chosen_ids:
                    note_exclusion(cap_rule, e.get("title"), town, e.get("source") or "", e.get("date_iso") or "")
        prepared = [e for e in prepared if id(e) in chosen_ids]
    return sorted(prepared, key=weekend_display_key)


# ROADMAP.md item 263: seasonal pages the weekly email links while their send
# window is open - the email is the most engaged reader the site has, and these
# pages exist for exactly one stretch of the year. Each entry is
# (page path, first (month, day), last (month, day), line shown). Items 258 and
# 259 add their pages here when they ship. One line only, never a block.
SEASONAL_EMAIL_LINKS = (
    ("trick-or-treat/", (10, 12), (10, 31), "🎃 Trick-or-treat hours for every town we cover →"),
    ("holidays/", (11, 1), (12, 23), "🎄 Tree lightings and holiday events in every town we cover →"),
)


def seasonal_email_link(now: datetime) -> dict | None:
    """The one seasonal line to show in this week's emails, or None.
    When two windows overlap, the one that closes first wins: it has the
    fewest sends left. The URL carries utm_source=email&utm_campaign=seasonal
    so the email's pull can be told apart in analytics."""
    today = (now.month, now.day)
    open_now = [row for row in SEASONAL_EMAIL_LINKS if row[1] <= today <= row[2]]
    if not open_now:
        return None
    path, _start, _end, label = min(open_now, key=lambda row: row[2])
    return {"url": f"{SITE_BASE_URL}{path}?utm_source=email&utm_campaign=seasonal", "label": label}


def _pick_evergreen_highlights(evergreen: list[dict], limit: int) -> list[dict]:
    """Fallback picks for a region with nothing dated this weekend
    (ROADMAP.md item 177). Every region's `evergreen:` list is
    [library, park district, village, HS athletics] in that config
    order, and only the library entry carries an explicit "free" tag -
    so the old `[e for e in evergreen if "free" in tags][:3]` filter
    always returned exactly one item (the library) no matter how high
    its own slice limit was, which is why four of five combined-email
    region blocks read as the same single library link. Preferring the
    "free"-tagged item first (still the safest single pick) and then
    filling remaining slots from the rest of the region's own curated
    list draws from more than one real source instead.
    """
    free = [e for e in evergreen if "free" in e.get("tags", [])]
    rest = [e for e in evergreen if e not in free]
    return (free + rest)[:limit]


READ_MIN_TOKEN = "__WT_READ_MINUTES__"
WORDS_PER_MINUTE = 230


def add_reading_time(html: str) -> str:
    """ROADMAP.md item 628: "A 3-minute read" under the hero, from the issue's
    own words (word count / 230, rounded, at least 2). The template leaves a
    token; this fills it once the whole issue is rendered."""
    if READ_MIN_TOKEN not in html:
        return html
    body = re.sub(r"<style.*?</style>|<head.*?</head>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", body.replace(READ_MIN_TOKEN, ""))
    words = len(re.findall(r"[A-Za-z0-9][\w'’-]*", unescape(text)))
    n = max(2, round(words / WORDS_PER_MINUTE))
    return html.replace("A " + READ_MIN_TOKEN, indefinite_article(n).capitalize() + " " + READ_MIN_TOKEN).replace(READ_MIN_TOKEN, str(n))  # item 712


def indefinite_article(n: int) -> str:
    """ROADMAP.md item 712: "an" when the number is spoken with a vowel sound
    (8, 11, 18, 80-89, 800-899, 8,000...), "a" otherwise."""
    s = str(abs(int(n)))
    if s.startswith("8") or s in ("11", "18") or (len(s) in (5, 8) and s[:2] in ("11", "18")):
        return "an"
    return "a"


def render_combined_email_digest(sections: list[dict], weekend_date_range: str, now: datetime, newsletter: dict | None = None, *, preview: bool = False, halloween: dict | None = None, holiday: dict | None = None, weather: list[dict] | None = None, halloween_extras: dict | None = None, give: list[dict] | None = None, on_sale: list[dict] | None = None, new_towns: list[dict] | None = None, reader_town: str | None = None, per_week: int | None = None, skate_outdoor: list[dict] | None = None) -> str:
    """The combined, all-regions email (ROADMAP.md Phase 11 #105) - the
    signup form is on every region page, but the automated send (item
    24/31) only ever mailed Mount Prospect's digest, since Buttondown's
    free plan is one undifferentiated list. A subscriber from any other
    region got the wrong town's weekend, a real defect the moment the
    list has anyone on it besides the owner.

    `sections` is the same per-region shape `main()` already builds for
    `hub_weekend_sections` (region_name/region_url/weekend_events), with
    each entry additionally carrying that region's own `evergreen` and
    `sponsor` - the data is already computed once per region in the main
    loop, so this only needs the same numbers routed to a second
    template rather than fetched or computed twice.

    Same `preview` split as render_email_digest (item 91): `False` (the
    default, used for the file that actually gets sent) omits the
    "PREVIEW ONLY" annotation row.

    ROADMAP.md item 177: a region with no attendable event, no
    informational note, and no active-sponsor placement to protect its
    own card for is a candidate to collapse into one shared block
    instead of repeating a full "Nothing new dated..." card once per
    region - the forty-first research pass found four of five region
    blocks reading as that identical sentence in one real thin-week
    build. Collapsing only kicks in once two or more regions qualify at
    once (`collapse` below); a single quiet region reads fine as its
    own ordinary card and loses nothing by staying one.
    """
    if per_week is None and winter_break_edition(now):
        # Item 539: a two-week issue must stay under Gmail's clip; cut events
        # per week (never the standing lines) until it fits.
        kwargs = dict(newsletter=newsletter, preview=preview, halloween=halloween, holiday=holiday, weather=weather, halloween_extras=halloween_extras, give=give, on_sale=on_sale, new_towns=new_towns, reader_town=reader_town, skate_outdoor=skate_outdoor)
        for n in range(WINTER_BREAK_PER_WEEK, 0, -1):
            html = render_combined_email_digest(sections, weekend_date_range, now, per_week=n, **kwargs)
            if len(html.encode("utf-8")) <= EMAIL_CLIP_BYTES:
                break
        return html
    per_week = per_week or WINTER_BREAK_PER_WEEK
    sections = dedupe_multi_town_events(sections)  # item 617
    # Item 655: a sold-out event is nothing a reader can go to: out of the town
    # lists, the picks and the "N things" count alike.
    for sec in sections:  # item 683: the preview says what sold out
        for e in sec.get("weekend_events") or []:
            if is_sold_out(e):
                note_exclusion("sold_out", e.get("title"), sec.get("region_name") or "", e.get("source") or "", e.get("date_iso") or "")
    sections = [dict(s, weekend_events=[e for e in s.get("weekend_events") or [] if not is_sold_out(e)]) for s in sections]
    sections = mark_history_recurring(sections)  # item 665: weekly by history, not only by feed
    for sec in sections:  # item 752
        mark_own_celebrations((sec.get("weekend_events") or []) + (sec.get("upcoming_events") or []))
    if build_santa_email_line(sections, now):  # item 689: the Santa line already names it; no second card
        sections = [dict(sec, weekend_events=[e for e in sec.get("weekend_events") or [] if not (e.get("run_end") and SANTA_TITLE.search(e.get("title") or ""))],
                         upcoming_events=[e for e in sec.get("upcoming_events") or [] if not (e.get("run_end") and SANTA_TITLE.search(e.get("title") or ""))])
                    for sec in sections]
    env = get_template_env()
    template = env.get_template("combined_email_digest.html.j2")
    all_blocks = []
    empty_candidates = []
    house_ad = None
    winter_break = winter_break_edition(now)  # item 539; item 553's Dec 23 preview: decided before towns collapse
    for s in sections:
        weekend_events = s["weekend_events"]
        attendable_events = [e for e in weekend_events if e.get("attendable", True)]
        informational_events = [e for e in weekend_events if not e.get("attendable", True)]
        sponsor = s.get("sponsor")
        is_sponsored = bool(sponsor and sponsor.get("is_active_sponsor"))
        block = {
            "region_name": s["region_name"],
            "region_url": s["region_url"],
            "attendable_events": prepare_email_events(attendable_events, limit=email_events_per_town(len(sections)), town=None if winter_break else s["region_name"]),  # item 710
            "weekend_count": len([e for e in attendable_events if not e.get("merged_away")]),  # item 481
            "pick_pool": prepare_email_events([dict(e) for e in attendable_events]),  # item 484
            "series": recurring_titles(s.get("upcoming_events") or []),
            "indoor_ideas": thin_week_ideas(s.get("evergreen", []), len(attendable_events)) if attendable_events else [],
            "informational_events": informational_events,
            "evergreen_highlights": _pick_evergreen_highlights(s.get("evergreen", []), limit=2),
            "sponsor": sponsor,
        }
        if winter_break:
            block["week_groups"] = winter_break_week_groups(s.get("upcoming_events") or [], winter_break["weeks"], per_week, town=s["region_name"])  # item 710
            # Item 718: when the per-week cap left some out, the link says how many there are.
            _all = [e for g in winter_break_week_groups(s.get("upcoming_events") or [], winter_break["weeks"], 1000) for e in g["events"]]
            if len(_all) > sum(len(g["events"]) for g in block["week_groups"]):
                block["capped_total"] = len(_all)
            # Item 633: Don't miss draws from the whole two-week window, not only its first (Christmas) weekend.
            block["pick_pool"] = [e for g in winter_break_week_groups(s.get("upcoming_events") or [], winter_break["weeks"], 50) for e in g["events"]]
        all_blocks.append(block)
        has_break_events = any(g["events"] for g in block.get("week_groups") or [])
        if winter_break:  # item 685: two empty break weeks fold, whatever the first weekend's notices
            if not has_break_events and not is_sponsored:
                empty_candidates.append(block)
        elif not attendable_events and not informational_events and not is_sponsored and not has_break_events:
            empty_candidates.append(block)
        # ROADMAP.md item 169: house ads are inventory notices and
        # appear at most once per artifact, not once per region - a
        # real paying sponsor still gets its own per-region block above
        # (that placement is what the tier sells). The first unsold
        # slot found stands in for all of them, since today every
        # region's house ad is the same shared default anyway; picking
        # deterministically (first in section order) rather than
        # arbitrarily keeps this reproducible if that ever changes.
        if house_ad is None and sponsor and not sponsor.get("is_active_sponsor"):
            house_ad = sponsor

    for i, block in enumerate(all_blocks):
        block["color"], block["tint"] = EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)]
    collapse = len(empty_candidates) >= (1 if winter_break else 2)  # item 685: never a card with two empty weeks
    region_blocks = [b for b in all_blocks if not (collapse and b in empty_candidates)]
    region_blocks.sort(key=lambda b: -town_strength(b))  # item 418: the strongest town first (stable; colours were fixed above)
    # ROADMAP.md item 481: a reader's own town in full at the top (up to six
    # events), every other town as one line. Rendered here for previews; the
    # live send keeps the shared layout until a Buttondown test send proves
    # how per-reader content is delivered.
    reader_town_name = None
    if reader_town:
        mine = [b for b in region_blocks if b["region_url"].rstrip("/").rsplit("/", 1)[-1] == reader_town]
        if mine:
            home = mine[0]
            reader_town_name = home["region_name"]  # item 488: the hero names the reader's town
            src = next(sec for sec in sections if sec["region_url"] == home["region_url"])
            home["attendable_events"] = prepare_email_events([e for e in src["weekend_events"] if e.get("attendable", True)], limit=6)
            home["show"] = 6
            for b in region_blocks:
                if b is not home:
                    b["one_line"] = town_one_liner(b)
            region_blocks = [home] + [b for b in region_blocks if b is not home]
    if winter_break:  # item 539: week groups were set per town above
        for b in region_blocks:
            if b.get("one_line"):
                b.pop("week_groups", None)
        weeks = winter_break["weeks"]
        span = f"{weeks[0]['start'].strftime('%b')} {weeks[0]['start'].day} \u2013 {weeks[-1]['end'].strftime('%b')} {weeks[-1]['end'].day}"
        winter_break = dict(winter_break, camps=winter_break_camp_line(sections), span=span)
    special_edition = bool(winter_break) or is_moved_delivery(now)  # item 633: never without picks
    winter_outdoors_links = winter_outdoors_email_links(now) if special_edition else []  # item 634
    skate_line = build_skate_line(sections, email_delivery_time(now).date(), skate_outdoor)  # item 547
    santa_line = build_santa_email_line(sections, now)  # item 654
    christmas_week = last_weekend_before_christmas(now, santa_line, special_edition)  # item 666
    tonight = select_tonight(sections, now, school_break=bool(winter_break) or new_years_eve_in_window(now) is not None)  # items 497/707
    new_years_eve = select_new_years_eve(sections, now)  # item 538
    # Item 691: an event already under a holiday-day header ("Thursday: New Year's Eve") isn't offered to Don't miss.
    shown_above = {((e.get("title") or "").strip().lower(), e.get("url")) for blk in (tonight, new_years_eve) if blk for e in blk.get("events") or []}
    pick_blocks = [dict(b, pick_pool=[e for e in (b.get("pick_pool") or b.get("attendable_events") or []) if ((e.get("title") or "").strip().lower(), e.get("url")) not in shown_above])
                   for b in region_blocks] if shown_above else region_blocks
    top_picks = pick_email_top_picks(pick_blocks, min_towns=1 if special_edition else 2, prefer_holiday=christmas_week)
    name_twin_hosts(top_picks, (tonight or {}).get("events"), (new_years_eve or {}).get("events"),  # item 716
                    *[b.get("attendable_events") for b in region_blocks],
                    *[g.get("events") for b in region_blocks for g in b.get("week_groups") or []])
    thanksgiving = thanksgiving_morning(sections, now)  # items 510, 512
    lights_line = build_lights_email_line(load_light_displays(email_delivery_time(now).date(), TOWN_CENTRES), now)  # item 527
    event_total = sum(len([e for e in s["weekend_events"] if e.get("attendable", True)]) for s in sections)
    town_total = sum(1 for s in sections if any(e.get("attendable", True) for e in s["weekend_events"]))
    if winter_break:  # item 553: the hero counts the two weeks, not one weekend
        event_total = sum(len(g["events"]) for b in all_blocks for g in b.get("week_groups") or [])
        town_total = sum(1 for b in all_blocks if any(g["events"] for g in b.get("week_groups") or []))
    town_total = len(region_blocks)  # item 612: the hero counts the towns it names
    empty_regions_summary = None
    if collapse:
        empty_regions_summary = {
            "names": _join_names([b["region_name"] for b in empty_candidates], conjunction="or"),
            "entries": [
                empty_town_entry(b, sections, now, bool(winter_break), [x["region_name"] for x in region_blocks])  # items 685, 748
                for b in empty_candidates
            ],
        }
    if email_delivery_time(now).month == 1:  # item 758: the January issues link each town's January page
        for b in all_blocks:
            b["january_url"] = b["region_url"].split("?")[0].rstrip("/") + "/january/?utm_source=email&utm_campaign=january"
    _offer_day = email_delivery_time(now).date()
    for b in all_blocks:  # item 772: a town's valid offers, labelled "Offer", never picks
        rid = b["region_url"].split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        b["offers"] = local_offers(rid, _offer_day)[:2]
    for b in region_blocks:  # item 748: a single empty town's card says what's open and what's next
        if not b.get("attendable_events") and not b.get("week_groups"):
            b["empty_entry"] = empty_town_entry(b, sections, now, bool(winter_break), [x["region_name"] for x in region_blocks if x.get("attendable_events")])
    edition = email_edition(now)
    edition_block = build_email_edition_block(edition, halloween, holiday, now, halloween_extras)
    weather_line = build_email_weather_line(weather)
    night_out = pick_night_out(region_blocks, top_picks, any_evening=bool(winter_break) or is_moved_delivery(now))  # items 355, 769; never the family guard
    if night_out and (winter_break or is_moved_delivery(now)):  # item 688: "Saturday" is ambiguous across two weeks
        night_out = dict(night_out, when=night_out["date_when"])
    days_off_line = build_days_off_email_line(sections, now)
    if winter_break:  # item 687: the break issue goes to families whose kids are home; say when school starts
        bw = winter_break["weeks"]
        days_off_line = build_back_to_school_line(sections, bw[0]["start"], bw[-1]["end"]) or days_off_line
    elif is_moved_delivery(now):  # item 706: the New Year's issue's window ends inside the break too
        delivery_day = email_delivery_time(now).date()
        window = weekend_window(*weekend_dates(delivery_day))
        days_off_line = build_back_to_school_line(sections, delivery_day, window[-1], ends_inside=True) or days_off_line
    closures_line = build_closures_email_line(sections, now)
    rain_plan = pick_rain_plan(region_blocks, top_picks + ([night_out] if night_out else [])) if weather_line and weather_line["rain"] else []
    # ROADMAP.md item 327: up to four events whose registration opens this week.
    town_colors = {b["region_name"]: b["color"] for b in all_blocks}
    used_urls = {e.get("url") for e in [*top_picks, *([night_out] if night_out else []), *rain_plan] if e.get("url")}
    _deliv = email_delivery_time(now).date()
    signups = [dict(e, color=town_colors.get(e["town"], EMAIL_TOWN_COLORS[0][0])) for e in pick_signups_across_towns(
        [dict(sec, signups=[g for g in sec.get("signups") or [] if signup_row_ok(g, _deliv)]) for sec in sections]) if e.get("url") not in used_urls]  # item 790
    signups.sort(key=lambda e: (e.get("kind") != "deadline", e.get("opens") or date.max))  # item 597: deadlines first
    return add_reading_time(template.render(
        signups=signups,
        signups_heading=signups_heading(signups, email_delivery_time(now).date()) if signups and now else "📝 SIGN-UPS THIS WEEK",
        region_blocks=region_blocks,
        reader_town_name=reader_town_name,
        tonight=tonight,
        new_years_eve=new_years_eve,
        thanksgiving=thanksgiving,
        lights_line=lights_line,
        winter_reading_line=build_winter_reading_email_line(load_winter_reading(email_delivery_time(now).date())),  # item 548
        top_picks=top_picks,
        poll=poll_links(now.astimezone(LOCAL_TZ).date()),
        event_total=event_total,
        town_total=town_total,
        empty_regions_summary=empty_regions_summary,
        # Item 694: in the break issue a folded town stays in the header strip, linked to its fold line.
        folded_towns=[{"name": e["region_name"], "anchor": "town-" + re.sub(r"[^a-z0-9]+", "-", e["region_name"].lower()).strip("-"),
                       "open": bool(e.get("open_links"))} for e in (empty_regions_summary or {}).get("entries", [])] if winter_break else [],
        house_ad=house_ad,
        weekend_date_range=weekend_date_range,
        schedule_line=build_schedule_line(now),  # item 705
        left_out=exclusion_summary(shown_elsewhere(BUILD_EXCLUSIONS, top_picks, tonight, new_years_eve)) if preview else None,  # items 683/710: preview only
        subject_line=winter_break_subject(region_blocks) if winter_break else new_years_subject(event_total) if new_years_eve else christmas_week_subject(event_total, lights_line) if christmas_week else build_combined_email_subject_line(sections, now, top_picks, on_sale),
        winter_break=winter_break,
        preheader=truncate(f"Two weeks of things to do across {_join_names([sec['region_name'] for sec in sections])}", PREHEADER_MAX_LEN) if winter_break else build_combined_email_preheader(sections),
        newsletter=newsletter or {"configured": False},
        preview=preview,
        seasonal_link=None if edition_block else seasonal_email_link(now),
        edition=edition if edition_block else None,
        edition_block=edition_block,
        weather_line=weather_line["text"] if weather_line else None,
        snow_line=weather_line.get("snow") if weather_line else None,  # item 506
        snow_day_url=(f"{SITE_BASE_URL}{snow_day_town(reader_town)}/winter-outdoors/#snow-day-h" if weather_line and weather_line.get("snow_day") else None),  # item 606
        days_off_line=days_off_line,
        closures_line=closures_line,
        info_keys=info_box_keys({
            "closures": closures_line, "give": build_give_email_line(give or [], now), "shop_small": shop_small_email_block(build_shop_small(sections, now.astimezone(LOCAL_TZ).date()), now),
            "giving_tuesday": giving_tuesday_email_line(now), "chanukah": chanukah_email_line(now), "election": election_day_line(now, email=True), "days_off": days_off_line,
            "snow": weather_line.get("snow") if weather_line else None, "winter_reading": build_winter_reading_email_line(load_winter_reading(email_delivery_time(now).date())),
            "lights": lights_line, "new_towns": new_towns, "winter_outdoors": winter_outdoors_links, "skate": skate_line, "santa": santa_line,
        }),
        skate_line=skate_line,  # item 547
        santa_line=santa_line,  # item 654
        winter_outdoors_links=winter_outdoors_links,  # item 634
        new_programs=select_new_programs(sections, now),  # item 623
        more_url=SITE_BASE_URL + "this-weekend/?utm_source=email&utm_campaign=more",
        give_line=build_give_email_line(give or [], now),
        giving_tuesday_line=giving_tuesday_email_line(now),  # item 534
        chanukah_line=chanukah_email_line(now),  # item 587
        shop_small=shop_small_email_block(build_shop_small(sections, now.astimezone(LOCAL_TZ).date()), now),  # item 543
        on_sale=on_sale or [],
        new_towns=new_towns or [],
        text_friend_url=text_friend_url(),
        night_out=night_out,
        offer_form_url=OFFER_FORM_URL,  # item 774
        election_line=election_day_line(now, email=True),
        rain_plan=rain_plan,
    ))  # item 628


# ROADMAP.md item 296: a "Days off school" box. The district's own wording is
# kept as the reason; nothing is inferred from a date alone.
DAY_OFF_TITLE = re.compile(
    r"no school|non-?attendance|institute|half[- ]day|early (?:release|dismissal)|conferences?|"
    r"holiday|winter break|spring break|thanksgiving break|fall break|school closed|schools closed|buildings closed|staff development",
    re.IGNORECASE,
)
DAYS_OFF_WINDOW = 45
DAYS_OFF_MAX_DAYS = 6


def short_district(source_name: str) -> str:
    """"Mount Prospect School District 57 — Calendar" -> "D57"; "Wheeling CCSD
    21 — Calendar" -> "CCSD 21"; anything else keeps its name before the dash."""
    name = source_name.split(" — ")[0].strip()
    m = re.search(r"\bCCSD\s*(\d+)", name)
    if m:
        return f"CCSD {m.group(1)}"
    m = re.search(r"\bDistrict\s*(\d+)|\bSD\s*(\d+)|\bD(\d+)\b", name)
    if m:
        return "D" + next(g for g in m.groups() if g)
    return name


# ROADMAP.md item 299: what suits a school-age child who is home. Toddler and
# baby programmes and adult programmes never qualify as a "what's on" pick.
_DAYS_OFF_TOO_YOUNG = re.compile(r"\b(baby|babies|toddlers?|tots?|lapsit|infants?|preschool|pre-k|storytime|story time)\b", re.IGNORECASE)
_DAYS_OFF_ADULT = re.compile(r"\b(aarp|driver safety|medicare|tax|taxes|seniors?|retirement|adults?)\b", re.IGNORECASE)


def _days_off_idea_rank(event: dict) -> tuple | None:
    """None when an event does not suit a school-age child; otherwise a sort
    key: elementary/teen first, then kid-friendly, then all-ages."""
    title = event.get("title") or ""
    tags = set(event.get("tags") or [])
    if "toddler" in tags or _DAYS_OFF_TOO_YOUNG.search(title) or _DAYS_OFF_ADULT.search(title) or family_relevance(event) < 0:
        return None
    tier = 0 if tags & {"elementary", "teen"} else 1 if "kid_friendly" in tags else 2
    return (tier, -family_relevance(event), event.get("date_iso") or "")


def _next_school_day(day: date) -> date:
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


# ROADMAP.md item 259: a per-town winter-break page, live Nov 1 - Jan 4, listing
# feed events from Dec 21 to Jan 3 that look like camps or school-break programmes.
WINTER_BREAK_TITLE = re.compile(
    r"\b(camps?|winter break|no school|school'?s out|schools out|day off|break (?:camp|day|program))\b", re.IGNORECASE
)


def winter_outdoors_heading(town: str, rinks: bool, today: date) -> str:
    """Item 609: "Sledding hills and outdoor ice rinks in <town>, 2026–27"."""
    first = today.year if today.month >= 7 else today.year - 1
    what = "Sledding hills and outdoor ice rinks" if rinks else "Sledding hills"
    return f"{what} in {town}, {first}\u2013{str(first + 1)[-2:]}"


def winter_outdoors_season(now: datetime) -> bool:
    """ROADMAP.md item 311: the Winter outdoors page is live Dec 1 - Feb 28/29."""
    today = now.astimezone(LOCAL_TZ).date()
    return today.month in (12, 1, 2)


_WINTER_STATUS = re.compile(r"\b(?:ice\s+)?rinks?\b.{0,40}\b(?:open|closed|close)\b|\b(?:open|closed)\b.{0,40}\brinks?\b|\bsled(?:ding)?\s+hills?\b|\bsledding\b", re.IGNORECASE)


def prepare_winter_outdoors(region_cfg: dict, blocks: list[dict], today: date, live_status: list[dict] | None = None) -> dict | None:
    """ROADMAP.md items 311/546/606: a town's sled hills and rinks from its park
    district's own page (`winter_outdoors:` in the region config, with
    `confirmed_via`), live updates from its feeds and Rainout Line, and its
    snow-day parking rule. None for a town without configured data."""
    cfg = region_cfg.get("winter_outdoors") or {}
    source = safe_http_url(cfg.get("source_url"))
    if not (source and str(cfg.get("confirmed_via") or "").strip() and (cfg.get("sled_hills") or cfg.get("rinks"))):
        return None

    def cards(entries: list, tags: list[str]) -> list[dict]:
        out = []
        for e in entries or []:
            url = safe_http_url(e.get("url")) or source
            if not e.get("name") or is_roundup_url(url):
                continue
            where = str(e.get("where") or "").strip()
            where = where if not where or where.endswith(".") else where + "."  # item 609: no ".."
            status = f"Status: {e['status']}." if e.get("status") else "Status: none posted today."  # item 609: per facility
            detail = " ".join(x for x in (where, str(e.get("note") or "").strip(), status) if x).strip()
            out.append({"title": str(e["name"]), "detail": detail, "url": url, "tags": tags, "tag_badges": [], "attendable": True, "winter_status": e.get("status")})
        return out

    updates = []
    for b in blocks:
        for e in b.get("events") or []:
            day = _event_day(e)
            if day is None or not (today - timedelta(days=7) <= day <= today + timedelta(days=7)) or not _WINTER_STATUS.search(e.get("title") or ""):
                continue
            updates.append({"text": f"Update from {e.get('source') or 'the park district'}, {day.strftime('%a %b')} {day.day}: {display_title(e['title'])}", "url": e.get("url")})
    snow = cfg.get("snow_day") or {}
    parking = None
    if snow.get("parking") and str(snow.get("parking_confirmed_via") or "").strip() and safe_http_url(snow.get("parking_url")):
        parking = {"text": str(snow["parking"]).strip(), "url": safe_http_url(snow["parking_url"])}
    elif safe_http_url(snow.get("parking_url")):
        parking = {"text": None, "url": safe_http_url(snow["parking_url"])}
    phone = re.sub(r"[^0-9]", "", str(cfg.get("status_phone") or ""))
    return {"source_url": source, "status_url": safe_http_url(cfg.get("status_url")) or source, "season_note": str(cfg.get("season_note") or "").strip(),
            "status_name": str(cfg.get("status_name") or "the park district").strip(), "status_phone": str(cfg.get("status_phone") or "").strip() if len(phone) == 10 else "",
            "status_tel": f"tel:+1{phone}" if len(phone) == 10 else "",
            "sled_hills": cards(cfg.get("sled_hills"), ["outdoor", "free"]), "rinks": cards(cfg.get("rinks"), ["outdoor", "free"]),
            "updates": updates[:3], "live_status": live_status or [], "parking": parking}


def winter_break_season(now: datetime) -> bool:
    today = now.astimezone(LOCAL_TZ).date()
    return today.month in (11, 12) or (today.month == 1 and today.day <= 3)  # item 720: off-season from Jan 4


def january_season(now: datetime) -> bool:
    """ROADMAP.md item 754: the "January with kids" page is live Dec 26 - Jan 31."""
    today = now.astimezone(LOCAL_TZ).date()
    return (today.month == 12 and today.day >= 26) or today.month == 1


JANUARY_THIN_EVENTS = 5  # item 780


def january_events(blocks: list[dict], year: int, limit: int = 40) -> list[dict]:
    """Item 754: a town's January family events, picked as the email picks
    them (`is_family_pick`), soonest first; runs and notices left out."""
    out = []
    for b in blocks:
        if "school" in (b.get("section") or "").lower():
            continue
        for e in b.get("events") or []:
            try:
                day = datetime.fromisoformat(e.get("date_iso") or "").date()
            except ValueError:
                continue
            if e.get("run_end"):  # item 756: a run that overlaps January, listed once with its span
                try:
                    end = date.fromisoformat(str(e["run_end"])[:10])
                except ValueError:
                    continue
                if day <= date(year, 1, 31) and end >= date(year, 1, 1) and e.get("attendable", True) and is_family_pick(e) \
                        and not any(o.get("title") == e.get("title") and o.get("run_end") for o in out):
                    span = f"{day.strftime('%b')} {day.day} \u2013 {end.strftime('%b')} {end.day}"
                    out.append(dict(e, date=span, run_label=span))
                continue
            if day.year == year and day.month == 1 and e.get("attendable", True) and is_family_pick(e):
                out.append(dict(e))
    out.sort(key=lambda e: e.get("date_iso") or "")
    # Item 757: a series (same title, same venue) is one card listing its January dates.
    grouped, order = {}, []
    for e in out:
        if e.get("run_end"):
            order.append(e)
            continue
        key = (re.sub(r"\s+", " ", (e.get("title") or "").strip().lower()), str(e.get("venue") or "").strip().lower())
        if key in grouped:
            grouped[key].append(e)
        else:
            grouped[key] = [e]
            order.append(e)
    result = []
    for e in order:
        if e.get("run_end"):
            result.append(e)
            continue
        key = (re.sub(r"\s+", " ", (e.get("title") or "").strip().lower()), str(e.get("venue") or "").strip().lower())
        dates = grouped[key]
        if len(dates) > 1:
            days = []
            for d in dates:
                dt = datetime.fromisoformat(d["date_iso"])
                days.append(f"{dt.strftime('%a %b')} {dt.day}")
            e = dict(e, recurrence_note=f"\U0001F501 {len(dates)} dates in January: {', '.join(dict.fromkeys(days))}")
        result.append(e)
    return result[:limit]


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def school_holiday_name(day: date, title: str = "") -> str | None:
    """Item 759: MLK Day (third Monday of January), Presidents' Day (third
    Monday of February), by date or by the title naming it."""
    t = title.lower()
    if day == _nth_weekday(day.year, 1, 0, 3) or "martin luther king" in t or re.search(r"\bmlk\b", t):
        return "MLK Day"
    if day == _nth_weekday(day.year, 2, 0, 3) or "presidents" in t or "president's" in t:
        return "Presidents' Day"
    return None


def no_school_text(day: date, reasons: list[dict]) -> str:
    """ROADMAP.md item 759: "Mon Jan 18, MLK Day: no school (D57, D15, D211)",
    or "Mon Jan 4: no school (institute day, D57)". A district's raw title
    ("Non Attendance/Buildings Closed") is never shown."""
    when = f"{day.strftime('%a %b')} {day.day}"
    districts = list(dict.fromkeys(r["district"] for r in reasons if r.get("district")))
    titles = " ".join(r.get("reason") or "" for r in reasons)
    holiday = school_holiday_name(day, titles)
    kind = None if holiday else ("institute day" if re.search(r"institute", titles, re.IGNORECASE)
                                  else "conferences" if re.search(r"conference", titles, re.IGNORECASE) else None)
    inside = ", ".join(([kind] if kind else []) + districts)
    return f"{when}{', ' + holiday if holiday else ''}: no school" + (f" ({inside})" if inside else "")


def january_answer_box(blocks: list[dict], region_cfg: dict, now: datetime, year: int) -> list[dict]:
    """ROADMAP.md item 756: the January page's at-a-glance lines: each no-school
    day from the districts' own feeds and `days_off:` ("Mon Jan 18, MLK Day:
    D57, CCSD 15"), then the town's winter outdoors links."""
    lines = []
    region = region_cfg["region"]
    rows = build_days_off(blocks, date(year, 1, 1), window=30, ideas_per_day=0, official=region_cfg.get("days_off"))
    for row in rows:
        if row["date"].month != 1 or row["date"].year != year:
            continue
        lines.append({"label": "No school", "text": no_school_text(row["date"], row.get("reasons") or []),
                      "url": SITE_BASE_URL + region["id"] + "/#days-off"})
    for link in winter_open_links(region["name"], now):
        lines.append({"label": "Outdoors", "text": link["text"], "url": link["url"]})
    return lines


def render_january_off_season(region: dict, region_id: str) -> str:
    """Item 754: from Feb 1 the January URL stays, honestly off-season,
    noindex and out of the sitemap, like 720's winter-break page."""
    name = escape(region["name"])
    canonical = f"{SITE_BASE_URL}{region_id}/january/"
    weekend = f"{SITE_BASE_URL}{region_id}/this-weekend/"
    join = f"{SITE_BASE_URL}join/?utm_source=site&utm_campaign=january-offseason"
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>January with kids in {name} | Within Ten</title>"
        '<meta name="robots" content="noindex, follow">'
        f'<link rel="canonical" href="{canonical}">'
        "<style>body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:640px;margin:0 auto;padding:32px 16px;"
        "line-height:1.55;color:#1f1d1a;background:#fbfaf8}a{color:#b4471b}@media (prefers-color-scheme:dark){body{background:#181715;color:#ece8e2}a{color:#f08a5d}}</style>"
        f"</head><body><h1>January with kids in {name}</h1>"
        "<p>January's guide returns Dec 26.</p>"
        f'<p><a href="{weekend}">What\'s on in {name} this weekend &rarr;</a></p>'
        f'<p><a href="{join}">Get the free weekly email</a>: one email on Thursdays with the weekend in our towns.</p>'
        "</body></html>\n"
    )


def render_winter_break_off_season(region: dict, region_id: str, today: date) -> str:
    """ROADMAP.md item 720: from Jan 4 to Oct 31 the winter-break URL stays
    (links and bookmarks keep working) but says plainly that the guide is
    over: noindex, out of the sitemap, the same canonical URL, no dated year
    in the title. Links to the town's weekend page and the signup."""
    season = f"{today.year - 1}\u2013{str(today.year)[2:]}" if today.month <= 10 else f"{today.year}\u2013{str(today.year + 1)[2:]}"
    name = escape(region["name"])
    canonical = f"{SITE_BASE_URL}{region_id}/winter-break/"
    weekend = f"{SITE_BASE_URL}{region_id}/this-weekend/"
    join = f"{SITE_BASE_URL}join/?utm_source=site&utm_campaign=winterbreak-offseason"
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Winter break in {name} | Within Ten</title>"
        '<meta name="robots" content="noindex, follow">'
        f'<link rel="canonical" href="{canonical}">'
        "<style>body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:640px;margin:0 auto;padding:32px 16px;"
        "line-height:1.55;color:#1f1d1a;background:#fbfaf8}a{color:#b4471b}@media (prefers-color-scheme:dark){body{background:#181715;color:#ece8e2}a{color:#f08a5d}}</style>"
        f"</head><body><h1>Winter break in {name}</h1>"
        f"<p>Winter break {season} is over. The next guide goes up Nov 1.</p>"
        f'<p><a href="{weekend}">What\'s on in {name} this weekend &rarr;</a></p>'
        f'<p><a href="{join}">Get the free weekly email</a>: one email on Thursdays with the weekend in our towns.</p>'
        "</body></html>\n"
    )


def share_note_in_break(today: date) -> bool:
    """Item 719: Dec 19 - Jan 3, when parents look for winter-break ideas."""
    return (today.month == 12 and today.day >= 19) or (today.month == 1 and today.day <= 3)


def winter_break_window(now: datetime) -> tuple[date, date]:
    """Dec 21 through Jan 3 of the season now open (the year before in
    January), so the same dates are used from November through Jan 4."""
    today = now.astimezone(LOCAL_TZ).date()
    year = today.year if today.month >= 11 else today.year - 1
    return date(year, 12, 21), date(year + 1, 1, 3)


def select_winter_break_events(blocks: list[dict], now: datetime, limit: int = 40) -> list[dict]:
    start, end = winter_break_window(now)
    picked = []
    for block in blocks:
        for e in block.get("events", []):
            if not (e.get("title") and e.get("url") and e.get("date_iso")):
                continue
            try:
                day = datetime.fromisoformat(e["date_iso"]).date()
            except ValueError:
                continue
            if start <= day <= end and WINTER_BREAK_TITLE.search(e["title"]):
                picked.append(dict(e))
    picked.sort(key=lambda e: e["date_iso"])
    return picked[:limit]


WINTER_BREAK_PER_DAY = 8


def winter_break_day_sections(blocks: list[dict], days: list[date], exclude: list[dict] | None = None) -> list[dict]:
    """ROADMAP.md item 671: the town's family events on each remaining day of
    the break, one section per day ("Mon Dec 21"), camps (listed above them)
    left out. Kid- or family-tagged or family-relevant, attendable, in person,
    not sold out or cancelled."""
    wanted = set(days)
    skip = {((e.get("title") or "").strip().lower(), e.get("date_iso")) for e in exclude or []}
    by_day: dict[date, list[dict]] = {}
    seen = set()
    for block in blocks:
        for e in block.get("events", []):
            day = _event_day(e)
            key = ((e.get("title") or "").strip().lower(), e.get("date_iso"))
            if day not in wanted or key in skip or key in seen or not e.get("url"):
                continue
            if (not e.get("attendable", True) or e.get("online") or e.get("event_status") or is_sold_out(e)
                    or e.get("registration_notice") or e.get("date_conflict")):
                continue
            if not ("kid_friendly" in (e.get("tags") or []) or family_relevance(e) > 0):
                continue
            seen.add(key)
            by_day.setdefault(day, []).append(dict(e))
    out = []
    for day in sorted(by_day):
        events = sorted(by_day[day], key=lambda e: (-family_relevance(e), e.get("date_iso") or ""))[:WINTER_BREAK_PER_DAY]
        events.sort(key=lambda e: e.get("date_iso") or "")
        out.append({"section": f"{day.strftime('%a %b')} {day.day}", "events": events})
    return out


def winter_break_answer_box(town: str, region_id: str, nye: list[dict], outside: list[dict], has_outdoors: bool,
                            camps: list[dict], catalogues: list[dict], today: date) -> list[dict]:
    """Item 671: quick lines above the days: sledding and rinks, Noon Year's
    (the same entries as /new-years-eve/), Santa just outside through Dec 24,
    and camps."""
    lines = []
    if has_outdoors:
        owner = f"{town}'" if town.endswith("s") else f"{town}'s"
        lines.append({"label": "Sledding and rinks", "text": f"{owner} sled hills and outdoor rinks", "url": f"{SITE_BASE_URL}{region_id}/winter-outdoors/"})
    if nye:
        first = nye[0]
        when = _event_day(first)
        label = f"{display_title(first['title'])}, {when.strftime('%a %b')} {when.day}" if when else display_title(first["title"])
        more = f" (+{len(nye) - 1} more)" if len(nye) > 1 else ""
        lines.append({"label": "New Year's Eve", "text": label + more, "url": SITE_BASE_URL + "new-years-eve/"})
    santa = [o for o in outside if SANTA_TITLE.search(o.get("title") or "") and (o.get("until") or o["date"]) >= today]
    if santa:
        o = santa[0]
        end = o.get("until") or o["date"]
        lines.append({"label": "Santa", "text": f"{o.get('short_name') or o['town']}, through {end.strftime('%a %b')} {end.day}", "url": SITE_BASE_URL + "santa/"})
    if camps:
        lines.append({"label": "Camps", "text": f"{len(camps)} listed below", "url": None})
    elif catalogues:
        lines.append({"label": "Camps", "text": f"{catalogues[0].get('title') or 'Camp catalogue'}", "url": catalogues[0].get("url")})
    return lines


def winter_break_catalogues(evergreen: list[dict]) -> list[dict]:
    """Evergreen entries a region already carries that mention camps (park
    district camp catalogues), shown even when no dated camp is in the feeds."""
    return [e for e in evergreen if re.search(r"\bcamps?\b", f"{e.get('title', '')} {e.get('detail', '')}", re.IGNORECASE)]


def winter_break_camp_links(region_cfg: dict, catalogues: list[dict]) -> list[dict]:
    """ROADMAP.md item 438: "Park district camps: <agency> ->" links. Explicit
    `camp_catalogues: [{name, url}]` in the region YAML win (each filled only
    from the agency's own camp or registration page); otherwise the evergreen
    camp entries the region already carries, named by their agency."""
    explicit = region_cfg.get("camp_catalogues")
    rows = [(str(c.get("name") or "").strip(), str(c.get("url") or "").strip()) for c in explicit] if isinstance(explicit, list) else []
    if not rows:
        for e in catalogues:
            title = str(e.get("title") or "")
            rows.append((title.split(" \u2014 ")[-1].strip() if " \u2014 " in title else title.strip(), str(e.get("url") or "").strip()))
    links, seen = [], set()
    for name, url in rows:
        if name and safe_http_url(url) and url not in seen:
            seen.add(url)
            links.append({"name": name, "url": url})
    return links


def build_days_off_sponsor(sponsors_cfg: dict, region_id: str, local_today: date, key: str = "days_off_sponsor") -> dict | None:
    """The paid slot under a region's "Days off school" box (ROADMAP.md item
    297): `days_off_sponsor:` in config/sponsors.yaml under the region, with
    `title`, `url`, an optional `detail`, and an optional `until` (the last day
    it runs; without one it never shows). Labelled as paid and rendered below
    the free listings, never in place of them."""
    entry = sponsors_cfg.get("regions", {}).get(region_id, {}).get(key)
    if not isinstance(entry, dict) or not str(entry.get("title") or "").strip() or not str(entry.get("url") or "").strip():
        return None
    until = _parse_promo_day(entry.get("until"))
    if until is None or until < local_today:
        return None
    return {"title": str(entry["title"]).strip(), "url": str(entry["url"]).strip(), "detail": str(entry.get("detail") or "").strip()}


def build_welcome_sponsor(sponsors_cfg: dict, region_id: str, town: str, local_today: date) -> dict | None:
    """ROADMAP.md item 601: the Welcome sponsor on a town's New to Town guide,
    `welcome_sponsor:` under the region in config/sponsors.yaml (one entry, or
    a list): `business`, `url`, optional `line`, `starts`, `ends` (the last day;
    without one it never shows). Shown only within its dates, labelled
    "Welcome to <town>, from <business>". Two running for one town at once is
    a config mistake and stops the build."""
    raw = sponsors_cfg.get("regions", {}).get(region_id, {}).get("welcome_sponsor")
    entries = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    live = []
    for e in entries:
        if not isinstance(e, dict) or not str(e.get("business") or "").strip() or not safe_http_url(e.get("url")):
            continue
        starts, ends = _parse_promo_day(e.get("starts")), _parse_promo_day(e.get("ends"))
        if ends is None or ends < local_today or (starts and starts > local_today):
            continue
        live.append(e)
    if len(live) > 1:
        raise ValueError(f"config/sponsors.yaml: {len(live)} welcome_sponsor entries run at once for {region_id}; one per town.")
    if not live:
        return None
    e = live[0]
    business = str(e["business"]).strip()
    return {"title": business, "url": safe_http_url(e["url"]), "detail": str(e.get("line") or "").strip(),
            "welcome_label": f"Welcome to {town}, from {business}", "is_active_sponsor": False}


ELECTION_DAY_URL = "https://www.cookcountyclerkil.gov/"


def election_day_line(now: datetime, *, email: bool = False) -> dict | None:
    """One neutral Election Day line (ROADMAP.md item 298): the date and a link
    to the Cook County Clerk's official site, nothing else - no candidates,
    measures or opinions. Pages show it on Nov 2-3; the email also carries it
    for the issue sent the week before (Oct 27 on). First Tuesday after the
    first Monday in November."""
    today = now.astimezone(LOCAL_TZ).date()
    nov1 = date(today.year, 11, 1)
    first_monday = nov1 + timedelta(days=(0 - nov1.weekday()) % 7)
    election = first_monday + timedelta(days=1)
    start = election - timedelta(days=(7 if email else 1))
    if not (start <= today <= election):
        return None
    return {"text": f"🗳️ Election Day is {election.strftime('%a %b')} {election.day}. Find your polling place and early voting", "url": ELECTION_DAY_URL}


def build_days_off(
    blocks: list[dict], local_today: date, window: int = DAYS_OFF_WINDOW, ideas_per_day: int = 3, official: list[dict] | None = None
) -> list[dict]:
    """School days off in the next `window` days from the region's "School ..."
    sections, with each district's own wording as the reason. Consecutive
    school days off for the same districts are one row (item 299), and each
    row gets up to `ideas_per_day` timed daytime (before 5 p.m.) events from
    the other sections across its dates that suit a school-age child, best
    first. [] when no district lists a day off."""
    end = local_today + timedelta(days=window)
    days: dict[date, list[dict]] = {}
    for block in blocks:
        if "school" not in (block.get("section") or "").lower():
            continue
        for e in list(block.get("events", [])) + list(block.get("days_off_events") or []):  # item 488
            if not (e.get("title") and e.get("date_iso") and DAY_OFF_TITLE.search(e["title"])):
                continue
            try:
                day = datetime.fromisoformat(e["date_iso"]).date()
            except ValueError:
                continue
            if not (local_today <= day <= end):
                continue
            reason = {"district": short_district(e.get("source") or ""), "reason": e["title"].strip()}
            if reason not in days.setdefault(day, []):
                days[day].append(reason)
    # ROADMAP.md item 300: a district's official board-approved calendar, entered
    # by hand in the region config where no live feed works. Merged with the
    # feed entries and de-duplicated by date and district.
    for entry in official or []:
        day = _parse_promo_day(entry.get("date"))
        if not (day and entry.get("district") and entry.get("reason") and local_today <= day <= end):
            continue
        reason = {"district": str(entry["district"]).strip(), "reason": str(entry["reason"]).strip()}
        existing = days.setdefault(day, [])
        if not any(r["district"] == reason["district"] for r in existing):
            existing.append(reason)
    rows: list[dict] = []
    for day in sorted(days):
        districts = {r["district"] for r in days[day]}
        last = rows[-1] if rows else None
        if last and last["_districts"] == districts and _next_school_day(last["end"]) == day:
            last["end"] = day
            last["reasons"] += [r for r in days[day] if r["reason"] not in {x["reason"] for x in last["reasons"] if x["district"] == r["district"]}]
        else:
            rows.append({"date": day, "end": day, "reasons": list(days[day]), "_districts": districts})
    rows = rows[:DAYS_OFF_MAX_DAYS]
    for row in rows:
        start, finish = row["date"], row["end"]
        row["label"] = start.strftime("%a %b ") + str(start.day)
        if finish != start:
            row["label"] += " – " + finish.strftime("%a %b ") + str(finish.day)
        row.pop("_districts")
        pool = []
        for block in blocks:
            if "school" in (block.get("section") or "").lower():
                continue
            for e in block.get("events", []):
                if not (e.get("title") and e.get("url") and e.get("date_iso")) or e.get("attendable") is False:
                    continue
                try:
                    begin = datetime.fromisoformat(e["date_iso"])
                except ValueError:
                    continue
                rank = _days_off_idea_rank(e)
                if rank and start <= begin.date() <= finish and (begin.hour, begin.minute) != (0, 0) and begin.hour < 17:
                    pool.append((rank, e))
        pool.sort(key=lambda p: p[0])
        multi = finish != start
        row["ideas"] = [
            {
                "title": e["title"],
                "url": e["url"],
                "clock": (datetime.fromisoformat(e["date_iso"]).strftime("%a ") if multi else "") + (event_time_label(e["date_iso"]) or ""),
            }
            for _rank, e in pool[:ideas_per_day]
        ]
    return rows


# ROADMAP.md item 307: around Thanksgiving, Christmas and New Year, one compact
# "Closed / changed this week" box built only from what the town's own feeds say.
CLOSURE_TITLE = re.compile(
    r"\b(closed|closes? early|early close|closing early|delayed?|delays?|no (?:refuse|trash|garbage|recycling|yard waste) (?:collection|pick-?up)|"
    r"holiday (?:hours|schedule)|reduced hours)\b",
    re.IGNORECASE,
)
CLOSURE_MAX_ITEMS = 4


def closure_window(day: date) -> tuple[date, date] | None:
    """The holiday window `day` is in, as (first, last): Thanksgiving week
    (Nov 23-29), Christmas (Dec 21-27) or New Year (Dec 28 - Jan 3)."""
    for (m1, d1), (m2, d2) in (((11, 23), (11, 29)), ((12, 21), (12, 27)), ((12, 28), (1, 3))):
        start_year = day.year if (day.month, day.day) >= (m1, d1) else day.year - 1
        start = date(start_year, m1, d1)
        end = date(start_year + (1 if m2 < m1 else 0), m2, d2)
        if start <= day <= end:
            return start, end
    return None


# ROADMAP.md item 444: closures are never events, in any week. `closed` and
# `closure` match as whole words, and only when the title has no event-type word
# ("Closed Captioned Movie", "Closing Ceremony" stay).
CLOSURE_REMOVE_TITLE = re.compile(
    r"\b(closed|closures?|closes? early|early close|closing early|no (?:refuse|trash|garbage|recycling|yard waste) (?:collection|pick-?up)|holiday (?:hours|schedule))\b",
    re.IGNORECASE,
)
CLOSURE_EVENT_WORDS = re.compile(
    r"\b(ceremony|party|class(?:es)?|workshop|concert|movies?|captioned|show|sale|story ?time|club|festival|fair|camp|lesson|performance)\b",
    re.IGNORECASE,
)


def is_closure_title(title: str) -> bool:
    # Short titles only: a news blob that mentions a closure somewhere in its body is news, not a closure notice.
    return len(title or "") <= 100 and bool(CLOSURE_REMOVE_TITLE.search(title or "")) and not CLOSURE_EVENT_WORDS.search(title or "")


# ROADMAP.md item 485: times that can't be right, and school-admin calendar entries.
EVENING_TITLE = re.compile(r"\b(?:night|evening|bash|party|dance|concert|movie|prom|gala)\b", re.IGNORECASE)
SCHOOL_ADMIN_TITLE = re.compile(
    r"\b(?:end of (?:the )?(?:first |second |third |fourth |1st |2nd |3rd |4th )?(?:trimester|quarter|semester|grading period)|"
    r"grading period|report cards?|progress reports?|board (?:of education )?meeting|board of education|"
    r"board members? (?:appreciation )?day|(?:\w+ )?appreciation (?:day|week))\b",
    re.IGNORECASE,
)
# Item 488: a staff day is no school for children, so it stays in the days-off
# box, but it is not a thing to do and leaves the event lists.
SCHOOL_STAFF_DAY = re.compile(r"\b(?:institute day|staff development|teacher institute|professional development day)\b", re.IGNORECASE)
NO_SCHOOL_TEXT = re.compile(r"\bno school\b|\bnon[- ]attendance\b|\bschool closed\b|\bno classes\b", re.IGNORECASE)


def is_time_suspect(event: dict) -> bool:
    """An evening-type title with a start before 9 AM (a feed's AM/PM slip, like
    "Teen Night" at 07:00 with an end at 21:30)."""
    try:
        start = datetime.fromisoformat(event.get("date_iso") or "")
    except ValueError:
        return False
    return time(0, 0) < start.time() < time(9, 0) and bool(EVENING_TITLE.search(event.get("title") or ""))


def clear_suspect_times(blocks: list[dict]) -> int:
    """Item 485: never publish a time we believe is wrong, and never guess the
    PM. A suspect event keeps its date and loses its time (it shows the date
    alone and becomes an all-day calendar entry); each one is logged with its
    source and the raw value so the publisher's listing can be checked."""
    cleared = 0
    for block in blocks:
        for e in block.get("events", []):
            if is_time_suspect(e):
                logger.warning("time_suspect: %r from %s starts at %s; published without a time", e.get("title"), e.get("source") or block.get("section"), e["date_iso"])
                e["date_iso"] = e["date_iso"][:10] + "T00:00:00"
                e["time_suspect"] = True
                e.pop("end_iso", None)
                e["ics_href"] = build_ics_data_uri(e)
                e["google_calendar_url"] = build_google_calendar_url(e, event_location_text(e))
                cleared += 1
    return cleared


# ROADMAP.md item 525: on a school calendar, only what a family can attend.
SCHOOL_KEEP_TITLE = re.compile(
    r"\b(?:concerts?|plays?|musicals?|performances?|fairs?|carnival|open house|family (?:night|fun night|event)|art shows?|"
    r"sales?|festivals?|games?|recitals?|showcase|choir|band|orchestra|dance|science night|math night|literacy night|"
    r"movie night|bingo|fun run|walk-?a-?thon|parade|spirit night|book fair|talent show|winter wonderland|"
    r"screenings?|information session|info(?:rmation)? night|parent night|registration)\b",
    re.IGNORECASE,
)


def drop_school_admin(blocks: list[dict]) -> list[dict]:
    """Item 485: school-calendar entries like "End of First Trimester" or
    "Board Meeting" are not things to do; they leave every list unless they
    say there is no school (then the days-off box still needs them)."""
    out = []
    for block in blocks:
        keep, staff = [], []
        for e in block.get("events", []):
            text = f"{e.get('title') or ''} {e.get('detail') or ''}"
            title = e.get("title") or ""
            if SCHOOL_STAFF_DAY.search(title):
                staff.append(e)
                continue
            if "school" in (block.get("section") or "").lower():  # item 525: an allowlist, not a blocklist
                if DAY_OFF_TITLE.search(title) or NO_SCHOOL_TEXT.search(text):
                    staff.append(e)  # the days-off box still reads it
                    continue
                if not SCHOOL_KEEP_TITLE.search(title):
                    logger.info("School-calendar entry left out (not something a family attends): %r (%s)", title, block.get("section"))
                    continue
            if SCHOOL_ADMIN_TITLE.search(e.get("title") or "") and not NO_SCHOOL_TEXT.search(text):
                logger.info("School-admin entry left out of the lists: %r (%s)", e.get("title"), block.get("section"))
                continue
            keep.append(e)
        if len(keep) == len(block.get("events", [])):
            out.append(block)
        else:
            out.append(dict(block, events=keep, days_off_events=list(block.get("days_off_events") or []) + staff))
    return out


_ALL_DAY_CLOSED = re.compile(r"\bclosed\b", re.IGNORECASE)
_PART_DAY = re.compile(r"\d|\bearly\b|\buntil\b|\bat\b|\bfrom\b|\bafter\b|\bnoon\b", re.IGNORECASE)


def drop_closed_day_events(blocks: list[dict], closures: list[dict]) -> list[dict]:
    """ROADMAP.md item 565: an event from a source on a day that the same
    source says it is closed all day ("Library Closed", not "closes at 5
    p.m.") is dropped and logged: a feed's leftover or test entry."""
    closed = set()
    for c in closures:
        title = c.get("title") or ""
        if _ALL_DAY_CLOSED.search(title) and not _PART_DAY.search(title) and c.get("source"):
            day = _event_day(c)
            if day:
                closed.add((c["source"], day))
    if not closed:
        return blocks
    out = []
    for block in blocks:
        keep = []
        for e in block.get("events", []):
            if (e.get("source"), _event_day(e)) in closed:
                logger.info("Dropped %r: %s is closed all day on %s", e.get("title"), e.get("source"), _event_day(e))
                continue
            keep.append(e)
        out.append(dict(block, events=keep) if len(keep) != len(block.get("events", [])) else block)
    return out


_BARE_HOLIDAY = re.compile(
    r"^\s*(?:happy new year!?|merry christmas!?|happy thanksgiving!?|happy holidays!?|christmas(?: eve| day)?|new year['\u2019]?s(?: eve| day)?|thanksgiving(?: day)?|memorial day|labor day|"
    r"independence day|fourth of july|july 4(?:th)?|veterans day|presidents['\u2019]? day|juneteenth|good friday|easter|"
    r"(?:dr\.? )?martin luther king,? jr\.? day|mlk day)(?:\s*\((?:observed|holiday)\))?\s*[.!]?\s*$",
    re.IGNORECASE,
)


def is_holiday_marker(event: dict) -> bool:
    """ROADMAP.md item 708: "Christmas Eve", untimed, from a library or park
    district calendar, is the venue marking the day (it closes or changes
    hours), not something to go to. Timed or described events with a holiday
    name ("Noon Year's Eve Party", "Christmas Eve Candlelight Service") are not."""
    if not _BARE_HOLIDAY.match(event.get("title") or ""):
        return False
    iso = event.get("date_iso") or ""
    if len(iso) > 10 and not iso[10:].startswith("T00:00") and (event.get("detail") or "").strip():
        return False  # item 714: a timed marker counts only with no description
    source = (event.get("source") or "").lower()
    return any(k in source for k in ("library", "park district", "village of", "city of"))  # item 763: village and city too


def marker_time(iso: str | None) -> str:
    """Item 714: "5 PM" / "4:30 PM" from a timed holiday marker; "" when untimed."""
    try:
        t = datetime.fromisoformat(iso or "").time()
    except ValueError:
        return ""
    if t == time(0, 0):
        return ""
    h = t.hour % 12 or 12
    return f"{h}{':%02d' % t.minute if t.minute else ''} {'AM' if t.hour < 12 else 'PM'}"


_SERVICE_HOURS = re.compile(
    r"^\s*(?:curbside pick-?up|drive-?up\b|notary\b|passport\b|referral services?\b|tech help appointments?|book drop\b)|"
    r"\bdrop-?in hours\b",
    re.IGNORECASE,
)
_SERVICE_ACTIVITY = re.compile(r"\b(?:craft|lego|art|story|storytime|game|games|play|music|movie|science|stem|build|bingo|yoga|class|workshop)\b", re.IGNORECASE)


_TAKE_HOME = re.compile(r"\bsubscription bag\b|\bgrab (?:&|and|n) go\b|^\s*take (?:&|and|n) make\b|\btake[- ]home kit\b|\bbook bundle\b|"
                        r"-to-go\b|\bto[- ]go kits?\b|\bkits\s*$", re.IGNORECASE)  # items 763, 767


def is_service_hours(title: str | None) -> bool:
    """ROADMAP.md item 729: "Curbside Pickup" (x15), "Referral Services Drop-In
    Hours-Rand Rd": a venue's service hours, not an event. A programme with an
    activity ("School's Out Drop-in Craft", "Drop-in LEGO") is not."""
    t = title or ""
    if _TAKE_HOME.search(t):  # item 763: a pickup kit is a service whatever its activity word
        return True
    return bool(_SERVICE_HOURS.search(t)) and not _SERVICE_ACTIVITY.search(t)


def split_closures(blocks: list[dict]) -> tuple[list[dict], list[dict]]:
    """Take closure notices out of every block (item 444) so they never reach the
    sections, picks, events.json, Event markup, feeds or /e/ pages. School-district
    blocks are left alone (their no-school days feed the days-off box). Returns the
    cleaned blocks and the removed events, each with its section for the log."""
    kept_blocks, removed = [], []
    for block in blocks:
        if "school" in (block.get("section") or "").lower():
            kept_blocks.append(block)
            continue
        keep = []
        for e in block.get("events", []):
            if is_service_hours(e.get("title")):  # item 729: listed nowhere
                note_exclusion("service_hours", e.get("title"), "", e.get("source") or "", e.get("date_iso") or "")
                continue
            if is_holiday_marker(e) and re.search(r"\b(?:village of|city of)\b", e.get("source") or "", re.IGNORECASE):
                # Item 763: a village or city greeting ("Happy New Year") is its closure notice when
                # its text says closed ("Palatine village offices: closed Fri"); otherwise it's dropped.
                if re.search(r"\bclosed\b", f"{e.get('title') or ''} {e.get('detail') or ''}", re.IGNORECASE):
                    removed.append(dict(e, _section=block.get("section") or "", title="Offices Closed"))
                else:
                    logger.info("Greeting dropped: %r (%s)", e.get("title"), e.get("source"))
                continue
            if is_holiday_marker(e):  # item 708
                removed.append(dict(e, _section=block.get("section") or "", holiday_marker=True))
                logger.info("Holiday marker moved to closures: %r (%s)", e.get("title"), e.get("source"))
            elif is_closure_title(e.get("title") or ""):
                removed.append(dict(e, _section=block.get("section") or ""))
                logger.info("Closure moved out of the lists: %r (%s)", e.get("title"), block.get("section"))
            else:
                keep.append(e)
        kept_blocks.append(dict(block, events=keep) if len(keep) != len(block.get("events", [])) else block)
    return kept_blocks, removed


def build_closures(blocks: list[dict], local_today: date, removed: list[dict] | None = None) -> list[dict]:
    """Items whose titles say closed, closes early, delayed or no collection,
    dated inside the holiday window we are in, from non-school feeds. Only what
    a source says - nothing is inferred from the holiday. [] outside a window or
    when no source posts one."""
    window = closure_window(local_today)
    found, seen = [], set()
    # Item 444: closures moved out of the lists show whenever one is dated in the next seven days.
    for e in removed or []:
        if not (e.get("title") and e.get("url") and e.get("date_iso")):
            continue
        try:
            day = datetime.fromisoformat(e["date_iso"]).date()
        except ValueError:
            continue
        if local_today <= day <= local_today + timedelta(days=7) and (e["title"], day) not in seen:
            seen.add((e["title"], day))
            found.append({"title": e["title"].strip(), "url": e["url"], "date": day, "label": day.strftime("%a %b ") + str(day.day), "source": e.get("source") or "",
                          **({"holiday_marker": True, "marker_time": marker_time(e.get("date_iso"))} if e.get("holiday_marker") else {})})
    if not window:
        found.sort(key=lambda c: c["date"])
        return merge_closures(found)[:CLOSURE_MAX_ITEMS]
    start, end = window
    for block in blocks:
        if "school" in (block.get("section") or "").lower():
            continue
        for e in block.get("events", []):
            if not (e.get("title") and e.get("url") and e.get("date_iso") and CLOSURE_TITLE.search(e["title"])):
                continue
            try:
                day = datetime.fromisoformat(e["date_iso"]).date()
            except ValueError:
                continue
            if not (max(start, local_today) <= day <= end) or (e["title"], day) in seen:
                continue
            seen.add((e["title"], day))
            found.append({"title": e["title"].strip(), "url": e["url"], "date": day, "label": day.strftime("%a %b ") + str(day.day), "source": e.get("source") or ""})
    found.sort(key=lambda c: c["date"])
    return merge_closures(found)[:CLOSURE_MAX_ITEMS]


def _day_span(days: list[date]) -> str:
    """"Thu", "Thu–Fri" for consecutive days, else "Thu, Sat"."""
    days = sorted(set(days))
    if len(days) > 1 and all((b - a).days == 1 for a, b in zip(days, days[1:])):
        return f"{days[0].strftime('%a')}\u2013{days[-1].strftime('%a')}"
    return ", ".join(d.strftime("%a") for d in days)


def merge_closures(found: list[dict]) -> list[dict]:
    """ROADMAP.md item 557: one entry per place (the same closure title), with
    its days: two "Library Closed" items on Thu and Fri become one,
    labelled "Thu–Fri". The first item's link is kept."""
    groups: dict[str, dict] = {}
    for c in found:
        key = re.sub(r"\s+", " ", c["title"].strip().lower())
        g = groups.setdefault(key, {**c, "days": []})
        g["days"].append(c["date"])
    out = []
    for g in groups.values():
        g["date"] = min(g["days"])
        g["label"] = _day_span(g["days"]) if len(set(g["days"])) > 1 else g["label"]
        g["day_span"] = _day_span(g["days"])
        out.append(g)
    out.sort(key=lambda c: c["date"])
    return out


def text_friend_url() -> str:
    """ROADMAP.md item 455: an sms: link whose body is one line and the weekend
    page with the friend/reader UTM pair. Clients that ignore sms: do nothing."""
    body = f"What's on this weekend near us: {SITE_BASE_URL}this-weekend/?utm_source=friend&utm_campaign=reader"
    return "sms:?&body=" + quote(body, safe="")


_PLAIN_CLOSED = re.compile(r"^\s*(?:[\w']+\s+){0,2}closed\b(?!\s+(?:early|at|until|from)\b)", re.IGNORECASE)
_CLOSED_AT = re.compile(r"^\s*(?:[\w']+\s+){0,2}closed\s+(at|early|until|from)\b(.{0,40}?)\s*$", re.IGNORECASE)


def closure_agency(source: str, town: str) -> str:
    """ROADMAP.md item 612: who is closed, from the source's name: "Des Plaines
    library", "Des Plaines city offices", "Wheeling village offices", "<Name>
    Park District"; the town alone when the source says nothing more."""
    name = re.split(r"\s+[—–-]\s+", source or "")[0].strip()
    low = name.lower()
    if "library" in low:
        return f"{town} library"
    if "park district" in low:
        return name
    if low.startswith("city of"):
        return f"{town} city offices"
    if low.startswith("village of"):
        return f"{town} village offices"
    if low.startswith("city of") or " city " in f" {low} ":
        return f"{town} city offices"
    # Item 634: any other named source ("Des Plaines Theatre") names itself, never a bare town.
    return name or town


_FAMILY_VENUE_RANK = (("library", 0), ("park district", 1), ("parks", 1), ("theatre", 2), ("theater", 2), ("arts", 2), ("village offices", 4), ("city offices", 4))


def closure_venue_rank(agency: str) -> int:
    """Item 725: the venue families use first: library, park district,
    theatre or arts centre, then anything else, then village/city offices."""
    low = agency.lower()
    return next((r for k, r in _FAMILY_VENUE_RANK if k in low), 3)


def build_closures_email_line(sections: list[dict], now: datetime, per_line: int = 4) -> dict | None:
    """One email line when any town's feeds post a holiday closure this week.
    Item 717: entries merge by venue first, then each town gets one entry, in
    the issue's town order, before a second entry from any town; whatever is
    still left out ends the line as "+N more". Item 725: the same wording on
    consecutive days joins into a range ("closed Thu–Fri"), a title that only
    restates the closure ("Christmas Eve (Village Offices Closed)") reads
    "closed", and a town's first slot goes to the venue families use."""
    by_town: list[tuple[str, list[tuple[str, list[str]]]]] = []
    url = None
    for s in sections:
        venues: dict[str, dict[str, list]] = {}
        for c in s.get("closures") or []:
            agency = closure_agency(c.get("source") or "", s["region_name"])  # item 612
            early = _CLOSED_AT.match(c["title"]) if agency != s["region_name"] else None  # item 670: "Library Closed at 5 p.m."
            if c.get("holiday_marker"):  # items 708/714
                what = f"{display_title(c['title'])}{', closes ' + c['marker_time'] if c.get('marker_time') else ''} (check hours)"
            elif early:
                what = f"{'closes' if early.group(1).lower() in ('at', 'early') else 'closed'} {early.group(1).lower()}{early.group(2)}".strip()
            elif agency != s["region_name"] and (_PLAIN_CLOSED.search(c["title"]) or re.search(r"\bclosed\b", c["title"], re.IGNORECASE)):
                what = "closed"  # item 725: the title only restates the closure
            else:
                what = display_title(c["title"])[:60]
            days = venues.setdefault(agency, {}).setdefault(what, [])
            if not c.get("days") and c.get("day_span"):  # a span given without its dates
                days.append(("span", c["day_span"], c["date"]))
            for d in c.get("days") or ([] if c.get("day_span") else [c["date"]]):
                if d not in days:
                    days.append(d)
            url = url or s["region_url"] + "#closures"
        if venues:
            items = []
            for agency in sorted(venues, key=lambda a: (closure_venue_rank(a), list(venues).index(a))):
                def span(days):
                    dates = [d for d in days if not isinstance(d, tuple)]
                    given = [d[1] for d in days if isinstance(d, tuple)]
                    return ", ".join(([_day_span(dates)] if dates else []) + given)
                first = lambda days: min(d[2] if isinstance(d, tuple) else d for d in days)  # noqa: E731
                pieces = [what if "(check hours)" in what else f"{what} {span(days)}" for what, days in sorted(venues[agency].items(), key=lambda kv: first(kv[1]))]
                markers = [p[: -len(" (check hours)")] for p in pieces if p.endswith(" (check hours)")]
                if len(markers) > 1:  # "Christmas Eve, Christmas Day (check hours)"
                    pieces = [p for p in pieces if not p.endswith(" (check hours)")] + [", ".join(markers) + " (check hours)"]
                items.append((agency, pieces))
            by_town.append((s["region_name"], items))
    if not by_town:
        return None
    entries = [f"{agency}: {', '.join(pieces)}" for _, venues in by_town for agency, pieces in venues]
    ordered, rounds = [], max(len(v) for _, v in by_town)
    for r in range(rounds):  # one per town first, in town order
        for _, venues in by_town:
            if r < len(venues):
                agency, pieces = venues[r]
                ordered.append(f"{agency}: {', '.join(pieces)}")
    shown, rest = ordered[:per_line], len(entries) - min(per_line, len(ordered))
    return {"text": "🔒 " + " · ".join(shown) + (f" · +{rest} more" if rest > 0 else ""), "url": url}


# ROADMAP.md item 561: the information box, most time-critical first; four lines
# show (weather rides on top as a prefix), the rest fold into "More this week".
INFO_BOX_PRIORITY = ("closures", "santa", "give", "shop_small", "giving_tuesday", "chanukah", "election", "days_off", "snow", "winter_outdoors", "skate", "winter_reading", "lights", "new_towns")
INFO_BOX_MAX = 4


def info_box_keys(lines: dict) -> dict:
    present = [k for k in INFO_BOX_PRIORITY if lines.get(k)]
    return {"show": present[:INFO_BOX_MAX], "more": len(present) > INFO_BOX_MAX}


def build_days_off_email_line(sections: list[dict], now: datetime) -> dict | None:
    """One email line for days off school (item 296), counted from the issue's
    delivery date (item 560): days already past are dropped, days in the
    delivery's own Mon-Sun week read "this week" and the following week's
    "next week", and each district's consecutive school days merge into one
    range: "📚 No school this week: D15 Wed Nov 25 – Fri Nov 27 · D211 Wed Nov 25"."""
    ref = email_delivery_time(now).date()
    week_end = ref + timedelta(days=6 - ref.weekday())
    next_end = week_end + timedelta(days=7)
    by_district: dict[str, set] = {}
    first_url = None
    for s in sections:
        for row in s.get("days_off") or []:
            day = row["date"]
            while day <= row.get("end", row["date"]):
                if ref <= day <= next_end and day.weekday() < 5:
                    for r in row["reasons"]:
                        by_district.setdefault(r["district"], set()).add(day)
                        first_url = first_url or s["region_url"] + "#days-off"
                day += timedelta(days=1)
    if not by_district:
        return None

    def label(d: date) -> str:
        return d.strftime("%a %b ") + str(d.day)
    groups = {"this": [], "next": []}
    for district, days in by_district.items():
        run: list[date] = []
        for d in sorted(days):
            if run and _next_school_day(run[-1]) == d and (d <= week_end) == (run[0] <= week_end):
                run.append(d)
                continue
            if run:
                groups["this" if run[0] <= week_end else "next"].append((run[0], district, run[-1]))
            run = [d]
        if run:
            groups["this" if run[0] <= week_end else "next"].append((run[0], district, run[-1]))
    parts = []
    for key, heading in (("this", "this week"), ("next", "next week")):
        items = sorted(groups[key])
        if items:
            text = " · ".join(f"{dist} {label(a)}" + (f" – {label(b)}" if b != a else "") for a, dist, b in items[:4])
            parts.append((heading, text))
    first = f"📚 No school {parts[0][0]}: {parts[0][1]}"
    rest = f" · {parts[1][0]}: {parts[1][1]}" if len(parts) > 1 else ""
    return {"text": first + rest, "url": first_url}


def build_back_to_school_line(sections: list[dict], break_start: date, break_end: date, ends_inside: bool = False) -> dict | None:
    """ROADMAP.md item 687: in the winter-break issue, when school starts again:
    "🏫 Back to school: D57 Mon Jan 4 · CCSD 21 Tue Jan 5". For each district
    with days off in the break, the first weekday after its last one. Only
    districts the site has first-party days for (feeds or item 300's
    `days_off:`); none is guessed."""
    by_district: dict[str, set] = {}
    url = None
    for s in sections:
        for row in s.get("days_off") or []:
            day = row["date"]
            while day <= row.get("end", row["date"]):
                if break_start <= day <= break_end + timedelta(days=7):
                    for r in row["reasons"]:
                        by_district.setdefault(r["district"], set()).add(day)
                        url = url or s["region_url"] + "#days-off"
                day += timedelta(days=1)
    returns = []
    for district, days in by_district.items():
        if not any(d <= break_end for d in days):
            continue
        back = max(days) + timedelta(days=1)
        while back.weekday() >= 5 or back in days:
            back += timedelta(days=1)
        if ends_inside and not any(d.weekday() < 5 and break_end - timedelta(days=4) <= d for d in days):
            continue  # item 706: only a break still running when the window ends
        returns.append((back, district))
    if not returns:
        return None
    parts = [f"{d} {b.strftime('%a %b')} {b.day}" for b, d in sorted(returns)[:5]]
    return {"text": "\U0001F3EB Back to school: " + " \u00b7 ".join(parts), "url": url}


THIN_WEEK_THRESHOLD = 4


_ORG_NAME_ONLY = re.compile(
    r"^\W*(?:[A-Z][\w.'’&-]*\s+){0,5}(?:(?:public |memorial )?library(?: district)?|park district|parks?|village(?: of [\w ]+)?|city of [\w ]+|school district(?: \d+)?|district \d+|ymca|community center)\W*$",
    re.IGNORECASE,
)


def thin_week_ideas(evergreen: list[dict], attendable_count: int, limit: int = 3) -> list[dict]:
    """Up to `limit` evergreen indoor ideas for a thin week (ROADMAP.md item
    312): when a town has fewer than THIN_WEEK_THRESHOLD attendable weekend
    events. Kid-friendly and free ones first. Always labelled "Anytime this
    week" by the caller so they are never mistaken for dated events; none on
    a busy week."""
    if attendable_count >= THIN_WEEK_THRESHOLD:
        return []
    # Item 513(b): an idea names something to do, not just an organisation.
    indoor = [e for e in evergreen if "indoor" in (e.get("tags") or []) and e.get("title") and e.get("url") and (e.get("idea") or not _ORG_NAME_ONLY.search(e["title"]))]
    indoor.sort(key=lambda e: -sum(1 for t in ("kid_friendly", "free") if t in (e.get("tags") or [])))
    return indoor[:limit]


NIGHT_OUT_KID_TAGS = {"kid_friendly", "toddler", "elementary"}
_NIGHT_OUT_KIDS = re.compile(r"\bstory ?times?\b|\bkids?\b|\bchildren'?s?\b|\bfamil(?:y|ies)\b|\btoddlers?\b|\bteens?\b|\btweens?\b", re.IGNORECASE)


def dedupe_multi_town_events(sections: list[dict]) -> list[dict]:
    """ROADMAP.md item 617: an event in more than one town's weekend list (the
    same title on the same day, like the Metra Holiday Train's UP Northwest
    stops) stays in the first town only, marked "Also in <towns>"; the other
    towns drop it, so it can't fill several slots or picks."""
    first: dict[tuple, dict] = {}
    out = []
    for s in sections:
        kept = []
        for e in s.get("weekend_events") or []:
            key = (re.sub(r"[^a-z0-9]+", " ", (e.get("title") or "").lower()).strip(), (e.get("date_iso") or "")[:10])
            if not key[0] or not key[1] or e.get("sponsored_by"):
                kept.append(e)
                continue
            if key in first:
                owner = first[key]
                if s["region_name"] not in owner["also"]:
                    owner["also"].append(s["region_name"])
                continue
            e = dict(e)
            first[key] = {"event": e, "also": []}
            kept.append(e)
        out.append(dict(s, weekend_events=kept))
    for v in first.values():
        if v["also"]:
            v["event"]["also_in"] = _join_names(v["also"])
    return out


def pick_night_out(blocks: list[dict], exclude: list[dict] | None = None, any_evening: bool = False) -> dict | None:
    """One "Night out" line for the email's adult readers (ROADMAP.md item
    284): the earliest arts-and-culture event across the towns that starts at
    6 p.m. or later on a Friday or Saturday. Never a paid promotion, and None
    when nothing qualifies."""
    skip = {(e.get("title"), e.get("url")) for e in exclude or []}
    best = None
    for block in blocks:
        for e in block.get("attendable_events") or []:
            if e.get("sponsored_by") or e.get("run_end") or "art_culture" not in (e.get("tags") or []) or not e.get("date_iso") or (e.get("title"), e.get("url")) in skip:
                continue
            if set(e.get("tags") or []) & NIGHT_OUT_KID_TAGS or _NIGHT_OUT_KIDS.search(f"{e.get('title') or ''} {e.get('detail') or ''}"):
                continue  # item 619: Night out is for grown-ups
            if (e.get("sold_out") or _SOLD_OUT.search(f"{e.get('title') or ''} {e.get('detail') or ''}")):
                continue
            try:
                start = datetime.fromisoformat(e["date_iso"])
            except ValueError:
                continue
            if start.hour < 18 or (start.weekday() not in (4, 5) and not any_evening):
                continue  # item 769: a holiday edition takes any evening in its window (New Year's Eve is a Thursday)
            if best is None or (e["date_iso"], e["title"]) < (best[0].get("date_iso"), best[0]["title"]):
                best = (e, block, start)
    if not best:
        return None
    e, block, start = best
    venue = e.get("email_where") or e.get("venue")
    return {
        "title": e["title"],
        "url": e["url"],
        "venue": venue,
        "when": f"{start.strftime('%A')} {event_time_label(e['date_iso']) or ''}".strip(),
        "date_when": f"{start.strftime('%a %b')} {start.day}, {event_time_label(e['date_iso']) or ''}".strip(" ,"),  # item 688
        "town": block["region_name"],
    }


SNOW_DAY_INCHES = 2.0


@lru_cache(maxsize=1)
def _winter_page_towns() -> frozenset:
    return frozenset(c["region"]["id"] for c in load_regions() if (c.get("winter_outdoors") or {}).get("snow_day"))


def snow_day_town(reader_town: str | None) -> str:
    """Item 606: the reader's own town when it has a snow-day block, else
    Mount Prospect's (the shared issue's home town)."""
    return reader_town if reader_town in _winter_page_towns() else "mount-prospect-60056"


def build_email_weather_line(weather: list[dict] | None) -> dict | None:
    """The email's one weather line (ROADMAP.md item 291) from a region's
    Friday-Sunday forecast: "☀️ Sat 58° · 🌧️ Sun 70% rain". Saturday and
    Sunday only, and `rain` is True when either has a 60% or greater chance
    of rain. None when there is no forecast, so a failed fetch shows nothing
    rather than a stale line."""
    days = [d for d in (weather or []) if d.get("day_name") in ("Saturday", "Sunday")]
    if not days:
        return None
    parts = []
    for d in days:
        part = f"{d.get('emoji', '')} {d['day_name'][:3]} {round(d['high_f'])}°".strip()
        if (d.get("precip_percent") or 0) >= 30:
            part += f" {round(d['precip_percent'])}% rain"
        parts.append(part)
    rain = any((d.get("precip_percent") or 0) >= 60 for d in days)
    # ROADMAP.md item 506: snow, sleet or ice in the forecast already fetched.
    icy = next((d for d in days if re.search(r"snow|sleet|freezing|ice", d.get("label") or "", re.IGNORECASE)), None)
    snow = (f"❄️ Snow likely {icy['day_name']}. Check the listing before you go; we mark cancellations as sources post them."
            if icy else None)
    # ROADMAP.md item 606: 2 inches or more on a weekend day links the snow-day block.
    heavy = next((d for d in days if (d.get("snow_in") or 0) >= SNOW_DAY_INCHES), None)
    if heavy:
        snow = f"❄️ Snow day? About {heavy['snow_in']:g} in. forecast {heavy['day_name']}: parking rules, closings and sled hills"
    return {"text": " · ".join(parts), "rain": rain, "snow": snow, "snow_day": bool(heavy)}


def pick_rain_plan(blocks: list[dict], exclude: list[dict] | None = None, limit: int = 3) -> list[dict]:
    """Up to `limit` indoor events across the towns for a wet weekend (item
    291): family relevance first, then soonest. Paid promotions and anything
    already shown as a "Don't miss" pick are left out."""
    skip = {(e.get("title"), e.get("url")) for e in exclude or []}
    pool = []
    for block in blocks:
        for e in block.get("attendable_events") or []:
            if e.get("sponsored_by") or "indoor" not in (e.get("tags") or []) or (e.get("title"), e.get("url")) in skip:
                continue
            pool.append(dict(e, pick_town=block["region_name"], pick_color=block.get("color", EMAIL_TOWN_COLORS[0][0])))
    pool.sort(key=lambda e: (-family_relevance(e), e.get("date_iso") or "9999"))
    return pool[:limit]


def _thanksgiving(year: int) -> date:
    """The fourth Thursday of November."""
    first = date(year, 11, 1)
    return first + timedelta(days=(3 - first.weekday()) % 7 + 21)


WINTER_BREAK_SUBJECT = "Winter break: two weeks of things to do"
WINTER_BREAK_PER_WEEK = 4
EMAIL_CLIP_BYTES = 100_000  # Gmail clips a message body over ~102 KB


def winter_break_edition(now: datetime) -> dict | None:
    """ROADMAP.md item 539: the issue delivered in the days before the break
    starts (Dec 18-25; in 2026 the Wednesday Dec 23 issue, item 538) covers
    the whole break, split into this week (delivery to Sunday) and next week
    (Monday to Jan 3). None for every other issue."""
    delivery = email_delivery_time(now).date()
    start, end = winter_break_window(now)
    if not (start - timedelta(days=3) <= delivery <= start + timedelta(days=4)):
        return None
    sunday = delivery + timedelta(days=(6 - delivery.weekday()) % 7)
    monday = sunday + timedelta(days=1)

    def span(a: date, b: date) -> str:
        return f"{a.strftime('%b')} {a.day}–{b.day}" if a.month == b.month else f"{a.strftime('%b')} {a.day} – {b.strftime('%b')} {b.day}"
    return {"weeks": [
        {"label": f"This week ({span(delivery, sunday)})", "start": delivery, "end": sunday},
        {"label": f"Next week ({span(monday, end)})", "start": monday, "end": end},
    ], "nye_url": SITE_BASE_URL + "new-years-eve/"}


def winter_break_week_groups(events: list[dict], weeks: list[dict], per_week: int = WINTER_BREAK_PER_WEEK, town: str | None = None) -> list[dict]:
    """A town's events for each week of the winter-break edition: family-suitable,
    attendable, up to `per_week` each, soonest first."""
    groups = []
    for week in weeks:
        picked = []
        for e in events:
            try:
                day = datetime.fromisoformat(e.get("date_iso") or "").date()
            except ValueError:
                continue
            on = week["start"] <= day <= week["end"] or run_covers(e, [week["start"] + timedelta(days=i) for i in range((week["end"] - week["start"]).days + 1)])  # item 686
            if on and e.get("attendable", True) and not e.get("registration_notice") and not e.get("online") and not e.get("date_conflict") and family_relevance(e) >= 0:
                picked.append(dict(e))
        groups.append({"label": week["label"], "events": prepare_email_events(picked, limit=per_week, town=town, cap_rule="week_cap")})
    return groups


def winter_break_subject(region_blocks: list[dict]) -> str:
    n = sum(len(g["events"]) for b in region_blocks for g in b.get("week_groups") or [])
    return f"{WINTER_BREAK_SUBJECT} \u00b7 {n} idea{'' if n == 1 else 's'}" if n else WINTER_BREAK_SUBJECT


def winter_break_camp_line(sections: list[dict], limit: int = 6) -> list[dict]:
    """The edition's standing camps line: each town's park-district camp links
    (item 438), one per agency, in section order."""
    links, seen = [], set()
    for sec in sections:
        for link in sec.get("camp_links") or []:
            if link["url"] not in seen:
                seen.add(link["url"])
                links.append(link)
    return links[:limit]


def email_edition(now: datetime) -> str | None:
    """Which seasonal edition this week's issue is (ROADMAP.md item 289), by
    the Friday of the weekend it covers: "halloween" when that Friday is the
    last one on or before Oct 31 (so a Sunday or Monday Halloween still gets
    the weekend before it), "holiday" when it is the Friday after
    Thanksgiving (Small Business Saturday's weekend). Every other week is None."""
    friday = weekend_dates(now.astimezone(LOCAL_TZ).date())[0]
    if date(friday.year, 10, 25) <= friday <= date(friday.year, 10, 31):
        return "halloween"
    if friday == _thanksgiving(friday.year) + timedelta(days=1):
        return "holiday"
    return None


def build_halloween_issue_extras(entries: list[dict], now: datetime, night: dict | None) -> dict:
    """ROADMAP.md item 348: what the Halloween-weekend issue adds to its lead
    block - the Halloween-night forecast line (item 316) and the weekend's
    trunk-or-treats - from data the build already holds. Nothing guessed:
    the night line only when the forecast fetched, trunk-or-treats only from
    the towns' own Saturday and Sunday events."""
    local = now.astimezone(LOCAL_TZ)
    friday, saturday, sunday = weekend_dates(weekend_reference_date(local))
    night_line = (
        f"Halloween night, {night['weekday']} 3\u20138 PM: {night['temp']}\u00b0F, {night['rain']}% rain. "
        f"Sunset {night['sunset']}: bring a light."
        if night else None
    )
    trunks = []
    for e in entries:
        for ev in e.get("events") or []:
            day = _event_day(ev)
            if day in (saturday, sunday) and TRUNK_OR_TREAT.search(ev.get("title", "")) and ev.get("title"):
                trunks.append({"town": e["region_name"], "title": ev["title"], "url": ev.get("url"), "when": day.strftime("%a %b ") + str(day.day), "date_iso": ev.get("date_iso") or ""})
    trunks.sort(key=lambda t: (t["date_iso"], t["town"], t["title"]))
    return {"night_line": night_line, "trunks": trunks[:6]}


def build_email_edition_block(edition: str | None, halloween: dict | None, holiday: dict | None, now: datetime, halloween_extras: dict | None = None) -> dict | None:
    """The first block of a seasonal edition: Halloween's trick-or-treat hours
    or the holidays' tree-lighting dates plus Small Business Saturday. None
    when there is nothing true to show (no banner data)."""
    if edition == "halloween" and halloween:
        return {
            "title": "Trick-or-treat hours, all five towns",
            "pills": [f"{t['name']} {t['hours']}" + (f" ({t['qualifier']})" if t.get("qualifier") else "") for t in halloween["towns"]],
            "night_line": (halloween_extras or {}).get("night_line"),
            "trunks": (halloween_extras or {}).get("trunks") or [],
            "link": SITE_BASE_URL + "trick-or-treat/?utm_source=email&utm_campaign=edition",
            "link_label": "Hours, trunk-or-treats and Halloween events →",
        }
    if edition == "holiday" and holiday:
        sbs = _thanksgiving(now.year) + timedelta(days=2)
        pills = [f"{t['name']} {t['date']}" for t in holiday["towns"]]
        pills.append(f"Small Business Saturday {sbs.strftime('%b')} {sbs.day}")
        return {
            "title": "Tree lightings and Small Business Saturday",
            "pills": pills,
            "link": SITE_BASE_URL + "holidays/?utm_source=email&utm_campaign=edition",
            "link_label": "Tree lightings and holiday events →",
            "extra_link": SITE_BASE_URL + "santa/?utm_source=email&utm_campaign=edition",
            "extra_label": "Santa near you →",
        }
    return None


WEEKEND_ROLLOVER_HOUR = 15


def rolls_to_next_weekend(local_now: datetime) -> bool:
    """ROADMAP.md item 341: from Sunday 15:00 local the weekend is over for
    practical purposes, so pages look at the coming Friday-Sunday instead."""
    return local_now.weekday() == 6 and local_now.hour >= WEEKEND_ROLLOVER_HOUR


def weekend_reference_date(local_now: datetime) -> date:
    """The date whose Mon-Sun week supplies the weekend a page shows: today,
    except that from Sunday 15:00 it is tomorrow (Monday), i.e. next weekend."""
    return local_now.date() + timedelta(days=1) if rolls_to_next_weekend(local_now) else local_now.date()


def weekend_label(local_now: datetime) -> str:
    """"This weekend" Friday to Sunday 15:00; "Next weekend" from Sunday 15:00
    until the following Friday (item 341)."""
    return "Next weekend" if rolls_to_next_weekend(local_now) or local_now.weekday() < 4 else "This weekend"


def weekend_window(friday: date, saturday: date, sunday: date) -> list[date]:
    """The days a weekend page and the email cover: Friday to Sunday, plus
    Thanksgiving itself on the long weekend after it (ROADMAP.md item 491),
    and New Year's Eve when New Year's Day is the Friday (item 538)."""
    days = [friday, saturday, sunday]
    if friday == _thanksgiving(friday.year) + timedelta(days=1):
        days.insert(0, friday - timedelta(days=1))
    elif (friday.month, friday.day) == (1, 1):  # item 538: New Year's Eve on the Thursday before
        days.insert(0, friday - timedelta(days=1))
    return days


def weekend_dates(local_date: date) -> tuple[date, date, date]:
    """The Friday/Saturday/Sunday of the calendar week (Mon-Sun) containing
    local_date - correct whether local_date is itself a weekday (the
    upcoming weekend) or already Fri/Sat/Sun (this weekend, in progress).
    Friday's included because most people's weekend starts Friday evening
    after work, not Saturday morning.
    """
    monday = local_date - timedelta(days=local_date.weekday())
    return monday + timedelta(days=4), monday + timedelta(days=5), monday + timedelta(days=6)


def build_weekend_weather(region: dict, friday: date, saturday: date, sunday: date) -> list[dict]:
    """Friday/Saturday/Sunday forecast for a region's /this-weekend/ page
    (ROADMAP.md Phase 11 #11) - the indoor/outdoor tag only becomes
    genuinely useful next to the actual forecast. Matched by date, not by
    list position (see fetch_weather's docstring), and returns [] rather
    than a guess when a region has no lat/lon or the fetch fails - same
    fail-soft rule as every other data source in this build.
    """
    lat, lon = region.get("lat"), region.get("lon")
    if lat is None or lon is None:
        return []
    forecast = fetch_weather(lat, lon, region.get("timezone", "America/Chicago"))
    by_date = {d["date"]: d for d in forecast}
    days = []
    for target in (friday, saturday, sunday):
        day = by_date.get(target.isoformat())
        if day:
            days.append({"day_name": target.strftime("%A"), **day})
    return days


def filter_events_by_dates(blocks: list[dict], target_dates: set[date]) -> list[dict]:
    """Flatten every fetched event across sections down to the ones whose
    date falls on one of target_dates. Events without a resolved
    date_iso are silently excluded here (not an error - they just can't
    be placed on a specific day) rather than guessed into a bucket.
    """
    matched = []
    for block in blocks:
        for event in block["events"]:
            iso = event.get("date_iso")
            if not iso:
                continue
            try:
                event_date = datetime.fromisoformat(iso).date()
            except ValueError:
                continue
            if event_date in target_dates or run_covers(event, target_dates):
                matched.append(event)
    return matched


def run_covers(event: dict, days) -> bool:
    """Item 686: a marked run (Meet Chicago Northwest's "11/25 to 12/23") that is
    on during any of `days`. Only runs carry `run_end`; other multi-day
    listings keep their start-date placement."""
    if not event.get("run_end") or not days:
        return False
    try:
        start, end = datetime.fromisoformat(event["date_iso"]).date(), date.fromisoformat(str(event["run_end"])[:10])
    except (KeyError, ValueError):
        return False
    return any(start <= d <= end for d in days)


def filter_past_events(blocks: list[dict], today: date) -> list[dict]:
    """Drop dated items whose date has already passed, evaluated against
    `today` (region_local_date()'s result, not a bare UTC now - the same
    local-date precaution region_local_date's own docstring explains).
    ROADMAP.md item 171: every dated view on the site treats freshness as
    its one structural advantage over generated local-content sites, but
    nothing anywhere ever dropped a stale item, so a scraped or curated
    event kept showing for weeks after it happened - confirmed on the
    live build (Palatine's dated inventory was entirely last weekend's
    Oktoberfest; Arlington Heights served a sign-up dated three weeks
    gone).

    Undated items (no date_iso) pass straight through untouched -
    evergreen/guide entries never reach this function at all (they're
    separate lists built by prepare_evergreen/prepare_guides and have no
    date fields to begin with), but a fetched item without a resolved
    date is common and isn't "past", it's just undated.

    Applied once, here, to every block before it's used for anything -
    not a second filter to keep in sync with filter_events_by_dates
    below, which only narrows an already-filtered list down to specific
    days.

    A multi-day event modeled as one dict per day (the `series` kicker -
    see _build_annual_event_dict's docstring) needs no special-casing:
    each day has its own date_iso, so only the days that have actually
    happened drop, and the festival's later days remain until their own
    turn comes - "survives until its end date" falls out of filtering
    per-occurrence rather than needing a separate start/end range. A
    weekly-recurring entry (expand_recurring_annual_event) already never
    generates a past occurrence in the first place, so this is a no-op
    for those, not a second place that logic could drift out of sync.
    """
    filtered = []
    for block in blocks:
        events = []
        for event in block["events"]:
            iso = event.get("date_iso")
            if iso:
                try:
                    event_date = datetime.fromisoformat(iso).date()
                except ValueError:
                    event_date = None
                if event_date is not None and event_date < today:
                    continue
            events.append(event)
        filtered.append({**block, "events": events})
    return filtered


def _event_host(event: dict) -> str:
    try:
        host = urlparse(event.get("url") or "").netloc.lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def same_place_or_time(a: dict, b: dict, minutes: int = 30) -> bool:
    """ROADMAP.md item 713: two same-day, same-titled items are one event only
    when they also share a place (the same site, or the same venue name) or a
    time (starts within `minutes`; an untimed item can't contradict a time).
    Salt Creek's Noon Year's party at 10:45 and the library's at 11:30 are two."""
    ha, hb = _event_host(a), _event_host(b)
    if ha and ha == hb:
        return True
    va, vb = (str(a.get("venue") or "").strip().lower(), str(b.get("venue") or "").strip().lower())
    if va and va == vb:
        return True
    try:
        ta, tb = datetime.fromisoformat(a.get("date_iso") or ""), datetime.fromisoformat(b.get("date_iso") or "")
    except ValueError:
        return True
    if ta.time() == time(0, 0) or tb.time() == time(0, 0):
        return True
    if (ta.tzinfo is None) != (tb.tzinfo is None):
        ta, tb = ta.replace(tzinfo=None), tb.replace(tzinfo=None)
    return abs((ta - tb).total_seconds()) <= minutes * 60


def dedupe_events(blocks: list[dict]) -> list[dict]:
    """Collapse near-duplicate dated items across every source in a
    region's build (ROADMAP.md item 173) - e.g. a village feed and a
    downtown-merchants feed both announcing the same Oktoberfest, which
    the fortieth research pass found live: "Palatine Oktoberfest
    (Friday)" and "Tween LitCrate Sign Up" each appeared twice on the
    same page with the same date.

    Reuses `_is_near_duplicate_title` (item 86's subject-line matching)
    rather than a fresh comparison, on the grounds the research pass
    named explicitly: it already answers "do these read as the same
    thing" and a second answer would just be a second place for that
    logic to drift out of sync. Two events count as duplicates only when
    they also fall on the same calendar day - same-titled recurring
    events on different days (e.g. "Every Sunday...") are a completely
    normal, non-duplicate case this must not collapse. Undated items
    (no date_iso) are never compared here at all - "same day" has no
    meaning for them, and evergreen/guide entries never reach this
    function in the first place (they're separate lists).

    When a duplicate group is found, keeps the entry with a detail line
    and a working URL over one with neither (a bare village RSS stub
    duplicating a fuller downtown-merchants listing, say), so collapsing
    duplicates makes the surviving card better rather than picking
    whichever happened to be fetched first. Ties keep the earliest
    occurrence, for a deterministic, order-stable result across builds.
    """
    flat = [
        (block_idx, event_idx, event)
        for block_idx, block in enumerate(blocks)
        for event_idx, event in enumerate(block["events"])
    ]

    def event_day(event: dict) -> date | None:
        iso = event.get("date_iso")
        if not iso:
            return None
        try:
            return datetime.fromisoformat(iso).date()
        except ValueError:
            return None

    groups: list[list[int]] = []
    for i, (_, _, event) in enumerate(flat):
        day = event_day(event)
        if day is None:
            continue
        for group in groups:
            leader = flat[group[0]][2]
            if event_day(leader) == day and _is_near_duplicate_title(leader["title"], event["title"]) and same_place_or_time(leader, event):  # item 713
                group.append(i)
                break
        else:
            groups.append([i])

    drop: set[tuple[int, int]] = set()
    for group in groups:
        if len(group) < 2:
            continue
        best = max(group, key=lambda i: (bool(flat[i][2].get("detail")), bool(flat[i][2].get("url"))))
        for i in group:
            if i != best:
                block_idx, event_idx, _ = flat[i]
                drop.add((block_idx, event_idx))

    filtered = []
    for block_idx, block in enumerate(blocks):
        events = [e for event_idx, e in enumerate(block["events"]) if (block_idx, event_idx) not in drop]
        filtered.append({**block, "events": events})
    return filtered


def filter_free_items(blocks: list[dict], evergreen: list[dict]) -> list[dict]:
    """Every fetched event and evergreen entry tagged 'free', regardless
    of whether it has a resolved date - unlike the weekend/today views,
    "is this free" doesn't depend on knowing when it happens.
    """
    matched = [e for b in blocks for e in b["events"] if "free" in e.get("tags", [])]
    matched += [e for e in evergreen if "free" in e.get("tags", [])]
    return matched


# ROADMAP.md item 224: IndexNow is the build's one automated "tell search
# engines" step, and every real build logged a 403 that nothing kept. A
# short trailing history makes "has Bing accepted a single ping?" a lookup.
INDEXNOW_LOG_PATH = ROOT / "data" / "indexnow_log.json"
INDEXNOW_LOG_KEEP = 20


# ROADMAP.md item 265 (folding in item 235's second half): IndexNow's guidance
# is to submit URLs that changed, not the whole sitemap on every build. One
# fingerprint per sitemap page, committed by CI, is the "what changed" record.
# Only written after a submission IndexNow accepted, so a rejected build keeps
# its changes pending instead of losing them.
INDEXNOW_HASHES_PATH = ROOT / "data" / "indexnow_hashes.json"

# Parts of a built page that change on every build whatever the content: the
# footer's "Generated <time>" line and the WebPage JSON-LD's dateModified.
_FINGERPRINT_NOISE = (
    re.compile(r"Generated \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC"),
    re.compile(r'"dateModified": "[^"]*"'),
)


def page_fingerprint(html: str) -> str:
    for pattern in _FINGERPRINT_NOISE:
        html = pattern.sub("", html)
    return hashlib.sha256(html.encode("utf-8")).hexdigest()[:16]


def sitemap_url_to_file(url: str, output_dir: Path) -> Path:
    path = url[len(SITE_BASE_URL):] if url.startswith(SITE_BASE_URL) else url.lstrip("/")
    return output_dir / path / "index.html"


def changed_indexnow_urls(urls: list[str], previous: dict, output_dir: Path) -> tuple[list[str], dict]:
    """(urls whose page differs from the last accepted submission, the
    fingerprint of every url now). A page that cannot be read counts as
    changed and is left out of the new map, so it is retried."""
    current, changed = {}, []
    for url in urls:
        try:
            fingerprint = page_fingerprint(sitemap_url_to_file(url, output_dir).read_text(encoding="utf-8"))
        except OSError:
            changed.append(url)
            continue
        current[url] = fingerprint
        if previous.get(url) != fingerprint:
            changed.append(url)
    return changed, current


def load_indexnow_hashes(path: Path = INDEXNOW_HASHES_PATH) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


INDEXNOW_KEY_STATE_PATH = ROOT / "data" / "indexnow_key.json"
INDEXNOW_PROBE_BACKOFF_DAYS = 7


def load_indexnow_key_state(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or INDEXNOW_KEY_STATE_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def active_indexnow_key(state: dict) -> str:
    """ROADMAP.md item 337: the key submissions use. The newer key unless a
    probe found that a retired key is the one Bing accepts."""
    chosen = state.get("active")
    return chosen if chosen in (INDEXNOW_KEY, *RETIRED_INDEXNOW_KEYS) else INDEXNOW_KEY


def probe_retired_indexnow_keys(
    state: dict, now: datetime, submit=None, *, log_path: Path | None = None, state_path: Path | None = None,
) -> str | None:
    """ROADMAP.md item 337: after the current key was refused with a 403, send
    ONE request (the homepage) under each retired key whose file is still
    published. A 200 or 202 makes that key the active one (state saved, its
    file then published permanently); if every key is refused, nothing is
    retried for INDEXNOW_PROBE_BACKOFF_DAYS. Each result is logged with the
    last four characters of the key only. Returns the accepted key or None."""
    submit = submit or submit_indexnow
    last = state.get("probe_failed_at")
    if last:
        try:
            if now - datetime.fromisoformat(last) < timedelta(days=INDEXNOW_PROBE_BACKOFF_DAYS):
                return None
        except ValueError:
            pass
    for old_key in RETIRED_INDEXNOW_KEYS:
        outcome: dict = {}
        ok = submit(host=CUSTOM_DOMAIN, key=old_key, key_location=f"{SITE_BASE_URL}{old_key}.txt", urls=[SITE_BASE_URL], outcome=outcome)
        accepted = ok and (outcome.get("status") in (200, 202))
        record_indexnow_outcome(log_path or INDEXNOW_LOG_PATH, now, 1, bool(accepted), dict(outcome, key_suffix=old_key[-4:], skipped=None))
        if accepted:
            state.update({"active": old_key, "switched_at": now.isoformat(timespec="seconds")})
            state.pop("probe_failed_at", None)
            (state_path or INDEXNOW_KEY_STATE_PATH).write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            return old_key
    state["probe_failed_at"] = now.isoformat(timespec="seconds")
    (state_path or INDEXNOW_KEY_STATE_PATH).write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return None


BING_HASHES_PATH = ROOT / "data" / "bing_hashes.json"


def order_bing_urls(urls: list[str], now: datetime, region_ids: list[str]) -> list[str]:
    """ROADMAP.md item 347: which changed URLs Bing's daily quota is spent on
    first - /trick-or-treat/ (until Nov 1), /this-weekend/, the region pages,
    then everything else - stable within each group."""
    local = now.astimezone(LOCAL_TZ).date()
    tiers = []
    if local <= date(local.year, 11, 1):
        tiers.append({SITE_BASE_URL + "trick-or-treat/"})
    tiers.append({SITE_BASE_URL + "this-weekend/"})
    tiers.append({SITE_BASE_URL + rid + "/" for rid in region_ids})

    def rank(url: str) -> int:
        if url.startswith(SITE_BASE_URL + "e/"):
            return -1  # item 369: new event pages are the newest original pages the site makes
        for i, tier in enumerate(tiers):
            if url in tier:
                return i
        return len(tiers)

    return sorted(urls, key=rank)


def record_indexnow_outcome(path: Path, now: datetime, url_count: int, ok: bool, outcome: dict) -> list[dict]:
    """Append this build's IndexNow result to `path`, keeping the last
    INDEXNOW_LOG_KEEP entries. A missing or unreadable file starts fresh."""
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(history, list):
            history = []
    except (OSError, ValueError):
        history = []
    history.append({
        "timestamp": now.isoformat(timespec="seconds"),
        "url_count": url_count,
        "ok": ok,
        "status": outcome.get("status"),
        "error": outcome.get("error"),
        # Item 265: Bing's own reason for a rejection, whether the live key
        # file answered correctly, and why a build sent nothing.
        "body": outcome.get("body"),
        "key_file_ok": outcome.get("key_file_ok"),
        "skipped": outcome.get("skipped"),
        # The same submission sent straight to Bing when the shared endpoint
        # refused it, and who ended up accepting it.
        "bing_status": outcome.get("bing_status"),
        "bing_body": outcome.get("bing_body"),
        "yandex_status": outcome.get("yandex_status"),
        "yandex_body": outcome.get("yandex_body"),
        "seznam_status": outcome.get("seznam_status"),
        "seznam_body": outcome.get("seznam_body"),
        "accepted_by": outcome.get("accepted_by"),
        "key_suffix": outcome.get("key_suffix"),
        **{k: outcome[k] for k in ("channel", "quota", "sent") if k in outcome},
    })
    history = history[-INDEXNOW_LOG_KEEP:]
    path.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")
    return history


AS_OF_ENV = "AS_OF"


def as_of_clock(delivery: str) -> datetime:
    """ROADMAP.md item 553: the build clock for previewing the issue delivered on
    `delivery` (YYYY-MM-DD): 8 PM Central the evening before, when the real
    build for that delivery runs. Every date-driven choice (window, delivery
    time, subject, special blocks, seasonal switches) follows from it."""
    day = date.fromisoformat(delivery.strip())
    return datetime.combine(day - timedelta(days=1), time(20, 0), tzinfo=LOCAL_TZ).astimezone(timezone.utc)


def main() -> None:
    sponsors_cfg = load_yaml(CONFIG_DIR / "sponsors.yaml")
    contact_email = (sponsors_cfg.get("contact_email") or "").strip() or None
    newsletter = load_newsletter_config(load_yaml(CONFIG_DIR / "newsletter.yaml"))
    analytics = load_analytics_config(load_yaml(CONFIG_DIR / "analytics.yaml"))
    maps = load_maps_config(load_yaml(CONFIG_DIR / "maps.yaml"))
    regions = load_regions()
    as_of = os.environ.get(AS_OF_ENV, "").strip()
    now = as_of_clock(as_of) if as_of else datetime.now(timezone.utc)  # item 553: preview builds only (scripts/build_preview.py)
    if as_of:
        logger.info("AS_OF=%s: building as of %s for a preview; nothing is submitted.", as_of, now.isoformat())
    ANSWERED_SOURCES.clear()  # item 530: this build's answers only
    LATEST_ISSUE["url"] = latest_issue_url(load_issues())  # item 626
    BREAK_SUMMARY["on"] = bool(winter_break_season(now)) and share_note_in_break(now.astimezone(LOCAL_TZ).date())  # item 719
    DATE_CHECKS.clear()  # item 598: event pages read at most once a day
    try:
        DATE_CHECKS.update(json.loads(DATE_CHECKS_PATH.read_text(encoding="utf-8")) if DATE_CHECKS_PATH.exists() else {})
    except (ValueError, OSError):
        pass
    HEADLINER_NAMES[:] = [str(m) for c in regions for m in ((c.get("tree_lighting") or {}).get("match") or [])]  # item 524
    TOWN_CENTRES[:] = [{"name": c["region"]["name"], "lat": c["region"].get("lat"), "lon": c["region"].get("lon")} for c in regions]  # item 520
    email_town_names = [c["region"]["name"] for c in regions if c["region"].get("email") is not False]  # item 489

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    prime_event_page_paths(now)
    (OUTPUT_DIR / ".nojekyll").touch()

    source_health = load_source_health()
    source_horizons = load_source_horizons()  # item 468
    SOURCE_DATED.clear()
    SOURCE_DATED.update(load_source_dated())  # item 701
    SOURCE_CHECKED.clear()
    try:  # item 776
        SOURCE_CHECKED.update(json.loads(SOURCE_CHECKED_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    DATED_EXEMPT.clear()
    transport_failures = load_transport_failures()
    failure_window = load_failure_window()
    transport_failure_details = load_transport_failure_details()
    weekend_history = load_weekend_history()
    # ROADMAP.md item 197: numerator/denominator for this build's
    # "N of M sources reported" fact, accumulated across every region's
    # fetch_region_sections() call below.
    source_completeness = {"expected": 0, "reporting": 0}
    # Static config (id/name/lat/lon), independent of fetch results, so
    # it's safe to build once before the fetch loop below - every
    # region's own nearby-regions strip (ROADMAP.md Phase 11 #52) needs
    # every *other* region's coordinates, including ones not yet reached
    # in the loop.
    all_regions_meta = [
        {
            "id": r["region"]["id"],
            "name": r["region"]["name"],
            "lat": r["region"].get("lat"),
            "lon": r["region"].get("lon"),
            "path": r["region"]["id"] + "/",
        }
        for r in regions
    ]
    region_summaries = []
    hub_weekend_sections = []
    hub_weekend_date_range = None
    hub_weekend_end_iso = None
    hub_today_label = None
    hub_today_iso = None
    # ROADMAP.md item 149: same merge-across-regions pattern as
    # hub_weekend_sections above, extended to /free and /today at the hub
    # level - populated inside the per-region `views` loop below, from the
    # exact same filtered item lists each region's own /free and /today
    # pages already render, so there's no separate filtering logic to
    # drift out of sync with the per-region views.
    hub_free_sections = []
    hub_today_sections = []
    nearby_jobs: list[dict] = []  # item 581
    summary_jobs: dict[str, tuple] = {}  # item 584
    thin_paths: set[str] = set()  # item 516 (also used by item 584's town pages)
    feed_items = []
    events_json_groups: list[tuple[str, str, list[dict]]] = []
    llms_full_groups: list[tuple[str, str, list[dict]]] = []
    pins_groups: list[tuple[str, str, str, list[dict]]] = []
    trick_or_treat_entries = []
    night_forecast = None
    link_health = load_link_health()
    link_candidates: list[dict] = []
    holidays_entries = []
    santa_entries: list[dict] = []
    nye_entries: list[dict] = []  # item 446
    sensory_entries: list[dict] = []  # item 502
    holiday_blocks_by_town: dict[str, list[dict]] = {}  # item 533
    leaf_entries: list[dict] = []
    give_entries: list[dict] = []
    give_cfg = load_give_config()
    live_promos: list[tuple[str, dict]] = []  # item 390: promotions featured in this build
    warm_found: list[dict] = []  # item 387
    email_weather_by_region: dict[str, list[dict]] = {}
    combined_email_sections = []
    total_dated, total_events = 0, 0
    # ROADMAP.md item 172: how many dated events each region contributes
    # to this weekend's combined issue, so send_newsletter.py can refuse
    # to mail a thin one - populated in the loop below, written once via
    # write_weekend_signal() after every region's weekend_events is known.
    weekend_event_counts: dict[str, int] = {}
    skate_outdoor: list[dict] = []  # item 547: rink status from each town's Rainout Line
    for region_cfg in regions:
        region = region_cfg["region"]
        region_id = region["id"]
        logger.info("=== Building region: %s (%s) ===", region["name"], region_id)

        tree_lighting = prepare_tree_lighting(region_cfg, now.year)
        if tree_lighting:
            holidays_entries.append(
                {
                    "region_id": region_id,
                    "region_name": region["name"],
                    "region_url": SITE_BASE_URL + region_id + "/",
                    "holiday_url": SITE_BASE_URL + region_id + "/holiday/",
                    "tree": tree_lighting,
                    "events": [],
                }
            )
        trick_or_treat = prepare_trick_or_treat(region_cfg, now.year)
        if trick_or_treat:
            trick_or_treat_entries.append(
                {
                    "region_id": region_id,
                    "region_name": region["name"],
                    "region_url": SITE_BASE_URL + region_id + "/",
                    **trick_or_treat,
                }
            )

        local_today = region_local_date(region, now)
        blocks = fetch_region_sections(
            region_cfg,
            health=source_health,
            transport_failures=transport_failures,
            transport_failure_details=transport_failure_details,
            completeness=source_completeness,
            last_good_dir=LAST_GOOD_DIR,
            now=now,
            failure_window=failure_window,
            horizons=source_horizons,
        )
        apply_link_health(blocks, link_health)
        link_candidates.extend(collect_link_candidates(blocks, local_today, region_id))
        annual_block = prepare_annual_events(region_cfg, now)
        if annual_block:
            # First, not appended: curated + dated is the highest-
            # confidence content on the page (a human put it there
            # deliberately), and it's often the most time-sensitive too.
            blocks.insert(0, annual_block)
        # ROADMAP.md item 171: drop dated items whose date has already
        # passed, before blocks feeds anything downstream - the main
        # region page, the RSS feed, calendar.ics, Editor's Pick, and
        # every date-scoped view all read from this same list, so
        # filtering here once is what keeps them all honest instead of
        # re-filtering (or forgetting to) in each one separately.
        blocks, _partisan_excluded = filter_partisan_events(blocks)
        blocks = filter_past_events(blocks, local_today)
        blocks, removed_closures = split_closures(blocks)  # item 444
        blocks = drop_closed_day_events(blocks, removed_closures)  # item 565
        blocks = drop_school_admin(blocks)  # item 485
        clear_suspect_times(blocks)  # item 485
        rainout_cfg = region_cfg.get("rainout_line") or {}
        rainout_entries = fetch_rainoutline(str(rainout_cfg["dnis"]), RAINOUT_WANT) if rainout_cfg.get("dnis") else None  # item 514
        if rainout_entries:
            n = apply_rainout_event_status(rainout_entries, blocks, local_today)
            if n:
                logger.info("Rainout Line marked %d %s event(s) cancelled", n, region_id)
        live_status = rainout_status_lines(rainout_entries, local_today, now.astimezone(LOCAL_TZ), rainout_cfg.get("organiser") or "park district")
        skate_outdoor += rink_status_parts(live_status)  # item 547
        if tree_lighting and not tree_lighting.get("label"):  # item 496: the town's own feed fills an empty config
            from_feed = tree_lighting_from_feed(region_cfg, blocks, now.year)
            if from_feed:
                logger.info("Tree lighting for %s from its feed: %s (%s)", region_id, from_feed["label"], from_feed["from_feed"])
                tree_lighting.update(from_feed)
        annotate_registration(blocks, local_today)
        # ROADMAP.md item 173: same single-insertion-point reasoning as
        # item 171's filter above - collapsing duplicates here, before
        # anything downstream reads blocks, means the main region page,
        # the RSS feed, calendar.ics, and every date-scoped view all see
        # the same deduped list instead of needing their own pass.
        blocks = dedupe_events(blocks)
        annotate_celebrations(blocks, local_today)
        # ROADMAP.md item 245: a paid Event Promo goes in after the filters
        # above, so it can never be deduped away or dropped, and goes first.
        promo_event = build_promotion_event(sponsors_cfg, region_cfg, local_today)
        if promo_event:
            live_promos.append((region_id, promo_event))
        blocks = apply_promotion(blocks, promo_event)
        evergreen = prepare_evergreen(region_cfg)
        evergreen = winter_reading_evergreen(load_winter_reading(now.astimezone(LOCAL_TZ).date()), region_cfg["region"]["id"]) + evergreen  # item 548
        guides = prepare_guides(region_cfg)
        directory = build_business_directory(sponsors_cfg, region_id)
        sponsor = resolve_sponsor(sponsors_cfg, region_id)
        guides_url = SITE_BASE_URL + region_id + "/guides/" if guides else None
        # Always present (not gated on directory being non-empty, unlike
        # guides_url) - the empty state itself is a CTA to become the
        # first listed business, so the page is worth linking to before
        # there's any real content in it.
        directory_url = SITE_BASE_URL + region_id + "/directory/"
        # ROADMAP.md item 158: always present, same reasoning as
        # directory_url above - the page always has content (evergreen
        # entries alone guarantee that), so it's never worth hiding
        # behind a conditional the way guides_url is.
        things_to_do_url = SITE_BASE_URL + region_id + "/things-to-do/"
        editors_pick = select_editors_pick(region_cfg, blocks, evergreen)
        region_days_off = build_days_off(blocks, local_today, official=region_cfg.get("days_off"))
        region_closures = build_closures(blocks, local_today, removed_closures)

        html = render_region_page(
            region_cfg,
            blocks,
            sponsor,
            evergreen,
            now,
            guides_url=guides_url,
            directory_url=directory_url,
            things_to_do_url=things_to_do_url,
            newsletter=newsletter_for_region(newsletter, region, email_town_names),  # item 489
            analytics=analytics,
            editors_pick=editors_pick,
            answer_block=build_answer_block(region, region_cfg),
            map_link_url=build_region_map_link_url(region),
            map_embed_url=build_region_map_embed_url(region, maps),
            nearby_regions=build_nearby_regions(region, all_regions_meta),
            region_map=build_region_map(all_regions_meta),
            search_meta=build_search_meta(
                region["name"], region["state"],
                filter_events_by_dates(blocks, {local_today + timedelta(days=i) for i in range(7)}),
                when="Events This Week",
            ),
            days_off=region_days_off,
            days_off_sponsor=build_days_off_sponsor(sponsors_cfg, region_id, local_today),
            closures=region_closures,
            live_status=live_status,  # item 514
            registration_lines=registration_lines_for(region_cfg, local_today),  # items 328/460
        )

        region_dir = OUTPUT_DIR / region_id
        region_dir.mkdir(parents=True, exist_ok=True)
        html = add_compilation_note(html, [region_id], SITE_BASE_URL + region_id + "/", now)  # item 530
        (region_dir / "index.html").write_text(html, encoding="utf-8")
        logger.info("Wrote %s", region_dir / "index.html")

        calendar_ics = build_region_calendar_ics(region, blocks, now)
        (region_dir / "calendar.ics").write_text(calendar_ics, encoding="utf-8")
        logger.info("Wrote %s", region_dir / "calendar.ics")

        # ROADMAP.md item 230: anchors as the region index page assigns them,
        # so each event's url in the index lands on its card there.
        prepare_event_cards(blocks)
        region_page_url = SITE_BASE_URL + region_id + "/"
        upcoming = filter_events_by_dates(blocks, {local_today + timedelta(days=i) for i in range(EVENTS_JSON_DAYS)})
        # Copies, so later page renders re-assigning anchor_id on the shared
        # event objects can't change the site-wide index built after the loop.
        upcoming = [dict(e, town=e.get("town") or region["name"], state=e.get("state") or region.get("state")) for e in upcoming]
        # ROADMAP.md item 243: copied now, while anchor_id matches this
        # town's index page, like `upcoming` above.
        if trick_or_treat and region_id == "mount-prospect-60056" and region.get("lat") is not None:
            _halloween = date(local_today.year, 10, 31)
            if _halloween - timedelta(days=7) <= local_today <= _halloween:
                night_forecast = fetch_night_forecast(region["lat"], region["lon"], _halloween.isoformat(), region.get("timezone", "America/Chicago"))
        if trick_or_treat:
            trick_or_treat_entries[-1]["village_post"] = find_village_post(blocks, now.year)
            trick_or_treat_entries[-1]["events"] = [
                dict(e, town=e.get("town") or region["name"], state=e.get("state") or region.get("state"))
                for e in select_halloween_events(blocks, local_today)
            ]
        # ROADMAP.md item 269: feed items point at this site's own cards (the
        # anchors just assigned), copied now like `upcoming` above. The
        # site-wide feed and this town's own feed share them.
        region_feed_items = [
            {**e, "region_name": region["name"], "site_url": f"{region_page_url}#{e['anchor_id']}"}
            for b in blocks
            for e in b["events"]
            if e.get("title") and e.get("url") and e.get("date_iso")
        ]
        feed_items += region_feed_items
        (region_dir / "feed.xml").write_text(
            build_feed_xml(
                region_feed_items, now, source_completeness,
                title=f"{SITE_NAME} — Upcoming events in {region['name']}", scope=region["name"],
            ),
            encoding="utf-8",
        )
        events_json_groups.append((region["name"], region_page_url, upcoming))
        (region_dir / "events.json").write_text(
            build_events_json([(region["name"], region_page_url, upcoming)], f"Upcoming events in {region['name']} — {SITE_NAME}", now),
            encoding="utf-8",
        )
        logger.info("Wrote %s (%d events)", region_dir / "events.json", len(upcoming))

        local_now = now.astimezone(ZoneInfo(region.get("timezone") or "America/Chicago"))
        friday, saturday, sunday = weekend_dates(weekend_reference_date(local_now))
        # ROADMAP.md item 268: on Saturday the page is for Saturday and Sunday;
        # Friday's events have passed and leave it.
        window_days = [d for d in weekend_window(friday, saturday, sunday) if d >= local_today]
        weekend_events = order_weekend_events([e for e in filter_events_by_dates(blocks, set(window_days)) if not e.get("registration_notice") and not e.get("online") and not e.get("date_conflict") and not is_service_listing(e.get("title"))])  # items 541, 558, 594, 596
        weekend_event_counts[region_id] = len(weekend_events)
        update_weekend_history(weekend_history, region_id, len(weekend_events))
        # ROADMAP.md item 186: the three-stage funnel a zero-contribution
        # region's own numbers hide - fetched (post-filter/dedupe) -> has
        # a parseable date at all -> actually lands inside this weekend's
        # window. Des Plaines looked healthy by every existing per-source
        # check while collapsing at the third stage; this is the log line
        # that would have shown it directly instead of needing this pass's
        # own manual accounting.
        _fetched_count = sum(len(b["events"]) for b in blocks)
        _dated_count = sum(1 for b in blocks for e in b["events"] if e.get("date_iso"))
        logger.info(
            "  Weekend funnel for %s: %d fetched -> %d dated -> %d in this weekend's window",
            region_id, _fetched_count, _dated_count, len(weekend_events),
        )
        weekend_weather = [w for w in build_weekend_weather(region, friday, saturday, sunday) if w.get("date", "") >= local_today.isoformat()]
        email_weather_by_region[region_id] = weekend_weather
        weekend_date_range = format_date_range(window_days[0], sunday)
        if hub_weekend_date_range is None:
            hub_weekend_date_range = weekend_date_range  # regions share a timezone today
            hub_weekend_end_iso = sunday.isoformat()
        if hub_today_label is None:
            hub_today_label = local_today.strftime("%A, %B %-d")  # regions share a timezone today
            hub_today_iso = local_today.isoformat()

        weekly_summary_args = (region, weekend_events, evergreen, SITE_BASE_URL + region_id + "/", weekend_date_range)
        summary_jobs[region["name"]] = (region_dir / "weekly-summary.txt", weekly_summary_args)  # item 584: rewritten by the nearby fill
        weekly_summary_txt = build_weekly_summary_txt(*weekly_summary_args)
        (region_dir / "weekly-summary.txt").write_text(weekly_summary_txt, encoding="utf-8")
        logger.info("Wrote %s", region_dir / "weekly-summary.txt")

        email_digest_args = (
            region, weekend_events, evergreen, SITE_BASE_URL + region_id + "/", weekend_date_range, sponsor,
            newsletter,
        )
        # ROADMAP.md Phase 11 #91: two files, byte-identical except for
        # the annotation row - email-send.html is the one to paste into
        # Buttondown, email-preview.html is the one to read in a browser.
        (region_dir / "email-send.html").write_text(render_email_digest(*email_digest_args, now=now), encoding="utf-8")
        logger.info("Wrote %s", region_dir / "email-send.html")
        (region_dir / "email-preview.html").write_text(
            render_email_digest(*email_digest_args, preview=True, now=now), encoding="utf-8"
        )
        logger.info("Wrote %s", region_dir / "email-preview.html")
        if weekend_events:
            hub_weekend_sections.append(
                {
                    "region_name": region["name"],
                    "region_url": SITE_BASE_URL + region_id + "/",
                    "events": weekend_events,
                }
            )
        # Unconditional, unlike hub_weekend_sections above: the combined
        # email (item 105) always shows every region, even one with
        # nothing dated this weekend, so every subscriber finds their
        # town in the same issue rather than four subscriber-specific
        # ones Buttondown's free plan can't send anyway.
        llms_full_groups.append((region["name"], SITE_BASE_URL + region_id + "/this-weekend/", weekend_events))
        pins_groups.append((region_id, region["name"], SITE_BASE_URL + region_id + "/", weekend_events))
        combined_email_sections.append(
            {
                "region_name": region["name"],
                "region_url": SITE_BASE_URL + region_id + "/",
                "region_lat": region.get("lat"),
                "region_lon": region.get("lon"),
                "weekend_events": weekend_events,
                "upcoming_events": [e for b in blocks for e in b.get("events", []) if e.get("date_iso") and e.get("attendable", True)] + nye_candidate_events(region_id, local_today),  # item 470; item 669
                "evergreen": evergreen,
                "sponsor": sponsor,
                "days_off": region_days_off,
                "closures": region_closures,
                "signups": [dict(e, town=region["name"]) for e in camp_signups_opening(build_summer_camps(regions, local_today), region["name"], local_today) + registration_signups(region_cfg, local_today) + build_signups_opening(blocks, local_today)],  # item 574: camp registration first
                "camp_links": winter_break_camp_links(region_cfg, winter_break_catalogues(evergreen)),  # item 539
                "downtown": region_cfg.get("downtown"),  # item 543
            }
        )
        views = [
            (
                "this-weekend",
                weekend_events,
                f"This weekend in {region['name']}",
                f"{weekend_date_range} — everything with a known date in this range.",
                "weekend",
                "Nothing dated for this weekend yet — check back, or see all events.",
            ),
            (
                "today",
                filter_events_by_dates(blocks, {local_today}),
                f"Today in {region['name']}",
                f"{local_today.strftime('%A, %B %-d')} — everything happening today.",
                "today",
                "Nothing dated for today yet — check back, or see all events.",
            ),
            (
                "free",
                filter_free_items(blocks, evergreen),
                f"Free things to do in {region['name']}",
                "Everything tagged free, any date.",
                "free",
                "Nothing tagged free yet — check back, or see all events.",
            ),
        ]
        for slug, items, heading, subheading, nav_current, empty_message in views:
            # ROADMAP.md item 200: a static build can't know the viewer's
            # real clock, so /today/ and /this-weekend/ carry enough for
            # the page's own client-side script to notice when the
            # viewer's local date has moved past what the build covered,
            # and swap in an honest message instead of presenting a
            # stale day under today's/this weekend's heading. Only these
            # two views are date-scoped in a way a headline can go wrong
            # about; /free/ has no such claim.
            if slug == "this-weekend":
                build_scope_end_iso = sunday.isoformat()
                stale_empty_message = "This weekend's events have passed —"
                empty_follow_url = f"{SITE_BASE_URL}{region_id}/today/"
                empty_follow_label = "here's today"
            elif slug == "today":
                build_scope_end_iso = local_today.isoformat()
                stale_empty_message = "Nothing listed for today yet —"
                empty_follow_url = f"{SITE_BASE_URL}{region_id}/this-weekend/"
                empty_follow_label = "here's this weekend"
            else:
                build_scope_end_iso = stale_empty_message = empty_follow_url = empty_follow_label = None
            view_meta = (
                build_search_meta(region["name"], region["state"], items, when="This Weekend", date_range=weekend_date_range)
                if slug == "this-weekend"
                else None
            )
            view_blocks = group_weekend_by_day(items, heading) if slug == "this-weekend" else [{"section": heading, "events": items}]  # item 555
            if slug == "this-weekend":
                ideas = thin_week_ideas(evergreen, sum(1 for e in items if e.get("attendable", True)))
                if ideas:
                    view_blocks.append({"section": "Indoor ideas — anytime this week", "events": ideas})
            view_kwargs = dict(
                heading=view_meta["h1"] if view_meta else heading,
                subheading=subheading,
                search_meta=view_meta,
                empty_message=empty_message,
                nav_current=nav_current,
                canonical_suffix=f"{slug}/",
                guides_url=guides_url,
                directory_url=directory_url,
                things_to_do_url=things_to_do_url,
                weather=weekend_weather if slug == "this-weekend" else None,
                newsletter=newsletter,
                analytics=analytics,
                build_scope_end_iso=build_scope_end_iso,
                stale_empty_message=stale_empty_message,
                empty_follow_url=empty_follow_url,
                empty_follow_label=empty_follow_label,
            )
            view_html = render_region_page(region_cfg, view_blocks, sponsor, [], now, **view_kwargs)
            view_dir = region_dir / slug
            view_dir.mkdir(parents=True, exist_ok=True)
            (view_dir / "index.html").write_text(view_html, encoding="utf-8")
            own_count = sum(1 for e in items if e.get("attendable", True))
            if slug in ("this-weekend", "today") and own_count < NEARBY_FILL_BELOW:  # item 581: re-rendered once every town is known
                nearby_jobs.append({"region_cfg": region_cfg, "blocks": view_blocks, "sponsor": sponsor, "kwargs": view_kwargs, "slug": slug,
                                    "path": view_dir / "index.html", "name": region["name"], "lat": region.get("lat"), "lon": region.get("lon"),
                                    "own": own_count, "days": set(window_days) if slug == "this-weekend" else {local_today}})
            logger.info("Wrote %s (%d item%s)", view_dir / "index.html", len(items), "" if len(items) == 1 else "s")

            # ROADMAP.md item 149: same non-empty gate as hub_weekend_sections
            # (a region with nothing tagged free today shouldn't render an
            # empty section on the hub page).
            if slug == "today" and items:
                hub_today_sections.append(
                    {"region_name": region["name"], "region_url": SITE_BASE_URL + region_id + "/", "events": items}
                )
            elif slug == "free" and items:
                hub_free_sections.append(
                    {"region_name": region["name"], "region_url": SITE_BASE_URL + region_id + "/", "events": items}
                )

        if guides:
            for guide in guides:
                welcome = build_welcome_sponsor(sponsors_cfg, region_id, region["name"], local_today) if guide["slug"] == "new-to-town" else None  # item 601
                guide_html = render_region_page(
                    region_cfg,
                    [{"section": "What's inside", "events": guide["items"]}],
                    welcome or sponsor,
                    [],
                    now,
                    heading=guide["title"],
                    subheading=guide["summary"],
                    empty_message="Nothing in this guide yet.",
                    nav_current="guides",
                    canonical_suffix=f"guides/{guide['slug']}/",
                    guides_url=guides_url,
                    directory_url=directory_url,
                    things_to_do_url=things_to_do_url,
                    newsletter=newsletter,
                    analytics=analytics,
                    include_faq=True,
                    coming_up=select_coming_up(blocks, local_today) if guide["slug"] == "new-to-town" else None,  # item 600
                    welcome_guide=guide["slug"] == "new-to-town",
                )
                guide_dir = region_dir / "guides" / guide["slug"]
                guide_dir.mkdir(parents=True, exist_ok=True)
                (guide_dir / "index.html").write_text(guide_html, encoding="utf-8")
                logger.info("Wrote %s", guide_dir / "index.html")

            guide_index_items = [
                {
                    "title": g["title"],
                    "detail": g["summary"],
                    "url": guides_url + g["slug"] + "/",
                    "date": None,
                    "tags": [],
                    "tag_badges": [],
                    "ics_href": None,
                }
                for g in guides
            ]
            guides_index_html = render_region_page(
                region_cfg,
                [{"section": "Guides", "events": guide_index_items}],
                sponsor,
                [],
                now,
                heading=f"Guides for {region['name']}",
                subheading="Curated, evergreen guides that don't expire every Monday.",
                empty_message="No guides yet.",
                nav_current="guides",
                canonical_suffix="guides/",
                guides_url=guides_url,
                directory_url=directory_url,
                things_to_do_url=things_to_do_url,
                newsletter=newsletter,
                analytics=analytics,
            )
            guides_index_dir = region_dir / "guides"
            guides_index_dir.mkdir(parents=True, exist_ok=True)
            (guides_index_dir / "index.html").write_text(guides_index_html, encoding="utf-8")
            logger.info("Wrote %s (%d guide%s)", guides_index_dir / "index.html", len(guides), "" if len(guides) == 1 else "s")

        directory_html = render_region_page(
            region_cfg,
            [{"section": "Local Business Directory", "events": directory}],
            sponsor,
            [],
            now,
            heading=f"Local Business Directory — {region['name']}",
            subheading="Permanent listings for Community Partner sponsors — a lasting spot, not a footer logo that scrolls past.",
            empty_message="No businesses listed yet. Community Partner sponsors get a permanent spot here.",
            empty_cta_url=SITE_BASE_URL + "sponsor/",
            empty_cta_label="Be the first →",
            nav_current="directory",
            canonical_suffix="directory/",
            guides_url=guides_url,
            directory_url=directory_url,
            things_to_do_url=things_to_do_url,
            newsletter=newsletter,
            analytics=analytics,
        )
        directory_dir = region_dir / "directory"
        directory_dir.mkdir(parents=True, exist_ok=True)
        (directory_dir / "index.html").write_text(directory_html, encoding="utf-8")
        logger.info("Wrote %s (%d listing%s)", directory_dir / "index.html", len(directory), "" if len(directory) == 1 else "s")

        if tree_lighting:
            holiday_blocks_by_town[region["name"]] = blocks  # item 533
            holidays_entries[-1]["events"] = [
                dict(e, town=e.get("town") or region["name"], state=e.get("state") or region.get("state"))
                for e in select_holiday_events(blocks, local_today)
            ]
        leaf = prepare_leaf_pickup(region_cfg)
        if leaf:
            leaf_entries.append({"name": region["name"], **leaf})
        give_events, give_volunteer = select_give_events(blocks, local_today)
        give_entries.append({"name": region["name"], "region_url": SITE_BASE_URL + region_id + "/", "links": santa_look_links(region_cfg), "drives": prepare_give_drives(region_id, give_cfg, local_today), "events": give_events, "volunteer": give_volunteer})
        warm_found += warm_prospects.collect_hosts([e for b in blocks for e in b.get("events", [])], region["name"])
        nye_entries.append({"region_name": region["name"], "region_url": SITE_BASE_URL + region_id + "/", "events": select_nye_events(blocks + [{"events": nye_candidate_events(region_id, local_today)}], local_today)})  # item 669
        sensory_entries.append({"region_name": region["name"], "region_url": SITE_BASE_URL + region_id + "/", "events": select_sensory_events(blocks, local_today) + sensory_candidates(region_id, local_today)})  # item 627
        santa_entries.append({"region_name": region["name"], "region_url": SITE_BASE_URL + region_id + "/", "tree": tree_lighting, "links": santa_look_links(region_cfg), "events": [dict(e, town=e.get("town") or region["name"], state=e.get("state") or region.get("state")) for e in select_santa_events(blocks, local_today, (region_cfg.get("tree_lighting") or {}).get("match") or ()) + confirmed_candidate_events(load_seasonal_candidates(), region_id, "santa", local_today)]})  # item 535
        # ROADMAP.md item 258: the town's holiday page - free events from its
        # own feeds plus any paid, labelled listings.
        holiday_listings = build_holiday_listings(sponsors_cfg, region_id, local_today)
        holiday_live = is_holiday_season(now) or bool(holiday_listings)
        if holiday_live:
            holiday_sections = []
            holiday_events = select_holiday_events(blocks, local_today)
            if holiday_events:
                holiday_sections.append({"section": "Holiday events", "events": holiday_events})
            if holiday_listings:
                holiday_sections.append({"section": "Local business listings", "events": holiday_listings})
            holiday_year = now.year if now.month != 1 else now.year - 1
            holiday_box = holiday_answer_box(region["name"], tree_lighting, select_menorah_lightings([], {region["name"]: blocks}, holiday_year),
                                             len(santa_entries[-1]["events"]), load_light_displays(local_today, TOWN_CENTRES), local_today)  # item 604
            holiday_html = render_region_page(
                region_cfg,
                holiday_sections,
                sponsor,
                [],
                now,
                heading=f"Christmas & Hanukkah events in {region['name']}, {holiday_year}" if is_holiday_season(now) or (now.month == 1 and now.day == 1) else f"Holiday Events and Shopping — {region['name']}",
                subheading=f"Tree lightings, menorah lightings, Santa, holiday markets and shopping in {region['name']}, November and December.",
                answer_box=holiday_box if is_holiday_season(now) else None,
                empty_message="No holiday events posted yet. We list them here as the town's calendars publish them.",
                nav_current="holiday",
                canonical_suffix="holiday/",
                guides_url=guides_url,
                directory_url=directory_url,
                things_to_do_url=things_to_do_url,
                newsletter=newsletter,
                analytics=analytics,
            )
            holiday_dir = region_dir / "holiday"
            holiday_dir.mkdir(parents=True, exist_ok=True)
            (holiday_dir / "index.html").write_text(holiday_html, encoding="utf-8")
            logger.info("Wrote %s (%d event%s, %d listing%s)", holiday_dir / "index.html", len(holiday_events), "" if len(holiday_events) == 1 else "s", len(holiday_listings), "" if len(holiday_listings) == 1 else "s")

        # ROADMAP.md item 259: the winter-break page, Nov 1 - Jan 3; item 671: the whole break, not just camps.
        winter_live = winter_break_season(now)
        if not winter_live:  # item 720: the URL stays, honestly off-season, noindex and out of the sitemap
            (region_dir / "winter-break").mkdir(parents=True, exist_ok=True)
            (region_dir / "winter-break" / "index.html").write_text(render_winter_break_off_season(region, region_id, local_today), encoding="utf-8")
        if winter_live:
            winter_events = select_winter_break_events(blocks, now)
            break_start, break_end = winter_break_window(now)
            break_days = [break_start + timedelta(days=i) for i in range((break_end - break_start).days + 1)]
            break_days = [d for d in break_days if d >= local_today]
            winter_sections = []
            if winter_events:
                winter_sections.append({"section": "Camps and school-break programmes", "events": winter_events})
            winter_sections += winter_break_day_sections(blocks, break_days, winter_events)
            catalogues = winter_break_catalogues(evergreen)
            nye_for_break = select_nye_events(blocks + [{"events": nye_candidate_events(region_id, local_today)}], local_today)  # item 446: the same entries as /new-years-eve/
            winter_answer = winter_break_answer_box(
                region["name"], region_id, nye_for_break, load_just_outside(local_today, TOWN_CENTRES),
                bool(winter_outdoors_season(now) and prepare_winter_outdoors(region_cfg, blocks, local_today, live_status)),
                winter_events, catalogues, local_today)
            winter_kwargs = dict(
                heading=f"Winter break {break_start.year} in {region['name']}: things to do with kids, Dec {break_start.day} \u2013 Jan {break_end.day}",
                subheading=f"Library, park district and village events for kids and families each day of the break, then what's on nearby. Camps when they're posted.",
                empty_message=f"Nothing dated for the break in {region['name']}{chr(39) if region['name'].endswith('s') else chr(39) + 's'} own calendars yet. The lines above and the nearby towns below have more; we add events as the calendars post them.",
                nav_current="winter-break",
                og_title=f"Winter break {break_start.year} in {region['name']}: things to do"[:60],
                canonical_suffix="winter-break/",
                guides_url=guides_url,
                directory_url=directory_url,
                things_to_do_url=things_to_do_url,
                newsletter=newsletter,
                analytics=analytics,
                days_off_sponsor=build_days_off_sponsor(sponsors_cfg, region_id, local_today, key="winter_break_sponsor"),
                camp_links=winter_break_camp_links(region_cfg, catalogues),
                nye_events=nye_for_break,
                answer_box=winter_answer,
            )
            winter_html = render_region_page(region_cfg, winter_sections, sponsor, catalogues, now, **winter_kwargs)
            winter_dir = region_dir / "winter-break"
            winter_dir.mkdir(parents=True, exist_ok=True)
            (winter_dir / "index.html").write_text(winter_html, encoding="utf-8")
            winter_own = sum(len(sec["events"]) for sec in winter_sections)
            nearby_jobs.append({"region_cfg": region_cfg, "blocks": winter_sections, "sponsor": sponsor, "kwargs": winter_kwargs, "slug": "winter-break",
                                "path": winter_dir / "index.html", "name": region["name"], "lat": region.get("lat"), "lon": region.get("lon"),
                                "own": winter_own + len(winter_answer), "days": set(break_days), "evergreen": catalogues})  # item 671: nearby over the break
            logger.info("Wrote %s (%d camp%s, %d event%s over the break)", winter_dir / "index.html", len(winter_events), "" if len(winter_events) == 1 else "s",
                        winter_own - len(winter_events), "" if winter_own - len(winter_events) == 1 else "s")

        # ROADMAP.md item 754: "Things to do with kids in <Town> in January", Dec 26 - Jan 31.
        january_live = january_season(now)
        jan_dir = region_dir / "january"
        jan_dir.mkdir(parents=True, exist_ok=True)
        if january_live:
            jan_year = local_today.year + (1 if local_today.month == 12 else 0)
            jan_sections = []
            jan_events = january_events(blocks + [{"events": nye_candidate_events(region_id, local_today)}], jan_year)  # item 788
            if jan_events:
                jan_sections.append({"section": "Family events in January", "events": jan_events})
            if len(jan_events) < JANUARY_THIN_EVENTS:  # item 780: a thin January page gets indoor ideas, above "Around <Town>"
                ideas = thin_week_ideas(evergreen, 0)
                if ideas:
                    jan_sections.append({"section": "Indoor ideas, anytime", "events": [dict(e) for e in ideas]})
            jan_html = render_region_page(
                region_cfg, jan_sections, sponsor, evergreen, now,
                heading=f"Things to do with kids in {region['name']} in January",
                subheading="January's dated library, park district and village events for kids and families, soonest first. Sledding and rinks when the weather allows.",
                empty_message=f"No January family events posted for {region['name']} yet; we add them as the calendars publish them.",
                nav_current="january",
                og_title=f"Things to do with kids in {region['name']} in January"[:60],
                canonical_suffix="january/",
                guides_url=guides_url, directory_url=directory_url, things_to_do_url=things_to_do_url,
                newsletter=newsletter, analytics=analytics,
                answer_box=january_answer_box(blocks, region_cfg, now, jan_year),  # item 756
            )
            (jan_dir / "index.html").write_text(jan_html, encoding="utf-8")
            logger.info("Wrote %s (%d January event%s)", jan_dir / "index.html", len(jan_events), "" if len(jan_events) == 1 else "s")
        else:
            (jan_dir / "index.html").write_text(render_january_off_season(region, region_id), encoding="utf-8")

        # ROADMAP.md item 311: Winter outdoors, Dec 1 - Feb 28, for a town with configured data.
        winter_outdoors = prepare_winter_outdoors(region_cfg, blocks, local_today, live_status) if winter_outdoors_season(now) else None
        if winter_outdoors:
            winter_outdoors["indoor_skate"] = indoor_skate_links(regions)  # item 547
        if winter_outdoors:
            wo_sections = [sec for sec in ({"section": "Sled hills", "events": winter_outdoors["sled_hills"]}, {"section": "Outdoor ice rinks", "events": winter_outdoors["rinks"]}) if sec["events"]]
            wo_html = render_region_page(
                region_cfg, wo_sections, sponsor, [], now,
                heading=winter_outdoors_heading(region["name"], bool(winter_outdoors["rinks"]), local_today),  # item 609
                subheading=f"Sled hills and outdoor rinks in {region['name']}, from the park district's own pages, with any update it posts.",
                nav_current="winter-outdoors",
                og_title=f"Sledding hills & outdoor rinks, {region['name']}"[:60],
                canonical_suffix="winter-outdoors/",
                guides_url=guides_url, directory_url=directory_url, things_to_do_url=things_to_do_url,
                newsletter=newsletter, analytics=analytics,
                winter_panel=winter_outdoors,
            )
            wo_dir = region_dir / "winter-outdoors"
            wo_dir.mkdir(parents=True, exist_ok=True)
            (wo_dir / "index.html").write_text(wo_html, encoding="utf-8")
            logger.info("Wrote %s (%d sled hill(s), %d rink(s))", wo_dir / "index.html", len(winter_outdoors["sled_hills"]), len(winter_outdoors["rinks"]))

        # ROADMAP.md item 158: the evergreen answer to "what is there to do
        # here at all" - seeded from material already curated for
        # evergreen/guides rather than new prose, deduplicated across the two.
        things_to_do_items = build_things_to_do_items(evergreen, guides)
        things_to_do_html = render_region_page(
            region_cfg,
            [{"section": "Things to Do", "events": things_to_do_items}],
            sponsor,
            [],
            now,
            heading=f"Things to Do in {region['name']}",
            subheading="Standing attractions and activities, any time of year — not tied to a date.",
            empty_message="Nothing listed yet.",
            nav_current="things-to-do",
            canonical_suffix="things-to-do/",
            guides_url=guides_url,
            directory_url=directory_url,
            things_to_do_url=things_to_do_url,
            newsletter=newsletter,
            analytics=analytics,
            include_faq=True,
        )
        things_to_do_dir = region_dir / "things-to-do"
        things_to_do_dir.mkdir(parents=True, exist_ok=True)
        (things_to_do_dir / "index.html").write_text(things_to_do_html, encoding="utf-8")
        logger.info(
            "Wrote %s (%d item%s)",
            things_to_do_dir / "index.html",
            len(things_to_do_items),
            "" if len(things_to_do_items) == 1 else "s",
        )

        event_count = sum(len(b["events"]) for b in blocks)
        dated, total = structured_date_coverage(blocks)
        total_dated += dated
        total_events += total
        if total:
            logger.info("  Structured-date coverage: %d/%d events have a machine-readable start date", dated, total)
        region_summaries.append(
            {
                **region,
                "color": EMAIL_TOWN_COLORS[len(region_summaries) % len(EMAIL_TOWN_COLORS)][0],  # item 426: the email's town colour
                "event_count": event_count,
                "weekend_picks": hub_town_picks(weekend_events),
                "next_up": [] if hub_town_picks(weekend_events) else hub_next_up(blocks, local_today),
                "weekend_count": sum(1 for e in weekend_events if e.get("attendable", True)),
                "path": f"{region_id}/",
                "guide_slugs": [g["slug"] for g in guides],
                "holiday": holiday_live,
                "winter_break": winter_live,
                "january": january_live,  # item 754
                "winter_outdoors": bool(winter_outdoors),  # item 311
                "guides": [{"slug": g["slug"], "title": g["title"]} for g in guides],
            }
        )

    # ROADMAP.md item 369: single-event pages for the week's few events that matter.
    active_event_pages = write_event_pages(combined_email_sections, trick_or_treat_entries, now, newsletter, analytics, santa_entries)

    hub_stats = {
        "region_count": len(region_summaries),
        "event_count": total_events,
        "weekend_count": sum(len(s["events"]) for s in hub_weekend_sections),
        "weekend_date_range": hub_weekend_date_range or "",
        "weekend_label": weekend_label(now.astimezone(LOCAL_TZ)),
        "free_count": sum(len(s["events"]) for s in hub_free_sections),
        "today_count": sum(len(s["events"]) for s in hub_today_sections),
    }
    hub_html = render_hub_page(
        regions, region_summaries, now, newsletter, analytics, stats=hub_stats, contact_email=contact_email,
        halloween=build_halloween_banner(trick_or_treat_entries, now),
        holiday=build_holiday_banner(holidays_entries, now),
        winter=build_winter_banner(region_summaries, now),
        picks=build_join_picks(combined_email_sections, limit=3),
    )
    (OUTPUT_DIR / "index.html").write_text(hub_html, encoding="utf-8")
    logger.info("Wrote %s", OUTPUT_DIR / "index.html")

    weekend_card_picks = build_join_picks(combined_email_sections)  # item 436
    weekend_og_url = weekend_og_title = None
    if weekend_card_picks and hub_weekend_date_range and hub_weekend_sections:
        (OUTPUT_DIR / "og").mkdir(parents=True, exist_ok=True)
        render_weekend_og_image(hub_weekend_date_range, weekend_card_picks, sum(len(sec["events"]) for sec in hub_weekend_sections), len(hub_weekend_sections)).save(OUTPUT_DIR / "og" / "this-weekend.png", "PNG", optimize=True)
        weekend_og_url = SITE_BASE_URL + "og/this-weekend.png"
    if hub_weekend_sections and hub_weekend_date_range:
        weekend_og_title = weekend_share_title(hub_weekend_sections[0]["region_name"], sum(len(sec["events"]) for sec in hub_weekend_sections), hub_weekend_date_range)  # item 437
    weekend_hub_html = render_merged_hub_page(
        hub_weekend_sections,
        now,
        analytics,
        newsletter=newsletter,
        signup_headline="Get this list every Thursday.",
        event_pages=[{"url": SITE_BASE_URL + e["path"], "title": display_title(e["title"]), "town": e.get("town"), "when": e["date_iso"][:10]} for e in active_event_pages],
        picks=build_join_picks(combined_email_sections, limit=6),  # item 360
        season_banner=weekend_season_banner(build_halloween_banner(trick_or_treat_entries, now)),
        slug="this-weekend",
        og_image_url=weekend_og_url,
        og_title=weekend_og_title,
        heading="Things to Do This Weekend in the Northwest Suburbs",
        subheading=f"{hub_weekend_date_range or ''} — everything with a known date, across every region.",
        meta_description=build_hub_weekend_description([s["region_name"] for s in hub_weekend_sections], hub_weekend_sections, hub_weekend_date_range or ""),
        empty_message="Nothing dated for this weekend yet across any region — check back, or browse a region's full page.",
        build_scope_end_iso=hub_weekend_end_iso,
        stale_empty_message="This weekend's events have passed —",
        empty_follow_url=f"{SITE_BASE_URL}today/",
        empty_follow_label="here's today",
    )
    weekend_hub_dir = OUTPUT_DIR / "this-weekend"
    weekend_hub_dir.mkdir(parents=True, exist_ok=True)
    weekend_hub_html = add_compilation_note(weekend_hub_html, [c["region"]["id"] for c in regions], SITE_BASE_URL + "this-weekend/", now)  # item 530
    (weekend_hub_dir / "index.html").write_text(weekend_hub_html, encoding="utf-8")
    logger.info("Wrote %s (%d region section%s)", weekend_hub_dir / "index.html", len(hub_weekend_sections), "" if len(hub_weekend_sections) == 1 else "s")

    # ROADMAP.md item 149: same hub-level merge, /free and /today - the
    # per-region /free and /today views already exist (the `views` loop
    # above); this just collects them across regions the same way
    # hub_weekend_sections does for /this-weekend.
    today_hub_html = render_merged_hub_page(
        hub_today_sections,
        now,
        analytics,
        newsletter=newsletter,
        signup_headline="Get the weekend's events by email on Thursday.",
        slug="today",
        heading="Happening Today Near You",
        subheading=f"{hub_today_label or ''} — everything happening today, across every region.",
        meta_description=f"Everything happening today ({hub_today_label or ''}), across every region.",
        empty_message="Nothing dated for today yet across any region — check back, or browse a region's full page.",
        build_scope_end_iso=hub_today_iso,
        stale_empty_message="Nothing listed for today yet —",
        empty_follow_url=f"{SITE_BASE_URL}this-weekend/",
        empty_follow_label="here's this weekend",
    )
    today_hub_dir = OUTPUT_DIR / "today"
    today_hub_dir.mkdir(parents=True, exist_ok=True)
    (today_hub_dir / "index.html").write_text(today_hub_html, encoding="utf-8")
    logger.info("Wrote %s (%d region section%s)", today_hub_dir / "index.html", len(hub_today_sections), "" if len(hub_today_sections) == 1 else "s")

    free_hub_html = render_merged_hub_page(
        hub_free_sections,
        now,
        analytics,
        newsletter=newsletter,
        signup_headline="Free things to do, every Thursday.",
        slug="free",
        heading="Free Things To Do Near You",
        subheading="Everything tagged free, any date, across every region.",
        meta_description="Everything tagged free, any date, across every region — one page for planning a no-cost outing nearby.",
        empty_message="Nothing tagged free yet across any region — check back, or browse a region's full page.",
    )
    free_hub_dir = OUTPUT_DIR / "free"
    free_hub_dir.mkdir(parents=True, exist_ok=True)
    (free_hub_dir / "index.html").write_text(free_hub_html, encoding="utf-8")
    logger.info("Wrote %s (%d region section%s)", free_hub_dir / "index.html", len(hub_free_sections), "" if len(hub_free_sections) == 1 else "s")

    # ROADMAP.md Phase 11 #105: the actual file scripts/send_newsletter.py
    # reads and mails - every region in one issue, since Buttondown's
    # free-plan list has no per-region segmentation to send four separate
    # ones to. Same email-send/email-preview split as the single-region
    # digest (item 91).
    # ROADMAP.md item 480: a town marked `email: false` is on the site but not yet in the email's town
    # sections (until item 481); the email gets one "New:" line for it instead.
    no_email_ids = {c["region"]["id"] for c in regions if c["region"].get("email") is False}
    email_sections = [sec for sec in combined_email_sections if sec["region_url"].rstrip("/").rsplit("/", 1)[-1] not in no_email_ids]
    new_towns = [{"name": c["region"]["name"], "url": SITE_BASE_URL + c["region"]["id"] + "/?utm_source=email&utm_campaign=new_town"} for c in regions if c["region"]["id"] in no_email_ids]
    try:  # item 665: titles that recur by history (weekly programmes whose feed lists one date)
        today_local = now.astimezone(LOCAL_TZ).date()
        title_history = update_title_history(json.loads(TITLE_HISTORY_PATH.read_text(encoding="utf-8")) if TITLE_HISTORY_PATH.exists() else {}, combined_email_sections, today_local)
        TITLE_HISTORY_PATH.write_text(json.dumps(title_history, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        HISTORY_RECURRING.clear()
        HISTORY_RECURRING.update(history_recurring(title_history, archive_title_dates(), today_local))
        logger.info("Recurring by history: %d title(s)", len(HISTORY_RECURRING))
    except (OSError, ValueError) as exc:
        logger.warning("Title history skipped: %s", exc)
    combined_email_args = (email_sections, hub_weekend_date_range or "", now, newsletter)
    combined_email_extra = {
        "halloween": build_halloween_banner(trick_or_treat_entries, now),
        "holiday": build_holiday_banner(holidays_entries, now),
        "halloween_extras": build_halloween_issue_extras(trick_or_treat_entries, now, build_halloween_night(night_forecast, now)),
        # One region's forecast stands for the five neighbouring towns; Mount
        # Prospect is central, else the first town that has one.
        "give": give_entries,  # item 441: "Drives closing this week"
        "on_sale": load_on_sale(now),  # item 474
        "new_towns": new_towns,  # item 480
        "skate_outdoor": skate_outdoor,  # item 547
        "weather": email_weather_by_region.get("mount-prospect-60056")
        or next((w for w in email_weather_by_region.values() if w), None),
    }
    # ROADMAP.md item 581: a thin town weekend/today page gets what's on within ten miles.
    hub_lights = load_light_displays(now.astimezone(LOCAL_TZ).date(), TOWN_CENTRES)  # item 584
    hub_candidates = load_seasonal_candidates()
    for job in nearby_jobs:
        nearby = select_nearby_events(job, combined_email_sections)
        own_events = [e for b in job["blocks"] for e in b.get("events") or []]
        extras = town_hub_entries(job["region_cfg"], job["days"], own_events, hub_lights, hub_candidates)  # item 584
        rel = f"{job['region_cfg']['region']['id']}/{job['slug']}/"
        if not nearby and not extras:
            if job["own"] < THIN_PAGE_MIN:  # item 584: item 516's rule on town pages too
                job["path"].write_text(apply_thin_page(job["path"].read_text(encoding="utf-8"), rel, job["own"], thin_paths), encoding="utf-8")
            continue
        when = {"this-weekend": "this weekend", "winter-break": "over the break"}.get(job["slug"], "today")
        title = f"Quiet in {job['name']} {when}; here's what's on within ten miles" if job["own"] == 0 and not extras else f"Nearby {when}"
        blocks = ([{"section": f"Also in {job['name']} {when}", "events": extras}] if extras else []) + [b for b in job["blocks"] if b.get("events")]
        if nearby:
            blocks.append({"section": title, "events": nearby, "nearby": True})
        html = render_region_page(job["region_cfg"], blocks, job["sponsor"], job.get("evergreen") or [], now, **job["kwargs"])
        job["path"].write_text(apply_thin_page(html, rel, job["own"] + len(extras) + len(nearby), thin_paths), encoding="utf-8")
        if job["slug"] == "this-weekend" and job["name"] in summary_jobs:
            summary_path, args = summary_jobs[job["name"]]
            summary_path.write_text(build_weekly_summary_txt(*args, nearby=nearby, hub_entries=extras), encoding="utf-8")
        logger.info("Nearby fill: %s %s gets %d own hub entr%s and %d event(s) from within ten miles", job["name"], job["slug"], len(extras), "y" if len(extras) == 1 else "ies", len(nearby))

    # ROADMAP.md item 582: each town's free, credited share block, and /share/.
    share_env = get_template_env()
    share_towns = []
    for sec in combined_email_sections:
        rid = sec["region_url"].rstrip("/").rsplit("/", 1)[-1]
        sec_cfg = next((c for c in regions if c["region"]["id"] == rid), None)
        job = {"name": sec["region_name"], "lat": sec.get("region_lat"), "lon": sec.get("region_lon"), "slug": "this-weekend",
               "days": {d for d in (_event_day(e) for e in sec.get("weekend_events") or []) if d} or set(weekend_window(*weekend_dates(weekend_reference_date(now.astimezone(LOCAL_TZ)))))}
        own = [e for e in sec.get("weekend_events") or []]
        nearby = select_nearby_events(job, combined_email_sections) if len(own) < SHARE_PICKS and sec_cfg else []
        block_html, block_text = build_share_block(sec["region_name"], rid, select_share_picks(own, nearby), hub_weekend_date_range or "")
        (OUTPUT_DIR / rid / "share.html").write_text(share_env.get_template("share_block.html.j2").render(
            town=sec["region_name"], block_html=block_html, block_text=block_text, info_url=SITE_BASE_URL + "share/",
            canonical_url=SITE_BASE_URL + rid + "/share.html", updated=now.astimezone(LOCAL_TZ).strftime("%a %b %-d")), encoding="utf-8")
        share_towns.append({"name": sec["region_name"], "url": SITE_BASE_URL + rid + "/share.html"})
    (OUTPUT_DIR / "share").mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "share" / "index.html").write_text(share_env.get_template("share_info.html.j2").render(
        towns=share_towns, town_names=_join_names([t["name"] for t in share_towns]), canonical_url=SITE_BASE_URL + "share/", hub_url=SITE_BASE_URL), encoding="utf-8")

    (OUTPUT_DIR / "combined-email-send.html").write_text(
        render_combined_email_digest(*combined_email_args, **combined_email_extra), encoding="utf-8"
    )
    logger.info("Wrote %s", OUTPUT_DIR / "combined-email-send.html")
    (OUTPUT_DIR / "combined-email-preview.html").write_text(
        render_combined_email_digest(*combined_email_args, preview=True, **combined_email_extra), encoding="utf-8"
    )
    logger.info("Wrote %s", OUTPUT_DIR / "combined-email-preview.html")
    # ROADMAP.md item 481: what a reader tagged with each town would see.
    reader_dir = OUTPUT_DIR / "email-preview"
    reader_dir.mkdir(parents=True, exist_ok=True)
    for sec in email_sections:
        town_id = sec["region_url"].rstrip("/").rsplit("/", 1)[-1]
        (reader_dir / f"{town_id}.html").write_text(
            render_combined_email_digest(*combined_email_args, preview=True, reader_town=town_id, **combined_email_extra), encoding="utf-8"
        )
    # ROADMAP.md item 507: one body for Buttondown's per-subscriber templating,
    # each town's version behind its signup tag, today's layout for everyone
    # else. Only the test-draft job sends it until a test send is verified.
    (OUTPUT_DIR / "combined-email-conditional.html").write_text(build_conditional_email_body(
        {sec["region_url"].rstrip("/").rsplit("/", 1)[-1]: render_combined_email_digest(*combined_email_args, reader_town=sec["region_url"].rstrip("/").rsplit("/", 1)[-1], **combined_email_extra) for sec in email_sections},
        render_combined_email_digest(*combined_email_args, **combined_email_extra),
    ), encoding="utf-8")

    sponsor_availability = build_sponsor_availability(sponsors_cfg, region_summaries)
    sponsor_stats = {
        "region_count": len(region_summaries),
        "next_week_count": count_next_seven_days(events_json_groups, now.astimezone(LOCAL_TZ).date()),
        "since": LAUNCH_DATE.strftime("%b %-d, %Y"),
        **sponsor_issue_stats(now),
    }
    sponsor_html = render_sponsor_page(
        sponsor_availability,
        now,
        analytics,
        contact_email=contact_email,
        stats=sponsor_stats,
        payment_links=sponsors_cfg.get("payment_links"),
        founding_promos_used=sponsors_cfg.get("founding_promos_used") or 0,
        founding_ends=founding_offer_end(sponsors_cfg),  # item 726
        audience=load_audience_line(),
        launch_rate=sponsors_cfg.get("launch_rate"),
        list_size=current_list_size(),
        reader_rate=sponsors_cfg.get("reader_rate"),  # item 549
        weekly_spot_price=sponsors_cfg.get("weekly_spot_price"),
        price_anchor=price_anchor_line(sponsors_cfg, current_list_size()),  # item 733
    )
    sponsor_dir = OUTPUT_DIR / "sponsor"
    sponsor_dir.mkdir(parents=True, exist_ok=True)
    (sponsor_dir / "index.html").write_text(sponsor_html, encoding="utf-8")
    # ROADMAP.md item 390: a noindex receipt per promotion, in no sitemap and no link.
    try:
        promo_registry = json.loads(PROMO_APPEARANCES_PATH.read_text(encoding="utf-8")) if PROMO_APPEARANCES_PATH.exists() else {}
    except (OSError, ValueError):
        promo_registry = {}
    hub_titles = {e["title"] for sec in hub_weekend_sections for e in sec["events"]}
    promo_registry = record_promo_appearances(promo_registry if isinstance(promo_registry, dict) else {}, live_promos, hub_titles, active_event_pages, now.astimezone(LOCAL_TZ).date())
    PROMO_APPEARANCES_PATH.write_text(json.dumps(promo_registry, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    for slug, receipt in build_promo_receipts(sponsors_cfg, promo_registry, load_issues()).items():
        receipt_dir = sponsor_dir / "receipt" / slug
        receipt_dir.mkdir(parents=True, exist_ok=True)
        (receipt_dir / "index.html").write_text(render_promo_receipt(receipt), encoding="utf-8")
    preview_dir = sponsor_dir / "preview"  # item 313: noindex, out of the sitemap, linked from nowhere
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / "index.html").write_text(render_sponsor_preview(combined_email_sections, sponsors_cfg.get("payment_links"), contact_email, now.astimezone(LOCAL_TZ).date(), sponsors_cfg.get("founding_promos_used") or 0, sponsors_cfg.get("launch_rate"), current_list_size(), sponsors_cfg.get("reader_rate"), sponsors_cfg.get("weekly_spot_price"), founding_offer_end(sponsors_cfg)), encoding="utf-8")
    logger.info("Wrote %s", sponsor_dir / "index.html")

    about_html = render_about_page(now, analytics, contact_email=contact_email, source_completeness=source_completeness)
    about_dir = OUTPUT_DIR / "about"
    about_dir.mkdir(parents=True, exist_ok=True)
    (about_dir / "index.html").write_text(about_html, encoding="utf-8")
    logger.info("Wrote %s", about_dir / "index.html")

    trick_or_treat_html = render_trick_or_treat_page(trick_or_treat_entries, now, analytics, newsletter, load_tot_checked(now), night_forecast)
    trick_or_treat_dir = OUTPUT_DIR / "trick-or-treat"
    trick_or_treat_dir.mkdir(parents=True, exist_ok=True)
    (trick_or_treat_dir / "index.html").write_text(trick_or_treat_html, encoding="utf-8")
    logger.info("Wrote %s", trick_or_treat_dir / "index.html")
    issues, repeat_issues = split_repeat_issues(load_issues())  # item 613
    for issue in repeat_issues:
        (OUTPUT_DIR / "issues" / issue["date"]).mkdir(parents=True, exist_ok=True)
        (OUTPUT_DIR / "issues" / issue["date"] / "index.html").write_text(render_repeat_issue_page(issue), encoding="utf-8")
    share_picks = {sec["region_name"]: weekly_share_picks(sec.get("weekend_events") or [], 3) for sec in combined_email_sections}  # items 616, 721
    for r in region_summaries:  # towns outside the email (Elk Grove Village) pick from their own weekend
        share_picks.setdefault(r["name"], weekly_share_picks(r.get("weekend_picks") or [], 3))
    winter_share = None
    _today = now.astimezone(LOCAL_TZ).date()
    if share_note_in_break(_today):  # item 719: Dec 19 - Jan 3, towns with a live winter-break page
        _end = winter_break_window(now)[1]
        _events = {sec["region_name"]: sec.get("upcoming_events") or [] for sec in combined_email_sections}
        winter_share = {r["name"]: winter_break_share_picks(_events.get(r["name"]) or [], _today, _end) for r in region_summaries if r.get("winter_break")}
    SHARE_NOTE_PATH.write_text(build_share_note(issues, [r["name"] for r in region_summaries], share_picks, email_town_names,
                                                {r["name"]: SITE_BASE_URL + r["path"] for r in region_summaries}, winter_share), encoding="utf-8")  # items 433, 616, 719
    for i, issue in enumerate(issues):
        issue_dir = OUTPUT_DIR / "issues" / issue["date"]
        issue_dir.mkdir(parents=True, exist_ok=True)
        issue_friday, _issue_sat, issue_sunday = weekend_dates(datetime.strptime(issue["date"], "%Y-%m-%d").date())
        write_frozen_issue_card(  # item 436: written once, never overwritten
            OUTPUT_DIR / "og" / "issues" / f"{issue['date']}.png",
            format_date_range(issue_friday, issue_sunday),
            [{"title": t} for t in issue_picks(issue["html"])],
        )
        (issue_dir / "index.html").write_text(
            render_issue_page(
                issue, newer=issues[i - 1] if i > 0 else None, older=issues[i + 1] if i + 1 < len(issues) else None,
                newsletter=newsletter, analytics=analytics, town_names=email_town_names,  # item 613: the towns the email covers
                latest=issues[0],
            ),
            encoding="utf-8",
        )
    if issues:
        (OUTPUT_DIR / "issues" / "index.html").write_text(render_issues_index(issues, now, analytics, newsletter), encoding="utf-8")
        logger.info("Wrote %d archived issue(s) and the issues index", len(issues))
    join_dir = OUTPUT_DIR / "join"
    join_dir.mkdir(parents=True, exist_ok=True)
    recent_issue_url = f"{SITE_BASE_URL}issues/{issues[0]['date']}/" if issues else None
    (join_dir / "index.html").write_text(render_join_page(combined_email_sections, now, analytics, newsletter, hub_weekend_date_range or "", recent_issue_url), encoding="utf-8")
    logger.info("Wrote %s", join_dir / "index.html")
    holidays_dir = OUTPUT_DIR / "holidays"
    holidays_dir.mkdir(parents=True, exist_ok=True)
    outside_entries = load_just_outside(now.astimezone(LOCAL_TZ).date(), [{"name": c["region"]["name"], "lat": c["region"].get("lat"), "lon": c["region"].get("lon")} for c in regions])  # items 458/479
    menorah_lightings = select_menorah_lightings(holidays_entries, holiday_blocks_by_town, now.year)  # item 533
    light_displays = load_light_displays(now.astimezone(LOCAL_TZ).date(), TOWN_CENTRES)  # item 527
    (holidays_dir / "index.html").write_text(add_compilation_note(apply_thin_page(render_holidays_page(holidays_entries, now, analytics, newsletter, contact_email, outside=outside_entries, launch=launch_rate_on(sponsors_cfg.get("launch_rate"), current_list_size()), lights=light_displays, menorahs=menorah_lightings, shop_small=build_shop_small(combined_email_sections, now.astimezone(LOCAL_TZ).date()), skate=build_skate_line(combined_email_sections, now.astimezone(LOCAL_TZ).date(), skate_outdoor, regions)), "holidays/", hub_entry_count(holidays_entries) + len(light_displays) + len(menorah_lightings), thin_paths), [c["region"]["id"] for c in regions], SITE_BASE_URL + "holidays/", now), encoding="utf-8")
    logger.info("Wrote %s", holidays_dir / "index.html")
    for tot in trick_or_treat_entries:  # item 398: "Also at" dealers are hosts of the same event
        warm_found += warm_prospects.collect_hosts([e for e in tot.get("events") or [] if e.get("also_at")], tot["region_name"])
    try:  # item 416: measure the candidate towns without publishing them
        shadow_fetch_candidates({_norm_title(e["title"]) for sec in combined_email_sections for e in sec["weekend_events"]}, now)
    except Exception as exc:  # noqa: BLE001 - a measurement must never fail the site build
        logger.warning("Candidate-town shadow fetch failed: %s", exc)
    warm_registry = warm_prospects.update_registry(warm_prospects.load_registry(), warm_found + warm_prospects.issue_hosts(town_of=lambda t: next((r['region']['name'] for r in regions if r['region']['name'].lower() in t.lower()), '')), now.astimezone(LOCAL_TZ).date())
    warm_prospects.save_registry(warm_registry)
    try:  # item 391: the Warm section is refreshed at every build, in place
        prospects_path = ROOT / "OUTREACH_PROSPECTS.md"
        prospects_text = prospects_path.read_text(encoding="utf-8") if prospects_path.exists() else ""
        if prospects_text:
            prospects_path.write_text(warm_prospects.splice_section(prospects_text, warm_prospects.render_section(warm_registry, warm_prospects.venue_source_keys())), encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not refresh OUTREACH_PROSPECTS.md: %s", exc)
    try:  # item 413: the batch is rebuilt from the fresh registry at every build, so it can't lag a merge
        import outreach_batch

        outreach_batch.DISPLAY_TITLE = display_title
        outreach_batch.write_batch(warm_registry, now.astimezone(LOCAL_TZ))
    except Exception as exc:  # noqa: BLE001 - a prospects file must never fail a site build
        logger.warning("Could not refresh OUTREACH_BATCH.md: %s", exc)
    leaf_dir = OUTPUT_DIR / "leaf-pickup"
    leaf_dir.mkdir(parents=True, exist_ok=True)
    (leaf_dir / "index.html").write_text(render_leaf_pickup_page(leaf_entries, now, analytics, newsletter), encoding="utf-8")
    give_dir = OUTPUT_DIR / "give"
    give_dir.mkdir(parents=True, exist_ok=True)
    (give_dir / "index.html").write_text(add_compilation_note(apply_thin_page(render_give_page(give_entries, now, analytics, newsletter, [o for o in outside_entries if o.get("give_note")]), "give/", hub_entry_count(give_entries, "events", "drives", "volunteer"), thin_paths), [c["region"]["id"] for c in regions], SITE_BASE_URL + "give/", now), encoding="utf-8")
    camps = build_summer_camps(regions, now.astimezone(LOCAL_TZ).date())  # item 574
    camps_dir = OUTPUT_DIR / "summer-camps"
    camps_dir.mkdir(parents=True, exist_ok=True)
    (camps_dir / "index.html").write_text(apply_thin_page(render_summer_camps_page(camps, now, analytics, newsletter), "summer-camps/", camps["count"], thin_paths), encoding="utf-8")
    nye_dir = OUTPUT_DIR / "new-years-eve"  # item 446
    nye_dir.mkdir(parents=True, exist_ok=True)
    (nye_dir / "index.html").write_text(apply_thin_page(render_nye_page(nye_entries, now, analytics, newsletter), "new-years-eve/", hub_entry_count(nye_entries), thin_paths), encoding="utf-8")
    sensory_dir = OUTPUT_DIR / "sensory-friendly"  # item 502
    sensory_dir.mkdir(parents=True, exist_ok=True)
    (sensory_dir / "index.html").write_text(apply_thin_page(render_sensory_page(sensory_entries, now, analytics, newsletter), "sensory-friendly/", hub_entry_count(sensory_entries), thin_paths), encoding="utf-8")
    santa_dir = OUTPUT_DIR / "santa"
    santa_dir.mkdir(parents=True, exist_ok=True)
    (santa_dir / "index.html").write_text(add_compilation_note(apply_thin_page(render_santa_page(santa_entries, now, analytics, newsletter, {e["path"] for e in active_event_pages}, outside_entries, contact_email=contact_email), "santa/", hub_entry_count(santa_entries), thin_paths), [c["region"]["id"] for c in regions], SITE_BASE_URL + "santa/", now), encoding="utf-8")
    logger.info("Wrote %s", santa_dir / "index.html")

    for kind in THANKS_PAGES:
        thanks_dir = OUTPUT_DIR / "thanks" / kind
        thanks_dir.mkdir(parents=True, exist_ok=True)
        (thanks_dir / "index.html").write_text(
            render_thanks_page(kind, [{"id": r["id"], "name": r["name"]} for r in region_summaries], analytics), encoding="utf-8"
        )
    known_regions = {r.get("id") for r in region_summaries}
    for rid, short in SHORT_PATHS.items():
        if rid in known_regions:
            (OUTPUT_DIR / short).mkdir(parents=True, exist_ok=True)
            (OUTPUT_DIR / short / "index.html").write_text(render_short_redirect(rid), encoding="utf-8")

    for flyer_index, cfg_path in enumerate(sorted((CONFIG_DIR / "regions").glob("[!_]*.yaml"))):
        region_cfg = load_yaml(cfg_path)
        rid, town = region_cfg["region"]["id"], region_cfg["region"]["name"]
        examples = [e["title"] for e in region_cfg.get("evergreen", []) if e.get("title")][:3]
        for variant in flyer_variants(sponsors_cfg.get("print_placements")):
            base = OUTPUT_DIR / "print" / rid / variant["id"]
            for copies, sub in ((1, ""), (2, "half")):
                out = base / sub
                out.mkdir(parents=True, exist_ok=True)
                (out / "index.html").write_text(render_flyer(rid, town, examples, variant["campaign"], copies, EMAIL_TOWN_COLORS[flyer_index % len(EMAIL_TOWN_COLORS)][0]), encoding="utf-8")

    sitemap_urls = collect_sitemap_urls(region_summaries, issues, active_event_pages, is_leaf_pickup_season(now), is_give_season(now.astimezone(LOCAL_TZ).date()), nye_in_season(now.astimezone(LOCAL_TZ).date()), thin_paths)
    (OUTPUT_DIR / "sitemap.xml").write_text(build_sitemap_xml(region_summaries, now, issues, active_event_pages, thin_paths), encoding="utf-8")
    (OUTPUT_DIR / "robots.txt").write_text(build_robots_txt(), encoding="utf-8")
    (OUTPUT_DIR / "llms.txt").write_text(build_llms_txt(region_summaries, source_completeness, issues), encoding="utf-8")
    (OUTPUT_DIR / "events.json").write_text(
        build_events_json(events_json_groups, f"Upcoming events across every region — {SITE_NAME}", now), encoding="utf-8"
    )
    (OUTPUT_DIR / "llms-full.txt").write_text(build_llms_full_txt(llms_full_groups, weekend_date_range), encoding="utf-8")
    (OUTPUT_DIR / "CNAME").write_text(CUSTOM_DOMAIN + "\n", encoding="utf-8")
    bing_auth = bing_site_auth_xml(analytics.get("bing_site_auth") or "")
    if bing_auth:
        (OUTPUT_DIR / "BingSiteAuth.xml").write_text(bing_auth, encoding="utf-8")
    else:
        (OUTPUT_DIR / "BingSiteAuth.xml").unlink(missing_ok=True)
    indexnow_state = load_indexnow_key_state()
    indexnow_key = active_indexnow_key(indexnow_state)
    (OUTPUT_DIR / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, encoding="utf-8")
    # Retired key files stay published until the cut-off date, and permanently
    # once a probe finds one of them is the key Bing accepts (item 337).
    if now.astimezone(LOCAL_TZ).date() <= RETIRED_INDEXNOW_KEYS_UNTIL or indexnow_key != INDEXNOW_KEY:
        for old_key in RETIRED_INDEXNOW_KEYS:
            (OUTPUT_DIR / f"{old_key}.txt").write_text(old_key, encoding="utf-8")
    (OUTPUT_DIR / "feed.xml").write_text(build_feed_xml(feed_items, now, source_completeness), encoding="utf-8")
    logger.info("Wrote sitemap.xml, robots.txt, llms.txt, CNAME, feed.xml, and IndexNow key file")
    # Item 598: keep only this week's checks; always written, since build-digest.yml `git add`s it.
    cutoff = (now.astimezone(LOCAL_TZ).date() - timedelta(days=7)).isoformat()
    DATE_CHECKS_PATH.write_text(json.dumps({u: c for u, c in sorted(DATE_CHECKS.items()) if c.get("checked", "") >= cutoff}, indent=1) + "\n", encoding="utf-8")
    if as_of:  # item 553: a preview build never pings IndexNow or Bing, and stops here
        logger.info("AS_OF preview build: skipping IndexNow, Bing and health bookkeeping.")
        return
    og_dir = OUTPUT_DIR / "og"
    og_dir.mkdir(parents=True, exist_ok=True)
    og_images = build_og_images(region_summaries)
    for name, image in og_images.items():
        image.save(og_dir / f"{name}.png", "PNG")
    logger.info("Wrote %d Open Graph image(s) to %s", len(og_images), og_dir)
    # ROADMAP.md item 412: share images for the seasonal pages and for each /e/ page.
    tree_lines = [f"{h['region_name']} {h['tree']['label'].split(',')[0]}" for h in holidays_entries if h.get("tree") and h["tree"].get("label")]
    for name, image in build_page_og_images([r["name"] for r in region_summaries], tree_lines, now).items():
        image.save(og_dir / f"{name}.png", "PNG")
    (og_dir / "e").mkdir(parents=True, exist_ok=True)
    town_colors = {sec["region_url"]: EMAIL_TOWN_COLORS[i % len(EMAIL_TOWN_COLORS)][0] for i, sec in enumerate(combined_email_sections)}
    event_registry = load_event_page_registry()
    for path, entry in event_registry.items():
        render_event_og_image(entry, town_colors.get(entry.get("region_url") or "")).save(OUTPUT_DIR / "og" / (path.rstrip("/") + ".png"), "PNG")
    # ROADMAP.md items 278 and 216: the weekly ad and social images.
    for name, image in build_weekly_cards(combined_email_sections, hub_weekend_date_range or "").items():
        image.save(og_dir / f"{name}.png", "PNG")
        logger.info("Wrote weekly card %s (%dx%d)", name, *image.size)
    # ROADMAP.md item 344: the Halloween ad creatives, regenerated each build from the page's own data.
    ads = build_tot_ads(trick_or_treat_entries, now)
    if ads:
        ads_dir = OUTPUT_DIR / "ads"
        ads_dir.mkdir(parents=True, exist_ok=True)
        for name, image in ads.items():
            image.save(ads_dir / f"{name}.png", "PNG")
            logger.info("Wrote Halloween ad %s (%dx%d)", name, *image.size)
    pins_today = region_local_date(regions[0]["region"], now)
    pins_friday, _pins_sat, pins_sunday = weekend_dates(weekend_reference_date(now.astimezone(ZoneInfo(regions[0]["region"].get("timezone") or "America/Chicago"))))
    (OUTPUT_DIR / "pins.xml").write_text(
        build_pins_xml(
            pins_groups,
            pins_friday,
            format_date_range(max(pins_friday, pins_today), pins_sunday),
            now,
            {name: (og_dir / f"{name}.png").stat().st_size for name in og_images},
            is_trick_or_treat_season(now),
        ),
        encoding="utf-8",
    )
    logger.info("Wrote pins.xml")
    # ROADMAP.md item 304: one weekly, Nextdoor-ready feed per town.
    weekly_history = load_weekly_feed_history()
    weekly_range = format_date_range(max(pins_friday, pins_today), pins_sunday)
    weekly_image_path = og_dir / "weekly-square.png"
    for section in combined_email_sections:
        region_id = section["region_url"].rstrip("/").rsplit("/", 1)[-1]
        image_name = "weekly-square" if weekly_image_path.exists() else region_id
        image_file = og_dir / f"{image_name}.png"
        image = {"url": f"{SITE_BASE_URL}og/{image_name}.png", "length": image_file.stat().st_size} if image_file.exists() else None
        item = build_weekly_item(region_id, section["region_name"], section["weekend_events"], pins_friday, weekly_range, now, image)
        if item:
            record_weekly_feed_item(weekly_history, region_id, item)
        items = weekly_history.get(region_id, [])
        if items:
            (OUTPUT_DIR / region_id).mkdir(parents=True, exist_ok=True)
            (OUTPUT_DIR / region_id / "weekly.xml").write_text(
                build_weekly_feed_xml(section["region_name"], region_id, items, now), encoding="utf-8"
            )
    WEEKLY_FEED_HISTORY_PATH.write_text(json.dumps(weekly_history, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    unique_links = sorted({(c["region"], c["url"]) for c in link_candidates})
    LINK_CANDIDATES_PATH.write_text(
        json.dumps({"links": [{"region": r, "url": u} for r, u in unique_links]}, indent=1) + "\n", encoding="utf-8"
    )
    logger.info("Wrote weekly.xml feeds for %d town(s)", sum(1 for v in weekly_history.values() if v))
    icons_dir = OUTPUT_DIR / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)
    for size, image in build_app_icons().items():
        image.save(icons_dir / f"icon-{size}.png", "PNG")
    (OUTPUT_DIR / "manifest.webmanifest").write_text(build_web_manifest(), encoding="utf-8")
    logger.info("Wrote manifest.webmanifest and %d app icon(s) to %s", len(APP_ICON_SIZES), icons_dir)
    indexnow_outcome: dict = {}
    indexnow_urls, indexnow_current = changed_indexnow_urls(sitemap_urls, load_indexnow_hashes(), OUTPUT_DIR)
    if indexnow_urls:
        indexnow_ok = submit_indexnow(
            host=CUSTOM_DOMAIN,
            key=indexnow_key,
            key_location=f"{SITE_BASE_URL}{indexnow_key}.txt",
            urls=indexnow_urls,
            outcome=indexnow_outcome,
        )
        indexnow_outcome["key_suffix"] = indexnow_key[-4:]
        if not indexnow_ok and indexnow_outcome.get("status") == 403 and indexnow_key == INDEXNOW_KEY:
            # Item 337: one extra request under each retired key, then back off a week.
            probe_retired_indexnow_keys(indexnow_state, now)
        if indexnow_ok:
            INDEXNOW_HASHES_PATH.write_text(json.dumps(indexnow_current, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    else:
        indexnow_ok = True
        indexnow_outcome = {"status": None, "error": None, "skipped": "no page changed since the last accepted submission"}
        logger.info("IndexNow: no page changed since the last accepted submission; nothing sent.")
    record_indexnow_outcome(INDEXNOW_LOG_PATH, now, len(indexnow_urls), indexnow_ok, indexnow_outcome)
    # Items 340 and 347: Bing's own URL Submission API, only when the owner has set the secret.
    bing_key = os.environ.get("BING_WEBMASTER_API_KEY", "").strip()
    if not BING_HASHES_PATH.exists():  # build-digest.yml `git add`s this path, so it must always exist
        BING_HASHES_PATH.write_text("{}\n", encoding="utf-8")
    if bing_key:
        bing_changed, bing_current = changed_indexnow_urls(sitemap_urls, load_indexnow_hashes(BING_HASHES_PATH), OUTPUT_DIR)
        bing_outcome: dict = {}
        if bing_changed:
            sent = submit_bing_urls(
                SITE_BASE_URL.rstrip("/"), bing_key, order_bing_urls(bing_changed, now, [r["id"] for r in region_summaries]), outcome=bing_outcome,
            )
            bing_hashes = load_indexnow_hashes(BING_HASHES_PATH)
            bing_hashes.update({u: bing_current[u] for u in sent if u in bing_current})
            BING_HASHES_PATH.write_text(json.dumps(bing_hashes, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            record_indexnow_outcome(INDEXNOW_LOG_PATH, now, len(bing_changed), bool(sent), bing_outcome)
        else:
            logger.info("Bing URL submission: no page changed since the last accepted submission.")
    else:
        logger.info("Bing URL submission skipped: BING_WEBMASTER_API_KEY is not set.")
    if total_events:
        logger.info(
            "TOTAL structured-date coverage: %d/%d events (%.0f%%) have a machine-readable start date",
            total_dated, total_events, 100 * total_dated / total_events,
        )

    write_weekend_signal(weekend_event_counts, now)

    save_source_health(source_health)
    save_source_horizons(source_horizons)
    for line in detect_dated_drops(SOURCE_DATED, DATED_EXEMPT):  # item 701: logged, never fails the build
        logger.warning("Source lost its dates: %s", line)
    if not os.environ.get(AS_OF_ENV, "").strip():
        SOURCE_CHECKED_PATH.write_text(json.dumps(SOURCE_CHECKED, indent=0, sort_keys=True) + "\n", encoding="utf-8")  # item 776
        SOURCE_DATED_PATH.write_text(json.dumps(SOURCE_DATED, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    for line in detect_short_horizons(source_horizons):  # item 468: logged, never fails the build
        logger.warning("Source horizon short: %s", line)
    save_transport_failures(transport_failures)
    save_failure_window(failure_window)
    save_transport_failure_details(transport_failure_details)
    save_weekend_history(weekend_history)
    write_source_completeness(source_completeness["reporting"], source_completeness["expected"], now)
    logger.info(
        "Source completeness: %d of %d configured sources reported.",
        source_completeness["reporting"], source_completeness["expected"],
    )
    # ROADMAP.md item 181 (forty-third research pass): logged, not
    # build-failing like the checks below - real, current
    # data/source_health.json already has exactly the 5 sources this
    # check is designed to catch (confirmed by the research pass that
    # asked for it), and send-newsletter.yml's "Build digest" step has
    # no `continue-on-error`/`if: always()` on the step after it. A
    # build-failing version of this check right now would deterministically
    # block the very next scheduled send (2026-09-23) on a condition
    # this loop cannot fix without real network access to diagnose the
    # five real URLs. The diagnostic value is in the log line existing
    # at all, not in stopping the build over a gap that needs a
    # separate pass with real network to close.
    for key in detect_missing_sources(regions, source_health):
        logger.warning(
            "Source never recorded: %s is configured but has never once appeared in source_health.json - a permanent transport failure, invisible to every regression check.",
            key,
        )
    for key in detect_chronic_transport_failures(transport_failures):
        # ROADMAP.md item 185 (forty-fourth research pass): a nonzero
        # transport streak means this source's source_health.json count
        # is, by definition, not a current reading - it's the last value
        # recorded before transport failures started, frozen there by
        # item 55's own "skip rather than record a misleading 0" rule.
        # Item 179 was written from exactly one of these stale numbers
        # without knowing it was stale. Naming the frozen count alongside
        # the streak here is what makes that visible at the point anyone
        # would read it, instead of requiring a cross-reference against
        # this file to discover it.
        stale_history = source_health.get(key)
        stale_note = f" (source_health.json still shows a stale {stale_history[-1]} from before the failures began)" if stale_history else ""
        # ROADMAP.md item 185's own "what to build" list, second bullet:
        # the *kind* of failure, not just that one is happening - "403 on
        # every request" and "DNS does not resolve" used to record
        # identically. Absent (empty dict) reads as "unknown" rather than
        # a crash - e.g. an existing data/source_transport_failures.json
        # entry from before this detail file existed.
        detail = transport_failure_details.get(key) or {}
        detail_note = (
            f" Last failure: {detail['exception_class']}"
            + (f" (HTTP {detail['status_code']})" if detail.get("status_code") else "")
            + "."
            if detail.get("exception_class")
            else ""
        )
        logger.warning(
            "Source chronic transport failure: %s has failed transport on %d+ consecutive builds.%s%s",
            key, transport_failures[key], stale_note, detail_note,
        )

    # ROADMAP.md item 194: sources that fail often without being down right
    # now, which the streak check above cannot represent, and groups of
    # sources that fail on exactly the same builds. Non-blocking, like the
    # streak warning: the log line existing is the signal.
    for key, failures, builds in detect_flapping_sources(failure_window):
        logger.warning(
            "Source flapping: %s failed transport on %d of its last %d builds without being down now (last good copy: item 262 covers the reader; the cause is still open).",
            key, failures, builds,
        )
    for group in detect_lockstep_failures(failure_window):
        logger.warning(
            "Lockstep transport failures: %s failed on exactly the same builds - one shared cause (the runner's egress, a shared CDN, per-IP rate limiting), not %d separate ones.",
            ", ".join(group), len(group),
        )

    # ROADMAP.md item 186 (forty-fourth research pass): non-blocking for
    # the same reason item 181/185's own checks above are - Des Plaines
    # and Palatine are *already* at their threshold right now, and a
    # build-failing version would deterministically fail every build
    # (including send-newsletter.yml's own, which has no
    # continue-on-error/if: always() on this step) until item 182's
    # remaining feed-discovery work lands for those two regions, which
    # needs real network access this loop doesn't have.
    for region_id in detect_zero_weekend_regions(weekend_history):
        logger.warning(
            "Region zero weekend contribution: %s has recorded 0 weekend events for %d+ consecutive builds despite being otherwise healthy.",
            region_id, ZERO_WEEKEND_ALERT_THRESHOLD,
        )

    missing_sources = list(detect_missing_sources(regions, source_health))
    # Item 629 follow-up (Dec 6): a source marked `may_be_empty: true` (RunSignup's
    # races within 60 days, empty all winter) is never a regression for reaching 0.
    may_be_empty = {f"{c['region']['id']}:{src['name']}" for c in regions for src in c.get("sources") or [] if src.get("may_be_empty")}
    regressions = [k for k in detect_source_regressions(source_health) if k not in may_be_empty]
    truncated = detect_truncated_sources(source_health, caps=SOURCE_ITEM_CAPS, reach=SOURCE_CAP_REACH)
    newly_broken = [k for k in detect_newly_broken_sources(source_health) if k not in may_be_empty]
    if not os.environ.get(AS_OF_ENV, "").strip():  # item 782
        write_build_alarms(build_alarm_list(regressions, truncated, newly_broken, missing_sources), now)
    if regressions or truncated or newly_broken:
        # Deliberately fails the build *after* every other file above is
        # already written to disk (ROADMAP.md Phase 11 #51) - the
        # workflow's commit step still runs with `if: always()` so the
        # site keeps publishing and source_health.json keeps accumulating
        # real history either way. What actually changes is the job's own
        # conclusion: a real GitHub Actions failure, which GitHub emails
        # the owner about at no cost and with no new service to run. That
        # alert is the point - a source that normally returns real events
        # and just returned zero is a silent scraper death, not a normal
        # fail-soft empty section (which this never flags: a source whose
        # own trailing median is already 0 is left alone).
        for key in regressions:
            logger.error(
                "Source health regression: %s just returned 0 items despite a positive trailing history - likely a silently broken scraper, not a normal empty week.",
                key,
            )
        # ROADMAP.md item 180 (forty-second research pass): the two gaps
        # item 51's original check didn't know about. Truncation isn't
        # transition-gated - it fires on every build a source stays
        # pinned at the cap, since that's an ongoing condition worth
        # continued attention until fixed, not a one-time event like a
        # source dying.
        for key in truncated:
            logger.error(
                "Source truncation: %s has returned exactly the %d-item cap on its last 3 builds - likely being cut off, not coincidentally exhausted at the same number every time.",
                key, MAX_ITEMS_PER_SOURCE,
            )
        # Transition-gated (fires once, on the build the third consecutive
        # zero lands) - a source already fully aged into all-zero history
        # (the four known Mount Prospect village sources, items 161/179)
        # won't re-trigger this every build going forward.
        for key in newly_broken:
            logger.error(
                "Source newly broken: %s has returned 0 items on 3 consecutive builds - broken, not a normal quiet week.",
                key,
            )
        # ROADMAP.md item 782: data-quality alarms never block the send. They go to
        # data/build_alarms.json (written above), which the workflow watchdog turns into one issue.


if __name__ == "__main__":
    main()
