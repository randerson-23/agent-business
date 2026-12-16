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
