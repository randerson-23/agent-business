import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import json
from datetime import date
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from fetchers import (  # noqa: E402
    REQUEST_HEADERS,
    RETRY_ATTEMPTS,
    USER_AGENT,
    _get,
    _is_retryable,
    _record_failure,
    fetch_html_events,
    fetch_ics,
    fetch_revize_news_json,
    fetch_rss,
    fetch_weather,
    submit_indexnow,
)

SAMPLE_RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<title>Village News</title>
<item>
  <title>Board Meeting Tuesday</title>
  <link>https://example.org/board</link>
  <description>Village board meets at 7pm.</description>
  <pubDate>Mon, 24 Aug 2026 12:00:00 GMT</pubDate>
</item>
<item>
  <title>Road Closure on Main St</title>
  <link>https://example.org/road</link>
  <description>Main St closed for repaving.</description>
  <pubDate>Tue, 25 Aug 2026 12:00:00 GMT</pubDate>
</item>
</channel></rss>
"""

SAMPLE_ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Storytime at the Park
DTSTART:20990901T100000Z
DESCRIPTION:Family storytime.
URL:https://example.org/storytime
END:VEVENT
BEGIN:VEVENT
SUMMARY:Past Event Should Be Filtered
DTSTART:20200101T100000Z
END:VEVENT
END:VCALENDAR
"""

SAMPLE_HTML = """
<html><body>
<a href="/events/summer-concert-series">Summer Concert Series</a>
<a href="/about">About Us</a>
<a href="/events/kids-craft-class">Kids Craft Class</a>
</body></html>
"""

# Mirrors the real structure observed on mppl.libnet.info/events (Communico):
# top nav links to section pages, plus real per-event detail links.
COMMUNICO_STYLE_HTML = """
<html><body>
<nav>
<a href="https://mppl.libnet.info/events">All Events</a>
<a href="/special-events">Special Events</a>
<a href="https://mppl.org/events/reading-programs/">Reading and Activity Programs</a>
</nav>
<main>
<a href="/event/9687452">Library Closed</a>
<a href="/event/13719077">Developmental Playgroup</a>
</main>
</body></html>
"""


def _mock_response(text: str = "", content: bytes | None = None, url: str = "https://example.org/"):
    resp = Mock()
    resp.raise_for_status = Mock()
    resp.text = text
    resp.content = content if content is not None else text.encode("utf-8")
    # .url is the URL actually served, after redirects - real requests.Response
    # behavior, used by fetchers.py to resolve relative hrefs against the
    # right host. Defaults to a generic domain since most tests don't care
    # about the exact resolved URL; pass url= explicitly for the ones that do.
    resp.url = url
    return resp


@patch("fetchers.requests.get")
def test_fetch_rss_parses_items(mock_get):
    mock_get.return_value = _mock_response(SAMPLE_RSS)
    items = fetch_rss("https://example.org/rss")
    assert len(items) == 2
    assert items[0]["title"] == "Board Meeting Tuesday"
    assert items[0]["url"] == "https://example.org/board"


@patch("fetchers.requests.get")
def test_fetch_rss_sends_a_complete_honest_header_set(mock_get):
    # ROADMAP.md item 192: the standard 403 remedy (spoof a browser UA,
    # match Client Hints) is explicitly rejected - the UA stays truthful
    # and identifying. What's added is Accept and Accept-Language, which
    # `requests` doesn't send by default and whose absence alone can trip
    # a CMS bot filter - a complete client, not a disguised one.
    mock_get.return_value = _mock_response(SAMPLE_RSS)
    fetch_rss("https://example.org/rss")
    _, kwargs = mock_get.call_args
    assert kwargs["headers"] == REQUEST_HEADERS
    assert kwargs["headers"]["User-Agent"] == USER_AGENT
    assert "Accept" in kwargs["headers"]
    assert "Accept-Language" in kwargs["headers"]


@patch("fetchers.requests.get")
def test_fetch_rss_resolves_relative_link_to_absolute(mock_get):
    rss = (
        '<?xml version="1.0"?><rss><channel>'
        "<item><title>Board Meeting Tuesday</title><link>/board</link></item>"
        "</channel></rss>"
    )
    mock_get.return_value = _mock_response(rss)
    items = fetch_rss("https://example.org/rss")
    assert items[0]["url"] == "https://example.org/board"


@patch("fetchers.requests.get")
def test_fetch_rss_resolves_relative_link_against_the_post_redirect_url(mock_get):
    # A source that 301-redirects (moves domains, adds a trailing slash,
    # etc.) is followed transparently by requests - resp.url reflects the
    # final URL actually served, which is what a relative href on that
    # page must resolve against, not the pre-redirect URL passed in by
    # config.
    rss = (
        '<?xml version="1.0"?><rss><channel>'
        "<item><title>Board Meeting Tuesday</title><link>/board</link></item>"
        "</channel></rss>"
    )
    mock_get.return_value = _mock_response(rss, url="https://newsite.example.org/rss")
    items = fetch_rss("https://oldsite.example.org/rss")
    assert items[0]["url"] == "https://newsite.example.org/board"


@patch("fetchers.requests.get")
def test_fetch_rss_fails_soft_on_error(mock_get):
    # None (not []) signals a transport failure - ROADMAP.md Phase 11 #55,
    # distinct from a real [] (fetched fine, found nothing).
    mock_get.side_effect = RuntimeError("boom")
    assert fetch_rss("https://example.org/rss") is None


@patch("fetchers.requests.get")
def test_fetch_rss_fails_soft_on_bad_xml(mock_get):
    mock_get.return_value = _mock_response("<not valid xml")
    assert fetch_rss("https://example.org/rss") is None


@patch("fetchers.requests.get")
def test_fetch_rss_populates_failure_info_on_error(mock_get):
    # ROADMAP.md item 185: the return value stays exactly None either
    # way (no behavior change for every existing caller) - failure_info
    # is opt-in, populated only when the caller passes one.
    mock_get.side_effect = RuntimeError("boom")
    failure_info = {}
    assert fetch_rss("https://example.org/rss", failure_info=failure_info) is None
    assert failure_info == {"exception_class": "RuntimeError", "status_code": None}


def _http_error(status_code):
    response = Mock()
    response.status_code = status_code
    return requests.HTTPError(f"{status_code} error", response=response)


class TestIsRetryable:
    # ROADMAP.md item 195: only a transient failure is worth retrying.
    def test_connect_timeout_is_retryable(self):
        assert _is_retryable(requests.ConnectTimeout("boom")) is True

    def test_read_timeout_is_retryable(self):
        assert _is_retryable(requests.ReadTimeout("boom")) is True

    def test_5xx_is_retryable(self):
        assert _is_retryable(_http_error(500)) is True
        assert _is_retryable(_http_error(503)) is True

    def test_403_is_not_retryable(self):
        # Item 192: a 403 is a permissions question - retrying hammers a
        # host that already said no, exactly the wrong move.
        assert _is_retryable(_http_error(403)) is False

    def test_404_is_not_retryable(self):
        assert _is_retryable(_http_error(404)) is False

    def test_generic_exception_is_not_retryable(self):
        assert _is_retryable(RuntimeError("boom")) is False


@patch("fetchers.time.sleep")
@patch("fetchers.requests.get")
def test_get_retries_a_transient_connect_timeout_and_succeeds(mock_get, mock_sleep):
    mock_get.side_effect = [requests.ConnectTimeout("boom"), _mock_response("ok")]
    resp = _get("https://example.org/feed")
    assert resp.text == "ok"
    assert mock_get.call_count == 2
    mock_sleep.assert_called_once()


@patch("fetchers.time.sleep")
@patch("fetchers.requests.get")
def test_get_gives_up_after_retry_attempts_exhausted(mock_get, mock_sleep):
    mock_get.side_effect = requests.ConnectTimeout("boom")
    with pytest.raises(requests.ConnectTimeout):
        _get("https://example.org/feed")
    assert mock_get.call_count == RETRY_ATTEMPTS


@patch("fetchers.time.sleep")
@patch("fetchers.requests.get")
def test_get_does_not_retry_a_403(mock_get, mock_sleep):
    response = _mock_response()
    response.raise_for_status = Mock(side_effect=_http_error(403))
    mock_get.return_value = response
    with pytest.raises(requests.HTTPError):
        _get("https://example.org/feed")
    assert mock_get.call_count == 1
    mock_sleep.assert_not_called()


@patch("fetchers.time.sleep")
@patch("fetchers.requests.get")
def test_fetch_rss_populates_failure_info_after_exhausted_retries(mock_get, mock_sleep):
    # The failure_info contract (item 185) still holds once retries are
    # exhausted - the caller sees the same final exception either way.
    mock_get.side_effect = requests.ConnectTimeout("boom")
    failure_info = {}
    assert fetch_rss("https://example.org/rss", failure_info=failure_info) is None
    assert failure_info == {"exception_class": "ConnectTimeout", "status_code": None}
    assert mock_get.call_count == RETRY_ATTEMPTS


@patch("fetchers.requests.get")
def test_fetch_rss_does_not_truncate_a_well_stocked_feed_to_six(mock_get):
    # ROADMAP.md item 178 (forty-second research pass): every live source
    # in data/source_health.json's real trailing history returned exactly
    # 6 items on every recorded build - MAX_ITEMS_PER_SOURCE was cutting
    # each feed off before build_digest.py's own date-window filtering
    # ever got a chance to select from it. A feed with 50 real entries
    # should come back with (comfortably) more than the old cap, per the
    # item's own suggested test.
    items_xml = "".join(
        f"<item><title>Event {i}</title><link>https://example.org/{i}</link></item>"
        for i in range(50)
    )
    rss = f'<?xml version="1.0"?><rss><channel>{items_xml}</channel></rss>'
    mock_get.return_value = _mock_response(rss)
    items = fetch_rss("https://example.org/rss")
    assert len(items) == 50


@patch("fetchers.requests.get")
def test_fetch_ics_filters_past_events(mock_get):
    mock_get.return_value = _mock_response(SAMPLE_ICS)
    items = fetch_ics("https://example.org/cal.ics")
    assert len(items) == 1
    assert items[0]["title"] == "Storytime at the Park"


@patch("fetchers.requests.get")
def test_fetch_ics_does_not_truncate_a_well_stocked_feed_to_six(mock_get):
    # Same regression as the RSS version above (item 178) - fetch_ics
    # already filters to upcoming-only before this cap applies, so
    # raising it directly implements "gather across a date horizon and
    # let the window select" with no other logic change needed here.
    events = "".join(
        f"BEGIN:VEVENT\nSUMMARY:Event {i}\nDTSTART:20990901T{i % 24:02d}0000Z\nEND:VEVENT\n"
        for i in range(50)
    )
    ics = f"BEGIN:VCALENDAR\n{events}END:VCALENDAR\n"
    mock_get.return_value = _mock_response(ics)
    items = fetch_ics("https://example.org/cal.ics")
    assert len(items) == 50


@patch("fetchers.requests.get")
def test_fetch_ics_fails_soft(mock_get):
    mock_get.side_effect = RuntimeError("boom")
    assert fetch_ics("https://example.org/cal.ics") is None


@patch("fetchers.requests.get")
def test_fetch_ics_populates_failure_info_on_error(mock_get):
    mock_get.side_effect = RuntimeError("boom")
    failure_info = {}
    assert fetch_ics("https://example.org/cal.ics", failure_info=failure_info) is None
    assert failure_info == {"exception_class": "RuntimeError", "status_code": None}


@patch("fetchers.requests.get")
def test_fetch_ics_normalizes_webcal_scheme(mock_get):
    # requests has no adapter for webcal:// - it must be rewritten to
    # https:// before being handed to requests.get, or every subscribe-only
    # calendar export (the common case) silently fetches nothing forever.
    mock_get.return_value = _mock_response(SAMPLE_ICS)
    fetch_ics("webcal://example.org/cal.ics")
    called_url = mock_get.call_args[0][0]
    assert called_url == "https://example.org/cal.ics"


@patch("fetchers.requests.get")
def test_fetch_ics_unescapes_text(mock_get):
    # Regression test: a real production run showed literal "\n" and "\,"
    # characters leaking into rendered card text - RFC 5545 TEXT values
    # escape newlines/commas/semicolons, and the parser wasn't undoing it.
    ics = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:Barks and Brews 2: Electric Boogaloo\n"
        "DTSTART:20990901T100000Z\n"
        "DESCRIPTION:Ages 18+\\, 21+ after 6pm.\\nBring your own leash.\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    mock_get.return_value = _mock_response(ics)
    items = fetch_ics("https://example.org/cal.ics")
    assert items[0]["detail"] == "Ages 18+, 21+ after 6pm. Bring your own leash."


@patch("fetchers.requests.get")
def test_fetch_ics_resolves_a_relative_url_field_to_absolute(mock_get):
    # Unlike fetch_rss and fetch_html_events, this path had no coverage
    # for a page-relative URL: field - a municipal export with
    # "URL:/events/123" would go through this branch untested.
    ics = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:Storytime\n"
        "DTSTART:20990901T100000Z\n"
        "URL:/events/123\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    mock_get.return_value = _mock_response(ics, url="https://example.org/cal.ics")
    items = fetch_ics("https://example.org/cal.ics")
    assert items[0]["url"] == "https://example.org/events/123"


@patch("fetchers.requests.get")
def test_fetch_ics_never_captures_organizer_attendee_or_x_properties(mock_get):
    # ROADMAP.md Phase 11 #115: a subscribed calendar.ics republishes
    # this parser's output at a public, unauthenticated URL - a source
    # feed can carry ORGANIZER/ATTENDEE/LOCATION/X- properties beyond
    # what the site ever displays, and the only reason those can't leak
    # into calendar.ics is that this parser never puts them in the
    # event dict in the first place. Verifying that at the source,
    # rather than only at build_region_calendar_ics's output, since a
    # future field this parser starts capturing would need a matching
    # decision there, not an assumption it's already covered.
    ics = (
        "BEGIN:VCALENDAR\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:Storytime\n"
        "DTSTART:20990901T100000Z\n"
        "ORGANIZER;CN=Jane Doe:mailto:jane@example.org\n"
        "ATTENDEE;CN=John Smith:mailto:john@example.org\n"
        "LOCATION:Room 204B, private staff entrance\n"
        "X-INTERNAL-NOTES:Confidential setup instructions\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    mock_get.return_value = _mock_response(ics)
    items = fetch_ics("https://example.org/cal.ics")
    assert set(items[0].keys()) == {"title", "detail", "url", "date"}


@patch("fetchers.requests.get")
def test_fetch_html_events_filters_relevant_links(mock_get):
    mock_get.return_value = _mock_response(SAMPLE_HTML)
    items = fetch_html_events("https://example.org/events")
    titles = {i["title"] for i in items}
    assert "Summer Concert Series" in titles
    assert "Kids Craft Class" in titles
    assert "About Us" not in titles


@patch("fetchers.requests.get")
def test_fetch_html_events_fails_soft(mock_get):
    mock_get.side_effect = RuntimeError("boom")
    assert fetch_html_events("https://example.org/events") is None


@patch("fetchers.requests.get")
def test_fetch_html_events_populates_failure_info_with_an_http_status(mock_get):
    # ROADMAP.md item 185's own example: "403 on every request" and "DNS
    # does not resolve" are different problems and used to record
    # identically. An HTTPError carries a real response/status_code; a
    # bare connection failure (covered by the other two fetchers' tests
    # above) does not, and status_code stays None there - itself the
    # distinguishing signal.
    response = Mock()
    response.status_code = 403
    mock_get.side_effect = requests.HTTPError("403 Forbidden", response=response)
    failure_info = {}
    assert fetch_html_events("https://example.org/events", failure_info=failure_info) is None
    assert failure_info == {"exception_class": "HTTPError", "status_code": 403}


@patch("fetchers.requests.get")
def test_fetch_html_events_accepts_custom_keywords(mock_get):
    # Village news uses this scraper too, tuned with news-flavored keywords
    # instead of the events default - "Board Meeting Notice" wouldn't match
    # the default keyword set's "class"/"camp"/"concert" style terms.
    html = (
        '<a href="/news/board-meeting-notice">Board Meeting Notice</a>'
        '<a href="/about">About Us</a>'
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events(
        "https://example.org/news", keywords=["news", "board", "meeting", "notice"]
    )
    titles = {i["title"] for i in items}
    assert titles == {"Board Meeting Notice"}


@patch("fetchers.requests.get")
def test_fetch_html_events_uses_custom_detail_link_pattern(mock_get):
    # vah.com (Village of Arlington Heights) links each real news item to
    # news_detail_T<n>_R<n>.php - a per-source override so this doesn't
    # have to guess with keywords once the real link structure is known.
    html = (
        '<a href="/news_detail_T13_R565.php">Music with the Mayor</a>'
        '<a href="/newslist.php">News List</a>'
        '<a href="/about.php">About the Village</a>'
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events(
        "https://example.org/newslist.php", detail_link_pattern=r"news_detail_T\d+_R\d+\.php"
    )
    titles = {i["title"] for i in items}
    assert titles == {"Music with the Mayor"}


@patch("fetchers.requests.get")
def test_fetch_html_events_ahml_drupal_calendar_uses_reservation_link_pattern(mock_get):
    # AHML (ahml.info/attend/events) runs a Drupal calendar (Views +
    # Calendar module). Each real event's <h4 class="event_title"> links to
    # its modal detail view at /scheduling/reservation/<id> - confirmed
    # 2026-08-28 from real page source. Nav/filter links on the same page
    # don't match that pattern and must be excluded.
    html = (
        '<td class="single-day past"><div class="inner"><div class="item">'
        '<h4 class="event_title">'
        '<a class="use-ajax" href="/scheduling/reservation/218675">'
        "Senior Services &amp; the Senior Center at the Farmer's Market</a>"
        "</h4></div></div></td>"
        '<a href="/attend/events">All Events</a>'
        '<a href="/attend/events?type=story">Story Times</a>'
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events(
        "https://www.ahml.info/attend/events", detail_link_pattern=r"scheduling/reservation/\d+"
    )
    titles = {i["title"] for i in items}
    assert titles == {"Senior Services & the Senior Center at the Farmer's Market"}
    assert "All Events" not in titles
    assert "Story Times" not in titles


@patch("fetchers.requests.get")
def test_fetch_html_events_resolves_relative_hrefs_to_absolute(mock_get):
    # Real production bug (found 2026-09-16 via the RSS feed's generated
    # output): AHML's Drupal calendar links with a page-relative href
    # ("/scheduling/reservation/218675"), correct for a browser on
    # ahml.info itself, but wrong once copied verbatim into this site's
    # own pages/feed - a reader's browser resolves it against *this*
    # site's domain instead, silently sending them to the wrong host.
    html = (
        '<h4 class="event_title">'
        '<a class="use-ajax" href="/scheduling/reservation/218675">Baby Time</a>'
        "</h4>"
    )
    mock_get.return_value = _mock_response(html, url="https://www.ahml.info/attend/events")
    items = fetch_html_events(
        "https://www.ahml.info/attend/events", detail_link_pattern=r"scheduling/reservation/\d+"
    )
    assert items[0]["url"] == "https://www.ahml.info/scheduling/reservation/218675"


@patch("fetchers.requests.get")
def test_fetch_html_events_leaves_already_absolute_hrefs_unchanged(mock_get):
    html = '<a href="https://example.org/event/12345">Real Event Here Today</a>'
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events("https://example.org/events")
    assert items[0]["url"] == "https://example.org/event/12345"


@patch("fetchers.requests.get")
def test_fetch_html_events_resolves_relative_href_against_the_post_redirect_url(mock_get):
    # Same redirect-base fix as fetch_rss: a source's configured URL can
    # 301 to a new host, and a relative href on the final page must
    # resolve against that final URL (resp.url), not the pre-redirect one.
    html = '<a href="/event/12345">Real Event Here Today</a>'
    mock_get.return_value = _mock_response(html, url="https://newsite.example.org/events")
    items = fetch_html_events("https://oldsite.example.org/events")
    assert items[0]["url"] == "https://newsite.example.org/event/12345"


@patch("fetchers.requests.get")
def test_fetch_html_events_extracts_nearby_data_date_attribute(mock_get):
    # AHML's Drupal calendar stamps each day's <td> with
    # data-date="YYYY-MM-DD" (confirmed 2026-08-28 from real page source),
    # a real per-event date signal the link extractor otherwise has no way
    # to see (it's a flat parser with no DOM/ancestor context). Mirrors the
    # real markup shape: data-date on the enclosing day cell, several
    # nested divs, then the event link deep inside.
    html = (
        '<td id="calendar-2026-08-15-0" data-date="2026-08-15" '
        'data-day-of-month="15" headers="Saturday" class="single-day past">'
        '<div class="inner"><div class="item"><div class="view-item">'
        '<div class="calendar monthview">'
        '<div class="calendar.218675.field_start_time.0.0 contents">'
        '<span class="mobile-day-of-month">15</span>'
        '<h4 class="event_title">'
        '<time datetime="2026-08-15T14:00:00Z">09:00:00</time>'
        '<a class="use-ajax" href="/scheduling/reservation/218675">'
        "Senior Services &amp; the Senior Center at the Farmer's Market</a>"
        "</h4></div></div></div></div></div></td>"
        # A different day's cell shouldn't leak its date onto this event.
        '<td data-date="2026-08-16"><a href="/scheduling/reservation/218900">'
        "Sunday Storytime</a></td>"
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events(
        "https://www.ahml.info/attend/events", detail_link_pattern=r"scheduling/reservation/\d+"
    )
    by_title = {i["title"]: i["date"] for i in items}
    assert by_title["Senior Services & the Senior Center at the Farmer's Market"] == "2026-08-15"
    assert by_title["Sunday Storytime"] == "2026-08-16"


@patch("fetchers.requests.get")
def test_fetch_html_events_mount_prospect_calendar_uses_event_link_pattern(mock_get):
    # mountprospect.org (Village of Mount Prospect) runs a Vision
    # Internet-style CMS calendar; each real event links to
    # /Home/Components/Calendar/Event/<event id>/<section navid> - e.g.
    # /Home/Components/Calendar/Event/27357/1044 - confirmed 2026-08-28
    # from a real event link and page source the site owner supplied. The
    # site's main nav links (unrelated /Home/... paths) must not match.
    html = (
        '<td class="calendar_weekendday calendar_day_with_items">'
        '<div class="calendar_items"><div class="calendar_item">'
        '<span class="calendar_eventtime">9:00 AM</span>'
        '<a class="calendar_eventlink" '
        'href="/Home/Components/Calendar/Event/27357/1044?curm=9&amp;cury=2026" '
        'title="Coffee with Council">Coffee with Council</a>'
        "</div></div></td>"
        '<a href="/services/calendar">Village Calendar</a>'
        '<a href="/home">Village Home Page</a>'
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events(
        "https://www.mountprospect.org/services/calendar",
        detail_link_pattern=r"Home/Components/Calendar/Event/\d+/\d+",
    )
    titles = {i["title"] for i in items}
    assert titles == {"Coffee with Council"}
    assert "Village Calendar" not in titles
    assert "Village Home Page" not in titles


@patch("fetchers.requests.get")
def test_fetch_html_events_mount_prospect_calendar_extracts_aria_label_date(mock_get):
    # mountprospect.org's Calendar has no data-date attribute (unlike
    # AHML's Drupal calendar) - its only date signal is the day cell's
    # accessible aria-label, e.g.
    # aria-label="Scheduled events, Saturday, September 12, 2026" -
    # confirmed 2026-08-28 from real page source.
    html = (
        '<td class="calendar_weekendday calendar_day_with_items" style="width: 14%;" '
        'aria-label="Scheduled events, Saturday, September 12, 2026" aria-expanded="false">'
        '<span class="calendar_day_value" aria-hidden="true">12</span>'
        '<div class="calendar_items"><div class="calendar_item">'
        '<span class="calendar_eventtime">9:00 AM</span>'
        '<a class="calendar_eventlink" '
        'href="/Home/Components/Calendar/Event/27357/1044?curm=9&amp;cury=2026" '
        'title="Coffee with Council">Coffee with Council</a>'
        "</div></div></td>"
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events(
        "https://www.mountprospect.org/services/calendar",
        detail_link_pattern=r"Home/Components/Calendar/Event/\d+/\d+",
    )
    assert items[0]["date"] == "September 12, 2026"


@patch("fetchers.requests.get")
def test_fetch_html_events_falls_back_to_default_keywords_when_none_given(mock_get):
    mock_get.return_value = _mock_response(SAMPLE_HTML)
    items = fetch_html_events("https://example.org/events", keywords=None)
    titles = {i["title"] for i in items}
    assert "Summer Concert Series" in titles


@patch("fetchers.requests.get")
def test_fetch_html_events_prefers_event_detail_links_over_nav(mock_get):
    # Regression test: the first production run of this scraper against
    # mppl.org/events/ returned only nav labels like "All Events" and
    # "Special Events" because they matched the keyword filter - never any
    # real events. Communico's /event/<id> links are the reliable signal.
    mock_get.return_value = _mock_response(COMMUNICO_STYLE_HTML)
    items = fetch_html_events("https://mppl.libnet.info/events")
    titles = {i["title"] for i in items}
    assert titles == {"Library Closed", "Developmental Playgroup"}
    assert "All Events" not in titles
    assert "Special Events" not in titles
    assert "Reading and Activity Programs" not in titles


@patch("fetchers.requests.get")
def test_fetch_html_events_denylists_known_nav_labels_in_fallback(mock_get):
    # When no /event/<id> links exist at all, the keyword fallback must
    # still not resurrect known nav boilerplate.
    html = '<a href="/special-events">Special Events</a><a href="/x">Craft Camp Signup</a>'
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events("https://example.org/events")
    titles = {i["title"] for i in items}
    assert titles == {"Craft Camp Signup"}


@patch("fetchers.requests.get")
def test_fetch_html_events_denylists_libcal_and_civicplus_chrome(mock_get):
    # ROADMAP.md item 175 (forty-first research pass): found in real
    # production output, not crafted first - Des Plaines, Palatine, and
    # Wheeling's Library/Village/Park District sources (none with a
    # confirmed detail_link_pattern) were all falling into this exact
    # fallback branch and returning generic nav/account/legal chrome as
    # "events" purely because a keyword substring matched ("my EVENTS",
    # "news & EVENTS", "PROGRAM guide"). "Copyright Notices" confirmed on
    # two unrelated civicplus-template domains (palatine.il.us,
    # wheelingil.gov), "My events" confirmed on calendar.dppl.org (a
    # LibCal system, same false-positive shape item 9 first found on a
    # different LibCal URL) - a real recurring platform pattern, not a
    # one-off typo to patch and forget.
    html = (
        '<a href="https://calendar.dppl.org/myevents">My events</a>'
        '<a href="https://www.dpparks.org/events/">Programs / Event Tickets</a>'
        '<a href="https://www.wheelingil.gov/civicalerts.aspx">News &amp; Events</a>'
        '<a href="https://www.palatine.il.us/site/copyright">Copyright Notices</a>'
        '<a href="/x">Fall Festival Craft Fair</a>'
    )
    mock_get.return_value = _mock_response(html)
    # "notice" isn't in DEFAULT_KEYWORDS - real production configs for the
    # two civicplus sources above (Palatine's Village News, Wheeling's
    # Village Calendar) both add it, which is exactly how "Copyright
    # Notices" reached the denylist check in the wild rather than being
    # excluded by the keyword filter before ever getting there.
    items = fetch_html_events(
        "https://example.org/events",
        keywords=["event", "program", "notice", "festival"],
    )
    titles = {i["title"] for i in items}
    assert titles == {"Fall Festival Craft Fair"}


@patch("fetchers.requests.get")
def test_fetch_html_events_dedupes_identical_title_and_url_in_fallback(mock_get):
    # ROADMAP.md item 140: found in a real production build, not crafted
    # first - Des Plaines' D62 calendar page (item 138) links the exact
    # same closure notice more than once (an "ICS:"/"All Schools:"-
    # prefixed add-to-calendar variant alongside the plain listing), and
    # every link in this fallback branch shares one generic listing-page
    # url (there's no per-event detail link here, unlike the branch
    # above that already dedupes) - so the live site rendered "No
    # School (Labor Day)" twice and "No School (Parent-Teacher
    # Conferences)" four times over for what's really one closure each.
    html = (
        '<a href="/calendars">All Schools: No School (Labor Day)</a>'
        '<a href="/calendars">All Schools: No School (Labor Day)</a>'
        '<a href="/calendars">ICS: No School (Parent-Teacher Conferences)</a>'
        '<a href="/calendars">ICS: No School (Parent-Teacher Conferences)</a>'
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events("https://example.org/calendars", keywords=["no school"])
    titles = [i["title"] for i in items]
    assert titles == [
        "All Schools: No School (Labor Day)",
        "ICS: No School (Parent-Teacher Conferences)",
    ]


@patch("fetchers.requests.get")
def test_fetch_html_events_keeps_distinct_titles_sharing_one_page_url(mock_get):
    # The fix above must not overcorrect: two genuinely different closures
    # that happen to share one generic listing-page url (the normal case
    # for every source in this fallback branch, which exists precisely
    # because it has no distinct per-event detail links) are not
    # duplicates of each other just because their url matches - only
    # (title, url) together identifies a real duplicate.
    html = (
        '<a href="/calendars">No School (Labor Day)</a>'
        '<a href="/calendars">No School (Parent-Teacher Conferences)</a>'
    )
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events("https://example.org/calendars", keywords=["no school"])
    titles = {i["title"] for i in items}
    assert titles == {"No School (Labor Day)", "No School (Parent-Teacher Conferences)"}


@patch("fetchers.requests.get")
def test_fetch_html_events_returns_real_empty_list_when_nothing_matches(mock_get):
    # ROADMAP.md Phase 11 #55: a page that's reached successfully but has
    # no matching links returns a real [] - distinct from None (transport
    # failure). This is the "genuinely quiet week" case, not a broken
    # scraper, and must count as real health signal.
    html = '<a href="/about">About Us</a><a href="/staff">Our Staff</a>'
    mock_get.return_value = _mock_response(html)
    items = fetch_html_events("https://example.org/events")
    assert items == []
    assert items is not None


def _mock_weather_response(daily: dict):
    resp = Mock()
    resp.raise_for_status = Mock()
    resp.json = Mock(return_value={"daily": daily})
    return resp


@patch("fetchers.requests.get")
def test_fetch_weather_parses_daily_forecast(mock_get):
    mock_get.return_value = _mock_weather_response(
        {
            "time": ["2026-08-29", "2026-08-30"],
            "temperature_2m_max": [81.4, 76.2],
            "temperature_2m_min": [64.9, 61.1],
            "precipitation_probability_max": [10, 70],
            "weathercode": [1, 61],
        }
    )
    days = fetch_weather(42.0666, -87.9373)
    assert len(days) == 2
    assert days[0] == {
        "date": "2026-08-29",
        "high_f": 81,
        "low_f": 65,
        "precip_percent": 10,
        "label": "Mostly clear",
        "emoji": "\U0001f324️",
        "is_precip": False,
        "snow_in": None,  # item 606: no snowfall_sum in this fixture
    }
    assert days[1]["label"] == "Light rain"
    assert days[1]["is_precip"] is True


@patch("fetchers.requests.get")
def test_fetch_weather_fails_soft_on_error(mock_get):
    mock_get.side_effect = RuntimeError("boom")
    assert fetch_weather(42.0666, -87.9373) == []


@patch("fetchers.requests.get")
def test_fetch_weather_unknown_code_gets_empty_label_not_a_crash(mock_get):
    mock_get.return_value = _mock_weather_response(
        {
            "time": ["2026-08-29"],
            "temperature_2m_max": [81.4],
            "temperature_2m_min": [64.9],
            "precipitation_probability_max": [10],
            "weathercode": [999],
        }
    )
    days = fetch_weather(42.0666, -87.9373)
    assert days[0]["label"] == ""
    assert days[0]["is_precip"] is False


@patch("fetchers.requests.post")
def test_submit_indexnow_returns_true_on_success(mock_post):
    resp = Mock()
    resp.raise_for_status = Mock()
    mock_post.return_value = resp
    ok = submit_indexnow(
        host="withintenmiles.com",
        key="abc123",
        key_location="https://withintenmiles.com/abc123.txt",
        urls=["https://withintenmiles.com/"],
    )
    assert ok is True
    _, kwargs = mock_post.call_args
    assert kwargs["json"] == {
        "host": "withintenmiles.com",
        "key": "abc123",
        "keyLocation": "https://withintenmiles.com/abc123.txt",
        "urlList": ["https://withintenmiles.com/"],
    }


@patch("fetchers.requests.post")
def test_submit_indexnow_fails_soft_on_error(mock_post):
    mock_post.side_effect = RuntimeError("boom")
    ok = submit_indexnow(
        host="withintenmiles.com",
        key="abc123",
        key_location="https://withintenmiles.com/abc123.txt",
        urls=["https://withintenmiles.com/"],
    )
    assert ok is False


# Mirrors the real structure of mountprospect.org/_includes_/published/
# news_list.json (URL-probe round 9, 2026-10-02): an object keyed by
# article ID, a "Mon D, YYYY" date, a site-relative link with escaped
# slashes, and an HTML brief. Stale items sit beside current ones.
REVIZE_NEWS_JSON = """{
  "13": {"date": "Nov 21, 2025", "title": "Mount Prospect Update - November 21, 2025",
         "link": "\\/articles\\/Mount-Prospect-Update-November-21-2025-13.php", "brief": ""},
  "15": {"date": "Sep 28, 2026", "title": "Leaf Collection Starting October 19",
         "link": "\\/articles\\/Leaf-Collection-15.php", "brief": "<p>Curbside leaf pickup &amp; more.</p>"},
  "142": {"date": "Oct 1, 2026", "title": "October 2026 Village Newsletter",
          "link": "\\/articles\\/October-2026-Village-Newsletter-142.php", "brief": "", "seq_no": "0.00"},
  "99": {"date": "", "title": "", "link": "\\/articles\\/untitled.php"}
}"""


@patch("fetchers.requests.get")
def test_fetch_revize_news_json_parses_sorts_newest_first_and_resolves_links(mock_get):
    mock_get.return_value = _mock_response(REVIZE_NEWS_JSON, url="https://www.mountprospect.org/_includes_/published/news_list.json")
    items = fetch_revize_news_json("https://www.mountprospect.org/_includes_/published/news_list.json")
    assert [i["title"] for i in items] == [
        "October 2026 Village Newsletter",
        "Leaf Collection Starting October 19",
        "Mount Prospect Update - November 21, 2025",
    ]
    assert items[0]["url"] == "https://www.mountprospect.org/articles/October-2026-Village-Newsletter-142.php"
    assert items[0]["date"] == "Oct 1, 2026"
    assert items[1]["detail"] == "Curbside leaf pickup & more."
    assert all("_sort" not in i for i in items)


@patch("fetchers.requests.get")
def test_fetch_revize_news_json_applies_the_limit_after_sorting(mock_get):
    mock_get.return_value = _mock_response(REVIZE_NEWS_JSON)
    items = fetch_revize_news_json("https://example.org/news_list.json", limit=1)
    assert [i["title"] for i in items] == ["October 2026 Village Newsletter"]


@patch("fetchers.requests.get")
def test_fetch_revize_news_json_fails_soft_with_failure_info(mock_get):
    mock_get.return_value = _mock_response("<html>not json</html>")
    info = {}
    assert fetch_revize_news_json("https://example.org/news_list.json", failure_info=info) is None
    assert info["exception_class"] == "JSONDecodeError"


def test_revize_news_json_is_a_registered_source_type():
    from fetchers import FETCHERS
    assert FETCHERS["revize_news_json"] is fetch_revize_news_json


@patch("fetchers.requests.get", side_effect=requests.ConnectionError("offline"))
@patch("fetchers.requests.post")
def test_submit_indexnow_records_the_http_status_of_a_rejection(mock_post, _mock_get):
    # ROADMAP.md item 224: every real build logged "403 Client Error" and
    # nothing kept it. The outcome dict now carries the status.
    rejected = Mock()
    rejected.status_code = 403
    rejected.raise_for_status = Mock(side_effect=requests.HTTPError("403 Client Error", response=rejected))
    mock_post.return_value = rejected
    outcome = {}
    ok = submit_indexnow("withintenmiles.com", "abc123", "https://withintenmiles.com/abc123.txt",
                         ["https://withintenmiles.com/"], outcome=outcome)
    assert ok is False
    assert outcome == {"status": 403, "error": "HTTPError", "body": None, "key_file_ok": None,
                       "bing_status": 403, "bing_body": None, "accepted_by": None,
                       "yandex_status": 403, "yandex_body": None, "seznam_status": 403, "seznam_body": None}


@patch("fetchers.requests.get", side_effect=requests.ConnectionError("offline"))
@patch("fetchers.requests.post")
def test_submit_indexnow_records_success_and_transport_errors(mock_post, _mock_get):
    accepted = Mock()
    accepted.status_code = 202
    accepted.raise_for_status = Mock()
    mock_post.return_value = accepted
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is True
    assert outcome == {"status": 202, "error": None, "body": None, "key_file_ok": None,
                       "bing_status": None, "bing_body": None, "accepted_by": "api.indexnow.org", "yandex_status": None, "yandex_body": None, "seznam_status": None, "seznam_body": None}

    mock_post.side_effect = requests.ConnectTimeout("slow")
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is False
    assert outcome == {"status": None, "error": "ConnectTimeout", "body": None, "key_file_ok": None,
                       "bing_status": None, "bing_body": None, "accepted_by": None, "yandex_status": None, "yandex_body": None, "seznam_status": None, "seznam_body": None}
    assert mock_post.call_count == 2  # the accepted call, then the timeout: no second attempt after a network error


# ---- ROADMAP.md item 265: say why IndexNow refused, and prove the key file is fine ----


def _rejection(status, body):
    resp = Mock()
    resp.status_code = status
    resp.text = body
    resp.raise_for_status = Mock(side_effect=requests.HTTPError(f"{status} Client Error", response=resp))
    return resp


def _key_file(status, text):
    resp = Mock()
    resp.status_code = status
    resp.text = text
    return resp


@patch("fetchers.requests.get")
@patch("fetchers.requests.post")
def test_submit_indexnow_keeps_the_reason_code_from_a_rejection(mock_post, mock_get):
    mock_post.return_value = _rejection(403, '{"code":"UserForbiddedToAccessSite","message":"x"}' + " " * 400)
    mock_get.return_value = _key_file(200, "abc123\n")
    outcome = {}
    assert submit_indexnow("h", "abc123", "https://h/abc123.txt", ["https://h/"], outcome=outcome) is False
    assert outcome["status"] == 403
    assert outcome["body"].startswith('{"code":"UserForbiddedToAccessSite"')
    assert len(outcome["body"]) <= 300
    assert outcome["key_file_ok"] is True


@patch("fetchers.requests.get")
@patch("fetchers.requests.post")
def test_submit_indexnow_reports_a_wrong_or_missing_key_file(mock_post, mock_get):
    mock_post.return_value = _rejection(403, "no")
    for response, expected in ((_key_file(200, "something else"), False), (_key_file(404, "Not found"), False)):
        mock_get.return_value = response
        outcome = {}
        submit_indexnow("h", "abc123", "https://h/abc123.txt", ["https://h/"], outcome=outcome)
        assert outcome["key_file_ok"] is expected
    mock_get.side_effect = requests.ConnectTimeout("slow")
    outcome = {}
    submit_indexnow("h", "abc123", "https://h/abc123.txt", ["https://h/"], outcome=outcome)
    assert outcome["key_file_ok"] is None  # could not tell: not the same as wrong


@patch("fetchers.requests.get")
@patch("fetchers.requests.post")
def test_submit_indexnow_does_not_keep_a_body_for_an_accepted_ping(mock_post, mock_get):
    accepted = Mock()
    accepted.status_code = 202
    accepted.text = "ok"
    accepted.raise_for_status = Mock()
    mock_post.return_value = accepted
    mock_get.return_value = _key_file(200, "k")
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is True
    assert outcome["body"] is None and outcome["key_file_ok"] is True


def _accepted(status=202):
    resp = Mock()
    resp.status_code = status
    resp.text = ""
    resp.raise_for_status = Mock()
    return resp


@patch("fetchers.requests.get", return_value=_key_file(200, "k"))
@patch("fetchers.requests.post")
def test_a_refusal_from_the_shared_endpoint_is_retried_directly_with_bing(mock_post, _mock_get):
    mock_post.side_effect = [_rejection(403, '{"errorCode":"UserForbiddedToAccessSite"}'), _accepted(200)]
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is True
    assert [c.args[0] for c in mock_post.call_args_list] == ["https://api.indexnow.org/indexnow", "https://www.bing.com/indexnow"]
    assert outcome["status"] == 403 and outcome["bing_status"] == 200 and outcome["accepted_by"] == "www.bing.com"
    assert "UserForbiddedToAccessSite" in outcome["body"]


@patch("fetchers.requests.get", return_value=_key_file(200, "k"))
@patch("fetchers.requests.post")
def test_when_bing_refuses_too_both_answers_are_on_record(mock_post, _mock_get):
    mock_post.side_effect = [_rejection(403, "shared says no"), _rejection(403, '{"errorCode":"X","message":"bing says no"}')]
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is False
    assert outcome["body"] == "shared says no"
    assert outcome["bing_status"] == 403 and "bing says no" in outcome["bing_body"] and outcome["accepted_by"] is None


@patch("fetchers.requests.get", return_value=_key_file(200, "k"))
@patch("fetchers.requests.post")
def test_no_direct_attempt_after_a_network_error_or_without_an_outcome(mock_post, _mock_get):
    mock_post.side_effect = requests.ConnectTimeout("slow")
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is False
    assert mock_post.call_count == 1 and outcome["bing_status"] is None
    mock_post.reset_mock()
    mock_post.side_effect = [_rejection(403, "no")]
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"]) is False
    assert mock_post.call_count == 1  # callers that do not record an outcome get the old single request


@patch("fetchers.requests.get")
@patch("fetchers.requests.post")
def test_submit_indexnow_makes_no_extra_request_without_an_outcome(mock_post, mock_get):
    accepted = Mock()
    accepted.status_code = 202
    accepted.raise_for_status = Mock()
    mock_post.return_value = accepted
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"]) is True
    mock_get.assert_not_called()


def _localist_payload():
    import json

    def ev(title, start, all_day=False, types=None):
        return {"event": {"title": title, "description_text": "Open to the public.", "localist_url": f"https://events.harpercollege.edu/event/{title.replace(' ', '-').lower()}",
                          "event_instances": [{"event_instance": {"start": start, "all_day": all_day}}]}}
    return json.dumps({"events": [
        ev("Jazz Ensemble Concert", "2026-10-17T19:30:00-05:00"),
        ev("Student Registration Deadline", "2026-10-17T00:00:00-05:00", all_day=True),
        ev("Faculty Meeting", "2026-10-18T10:00:00-05:00"),
        ev("Film Night", "2026-10-18T18:00:00-05:00"),
        ev("Gallery Opening", "2026-10-19T12:00:00-05:00"),
        ev("Art Show", "2026-10-26T11:00:00-05:00"),
    ]})


@patch("fetchers.requests.get")
def test_fetch_localist_drops_excluded_titles_and_formats_local_dates(mock_get):
    # ROADMAP.md item 286.
    from fetchers import fetch_localist
    mock_get.return_value = _mock_response(content=_localist_payload().encode("utf-8"))
    items = fetch_localist("https://events.harpercollege.edu/api/2/events", exclude_patterns=[r"\b(registration|deadline|meeting)\b"])
    assert [i["title"] for i in items] == ["Jazz Ensemble Concert", "Film Night", "Gallery Opening", "Art Show"]
    assert items[0]["date"] == "20261017T193000" and items[0]["url"].endswith("jazz-ensemble-concert")
    assert items[0]["detail"] == "Open to the public."


@patch("fetchers.requests.get")
def test_fetch_localist_caps_events_per_week_and_all_day_dates(mock_get):
    from fetchers import fetch_localist
    mock_get.return_value = _mock_response(content=_localist_payload().encode("utf-8"))
    items = fetch_localist("https://x/api", max_per_week=2)
    # Oct 17-18 are in one ISO week (2 kept of 4); Oct 19 and Oct 26 each start a new week.
    assert [i["title"] for i in items] == ["Student Registration Deadline", "Jazz Ensemble Concert", "Gallery Opening", "Art Show"]
    assert items[0]["date"] == "20261017"  # all-day: date only


@patch("fetchers.requests.get")
def test_fetch_localist_fails_soft(mock_get):
    from fetchers import fetch_localist
    mock_get.side_effect = RuntimeError("boom")
    assert fetch_localist("https://x/api") is None


class _R:
    def __init__(self, body=None, code=200): self._b, self.status_code = body or {}, code
    def json(self): return self._b
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(self.status_code)


def test_bing_submission_caps_at_the_quota_and_records_the_outcome():
    from fetchers import submit_bing_urls
    calls = []

    def request(method, url, **kw):
        calls.append((method, url.rsplit("/", 1)[-1], kw.get("json")))
        return _R({"d": {"DailyQuota": 2}}) if method == "GET" else _R()

    outcome = {}
    sent = submit_bing_urls("https://x.org", "KEY", ["https://x.org/a/", "https://x.org/b/", "https://x.org/c/"], outcome=outcome, request=request)
    assert sent == ["https://x.org/a/", "https://x.org/b/"]
    assert [c[:2] for c in calls] == [("GET", "GetUrlSubmissionQuota"), ("POST", "SubmitUrlbatch")] and calls[1][2]["siteUrl"] == "https://x.org"
    assert outcome["quota"] == 2 and outcome["sent"] == 2 and outcome["status"] == 200 and outcome["channel"] == "bing_api"


def test_bing_submission_sends_nothing_on_zero_quota_and_fails_soft():
    from fetchers import submit_bing_urls
    zero = lambda method, url, **kw: _R({"d": {"DailyQuota": 0}})
    o = {}
    assert submit_bing_urls("https://x.org", "K", ["https://x.org/a/"], outcome=o, request=zero) == [] and o["sent"] == 0 and o["quota"] == 0

    def boom(*a, **k): raise RuntimeError("down")
    o = {}
    assert submit_bing_urls("https://x.org", "K", ["https://x.org/a/"], outcome=o, request=boom) == [] and o["error"] == "RuntimeError"


def test_safe_http_url_keeps_only_plain_web_links():
    from fetchers import safe_http_url
    assert safe_http_url("https://example.org/e?id=1") == "https://example.org/e?id=1" and safe_http_url("  http://x.org/a ") == "http://x.org/a"
    for bad in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<script>1</script>", "vbscript:x", "//evil.example/x", "/relative", "https://x.org/a b", 'https://x.org/"onmouseover="x', "https://x.org/<script>", None, "", 5):
        assert safe_http_url(bad) == "", bad


@patch("fetchers.requests.get", side_effect=requests.ConnectionError("offline"))
@patch("fetchers.requests.post")
def test_submit_indexnow_falls_back_to_yandex_and_seznam_when_shared_and_bing_refuse(mock_post, _mock_get):
    # ROADMAP.md item 450: a 403 / 403 / 200 sequence records yandex.com as the accepting engine.
    def reply(code, body=""):
        r = Mock()
        r.status_code = code
        r.text = body
        r.raise_for_status = Mock(side_effect=requests.HTTPError(f"{code}", response=r)) if code >= 400 else Mock()
        return r
    mock_post.side_effect = [reply(403, "UserForbiddedToAccessSite"), reply(403, "UserForbiddedToAccessSite"), reply(200), reply(202)]
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is True
    assert outcome["accepted_by"] == "yandex.com" and outcome["yandex_status"] == 200 and outcome["seznam_status"] == 202
    assert [c.args[0] for c in mock_post.call_args_list] == [
        "https://api.indexnow.org/indexnow", "https://www.bing.com/indexnow", "https://yandex.com/indexnow", "https://search.seznam.cz/indexnow"]
    # all refuse: every status and the start of each body is on record
    mock_post.side_effect = [reply(403, "a"), reply(403, "b"), reply(403, "c" * 400), reply(429, "d")]
    outcome = {}
    assert submit_indexnow("h", "k", "https://h/k.txt", ["https://h/"], outcome=outcome) is False
    assert (outcome["status"], outcome["bing_status"], outcome["yandex_status"], outcome["seznam_status"]) == (403, 403, 403, 429)
    assert outcome["yandex_body"] == "c" * 300 and outcome["seznam_body"] == "d" and outcome["accepted_by"] is None


@patch("fetchers.requests.get")
def test_fetch_ics_keeps_the_source_end_time(mock_get):
    # ROADMAP.md item 463: DTEND is carried so calendar links use the real end.
    ics = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Craft Fair\nDTSTART:20991107T090000\nDTEND:20991107T160000\nEND:VEVENT\nEND:VCALENDAR\n"
    mock_get.return_value = _mock_response(ics)
    items = fetch_ics("https://example.org/cal.ics")
    assert items[0]["end_date"] == "20991107T160000"


def _json_response(payload, url="https://www.ahpd.org/"):
    resp = _mock_response(json.dumps(payload), url=url)
    resp.json = Mock(return_value=payload)
    return resp


@patch("fetchers.requests.get")
def test_tribe_events_reads_month_exports_first_across_the_year_end(mock_get):
    # ROADMAP.md item 465: the month exports are the same ?ical=1 family the sites already serve.
    from fetchers import fetch_tribe_events
    month_ics = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:{t}\nDTSTART:{d}\nDTEND:{e}\nEND:VEVENT\nEND:VCALENDAR\n"
    calls = []

    def fake(url, **kw):
        calls.append(url)
        if "/events/month/2099-11/" in url:
            return _mock_response(month_ics.format(t="Nov Show", d="20991120T190000", e="20991120T210000"))
        if "/events/month/2099-12/" in url:
            return _mock_response(month_ics.format(t="Frostival", d="20991212T100000", e="20991212T123000"))
        return _mock_response("BEGIN:VCALENDAR\nEND:VCALENDAR\n")

    mock_get.side_effect = fake
    items = fetch_tribe_events("webcal://www.ahpd.org/events/?post_type=tribe_events&ical=1&eventDisplay=list", today=date(2099, 11, 7))
    assert [i["title"] for i in items] == ["Nov Show", "Frostival"] and items[1]["end_date"] == "20991212T123000"
    # Item 744: REST is tried first; here it answers no JSON, so the month exports follow.
    assert "wp-json" in calls[0] and calls[1:] == [f"https://www.ahpd.org/events/month/{m}/?ical=1" for m in ("2099-11", "2099-12", "2100-01")]


@patch("fetchers.requests.get")
def test_tribe_events_uses_the_rest_route_when_month_exports_are_refused(mock_get):
    from fetchers import fetch_tribe_events
    page1 = {"events": [
        {"title": "Frostival &amp; Cocoa", "start_date": "2026-12-12 10:00:00", "end_date": "2026-12-12 12:30:00", "all_day": False, "url": "https://www.ahpd.org/event/frostival/", "description": "<p>Visit with <b>Santa</b></p>"},
    ], "next_rest_url": "https://www.ahpd.org/wp-json/tribe/events/v1/events?page=2"}
    page2 = {"events": [
        {"title": "Winter Break Camp", "start_date": "2026-12-21 00:00:00", "end_date": "2026-12-23 23:59:59", "all_day": True, "url": "https://www.ahpd.org/event/camp/"},
    ]}
    refused = Mock(status_code=403)
    pages = iter([_json_response(page1), _json_response(page2)])

    def fake(url, **kw):
        if "/events/month/" in url:
            raise requests.HTTPError("403", response=refused)
        return next(pages)

    mock_get.side_effect = fake
    items = fetch_tribe_events("https://www.ahpd.org/events/?ical=1", today=date(2026, 11, 7))
    rest_calls = [c.args[0] for c in mock_get.call_args_list if "wp-json" in c.args[0]]
    assert rest_calls[0].startswith("https://www.ahpd.org/wp-json/tribe/events/v1/events?start_date=2026-11-07&end_date=2027-01-21")
    assert sum("/events/month/" in c.args[0] for c in mock_get.call_args_list) == 0  # item 744: REST answers first, no month tries
    assert items[0] == {"title": "Frostival & Cocoa", "detail": "Visit with Santa", "url": "https://www.ahpd.org/event/frostival/", "date": "20261212T100000", "end_date": "20261212T123000"}
    assert items[1]["date"] == "20261221" and items[1]["end_date"] == "20261224"  # all day, exclusive end


@patch("fetchers.requests.get")
def test_tribe_events_caps_rest_pages_and_ignores_off_site_next_links(mock_get):
    from fetchers import TRIBE_PAGE_CAP, _tribe_rest
    page = {"events": [{"title": "E", "start_date": "2026-11-20 10:00:00", "all_day": False, "url": "u"}], "next_rest_url": "https://www.ahpd.org/wp-json/tribe/events/v1/events?page=n"}
    mock_get.side_effect = lambda *a, **k: _json_response(page)
    _tribe_rest("https://www.ahpd.org", date(2026, 11, 7), 500)
    assert mock_get.call_count == TRIBE_PAGE_CAP
    mock_get.reset_mock()
    mock_get.side_effect = [_json_response(dict(page, next_rest_url="https://evil.example/x"))]
    assert len(_tribe_rest("https://www.ahpd.org", date(2026, 11, 7), 500)) == 1 and mock_get.call_count == 1


@patch("fetchers.time.sleep")
@patch("fetchers.requests.get")
def test_tribe_events_gives_an_unreachable_host_one_try_of_the_old_export_only(mock_get, _sleep):
    from fetchers import RETRY_ATTEMPTS, fetch_tribe_events
    mock_get.side_effect = requests.ConnectTimeout("down")
    info = {}
    assert fetch_tribe_events("https://www.mppd.org/?post_type=tribe_events&ical=1", failure_info=info, today=date(2026, 11, 7)) is None
    urls = [c.args[0] for c in mock_get.call_args_list]
    # Item 744: REST is tried first; a host that doesn't connect skips the month exports.
    assert sum("wp-json" in u for u in urls) == RETRY_ATTEMPTS and not any("/events/month/" in u for u in urls)
    assert urls[-1] == "https://www.mppd.org/?post_type=tribe_events&ical=1" and info["exception_class"] == "ConnectTimeout"


@patch("fetchers.requests.get")
def test_tribe_events_falls_through_when_month_exports_parse_to_nothing(mock_get):
    from fetchers import fetch_tribe_events
    old = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Old export\nDTSTART:20991101T100000\nEND:VEVENT\nEND:VCALENDAR\n"
    mock_get.side_effect = lambda url, **kw: (_mock_response("<html>not a calendar</html>") if "/events/month/" in url
                                             else (_ for _ in ()).throw(requests.HTTPError("403", response=Mock(status_code=403))) if "wp-json" in url
                                             else _mock_response(old))
    assert [i["title"] for i in fetch_tribe_events("https://x.org/events/?ical=1", today=date(2099, 11, 7))] == ["Old export"]



@patch("fetchers.requests.get")
def test_tribe_events_treats_a_repeated_month_as_an_ignored_parameter_and_tries_rest(mock_get):
    # ROADMAP.md item 468: AHPD answered the month exports with the same 11 events every time.
    from fetchers import fetch_tribe_events
    same = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Same list\nDTSTART:20991110T100000\nEND:VEVENT\nEND:VCALENDAR\n"
    rest = {"events": [{"title": "Frostival", "start_date": "2099-12-12 10:00:00", "end_date": "2099-12-12 12:30:00", "all_day": False, "url": "u"}]}

    def fake(url, **kw):
        if "/events/month/" in url:
            return _mock_response(same)
        return _json_response(rest)

    mock_get.side_effect = fake
    info = {}
    items = fetch_tribe_events("https://www.ahpd.org/events/?ical=1", failure_info=info, today=date(2099, 11, 7))
    assert [i["title"] for i in items] == ["Frostival"] and info["route"] == "rest"


@patch("fetchers.requests.get")
def test_html_events_follows_pages_until_one_adds_nothing_and_respects_the_cap(mock_get):
    # ROADMAP.md item 471.
    from fetchers import HTML_PAGE_CAP, fetch_html_events

    def page(*titles):
        links = "".join(f'<a href="/event/{t.lower().replace(" ", "-")}">{t} event</a>' for t in titles)
        return _mock_response(f"<html><body>{links}</body></html>", url="https://lib.example/events/upcoming")

    pages = {"": page("Story A", "Craft B"), "?page=1": page("Lego C"), "?page=2": page("Lego C")}
    mock_get.side_effect = lambda url, **kw: pages.get(url.replace("https://lib.example/events/upcoming", ""), page())
    items = fetch_html_events("https://lib.example/events/upcoming", pages=6)
    assert [i["title"] for i in items] == ["Story A event", "Craft B event", "Lego C event"]
    assert mock_get.call_count == 3  # page 2 added nothing new, so it stopped
    mock_get.reset_mock()
    counter = iter(range(100))
    mock_get.side_effect = lambda url, **kw: page(f"Item {next(counter)}")
    fetch_html_events("https://lib.example/events/upcoming", pages=50)
    assert mock_get.call_count == HTML_PAGE_CAP
    mock_get.reset_mock()
    mock_get.side_effect = lambda url, **kw: page("Only")
    fetch_html_events("https://lib.example/events/upcoming")
    assert mock_get.call_count == 1  # no `pages`: one request, as before


@patch("fetchers.requests.get")
def test_fetch_ics_reads_status(mock_get):
    # ROADMAP.md item 504: STATUS:CANCELLED reaches the item.
    ics = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Family Skate\nDTSTART:20991205T100000\nSTATUS:CANCELLED\nEND:VEVENT\nEND:VCALENDAR\n"
    mock_get.return_value = _mock_response(ics)
    items = fetch_ics("https://example.org/cal.ics")
    assert items[0]["status"] == "CANCELLED"


def test_rainout_list_and_extension_parsing():
    # ROADMAP.md item 514: the markup probe rounds 44 and 45 recorded.
    import fetchers
    page = ('<div class="cell2 padding5 tborder"><h5><a href="https://rainoutline.com/search/extension/8475742233/37">Skate on Eastman Ice Rink</a></h5></div>'
            '<div class="cell2 padding5 tborder"><h5><a href="https://rainoutline.com/search/extension/8475742233/31">Camelot Pool</a></h5></div>'
            '<a href="https://rainoutline.com/search/extension/8475742233/37">Skate on Eastman Ice Rink</a>')
    assert fetchers.parse_rainout_list(page, "8475742233") == [{"ext": "37", "name": "Skate on Eastman Ice Rink"}, {"ext": "31", "name": "Camelot Pool"}]
    ext = ('<span class="status2">Canceled</span>&nbsp;-&nbsp;Closed for the season. See you in 2027! <br /><br /> '
           '<span class="clue"><em>Last updated at 8/31/26 3:24 pm by AHPD</em></span>')
    assert fetchers.parse_rainout_extension(ext) == {"status": "Canceled", "note": "Closed for the season. See you in 2027!", "updated": "8/31/26 3:24 pm"}
    assert fetchers.parse_rainout_extension("<p>nothing</p>") is None


def test_runsignup_races_keep_this_towns_races_in_the_window():
    # ROADMAP.md item 511.
    from datetime import date
    import fetchers
    data = {"races": [
        {"race": {"name": "Arlington Heights Turkey Trot", "next_date": "11/26/2026", "url": "https://runsignup.com/Race/IL/ArlingtonHeights/ArlingtonHeightsTurkeyTrot",
                  "address": {"city": "Arlington Heights"}, "is_draft_race": "F", "is_private_race": "F",
                  "events": [{"name": "5K Run/Walk", "start_time": "11/26/2026 09:00"}, {"name": "Kids Fun Run", "start_time": "11/26/2026 08:30"}]}},
        {"race": {"name": "Fall 10K", "next_date": "09/26/2027", "url": "https://r/f", "address": {"city": "Arlington Heights"}, "events": []}},
        {"race": {"name": "Schaumburg Jingle 5K", "next_date": "12/05/2026", "url": "https://r/s", "address": {"city": "Schaumburg"}, "events": []}},
        {"race": {"name": "Draft Run", "next_date": "12/01/2026", "url": "https://r/d", "address": {"city": "Arlington Heights"}, "is_draft_race": "T"}},
    ]}
    items = fetchers.parse_runsignup_races(data, date(2026, 11, 16), ["Arlington Heights"])
    assert [i["title"] for i in items] == ["Arlington Heights Turkey Trot"]
    assert items[0]["date"] == "20261126T083000" and items[0]["kids_race"] and "Kids Fun Run" in items[0]["detail"]


def test_tribe_venues_reads_venue_and_coordinates(monkeypatch):
    # ROADMAP.md item 519.
    import fetchers
    class R:
        def json(self):
            return {"events": [{"title": "Nature Story Trail", "start_date": "2026-11-21 10:00:00", "end_date": "2026-11-21 11:00:00", "url": "https://fpdcc.com/event/x/",
                                "excerpt": "<p>Free. Ages 2-6.</p>", "venue": {"venue": "Crabtree Nature Center", "city": "Barrington Hills", "geo_lat": "42.1117", "geo_lng": "-88.1617"}}]}
    fetchers._TRIBE_VENUE_CACHE.clear()
    monkeypatch.setattr(fetchers, "_get", lambda url: R())
    items = fetchers.fetch_tribe_venues("https://fpdcc.com/wp-json/tribe/events/v1/events?categories=north")
    assert items[0]["venue_name"] == "Crabtree Nature Center" and items[0]["lat"] == 42.1117 and items[0]["date"] == "20261121T100000"
    assert items[0]["detail"] == "Free. Ages 2-6."


def test_tribe_events_retries_once_after_a_connect_timeout(monkeypatch):
    # ROADMAP.md item 622: the park districts' shared ConnectTimeout.
    import fetchers
    calls, slept = [], []
    monkeypatch.setattr(fetchers, "_tribe_months", lambda base, today, limit: (None, {"exception_class": "ConnectTimeout", "status_code": None}))

    def no_rest(base, today, limit):  # item 744: REST is tried first; never reach the real site
        raise requests.ConnectTimeout("down")
    monkeypatch.setattr(fetchers, "_tribe_rest", no_rest)

    def ics(url, limit, failure_info=None):
        calls.append(url)
        if len(calls) == 1:
            failure_info.update(exception_class="ConnectTimeout", status_code=None)
            return None
        return [{"title": "Skate", "date": "20261212", "url": "https://x/s", "detail": ""}]
    monkeypatch.setattr(fetchers, "fetch_ics", ics)
    monkeypatch.setattr(fetchers.time, "sleep", lambda s: slept.append(s))
    info: dict = {}
    got = fetchers.fetch_tribe_events("https://www.mppd.org/?post_type=tribe_events&ical=1", failure_info=info)
    assert got and len(calls) == 2 and slept == [fetchers.TRIBE_CONNECT_RETRY_WAIT] and info["route"] == "list_ics_retry"


def test_squarespace_events_reads_upcoming_items(monkeypatch):
    # ROADMAP.md item 630: the Des Plaines History Center's calendar JSON.
    import fetchers

    class R:
        url = "https://desplaineshistory.org/programs/calendar?format=json"

        def json(self):
            return {"upcoming": [{"title": "Winter Fair", "startDate": 1765645200000, "fullUrl": "/programs/calendar/2026-winter-fair", "excerpt": "<p>Crafts &amp; cocoa.</p>"},
                                 {"title": "", "startDate": 1765645200000}], "past": [{"title": "Old talk", "startDate": 1400000000000}]}
    monkeypatch.setattr(fetchers, "_get", lambda url: R())
    [e] = fetchers.fetch_squarespace_events(R.url)
    assert e["title"] == "Winter Fair" and e["url"] == "https://desplaineshistory.org/programs/calendar/2026-winter-fair"
    assert e["detail"] == "Crafts & cocoa." and e["date"].startswith("2025-12-13")


@patch("fetchers.requests.get")
def test_tribe_rest_reads_every_page_and_wins_over_a_404_list_export(mock_get):
    """ROADMAP.md items 744/745: two REST pages of ten give twenty; the old export's 404 never matters."""
    from fetchers import fetch_tribe_events
    def page(n, nxt):
        return {"events": [{"title": f"E{n}-{i}", "start_date": f"2027-01-{10 + i:02d} 10:00:00", "all_day": False, "url": f"https://cityofsupport.org/e/{n}{i}"} for i in range(10)],
                **({"next_rest_url": nxt} if nxt else {})}
    pages = iter([_json_response(page(1, "https://cityofsupport.org/wp-json/tribe/events/v1/events?page=2")), _json_response(page(2, None))])

    def fake(url, **kw):
        if "wp-json" in url:
            return next(pages)
        raise requests.HTTPError("404", response=Mock(status_code=404))

    mock_get.side_effect = fake
    info = {}
    items = fetch_tribe_events("https://cityofsupport.org/all-events/?ical=1", failure_info=info, today=date(2027, 1, 2))
    assert len(items) == 20 and info["route"] == "rest"


@patch("fetchers.requests.get")
def test_tribe_rest_follows_http_or_bare_host_next_links_and_total_pages(mock_get):
    """Item 744 follow-up: AHPD came back with exactly ten."""
    from fetchers import _tribe_rest
    def page(n):
        return {"events": [{"title": f"E{n}-{i}", "start_date": "2027-01-10 10:00:00", "all_day": False, "url": "u"} for i in range(10)]}
    p1 = dict(page(1), next_rest_url="http://ahpd.org/wp-json/tribe/events/v1/events?page=2")
    p2 = dict(page(2), total_pages=3)
    p3 = page(3)
    seen = []
    resp = iter([_json_response(p1), _json_response(p2), _json_response(p3)])
    mock_get.side_effect = lambda url, **kw: (seen.append(url), next(resp))[1]
    items = _tribe_rest("https://www.ahpd.org", date(2027, 1, 2), 500)
    assert len(items) == 30
    assert seen[1] == "https://www.ahpd.org/wp-json/tribe/events/v1/events?page=2" and seen[2].endswith("&page=3")
    mock_get.reset_mock()
    mock_get.side_effect = lambda url, **kw: _json_response(dict(page(1), next_rest_url="https://evil.example/wp-json/x"))
    assert len(_tribe_rest("https://www.ahpd.org", date(2027, 1, 2), 500)) == 10  # off-site next links stay ignored


@patch("fetchers.requests.get")
def test_tribe_failure_records_every_route_tried(mock_get):
    """ROADMAP.md item 771: C.I.T.Y. of Support kept only its last route (list_ics, 404)."""
    from fetchers import fetch_tribe_events
    mock_get.side_effect = lambda url, **kw: (_ for _ in ()).throw(requests.HTTPError("404", response=Mock(status_code=404)))
    info = {}
    assert fetch_tribe_events("https://cityofsupport.org/all-events/?ical=1", failure_info=info, today=date(2027, 1, 2)) is None
    assert [r["route"] for r in info["routes"]] == ["rest", "month_ics", "list_ics"]
    assert info["routes"][0]["status_code"] == 404 and info["routes"][-1]["status_code"] == 404
