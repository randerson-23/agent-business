"""Fail-soft fetchers for Within Ten.

Each fetch_* function returns a list of dicts with keys:
    title, detail, url, date (optional, ISO string or None)

Any network/parsing error is caught and logged; callers never see a crash,
so one broken source never breaks the digest build. The event/news fetchers
(fetch_rss, fetch_ics, fetch_html_events) return `None` on that caught
failure rather than `[]`, distinct from a real `[]` (the fetch succeeded
and genuinely found nothing) - ROADMAP.md Phase 11 #55: a 403 or a timeout
is a different, softer signal than "worked, found zero," and build_digest.py's
source-health tracking (item 51) needs that distinction to avoid flagging a
transient block as a dead scraper. Every caller still treats `None` the
same as `[]` for rendering purposes - only the health tracker cares.
fetch_weather is unaffected (still `[]` on failure); it isn't part of
source-health tracking.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlsplit
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger("fetchers")

# ROADMAP.md item 161: was "60056Weekly/1.0", pointing at the GitHub repo -
# a stale name from before the "Within Ten" pivot, and the wrong link to
# hand a civic source asking who's hitting their site: a repo tells a
# reader nothing about what's requesting their calendar, where the live
# site does.
REQUEST_TIMEOUT = 15
USER_AGENT = "WithinTen/1.0 (+https://withintenmiles.com/)"
# ROADMAP.md item 192 (forty-fifth research pass): six chronic 403s, and
# the standard remedy for that - a spoofed browser UA, matched Client
# Hints, a disguised TLS fingerprint - is explicitly rejected here. Item
# 161 deliberately made this UA *identifying* so a civic source can see
# who's asking, and item 152's whole play is asking those same
# organizations for a link-back; pretending to be Chrome to get past a
# village's block would quietly trade that away for six feeds. `requests`
# on its own sends only User-Agent, Accept: */* and Accept-Encoding - a
# real browser also sends a specific Accept and an Accept-Language, and
# their absence alone is enough to trip some CMS bot filters. Adding the
# two is being a complete, well-formed client, not spoofing one - the UA
# stays truthful and identifying either way.
REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
# ROADMAP.md item 178 (forty-second research pass): was 6, and every
# live source in data/source_health.json's real trailing history
# returned exactly 6 on every recorded build - not a coincidence about
# twenty different civic calendars, but this constant truncating each
# feed to its first six entries before build_digest.py's own date-window
# filtering (weekend_dates/filter_events_by_dates, filter_past_events)
# ever runs. A library publishing forty programmes a month contributed
# six of them; the weekend window was starved by truncation, not by
# quiet towns or broken sources.
#
# The fix this item asked for: gather across a date horizon and let the
# window select, rather than truncating by count first. fetch_ics
# already filters to upcoming-only (date >= today) before this limit
# ever applies, so raising it there directly implements "the window
# selects." fetch_rss and fetch_html_events have no per-item date
# ordering to exploit the same way, so this cap is their only real
# bound - raised here to the "a few hundred" runaway-guard size item
# 178 asked for (matching the existing FEED_MAX_ITEMS = 50 precedent
# for this file's own RSS *output*, sized up since 50 was tuned for a
# site-wide feed, not one civic source) rather than removed outright,
# so one pathological feed still can't dominate a region page or blow
# up build time.
#
# Raised again to 500 the same day (item 180's own truncation detector,
# built specifically to catch this class of problem, caught it for
# real on its very first live run): Arlington Heights Memorial
# Library and Mount Prospect Public Library both landed on exactly 200
# for 3 consecutive real builds - genuinely more content than 200 was
# assumed to comfortably cover, not a coincidence, confirmed the same
# way item 178 was originally confirmed (real data/source_health.json
# history, not guessed). AHML's Drupal calendar in particular is
# exactly the kind of source this can recur for: many real weekly-
# recurring sessions (confirmed real content, not chrome - see item
# 178's own write-up), each its own detail link, accumulating for as
# far forward as the calendar's own window extends. 500 is still "a
# few hundred," not unbounded - the real, not-yet-attempted fix stays
# what item 178 originally proposed: bound by date horizon inside the
# fetcher itself (fetch_rss and fetch_html_events have no per-item
# date ordering to do that with yet), not by raising this number again
# each time a real source outgrows it.
MAX_ITEMS_PER_SOURCE = 500


def _unescape_ics_text(value: str) -> str:
    """Unescape RFC 5545 TEXT values (SUMMARY/DESCRIPTION).

    ICS exports escape commas, semicolons, backslashes, and encode
    newlines as the two literal characters `\\n` - left as-is, these show
    up verbatim as "\\n" in rendered cards instead of a line break/space.
    """
    unescaped = (
        value.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )
    return " ".join(unescaped.split())


def _is_retryable(exc: Exception) -> bool:
    """ROADMAP.md item 195: retry only a *transient* failure - a connect/
    read timeout (the request never reached the application, or the
    application never answered in time) or a 5xx (the server's own
    problem, not this request's). Deliberately excludes 403/404: item
    192 already established those are a permissions question and a
    config question respectively, and hammering a civic host that
    already said no with more identical requests is exactly the
    behaviour that gets a polite, identifying bot blocked for good.
    """
    if isinstance(exc, (requests.ConnectTimeout, requests.ReadTimeout)):
        return True
    if isinstance(exc, requests.HTTPError):
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        return status_code is not None and 500 <= status_code < 600
    return False


# ROADMAP.md item 194 (forty-sixth research pass): three park district
# sources traced build-by-build alternated 0/1/0/1 in perfect lockstep -
# a source failing exactly every other build never exceeds a streak of
# 1 against CONSECUTIVE_TRANSPORT_FAILURE_ALERT_THRESHOLD = 3, so no
# detector in this repo (items 180/181/185) could ever flag it. Item 195
# named the actual fix: fetchers.py made one attempt at REQUEST_TIMEOUT
# and gave up, so a single transient ConnectTimeout dropped a source's
# entire inventory for that build - not a monitoring gap, a missing
# retry. 3 total attempts, short exponential backoff (1s, 2s) - enough
# to ride out a one-build network blip without turning a real,
# persistent outage into a much longer hang: worst case per source is
# bounded (3 * REQUEST_TIMEOUT + backoff), never unbounded.
RETRY_ATTEMPTS = 3
RETRY_BACKOFF_BASE_SECONDS = 1.0


def _get(url: str) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            resp = requests.get(
                url,
                timeout=REQUEST_TIMEOUT,
                headers=REQUEST_HEADERS,
            )
            resp.raise_for_status()
            if attempt > 1:
                # A source that needs a retry every build is a different
                # fact from one that never does (item 194's rate
                # tracking wants this signal) - logged, not yet recorded
                # to a file, since no consumer reads it as data today.
                logger.info("Fetch succeeded for %s after %d attempt(s).", url, attempt)
            return resp
        except Exception as exc:  # noqa: BLE001 - re-raised below when not retryable
            last_exc = exc
            if attempt == RETRY_ATTEMPTS or not _is_retryable(exc):
                raise
            backoff = RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
            logger.info(
                "Transient fetch failure for %s (%s), retrying (%d/%d) in %.1fs.",
                url, type(exc).__name__, attempt + 1, RETRY_ATTEMPTS, backoff,
            )
            time.sleep(backoff)
    raise last_exc  # pragma: no cover - loop above always returns or raises


def _record_failure(exc: Exception, failure_info: dict | None) -> None:
    """Populate `failure_info` (if the caller passed one) with the kind of
    transport failure this was (ROADMAP.md item 185, forty-fourth
    research pass): a chronic 403 and a chronic DNS failure both
    currently collapse into the same bare streak count in
    build_digest.py's own tracking, and "what kind of failure" is the
    first real diagnostic question item 185 named. `status_code` is only
    ever populated for an HTTP error with a real response (`requests.
    HTTPError`); a `ConnectionError`/`Timeout`/`ProxyError` never got a
    response at all, so it stays `None` there - itself a real signal,
    not a gap.
    """
    if failure_info is None:
        return
    failure_info["exception_class"] = type(exc).__name__
    response = getattr(exc, "response", None)
    failure_info["status_code"] = getattr(response, "status_code", None)


def fetch_rss(
    url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, **_ignored
) -> list[dict] | None:
    """Parse a standard RSS 2.0 feed using only the stdlib XML parser.

    Returns `None` on a transport/parse failure (network error, bad XML) -
    distinct from a real `[]`, which means the fetch succeeded and simply
    found nothing (ROADMAP.md Phase 11 #55). A 403, a timeout, and a
    silently-broken feed all used to collapse into the same empty list,
    which is exactly right for the digest build (never crash, never show
    a wrong page) and exactly wrong for source-health tracking (a
    transient block looks identical to a source that's actually died).
    Callers that just want events still treat `None` as `[]`; only the
    health tracker in build_digest.py cares about the distinction.

    `failure_info`, if given, gets the exception class/status code on
    failure (ROADMAP.md item 185) - see `_record_failure`.
    """
    try:
        resp = _get(url)
        root = ET.fromstring(resp.content)
        items = []
        for item in root.findall("./channel/item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            description = (item.findtext("description") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip() or None
            if not title:
                continue
            items.append(
                {
                    "title": title,
                    "detail": description,
                    # RSS's own spec says <link> should already be
                    # absolute, but this is a no-op on one that already
                    # is - cheap insurance against the same relative-href
                    # bug fetch_html_events had (a page-relative link
                    # meant for that site's own domain, not this one's).
                    "url": _resolve_url(resp.url, link),
                    "date": pub_date,
                }
            )
        return items
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("RSS fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        return None


_REVIZE_NEWS_DATE_FORMATS = ("%b %d, %Y", "%B %d, %Y")


def _parse_revize_news_date(raw: str) -> datetime | None:
    for fmt in _REVIZE_NEWS_DATE_FORMATS:
        try:
            return datetime.strptime(raw.strip(), fmt)
        except ValueError:
            continue
    return None


def fetch_revize_news_json(
    url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, **_ignored
) -> list[dict] | None:
    """Read a Revize CMS site's published news list (ROADMAP.md item 192).

    The Village of Mount Prospect moved to Revize, which renders its news
    page in JavaScript from `_includes_/published/news_list.json`: an object
    keyed by article ID, each value carrying `title`, `date` ("Oct 1,
    2026"), a site-relative `link` and an HTML `brief`. Found by the
    URL-probe workflow (round 9, 2026-10-02). The list keeps stale items
    (a November 2025 update sat beside October 2026 ones), so items are
    sorted newest first before `limit` applies. Same `None`-on-failure
    contract as fetch_rss.
    """
    try:
        resp = _get(url)
        data = json.loads(resp.content)
        records = list(data.values()) if isinstance(data, dict) else list(data)
        items = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            title = html.unescape(str(rec.get("title") or "")).strip()
            if not title:
                continue
            raw_date = str(rec.get("date") or "").strip()
            brief = html.unescape(re.sub(r"<[^>]+>", " ", str(rec.get("brief") or "")))
            items.append(
                {
                    "title": title,
                    "detail": " ".join(brief.split()),
                    "url": _resolve_url(resp.url, str(rec.get("link") or "")),
                    "date": raw_date or None,
                    "_sort": _parse_revize_news_date(raw_date) if raw_date else None,
                }
            )
        items.sort(key=lambda i: i["_sort"] or datetime.min, reverse=True)
        for item in items:
            del item["_sort"]
        return items[:limit]
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Revize news JSON fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        return None


def fetch_localist(
    url: str,
    limit: int = MAX_ITEMS_PER_SOURCE,
    *,
    failure_info: dict | None = None,
    exclude_patterns: list[str] | None = None,
    max_per_week: int | None = None,
    **_ignored,
) -> list[dict] | None:
    """A Localist calendar's public JSON API (ROADMAP.md item 286), e.g. Harper
    College's `events.harpercollege.edu/api/2/events?days=45&pp=100&type[]=128837`.
    Filtering by event type happens in the URL, at the source. A second guard
    drops titles matching `exclude_patterns` (class, registration, deadline...),
    and `max_per_week` keeps at most that many events per ISO week so one
    campus calendar cannot crowd out a town's village and library. Dates are
    emitted as wall-clock `YYYYMMDDTHHMMSS` (Localist already returns local
    time), or `YYYYMMDD` for all-day events. Same `None`-on-failure contract as
    fetch_rss."""
    try:
        resp = _get(url)
        data = json.loads(resp.content)
        excludes = [re.compile(p, re.IGNORECASE) for p in exclude_patterns or []]
        items = []
        for wrapper in data.get("events", []):
            ev = wrapper.get("event") if isinstance(wrapper, dict) else None
            if not isinstance(ev, dict):
                continue
            title = html.unescape(str(ev.get("title") or "")).strip()
            if not title or any(p.search(title) for p in excludes):
                continue
            for inst_wrapper in ev.get("event_instances") or []:
                inst = inst_wrapper.get("event_instance") if isinstance(inst_wrapper, dict) else None
                start = str((inst or {}).get("start") or "")
                m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}):(\d{2}))?", start)
                if not m:
                    continue
                all_day = bool(inst.get("all_day")) or m.group(4) is None
                raw = "".join(m.group(1, 2, 3)) + ("" if all_day else "T" + "".join(m.group(4, 5, 6)))
                items.append(
                    {
                        "title": title,
                        "detail": " ".join(html.unescape(str(ev.get("description_text") or "")).split()),
                        "url": str(ev.get("localist_url") or ev.get("url") or ""),
                        "date": raw,
                        "_week": datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).isocalendar()[:2],
                    }
                )
        items.sort(key=lambda i: i["date"])
        kept, per_week = [], {}
        for item in items:
            week = item.pop("_week")
            if max_per_week is not None and per_week.get(week, 0) >= max_per_week:
                continue
            per_week[week] = per_week.get(week, 0) + 1
            kept.append(item)
        return kept[:limit]
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Localist fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        return None


def unfold_ics_lines(text: str) -> list[str]:
    """ROADMAP.md item 593: RFC 5545 section 3.1 folds long lines at 75 octets;
    a line starting with a space or tab continues the one before it."""
    out: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and out:
            out[-1] += raw[1:]
        else:
            out.append(raw)
    return out


def _ics_property(line: str) -> tuple[str, str]:
    """("SUMMARY", value) from "SUMMARY:x" or "SUMMARY;LANGUAGE=en:x"."""
    head, sep, value = line.partition(":")
    if not sep:
        return "", ""
    return head.split(";", 1)[0].strip().upper(), value


def fetch_ics(
    url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, **_ignored
) -> list[dict] | None:
    """Minimal ICS (iCalendar) VEVENT parser, upcoming events only.

    Deliberately dependency-free: handles the common single-line
    SUMMARY/DTSTART/URL fields that most municipal calendar exports use.

    Returns `None` on a transport/parse failure, distinct from a real
    `[]` (fetched fine, nothing upcoming) - see fetch_rss's docstring for
    why (ROADMAP.md Phase 11 #55). `failure_info` - see fetch_rss.
    """
    try:
        # `webcal://` is a hint for calendar apps to subscribe, not a real
        # transport - every ICS export that publishes it also serves the
        # same file over https. requests has no adapter for webcal://, so
        # translate it or every fetch here silently no-ops.
        if url.startswith("webcal://"):
            url = "https://" + url[len("webcal://"):]
        resp = _get(url)
        text = resp.text
        events = []
        current: dict = {}
        now = datetime.now(timezone.utc)
        for line in unfold_ics_lines(text):
            line = line.strip()
            if line == "BEGIN:VEVENT":
                current = {}
                continue
            if line == "END:VEVENT":
                if current.get("title"):
                    events.append(current)
                current = {}
                continue
            name, value = _ics_property(line)
            if name == "SUMMARY":
                current["title"] = _unescape_ics_text(value.strip())
            elif name == "DESCRIPTION":
                current["detail"] = _unescape_ics_text(value.strip())
            elif name == "URL":
                current["url"] = value.strip()
            elif name == "UID":
                current["uid"] = value.strip()  # ROADMAP.md item 593: for a source's event_page_url
            elif name == "DTSTART":
                current["date"] = value.strip()
                current["_sort_key"] = value.strip()
            elif name == "DTEND":
                # ROADMAP.md item 463: the source's own end, for calendar links.
                current["end_date"] = value.strip()
            elif name == "STATUS":
                # ROADMAP.md item 504: CANCELLED / TENTATIVE / CONFIRMED.
                current["status"] = value.strip().upper()

        def is_upcoming(ev: dict) -> bool:
            raw = ev.get("_sort_key")
            if not raw:
                return True
            try:
                date_part = raw[:8]
                parsed = datetime.strptime(date_part, "%Y%m%d").replace(
                    tzinfo=timezone.utc
                )
                return parsed >= now.replace(hour=0, minute=0, second=0, microsecond=0)
            except ValueError:
                return True

        upcoming = [e for e in events if is_upcoming(e)]
        upcoming.sort(key=lambda e: e.get("_sort_key") or "")
        limited = upcoming[:limit]
        for e in limited:
            e.pop("_sort_key", None)
            e.setdefault("detail", "")
            e.setdefault("url", "")
            # Same defensive resolution as fetch_rss/fetch_html_events - a
            # no-op if the ICS export's URL field is already absolute.
            # Resolved only after slicing to limit, and against resp.url
            # (the URL actually served, after redirects) rather than the
            # pre-fetch url, which would resolve against the wrong host
            # if this source ever moves behind a redirect.
            # Item 593: an event with no URL of its own stays without one,
            # never the feed file (a calendar download); the build links
            # the source's calendar page instead.
            e["url"] = _resolve_url(resp.url, e["url"]) if e["url"] else ""
        return limited
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("ICS fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        return None



# ROADMAP.md item 465: The Events Calendar (WordPress "tribe_events") sources.
# The list-view iCal export only carries the list's first page, so a park
# district's December was invisible. Read the plugin's REST route by date
# range instead, then the month iCal exports, then the old export.
TRIBE_WINDOW_DAYS = 75
TRIBE_PAGE_CAP = 6
TRIBE_MONTHS = 3
_TAGS = re.compile(r"<[^>]+>")


def _tribe_base(url: str) -> str:
    parts = urlsplit(url.replace("webcal://", "https://", 1))
    return f"https://{parts.netloc}"


def _tribe_text(value) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAGS.sub(" ", str(value or "")))).strip()


def _tribe_stamp(value: str, all_day: bool) -> str | None:
    """"2026-12-12 10:00:00" -> "20261212T100000" (or "20261212" all day),
    the iCal shapes the rest of the pipeline already parses."""
    try:
        dt = datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.strftime("%Y%m%d") if all_day else dt.strftime("%Y%m%dT%H%M%S")


def _tribe_rest(base: str, today: date, limit: int) -> list[dict] | None:
    end = today + timedelta(days=TRIBE_WINDOW_DAYS)
    url = f"{base}/wp-json/tribe/events/v1/events?start_date={today.isoformat()}&end_date={end.isoformat()}&per_page=50"
    items: list[dict] = []
    for _page in range(TRIBE_PAGE_CAP):
        resp = _get(url)
        data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            return None if not items else items
        for ev in data["events"]:
            all_day = bool(ev.get("all_day"))
            start = _tribe_stamp(ev.get("start_date"), all_day)
            if not (ev.get("title") and start):
                continue
            item = {"title": _tribe_text(ev["title"]), "detail": _tribe_text(ev.get("description") or ev.get("excerpt")), "url": str(ev.get("url") or ""), "date": start}
            if isinstance(ev.get("event_status") or ev.get("status"), str):  # item 504: the plugin's Event Status field, when present
                status = str(ev.get("event_status") or "").strip().lower()
                if status in ("canceled", "cancelled", "postponed", "rescheduled"):
                    item["status"] = status.upper()
            finish = _tribe_stamp(ev.get("end_date"), False)
            if finish:
                if all_day:  # the plugin's end is the last day's 23:59:59; the iCal form is exclusive
                    finish = (datetime.strptime(finish[:8], "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
                item["end_date"] = finish
            items.append(item)
        nxt = _same_site_next(data.get("next_rest_url"), base)
        page_no = _page + 1
        if not nxt and isinstance(data.get("total_pages"), int) and data["total_pages"] > page_no:
            # Item 744 follow-up: a site that reports total_pages but no next link.
            first = f"{base}/wp-json/tribe/events/v1/events?start_date={today.isoformat()}&end_date={end.isoformat()}&per_page=50"
            nxt = f"{first}&page={page_no + 1}"
        if not nxt or len(items) >= limit:
            break
        url = nxt
    return items[:limit]


def _same_site_next(nxt, base: str) -> str | None:
    """Item 744 follow-up: the REST route's next page, followed when it is on
    the same site even if the plugin wrote it with http:// or without www."""
    if not nxt:
        return None
    try:
        parts, own = urlsplit(str(nxt)), urlsplit(base)
    except ValueError:
        return None
    host = lambda h: (h or "").lower().removeprefix("www.")  # noqa: E731
    if host(parts.netloc) != host(own.netloc):
        return None
    return f"{base}{parts.path}" + (f"?{parts.query}" if parts.query else "")


def _tribe_months(base: str, today: date, limit: int) -> tuple[list[dict] | None, dict | None]:
    """The month iCal exports for this month and the next TRIBE_MONTHS-1.
    Returns (events, None) when at least one month answered, else (None, the
    first month's failure_info). Stops after the first month if it fails."""
    combined, seen, any_ok, first_error = [], set(), False, None
    signatures: set = set()
    first = today.replace(day=1)
    for i in range(TRIBE_MONTHS):
        month = (first.month - 1 + i) % 12 + 1
        year = first.year + (first.month - 1 + i) // 12
        info: dict = {}
        got = fetch_ics(f"{base}/events/month/{year:04d}-{month:02d}/?ical=1", limit, failure_info=info)
        if got is None:
            first_error = first_error or info
            if i == 0:
                return None, first_error  # the host refused or is down: don't try the other months
            continue
        any_ok = True
        signature = tuple(sorted((str(ev.get("title")), str(ev.get("date"))) for ev in got))
        if signature and signature in signatures:
            # The site ignored the month and sent the same list again: the
            # month exports can't reach further ahead, so try the other routes.
            return None, None
        signatures.add(signature)
        for ev in got:
            key = (ev.get("title"), ev.get("date"))
            if key not in seen:
                seen.add(key)
                combined.append(ev)
    if not any_ok or not combined:  # nothing parsed (an HTML page, an empty export): try the other routes
        return None, first_error
    combined.sort(key=lambda e: str(e.get("date") or ""))
    return combined[:limit], None


def _is_connection_failure(info: dict | None) -> bool:
    """No HTTP response at all (a timeout, a refused or reset connection): the
    host is unreachable, so other routes on it would fail the same way."""
    return bool(info) and info.get("status_code") is None and bool(info.get("exception_class"))


TRIBE_CONNECT_RETRY_WAIT = 20


def fetch_tribe_events(
    url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, today: date | None = None, **_ignored
) -> list[dict] | None:
    """Events from an Events Calendar site for the next few months.

    Order (ROADMAP.md items 744/745): the plugin's REST route first, paged
    (per_page=50, following next_rest_url) from today to TRIBE_WINDOW_DAYS
    ahead: the month iCal exports gave Arlington Heights Park District exactly
    7 events every build, and C.I.T.Y. of Support's fallback ended on a 404
    export. Then the month exports (item 465's gentle order) when REST is
    refused or empty, then the source's existing export. A host that fails to
    connect gets one try of the existing export and nothing else, so a down
    site costs one retry cycle, not five. None only when every route failed."""
    today = today or datetime.now(timezone.utc).date()
    base = _tribe_base(url)
    rest_err: dict = {}
    try:
        rest = _tribe_rest(base, today, limit)
    except Exception as exc:  # noqa: BLE001 - fall through to the month exports
        rest = None
        rest_err = {"exception_class": type(exc).__name__, "status_code": getattr(getattr(exc, "response", None), "status_code", None)}
        logger.info("Events Calendar REST route unavailable for %s: %s", base, exc)
    if rest:
        logger.info("Events Calendar %s: %d event(s) from the REST route", base, len(rest))
        if failure_info is not None:
            failure_info["route"] = "rest"
        return rest
    routes = [{"route": "rest", **({"status_code": rest_err.get("status_code"), "exception_class": rest_err.get("exception_class")} if rest_err else {"status_code": 200, "events": 0})}]  # item 771
    err = rest_err if _is_connection_failure(rest_err) else None
    if err is None:
        items, err = _tribe_months(base, today, limit)
        routes.append({"route": "month_ics", **({"status_code": (err or {}).get("status_code"), "exception_class": (err or {}).get("exception_class")} if items is None else {"events": len(items)})})
        if items is not None:
            logger.info("Events Calendar %s: %d event(s) from the month exports", base, len(items))
            if failure_info is not None:
                failure_info["route"] = "month_ics"  # item 468
            return items
    if failure_info is not None:
        failure_info["route"] = "list_ics"
    got = fetch_ics(url, limit, failure_info=failure_info)
    if failure_info is not None:  # item 771: every route tried, in order, so the next fix knows which refused
        failure_info["routes"] = routes + [{"route": "list_ics", "status_code": failure_info.get("status_code"), "exception_class": failure_info.get("exception_class")}
                                            if got is None else {"route": "list_ics", "events": len(got)}]
    last = failure_info if failure_info is not None else (err or {})
    if got is None and _is_connection_failure(last) and "Timeout" in str(last.get("exception_class") or ""):
        # ROADMAP.md item 622: the five Events-Calendar park districts time out
        # (ConnectTimeout) on the same builds, together; a short wait and one more
        # try rides out a passing network blip without hammering the hosts.
        logger.info("Events Calendar %s: connection timed out; one more try in %ds", base, TRIBE_CONNECT_RETRY_WAIT)
        time.sleep(TRIBE_CONNECT_RETRY_WAIT)
        if failure_info is not None:
            failure_info.clear()
            failure_info["route"] = "list_ics_retry"
        got = fetch_ics(url, limit, failure_info=failure_info)
    return got

class _EventLinkExtractor(HTMLParser):
    """Very small best-effort scraper: pulls <a> text/href pairs that look
    like event links. Sites that need real JS rendering won't work here —
    that's fine, this source degrades to the evergreen fallback.
    """

    def __init__(self):
        super().__init__()
        self._in_link = False
        self._href = ""
        self._text_parts: list[str] = []
        self.results: list[dict] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            attrs_dict = dict(attrs)
            href = attrs_dict.get("href", "")
            if href:
                self._in_link = True
                self._href = href
                self._text_parts = []

    def handle_data(self, data):
        if self._in_link:
            self._text_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._in_link:
            text = " ".join("".join(self._text_parts).split())
            if text and len(text) > 8:
                self.results.append({"title": text, "url": self._href, "detail": "", "date": None})
            self._in_link = False


# Static nav/menu labels that keep showing up as false positives on library
# and park district listing pages - these are section links, not events.
#
# ROADMAP.md item 175 (the forty-first research pass): confirmed against
# the real committed docs/ output for Des Plaines, Palatine, and Wheeling,
# not guessed - three regions' Library/Park District/Village sources, none
# with a confirmed detail_link_pattern, were all falling into the crude
# keyword-fallback branch below and picking up generic nav/account/legal
# chrome purely because it happens to contain a keyword substring ("my
# EVENTS", "PROGRAM guide", "news & EVENTS"). Every entry here was seen
# verbatim in that real build, each linking to a standing nav/account/
# legal page, never a specific dated listing: "my events" is a LibCal
# personal-account page (calendar.dppl.org/myevents - the exact false
# positive item 9 first found on a different LibCal URL, recurring here
# because the denylist approach only ever covers strings actually seen,
# not the platform pattern); "copyright notices"/"public notices" are
# civicplus-template legal-footer links (confirmed on two unrelated
# domains, palatine.il.us and wheelingil.gov); "calendar of events" and
# "news & events" are self-referential links back to the listing page
# itself, not to any one event on it. Deliberately does NOT include
# titles seen in the same build that plausibly describe a real (if
# undated) standing program - "book groups", "summer camps", "museum
# pass programs" and the like read as legitimate content a family might
# click through to, the same category evergreen entries already cover
# elsewhere, and removing them would be guessing they're chrome rather
# than confirming it.
_NAV_LINK_DENYLIST = {
    "all events",
    "special events",
    "reading and activity programs",
    "presenters/program proposal",
    "youth events",
    "adult events",
    "teen events",
    "virtual events",
    "south branch",
    "my events",
    "subscribe to e-news",
    "city council",
    "copyright notices",
    "public notices",
    "program guide",
    "programs / event tickets",
    "search programs",
    "calendar of events",
    "news & events",
    "book discussion request form",
}

# Communico (the platform behind mppl.libnet.info and many other library
# sites) links each real event to /event/<numeric id>. This is the default
# "detail link" signal - preferred over keyword guessing whenever present.
# A source can override it via `detail_link_pattern` in config once its
# real link structure is known (e.g. vah.com's `news_detail_T\d+_R\d+\.php`),
# instead of relying on the keyword fallback until someone notices it's
# picking up nav links.
_EVENT_DETAIL_PATH = re.compile(r"/event/\d+")

DEFAULT_KEYWORDS = ("event", "story", "class", "program", "camp", "concert", "market", "festival")

# Calendar-grid widgets (e.g. AHML's Drupal calendar - confirmed 2026-08-28
# from real page source) commonly stamp each day's <td> with a
# `data-date="YYYY-MM-DD"` attribute. _EventLinkExtractor below is a flat
# HTMLParser with no DOM/ancestor context, so it can't see "which day cell
# is this link inside" - this regex-over-raw-text approach finds the
# nearest such attribute preceding a given link's href instead. Purely
# additive: sources without this attribute just get date=None, same as
# before this existed.
_DATA_DATE_ATTR = re.compile(r'data-date="(\d{4}-\d{2}-\d{2})"')

# Vision Internet-style calendar widgets (e.g. mountprospect.org's Calendar
# module - confirmed 2026-08-28 from real page source) have no data-date
# attribute; the only date signal is an accessible aria-label on the day
# cell like 'Scheduled events, Saturday, September 12, 2026'. Based on a
# single confirmed sample - if a differently-phrased real one turns up
# later, loosen this rather than guess now. Same fail-soft default as
# everything else: a phrasing that doesn't match this pattern just
# doesn't produce a date, it never mis-parses one.
_ARIA_LABEL_DATE = re.compile(r'aria-label="Scheduled events, [A-Za-z]+, ([A-Za-z]+ \d{1,2}, \d{4})"')


# ROADMAP.md item 700 follow-up (probe 2026-12-19): Palatine library's
# LibraryCalendar listing puts each event's start in the link tag itself, just
# before its href: aria-label="View more about &quot;...&quot; on Saturday,
# December 19, 2026 @ 9:00am - Rand Road Branch". Read only from the same tag.
_LC_LINK_WHEN = re.compile(r"\bon [A-Za-z]+, ([A-Za-z]+ \d{1,2}, \d{4}) @ (\d{1,2}):(\d{2})\s*([ap])m\b", re.IGNORECASE)


def _same_tag_start(preceding: str) -> str | None:
    tag = preceding[preceding.rfind("<") + 1:]
    found = _LC_LINK_WHEN.findall(tag)
    if not found:
        return None
    day, h, mi, ap = found[-1]
    try:
        d = datetime.strptime(day, "%B %d, %Y")
    except ValueError:
        return None
    hour = int(h) % 12 + (12 if ap.lower() == "p" else 0)
    if not (0 <= hour < 24 and 0 <= int(mi) < 60):
        return None
    return d.replace(hour=hour, minute=int(mi)).isoformat(timespec="seconds")


def _nearby_date_hint(html: str, href: str, window: int = 800) -> str | None:
    """Best-effort: find a date signal shortly before a link's href in the
    raw HTML, trying known calendar-grid patterns in order of confidence.
    """
    idx = html.find(href)
    if idx == -1:
        # _EventLinkExtractor (an HTMLParser) decodes entities in attribute
        # values (e.g. &amp; -> &, common in query strings like MP's
        # calendar links), but the raw source below still has them
        # escaped - retry with the escaped form before giving up.
        idx = html.find(href.replace("&", "&amp;"))
    if idx == -1:
        return None
    preceding = html[max(0, idx - window) : idx]
    data_date_matches = _DATA_DATE_ATTR.findall(preceding)
    if data_date_matches:
        return data_date_matches[-1]
    aria_matches = _ARIA_LABEL_DATE.findall(preceding)
    if aria_matches:
        return aria_matches[-1]
    return _same_tag_start(preceding)  # item 700 follow-up


def _resolve_url(base_url: str, href: str) -> str:
    """A site's own HTML/RSS/ICS often links with a page-relative href
    (e.g. AHML's Drupal calendar: `href="/scheduling/reservation/218675"`)
    rather than a full URL - fine for a browser rendering that page, but
    wrong once it's copied verbatim into this site's own pages/feed,
    where the reader's browser resolves it against *this* site's domain
    instead. `base_url` should be `resp.url` (the URL actually served,
    after redirects), not the pre-fetch URL passed in by config - a
    source that 301s to a new host/path would otherwise resolve every
    relative href against the wrong one even though the fetch succeeded.
    A no-op when `href` is already absolute or empty.
    """
    return urljoin(base_url, href) if href else href


def _resolve_urls(items: list[dict], base_url: str) -> list[dict]:
    """List version of `_resolve_url`, applied as the very last step
    after dedup/pattern-matching/_nearby_date_hint all run against the
    original raw href, which is what they need to match substrings in
    the source page's actual HTML.
    """
    for item in items:
        item["url"] = _resolve_url(base_url, item["url"])
    return items


HTML_PAGE_CAP = 6


def fetch_html_events(
    url: str,
    limit: int = MAX_ITEMS_PER_SOURCE,
    keywords: tuple[str, ...] | list[str] | None = None,
    detail_link_pattern: str | None = None,
    *,
    failure_info: dict | None = None,
    pages: int | None = None,
    **_ignored,
) -> list[dict] | None:
    """`_fetch_html_events_page` for the first page, then (ROADMAP.md item 471)
    `?page=1`, `?page=2`... up to `pages` (capped at HTML_PAGE_CAP) for a
    listing that paginates, stopping at the first page that fails or adds
    nothing new. The first page's result decides None-versus-[] as before."""
    first = _fetch_html_events_page(url, limit, keywords, detail_link_pattern, failure_info=failure_info)
    if not first or not pages or pages < 2:
        return first
    combined, seen = list(first), {(r.get("title"), r.get("url")) for r in first}
    sep = "&" if "?" in url else "?"
    for n in range(1, min(int(pages), HTML_PAGE_CAP)):
        more = _fetch_html_events_page(f"{url}{sep}page={n}", limit, keywords, detail_link_pattern)
        fresh = [r for r in more or [] if (r.get("title"), r.get("url")) not in seen]
        if not fresh:
            break
        for r in fresh:
            seen.add((r.get("title"), r.get("url")))
        combined.extend(fresh)
        if len(combined) >= limit:
            break
    return combined[:limit]


def _fetch_html_events_page(
    url: str,
    limit: int = MAX_ITEMS_PER_SOURCE,
    keywords: tuple[str, ...] | list[str] | None = None,
    detail_link_pattern: str | None = None,
    *,
    failure_info: dict | None = None,
) -> list[dict] | None:
    """Best-effort scrape of a listing page for relevant link text.

    Despite the name (kept for backward-compat config), this works for any
    "list of links to detail pages" page, not just events - e.g. a village
    news listing. Pass `keywords` to tune relevance per-source instead of
    hardcoding one keyword set for every kind of listing page, and pass
    `detail_link_pattern` (a regex string matched against each link's href)
    once you know the site's real per-item URL structure.

    Intentionally conservative: if the page needs JavaScript to render its
    content (common for calendar widgets), this returns a real `[]` (page
    reached, nothing matched) and the digest falls back to evergreen
    content for that section instead of guessing. A transport/parse
    failure (network error, non-2xx status, timeout) returns `None`
    instead - distinct from that real `[]` (ROADMAP.md Phase 11 #55): a
    403 or a timeout means the scraper never got a chance to work, which
    is a different, softer signal than "worked, found nothing."
    `failure_info` - see fetch_rss.
    """
    try:
        resp = _get(url)
        parser = _EventLinkExtractor()
        parser.feed(resp.text)

        # Strongest signal first: individual detail-page links.
        pattern = re.compile(detail_link_pattern) if detail_link_pattern else _EVENT_DETAIL_PATH
        detail_links = [r for r in parser.results if pattern.search(r["url"])]
        if detail_links:
            # de-dupe by url, preserve order
            seen = set()
            deduped = []
            for r in detail_links:
                if r["url"] not in seen:
                    seen.add(r["url"])
                    if not r.get("date"):
                        r["date"] = _nearby_date_hint(resp.text, r["url"])
                    deduped.append(r)
            return _resolve_urls(deduped[:limit], resp.url)

        # Fallback: crude keyword relevance filter, minus known nav labels.
        active_keywords = tuple(keywords) if keywords else DEFAULT_KEYWORDS
        candidates = [
            r
            for r in parser.results
            if r["title"].lower() not in _NAV_LINK_DENYLIST
            and any(k in r["title"].lower() for k in active_keywords)
        ]
        # De-dupe by (title, url), not url alone - a real gap this branch
        # never had, found in a real production build (ROADMAP.md item
        # 140): Des Plaines' D62 calendar page (item 138) links the same
        # closure notice more than once (an "ICS:"/"All Schools:"-
        # prefixed add-to-calendar variant alongside the plain listing),
        # and every source in this fallback branch - unlike the
        # detail_links branch above, which exists precisely because it
        # has real per-event detail URLs - shares one generic listing-
        # page url across every item, since that's exactly why it fell
        # into this branch rather than the one above. Deduping by url
        # alone here would silently collapse two genuinely different
        # closures (Labor Day, Parent-Teacher Conferences) that happen to
        # share that one page url into a single card - title is part of
        # the identity a real duplicate has to match too. Preserves
        # order, same idiom as above.
        seen = set()
        deduped = []
        for r in candidates:
            key = (r["title"], r["url"])
            if key not in seen:
                seen.add(key)
                deduped.append(r)
        return _resolve_urls(deduped[:limit], resp.url)
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("HTML events fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        return None


# WMO weather interpretation codes (the scheme Open-Meteo's `daily.weathercode`
# uses) mapped to a short label/emoji/is_precip flag. Codes not in this table
# (shouldn't happen per Open-Meteo's docs, but fail soft either way) render
# with an empty label rather than crashing the build.
WEATHER_CODES: dict[int, tuple[str, str, bool]] = {
    0: ("Clear sky", "☀️", False),
    1: ("Mostly clear", "\U0001f324️", False),
    2: ("Partly cloudy", "⛅", False),
    3: ("Overcast", "☁️", False),
    45: ("Fog", "\U0001f32b️", False),
    48: ("Fog", "\U0001f32b️", False),
    51: ("Light drizzle", "\U0001f326️", True),
    53: ("Drizzle", "\U0001f326️", True),
    55: ("Heavy drizzle", "\U0001f327️", True),
    56: ("Freezing drizzle", "\U0001f327️", True),
    57: ("Freezing drizzle", "\U0001f327️", True),
    61: ("Light rain", "\U0001f326️", True),
    63: ("Rain", "\U0001f327️", True),
    65: ("Heavy rain", "\U0001f327️", True),
    66: ("Freezing rain", "\U0001f328️", True),
    67: ("Freezing rain", "\U0001f328️", True),
    71: ("Light snow", "\U0001f328️", True),
    73: ("Snow", "\U0001f328️", True),
    75: ("Heavy snow", "❄️", True),
    77: ("Snow grains", "❄️", True),
    80: ("Rain showers", "\U0001f326️", True),
    81: ("Rain showers", "\U0001f327️", True),
    82: ("Violent rain showers", "\U0001f327️", True),
    85: ("Snow showers", "\U0001f328️", True),
    86: ("Snow showers", "❄️", True),
    95: ("Thunderstorm", "⛈️", True),
    96: ("Thunderstorm w/ hail", "⛈️", True),
    99: ("Thunderstorm w/ hail", "⛈️", True),
}


def safe_http_url(url: object) -> str:
    """The URL if it is a plain http(s) link, else "". Feeds and scraped
    pages are untrusted: a `javascript:`, `data:` or `vbscript:` link in an
    item's URL would become a clickable XSS vector in every card, email and
    feed that renders it, and Jinja's autoescape does not touch URL schemes."""
    text = str(url or "").strip()
    return text if re.match(r"^https?://[^\s<>\"']+$", text, re.IGNORECASE) else ""


def fetch_weather(lat: float, lon: float, timezone_name: str = "America/Chicago") -> list[dict]:
    """Best-effort daily forecast from Open-Meteo (free, no API key, no
    account setup) - same fail-soft philosophy as every other fetcher here:
    a weather outage never blocks the digest build, the weekend view just
    omits the forecast block.

    Returns a list of dicts (one per forecast day, ~10 days ahead):
        {date, high_f, low_f, precip_percent, label, emoji, is_precip}
    Callers match by `date` (an ISO date string) rather than by list
    position, so a response with days in an unexpected order/count never
    mismatches a day's actual date.
    """
    try:
        resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weathercode,snowfall_sum",
                "temperature_unit": "fahrenheit",
                "precipitation_unit": "inch",  # ROADMAP.md item 606: snowfall_sum in inches
                "timezone": timezone_name,
                "forecast_days": 10,
            },
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        daily = resp.json().get("daily", {})
        dates = daily.get("time", [])
        highs = daily.get("temperature_2m_max", [])
        lows = daily.get("temperature_2m_min", [])
        precip = daily.get("precipitation_probability_max", [])
        codes = daily.get("weathercode", [])
        snowfall = daily.get("snowfall_sum", [])

        def _round_or_none(values, i):
            value = values[i] if i < len(values) else None
            return round(value) if value is not None else None

        days = []
        for i, date_str in enumerate(dates):
            code = codes[i] if i < len(codes) else None
            label, emoji, is_precip = WEATHER_CODES.get(code, ("", "", False))
            days.append(
                {
                    "date": date_str,
                    "high_f": _round_or_none(highs, i),
                    "low_f": _round_or_none(lows, i),
                    "precip_percent": _round_or_none(precip, i),
                    "label": label,
                    "emoji": emoji,
                    "is_precip": is_precip,
                    "snow_in": round(snowfall[i], 1) if i < len(snowfall) and snowfall[i] is not None else None,
                }
            )
        return days
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Weather fetch failed for (%s, %s): %s", lat, lon, exc)
        return []


def fetch_night_forecast(lat: float, lon: float, day_iso: str, timezone_name: str = "America/Chicago") -> dict | None:
    """Hourly temperature and rain chance for one date, plus that date's
    sunset (ROADMAP.md item 316). Times come back in `timezone_name`, so the
    caller never converts. Returns {"hours": {hour: (temp_f, rain_percent)},
    "sunset": "YYYY-MM-DDTHH:MM"} or None on any failure or missing field -
    the page then renders no box, same fail-soft rule as fetch_weather.
    """
    try:
        resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "hourly": "temperature_2m,precipitation_probability",
                "daily": "sunset",
                "temperature_unit": "fahrenheit",
                "timezone": timezone_name,
                "start_date": day_iso,
                "end_date": day_iso,
            },
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        data = resp.json()
        hourly = data.get("hourly", {})
        hours = {}
        for stamp, temp, rain in zip(hourly.get("time", []), hourly.get("temperature_2m", []), hourly.get("precipitation_probability", [])):
            if temp is not None and rain is not None:
                hours[int(stamp[11:13])] = (temp, rain)
        sunsets = data.get("daily", {}).get("sunset", [])
        if not hours or not sunsets or not sunsets[0]:
            return None
        return {"hours": hours, "sunset": sunsets[0]}
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Night forecast fetch failed for (%s, %s): %s", lat, lon, exc)
        return None


BING_API_BASE = "https://ssl.bing.com/webmaster/api.svc/json"


def submit_bing_urls(site_url: str, api_key: str, urls: list[str], *, outcome: dict | None = None, request=None) -> list[str]:
    """Bing Webmaster URL Submission API (ROADMAP.md items 340 and 347): the
    fallback while IndexNow answers 403. Reads the daily quota first and sends
    at most that many URLs; returns the URLs actually accepted. Fail-soft like
    every other network call here: any error is logged and recorded in
    `outcome` (quota, sent, status), never raised."""
    request = request or requests.request
    outcome = outcome if outcome is not None else {}
    outcome.update({"channel": "bing_api", "quota": None, "sent": 0, "status": None, "error": None})
    try:
        quota_resp = request("GET", f"{BING_API_BASE}/GetUrlSubmissionQuota", params={"siteUrl": site_url, "apikey": api_key}, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
        quota_resp.raise_for_status()
        quota = int((quota_resp.json().get("d") or {}).get("DailyQuota") or 0)
        outcome["quota"] = quota
        batch = urls[:quota]
        if not batch:
            outcome["status"] = quota_resp.status_code
            return []
        resp = request(
            "POST", f"{BING_API_BASE}/SubmitUrlbatch", params={"apikey": api_key}, json={"siteUrl": site_url, "urlList": batch},
            timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT, "Content-Type": "application/json; charset=utf-8"},
        )
        outcome["status"] = resp.status_code
        resp.raise_for_status()
        outcome["sent"] = len(batch)
        return batch
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Bing URL submission failed: %s", exc)
        outcome["error"] = type(exc).__name__
        return []


def submit_indexnow(
    host: str, key: str, key_location: str, urls: list[str], *, outcome: dict | None = None
) -> bool:
    """Tell IndexNow's single shared endpoint (ROADMAP.md Phase 11 #72) that
    these URLs changed, so Bing, Yandex and Seznam can recrawl promptly
    instead of waiting on their own schedule - Bing's index in turn feeds
    DuckDuckGo, Yahoo and ChatGPT's search. No account or API key
    negotiation: any string 8-128 chars of [A-Za-z0-9-] works as the key,
    as long as it's also published as a plain-text file at `key_location`
    (this repo's build already writes that file next to the sitemap).

    Same fail-soft philosophy as every other network call here: a failed
    ping is logged and swallowed, never allowed to break the build. Returns
    True/False only for the caller's own log line, not for any control
    flow - IndexNow is a courtesy notification, not something the build
    depends on succeeding.

    `outcome`, if given, gets the HTTP status (None if no response came
    back) and the exception class on failure (ROADMAP.md item 224): every
    real build was logging a 403 that nothing recorded anywhere.
    """
    if outcome is not None:
        outcome.update(
            {"status": None, "error": None, "body": None, "key_file_ok": None,
             "bing_status": None, "bing_body": None, "accepted_by": None,
             "yandex_status": None, "yandex_body": None, "seznam_status": None, "seznam_body": None}
        )
        # ROADMAP.md item 265: rule the file side in or out with evidence on
        # every build. True only when the live key URL answers 200 with
        # exactly the key; None when it could not be fetched at all.
        try:
            check = requests.get(key_location, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
            outcome["key_file_ok"] = check.status_code == 200 and check.text.strip() == key
        except Exception:  # noqa: BLE001 - the check is advisory; never let it stop the ping
            pass
    try:
        resp = requests.post(
            "https://api.indexnow.org/indexnow",
            json={"host": host, "key": key, "keyLocation": key_location, "urlList": urls},
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json; charset=utf-8"},
        )
        if outcome is not None:
            outcome["status"] = getattr(resp, "status_code", None)
            # The reason code (for example UserForbiddedToAccessSite) is in
            # the body of a rejection and nowhere else; keep the start of it.
            if (outcome["status"] or 0) >= 400:
                text = getattr(resp, "text", "")
                outcome["body"] = text[:300] if isinstance(text, str) and text else None
        resp.raise_for_status()
        if outcome is not None:
            outcome["accepted_by"] = "api.indexnow.org"
        return True
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("IndexNow submission failed for %d URL(s): %s", len(urls), exc)
        if outcome is not None:
            outcome["error"] = type(exc).__name__
            response = getattr(exc, "response", None)
            if outcome["status"] is None and response is not None:
                outcome["status"] = getattr(response, "status_code", None)
        # ROADMAP.md item 265: the shared endpoint relays to every engine, and
        # one engine's refusal (Bing's, here) fails the whole call. Ask Bing
        # directly, once, so its own answer is on record and the submission
        # still lands if Bing accepts it. Only when the shared call answered
        # with a refusal: a network error says nothing about either engine.
        if outcome is not None and (outcome.get("status") or 0) >= 400:
            if _submit_indexnow_to_bing(host, key, key_location, urls, outcome):
                return True
            return _submit_indexnow_fallbacks(host, key, key_location, urls, outcome)
        return False


def _submit_indexnow_to_bing(host: str, key: str, key_location: str, urls: list[str], outcome: dict) -> bool:
    try:
        resp = requests.post(
            "https://www.bing.com/indexnow",
            json={"host": host, "key": key, "keyLocation": key_location, "urlList": urls},
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json; charset=utf-8"},
        )
    except Exception as exc:  # noqa: BLE001 - advisory second attempt
        logger.warning("IndexNow direct-to-Bing submission failed: %s", exc)
        return False
    status = getattr(resp, "status_code", None)
    outcome["bing_status"] = status
    if isinstance(status, int) and status >= 400:
        text = getattr(resp, "text", "")
        outcome["bing_body"] = text[:300] if isinstance(text, str) and text else None
        return False
    if isinstance(status, int) and status < 300:
        outcome["accepted_by"] = "www.bing.com"
        return True
    return False


def _submit_indexnow_fallbacks(host: str, key: str, key_location: str, urls: list[str], outcome: dict) -> bool:
    """ROADMAP.md item 450: when the shared endpoint and Bing both refuse, post the
    same payload once each to Yandex and Seznam. Engines share accepted
    submissions, and a 200 here proves the key and the site are fine and that the
    refusal is Bing's property setup. Each engine's status and the first 300
    characters of a rejection are recorded."""
    accepted = False
    for name, url in (("yandex", "https://yandex.com/indexnow"), ("seznam", "https://search.seznam.cz/indexnow")):
        try:
            resp = requests.post(
                url,
                json={"host": host, "key": key, "keyLocation": key_location, "urlList": urls},
                timeout=REQUEST_TIMEOUT,
                headers={"User-Agent": USER_AGENT, "Content-Type": "application/json; charset=utf-8"},
            )
        except Exception as exc:  # noqa: BLE001 - advisory attempt
            logger.warning("IndexNow direct-to-%s submission failed: %s", name, exc)
            continue
        status = getattr(resp, "status_code", None)
        outcome[f"{name}_status"] = status
        if isinstance(status, int) and status >= 400:
            text = getattr(resp, "text", "")
            outcome[f"{name}_body"] = text[:300] if isinstance(text, str) and text else None
        elif status in (200, 202) and not accepted:
            accepted = True
            outcome["accepted_by"] = "yandex.com" if name == "yandex" else "search.seznam.cz"
    return accepted


# ROADMAP.md item 519: a regional Events Calendar site (the Forest Preserves of
# Cook County) whose events sit between the towns. Its REST route carries each
# venue's name, city and coordinates; the build keeps an event only in the
# nearest town within ten miles (item 520). One response serves every town.
# ROADMAP.md item 652: Meet Chicago Northwest (Simpleview CMS). Its /event/rss/ lists
# the next few days' events, one item per occurrence (pubDate = that day, 23:59), with
# no venue; each event's own page carries JSON-LD with the venue, town and coordinates.
# Pages are read once and cached on disk (data/simpleview_pages.json, committed by
# build-digest.yml) so a build asks the bureau only for events it hasn't seen.
_SIMPLEVIEW_CACHE: dict[str, list[dict] | None] = {}
SIMPLEVIEW_PAGES_PATH = __import__("pathlib").Path(__file__).resolve().parents[1] / "data" / "simpleview_pages.json"
SIMPLEVIEW_PAGE_DAYS = 30  # re-read a page's venue after this long
SIMPLEVIEW_NEW_PAGES_PER_BUILD = 40
_SIMPLEVIEW_ADULT = re.compile(r"\b(?:wine/beer|nightlife|bars?|21\+|breweries)\b", re.IGNORECASE)
# Item 686: an item's text opens with its run: "Starting 01/13/2026 -" (open-ended,
# one item per occurrence) or "11/25/2026 to 12/23/2026 -" (a fixed run).
_SIMPLEVIEW_RUN = re.compile(r"^(?:Starting\s+)?(\d{1,2}/\d{1,2}/\d{4})(?:\s+to\s+(\d{1,2}/\d{1,2}/\d{4}))?\s*-?\s*", re.IGNORECASE)
_LD_JSON = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.IGNORECASE | re.DOTALL)


def simpleview_event_place(page_html: str) -> dict | None:
    """The Event's own location from a Simpleview event page's JSON-LD:
    {"venue_name", "venue_city", "lat", "lon"}, or None without coordinates."""
    def walk(node):
        if isinstance(node, dict):
            if node.get("@type") == "Event" and isinstance(node.get("location"), dict):
                yield node["location"]
            for v in node.values():
                yield from walk(v)
        elif isinstance(node, list):
            for v in node:
                yield from walk(v)

    for block in _LD_JSON.findall(page_html or ""):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for loc in walk(data):
            geo = loc.get("geo") or {}
            try:
                lat, lon = float(geo.get("latitude")), float(geo.get("longitude"))
            except (TypeError, ValueError):
                continue
            address = loc.get("address") if isinstance(loc.get("address"), dict) else {}
            return {"venue_name": str(loc.get("name") or "").strip(), "venue_city": str(address.get("addressLocality") or "").strip(), "lat": lat, "lon": lon}
    return None


def _load_simpleview_pages() -> dict:
    try:
        data = json.loads(SIMPLEVIEW_PAGES_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def fetch_simpleview_rss(url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, today: date | None = None, **_ignored) -> list[dict] | None:
    """Item 652: a Simpleview event RSS, each occurrence placed by its event
    page's venue (lat/lon for item 520's nearest-town rule). Bar and
    nightlife categories are left out. None only when the feed fails."""
    if url in _SIMPLEVIEW_CACHE:
        cached = _SIMPLEVIEW_CACHE[url]
        return None if cached is None else [dict(i) for i in cached]
    today = today or datetime.now(timezone.utc).date()
    try:
        resp = _get(url)
        root = ET.fromstring(resp.content)
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Simpleview RSS fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        _SIMPLEVIEW_CACHE[url] = None
        return None
    pages = _load_simpleview_pages()
    new_pages, items, seen_runs = 0, [], set()
    for item in root.findall("./channel/item")[:limit]:
        title = (item.findtext("title") or "").strip()
        link = _resolve_url(resp.url, (item.findtext("link") or "").strip())
        categories = [(c.text or "").strip() for c in item.findall("category")]
        if not title or not link or any(_SIMPLEVIEW_ADULT.search(c) for c in categories):
            continue
        try:
            day = datetime.strptime((item.findtext("pubDate") or "").strip()[:16], "%a, %d %b %Y").date()
        except ValueError:
            continue
        cached = pages.get(link)
        fresh = cached and (today - date.fromisoformat(cached.get("read", "2000-01-01"))).days < SIMPLEVIEW_PAGE_DAYS
        if not fresh and new_pages < SIMPLEVIEW_NEW_PAGES_PER_BUILD:
            new_pages += 1
            try:
                place = simpleview_event_place(_get(link).text)
            except Exception as exc:  # noqa: BLE001 - one page failing drops one item
                logger.info("Simpleview page unreadable %s: %s", link, exc)
                place = None
            pages[link] = dict(place or {}, read=today.isoformat())
            cached = pages[link]
        if not cached or cached.get("lat") is None:
            continue
        raw = unescape(item.findtext("description") or "")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()
        run = _SIMPLEVIEW_RUN.match(text)
        text = _SIMPLEVIEW_RUN.sub("", text, count=1).strip()
        entry = {"title": title, "url": link, "date": day.isoformat(), "detail": text, "lat": cached["lat"], "lon": cached["lon"],
                 "venue_name": cached.get("venue_name") or "", "venue_city": cached.get("venue_city") or ""}
        if run and run.group(2):  # item 686: "11/25/2026 to 12/23/2026" is the real run; list it once, through its end
            try:
                start, end = (datetime.strptime(run.group(i), "%m/%d/%Y").date() for i in (1, 2))
            except ValueError:
                start = end = None
            if start and end:
                if (today - start).days > 365 or end < today or link in seen_runs:
                    continue  # a standing listing a year old is not news; one card per run
                seen_runs.add(link)
                entry.update(date=max(start, today).isoformat(), end_date=end.isoformat(), run_end=end.isoformat())
        items.append(entry)
    if new_pages:
        try:
            SIMPLEVIEW_PAGES_PATH.parent.mkdir(parents=True, exist_ok=True)
            SIMPLEVIEW_PAGES_PATH.write_text(json.dumps(pages, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not save %s: %s", SIMPLEVIEW_PAGES_PATH, exc)
    logger.info("Simpleview %s: %d placed item(s), %d page(s) read", url, len(items), new_pages)
    _SIMPLEVIEW_CACHE[url] = items
    return [dict(i) for i in items]


_TRIBE_VENUE_CACHE: dict[str, list[dict] | None] = {}


def fetch_tribe_venues(url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, **_ignored) -> list[dict] | None:
    """`url` is the REST base with any filters, e.g.
    https://fpdcc.com/wp-json/tribe/events/v1/events?categories=north ; this adds
    a 60-day date range and follows up to 6 pages."""
    if url in _TRIBE_VENUE_CACHE:
        cached = _TRIBE_VENUE_CACHE[url]
        return None if cached is None else [dict(i) for i in cached]
    today = datetime.now(timezone.utc).date()
    sep = "&" if "?" in url else "?"
    nxt = f"{url}{sep}start_date={today.isoformat()}&end_date={(today + timedelta(days=60)).isoformat()}&per_page=50"
    items: list[dict] = []
    try:
        for _ in range(6):
            data = _get(nxt).json()
            for ev in data.get("events") or []:
                all_day = bool(ev.get("all_day"))
                start = _tribe_stamp(ev.get("start_date"), all_day)
                venue = ev.get("venue") if isinstance(ev.get("venue"), dict) else {}
                if not (ev.get("title") and start):
                    continue
                item = {"title": _tribe_text(ev["title"]), "detail": _tribe_text(ev.get("excerpt") or ev.get("description")),
                        "url": str(ev.get("url") or ""), "date": start,
                        "venue_name": _tribe_text(venue.get("venue")), "venue_city": _tribe_text(venue.get("city"))}
                try:
                    item["lat"], item["lon"] = float(venue.get("geo_lat")), float(venue.get("geo_lng"))
                except (TypeError, ValueError):
                    pass
                finish = _tribe_stamp(ev.get("end_date"), False)
                if finish and not all_day:
                    item["end_date"] = finish
                items.append(item)
            nxt = data.get("next_rest_url")
            if not nxt or len(items) >= limit:
                break
    except Exception as exc:  # noqa: BLE001 - fail soft
        logger.warning("Events Calendar REST failed for %s: %s", url, exc)
        if failure_info is not None:
            failure_info.update({"error": str(exc)[:300]})
        _TRIBE_VENUE_CACHE[url] = None
        return None
    _TRIBE_VENUE_CACHE[url] = items[:limit]
    return [dict(i) for i in items[:limit]]


# ROADMAP.md item 511: RunSignup's public race search, which answers without a
# key (probe round 45). It returns recurring races whose `next_date` can be a
# year out, so only races whose next date falls in the build window are kept.
RUNSIGNUP_WINDOW_DAYS = 60
_KIDS_RACE = re.compile(r"\bkids?\b|\bchildren\b|\byouth\b|\bdash\b|fun run|\bscurry\b|\btot\b|\bjunior\b", re.IGNORECASE)


def _runsignup_day(value: str | None) -> date | None:
    try:
        return datetime.strptime(str(value or "").strip()[:10], "%m/%d/%Y").date()
    except ValueError:
        return None


def parse_runsignup_races(data: dict, today: date, cities: list[str] | None = None, window_days: int = RUNSIGNUP_WINDOW_DAYS) -> list[dict]:
    """Races (not drafts or private ones) whose next date is within the window,
    in one of `cities` when given. Each becomes an item at its earliest event's
    start time that day, with the distances and any kids' race in the detail."""
    wanted = {c.lower() for c in cities or []}
    items = []
    for wrap in (data or {}).get("races") or []:
        race = wrap.get("race") if isinstance(wrap, dict) and "race" in wrap else wrap
        if not isinstance(race, dict) or race.get("is_draft_race") == "T" or race.get("is_private_race") == "T":
            continue
        day = _runsignup_day(race.get("next_date"))
        if day is None or not (today <= day <= today + timedelta(days=window_days)):
            continue
        city = str((race.get("address") or {}).get("city") or "").strip()
        if wanted and city.lower() not in wanted:
            continue
        events = [e for e in race.get("events") or [] if isinstance(e, dict) and _runsignup_day(e.get("start_time")) == day]
        starts = []
        for e in events:
            try:
                starts.append(datetime.strptime(str(e.get("start_time")).strip(), "%m/%d/%Y %H:%M"))
            except ValueError:
                pass
        start = min(starts) if starts else None
        names = [str(e.get("name") or "").strip() for e in events if e.get("name")]
        kids = [n for n in names if _KIDS_RACE.search(n)]
        detail = ("Races: " + ", ".join(dict.fromkeys(names)) + ". ") if names else ""
        detail += "Register on the race's page."
        items.append({
            "title": html.unescape(str(race.get("name") or "")).strip(),
            "url": str(race.get("url") or ""),
            "date": start.strftime("%Y%m%dT%H%M%S") if start else day.strftime("%Y%m%d"),
            "detail": detail,
            "city": city,
            "kids_race": bool(kids),
        })
    items.sort(key=lambda i: i["date"])
    return [i for i in items if i["title"] and i["url"]]


def fetch_runsignup(url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, cities: list[str] | None = None, **_ignored) -> list[dict] | None:
    try:
        data = _get(url).json()
    except Exception as exc:  # noqa: BLE001 - fail soft
        logger.warning("RunSignup fetch failed for %s: %s", url, exc)
        if failure_info is not None:
            failure_info.update({"error": str(exc)[:300]})
        return None
    return parse_runsignup_races(data, datetime.now(timezone.utc).date(), cities)[:limit]


# ROADMAP.md item 514: Rainout Line, the weather-status line many park
# districts use. The organisation's list page (/search/dnis_refresh/<dnis>)
# gives each extension's name; each extension page serves its status in HTML
# (<span class="status2">Canceled</span>&nbsp;-&nbsp;note, "Last updated at ...").
RAINOUT_BASE = "https://rainoutline.com/search"
_RAINOUT_ENTRY = re.compile(r'/search/extension/(\d+)/(\d+)"[^>]*>([^<]{1,120})</a>', re.IGNORECASE)
_RAINOUT_STATUS = re.compile(r'class="status\d*"[^>]*>\s*([^<]{1,60}?)\s*</span>(?:\s*(?:&nbsp;|\s)*-(?:&nbsp;|\s)*([^<]{0,240}))?', re.IGNORECASE)
_RAINOUT_UPDATED = re.compile(r"Last updated at\s+([^<]{4,40}?)\s+by", re.IGNORECASE)


def parse_rainout_list(page: str, dnis: str) -> list[dict]:
    seen, out = set(), []
    for m in _RAINOUT_ENTRY.finditer(page or ""):
        if m.group(1) != str(dnis) or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        out.append({"ext": m.group(2), "name": html.unescape(m.group(3)).strip()})
    return out


def parse_rainout_extension(page: str) -> dict | None:
    m = _RAINOUT_STATUS.search(page or "")
    if not m:
        return None
    updated = _RAINOUT_UPDATED.search(page)
    return {"status": html.unescape(m.group(1)).strip(), "note": html.unescape(m.group(2) or "").strip(),
            "updated": html.unescape(updated.group(1)).strip() if updated else None}


def fetch_rainoutline(dnis: str, want: "re.Pattern[str]") -> list[dict] | None:
    """Status of the extensions whose names match `want` (rinks, sled hills,
    event lines). None when the list page can't be read; an extension whose
    page fails is skipped. Never fatal."""
    try:
        listing = parse_rainout_list(_get(f"{RAINOUT_BASE}/dnis_refresh/{dnis}").text, dnis)
    except Exception as exc:  # noqa: BLE001 - fail soft
        logger.warning("Rainout Line list %s failed: %s", dnis, exc)
        return None
    out = []
    for entry in listing:
        if not want.search(entry["name"]):
            continue
        url = f"{RAINOUT_BASE}/extension/{dnis}/{entry['ext']}"
        try:
            status = parse_rainout_extension(_get(url).text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Rainout Line %s ext %s failed: %s", dnis, entry["ext"], exc)
            continue
        if status:
            out.append(dict(entry, url=url, **status))
    return out


def fetch_squarespace_events(url: str, limit: int = MAX_ITEMS_PER_SOURCE, *, failure_info: dict | None = None, **_ignored) -> list[dict] | None:
    """ROADMAP.md item 630: a Squarespace events collection's JSON
    (`<collection>?format=json`): its "upcoming" list, each with a title, a
    `startDate` in epoch milliseconds, a `fullUrl` path and an HTML excerpt.
    Past items are never read. None on a transport or parse failure."""
    try:
        resp = _get(url)
        data = resp.json()
        items = data.get("upcoming")
        if items is None:  # some collections only give "items"; keep the future ones
            items = [i for i in data.get("items") or [] if (i.get("startDate") or 0) / 1000 >= time.time() - 86400]
        base = f"{urlparse(resp.url).scheme}://{urlparse(resp.url).netloc}"
        out = []
        for it in items or []:
            start = it.get("startDate")
            title = (it.get("title") or "").strip()
            if not (title and isinstance(start, (int, float))):
                continue
            when = datetime.fromtimestamp(start / 1000, tz=timezone.utc).astimezone(ZoneInfo("America/Chicago"))
            excerpt = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", it.get("excerpt") or ""))).strip()
            link = it.get("fullUrl") or ""
            out.append({"title": title, "date": when.replace(tzinfo=None).isoformat(timespec="seconds"),
                        "url": _resolve_url(base + "/", link) if link else url, "detail": excerpt})
        out.sort(key=lambda e: e["date"])
        return out[:limit]
    except Exception as exc:  # noqa: BLE001 - fail soft by design
        logger.warning("Squarespace events fetch failed for %s: %s", url, exc)
        _record_failure(exc, failure_info)
        return None


FETCHERS = {
    "squarespace_events": fetch_squarespace_events,  # item 630
    "rss": fetch_rss,
    "ics": fetch_ics,
    "tribe_events": fetch_tribe_events,  # item 465
    "html_events": fetch_html_events,
    "revize_news_json": fetch_revize_news_json,
    "localist": fetch_localist,
    "runsignup": fetch_runsignup,  # item 511
    "tribe_venues": fetch_tribe_venues,  # item 519
    "simpleview_rss": fetch_simpleview_rss,  # item 652
}
