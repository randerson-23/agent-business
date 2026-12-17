"""ROADMAP.md item 652: Meet Chicago Northwest's RSS, each item placed by its page."""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_digest  # noqa: E402
import fetchers  # noqa: E402

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Events Calendar</title>
<item><title>Winter Lights Walk</title><link>https://www.chicagonorthwest.com/event/winter-lights/1/</link>
<category><![CDATA[ Kid-Friendly ]]></category><pubDate>Sat, 19 Dec 2026 23:59:59 -0600</pubDate>
<description><![CDATA[ <img src='x.jpg'/> Starting 12/19/2026 - <p>Lanterns and cocoa.</p> ]]></description></item>
<item><title>Holiday Train Show</title><link>https://www.chicagonorthwest.com/event/train-show/2/</link>
<category><![CDATA[ Community ]]></category><pubDate>Sun, 20 Dec 2026 23:59:59 -0600</pubDate>
<description><![CDATA[ <p>Model trains.</p> ]]></description></item>
<item><title>Atomic Bingo at Rookies</title><link>https://www.chicagonorthwest.com/event/bingo/3/</link>
<category><![CDATA[ Wine/Beer ]]></category><pubDate>Sat, 19 Dec 2026 23:59:59 -0600</pubDate>
<description><![CDATA[ <p>Bingo.</p> ]]></description></item>
</channel></rss>"""


def _page(name, city, lat, lon):
    ld = {"@context": "https://schema.org", "@graph": [
        {"@type": "Organization", "address": {"addressLocality": "Schaumburg"}},
        {"@type": "Event", "name": "x", "location": {"@type": "Place", "name": name,
         "address": {"@type": "PostalAddress", "addressLocality": city}, "geo": {"@type": "GeoCoordinates", "latitude": lat, "longitude": lon}}}]}
    return f'<html><script type="application/ld+json">{json.dumps(ld)}</script></html>'


class _Resp:
    def __init__(self, text, url):
        self.text, self.content, self.url = text, text.encode(), url


def test_bureau_items_are_placed_by_their_own_pages(monkeypatch, tmp_path):
    pages = {
        "https://www.chicagonorthwest.com/event/winter-lights/1/": _page("Recreation Park", "Arlington Heights", 42.088, -87.985),
        "https://www.chicagonorthwest.com/event/train-show/2/": _page("Schaumburg Convention Center", "Schaumburg", 42.052, -88.046),
    }
    calls = []

    def fake_get(url):
        calls.append(url)
        return _Resp(RSS if url.endswith("/event/rss/") else pages[url], url)

    monkeypatch.setattr(fetchers, "_get", fake_get)
    monkeypatch.setattr(fetchers, "SIMPLEVIEW_PAGES_PATH", tmp_path / "pages.json")
    fetchers._SIMPLEVIEW_CACHE.clear()
    items = fetchers.fetch_simpleview_rss("https://www.chicagonorthwest.com/event/rss/", today=date(2026, 12, 16))
    assert [i["title"] for i in items] == ["Winter Lights Walk", "Holiday Train Show"]  # the bar's bingo is left out
    assert items[0]["date"] == "2026-12-19" and items[0]["detail"] == "Lanterns and cocoa." and items[0]["venue_city"] == "Arlington Heights"
    assert json.loads((tmp_path / "pages.json").read_text())["https://www.chicagonorthwest.com/event/train-show/2/"]["venue_city"] == "Schaumburg"
    # A second build reads the cached pages, not the bureau's.
    fetchers._SIMPLEVIEW_CACHE.clear()
    calls.clear()
    fetchers.fetch_simpleview_rss("https://www.chicagonorthwest.com/event/rss/", today=date(2026, 12, 17))
    assert calls == ["https://www.chicagonorthwest.com/event/rss/"]
    towns = [{"name": "Arlington Heights", "lat": 42.0884, "lon": -87.9806}, {"name": "Palatine", "lat": 42.1103, "lon": -88.0342},
             {"name": "Elk Grove Village", "lat": 42.0039, "lon": -87.9703}]
    ah = build_digest.keep_nearest_town(items, "Arlington Heights", towns)
    assert [i["title"] for i in ah] == ["Winter Lights Walk"]
    nearest = [t["name"] for t in towns if build_digest.keep_nearest_town([items[1]], t["name"], towns)]
    assert len(nearest) == 1  # the Schaumburg show goes to one town only, with its distance shown
    shown = build_digest.keep_nearest_town([items[1]], nearest[0], towns)[0]
    assert shown["distance_note"].startswith("Schaumburg Convention Center · ≈") and "mi from" in shown["distance_note"]


def test_a_page_without_coordinates_drops_its_item(monkeypatch, tmp_path):
    monkeypatch.setattr(fetchers, "_get", lambda url: _Resp(RSS if url.endswith("/event/rss/") else "<html>no ld</html>", url))
    monkeypatch.setattr(fetchers, "SIMPLEVIEW_PAGES_PATH", tmp_path / "pages.json")
    fetchers._SIMPLEVIEW_CACHE.clear()
    assert fetchers.fetch_simpleview_rss("https://www.chicagonorthwest.com/event/rss/", today=date(2026, 12, 16)) == []


def test_a_fixed_run_is_listed_once_through_its_end(monkeypatch, tmp_path):
    """ROADMAP.md item 686: the bureau's RSS dates items by occurrence day, but a
    run's text carries its real dates, so a Dec 21 window still sees it."""
    rss = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Happy Holidays from Nintendo!</title><link>https://www.chicagonorthwest.com/event/nintendo/9/</link>
<pubDate>Wed, 16 Dec 2026 23:59:59 -0600</pubDate><description><![CDATA[ 11/25/2026 to 12/23/2026 - <p>Play the newest games.</p> ]]></description></item>
<item><title>Happy Holidays from Nintendo!</title><link>https://www.chicagonorthwest.com/event/nintendo/9/</link>
<pubDate>Thu, 17 Dec 2026 23:59:59 -0600</pubDate><description><![CDATA[ 11/25/2026 to 12/23/2026 - <p>Play the newest games.</p> ]]></description></item>
<item><title>Old Standing Listing</title><link>https://www.chicagonorthwest.com/event/old/8/</link>
<pubDate>Wed, 16 Dec 2026 23:59:59 -0600</pubDate><description><![CDATA[ 12/08/2024 to 12/16/2026 - <p>Always on.</p> ]]></description></item>
<item><title>Story Walk</title><link>https://www.chicagonorthwest.com/event/walk/7/</link>
<pubDate>Thu, 17 Dec 2026 23:59:59 -0600</pubDate><description><![CDATA[ Starting 12/17/2026 - <p>A walk.</p> ]]></description></item>
</channel></rss>"""
    page = _page("Woodfield Mall", "Schaumburg", 42.047, -88.037)
    monkeypatch.setattr(fetchers, "_get", lambda url: _Resp(rss if url.endswith("/event/rss/") else page, url))
    monkeypatch.setattr(fetchers, "SIMPLEVIEW_PAGES_PATH", tmp_path / "pages.json")
    fetchers._SIMPLEVIEW_CACHE.clear()
    items = fetchers.fetch_simpleview_rss("https://www.chicagonorthwest.com/event/rss/", today=date(2026, 12, 16))
    by = {i["title"]: i for i in items}
    assert [i["title"] for i in items].count("Happy Holidays from Nintendo!") == 1
    assert by["Happy Holidays from Nintendo!"]["date"] == "2026-12-16" and by["Happy Holidays from Nintendo!"]["end_date"] == "2026-12-23"
    assert by["Happy Holidays from Nintendo!"]["detail"] == "Play the newest games."
    assert "Old Standing Listing" not in by
    assert by["Story Walk"]["date"] == "2026-12-17" and "end_date" not in by["Story Walk"]
    ev_day = build_digest.parse_event_date_iso(by["Happy Holidays from Nintendo!"]["end_date"])
    assert ev_day.startswith("2026-12-23")


def test_a_run_appears_in_each_window_it_covers():
    """Item 686: a run dated from today still fills a later week it covers."""
    run = {"title": "Happy Holidays from Nintendo!", "date_iso": "2026-12-17T00:00:00", "run_end": "2026-12-23", "url": "https://x/n",
           "attendable": True, "tags": ["kid_friendly"]}
    one_day = {"title": "Story Walk", "date_iso": "2026-12-17T00:00:00", "url": "https://x/w", "attendable": True}
    blocks = [{"events": [run, one_day]}]
    assert [e["title"] for e in build_digest.filter_events_by_dates(blocks, {date(2026, 12, 19), date(2026, 12, 20)})] == ["Happy Holidays from Nintendo!"]
    assert build_digest.filter_events_by_dates(blocks, {date(2026, 12, 26)}) == []
    weeks = [{"label": "This week", "start": date(2026, 12, 21), "end": date(2026, 12, 27)}]
    groups = build_digest.winter_break_week_groups([run, one_day], weeks)
    assert [e["title"] for e in groups[0]["events"]] == ["Happy Holidays from Nintendo!"]
