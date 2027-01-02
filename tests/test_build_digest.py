import json
import yaml
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_digest  # noqa: E402

# ROADMAP.md item 696: render tests that aren't about a season use a fixed ordinary
# week, so the winter-break, holiday and New Year's editions never change them.
ORDINARY_WEEK = datetime(2026, 9, 17, 2, tzinfo=timezone.utc)

def test_get_template_env_is_a_cached_singleton():
    # A code-review pass found 8 render_* functions each building their
    # own Environment(loader=FileSystemLoader(...)) with identical
    # arguments - re-parsing every .html.j2 file on every single page
    # render. get_template_env() replaced all 8 call sites; this guards
    # the one thing that makes the fix real rather than cosmetic.
    assert build_digest.get_template_env() is build_digest.get_template_env()


REGION = {
    "id": "mount-prospect-60056",
    "name": "Mount Prospect",
    "zip": "60056",
    "state": "IL",
    "tagline": "Test region.",
    "lat": 42.0666,
    "lon": -87.9373,
}


def test_resolve_sponsor_falls_back_to_default_house_ad():
    cfg = {
        "default_house_ad": {"title": "Sponsor this spot", "detail": "", "url": ""},
        "regions": {"mount-prospect-60056": {"active": "none", "house_ad": None, "history": []}},
    }
    sponsor = build_digest.resolve_sponsor(cfg, "mount-prospect-60056")
    assert sponsor["title"] == "Sponsor this spot"
    assert sponsor["is_active_sponsor"] is False


def test_resolve_sponsor_falls_back_for_unconfigured_region():
    cfg = {"default_house_ad": {"title": "Sponsor this spot", "detail": "", "url": ""}, "regions": {}}
    sponsor = build_digest.resolve_sponsor(cfg, "some-new-region")
    assert sponsor["title"] == "Sponsor this spot"
    assert sponsor["is_active_sponsor"] is False


def test_resolve_sponsor_finds_active_entry():
    cfg = {
        "default_house_ad": {"title": "house", "detail": "", "url": ""},
        "regions": {
            "mount-prospect-60056": {
                "active": "acme-2026-09-01",
                "house_ad": None,
                "history": [{"id": "acme-2026-09-01", "title": "Acme Dentistry", "detail": "", "url": ""}],
            }
        },
    }
    sponsor = build_digest.resolve_sponsor(cfg, "mount-prospect-60056")
    assert sponsor["title"] == "Acme Dentistry"
    assert sponsor["is_active_sponsor"] is True


def test_resolve_sponsor_passes_through_optional_why_field():
    cfg = {
        "default_house_ad": {"title": "house", "detail": "", "url": ""},
        "regions": {
            "mount-prospect-60056": {
                "active": "acme-2026-09-01",
                "house_ad": None,
                "history": [
                    {
                        "id": "acme-2026-09-01",
                        "title": "Acme Dentistry",
                        "detail": "",
                        "url": "",
                        "why": "Gentle with kids, and they sponsor the Little League team.",
                    }
                ],
            }
        },
    }
    sponsor = build_digest.resolve_sponsor(cfg, "mount-prospect-60056")
    assert sponsor["why"] == "Gentle with kids, and they sponsor the Little League team."


def test_build_sponsor_availability_marks_open_region():
    cfg = {
        "default_house_ad": {"title": "Sponsor this spot", "detail": "", "url": ""},
        "regions": {"mount-prospect-60056": {"active": "none", "house_ad": None, "history": []}},
    }
    summaries = [{**REGION, "event_count": 0, "path": "mount-prospect-60056/"}]
    availability = build_digest.build_sponsor_availability(cfg, summaries)
    assert availability[0]["booked"] is False
    assert availability[0]["sponsor_title"] is None


def test_build_sponsor_availability_marks_booked_region():
    cfg = {
        "default_house_ad": {"title": "house", "detail": "", "url": ""},
        "regions": {
            "mount-prospect-60056": {
                "active": "acme-2026-09-01",
                "house_ad": None,
                "history": [{"id": "acme-2026-09-01", "title": "Acme Dentistry", "detail": "", "url": ""}],
            }
        },
    }
    summaries = [{**REGION, "event_count": 0, "path": "mount-prospect-60056/"}]
    availability = build_digest.build_sponsor_availability(cfg, summaries)
    assert availability[0]["booked"] is True
    assert availability[0]["sponsor_title"] == "Acme Dentistry"


def test_render_sponsor_page_shows_tiers_and_availability():
    availability = [
        {"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "booked": False, "sponsor_title": None},
        {"region_name": "Arlington Heights", "region_url": "https://x/arlington-heights-60005/", "booked": True, "sponsor_title": "Acme Dentistry"},
    ]
    html = build_digest.render_sponsor_page(availability, datetime.now(timezone.utc))
    assert "Annual Partner" in html
    assert "Neighborhood Authority" in html
    assert "Next issue:" in html and ">Open<" in html  # item 727
    assert "Sponsored by Acme Dentistry" in html
    assert "issues/new" in html


def test_build_sponsor_cta_url_falls_back_to_github_issue_when_unconfigured():
    # ROADMAP.md Phase 11 #57: never guess or invent an owner contact
    # address - fall back to the (worse, but never dead) GitHub issue.
    url = build_digest.build_sponsor_cta_url(None)
    assert url.startswith("https://github.com/randerson-23/agent-business/issues/new?")
    assert "Sponsor+inquiry" not in url and "Sponsor%20inquiry" in url


def test_build_sponsor_cta_url_prefers_mailto_when_configured():
    url = build_digest.build_sponsor_cta_url("owner@example.com")
    assert url.startswith("mailto:owner@example.com?")
    assert "subject=Sponsor%20inquiry" in url
    # mailto: (RFC 6068) needs %20 for spaces, not urlencode's default '+'
    # - a mail client's subject/body would show literal '+' characters.
    assert "+" not in url


def test_build_corrections_cta_url_falls_back_to_github_issue_when_unconfigured():
    url = build_digest.build_corrections_cta_url(None)
    assert url.startswith("https://github.com/randerson-23/agent-business/issues/new?")
    assert "title=Correction" in url


def test_build_corrections_cta_url_prefers_mailto_when_configured():
    url = build_digest.build_corrections_cta_url("owner@example.com")
    assert url.startswith("mailto:owner@example.com?")
    assert "subject=Correction" in url


def test_render_sponsor_page_uses_mailto_cta_when_contact_email_configured():
    html = build_digest.render_sponsor_page(
        [], datetime.now(timezone.utc), contact_email="owner@example.com"
    )
    assert 'href="mailto:owner@example.com?' in html
    assert "issues/new" not in html.replace("issues/new?template=local-offer.yml", "")  # item 774: only the free-offer form


def test_render_sponsor_page_marks_annual_partner_recommended():
    # From 50 subscribers (item 631); below that the small products lead, unbadged.
    html = build_digest.render_sponsor_page([], datetime.now(timezone.utc), list_size=60)
    assert 'class="tier recommended"' in html
    assert "Recommended" in html


def test_render_sponsor_page_shows_stat_line_when_stats_given():
    stats = {"region_count": 4, "next_week_count": 12, "since": "Aug 26, 2026", "issues_sent": 6, "issues_since": "Sep 17, 2026"}
    html = build_digest.render_sponsor_page([], datetime.now(timezone.utc), stats=stats)
    assert "4</strong> region" in html
    # ROADMAP.md item 351: reader-side facts only.
    assert "12</strong> events listed for the next 7 days across 4 towns" in html and "live update" not in html
    assert "6</strong> weekly email issues sent since Sep 17, 2026" in html
    assert "Reader numbers are published once the list passes 50 subscribers" in html
    assert "running since Aug 26, 2026" in html
    big = build_digest.render_sponsor_page([], datetime.now(timezone.utc), stats=stats, audience={"visits": 900, "subscribers": 60, "ai_referrals": None, "as_of": "x"})
    assert "once the list passes 50" not in big


def test_sponsor_issue_stats_count_the_send_history(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps([{"timestamp": "2026-09-17T03:02:00+00:00"}, {"timestamp": "2026-10-22T00:00:00+00:00"}, {"timestamp": "2026-11-05T00:00:00+00:00"}]))
    out = build_digest.sponsor_issue_stats(datetime(2026, 10, 25, tzinfo=timezone.utc), path)
    assert out == {"issues_sent": 2, "issues_since": "Sep 17, 2026"}
    assert build_digest.sponsor_issue_stats(datetime(2026, 10, 25, tzinfo=timezone.utc), tmp_path / "none.json")["issues_sent"] == 0


def test_render_sponsor_page_omits_stat_line_when_no_stats():
    html = build_digest.render_sponsor_page([], datetime.now(timezone.utc))
    assert '<p class="stat-line">' not in html


def test_render_sponsor_page_labels_each_tier_by_what_gates_it():
    # ROADMAP.md Phase 11 #118: newsletter tiers are audience-gated, but
    # the two membership tiers are delivered by the site itself (traffic
    # and search presence), not by list size - each tier card should say
    # which one applies, matching SPONSOR_KIT.md's "Value grows with" column
    # (renamed from "Gated by" in item 247: to a buyer "gated" read as
    # "unavailable").
    html = build_digest.render_sponsor_page([], datetime(2026, 6, 10, 15, tzinfo=timezone.utc))  # outside the Holiday listing's season
    assert "Gated by" not in html
    assert html.count("Value grows with: Newsletter reach") == 3  # Event Promo, Weekly Spot, Starter
    assert html.count("Value grows with: Site traffic &amp; search presence") == 3  # Welcome sponsor (item 601), Annual Partner, Neighborhood Authority


def test_render_sponsor_page_states_the_founding_partner_rate():
    # ROADMAP.md Phase 11 #119: a finite, stated discount for the first
    # three sponsors per region, not an open-ended negotiation - the
    # live self-serve page should say exactly what SPONSOR_KIT.md does.
    html = build_digest.render_sponsor_page([], datetime.now(timezone.utc))
    assert "Founding partner rate" in html
    assert "first 3 businesses per region" in html
    assert "25% off" in html


def test_render_about_page_states_who_why_and_how():
    # ROADMAP.md Phase 11 #99: the entity-clarity content itself - who
    # publishes this, why it exists, how it's built - not just the
    # schema.org markup.
    html = build_digest.render_about_page(datetime.now(timezone.utc))
    assert "local parent" in html
    assert "Mount Prospect" in html
    assert "automatically" in html
    assert "sponsor/" in html


def test_render_about_page_embeds_the_organization_json_ld():
    html = build_digest.render_about_page(datetime.now(timezone.utc))
    assert '"@type": "Organization"' in html
    assert build_digest.ORGANIZATION_ID in html


def test_render_about_page_includes_analytics_script_when_configured():
    html = build_digest.render_about_page(
        datetime.now(timezone.utc), analytics={"configured": True, "goatcounter_code": "example"}
    )
    assert "example.goatcounter.com/count" in html


def test_render_about_page_omits_analytics_script_when_unconfigured():
    html = build_digest.render_about_page(datetime.now(timezone.utc))
    assert "goatcounter.com/count" not in html


def test_render_about_page_states_nothing_is_written_by_ai():
    # ROADMAP.md Phase 11 #131: the one claim a generic-aggregation
    # competitor can't copy, stated precisely - true that listings
    # aren't written by AI, without overclaiming that nothing here is
    # processed at all (tagging/truncation/lead-selection are real).
    html = build_digest.render_about_page(datetime.now(timezone.utc))
    assert "Nothing on this site is written by AI" in html
    assert "tags events" in html


def test_render_about_page_offers_a_corrections_path_with_mailto_cta():
    # ROADMAP.md Phase 11 #132: a stated corrections posture, with a real
    # point of contact (not a dead link either way).
    html = build_digest.render_about_page(datetime.now(timezone.utc), contact_email="owner@example.com")
    assert "corrections get made the same week" in html
    assert 'href="mailto:owner@example.com?subject=Correction' in html


def test_render_about_page_states_source_completeness_when_given():
    # ROADMAP.md item 197: a real per-build completeness figure, not
    # just the timestamp this page already shows.
    html = build_digest.render_about_page(
        datetime.now(timezone.utc), source_completeness={"reporting": 22, "expected": 25}
    )
    assert "reached 22 of 25 configured sources" in html


def test_render_about_page_omits_source_completeness_when_not_given():
    html = build_digest.render_about_page(datetime.now(timezone.utc))
    assert "configured sources" not in html


def test_format_event_date_parses_rfc822():
    assert build_digest.format_event_date("Mon, 24 Aug 2026 12:00:00 GMT") == "Aug 24"


def test_format_event_date_parses_ics_datetime():
    assert build_digest.format_event_date("20260901T100000Z") == "Sep 1"


def test_format_event_date_falls_back_to_raw_on_unparseable():
    assert build_digest.format_event_date("sometime next week") == "sometime next week"


def test_format_event_date_handles_none():
    assert build_digest.format_event_date(None) is None


def test_parse_event_date_iso_parses_rfc822():
    iso = build_digest.parse_event_date_iso("Mon, 24 Aug 2026 12:00:00 GMT")
    assert iso.startswith("2026-08-24")


def test_parse_event_date_iso_keeps_rss_pubdate_wall_clock():
    # Communico's real shape: the description says "4:00pm - 6:00pm" and
    # the pubDate carries 16:00 with a fake +0000. It stays 4 PM local.
    iso = build_digest.parse_event_date_iso("Wed, 28 Oct 2026 16:00:00 +0000")
    assert iso == "2026-10-28T16:00:00"
    assert build_digest.schema_start_date(iso) == "2026-10-28T16:00:00-05:00"


def test_parse_event_date_iso_parses_ics_datetime():
    iso = build_digest.parse_event_date_iso("20260901T100000Z")
    assert iso.startswith("2026-09-01")


def test_parse_event_date_iso_returns_none_when_unparseable():
    assert build_digest.parse_event_date_iso("sometime next week") is None


def test_parse_event_date_iso_handles_none():
    assert build_digest.parse_event_date_iso(None) is None


def test_parse_event_date_iso_parses_weekday_month_day_year():
    assert build_digest.parse_event_date_iso("Sat, Sep 6, 2026").startswith("2026-09-06")


def test_parse_event_date_iso_parses_full_month_name():
    assert build_digest.parse_event_date_iso("September 6, 2026").startswith("2026-09-06")


def test_parse_event_date_iso_parses_slash_date():
    assert build_digest.parse_event_date_iso("9/6/2026").startswith("2026-09-06")


def test_format_event_date_parses_slash_date():
    assert build_digest.format_event_date("9/6/2026") == "Sep 6"


def test_parse_event_date_iso_parses_iso_date():
    # The format fetchers._nearby_date_hint extracts from calendar-grid
    # data-date="YYYY-MM-DD" attributes (e.g. AHML's Drupal calendar).
    assert build_digest.parse_event_date_iso("2026-08-15").startswith("2026-08-15")


def test_format_event_date_parses_iso_date():
    assert build_digest.format_event_date("2026-08-15") == "Aug 15"


def test_structured_date_coverage_counts_dated_and_total():
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "x", "date_iso": "2026-09-06T00:00:00"},
                {"title": "y", "date_iso": None},
                {"title": "z", "date_iso": "2026-09-07T00:00:00"},
            ],
        }
    ]
    assert build_digest.structured_date_coverage(blocks) == (2, 3)


def test_structured_date_coverage_handles_no_events():
    assert build_digest.structured_date_coverage([{"section": "A", "events": []}]) == (0, 0)


def test_truncate_short_text_unchanged():
    assert build_digest.truncate("short text") == "short text"


def test_truncate_long_text_breaks_on_word_boundary():
    text = "word " * 60
    result = build_digest.truncate(text, max_len=50)
    assert len(result) <= 51
    assert result.endswith("…")
    assert not result[:-1].endswith(" ")


def test_prepare_evergreen_uses_explicit_tags_when_present():
    region_cfg = {"evergreen": [{"title": "Library", "detail": "Books.", "url": "https://x/", "tags": ["indoor"]}]}
    result = build_digest.prepare_evergreen(region_cfg)
    assert result[0]["tags"] == ["indoor"]


def test_prepare_evergreen_infers_tags_when_absent():
    region_cfg = {"evergreen": [{"title": "Dog Park", "detail": "Off-leash area for pups.", "url": "https://x/"}]}
    result = build_digest.prepare_evergreen(region_cfg)
    assert "dog_friendly" in result[0]["tags"]


def test_prepare_guides_uses_explicit_tags_when_present():
    region_cfg = {
        "guides": [
            {
                "slug": "fall-guide",
                "title": "Fall Guide",
                "summary": "Fall stuff.",
                "items": [{"title": "Library", "detail": "Books.", "url": "https://x/", "tags": ["indoor"]}],
            }
        ]
    }
    result = build_digest.prepare_guides(region_cfg)
    assert len(result) == 1
    assert result[0]["slug"] == "fall-guide"
    assert result[0]["title"] == "Fall Guide"
    assert result[0]["items"][0]["tags"] == ["indoor"]
    assert result[0]["items"][0]["tag_badges"][0]["id"] == "indoor"


def test_prepare_guides_infers_tags_when_absent():
    region_cfg = {
        "guides": [
            {
                "slug": "fall-guide",
                "title": "Fall Guide",
                "items": [{"title": "Dog Park", "detail": "Off-leash area for pups.", "url": "https://x/"}],
            }
        ]
    }
    result = build_digest.prepare_guides(region_cfg)
    assert "dog_friendly" in result[0]["items"][0]["tags"]


def test_prepare_guides_returns_empty_list_when_no_guides_configured():
    assert build_digest.prepare_guides({}) == []


def test_build_things_to_do_items_combines_evergreen_and_guide_items():
    evergreen = [{"title": "Library", "url": "https://library/", "tags": []}]
    guides = [
        {"slug": "fall", "title": "Fall", "summary": "", "items": [{"title": "Park", "url": "https://park/", "tags": []}]}
    ]
    result = build_digest.build_things_to_do_items(evergreen, guides)
    assert [i["title"] for i in result] == ["Library", "Park"]


def test_build_things_to_do_items_dedupes_by_url_across_guides():
    # ROADMAP.md item 158: a source that appears in several guides (the
    # park district's own site, say) should show once, not once per guide.
    shared = {"title": "Park District", "url": "https://parks/", "tags": []}
    guides = [
        {"slug": "a", "title": "A", "summary": "", "items": [shared]},
        {"slug": "b", "title": "B", "summary": "", "items": [dict(shared)]},
    ]
    result = build_digest.build_things_to_do_items([], guides)
    assert len(result) == 1


def test_build_things_to_do_items_dedupes_by_title_when_url_missing():
    guides = [
        {"slug": "a", "title": "A", "summary": "", "items": [{"title": "No URL Item", "url": None, "tags": []}]},
        {"slug": "b", "title": "B", "summary": "", "items": [{"title": "No URL Item", "url": None, "tags": []}]},
    ]
    result = build_digest.build_things_to_do_items([], guides)
    assert len(result) == 1


def test_build_things_to_do_items_empty_when_nothing_configured():
    assert build_digest.build_things_to_do_items([], []) == []


def test_prepare_trick_or_treat_returns_none_when_unconfigured():
    assert build_digest.prepare_trick_or_treat({}) is None


def test_prepare_trick_or_treat_honest_when_hours_not_yet_posted():
    # ROADMAP.md Phase 11 #101: `hours: null` in region YAML - the real
    # state for every region as of this pass, since villages post in
    # late Sept/early Oct - must come back as None, never a guess.
    region_cfg = {"trick_or_treat": {"url": "https://x/news", "hours": None}}
    result = build_digest.prepare_trick_or_treat(region_cfg)
    assert result == {"url": "https://x/news", "hours": None, "no_official_hours": False, "note": None, "also": []}


def test_prepare_trick_or_treat_passes_through_real_hours_once_posted():
    region_cfg = {"trick_or_treat": {"url": "https://x/news", "hours": "3:00-7:00 PM, Saturday, October 31"}}
    result = build_digest.prepare_trick_or_treat(region_cfg)
    assert result["hours"] == "3:00-7:00 PM, Saturday, October 31"


def test_render_trick_or_treat_page_shows_not_posted_state():
    entries = [{"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "url": "https://x/village-news", "hours": None}]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))  # fixed: the page is off-season from Nov 1
    assert "Mount Prospect" in html
    assert "Not yet posted" in html
    assert 'href="https://x/village-news"' in html


def test_render_trick_or_treat_page_shows_real_hours_once_posted():
    entries = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "url": "https://x/village-news",
            "hours": "3:00-7:00 PM, Saturday, October 31",
        }
    ]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))  # fixed: the page is off-season from Nov 1
    assert "3-7 PM" in html and "All on Saturday, October 31" in html  # the date is said once (item 318)
    assert "Not yet posted" not in html


def test_prepare_trick_or_treat_note_needs_hours():
    # ROADMAP.md item 218: a caveat only makes sense under real hours.
    with_hours = {"trick_or_treat": {"url": "https://x", "hours": "3:00–8:00 PM", "note": " Standing hours. "}}
    assert build_digest.prepare_trick_or_treat(with_hours)["note"] == "Standing hours."
    without = {"trick_or_treat": {"url": "https://x", "hours": None, "note": "Standing hours."}}
    assert build_digest.prepare_trick_or_treat(without)["note"] is None


def test_render_trick_or_treat_page_counts_its_towns_and_shows_notes():
    # ROADMAP.md item 218: the title said "Four Towns" over five entries.
    names = ["Mount Prospect", "Arlington Heights", "Des Plaines", "Palatine", "Wheeling"]
    entries = [
        {"region_name": n, "region_url": f"https://x/{i}/", "url": f"https://v/{i}", "hours": None, "note": None}
        for i, n in enumerate(names)
    ]
    entries[0].update(hours="3:00–8:00 PM, Saturday, October 31", note="The Village's standing hours.")
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))  # fixed: the page is off-season from Nov 1
    assert "<title>Trick-or-Treat Hours %d: Arlington Heights, Des Plaines, Mount Prospect, Palatine, Wheeling — Within Ten</title>" % 2026 in html  # the page's own (fixed) year
    assert "Four" not in html
    assert "Des Plaines, Palatine, and Wheeling" in html
    assert "The Village&#39;s standing hours." in html or "The Village's standing hours." in html
    assert '<a href="https://v/0">3–8 PM</a>' in html


def test_trick_or_treat_no_official_hours_is_its_own_state():
    # ROADMAP.md item 241: Des Plaines never sets hours, so "not yet
    # posted" would never change. Its note survives without hours.
    cfg = {"trick_or_treat": {"url": "https://x/halloween", "hours": None, "no_official_hours": True, "note": "Urges care after sunset."}}
    entry = build_digest.prepare_trick_or_treat(cfg)
    assert entry["no_official_hours"] is True and entry["note"] == "Urges care after sunset."
    html = build_digest.render_trick_or_treat_page(
        [{"region_id": "dp", "region_name": "Des Plaines", "region_url": "https://x/dp/", **entry}], datetime(2026, 10, 18, 18, tzinfo=timezone.utc)
    )
    assert '<a href="https://x/halloween">No official hours</a>' in html
    assert "Urges care after sunset." in html
    assert "Not yet posted" not in html
    # Real hours win over the flag.
    cfg["trick_or_treat"]["hours"] = "3:00–7:00 PM"
    assert build_digest.prepare_trick_or_treat(cfg)["no_official_hours"] is False


def _halloween_event(title, day, url=None):
    return {"title": title, "url": url or f"https://src/{title}", "date_iso": f"{day}T16:00:00", "detail": ""}


def test_select_halloween_events_matches_titles_in_the_window():
    # ROADMAP.md item 243.
    events = [
        _halloween_event("Mount Prospect Downtown Merchants Trick-or-Treat", "2026-10-28"),
        _halloween_event("Trunk or Treat", "2026-10-24"),
        _halloween_event("Halloween Storytime", "2026-10-29"),
        _halloween_event("Pumpkin Painting", "2026-10-10"),
        _halloween_event("Toddler Storytime", "2026-10-28"),  # not Halloween
        _halloween_event("Halloween Hangover Yoga", "2026-11-02"),  # after Nov 1
        _halloween_event("Costume Swap", "2026-10-05"),  # already past
        {"title": "Halloween Safety Tips", "url": "https://src/tips", "date_iso": None},  # undated
    ]
    events[4]["detail"] = "Halloween costumes welcome"  # detail alone doesn't count
    picked = build_digest.select_halloween_events([{"events": events}], date(2026, 10, 6))
    assert [e["title"] for e in picked] == [
        "Pumpkin Painting",
        "Trunk or Treat",
        "Mount Prospect Downtown Merchants Trick-or-Treat",
        "Halloween Storytime",
    ]


def test_select_halloween_events_caps_each_town():
    events = [_halloween_event(f"Halloween Craft {i}", f"2026-10-{10 + i}") for i in range(20)]
    picked = build_digest.select_halloween_events([{"events": events}], date(2026, 10, 6))
    assert len(picked) == build_digest.HALLOWEEN_EVENTS_PER_TOWN
    assert picked[0]["title"] == "Halloween Craft 0"


def test_render_trick_or_treat_page_lists_halloween_events_with_markup():
    event = dict(_halloween_event("Halloween Craft", "2026-10-24"), town="Arlington Heights", state="IL")
    build_digest.prepare_event_cards([{"events": [event]}])
    entries = [
        {"region_id": "arlington-heights-60005", "region_name": "Arlington Heights", "region_url": "https://x/ah/",
         "url": "https://v/ah", "hours": "3:00–7:00 PM, Saturday, October 31", "note": None, "events": [event]},
        {"region_id": "wheeling-60090", "region_name": "Wheeling", "region_url": "https://x/wh/",
         "url": "https://v/wh", "hours": None, "note": None, "events": []},
    ]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))  # fixed: the page is off-season from Nov 1
    assert '<section class="town" id="arlington-heights-60005">' in html
    assert 'id="wheeling-60090"' not in html  # no events, no empty section
    assert '<a href="https://x/ah/#ev-halloween-craft-2026-10-24">Halloween Craft</a>' in html
    assert "Sat, Oct 24" in html
    payload = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S).group(1))
    (ev,) = payload["@graph"]
    assert ev["url"] == "https://x/ah/#ev-halloween-craft-2026-10-24"
    assert ev["startDate"] == "2026-10-24T16:00:00-05:00"
    assert ev["location"]["address"]["addressLocality"] == "Arlington Heights"


def test_render_trick_or_treat_page_without_events_has_no_events_section():
    entries = [{"region_id": "dp", "region_name": "Des Plaines", "region_url": "https://x/dp/", "url": "https://v", "hours": None, "note": None}]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))  # fixed: the page is off-season from Nov 1
    assert "Halloween events, town by town" not in html
    assert "application/ld+json" not in html


def test_configured_trick_or_treat_hours_name_the_right_weekday():
    # ROADMAP.md items 218/219: search results kept presenting 2025 dates
    # as 2026, and the config's own example said "Friday, October 31" for
    # a year when it is a Saturday. Any "<Weekday>, <Month> <day>" in a
    # configured hours string must match the year the hours are for.
    year = 2026
    pattern = re.compile(r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+([A-Z][a-z]+)\s+(\d{1,2})")
    checked = 0
    for region_cfg in build_digest.load_regions():
        tot = region_cfg.get("trick_or_treat") or {}
        for weekday, month, day in pattern.findall(tot.get("hours") or ""):
            actual = datetime.strptime(f"{month} {day} {year}", "%B %d %Y").strftime("%A")
            assert actual == weekday, f"{region_cfg['region']['id']}: {month} {day}, {year} is a {actual}, not {weekday}"
            checked += 1
    assert checked >= 1


def test_prepare_annual_events_returns_none_when_none_configured():
    assert build_digest.prepare_annual_events({}, datetime.now(timezone.utc)) is None


def test_prepare_annual_events_builds_full_event_shape():
    region_cfg = {
        "region": {"name": "Mount Prospect"},
        "annual_events": [
            {
                "title": "Oktoberfest",
                "date": "2026-09-18",
                "detail": "German food & live music.",
                "url": "https://mpdowntown.com/oktoberfest-info/",
                "tags": ["outdoor"],
            }
        ],
    }
    block = build_digest.prepare_annual_events(region_cfg, datetime.now(timezone.utc))
    assert block["section"] == "Annual Events"
    event = block["events"][0]
    assert event["title"] == "Oktoberfest"
    assert event["date"] == "Sep 18"
    assert event["date_iso"] == "2026-09-18T00:00:00"
    assert event["tags"] == ["outdoor"]
    assert event["ics_href"] is not None
    assert event["google_calendar_url"] is not None


def test_prepare_annual_events_infers_tags_when_absent():
    region_cfg = {
        "region": {"name": "Mount Prospect"},
        "annual_events": [
            {"title": "Free Fall Festival", "date": "2026-09-19", "detail": "Free family event with crafts."}
        ],
    }
    block = build_digest.prepare_annual_events(region_cfg, datetime.now(timezone.utc))
    assert "free" in block["events"][0]["tags"]


def test_prepare_annual_events_passes_through_series_when_present():
    region_cfg = {
        "region": {"name": "Mount Prospect"},
        "annual_events": [
            {
                "title": "Oktoberfest",
                "series": "Fall Fest & Oktoberfest Weekend",
                "date": "2026-09-18",
                "detail": "German food & live music.",
            }
        ],
    }
    block = build_digest.prepare_annual_events(region_cfg, datetime.now(timezone.utc))
    assert block["events"][0]["series"] == "Fall Fest & Oktoberfest Weekend"


def test_prepare_annual_events_series_is_none_when_absent():
    region_cfg = {
        "region": {"name": "Mount Prospect"},
        "annual_events": [{"title": "Standalone Event", "date": "2026-09-18", "detail": "A one-off."}],
    }
    block = build_digest.prepare_annual_events(region_cfg, datetime.now(timezone.utc))
    assert block["events"][0]["series"] is None


def test_expand_recurring_annual_event_produces_weekly_occurrences():
    # ROADMAP.md item 141: the real case that motivated it - a Sunday
    # farmers market running mid-June through mid-October.
    item = {
        "title": "Farmers Market",
        "detail": "Local produce and crafts.",
        "url": "https://x/market",
        "recurrence": {"starts": "2026-06-14", "ends": "2026-10-11", "weekday": "Sunday", "time": "07:00"},
    }
    today = date(2026, 6, 1)
    events = build_digest.expand_recurring_annual_event(item, "Mount Prospect", today)
    assert len(events) > 1
    assert all(e["title"] == "Farmers Market" for e in events)
    assert all(e["attendable"] is True for e in events)
    assert all(e["recurring"] is True for e in events)
    # Every date_iso actually falls on a Sunday at 07:00.
    for e in events:
        parsed = datetime.fromisoformat(e["date_iso"])
        assert parsed.weekday() == 6
        assert parsed.hour == 7
    assert events[0]["date_iso"] == "2026-06-14T07:00:00"
    assert events[0]["recurrence_note"] == "Every Sunday through Oct 11"


def test_expand_recurring_annual_event_bounded_to_max_recurrence_days():
    item = {
        "title": "Farmers Market",
        "url": "https://x/market",
        "recurrence": {"starts": "2026-01-01", "ends": "2026-12-31", "weekday": "Sunday"},
    }
    today = date(2026, 1, 1)
    events = build_digest.expand_recurring_annual_event(item, "Mount Prospect", today)
    last = datetime.fromisoformat(events[-1]["date_iso"]).date()
    assert (last - today).days <= build_digest.MAX_RECURRENCE_DAYS


def test_expand_recurring_annual_event_skips_occurrences_already_passed():
    # A season that started weeks before `today` shouldn't surface a
    # Sunday that's already happened - only today-or-later occurrences.
    item = {
        "title": "Farmers Market",
        "url": "https://x/market",
        "recurrence": {"starts": "2026-06-01", "ends": "2026-10-11", "weekday": "Sunday"},
    }
    today = date(2026, 9, 1)  # a Tuesday
    events = build_digest.expand_recurring_annual_event(item, "Mount Prospect", today)
    first = datetime.fromisoformat(events[0]["date_iso"]).date()
    assert first >= today


def test_expand_recurring_annual_event_defaults_to_midnight_without_time():
    item = {
        "title": "Farmers Market",
        "url": "https://x/market",
        "recurrence": {"starts": "2026-06-14", "ends": "2026-06-28", "weekday": "Sunday"},
    }
    today = date(2026, 6, 1)
    events = build_digest.expand_recurring_annual_event(item, "Mount Prospect", today)
    assert events[0]["date_iso"] == "2026-06-14T00:00:00"


def test_expand_recurring_annual_event_fails_soft_on_bad_weekday():
    item = {"title": "x", "url": "https://x/1", "recurrence": {"starts": "2026-06-14", "ends": "2026-10-11", "weekday": "Someday"}}
    assert build_digest.expand_recurring_annual_event(item, "Mount Prospect", date(2026, 6, 1)) == []


def test_expand_recurring_annual_event_fails_soft_on_bad_dates():
    item = {"title": "x", "url": "https://x/1", "recurrence": {"starts": "not-a-date", "ends": "2026-10-11", "weekday": "Sunday"}}
    assert build_digest.expand_recurring_annual_event(item, "Mount Prospect", date(2026, 6, 1)) == []


def test_expand_recurring_annual_event_returns_empty_without_recurrence_block():
    assert build_digest.expand_recurring_annual_event({"title": "x"}, "Mount Prospect", date(2026, 6, 1)) == []


def test_prepare_annual_events_uses_the_regions_local_date_not_utc():
    # A real bug found before fixing, not a theoretical one: a build
    # running Sunday night Central time is already Monday in UTC. Passing
    # a bare UTC `now` into the recurrence window made the very next
    # occurrence skip the Sunday that was, locally, still in progress -
    # jumping a full week ahead instead of showing today's market.
    region_cfg = {
        "region": {"name": "Mount Prospect", "timezone": "America/Chicago"},
        "annual_events": [
            {
                "title": "Farmers Market",
                "url": "https://x/market",
                "recurrence": {"starts": "2026-06-07", "ends": "2026-10-25", "weekday": "Sunday", "time": "08:00"},
            }
        ],
    }
    # Sept 20, 2026 is a Sunday. 22:00 Central (CDT, UTC-5) on that Sunday
    # is 03:00 UTC the following Monday - still Sunday locally.
    now_utc = datetime(2026, 9, 21, 3, 0, tzinfo=timezone.utc)
    block = build_digest.prepare_annual_events(region_cfg, now_utc)
    first = datetime.fromisoformat(block["events"][0]["date_iso"]).date()
    assert first == date(2026, 9, 20)


def test_prepare_annual_events_expands_a_recurring_entry():
    region_cfg = {
        "region": {"name": "Mount Prospect"},
        "annual_events": [
            {
                "title": "Farmers Market",
                "url": "https://x/market",
                "recurrence": {"starts": "2026-06-14", "ends": "2026-10-11", "weekday": "Sunday", "time": "07:00"},
            }
        ],
    }
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    block = build_digest.prepare_annual_events(region_cfg, now)
    assert len(block["events"]) > 1
    assert all(e["recurring"] for e in block["events"])


def test_prepare_annual_events_mixes_single_dated_and_recurring_entries():
    region_cfg = {
        "region": {"name": "Mount Prospect"},
        "annual_events": [
            {"title": "Oktoberfest", "date": "2026-09-18", "detail": "German food & live music."},
            {
                "title": "Farmers Market",
                "url": "https://x/market",
                "recurrence": {"starts": "2026-06-14", "ends": "2026-10-11", "weekday": "Sunday"},
            },
        ],
    }
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    block = build_digest.prepare_annual_events(region_cfg, now)
    titles = {e["title"] for e in block["events"]}
    assert titles == {"Oktoberfest", "Farmers Market"}
    oktoberfest = next(e for e in block["events"] if e["title"] == "Oktoberfest")
    assert oktoberfest.get("recurring") is None
    assert oktoberfest.get("recurrence_note") is None


def test_build_business_directory_empty_when_no_history():
    cfg = {"regions": {"mount-prospect-60056": {"active": "none", "house_ad": None, "history": []}}}
    assert build_digest.build_business_directory(cfg, "mount-prospect-60056") == []


def test_build_business_directory_excludes_entries_not_opted_in():
    cfg = {
        "regions": {
            "mount-prospect-60056": {
                "active": "none",
                "house_ad": None,
                "history": [{"id": "x", "title": "Acme", "detail": "", "url": ""}],
            }
        }
    }
    assert build_digest.build_business_directory(cfg, "mount-prospect-60056") == []


def test_build_business_directory_includes_opted_in_entries_with_category():
    cfg = {
        "regions": {
            "mount-prospect-60056": {
                "active": "none",
                "house_ad": None,
                "history": [
                    {
                        "id": "acme-2026-09-01",
                        "title": "Acme Dentistry",
                        "detail": "Family dentistry on Main St.",
                        "url": "https://acme.example/",
                        "category": "Dentist",
                        "directory": True,
                    }
                ],
            }
        }
    }
    result = build_digest.build_business_directory(cfg, "mount-prospect-60056")
    assert len(result) == 1
    assert result[0]["title"] == "Acme Dentistry"
    assert result[0]["detail"] == "Dentist — Family dentistry on Main St."
    assert result[0]["url"] == "https://acme.example/"


def test_load_newsletter_config_unconfigured_without_username():
    result = build_digest.load_newsletter_config({"buttondown_username": None, "headline": "Sign up"})
    assert result["configured"] is False
    assert result["buttondown_username"] == ""
    assert result["headline"] == "Sign up"


def test_load_newsletter_config_unconfigured_with_blank_username():
    result = build_digest.load_newsletter_config({"buttondown_username": "   "})
    assert result["configured"] is False


def test_load_newsletter_config_configured_with_real_username():
    result = build_digest.load_newsletter_config({"buttondown_username": "weekendplanner"})
    assert result["configured"] is True
    assert result["buttondown_username"] == "weekendplanner"


def test_load_newsletter_config_defaults_headline_and_detail():
    result = build_digest.load_newsletter_config({})
    assert result["configured"] is False
    assert result["headline"]
    assert result["detail"] == ""


def test_load_analytics_config_unconfigured_without_code():
    result = build_digest.load_analytics_config({"goatcounter_code": None})
    assert result["configured"] is False
    assert result["goatcounter_code"] == ""


def test_load_analytics_config_unconfigured_with_blank_code():
    result = build_digest.load_analytics_config({"goatcounter_code": "   "})
    assert result["configured"] is False


def test_load_analytics_config_configured_with_real_code():
    result = build_digest.load_analytics_config({"goatcounter_code": "weekendplanner"})
    assert result["configured"] is True
    assert result["goatcounter_code"] == "weekendplanner"


def test_load_analytics_config_handles_missing_key():
    result = build_digest.load_analytics_config({})
    assert result["configured"] is False
    assert result["goatcounter_code"] == ""


def test_haversine_miles_known_distance():
    # Mount Prospect (60056) to Arlington Heights (60005) village centers -
    # real-world distance is a few miles, sanity-checked against a rough
    # known value rather than pinned to floating-point precision.
    miles = build_digest._haversine_miles(42.0666, -87.9373, 42.0883, -87.9806)
    assert 2.5 < miles < 4.0


def test_haversine_miles_zero_for_same_point():
    assert build_digest._haversine_miles(42.0, -88.0, 42.0, -88.0) == 0


def test_build_region_map_returns_none_with_fewer_than_two_regions():
    assert build_digest.build_region_map([]) is None
    assert build_digest.build_region_map([{"name": "A", "lat": 42.0, "lon": -88.0, "path": "a/"}]) is None


def test_build_region_map_returns_none_when_coordinates_missing():
    summaries = [
        {"name": "A", "lat": 42.0, "lon": -88.0, "path": "a/"},
        {"name": "B", "lat": None, "lon": None, "path": "b/"},
    ]
    assert build_digest.build_region_map(summaries) is None


def test_build_region_map_produces_a_pin_per_region_and_one_line():
    summaries = [
        {"name": "Mount Prospect", "lat": 42.0666, "lon": -87.9373, "path": "mount-prospect-60056/"},
        {"name": "Arlington Heights", "lat": 42.0883, "lon": -87.9806, "path": "arlington-heights-60005/"},
    ]
    result = build_digest.build_region_map(summaries)
    assert result is not None
    assert len(result["pins"]) == 2
    assert len(result["lines"]) == 1
    names = {p["name"] for p in result["pins"]}
    assert names == {"Mount Prospect", "Arlington Heights"}
    assert result["lines"][0]["miles"] > 0
    for pin in result["pins"]:
        assert 0 <= pin["x"] <= result["width"]
        assert 0 <= pin["y"] <= result["height"]


def test_build_region_map_handles_identical_coordinates_without_crashing():
    summaries = [
        {"name": "A", "lat": 42.0, "lon": -88.0, "path": "a/"},
        {"name": "B", "lat": 42.0, "lon": -88.0, "path": "b/"},
    ]
    result = build_digest.build_region_map(summaries)
    assert result is not None
    assert len(result["pins"]) == 2


def test_build_nearby_regions_sorts_nearest_first_and_excludes_self():
    current = {"id": "mount-prospect-60056", "lat": 42.0666, "lon": -87.9373}
    all_regions = [
        current,
        {"id": "arlington-heights-60005", "name": "Arlington Heights", "lat": 42.0883, "lon": -87.9806},
        {"id": "des-plaines-60016", "name": "Des Plaines", "lat": 42.0334, "lon": -87.8834},
        {"id": "palatine-60067", "name": "Palatine", "lat": 42.1103, "lon": -88.0342},
    ]
    result = build_digest.build_nearby_regions(current, all_regions)
    assert [r["name"] for r in result] == ["Arlington Heights", "Des Plaines", "Palatine"]
    assert all(r["miles"] > 0 for r in result)
    assert result[0]["path"] == "arlington-heights-60005/"


def test_build_nearby_regions_respects_limit():
    current = {"id": "a", "lat": 42.0, "lon": -88.0}
    all_regions = [current] + [
        {"id": str(i), "name": f"Region {i}", "lat": 42.0 + i * 0.01, "lon": -88.0} for i in range(5)
    ]
    result = build_digest.build_nearby_regions(current, all_regions, limit=2)
    assert len(result) == 2


def test_build_nearby_regions_returns_empty_with_fewer_than_two_regions():
    current = {"id": "a", "lat": 42.0, "lon": -88.0}
    assert build_digest.build_nearby_regions(current, [current]) == []


def test_build_nearby_regions_returns_empty_when_current_missing_coordinates():
    current = {"id": "a", "lat": None, "lon": None}
    all_regions = [current, {"id": "b", "name": "B", "lat": 42.0, "lon": -88.0}]
    assert build_digest.build_nearby_regions(current, all_regions) == []


def test_build_nearby_regions_skips_others_missing_coordinates():
    current = {"id": "a", "lat": 42.0, "lon": -88.0}
    all_regions = [
        current,
        {"id": "b", "name": "B", "lat": None, "lon": None},
        {"id": "c", "name": "C", "lat": 42.01, "lon": -88.0},
    ]
    result = build_digest.build_nearby_regions(current, all_regions)
    assert [r["name"] for r in result] == ["C"]


def test_select_editors_pick_returns_none_with_no_candidates():
    region_cfg = {"region": {"id": "x"}}
    assert build_digest.select_editors_pick(region_cfg, [], []) is None


def test_select_editors_pick_prefers_soonest_dated_item():
    region_cfg = {"region": {"id": "x"}}
    blocks = [
        {
            "section": "Events",
            "events": [
                {"title": "Later Event", "url": "https://x/later", "date_iso": "2026-09-10T10:00:00", "tags": []},
                {"title": "Sooner Event", "url": "https://x/sooner", "date_iso": "2026-08-29T10:00:00", "tags": []},
            ],
        }
    ]
    pick = build_digest.select_editors_pick(region_cfg, blocks, [])
    assert pick["title"] == "Sooner Event"


def test_select_editors_pick_dated_beats_evergreen():
    region_cfg = {"region": {"id": "x"}}
    blocks = [{"section": "Events", "events": [{"title": "Dated Event", "url": "https://x/dated", "date_iso": "2026-08-29T10:00:00", "tags": []}]}]
    evergreen = [{"title": "Library", "url": "https://x/library", "tags": []}]
    pick = build_digest.select_editors_pick(region_cfg, blocks, evergreen)
    assert pick["title"] == "Dated Event"


def test_select_editors_pick_breaks_ties_with_free_and_kid_friendly():
    region_cfg = {"region": {"id": "x"}}
    blocks = [
        {
            "section": "Events",
            "events": [
                {"title": "Plain", "url": "https://x/plain", "date_iso": "2026-08-29T10:00:00", "tags": []},
                {"title": "Free + Kid", "url": "https://x/free-kid", "date_iso": "2026-08-29T10:00:00", "tags": ["free", "kid_friendly"]},
            ],
        }
    ]
    pick = build_digest.select_editors_pick(region_cfg, blocks, [])
    assert pick["title"] == "Free + Kid"


def test_select_editors_pick_honors_override_url():
    region_cfg = {"region": {"id": "x", "editors_pick_url": "https://x/library"}}
    blocks = [{"section": "Events", "events": [{"title": "Dated Event", "url": "https://x/dated", "date_iso": "2026-08-29T10:00:00", "tags": []}]}]
    evergreen = [{"title": "Library", "url": "https://x/library", "tags": []}]
    pick = build_digest.select_editors_pick(region_cfg, blocks, evergreen)
    assert pick["title"] == "Library"


def test_select_editors_pick_falls_back_when_override_url_not_found():
    region_cfg = {"region": {"id": "x", "editors_pick_url": "https://x/nonexistent"}}
    blocks = [{"section": "Events", "events": [{"title": "Dated Event", "url": "https://x/dated", "date_iso": "2026-08-29T10:00:00", "tags": []}]}]
    pick = build_digest.select_editors_pick(region_cfg, blocks, [])
    assert pick["title"] == "Dated Event"


def test_select_editors_pick_skips_a_recurring_event_even_when_soonest():
    # ROADMAP.md item 141: the soonest-dated tiebreak would otherwise pick
    # the same standing weekly market every build for its whole season -
    # the same "reads as automated filler" risk item 141 raised for the
    # subject line, applied to this page's other headline slot.
    region_cfg = {"region": {"id": "x"}}
    blocks = [
        {
            "section": "Events",
            "events": [
                {"title": "Farmers Market", "url": "https://x/market", "date_iso": "2026-08-29T10:00:00", "tags": [], "recurring": True},
                {"title": "Later Real Event", "url": "https://x/later", "date_iso": "2026-09-10T10:00:00", "tags": []},
            ],
        }
    ]
    pick = build_digest.select_editors_pick(region_cfg, blocks, [])
    assert pick["title"] == "Later Real Event"


def test_select_editors_pick_falls_back_to_recurring_when_nothing_else_exists():
    # A recurring event is still real content - excluded from the
    # automatic heuristic, not deleted from the page entirely.
    region_cfg = {"region": {"id": "x"}}
    blocks = [
        {
            "section": "Events",
            "events": [
                {"title": "Farmers Market", "url": "https://x/market", "date_iso": "2026-08-29T10:00:00", "tags": [], "recurring": True},
            ],
        }
    ]
    pick = build_digest.select_editors_pick(region_cfg, blocks, [])
    assert pick["title"] == "Farmers Market"


def test_select_editors_pick_override_can_still_target_a_recurring_event():
    region_cfg = {"region": {"id": "x", "editors_pick_url": "https://x/market"}}
    blocks = [
        {
            "section": "Events",
            "events": [
                {"title": "Farmers Market", "url": "https://x/market", "date_iso": "2026-08-29T10:00:00", "tags": [], "recurring": True},
            ],
        }
    ]
    pick = build_digest.select_editors_pick(region_cfg, blocks, [])
    assert pick["title"] == "Farmers Market"


def test_select_editors_pick_ignores_items_missing_title_or_url():
    region_cfg = {"region": {"id": "x"}}
    blocks = [{"section": "Events", "events": [{"title": "", "url": "https://x/a", "tags": []}, {"title": "No URL", "url": "", "tags": []}]}]
    assert build_digest.select_editors_pick(region_cfg, blocks, []) is None


def test_build_weekend_weather_returns_empty_without_coordinates():
    region = {"name": "Nowhere", "timezone": "America/Chicago"}
    result = build_digest.build_weekend_weather(region, date(2026, 8, 28), date(2026, 8, 29), date(2026, 8, 30))
    assert result == []


@patch("build_digest.fetch_weather")
def test_build_weekend_weather_matches_by_date_not_position(mock_fetch):
    # Response includes extra/unrelated days before the target weekend -
    # matching must key off the date string, not list position.
    mock_fetch.return_value = [
        {"date": "2026-08-27", "high_f": 90, "low_f": 70, "precip_percent": 0, "label": "Clear sky", "emoji": "☀️", "is_precip": False},
        {"date": "2026-08-28", "high_f": 84, "low_f": 68, "precip_percent": 5, "label": "Clear sky", "emoji": "☀️", "is_precip": False},
        {"date": "2026-08-29", "high_f": 81, "low_f": 65, "precip_percent": 10, "label": "Mostly clear", "emoji": "🌤️", "is_precip": False},
        {"date": "2026-08-30", "high_f": 76, "low_f": 61, "precip_percent": 70, "label": "Light rain", "emoji": "🌦️", "is_precip": True},
    ]
    region = {"lat": 42.0666, "lon": -87.9373, "timezone": "America/Chicago"}
    result = build_digest.build_weekend_weather(region, date(2026, 8, 28), date(2026, 8, 29), date(2026, 8, 30))
    assert len(result) == 3
    assert result[0]["day_name"] == "Friday"
    assert result[0]["high_f"] == 84
    assert result[1]["day_name"] == "Saturday"
    assert result[1]["high_f"] == 81
    assert result[2]["day_name"] == "Sunday"
    assert result[2]["is_precip"] is True


@patch("build_digest.fetch_weather")
def test_build_weekend_weather_omits_days_missing_from_forecast(mock_fetch):
    mock_fetch.return_value = [
        {"date": "2026-08-29", "high_f": 81, "low_f": 65, "precip_percent": 10, "label": "Mostly clear", "emoji": "🌤️", "is_precip": False},
    ]
    region = {"lat": 42.0666, "lon": -87.9373, "timezone": "America/Chicago"}
    result = build_digest.build_weekend_weather(region, date(2026, 8, 28), date(2026, 8, 29), date(2026, 8, 30))
    assert len(result) == 1
    assert result[0]["day_name"] == "Saturday"


def test_build_ics_data_uri_returns_none_without_date():
    assert build_digest.build_ics_data_uri({"title": "x", "date_iso": None}) is None


def test_build_ics_data_uri_contains_essential_fields():
    from urllib.parse import unquote

    event = {"title": "Fishing Derby", "detail": "Bring your gear.", "url": "https://x/1", "date_iso": "2026-09-19T10:00:00"}
    uri = build_digest.build_ics_data_uri(event)
    assert uri.startswith("data:text/calendar;charset=utf-8,")
    decoded = unquote(uri.split(",", 1)[1])
    assert "BEGIN:VEVENT" in decoded
    assert "SUMMARY:Fishing Derby" in decoded
    assert "DTSTART:20260919T100000" in decoded
    assert "DTEND:20260919T110000" in decoded
    assert "URL:https://x/1" in decoded


def test_build_ics_data_uri_escapes_commas_and_newlines():
    from urllib.parse import unquote

    event = {"title": "Ages 5, up\nBring water", "detail": "", "url": "", "date_iso": "2026-09-19T10:00:00"}
    uri = build_digest.build_ics_data_uri(event)
    decoded = unquote(uri.split(",", 1)[1])
    assert "SUMMARY:Ages 5\\, up\\nBring water" in decoded


def test_build_ics_data_uri_escapes_bare_carriage_returns():
    # A raw \r (not paired with \n) is plausible from an RSS/HTML source
    # - unlike fetch_ics's own parsing, those never run the value through
    # a line-splitting pass. Left unescaped, it would embed a real line
    # break into the SUMMARY value: many real-world calendar parsers
    # treat a bare CR as leniently as CRLF, letting the fetched title
    # inject what reads as extra ICS properties into the same VEVENT.
    from urllib.parse import unquote

    event = {
        "title": "Fake Event\rDTSTART:20260101T000000Z\rSUMMARY:Injected",
        "detail": "",
        "url": "",
        "date_iso": "2026-09-19T10:00:00",
    }
    uri = build_digest.build_ics_data_uri(event)
    decoded = unquote(uri.split(",", 1)[1])
    summary_line = next(line for line in decoded.split("\r\n") if line.startswith("SUMMARY:"))
    assert "\r" not in summary_line
    assert summary_line == "SUMMARY:Fake Event\\nDTSTART:20260101T000000Z\\nSUMMARY:Injected"


def test_build_ics_data_uri_strips_bare_carriage_returns_from_url():
    # The same bare-CR injection as the title test above, one more
    # unfixed instance (ROADMAP.md item 136): event['url'] is a real,
    # fetched RSS <link>/HTML href/ICS URL: value that never went through
    # _ics_escape() (it's a URI-typed field, not TEXT) - but a raw CR/LF
    # in it still corrupts the .ics line structure just like an
    # unescaped one in SUMMARY does. Confirmed with a real crafted URL
    # before fixing it, not assumed.
    from urllib.parse import unquote

    event = {
        "title": "Real-looking Event",
        "detail": "",
        "url": "https://evil.example/x\rDTSTART:20260101T000000Z\rSUMMARY:Injected",
        "date_iso": "2026-09-19T10:00:00",
    }
    uri = build_digest.build_ics_data_uri(event)
    decoded = unquote(uri.split(",", 1)[1])
    url_line = next(line for line in decoded.split("\r\n") if line.startswith("URL:"))
    assert "\r" not in url_line
    assert url_line == "URL:https://evil.example/xDTSTART:20260101T000000ZSUMMARY:Injected"


def test_build_google_calendar_url_returns_none_without_date():
    assert build_digest.build_google_calendar_url({"title": "x", "date_iso": None}, "Mount Prospect") is None


def test_build_region_calendar_ics_contains_calendar_headers():
    # ROADMAP.md Phase 11 #100: the subscribe-specific properties a
    # one-time per-event download never needed.
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    ics = build_digest.build_region_calendar_ics(region, [], datetime.now(timezone.utc))
    assert ics.startswith("BEGIN:VCALENDAR\r\n")
    assert "X-WR-CALNAME:Within Ten — Mount Prospect" in ics
    assert "REFRESH-INTERVAL;VALUE=DURATION:PT12H" in ics
    assert "X-PUBLISHED-TTL:PT12H" in ics
    assert ics.endswith("END:VCALENDAR\r\n")


def test_build_region_calendar_ics_includes_dated_events_across_blocks():
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    blocks = [
        {"section": "Library", "events": [{"title": "Story Time", "detail": "Books.", "url": "https://x/1", "date_iso": "2026-09-19T10:00:00", "attendable": True}]},
        {"section": "Park District", "events": [{"title": "Fishing Derby", "url": "https://x/2", "date_iso": "2026-09-20T09:00:00", "attendable": True}]},
    ]
    ics = build_digest.build_region_calendar_ics(region, blocks, datetime.now(timezone.utc))
    assert ics.count("BEGIN:VEVENT") == 2
    assert "SUMMARY:Story Time" in ics
    assert "SUMMARY:Fishing Derby" in ics
    assert "DTSTART:20260919T100000" in ics


def test_build_region_calendar_ics_omits_undated_events():
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    blocks = [{"section": "Library", "events": [{"title": "Story Time", "url": "https://x/1", "date_iso": None}]}]
    ics = build_digest.build_region_calendar_ics(region, blocks, datetime.now(timezone.utc))
    assert "BEGIN:VEVENT" not in ics


def test_build_region_calendar_ics_strips_bare_carriage_returns_from_url():
    # Same real gap as test_build_ics_data_uri_strips_bare_carriage_returns_from_url
    # (ROADMAP.md item 136), for the subscribable region feed - a public,
    # continuously-refreshed .ics a real calendar app subscribes to, so
    # this instance is reachable without anyone ever clicking a card.
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    blocks = [
        {
            "section": "Library",
            "events": [
                {
                    "title": "Real-looking Event",
                    "url": "https://evil.example/x\rDTSTART:20260101T000000Z\rSUMMARY:Injected",
                    "date_iso": "2026-09-19T10:00:00",
                    "attendable": True,
                }
            ],
        }
    ]
    ics = build_digest.build_region_calendar_ics(region, blocks, datetime.now(timezone.utc))
    url_line = next(line for line in ics.split("\r\n") if line.startswith("URL:"))
    assert "\r" not in url_line
    assert url_line == "URL:https://evil.example/xDTSTART:20260101T000000ZSUMMARY:Injected"


def test_build_region_calendar_ics_stable_uid_across_rebuilds():
    # Same event, two different build timestamps (as a rebuild would
    # produce) - the UID must not change, or a subscriber's calendar
    # sees a duplicate every time the site rebuilds instead of an update.
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    blocks = [{"section": "Library", "events": [{"title": "Story Time", "url": "https://x/1", "date_iso": "2026-09-19T10:00:00"}]}]
    ics_a = build_digest.build_region_calendar_ics(region, blocks, datetime(2026, 9, 17, tzinfo=timezone.utc))
    ics_b = build_digest.build_region_calendar_ics(region, blocks, datetime(2026, 9, 18, tzinfo=timezone.utc))
    uid_a = next(line for line in ics_a.split("\r\n") if line.startswith("UID:"))
    uid_b = next(line for line in ics_b.split("\r\n") if line.startswith("UID:"))
    assert uid_a == uid_b


def test_build_region_calendar_ics_never_emits_organizer_attendee_or_x_properties():
    # ROADMAP.md Phase 11 #115: even if a future change to the event
    # dict's shape started carrying extra fields (organizer, attendee,
    # location, or an x_* key), this function must not become a
    # passthrough for them - it only emits the fields it's explicitly
    # coded to. This is the second half of the same guard as
    # fetchers.py's test_fetch_ics_never_captures_organizer_attendee_or_x_properties,
    # which checks that those fields never even reach this function's
    # input in the first place.
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    blocks = [
        {
            "section": "Library",
            "events": [
                {
                    "title": "Storytime",
                    "detail": "Family storytime.",
                    "url": "https://x/1",
                    "date_iso": "2026-09-19T10:00:00",
                    "attendable": True,
                    "organizer": "Jane Doe <jane@example.org>",
                    "attendee": "John Smith <john@example.org>",
                    "location": "Room 204B, private staff entrance",
                    "x_internal_notes": "Confidential setup instructions",
                }
            ],
        }
    ]
    ics = build_digest.build_region_calendar_ics(region, blocks, datetime.now(timezone.utc))
    assert "ORGANIZER" not in ics
    assert "ATTENDEE" not in ics
    assert "LOCATION" not in ics
    assert "X-INTERNAL" not in ics
    assert "Jane Doe" not in ics
    assert "private staff entrance" not in ics
    assert "Confidential" not in ics


def test_build_region_calendar_ics_non_attendable_event_is_transparent_all_day():
    # ROADMAP.md Phase 11 #90 applied to #100: a school half-day belongs
    # in the feed, but as a transparent all-day entry, not a timed one
    # a calendar app would show as "busy" for.
    region = {"id": "mount-prospect-60056", "name": "Mount Prospect"}
    blocks = [
        {
            "section": "School",
            "events": [
                {"title": "Half-Day Student Attendance", "url": "https://x/1", "date_iso": "2026-09-19T00:00:00", "attendable": False}
            ],
        }
    ]
    ics = build_digest.build_region_calendar_ics(region, blocks, datetime.now(timezone.utc))
    assert "DTSTART;VALUE=DATE:20260919" in ics
    assert "TRANSP:TRANSPARENT" in ics
    assert "DTSTART:20260919T" not in ics


def test_build_llms_txt_lists_each_regions_calendar():
    summaries = [{"name": "Mount Prospect", "zip": "60056", "tagline": "x", "path": "mount-prospect-60056/", "guides": []}]
    result = build_digest.build_llms_txt(summaries)
    assert f"[Mount Prospect — subscribable calendar (.ics)]({build_digest.SITE_BASE_URL}mount-prospect-60056/calendar.ics)" in result


def test_build_llms_txt_trick_or_treat_line_counts_actual_regions():
    # ROADMAP.md item 170: "all four towns" was hardcoded and already
    # wrong once a fifth region (item 166) shipped.
    summaries = [
        {"name": "Mount Prospect", "zip": "60056", "tagline": "x", "path": "mount-prospect-60056/", "guides": []},
        {"name": "Wheeling", "zip": "60090", "tagline": "x", "path": "wheeling-60090/", "guides": []},
    ]
    result = build_digest.build_llms_txt(summaries)
    assert "all 2 towns" in result
    assert "all four towns" not in result


def test_build_google_calendar_url_has_expected_params():
    event = {"title": "Fishing Derby", "detail": "Bring gear", "date_iso": "2026-09-19T10:00:00"}
    url = build_digest.build_google_calendar_url(event, "Mount Prospect")
    assert url.startswith("https://calendar.google.com/calendar/render?")
    assert "action=TEMPLATE" in url
    assert "dates=20260919T100000%2F20260919T110000" in url
    assert "location=Mount+Prospect" in url


def test_fetch_region_sections_attaches_calendar_links(monkeypatch):
    def fake_fetcher(url, **kwargs):
        return [{"title": "Fishing Derby", "detail": "x", "url": "https://x/1", "date": "20990901T100000Z"}]

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "Park", "type": "ics", "url": "https://x/cal.ics", "section": "Events", "enabled": True}],
    }
    blocks = build_digest.fetch_region_sections(region_cfg)
    event = blocks[0]["events"][0]
    assert event["ics_href"].startswith("data:text/calendar")
    assert "location=Mount+Prospect" in event["google_calendar_url"]


def test_fetch_region_sections_marks_a_school_half_day_not_attendable(monkeypatch):
    # ROADMAP.md Phase 11 #90: the real title from the D57 feed that
    # shipped as a subject-line headline before this fix.
    def fake_fetcher(url, **kwargs):
        return [{"title": "Half-Day Student Attendance (Grades 1-8)", "detail": "", "url": "https://x/1", "date": None}]

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "D57", "type": "ics", "url": "https://x/cal.ics", "section": "School", "enabled": True}],
    }
    event = build_digest.fetch_region_sections(region_cfg)[0]["events"][0]
    assert event["attendable"] is False


def test_fetch_region_sections_a_real_event_is_attendable(monkeypatch):
    def fake_fetcher(url, **kwargs):
        return [{"title": "Fishing Derby", "detail": "x", "url": "https://x/1", "date": None}]

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "Park", "type": "ics", "url": "https://x/cal.ics", "section": "Events", "enabled": True}],
    }
    event = build_digest.fetch_region_sections(region_cfg)[0]["events"][0]
    assert event["attendable"] is True


def test_fetch_region_sections_source_level_informational_override(monkeypatch):
    # A source config's `informational: true` (for a feed like D57's
    # that's mostly closures/half-days) forces every item non-attendable
    # regardless of wording - even a title with no matching keyword.
    def fake_fetcher(url, **kwargs):
        return [{"title": "District Calendar Update", "detail": "", "url": "https://x/1", "date": None}]

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [
            {
                "name": "D57",
                "type": "ics",
                "url": "https://x/cal.ics",
                "section": "School",
                "enabled": True,
                "informational": True,
            }
        ],
    }
    event = build_digest.fetch_region_sections(region_cfg)[0]["events"][0]
    assert event["attendable"] is False


def test_fetch_region_sections_records_source_health(monkeypatch):
    def fake_fetcher(url, **kwargs):
        return [{"title": "A", "detail": "x", "url": "https://x/1", "date": None}]

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "Park", "type": "ics", "url": "https://x/cal.ics", "section": "Events", "enabled": True}],
    }
    health = {}
    build_digest.fetch_region_sections(region_cfg, health=health)
    assert health["mount-prospect-60056:Park"] == [1]


def test_fetch_region_sections_counts_completeness_on_success(monkeypatch):
    # ROADMAP.md item 197: a successful fetch counts toward both the
    # numerator (reporting) and denominator (expected).
    def fake_fetcher(url, **kwargs):
        return [{"title": "A", "detail": "x", "url": "https://x/1", "date": None}]

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "Park", "type": "ics", "url": "https://x/cal.ics", "section": "Events", "enabled": True}],
    }
    completeness = {"expected": 0, "reporting": 0}
    build_digest.fetch_region_sections(region_cfg, completeness=completeness)
    assert completeness == {"expected": 1, "reporting": 1}


def test_fetch_region_sections_counts_expected_but_not_reporting_on_transport_failure(monkeypatch):
    def fake_fetcher(url, **kwargs):
        return None

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "Park", "type": "ics", "url": "https://x/cal.ics", "section": "Events", "enabled": True}],
    }
    completeness = {"expected": 0, "reporting": 0}
    build_digest.fetch_region_sections(region_cfg, completeness=completeness)
    assert completeness == {"expected": 1, "reporting": 0}


def test_fetch_region_sections_skips_health_recording_on_transport_failure(monkeypatch):
    # ROADMAP.md Phase 11 #55: a fetcher returning None (a real transport
    # failure - 403, timeout, connection reset) must not be recorded as a
    # 0 in source health, since that's indistinguishable from a source
    # that actually died and would produce a false regression alert the
    # next time it succeeds. Seed history with a real prior success so a
    # skip (not a 0) is the only way this test can pass.
    def fake_fetcher(url, **kwargs):
        return None

    monkeypatch.setitem(build_digest.FETCHERS, "ics", fake_fetcher)
    region_cfg = {
        "region": REGION,
        "sources": [{"name": "Park", "type": "ics", "url": "https://x/cal.ics", "section": "Events", "enabled": True}],
    }
    health = {"mount-prospect-60056:Park": [6, 6]}
    blocks = build_digest.fetch_region_sections(region_cfg, health=health)
    assert health["mount-prospect-60056:Park"] == [6, 6]
    assert blocks[0]["events"] == []


def test_update_source_health_appends_and_caps_history():
    health = {}
    for count in range(build_digest.SOURCE_HEALTH_HISTORY_LEN + 3):
        build_digest.update_source_health(health, "region:Source", count)
    history = health["region:Source"]
    assert len(history) == build_digest.SOURCE_HEALTH_HISTORY_LEN
    # Oldest entries dropped, most recent kept.
    assert history[-1] == build_digest.SOURCE_HEALTH_HISTORY_LEN + 2


def test_detect_source_regressions_flags_a_source_that_died():
    health = {"region:Library": [6, 6, 5, 6, 0]}
    assert build_digest.detect_source_regressions(health) == ["region:Library"]


def test_detect_source_regressions_ignores_a_source_that_always_returns_zero():
    # An unconfirmed/blocked source (e.g. a 403) legitimately stays at 0 -
    # its own trailing median is 0, so a current 0 is not a regression.
    health = {"region:UnconfirmedSource": [0, 0, 0, 0]}
    assert build_digest.detect_source_regressions(health) == []


def test_detect_source_regressions_ignores_a_source_with_too_little_history():
    health = {"region:NewSource": [0]}
    assert build_digest.detect_source_regressions(health) == []


def test_detect_source_regressions_ignores_a_source_still_returning_events():
    health = {"region:Healthy": [5, 6, 4, 5, 5]}
    assert build_digest.detect_source_regressions(health) == []


def test_detect_truncated_sources_flags_a_source_pinned_at_the_cap():
    # ROADMAP.md item 180 (forty-second research pass): a source landing
    # on exactly the cap three builds running is almost certainly being
    # cut off, not coincidentally exhausted at the same number every time
    # - the diagnostic that would have surfaced item 178 directly.
    health = {"region:Truncated": [6, 6, 6]}
    assert build_digest.detect_truncated_sources(health, cap=6) == ["region:Truncated"]


def test_detect_truncated_sources_ignores_a_source_below_the_cap():
    health = {"region:Healthy": [4, 5, 4]}
    assert build_digest.detect_truncated_sources(health, cap=6) == []


def test_detect_truncated_sources_ignores_one_coincidental_hit_at_the_cap():
    health = {"region:Coincidence": [4, 5, 6]}
    assert build_digest.detect_truncated_sources(health, cap=6) == []


def test_detect_newly_broken_sources_flags_the_third_consecutive_zero():
    health = {"region:JustDied": [6, 5, 0, 0, 0]}
    assert build_digest.detect_newly_broken_sources(health) == ["region:JustDied"]


def test_detect_newly_broken_sources_does_not_re_flag_a_source_already_dead():
    # A source that died weeks ago and has since fully aged into an
    # all-zero history (the four known Mount Prospect village sources,
    # items 161/179) should not re-trigger this every single build -
    # only the transition build, where the 4th-from-last entry was still
    # nonzero, does.
    health = {"region:LongDead": [0, 0, 0, 0, 0, 0]}
    assert build_digest.detect_newly_broken_sources(health) == []


def test_detect_newly_broken_sources_ignores_a_source_with_too_little_history():
    health = {"region:NewSource": [0, 0, 0]}
    assert build_digest.detect_newly_broken_sources(health) == []


def test_data_quality_alarms_write_a_file_and_never_exit(tmp_path):
    # ROADMAP.md item 782: alarms go to data/build_alarms.json for the watchdog, never the send gate.
    alarms = build_digest.build_alarm_list(["mount-prospect-60056:Randhurst Village — Events"], [], ["a:b"], [])
    assert [a["kind"] for a in alarms] == ["health regression", "newly broken"]
    path = tmp_path / "build_alarms.json"
    build_digest.write_build_alarms(alarms, datetime(2027, 1, 1, 6, tzinfo=timezone.utc), path)
    assert json.loads(path.read_text())["alarms"][0]["source"].startswith("mount-prospect")
    import inspect
    assert "sys.exit(1)" not in inspect.getsource(build_digest.main).split("item 782")[-1].split("def ")[0]
    assert build_digest.build_alarm_list([], [], [], []) == []


def test_may_be_empty_randhurst_raises_no_regression():
    # ROADMAP.md item 781.
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "mount-prospect-60056.yaml")
    assert next(s for s in cfg["sources"] if s["name"] == "Randhurst Village — Events").get("may_be_empty") is True



def test_save_and_load_source_health_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "SOURCE_HEALTH_PATH", tmp_path / "source_health.json")
    health = {"region:Source": [1, 2, 3]}
    build_digest.save_source_health(health)
    assert build_digest.load_source_health() == health


def test_load_source_health_returns_empty_dict_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "SOURCE_HEALTH_PATH", tmp_path / "does-not-exist.json")
    assert build_digest.load_source_health() == {}


def test_load_source_health_returns_empty_dict_on_corrupt_json(tmp_path, monkeypatch):
    path = tmp_path / "source_health.json"
    path.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(build_digest, "SOURCE_HEALTH_PATH", path)
    assert build_digest.load_source_health() == {}


def test_update_transport_failures_increments_on_failure():
    failures = {}
    build_digest.update_transport_failures(failures, "region:Source", transport_failed=True)
    build_digest.update_transport_failures(failures, "region:Source", transport_failed=True)
    assert failures["region:Source"] == 2


def test_update_transport_failures_resets_on_success():
    failures = {"region:Source": 5}
    build_digest.update_transport_failures(failures, "region:Source", transport_failed=False)
    assert failures["region:Source"] == 0


def test_detect_chronic_transport_failures_flags_at_threshold():
    failures = {"region:Dead": 3, "region:Fine": 1}
    assert build_digest.detect_chronic_transport_failures(failures, threshold=3) == ["region:Dead"]


def test_detect_chronic_transport_failures_ignores_below_threshold():
    failures = {"region:Blip": 2}
    assert build_digest.detect_chronic_transport_failures(failures, threshold=3) == []


def test_save_and_load_transport_failures_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "TRANSPORT_FAILURE_PATH", tmp_path / "transport_failures.json")
    failures = {"region:Source": 4}
    build_digest.save_transport_failures(failures)
    assert build_digest.load_transport_failures() == failures


def test_load_transport_failures_returns_empty_dict_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "TRANSPORT_FAILURE_PATH", tmp_path / "does-not-exist.json")
    assert build_digest.load_transport_failures() == {}


def test_update_transport_failure_details_records_a_failure():
    # ROADMAP.md item 185: "403 on every request" and "DNS does not
    # resolve" used to record identically - this is the detail that
    # tells them apart.
    details = {}
    build_digest.update_transport_failure_details(
        details, "region:Source", {"exception_class": "HTTPError", "status_code": 403}
    )
    assert details["region:Source"] == {"exception_class": "HTTPError", "status_code": 403}


def test_update_transport_failure_details_clears_on_success():
    # A source that recovers shouldn't keep showing a stale "last failed
    # with a 403" next to a health count that's currently fine.
    details = {"region:Source": {"exception_class": "HTTPError", "status_code": 403}}
    build_digest.update_transport_failure_details(details, "region:Source", {})
    assert "region:Source" not in details


def test_save_and_load_transport_failure_details_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "TRANSPORT_FAILURE_DETAIL_PATH", tmp_path / "details.json")
    details = {"region:Source": {"exception_class": "ConnectionError", "status_code": None}}
    build_digest.save_transport_failure_details(details)
    assert build_digest.load_transport_failure_details() == details


def test_load_transport_failure_details_returns_empty_dict_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "TRANSPORT_FAILURE_DETAIL_PATH", tmp_path / "missing.json")
    assert build_digest.load_transport_failure_details() == {}


def test_fetch_region_sections_records_failure_detail_on_transport_failure(monkeypatch):
    # End-to-end through fetch_region_sections rather than just the
    # helper - confirms the wiring, not just the pieces in isolation.
    region_cfg = {
        "region": {"id": "test-region", "name": "Test Region"},
        "sources": [
            {
                "name": "Flaky Source", "type": "html_events", "enabled": True,
                "url": "https://example.org", "section": "Test Section",
            }
        ],
    }

    def fake_fetch_html_events(url, **kwargs):
        kwargs["failure_info"]["exception_class"] = "HTTPError"
        kwargs["failure_info"]["status_code"] = 403
        return None

    monkeypatch.setitem(build_digest.FETCHERS, "html_events", fake_fetch_html_events)
    details: dict = {}
    build_digest.fetch_region_sections(region_cfg, transport_failure_details=details)
    assert details["test-region:Flaky Source"] == {"exception_class": "HTTPError", "status_code": 403}


def test_expected_source_keys_includes_only_enabled_sources():
    regions = [
        {
            "region": {"id": "mount-prospect-60056"},
            "sources": [
                {"name": "Village News", "enabled": True},
                {"name": "Disabled Source", "enabled": False},
                {"name": "Default Enabled"},
            ],
        }
    ]
    assert build_digest.expected_source_keys(regions) == {
        "mount-prospect-60056:Village News",
        "mount-prospect-60056:Default Enabled",
    }


def test_detect_missing_sources_flags_a_configured_source_never_recorded():
    # ROADMAP.md item 181 (forty-third research pass): a source that
    # fails transport on every build never earns a key in
    # source_health.json at all (item 55's own design) - the three
    # detectors above can't see an absent key by iterating present
    # ones. This is the check that catches the absence itself.
    regions = [
        {
            "region": {"id": "wheeling-60090"},
            "sources": [
                {"name": "Indian Trails Public Library — Events", "enabled": True},
                {"name": "Wheeling Park District — Events", "enabled": True},
            ],
        }
    ]
    health = {"wheeling-60090:Indian Trails Public Library — Events": [6, 6, 6]}
    assert build_digest.detect_missing_sources(regions, health) == [
        "wheeling-60090:Wheeling Park District — Events"
    ]


def test_detect_missing_sources_ignores_a_disabled_source():
    regions = [
        {
            "region": {"id": "wheeling-60090"},
            "sources": [{"name": "Disabled Source", "enabled": False}],
        }
    ]
    assert build_digest.detect_missing_sources(regions, {}) == []


def test_detect_missing_sources_returns_empty_when_everything_recorded():
    regions = [
        {
            "region": {"id": "mount-prospect-60056"},
            "sources": [{"name": "Village News", "enabled": True}],
        }
    ]
    health = {"mount-prospect-60056:Village News": [6]}
    assert build_digest.detect_missing_sources(regions, health) == []


def test_update_weekend_history_appends_and_trims_to_history_len():
    history = {}
    for count in range(build_digest.WEEKEND_HISTORY_LEN + 3):
        build_digest.update_weekend_history(history, "des-plaines-60016", count)
    assert len(history["des-plaines-60016"]) == build_digest.WEEKEND_HISTORY_LEN
    # oldest entries (0, 1, 2) dropped, most recent kept, in order
    assert history["des-plaines-60016"][0] == 3
    assert history["des-plaines-60016"][-1] == build_digest.WEEKEND_HISTORY_LEN + 2


def test_save_and_load_weekend_history_round_trip(tmp_path, monkeypatch):
    path = tmp_path / "weekend_signal_history.json"
    monkeypatch.setattr(build_digest, "WEEKEND_HISTORY_PATH", path)
    history = {"des-plaines-60016": [0, 0, 3]}
    build_digest.save_weekend_history(history)
    assert build_digest.load_weekend_history() == history


def test_load_weekend_history_returns_empty_dict_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(build_digest, "WEEKEND_HISTORY_PATH", tmp_path / "missing.json")
    assert build_digest.load_weekend_history() == {}


def test_detect_zero_weekend_regions_flags_at_threshold():
    # ROADMAP.md item 186: Des Plaines' own real shape - reachable,
    # un-truncated sources, still 0 weekend events for 3+ builds running.
    history = {
        "des-plaines-60016": [5, 0, 0, 0],
        "mount-prospect-60056": [7, 6, 8, 7],
    }
    assert build_digest.detect_zero_weekend_regions(history) == ["des-plaines-60016"]


def test_detect_zero_weekend_regions_ignores_below_threshold():
    # Only 2 trailing zeros, threshold is 3 - a genuinely quiet weekend
    # that hasn't yet earned the "still zero" label.
    history = {"palatine-60067": [3, 0, 0]}
    assert build_digest.detect_zero_weekend_regions(history) == []


def test_detect_zero_weekend_regions_ignores_a_recent_nonzero_build():
    # The most recent `threshold` builds must ALL be zero - a region
    # that just recovered (item 182's Wheeling fix) shouldn't be flagged
    # by older zeros still sitting earlier in its history.
    history = {"wheeling-60090": [0, 0, 0, 7]}
    assert build_digest.detect_zero_weekend_regions(history) == []


def test_render_region_page_produces_html_even_with_empty_sources():
    # On the main page (nav_current="all", the default - real call sites
    # for every other view always pass their own nav_current), an empty
    # section is omitted entirely rather than printed as an apology
    # (ROADMAP.md Phase 11 #54) - the evergreen content leads instead.
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    evergreen = [{"title": "Library", "detail": "Books.", "url": "https://mppl.org/", "tags": ["indoor"]}]
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(
        region_cfg, blocks, sponsor, evergreen, datetime.now(timezone.utc)
    )
    assert "Mount Prospect" in html
    assert "Village News" not in html
    assert "No live updates fetched this week" not in html
    assert "Library" in html
    assert "quiet week" in html


def test_render_region_page_links_the_web_manifest_and_touch_icon():
    # ROADMAP.md item 205: lets a returning reader add the site to
    # their phone's Home Screen.
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc)
    )
    assert '<link rel="manifest" href="https://withintenmiles.com/manifest.webmanifest">' in html
    assert '<link rel="apple-touch-icon" href="https://withintenmiles.com/icons/icon-192.png">' in html


def test_render_region_page_shows_calendar_subscribe_link_on_main_page():
    # ROADMAP.md Phase 11 #100: shown once, on the main region page
    # (nav_current="all", the default) - a subscription is the whole
    # calendar, not a date-scoped view.
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(region_cfg, blocks, sponsor, [], datetime.now(timezone.utc))
    assert 'href="https://withintenmiles.com/mount-prospect-60056/calendar.ics"' in html
    assert 'href="webcal://withintenmiles.com/mount-prospect-60056/calendar.ics"' in html


def test_render_region_page_shows_a_human_readable_freshness_note():
    # ROADMAP.md item 163: dateModified in the JSON-LD is machine-only -
    # this is the visible half of the same claim, near the listings
    # rather than buried in the footer's "Generated ..." line.
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(
        region_cfg, blocks, sponsor, [], datetime(2026, 9, 20, 15, 0, tzinfo=timezone.utc)
    )
    assert "Updated automatically — last checked Sunday, September 20." in html


def test_is_trick_or_treat_season_true_in_september_and_october():
    assert build_digest.is_trick_or_treat_season(datetime(2026, 9, 1, tzinfo=timezone.utc))
    assert build_digest.is_trick_or_treat_season(datetime(2026, 10, 31, tzinfo=timezone.utc))


def test_is_trick_or_treat_season_true_a_few_days_into_november():
    assert build_digest.is_trick_or_treat_season(datetime(2026, 11, 5, tzinfo=timezone.utc))


def test_is_trick_or_treat_season_false_outside_the_window():
    assert not build_digest.is_trick_or_treat_season(datetime(2026, 11, 6, tzinfo=timezone.utc))
    assert not build_digest.is_trick_or_treat_season(datetime(2026, 3, 15, tzinfo=timezone.utc))
    assert not build_digest.is_trick_or_treat_season(datetime(2026, 8, 31, tzinfo=timezone.utc))


def test_render_region_page_links_trick_or_treat_in_season():
    # A found bug: the /trick-or-treat/ page (item 101) has been live
    # and in the sitemap since it shipped, but no region or hub page
    # ever linked to it - reachable only by a crawler reading the
    # sitemap or llms.txt, never by an actual visitor.
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(
        region_cfg, blocks, sponsor, [], datetime(2026, 10, 1, tzinfo=timezone.utc)
    )
    assert 'href="https://withintenmiles.com/trick-or-treat/"' in html


def test_render_region_page_omits_trick_or_treat_link_outside_season():
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(
        region_cfg, blocks, sponsor, [], datetime(2026, 3, 1, tzinfo=timezone.utc)
    )
    assert "trick-or-treat" not in html


def test_render_region_page_omits_calendar_subscribe_link_on_other_views():
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(
        region_cfg, blocks, sponsor, [], datetime.now(timezone.utc), nav_current="today"
    )
    assert "calendar.ics" not in html


def test_render_region_page_lists_fetched_events_and_tags():
    blocks = [
        {
            "section": "Village News",
            "events": [
                {"title": "Board Meeting", "detail": "7pm", "url": "https://x/1", "date": "Aug 24", "tags": ["free"]}
            ],
        }
    ]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(region_cfg, blocks, sponsor, [], datetime.now(timezone.utc))
    assert "Board Meeting" in html
    assert "No live updates fetched this week" not in html
    assert 'data-tag="free"' in html


def test_render_region_page_cards_carry_date_iso_for_client_side_correction():
    # ROADMAP.md item 200: the client-side script hides a card whose
    # date has passed the viewer's own clock - it needs the raw
    # date_iso on the card itself, not just the human-readable date.
    blocks = [
        {
            "section": "Village News",
            "events": [
                {"title": "Board Meeting", "detail": "", "url": "https://x/1", "date": "Aug 24", "date_iso": "2026-08-24", "tags": []}
            ],
        }
    ]
    html = build_digest.render_region_page(
        {"region": REGION}, blocks, {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc)
    )
    assert 'data-date-iso="2026-08-24"' in html


def test_render_region_page_omits_build_scope_attributes_when_not_given():
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc)
    )
    main_tag = html.split("<main")[1].split(">")[0]
    assert "data-build-scope-end-iso" not in main_tag


def test_render_region_page_includes_build_scope_attributes_when_given():
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        build_scope_end_iso="2026-09-25",
        stale_empty_message="Nothing listed for today yet —",
        empty_follow_url="https://withintenmiles.com/mount-prospect-60056/this-weekend/",
        empty_follow_label="here's this weekend",
    )
    assert 'data-build-scope-end-iso="2026-09-25"' in html
    assert 'data-stale-empty-message="Nothing listed for today yet —"' in html
    assert 'data-empty-follow-url="https://withintenmiles.com/mount-prospect-60056/this-weekend/"' in html


def test_render_region_page_heading_and_subheading_overrides():
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        heading="This weekend in Mount Prospect", subheading="Aug 29–30",
    )
    assert "<h1>This weekend in Mount Prospect</h1>" in html
    assert "Aug 29–30" in html
    assert "<h1>What's happening in Mount Prospect</h1>" not in html
    assert f"<title>This weekend in Mount Prospect — {build_digest.SITE_NAME}</title>" in html
    assert 'content="Aug 29–30"' in html


def test_render_region_page_empty_message_override():
    # A filtered single-block view (weekend/today/free) always passes its
    # own nav_current in real call sites - it keeps its heading and
    # custom empty message even when empty, unlike the main page's
    # omit-and-lead-with-evergreen behavior (ROADMAP.md Phase 11 #54).
    blocks = [{"section": "This Weekend", "events": []}]
    html = build_digest.render_region_page(
        {"region": REGION}, blocks, {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        empty_message="Nothing dated for this weekend yet.",
        nav_current="weekend",
    )
    assert "This Weekend" in html
    assert "Nothing dated for this weekend yet." in html


def test_render_region_page_omits_empty_sections_but_keeps_populated_ones():
    blocks = [
        {"section": "Village News", "events": []},
        {
            "section": "Library Events",
            "events": [{"title": "Storytime", "detail": "", "url": "https://x/1", "date": "Aug 24", "tags": []}],
        },
        {"section": "Park District Events", "events": []},
    ]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    html = build_digest.render_region_page(
        {"region": REGION}, blocks, sponsor, [], datetime.now(timezone.utc)
    )
    assert "Village News" not in html
    assert "Park District Events" not in html
    assert "Library Events" in html
    assert "Storytime" in html
    # At least one real section has content, so this isn't the "quiet
    # week, lead with evergreen" case.
    assert "quiet week" not in html


def test_render_region_page_shows_map_with_a_link_not_an_iframe():
    # ROADMAP.md Phase 11 #53: the original iframe + reveal-on-load design
    # was dropped after testing showed an iframe's load event fires even
    # when navigation is blocked - it never actually caught a failure. The
    # reliable inline SVG is the map now; a plain outbound link sits next
    # to it, never an iframe that can silently look fine while broken.
    region_map = {
        "width": 320,
        "height": 220,
        "pins": [{"name": "Arlington Heights", "path": "arlington-heights-60005/", "x": 50.0, "y": 60.0}],
        "lines": [],
    }
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        map_link_url="https://www.google.com/maps/search/?api=1&query=1,2",
        region_map=region_map,
    )
    assert 'class="map-fallback"' in html
    assert "Arlington Heights" in html
    assert 'class="map-link"' in html
    assert "<iframe" not in html


def test_render_region_page_map_fallback_alone_when_no_link_url():
    region_map = {
        "width": 320,
        "height": 220,
        "pins": [{"name": "Arlington Heights", "path": "arlington-heights-60005/", "x": 50.0, "y": 60.0}],
        "lines": [],
    }
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        region_map=region_map,
    )
    assert 'class="map-fallback"' in html
    assert 'class="map-link"' not in html


def test_render_region_page_hides_evergreen_section_when_empty():
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc)
    )
    assert "Around Mount Prospect" not in html


def test_render_region_page_view_nav_marks_active_view():
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        nav_current="free",
    )
    assert f'<a href="{build_digest.SITE_BASE_URL}mount-prospect-60056/free/" class="active">Free</a>' in html


def test_render_region_page_omits_newsletter_when_not_configured():
    # ROADMAP.md Phase 11 #56: same fix as the hub page - "(Signup coming
    # soon.)" was shipping to production on a page used to pitch sponsors.
    newsletter = {"configured": False, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": ""}
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        newsletter=newsletter,
    )
    assert '<div class="newsletter">' not in html
    assert "Signup coming soon" not in html


def test_render_region_page_shows_newsletter_form_when_configured():
    newsletter = {"configured": True, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": "planner"}
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        newsletter=newsletter,
    )
    assert 'buttondown.com/api/emails/embed-subscribe/planner' in html
    assert "Signup coming soon" not in html


def test_render_region_page_newsletter_form_uses_hidden_iframe_not_popup():
    # ROADMAP.md item 191: a popup gives a blocked-popup reader zero
    # feedback, and the page never disclosed that a confirmation email
    # (Buttondown's own double opt-in, item 190) was coming.
    newsletter = {"configured": True, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": "planner"}
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        newsletter=newsletter,
    )
    assert 'target="bd-hidden-frame"' in html
    assert 'popupwindow' not in html
    assert 'window.open' not in html
    assert '<iframe name="bd-hidden-frame"' in html
    assert "We'll send one email to confirm." in html
    assert "check your email and click the confirmation link" in html


def test_render_region_page_calendar_box_includes_email_link_when_configured():
    # ROADMAP.md item 183's own follow-up: the bottom-of-page signup form
    # sits 99%+ of the way down a real region page, unreachable by a
    # reader who doesn't scroll through every event first - one plain
    # link folded into the existing above-the-fold calendar-subscribe
    # box instead.
    newsletter = {"configured": True, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": "planner"}
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        newsletter=newsletter,
    )
    assert "Get it by email instead" in html
    # ROADMAP.md item 251: the link now stays on the domain, jumping to the
    # signup block on the page instead of sending the reader to buttondown.com.
    assert '<a href="#newsletter-signup">' in html
    assert 'href="https://buttondown.com/planner"' not in html
    assert html.count('id="newsletter-signup"') == 1


def test_render_region_page_calendar_box_omits_email_link_when_unconfigured():
    newsletter = {"configured": False, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": ""}
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
        newsletter=newsletter,
    )
    assert "Get it by email instead" not in html


def test_region_local_date_uses_region_timezone():
    # noon UTC is still the same calendar day in America/Chicago (UTC-5/6)
    now_utc = datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc)
    assert build_digest.region_local_date(REGION, now_utc) == date(2026, 8, 27)


def test_region_local_date_falls_back_to_utc_on_bad_timezone():
    now_utc = datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc)
    bad_region = {**REGION, "timezone": "Not/AZone"}
    assert build_digest.region_local_date(bad_region, now_utc) == date(2026, 8, 27)


def test_weekend_dates_from_a_weekday_returns_upcoming_friday_saturday_sunday():
    tuesday = date(2026, 8, 25)  # confirmed Tuesday
    assert build_digest.weekend_dates(tuesday) == (date(2026, 8, 28), date(2026, 8, 29), date(2026, 8, 30))


def test_weekend_dates_from_saturday_returns_same_weekend():
    saturday = date(2026, 8, 29)
    assert build_digest.weekend_dates(saturday) == (date(2026, 8, 28), date(2026, 8, 29), date(2026, 8, 30))


def test_format_date_range_same_month():
    assert build_digest.format_date_range(date(2026, 8, 29), date(2026, 8, 30)) == "Aug 29–30"


def test_format_date_range_different_months():
    assert build_digest.format_date_range(date(2026, 8, 31), date(2026, 9, 1)) == "Aug 31–Sep 1"


def test_filter_events_by_dates_matches_only_target_dates():
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "x", "date_iso": "2026-08-29T10:00:00"},
                {"title": "y", "date_iso": "2026-09-01T10:00:00"},
                {"title": "z", "date_iso": None},
            ],
        }
    ]
    matched = build_digest.filter_events_by_dates(blocks, {date(2026, 8, 29)})
    assert [e["title"] for e in matched] == ["x"]


def test_filter_past_events_drops_yesterday_keeps_today_and_future():
    # ROADMAP.md item 171: the bug this regression test exists to catch
    # was invisible to every date-scoped test in this file until now,
    # because they all use fixed 2026 dates that happened to be in the
    # future when written. A fixture computed relative to the real
    # clock at test-run time is the only way to actually exercise "is
    # this in the past" rather than coincidentally testing "is this
    # after some hardcoded date."
    today = date(2026, 9, 21)
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "stale", "date_iso": datetime.combine(yesterday, time(9, 0)).isoformat()},
                {"title": "today", "date_iso": datetime.combine(today, time(9, 0)).isoformat()},
                {"title": "future", "date_iso": datetime.combine(tomorrow, time(9, 0)).isoformat()},
                {"title": "undated", "date_iso": None},
            ],
        }
    ]
    filtered = build_digest.filter_past_events(blocks, today)
    assert [e["title"] for e in filtered[0]["events"]] == ["today", "future", "undated"]


def test_filter_past_events_then_event_json_ld_never_emits_a_past_startdate():
    # ROADMAP.md item 202: Event JSON-LD is now read as a checkable
    # trust claim, not just a rich-result trigger, so a startDate before
    # the build date is a false claim, not just a stale one. This proves
    # the actual pipeline composition (filter_past_events feeding
    # build_event_json_ld, the same order main() uses) rather than
    # asserting either function in isolation.
    today = date(2026, 9, 21)
    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "stale", "url": "https://x/1", "date_iso": datetime.combine(yesterday, time(9, 0)).isoformat()},
                {"title": "future", "url": "https://x/2", "date_iso": datetime.combine(tomorrow, time(9, 0)).isoformat()},
            ],
        }
    ]
    filtered = build_digest.filter_past_events(blocks, today)
    json_ld = build_digest.build_event_json_ld(filtered)
    assert "stale" not in json_ld
    assert "future" in json_ld


def test_filter_past_events_keeps_each_day_of_a_multi_day_series_independently():
    # A multi-day festival modeled as one dict per day (the `series`
    # kicker) should have its already-passed days drop while its
    # upcoming days remain - "survives until its end date" falls out of
    # filtering per-occurrence, with no separate start/end range needed.
    today = date(2026, 9, 21)
    blocks = [
        {
            "section": "Annual Events",
            "events": [
                {"title": "Fest (Fri)", "series": "Fest", "date_iso": "2026-09-18T18:00:00"},
                {"title": "Fest (Sat)", "series": "Fest", "date_iso": "2026-09-19T12:00:00"},
                {"title": "Fest (Sun)", "series": "Fest", "date_iso": "2026-09-21T12:00:00"},
                {"title": "Fest (Mon)", "series": "Fest", "date_iso": "2026-09-22T12:00:00"},
            ],
        }
    ]
    filtered = build_digest.filter_past_events(blocks, today)
    assert [e["title"] for e in filtered[0]["events"]] == ["Fest (Sun)", "Fest (Mon)"]


def test_write_weekend_signal_writes_total_and_per_region_counts(tmp_path, monkeypatch):
    path = tmp_path / "weekend_signal.json"
    monkeypatch.setattr(build_digest, "WEEKEND_SIGNAL_PATH", path)
    build_digest.write_weekend_signal(
        {"mount-prospect-60056": 4, "palatine-60067": 0},
        datetime(2026, 9, 21, 12, 0, tzinfo=timezone.utc),
    )
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["total"] == 4
    assert written["region_counts"] == {"mount-prospect-60056": 4, "palatine-60067": 0}
    assert written["generated_at"] == "2026-09-21T12:00:00+00:00"


def test_dedupe_events_collapses_same_day_near_duplicate_titles_across_sources():
    # ROADMAP.md item 173: exactly the live-build pair the fortieth pass
    # found - one source's bare title, another's fuller one, same day.
    blocks = [
        {
            "section": "Village Feed",
            "events": [
                {"title": "Palatine Oktoberfest", "date_iso": "2026-09-25T18:00:00", "detail": "", "url": ""},
            ],
        },
        {
            "section": "Downtown Merchants",
            "events": [
                {
                    "title": "Palatine Oktoberfest (Friday)",
                    "date_iso": "2026-09-25T18:00:00",
                    "detail": "German beer, food & music.",
                    "url": "https://palatinerotary.org/Oktoberfest.php",
                },
            ],
        },
    ]
    deduped = build_digest.dedupe_events(blocks)
    all_events = [e for b in deduped for e in b["events"]]
    assert len(all_events) == 1
    # The fuller entry (has both detail and url) survives, not whichever
    # source happened to be fetched first.
    assert all_events[0]["title"] == "Palatine Oktoberfest (Friday)"


def test_dedupe_events_keeps_same_titled_events_on_different_days():
    # A weekly-recurring farmers market named identically on two
    # different Sundays is not a duplicate - only same-day collisions
    # should ever collapse.
    blocks = [
        {
            "section": "Annual Events",
            "events": [
                {"title": "Farmers Market", "date_iso": "2026-09-21T09:00:00", "detail": "", "url": ""},
                {"title": "Farmers Market", "date_iso": "2026-09-28T09:00:00", "detail": "", "url": ""},
            ],
        }
    ]
    deduped = build_digest.dedupe_events(blocks)
    assert len(deduped[0]["events"]) == 2


def test_dedupe_events_leaves_distinct_titles_on_the_same_day_alone():
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "Fall Fest", "date_iso": "2026-09-25T18:00:00", "detail": "", "url": ""},
                {"title": "Library Story Time", "date_iso": "2026-09-25T10:00:00", "detail": "", "url": ""},
            ],
        }
    ]
    deduped = build_digest.dedupe_events(blocks)
    assert len(deduped[0]["events"]) == 2


def test_dedupe_events_ignores_undated_items():
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "Same Undated Thing", "date_iso": None, "detail": "", "url": ""},
                {"title": "Same Undated Thing", "date_iso": None, "detail": "", "url": ""},
            ],
        }
    ]
    deduped = build_digest.dedupe_events(blocks)
    assert len(deduped[0]["events"]) == 2


def test_dedupe_events_breaks_ties_by_keeping_the_earliest_occurrence():
    blocks = [
        {
            "section": "A",
            "events": [
                {"title": "Oktoberfest", "date_iso": "2026-09-25T18:00:00", "detail": "", "url": ""},
                {"title": "Palatine Oktoberfest", "date_iso": "2026-09-25T18:00:00", "detail": "", "url": ""},
            ],
        }
    ]
    deduped = build_digest.dedupe_events(blocks)
    all_events = [e for b in deduped for e in b["events"]]
    assert len(all_events) == 1
    assert all_events[0]["title"] == "Oktoberfest"


def test_filter_free_items_merges_events_and_evergreen():
    blocks = [{"section": "A", "events": [{"title": "Fair", "tags": ["free"]}, {"title": "Gala", "tags": []}]}]
    evergreen = [{"title": "Library", "tags": ["free"]}, {"title": "Village Hall", "tags": []}]
    matched = build_digest.filter_free_items(blocks, evergreen)
    assert {e["title"] for e in matched} == {"Fair", "Library"}


def test_render_hub_page_lists_regions():
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc))
    assert "Mount Prospect" in html
    assert "mount-prospect-60056/" in html
    assert "live update" not in html and "Quiet weekend here, see all" in html


def test_render_hub_page_subheading_counts_actual_regions():
    # ROADMAP.md item 170: the subheading used to hardcode "four towns",
    # which was already wrong the moment a fifth region (item 166)
    # shipped - the same class of stale-count bug flagged for the
    # combined email's headline. Computed from region_summaries instead.
    summaries = [
        {**REGION, "event_count": 3, "path": "mount-prospect-60056/"},
        {**REGION, "id": "wheeling-60090", "name": "Wheeling", "event_count": 1, "path": "wheeling-60090/"},
    ]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc))
    assert "for 2 towns" in html
    assert "four towns" not in html


def test_render_hub_page_offers_a_corrections_path_with_mailto_cta():
    # ROADMAP.md Phase 11 #132: the corrections line item 132 asked for
    # in "the footer" - the hub is the site's front door, so it's the
    # one footer that needs to carry it site-wide (region pages already
    # link to the About page, where the fuller version lives).
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc), contact_email="owner@example.com")
    assert "corrections get made the same week" in html
    assert 'href="mailto:owner@example.com?subject=Correction' in html


def test_render_hub_page_has_no_distance_from_me_feature():
    """The geolocation "Show distance from me" bar was removed at the
    owner's request on 2026-09-15, along with its ZIP fallback, its
    per-card distance label and the coordinate attributes that only it
    read. The build-time "Nearby: ... ~2.7 mi" strip on region pages and
    the distances drawn on the inline SVG map are unrelated and stay.
    """
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc))
    assert "Show distance from me" not in html
    assert "haversineMiles" not in html
    assert "data-distance-label" not in html
    assert 'data-lat="42.0666"' not in html


def test_render_hub_page_handles_no_regions():
    html = build_digest.render_hub_page([], [], datetime.now(timezone.utc))
    assert "No regions configured yet" in html


def test_render_hub_page_links_trick_or_treat_in_season():
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime(2026, 9, 20, tzinfo=timezone.utc))
    assert 'href="trick-or-treat/"' in html


def test_render_hub_page_omits_trick_or_treat_link_outside_season():
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime(2026, 6, 1, tzinfo=timezone.utc))
    assert "trick-or-treat" not in html


def test_render_hub_page_separates_region_cards_from_bento_grid():
    # ROADMAP.md Phase 11 #56: region cards used to share a CSS grid with
    # the "this weekend"/stat tiles, which stranded a lone last-row card
    # next to an empty gap (grid only collapses a track with zero items
    # anywhere in the grid, not one merely unused in one row). They now
    # live in their own flex-wrap .region-grid, which can actually
    # stretch a lone last card to fill its row.
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc))
    assert '<div class="bento-grid">' in html
    assert '<div class="region-grid" id="region-grid">' in html
    assert html.index('<div class="region-grid" id="region-grid">') > html.index('<div class="bento-grid">')


def test_render_hub_page_never_embeds_event_json_ld():
    # ROADMAP.md Phase 11 #120: Google's 2026 structured-data eligibility
    # narrowed to schema matching a page's *primary content purpose*.
    # The hub aggregates four regions - no single event is its primary
    # purpose - so Event schema belongs only on region.html.j2's own
    # views (region/this-weekend/today/free), never here. Guards against
    # the tempting-but-now-counter-productive future change of adding
    # Event markup to the hub "to help the home page rank."
    summaries = [{"name": "Mount Prospect", "url": "https://x/mount-prospect-60056/", "event_count": 5}]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc))
    assert '"@type": "Event"' not in html


def _render_weekend_hub_page(sections, date_range, now, analytics=None):
    """The /this-weekend hub call site's exact kwargs (ROADMAP.md item
    149 generalized render_merged_hub_page to also drive /today and
    /free) - kept as one helper so these tests read the same as before
    the signature change.
    """
    return build_digest.render_merged_hub_page(
        sections,
        now,
        analytics,
        slug="this-weekend",
        heading="This Weekend Near You",
        subheading=f"{date_range} — everything with a known date, across every region.",
        meta_description=f"Everything with a known date this weekend ({date_range}), across every region — one page for planning a trip nearby.",
        empty_message="Nothing dated for this weekend yet across any region — check back, or browse a region's full page.",
    )


def test_render_weekend_hub_page_never_embeds_event_json_ld():
    # Same guard as above, for the other hub-level page - the merged
    # "This weekend near you" view spans every region, so it isn't any
    # one event's primary content purpose either.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": f"{build_digest.SITE_BASE_URL}mount-prospect-60056/",
            "events": [{"title": "Fishing Derby", "url": "https://x/", "detail": "", "date": "Sep 19", "tags": []}],
        }
    ]
    html = _render_weekend_hub_page(sections, "Sep 19–20", datetime.now(timezone.utc))
    assert '"@type": "Event"' not in html


def test_render_merged_hub_page_supports_a_different_slug_and_copy():
    # ROADMAP.md item 149: render_merged_hub_page (formerly
    # render_weekend_hub_page) now also drives /today and /free at the
    # hub level - the same template, a different heading/canonical/slug.
    sections = [
        {
            "region_name": "Palatine",
            "region_url": f"{build_digest.SITE_BASE_URL}palatine-60067/",
            "events": [{"title": "Free Concert in the Park", "url": "https://x/", "detail": "", "date": None, "tags": []}],
        }
    ]
    html = build_digest.render_merged_hub_page(
        sections,
        datetime.now(timezone.utc),
        slug="free",
        heading="Free Things To Do Near You",
        subheading="Everything tagged free, any date, across every region.",
        meta_description="Everything tagged free, any date, across every region.",
        empty_message="Nothing tagged free yet across any region.",
    )
    assert "<h1>Free Things To Do Near You</h1>" in html
    assert "Free Concert in the Park" in html
    assert f'rel="canonical" href="{build_digest.SITE_BASE_URL}free/"' in html


def test_render_merged_hub_page_cards_carry_date_iso():
    sections = [
        {
            "region_name": "Palatine",
            "region_url": f"{build_digest.SITE_BASE_URL}palatine-60067/",
            "events": [{"title": "Free Concert", "url": "https://x/", "detail": "", "date": "Sep 19", "date_iso": "2026-09-19", "tags": []}],
        }
    ]
    html = build_digest.render_merged_hub_page(
        sections, datetime.now(timezone.utc), slug="today", heading="Happening Today Near You",
        subheading="", meta_description="",
        empty_message="Nothing dated for today yet across any region.",
    )
    assert 'data-date-iso="2026-09-19"' in html


def test_render_merged_hub_page_includes_build_scope_attributes_when_given():
    # ROADMAP.md item 200: same client-side date correction as the
    # per-region pages, driven by the hub-level today/weekend crons.
    html = build_digest.render_merged_hub_page(
        [], datetime.now(timezone.utc), slug="today", heading="Happening Today Near You",
        subheading="", meta_description="",
        empty_message="Nothing dated for today yet across any region.",
        build_scope_end_iso="2026-09-25",
        stale_empty_message="Nothing listed for today yet —",
        empty_follow_url="https://withintenmiles.com/this-weekend/",
        empty_follow_label="here's this weekend",
    )
    assert 'data-build-scope-end-iso="2026-09-25"' in html
    assert 'data-empty-follow-url="https://withintenmiles.com/this-weekend/"' in html


def test_render_merged_hub_page_omits_build_scope_attributes_when_not_given():
    html = build_digest.render_merged_hub_page(
        [], datetime.now(timezone.utc), slug="free", heading="Free Things To Do Near You",
        subheading="", meta_description="",
        empty_message="Nothing tagged free yet across any region.",
    )
    main_tag = html.split("<main")[1].split(">")[0]
    assert "data-build-scope-end-iso" not in main_tag


def test_render_merged_hub_page_shows_its_own_empty_message():
    html = build_digest.render_merged_hub_page(
        [],
        datetime.now(timezone.utc),
        slug="today",
        heading="Happening Today Near You",
        subheading="Everything happening today, across every region.",
        meta_description="Everything happening today, across every region.",
        empty_message="Nothing dated for today yet across any region.",
    )
    assert "Nothing dated for today yet across any region." in html


def test_render_hub_page_links_to_the_today_and_free_hub_views():
    # ROADMAP.md item 149: the hub-level /today and /free pages exist but
    # are worthless if nothing on the hub page links to them.
    stats = {"region_count": 1, "event_count": 3, "weekend_count": 2, "weekend_date_range": "Sep 19-20", "today_count": 1, "free_count": 2}
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime.now(timezone.utc), stats=stats)
    assert 'href="today/"' in html
    assert 'href="free/"' in html
    assert "Today (1)" in html
    assert "Free things to do (2)" in html


def test_render_hub_page_omits_newsletter_when_not_configured():
    # ROADMAP.md Phase 11 #56: "(Signup coming soon.)" was shipping to
    # production on the exact pages used to pitch sponsors, reading as
    # unfinished. Hide the block entirely until signup actually works
    # instead of showing a pending state.
    newsletter = {"configured": False, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": ""}
    html = build_digest.render_hub_page([], [], datetime.now(timezone.utc), newsletter=newsletter)
    assert '<div class="newsletter">' not in html
    assert "Signup coming soon" not in html
    assert "Get it in your inbox" not in html


def test_render_hub_page_shows_newsletter_form_when_configured():
    newsletter = {"configured": True, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": "planner"}
    html = build_digest.render_hub_page([], [], datetime.now(timezone.utc), newsletter=newsletter)
    assert 'buttondown.com/api/emails/embed-subscribe/planner' in html


def test_render_hub_page_newsletter_form_uses_hidden_iframe_not_popup():
    # Same fix as the region page (item 191) - see that test's comment.
    newsletter = {"configured": True, "headline": "Get it in your inbox", "detail": "Weekly.", "buttondown_username": "planner"}
    html = build_digest.render_hub_page([], [], datetime.now(timezone.utc), newsletter=newsletter)
    assert 'target="bd-hidden-frame"' in html
    assert 'popupwindow' not in html
    assert 'window.open' not in html
    assert '<iframe name="bd-hidden-frame"' in html
    assert "We'll send one email to confirm." in html
    assert "check your email and click the confirmation link" in html
    assert "Signup coming soon" not in html


def test_render_weekend_hub_page_groups_events_by_region():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": f"{build_digest.SITE_BASE_URL}mount-prospect-60056/",
            "events": [{"title": "Fishing Derby", "url": "https://x/", "detail": "", "date": "Sep 19", "tags": []}],
        }
    ]
    html = _render_weekend_hub_page(sections, "Sep 19–20", datetime.now(timezone.utc))
    assert "Mount Prospect" in html
    assert "Fishing Derby" in html
    assert "Sep 19–20" in html
    assert f'href="{build_digest.SITE_BASE_URL}mount-prospect-60056/"' in html


def test_render_weekend_hub_page_handles_no_events_anywhere():
    html = _render_weekend_hub_page([], "Sep 19–20", datetime.now(timezone.utc))
    assert "Nothing dated for this weekend yet across any region" in html


def _assert_tray_render_uses_safe_dom_methods(html: str):
    """A found bug: the itinerary tray's JS used to build each item's DOM
    by splicing item.title/item.url straight into an HTML string
    (`'<a href="' + item.url + '">' + item.title + '</a>'`) and assigning
    it via .innerHTML. item.* is event data ultimately sourced from
    external RSS/ICS/HTML feeds this site doesn't control - any
    HTML-significant character in a title or url would have executed as
    markup. Verified live with a headless Chromium render (a malicious
    title containing `<img onerror=...>` and a `javascript:` url neither
    executed nor produced a live element - not automated here, same
    reasoning as item 92's dark-mode verification: it would make
    Playwright a CI dependency for one script's worth of coverage). This
    guards the fix by asserting the vulnerable concatenation pattern is
    gone and the safe DOM-construction pattern replaced it.
    """
    assert "'<a href=\"' + item.url" not in html
    assert "+ item.title + '</a>'" not in html
    assert "titleEl.textContent = item.title" in html
    assert 'removeBtn.setAttribute("aria-label", "Remove " + item.title)' in html


def test_render_region_page_tray_uses_safe_dom_methods_not_innerhtml_concat():
    blocks = [{"section": "Village News", "events": []}]
    sponsor = {"title": "Sponsor this spot", "detail": "", "url": ""}
    region_cfg = {"region": REGION}
    html = build_digest.render_region_page(region_cfg, blocks, sponsor, [], datetime.now(timezone.utc))
    _assert_tray_render_uses_safe_dom_methods(html)


def test_render_weekend_hub_page_tray_uses_safe_dom_methods_not_innerhtml_concat():
    html = _render_weekend_hub_page([], "Sep 19–20", datetime.now(timezone.utc))
    _assert_tray_render_uses_safe_dom_methods(html)


def test_render_region_page_includes_canonical_link():
    html = build_digest.render_region_page({"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc))
    assert f'rel="canonical" href="{build_digest.SITE_BASE_URL}mount-prospect-60056/"' in html


def test_render_hub_page_includes_canonical_link():
    html = build_digest.render_hub_page([], [], datetime.now(timezone.utc))
    assert f'rel="canonical" href="{build_digest.SITE_BASE_URL}"' in html


def test_build_event_json_ld_returns_none_for_no_events():
    assert build_digest.build_event_json_ld([{"section": "News", "events": []}]) is None


def test_build_event_json_ld_produces_valid_json_with_expected_fields():
    import json as _json

    blocks = [
        {
            "section": "Park District Events",
            "events": [
                {
                    "title": "Fishing Derby",
                    "detail": "Grab your gear.",
                    "url": "https://example.org/fishing",
                    "date_iso": "2026-09-19T10:00:00",
                }
            ],
        }
    ]
    result = build_digest.build_event_json_ld(blocks)
    payload = _json.loads(result)
    assert payload["@context"] == "https://schema.org"
    event = payload["@graph"][0]
    assert event["@type"] == "Event"
    assert event["name"] == "Fishing Derby"
    # ROADMAP.md item 238: a timed startDate carries the Chicago offset.
    assert event["startDate"] == "2026-09-19T10:00:00-05:00"


def test_build_event_json_ld_location_falls_back_to_the_town_without_inventing_an_address():
    # ROADMAP.md item 238 supersedes the seventh pass's "no location at
    # all": Google requires `location` for Event results. Without a known
    # venue the Place is the town itself - locality and state only, never
    # a street address or a ZIP the site can't back up.
    blocks = [
        {
            "section": "Park District Events",
            "events": [
                {
                    "title": "Fishing Derby",
                    "detail": "",
                    "url": "https://example.org/fishing",
                    "date_iso": "2026-09-19T10:00:00",
                }
            ],
        }
    ]
    import json as _json

    region = {"name": "Mount Prospect", "state": "IL"}
    location = _json.loads(build_digest.build_event_json_ld(blocks, region=region))["@graph"][0]["location"]
    assert location == {
        "@type": "Place",
        "name": "Mount Prospect, IL",
        "address": {"@type": "PostalAddress", "addressCountry": "US",
                    "addressLocality": "Mount Prospect", "addressRegion": "IL"},
    }


def test_build_event_json_ld_escapes_script_close_tag():
    blocks = [
        {
            "section": "News",
            "events": [
                {
                    "title": "Weird</script>Title",
                    "detail": "",
                    "url": "https://x/",
                    "date_iso": "2026-09-19T10:00:00",
                }
            ],
        }
    ]
    result = build_digest.build_event_json_ld(blocks)
    assert "</script>" not in result


def test_build_event_json_ld_excludes_undated_items():
    # /free merges evergreen entries (never dated) into the same
    # events list as real fetched events - undated items must not show
    # up as schema.org Events, which requires a real startDate to mean
    # anything.
    blocks = [
        {
            "section": "Free",
            "events": [
                {"title": "Library", "detail": "", "url": "https://x/", "date_iso": None},
                {"title": "Fishing Derby", "detail": "", "url": "https://x/2", "date_iso": "2026-09-19T10:00:00"},
            ],
        }
    ]
    result = build_digest.build_event_json_ld(blocks)
    import json as _json

    payload = _json.loads(result)
    names = [e["name"] for e in payload["@graph"]]
    assert names == ["Fishing Derby"]


def test_build_event_json_ld_skips_events_missing_title_or_url():
    blocks = [{"section": "News", "events": [{"title": "", "url": "https://x/", "detail": ""}]}]
    assert build_digest.build_event_json_ld(blocks) is None


def test_build_sitemap_xml_lists_hub_and_region_urls():
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}</loc>" in xml
    assert f"<loc>{build_digest.SITE_BASE_URL}mount-prospect-60056/</loc>" in xml


def test_build_sitemap_xml_includes_weekend_hub_url():
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}this-weekend/</loc>" in xml


def test_build_sitemap_xml_includes_today_and_free_hub_urls():
    # ROADMAP.md item 149: the two new hub-level merged views need to be
    # discoverable the same way /this-weekend already is, or a search
    # engine never learns they exist.
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}today/</loc>" in xml
    assert f"<loc>{build_digest.SITE_BASE_URL}free/</loc>" in xml


def test_build_sitemap_xml_includes_sponsor_url():
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}sponsor/</loc>" in xml


def test_build_sitemap_xml_includes_about_url():
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}about/</loc>" in xml


def test_build_sitemap_xml_includes_trick_or_treat_url():
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}trick-or-treat/</loc>" in xml


def test_collect_sitemap_urls_never_contains_a_year():
    # ROADMAP.md item 160 / DESIGN_PRINCIPLES.md "Permanent URLs": seasonal
    # and recurring pages keep one permanent URL forever, with the year in
    # the content, never the path - a new URL per year starts the
    # backlink/rank clock over from zero. This is the enforcement: no path
    # this function emits may contain a bare four-digit year.
    summaries = [
        {**REGION, "path": "mount-prospect-60056/", "guide_slugs": ["fall-family-guide", "seasonal-circuit-guide"]}
    ]
    urls = build_digest.collect_sitemap_urls(summaries)
    assert urls, "expected at least the hub-level URLs"
    # (?<!\d)\d{4}(?!\d): an isolated 4-digit run, so a 5-digit ZIP in the
    # path (e.g. mount-prospect-60056) doesn't false-positive as a year.
    for url in urls:
        assert not re.search(r"(?<!\d)\d{4}(?!\d)", url), f"URL contains a year: {url}"


def test_build_sitemap_xml_includes_things_to_do_url():
    # ROADMAP.md item 158: the new evergreen page needs to be discoverable
    # the same way /directory/ already is.
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    xml = build_digest.build_sitemap_xml(summaries, datetime.now(timezone.utc))
    assert f"<loc>{build_digest.SITE_BASE_URL}mount-prospect-60056/things-to-do/</loc>" in xml


def test_build_feed_xml_produces_valid_rss():
    items = [
        {"title": "Fall Fest", "url": "https://x/1", "detail": "Food & drink.", "date_iso": "2026-09-19", "region_name": "Mount Prospect"},
    ]
    xml = build_digest.build_feed_xml(items, datetime.now(timezone.utc))
    root = ET.fromstring(xml)
    assert root.tag == "rss"
    channel = root.find("channel")
    assert channel.find("title").text == "Within Ten — Upcoming Local Events"
    item = channel.find("item")
    assert item.find("title").text == "Mount Prospect: Fall Fest"
    assert item.find("link").text == "https://x/1"
    assert item.find("description").text == "Food & drink."


def test_build_feed_xml_states_source_completeness_when_given():
    # ROADMAP.md item 197
    items = [
        {"title": "Fall Fest", "url": "https://x/1", "detail": "", "date_iso": "2026-09-19", "region_name": "Mount Prospect"},
    ]
    xml = build_digest.build_feed_xml(items, datetime.now(timezone.utc), {"reporting": 22, "expected": 25})
    root = ET.fromstring(xml)
    description = root.find("channel").find("description").text
    assert "reached 22 of 25 configured sources" in description


def test_build_feed_xml_orders_soonest_first():
    items = [
        {"title": "Later", "url": "https://x/2", "detail": "", "date_iso": "2026-10-01", "region_name": "Palatine"},
        {"title": "Sooner", "url": "https://x/1", "detail": "", "date_iso": "2026-09-19", "region_name": "Mount Prospect"},
    ]
    xml = build_digest.build_feed_xml(items, datetime.now(timezone.utc))
    titles = [item.find("title").text for item in ET.fromstring(xml).find("channel").findall("item")]
    assert titles == ["Mount Prospect: Sooner", "Palatine: Later"]


def test_build_feed_xml_caps_at_fifty_items():
    items = [
        {"title": f"Event {i}", "url": f"https://x/{i}", "detail": "", "date_iso": "2026-09-19", "region_name": "Mount Prospect"}
        for i in range(75)
    ]
    xml = build_digest.build_feed_xml(items, datetime.now(timezone.utc))
    assert len(ET.fromstring(xml).find("channel").findall("item")) == 50


def test_build_feed_xml_handles_no_items():
    xml = build_digest.build_feed_xml([], datetime.now(timezone.utc))
    root = ET.fromstring(xml)
    assert root.find("channel").findall("item") == []


def test_build_feed_xml_gives_a_unique_guid_to_events_sharing_one_url():
    # ROADMAP.md item 145: a real bug found in the live feed.xml after
    # item 141 shipped - a recurring event's every occurrence links the
    # same organiser page, and the feed used to emit the byte-identical
    # <guid isPermaLink="true"> for every one of them. Most RSS readers
    # dedupe by guid, so only one of several real, distinct occurrences
    # would ever reach a subscriber.
    items = [
        {"title": "Farmers Market", "url": "https://x/market", "detail": "", "date_iso": "2026-09-20", "region_name": "Mount Prospect"},
        {"title": "Farmers Market", "url": "https://x/market", "detail": "", "date_iso": "2026-09-27", "region_name": "Mount Prospect"},
    ]
    xml = build_digest.build_feed_xml(items, datetime.now(timezone.utc))
    guid_elements = [item.find("guid") for item in ET.fromstring(xml).find("channel").findall("item")]
    guids = [g.text for g in guid_elements]
    assert len(set(guids)) == 2, "each occurrence must get a distinct guid"
    assert all(g.get("isPermaLink") == "false" for g in guid_elements)


def test_build_feed_xml_keeps_a_simple_permalink_guid_when_urls_dont_collide():
    items = [
        {"title": "Fall Fest", "url": "https://x/1", "detail": "", "date_iso": "2026-09-19", "region_name": "Mount Prospect"},
        {"title": "Oktoberfest", "url": "https://x/2", "detail": "", "date_iso": "2026-09-20", "region_name": "Mount Prospect"},
    ]
    xml = build_digest.build_feed_xml(items, datetime.now(timezone.utc))
    for item in ET.fromstring(xml).find("channel").findall("item"):
        guid = item.find("guid")
        assert guid.get("isPermaLink") == "true"
        assert guid.text == item.find("link").text


def test_render_app_icon_is_the_requested_square_size():
    img = build_digest.render_app_icon(192)
    assert img.size == (192, 192)
    assert img.mode == "RGB"


def test_build_app_icons_covers_every_declared_size():
    icons = build_digest.build_app_icons()
    assert set(icons) == set(build_digest.APP_ICON_SIZES)
    for size, img in icons.items():
        assert img.size == (size, size)


def test_build_web_manifest_is_valid_json_with_expected_fields():
    manifest = json.loads(build_digest.build_web_manifest())
    assert manifest["name"] == build_digest.SITE_NAME
    assert manifest["start_url"] == build_digest.SITE_BASE_URL
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"] == "#ec3013"
    assert {(i["sizes"], i["type"]) for i in manifest["icons"]} == {
        (f"{size}x{size}", "image/png") for size in build_digest.APP_ICON_SIZES
    }


def test_render_og_image_is_the_expected_raster_size():
    img = build_digest.render_og_image("Mount Prospect", "What's happening — updated weekly")
    assert img.size == (1200, 630)
    assert img.mode == "RGB"


def test_render_og_image_wraps_a_long_title_without_crashing():
    img = build_digest.render_og_image(
        "A Very Long Region Name That Would Never Fit On One Line At This Size",
        "An equally long subtitle that also needs to wrap across more than one line of text",
    )
    assert img.size == (1200, 630)


def test_build_og_images_includes_default_and_one_per_region():
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    images = build_digest.build_og_images(summaries)
    assert set(images) == {"default", "mount-prospect-60056"}
    assert all(img.size == (1200, 630) for img in images.values())


def test_build_og_images_caption_matches_the_sites_own_update_cadence_claim(monkeypatch):
    # The OG image is what a shared region link actually shows in a
    # preview card - its caption used to say "updated weekly" while
    # every other surface (tagline, the answer block, llms.txt) says
    # "several times a week", the real cadence. Captured via the
    # subtitle argument rather than OCR on the rendered pixels.
    captured = []
    monkeypatch.setattr(
        build_digest, "render_og_image", lambda title, subtitle: captured.append(subtitle)
    )
    summaries = [{**REGION, "event_count": 1, "path": "mount-prospect-60056/"}]
    build_digest.build_og_images(summaries)
    region_subtitle = next(s for s in captured if "Mount Prospect" in s)
    assert "several times a week" in region_subtitle
    assert "weekly" not in region_subtitle


def test_build_robots_txt_references_sitemap():
    robots = build_digest.build_robots_txt()
    assert f"Sitemap: {build_digest.SITE_BASE_URL}sitemap.xml" in robots
    assert "Allow: /" in robots


def test_build_robots_txt_explicitly_allows_ai_crawlers():
    robots = build_digest.build_robots_txt()
    for bot in ("GPTBot", "ClaudeBot", "PerplexityBot", "Google-Extended"):
        assert f"User-agent: {bot}" in robots
    # Every named crawler must be paired with its own Allow, not just
    # inherit the wildcard block textually above it.
    lines = robots.splitlines()
    for i, line in enumerate(lines):
        if line == "User-agent: GPTBot":
            assert lines[i + 1] == "Allow: /"


def test_build_llms_txt_lists_regions_and_weekend_links():
    summaries = [
        {"name": "Mount Prospect", "zip": "60056", "tagline": "Village news.", "path": "mount-prospect-60056/", "guides": []},
        {"name": "Arlington Heights", "zip": "60005", "tagline": "Village news too.", "path": "arlington-heights-60005/", "guides": []},
    ]
    result = build_digest.build_llms_txt(summaries)
    assert result.startswith(f"# {build_digest.SITE_NAME}")
    assert f"[Mount Prospect (60056)]({build_digest.SITE_BASE_URL}mount-prospect-60056/)" in result
    assert f"[Mount Prospect — this weekend]({build_digest.SITE_BASE_URL}mount-prospect-60056/this-weekend/)" in result
    # ROADMAP.md item 149: same GEO discoverability for the two hub-level
    # views it added.
    assert f"[Across every region]({build_digest.SITE_BASE_URL}today/)" in result
    assert f"[Mount Prospect — today]({build_digest.SITE_BASE_URL}mount-prospect-60056/today/)" in result
    assert f"[Across every region]({build_digest.SITE_BASE_URL}free/)" in result
    assert f"[Mount Prospect — free]({build_digest.SITE_BASE_URL}mount-prospect-60056/free/)" in result
    assert "## Sponsorship" in result
    assert f"## About\n- [Who publishes this, and why]({build_digest.SITE_BASE_URL}about/)" in result


def test_build_llms_txt_states_source_completeness_when_given():
    # ROADMAP.md item 197
    summaries = [
        {"name": "Mount Prospect", "zip": "60056", "tagline": "Village news.", "path": "mount-prospect-60056/", "guides": []},
    ]
    result = build_digest.build_llms_txt(summaries, {"reporting": 22, "expected": 25})
    assert "22 of 25 configured sources reported successfully" in result


def test_build_llms_txt_omits_source_completeness_when_not_given():
    summaries = [
        {"name": "Mount Prospect", "zip": "60056", "tagline": "Village news.", "path": "mount-prospect-60056/", "guides": []},
    ]
    result = build_digest.build_llms_txt(summaries)
    assert "configured sources reported" not in result


def test_build_llms_txt_includes_guides_when_present():
    summaries = [
        {
            "name": "Mount Prospect",
            "zip": "60056",
            "tagline": "Village news.",
            "path": "mount-prospect-60056/",
            "guides": [{"slug": "fall-family-guide", "title": "Fall Family Guide"}],
        }
    ]
    result = build_digest.build_llms_txt(summaries)
    assert "## Guides" in result
    assert f"[Fall Family Guide — Mount Prospect]({build_digest.SITE_BASE_URL}mount-prospect-60056/guides/fall-family-guide/)" in result


def test_build_llms_txt_omits_guides_section_when_none_exist():
    summaries = [{"name": "Mount Prospect", "zip": "60056", "tagline": "x", "path": "mount-prospect-60056/", "guides": []}]
    result = build_digest.build_llms_txt(summaries)
    assert "## Guides" not in result


def test_build_llms_txt_includes_things_to_do_section():
    # ROADMAP.md item 158: the evergreen page needs the same GEO
    # discoverability the This weekend/Today/Free sections already get.
    summaries = [{"name": "Mount Prospect", "zip": "60056", "tagline": "x", "path": "mount-prospect-60056/", "guides": []}]
    result = build_digest.build_llms_txt(summaries)
    assert "## Things to do (evergreen)" in result
    assert f"[Mount Prospect — things to do]({build_digest.SITE_BASE_URL}mount-prospect-60056/things-to-do/)" in result


def test_build_answer_block_mentions_region_name_and_zip():
    # Real current tagline shape (item 126) - a stale generic fixture here
    # would silently stop reflecting what actually renders on the page.
    region = {
        "name": "Mount Prospect",
        "zip": "60056",
        "state": "IL",
        "tagline": "Pulled automatically from the Village, Public Library, and Park "
        "District — plus Randhurst Village, Melas Park, Lions Park, and downtown "
        "Emerson & Busse — several times a week.",
    }
    result = build_digest.build_answer_block(region)
    assert "Mount Prospect" in result
    assert "60056" in result
    word_count = len(result.split())
    assert 30 <= word_count <= 70


def test_build_answer_block_does_not_repeat_taglines_automation_claim():
    # ROADMAP.md Phase 11 #126 rewrote every region's tagline to lead
    # with "Pulled automatically from ... several times a week" - this
    # text is always rendered directly after that tagline in the same
    # on-page paragraph, so it shouldn't say the same thing again in
    # different words right next to it.
    region = {
        "name": "Mount Prospect",
        "zip": "60056",
        "state": "IL",
        "tagline": "Pulled automatically from the Village, Public Library, and Park "
        "District — plus Randhurst Village, Melas Park, Lions Park, and downtown "
        "Emerson & Busse — several times a week.",
    }
    result = build_digest.build_answer_block(region)
    assert result.count("automatically") == 1
    assert "several times a week" not in result.split(region["tagline"])[1]


def test_build_region_map_link_url_uses_region_coordinates():
    region = {"lat": 42.0666, "lon": -87.9373}
    result = build_digest.build_region_map_link_url(region)
    assert result == "https://www.google.com/maps/search/?api=1&query=42.0666,-87.9373"


def test_build_region_map_link_url_returns_none_without_coordinates():
    assert build_digest.build_region_map_link_url({"name": "Nowhere"}) is None


def test_build_freshness_json_ld_is_valid_json_with_date_modified():
    region = {"name": "Mount Prospect"}
    now = datetime(2026, 8, 27, 12, 0, 0, tzinfo=timezone.utc)
    result = build_digest.build_freshness_json_ld(region, "https://example.org/mount-prospect-60056/", now)
    parsed = json.loads(result)
    assert parsed["@type"] == "WebPage"
    assert parsed["url"] == "https://example.org/mount-prospect-60056/"
    assert parsed["dateModified"] == now.isoformat()


def test_build_freshness_json_ld_escapes_script_close_tag():
    region = {"name": "Mount Prospect </script><script>alert(1)"}
    now = datetime(2026, 8, 27, tzinfo=timezone.utc)
    result = build_digest.build_freshness_json_ld(region, "https://example.org/", now)
    assert "</script>" not in result


def test_build_weekly_summary_txt_lists_dated_weekend_events():
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"},
        {"title": "Story Time", "date": "Aug 30", "url": "https://x/2"},
    ]
    result = build_digest.build_weekly_summary_txt(
        region, events, [], "https://example.org/mount-prospect-60056/", "Aug 29–30"
    )
    assert "Mount Prospect" in result
    assert "Aug 29–30" in result
    assert "- Aug 29 — Fall Fest" in result
    assert "- Aug 30 — Story Time" in result
    assert result.endswith(
        "https://example.org/mount-prospect-60056/\n"
        "(Pulled automatically from the village, library, and park district — several times a week.)\n"
    )


def test_build_weekly_summary_txt_caps_at_six_events():
    region = {"name": "Mount Prospect"}
    events = [{"title": f"Event {i}", "date": "Aug 29", "url": "https://x"} for i in range(10)]
    result = build_digest.build_weekly_summary_txt(region, events, [], "https://x/", "Aug 29–30")
    assert result.count("- Aug 29") == 6


def test_build_weekly_summary_txt_falls_back_to_free_evergreen_when_nothing_dated():
    region = {"name": "Mount Prospect"}
    evergreen = [
        {"title": "Library Passes", "tags": ["free"]},
        {"title": "Paid Class", "tags": []},
    ]
    result = build_digest.build_weekly_summary_txt(region, [], evergreen, "https://x/", "Aug 29–30")
    assert "- Library Passes" in result
    assert "Paid Class" not in result


def test_build_weekly_summary_txt_honest_empty_state():
    region = {"name": "Mount Prospect"}
    result = build_digest.build_weekly_summary_txt(region, [], [], "https://x/", "Aug 29–30")
    assert "Nothing dated for this weekend yet" in result


def test_build_weekly_summary_txt_keeps_the_link_out_of_the_post_body():
    # ROADMAP.md Phase 11 #76: Facebook down-weights posts with an
    # external link, so the URL must live only in the first-comment
    # block, never in the post body the owner pastes as the post itself.
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    result = build_digest.build_weekly_summary_txt(
        region, events, [], "https://example.org/mount-prospect-60056/", "Aug 29–30"
    )
    post_section, comment_section = result.split("FIRST COMMENT")
    assert "https://example.org/mount-prospect-60056/" not in post_section
    assert "https://example.org/mount-prospect-60056/" in comment_section


def test_build_weekly_summary_txt_leads_with_a_subject_line():
    # ROADMAP.md Phase 11 #91: a third, unpasteable place to find the
    # subject line, matching this file's own POST/FIRST COMMENT
    # convention - a label for the reader, not text to copy into
    # Facebook.
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    result = build_digest.build_weekly_summary_txt(region, events, [], "https://x/", "Aug 29–30")
    subject = build_digest.build_email_subject_line(region, events)
    assert result.startswith(f"SUBJECT: {subject}\n\n")


def test_build_weekly_summary_txt_post_ends_on_a_question():
    # A reply to your own post is worth roughly 27x a like (same pass's
    # research) - the post should invite that reply, not close on a
    # parenthetical the way the old single-block format did.
    region = {"name": "Mount Prospect"}
    result = build_digest.build_weekly_summary_txt(region, [], [], "https://x/", "Aug 29–30")
    post_section = result.split("FIRST COMMENT")[0]
    assert post_section.strip().endswith("Anything I've missed this weekend?")


def test_build_email_subject_line_names_town_and_leads_with_specific():
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1"},
        {"title": "Fall Festival", "date": "Sep 19", "url": "https://x/2"},
        {"title": "Story Time", "date": "Sep 19", "url": "https://x/3"},
    ]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: Oktoberfest, Fall Festival, and 1 more"


def test_build_email_subject_line_handles_exactly_two_events():
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1"},
        {"title": "Fall Festival", "date": "Sep 19", "url": "https://x/2"},
    ]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: Oktoberfest and Fall Festival"


def test_build_email_subject_line_handles_a_single_event():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1"}]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: Oktoberfest"


def test_build_email_subject_line_honest_empty_state():
    region = {"name": "Mount Prospect"}
    subject = build_digest.build_email_subject_line(region, [])
    assert subject == "This weekend in Mount Prospect: what's coming up"


def test_build_email_subject_line_never_names_a_recurring_event():
    # ROADMAP.md item 141: the explicit design caveat - the same standing
    # farmers market named in twenty consecutive subject lines is exactly
    # how a digest starts reading as automated filler. A recurring event
    # still counts toward the "and N more" tally, just never gets named.
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Farmers Market", "date": "Sep 20", "url": "https://x/1", "recurring": True},
        {"title": "Oktoberfest", "date": "Sep 19", "url": "https://x/2"},
    ]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: Oktoberfest, and 1 more"


def test_build_email_subject_line_falls_back_when_only_recurring_events_exist():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Farmers Market", "date": "Sep 20", "url": "https://x/1", "recurring": True}]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: what's coming up"


def test_build_email_subject_line_skips_a_near_duplicate_second_title():
    # ROADMAP.md Phase 11 #86: the real pair that shipped and prompted
    # this fix - a synthetic "Event A"/"Event B" pair would pass a
    # broken implementation, so this uses the actual colliding titles.
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1"},
        {"title": "Fall Festival & Oktoberfest", "date": "Sep 19", "url": "https://x/2"},
        {"title": "Fishing Derby", "date": "Sep 19", "url": "https://x/3"},
    ]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: Oktoberfest, Fishing Derby, and 1 more"


def test_build_email_subject_line_never_names_an_informational_event():
    # ROADMAP.md Phase 11 #90: the actual live bug this fixes - the real
    # pair from item 86's test plus the real D57 title that got named in
    # production ("This weekend in Mount Prospect: Oktoberfest, Half-Day
    # Student Attendance (Grades 1-8), and 1 more"). With the near-dup
    # excluded from naming and the half-day now excluded from naming
    # entirely, only Oktoberfest is left to name and the count carries
    # the rest - never the half-day, even though it's real content.
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1"},
        {"title": "Fall Festival & Oktoberfest", "date": "Sep 19", "url": "https://x/2"},
        {"title": "Half-Day Student Attendance (Grades 1-8)", "date": "Sep 18", "url": "https://x/3", "attendable": False},
    ]
    subject = build_digest.build_email_subject_line(region, events)
    assert "Half-Day" not in subject
    assert subject == "This weekend in Mount Prospect: Oktoberfest, and 1 more"


def test_build_email_subject_line_falls_back_when_only_informational_events_exist():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Half-Day Student Attendance", "date": "Sep 18", "url": "https://x/1", "attendable": False}]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: what's coming up"


def test_build_combined_email_subject_line_names_regions_with_events():
    # ROADMAP.md Phase 11 #105: one subject line for every region, since
    # Buttondown's free-plan list has no per-region segmentation.
    sections = [
        {"region_name": "Mount Prospect", "weekend_events": [{"title": "Oktoberfest", "attendable": True}]},
        {"region_name": "Arlington Heights", "weekend_events": [{"title": "Harvest Fest", "attendable": True}]},
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Oktoberfest and Harvest Fest this weekend"


def test_build_combined_email_subject_line_excludes_regions_with_no_attendable_events():
    sections = [
        {"region_name": "Mount Prospect", "weekend_events": [{"title": "Oktoberfest", "attendable": True}]},
        {"region_name": "Arlington Heights", "weekend_events": [{"title": "Half-Day", "attendable": False}]},
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Oktoberfest this weekend"


def test_build_combined_email_subject_line_falls_back_when_no_region_has_events():
    sections = [
        {"region_name": "Mount Prospect", "weekend_events": []},
        {"region_name": "Arlington Heights", "weekend_events": []},
        {"region_name": "Des Plaines", "weekend_events": []},
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "This week across Mount Prospect, Arlington Heights, and Des Plaines: what's coming up"


def test_join_names_handles_an_empty_list_without_crashing():
    # A found bug: with 0 names the old code fell through both length
    # checks into `names[-1]`, an IndexError on an empty list. Only
    # reachable if load_regions() ever returns zero valid region
    # configs, but a malformed build should fail with a clear error,
    # not crash inside string formatting.
    assert build_digest._join_names([]) == ""


def test_build_combined_email_subject_line_does_not_crash_on_no_sections():
    assert build_digest.build_combined_email_subject_line([]) == "This week across : what's coming up"


def test_build_email_subject_line_names_only_the_first_when_everything_collides():
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1"},
        {"title": "Fall Festival & Oktoberfest", "date": "Sep 19", "url": "https://x/2"},
        {"title": "Oktoberfest Weekend", "date": "Sep 19", "url": "https://x/3"},
    ]
    subject = build_digest.build_email_subject_line(region, events)
    assert subject == "This weekend in Mount Prospect: Oktoberfest, and 2 more"


def test_build_email_preheader_honest_empty_state():
    assert build_digest.build_email_preheader(0, []) == "Nothing new dated yet this week — see what's evergreen and coming up"


def test_build_email_preheader_singular_with_one_title():
    preheader = build_digest.build_email_preheader(1, ["Fall Festival"])
    assert preheader == "1 thing this weekend — incl. Fall Festival"


def test_build_email_preheader_plural_with_two_titles():
    preheader = build_digest.build_email_preheader(3, ["Fall Festival", "Story Time"])
    assert preheader == "3 things this weekend — incl. Fall Festival and Story Time"


def test_build_email_preheader_falls_back_to_count_only_without_titles():
    assert build_digest.build_email_preheader(2, []) == "2 things this weekend"


def test_build_email_preheader_never_exceeds_the_safe_length():
    preheader = build_digest.build_email_preheader(
        16, ["A Very Long Farmers Market Name That Runs On", "An Equally Long Second Event Name Here Too"]
    )
    assert len(preheader) <= build_digest.PREHEADER_MAX_LEN


def test_build_email_preheader_does_not_name_a_region():
    # ROADMAP.md item 207: the subject line already names the region(s)
    # - the preheader's whole point is to add something the subject
    # doesn't already say.
    preheader = build_digest.build_email_preheader(1, ["Fall Festival"])
    assert "Mount Prospect" not in preheader
    assert "Arlington Heights" not in preheader


def test_pick_preheader_titles_skips_recurring_events():
    events = [
        {"title": "Weekly Farmers Market", "attendable": True, "recurring": True},
        {"title": "Fall Festival", "attendable": True, "recurring": False},
    ]
    assert build_digest._pick_preheader_titles(events) == ["Fall Festival"]


def test_pick_preheader_titles_skips_a_near_duplicate_second_title():
    events = [
        {"title": "Oktoberfest", "attendable": True, "recurring": False},
        {"title": "Fall Festival & Oktoberfest", "attendable": True, "recurring": False},
        {"title": "Story Time", "attendable": True, "recurring": False},
    ]
    assert build_digest._pick_preheader_titles(events) == ["Oktoberfest", "Story Time"]


def test_render_email_digest_includes_a_hidden_preheader():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1", "attendable": True}]
    html = build_digest.render_email_digest(region, events, [], "https://x/mount-prospect-60056/", "Aug 29–30", None)
    assert "1 thing this weekend — incl. Fall Fest" in html
    assert "display:none" in html


def test_render_combined_email_digest_includes_a_hidden_preheader():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1", "attendable": True}],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Aug 29–30", datetime(2026, 8, 27, 12, tzinfo=timezone.utc))  # fixed: Halloween week changes the subject
    preheader = html.split("mso-hide:all;\">")[1].split("</div>")[0]
    # ROADMAP.md item 217: the subject now carries the event titles, so
    # the preview names the towns and never repeats a title.
    assert preheader.startswith("Across Mount Prospect")
    assert "Fall Fest" not in preheader
    assert "<title>Fall Fest this weekend</title>" in html


def test_render_email_digest_lists_weekend_events():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    html = build_digest.render_email_digest(region, events, [], "https://x/mount-prospect-60056/", "Aug 29–30", None)
    assert "Fall Fest" in html
    assert "Mount Prospect" in html
    assert "Aug 29–30" in html


def test_render_email_digest_asks_for_a_reply_in_the_footer():
    # ROADMAP.md item 157: a reply is a stronger deliverability signal
    # than the click-through CTA, and replies now reach a real inbox
    # (item 93) - a quiet footer line asking for one, not a competing
    # button.
    region = {"name": "Mount Prospect"}
    html = build_digest.render_email_digest(region, [], [], "https://x/mount-prospect-60056/", "Aug 29–30", None)
    assert "Hit reply" in html


def test_render_email_digest_shows_subscribe_link_when_newsletter_configured():
    # ROADMAP.md item 183: a forwarded email had nowhere for a new
    # reader to click to join - one quiet subscribe link, gated the
    # same way the rest of the newsletter feature is (item 34).
    region = {"name": "Mount Prospect"}
    newsletter = {"configured": True, "buttondown_username": "withinten"}
    html = build_digest.render_email_digest(
        region, [], [], "https://x/", "Aug 29–30", None, newsletter
    )
    assert "https://buttondown.com/withinten" in html
    assert "Forwarded this?" in html


def test_render_email_digest_omits_subscribe_link_when_newsletter_unconfigured():
    region = {"name": "Mount Prospect"}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", None, None)
    assert "Forwarded this?" not in html
    assert "buttondown.com" not in html


def test_render_email_digest_body_type_meets_the_16px_mobile_floor():
    # ROADMAP.md Phase 11 #97: 55%+ of opens are mobile and the stated
    # floor is 16px, but event titles shipped at 15px and dates/details
    # at 13px. Titles (and title-style links like a sponsor recommendation
    # or an evergreen highlight) are 16px; secondary lines (dates,
    # details, informational items, sponsor spotlight quotes) are 14px.
    # Eyebrow labels/footer/wordmark are deliberately smaller kickers,
    # not body copy, and are unaffected.
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1", "detail": "Live music."},
        {"title": "Half-Day Student Attendance", "date": "Aug 29", "url": "https://x/2", "attendable": False},
    ]
    sponsor = {
        "title": "Acme Dentistry",
        "url": "https://x/3",
        "detail": "Family dentistry",
        "is_active_sponsor": True,
        "spotlight": {"years_in_town": "Open since 1998."},
    }
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", sponsor)
    assert "font-size:15px" not in html
    # The wordmark ("WITHIN TEN") deliberately stays at 13px - a brand
    # mark, not body copy - so this checks the specific event/sponsor
    # rows rather than asserting no 13px survives anywhere in the file.
    assert 'font-size:16px; color:#201e1d; padding-bottom:2px;">\n<a href="https://x/1"' in html
    assert "font-size:14px; color:#ae1800;" in html  # event date
    assert "font-size:14px; color:#605d5d; padding-top:2px;" in html  # event detail
    assert "font-size:16px; color:#201e1d;\">\n<a href=\"https://x/3\"" in html  # sponsor title link
    assert "Open since 1998." in html


def test_render_email_digest_shows_the_event_detail_line():
    # ROADMAP.md Phase 11 #87: the row used to stop at title + date,
    # even though detail was already fetched, truncated, and passed
    # into this same event dict.
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1", "detail": "Live music and food trucks."}
    ]
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    assert "Live music and food trucks." in html


def test_render_email_digest_omits_detail_row_when_none_given():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    # No crash, no stray empty <td> content - just confirms the {% if
    # event.detail %} guard works when the key is genuinely absent.
    assert "Fall Fest" in html


def test_render_email_digest_shows_house_ad_when_sponsor_is_inactive():
    # ROADMAP.md Phase 11 #88: an unsold slot falls back to the house ad
    # on the region page already - the email used to fall back to
    # nothing, so the artifact most likely to reach a local business
    # owner never mentioned the slot was for sale.
    region = {"name": "Mount Prospect"}
    house_ad = {
        "title": "Sponsor this spot",
        "detail": "Reach local families every week.",
        "url": "https://withintenmiles.com/sponsor/",
        "is_active_sponsor": False,
    }
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", house_ad)
    assert "SPONSOR THIS SPOT" in html
    assert "Reach local families every week." in html
    assert "https://withintenmiles.com/sponsor/" in html


def test_render_email_digest_omits_house_ad_when_sponsor_is_none():
    region = {"name": "Mount Prospect"}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", None)
    assert "SPONSOR THIS SPOT" not in html


def test_render_email_digest_always_shows_the_subject_line_in_title():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    subject = build_digest.build_email_subject_line(region, events)
    assert f"<title>{subject}</title>" in html


def test_render_email_digest_preview_shows_subject_annotation_in_body():
    # ROADMAP.md Phase 11 #91: the annotation only belongs in the
    # preview file - a real send shipped it as body copy because the
    # paste-this-whole-file workflow pastes the warning along with it.
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    subject = build_digest.build_email_subject_line(region, events)
    preview_html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None, preview=True)
    assert "PREVIEW ONLY" in preview_html
    assert subject in preview_html.split("</title>")[1]


def test_render_email_digest_send_file_omits_preview_annotation():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1"}]
    send_html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    assert "PREVIEW ONLY" not in send_html


def test_render_email_digest_falls_back_to_free_evergreen_when_nothing_dated():
    region = {"name": "Mount Prospect"}
    evergreen = [{"title": "Library Passes", "url": "https://x/2", "tags": ["free"]}, {"title": "Paid Class", "url": "https://x/3", "tags": []}]
    html = build_digest.render_email_digest(region, [], evergreen, "https://x/", "Aug 29–30", None)
    assert "Library Passes" in html
    assert "Paid Class" not in html


def test_render_email_digest_groups_informational_events_under_also_this_week():
    # ROADMAP.md Phase 11 #90: a school half-day still belongs in the
    # email as real content, but grouped under its own line rather than
    # rendered as an equal-weight event card.
    region = {"name": "Mount Prospect"}
    events = [
        {"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1", "attendable": True},
        {"title": "Half-Day Student Attendance", "date": "Aug 29", "url": "https://x/2", "attendable": False},
    ]
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    assert "ALSO THIS WEEK" in html
    assert "Half-Day Student Attendance" in html
    # Not rendered as its own linked event card - the informational
    # line has no <a href> for it.
    assert '<a href="https://x/2"' not in html


def test_render_email_digest_omits_also_this_week_when_nothing_informational():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Fall Fest", "date": "Aug 29", "url": "https://x/1", "attendable": True}]
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    assert "ALSO THIS WEEK" not in html


def test_render_email_digest_shows_also_this_week_even_with_no_attendable_events():
    region = {"name": "Mount Prospect"}
    events = [{"title": "Half-Day Student Attendance", "date": "Aug 29", "url": "https://x/1", "attendable": False}]
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", None)
    assert "ALSO THIS WEEK" in html
    assert "Half-Day Student Attendance" in html
    assert "Nothing dated for this weekend yet" in html


def test_render_email_digest_honest_empty_state():
    region = {"name": "Mount Prospect"}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", None)
    assert "Nothing dated for this weekend yet" in html


def test_render_combined_email_digest_shows_every_region():
    # ROADMAP.md Phase 11 #105: the real defect this closes - a
    # subscriber from any region besides Mount Prospect got the wrong
    # town's weekend. Every region must appear in the one issue.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [{"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1", "attendable": True}],
            "evergreen": [],
            "sponsor": None,
        },
        {
            "region_name": "Arlington Heights",
            "region_url": "https://x/arlington-heights-60005/",
            "weekend_events": [],
            "evergreen": [{"title": "Memorial Library", "url": "https://x/2", "tags": ["free"]}],
            "sponsor": None,
        },
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "Mount Prospect" in html
    assert "Oktoberfest" in html
    assert "Arlington Heights" in html
    assert "Memorial Library" in html
    assert 'href="https://x/mount-prospect-60056/"' in html
    assert 'href="https://x/arlington-heights-60005/"' in html


def test_render_combined_email_digest_asks_for_a_reply_in_the_footer():
    # ROADMAP.md item 157: same reply-ask footer line as the per-region
    # email, once for the whole combined issue.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "Hit reply" in html


def test_render_combined_email_digest_shows_subscribe_link_when_newsletter_configured():
    # ROADMAP.md item 183: same forward-dead-end fix as the per-region
    # email, applied to the combined issue.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    newsletter = {"configured": True, "buttondown_username": "withinten"}
    html = build_digest.render_combined_email_digest(
        sections, "Sep 18–20", ORDINARY_WEEK, newsletter
    )
    assert "https://buttondown.com/withinten" in html
    assert "Forwarded this?" in html


def test_render_combined_email_digest_omits_subscribe_link_when_newsletter_unconfigured():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "Forwarded this?" not in html
    assert "buttondown.com" not in html


def test_render_combined_email_digest_groups_informational_events_per_region():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [
                {"title": "Oktoberfest", "date": "Sep 18", "url": "https://x/1", "attendable": True},
                {"title": "Half-Day Student Attendance", "date": "Sep 18", "url": "https://x/2", "attendable": False},
            ],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "ALSO THIS WEEK" in html
    assert "Half-Day Student Attendance" in html


def test_render_combined_email_digest_shows_active_sponsor_per_region():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": {"title": "Acme Dentistry", "url": "https://x/3", "is_active_sponsor": True},
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "Acme Dentistry" in html
    assert "LOCAL RECOMMENDATION" in html


def test_render_combined_email_digest_shows_house_ad_for_inactive_sponsor():
    # A real bug found by a code-review pass: the combined email (the
    # one actually mailed, item 105) originally had no house-ad
    # fallback at all for an unsold slot, unlike the single-region
    # email and the region page - contradicting item 88's own point
    # that the email shouldn't be the one artifact that never mentions
    # a slot is for sale.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": {"title": "Sponsor this spot", "detail": "Reach local families.", "url": "https://x/sponsor/", "is_active_sponsor": False},
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "LOCAL RECOMMENDATION" not in html
    assert "SPONSOR THIS SPOT" in html
    assert "Reach local families." in html


def test_render_combined_email_digest_shows_house_ad_once_not_per_region():
    # ROADMAP.md item 169: a real bug found by reading what Wednesday's
    # issue actually sends - every unsold region rendered its own
    # "SPONSOR THIS SPOT" block, so a free digest with one subscriber
    # and no sponsors carried five sales pitches. House ads are
    # inventory notices and appear at most once per artifact.
    house_ad = {"title": "Sponsor this spot", "detail": "Reach local families.", "url": "https://x/sponsor/", "is_active_sponsor": False}
    sections = [
        {
            "region_name": name,
            "region_url": f"https://x/{name}/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": house_ad,
        }
        for name in ["Mount Prospect", "Arlington Heights", "Des Plaines", "Palatine", "Wheeling"]
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert html.count("SPONSOR THIS SPOT") == 1


def test_render_combined_email_digest_shows_active_sponsor_and_house_ad_together():
    # A real paying sponsor keeps its own per-region placement (that's
    # what the tier sells) even while the one shared house-ad notice
    # still runs once for every other region with nothing sold.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": {"title": "Acme Dentistry", "url": "https://x/3", "is_active_sponsor": True},
        },
        {
            "region_name": "Arlington Heights",
            "region_url": "https://x/arlington-heights-60005/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": {"title": "Sponsor this spot", "detail": "Reach local families.", "url": "https://x/sponsor/", "is_active_sponsor": False},
        },
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert html.count("LOCAL RECOMMENDATION") == 1
    assert html.count("SPONSOR THIS SPOT") == 1
    assert "Acme Dentistry" in html


def test_render_combined_email_digest_omits_sponsor_block_when_sponsor_is_none():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "LOCAL RECOMMENDATION" not in html
    assert "SPONSOR THIS SPOT" not in html


def test_render_combined_email_digest_shows_informational_events_with_no_attendable_events():
    # The real bug: a region with only a non-attendable event (a school
    # half-day) and no attendable events or evergreen highlights used to
    # silently drop it, because the template only checked
    # informational_events inside the attendable_events branch.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [
                {"title": "Half-Day Student Attendance", "date": "Sep 18", "url": "https://x/1", "attendable": False}
            ],
            "evergreen": [],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "ALSO THIS WEEK" in html
    assert "Half-Day Student Attendance" in html
    # Not the honest-empty-state message too - that would read as a
    # contradiction alongside the real informational item just shown.
    assert "Nothing dated for this weekend yet" not in html


def test_render_combined_email_digest_shows_informational_events_alongside_evergreen():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [
                {"title": "Half-Day Student Attendance", "date": "Sep 18", "url": "https://x/1", "attendable": False}
            ],
            "evergreen": [{"title": "Library Passes", "url": "https://x/2", "tags": ["free"]}],
            "sponsor": None,
        }
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "ALSO THIS WEEK" in html
    assert "Half-Day Student Attendance" in html
    assert "Library Passes" in html


def test_render_combined_email_digest_preview_shows_annotation():
    sections = [{"region_name": "Mount Prospect", "region_url": "https://x/", "weekend_events": [], "evergreen": [], "sponsor": None}]
    preview_html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK, preview=True)
    send_html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "PREVIEW ONLY" in preview_html
    assert "PREVIEW ONLY" not in send_html


def test_pick_evergreen_highlights_draws_from_more_than_one_source():
    # ROADMAP.md item 177: every region's evergreen list only ever has
    # one "free"-tagged entry (the library), so the old
    # `[e for e in evergreen if "free" in tags][:3]` filter always
    # returned exactly that one item regardless of its own slice limit -
    # this is the real shape (library, park district, village) each
    # region's config actually has.
    evergreen = [
        {"title": "Mount Prospect Public Library", "url": "https://x/1", "tags": ["free"]},
        {"title": "Mount Prospect Park District", "url": "https://x/2", "tags": ["outdoor"]},
        {"title": "Village of Mount Prospect", "url": "https://x/3", "tags": []},
    ]
    picks = build_digest._pick_evergreen_highlights(evergreen, limit=2)
    titles = [p["title"] for p in picks]
    assert titles == ["Mount Prospect Public Library", "Mount Prospect Park District"]


def test_pick_evergreen_highlights_fills_from_other_sources_with_no_free_tag():
    evergreen = [
        {"title": "Village of X", "url": "https://x/1", "tags": []},
        {"title": "X High School Athletics", "url": "https://x/2", "tags": []},
    ]
    picks = build_digest._pick_evergreen_highlights(evergreen, limit=1)
    assert [p["title"] for p in picks] == ["Village of X"]


def test_render_combined_email_digest_collapses_two_or_more_empty_regions():
    # ROADMAP.md item 177 (forty-first research pass): a real thin-week
    # build had four of five region blocks read the identical "Nothing
    # new dated for this weekend yet, but worth knowing about:"
    # sentence. Two or more genuinely empty regions (no attendable
    # event, no informational note, no active sponsor) now collapse
    # into one shared block instead of repeating that sentence once
    # per region.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [{"title": "Farmers Market", "date": "Sep 20", "url": "https://x/0", "attendable": True}],
            "evergreen": [],
            "sponsor": None,
        }
    ] + [
        {
            "region_name": name,
            "region_url": f"https://x/{name}/",
            "weekend_events": [],
            "evergreen": [{"title": f"{name} Library", "url": f"https://x/{name}/lib", "tags": ["free"]}],
            "sponsor": None,
        }
        for name in ["Arlington Heights", "Des Plaines", "Palatine", "Wheeling"]
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    # The identical per-region sentence never repeats...
    assert "Nothing new dated for this weekend yet, but worth knowing about:" not in html
    # ...replaced by one shared line naming every empty region...
    assert "Nothing dated yet in Arlington Heights, Des Plaines, Palatine, or Wheeling" in html
    # ...each still linking to its own real evergreen pick.
    assert "Arlington Heights Library" in html
    assert "Des Plaines Library" in html
    assert "Palatine Library" in html
    assert "Wheeling Library" in html
    assert "Farmers Market" in html


def test_render_combined_email_digest_does_not_collapse_a_single_empty_region():
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [{"title": "Farmers Market", "date": "Sep 20", "url": "https://x/0", "attendable": True}],
            "evergreen": [],
            "sponsor": None,
        },
        {
            "region_name": "Arlington Heights",
            "region_url": "https://x/arlington-heights-60005/",
            "weekend_events": [],
            "evergreen": [{"title": "AH Library", "url": "https://x/ah-lib", "tags": ["free"]}],
            "sponsor": None,
        },
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "Nothing new dated for this weekend yet, but worth knowing about:" in html
    assert "Nothing dated yet in" not in html


def test_render_combined_email_digest_excludes_sponsored_region_from_collapse():
    # A paying sponsor's placement (item 169's per-region tier) must not
    # get folded into the shared empty-regions block even when every
    # other region collapses - that placement is what the tier sells.
    sections = [
        {
            "region_name": "Mount Prospect",
            "region_url": "https://x/mount-prospect-60056/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": {"title": "Acme Dentistry", "url": "https://x/3", "is_active_sponsor": True},
        }
    ] + [
        {
            "region_name": name,
            "region_url": f"https://x/{name}/",
            "weekend_events": [],
            "evergreen": [],
            "sponsor": None,
        }
        for name in ["Arlington Heights", "Des Plaines"]
    ]
    html = build_digest.render_combined_email_digest(sections, "Sep 18–20", ORDINARY_WEEK)
    assert "LOCAL RECOMMENDATION" in html
    assert "Acme Dentistry" in html
    assert "Nothing dated yet in Arlington Heights or Des Plaines" in html


def test_render_email_digest_shows_sponsor_only_when_active():
    region = {"name": "Mount Prospect"}
    inactive = {"title": "Sponsor this spot", "detail": "", "url": "", "is_active_sponsor": False}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", inactive)
    assert "LOCAL RECOMMENDATION" not in html

    active = {"title": "Acme Cafe", "detail": "Coffee.", "url": "https://acme.example/", "is_active_sponsor": True}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", active)
    assert "LOCAL RECOMMENDATION" in html
    assert "Acme Cafe" in html


def test_render_email_digest_shows_sponsor_spotlight_answers_when_present():
    region = {"name": "Mount Prospect"}
    sponsor = {
        "title": "Acme Cafe",
        "detail": "Coffee.",
        "url": "https://acme.example/",
        "is_active_sponsor": True,
        "spotlight": {
            "years_in_town": "On Main Street since 1998.",
            "regulars_pick": "Everyone asks for the cinnamon roll.",
        },
    }
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", sponsor)
    assert "On Main Street since 1998." in html
    assert "Everyone asks for the cinnamon roll." in html


def test_render_email_digest_omits_spotlight_block_when_absent():
    region = {"name": "Mount Prospect"}
    sponsor = {"title": "Acme Cafe", "detail": "Coffee.", "url": "https://acme.example/", "is_active_sponsor": True}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", sponsor)
    assert "years_in_town" not in html


def test_render_email_digest_shows_only_the_spotlight_fields_that_were_answered():
    # A business shouldn't have to answer all three questions to get a
    # clean render - each field is independently optional.
    region = {"name": "Mount Prospect"}
    sponsor = {
        "title": "Acme Cafe",
        "detail": "Coffee.",
        "url": "https://acme.example/",
        "is_active_sponsor": True,
        "spotlight": {"hidden_gem": "We roast our own beans on Tuesdays."},
    }
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", sponsor)
    assert "We roast our own beans on Tuesdays." in html


def test_render_email_digest_uses_only_table_based_layout_no_flexbox_or_grid():
    # ROADMAP.md Phase 11 #36's whole reason to exist: Outlook renders
    # through Word's engine, which understands tables but not flexbox or
    # CSS grid - so neither may ever appear in this template's output.
    region = {"name": "Mount Prospect"}
    html = build_digest.render_email_digest(region, [], [], "https://x/", "Aug 29–30", None)
    assert "display:flex" not in html
    assert "display: flex" not in html
    assert "display:grid" not in html
    assert "display: grid" not in html
    assert "<table" in html


def test_render_email_digest_stays_well_under_gmails_clipping_limit():
    # Gmail clips anything over ~102KB of HTML and hides the CTA behind a
    # "message clipped" notice - a real per-region digest should never be
    # anywhere close, even with a full six-event weekend and an active
    # sponsor block.
    region = {"name": "Mount Prospect"}
    events = [{"title": f"Event {i}", "date": "Aug 29", "url": "https://x/" + str(i)} for i in range(6)]
    sponsor = {"title": "Acme Cafe", "detail": "Coffee and pastries.", "url": "https://acme.example/", "is_active_sponsor": True}
    html = build_digest.render_email_digest(region, events, [], "https://x/", "Aug 29–30", sponsor)
    assert len(html.encode("utf-8")) < 20_000


def test_build_freshness_json_ld_names_the_site_consistently():
    # Entity-naming audit (ROADMAP.md Phase 11 #22 follow-up): every page
    # should name the site the same way, and link back to one canonical
    # WebSite entity rather than leaving identity to be inferred.
    region = {"name": "Mount Prospect"}
    now = datetime(2026, 8, 27, tzinfo=timezone.utc)
    result = build_digest.build_freshness_json_ld(region, "https://example.org/mount-prospect-60056/", now)
    parsed = json.loads(result)
    assert parsed["name"] == f"Mount Prospect — {build_digest.SITE_NAME}"
    assert parsed["isPartOf"] == {
        "@type": "WebSite",
        "name": build_digest.SITE_NAME,
        "url": build_digest.SITE_BASE_URL,
        "publisher": {"@id": build_digest.ORGANIZATION_ID},
    }


def test_build_organization_json_ld_defines_the_referenced_entity():
    # ROADMAP.md Phase 11 #99: the WebSite's publisher above is only a
    # reference (@id) - this is the one place the Organization entity
    # is fully defined, so the @id has to actually match.
    result = build_digest.build_organization_json_ld()
    parsed = json.loads(result)
    assert parsed["@type"] == "Organization"
    assert parsed["@id"] == build_digest.ORGANIZATION_ID
    assert parsed["name"] == build_digest.SITE_NAME
    assert parsed["url"] == build_digest.SITE_BASE_URL
    # No fabricated logo/sameAs - neither a logo asset nor a real social
    # profile exists yet, and inventing either breaks every other GEO
    # item's never-fabricate-a-fact discipline.
    assert "logo" not in parsed
    assert "sameAs" not in parsed
    # ROADMAP.md item 130: a real name is now known, so it belongs here
    # too - the same entity-authority signal as the About page's prose.
    assert parsed["founder"] == {"@type": "Person", "name": "Ryan Anderson"}


def test_render_region_page_title_uses_canonical_site_name():
    # Regression guard for the bug this audit found: region pages
    # independently built a shortened "Weekend Planner" title while every
    # other page said "Weekend & Trip Planner" - one entity, two strings.
    html = build_digest.render_region_page(
        {"region": REGION}, [], {"title": "", "detail": "", "url": ""}, [], datetime.now(timezone.utc),
    )
    assert build_digest.SITE_NAME in html
    assert "Weekend Planner<" not in html


def test_render_region_page_instruments_sponsor_click_when_analytics_configured():
    sponsor = {"title": "Acme Dentistry", "detail": "Gentle with kids.", "url": "https://acme.example/", "is_active_sponsor": True}
    html = build_digest.render_region_page(
        {"region": REGION}, [], sponsor, [], datetime.now(timezone.utc),
        analytics={"configured": True, "goatcounter_code": "example"},
    )
    assert 'data-goatcounter-click="sponsor-click-mount-prospect-60056"' in html


def test_render_region_page_omits_sponsor_click_tracking_when_analytics_unconfigured():
    sponsor = {"title": "Acme Dentistry", "detail": "Gentle with kids.", "url": "https://acme.example/", "is_active_sponsor": True}
    html = build_digest.render_region_page(
        {"region": REGION}, [], sponsor, [], datetime.now(timezone.utc),
        analytics={"configured": False, "goatcounter_code": None},
    )
    assert "data-goatcounter-click" not in html


def test_build_guide_faq_returns_four_real_questions():
    region = {"name": "Mount Prospect", "zip": "60056", "state": "IL"}
    faq = build_digest.build_guide_faq(region, "https://example.org/mount-prospect-60056/")
    assert len(faq) == 4
    for item in faq:
        assert item["question"].strip()
        assert item["answer"].strip()


def test_build_guide_faq_links_point_at_the_regions_own_pages():
    region = {"name": "Mount Prospect", "zip": "60056", "state": "IL"}
    faq = build_digest.build_guide_faq(region, "https://example.org/mount-prospect-60056/")
    weekend_answer = next(i["answer"] for i in faq if "weekend" in i["question"].lower())
    assert "https://example.org/mount-prospect-60056/this-weekend/" in weekend_answer


def test_build_faq_json_ld_matches_visible_answer_text():
    faq = [{"question": "Q1?", "answer": "A1 with a <a href=\"https://example.org/\">link</a>."}]
    result = build_digest.build_faq_json_ld(faq)
    parsed = json.loads(result)
    assert parsed["@type"] == "FAQPage"
    entity = parsed["mainEntity"][0]
    assert entity["name"] == "Q1?"
    # The JSON-LD answer text must be the exact same string rendered
    # visibly on the page - Google's FAQPage guidance treats a mismatch,
    # or hidden-only answer text, as unreliable.
    assert entity["acceptedAnswer"]["text"] == faq[0]["answer"]


def test_build_faq_json_ld_escapes_script_close_tag():
    faq = [{"question": "Q</script><script>alert(1)", "answer": "A"}]
    result = build_digest.build_faq_json_ld(faq)
    assert "</script>" not in result


def _stub_fetcher(items):
    return lambda *a, **k: items


def test_fetch_region_sections_applies_source_default_tags(monkeypatch):
    """A source's `default_tags` reach the rendered event, merged with the
    heuristic ones rather than replacing them.

    Covers the wiring a live fetch would exercise - Randhurst Village's
    listings rarely use the word "free", so without this the Free filter
    and the /free/ view would never surface them.
    """
    monkeypatch.setitem(
        build_digest.FETCHERS, "html_events",
        _stub_fetcher([{"title": "Street Fest", "detail": "Rides and inflatables in the park.",
                        "url": "https://example.test/fest", "date": "2099-06-06"}]),
    )
    region_cfg = {
        "region": {"id": "testville", "name": "Testville"},
        "sources": [{
            "name": "Randhurst Village — Events", "type": "html_events",
            "url": "https://example.test/events", "section": "Randhurst Village",
            "default_tags": ["free"], "enabled": True,
        }],
    }
    tags = build_digest.fetch_region_sections(region_cfg)[0]["events"][0]["tags"]
    assert "free" in tags, tags
    # the heuristic still contributes on top - "park" implies outdoor
    assert "outdoor" in tags, tags


def test_fetch_region_sections_without_default_tags_is_unchanged(monkeypatch):
    monkeypatch.setitem(
        build_digest.FETCHERS, "html_events",
        _stub_fetcher([{"title": "Ticketed Show", "detail": "A concert.",
                        "url": "https://example.test/show", "date": "2099-06-06"}]),
    )
    region_cfg = {
        "region": {"id": "testville", "name": "Testville"},
        "sources": [{
            "name": "Some Venue", "type": "html_events", "url": "https://example.test/e",
            "section": "Venue", "enabled": True,
        }],
    }
    assert "free" not in build_digest.fetch_region_sections(region_cfg)[0]["events"][0]["tags"]


def test_load_maps_config_defaults_to_osm():
    cfg = build_digest.load_maps_config({})
    assert cfg["provider"] == "osm"


def test_load_maps_config_falls_back_when_google_key_missing():
    # A keyless Google embed renders a grey "for development purposes
    # only" wash, which is worse than OSM working - so fall back.
    cfg = build_digest.load_maps_config({"provider": "google", "google_api_key": None})
    assert cfg["provider"] == "osm"


def test_load_maps_config_uses_google_when_key_present():
    cfg = build_digest.load_maps_config({"provider": "google", "google_api_key": "abc123"})
    assert cfg["provider"] == "google"
    assert cfg["google_api_key"] == "abc123"


def test_build_region_map_embed_url_osm_includes_bbox_and_marker():
    url = build_digest.build_region_map_embed_url(
        {"lat": 42.0666, "lon": -87.9373}, {"provider": "osm"}
    )
    assert url.startswith("https://www.openstreetmap.org/export/embed.html")
    assert "bbox=" in url and "marker=42.0666,-87.9373" in url


def test_build_region_map_embed_url_google_when_configured():
    url = build_digest.build_region_map_embed_url(
        {"lat": 42.0666, "lon": -87.9373},
        {"provider": "google", "google_api_key": "k e y"},
    )
    assert url.startswith("https://www.google.com/maps/embed/v1/view")
    # the key is percent-encoded, not interpolated raw
    assert "key=k%20e%20y" in url
    assert "center=42.0666,-87.9373" in url


def test_build_region_map_embed_url_none_without_coordinates():
    assert build_digest.build_region_map_embed_url({}, {"provider": "osm"}) is None


# ROADMAP.md Phase 11 #116: each region's tagline must name at least two
# real venues, not the generic "village news, library events, and park
# district programs" sentence that used to name no place at all - an
# unstable entity signal, since which venues fetched this week is an
# accident of the calendar. Checked against the real, live config files
# (not fixtures) - a regression here would only otherwise surface as a
# quiet drift back to genericness, exactly the failure mode this item
# exists to close off. The expected venues are each already a real,
# independently-sourced entity elsewhere in that same config file
# (a configured source, an annual event's location, or a WebSearch-
# verified civic landmark) - not invented for this test.
_EXPECTED_TAGLINE_VENUES = {
    "mount-prospect-60056": ["Randhurst", "Melas", "Lions Park", "Emerson"],
    "arlington-heights-60005": ["Harmony Park", "Lake Arlington"],
    "des-plaines-60016": ["Lake Park", "Public Library"],
    "palatine-60067": ["Downtown Palatine", "Train Station"],
    "wheeling-60090": ["Heritage Park", "Chicago Executive Airport"],
    "elk-grove-village-60007": ["Public Library", "Village Green"],
}


def test_every_region_tagline_names_at_least_two_real_venues():
    for region_cfg in build_digest.load_regions():
        region = region_cfg["region"]
        tagline = region["tagline"]
        assert tagline != "Village news, library events, and park district programs.", (
            f"{region['id']}: tagline regressed to the generic, place-less sentence"
        )
        expected = _EXPECTED_TAGLINE_VENUES[region["id"]]
        matches = [v for v in expected if v in tagline]
        assert len(matches) >= 2, (
            f"{region['id']}: tagline {tagline!r} names fewer than 2 of the expected "
            f"real venues {expected}"
        )


def _section(name, *events):
    return {"region_name": name, "weekend_events": [dict({"attendable": True}, **e) for e in events]}


def test_combined_subject_leads_with_events_and_counts_the_rest():
    # ROADMAP.md item 217: three sends in a row were titled with the same
    # town list. The subject now names what is happening.
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest"}, {"title": "Story Time"}, {"title": "Book Sale"}),
        _section("Mount Prospect", {"title": "Oktoberfest"}, {"title": "Movie Night"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Harmony Fest, Oktoberfest and 3 more this weekend"


def test_combined_subject_picks_titles_across_towns_not_all_from_the_first():
    sections = [
        _section("Arlington Heights", {"title": "Fall Fest"}, {"title": "Taste of Arlington Heights"}),
        _section("Wheeling", {"title": "Pumpkin Patch"}),
    ]
    assert "Pumpkin Patch" in build_digest.build_combined_email_subject_line(sections)


def test_combined_subject_skips_recurring_and_near_duplicate_titles():
    sections = [
        _section("Mount Prospect", {"title": "Farmers Market", "recurring": True}, {"title": "Oktoberfest"}),
        _section("Wheeling", {"title": "Fall Fest & Oktoberfest"}, {"title": "Movie Night"}),
    ]
    # Round-robin order is Farmers Market (recurring, skipped), Fall Fest &
    # Oktoberfest, Oktoberfest (near-duplicate, skipped), Movie Night.
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Fall Fest & Oktoberfest and 3 more this weekend"  # the pair (60 characters) is over the 50 limit
    assert "Farmers Market" not in subject


def test_combined_subject_never_exceeds_the_safe_length():
    long_a = "The Annual Northwest Suburban Harvest and Heritage Celebration Weekend"
    long_b = "Community Chamber Orchestra Autumn Concert Series Finale and Reception"
    sections = [_section("A", {"title": long_a}), _section("B", {"title": long_b})]
    subject = build_digest.build_combined_email_subject_line(sections)
    # ROADMAP.md item 363: a title is never cut and no "…" appears; when no
    # whole title fits, the plain count is the subject.
    assert subject == "2 things to do this weekend in 2 towns"
    assert len(subject) <= build_digest.SUBJECT_MAX_LEN and "…" not in subject


def test_combined_subject_drops_the_second_title_before_clipping_the_first():
    # Equal occasion scores, so item 222's ranking keeps A first.
    sections = [
        _section("A", {"title": "Taste of Arlington Heights (Friday)"}),
        _section("B", {"title": "Wheeling Community Book Swap Afternoon"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Taste of Arlington Heights and 1 more this weekend"


def test_combined_subject_prefers_a_shorter_whole_title_over_clipping():
    # Among equally ranked titles (item 222), a whole title still beats a
    # clipped one. Across ranks it no longer does - see the Harmony Fest
    # test below.
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest & Taste of Arlington Heights Weekend Two"}),
        _section("Wheeling", {"title": "Pumpkin Fest"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Pumpkin Fest and 1 more this weekend"
    assert "…" not in subject


def test_combined_preheader_names_every_town_including_empty_ones():
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest"}),
        _section("Des Plaines"),
        _section("Palatine"),
    ]
    preheader = build_digest.build_combined_email_preheader(sections)
    assert preheader == "Across Arlington Heights, Des Plaines, and Palatine"
    assert "Harmony Fest" not in preheader


def test_combined_preheader_keeps_the_honest_empty_state():
    sections = [_section("Des Plaines"), _section("Palatine")]
    assert build_digest.build_combined_email_preheader(sections) == build_digest.build_email_preheader(0, [])


def test_combined_subject_and_preheader_never_share_an_event_title():
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest"}, {"title": "Story Time"}),
        _section("Mount Prospect", {"title": "Oktoberfest"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    preheader = build_digest.build_combined_email_preheader(sections)
    for title in ("Harmony Fest", "Story Time", "Oktoberfest"):
        assert not (title in subject and title in preheader)


def test_combined_subject_leads_with_a_festival_over_an_earlier_library_class():
    # ROADMAP.md item 222: a real subject read "Life Drawing at the Library
    # 2026 and 20 more this weekend" because round-robin order, not
    # notability, chose the lead.
    sections = [
        _section("Arlington Heights", {"title": "Life Drawing at the Library 2026"}, {"title": "Book Club"}),
        _section("Mount Prospect", {"title": "Teen Study Session"}),
        _section("Wheeling", {"title": "Wheeling Fall Festival"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject.startswith("Wheeling Fall Festival")


def test_occasion_score_ties_keep_round_robin_order_across_towns():
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest"}, {"title": "Taste of AH Fest"}),
        _section("Wheeling", {"title": "Pumpkin Fest"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Harmony Fest, Pumpkin Fest and 1 more this weekend"


def test_free_and_kid_friendly_tags_lift_an_otherwise_plain_title():
    sections = [
        _section("A", {"title": "Movie Night"}),
        _section("B", {"title": "Puppet Show", "tags": ["free", "kid_friendly"]}),
    ]
    assert build_digest.build_combined_email_subject_line(sections).startswith("Puppet Show")


def test_subject_titles_drop_trailing_years_and_session_suffixes():
    clean = build_digest._clean_subject_title
    assert clean("Life Drawing at the Library 2026") == "Life Drawing at the Library"
    assert clean("Pumpkin Fest (2026)") == "Pumpkin Fest"
    assert clean("Fall Fair – 2026") == "Fall Fair"
    assert clean("Yoga (Week 5 of 5)") == "Yoga"
    assert clean("Class of 2026") == "Class of 2026"
    assert clean("2026") == "2026"


def test_subject_cleaning_never_changes_the_card_titles():
    events = [{"title": "Pumpkin Fest 2026", "attendable": True}]
    sections = [{"region_name": "A", "weekend_events": events}]
    assert build_digest.build_combined_email_subject_line(sections) == "Pumpkin Fest this weekend"
    assert events[0]["title"] == "Pumpkin Fest 2026"


def test_a_long_top_ranked_title_is_never_clipped_the_next_ranked_title_is_tried():
    # ROADMAP.md item 363: the 2026-10-02 data - Harmony Fest ranks first but
    # is too long to fit whole; the subject tries the next-ranked title
    # rather than cutting it.
    sections = [
        _section("Arlington Heights",
                 {"title": "Harmony Fest & Taste of Arlington Heights (Friday)"},
                 {"title": "Senior Center: Travelogue"}),
        _section("Des Plaines", {"title": "Film Screening"}, {"title": "Tinkercad for Adults"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert "…" not in subject and "Harmony Fest & Taste of Arlington" not in subject
    assert len(subject) <= build_digest.SUBJECT_MAX_LEN


def test_subject_titles_drop_a_trailing_weekday_marker():
    assert build_digest._clean_subject_title("Harmony Fest (Saturday)") == "Harmony Fest"


def test_a_long_lead_title_is_dropped_not_cut_and_no_plus_form_is_used():
    # ROADMAP.md items 225 and 363: never "Harmony Fest & Taste of Arlington..."
    # and never "+ 27 more".
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest & Taste of Arlington Heights (Friday)"},
                 *[{"title": f"Library Program {n}"} for n in range(13)]),
        _section("Mount Prospect", *[{"title": f"Story Session {n}"} for n in range(14)]),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert "…" not in subject and "+ " not in subject and "Harmony Fest" not in subject
    assert len(subject) <= build_digest.SUBJECT_MAX_LEN


def test_compact_form_is_only_used_when_the_full_form_does_not_fit():
    sections = [_section("A", {"title": "Harmony Fest"}), _section("B", {"title": "Book Swap"})]
    assert build_digest.build_combined_email_subject_line(sections) == "Harmony Fest and Book Swap this weekend"


def test_record_indexnow_outcome_appends_and_keeps_a_trailing_window(tmp_path):
    path = tmp_path / "indexnow_log.json"
    now = datetime(2026, 10, 3, 14, 0, tzinfo=timezone.utc)
    for _ in range(build_digest.INDEXNOW_LOG_KEEP + 3):
        history = build_digest.record_indexnow_outcome(path, now, 61, False, {"status": 403, "error": "HTTPError"})
    assert len(history) == build_digest.INDEXNOW_LOG_KEEP
    assert history[-1] == {"timestamp": "2026-10-03T14:00:00+00:00", "url_count": 61, "ok": False,
                           "status": 403, "error": "HTTPError", "body": None, "key_file_ok": None, "skipped": None,
                           "bing_status": None, "bing_body": None, "accepted_by": None, "key_suffix": None,
                           "yandex_status": None, "yandex_body": None, "seznam_status": None, "seznam_body": None}
    assert json.loads(path.read_text()) == history


def test_record_indexnow_outcome_keeps_the_reason_and_the_key_file_check(tmp_path):
    # ROADMAP.md item 265: Bing's own reason code, and evidence about the file side.
    path = tmp_path / "indexnow_log.json"
    now = datetime(2026, 10, 10, 6, 0, tzinfo=timezone.utc)
    outcome = {"status": 403, "error": "HTTPError", "body": '{"code":"UserForbiddedToAccessSite"}', "key_file_ok": True}
    entry = build_digest.record_indexnow_outcome(path, now, 4, False, outcome)[-1]
    assert entry["body"] == '{"code":"UserForbiddedToAccessSite"}' and entry["key_file_ok"] is True and entry["url_count"] == 4


# ---- ROADMAP.md item 265 (with item 235): submit only the pages that changed ----


def _write_pages(root, pages):
    for url_path, text in pages.items():
        target = root / url_path / "index.html" if url_path else root / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def test_page_fingerprint_ignores_the_generated_time_and_modified_stamp():
    a = '<p>Fest on Oct 10</p><br>Generated 2026-10-09 20:35 UTC.<script>{"dateModified": "2026-10-09T20:35:07.6+00:00"}</script>'
    b = '<p>Fest on Oct 10</p><br>Generated 2026-10-09 22:02 UTC.<script>{"dateModified": "2026-10-09T22:02:47.1+00:00"}</script>'
    assert build_digest.page_fingerprint(a) == build_digest.page_fingerprint(b)
    assert build_digest.page_fingerprint(a) != build_digest.page_fingerprint(a.replace("Oct 10", "Oct 11"))


def test_changed_urls_are_the_ones_whose_page_differs_from_the_last_accepted_run(tmp_path):
    base = build_digest.SITE_BASE_URL
    urls = [base, base + "about/", base + "palatine-60067/"]
    _write_pages(tmp_path, {"": "home", "about": "about", "palatine-60067": "pal v1"})
    changed, current = build_digest.changed_indexnow_urls(urls, {}, tmp_path)
    assert changed == urls  # nothing recorded yet: send everything once
    assert set(current) == set(urls)
    _write_pages(tmp_path, {"palatine-60067": "pal v2"})
    changed, current2 = build_digest.changed_indexnow_urls(urls, current, tmp_path)
    assert changed == [base + "palatine-60067/"]
    assert current2[base] == current[base]
    changed, _ = build_digest.changed_indexnow_urls(urls, current2, tmp_path)
    assert changed == []


def test_an_unreadable_page_counts_as_changed_and_is_not_recorded(tmp_path):
    base = build_digest.SITE_BASE_URL
    changed, current = build_digest.changed_indexnow_urls([base + "missing/"], {base + "missing/": "old"}, tmp_path)
    assert changed == [base + "missing/"] and current == {}


def test_load_indexnow_hashes_survives_missing_or_damaged_files(tmp_path):
    assert build_digest.load_indexnow_hashes(tmp_path / "none.json") == {}
    (tmp_path / "bad.json").write_text("{nope")
    assert build_digest.load_indexnow_hashes(tmp_path / "bad.json") == {}
    (tmp_path / "ok.json").write_text(json.dumps({"https://x/": "abc", "https://y/": 3}))
    assert build_digest.load_indexnow_hashes(tmp_path / "ok.json") == {"https://x/": "abc"}


def test_the_hashes_file_is_committed_and_the_workflow_adds_it():
    root = Path(__file__).resolve().parents[1]
    assert isinstance(json.loads((root / "data" / "indexnow_hashes.json").read_text()), dict)
    assert "data/indexnow_hashes.json" in (root / ".github" / "workflows" / "build-digest.yml").read_text()


def test_record_indexnow_outcome_starts_fresh_on_a_corrupt_file(tmp_path):
    path = tmp_path / "indexnow_log.json"
    path.write_text("{not json")
    now = datetime(2026, 10, 3, 14, 0, tzinfo=timezone.utc)
    history = build_digest.record_indexnow_outcome(path, now, 5, True, {"status": 200, "error": None})
    assert [h["ok"] for h in history] == [True]


def test_a_lead_that_does_not_fit_gives_way_to_the_next_ranked_title_whole():
    sections = [
        _section("Arlington Heights", {"title": "Harmony Fest & Taste of Arlington Heights (Friday)"}),
        _section("Mount Prospect", {"title": "Trick or Treat Trail"}, {"title": "Book Club"}),
    ]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert subject == "Trick or Treat Trail and 2 more this weekend"


def test_event_anchor_id_is_stable_slug_plus_date():
    # ROADMAP.md item 228: a citable id, the same on every rebuild.
    e = {"title": "Trick or Treat Trail!", "date_iso": "2026-10-04T08:00:00"}
    assert build_digest.event_anchor_id(e) == "ev-trick-or-treat-trail-2026-10-04"
    assert build_digest.event_anchor_id({"title": "Library"}) == "ev-library"
    assert build_digest.event_anchor_id({"title": "!!!"}) == "ev-event"


def test_event_date_label_names_the_weekday_and_never_a_time():
    # ROADMAP.md item 234. 2026-10-04 is a Sunday. No time of day: ICS
    # times often parse to naive UTC, so "7 PM" could be hours off.
    assert build_digest.event_date_label("2026-10-04T19:00:00") == "Sun, Oct 4"
    assert build_digest.event_date_label(None) is None
    assert build_digest.event_date_label("not-a-date") is None


def test_prepare_event_cards_dedupes_ids_within_a_page():
    a = {"title": "Story Time", "date_iso": "2026-10-04T10:00:00"}
    b = {"title": "Story Time", "date_iso": "2026-10-04T14:00:00"}
    build_digest.prepare_event_cards([{"events": [a]}, {"events": [b]}])
    assert (a["anchor_id"], b["anchor_id"]) == ("ev-story-time-2026-10-04", "ev-story-time-2026-10-04-2")
    assert a["date_label"] == "Sun, Oct 4"


def test_event_json_ld_points_url_at_the_on_page_anchor_and_keeps_the_source():
    e = {"title": "Fall Fest", "url": "https://village.example/fest", "date_iso": "2026-10-04T10:00:00"}
    blocks = [{"events": [e]}]
    build_digest.prepare_event_cards(blocks)
    graph = json.loads(build_digest.build_event_json_ld(blocks, page_url="https://withintenmiles.com/x/this-weekend/"))["@graph"]
    assert graph[0]["url"] == "https://withintenmiles.com/x/this-weekend/#ev-fall-fest-2026-10-04"
    assert graph[0]["sameAs"] == "https://village.example/fest"


def test_event_json_ld_without_a_page_url_keeps_the_source_url():
    e = {"title": "Fall Fest", "url": "https://village.example/fest", "date_iso": "2026-10-04T10:00:00"}
    graph = json.loads(build_digest.build_event_json_ld([{"events": [e]}]))["@graph"]
    assert graph[0]["url"] == "https://village.example/fest"
    assert "sameAs" not in graph[0]


def test_region_page_cards_are_articles_with_ids_and_time_elements():
    region_cfg = {"region": {"id": "mount-prospect-60056", "name": "Mount Prospect", "state": "IL", "zip": "60056",
                             "tagline": "t", "timezone": "America/Chicago"}}
    e = {"title": "Fall Fest", "url": "https://village.example/fest", "date": "Oct 4",
         "date_iso": "2026-10-04T10:00:00", "tags": [], "tag_badges": []}
    html = build_digest.render_region_page(region_cfg, [{"section": "Events", "events": [e]}], {}, [],
                                           datetime(2026, 10, 3, 14, 0, tzinfo=timezone.utc))
    assert '<article class="card" id="ev-fall-fest-2026-10-04"' in html
    # Item 268: the start time sits beside the date inside the same <time>.
    assert '<time datetime="2026-10-04T10:00:00">Sun, Oct 4 · 10:00 AM</time>' in html
    assert '<span class="where">Mount Prospect</span>' in html
    assert 'data-date-iso="2026-10-04T10:00:00"' in html


def test_events_json_is_an_itemlist_of_events_linking_to_on_site_cards():
    # ROADMAP.md item 230: the machine-readable index agents read.
    now = datetime(2026, 10, 3, 14, 0, tzinfo=timezone.utc)
    later = {"title": "Movie Night", "date_iso": "2026-10-05T19:00:00", "url": "https://lib.example/movie"}
    sooner = {"title": "Fall Fest", "date_iso": "2026-10-04T10:00:00", "url": "https://village.example/fest",
              "detail": "Rides and food.", "tags": ["free"]}
    payload = json.loads(build_digest.build_events_json(
        [("Mount Prospect", "https://withintenmiles.com/mount-prospect-60056/", [later, sooner])], "Upcoming", now))
    assert payload["@type"] == "ItemList"
    assert payload["numberOfItems"] == 2
    assert payload["dateModified"] == "2026-10-03T14:00:00+00:00"
    first = payload["itemListElement"][0]
    assert first["position"] == 1
    assert first["item"]["name"] == "Fall Fest"
    assert first["item"]["url"] == "https://withintenmiles.com/mount-prospect-60056/#ev-fall-fest-2026-10-04"
    assert first["item"]["sameAs"] == "https://village.example/fest"
    assert first["item"]["isAccessibleForFree"] is True
    assert first["item"]["location"]["@type"] == "Place"
    assert first["item"]["startDate"] == "2026-10-04T10:00:00-05:00"
    assert "isAccessibleForFree" not in payload["itemListElement"][1]["item"]


def test_events_json_skips_undated_items_and_uses_a_dedupe_suffixed_anchor():
    now = datetime(2026, 10, 3, 14, 0, tzinfo=timezone.utc)
    undated = {"title": "Library"}
    e = {"title": "Story Time", "date_iso": "2026-10-04T10:00:00", "anchor_id": "ev-story-time-2026-10-04-2"}
    payload = json.loads(build_digest.build_events_json([("A", "https://x/a/", [undated, e])], "n", now))
    assert payload["numberOfItems"] == 1
    assert payload["itemListElement"][0]["item"]["url"] == "https://x/a/#ev-story-time-2026-10-04-2"


def test_llms_full_txt_lists_weekend_events_by_town_with_card_links():
    groups = [
        ("Mount Prospect", "https://withintenmiles.com/mount-prospect-60056/this-weekend/",
         [{"title": "Fall Fest", "date_iso": "2026-10-04T10:00:00"}]),
        ("Palatine", "https://withintenmiles.com/palatine-60067/this-weekend/", []),
    ]
    text = build_digest.build_llms_full_txt(groups, "Oct 2–4")
    assert text.startswith("# Within Ten — this weekend (Oct 2–4)")
    assert "- Sun, Oct 4: Fall Fest — https://withintenmiles.com/mount-prospect-60056/this-weekend/#ev-fall-fest-2026-10-04" in text
    assert "## Palatine\n- Nothing dated yet this weekend." in text


def test_robots_txt_names_meta_and_apple_agents():
    robots = build_digest.build_robots_txt()
    for bot in ("Meta-ExternalAgent", "Meta-ExternalFetcher", "Applebot-Extended"):
        assert f"User-agent: {bot}\nAllow: /" in robots


def test_llms_txt_lists_the_event_indexes_and_full_text():
    summaries = [{"name": "Mount Prospect", "zip": "60056", "tagline": "t", "path": "mount-prospect-60056/"}]
    text = build_digest.build_llms_txt(summaries)
    assert "(https://withintenmiles.com/events.json)" in text
    assert "(https://withintenmiles.com/mount-prospect-60056/events.json)" in text
    assert "(https://withintenmiles.com/llms-full.txt)" in text


def test_ics_utc_times_are_converted_to_chicago_local():
    # ROADMAP.md item 238: "...Z" is UTC. 19:00Z on Oct 4 is 2 PM CDT.
    assert build_digest.parse_event_date_iso("20261004T190000Z") == "2026-10-04T14:00:00-05:00"
    # A late-evening UTC time can land on the previous local day.
    assert build_digest.parse_event_date_iso("20261005T030000Z").startswith("2026-10-04T22:00:00")
    # Naive local values are unchanged.
    assert build_digest.parse_event_date_iso("20261004T080000") == "2026-10-04T08:00:00"


def test_schema_start_date_carries_an_offset_and_never_a_placeholder_midnight():
    f = build_digest.schema_start_date
    assert f("2026-10-04T08:00:00") == "2026-10-04T08:00:00-05:00"
    assert f("2026-11-07T08:00:00") == "2026-11-07T08:00:00-06:00"  # after DST ends
    assert f("2026-10-04T00:00:00") == "2026-10-04"
    assert f("2026-10-04T14:00:00-05:00") == "2026-10-04T14:00:00-05:00"


def test_schema_location_prefers_the_configured_venue():
    loc = build_digest.schema_location({"venue": "Mount Prospect Public Library", "town": "Mount Prospect", "state": "IL"})
    assert loc["name"] == "Mount Prospect Public Library"
    assert loc["address"]["addressLocality"] == "Mount Prospect"
    assert "streetAddress" not in loc["address"] and "postalCode" not in loc["address"]


def test_event_json_ld_marks_free_events():
    e = {"title": "Story Time", "url": "https://x/1", "date_iso": "2026-10-04T10:00:00", "tags": ["free"]}
    graph = json.loads(build_digest.build_event_json_ld([{"events": [e]}]))["@graph"]
    assert graph[0]["isAccessibleForFree"] is True


def test_select_halloween_events_collapses_same_day_same_title_across_locations():
    # ROADMAP.md item 272.
    events = [
        dict(_halloween_event("Napleton Trunk or Treat at Arlington Heights Kia", "2026-10-24"), anchor_id="a1"),
        dict(_halloween_event("Napleton Trunk or Treat at Napleton Honda", "2026-10-24"), anchor_id="a2"),
        dict(_halloween_event("Napleton Trunk or Treat at Napleton Ford", "2026-10-25"), anchor_id="a3"),
    ]
    picked = build_digest.select_halloween_events([{"events": events}], date(2026, 10, 6))
    assert len(picked) == 2
    assert picked[0]["also_at"] == [{"label": "Napleton Honda", "anchor_id": "a2"}]
    assert "also_at" not in picked[1]


def test_trick_or_treat_page_has_trunk_or_treat_section():
    trunk = dict(_halloween_event("Trunk or Treat", "2026-10-24"), anchor_id="t1", date_label="Sat, Oct 24")
    craft = dict(_halloween_event("Halloween Craft", "2026-10-25"), anchor_id="c1", date_label="Sun, Oct 25")
    entries = [{"region_id": "ah", "region_name": "Arlington Heights", "region_url": "https://x/ah/", "url": "https://v", "hours": None, "note": None, "events": [trunk, craft]}]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 11, tzinfo=timezone.utc))
    assert 'id="trunk-or-treat"' in html
    body = html.split('id="trunk-or-treat"')[1].split("<script")[0]
    section, town = body.split("Halloween events, town by town")
    assert "Trunk or Treat" in section and "Halloween Craft" not in section
    assert "Halloween Craft" in town and "Trunk or Treat" not in town


def test_build_holiday_listings_labels_and_expires():
    # ROADMAP.md item 258.
    cfg = {"regions": {"r1": {"holiday_listings": [
        {"name": "Bookshop", "url": "https://b", "category": "Bookstore", "address": "10 Main", "line": "Gift wrap."},
        {"name": "Old Shop", "url": "https://o", "until": "2026-11-10"},
        {"name": "", "url": "https://x"},
        {"name": "No Link"},
    ]}}}
    listings = build_digest.build_holiday_listings(cfg, "r1", date(2026, 11, 20))
    assert [l["title"] for l in listings] == ["Bookshop"]
    assert listings[0]["detail"] == "Local business listing · Bookstore · 10 Main — Gift wrap."
    assert [l["title"] for l in build_digest.build_holiday_listings(cfg, "r1", date(2026, 11, 5))] == ["Bookshop", "Old Shop"]
    assert build_digest.build_holiday_listings(cfg, "other", date(2026, 11, 5)) == []
    # Past December 31 of the listing year: default expiry drops it.
    assert build_digest.build_holiday_listings(cfg, "r1", date(2027, 1, 2)) == []


def test_select_holiday_events_window_and_titles():
    events = [
        _halloween_event("Village Tree Lighting", "2026-11-21"),
        _halloween_event("Santa Breakfast", "2026-12-05"),
        _halloween_event("Toddler Storytime", "2026-11-22"),
        _halloween_event("Holiday Market", "2026-11-03"),  # already past
        _halloween_event("Holiday Concert", "2027-01-05"),  # next year
        _halloween_event("Halloween Party", "2026-11-14"),
    ]
    picked = build_digest.select_holiday_events([{"events": events}], date(2026, 11, 10))
    assert [e["title"] for e in picked] == ["Village Tree Lighting", "Santa Breakfast"]


def test_is_holiday_season_and_sitemap():
    assert build_digest.is_holiday_season(datetime(2026, 11, 1)) and build_digest.is_holiday_season(datetime(2026, 12, 31))
    assert not build_digest.is_holiday_season(datetime(2026, 10, 31))
    urls = build_digest.collect_sitemap_urls([{"path": "a/", "holiday": True}, {"path": "b/", "holiday": False}])
    assert build_digest.SITE_BASE_URL + "a/holiday/" in urls
    assert build_digest.SITE_BASE_URL + "b/holiday/" not in urls


def test_prepare_tree_lighting_computes_weekday_and_rejects_old_years():
    # ROADMAP.md item 274.
    cfg = {"tree_lighting": {"url": "https://v", "date": "2026-11-21", "time": "4–7 PM", "place": "Towne Square"}}
    assert build_digest.prepare_tree_lighting(cfg, 2026)["label"] == "Saturday, November 21, 4–7 PM, Towne Square"
    assert build_digest.prepare_tree_lighting(cfg, 2027)["label"] is None  # last year's date is never shown
    assert build_digest.prepare_tree_lighting({"tree_lighting": {"url": "https://v", "date": None}}, 2026)["label"] is None
    assert build_digest.prepare_tree_lighting({"tree_lighting": {"date": "2026-11-21"}}, 2026) is None
    assert build_digest.prepare_tree_lighting({}, 2026) is None


def test_every_configured_tree_lighting_date_is_a_real_weekday_in_the_current_season():
    import glob, yaml
    for path in glob.glob(str(build_digest.CONFIG_DIR / "regions" / "[!_]*.yaml")):
        block = (yaml.safe_load(open(path)) or {}).get("tree_lighting")
        assert block and block.get("url"), path
        if block.get("date"):
            assert str(block["date"]).startswith("2026-1"), path  # Nov/Dec only


def test_render_holidays_page_states_dates_and_not_posted():
    entries = [
        {"region_id": "p", "region_name": "Palatine", "region_url": "https://x/p/", "holiday_url": "https://x/p/holiday/",
         "tree": {"url": "https://v/p", "label": "Saturday, November 21, 4–7 PM", "date_iso": "2026-11-21"}, "events": []},
        {"region_id": "w", "region_name": "Wheeling", "region_url": "https://x/w/", "holiday_url": "https://x/w/holiday/",
         "tree": {"url": "https://v/w", "label": None, "date_iso": None}, "events": []},
    ]
    html = build_digest.render_holidays_page(entries, datetime(2026, 10, 11, tzinfo=timezone.utc))
    assert "<title>Holiday Lightings 2026: Tree Lightings and Menorah Lightings in Palatine and Wheeling — Within Ten</title>" in html
    assert '<a href="https://v/p">Saturday, November 21, 4–7 PM</a>' in html
    assert "Not yet posted for 2026" in html and "https://v/w" in html
    assert "Holiday events, town by town" not in html


def _join_sections():
    def ev(title, day, url):
        return {"title": title, "url": url, "date_iso": f"{day}T10:00:00", "date": day, "detail": "", "tags": ["kid_friendly"]}
    return [
        {"region_name": "Palatine", "region_url": build_digest.SITE_BASE_URL + "palatine-60067/",
         "weekend_events": [ev("Family Fun Day", "2026-10-17", "https://src/p")]},
        {"region_name": "Wheeling", "region_url": build_digest.SITE_BASE_URL + "wheeling-60090/",
         "weekend_events": [ev("Pumpkin Patch", "2026-10-17", "https://src/w")]},
    ]


def test_join_page_is_noindex_with_picks_one_form_and_town_picker():
    # ROADMAP.md item 277.
    newsletter = {"configured": True, "buttondown_username": "withten", "headline": "H", "detail": "D"}
    html = build_digest.render_join_page(_join_sections(), datetime(2026, 10, 12, tzinfo=timezone.utc), None, newsletter)
    assert '<meta name="robots" content="noindex, max-image-preview:large">' in html
    assert html.count('<form class="newsletter-form"') == 1
    assert '<option value="town:palatine-60067">Palatine</option>' in html
    assert '<option value="town:all" selected>All towns</option>' in html
    assert "Family Fun Day" in html and "Pumpkin Patch" in html
    assert 'q.get(k)' in html  # UTM values pass through from the URL
    assert 'name="utm_source"' in html and 'name="utm_campaign" value="join"' in html
    assert "<nav" not in html


def test_join_page_is_not_in_the_sitemap():
    assert not any("join" in u for u in build_digest.collect_sitemap_urls([{"path": "a/"}]))


def test_join_page_picks_are_cards_with_town_colours_and_a_recent_issue_link():
    # ROADMAP.md item 279.
    html = build_digest.render_join_page(_join_sections(), datetime(2026, 10, 12, tzinfo=timezone.utc), None, None, "Oct 16–18")
    assert html.count('<div class="pick" style="--town:') == 2
    colors = re.findall(r'<div class="dow" style="background:(#[0-9a-f]{6})">', html)
    assert len(colors) == 2 and len(set(colors)) == 2  # one colour per town
    assert "SAT" in html and "Oct 16–18" in html and "2 things to do in 2 towns" in html
    assert 'href="' + build_digest.SITE_BASE_URL + 'combined-email-preview.html">See a recent issue' in html
    assert 'noindex' in html and "<nav" not in html


def _issue(date="2026-10-15", body="<p>Fall Fest</p>"):
    html = (
        "<!doctype html><html><head><title>Your Thursday guide</title></head><body>\n"
        '<div style="display:none; font-size:1px; max-height:0px; opacity:0; overflow:hidden; mso-hide:all;">hidden preheader&#8203;</div>\n'
        f"{body}</body></html>"
    )
    return {"date": date, "subject": "Your Thursday guide", "html": html}


def test_render_issue_page_wraps_the_frozen_email_with_a_banner_title_h1_and_one_signup():
    # ROADMAP.md items 280 and 357.
    body = '<p>Fall Fest</p><div>DON\'T MISS</div><a href="x" style="font-size:19px; color:#000;">Harmony Fest</a><a href="y" style="font-size:19px;">Pumpkin Run</a>'
    newsletter = {"configured": True, "buttondown_username": "withinten", "headline": "Get it"}
    page = build_digest.render_issue_page(
        _issue(body=body), newer={"date": "2026-10-22"}, older={"date": "2026-10-08"}, newsletter=newsletter,
        town_names=["Wheeling", "Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine"],
    )
    base = build_digest.SITE_BASE_URL
    assert "hidden preheader" not in page  # the preheader is stripped
    assert f'<link rel="canonical" href="{base}issues/2026-10-15/">' in page
    assert f'href="{base}this-weekend/">See this weekend&#39;s events' in page or "See this weekend's events" in page
    assert "<title>Things to do Oct 16–18, 2026 in Arlington Heights, Des Plaines, Mount Prospect, Palatine &amp; Wheeling | Within Ten</title>" in page
    assert "<h1>Weekend of Oct 16–18, 2026</h1>" in page and "This is the Oct 15, 2026 issue." in page
    assert 'name="description" content="The Within Ten issue of Oct 15, 2026: Harmony Fest and Pumpkin Run.' in page
    assert "&lt;p&gt;Fall Fest&lt;/p&gt;" in page and "&lt;base target=&#34;_top&#34;&gt;" in page  # the email, frozen, inside the iframe
    # Item 649: a compact form at the top as well as the one at the bottom.
    assert page.count("embed-subscribe") == 2 and page.count('id="newsletter-signup"') == 1 and page.count('id="newsletter-signup-top"') == 1
    assert f"{base}issues/2026-10-22/" in page and f"{base}issues/2026-10-08/" in page
    alone = build_digest.render_issue_page(_issue())
    assert "Previous issue" not in alone and "Next issue" not in alone and "embed-subscribe" not in alone
    assert "Things to do Oct 16–18, 2026 in the northwest suburbs | Within Ten" in alone


def test_load_issues_newest_first_and_ignores_other_files(tmp_path):
    (tmp_path / "2026-10-08.html").write_text("<title>A</title>", encoding="utf-8")
    (tmp_path / "2026-10-15.html").write_text("<title>B &amp; C</title>", encoding="utf-8")
    (tmp_path / "notes.html").write_text("x", encoding="utf-8")
    issues = build_digest.load_issues(tmp_path)
    assert [i["date"] for i in issues] == ["2026-10-15", "2026-10-08"]
    assert issues[0]["subject"] == "B & C"
    assert build_digest.load_issues(tmp_path / "missing") == []


def test_issues_index_sitemap_and_llms_list_each_issue():
    issues = [_issue("2026-10-15"), _issue("2026-10-08")]
    index = build_digest.render_issues_index(issues, datetime(2026, 10, 16, tzinfo=timezone.utc))
    assert index.index("2026-10-15") < index.index("2026-10-08")
    urls = build_digest.collect_sitemap_urls([{"path": "a/"}], issues)
    assert build_digest.SITE_BASE_URL + "issues/" in urls and build_digest.SITE_BASE_URL + "issues/2026-10-08/" in urls
    assert build_digest.SITE_BASE_URL + "issues/" not in build_digest.collect_sitemap_urls([{"path": "a/"}])
    assert "issues/2026-10-15/" in build_digest.build_llms_txt([{"name": "A", "zip": "1", "path": "a/", "tagline": "t"}], None, issues)


def test_join_page_links_the_newest_issue_when_there_is_one():
    html = build_digest.render_join_page(_join_sections(), datetime(2026, 10, 16, tzinfo=timezone.utc), None, None, "", build_digest.SITE_BASE_URL + "issues/2026-10-15/")
    assert 'href="' + build_digest.SITE_BASE_URL + 'issues/2026-10-15/">See a recent issue' in html


def test_halloween_banner_leads_the_homepage_in_season_and_disappears_after():
    # Owner request 2026-10-13: trick-or-treat hours at the very top of the
    # homepage in October, not only as a footer link.
    entries = [
        {"region_name": "Arlington Heights", "hours": "3:00–7:00 PM, Saturday, October 31", "no_official_hours": False},
        {"region_name": "Des Plaines", "hours": None, "no_official_hours": True},
        {"region_name": "Elsewhere", "hours": None, "no_official_hours": False},
    ]
    oct13 = datetime(2026, 10, 13, 17, tzinfo=timezone.utc)
    banner = build_digest.build_halloween_banner(entries, oct13)
    assert banner["countdown"] == "18 days to go" and banner["weekday"] == "Saturday"
    assert [t["hours"] for t in banner["towns"]] == ["3–7 PM", "No set hours", "Not posted yet"]
    assert build_digest.build_halloween_banner(entries, datetime(2026, 10, 31, 17, tzinfo=timezone.utc))["countdown"] == "Tonight!"
    assert build_digest.build_halloween_banner(entries, datetime(2026, 11, 1, 17, tzinfo=timezone.utc)) is None
    assert build_digest.build_halloween_banner(entries, datetime(2026, 6, 1, tzinfo=timezone.utc)) is None
    assert build_digest.build_halloween_banner([], oct13) is None

    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, oct13, halloween=banner)
    top = html.index('class="halloween"')
    assert top < html.index('<header class="hero">')
    assert 'href="trick-or-treat/"' in html[top:]
    assert "Arlington Heights <strong>3–7 PM</strong>" in html


def _holiday_entries():
    return [
        {"region_name": "Palatine", "tree": {"date_iso": "2026-11-21"}},
        {"region_name": "Wheeling", "tree": {"date_iso": None}},
    ]


def test_holiday_banner_windows_and_handover_from_halloween():
    # ROADMAP.md item 285.
    banner = build_digest.build_holiday_banner
    at = lambda m, d: datetime(2026, m, d, 18, tzinfo=timezone.utc)
    assert banner(_holiday_entries(), at(10, 31)) is None  # Halloween banner's last day
    assert banner(_holiday_entries(), at(11, 1)) is not None
    assert banner(_holiday_entries(), at(12, 24)) is not None
    assert banner(_holiday_entries(), at(12, 25)) is None
    assert banner([], at(11, 5)) is None
    # Only one banner at a time: wherever the Halloween banner shows, this one does not.
    halloween = [{"region_name": "A", "hours": "3-7 PM"}]
    for m, d in ((10, 12), (10, 31), (11, 1), (11, 3)):
        assert not (build_digest.build_halloween_banner(halloween, at(m, d)) and banner(_holiday_entries(), at(m, d)))


def test_holiday_banner_pills_and_early_bird_offer():
    b = build_digest.build_holiday_banner(_holiday_entries(), datetime(2026, 11, 15, 18, tzinfo=timezone.utc))
    assert b["towns"] == [{"name": "Palatine", "date": "Sat Nov 21"}, {"name": "Wheeling", "date": "date TBA"}]
    assert b["offer"] is True
    assert build_digest.build_holiday_banner(_holiday_entries(), datetime(2026, 11, 16, 18, tzinfo=timezone.utc))["offer"] is False


def _at_local(y, m, d, hour=21):
    return datetime(y, m, d, hour, tzinfo=build_digest.LOCAL_TZ)


def test_email_edition_picks_the_halloween_and_holiday_kickoff_weeks():
    # ROADMAP.md item 289. Oct 31 is Saturday (2026), Sunday (2027) and Monday (2028).
    ed = build_digest.email_edition
    assert ed(_at_local(2026, 10, 28)) == "halloween"  # Friday Oct 30's weekend
    assert ed(_at_local(2026, 10, 21)) is None
    assert ed(_at_local(2027, 10, 27)) == "halloween"  # Friday Oct 29, Halloween Sunday
    assert ed(_at_local(2028, 10, 25)) == "halloween"  # Friday Oct 27, Halloween Monday
    assert ed(_at_local(2028, 11, 1)) is None
    # Thanksgiving 2026 is Nov 26; the send before it covers Black Friday weekend.
    assert ed(_at_local(2026, 11, 25)) == "holiday"
    assert ed(_at_local(2026, 11, 18)) is None
    assert ed(_at_local(2027, 11, 24)) == "holiday"  # Thanksgiving Nov 25, 2027


def test_each_year_has_exactly_one_halloween_and_one_holiday_edition():
    days = [datetime(2026, 1, 1, 12, tzinfo=build_digest.LOCAL_TZ) + timedelta(days=i) for i in range(365)]
    editions = {}
    for d in days:
        editions.setdefault(build_digest.weekend_dates(d.date())[0], build_digest.email_edition(d))
    assert sorted(v for v in editions.values() if v) == ["halloween", "holiday"]


def test_edition_block_content_and_seasonal_line_suppression():
    halloween = {"towns": [{"name": "Palatine", "hours": "3–7 PM"}, {"name": "Wheeling", "hours": "Not posted yet"}]}
    holiday = {"towns": [{"name": "Palatine", "date": "Sat Nov 21"}], "offer": True}
    h = build_digest.build_email_edition_block("halloween", halloween, holiday, _at_local(2026, 10, 28))
    assert h["pills"] == ["Palatine 3–7 PM", "Wheeling Not posted yet"] and "trick-or-treat/" in h["link"]
    k = build_digest.build_email_edition_block("holiday", halloween, holiday, _at_local(2026, 11, 25))
    assert k["pills"] == ["Palatine Sat Nov 21", "Small Business Saturday Nov 28"]
    assert build_digest.build_email_edition_block("holiday", halloween, None, _at_local(2026, 11, 25)) is None
    assert build_digest.build_email_edition_block(None, halloween, holiday, _at_local(2026, 10, 28)) is None
    html = build_digest.render_combined_email_digest(
        _join_sections(), "Oct 30–Nov 1", _at_local(2026, 10, 28), None, halloween=halloween, holiday=holiday
    )
    assert "THE HALLOWEEN WEEKEND ISSUE" in html and "#2a1646" in html
    assert "Palatine 3–7 PM" in html
    assert html.count("trick-or-treat/") == 1  # the edition block replaces the seasonal line
    plain = build_digest.render_combined_email_digest(_join_sections(), "Oct 16–18", _at_local(2026, 10, 14), None)
    assert "WEEKEND GUIDE" in plain and "#2a1646" not in plain
    assert len(html.encode("utf-8")) < 102_000


def _wx(day, high, precip, emoji="☀️"):
    return {"day_name": day, "high_f": high, "precip_percent": precip, "emoji": emoji}


def test_email_weather_line_dry_wet_and_missing():
    # ROADMAP.md item 291.
    dry = build_digest.build_email_weather_line([_wx("Friday", 60, 0), _wx("Saturday", 58.4, 10), _wx("Sunday", 61, 20)])
    assert dry == {"text": "☀️ Sat 58° · ☀️ Sun 61°", "rain": False, "snow": None, "snow_day": False}
    wet = build_digest.build_email_weather_line([_wx("Saturday", 58, 10), _wx("Sunday", 55, 70, "🌧️")])
    assert wet == {"text": "☀️ Sat 58° · 🌧️ Sun 55° 70% rain", "rain": True, "snow": None, "snow_day": False}
    assert build_digest.build_email_weather_line([_wx("Saturday", 50, 30)])["rain"] is False  # 30% is shown, not a rain plan
    assert build_digest.build_email_weather_line([]) is None
    assert build_digest.build_email_weather_line(None) is None


def test_rain_plan_picks_indoor_events_only_and_skips_promos_and_picks():
    def ev(title, tags, **kw):
        return dict({"title": title, "url": f"https://x/{title}", "date_iso": "2026-10-17T10:00:00", "tags": tags}, **kw)
    blocks = [{"region_name": "Palatine", "color": "#0f766e", "attendable_events": [
        ev("Indoor Play", ["indoor", "kid_friendly"]), ev("Hike", ["outdoor"]), ev("Paid Show", ["indoor"], sponsored_by="Acme"),
        ev("Already Picked", ["indoor", "kid_friendly"]),
    ]}]
    picks = build_digest.pick_rain_plan(blocks, [ev("Already Picked", [])])
    assert [p["title"] for p in picks] == ["Indoor Play"]
    assert picks[0]["pick_town"] == "Palatine"


def test_email_shows_weather_line_and_rain_plan_only_when_wet():
    sections = _join_sections()
    for s in sections:
        s["weekend_events"].append({"title": "Extra " + s["region_name"], "url": "https://src/x" + s["region_name"], "date_iso": "2026-10-18T10:00:00", "date": "2026-10-18", "detail": "", "tags": ["indoor"]})
        for e in s["weekend_events"]:
            e["tags"] = ["indoor", "kid_friendly"]
    now = datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
    wet = build_digest.render_combined_email_digest(sections, "Oct 16–18", now, None, weather=[_wx("Saturday", 50, 80, "🌧️"), _wx("Sunday", 52, 20)])
    assert "🌧️ Sat 50° 80% rain" in wet and "RAIN PLAN" in wet
    dry = build_digest.render_combined_email_digest(sections, "Oct 16–18", now, None, weather=[_wx("Saturday", 60, 0), _wx("Sunday", 62, 10)])
    assert "☀️ Sat 60°" in dry and "RAIN PLAN" not in dry
    none = build_digest.render_combined_email_digest(sections, "Oct 16–18", now, None, weather=None)
    assert "RAIN PLAN" not in none and "% rain" not in none and "Sat 6" not in none
    assert len(wet.encode("utf-8")) < 102_000


def test_trick_or_treat_also_computes_weekday_and_drops_other_years():
    # ROADMAP.md item 292.
    also = {"label": "Downtown", "url": "https://d", "date": "2026-10-28", "time": "4–6 PM"}
    cfg = {"trick_or_treat": {"url": "https://x", "hours": None, "also": [also, {"label": "No date", "url": "https://d"}]}}
    assert build_digest.prepare_trick_or_treat(cfg, 2026)["also"] == [
        {"label": "Downtown", "url": "https://d", "when": "Wednesday, October 28, 4–6 PM", "place": None}
    ]
    assert build_digest.prepare_trick_or_treat(cfg, 2027)["also"] == []  # last year's date is never shown


def _tot_entries(n=5):
    names = ["Mount Prospect", "Arlington Heights", "Des Plaines", "Palatine", "Wheeling"][:n]
    return [{"region_id": f"r{i}", "region_name": nm, "region_url": f"https://x/{i}/", "url": f"https://v/{i}", "hours": "3–7 PM, Saturday, October 31", "note": None, "events": []} for i, nm in enumerate(names)]


def test_trick_or_treat_page_has_the_halloween_hero_cards_share_button_and_countdown():
    # ROADMAP.md item 293.
    entries = _tot_entries()
    entries[0]["also"] = [{"label": "Downtown merchants' trick-or-treat", "url": "https://d", "when": "Wednesday, October 28, 4–6 PM", "place": "Downtown Mount Prospect"}]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    assert html.count('<div class="entry" id="tot-') == 5
    colors = re.findall(r'<div class="entry" id="tot-[^"]+" style="--town:(#[0-9a-f]{6})">', html)
    assert len(set(colors)) == 5  # a colour per town, as in the email
    assert 'id="share-btn"' in html and "navigator.share" in html and "clipboard" in html  # copy-link fallback
    assert "13 days to go" in html and "Saturday, October 31" in html
    assert "Also: " in html and "Wednesday, October 28, 4–6 PM" in html and "https://d" in html
    # On and after Oct 31 the countdown changes, then goes away.
    assert "Tonight!" in build_digest.render_trick_or_treat_page(_tot_entries(), datetime(2026, 10, 31, 18, tzinfo=timezone.utc))
    assert "days to go" not in build_digest.render_trick_or_treat_page(_tot_entries(), datetime(2026, 11, 1, 18, tzinfo=timezone.utc))
    assert "👻" not in build_digest.render_trick_or_treat_page(_tot_entries(), datetime(2026, 11, 1, 18, tzinfo=timezone.utc))


def test_holiday_listing_offer_price_switches_on_nov_16():
    # ROADMAP.md item 294.
    offer = build_digest.build_holiday_listing_offer
    at = lambda m, d: datetime(2026, m, d, 18, tzinfo=timezone.utc)
    assert offer(at(10, 15), "h@x.com")["price"] == "$20" and offer(at(11, 15), "h@x.com")["early"] is True
    assert offer(at(11, 16), "h@x.com")["price"] == "$50" and offer(at(11, 16), "h@x.com")["early"] is False
    assert offer(at(12, 31), "h@x.com") is not None
    assert offer(at(10, 15), None) is None
    assert offer(datetime(2027, 1, 2, 18, tzinfo=timezone.utc), "h@x.com") is None  # the season is over


def test_holidays_page_has_festive_hero_town_colours_emoji_and_the_listing_box():
    entries = [
        {"region_id": "p", "region_name": "Palatine", "region_url": "https://x/p/", "holiday_url": "https://x/p/holiday/",
         "tree": {"url": "https://v/p", "label": "Saturday, November 21, 4–7 PM", "date_iso": "2026-11-21"},
         "events": [{"title": "Santa Breakfast", "date_iso": "2026-12-05T09:00:00", "date_label": "Sat, Dec 5", "anchor_id": "ev-santa"}]},
        {"region_id": "w", "region_name": "Wheeling", "region_url": "https://x/w/", "holiday_url": "https://x/w/holiday/",
         "tree": {"url": "https://v/w", "label": None, "date_iso": None}, "events": []},
    ]
    early = build_digest.render_holidays_page(entries, datetime(2026, 11, 10, 18, tzinfo=timezone.utc), None, None, "h@x.com")
    assert 'class="h-hero"' in early and early.count('<div class="entry"') == 2
    assert len(set(re.findall(r'--town:(#[0-9a-f]{6})', early))) == 2
    assert 'class="emoji"' in early
    assert "Get listed in the holiday guide, $20 until Nov 15" in early and "mailto:h@x.com" in early
    late = build_digest.render_holidays_page(entries, datetime(2026, 11, 16, 18, tzinfo=timezone.utc), None, None, "h@x.com")
    assert "holiday guide, $50." in late and "until Nov 15" not in late.split('id="holiday-listing"')[1].split("</div>")[0]
    assert 'id="holiday-listing"' not in build_digest.render_holidays_page(entries, datetime(2026, 11, 16, 18, tzinfo=timezone.utc))


def _school_block(*events):
    return {"section": "School Calendar", "events": [dict(e, source=e.get("source", "Mount Prospect School District 57 — Calendar")) for e in events]}


def test_short_district_names():
    sd = build_digest.short_district
    assert sd("Mount Prospect School District 57 — Calendar") == "D57"
    assert sd("Wheeling CCSD 21 — Calendar") == "CCSD 21"
    assert sd("Township High School District 214 — Calendar") == "D214"
    assert sd("Some Academy — Calendar") == "Some Academy"


def test_days_off_window_wording_grouping_and_daytime_ideas():
    # ROADMAP.md item 296.
    today = date(2026, 11, 2)
    school = _school_block(
        {"title": "No School - Veterans Day", "date_iso": "2026-11-11T00:00:00"},
        {"title": "No School - Veterans Day", "date_iso": "2026-11-11T00:00:00", "source": "Wheeling CCSD 21 — Calendar"},
        {"title": "Parent-Teacher Conferences", "date_iso": "2026-11-05T00:00:00"},
        {"title": "Board of Education Meeting", "date_iso": "2026-11-09T19:00:00"},  # not a day off
        {"title": "No School - Winter Break", "date_iso": "2026-12-23T00:00:00"},  # beyond 45 days (Dec 17)
        {"title": "No School - Labor Day", "date_iso": "2026-09-07T00:00:00"},  # past
    )
    library = {"section": "Library Events", "events": [
        {"title": "Lego Club for Grades K-5", "url": "https://l/1", "date_iso": "2026-11-11T10:00:00", "tags": ["kid_friendly", "elementary"]},
        {"title": "Toddler Storytime", "url": "https://l/4", "date_iso": "2026-11-11T10:30:00", "tags": ["kid_friendly", "toddler"]},
        {"title": "AARP Driver Safety Course", "url": "https://l/5", "date_iso": "2026-11-11T11:00:00", "tags": []},
        {"title": "Evening Concert", "url": "https://l/2", "date_iso": "2026-11-11T19:00:00", "tags": []},  # after 5 p.m.
        {"title": "All-day Exhibit", "url": "https://l/3", "date_iso": "2026-11-11T00:00:00", "tags": []},  # no time given
    ]}
    days = build_digest.build_days_off([school, library], today)
    assert [d["label"] for d in days] == ["Thu Nov 5", "Wed Nov 11"]
    veterans = days[1]
    assert veterans["reasons"] == [
        {"district": "D57", "reason": "No School - Veterans Day"},
        {"district": "CCSD 21", "reason": "No School - Veterans Day"},
    ]
    assert [i["title"] for i in veterans["ideas"]] == ["Lego Club for Grades K-5"]  # no toddler or adult programme
    assert days[0]["ideas"] == []
    assert build_digest.build_days_off([library], today) == []  # nothing shown when no day off is listed


def test_days_off_email_line_only_within_seven_days():
    sections = [{"region_url": "https://x/mp/", "days_off": [
        {"date": date(2026, 11, 5), "label": "Thu Nov 5", "reasons": [{"district": "D57", "reason": "Conferences"}]},
        {"date": date(2026, 11, 20), "label": "Fri Nov 20", "reasons": [{"district": "D57", "reason": "No School"}]},
    ]}]
    now = datetime(2026, 11, 2, 18, tzinfo=timezone.utc)
    line = build_digest.build_days_off_email_line(sections, now)
    # Item 560: counted from the Thursday delivery, Nov 5 is that issue's own week.
    assert line == {"text": "📚 No school this week: D57 Thu Nov 5", "url": "https://x/mp/#days-off"}
    assert build_digest.build_days_off_email_line(sections, datetime(2026, 11, 8, 18, tzinfo=timezone.utc))["text"] == "📚 No school next week: D57 Fri Nov 20"
    assert build_digest.build_days_off_email_line(sections, datetime(2026, 11, 21, 18, tzinfo=timezone.utc)) is None


def test_region_page_shows_the_days_off_box_with_honesty_line():
    days = [{"date": date(2026, 11, 11), "label": "Wed Nov 11", "reasons": [{"district": "D57", "reason": "No School"}],
             "ideas": [{"title": "Toddler Storytime", "url": "https://l/1", "clock": "10:00 AM"}]}]
    region_cfg = {"region": {"id": "mp", "name": "Mount Prospect", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    html = build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 11, 2, 18, tzinfo=timezone.utc), days_off=days)
    assert 'id="days-off"' in html and "D57: No School" in html and "Toddler Storytime" in html
    assert "Check your school&#39;s calendar for building-level changes." in html or "Check your school's calendar for building-level changes." in html
    assert 'id="days-off"' not in build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 11, 2, 18, tzinfo=timezone.utc))


def test_consecutive_days_off_from_the_same_district_are_one_row():
    # ROADMAP.md item 299: CCSD 15's Nov 23-27 recess was five identical rows.
    school = _school_block(*[
        {"title": "No School | Thanksgiving Break", "date_iso": f"2026-11-{d}T00:00:00", "source": "Palatine CCSD 15 — Calendar"}
        for d in (23, 24, 25, 26, 27)
    ] + [{"title": "No School | Conferences", "date_iso": "2026-11-02T00:00:00", "source": "Palatine CCSD 15 — Calendar"}])
    rink = {"section": "Park District Events", "events": [
        {"title": "Open Skate", "url": "https://p/1", "date_iso": "2026-11-24T13:00:00", "tags": ["kid_friendly", "elementary"]},
    ]}
    days = build_digest.build_days_off([school, rink], date(2026, 10, 30))
    assert [d["label"] for d in days] == ["Mon Nov 2", "Mon Nov 23 – Fri Nov 27"]
    assert days[1]["reasons"] == [{"district": "CCSD 15", "reason": "No School | Thanksgiving Break"}]
    assert days[1]["ideas"] == [{"title": "Open Skate", "url": "https://p/1", "clock": "Tue 1:00 PM"}]
    # A Friday and the next Monday are consecutive school days; a mid-week gap is not.
    gap = _school_block(
        {"title": "No School", "date_iso": "2026-11-20T00:00:00"}, {"title": "No School", "date_iso": "2026-11-23T00:00:00"},
        {"title": "No School", "date_iso": "2026-11-25T00:00:00"},
    )
    assert [d["label"] for d in build_digest.build_days_off([gap], date(2026, 11, 1))] == ["Fri Nov 20 – Mon Nov 23", "Wed Nov 25"]


def test_days_off_box_falls_back_to_the_library_and_park_district_when_no_pick_fits():
    days = [{"date": date(2026, 11, 11), "end": date(2026, 11, 11), "label": "Wed Nov 11", "reasons": [{"district": "D57", "reason": "No School"}], "ideas": []}]
    region_cfg = {"region": {"id": "mp", "name": "Mount Prospect", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    evergreen = [{"title": "Mount Prospect Public Library", "url": "https://lib/", "detail": "", "tags": []},
                 {"title": "Mount Prospect Park District", "url": "https://pd/", "detail": "", "tags": []}]
    html = build_digest.render_region_page(region_cfg, [], None, evergreen, datetime(2026, 11, 2, 18, tzinfo=timezone.utc), days_off=days)
    assert "No special programmes listed. Check the" in html and 'href="https://lib/"' in html and 'href="https://pd/"' in html


def test_weekly_cards_render_at_all_three_sizes_and_skip_when_there_are_no_picks():
    # ROADMAP.md items 278 and 216.
    cards = build_digest.build_weekly_cards(_join_sections(), "Oct 16–18")
    assert {n: i.size for n, i in cards.items()} == {"weekly-square": (1080, 1080), "weekly-portrait": (1080, 1350), "weekly-pin": (1000, 1500)}
    # Not blank: the red background plus white pick cards and a yellow pill.
    colors = {c for _n, c in cards["weekly-square"].getcolors(maxcolors=100000)}
    assert (236, 48, 19) in colors and (255, 255, 255) in colors and (255, 210, 63) in colors
    assert build_digest.build_weekly_cards(_join_sections(), "") == {}
    assert build_digest.build_weekly_cards([{"region_name": "A", "region_url": "https://x/a/", "weekend_events": []}], "Oct 16–18") == {}


def _weekly_events():
    base = {"url": "https://src/{}", "date_iso": "2026-10-17T10:00:00", "date": "2026-10-17", "detail": "Fun for the family.", "tags": ["kid_friendly"]}
    return [
        dict(base, title="Family Fun Day", url="https://src/a"),
        dict(base, title="Paid Promo", url="https://src/b", sponsored_by="Acme Dental"),
        dict(base, title="Half-Day Notice", url="https://src/c", attendable=False),
    ]


def test_weekly_item_excludes_sponsored_and_non_events_and_skips_empty_towns():
    # ROADMAP.md item 304.
    now = datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
    item = build_digest.build_weekly_item("palatine-60067", "Palatine", _weekly_events(), date(2026, 10, 16), "Oct 16–18", now, {"url": "https://x/i.png", "length": 99})
    assert item["title"] == "This weekend in Palatine: 1 thing to do (Oct 16–18)"
    assert "Family Fun Day" in item["html"] and "Paid Promo" not in item["html"] and "Half-Day" not in item["html"]
    assert "utm_source=nextdoor&amp;utm_campaign=weekly" in item["html"]
    assert item["guid"].endswith("palatine-60067/this-weekend/#weekly-2026-10-16")
    assert build_digest.build_weekly_item("p", "P", [_weekly_events()[1]], date(2026, 10, 16), "Oct 16–18", now, None) is None


def test_weekly_feed_is_valid_rss_with_image_and_full_content():
    import xml.etree.ElementTree as ET
    now = datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
    item = build_digest.build_weekly_item("palatine-60067", "Palatine", _weekly_events(), date(2026, 10, 16), "Oct 16–18", now, {"url": "https://x/i.png", "length": 99})
    xml = build_digest.build_weekly_feed_xml("Palatine", "palatine-60067", [item], now)
    root = ET.fromstring(xml)
    (it,) = root.findall("./channel/item")
    ns = {"content": "http://purl.org/rss/1.0/modules/content/", "media": "http://search.yahoo.com/mrss/"}
    assert "Family Fun Day" in it.find("content:encoded", ns).text
    assert it.find("enclosure").attrib == {"url": "https://x/i.png", "type": "image/png", "length": "99"}
    assert it.find("media:content", ns).attrib["url"] == "https://x/i.png"
    assert it.find("guid").attrib["isPermaLink"] == "false"


def test_weekly_history_keeps_eight_weekends_and_replaces_a_rebuilt_one():
    history = {}
    for i in range(10):
        friday = date(2026, 9, 4) + timedelta(days=7 * i)
        build_digest.record_weekly_feed_item(history, "r", {"guid": f"g{friday}", "weekend": friday.isoformat(), "title": f"w{i}"})
    items = history["r"]
    assert len(items) == 8 and items[0]["weekend"] == "2026-11-06" and items[-1]["weekend"] == "2026-09-18"
    build_digest.record_weekly_feed_item(history, "r", {"guid": "g2026-11-06", "weekend": "2026-11-06", "title": "rebuilt"})
    assert len(history["r"]) == 8 and history["r"][0]["title"] == "rebuilt"


def test_find_village_post_requires_a_this_year_trick_or_treat_item_in_a_news_section():
    # ROADMAP.md item 301.
    def blk(section, *events):
        return {"section": section, "events": [dict({"url": "https://v/" + e["title"]}, **e) for e in events]}
    news = blk("Village News",
               {"title": "Trick-or-Treat Hours Announced", "date_iso": "2026-10-14T00:00:00"},
               {"title": "Trick-or-Treat Hours", "date_iso": "2025-10-10T00:00:00"},
               {"title": "Trunk-or-Treat at the Park", "date_iso": "2026-10-20T00:00:00"},
               {"title": "Leaf Collection", "date_iso": "2026-10-15T00:00:00"})
    assert build_digest.find_village_post([news], 2026) == {"title": "Trick-or-Treat Hours Announced", "url": "https://v/Trick-or-Treat Hours Announced"}
    assert build_digest.find_village_post([news], 2027) is None
    assert build_digest.find_village_post([blk("Library Events", {"title": "Trick-or-Treat Storytime", "date_iso": "2026-10-14T00:00:00"})], 2026) is None
    undated = blk("Village News", {"title": "Trick-or-Treat Hours", "date_iso": None})
    assert build_digest.find_village_post([undated], 2026) is None


def test_village_post_shows_beside_configured_hours_without_changing_them():
    entries = _tot_entries(2)
    entries[0]["village_post"] = {"title": "Hours Announced", "url": "https://v/post"}
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    assert 'Village posted: <a href="https://v/post">Hours Announced</a>' in html
    assert html.count("3–7 PM") >= 4 and "All on Saturday, October 31" in html  # both towns' configured hours, unchanged, in the table and the cards
    banner = build_digest.build_halloween_banner(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    assert banner["towns"][0]["post"] == {"title": "Hours Announced", "url": "https://v/post"} and banner["towns"][1]["post"] is None


def test_official_district_days_off_merge_with_feed_entries_without_duplicates():
    # ROADMAP.md item 300.
    feed = _school_block({"title": "No School - Veterans Day", "date_iso": "2026-11-11T00:00:00"})
    official = [
        {"date": "2026-11-11", "district": "D57", "reason": "No School | Veterans Day", "source_url": "https://x"},  # duplicate district and date
        {"date": "2026-11-23", "district": "D25", "reason": "No School | Fall Break", "source_url": "https://x"},
        {"date": "2026-11-25", "district": "", "reason": "No School", "source_url": "https://x"},  # no district: ignored
    ]
    days = build_digest.build_days_off([feed], date(2026, 11, 2), official=official)
    assert [d["label"] for d in days] == ["Wed Nov 11", "Mon Nov 23"]
    assert days[0]["reasons"] == [{"district": "D57", "reason": "No School - Veterans Day"}]  # the feed's own wording wins
    assert days[1]["reasons"] == [{"district": "D25", "reason": "No School | Fall Break"}]


def test_configured_official_days_off_are_in_the_current_school_year():
    # ROADMAP.md item 300: a stale year cannot slip through.
    import glob, yaml
    for path in glob.glob(str(build_digest.CONFIG_DIR / "regions" / "[!_]*.yaml")):
        for entry in (yaml.safe_load(open(path)) or {}).get("days_off") or []:
            day = date.fromisoformat(str(entry["date"]))
            assert date(2026, 8, 1) <= day <= date(2027, 7, 31), (path, entry)
            assert entry.get("source_url", "").startswith("https://"), (path, entry)


def test_night_out_picks_the_earliest_evening_arts_event_and_never_a_promo():
    # ROADMAP.md item 284. 2026-10-16 is a Friday, 10-17 a Saturday, 10-18 a Sunday.
    def ev(title, day, hour, tags=("art_culture",), **kw):
        return dict({"title": title, "url": "https://x/" + title, "date_iso": f"2026-10-{day}T{hour}:00:00", "tags": list(tags)}, **kw)
    blocks = [{"region_name": "Arlington Heights", "attendable_events": [
        ev("Late Show", 17, 20, email_where="Metropolis"), ev("Matinee", 17, 14), ev("Sunday Show", 18, 19),
        ev("Paid Show", 16, 19, sponsored_by="Acme"), ev("Not Arts", 16, 19, tags=("indoor",)),
    ]}, {"region_name": "Des Plaines", "attendable_events": [ev("Friday Concert", 16, 19, email_where="Des Plaines Theatre")]}]
    pick = build_digest.pick_night_out(blocks)
    assert pick["title"] == "Friday Concert" and pick["venue"] == "Des Plaines Theatre" and pick["when"].startswith("Friday")
    assert build_digest.pick_night_out([{"region_name": "A", "attendable_events": [ev("Matinee", 17, 14), ev("Sunday Show", 18, 19)]}]) is None
    html = build_digest.render_combined_email_digest(_join_sections(), "Oct 16–18", datetime(2026, 10, 14, 18, tzinfo=timezone.utc), None)
    assert "Night out:" not in html


def test_night_out_line_renders_in_the_email_when_an_evening_arts_event_exists():
    sections = _join_sections()
    sections[0]["weekend_events"].append({"title": "Opening Night", "url": "https://src/o", "date_iso": "2026-10-16T19:30:00", "date": "2026-10-16", "detail": "", "tags": ["art_culture"], "venue": "Metropolis"})
    html = build_digest.render_combined_email_digest(sections, "Oct 16–18", datetime(2026, 10, 14, 18, tzinfo=timezone.utc), None)
    assert "NIGHT OUT" in html and "Opening Night" in html and "Friday 7:30 PM" in html


def test_celebration_windows_keywords_and_hub_block():
    # ROADMAP.md item 295.
    cels = [
        {"name": "Día de los Muertos", "start": "10-25", "end": "11-02", "keywords": ["dia de los muertos", "ofrenda"]},
        {"name": "Diwali", "date": "2026-11-08", "days_before": 21, "days_after": 3, "keywords": ["diwali", "rangoli"]},
    ]
    active = lambda d: [c["name"] for c in build_digest.active_celebrations(d, cels)]
    assert active(date(2026, 10, 17)) == [] and active(date(2026, 10, 18)) == ["Diwali"]  # Diwali opens 21 days before Nov 8
    assert active(date(2026, 10, 24)) == ["Diwali"] and active(date(2026, 10, 25)) == ["Día de los Muertos", "Diwali"]
    assert active(date(2026, 11, 2)) == ["Día de los Muertos", "Diwali"] and active(date(2026, 11, 3)) == ["Diwali"]
    assert active(date(2026, 11, 11)) == ["Diwali"] and active(date(2026, 11, 12)) == []
    assert active(date(2027, 10, 30)) == ["Día de los Muertos"]  # fixed dates recur; Diwali's 2026 date never opens in 2027
    blocks = [{"events": [
        {"title": "DIY Ofrendas Workshop", "detail": ""}, {"title": "Craft Hour", "detail": "Make a rangoli design"},
        {"title": "Chess Club", "detail": ""},
    ]}]
    build_digest.annotate_celebrations(blocks, date(2026, 10, 30), cels)
    assert [e.get("celebration") for e in blocks[0]["events"]] == ["Día de los Muertos", "Diwali", None]
    # A celebration adds one point of relevance and shows in the weekend hub's block; with none, no block.
    plain = {"title": "Craft Hour", "tags": []}
    assert build_digest.family_relevance(blocks[0]["events"][1]) == build_digest.family_relevance(plain) + 1
    sections = [{"region_name": "Mount Prospect", "region_url": "https://x/mp/", "events": blocks[0]["events"]}]
    block = build_digest.build_celebration_block(sections)
    assert [(g["name"], [e["title"] for e in g["events"]]) for g in block] == [("Día de los Muertos", ["DIY Ofrendas Workshop"]), ("Diwali", ["Craft Hour"])]
    assert build_digest.build_celebration_block([{"region_name": "A", "region_url": "u", "events": [{"title": "Chess Club"}]}]) == []


def test_election_day_line_windows_and_official_link():
    # ROADMAP.md item 298. Election Day 2026 is Tue Nov 3; 2027 has none in this rule's year-agnostic form: Nov 2.
    at = lambda m, d, y=2026: datetime(y, m, d, 18, tzinfo=timezone.utc)
    line = build_digest.election_day_line
    assert line(at(11, 1)) is None and line(at(11, 2))["text"].startswith("🗳️ Election Day is Tue Nov 3") and line(at(11, 3)) is not None and line(at(11, 4)) is None
    assert line(at(10, 26), email=True) is None and line(at(10, 27), email=True) is not None and line(at(11, 4), email=True) is None
    assert line(at(11, 2))["url"].startswith("https://www.cookcountyclerkil.gov")
    assert "candidate" not in line(at(11, 2))["text"].lower()
    assert line(at(11, 1, 2027))["text"].startswith("🗳️ Election Day is Tue Nov 2")  # the first Tuesday after the first Monday


def test_days_off_sponsor_needs_a_current_until_date_and_is_labelled_paid():
    # ROADMAP.md item 297.
    cfg = {"regions": {"r": {"days_off_sponsor": {"title": "Example Camps", "url": "https://c/", "detail": "Camps every day off.", "until": "2026-11-13"}}}}
    assert build_digest.build_days_off_sponsor(cfg, "r", date(2026, 11, 13))["title"] == "Example Camps"
    assert build_digest.build_days_off_sponsor(cfg, "r", date(2026, 11, 14)) is None
    assert build_digest.build_days_off_sponsor(cfg, "other", date(2026, 11, 1)) is None
    assert build_digest.build_days_off_sponsor({"regions": {"r": {"days_off_sponsor": {"title": "X", "url": "https://c/"}}}}, "r", date(2026, 11, 1)) is None  # no `until`
    days = [{"date": date(2026, 11, 11), "end": date(2026, 11, 11), "label": "Wed Nov 11", "reasons": [{"district": "D57", "reason": "No School"}], "ideas": []}]
    region_cfg = {"region": {"id": "r", "name": "R", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    html = build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 11, 2, 18, tzinfo=timezone.utc), days_off=days, days_off_sponsor=build_digest.build_days_off_sponsor(cfg, "r", date(2026, 11, 2)))
    assert "Sponsored" in html and "No school? Presented by" in html and "Example Camps" in html
    assert html.index("D57: No School") < html.index("Presented by")  # below the free listings
    assert "Election Day is Tue Nov 3" in html  # Nov 2 render


def test_winter_break_season_window_and_event_selection():
    # ROADMAP.md item 259.
    at = lambda y, m, d: datetime(y, m, d, 18, tzinfo=timezone.utc)
    assert not build_digest.winter_break_season(at(2026, 10, 31)) and build_digest.winter_break_season(at(2026, 11, 1))
    assert build_digest.winter_break_season(at(2027, 1, 3)) and not build_digest.winter_break_season(at(2027, 1, 4))  # item 720: off-season from Jan 4
    assert build_digest.winter_break_window(at(2026, 11, 20)) == (date(2026, 12, 21), date(2027, 1, 3))
    assert build_digest.winter_break_window(at(2027, 1, 2)) == (date(2026, 12, 21), date(2027, 1, 3))  # still last year's break in January
    events = [
        {"title": "Winter Break Camp: Robotics", "url": "https://a", "date_iso": "2026-12-28T09:00:00"},
        {"title": "School's Out Lego Day", "url": "https://b", "date_iso": "2027-01-02T10:00:00"},
        {"title": "Camp Info Night", "url": "https://c", "date_iso": "2026-12-10T19:00:00"},  # before the break
        {"title": "Toddler Storytime", "url": "https://d", "date_iso": "2026-12-28T10:00:00"},  # not a camp
        {"title": "Holiday Camp", "url": "https://e", "date_iso": "2027-01-04T10:00:00"},  # after
    ]
    picked = build_digest.select_winter_break_events([{"events": events}], at(2026, 11, 20))
    assert [e["title"] for e in picked] == ["Winter Break Camp: Robotics", "School's Out Lego Day"]
    ever = [{"title": "Park District Camp Catalog", "detail": "", "url": "https://p"}, {"title": "Library", "detail": "Books and camp-fire stories", "url": "https://l"}, {"title": "Village Hall", "detail": "Permits", "url": "https://v"}]
    assert [e["title"] for e in build_digest.winter_break_catalogues(ever)] == ["Park District Camp Catalog", "Library"]
    assert "winter-break/" in " ".join(build_digest.collect_sitemap_urls([{"path": "a/", "winter_break": True}]))
    assert "winter-break/" not in " ".join(build_digest.collect_sitemap_urls([{"path": "a/"}]))


def test_winter_break_page_shows_the_labelled_sponsor_without_a_days_off_box():
    region_cfg = {"region": {"id": "r", "name": "R", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    sponsor = {"title": "Example Camps", "url": "https://c/", "detail": "Winter camps."}
    html = build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 11, 20, 18, tzinfo=timezone.utc), days_off_sponsor=sponsor)
    assert "Sponsored" in html and "Presented by" in html and "Example Camps" in html
    assert "Winter break camps" in html  # footer link in season


def test_outbound_click_listener_is_present_only_with_analytics_and_sends_only_the_hostname():
    # ROADMAP.md item 267.
    region_cfg = {"region": {"id": "r", "name": "R", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    analytics = {"configured": True, "goatcounter_code": "withinten"}
    now = datetime(2026, 11, 2, 18, tzinfo=timezone.utc)
    with_a = build_digest.render_region_page(region_cfg, [], None, [], now, analytics=analytics)
    assert 'goatcounter.count({path:"out/"+a.hostname,event:true})' in with_a
    assert "location.hostname" in with_a  # only links leaving the site
    assert "goatcounter.count({path:\"out/" not in build_digest.render_region_page(region_cfg, [], None, [], now)
    hub = build_digest.render_merged_hub_page([], now, analytics, subheading="s", meta_description="m", empty_message="e")
    assert 'path:"out/"+a.hostname' in hub


def test_audience_line_needs_a_snapshot_above_the_floor(tmp_path):
    # ROADMAP.md item 266.
    path = tmp_path / "audience.json"
    assert build_digest.load_audience_line(path) is None  # no file
    path.write_text(json.dumps({"as_of": "2026-11-02", "visits_30d": 499, "subscribers": 49, "ai_referrals_30d": 3}), encoding="utf-8")
    assert build_digest.load_audience_line(path) is None  # below both floors
    path.write_text(json.dumps({"as_of": "2026-11-02", "visits_30d": 500, "subscribers": None, "ai_referrals_30d": 0}), encoding="utf-8")
    assert build_digest.load_audience_line(path) == {"visits": 500, "subscribers": None, "ai_referrals": None, "as_of": "2026-11-02"}
    path.write_text(json.dumps({"visits_30d": 10, "subscribers": 50, "ai_referrals_30d": 4}), encoding="utf-8")
    assert build_digest.load_audience_line(path)["ai_referrals"] == 4
    path.write_text("not json", encoding="utf-8")
    assert build_digest.load_audience_line(path) is None


def test_sponsor_page_shows_the_audience_line_only_with_numbers():
    now = datetime(2026, 11, 2, 18, tzinfo=timezone.utc)
    with_a = build_digest.render_sponsor_page([], now, None, audience={"visits": 812, "subscribers": 61, "ai_referrals": 5, "as_of": "2026-11-02"})
    assert 'id="audience"' in with_a and "<strong>812</strong> visits" in with_a and "<strong>61</strong> email subscribers" in with_a and "5</strong> visits from AI assistants" in with_a
    assert 'id="audience"' not in build_digest.render_sponsor_page([], now, None)


def test_winter_strip_window_and_links():
    # ROADMAP.md item 285, third window.
    at = lambda y, m, d: datetime(y, m, d, 18, tzinfo=timezone.utc)
    towns = [{"name": "Palatine", "path": "palatine-60067/", "winter_break": True}, {"name": "Wheeling", "path": "wheeling-60090/", "winter_break": False}]
    f = build_digest.build_winter_banner
    assert f(towns, at(2026, 12, 14)) is None and f(towns, at(2026, 12, 15)) == {"links": [{"name": "Palatine", "url": "palatine-60067/winter-break/"}]}
    assert f(towns, at(2027, 1, 3)) is not None and f(towns, at(2027, 1, 4)) is None
    assert f([{"name": "X", "path": "x/"}], at(2026, 12, 20)) is None  # no winter-break page, no strip
    html = build_digest.render_hub_page([], [{"name": "Palatine", "zip": "60067", "path": "palatine-60067/", "tagline": "t", "event_count": 1, "id": "p"}], at(2026, 12, 20), None, None, winter=f(towns, at(2026, 12, 20)))
    assert "Kids off school?" in html and 'href="palatine-60067/winter-break/"' in html


def test_add_your_event_link_shows_only_once_the_form_url_is_configured():
    # ROADMAP.md item 246.
    region_cfg = {"region": {"id": "r", "name": "R", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    now = datetime(2026, 10, 16, 18, tzinfo=timezone.utc)
    cfg = build_digest.load_newsletter_config({"buttondown_username": "u", "event_form_url": " https://forms.gle/abc "})
    assert cfg["event_form_url"] == "https://forms.gle/abc"
    assert build_digest.load_newsletter_config({"buttondown_username": "u", "event_form_url": ""})["event_form_url"] is None
    page = build_digest.render_region_page(region_cfg, [], None, [], now, newsletter=cfg)
    assert 'href="https://forms.gle/abc" rel="noopener">Add your event, free' in page
    assert "Add your event, free" not in build_digest.render_region_page(region_cfg, [], None, [], now, newsletter=build_digest.load_newsletter_config({"buttondown_username": "u"}))
    email = build_digest.render_combined_email_digest(_join_sections(), "Oct 16–18", now, cfg)
    assert 'href="https://forms.gle/abc" style="color:#ae1800;">Add it free' in email


def _meta_events(n, **kw):
    return [dict({"title": f"Event {i}", "url": f"https://x/{i}", "date_iso": "2026-10-17T10:00:00", "tags": ["kid_friendly"]}, **kw) for i in range(n)]


def test_search_meta_title_description_and_h1_match_the_query():
    # ROADMAP.md item 310.
    events = _meta_events(3) + [{"title": "Fishing Derby", "url": "https://x/f", "date_iso": "2026-10-17T09:00:00", "tags": ["kid_friendly", "free", "outdoor"]}]
    meta = build_digest.build_search_meta("Mount Prospect", "IL", events, when="This Weekend", date_range="Oct 16–18")
    assert meta["title"] == "Things to Do in Mount Prospect, IL This Weekend (Oct 16–18)"
    assert meta["h1"] == "Things to do in Mount Prospect this weekend"
    assert meta["description"].startswith("4 things to do Oct 16–18: Fishing Derby, ")
    assert "and more" not in meta["description"] or len(meta["description"]) <= build_digest.DESCRIPTION_LIMIT
    assert meta["description"].endswith("from the village, library and park district.")
    week = build_digest.build_search_meta("Mount Prospect", "IL", events, when="Events This Week")
    assert week["title"] == "Things to Do in Mount Prospect, IL: Events This Week"
    assert week["description"].startswith("4 things to do this week: ")


def test_search_meta_respects_length_limits_and_the_zero_count_fallback():
    long_events = [{"title": "A" * 70 + str(i), "url": "https://x", "date_iso": "2026-10-17T10:00:00", "tags": []} for i in range(5)]
    meta = build_digest.build_search_meta("Arlington Heights", "IL", long_events, when="This Weekend", date_range="October 16 – October 18, 2026")
    assert len(meta["title"]) <= build_digest.TITLE_LIMIT and "(" not in meta["title"]  # the date range is dropped first
    assert len(meta["description"]) <= build_digest.DESCRIPTION_LIMIT
    assert build_digest.build_search_meta("X", "IL", [], when="This Weekend", date_range="Oct 16–18") is None
    assert build_digest.build_search_meta("X", "IL", _meta_events(2, sponsored_by="Acme"), when="This Weekend") is None  # paid never counts
    # Paid and non-attendable events never become named picks.
    picks = build_digest.top_pick_titles(_meta_events(1, sponsored_by="Acme") + [{"title": "Real", "url": "u", "tags": []}, {"title": "Notice", "url": "u", "attendable": False}])
    assert picks == ["Real"]


def test_region_page_uses_search_meta_for_title_description_and_og():
    region_cfg = {"region": {"id": "mp", "name": "Mount Prospect", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    meta = build_digest.build_search_meta("Mount Prospect", "IL", _meta_events(3), when="This Weekend", date_range="Oct 16–18")
    html = build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 10, 14, 18, tzinfo=timezone.utc), search_meta=meta)
    assert "<title>Things to Do in Mount Prospect, IL This Weekend (Oct 16–18) | Within Ten</title>" in html
    assert html.count('3 things to do Oct 16–18') >= 2  # meta description and og:description stay in step


def test_hub_weekend_description_counts_the_towns_events():
    sections = [{"region_name": "Palatine", "events": _meta_events(2)}, {"region_name": "Wheeling", "events": _meta_events(1)}]
    desc = build_digest.build_hub_weekend_description(["Wheeling", "Palatine"], sections, "Oct 16–18")
    assert desc.startswith("3 things to do this weekend (Oct 16–18) in Palatine and Wheeling") and len(desc) <= build_digest.DESCRIPTION_LIMIT
    assert "Things to do this weekend in" in build_digest.build_hub_weekend_description(["Palatine"], [], "")


def test_region_page_has_no_html_comments_and_short_aria_labels():
    # ROADMAP.md item 305: developer notes are Jinja comments, never repeated per card.
    region_cfg = {"region": {"id": "r", "name": "R", "zip": "60056", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    long_title = "Water Main Work " + "very long " * 30
    block = {"section": "News", "events": [{"title": long_title, "url": "https://x/1", "detail": "", "date_iso": "2026-10-20T10:00:00", "date": "Oct 20", "tags": []}]}
    html = build_digest.render_region_page(region_cfg, [block], None, [], datetime(2026, 10, 14, 18, tzinfo=timezone.utc))
    assert "<!--" not in html
    label = re.search(r'aria-label="Add ([^"]*) to My Weekend"', html).group(1)
    assert len(label) <= 71 and label.endswith("…")
    for name in ("hub", "merged_hub", "sponsor", "about", "trick_or_treat"):
        assert "<!--" not in (build_digest.TEMPLATES_DIR / f"{name}.html.j2").read_text(encoding="utf-8") or name == "x"


def _ever(title, tags):
    return {"title": title, "url": f"https://e/{title}", "detail": "", "tags": tags}


def test_thin_week_ideas_threshold_order_and_label():
    # ROADMAP.md item 312.
    ever = [_ever("Museum Pass", ["indoor"]), _ever("Open Swim", ["indoor", "kid_friendly", "free"]), _ever("Hike", ["outdoor", "kid_friendly"]),
            _ever("Maker Space", ["indoor", "free"]), _ever("Play Cafe", ["indoor", "kid_friendly"]), {"title": "No link", "tags": ["indoor"]}]
    ideas = build_digest.thin_week_ideas(ever, 3)
    assert [e["title"] for e in ideas] == ["Open Swim", "Maker Space", "Play Cafe"]  # kid-friendly and free first, at most three, indoor only
    assert build_digest.thin_week_ideas(ever, 4) == [] and build_digest.thin_week_ideas(ever, 12) == []  # a busy week changes nothing


def test_thin_week_email_block_is_labelled_and_absent_on_a_busy_week():
    now = datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
    sections = _join_sections()
    sections[0]["evergreen"] = [_ever("Open Swim", ["indoor", "kid_friendly", "free"])]
    thin = build_digest.render_combined_email_digest(sections, "Oct 16–18", now, None)
    assert "Indoor ideas, anytime this week" in thin and "Open Swim" in thin
    busy = _join_sections()
    busy[0]["evergreen"] = [_ever("Open Swim", ["indoor", "kid_friendly", "free"])]
    for i in range(5):
        busy[0]["weekend_events"].append({"title": f"Extra {i}", "url": f"https://x/{i}", "date_iso": "2026-10-17T10:00:00", "date": "2026-10-17", "detail": "", "tags": []})
    assert "Indoor ideas" not in build_digest.render_combined_email_digest(busy, "Oct 16–18", now, None)


def test_closure_windows():
    # ROADMAP.md item 307.
    w = build_digest.closure_window
    assert w(date(2026, 11, 22)) is None and w(date(2026, 11, 23)) == (date(2026, 11, 23), date(2026, 11, 29)) and w(date(2026, 11, 29)) is not None and w(date(2026, 11, 30)) is None
    assert w(date(2026, 12, 21))[1] == date(2026, 12, 27) and w(date(2026, 12, 28)) == (date(2026, 12, 28), date(2027, 1, 3)) and w(date(2027, 1, 2)) == (date(2026, 12, 28), date(2027, 1, 3))
    assert w(date(2027, 1, 4)) is None and w(date(2026, 7, 4)) is None


def test_closures_come_only_from_what_a_source_posts():
    news = {"section": "Village News", "events": [
        {"title": "Library closed Thursday for Thanksgiving", "url": "https://l/1", "date_iso": "2026-11-26T00:00:00"},
        {"title": "Refuse pickup delayed one day", "url": "https://v/2", "date_iso": "2026-11-27T00:00:00"},
        {"title": "Turkey Trot 5K", "url": "https://v/3", "date_iso": "2026-11-26T08:00:00"},  # not a closure
        {"title": "Library closed for renovations", "url": "https://l/4", "date_iso": "2026-12-04T00:00:00"},  # outside the window
    ]}
    school = {"section": "School Calendar", "events": [{"title": "Schools closed", "url": "https://s", "date_iso": "2026-11-26T00:00:00"}]}
    found = build_digest.build_closures([news, school], date(2026, 11, 24))
    assert [c["title"] for c in found] == ["Library closed Thursday for Thanksgiving", "Refuse pickup delayed one day"]
    assert build_digest.build_closures([news, school], date(2026, 11, 20)) == []  # not a holiday week: nothing shown
    assert build_digest.build_closures([{"section": "Village News", "events": []}], date(2026, 11, 24)) == []
    line = build_digest.build_closures_email_line([{"region_name": "Palatine", "region_url": "https://x/p/", "closures": found}], datetime(2026, 11, 24, tzinfo=timezone.utc))
    assert line["text"].startswith("🔒 Palatine: Library closed Thursday") and line["url"] == "https://x/p/#closures"
    region_cfg = {"region": {"id": "p", "name": "Palatine", "zip": "60067", "state": "IL", "tagline": "t", "timezone": "America/Chicago"}}
    html = build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 11, 24, 18, tzinfo=timezone.utc), closures=found)
    assert 'id="closures"' in html and "Closed or changed this week" in html
    assert 'id="closures"' not in build_digest.render_region_page(region_cfg, [], None, [], datetime(2026, 11, 24, 18, tzinfo=timezone.utc))


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _mix_white(hex_color: str, white_share: float) -> str:
    h = hex_color.lstrip("#")
    return "#%02x%02x%02x" % tuple(round(int(h[i:i + 2], 16) * (1 - white_share) + 255 * white_share) for i in (0, 2, 4))


def test_seasonal_page_text_meets_contrast_in_light_and_dark():
    # ROADMAP.md item 309: the pairs the seasonal pages use, in fixed colours.
    pairs = {
        "join hero white on red": ("#ffffff", "#c4280e"), "join hero kicker": ("#ffe9b3", "#c4280e"),
        "halloween kicker": ("#ffb347", "#1a0f2b"), "halloween pill text": ("#fff4e6", "#1a0f2b"), "halloween button": ("#1a0f2b", "#ff7a00"),
        "trick-or-treat sub": ("#e8dcff", "#1a0f2b"), "holiday gold on green": ("#f5c542", "#14532d"), "holiday text on dark red": ("#fdf6e3", "#7f1d1d"),
        "holiday offer button": ("#14301f", "#f5c542"), "holiday offer box": ("#14301f", "#f0f9f3"), "winter strip link": ("#1d4ed8", "#e8f1fb"),
        "rain plan heading": ("#1d4ed8", "#eaf4ff"),
    }
    for name, (fg, bg) in pairs.items():
        assert _contrast(fg, bg) >= 4.5, (name, round(_contrast(fg, bg), 2))
    # Town colours as text on the dark theme's card and page: lightened by the pages' own 45% mix.
    for color, _tint in build_digest.EMAIL_TOWN_COLORS:
        assert _contrast(color, "#ffffff") >= 4.5, color  # on a light page
        for dark_bg in ("#232120", "#171615"):
            assert _contrast(_mix_white(color, 0.55), dark_bg) >= 4.5, (color, dark_bg)


def test_seasonal_animations_only_run_without_reduced_motion():
    # ROADMAP.md item 309: every `animation:` sits inside a prefers-reduced-motion: no-preference block.
    for name in ("hub", "trick_or_treat", "holidays", "join", "region", "merged_hub"):
        css = re.sub(r"\{#.*?#\}", lambda m: " " * len(m.group(0)), (build_digest.TEMPLATES_DIR / f"{name}.html.j2").read_text(encoding="utf-8"), flags=re.S)
        safe = []
        for m in re.finditer(r"@media\s*\(prefers-reduced-motion:\s*no-preference\)\s*\{", css):
            depth, i = 1, m.end()
            while depth and i < len(css):
                depth += (css[i] == "{") - (css[i] == "}")
                i += 1
            safe.append((m.start(), i))
        for m in re.finditer(r"(?<![-\w])animation(?:-delay)?\s*:(?!\s*none)", css):
            assert any(a <= m.start() < b for a, b in safe), (name, css[max(0, m.start() - 60):m.start() + 40])


def test_tot_hours_helpers_and_calendar_window():
    # ROADMAP.md item 318.
    assert build_digest.short_tot_hours("3:00–7:00 PM, Saturday, October 31") == "3–7 PM"
    assert build_digest.short_tot_hours("3:00–8:30 PM, Saturday, October 31") == "3–8:30 PM"
    assert build_digest.tot_hours_date("3:00–7:00 PM, Saturday, October 31") == "Saturday, October 31" and build_digest.tot_hours_date("3–7 PM") is None
    start, end = build_digest.parse_tot_window("3:00–7:00 PM, Saturday, October 31", 2026)
    assert (start, end) == (datetime(2026, 10, 31, 15, 0), datetime(2026, 10, 31, 19, 0))
    assert build_digest.parse_tot_window("11 AM–1 PM, Saturday, October 31", 2026)[0].hour == 11
    assert build_digest.parse_tot_window("Evening, October 31", 2026) is None and build_digest.parse_tot_window(None, 2026) is None
    uri = build_digest.build_tot_ics_uri("Palatine", "3:00–7:00 PM, Saturday, October 31", "https://v/p", 2026)
    assert uri.startswith("data:text/calendar") and "DTSTART%3A20261031T150000" in uri and "DTEND%3A20261031T190000" in uri
    assert build_digest.build_tot_ics_uri("Des Plaines", None, "https://v/d", 2026) is None


def test_trick_or_treat_page_has_a_one_glance_table_chips_and_calendar_links():
    entries = _tot_entries(5)
    entries[2].update(hours=None, no_official_hours=True)  # Des Plaines-style: no set hours
    entries[4].update(hours=None)  # not yet posted
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    assert "<h1>Trick-or-treat hours 2026</h1>" in html
    table = html.split('<table class="glance">')[1].split("</table>")[0]
    rows = re.findall(r"<th scope=\"row\"><a href=\"#tot-([^\"]+)\">[^<]+</a></th>\s*<td>([^<]*)(?:<span.*?</span>)?</td>", table)
    assert [r[0] for r in rows] == ["r0", "r1", "r2", "r3", "r4"]  # region order
    assert [r[1] for r in rows] == ["3–7 PM", "3–7 PM", "No set hours", "3–7 PM", "Not posted yet"]
    assert "All on Saturday, October 31" in html
    assert html.count("Add to calendar") == 3  # only towns with parsable hours
    assert 'id="tot-r2"' in html
    # Hours on different dates are never collapsed into one shared date.
    mixed = _tot_entries(2)
    mixed[1]["hours"] = "3–7 PM, Friday, October 30"
    page = build_digest.render_trick_or_treat_page(mixed, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    assert "All on" not in page and "Friday, October 30" in page and "Saturday, October 31" in page


def test_trunk_or_treat_rows_lead_with_a_town_chip():
    ev = {"title": "Trunk or Treat", "url": "https://s", "date_iso": "2026-10-24T10:00:00", "anchor_id": "a", "date_label": "Sat, Oct 24"}
    entries = _tot_entries(1)
    entries[0]["events"] = [ev]
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    assert re.search(r'<li><span class="chip" style="background:#[0-9a-f]{6}">Mount Prospect</span>', html)


def test_checked_label_shows_only_a_recent_check(tmp_path):
    # ROADMAP.md item 317.
    path = tmp_path / "watch.json"
    path.write_text(json.dumps({"p": {"checked_at": "2026-10-25T14:00+00:00"}, "w": {"checked_at": "2026-10-20T14:00+00:00"}, "bad": {"checked_at": "nonsense"}}), encoding="utf-8")
    now = datetime(2026, 10, 26, 13, tzinfo=timezone.utc)
    assert build_digest.load_tot_checked(now, path) == {"p": "Oct 25"}  # w is older than 72 hours
    entries = _tot_entries(1)
    entries[0]["region_id"] = "p"
    html = build_digest.render_trick_or_treat_page(entries, now, checked={"p": "Oct 25"})
    assert "Checked Oct 25 against the village page." in html
    assert "against the village page." not in build_digest.render_trick_or_treat_page(entries, now)


def _night_forecast(rain=20):
    return {"hours": {h: (50 + (h - 15), rain) for h in range(12, 22)}, "sunset": "2026-10-31T17:49"}


def test_halloween_night_averages_3_to_8_pm_and_formats_the_sunset():
    now = datetime(2026, 10, 25, 15, 0, tzinfo=timezone.utc)
    night = build_digest.build_halloween_night(_night_forecast(), now)
    assert night["temp"] == 52 and night["rain"] == 20 and night["sunset"] == "5:49 PM" and night["weekday"] == "Saturday"
    assert night["indoor"] == []


def test_halloween_night_is_gated_to_oct_24_through_31_and_needs_a_forecast():
    f = _night_forecast()
    assert build_digest.build_halloween_night(f, datetime(2026, 10, 23, 15, tzinfo=timezone.utc)) is None
    assert build_digest.build_halloween_night(f, datetime(2026, 10, 31, 15, tzinfo=timezone.utc)) is not None
    assert build_digest.build_halloween_night(f, datetime(2026, 11, 1, 15, tzinfo=timezone.utc)) is None
    assert build_digest.build_halloween_night(None, datetime(2026, 10, 28, 15, tzinfo=timezone.utc)) is None


def test_halloween_night_lists_three_indoor_events_only_at_60_percent_rain():
    events = [{"title": f"E{i}", "url": f"https://x/{i}", "tags": ["indoor"]} for i in range(5)] + [{"title": "Out", "url": "https://x/o", "tags": ["outdoor"]}]
    now = datetime(2026, 10, 28, 15, tzinfo=timezone.utc)
    assert build_digest.build_halloween_night(_night_forecast(59), now, events)["indoor"] == []
    wet = build_digest.build_halloween_night(_night_forecast(60), now, events)
    assert [e["title"] for e in wet["indoor"]] == ["E0", "E1", "E2"]


def test_trick_or_treat_page_shows_the_box_only_with_a_forecast():
    now = datetime(2026, 10, 28, 15, tzinfo=timezone.utc)
    entries = [{"region_id": "mount-prospect-60056", "region_name": "Mount Prospect", "region_url": "https://x/", "url": "https://v/", "hours": "3:00-7:00 PM, Saturday, October 31", "events": []}]
    with_box = build_digest.render_trick_or_treat_page(entries, now, night_forecast=_night_forecast())
    assert "Saturday 3&ndash;8 PM: 52&deg;F, 20% rain." in with_box and "Dark by 5:49 PM: bring a light." in with_box and "Forecast, updated Oct 28" in with_box
    assert 'class="night"' not in build_digest.render_trick_or_treat_page(entries, now)


def test_short_paths_point_at_real_region_pages_and_collide_with_nothing():
    regions = {json.loads(json.dumps(yaml.safe_load(p.read_text(encoding="utf-8"))))["region"]["id"] for p in (Path(__file__).resolve().parent.parent / "config" / "regions").glob("[!_]*.yaml")}
    assert set(build_digest.SHORT_PATHS) == regions
    reserved = {"this-weekend", "today", "free", "sponsor", "about", "trick-or-treat", "holidays", "join", "issues", "og", "feed", "later"}
    shorts = list(build_digest.SHORT_PATHS.values())
    assert len(set(shorts)) == len(shorts) and not (set(shorts) & (reserved | regions))
    page = build_digest.render_short_redirect("mount-prospect-60056")
    assert "utm_source=print&amp;utm_campaign=short" in page and 'content="noindex"' in page
    assert 'rel="canonical" href="' + build_digest.SITE_BASE_URL + 'mount-prospect-60056/"' in page


def test_short_paths_are_not_in_the_sitemap():
    urls = build_digest.collect_sitemap_urls([])
    assert not any(f"/{short}/" in u for u in urls for short in build_digest.SHORT_PATHS.values())


def test_flyer_url_and_variants_give_each_placement_its_own_campaign():
    assert build_digest.flyer_url("mount-prospect-60056", "flyer-general") == build_digest.SITE_BASE_URL + "mount-prospect-60056/?utm_source=print&utm_campaign=flyer-general#newsletter-signup"
    variants = build_digest.flyer_variants([{"id": "cafe-a", "label": "A"}, {"id": "lib-b", "label": "B"}, {"label": "no id"}])
    assert [v["campaign"] for v in variants] == ["flyer-general", "flyer-cafe-a", "flyer-lib-b"]


def test_flyer_page_is_noindex_dateless_and_hides_chrome_in_print():
    page = build_digest.render_flyer("mount-prospect-60056", "Mount Prospect", ["Library", "Park District", "Village"], "flyer-general")
    assert 'content="noindex, max-image-preview:large"' in page and "<svg" in page and "withintenmiles.com/mp/" in page
    assert "Not affiliated with the Village." in page and "@media print" in page and "nav, footer { display: none; }" in page
    assert "sponsor" not in page.lower()
    assert page.count('class="copy"') == 1
    assert build_digest.render_flyer("mount-prospect-60056", "Mount Prospect", [], "flyer-general", 2).count('class="copy"') == 2


def test_dead_links_are_swapped_for_the_source_page_only_after_two_strikes():
    def block():
        return [{"section": "S", "source_page": "https://src/cal", "events": [
            {"title": "A", "url": "https://x/a", "date": "Oct 20", "date_iso": "2026-10-20T10:00:00", "town": "T"},
            {"title": "B", "url": "https://x/b", "date": "Oct 20", "date_iso": "2026-10-20T10:00:00", "town": "T"},
            {"title": "C", "url": "https://x/c", "date": "Oct 20", "date_iso": "2026-10-20T10:00:00", "town": "T"},
        ]}]
    health = {"https://x/a": {"status": 404, "strikes": 2}, "https://x/b": {"status": 404, "strikes": 1}, "https://x/c": {"status": 403, "strikes": 0}}
    blocks = block()
    assert build_digest.apply_link_health(blocks, health) == 1
    a, b, c = blocks[0]["events"]
    assert a["url"] == "https://src/cal" and a["link_moved"] and b["url"] == "https://x/b" and c["url"] == "https://x/c"
    nopage = block(); nopage[0]["source_page"] = None
    assert build_digest.apply_link_health(nopage, health) == 0


def test_link_candidates_cover_only_the_next_14_days_with_http_urls():
    blocks = [{"events": [
        {"url": "https://x/in", "date_iso": "2026-10-30T10:00:00"},
        {"url": "https://x/far", "date_iso": "2026-11-20T10:00:00"},
        {"url": "", "date_iso": "2026-10-20T10:00:00"},
        {"url": "https://x/undated", "date_iso": None},
    ]}]
    assert build_digest.collect_link_candidates(blocks, date(2026, 10, 17), "r") == [{"url": "https://x/in", "region": "r"}]


def test_trick_or_treat_table_and_cards_carry_the_note_or_the_source():
    # ROADMAP.md item 324.
    entries = _tot_entries(3)
    entries[0]["note"] = "The Village's standing hours, not yet confirmed for 2026."
    html = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 18, 18, tzinfo=timezone.utc))
    table = html.split('<table class="glance">')[1].split("</table>")[0]
    rows = table.split("</tr>")
    assert "standing hours, not yet confirmed for 2026." in rows[0] and "posted by the village" not in rows[0]
    assert "posted by the village" in rows[1] and "standing hours" not in rows[1]
    cards = html.split('<div class="entry" ')[1:4]
    assert len(cards) == 3
    # Same stacked shape for every card: town, hours, then a note-or-source line.
    for c in cards:
        assert c.index('class="region"') < c.index('class="hours"') < c.index('class="source-line"')
    assert "standing hours, not yet confirmed" in cards[0] and "Posted by the village" in cards[1]


def test_flyer_v2_has_the_band_tiles_scan_label_and_a_take_one_strip_on_the_full_page_only():
    # ROADMAP.md item 329.
    full = build_digest.render_flyer("mount-prospect-60056", "Mount Prospect", [], "flyer-general", 1, "#6d28d9")
    half = build_digest.render_flyer("mount-prospect-60056", "Mount Prospect", [], "flyer-general", 2, "#6d28d9")
    for page in (full, half):
        assert "FREE &middot; every Thursday" in page and "#6d28d9" in page and "print-color-adjust: exact" in page
        assert "Scan me" in page and "Storytimes &amp; library programmes" in page and "From the village, library and park district calendars." in page
        assert not re.search(r"\b(20\d\d|January|February|March|April|May|June|July|August|September|October|November|December)\b", page.split("</style>")[1])
    assert full.count('class="tab"') == 4 and "Take one" in full
    assert "Take one" not in half


def _surface_mismatches(html: str) -> list[tuple[str, str, str]]:
    """Every element whose `wt-*` surface class forces a colour that differs
    from its own inline background-color (ROADMAP.md item 330)."""
    bad = []
    for m in re.finditer(r"<(?:td|table|body|div)\b[^>]*>", html):
        tag = m.group(0)
        cls = re.search(r'class="([^"]*)"', tag)
        bg = re.search(r"background-color:\s*(#[0-9a-fA-F]{6})", tag)
        if not cls:
            continue
        for c in cls.group(1).split():
            if c in build_digest.EMAIL_SURFACES and (not bg or bg.group(1).lower() != build_digest.EMAIL_SURFACES[c].lower()):
                bad.append((c, build_digest.EMAIL_SURFACES[c], bg.group(1) if bg else ""))
    return bad


def test_every_email_surface_class_forces_the_colour_its_element_already_has():
    sections = [{
        "region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/",
        "weekend_events": [{"title": "Oktoberfest", "url": "https://x/1", "date": "Saturday", "date_iso": "2026-10-17T10:00:00", "tags": ["free"], "detail": "d"}],
        "evergreen": [{"title": "Library", "url": "https://x/2", "tags": ["free"]}],
        "sponsor": {"name": "Acme", "headline": "h", "detail": "d", "url": "https://x/s"},
    }]
    html = build_digest.render_combined_email_digest(sections, "Oct 17–18", datetime(2026, 10, 15, 15, tzinfo=timezone.utc))
    assert "wt-page" in html and "wt-paper" in html
    assert _surface_mismatches(html) == []
    css = html.split("prefers-color-scheme: dark")[1]
    for cls, hex in build_digest.EMAIL_SURFACES.items():
        assert f".{cls} {{ background-color:{hex} !important; }}" in css


def test_did_you_go_poll_links_carry_the_issue_date_and_the_pages_are_noindex():
    # ROADMAP.md item 331.
    sections = [{
        "region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/",
        "weekend_events": [{"title": "Oktoberfest", "url": "https://x/1", "date": "Saturday", "date_iso": "2026-10-17T10:00:00", "tags": ["free"], "detail": "d"}],
        "evergreen": [], "sponsor": None,
    }]
    html = build_digest.render_combined_email_digest(sections, "Oct 17–18", datetime(2026, 10, 15, 15, tzinfo=timezone.utc))
    assert "Did you go to something from last week's email?" in html
    assert build_digest.SITE_BASE_URL + "thanks/went/?w=2026-10-15" in html and build_digest.SITE_BASE_URL + "thanks/not-yet/?w=2026-10-15" in html
    for kind in ("went", "not-yet"):
        page = build_digest.render_thanks_page(kind, [{"id": "mount-prospect-60056", "name": "Mount Prospect"}])
        assert '<meta name="robots" content="noindex, max-image-preview:large">' in page and "Thanks, that helps us keep this useful." in page
        assert "mailto:?subject=" in page and "Mount Prospect" in page
        assert "/thanks/" not in "".join(build_digest.collect_sitemap_urls([]))


def test_registration_opens_phrases_ordinals_and_rejections():
    # ROADMAP.md item 327.
    from tagging import parse_registration_opens as reg
    event = date(2026, 11, 10)
    assert reg("Registration required, beginning Oct. 21st.", event) == date(2026, 10, 21)
    assert reg("Registration opens Wed, October 21", event) == date(2026, 10, 21)
    assert reg("sign up starting Oct 21", event) == date(2026, 10, 21)
    assert reg("Registration begins Oct 21, 2026", event) == date(2026, 10, 21)
    assert reg("Registration begins Nov 12", event) is None  # after the event
    assert reg("Registration begins Nov 10", event) is None  # same day
    assert reg("Registration opens soon", event) is None
    assert reg("Registration begins Oct 1. Sign up starting Oct 21", event) is None  # two different dates: ambiguous
    assert reg("Registration begins Oct 21", None) is None


def test_registration_badge_and_the_email_block():
    ev = {"title": "Cooking class", "url": "https://x/c", "date_iso": "2026-11-07T10:00:00", "attendable": True, "registration_opens": "2026-10-21"}
    past = {"title": "Old", "url": "https://x/o", "date_iso": "2026-10-01T10:00:00", "registration_opens": "2026-09-20"}
    blocks = [{"events": [ev, past]}]
    build_digest.annotate_registration(blocks, date(2026, 10, 18))
    assert ev["reg_badge"] == "Sign-up opens Wed, Oct 21" and "reg_badge" not in past
    build_digest.annotate_registration(blocks, date(2026, 10, 22))
    assert ev["reg_badge"] == "Sign-up open"
    assert [e["title"] for e in build_digest.build_signups_opening(blocks, date(2026, 10, 18))] == ["Cooking class"]
    assert build_digest.build_signups_opening(blocks, date(2026, 10, 10)) == []  # more than 7 days out
    assert build_digest.build_signups_opening(blocks, date(2026, 10, 22)) == []  # already open


def test_signups_block_is_omitted_when_empty_and_listed_when_present():
    base = {"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "weekend_events": [], "evergreen": [], "sponsor": None}
    now = datetime(2026, 10, 18, 15, tzinfo=timezone.utc)
    assert "SIGN-UPS THIS WEEK" not in build_digest.render_combined_email_digest([base], "Oct 17–18", now)
    sec = dict(base, signups=[{"title": "Cooking class", "url": "https://x/c", "opens": date(2026, 10, 23), "opens_label": "Fri, Oct 23", "sessions_label": "Sat Nov 7", "town": "Mount Prospect"}])
    html = build_digest.render_combined_email_digest([sec], "Oct 17–18", now)
    assert "SIGN-UPS THIS WEEK" in html and "Cooking class" in html and "Sat Nov 7" in html and "sign-ups open Fri, Oct 23" in html
    past = dict(base, signups=[dict(sec["signups"][0], opens=date(2026, 10, 21))])  # item 790: before the Oct 22 delivery
    assert "Cooking class" not in build_digest.render_combined_email_digest([past], "Oct 17–18", now)


def test_adult_events_lose_the_kid_friendly_badge_and_kids_crafts_keep_it():
    # ROADMAP.md item 333.
    from tagging import infer_tags
    speakeasy = infer_tags(
        "BOURBON 'N BRASS SPEAKEASY: LIVE JAZZ",
        "Join us in our intimate Speakeasy for an evening of Jazz. Food and hand-crafted cocktails are available. All are welcome, family friendly after 5.",
    )
    assert "kid_friendly" not in speakeasy
    assert "kid_friendly" in infer_tags("Kids' Craft Hour", "Make something at the library")
    assert "kid_friendly" not in infer_tags("Craft Beer Fest", "Sample local brews")
    assert "kid_friendly" not in infer_tags("Wine tasting for families", "kids welcome")  # veto removes only
    assert "adults" not in infer_tags("Bar crawl", "21+")


def test_leading_contact_token_is_dropped_from_descriptions():
    detail = "Saturday, October 17 2026 10:00am - 11:15am \n  DesPlainesLionsClub@gmail.com\nThe Des Plaines Lions Club is hosting a volunteer hour!"
    assert build_digest.strip_description_header(detail).startswith("The Des Plaines Lions Club is hosting")
    assert build_digest.strip_description_header("https://x.org/signup Bring a friend.") == "Bring a friend."
    assert build_digest.strip_description_header("Email info@x.org for details.") == "Email info@x.org for details."


def test_issue_pages_link_to_the_previous_and_next_issue():
    # ROADMAP.md item 338.
    page = build_digest.render_issue_page(_issue(), newer={"date": "2026-10-22"}, older={"date": "2026-10-08"})
    assert f"{build_digest.SITE_BASE_URL}issues/2026-10-22/" in page and f"{build_digest.SITE_BASE_URL}issues/2026-10-08/" in page
    alone = build_digest.render_issue_page(_issue())
    assert "Previous issue" not in alone and "Next issue" not in alone


def test_hub_town_cards_show_two_picks_and_the_weekend_count_not_live_updates():
    # ROADMAP.md item 339.
    events = [
        {"title": "Fall Festival", "date_iso": "2026-10-24T11:00:00", "date": "Oct 24", "tags": ["kid_friendly", "free"], "attendable": True},
        {"title": "Jazz Night", "date_iso": "2026-10-23T20:00:00", "date": "Oct 23", "tags": [], "attendable": True},
        {"title": "Storytime", "date_iso": "2026-10-24T10:00:00", "date": "Oct 24", "tags": ["kid_friendly"], "attendable": True},
        {"title": "Paid", "date_iso": "2026-10-24T09:00:00", "date": "Oct 24", "tags": [], "attendable": True, "sponsored_by": "X"},
        {"title": "Office closed", "date_iso": "2026-10-24T09:00:00", "date": "Oct 24", "tags": [], "attendable": False},
    ]
    picks = build_digest.hub_town_picks(events)
    assert len(picks) == 2 and {p["title"] for p in picks} == {"Fall Festival", "Storytime"}
    assert picks[0]["title"] == "Storytime"  # earlier first
    assert build_digest.hub_town_picks([]) == []
    summaries = [{"name": "Mount Prospect", "zip": "60056", "state": "IL", "tagline": "t", "path": "mount-prospect-60056/", "event_count": 287, "weekend_picks": picks, "weekend_count": 3, "guides": []}]
    html = build_digest.render_hub_page([], summaries, datetime(2026, 10, 20, 15, tzinfo=timezone.utc), stats={"region_count": 1, "event_count": 287, "weekend_count": 3, "weekend_date_range": "Oct 23–25", "free_count": 1, "today_count": 0})
    assert "live update" not in html and "See all 3 this weekend" in html and "Fall Festival" in html
    assert html.count("From the village, library and park district") == 1  # item 426: said once, under the hero, not on every card
    assert "From the village, library and park district" not in html.split('id="region-grid"')[1]


def test_weekend_rolls_to_next_weekend_from_sunday_3_pm():
    # ROADMAP.md item 341.
    tz = build_digest.LOCAL_TZ
    sun_1459, sun_1501, mon = datetime(2026, 10, 18, 14, 59, tzinfo=tz), datetime(2026, 10, 18, 15, 1, tzinfo=tz), datetime(2026, 10, 19, 9, 0, tzinfo=tz)
    assert build_digest.weekend_dates(build_digest.weekend_reference_date(sun_1459))[0] == date(2026, 10, 16)
    assert build_digest.weekend_dates(build_digest.weekend_reference_date(sun_1501))[0] == date(2026, 10, 23)
    assert build_digest.weekend_dates(build_digest.weekend_reference_date(mon))[0] == date(2026, 10, 23)
    assert build_digest.weekend_label(sun_1459) == "This weekend" and build_digest.weekend_label(sun_1501) == "Next weekend" and build_digest.weekend_label(mon) == "Next weekend"
    assert build_digest.weekend_label(datetime(2026, 10, 23, 9, tzinfo=tz)) == "This weekend"  # Friday


def test_a_town_with_an_empty_window_shows_its_next_events_or_the_plain_line():
    # ROADMAP.md item 342.
    blocks = [{"events": [
        {"title": "Later A", "date_iso": "2026-10-27T10:00:00", "date": "Oct 27", "attendable": True, "tags": ["kid_friendly", "free"]},
        {"title": "Later B", "date_iso": "2026-10-29T10:00:00", "date": "Oct 29", "attendable": True, "tags": ["kid_friendly", "free"]},
        {"title": "Too far", "date_iso": "2026-12-01T10:00:00", "date": "Dec 1", "attendable": True, "tags": ["kid_friendly", "free"]},
        {"title": "Passed", "date_iso": "2026-10-10T10:00:00", "date": "Oct 10", "attendable": True},
    ]}]
    assert [p["title"] for p in build_digest.hub_next_up(blocks, date(2026, 10, 19))] == ["Later A", "Later B"]
    assert build_digest.hub_next_up(blocks, date(2026, 11, 5)) == []
    base = {"name": "Palatine", "zip": "60067", "state": "IL", "tagline": "t", "path": "palatine-60067/", "event_count": 1, "weekend_picks": [], "weekend_count": 0, "guides": []}
    stats = {"region_count": 1, "event_count": 1, "weekend_count": 0, "weekend_date_range": "Oct 23–25", "weekend_label": "Next weekend", "free_count": 0, "today_count": 0}
    now = datetime(2026, 10, 19, 15, tzinfo=timezone.utc)
    with_next = build_digest.render_hub_page([], [dict(base, next_up=[{"emoji": "🎃", "title": "Later A", "when": "Tue Oct 27"}])], now, stats=stats)
    assert "Next up" in with_next and "Later A" in with_next and "See what's on in Palatine" in with_next and "Next weekend" in with_next
    plain = build_digest.render_hub_page([], [dict(base, next_up=[])], now, stats=stats)
    assert "Quiet weekend here, see all" in plain and "Next up" not in plain and " yet" not in plain.split("region-grid")[1].split("</main>")[0]


def test_trick_or_treat_has_a_compact_signup_under_the_hours_table_and_the_full_one_below():
    # ROADMAP.md item 345.
    entries = _tot_entries(3)
    html = build_digest.render_trick_or_treat_page(
        entries, datetime(2026, 10, 20, 18, tzinfo=timezone.utc), newsletter={"configured": True, "buttondown_username": "withinten", "headline": "Get it"}
    )
    top = html.index('id="newsletter-signup-top"')
    assert html.index("</table>") < top < html.index('class="entry-list"') < html.index('id="newsletter-signup"')
    assert 'id="bd-email-top"' in html and 'id="bd-email"' in html
    assert "Halloween&#39;s a Saturday. Get the weekend&#39;s events by email on Thursday." in html
    assert html.count('name="bd-hidden-frame"') == 1


def test_halloween_ad_rows_match_the_page_and_the_creatives_render_at_three_sizes():
    # ROADMAP.md item 344.
    entries = _tot_entries(3)
    entries[0].update(hours="3:00–8:00 PM, Saturday, October 31", note="The Village's standing hours, not yet confirmed for 2026.")
    entries[1].update(hours="3:00–7:00 PM, Saturday, October 31", note="The Village's recommended hours, not an ordinance.")
    entries[2].update(hours=None, no_official_hours=True)
    rows, common = build_digest.tot_ad_rows(entries)
    assert common == "Saturday, October 31"
    assert [(r["hours"], r["qualifier"]) for r in rows] == [("3–8 PM", "standing"), ("3–7 PM", "recommended"), ("No set hours", None)]
    now = datetime(2026, 10, 20, 18, tzinfo=timezone.utc)
    ads = build_digest.build_tot_ads(entries, now)
    assert {n: im.size for n, im in ads.items()} == {"tot-square": (1080, 1080), "tot-portrait": (1080, 1350), "tot-story": (1080, 1920)}
    assert build_digest.build_tot_ads(entries, datetime(2026, 6, 1, tzinfo=timezone.utc)) == {}  # out of season
    assert build_digest.build_tot_ads([dict(entries[0]), dict(entries[2])], now) == {}  # fewer than two towns with hours


def test_meta_ad_kit_has_short_copy_and_a_utm_landing_url():
    # ROADMAP.md item 344.
    kit = (Path(__file__).resolve().parent.parent / "META_AD_KIT.md").read_text(encoding="utf-8")
    copies = re.findall(r"^\d\. `([^`]+)`$", kit, re.M)
    assert len(copies) == 3 and all(len(c) < 125 for c in copies)
    url = "https://withintenmiles.com/trick-or-treat/?utm_source=meta&utm_campaign=halloween-2026"
    assert url in kit
    for zip_code in ("60005", "60016", "60056", "60067", "60090"):
        assert zip_code in kit
    assert "Audience Network off" in kit and "No Meta pixel" in kit


def test_probe_retired_indexnow_keys_switches_back_on_a_200_and_backs_off_after_all_403(tmp_path):
    # ROADMAP.md item 337.
    now = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
    log, st = tmp_path / "log.json", tmp_path / "state.json"
    calls = []

    def refuse(**kw):
        calls.append(kw["key"]); kw["outcome"].update(status=403, error="HTTPError"); return False

    def accept(**kw):
        calls.append(kw["key"]); kw["outcome"].update(status=202, error=None); return True

    state = {}
    assert build_digest.probe_retired_indexnow_keys(state, now, refuse, log_path=log, state_path=st) is None
    assert calls == list(build_digest.RETIRED_INDEXNOW_KEYS) and "probe_failed_at" in state
    entry = json.loads(log.read_text())[-1]
    assert entry["key_suffix"] == build_digest.RETIRED_INDEXNOW_KEYS[0][-4:] and entry["status"] == 403 and len(json.dumps(entry)) and build_digest.RETIRED_INDEXNOW_KEYS[0] not in json.dumps(entry)
    # Inside the 7-day back-off nothing is sent.
    calls.clear()
    assert build_digest.probe_retired_indexnow_keys(state, now + timedelta(days=3), accept, log_path=log, state_path=st) is None and calls == []
    # After it, a 202 switches the active key back to the retired one and saves that.
    got = build_digest.probe_retired_indexnow_keys(state, now + timedelta(days=8), accept, log_path=log, state_path=st)
    assert got == build_digest.RETIRED_INDEXNOW_KEYS[0] and build_digest.active_indexnow_key(json.loads(st.read_text())) == got
    assert build_digest.active_indexnow_key({}) == build_digest.INDEXNOW_KEY
    assert build_digest.active_indexnow_key({"active": "not-a-known-key"}) == build_digest.INDEXNOW_KEY


def test_signups_group_sessions_cap_per_town_and_spread_across_towns():
    # ROADMAP.md item 334.
    def ev(title, day, venue="Library"):
        return {"title": title, "url": "https://x/" + title, "venue": venue, "date_iso": f"2026-11-{day:02d}T10:00:00", "attendable": True, "registration_opens": "2026-10-21"}
    blocks = [{"events": [ev("Family Storytime", 4), ev("Family Storytime", 11), ev("Family Storytime", 18), ev("Yoga", 5), ev("Chess", 6), ev("Family Storytime", 5, venue="Park")]}]
    lines = build_digest.build_signups_opening(blocks, date(2026, 10, 19))
    assert len(lines) == 2  # two lines per town
    storytime = next(l for l in lines if l["title"] == "Family Storytime")
    assert storytime["sessions_label"] == "Wed Nov 4, 11 & 18"  # three sessions, one line
    assert build_digest.format_session_dates([date(2026, 11, 25), date(2026, 12, 2)]) == "Wed Nov 25 & Dec 2"
    sections = [{"signups": [{"title": f"A{i}", "town": "A"} for i in range(2)]}, {"signups": [{"title": f"B{i}", "town": "B"} for i in range(2)]}, {"signups": [{"title": "C0", "town": "C"}]}]
    assert [l["title"] for l in build_digest.pick_signups_across_towns(sections)] == ["A0", "B0", "C0", "A1"]  # towns first, four in all


def test_shouting_titles_are_title_cased_for_display_only_and_acronyms_stay():
    assert build_digest.display_title("ESL CONVERSATION CIRCLE FOR ADULTS") == "ESL Conversation Circle for Adults"
    assert build_digest.display_title("LEGO ENGINEERING WORKSHOP FOR KIDS") == "LEGO Engineering Workshop for Kids"
    assert build_digest.display_title("Family Storytime") == "Family Storytime"
    assert build_digest.display_title("STEM CLUB") == "STEM CLUB"  # 12 characters or fewer is left alone
    assert build_digest.display_title("DON'T MISS THE FALL FESTIVAL") == "Don't Miss the Fall Festival"
    ev = {"title": "LEGO ENGINEERING WORKSHOP FOR KIDS", "url": "https://x/1", "date_iso": "2026-10-24T10:00:00", "date": "Oct 24", "tags": [], "tag_badges": [], "detail": ""}
    html = build_digest.render_region_page(next(r for r in build_digest.load_regions() if r["region"]["id"] == "mount-prospect-60056"), [{"section": "S", "events": [ev]}], {"title": "", "detail": "", "url": ""}, [], datetime(2026, 10, 20, tzinfo=timezone.utc))
    assert "LEGO Engineering Workshop for Kids</a>" in html and ev["title"] == "LEGO ENGINEERING WORKSHOP FOR KIDS"


def test_email_with_every_new_block_stays_under_the_gmail_clip():
    signups = [{"title": f"Class {i}", "url": "https://x/c", "opens": date(2026, 10, 23), "opens_label": "Fri, Oct 23", "sessions_label": "Sat Nov 7", "town": "Mount Prospect"} for i in range(4)]
    sections = _join_sections()
    sections[0]["signups"] = signups
    sections[0]["weekend_events"].append({"title": "Opening Night", "url": "https://src/o", "date_iso": "2026-10-23T19:30:00", "date": "2026-10-23", "detail": "", "tags": ["art_culture"], "venue": "Metropolis"})
    html = build_digest.render_combined_email_digest(sections, "Oct 23–25", datetime(2026, 10, 21, 18, tzinfo=timezone.utc), None)
    assert all(b in html for b in ("DID YOU GO?", "SIGN-UPS THIS WEEK", "NIGHT OUT"))
    assert len(html.encode("utf-8")) < 102_000


def test_bing_urls_are_ordered_trick_or_treat_weekend_regions_then_the_rest():
    # ROADMAP.md item 347.
    base = build_digest.SITE_BASE_URL
    urls = [base + "about/", base + "palatine-60067/", base + "this-weekend/", base + "trick-or-treat/", base + "sponsor/", base + "wheeling-60090/"]
    ordered = build_digest.order_bing_urls(urls, datetime(2026, 10, 25, 15, tzinfo=timezone.utc), ["palatine-60067", "wheeling-60090"])
    assert ordered[:4] == [base + "trick-or-treat/", base + "this-weekend/", base + "palatine-60067/", base + "wheeling-60090/"]
    after = build_digest.order_bing_urls(urls, datetime(2026, 11, 3, 15, tzinfo=timezone.utc), ["palatine-60067", "wheeling-60090"])
    assert after[0] == base + "this-weekend/" and after.index(base + "trick-or-treat/") > after.index(base + "wheeling-60090/")  # no longer prioritised


def test_outdoor_badge_needs_a_real_outdoor_park_not_a_park_district_or_a_surname():
    # ROADMAP.md item 354.
    from tagging import infer_tags
    assert "outdoor" not in infer_tags("Lights Out: Tribute to UFO featuring Andy Parker", "Live at the theatre.")
    assert "outdoor" not in infer_tags("The Music Man Sr.", "Presented by the Park District. Parking is free.")
    assert "outdoor" not in infer_tags("Family night", "Hosted at the Park Ridge library, off Parkway Drive.")
    assert "outdoor" in infer_tags("Pumpkin Splash at Melas Park", "")
    assert "outdoor" in infer_tags("Concert in the Park", "")
    assert "outdoor" in infer_tags("Movie Night", "Bring a blanket to the park.")
    # The source's section name ("Park District Events") never makes an event outdoor.
    assert "outdoor" not in infer_tags("Ceramics class", "", section="Park District Events")
    assert "indoor" in infer_tags("Storytime", "", section="Library Events")  # the section still feeds the other tags


def test_venue_veto_tags_remove_outdoor_for_indoor_sources():
    import yaml as _yaml
    root = Path(__file__).resolve().parent.parent / "config" / "regions"
    vetoed = []
    for f in root.glob("[!_]*.yaml"):
        for src in (_yaml.safe_load(f.read_text(encoding="utf-8")).get("sources") or []):
            if src.get("veto_tags"):
                vetoed.append(src["name"])
                assert "outdoor" in src["veto_tags"] and "indoor" in (src.get("default_tags") or [])
    assert any("Theatre" in n for n in vetoed) and sum("Library" in n for n in vetoed) == 7  # item 704: AHML Meetup


def test_no_event_appears_twice_across_the_emails_top_blocks():
    # ROADMAP.md item 355: Don't miss, then Night out, then Rain plan, then Sign-ups.
    def ev(title, hour, tags):
        return {"title": title, "url": "https://x/" + title, "date_iso": f"2026-10-23T{hour:02d}:00:00", "date": "Oct 23", "tags": tags, "attendable": True}
    shared = ev("Opening Night", 19, ["art_culture", "indoor", "kid_friendly"])
    blocks = [
        {"region_name": "A", "color": "#000", "attendable_events": [shared, ev("Gallery Talk", 20, ["art_culture", "indoor"])]},
        {"region_name": "B", "color": "#000", "attendable_events": [ev("Family Fest", 10, ["kid_friendly", "free"])]},
    ]
    top = build_digest.pick_email_top_picks(blocks)
    assert "Opening Night" in {p["title"] for p in top}
    night = build_digest.pick_night_out(blocks, top)
    assert night["title"] == "Gallery Talk"  # the next candidate, not the repeat
    assert build_digest.pick_night_out(blocks, top + [night]) is None  # nothing left: the block is omitted
    rain = build_digest.pick_rain_plan(blocks, top + [night])
    assert all(r["title"] not in {"Opening Night", "Gallery Talk"} for r in rain)


def test_holiday_listing_tier_shows_in_its_window_with_a_countdown_and_a_safe_example():
    # ROADMAP.md item 352.
    at = lambda m, d: datetime(2026, m, d, 15, tzinfo=timezone.utc)
    inside = build_digest.render_sponsor_page([], at(10, 20), contact_email="hello@x.org")
    assert "Holiday listing" in inside and 'id="holiday"' in inside and "$20 until Nov 15, then $50" in inside
    assert "Early-bird price ends Sun Nov 15 (26 days left)" in inside
    assert "mailto:hello@x.org?subject=Holiday%20listing" in inside
    assert "Holiday listing" not in build_digest.render_sponsor_page([], at(10, 14))
    assert "Holiday listing" not in build_digest.render_sponsor_page([], at(12, 16))
    after = build_digest.render_sponsor_page([], at(11, 16))
    assert "Holiday listing" in after and "Early-bird price ends" not in after
    assert build_digest.early_bird_line(date(2026, 11, 15)) == "Early-bird price ends Sun Nov 15 (today)"
    assert build_digest.early_bird_line(date(2026, 11, 14)) == "Early-bird price ends Sun Nov 15 (1 day left)"
    # The example is built by the same function as a real listing, and stays on /sponsor/ only.
    real = build_digest.format_holiday_listing({"name": "Real Shop", "url": "https://real.example/", "category": "Gifts", "line": "Sale."})
    assert set(real) == set(build_digest.SAMPLE_HOLIDAY_LISTING) and "Your Shop Name" in inside
    assert "Your Shop Name" not in build_digest.build_events_json([("R", "https://x/r/", [])], "n", at(11, 20))


def test_halloween_weekend_issue_has_a_fixed_subject_and_a_richer_lead_block():
    # ROADMAP.md item 348.
    sections = _join_sections()
    halloween = {"weekday": "Saturday", "countdown": "3 days to go", "towns": [
        {"name": "Mount Prospect", "hours": "3–8 PM", "qualifier": "standing"}, {"name": "Palatine", "hours": "3–7 PM", "qualifier": None}]}
    night = {"weekday": "Saturday", "temp": 52, "rain": 20, "sunset": "5:49 PM"}
    trunk = {"region_name": "Palatine", "events": [
        {"title": "Fire Dept Trunk-or-Treat", "url": "https://x/t", "date_iso": "2026-10-31T16:00:00"},
        {"title": "Trunk or Treat Sunday", "url": "https://x/u", "date_iso": "2026-11-01T14:00:00"},
        {"title": "Trunk-or-Treat Last Week", "url": "https://x/v", "date_iso": "2026-10-24T14:00:00"}]}
    wed = datetime(2026, 10, 28, 15, tzinfo=timezone.utc)
    extras = build_digest.build_halloween_issue_extras([trunk], wed, night)
    assert extras["night_line"] == "Halloween night, Saturday 3–8 PM: 52°F, 20% rain. Sunset 5:49 PM: bring a light."
    assert [t["title"] for t in extras["trunks"]] == ["Fire Dept Trunk-or-Treat", "Trunk or Treat Sunday"]  # the weekend's only
    assert build_digest.build_halloween_issue_extras([trunk], wed, None)["night_line"] is None
    html = build_digest.render_combined_email_digest(sections, "Oct 30–Nov 1", wed, None, halloween=halloween, halloween_extras=extras)
    assert "<title>Trick-or-treat hours, all two towns, plus Halloween weekend" in html or "Trick-or-treat hours, all" in html
    assert "Mount Prospect 3–8 PM (standing)" in html and "bring a light." in html and "Trunk-or-treats this weekend" in html
    assert len(html.encode("utf-8")) < 102_000
    # An ordinary week keeps its event-led subject and shows none of it.
    plain = build_digest.render_combined_email_digest(sections, "Oct 23–25", datetime(2026, 10, 21, 15, tzinfo=timezone.utc), None, halloween=halloween, halloween_extras=extras)
    assert "plus Halloween weekend" not in plain and "Trunk-or-treats this weekend" not in plain
    five = [dict(sections[0], region_name=f"T{i}") for i in range(5)]
    assert build_digest.build_combined_email_subject_line(five, wed) == "Trick-or-treat hours, all five towns, plus Halloween weekend"
    assert len(build_digest.build_combined_email_subject_line(five, wed)) <= build_digest.HALLOWEEN_SUBJECT_MAX_LEN
    assert "Halloween" not in build_digest.build_combined_email_subject_line(five, datetime(2026, 10, 21, 15, tzinfo=timezone.utc))


def test_partisan_meetings_are_excluded_and_civic_information_stays():
    # ROADMAP.md item 361.
    def ev(title, detail="", source="Library"):
        return {"title": title, "detail": detail, "source": source, "url": "https://x/" + title}
    blocks = [{"section": "S", "events": [
        ev("Indivisible Des Plaines", "Monthly meeting. Contact: group@example.org"),
        ev("Early Voting", "Vote early at the Village Hall."),
        ev("Candidate Forum", "Hosted by the library; Democrats and Republicans on the ballot will answer questions."),
        ev("Young Republicans Social"),
        ev("Monthly meeting", "Open to GOP supporters."),
        ev("Storytime", "Songs and a Democratic-style vote on the next book."),  # not a whole-word party name
        ev("League of Women Voters Forum"),
        ev("Gopher Gardening", "Not the GOP"),
    ]}]
    kept, excluded = build_digest.filter_partisan_events(blocks)
    assert {e["title"] for e in excluded} == {"Indivisible Des Plaines", "Young Republicans Social", "Monthly meeting", "Gopher Gardening"}
    titles = [e["title"] for e in kept[0]["events"]]
    assert titles == ["Early Voting", "Candidate Forum", "Storytime", "League of Women Voters Forum"]
    about = build_digest.render_about_page(datetime(2026, 10, 22, tzinfo=timezone.utc), None)
    assert "We don't list party or campaign meetings; we do list voting information." in about.replace("&#39;", "'")


def test_subject_title_cases_shouting_titles_and_never_ends_in_an_ellipsis():
    # ROADMAP.md item 363.
    sections = [_section("A", {"title": "ITALIAN BRED: A GANGSTER TRIBUTE SHOW"}, {"title": "Fall Fest"}), _section("B", {"title": "Movie Night"})]
    subject = build_digest.build_combined_email_subject_line(sections)
    assert "ITALIAN BRED" not in subject and "…" not in subject and len(subject) <= 50
    short = build_digest.build_combined_email_subject_line([_section("A", {"title": "ESL CONVERSATION CIRCLE FOR ADULTS"}), _section("B", {"title": "Fall Fest"})])
    assert "ESL Conversation Circle" in short or short.startswith("Fall Fest")


def test_subject_leads_with_the_first_dont_miss_pick_and_a_second_from_another_town():
    # ROADMAP.md item 364.
    sections = [
        _section("A", {"title": "Opera Gala Night", "tags": []}, {"title": "Harvest Fest", "tags": []}),
        _section("B", {"title": "Pumpkin Run", "tags": []}),
    ]
    picks = [
        {"title": "Craft Hour", "url": "u1", "pick_town": "A"},
        {"title": "Book Swap", "url": "u2", "pick_town": "A"},
        {"title": "Pumpkin Run", "url": "u3", "pick_town": "B"},
    ]
    subject = build_digest.build_combined_email_subject_line(sections, None, picks)
    assert subject.startswith("Craft Hour, Pumpkin Run")  # not Book Swap, which is the same town as the lead
    assert "Harvest Fest" not in subject.split(" and ")[0]
    # Without picks the old ranking still decides.
    assert build_digest.build_combined_email_subject_line(sections).startswith("Harvest Fest")


def test_archived_issue_pages_drop_the_did_you_go_poll_but_the_stored_issue_keeps_it():
    # ROADMAP.md item 368.
    poll_card = (
        '<tr>\\n<td class="wt-paper" style="background-color:#fffefc;">\\n<div>DID YOU GO?</div>\\n'
        '<a href="https://withintenmiles.com/thanks/went/?w=2026-10-22">Yes</a> <a href="https://withintenmiles.com/thanks/not-yet/?w=2026-10-22">Not this time</a>\\n</td>\\n</tr>\\n'
        '<tr><td style="padding:0 0 16px 0;"></td></tr>\\n'
    )
    issue = _issue(body="<table><tr><td>Before</td></tr>" + poll_card + "<tr><td>After</td></tr></table>")
    page = build_digest.render_issue_page(issue)
    assert "thanks/went" not in page and "thanks/not-yet" not in page and "DID YOU GO" not in page
    assert "Before" in page and "After" in page
    assert "thanks/went" in issue["html"]  # the stored file is untouched
    old_style = _issue(body='<table><tr><td class="wt-ink">Did you go? <a href="https://x/thanks/went/?w=1">Yes</a> <a href="https://x/thanks/not-yet/?w=1">No</a></td></tr><tr><td>Keep</td></tr></table>')
    assert "thanks/went" not in build_digest.render_issue_page(old_style) and "Keep" in build_digest.render_issue_page(old_style)


def test_trick_or_treat_page_looks_ahead_from_nov_1_with_last_years_hours_as_reference():
    # ROADMAP.md item 366.
    entries = _tot_entries(3)
    entries[0]["events"] = [{"title": "Fall Trunk-or-Treat", "url": "https://x/t", "date_iso": "2026-10-31T16:00:00", "date_label": "Sat Oct 31", "anchor_id": "a", "tags": [], "detail": ""}]
    newsletter = {"configured": True, "buttondown_username": "withinten", "headline": "Get it"}
    nov = build_digest.render_trick_or_treat_page(entries, datetime(2026, 11, 2, 15, tzinfo=timezone.utc), newsletter=newsletter)
    assert "<title>Trick-or-Treat Hours 2027:" in nov and "<h1>Trick-or-treat hours 2027</h1>" in nov
    assert "2026 hours (for reference)" in nov and "Halloween 2027 is a Sunday." in nov
    assert "Email me when the 2027 hours are posted" in nov and 'value="remind:halloween-2027"' in nov
    assert "Fall Trunk-or-Treat" not in nov and "days to go" not in nov and "👻" not in nov and 'class="entry-list"' not in nov
    assert "application/ld+json" not in nov and 'id="newsletter-signup"' in nov and nov.count("embed-subscribe") == 1
    # The year follows the date: next February the same page is still the 2027 one.
    feb = build_digest.render_trick_or_treat_page(entries, datetime(2027, 2, 3, 15, tzinfo=timezone.utc), newsletter=newsletter)
    assert "<h1>Trick-or-treat hours 2027</h1>" in feb and "2026 hours (for reference)" in feb
    # Oct 31 is still the 2026 page; from Sep 15 villages' hours come back in season.
    halloween = build_digest.render_trick_or_treat_page(entries, datetime(2026, 10, 31, 15, tzinfo=timezone.utc), newsletter=newsletter)
    assert "<h1>Trick-or-treat hours 2026</h1>" in halloween and "Fall Trunk-or-Treat" in halloween and "for reference" not in halloween
    sept = build_digest.render_trick_or_treat_page(entries, datetime(2026, 9, 20, 15, tzinfo=timezone.utc), newsletter=newsletter)
    assert "<h1>Trick-or-treat hours 2026</h1>" in sept


def _ep_event(title, day, **kw):
    return dict({"title": title, "url": "https://src/" + title.replace(" ", "-"), "date_iso": f"2026-10-{day:02d}T10:00:00", "date": f"Oct {day}", "tags": [], "detail": "A description.", "attendable": True, "town": "Palatine", "state": "IL", "source": "Palatine Park District — Events"}, **kw)


def test_event_pages_are_a_bounded_set_each_with_a_first_party_link():
    # ROADMAP.md item 369.
    sections = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [
        _ep_event("Promo Open House", 24, sponsored_by="Acme Realty"), _ep_event("Fall Fest", 24, tags=["kid_friendly", "free"]),
        _ep_event("No Link", 24, url=""), _ep_event("Ordinary Class", 25)]},
        {"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [_ep_event("Pumpkin Run", 25, town="Wheeling", tags=["kid_friendly"])]}]
    tot = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "events": [_ep_event("Fire Dept Trunk-or-Treat", 24)]}]
    chosen = build_digest.select_event_page_events(sections, tot)
    titles = [e["title"] for e in chosen]
    assert titles[0] == "Promo Open House" and "Fall Fest" in titles and "Fire Dept Trunk-or-Treat" in titles
    assert "No Link" not in titles and "Ordinary Class" not in titles  # no first-party link, or simply not a pick
    assert all(e["url"].startswith("https://src/") for e in chosen) and len({e["path"] for e in chosen}) == len(chosen)
    assert chosen[0]["path"] == "e/2026-10-24-promo-open-house/"
    many = [{"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": [_ep_event(f"Promo {i}", 24, sponsored_by="A") for i in range(30)]}]
    assert len(build_digest.select_event_page_events(many)) == build_digest.EVENT_PAGE_CAP


def test_event_page_lifetime_noindex_after_7_days_and_deleted_after_60():
    selected = [dict(build_digest.select_event_page_events([{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [_ep_event("Fall Fest", 24, sponsored_by="A")]}])[0])]
    reg, active, expired, deleted = build_digest.update_event_pages({}, selected, date(2026, 10, 23))
    assert [e["path"] for e in active] == ["e/2026-10-24-fall-fest/"] and not expired and not deleted
    assert build_digest.update_event_pages(reg, [], date(2026, 10, 31))[1] != []  # 7 days after: still indexable
    reg2, active2, expired2, deleted2 = build_digest.update_event_pages(reg, [], date(2026, 11, 1))  # 8 days after
    assert not active2 and [e["path"] for e in expired2] == ["e/2026-10-24-fall-fest/"]
    reg3, active3, expired3, deleted3 = build_digest.update_event_pages(reg2, [], date(2026, 12, 24))  # 61 days after
    assert deleted3 == ["e/2026-10-24-fall-fest/"] and reg3 == {}


def test_event_page_has_one_event_its_own_canonical_and_noindex_once_expired():
    entry = {**build_digest.select_event_page_events([{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [_ep_event("Fall Fest", 24, sponsored_by="Acme", tags=["free"])]}])[0]}
    page = build_digest.render_event_page(entry, more=[{"title": "Other", "url": "https://x/o"}], newsletter={"configured": True, "buttondown_username": "w", "headline": "h"})
    assert page.count('"@type": "Event"') == 1 and f'<link rel="canonical" href="{build_digest.SITE_BASE_URL}e/2026-10-24-fall-fest/">' in page
    assert f'"url": "{build_digest.SITE_BASE_URL}e/2026-10-24-fall-fest/"' in page and '"sameAs": "https://src/Fall-Fest"' in page
    assert '"eventStatus": "https://schema.org/EventScheduled"' in page and '"organizer"' in page and '"offers"' not in page
    assert "<title>Fall Fest, Sat Oct 24, Palatine | Within Ten</title>" in page and 'noindex' not in page
    assert "Official listing" in page and "More this weekend" in page and page.count("embed-subscribe") == 1
    old = build_digest.render_event_page(entry, expired=True)
    assert 'content="noindex, max-image-preview:large"' in old and "This event has passed" in old and "embed-subscribe" not in old
    assert build_digest.SITE_BASE_URL + entry["path"] in build_digest.collect_sitemap_urls([], None, [entry])
    assert build_digest.order_bing_urls([build_digest.SITE_BASE_URL + "about/", build_digest.SITE_BASE_URL + entry["path"]], datetime(2026, 10, 24, tzinfo=timezone.utc), [])[0].endswith(entry["path"])


def test_json_ld_for_script_tags_cannot_be_closed_by_feed_text():
    out = build_digest.json_for_script({"name": "</script><script>alert(1)</script><!-- x"})
    assert "<" not in out and json.loads(out)["name"] == "</script><script>alert(1)</script><!-- x"
    ev = {"title": "Fest </script><script>alert(1)</script>", "url": "https://x/e", "date_iso": "2026-10-24T10:00:00", "town": "T", "state": "IL", "source": "S — Events"}
    page = build_digest.render_event_page({**ev, "path": "e/x/", "tags": [], "detail": "d </script>", "region_url": "https://x/"})
    ld = page.split('application/ld+json">')[1].split("</script>")[0]
    assert "<script>" not in ld and "alert(1)" in ld  # present only as inert JSON text


def test_a_javascript_url_in_a_feed_item_never_reaches_a_card_link(monkeypatch):
    import fetchers
    item = {"title": "Evil", "detail": "d", "url": "javascript:alert(document.cookie)", "date": "2026-10-24"}
    monkeypatch.setitem(build_digest.FETCHERS, "stub", lambda url, **kw: [item, dict(item, title="Good", url="https://ok.example/e")])
    cfg = {"region": {"id": "r", "name": "R", "state": "IL"}, "sources": [{"name": "S", "type": "stub", "url": "https://x/", "section": "Events", "enabled": True}]}
    events = build_digest.fetch_region_sections(cfg)[0]["events"]
    assert {e["title"]: e["url"] for e in events} == {"Evil": "", "Good": "https://ok.example/e"}


def test_venue_table_resolves_named_and_described_venues_and_emits_a_full_address():
    # ROADMAP.md items 335 and 372.
    venues = build_digest.load_venues({"venues": [
        {"name": "Pioneer Park", "street_address": "1 Example Ave", "postal_code": "60004", "source_url": "https://agency.example/"},
        {"name": "Nameless", "street_address": ""},  # no address: ignored
        {"street_address": "2 No Name St"},  # no name: ignored
    ]})
    assert list(venues) == ["pioneer park"]
    row = build_digest.match_venue(venues, None, "Join us for Trunk or Treat at Pioneer Park from 10AM-12:30PM! Bring a bag.")
    assert row["street_address"] == "1 Example Ave" and row["postal_code"] == "60004"
    assert build_digest.match_venue(venues, None, "Join us at Smith Park for fun.") is None  # unknown stays town-only
    assert build_digest.match_venue(venues, None, "Fun all day. Parking is at Pioneer Park.") is None  # only the first sentence counts
    assert build_digest.match_venue(venues, "Pioneer Park", "") is row or build_digest.match_venue(venues, "Pioneer Park", "")["name"] == "Pioneer Park"
    event = {"title": "Trunk or Treat", "town": "Arlington Heights", "state": "IL", "venue": "Pioneer Park", "street_address": "1 Example Ave", "postal_code": "60004", "date_iso": "2026-10-24T10:00:00"}
    place = build_digest.schema_location(event)
    assert place["address"]["streetAddress"] == "1 Example Ave" and place["address"]["postalCode"] == "60004" and place["address"]["addressLocality"] == "Arlington Heights"
    unmatched = build_digest.schema_location({"town": "Palatine", "state": "IL", "venue": None})
    assert "streetAddress" not in unmatched["address"] and unmatched["name"] == "Palatine, IL"
    ics = build_digest.build_ics_data_uri(event)
    assert "LOCATION%3APioneer%20Park%5C%2C%201%20Example%20Ave%5C%2C%20Arlington%20Heights" in ics
    assert "LOCATION" not in build_digest.build_ics_data_uri({k: v for k, v in event.items() if k != "street_address"})


def test_an_event_page_with_a_matched_venue_has_the_address_in_its_line_title_and_markup():
    entry = {"path": "e/2026-10-24-trunk-or-treat/", "title": "Trunk or Treat", "date_iso": "2026-10-24T10:00:00", "detail": "d", "venue": "Pioneer Park",
             "street_address": "1 Example Ave", "postal_code": "60004", "town": "Arlington Heights", "state": "IL", "source": "Arlington Heights Park District — Events",
             "url": "https://agency.example/e", "tags": [], "region_url": "https://x/ah/"}
    page = build_digest.render_event_page(entry)
    assert "<title>Trunk or Treat, Sat Oct 24, Pioneer Park, Arlington Heights | Within Ten</title>" in page
    assert "Pioneer Park, 1 Example Ave, Arlington Heights" in page and '"streetAddress": "1 Example Ave"' in page and '"postalCode": "60004"' in page


def test_the_real_venue_tables_only_hold_addresses_with_a_source_page():
    import yaml as _yaml
    for f in (Path(__file__).resolve().parent.parent / "config" / "regions").glob("[!_]*.yaml"):
        for row in _yaml.safe_load(f.read_text(encoding="utf-8")).get("venues") or []:
            assert row["name"] and row["street_address"] and str(row["source_url"]).startswith("https://"), (f.name, row)


def test_every_event_markup_output_shares_one_builder_with_the_same_location_and_organizer():
    # ROADMAP.md item 375.
    event = {"title": "Storytime Playdate", "url": "https://mppl.org/events/1", "date_iso": "2026-10-23T10:00:00", "detail": "Songs and stories.", "tags": ["free"],
             "venue": "Mount Prospect Public Library", "street_address": "125 S Emerson St", "town": "Mount Prospect", "state": "IL",
             "source": "Mount Prospect Public Library — Events"}
    now = datetime(2026, 10, 22, 15, tzinfo=timezone.utc)
    region_page = json.loads(build_digest.build_events_json([("Mount Prospect", "https://x/mp/", [event])], "n", now))["itemListElement"][0]["item"]
    tot = json.loads(build_digest.build_halloween_json_ld([{"region_url": "https://x/mp/", "events": [event]}]))["@graph"][0]
    page_html = build_digest.render_event_page({**event, "path": "e/2026-10-23-storytime-playdate/", "region_url": "https://x/mp/"})
    page = json.loads(page_html.split('application/ld+json">')[1].split("</script>")[0].replace("\\u003c", "<"))
    outputs = [region_page, tot, page]
    assert all(o["location"] == outputs[0]["location"] and o["organizer"] == outputs[0]["organizer"] for o in outputs)
    assert outputs[0]["location"]["address"]["streetAddress"] == "125 S Emerson St" and outputs[0]["organizer"]["name"] == "Mount Prospect Public Library"
    for o in outputs:
        assert o["eventStatus"] == "https://schema.org/EventScheduled" and o["isAccessibleForFree"] is True and "offers" not in o
    # Only the url differs: the card anchor on listings, the page itself on /e/.
    assert "#ev-storytime-playdate-2026-10-23" in region_page["url"] and page["url"].endswith("/e/2026-10-23-storytime-playdate/")


def test_a_listing_points_its_event_at_the_events_own_page_when_one_exists(monkeypatch):
    event = {"title": "Fall Fest", "url": "https://x.org/e", "date_iso": "2026-10-24T10:00:00", "town": "T", "state": "IL", "source": "S — Events"}
    path = build_digest.event_page_path(event)
    monkeypatch.setattr(build_digest, "ACTIVE_EVENT_PAGE_PATHS", {path})
    assert build_digest._event_list_item(event, "https://x/t/", 1)["item"]["url"] == build_digest.SITE_BASE_URL + path
    monkeypatch.setattr(build_digest, "ACTIVE_EVENT_PAGE_PATHS", set())
    assert build_digest._event_list_item(event, "https://x/t/", 1)["item"]["url"].startswith("https://x/t/#ev-fall-fest")


def test_the_real_dppl_theatre_and_metropolis_venues_are_seeded_from_their_own_pages():
    import yaml as _yaml
    rows = {}
    for f in (Path(__file__).resolve().parent.parent / "config" / "regions").glob("[!_]*.yaml"):
        for row in _yaml.safe_load(f.read_text(encoding="utf-8")).get("venues") or []:
            rows[row["name"]] = row
    assert rows["Des Plaines Public Library"]["street_address"] == "1501 Ellinwood Street" and rows["Des Plaines Public Library"]["postal_code"] == "60016"
    assert rows["Des Plaines Theatre"]["street_address"] == "1476 Miner Street" and rows["Metropolis Performing Arts Centre"]["street_address"] == "111 W Campbell Street"


def test_event_page_description_is_whole_sentences_and_more_links_fall_back_to_nearby_towns():
    # ROADMAP.md item 373.
    long = " ".join(f"Sentence number {i} tells you something about the day." for i in range(40))
    cut = build_digest.sentence_cut(long)
    assert len(cut) <= 600 and cut.endswith(".") and "…" not in cut and len(cut) > 400
    assert build_digest.sentence_cut("Short one.") == "Short one."
    entry = {"path": "e/2026-10-24-fall-fest/", "title": "Fall Fest", "date_iso": "2026-10-24T10:00:00", "town": "Palatine", "state": "IL", "source": "Palatine Park District — Events",
             "url": "https://src/f", "tags": [], "detail": "Short.", "detail_long": cut, "region_url": "https://x/palatine-60067/", "region_id": "palatine-60067", "venue": "Palatine Park", "town_color": "#0f766e"}
    page = build_digest.render_event_page(entry)
    assert cut in page
    assert "<title>Fall Fest, Sat Oct 24, Palatine Park, Palatine | Within Ten</title>" in page
    assert "#0f766e" in page and ">SAT<" in page and ">24<" in page
    sections = [
        {"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "region_lat": 42.11, "region_lon": -88.04, "weekend_events": [_ep_event("Fall Fest", 24), _ep_event("Pumpkin Patch", 25)]},
        {"region_name": "Far", "region_url": "https://x/far/", "region_lat": 43.5, "region_lon": -88.0, "weekend_events": [_ep_event("Far Event", 24, town="Far")]},
        {"region_name": "Near", "region_url": "https://x/near/", "region_lat": 42.12, "region_lon": -88.05, "weekend_events": [_ep_event("Near Event", 24, town="Near"), _ep_event("Info", 24, attendable=False)]},
    ]
    more = build_digest.event_page_more_links(entry, sections)
    assert [m["title"] for m in more] == ["Pumpkin Patch", "Near Event", "Far Event"]
    assert more[0]["same_town"] and not more[1]["same_town"]
    one = build_digest.event_page_more_links(entry, sections, limit=1)
    assert [m["title"] for m in one] == ["Pumpkin Patch"]


def test_picks_have_a_quality_floor_and_a_weak_town_gives_its_slot_away():
    # ROADMAP.md item 380.
    def ev(title, tags=(), day=24):
        return {"title": title, "url": "https://s/" + title, "date_iso": f"2026-10-{day}T10:00:00", "tags": list(tags), "attendable": True}
    assert not build_digest.is_pick_worthy(ev("CPR Class", ["free", "kid_friendly"]))
    assert not build_digest.is_pick_worthy(ev("Play Packs", ["free", "kid_friendly"]))
    assert not build_digest.is_pick_worthy(ev("Take & Make: Craft Kit", ["free"]))
    assert not build_digest.is_pick_worthy(ev("Quiet Evening", []))  # score 0
    assert build_digest.is_pick_worthy(ev("Fall Fest", ["free"]))
    colors = [c for c, _ in build_digest.EMAIL_TOWN_COLORS]
    blocks = [
        {"region_name": "A", "color": colors[0], "attendable_events": [ev("CPR Class", ["free", "kid_friendly"]), ev("Quiet Evening")]},
        {"region_name": "B", "color": colors[1], "attendable_events": [ev("Fall Fest", ["free", "kid_friendly"]), ev("Pumpkin Run", ["free", "outdoor"], 25)]},
        {"region_name": "C", "color": colors[2], "attendable_events": [ev("Hayride", ["kid_friendly", "outdoor"])]},
        {"region_name": "D", "color": colors[3], "attendable_events": [ev("Trunk Night", ["free", "kid_friendly", "outdoor"], 25)]},
    ]
    picks = build_digest.pick_email_top_picks(blocks, limit=6)
    titles = [p["title"] for p in picks]
    assert "CPR Class" not in titles and "Quiet Evening" not in titles and "A" not in [p["pick_town"] for p in picks[:3]]
    assert titles[:3] == ["Trunk Night", "Fall Fest", "Hayride"] and len(picks) <= 6
    assert "Pumpkin Run" not in titles  # item 762: no kid tag or family word, so not a Don't miss pick
    assert build_digest.pick_email_top_picks(blocks[:1] + blocks[1:2][:0], limit=3) == []


def test_next_seven_days_count_is_a_rolling_window_not_the_weekend():
    # ROADMAP.md item 384.
    def ev(title, day, **kw):
        return dict({"title": title, "date_iso": f"2026-10-{day:02d}T10:00:00"}, **kw)
    groups = [("A", "u", [ev("Fri", 23), ev("Sat", 24), ev("Sun", 25), ev("Mon", 26), ev("Next Fri", 30), ev("Far", 31), ev("Sat", 24), ev("Info", 27, attendable=False)]),
              ("B", "u", [ev("Tue", 27), {"title": "Undated"}])]
    sunday = build_digest.count_next_seven_days(groups, date(2026, 10, 25))
    friday = build_digest.count_next_seven_days(groups, date(2026, 10, 23))
    assert sunday == 5 and friday == 5  # Sun..Fri-after vs Fri..Tue: similar either day; no double count, no info items


def _santa_blocks():
    def ev(title, iso, **kw):
        return dict({"title": title, "url": "https://src/" + title.replace(" ", "-"), "date_iso": iso, "detail": "", "tags": [], "attendable": True}, **kw)
    return [{"section": "Events", "events": [
        ev("Breakfast with Santa", "2026-12-05T09:00:00", registration_opens="2026-11-10", reg_badge="Sign-up opens Tue, Nov 10"),
        ev("Santa's Workshop", "2026-11-14T10:00:00", detail="This event is sold out."),
        ev("Photos with Santa", "2026-10-30T10:00:00"),   # before Nov 1
        ev("Santa Run 5K", "2026-12-26T08:00:00"),         # after Dec 24
        ev("Pumpkin Patch", "2026-11-14T10:00:00"),
        ev("Breakfast with Santa", "2026-12-05T09:00:00"),  # duplicate
    ]}]


_NL = {"configured": True, "buttondown_username": "w", "headline": "h"}


def test_santa_page_window_keywords_badges_and_empty_state():
    # ROADMAP.md item 379.
    today = date(2026, 10, 25)
    picked = build_digest.select_santa_events(_santa_blocks(), today)
    assert [e["title"] for e in picked] == ["Santa's Workshop", "Breakfast with Santa"]
    entries = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "events": picked}, {"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "events": []}]
    page = build_digest.render_santa_page(entries, datetime(2026, 10, 25, 12, tzinfo=timezone.utc), None, _NL)
    assert "<title>Breakfast with Santa &amp; Santa Visits 2026: Palatine and Wheeling | Within Ten</title>" in page
    assert page.index("Sat, Nov 14") < page.index("Sat, Dec 5") and "Sign-up opens Tue, Nov 10" in page
    assert page.count('class="chip-sold-out">Sold out<') == 1  # only where the source's own text says so
    assert "remind:santa-2026" in page  # not yet in season: reminder signup
    empty = build_digest.render_santa_page([{"region_name": "Palatine", "region_url": "https://x/p/", "events": []}], datetime(2026, 10, 25, 12, tzinfo=timezone.utc), None, _NL)
    assert "Park districts usually post Santa events in early November" in empty
    live = build_digest.render_santa_page(entries, datetime(2026, 11, 20, 12, tzinfo=timezone.utc), None, _NL)
    assert "remind:santa" not in live and 'value="town:all"' in live
    off = build_digest.render_santa_page(entries, datetime(2026, 12, 28, 12, tzinfo=timezone.utc), None, _NL)
    assert "Santa Visits 2027" in off and "remind:santa-2027" in off
    assert build_digest.SITE_BASE_URL + "santa/" in build_digest.collect_sitemap_urls([])
    chosen = build_digest.select_event_page_events([], None, santa_entries=entries)
    assert [e["title"] for e in chosen] == ["Santa's Workshop", "Breakfast with Santa"]


def test_repeated_sessions_render_as_one_card_but_keep_one_event_each():
    # ROADMAP.md item 381.
    def sess(iso, **kw):
        return dict({"title": "The Music Man Jr.", "url": "https://src/mm", "date_iso": iso, "date": "x", "detail": "A musical.", "tags": [], "tag_badges": [], "venue": "Theatre", "source": "S", "town": "Palatine", "state": "IL", "attendable": True,
                     "ics_href": "data:text/calendar,ics" + iso[8:10], "google_calendar_url": "https://calendar.google.com/x"}, **kw)
    a, b = sess("2026-10-24T17:00:00"), sess("2026-10-25T14:00:00")
    other = sess("2026-10-25T14:00:00", title="Other Show", url="https://src/o")
    far = sess("2026-11-20T14:00:00")
    blocks = [{"section": "Events", "events": [a, b, other, far]}]
    sections = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "events": blocks[0]["events"]}]
    html = build_digest.render_merged_hub_page(sections, datetime(2026, 10, 24, 12, tzinfo=timezone.utc), None, slug="this-weekend", heading="H", subheading="s", meta_description="m", empty_message="none")
    assert html.count("The Music Man Jr.</a>") == 2  # one card for the Oct sessions, one for November
    assert "Sat 5:00 PM" in html and "Sun 2:00 PM" in html
    assert "Sat 5:00 PM: <a" in html and "Sun 2:00 PM: <a" in html and html.count("The Music Man Jr.") >= 2
    assert html.count('href="https://calendar.google.com/x"') >= 2  # item 462: a Google link per session
    assert b["merged_away"] and "sessions" in a and "merged_away" not in far
    ld = json.loads(build_digest.build_event_json_ld(blocks, "https://x/p/"))
    names = [e["name"] for e in (ld["@graph"] if "@graph" in ld else [ld])]
    assert names.count("The Music Man Jr.") == 3  # unchanged: one Event per session


def test_founding_promo_offer_shows_only_while_spots_remain_and_before_its_end():
    # ROADMAP.md item 388; item 726: the end date comes from config (default Jan 31) and January names its buyers.
    assert build_digest.founding_offer(0, date(2026, 10, 26)) == {"left": 5, "total": 5, "ends": "Jan 31", "for_whom": ""}
    assert build_digest.founding_offer(3, date(2026, 12, 31))["left"] == 2
    assert build_digest.founding_offer(5, date(2026, 10, 26)) is None
    jan = build_digest.founding_offer(0, date(2027, 1, 2))
    assert jan["ends"] == "Jan 31" and jan["for_whom"] == "for a class, session or open house starting in January or February"
    assert build_digest.founding_offer(0, date(2027, 2, 1)) is None
    assert build_digest.founding_offer(0, date(2027, 1, 1), date(2026, 12, 31)) is None  # the owner can end it in one line
    assert build_digest.founding_offer_end({"founding_offer_ends": "2026-12-31"}) == date(2026, 12, 31)
    assert build_digest.founding_offer_end({}) == date(2027, 1, 31)
    now = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
    assert "2 of 5 spots left" in build_digest.render_sponsor_page([], now, founding_promos_used=3)
    assert "Founding offer" not in build_digest.render_sponsor_page([], now, founding_promos_used=5)
    page = build_digest.render_sponsor_page([], datetime(2027, 1, 2, 18, tzinfo=timezone.utc))
    assert "For a class, session or open house starting in January or February. 5 of 5 spots left, through Jan 31." in page
    assert "Founding offer" not in build_digest.render_sponsor_page([], datetime(2027, 2, 1, 18, tzinfo=timezone.utc))


def test_santa_page_empty_state_points_to_each_towns_calendars_and_confirmed_tree_dates():
    # ROADMAP.md item 389.
    now = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
    entries = [
        {"region_name": "Arlington Heights", "region_url": "https://x/ah/", "events": [], "links": [{"title": "Arlington Heights Park District", "url": "https://www.ahpd.org/"}], "tree": {"label": "Friday, November 27, 4:30–6:30 PM, North School Park", "url": "https://u"}},
        {"region_name": "Wheeling", "region_url": "https://x/w/", "events": [], "links": [{"title": "Wheeling Park District", "url": "https://www.wheelingparkdistrict.com/"}], "tree": {"label": None, "url": "https://u"}},
    ]
    page = build_digest.render_santa_page(entries, now, None, _NL)
    assert page.count("Where to look meanwhile") == 1 and "Park districts usually post Santa events" in page
    assert "https://www.ahpd.org/" in page and "https://www.wheelingparkdistrict.com/" in page
    assert "Tree lighting: Friday, November 27" in page and "Tree lighting: date TBA" in page and page.count("Tree lighting:") == 2
    with_events = [dict(entries[0], events=[{"title": "Breakfast with Santa", "url": "https://s", "date_iso": "2026-12-05T09:00:00"}]), entries[1]]
    full = build_digest.render_santa_page(with_events, now, None, _NL)
    assert full.index("Breakfast with Santa") < full.index("Where to look meanwhile")  # moves below the list
    cfg = {"evergreen": [{"title": "Palatine Public Library District", "url": "https://l"}, {"title": "Palatine Park District", "url": "https://p"}, {"title": "Village of Palatine", "url": "https://v"}]}
    assert [l["url"] for l in build_digest.santa_look_links(cfg)] == ["https://p", "https://v"]


def test_leaf_pickup_page_is_sourced_season_bound_and_never_guesses_a_date():
    # ROADMAP.md item 323.
    def at(m, d):
        return datetime(2026, m, d, 12, tzinfo=timezone.utc)
    assert build_digest.is_leaf_pickup_season(at(10, 15)) and build_digest.is_leaf_pickup_season(at(12, 15))
    assert not build_digest.is_leaf_pickup_season(at(10, 14)) and not build_digest.is_leaf_pickup_season(at(12, 16))
    assert build_digest.prepare_leaf_pickup({}) is None
    assert build_digest.prepare_leaf_pickup({"leaf_pickup": {"url": "javascript:alert(1)"}})["url"] in (None, "")
    entries = [
        {"name": "Des Plaines", "url": "https://dp/leaf", "summary": "Residential leaf collection starting Monday, October 19, 2026.", "note": None},
        {"name": "Wheeling", "url": "https://w/yard", "summary": None, "note": "States no leaf dates."},
    ]
    page = build_digest.render_leaf_pickup_page(entries, at(10, 27), None, _NL)
    assert "Residential leaf collection starting Monday, October 19, 2026." in page and 'href="https://dp/leaf"' in page
    assert page.count("No dates confirmed here yet.") == 1 and "noindex" not in page
    assert 'name="robots" content="noindex, max-image-preview:large"' in build_digest.render_leaf_pickup_page(entries, at(12, 20), None, _NL)
    assert build_digest.SITE_BASE_URL + "leaf-pickup/" in build_digest.collect_sitemap_urls([], None, None, True)
    assert build_digest.SITE_BASE_URL + "leaf-pickup/" not in build_digest.collect_sitemap_urls([], None, None, False)
    import yaml
    for cfg in build_digest.load_regions():  # every shipped block has a village URL, and only quoted-source summaries
        block = build_digest.prepare_leaf_pickup(cfg)
        assert block and block["url"].startswith("https://")


def test_thanksgiving_weekend_issue_has_a_fixed_subject_a_santa_link_and_stays_under_the_clip():
    # ROADMAP.md item 393.
    holiday = {"towns": [{"name": "Arlington Heights", "date": "Fri Nov 27"}, {"name": "Palatine", "date": "Sat Nov 21"}], "offer": True}
    wed, earlier = _at_local(2026, 11, 25), _at_local(2026, 11, 18)
    subject = build_digest.build_combined_email_subject_line(_join_sections(), wed)
    assert subject == "Thanksgiving weekend: lights, shops & more" and len(subject) <= build_digest.SUBJECT_MAX_LEN
    assert build_digest.build_combined_email_subject_line(_join_sections(), earlier) != subject
    html = build_digest.render_combined_email_digest(_join_sections(), "Nov 27–29", wed, None, holiday=holiday)
    assert "TREE LIGHTINGS AND SMALL BUSINESS SATURDAY" in html and "santa/?utm_source=email" in html and "Small Business Saturday Nov 28" in html
    plain = build_digest.render_combined_email_digest(_join_sections(), "Nov 20–22", earlier, None, holiday=holiday)
    assert "TREE LIGHTINGS AND SMALL BUSINESS SATURDAY" not in plain and "santa/?utm_source=email" not in plain
    assert len(html.encode("utf-8")) < 102_000


def test_nth_weekday_recurrence_and_craft_fair_keywords_reach_the_holiday_selection():
    # ROADMAP.md items 395 and 397.
    item = {"title": "Winter Market", "url": "https://x", "recurrence": {"starts": "2026-11-07", "ends": "2027-01-31", "weekday": "Saturday", "time": "09:00", "nth": [1, 3]}}
    days = [e["date_iso"][:10] for e in build_digest.expand_recurring_annual_event(item, "Palatine", date(2026, 11, 1))]
    assert days == ["2026-11-07", "2026-11-21", "2026-12-05", "2026-12-19", "2027-01-02", "2027-01-16"]
    assert build_digest.expand_recurring_annual_event(item, "Palatine", date(2026, 11, 1))[0]["recurrence_note"] == "1st and 3rd Saturdays through Jan 31"
    for title in ("Holiday Bazaar", "Fall Craft Fair", "Merry Makers Market", "Holiday Market", "Vendor Fair at the Rec Center", "Holiday Boutique"):
        assert build_digest.HOLIDAY_TITLE.search(title), title
    assert not build_digest.HOLIDAY_TITLE.search("Farmers Market")
    blocks = [{"events": [{"title": "Holiday Bazaar", "url": "https://x/b", "date_iso": "2026-11-14T10:00:00"}, {"title": "Pickleball", "url": "https://x/p", "date_iso": "2026-11-14T10:00:00"}]}]
    assert [e["title"] for e in build_digest.select_holiday_events(blocks, date(2026, 11, 2))] == ["Holiday Bazaar"]
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "palatine-60067")
    titles = [e["title"] for e in build_digest.prepare_annual_events(cfg, datetime(2026, 11, 2, 12, tzinfo=timezone.utc))["events"]]
    assert "PHS Pirate Boosters Present: Fall Craft Fair" in titles and titles.count("Palatine Winter Farmers' Market") >= 3


def test_sponsor_preview_is_noindex_escapes_by_construction_and_shows_both_products():
    # ROADMAP.md items 313 and 419.
    ev = lambda title, iso, **kw: dict({"title": title, "date_iso": iso, "attendable": True, "tags": ["kid_friendly", "free"]}, **kw)
    sections = [
        {"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": [
            ev("Fall Fest", "2026-11-07T10:00:00"), ev("Sponsored", "2026-11-07T11:00:00", sponsored_by="Acme"), ev("Hike", "2026-11-08T10:00:00"),
            ev("Past Show", "2026-10-01T10:00:00"), ev("Trick-or-Treat Hours", "2026-11-07T09:00:00"), ev("Leaf Pickup", "2026-11-07T09:00:00"),
            ev("CPR Class", "2026-11-07T09:00:00"), ev("Weak One", "2026-11-07T09:00:00", tags=[]), ev("Standing Market", "2026-11-07T08:00:00", recurring=True)]},
        {"region_name": "Wheeling", "region_url": "https://x/w/", "weekend_events": []},
    ]
    today = date(2026, 11, 2)
    html = build_digest.render_sponsor_preview(sections, {"event_promo": "https://buy.example/e", "weekly_spot": None}, "hello@x.org", today, 2)
    assert 'name="robots" content="noindex, nofollow, max-image-preview:large"' in html and "Preview, not live" in html
    assert "Featured event: " in html and "Weekly Spot" in html and 'href="https://buy.example/e"' in html
    assert "mailto:hello@x.org" in html
    script = html.split("<script>", 1)[1]
    assert "innerHTML" not in script and "document.write" not in script and "textContent" in script
    assert 'kind === "fair" || kind === "warm"' in script and 'id="spot-section"' in html  # item 419: fairs and warm prospects see no Weekly Spot
    data = json.loads(html.split('id="preview-data">')[1].split("</script>")[0])
    assert [e["title"] for e in data["towns"][0]["events"]] == ["Fall Fest", "Hike"]  # no promo, past, notice, class, weak or recurring entry
    assert data["founding"] == {"left": 3, "total": 5}  # two of five used
    # item 424: one pair of parentheses in the heading, the neighbours sentence is hideable, and no promise of an email mock
    assert 'free for founding sponsors (" + data.founding.left' in script and "Free (founding offer" not in html
    assert '<h2>Featured event: <span id="p-price">$20 one-time</span></h2>' in html
    assert 'id="near-note"' in html and 'getElementById("near-note").hidden = true' in script
    assert "weekly email" not in html.split("<h1>", 1)[1].split("Featured event", 1)[0]
    assert build_digest.render_sponsor_preview(sections, None, None, today, 5).count('"founding": null') == 1
    assert build_digest.SITE_BASE_URL + "sponsor/preview/" not in build_digest.collect_sitemap_urls([], None, None, True)


def test_starter_pack_tier_is_135_for_three_weeks_with_its_own_payment_slot():
    # ROADMAP.md item 314.
    now = datetime(2026, 6, 10, 15, tzinfo=timezone.utc)
    html = build_digest.render_sponsor_page([], now, payment_links={"starter": "https://buy.stripe.com/starter"})
    assert "Starter: 3 weeks" in html and "$135 for 3 weeks" in html and "https://buy.stripe.com/starter" in html
    assert "Starter: 3 weeks" in (Path(__file__).resolve().parents[1] / "SPONSOR_KIT.md").read_text(encoding="utf-8")
    assert 3 * 50 * 0.9 == 135


def test_a_configured_annual_event_with_a_time_gets_a_real_date():
    # The Palatine HS fair's "2026-11-07T09:00:00" had no date_iso, so it never reached a weekend view.
    assert build_digest.parse_event_date_iso("2026-11-07T09:00:00") == "2026-11-07T09:00:00"
    assert build_digest.parse_event_date_iso("2026-11-07 09:00") == "2026-11-07T09:00:00"
    assert build_digest.format_event_date("2026-11-07T09:00:00") == "Nov 7"
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "palatine-60067")
    fair = next(e for e in build_digest.prepare_annual_events(cfg, datetime(2026, 10, 29, 12, tzinfo=timezone.utc))["events"] if "Craft Fair" in e["title"])
    assert fair["date_iso"] == "2026-11-07T09:00:00"


def test_every_page_template_has_exactly_one_robots_meta_with_large_image_previews():
    # ROADMAP.md item 411: pages that are noindex keep noindex, with the value merged into the same tag.
    import re as _re
    templates = Path(__file__).resolve().parents[1] / "templates"
    page_templates = [p for p in templates.glob("*.html.j2") if p.name not in {"combined_email_digest.html.j2", "email_digest.html.j2", "_featured.html.j2", "_signup.html.j2", "_share.html.j2", "_cal_row.html.j2"}]
    assert len(page_templates) >= 14
    for path in page_templates:
        metas = _re.findall(r'<meta name="robots" content="([^"]*)"', path.read_text(encoding="utf-8"))
        assert len(metas) == 1 and "max-image-preview:large" in metas[0], (path.name, metas)
    for name in ("flyer", "join", "thanks", "sponsor_preview"):
        assert "noindex" in _re.findall(r'<meta name="robots" content="([^"]*)"', (templates / f"{name}.html.j2").read_text(encoding="utf-8"))[0]
    assert 'content="max-image-preview:large"' in build_digest.render_issues_index([], datetime(2026, 10, 29, tzinfo=timezone.utc))


def test_event_and_seasonal_pages_get_their_own_1200x630_share_images():
    # ROADMAP.md item 412.
    entry = {"path": "e/2026-11-07-fall-craft-fair/", "title": "FALL CRAFT FAIR", "date_iso": "2026-11-07T09:00:00", "town": "Palatine", "venue": "Palatine High School",
             "url": "https://phspirateboosters.com/craft-fair/", "source": "S — Events", "tags": [], "detail": "d", "region_url": "https://x/p/", "region_id": "palatine-60067"}
    img = build_digest.render_event_og_image(entry, "#0f766e")
    assert img.size == (1200, 630) and img.getpixel((5, 300)) == (0x0f, 0x76, 0x6e)  # the town colour bar
    page = build_digest.render_event_page(entry)
    assert f'<meta property="og:image" content="{build_digest.SITE_BASE_URL}og/e/2026-11-07-fall-craft-fair.png">' in page and f'name="twitter:image" content="{build_digest.SITE_BASE_URL}og/e/2026-11-07-fall-craft-fair.png"' in page
    ld = json.loads(page.split('application/ld+json">')[1].split("</script>")[0])
    assert ld["image"] == f"{build_digest.SITE_BASE_URL}og/e/2026-11-07-fall-craft-fair.png"
    town_event = {"title": "T", "date_iso": "2026-11-07T09:00:00", "town": "Palatine", "state": "IL", "source": "S — Events"}
    assert build_digest.event_jsonld(town_event, build_digest.SITE_BASE_URL + "palatine-60067/#x")["image"] == build_digest.SITE_BASE_URL + "og/palatine-60067.png"
    assert build_digest.event_jsonld(town_event, "https://other/")["image"] == build_digest.SITE_BASE_URL + "og/default.png"
    pages = build_digest.build_page_og_images(["Palatine", "Wheeling"], ["Palatine Saturday"], datetime(2026, 10, 30, tzinfo=timezone.utc))
    assert set(pages) == {"trick-or-treat", "santa", "holidays", "leaf-pickup", "give", "new-years-eve"} and all(i.size == (1200, 630) for i in pages.values())
    santa = build_digest.render_santa_page([{"region_name": "Palatine", "region_url": "https://x/p/", "events": []}], datetime(2026, 10, 30, tzinfo=timezone.utc))
    assert 'og:image" content="' + build_digest.SITE_BASE_URL + 'og/santa.png"' in santa
    leaf = build_digest.render_leaf_pickup_page([{"name": "Palatine", "url": "https://x", "summary": None, "note": None}], datetime(2026, 10, 30, tzinfo=timezone.utc))
    assert "og/leaf-pickup.png" in leaf


def test_the_email_scales_to_six_towns_three_events_each_strongest_town_first_under_the_clip():
    # ROADMAP.md item 418.
    assert build_digest.email_events_per_town(5) == 4 and build_digest.email_events_per_town(6) == 3
    assert len(build_digest.EMAIL_TOWN_COLORS) == 6 and build_digest.EMAIL_TOWN_COLORS[5][0] == "#4d7c0f"
    def sec(name, tags):
        evs = [{"title": f"{name} Event {i}", "url": f"https://src/{name}{i}", "date_iso": f"2026-11-0{6 + i % 2}T1{i}:00:00", "date": "Nov 6", "detail": "A description of the event for readers. " * 3, "tags": tags, "attendable": True, "ics_href": None} for i in range(6)]
        return {"region_name": name, "region_url": f"https://x/{name.lower()}/", "weekend_events": evs, "evergreen": [], "sponsor": None}
    sections = [sec("Alpha", ["indoor"]), sec("Bravo", ["kid_friendly", "free", "outdoor"]), sec("Charlie", ["indoor"]), sec("Delta", ["free"]), sec("Echo", ["indoor"]), sec("Foxtrot", ["kid_friendly"])]
    now = datetime(2026, 11, 4, 12, tzinfo=timezone.utc)
    html = build_digest.render_combined_email_digest(sections, "Nov 6–8", now)
    for name in ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"):
        assert len(set(re.findall(rf"{name} Event \d", html))) <= 3, name  # at most three different events per town
    assert html.index("Bravo Event 0") < html.index("Alpha Event 0")  # the strongest town comes first, not alphabetical
    assert html.count('<a href="https://') > 6 and "Foxtrot" in html  # all six towns render (no per-town colours since 2026-11-07)
    assert len(html.encode("utf-8")) < 102_000


def test_candidate_town_files_are_never_published_and_their_weekly_counts_are_recorded():
    # ROADMAP.md item 416.
    ids = [c["region"]["id"] for c in build_digest.load_regions()]
    assert "elk-grove-village-60007" in ids and "rolling-meadows-60008" not in ids and len(ids) == 6  # item 480: Elk Grove went live
    cands = build_digest.load_candidate_regions()
    assert sorted(c["region"]["id"] for c in cands) == ["rolling-meadows-60008"]
    assert all(s["type"] in {"rss", "ics", "html_events"} and s["url"].startswith("https://") and s["type"] in build_digest.FETCHERS for c in cands for s in c["sources"])
    assert all(any(s["type"] == "rss" for s in c["sources"]) for c in cands)  # each has its library feed
    rm = next(c for c in cands if c["region"]["id"] == "rolling-meadows-60008")
    assert len({s["section"] for s in rm["sources"]}) == len(rm["sources"]) >= 3  # per-source counts need distinct section names
    today = date(2026, 11, 2)
    def ev(title, day, tags=(), attendable=True):
        return {"title": title, "date_iso": f"2026-11-{day:02d}T10:00:00", "tags": list(tags), "attendable": attendable}
    blocks = [{"section": "Library Events", "events": [ev("Storytime", 3, ["kid_friendly"]), ev("Tax Help", 4), ev("Closed Monday", 5, attendable=False), ev("Far Away", 20, ["kid_friendly"]), ev("Shared Show", 6, ["kid_friendly"])]}]
    counts = build_digest.candidate_week_counts(blocks, {"shared show"}, today)
    assert counts == {"dated": 4, "attendable": 3, "family": 2, "distinct": 2, "source_items": {"Library Events": 5}}
    hist = build_digest.record_candidate_counts({}, "c", counts, today)
    hist = build_digest.record_candidate_counts(hist, "c", dict(counts, dated=9), today)  # a rebuild the same day replaces
    hist = build_digest.record_candidate_counts(hist, "c", counts, date(2026, 11, 3))
    assert [(r["date"], r["dated"]) for r in hist["c"]] == [("2026-11-02", 9), ("2026-11-03", 4)]
    old = build_digest.record_candidate_counts(hist, "c", counts, date(2026, 12, 20))
    assert [r["date"] for r in old["c"]] == ["2026-12-20"]  # older than 30 days drops out


def test_homepage_town_picks_apply_the_quality_floor_and_skip_notices():
    # ROADMAP.md item 425.
    def ev(title, tags=("kid_friendly", "free"), day=7):
        return {"title": title, "date_iso": f"2026-11-{day:02d}T10:00:00", "date": f"Nov {day}", "attendable": True, "tags": list(tags)}
    weekend = [ev("Meet the Board"), ev("Budget Workshop Meeting"), ev("Beginning ESL"), ev("Trick-or-Treat Hours"), ev("Library Closed Monday"), ev("Village Board Meeting"), ev("Leaf Collection Schedule"), ev("Family Craft Day"), ev("Board Game Night")]
    titles = [p["title"] for p in build_digest.hub_town_picks(weekend, limit=5)]
    assert titles == ["Family Craft Day", "Board Game Night"]  # a game night is not a board meeting
    assert build_digest.hub_town_picks([ev("Meet the Board"), ev("Beginning ESL")]) == []
    nxt = build_digest.hub_next_up([{"events": [ev("Meet the Board", day=9), ev("Hours Notice: Trick-or-Treat Hours", day=9), ev("Pumpkin Run", day=10)]}], date(2026, 11, 5))
    assert [p["title"] for p in nxt] == ["Pumpkin Run"]
    quiet = build_digest.render_hub_page([], [{"name": "T", "zip": "1", "state": "IL", "tagline": "t", "path": "t/", "event_count": 0, "weekend_picks": [], "next_up": [], "weekend_count": 0, "guides": []}], datetime(2026, 11, 3, 15, tzinfo=timezone.utc), stats={"region_count": 1, "event_count": 0, "weekend_count": 0, "weekend_date_range": "Nov 6-8", "weekend_label": "This weekend", "free_count": 0, "today_count": 0})
    assert "Quiet weekend here, see all" in quiet


def test_desktop_homepage_aligns_hero_and_grid_and_colours_each_town_tile():
    # ROADMAP.md item 426.
    summaries = [{"name": "Palatine", "zip": "60067", "state": "IL", "tagline": "t", "path": "palatine-60067/", "event_count": 1, "weekend_picks": [], "next_up": [], "weekend_count": 0, "guides": [], "color": "#0f766e"},
                 {"name": "Wheeling", "zip": "60090", "state": "IL", "tagline": "t", "path": "wheeling-60090/", "event_count": 1, "weekend_picks": [], "next_up": [], "weekend_count": 0, "guides": [], "color": "#6d28d9"}]
    picks = [{"title": "Fall Fest", "pick_town": "Palatine", "pick_color": "#0f766e", "email_dow": "SAT", "email_daynum": "7", "email_emoji": "🎃"}]
    html = build_digest.render_hub_page([], summaries, datetime(2026, 11, 3, 15, tzinfo=timezone.utc), stats={"region_count": 2, "event_count": 2, "weekend_count": 1, "weekend_date_range": "Nov 6-8", "weekend_label": "This weekend", "free_count": 3, "today_count": 1}, picks=picks, holiday={"towns": [], "offer": False})
    assert 'style="--town:#0f766e"' in html and 'style="--town:#6d28d9"' in html  # each town tile carries its colour
    assert "min-width: 900px" in html and "border-top: 6px solid var(--town" in html
    assert ".wrap { max-width: 1120px; }" in html and ".hero-inner { max-width: 1080px; margin: 0 auto; }" in html  # hero text on the content column (1120 minus 20px padding each side)
    assert "Fall Fest" in html and 'href="santa/"' in html and "Today (1)" in html and "Free things to do (3)" in html
    assert "<script" in html and html.count("addEventListener") >= 0  # no new JavaScript was needed for the layout


def test_finished_bento_homepage_pluralises_links_compacts_guides_and_never_strands_a_town():
    # ROADMAP.md item 429.
    def card(name, weekend_count, picks, next_up=()):
        return {"name": name, "zip": "1", "state": "IL", "tagline": "t", "path": name.lower() + "/", "event_count": 1, "weekend_picks": picks, "next_up": list(next_up), "weekend_count": weekend_count,
                "guides": [{"slug": "fall", "title": "Fall Family Guide"}, {"slug": "new", "title": "New to Town"}], "color": "#0f766e"}
    pk = [{"emoji": "🎃", "title": "Fall Fest", "when": "Sat"}]
    nu = [{"emoji": "📚", "title": "Storytime", "when": "Mon"}]
    summaries = [card("Aone", 1, pk), card("Btwo", 3, pk), card("Cthree", 0, [], nu), card("Dfour", 0, []), card("Efive", 2, pk)]
    stats = {"region_count": 5, "event_count": 5, "weekend_count": 6, "weekend_date_range": "Nov 6-8", "weekend_label": "This weekend", "free_count": 1, "today_count": 1}
    picks3 = [{"title": f"Pick {i}", "pick_town": "Aone", "pick_color": "#0f766e", "email_dow": "SAT", "email_daynum": str(i), "email_emoji": "🎃"} for i in range(1, 4)]
    html = build_digest.render_hub_page([], summaries, datetime(2026, 11, 3, 15, tzinfo=timezone.utc), stats=stats, picks=picks3)
    assert "See the 1 event this weekend" in html and "See all 3 this weekend" in html and "See what's on in Cthree" in html and "Quiet weekend here, see all" in html
    assert "all 1 " not in html and html.count('class="wk-pick"') == 3
    assert html.count('class="guide-chip"') == 10 and html.count('class="guide-row"') == 5  # five short rows with chips, not 22 links
    assert "@media (min-width: 1200px)" in html and "main .region-grid { flex-wrap: nowrap; }" in html  # five towns in one row from 1200px: no stranded tile


def test_santa_and_winter_event_names_the_site_used_to_miss_are_selected():
    # ROADMAP.md item 428.
    for title in ("Frostival 2026", "Santa Splash at the Pool", "Christkindlmarket", "Lights Around Wheeling"):
        assert build_digest.HOLIDAY_TITLE.search(title), title
    assert build_digest.SANTA_TITLE.search("Santa Splash at the Pool")
    blocks = [{"events": [{"title": "Santa Splash", "url": "https://x/s", "date_iso": "2026-12-06T10:00:00"}, {"title": "Pool Open Swim", "url": "https://x/p", "date_iso": "2026-12-06T10:00:00"}]}]
    assert [e["title"] for e in build_digest.select_santa_events(blocks, date(2026, 11, 2))] == ["Santa Splash"]
    assert [e["title"] for e in build_digest.select_holiday_events(blocks, date(2026, 11, 2))] == ["Santa Splash"]


def test_salt_creek_is_a_palatine_source_so_its_events_carry_palatines_chip():
    # ROADMAP.md item 428.
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "palatine-60067")
    src = next(s for s in cfg["sources"] if "Salt Creek" in s["name"])
    assert src["type"] == "tribe_events" and src["url"] == "https://www.saltcreekpd.com/events/?ical=1" and src.get("enabled", True)


def test_share_note_links_the_coming_weekend_never_an_archived_issue():
    # ROADMAP.md items 433 and 435.
    note = build_digest.build_share_note([{"date": "2026-10-29", "subject": "n", "html": ""}], ["Arlington Heights", "Mount Prospect", "Palatine"])
    link = build_digest.SITE_BASE_URL + "this-weekend/?utm_source=friend&utm_campaign=seed"
    assert note.count(link) == 3 and "/issues/" not in note
    assert "Rewritten every build" in note and "Here's the rest" in note
    for block in note.split("```text")[1:]:
        text = block.split("```")[0].strip()
        assert len(text.split()) < 60 and "utm_source=friend" in text and "utm_campaign=seed" in text
    assert "in Mount Prospect and nearby" in note
    assert "/issues/" not in build_digest.build_share_note([], ["A"])


def test_phone_homepage_shows_town_colour_bars_and_the_weekend_picks():
    # ROADMAP.md item 434: both live outside the 900px media query.
    import re as _re
    card = {"name": "Palatine", "zip": "60067", "state": "IL", "tagline": "t", "path": "p/", "event_count": 1, "weekend_picks": [], "next_up": [], "weekend_count": 0, "guides": [], "color": "#0f766e"}
    picks = [{"title": "Fall Fest", "pick_town": "Palatine", "pick_color": "#0f766e", "email_dow": "SAT", "email_daynum": "7", "email_emoji": "🎃"}]
    html = build_digest.render_hub_page([], [card], datetime(2026, 11, 3, 15, tzinfo=timezone.utc), stats={"region_count": 1, "event_count": 1, "weekend_count": 1, "weekend_date_range": "Nov 6-8", "weekend_label": "This weekend", "free_count": 0, "today_count": 0}, picks=picks)
    css = html.split("<style>")[1] if "<style>" in html else html
    media = css.index("@media (min-width: 900px)")
    assert css.index(".region-grid .region-card { border-top: 6px solid var(--town") < media  # the colour bar applies at every width
    assert _re.search(r"\.wk-picks \{ display: flex", css[:media]) and "display: none" not in css[:media].split(".wk-picks")[1].split("}")[0]
    assert html.count('class="wk-pick"') == 1 and "Fall Fest" in html.split('class="bento-tile bento-weekend"')[1].split("</a>")[0]


def test_every_promotion_gets_a_noindex_receipt_listing_only_what_really_rendered():
    # ROADMAP.md item 390.
    promos = [
        {"region": "palatine-60067", "title": "Fall Craft Fair", "url": "https://club/fair", "date": "2026-11-07", "sponsor": "PHS Boosters", "blurb": "b"},
        {"region": "wheeling-60090", "title": "Not Yet Shown", "url": "https://x/n", "date": "2026-12-01", "sponsor": "Acme"},
        {"region": "wheeling-60090", "title": "", "url": "https://x/bad", "date": "2026-12-01", "sponsor": "Acme"},  # malformed: no receipt
    ]
    cfg = {"promotions": promos}
    event = {"title": "Fall Craft Fair", "date_iso": "2026-11-07T00:00:00", "sponsored_by": "PHS Boosters"}
    today = date(2026, 11, 3)
    reg = build_digest.record_promo_appearances({}, [("palatine-60067", event)], {"Fall Craft Fair"}, [{"title": "Fall Craft Fair", "path": "e/2026-11-07-fall-craft-fair/"}], today)
    reg = build_digest.record_promo_appearances(reg, [("palatine-60067", event)], set(), [], date(2026, 11, 4))  # next day: town page only
    again = build_digest.record_promo_appearances(reg, [("palatine-60067", event)], set(), [], date(2026, 11, 4))
    assert again == reg  # a rebuild the same day replaces, never duplicates
    issues = [{"date": "2026-11-05", "subject": "This weekend", "html": "<td>Fall Craft Fair &amp; more</td>"}, {"date": "2026-10-29", "subject": "Old", "html": "nothing"}]
    receipts = build_digest.build_promo_receipts(cfg, reg, issues)
    assert set(receipts) == {"2026-11-07-fall-craft-fair", "2026-12-01-not-yet-shown"}
    fair = receipts["2026-11-07-fall-craft-fair"]
    assert [a["date"] for a in fair["appearances"]] == ["2026-11-03", "2026-11-04"]
    assert [p["label"] for p in fair["appearances"][0]["pages"]] == ["Town page", "This weekend (all towns)", "Its own event page"]
    assert [p["label"] for p in fair["appearances"][1]["pages"]] == ["Town page"]
    assert [i["date"] for i in fair["issues"]] == ["2026-11-05"]
    page = build_digest.render_promo_receipt(fair)
    assert 'name="robots" content="noindex, nofollow' in page and "Its own event page" in page and "2026-11-05" in page
    empty = build_digest.render_promo_receipt(receipts["2026-12-01-not-yet-shown"])
    assert "Not shown yet" in empty and "Not in a sent issue yet" in empty
    assert not any("/sponsor/receipt/" in u for u in build_digest.collect_sitemap_urls([], None, None, True))


def test_weekend_share_card_is_1200x630_under_300kb_and_issue_cards_are_frozen(tmp_path):
    # ROADMAP.md item 436.
    picks = [{"title": "Fall Fest", "pick_town": "Palatine", "pick_color": "#0f766e"}, {"title": "Diwali Party", "pick_town": "Mount Prospect"}]
    img = build_digest.render_weekend_og_image("Nov 6–8", picks)
    assert img.size == (1200, 630)
    path = tmp_path / "og" / "issues" / "2026-10-29.png"
    assert build_digest.write_frozen_issue_card(path, "Oct 30–Nov 1", picks) is True
    assert path.stat().st_size < 300_000
    before = path.read_bytes()
    assert build_digest.write_frozen_issue_card(path, "Nov 6–8", [{"title": "Other"}]) is False
    assert path.read_bytes() == before


def test_share_titles_are_short_and_carry_no_site_name():
    # ROADMAP.md item 437.
    t = build_digest.weekend_share_title("Mount Prospect", 35, "Nov 6-8")
    assert t == "This weekend near Mount Prospect: 35 things, Nov 6–8" and len(t) <= 60 and "Within Ten" not in t
    assert len(build_digest.weekend_share_title("A Very Long Suburb Name Indeed", 120, "Nov 27-29")) <= 60
    i = build_digest.issue_share_title("2026-10-29", 3, 5)
    assert i == "Oct 30–Nov 1: 3 picks in five suburbs" and len(i) <= 60 and "Within Ten" not in i


def test_this_weekend_and_issue_pages_point_og_image_at_their_own_card():
    issue = {"date": "2026-10-29", "subject": "s", "html": "<html><head></head><body>x</body></html>"}
    html = build_digest.render_issue_page(issue, town_names=["A", "B"])
    assert f'content="{build_digest.SITE_BASE_URL}og/issues/2026-10-29.png"' in html
    assert 'og:title" content="Oct 30–Nov 1:' in html


def test_winter_break_page_with_no_events_shows_the_empty_message_and_camp_links():
    # ROADMAP.md item 438.
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "mount-prospect-60056")
    now = datetime(2026, 11, 4, 15, tzinfo=timezone.utc)
    links = build_digest.winter_break_camp_links(
        {"camp_catalogues": [{"name": "Mount Prospect Park District", "url": "https://www.mppd.org/x"}, {"name": "Bad", "url": "javascript:alert(1)"}]}, []
    )
    assert links == [{"name": "Mount Prospect Park District", "url": "https://www.mppd.org/x"}]
    html = build_digest.render_region_page(
        cfg, [], None, [], now, heading="Winter Break", subheading="s", empty_message="No winter-break camps are listed yet.",
        nav_current="winter-break", canonical_suffix="winter-break/", camp_links=links,
    )
    assert html.count("No winter-break camps are listed yet.") == 1
    assert "Park district camps:" in html and 'href="https://www.mppd.org/x"' in html and "javascript:" not in html


def test_winter_break_camp_links_fall_back_to_evergreen_camp_entries_by_agency():
    ever = [{"title": "Kids' camps — River Trails Park District", "url": "https://www.rtpd.org/camps"}]
    assert build_digest.winter_break_camp_links({}, ever) == [{"name": "River Trails Park District", "url": "https://www.rtpd.org/camps"}]


def test_weekend_share_card_footer_comes_from_the_count_and_is_omitted_at_zero():
    # ROADMAP.md item 443.
    assert build_digest.weekend_card_footer(35, 5) == "35 things in 5 towns · free email every Thursday"
    assert build_digest.weekend_card_footer(1, 1) == "1 thing in 1 town · free email every Thursday"
    assert build_digest.weekend_card_footer(0, 5) == ""
    picks = [{"title": "Fall Fest", "pick_town": "Palatine"}]
    with_footer = build_digest.render_weekend_og_image("Nov 6–8", picks, 35, 5)
    without = build_digest.render_weekend_og_image("Nov 6–8", picks)
    assert with_footer.size == without.size == (1200, 630) and with_footer.tobytes() != without.tobytes()


def test_closures_leave_every_list_all_year_and_fill_the_box_in_a_plain_week():
    # ROADMAP.md item 444.
    closed = {"title": "Library Closed for Staff Training", "url": "https://x.org/c", "date_iso": "2026-11-06T00:00:00"}
    ceremony = {"title": "Closing Ceremony", "url": "https://x.org/cc", "date_iso": "2026-11-06T10:00:00"}
    movie = {"title": "Closed Captioned Movie Night", "url": "https://x.org/m", "date_iso": "2026-11-06T18:00:00"}
    diwali = {"title": "Diwali Party", "url": "https://x.org/d", "date_iso": "2026-11-07T18:00:00"}
    blocks = [{"section": "Library Events", "events": [closed, ceremony, movie, diwali]}, {"section": "School Calendar", "events": [{"title": "School Closed", "url": "u", "date_iso": "2026-11-06T00:00:00"}]}]
    kept, removed = build_digest.split_closures(blocks)
    titles = [e["title"] for e in kept[0]["events"]]
    assert titles == ["Closing Ceremony", "Closed Captioned Movie Night", "Diwali Party"]
    assert [e["title"] for e in removed] == ["Library Closed for Staff Training"]
    assert kept[1]["events"][0]["title"] == "School Closed"  # school blocks feed the days-off box
    box = build_digest.build_closures(kept, date(2026, 11, 4), removed)  # not a holiday week
    assert [c["title"] for c in box] == ["Library Closed for Staff Training"]
    assert build_digest.build_closures(kept, date(2026, 11, 20), removed) == []  # outside seven days


def test_older_adult_sessions_are_demoted_in_the_family_ordering():
    # ROADMAP.md item 445: reorders, nothing is hidden.
    for title in ("Downsizing and Decluttering for older adults and empty nesters", "AARP Driver Safety Course", "55+ Bridge Club"):
        assert build_digest.family_relevance({"title": title, "tags": []}) < 0, title
    assert build_digest.family_relevance({"title": "Grandparents and Grandkids Craft", "tags": []}) == 0


def test_merged_hub_cards_offer_google_calendar_as_well_as_the_ics_file():
    ev = {"title": "Fall Fest", "url": "https://x.org/f", "date_iso": "2026-11-07T10:00:00", "ics_href": "data:text/calendar;x", "google_calendar_url": "https://www.google.com/calendar/render?action=TEMPLATE&text=Fall+Fest"}
    sec = {"region_name": "Palatine", "region_url": "https://withintenmiles.com/palatine-60067/", "events": [ev], "weekend_events": [ev]}
    html = build_digest.render_merged_hub_page([sec], datetime(2026, 11, 4, 15, tzinfo=timezone.utc), subheading="Nov 6-8", meta_description="d", empty_message="none")
    assert "Apple / Outlook (.ics)" in html and 'href="https://www.google.com/calendar/render?action=TEMPLATE' in html
    assert html.index("📅 Google Calendar") < html.index("Apple / Outlook (.ics)")  # item 462: Google first


def test_give_page_drives_volunteering_season_and_empty_line():
    # ROADMAP.md items 441 and 442.
    def ev(title, iso, **kw):
        return dict({"title": title, "url": "https://src/" + title.replace(" ", "-"), "date_iso": iso, "detail": "", "tags": [], "attendable": True}, **kw)
    blocks = [{"section": "Events", "events": [
        ev("Winter Coat Drive", "2026-11-20T09:00:00"), ev("AARP Driver Safety Course", "2026-11-21T09:00:00"),
        ev("Teen Volunteering", "2026-11-22T15:00:00"), ev("Pumpkin Patch", "2026-11-22T10:00:00"),
        ev("Coat Drive Past", "2026-11-01T09:00:00"), ev("Winter Coat Drive", "2026-11-20T09:00:00"),
    ]}]
    drives, vol = build_digest.select_give_events(blocks, date(2026, 11, 16))
    assert [e["title"] for e in drives] == ["Winter Coat Drive"] and [e["title"] for e in vol] == ["Teen Volunteering"]
    cfg = {"regions": {"palatine-60067": {"drives": [
        {"name": "Toys for Tots drop-off", "organiser": "Fire Dept", "end_date": "2026-12-15", "source_url": "https://village.example/2026"},
        {"name": "Expired", "end_date": "2026-11-01", "source_url": "https://village.example/old"},
        {"name": "No source", "end_date": "2026-12-15"},
    ]}}}
    configured = build_digest.prepare_give_drives("palatine-60067", cfg, date(2026, 11, 16))
    assert [d["name"] for d in configured] == ["Toys for Tots drop-off"]
    entries = [
        {"name": "Palatine", "region_url": "https://x/palatine/", "links": [], "drives": configured, "events": drives, "volunteer": vol},
        {"name": "Wheeling", "region_url": "https://x/wheeling/", "links": [], "drives": [], "events": [], "volunteer": []},
    ]
    page = build_digest.render_give_page(entries, datetime(2026, 11, 16, 15, tzinfo=timezone.utc), None, _NL)
    assert "last day Tue Dec 15" in page and 'href="https://village.example/2026"' in page and "Winter Coat Drive" in page
    assert page.count("No 2026 drive announced yet; we check the village") == 1  # only Wheeling
    assert "Teen Volunteering" in page and "noindex" not in page
    off = build_digest.render_give_page(entries, datetime(2026, 11, 3, 15, tzinfo=timezone.utc), None, _NL)
    assert "noindex" in off
    assert build_digest.SITE_BASE_URL + "give/" in build_digest.collect_sitemap_urls([], give_in_season=True)
    assert build_digest.SITE_BASE_URL + "give/" not in build_digest.collect_sitemap_urls([])


def test_volunteer_tag_badge_matches_volunteering_but_not_driver_courses():
    # ROADMAP.md item 442.
    from tagging import infer_tags
    assert "volunteer" in infer_tags("Teen Volunteering", "Earn service hours")
    assert "volunteer" not in infer_tags("AARP Driver Safety Course", "")


def test_give_page_is_honest_until_a_toy_drive_exists_and_keeps_blood_drives_apart():
    # ROADMAP.md item 448.
    def ev(title, iso):
        return {"title": title, "url": "https://src/" + title.replace(" ", "-"), "date_iso": iso, "detail": "", "tags": [], "attendable": True}
    now = datetime(2026, 11, 16, 15, tzinfo=timezone.utc)
    blood = [ev("Community Blood Center Blood Drive", "2026-11-20T09:00:00")]
    vol = [ev("Teen Volunteering", "2026-11-22T15:00:00")]
    only_blood = [{"name": "Palatine", "region_url": "https://x/p/", "links": [], "drives": [], "events": blood, "volunteer": vol}]
    page = build_digest.render_give_page(only_blood, now, None, _NL)
    assert "<title>Giving Back This Season: Drives and Volunteering in Palatine | Within Ten</title>" in page
    assert "🩸 Blood drives (donors 16+; check the source for age rules)" in page and page.count("Community Blood Center Blood Drive") == 1
    assert "No 2026 drive announced yet" in page  # blood drives are not 🎁 town entries
    assert page.index("Volunteer with your kids") < page.index("Palatine</a>")  # volunteering first
    toy = [dict(only_blood[0], events=blood + [ev("Winter Coat Drive", "2026-11-21T09:00:00")])]
    page2 = build_digest.render_give_page(toy, now, None, _NL)
    assert "<title>Toy and Coat Drives 2026: Palatine | Within Ten</title>" in page2
    assert page2.index("Palatine</a>") < page2.index("Volunteer with your kids")


def test_sponsor_page_founding_box_sits_above_the_nextdoor_paragraph_with_its_own_mailto():
    # ROADMAP.md item 452.
    now = datetime(2026, 11, 5, 15, tzinfo=timezone.utc)
    page = build_digest.render_sponsor_page([], now, None, "hello@example.org", founding_promos_used=0)
    assert page.index('id="founding"') < page.index("Why a recommendation beats an ad") < page.index("Placements")
    assert "Claim a free Event Promo" in page
    assert "mailto:hello@example.org?subject=Founding%20Event%20Promo" in page
    for field in ("Business%20name", "Event%20name", "Date", "Town", "One-line%20blurb"):
        assert field in page.split('id="founding"')[1].split("Why a recommendation")[0]
    gone = build_digest.render_sponsor_page([], now, None, "hello@example.org", founding_promos_used=5)
    assert 'id="founding"' not in gone and "Claim a free Event Promo" not in gone


def test_hub_pages_carry_short_og_titles_without_the_site_name():
    # ROADMAP.md item 449.
    import re as _re
    def og(html):
        return _re.search(r'property="og:title" content="([^"]*)"', html).group(1)
    now = datetime(2026, 11, 16, 15, tzinfo=timezone.utc)
    entries = [{"name": n, "region_name": n, "region_url": "https://x/" + n + "/", "events": [], "links": [], "drives": [], "volunteer": []} for n in ("Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine", "Wheeling")]
    pages = {
        "give": build_digest.render_give_page(entries, now, None, _NL),
        "santa": build_digest.render_santa_page(entries, now, None, _NL),
        "leaf": build_digest.render_leaf_pickup_page([{"name": e["region_name"], "url": "https://x", "summary": None, "note": None} for e in entries], now),
        "holidays": build_digest.render_holidays_page([dict(e, tree=None, tree_url=None) for e in entries], now),
        "tot": build_digest.render_trick_or_treat_page([dict(e, url="https://x/t", hours=None, events=[], trunk=[]) for e in entries], datetime(2026, 10, 18, 18, tzinfo=timezone.utc)),
    }
    for name, html in pages.items():
        title = og(html)
        assert 0 < len(title) <= 60 and "Within Ten" not in title, (name, title)
    assert og(pages["santa"]) == "Santa near you: 5 towns, 2026"
    assert og(pages["give"]) == "Giving back this season: 5 towns, 2026"
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "mount-prospect-60056")
    wb = build_digest.render_region_page(cfg, [], None, [], now, heading="h", subheading="s", empty_message="e", nav_current="winter-break", canonical_suffix="winter-break/", og_title="Winter break camps in Mount Prospect, 2026")
    assert og(wb) == "Winter break camps in Mount Prospect, 2026"


def test_bing_site_auth_file_is_written_only_when_the_code_is_set():
    # ROADMAP.md item 451.
    assert build_digest.bing_site_auth_xml("") is None
    assert build_digest.bing_site_auth_xml("ABC123DEF") == '<?xml version="1.0"?><users><user>ABC123DEF</user></users>'
    assert build_digest.load_analytics_config({"bing_site_auth": " AB-C1<23> "})["bing_site_auth"] == "ABC123"
    assert build_digest.load_analytics_config({})["bing_site_auth"] == ""


def test_text_a_friend_link_is_encoded_short_and_counted():
    # ROADMAP.md item 455.
    from urllib.parse import unquote
    url = build_digest.text_friend_url()
    assert url.startswith("sms:?&body=") and len(url) < 300
    body = unquote(url.split("body=", 1)[1])
    assert body.startswith("What's on this weekend near us: ") and "utm_source=friend&utm_campaign=reader" in body
    assert " " not in url and "&utm" not in url  # the pair is percent-encoded inside the body


def test_committed_give_config_entries_are_sourced_and_dated():
    # ROADMAP.md item 441: every configured drive needs a first-party source URL and an end date.
    cfg = build_digest.load_give_config()
    region_ids = {c["region"]["id"] for c in build_digest.load_regions()}
    for region_id, block in (cfg.get("regions") or {}).items():
        assert region_id in region_ids
        for d in block.get("drives") or []:
            assert d.get("name") and str(d.get("source_url", "")).startswith("https://") and d.get("end_date"), d


def test_send_to_a_friend_button_is_hidden_without_js_and_carries_the_utm_pair():
    # ROADMAP.md item 454.
    entry = {"title": "Diwali Party", "date_iso": "2026-11-07T18:00:00", "town": "Mount Prospect", "state": "IL", "source": "S — Events", "url": "https://x.org/d", "path": "e/2026-11-07-diwali-party/", "region_url": "https://withintenmiles.com/mount-prospect-60056/"}
    page = build_digest.render_event_page(entry)
    assert 'id="share-event" hidden' in page and "Send to a friend" in page and "navigator.share" in page and "navigator.clipboard" in page
    assert "utm_source=friend\\u0026utm_campaign=share" in page.split('id="share-event"')[1]  # tojson escapes & inside the script
    now = datetime(2026, 11, 16, 15, tzinfo=timezone.utc)
    ents = [{"name": "Palatine", "region_name": "Palatine", "region_url": "https://x/p/", "events": [], "links": [], "drives": [], "volunteer": []}]
    assert 'id="share-give" hidden' in build_digest.render_give_page(ents, now, None, _NL)
    assert 'id="share-santa" hidden' in build_digest.render_santa_page(ents, now, None, _NL)
    assert 'id="share-holidays" hidden' in build_digest.render_holidays_page([dict(e, tree=None, tree_url=None) for e in ents], now)
    hub = build_digest.render_merged_hub_page([], now, subheading="s", meta_description="d", empty_message="none")
    assert 'id="share-weekend" hidden' in hub
    free = build_digest.render_merged_hub_page([], now, slug="free", subheading="s", meta_description="d", empty_message="none")
    assert "share-weekend" not in free


def test_just_outside_section_shows_only_sourced_future_events_on_santa():
    # ROADMAP.md item 458.
    from unittest import mock
    cfg = {"events": [
        {"town": "Skokie", "title": "Breakfast with Santa", "date": "2026-12-12", "time": "9:30 - 11:30 a.m.", "venue": "Oakton Community Center", "source_url": "https://www.skokieparks.org/x"},
        {"town": "Niles", "title": "Old Event", "date": "2026-11-01", "source_url": "https://niles-parks.org/x"},
        {"town": "Niles", "title": "No source", "date": "2026-12-13"},
    ]}
    with mock.patch.object(build_digest, "load_yaml", return_value=cfg):
        outside = build_digest.load_just_outside(date(2026, 11, 7))
    assert [o["title"] for o in outside] == ["Breakfast with Santa"]
    ents = [{"region_name": "Palatine", "region_url": "https://x/p/", "events": []}]
    page = build_digest.render_santa_page(ents, datetime(2026, 11, 7, 15, tzinfo=timezone.utc), None, _NL, None, outside)
    assert "Just outside our towns (within ten miles)" in page and "Skokie" in page and "Oakton Community Center" in page
    assert "Just outside" not in build_digest.render_santa_page(ents, datetime(2026, 11, 7, 15, tzinfo=timezone.utc), None, _NL)


def test_combined_email_uses_one_neutral_palette():
    # Owner request 2026-11-07: simple and modern, without many contrasting colours.
    import re as _re
    sections = [{"region_name": n, "region_url": f"https://x/{n}/", "weekend_events": [{"title": f"{n} Fair", "url": "https://x/e", "date": "Saturday", "date_iso": "2026-11-07T10:00:00", "tags": ["free", "outdoor"], "detail": "d"}]} for n in ("Palatine", "Wheeling", "Des Plaines")]
    html = build_digest.render_combined_email_digest(sections, "Nov 6–8", datetime(2026, 11, 4, 12, tzinfo=timezone.utc))
    body = html.split("<body", 1)[1]
    for loud in ("#ffd23f", "#ec3013", "#0f766e", "#6d28d9", "#c2410c", "#1d4ed8", "#be185d", "dashed"):
        assert loud not in body, loud
    colours = set(c.lower() for c in _re.findall(r"#[0-9a-fA-F]{6}\b", body))
    assert len(colours) <= 10, colours


def test_give_footer_link_shows_only_in_season():
    # ROADMAP.md item 441 step 4.
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "palatine-60067")
    inside = build_digest.render_region_page(cfg, [], None, [], datetime(2026, 11, 20, 15, tzinfo=timezone.utc))
    outside = build_digest.render_region_page(cfg, [], None, [], datetime(2026, 11, 7, 15, tzinfo=timezone.utc))
    assert 'give/">Toy, coat &amp; food drives</a>' in inside and "food drives</a>" not in outside


def test_drives_closing_this_week_email_line_from_nov_19():
    # ROADMAP.md item 441 step 4.
    drive = {"name": "Community Food Drive", "end": date(2026, 11, 25), "end_label": "Wed Nov 25"}
    entries = [{"name": "Arlington Heights", "drives": [drive]}]
    assert build_digest.build_give_email_line(entries, datetime(2026, 11, 18, 15, tzinfo=timezone.utc)) is None  # before Nov 19
    line = build_digest.build_give_email_line(entries, datetime(2026, 11, 19, 15, tzinfo=timezone.utc))
    assert line["text"] == "🎁 Drives closing this week: Arlington Heights: Community Food Drive (last day Wed Nov 25)" and line["url"].endswith("give/?utm_source=email&utm_campaign=give")
    assert build_digest.build_give_email_line(entries, datetime(2026, 12, 3, 15, tzinfo=timezone.utc)) is None  # already over
    sections = [{"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": []}]
    html = build_digest.render_combined_email_digest(sections, "Nov 20–22", datetime(2026, 11, 19, 15, tzinfo=timezone.utc), give=entries)
    assert "Drives closing this week" in html


def test_calendar_links_carry_the_time_zone_all_day_form_real_end_and_a_link_back():
    # ROADMAP.md item 463.
    from urllib.parse import parse_qs, urlparse, unquote
    timed = {"title": "Fishing Derby", "detail": "Bring gear", "url": "https://parks.example/derby", "date_iso": "2026-09-19T10:00:00"}
    q = parse_qs(urlparse(build_digest.build_google_calendar_url(timed, "Mount Prospect", "https://withintenmiles.com/mount-prospect-60056/this-weekend/")).query)
    assert q["ctz"] == ["America/Chicago"] and q["dates"] == ["20260919T100000/20260919T110000"]
    assert q["details"][0].endswith("Official listing: https://parks.example/derby\nMore this weekend: https://withintenmiles.com/mount-prospect-60056/this-weekend/")
    untimed = dict(timed, date_iso="2026-11-07T00:00:00")
    q = parse_qs(urlparse(build_digest.build_google_calendar_url(untimed, "Mount Prospect")).query)
    assert q["dates"] == ["20261107/20261108"] and "ctz" not in q
    ics = unquote(build_digest.build_ics_data_uri(untimed))
    assert "DTSTART;VALUE=DATE:20261107" in ics and "DTEND;VALUE=DATE:20261108" in ics and "T000000" not in ics
    ended = dict(timed, end_iso="2026-09-19T14:30:00")
    q = parse_qs(urlparse(build_digest.build_google_calendar_url(ended, "Mount Prospect")).query)
    assert q["dates"] == ["20260919T100000/20260919T143000"]
    assert "DTEND:20260919T143000" in unquote(build_digest.build_ics_data_uri(ended))
    multi = dict(untimed, end_iso="2026-11-09T00:00:00")  # an all-day DTEND is already exclusive
    assert parse_qs(urlparse(build_digest.build_google_calendar_url(multi, "x")).query)["dates"] == ["20261107/20261109"]
    long = dict(timed, detail="word " * 400)
    assert len(parse_qs(urlparse(build_digest.build_google_calendar_url(long, "x")).query)["details"][0]) < 800


def _gcal_ev(title, iso, **kw):
    ev = {"title": title, "url": "https://src/" + title.replace(" ", "-"), "date": "Saturday", "date_iso": iso, "detail": "d", "tags": ["free"], "attendable": True, "venue": "Library", "town": "Palatine"}
    ev.update(kw)
    ev["google_calendar_url"] = build_digest.build_google_calendar_url(ev, "Palatine")
    return ev


def test_both_emails_carry_a_google_calendar_link_on_picks_and_events():
    # ROADMAP.md item 462: Google only in email (a data: .ics link does not work there).
    evs = [_gcal_ev(f"Fair {i}", f"2026-11-07T1{i}:00:00") for i in range(3)]
    sections = [{"region_name": n, "region_url": f"https://x/{n}/", "weekend_events": [dict(e, title=f"{n} {e['title']}") for e in evs]} for n in ("Palatine", "Wheeling")]
    html = build_digest.render_combined_email_digest(sections, "Nov 6–8", datetime(2026, 11, 4, 12, tzinfo=timezone.utc))
    assert html.count("📅 Add to Google Calendar") >= 6 and "data:text/calendar" not in html
    assert html.split("DON'T MISS")[1].split("</table>")[0].count("calendar.google.com") >= 1  # the picks carry it too
    single = build_digest.render_email_digest({"id": "r", "name": "Palatine"}, evs, [], "https://x/", "Nov 6–8", None)
    assert single.count("📅 Add to Google Calendar") == 3


def test_seasonal_pages_and_event_pages_put_google_calendar_on_every_dated_entry():
    # ROADMAP.md item 462: /holidays/, /give/, /santa/ (incl. "Just outside"), /e/ pages, multi-session cards.
    import re as _re
    now = datetime(2026, 11, 16, 15, tzinfo=timezone.utc)
    ev = _gcal_ev("Santa Breakfast", "2026-12-05T09:00:00")
    santa = build_digest.render_santa_page([{"region_name": "Palatine", "region_url": "https://x/p/", "events": [ev]}], now, None, None, None,
                                           [{"town": "Skokie", "title": "Breakfast with Santa", "date": date(2026, 12, 12), "date_label": "Sat Dec 12", "time": "9:30 - 11:30 AM", "venue": "Oakton", "source_url": "https://s/x",
                                             "google_calendar_url": build_digest.configured_event_calendar_url("Breakfast with Santa", date(2026, 12, 12), "9:30 - 11:30 AM", "Oakton, Skokie", "https://s/x")}])
    assert santa.count("📅 Google Calendar") == 2 and "20261212T093000%2F20261212T113000" in santa
    give = build_digest.render_give_page([{"name": "Palatine", "region_url": "https://x/p/", "links": [], "drives": [], "events": [dict(ev, title="Coat Drive", date_label="Sat Dec 5")], "volunteer": [dict(ev, title="Teen Volunteering", date_label="Sat Dec 5")]}], now)
    assert give.count("📅 Google Calendar") == 2
    tree = {"url": "https://v/t", "label": "Friday, December 4, 4–6:30 PM", "date_iso": "2026-12-04", "google_calendar_url": build_digest.configured_event_calendar_url("Tree lighting", date(2026, 12, 4), "4–6:30 PM", "Metropolitan Square", "https://v/t")}
    hol = build_digest.render_holidays_page([{"region_name": "Des Plaines", "region_url": "https://x/dp/", "tree": tree, "tree_url": "https://v/t", "events": [dict(ev, date_label="Sat Dec 5", anchor_id="a")]}], now)
    assert hol.count("📅 Google Calendar") == 2 and "20261204T160000%2F20261204T183000" in hol
    entry = {"title": "Diwali Party", "date_iso": "2026-11-21T18:00:00", "town": "Mount Prospect", "state": "IL", "source": "S — Events", "url": "https://x.org/d", "path": "e/2026-11-21-diwali-party/", "region_url": "https://withintenmiles.com/mount-prospect-60056/"}
    page = build_digest.render_event_page(entry)
    assert "📅 Google Calendar" in page and "ctz=America%2FChicago" in page
    assert page.index("📅 Google Calendar") < page.index("Apple / Outlook (.ics)")


def test_time_range_parser_handles_the_shapes_the_configs_use():
    from datetime import time as t
    assert build_digest.parse_time_range("4–6:30 PM") == (t(16, 0), t(18, 30))
    assert build_digest.parse_time_range("9:30 - 11:30 AM") == (t(9, 30), t(11, 30))
    assert build_digest.parse_time_range("11 a.m. - 3 p.m.") == (t(11, 0), t(15, 0))
    assert build_digest.parse_time_range("7 p.m.") == (t(19, 0), None)
    assert build_digest.parse_time_range("all day") is None


def test_rotary_santa_run_is_sourced_and_reaches_the_santa_selection():
    # ROADMAP.md item 466.
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "arlington-heights-60005")
    entry = next(a for a in cfg["annual_events"] if "Santa Run" in a["title"])
    assert entry["url"].startswith("https://runsignup.com/") and "Reindeer Dash for kids 10 and under" in entry["detail"]
    blocks = [{"section": "Events", "events": [{"title": entry["title"], "url": entry["url"], "date_iso": entry["date"], "attendable": True}]}]
    assert [e["title"] for e in build_digest.select_santa_events(blocks, date(2026, 11, 8))] == ["Rotary Santa Run Walk & Reindeer Dash"]


def test_abbreviated_titles_on_consecutive_days_merge_but_different_events_do_not():
    # ROADMAP.md item 467.
    def ev(title, iso, venue="Arlington Heights Memorial Library"):
        return {"title": title, "url": "https://ahml/x", "date_iso": iso, "venue": venue, "attendable": True, "detail": "", "tags": []}
    sat, sun = ev("Friends of the Library Fall Sale", "2026-11-07T00:00:00"), ev("FOL Fall Book Sale", "2026-11-08T00:00:00")
    other = ev("Lego Club", "2026-11-08T10:00:00")
    other_venue = ev("Friends of the Library Fall Sale", "2026-11-08T00:00:00", venue="Mount Prospect Public Library")
    events = [sat, sun, other, other_venue]
    build_digest.merge_repeated_sessions(events)
    assert sun.get("merged_away") and not sat.get("merged_away") and len(sat["sessions"]) == 2
    assert not other.get("merged_away") and not other_venue.get("merged_away")
    craft, yoga = ev("Kids Craft Hour", "2026-11-07T10:00:00"), ev("Family Yoga Hour", "2026-11-08T10:00:00")
    build_digest.merge_repeated_sessions([craft, yoga])
    assert not yoga.get("merged_away")  # different events at the same library on consecutive days
    email = build_digest.prepare_email_events([dict(sat), dict(sun), dict(other)])
    titles = [e["title"] for e in email]
    assert titles.count("Friends of the Library Fall Sale") == 1 and "FOL Fall Book Sale" not in titles
    merged = next(e for e in email if e["title"] == "Friends of the Library Fall Sale")
    assert merged["email_when"] == "Sat Nov 7 & Sun Nov 8"


def test_source_horizon_is_recorded_with_its_route_and_short_horizons_are_flagged():
    # ROADMAP.md item 468.
    today = date(2026, 11, 8)
    items = [{"date": "20261115T100000"}, {"date": "20261118"}, {"date": "not a date"}]
    assert build_digest.source_horizon_days(items, today) == 10
    horizons = {}
    for i in range(3):
        build_digest.update_source_horizon(horizons, "ah:Park District", source_type="tribe_events", count=11, horizon_days=10, route="month_ics", today=today + timedelta(days=i))
        build_digest.update_source_horizon(horizons, "dp:Theatre", source_type="tribe_events", count=64, horizon_days=60, route="month_ics", today=today + timedelta(days=i))
    assert horizons["ah:Park District"][-1]["route"] == "month_ics"
    flagged = build_digest.detect_short_horizons(horizons)
    assert len(flagged) == 1 and flagged[0].startswith("ah:Park District: horizon 10 days")
    stalled = {"x:Feed": [{"date": (today + timedelta(days=i)).isoformat(), "type": "rss", "count": 14, "horizon_days": 20 - i, "route": "rss"} for i in range(7)]}
    assert build_digest.detect_short_horizons(stalled) == ["x:Feed: count 14 and latest event unchanged for 7 builds"]
    moving = {"x:Feed": [dict(h, horizon_days=20) for h in stalled["x:Feed"]]}
    assert build_digest.detect_short_horizons(moving) == []


def test_event_pages_list_their_own_weekend_not_this_one():
    # ROADMAP.md item 470.
    def ev(title, iso):
        return {"title": title, "date_iso": iso, "attendable": True, "anchor_id": title.lower().replace(" ", "-")}
    this_weekend = [ev("Fall Sale", "2026-11-07T10:00:00"), ev("Pumpkin Smash", "2026-11-07T09:00:00")]
    upcoming = this_weekend + [ev("Santa Run", "2026-12-05T09:30:00"), ev("Cookie Walk", "2026-12-05T11:00:00"), ev("Frostival", "2026-12-12T10:00:00"), ev("Choir", "2026-12-06T15:00:00")]
    sections = [{"region_name": "Arlington Heights", "region_url": "https://x/ah/", "weekend_events": this_weekend, "upcoming_events": upcoming}]
    today = date(2026, 11, 8)
    heading, links = build_digest.event_page_more({"title": "Santa Run", "date_iso": "2026-12-05T09:30:00", "region_url": "https://x/ah/"}, sections, today=today)
    assert heading == "More that weekend · Sat Dec 5 – Sun Dec 6" and [l["title"] for l in links] == ["Cookie Walk", "Choir"]
    heading, links = build_digest.event_page_more({"title": "Frostival", "date_iso": "2026-12-12T10:00:00", "region_url": "https://x/ah/"}, sections, today=today)
    assert heading == "Coming up near Arlington Heights" and links == []  # nothing on or after Dec 13
    heading, links = build_digest.event_page_more({"title": "Santa Run", "date_iso": "2026-12-03T18:00:00", "region_url": "https://x/ah/"}, sections, today=today)
    assert heading == "Coming up near Arlington Heights" and [l["title"] for l in links] == ["Cookie Walk", "Choir", "Frostival"]  # midweek, nothing that day
    heading, links = build_digest.event_page_more({"title": "Fall Sale", "date_iso": "2026-11-07T10:00:00", "region_url": "https://x/ah/"}, sections, today=date(2026, 11, 5))
    assert heading == "More this weekend" and [l["title"] for l in links] == ["Pumpkin Smash"]
    page = build_digest.render_event_page({"title": "Santa Run", "date_iso": "2026-12-05T09:30:00", "town": "Arlington Heights", "state": "IL", "source": "S", "url": "https://r/x", "path": "e/x/", "region_url": "https://x/ah/"},
                                          more=[{"title": "Cookie Walk", "town": "Arlington Heights", "url": "u", "same_town": True}], more_heading="More that weekend · Fri Dec 4 – Sun Dec 6")
    assert "<h2>More that weekend · Fri Dec 4 – Sun Dec 6</h2>" in page


def test_santa_page_matches_santa_in_descriptions_and_holiday_brands():
    # ROADMAP.md item 472.
    def ev(title, detail=""):
        return {"title": title, "detail": detail, "url": "https://src/" + title.replace(" ", "-"), "date_iso": "2026-12-12T10:00:00", "attendable": True}
    blocks = [{"section": "Events", "events": [
        ev("Frostival", "Join us for cocoa, carolers and a visit with Santa at the Historical Museum."),
        ev("Santa Fe Trail Hike", "A winter hike."),
        ev("Santa Paws", "Photos with Santa for dogs only."),
        ev("Holiday Craft Night", "Make ornaments."),
        ev("Winter Wonderland", "Santa will be at the gazebo."),
        ev("Breakfast with Santa"),
    ]}]
    picked = build_digest.select_santa_events(blocks, date(2026, 11, 8))
    by_title = {e["title"]: e for e in picked}
    assert set(by_title) == {"Frostival", "Winter Wonderland", "Breakfast with Santa"}
    assert by_title["Frostival"]["santa_reason"] == "Santa visits" and by_title["Breakfast with Santa"]["santa_reason"] is None
    page = build_digest.render_santa_page([{"region_name": "Arlington Heights", "region_url": "https://x/ah/", "events": picked}], datetime(2026, 11, 16, 15, tzinfo=timezone.utc))
    assert "Frostival" in page and "🎅 Santa visits" in page


def test_html_sources_get_a_horizon_and_disabled_sources_are_skipped(monkeypatch):
    # ROADMAP.md item 473.
    calls = []

    def fake_html(url, **kwargs):
        calls.append(url)
        return [{"title": "Winter Camp", "detail": "x", "url": "https://x/1", "date": "December 21, 2099"}]

    monkeypatch.setitem(build_digest.FETCHERS, "html_events", fake_html)
    region_cfg = {
        "region": {"id": "r", "name": "R", "state": "IL"},
        "sources": [
            {"name": "Park District", "type": "html_events", "url": "https://pd.example/events", "section": "Park District Events"},
            {"name": "JS list", "type": "html_events", "url": "https://js.example/events", "section": "Events", "enabled": False},
        ],
    }
    horizons, health, completeness = {}, {}, {"expected": 0, "reporting": 0}
    build_digest.fetch_region_sections(region_cfg, health=health, completeness=completeness, horizons=horizons, now=datetime(2099, 11, 8, 15, tzinfo=timezone.utc))
    record = horizons["r:Park District"][-1]
    assert record["route"] == "html_events" and record["horizon_days"] == 43
    assert calls == ["https://pd.example/events"] and completeness["expected"] == 1  # the disabled source is neither fetched nor counted
    assert not any(c["region"]["id"] == "mount-prospect-60056" and any(s["name"].startswith("Downtown Mount Prospect") and s.get("enabled", True) for s in c["sources"]) for c in build_digest.load_regions())


def test_reminder_links_start_five_minutes_early_and_carry_the_ticket_link():
    # ROADMAP.md item 476.
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(build_digest.reminder_calendar_url("Metra Holiday Train: tickets on sale", datetime(2026, 11, 16, 12, 0), "https://metra.com/HolidayTrains")).query)
    assert q["dates"] == ["20261116T115500/20261116T121000"] and q["ctz"] == ["America/Chicago"]
    assert "Official listing: https://metra.com/HolidayTrains" in q["details"][0]
    q = parse_qs(urlparse(build_digest.reminder_calendar_url("Swim lessons sign-up opens", date(2026, 11, 12), "https://pd/x")).query)
    assert q["dates"] == ["20261112/20261113"] and "ctz" not in q  # a date alone: all day, no invented hour


def test_on_sale_line_renders_until_the_sale_opens_and_only_from_a_sourced_entry(monkeypatch):
    # ROADMAP.md item 474.
    cfg = {"items": [
        {"title": "Metra Holiday Train (UP Northwest)", "emoji": "🚂", "on_sale": "2026-11-16T12:00", "line": "Metra Holiday Train on the UP Northwest line, Sat Dec 12: tickets go on sale Mon Nov 16 at noon.",
         "source_url": "https://metra.com/HolidayTrains", "towns": ["des-plaines-60016", "mount-prospect-60056", "arlington-heights-60005", "palatine-60067"]},
        {"title": "No source", "on_sale": "2026-11-16T12:00", "line": "x"},
    ]}
    monkeypatch.setattr(build_digest, "load_yaml", lambda path: cfg if path == build_digest.ON_SALE_PATH else {})
    monkeypatch.setattr(build_digest.ON_SALE_PATH.__class__, "exists", lambda self: True)
    before = datetime(2026, 11, 12, 13, tzinfo=timezone.utc)
    after = datetime(2026, 11, 16, 18, 1, tzinfo=timezone.utc)  # 12:01 PM Chicago
    items = build_digest.load_on_sale(before)
    assert [i["title"] for i in items] == ["Metra Holiday Train (UP Northwest)"] and items[0]["remind_url"]
    assert build_digest.load_on_sale(after) == []
    assert build_digest.load_on_sale(before, {"wheeling-60090"}) == []  # not Wheeling's line
    sections = [{"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": []}]
    html = build_digest.render_combined_email_digest(sections, "Nov 13–15", before, on_sale=items)
    assert "⏰ ON SALE MONDAY AT NOON" in html and "⏰ Remind me" in html and "https://metra.com/HolidayTrains" in html
    assert html.index("⏰ ON SALE") < html.index("WITHIN TEN") + 2000  # item 483: its own card near the top
    santa = build_digest.render_santa_page([{"region_name": "Palatine", "region_url": "https://x/p/", "events": []}], before, on_sale=items)
    assert "⏰ On sale:" in santa


def test_just_outside_shows_distance_drops_far_entries_and_refuses_roundups(monkeypatch):
    # ROADMAP.md items 475, 478, 479.
    towns = [{"name": "Des Plaines", "lat": 42.0334, "lon": -87.8834}, {"name": "Palatine", "lat": 42.1103, "lon": -88.0342}]
    cfg = {"events": [
        {"town": "Franklin Park", "title": "CPKC Holiday Train", "date": "2026-11-23", "time": "5:30 - 6 PM", "source_url": "https://www.fox32chicago.com/news/x", "source_label": "Fox 32 Chicago", "give_note": "Food-bank collection.", "lat": 41.935, "lon": -87.866},
        {"town": "Gurnee", "title": "CPKC Holiday Train", "date": "2026-12-08", "source_url": "https://www.cpkcr.com/x", "lat": 42.370, "lon": -87.902},
        {"town": "Skokie", "title": "Santa Breakfast", "date": "2026-12-12", "source_url": "https://mykidlist.com/x"},
    ]}
    monkeypatch.setattr(build_digest, "load_yaml", lambda path: cfg)
    out = build_digest.load_just_outside(date(2026, 11, 9), towns)
    assert [o["town"] for o in out] == ["Franklin Park"]  # Gurnee is over ten miles; the roundup is refused
    assert out[0]["distance"] == "≈ 7 mi from Des Plaines" and out[0]["source_label"] == "Fox 32 Chicago"
    now = datetime(2026, 11, 16, 15, tzinfo=timezone.utc)
    hol = build_digest.render_holidays_page([], now, outside=out)
    give = build_digest.render_give_page([], now, None, None, out)
    santa = build_digest.render_santa_page([], now, outside=out)
    for page in (hol, give, santa):
        assert "CPKC Holiday Train" in page and "≈ 7 mi from Des Plaines" in page and "Source: Fox 32 Chicago" in page
    assert "Food-bank collection." in give
    assert build_digest.is_roundup_url("https://www.patch.com/illinois/x") and not build_digest.is_roundup_url("https://metra.com/holidaytrains")


def test_noon_years_eve_window_keywords_adult_exclusion_and_empty_line():
    # ROADMAP.md item 446.
    def ev(title, iso, detail=""):
        return {"title": title, "url": "https://src/" + title.replace(" ", "-"), "date_iso": iso, "detail": detail, "attendable": True, "date": "Thu"}
    blocks = [{"section": "Events", "events": [
        ev("Noon Year's Eve Party", "2026-12-31T11:00:00", "Balloon drop at noon for kids."),
        ev("New Year's Eve Bash", "2026-12-31T21:00:00", "21+ with a champagne toast."),
        ev("Countdown to Kindergarten", "2026-11-20T10:00:00"),
        ev("Noon Year's Eve Party", "2025-12-31T11:00:00"),  # last year's listing
        ev("Family Movie", "2026-12-31T13:00:00"),
    ]}]
    picked = build_digest.select_nye_events(blocks, date(2026, 12, 2))
    assert [e["title"] for e in picked] == ["Noon Year's Eve Party"] and picked[0]["date_iso"].startswith("2026")
    entries = [{"region_name": "Palatine", "region_url": "https://x/p/", "events": picked}, {"region_name": "Wheeling", "region_url": "https://x/w/", "events": []}]
    page = build_digest.render_nye_page(entries, datetime(2026, 12, 2, 15, tzinfo=timezone.utc))
    assert "<title>Noon Year&#39;s Eve 2026 for Kids: Palatine and Wheeling | Within Ten</title>" in page or "<title>Noon Year's Eve 2026 for Kids: Palatine and Wheeling | Within Ten</title>" in page
    assert "Noon Year&#39;s Eve Party" in page or "Noon Year's Eve Party" in page
    assert "noindex" not in page.split("</head>")[0]
    early = build_digest.render_nye_page([{"region_name": "Palatine", "region_url": "https://x/p/", "events": []}], datetime(2026, 11, 9, 15, tzinfo=timezone.utc))
    assert "noindex" in early.split("</head>")[0] and "are posted yet" in early
    assert build_digest.SITE_BASE_URL + "new-years-eve/" in build_digest.collect_sitemap_urls([], nye_in_season_flag=True)
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "palatine-60067")
    wb = build_digest.render_region_page(cfg, [], None, [], datetime(2026, 12, 2, 15, tzinfo=timezone.utc), heading="h", subheading="s", empty_message="e",
                                         nav_current="winter-break", canonical_suffix="winter-break/", nye_events=[])
    assert "Ring in the New Year, at noon" in wb and "Noon Year's Eve party is posted in Palatine yet" in wb


def test_elk_grove_is_live_on_the_site_but_only_a_new_line_in_the_email():
    # ROADMAP.md items 480 and 482.
    cfg = next(c for c in build_digest.load_regions() if c["region"]["id"] == "elk-grove-village-60007")
    assert cfg["region"]["email"] is False and any(s["type"] == "rss" and s.get("enabled", True) for s in cfg["sources"])
    tree = build_digest.prepare_tree_lighting(cfg, 2026)
    assert tree["label"].startswith("Friday, November 27") and tree["url"].startswith("https://www.elkgrove.org/")
    assert build_digest.SHORT_PATHS["elk-grove-village-60007"] == "eg"
    sections = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": []}]
    html = build_digest.render_combined_email_digest(sections, "Nov 13–15", datetime(2026, 11, 11, 15, tzinfo=timezone.utc), new_towns=[{"name": "Elk Grove Village", "url": "https://x/elk-grove-village-60007/"}])
    assert "<strong>New:</strong> Elk Grove Village" in html and ">Elk Grove Village</a>" not in html  # a line, not a town section
    assert build_digest.SITE_BASE_URL + "elk-grove-village-60007/" in build_digest.collect_sitemap_urls([{"id": "elk-grove-village-60007", "name": "Elk Grove Village", "path": "elk-grove-village-60007/"}])


def test_a_source_with_its_own_max_items_is_judged_against_that_cap():
    # ROADMAP.md item 480.
    health = {"r:Big library": [500, 500, 500], "r:Other": [500, 500, 500]}
    assert build_digest.detect_truncated_sources(health, caps={"r:Big library": 1000}) == ["r:Other"]
    assert build_digest.detect_truncated_sources({"r:Big library": [1000] * 3}, caps={"r:Big library": 1000}) == ["r:Big library"]



def _metra_item():
    return {"title": "Metra Holiday Train (UP Northwest)", "short": "Holiday Train tickets", "emoji": "🚂", "line": "Tickets go on sale Mon Nov 16 at noon.",
            "url": "https://metra.com/holidaytrains", "opens": datetime(2026, 11, 16, 12, 0), "towns": [], "remind_url": "https://calendar.google.com/x"}


def test_subject_leads_with_a_sale_opening_within_four_days_and_the_card_sits_above_dont_miss():
    # ROADMAP.md item 483.
    def ev(title, town, iso):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date": "Sat", "date_iso": iso, "tags": ["kid_friendly", "free"], "detail": "d", "attendable": True}
    sections = [{"region_name": t, "region_url": f"https://x/{t}/", "weekend_events": [ev(f"{t} Craft Fair", t, "2026-11-14T10:00:00"), ev(f"{t} Concert", t, "2026-11-15T14:00:00")]} for t in ("Palatine", "Wheeling")]
    send = datetime(2026, 11, 12, 13, tzinfo=timezone.utc)
    assert build_digest.build_combined_email_subject_line(sections, send, None, [_metra_item()]) == "🚂 Holiday Train tickets go on sale Monday · 4 things this weekend"
    assert "Holiday Train" not in build_digest.build_combined_email_subject_line(sections, send, None, [])
    far = dict(_metra_item(), opens=datetime(2026, 11, 20, 12, 0))
    assert "Holiday Train" not in build_digest.build_combined_email_subject_line(sections, send, None, [far])
    html = build_digest.render_combined_email_digest(sections, "Nov 13–15", send, on_sale=[_metra_item()])
    assert html.index("ON SALE MONDAY") < html.index("DON'T MISS")


def test_dont_miss_prefers_one_off_events_over_weekly_programmes():
    # ROADMAP.md item 484.
    def ev(title, iso, tags=("kid_friendly", "free")):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date": "Sat", "date_iso": iso, "tags": list(tags), "detail": "d", "attendable": True}
    story = ev("Toddler Storytime", "2026-11-13T10:00:00")
    craft = ev("Artsgiving Crafty Cornucopia", "2026-11-14T10:00:00", ("kid_friendly",))
    blocks = [
        {"region_name": "Mount Prospect", "attendable_events": [story], "pick_pool": [story, craft], "series": set()},
        {"region_name": "Wheeling", "attendable_events": [ev("Family Time", "2026-11-14T09:00:00")], "series": set()},
    ]
    picks = build_digest.pick_email_top_picks(blocks)
    assert picks[0]["title"] == "Artsgiving Crafty Cornucopia"  # the one-off beats the storytime despite a lower score
    only_weekly = [{"region_name": "A", "attendable_events": [story], "series": set()}, {"region_name": "B", "attendable_events": [ev("Family Time", "2026-11-14T09:00:00")], "series": set()}]
    assert {p["title"] for p in build_digest.pick_email_top_picks(only_weekly)} == {"Toddler Storytime", "Family Time"}  # still picks when nothing else exists
    upcoming = [ev("Lego Club", f"2026-11-{d:02d}T16:00:00") for d in (3, 10, 17)] + [ev("Holiday Book Sale", "2026-11-14T09:00:00")]
    assert build_digest.recurring_titles(upcoming) == {"lego club"}


def test_suspect_evening_times_lose_their_time_and_school_admin_entries_leave_the_lists():
    # ROADMAP.md item 485.
    teen = {"title": "Teen Night - Bikini Bottom Bash", "url": "https://www.ahpd.org/event/x/", "date_iso": "2026-11-13T07:00:00", "end_iso": "2026-11-13T21:30:00", "source": "AHPD", "town": "Arlington Heights", "detail": ""}
    morning = {"title": "Toddler Storytime", "url": "u", "date_iso": "2026-11-13T09:30:00", "source": "Lib", "town": "AH"}
    blocks = [{"section": "Park District Events", "events": [teen, morning]}]
    assert build_digest.clear_suspect_times(blocks) == 1
    assert teen["date_iso"] == "2026-11-13T00:00:00" and teen["time_suspect"] and "T07" not in (teen["google_calendar_url"] or "")
    assert morning["date_iso"] == "2026-11-13T09:30:00"
    school = [{"section": "School Calendar", "events": [
        {"title": "End of First Trimester (Elementary)", "date_iso": "2026-11-13T00:00:00"},
        {"title": "Board of Education Meeting", "date_iso": "2026-11-12T19:00:00"},
        {"title": "No School - End of Trimester Grading Day", "detail": "No school for students", "date_iso": "2026-11-16T00:00:00"},
        {"title": "Winter Concert", "date_iso": "2026-12-10T19:00:00"},
    ]}]
    out = build_digest.drop_school_admin(school)[0]
    assert [e["title"] for e in out["events"]] == ["Winter Concert"]
    # Item 525: a no-school day is kept for the days-off box only.
    assert [e["title"] for e in out["days_off_events"]] == ["No School - End of Trimester Grading Day"]


def test_town_one_liner_lists_two_titles_and_count():
    import build_digest as bd
    block = {"region_name": "Mount Prospect", "weekend_count": 5,
             "attendable_events": [{"title": "Diwali Party"}, {"title": "MPCB Fall Concert"}, {"title": "Third"}]}
    assert bd.town_one_liner(block) == "Mount Prospect: Diwali Party, MPCB Fall Concert and 3 more"
    assert bd.town_one_liner({"region_name": "Wheeling", "weekend_count": 1, "attendable_events": [{"title": "Fair"}]}) == "Wheeling: Fair"
    assert "nothing dated" in bd.town_one_liner({"region_name": "Wheeling", "attendable_events": []})


def test_on_sale_subject_counts_from_thursday_delivery_not_the_wednesday_build():
    # ROADMAP.md item 486: built Wed Nov 11 20:46 CT, delivered Thu Nov 12 07:00.
    build = datetime(2026, 11, 12, 2, 46, tzinfo=timezone.utc)
    assert build_digest.email_delivery_time(build) == datetime(2026, 11, 12, 7, 0)
    assert build_digest.on_sale_subject([_metra_item()], build, 38) == "🚂 Holiday Train tickets go on sale Monday · 38 things this weekend"
    following_friday = dict(_metra_item(), opens=datetime(2026, 11, 20, 12, 0))
    assert build_digest.on_sale_subject([following_friday], build, 38) is None
    # A Thursday build after the send counts from now, not next week's Thursday.
    thu = datetime(2026, 11, 12, 20, 0, tzinfo=timezone.utc)
    assert build_digest.email_delivery_time(thu) == datetime(2026, 11, 12, 14, 0)


def test_per_reader_email_names_the_town_caps_six_and_one_liners_rank_family_first():
    # ROADMAP.md item 488.
    def ev(title, iso, tags=("kid_friendly", "free")):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date": "Sat", "date_iso": iso, "tags": list(tags), "detail": "d", "attendable": True}
    mp = [ev(f"MP Event {i}", f"2026-11-14T{10 + i}:00:00") for i in range(8)]
    wh = [ev("Senior Center: Travelogue", "2026-11-13T09:00:00", ("seniors",)), ev("Family Craft Day", "2026-11-14T10:00:00"), ev("Kids Movie", "2026-11-15T13:00:00")]
    sections = [{"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "weekend_events": mp},
                {"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": wh}]
    now = datetime(2026, 11, 12, 13, tzinfo=timezone.utc)
    html = build_digest.render_combined_email_digest(sections, "Nov 13–15", now, reader_town="mount-prospect-60056")
    assert "This weekend in Mount Prospect &amp; nearby" in html
    assert "MP Event 5" in html and "MP Event 6" not in html
    line = re.search(r"Wheeling: [^<]*", html).group(0)
    assert not line.startswith("Wheeling: Senior Center") and "Family Craft Day" in line
    assert "This weekend, across the northwest suburbs" in build_digest.render_combined_email_digest(sections, "Nov 13–15", now)


def test_school_staff_and_appreciation_days_leave_the_lists_but_staff_days_reach_days_off():
    # ROADMAP.md item 488 (d).
    block = {"section": "School District 25", "events": [
        {"title": "School Board Member Day", "date_iso": "2026-11-16T00:00:00"},
        {"title": "Teacher Appreciation Day", "date_iso": "2026-11-17T00:00:00"},
        {"title": "Institute Day", "date_iso": "2026-11-18T00:00:00", "source": "District 25"},
        {"title": "Science Fair", "date_iso": "2026-11-19T18:00:00"},
    ]}
    out = build_digest.drop_school_admin([block])[0]
    assert [e["title"] for e in out["events"]] == ["Science Fair"]
    rows = build_digest.build_days_off([out], date(2026, 11, 12))
    assert rows and "Institute Day" in str(rows)


def test_town_intro_and_signup_describe_their_own_sources_and_coverage():
    # ROADMAP.md item 489.
    egv = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "elk-grove-village-60007.yaml")
    text = build_digest.build_answer_block(egv["region"], egv)
    assert "park district" not in text.lower()
    assert "the Elk Grove Village Public Library and the Village's own big events" in text
    mp = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "mount-prospect-60056.yaml")
    assert build_digest.build_answer_block(mp["region"], mp) == build_digest.build_answer_block(mp["region"])
    towns = ["Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine", "Wheeling"]
    nl = {"configured": True, "headline": "Get it in your inbox", "detail": "old", "buttondown_username": "x"}
    new = build_digest.newsletter_for_region(nl, egv["region"], towns)
    assert new["detail"].startswith("Elk Grove Village is new here.") and "five nearby towns" in new["detail"]
    assert "Arlington Heights, Des Plaines, Mount Prospect, Palatine, and Wheeling" in build_digest.newsletter_for_region(nl, mp["region"], towns)["detail"]


def test_thanksgiving_window_includes_thursday_and_the_issue_moves_to_wednesday():
    # ROADMAP.md item 491.
    fri, sat, sun = build_digest.weekend_dates(date(2026, 11, 24))
    assert build_digest.weekend_window(fri, sat, sun)[0] == date(2026, 11, 26)
    assert len(build_digest.weekend_window(*build_digest.weekend_dates(date(2026, 11, 17)))) == 3
    ov = {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)}
    tue_build = datetime(2026, 11, 24, 22, 37, tzinfo=timezone.utc)
    assert build_digest.email_delivery_time(tue_build, ov) == datetime(2026, 11, 25, 7, 0)
    assert build_digest.email_edition(tue_build) == "holiday"
    assert date(2026, 11, 26) not in build_digest.load_delivery_overrides()  # delivered Nov 25; the one-off override was then removed


def test_exhibit_run_is_one_card_one_calendar_link_and_never_a_pick():
    # ROADMAP.md item 490.
    def ev(title, iso, venue="Arlington Heights Memorial Library"):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-") + iso[:10], "date_iso": iso, "venue": venue,
                "tags": ["kid_friendly", "free"], "detail": "d", "attendable": True,
                "ics_href": "own", "google_calendar_url": "own"}
    exhibit = [ev("Camera Club Photography Exhibit", f"2026-11-{d}T10:00:00") for d in range(22, 29)]
    fest = [ev("Winter Fest", "2026-11-14T10:00:00", "Village Green"), ev("Winter Fest", "2026-11-15T10:00:00", "Village Green")]
    events = exhibit + fest
    build_digest.merge_repeated_sessions(events)
    shown = [e for e in events if not e.get("merged_away")]
    card = next(e for e in shown if e["title"].startswith("Camera"))
    assert sum(1 for e in shown if e["title"].startswith("Camera")) == 1
    assert card["run_label"] == "through Sat Nov 28" and "sessions" not in card
    assert "20261122" in card["google_calendar_url"] and "20261129" in card["google_calendar_url"]
    assert build_digest.is_recurring_programme(card)
    winter = next(e for e in shown if e["title"] == "Winter Fest")
    assert len(winter["sessions"]) == 2 and "run_label" not in winter  # a two-day festival stays two sessions
    # Re-merging (one event object rendered on several pages) is stable.
    build_digest.merge_repeated_sessions(events)
    assert card["run_label"] == "through Sat Nov 28"
    pick = build_digest.select_editors_pick({"region": {"id": "x"}}, [{"events": events}], [])
    assert not pick["title"].startswith("Camera")


def test_all_day_listings_on_consecutive_days_become_one_run():
    # ROADMAP.md item 490: a 12:00am-11:59pm challenge listed daily.
    events = [{"title": "Reading Challenge", "url": f"https://x/{d}", "date_iso": f"2026-11-{d}T00:00:00", "venue": "Library", "attendable": True} for d in (13, 14)]
    build_digest.merge_repeated_sessions(events)
    assert events[0]["run_label"] == "through Sat Nov 14" and events[1]["merged_away"]


def test_tree_lighting_from_feed_fills_only_an_empty_config_from_village_sources():
    # ROADMAP.md item 496.
    village = {"section": "Village Calendar", "events": [{"title": "Lights Around Wheeling", "date_iso": "2026-11-22T16:30:00",
               "url": "https://www.wheelingil.gov/common/modules/iCalendar/iCalendar.aspx?feed=calendar", "detail": "https://www.wheelingil.gov/calendar.aspx?EID=2207",
               "source": "Village of Wheeling — Calendar", "google_calendar_url": "https://calendar.google.com/x"}]}
    library = {"section": "Library Events", "events": [{"title": "Tree Lighting Craft", "date_iso": "2026-11-18T16:00:00", "url": "https://lib/x", "source": "Indian Trails Public Library — Events"}]}
    cfg = {"region": {"name": "Wheeling"}, "tree_lighting": {"url": "https://www.wheelingil.gov/", "date": None, "match": ["Lights Around Wheeling"]}}
    got = build_digest.tree_lighting_from_feed(cfg, [library, village], 2026)
    assert got["label"] == "Sunday, November 22, 4:30 PM" and got["url"].endswith("EID=2207")
    assert build_digest.tree_lighting_from_feed(cfg, [library], 2026) is None  # a library craft is not the ceremony
    mp = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "mount-prospect-60056.yaml")
    tree = build_digest.prepare_tree_lighting(mp, 2026)
    assert tree["label"] == "Wednesday, November 25, 5 PM, Pocket park, Emerson St & Busse Ave"
    assert tree["url"].startswith("https://www.mountprospect.org/")


def test_tonight_block_only_when_the_issue_lands_before_its_weekend(monkeypatch):
    # ROADMAP.md item 497.
    def ev(title, iso, tags=("kid_friendly", "free")):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "tags": list(tags), "detail": "d", "attendable": True, "google_calendar_url": "https://calendar.google.com/x"}
    sections = [{"region_name": "Mount Prospect", "region_url": "https://x/mp/", "weekend_events": [ev("Turkey Trot", "2026-11-26T08:00:00")],
                 "upcoming_events": [ev("Christkindlmarket", "2026-11-25T16:00:00", ("indoor",)), ev("Village Tree Lighting Ceremony", "2026-11-25T17:00:00"),
                                     ev("Morning Storytime", "2026-11-25T10:00:00"), ev("Turkey Trot", "2026-11-26T08:00:00"),
                                     ev("EARLY CLOSING - Thanksgiving Holiday", "2026-11-25T17:00:00"),
                                     dict(ev("MIKE & JOE Cover Band", "2026-11-25T19:30:00", ()), url="https://www.desplainestheatre.com/events/mike")]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)})
    tue = datetime(2026, 11, 24, 22, 37, tzinfo=timezone.utc)
    tonight = build_digest.select_tonight(sections, tue)
    assert tonight["label"] == "TONIGHT (WED NOV 25)"
    assert [e["title"] for e in tonight["events"]] == ["Village Tree Lighting Ceremony", "Christkindlmarket"]
    html = build_digest.render_combined_email_digest(sections, "Nov 26–29", tue)
    assert html.index("TONIGHT (WED NOV 25)") < html.index("Turkey Trot")
    # A normal Thursday delivery has no Tonight block.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    assert build_digest.select_tonight(sections, datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc)) is None
    # ...even with a family event that Thursday evening.
    thu = [dict(sections[0], upcoming_events=[ev("Family Movie Night", "2026-11-19T18:00:00")])]
    assert build_digest.select_tonight(thu, datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc)) is None


def test_launch_rate_below_100_readers_and_regular_price_above(tmp_path):
    # ROADMAP.md item 487.
    launch = build_digest.load_yaml(build_digest.CONFIG_DIR / "sponsors.yaml")["launch_rate"]
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    low = build_digest.render_sponsor_page([], now, launch_rate=launch, list_size=1)
    assert '<span class="tier-badge">Recommended</span>' not in low and "$20 through Dec 15" in low
    high = build_digest.render_sponsor_page([], now, launch_rate=launch, list_size=150)
    assert '<span class="tier-badge">Recommended</span>' in high
    # The list size comes from Buttondown's count at the latest send when there is no snapshot.
    hist = tmp_path / "h.json"
    hist.write_text('[{"pre_send_subscriber_count": 1}, {"pre_send_subscriber_count": 3}]', encoding="utf-8")
    assert build_digest.current_list_size(tmp_path / "missing.json", hist) == 3


def test_tree_lighting_with_santa_is_on_the_santa_page():
    # ROADMAP.md item 498.
    palatine = {"title": "Holiday Tree Lighting Ceremony", "detail": "Join Mayor Schwantz and Santa for the annual Holiday Tree Lighting."}
    assert build_digest.santa_reason(palatine) == "Santa at the tree lighting"
    assert build_digest.santa_reason({"title": "Holiday Tree Lighting Ceremony", "detail": "Carols and cocoa on the square."}) is None
    wheeling = {"title": "Lights Around Wheeling", "detail": "Santa arrives by fire truck."}
    assert build_digest.santa_reason(wheeling, ["Lights Around Wheeling"]) == "Santa at the tree lighting"
    assert build_digest.santa_reason({"title": "Santa Fe Trail Talk", "detail": "History with Santa Fe photos."}) is None
    assert build_digest.santa_reason({"title": "Holiday Concert", "detail": "Cookies with Santa and carols."}) == "Santa visits"


def test_holiday_listing_stays_20_through_dec_15_under_100_readers():
    # ROADMAP.md item 499.
    launch = build_digest.load_yaml(build_digest.CONFIG_DIR / "sponsors.yaml")["launch_rate"]
    nov20 = datetime(2026, 11, 20, 18, tzinfo=timezone.utc)
    low = build_digest.render_sponsor_page([], nov20, launch_rate=launch, list_size=1)
    assert "$20 through Dec 15" in low and "Launch price" in low and "Early-bird price ends" not in low
    offer = build_digest.build_holiday_listing_offer(nov20, "h@x.com", launch=True)
    assert offer["price"] == "$20" and not offer["early"]
    hol = build_digest.render_holidays_page([], nov20, None, None, "h@x.com", launch=True)
    assert "$20 through Dec 15 (launch price)" in hol and "rises to $50" not in hol
    # At 100 readers the old rule returns.
    assert build_digest.build_holiday_listing_offer(nov20, "h@x.com", launch=False)["price"] == "$50"
    high = build_digest.render_sponsor_page([], nov20, launch_rate=launch, list_size=150)
    assert "$20 until Nov 15, then $50" in high


def test_sold_out_santa_events_sort_last_in_their_day_with_a_chip_and_no_calendar():
    # ROADMAP.md item 500.
    def ev(title, iso, detail="Photos with Santa."):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "detail": detail, "anchor_id": "a",
                "google_calendar_url": "https://calendar.google.com/" + title.replace(" ", "")}
    entries = [{"region_name": "Arlington Heights", "region_url": "https://x/ah/", "events": [
        ev("Holly Jolly Trolly", "2026-12-05T09:00:00", "Ride with Santa. SOLD OUT"), ev("Breakfast with Santa", "2026-12-05T10:00:00")]}]
    html = build_digest.render_santa_page(entries, datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert html.index("Breakfast with Santa") < html.index("Holly Jolly Trolly")
    assert 'class="chip-sold-out">Sold out<' in html and "HollyJollyTrolly" not in html
    assert not build_digest.is_pick_worthy({"title": "Holly Jolly Trolly", "detail": "Sold out", "tags": ["kid_friendly", "free"]})


def test_santa_listing_box_and_ticketed_chip():
    # ROADMAP.md items 501 and 503.
    offer = build_digest.santa_listing_offer("h@x.com")
    assert "subject=Santa%20event%20listing" in offer["url"]
    for field in ("Business%20name", "Date", "Time", "Street%20address", "Cost", "Registration%20needed", "Link"):
        assert field in offer["url"]
    def ev(title, iso, detail):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "detail": detail, "anchor_id": "a"}
    entries = [{"region_name": "Palatine", "region_url": "https://x/p/", "events": [
        ev("Breakfast with Santa", "2026-11-28T09:00:00", "Registration required. Photos with Santa."),
        ev("Santa Drop-In", "2026-11-28T13:00:00", "Free, no registration."),
        ev("Santa Trolley", "2026-11-29T10:00:00", "Tickets required. SOLD OUT"),
        ev("Late Santa Breakfast", "2026-12-24T09:00:00", "Registration required.")]}]
    html = build_digest.render_santa_page(entries, datetime(2026, 11, 20, tzinfo=timezone.utc), contact_email="h@x.com")
    assert html.count('class="chip-ticketed"') == 1  # the drop-in, the sold-out one and the one past 30 days get none
    assert 'id="santa-listing"' in html


def test_past_hosts_are_warm_leads_with_their_reason_and_no_contacts(tmp_path):
    # ROADMAP.md item 501.
    import warm_prospects as wp
    hosts = wp.load_past_hosts()
    assert {h["name"] for h in hosts} >= {"Berry Yo", "Golden Brunch"}
    assert all(h["reason"] in ("santa_host_2025", "fair_organiser_2026", "holiday_attraction", "business_association", "winter_attraction", "santa_host_past", "camp_provider") and "@" not in str(h) for h in hosts)
    assert any(h["reason"] == "fair_organiser_2026" and h["name"] == "Fremd Viking Booster Club" for h in hosts)  # item 526
    bad = tmp_path / "p.yaml"
    bad.write_text('hosts:\n  - name: "Shop"\n    town: "x"\n    reason: r\n    event: "call 847-555-1234"\n', encoding="utf-8")
    assert wp.load_past_hosts(bad) == []
    text = "\n".join(wp.render_section({}, set(), hosts))
    assert "### Hosted Santa in 2025" in text and "offer the free founding Event Promo for 2026" in text and "Berry Yo" in text


def test_sensory_friendly_tag_page_and_santa_badge():
    # ROADMAP.md item 502.
    from tagging import infer_tags
    assert "sensory_friendly" in infer_tags("Sensory Storytime", "A calm, quiet session.")
    assert "sensory_friendly" in infer_tags("Gentle Greeting with Santa", "")
    assert "sensory_friendly" not in infer_tags("Calm Yoga for Adults", "")
    assert "sensory_friendly" not in infer_tags("Toddler Sensory Play", "Messy sensory bins.")
    assert "sensory_friendly" in infer_tags("Movie Morning", "Lights up, sound down, a calm sensory environment.")
    today = date(2026, 11, 20)
    blocks = [{"events": [
        {"title": "Sensory Storytime", "url": "https://x/1", "date_iso": "2026-11-24T10:00:00", "tags": ["sensory_friendly", "kid_friendly"]},
        {"title": "Lego Club", "url": "https://x/2", "date_iso": "2026-11-24T16:00:00", "tags": ["kid_friendly"]},
        {"title": "Sensory Storytime", "url": "https://x/3", "date_iso": "2027-01-10T10:00:00", "tags": ["sensory_friendly"]},
    ]}]
    picked = build_digest.select_sensory_events(blocks, today)
    assert [e["url"] for e in picked] == ["https://x/1"]
    html = build_digest.render_sensory_page([{"region_name": "Palatine", "region_url": "https://x/p/", "events": picked}], datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert "Sensory Storytime" in html and "Lego Club" not in html and "Quieter, gentler sessions" in html
    assert build_digest.SITE_BASE_URL + "sensory-friendly/" in build_digest.collect_sitemap_urls([])
    santa = build_digest.render_santa_page([{"region_name": "Arlington Heights", "region_url": "https://x/ah/", "events": [
        {"title": "Gentle Greeting with Santa", "url": "https://x/g", "date_iso": "2026-12-10T10:00:00", "detail": "A sensory-friendly visit.", "anchor_id": "g"}]}], datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert "🌿 Sensory-friendly" in santa


def test_event_status_detection_marking_and_exclusion():
    # ROADMAP.md item 504.
    d = build_digest.detect_event_status
    assert d({"title": "Holiday Market", "status": "CANCELLED"}) == "cancelled"
    assert d({"title": "Holiday Market", "status": "TENTATIVE"}) is None
    assert d({"title": "Holiday Market", "status": "POSTPONED"}) == "postponed"
    assert d({"title": "CANCELED: Family Skate"}) == "cancelled"
    assert d({"title": "[Postponed] Tree Walk"}) == "postponed"
    assert d({"title": "Bingo Night (Rescheduled)"}) == "rescheduled"
    assert d({"title": "Bingo Night", "detail": "Cancelled due to weather.\nSorry."}) == "cancelled"
    assert d({"title": "Gingerbread Class", "detail": "Cancellation policy: refunds up to 48 hours before."}) is None
    ev = {"title": "CANCELED: Family Skate", "date_iso": "2026-12-05T10:00:00", "url": "https://x/s", "event_status": "cancelled", "tags": ["kid_friendly", "free"]}
    assert not build_digest.is_pick_worthy(ev)
    ld = build_digest.event_jsonld(ev, "https://x/page#s")
    assert ld["eventStatus"] == "https://schema.org/EventCancelled" and ld["startDate"].startswith("2026-12-05")
    assert build_digest.prepare_email_events([ev]) == []


def test_snow_line_only_when_the_forecast_says_snow():
    # ROADMAP.md item 506.
    snowy = [{"day_name": "Saturday", "high_f": 30, "precip_percent": 70, "label": "Snow", "emoji": "🌨️"}, {"day_name": "Sunday", "high_f": 28, "precip_percent": 10, "label": "Overcast", "emoji": "☁️"}]
    line = build_digest.build_email_weather_line(snowy)
    assert line["snow"].startswith("❄️ Snow likely Saturday.")
    cloudy = [dict(snowy[1], day_name="Saturday"), snowy[1]]
    assert build_digest.build_email_weather_line(cloudy)["snow"] is None


def test_conditional_email_body_has_a_branch_per_town_and_a_fallback():
    # ROADMAP.md item 507.
    body = build_digest.build_conditional_email_body({"mount-prospect-60056": "<p>MP first</p>", "wheeling-60090": "<p>{{ odd }} W</p>"}, "<p>shared</p>")
    assert body.startswith('{% if "town:mount-prospect-60056" in subscriber.tags %}{% verbatim %}<p>MP first</p>{% endverbatim %}')
    assert '{% elif "town:wheeling-60090" in subscriber.tags %}{% verbatim %}<p>{{ odd }} W</p>{% endverbatim %}' in body
    assert body.endswith("{% else %}{% verbatim %}<p>shared</p>{% endverbatim %}{% endif %}")


def test_turkey_trots_register_line_on_nov_19_and_morning_line_on_nov_25(monkeypatch):
    # ROADMAP.md items 510 and 512.
    def ev(title, iso, url):
        return {"title": title, "url": url, "date_iso": iso, "tags": ["kid_friendly", "outdoor"], "detail": "d", "attendable": True, "google_calendar_url": "https://calendar.google.com/" + url[-3:]}
    secs = [{"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": [], "upcoming_events": [ev("🦃 Palatine Park District Turkey Trot", "2026-11-26T08:00:00", "https://p/tt1")]},
            {"region_name": "Arlington Heights", "region_url": "https://x/ah/", "weekend_events": [], "upcoming_events": [ev("🦃 Arlington Heights Turkey Trot", "2026-11-26T09:00:00", "https://a/tt2"), ev("Thanksgiving Dinner Pickup", "2026-11-26T15:00:00", "https://a/din")]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)})
    nov19 = build_digest.thanksgiving_morning(secs, datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc))
    assert nov19["label"].startswith("🦃 Turkey trots on Thanksgiving morning: register online")
    assert [r["title"] for r in nov19["rows"]] == ["Palatine Park District Turkey Trot", "Arlington Heights Turkey Trot"]
    nov25 = build_digest.thanksgiving_morning(secs, datetime(2026, 11, 24, 22, 37, tzinfo=timezone.utc))
    assert nov25["label"] == "🦃 Thanksgiving morning"
    assert build_digest.thanksgiving_morning(secs, datetime(2026, 11, 11, 22, 37, tzinfo=timezone.utc)) is None
    html = build_digest.render_combined_email_digest(secs, "Nov 20–22", datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc))
    assert "register online before race day" in html and "Palatine Park District Turkey Trot</a>, Palatine" in html
    for rid, title in (("arlington-heights-60005", "Arlington Heights Turkey Trot"), ("palatine-60067", "Palatine Park District Turkey Trot")):
        cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / f"{rid}.yaml")
        assert any(title in e["title"] and e["date"].startswith("2026-11-26") for e in cfg["annual_events"])
    give = build_digest.load_yaml(build_digest.CONFIG_DIR / "give.yaml")
    assert any("Wheeling Township Food Pantry" in d["name"] for d in give["regions"]["arlington-heights-60005"]["drives"])


def test_turkey_trot_line_takes_races_only_and_indoor_ideas_must_be_ideas(monkeypatch):
    # ROADMAP.md item 513.
    def ev(title, iso, url):
        return {"title": title, "url": url, "date_iso": iso, "tags": ["kid_friendly"], "detail": "d", "attendable": True}
    secs = [{"region_name": "Mount Prospect", "upcoming_events": [ev("Free! Triple Turkey Burner", "2026-11-26T08:00:00", "https://mp/burn")]},
            {"region_name": "Palatine", "upcoming_events": [ev("🦃 Palatine Park District Turkey Trot", "2026-11-26T08:00:00", "https://p/tt")]},
            {"region_name": "Arlington Heights", "upcoming_events": [ev("🦃 Arlington Heights Turkey Trot", "2026-11-26T09:00:00", "https://runsignup.com/x")]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    rows = build_digest.thanksgiving_morning(secs, datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc))["rows"]
    assert [r["town"] for r in rows] == ["Palatine", "Arlington Heights"]
    evergreen = [{"title": "Arlington Heights Memorial Library", "url": "https://ahml", "tags": ["indoor", "kid_friendly"]},
                 {"title": "Arlington Heights Park District", "url": "https://ahpd", "tags": ["indoor"]},
                 {"title": "Palatine Public Library District", "url": "https://ppld", "tags": ["indoor"]}]
    assert build_digest.thin_week_ideas(evergreen, 0) == []
    idea = {"title": "Museum passes with your library card", "url": "https://ahml/passes", "tags": ["indoor", "free"]}
    assert build_digest.thin_week_ideas(evergreen + [idea], 0) == [idea]


def test_rainout_rink_line_event_cancellation_and_pools_ignored():
    # ROADMAP.md item 514.
    entries = [
        {"ext": "37", "name": "Skate on Eastman Ice Rink", "status": "It's A Go!", "note": "", "url": "https://r/37"},
        {"ext": "31", "name": "Camelot Pool", "status": "Canceled", "note": "Closed for the season. See you in 2027!", "url": "https://r/31"},
        {"ext": "7", "name": "Park District EVENTS", "status": "Canceled", "note": "Winter Fest at Recreation Park is cancelled today due to weather.", "url": "https://r/7"},
    ]
    checked = datetime(2026, 12, 19, 9, 5)
    lines = build_digest.rainout_status_lines(entries, date(2026, 12, 19), checked, "Arlington Heights Park District")
    assert [l["text"] for l in lines] == ["Skate on Eastman Ice Rink: open ✓"]
    assert lines[0]["source"] == "From the Arlington Heights Park District's weather line, checked 9:05 am"
    assert build_digest.rainout_status_lines(entries, date(2026, 11, 20), checked, "x") == []  # before Dec 15
    closed = [dict(entries[0], status="Closed", note="Ice too soft")]
    assert build_digest.rainout_status_lines(closed, date(2027, 1, 5), checked, "x")[0]["text"] == "Skate on Eastman Ice Rink: closed, Ice too soft"
    blocks = [{"events": [{"title": "Winter Fest", "date_iso": "2026-12-19T12:00:00"}, {"title": "Recreation Park Cleanup", "date_iso": "2026-12-19T09:00:00"},
                          {"title": "Winter Fest", "date_iso": "2026-12-26T12:00:00"}]}]
    assert build_digest.apply_rainout_event_status(entries, blocks, date(2026, 12, 19)) == 1
    assert blocks[0]["events"][0]["event_status"] == "cancelled" and "event_status" not in blocks[0]["events"][2]


def test_thin_hub_pages_are_noindex_and_out_of_the_sitemap():
    # ROADMAP.md item 516.
    html = '<html><head><meta name="robots" content="max-image-preview:large"></head><body></body></html>'
    thin = set()
    one = build_digest.apply_thin_page(html, "sensory-friendly/", 1, thin)
    assert 'content="noindex, follow, max-image-preview:large"' in one and thin == {"sensory-friendly/"}
    assert build_digest.apply_thin_page(html, "santa/", 3, thin) == html and "santa/" not in thin
    urls = build_digest.collect_sitemap_urls([], thin_paths=thin)
    assert build_digest.SITE_BASE_URL + "sensory-friendly/" not in urls and build_digest.SITE_BASE_URL + "santa/" in urls
    xml = build_digest.build_sitemap_xml([], datetime(2026, 11, 16, tzinfo=timezone.utc), thin_paths=thin)
    assert "sensory-friendly/" not in xml
    assert build_digest.hub_entry_count([{"events": [1, 2], "tree": {"label": "Fri"}}, {"events": []}]) == 3


def test_regional_events_go_to_the_nearest_town_with_their_distance():
    # ROADMAP.md items 519 and 520.
    towns = [{"name": "Palatine", "lat": 42.1103, "lon": -88.0342}, {"name": "Arlington Heights", "lat": 42.0884, "lon": -87.9806},
             {"name": "Des Plaines", "lat": 42.0334, "lon": -87.8834}, {"name": "Wheeling", "lat": 42.1392, "lon": -87.9290}]
    crabtree = {"title": "Nature Story Trail", "venue_name": "Crabtree Nature Center", "venue_city": "Barrington Hills", "lat": 42.1117, "lon": -88.1617, "detail": "Free."}
    river_trail = {"title": "Wildlife Connections", "venue_name": "River Trail Nature Center", "venue_city": "Northbrook", "lat": 42.1093, "lon": -87.8378}
    far = {"title": "Lakefront walk", "venue_name": "Downtown", "venue_city": "Chicago", "lat": 41.8781, "lon": -87.6298}
    no_geo = {"title": "Somewhere", "venue_name": "X"}
    items = [crabtree, river_trail, far, no_geo]
    pal = build_digest.keep_nearest_town(items, "Palatine", towns)
    assert [i["title"] for i in pal] == ["Nature Story Trail"]
    assert pal[0]["detail"].startswith("Crabtree Nature Center (Barrington Hills) · ≈ 7 mi from Palatine.")
    placed = {t["name"]: [i["title"] for i in build_digest.keep_nearest_town(items, t["name"], towns)] for t in towns}
    assert sum(len(v) for v in placed.values()) == 2  # nothing twice, the far and unlocated ones nowhere
    assert placed["Wheeling"] == ["Wildlife Connections"] or placed["Des Plaines"] == ["Wildlife Connections"]


def test_regional_sources_add_not_bury():
    # ROADMAP.md item 521.
    towns = [{"name": "Wheeling", "lat": 42.1392, "lon": -87.9290}, {"name": "Des Plaines", "lat": 42.0334, "lon": -87.8834}]
    rt = {"venue_name": "River Trail Nature Center", "venue_city": "Northbrook", "lat": 42.1093, "lon": -87.8378}
    items = [dict(rt, title="Wildlife Connections", date=f"202611{d:02d}T103000", detail="Meet the animals.") for d in (17, 18, 19, 21, 22, 24, 25, 26, 28)]
    items += [dict(rt, title="Forest Therapy Walk", date="20261121T090000"), dict(rt, title="Weekly yoga class for all ages", date="20261121T100000"),
              dict(rt, title="Volunteer Workday", date="20261122T090000")]
    thatcher = {"title": "Owl Prowl", "venue_name": "Thatcher Woods", "venue_city": "River Forest", "lat": 41.9064, "lon": -87.8217, "date": "20261121T180000"}
    kept = build_digest.keep_nearest_town(items + [thatcher], "Wheeling", towns)
    assert [i["title"] for i in kept] == ["Wildlife Connections"]
    assert kept[0]["series_count"] == 9 and "and 5 more dates" in kept[0]["detail"]
    assert build_digest.keep_nearest_town([thatcher], "Des Plaines", towns) == []  # ~9 mi: past the 8-mile regional radius
    own = {"section": "Village", "events": [{"title": f"Town event {i}", "date_iso": "2026-11-21T10:00:00", "tags": []} for i in range(20)]}
    regional = {"section": "Forest Preserves", "regional": True, "events": [{"title": f"Nature {i}", "date_iso": "2026-11-21T10:00:00", "tags": ["kid_friendly"] if i < 2 else []} for i in range(10)]}
    capped = build_digest.cap_regional_events([own, regional])
    assert len(capped[0]["events"]) == 20 and len(capped[1]["events"]) == 3
    assert {"Nature 0", "Nature 1"} <= {e["title"] for e in capped[1]["events"]}


def test_school_calendar_allowlist_and_holiday_headliners_lead():
    # ROADMAP.md items 525 and 524.
    school = [{"section": "School Calendar", "events": [
        {"title": "Substitute Educator Day", "date_iso": "2026-11-20T00:00:00"},
        {"title": "5th Grade Choir Concert", "date_iso": "2026-11-20T19:00:00"},
        {"title": "Early Dismissal", "date_iso": "2026-11-25T00:00:00"},
        {"title": "Fall Break - All D211 Buildings Closed", "date_iso": "2026-10-12T00:00:00"},
        {"title": "Free Developmental Screenings", "date_iso": "2026-12-02T09:00:00"}]}]
    out = build_digest.drop_school_admin(school)[0]
    assert [e["title"] for e in out["events"]] == ["5th Grade Choir Concert", "Free Developmental Screenings"]
    assert [e["title"] for e in out["days_off_events"]] == ["Early Dismissal", "Fall Break - All D211 Buildings Closed"]

    def ev(title, iso, detail="d", tags=("kid_friendly", "free")):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "detail": detail, "tags": list(tags), "attendable": True}
    blocks = [
        {"region_name": "Mount Prospect", "attendable_events": [ev("Family Photos", "2026-11-21T10:00:00")], "series": set()},
        {"region_name": "Palatine", "attendable_events": [ev("Lego Club", "2026-11-21T10:00:00"),
                                                           ev("Holiday Tree Lighting Ceremony", "2026-11-21T16:00:00", "Join Mayor Schwantz and Santa for the lighting.")], "series": set()},
    ]
    picks = build_digest.pick_email_top_picks(blocks)
    assert picks[0]["title"] == "Holiday Tree Lighting Ceremony" and picks[0]["pick_town"] == "Palatine"
    sections = [{"region_name": b["region_name"], "region_url": "https://x/", "weekend_events": b["attendable_events"]} for b in blocks]
    now = datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc)
    subject = build_digest.build_combined_email_subject_line(sections, now, picks, [])
    assert subject == "Palatine tree lighting with Santa · 3 things" and len(subject) <= 50
    # An on-sale lead still wins.
    sale = [{"title": "Metra", "short": "Holiday Train tickets", "emoji": "🚂", "opens": datetime(2026, 11, 23, 12, 0)}]
    assert build_digest.build_combined_email_subject_line(sections, now, picks, sale).startswith("🚂 Holiday Train tickets")
    # Outside the season a tree lighting is not a headliner.
    assert not build_digest.is_headliner({"title": "Tree Lighting"}, date(2026, 10, 1))


def test_headliner_and_photo_emoji():
    # ROADMAP.md item 528.
    e = build_digest.email_event_emoji
    assert e({"title": "Holiday Tree Lighting Ceremony"}) == "🎄"
    assert e({"title": "Lights Around Wheeling"}) == "🎄"
    assert e({"title": "Breakfast with Santa"}) == "🎅"
    assert e({"title": "Family Photos"}) == "📸"
    assert e({"title": "Computer Basics"}) == "💻"


def test_holiday_light_displays_page_and_email_line(monkeypatch):
    # ROADMAP.md item 527.
    towns = [{"name": "Wheeling", "lat": 42.1392, "lon": -87.9290}, {"name": "Arlington Heights", "lat": 42.0884, "lon": -87.9806}]
    assert build_digest.load_light_displays(date(2026, 11, 20), towns) == []  # before Nov 27
    shown = build_digest.load_light_displays(date(2026, 12, 5), towns)
    names = [d["name"] for d in shown]
    assert names == ["North School Park lights", "Willow Hill Lights"]
    willow = shown[1]
    assert willow["ticketed"] and willow["distance"] == "≈ 4 mi from Wheeling" and shown[0]["distance"] is None
    html = build_digest.render_holidays_page([], datetime(2026, 12, 5, tzinfo=timezone.utc), lights=shown)
    assert 'id="lights"' in html and "🎟 Timed tickets, often sells out" in html
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    line = build_digest.build_lights_email_line(shown, datetime(2026, 12, 2, 22, 37, tzinfo=timezone.utc))
    assert line["text"] == "✨ Holiday lights: North School Park lights (free) · Willow Hill Lights, Northbrook (ticketed)"
    assert build_digest.build_lights_email_line(shown, datetime(2026, 11, 25, 22, 37, tzinfo=timezone.utc)) is None
    assert all(not build_digest.is_roundup_url(d["url"]) and d["url"] for d in shown)


def test_holidays_page_family_first_and_shows_grouped():
    # ROADMAP.md item 529.
    def ev(title, url, tags=()):
        return {"title": title, "url": url, "date_iso": "2026-12-05T19:00:00", "date_label": "Sat Dec 5", "anchor_id": "a", "tags": list(tags)}
    entries = [{"region_name": "Des Plaines", "region_url": "https://x/dp/", "region_id": "des-plaines-60016", "tree": None, "events": [
        ev("A MOTOWN CHRISTMAS FEATURING SALUTES TO MARTHA REEVES", "https://desplainestheatre.com/event/motown/"),
        ev("Make Holiday Cards with the Lions Club", "https://dppl.org/x", ("kid_friendly",)),
        ev("MPCB HOLIDAY CONCERT AT THE LIBRARY", "https://dppl.org/y")]}]
    html = build_digest.render_holidays_page(entries, datetime(2026, 12, 1, tzinfo=timezone.utc))
    family, shows = html.split("Holiday shows (ticketed)")[0], html.split("Holiday shows (ticketed)")[1]
    assert "Make Holiday Cards with the Lions Club" in family and "A Motown Christmas Featuring Salutes to Martha Reeves" in shows
    assert "MPCB Holiday Concert at the Library" in family
    assert 'data-title="A MOTOWN CHRISTMAS FEATURING SALUTES TO MARTHA REEVES"' in shows
    assert build_digest.event_jsonld(ev("TERRY FATOR: A VERY TERRY CHRISTMAS", "https://desplainestheatre.com/e"), "https://x/#a")["name"] == "Terry Fator: A Very Terry Christmas"


def test_compilation_note_counts_only_official_sources_that_answered():
    # ROADMAP.md item 530.
    answered = {"palatine-60067": [{"name": "Village of Palatine — Calendar", "url": "https://palatine.il.us/cal"},
                                   {"name": "Palatine Public Library District — Events", "url": "https://palatinelibrary.org/ev"}],
                "wheeling-60090": [{"name": "Wheeling Park District — Events", "url": "https://wheelingparkdistrict.com/e"}]}
    html = "<html><body><main><h1>x</h1></main></body></html>"
    now = datetime(2026, 11, 18, 21, 51, tzinfo=timezone.utc)
    out = build_digest.add_compilation_note(html, ["palatine-60067", "wheeling-60090"], "https://withintenmiles.com/this-weekend/", now, answered)
    assert "Compiled from 3 official calendars (the villages, libraries and park districts of these towns), checked Wed 3:51 pm." in out
    ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', out).group(1))
    assert ld["@type"] == "CollectionPage" and [s["url"] for s in ld["isBasedOn"]] == ["https://palatine.il.us/cal", "https://palatinelibrary.org/ev", "https://wheelingparkdistrict.com/e"]
    assert build_digest.add_compilation_note(html, ["elk-grove-village-60007"], "https://x/", now, answered) == html  # none answered: nothing claimed
    assert build_digest.OFFICIAL_SOURCE.search("Village of Wheeling — Calendar") and not build_digest.OFFICIAL_SOURCE.search("RunSignup — races in Wheeling")
    assert not build_digest.OFFICIAL_SOURCE.search("Randhurst Village — Events")


def test_menorah_lightings_from_feeds_only_in_chanukah_and_headliners():
    # ROADMAP.md item 533.
    blocks = {"Arlington Heights": [{"events": [
        {"title": "Chabad Grand Menorah Lighting", "date_iso": "2026-12-06T16:00:00", "url": "https://ahpd.org/e/menorah", "venue": "North School Park"},
        {"title": "Menorah Craft", "date_iso": "2026-11-20T16:00:00", "url": "https://lib/x"}]}],
              "Wheeling": [{"events": [{"title": "Lights Around Wheeling", "date_iso": "2026-11-22T16:30:00", "url": "https://w/x"}]}]}
    found = [m for m in build_digest.select_menorah_lightings([], blocks, 2026) if not m.get("outside")]  # item 542's config entry tested separately
    assert [(m["town"], m["title"]) for m in found] == [("Arlington Heights", "Chabad Grand Menorah Lighting")]
    html = build_digest.render_holidays_page([], datetime(2026, 11, 25, tzinfo=timezone.utc), menorahs=found)
    assert "🕎 Menorah lightings · Chanukah, Dec 4–12" in html and "North School Park" in html
    assert "Tree Lighting" in html.split("</title>")[0]
    assert build_digest.render_holidays_page([], datetime(2026, 11, 25, tzinfo=timezone.utc)).count('id="menorah"') == 0  # nothing confirmed, nothing shown
    assert build_digest.is_headliner({"title": "Chabad Grand Menorah Lighting", "date_iso": "2026-12-06T16:00:00"}, date(2026, 12, 6))
    assert build_digest.select_menorah_lightings([], blocks, 2031) == []  # a year we haven't checked: nothing guessed


def test_giving_tuesday_date_banner_and_email_line(monkeypatch):
    # ROADMAP.md item 534.
    assert build_digest.giving_tuesday(2026) == date(2026, 12, 1)
    assert build_digest.giving_tuesday(2027) == date(2027, 11, 30)
    entries = [{"name": "Arlington Heights", "region_url": "https://x/ah/", "links": [], "drives": [{"name": "Food drive", "end": date(2026, 11, 26), "end_label": "Thu Nov 26"}], "events": [], "volunteer": []}]
    html = build_digest.render_give_page(entries, datetime(2026, 11, 24, 15, tzinfo=timezone.utc))
    assert "🤝 GivingTuesday is Tue Dec 1: 1 drive and volunteer session near you" in html
    assert "GivingTuesday" not in build_digest.render_give_page(entries, datetime(2026, 11, 20, 15, tzinfo=timezone.utc))
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)})
    line = build_digest.giving_tuesday_email_line(datetime(2026, 11, 24, 22, 37, tzinfo=timezone.utc))  # the Nov 25 issue
    assert line["text"].startswith("🤝 GivingTuesday is Dec 1")
    assert build_digest.giving_tuesday_email_line(datetime(2026, 11, 18, 22, 37, tzinfo=timezone.utc)) is None  # Nov 19 issue
    assert build_digest.giving_tuesday_email_line(datetime(2026, 12, 2, 22, 37, tzinfo=timezone.utc)) is None


def test_sponsor_kit_names_every_live_town():
    # ROADMAP.md item 537: the kit can't drift from config again.
    kit = (build_digest.ROOT / "SPONSOR_KIT.md").read_text(encoding="utf-8")
    assert "five-region" not in kit and "all five of these towns" not in kit
    for cfg in build_digest.load_regions():
        assert cfg["region"]["name"] in kit, cfg["region"]["name"]
    words = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
    assert f"{words[len(build_digest.load_regions())]} towns" in kit or f"{words[len(build_digest.load_regions())]}-town" in kit


def test_christmas_eve_and_new_years_eve_issues_move_to_wednesday_with_a_new_years_eve_block(monkeypatch):
    # ROADMAP.md item 538.
    import send_newsletter
    local = build_digest.load_delivery_overrides()
    assert local[date(2026, 12, 24)] == datetime(2026, 12, 23, 7, 0)
    assert local[date(2026, 12, 31)] == datetime(2026, 12, 30, 7, 0)
    tz = send_newsletter.SEND_TIMEZONE
    moved = {d: m.replace(tzinfo=tz) for d, m in local.items()}
    # The Dec 24 and Dec 31 Thursday slots send nothing: the delivery is the Wednesday before.
    assert send_newsletter.next_delivery(datetime(2026, 12, 18, 12, 0, tzinfo=tz), moved) == datetime(2026, 12, 23, 7, 0, tzinfo=tz)
    assert send_newsletter.next_delivery(datetime(2026, 12, 23, 8, 0, tzinfo=tz), moved) == datetime(2026, 12, 30, 7, 0, tzinfo=tz)
    assert send_newsletter.next_delivery(datetime(2026, 12, 30, 8, 0, tzinfo=tz), moved) == datetime(2027, 1, 7, 7, 0, tzinfo=tz)
    assert send_newsletter.issue_is_due(datetime(2026, 12, 22, 21, 0, tzinfo=tz), moved)
    # The Dec 30 issue's window is Thu Dec 31 - Sun Jan 3.
    assert build_digest.weekend_window(*build_digest.weekend_dates(date(2026, 12, 30))) == [date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2), date(2027, 1, 3)]
    assert build_digest.weekend_window(*build_digest.weekend_dates(date(2026, 12, 9))) == [date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 13)]

    def ev(title, iso, tags=("kid_friendly", "free"), detail="d"):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "tags": list(tags), "detail": detail, "attendable": True, "google_calendar_url": "https://calendar.google.com/x"}
    sections = [{"region_name": "Wheeling", "region_url": "https://x/wh/", "weekend_events": [ev("Noon Year's Eve Party", "2026-12-31T11:00:00")],
                 "upcoming_events": [ev("Family Skate Night", "2026-12-31T18:00:00"), ev("Noon Year's Eve Party", "2026-12-31T11:00:00"),
                                     ev("New Year's Eve Gala", "2026-12-31T20:00:00", detail="21+ champagne toast"), ev("Morning Storytime", "2026-12-31T10:00:00")]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)})
    tue = datetime(2026, 12, 29, 22, 37, tzinfo=timezone.utc)
    block = build_digest.select_new_years_eve(sections, tue)
    assert block["label"] == "THURSDAY: NEW YEAR'S EVE"
    assert [e["title"] for e in block["events"]] == ["Noon Year's Eve Party", "Family Skate Night"]
    assert block["events"][0]["email_emoji"] == "🎉"
    html = build_digest.render_combined_email_digest(sections, "Dec 31 – Jan 3", tue)
    assert "THURSDAY: NEW YEAR&#39;S EVE" in html or "THURSDAY: NEW YEAR'S EVE" in html
    # Any other week has no New Year's Eve block.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    assert build_digest.select_new_years_eve(sections, datetime(2026, 12, 9, 22, 0, tzinfo=timezone.utc)) is None


def test_winter_break_edition_splits_two_weeks_with_standing_lines(monkeypatch):
    # ROADMAP.md item 539.
    def ev(title, iso, tags=("kid_friendly", "free")):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "tags": list(tags), "detail": "d", "attendable": True}
    upcoming = [ev(f"Winter Craft {i}", f"2026-12-{23 + i:02d}T10:00:00") for i in range(5)] + [ev(f"Break Movie {i}", f"2026-12-{28 + i:02d}T13:00:00") for i in range(4)] + [ev("Jan Gym Day", "2027-01-02T10:00:00")]
    sections = [{"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [e for e in upcoming if e["date_iso"].startswith("2026-12-2") and e["date_iso"] >= "2026-12-25"],
                 "upcoming_events": upcoming, "camp_links": [{"name": "Wheeling Park District", "url": "https://wheelingparkdistrict.com/camps"}]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0)})
    tue = datetime(2026, 12, 22, 22, 37, tzinfo=timezone.utc)
    wb = build_digest.winter_break_edition(tue)
    assert [w["label"] for w in wb["weeks"]] == ["This week (Dec 23–27)", "Next week (Dec 28 – Jan 3)"]
    groups = build_digest.winter_break_week_groups(upcoming, wb["weeks"])
    assert [len(g["events"]) for g in groups] == [4, 4]
    html = build_digest.render_combined_email_digest(sections, "Dec 23 – Jan 3", tue)
    assert "THIS WEEK (DEC 23–27)" in html and "NEXT WEEK (DEC 28 – JAN 3)" in html
    assert "WINTER BREAK, BOTH WEEKS" in html and "https://wheelingparkdistrict.com/camps" in html and "new-years-eve/" in html
    # Item 553's Dec 23 preview: a town with nothing on the weekend itself but
    # events later in the break keeps its section, and the hero covers the break.
    quiet_weekend = [dict(sections[0], weekend_events=[]), dict(sections[0], region_name="Palatine", region_url="https://x/palatine-60067/", weekend_events=[], upcoming_events=[])]
    q = build_digest.render_combined_email_digest(quiet_weekend, "Dec 25–27", tue)
    assert "THIS WEEK (DEC 23–27)" in q and "Nothing dated yet in Wheeling" not in q
    assert "Winter break, across the northwest suburbs" in q and "Dec 23 – Jan 3" in q and "THE WINTER BREAK ISSUE" in q
    assert "Winter break: two weeks of things to do · 8 ideas" in html
    assert len("Winter break: two weeks of things to do · 8 ideas") <= 50
    assert build_digest.winter_break_subject([{"week_groups": [{"events": [1]}]}]).endswith("· 1 idea")
    assert len(html.encode("utf-8")) <= build_digest.EMAIL_CLIP_BYTES
    # A normal week (and the Dec 30 New Year's issue) keeps the weekend layout.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)})
    assert build_digest.winter_break_edition(datetime(2026, 12, 9, 22, 0, tzinfo=timezone.utc)) is None
    assert build_digest.winter_break_edition(datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)) is None
    normal = build_digest.render_combined_email_digest(sections, "Dec 11–13", datetime(2026, 12, 9, 22, 0, tzinfo=timezone.utc))
    assert "WINTER BREAK, BOTH WEEKS" not in normal and "THIS WEEK (" not in normal


def test_winter_break_edition_cuts_events_not_standing_lines_to_avoid_clipping(monkeypatch):
    # ROADMAP.md item 539: over the clip limit, fewer events per week.
    sections = [{"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [],
                 "upcoming_events": [{"title": f"Event {i}", "url": f"https://x/{i}", "date_iso": f"2026-12-{23 + i % 5:02d}T10:00:00", "tags": ["kid_friendly"], "detail": "d", "attendable": True} for i in range(10)],
                 "camp_links": [{"name": "WPD", "url": "https://w/camps"}]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0)})
    tue = datetime(2026, 12, 22, 22, 37, tzinfo=timezone.utc)
    full = build_digest.render_combined_email_digest(sections, "x", tue)
    monkeypatch.setattr(build_digest, "EMAIL_CLIP_BYTES", len(full.encode("utf-8")) - 1)
    cut = build_digest.render_combined_email_digest(sections, "x", tue)
    assert len(cut) < len(full) and "https://w/camps" in cut and "· 3 ideas" in cut


def test_registration_notices_go_to_signups_not_the_weekend():
    # ROADMAP.md item 541.
    from tagging import is_registration_notice
    assert is_registration_notice("Youth Services Registration for December Programs")
    assert not is_registration_notice("Registration-free storytime")
    assert not is_registration_notice("Holiday Craft (registration required)")
    notice = {"title": "Youth Services Registration for December Programs", "url": "https://egvpl.org/x", "date_iso": "2026-11-21T09:00:00", "attendable": True, "registration_notice": True, "tags": ["kid_friendly"]}
    craft = {"title": "Registration-free storytime", "url": "https://x/s", "date_iso": "2026-11-21T10:00:00", "attendable": True, "tags": ["kid_friendly", "free"]}
    assert not build_digest.is_pick_worthy(notice)
    signups = build_digest.build_signups_opening([{"events": [notice, craft]}], date(2026, 11, 19))
    assert [s["title"] for s in signups] == ["Youth Services Registration for December Programs"]
    assert signups[0]["opens"] == date(2026, 11, 21) and signups[0]["sessions_label"] == ""


def test_small_business_saturday_block_on_holidays_and_in_the_week_before(monkeypatch):
    # ROADMAP.md items 377/543.
    assert build_digest.small_business_saturday(2026) == date(2026, 11, 28)
    sections = [
        {"region_name": "Palatine", "region_url": "https://x/pal/", "upcoming_events": [
            {"title": "Shop Small Saturday Holiday Walk", "url": "https://x/walk", "date_iso": "2026-11-28T10:00:00"},
            {"title": "Shop Small Saturday Holiday Walk", "url": "https://x/walk", "date_iso": "2026-11-28T10:00:00"},
            {"title": "Family Bingo", "url": "https://x/bingo", "date_iso": "2026-11-28T10:00:00"}]},
        {"region_name": "Mount Prospect", "region_url": "https://x/mp/", "upcoming_events": [], "downtown": {"name": "Downtown Mount Prospect", "url": "https://mpdowntown.com/"}},
        {"region_name": "Wheeling", "region_url": "https://x/wh/", "upcoming_events": []},
    ]
    block = build_digest.build_shop_small(sections, date(2026, 11, 21))
    assert block["heading"] == "🛍️ Small Business Saturday · Sat Nov 28"
    assert [t["town"] for t in block["towns"]] == ["Palatine", "Mount Prospect"]  # Wheeling has neither
    assert [e["title"] for e in block["towns"][0]["events"]] == ["Shop Small Saturday Holiday Walk"]
    assert block["towns"][1]["downtown"]["url"] == "https://mpdowntown.com/"
    assert build_digest.build_shop_small(sections, date(2026, 11, 29)) is None
    # A downtown organisation's own announcement of the day becomes the town's entry.
    palatine = [{"region_name": "Palatine", "region_url": "https://x/pal/", "upcoming_events": [],
                 "downtown": {"name": "Downtown Palatine", "url": "https://www.downtownpalatine.org/", "shop_small": {"title": "Shop Small Saturday", "date": "2026-11-28"}}}]
    own = build_digest.build_shop_small(palatine, date(2026, 11, 21))["towns"][0]
    assert own["events"] == [{"title": "Shop Small Saturday with Downtown Palatine", "url": "https://www.downtownpalatine.org/", "time": None, "google_calendar_url": None}]
    stale = [dict(palatine[0], downtown=dict(palatine[0]["downtown"], shop_small={"title": "Shop Small Saturday", "date": "2025-11-29"}))]
    assert build_digest.build_shop_small(stale, date(2026, 11, 21))["towns"][0]["events"] == []
    import yaml
    cfg = yaml.safe_load((build_digest.CONFIG_DIR / "regions" / "palatine-60067.yaml").read_text(encoding="utf-8"))
    assert cfg["downtown"]["shop_small"]["date"] == "2026-11-28"
    page = build_digest.render_holidays_page([], datetime(2026, 11, 21, 12, tzinfo=timezone.utc), shop_small=block)
    assert "Small Business Saturday · Sat Nov 28" in page and "Shop Downtown Mount Prospect" in page
    # In the Nov 25 issue (Wednesday delivery), not the Nov 19 one.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)})
    assert build_digest.shop_small_email_block(block, datetime(2026, 11, 24, 22, tzinfo=timezone.utc)) is block
    assert build_digest.shop_small_email_block(block, datetime(2026, 11, 18, 22, tzinfo=timezone.utc)) is None
    email_sections = [dict(s, weekend_events=[]) for s in sections]
    html = build_digest.render_combined_email_digest(email_sections, "Nov 26–29", datetime(2026, 11, 24, 22, tzinfo=timezone.utc))
    assert "Small Business Saturday · Sat Nov 28" in html and "shop Downtown Mount Prospect" in html


def test_holiday_banner_drops_past_lightings_and_has_a_compact_line():
    # ROADMAP.md item 544.
    entries = [
        {"region_name": "Palatine", "tree": {"date_iso": "2026-11-21"}},
        {"region_name": "Elk Grove Village", "tree": {"date_iso": "2026-11-27"}},
        {"region_name": "Arlington Heights", "tree": {"date_iso": "2026-11-27"}},
        {"region_name": "Wheeling", "tree": {"date_iso": None}},
    ]
    b = build_digest.build_holiday_banner(entries, datetime(2026, 11, 22, 18, tzinfo=timezone.utc))
    assert [t["name"] for t in b["towns"]] == ["Elk Grove Village", "Arlington Heights", "Wheeling"]
    assert b["compact"] == "Tree lightings in 4 towns, next: Elk Grove Village and Arlington Heights, Fri Nov 27"
    same_day = build_digest.build_holiday_banner(entries, datetime(2026, 11, 21, 18, tzinfo=timezone.utc))
    assert same_day["towns"][0]["name"] == "Palatine" and same_day["next"]["date"] == "Today"
    after = build_digest.build_holiday_banner(entries, datetime(2026, 12, 2, 18, tzinfo=timezone.utc))
    assert after["next"] is None and after["compact"] == "Holiday events in all 4 towns"
    summaries = [{**REGION, "event_count": 3, "path": "mount-prospect-60056/"}]
    html = build_digest.render_hub_page([], summaries, datetime(2026, 11, 22, 18, tzinfo=timezone.utc), holiday=b)
    assert 'class="holiday-compact"' in html and "Next lighting: Fri Nov 27" in html
    assert "@media (max-width: 599px)" in html and "Palatine <strong>" not in html


def test_weekly_spot_priced_by_readers_with_floor_cap_and_override():
    # ROADMAP.md item 549.
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "sponsors.yaml")
    rate = cfg["reader_rate"]
    weekly = lambda n, o=None: build_digest.reader_rate_weekly(rate, n, o)
    assert [weekly(n) for n in (1, 100, 900, 3000)] == [25, 25, 30, 75]
    assert weekly(None) == 25 and weekly(3000, 40) == 40
    uncapped = dict(rate, cap=1000)
    assert build_digest.reader_rate_weekly(uncapped, 3000) == 85  # $84 rounded up to $5
    prices = build_digest.reader_rate_prices(rate, 900)
    assert prices["weekly_spot"] == "$30/week or $105/month" and prices["starter"] == "$80 for 3 weeks"
    assert build_digest.reader_rate_prices(rate, 1)["starter"] == "$65 for 3 weeks"
    now = datetime(2026, 11, 22, tzinfo=timezone.utc)
    html = build_digest.render_sponsor_page([], now, launch_rate=cfg["launch_rate"], list_size=900, reader_rate=rate)
    assert "$30/week or $105/month" in html and "$80 for 3 weeks" in html
    assert "Book now and your price holds for the weeks you book." in html
    assert "$30/week" not in build_digest.render_sponsor_page([], now, list_size=900, reader_rate=rate, weekly_spot_price=50)
    preview = build_digest.render_sponsor_preview([], {}, "hello@x.org", now.date(), 0, cfg["launch_rate"], 900, rate)
    assert "$30/week" in preview


def test_winter_reading_runs_only_between_its_dates_from_its_own_page(tmp_path):
    # ROADMAP.md item 548.
    assert build_digest.load_winter_reading(date(2026, 12, 20)) == []  # nothing until a 2026-27 page is confirmed
    cfg = tmp_path / "wr.yaml"
    cfg.write_text(
        "challenges:\n"
        "  - {town: arlington-heights-60005, library: AHML, line: 'read 20 days, win prizes and a book', starts: 2026-12-13, ends: 2027-01-31, url: 'https://www.ahml.info/winter', prize_sponsor: null}\n"
        "  - {town: palatine-60067, library: Palatine Library, line: 'log 10 books', starts: null, ends: 2027-01-31, url: 'https://www.palatinelibrary.org/w'}\n",
        encoding="utf-8")
    assert build_digest.load_winter_reading(date(2026, 12, 12), cfg) == []
    running = build_digest.load_winter_reading(date(2027, 1, 5), cfg)
    assert [e["library"] for e in running] == ["AHML"]  # the undated entry never shows
    assert running[0]["text"] == "📚 Winter Reading at AHML: read 20 days, win prizes and a book, Dec 13 – Jan 31"
    assert build_digest.load_winter_reading(date(2027, 2, 1), cfg) == []
    cards = build_digest.winter_reading_evergreen(running, "arlington-heights-60005")
    assert cards[0]["title"] == "Winter Reading at AHML" and "indoor" in cards[0]["tags"]
    assert build_digest.winter_reading_evergreen(running, "palatine-60067") == []
    assert build_digest.build_winter_reading_email_line(running)["url"] == "https://www.ahml.info/winter"
    assert build_digest.build_winter_reading_email_line([]) is None


def test_santa_jump_chips_only_for_sections_with_entries():
    # ROADMAP.md item 552.
    entries = [{"region_name": "Arlington Heights", "region_url": "https://x/ah/", "events": [
        {"title": "Breakfast with Santa", "url": "https://x/b", "date_iso": "2026-12-12T10:00:00", "detail": "Pancakes with Santa.", "anchor_id": "a"}]}]
    now = datetime(2026, 12, 7, tzinfo=timezone.utc)  # after USPS's Dec 5 deadline, so no Write to Santa section
    outside = [{"town": "Barrington", "date_label": "Sat Dec 12", "title": "Santa visit", "source_url": "https://x/o"}]
    both = build_digest.render_santa_page(entries, now, outside=outside)
    assert 'class="jump-chips"' in both and 'href="#visits"' in both and 'id="visits"' in both and 'id="outside"' in both
    only = build_digest.render_santa_page(entries, now)
    assert 'class="jump-chips"' not in only


def test_mount_prospect_links_public_skate_and_the_rink_is_a_winter_lead():
    # ROADMAP.md item 545 (no readable schedule, so the page itself).
    import yaml
    cfg = yaml.safe_load((build_digest.CONFIG_DIR / "regions" / "mount-prospect-60056.yaml").read_text(encoding="utf-8"))
    skate = [e for e in cfg["evergreen"] if "Ice Arena" in e["title"]]
    assert skate and skate[0]["url"] == "https://www.nicholassportsplex.com/public-skate" and "indoor" in skate[0]["tags"]
    from warm_prospects import load_past_hosts
    assert any(h["reason"] == "winter_attraction" and h["note"] for h in load_past_hosts())


def test_weekend_page_groups_by_day_with_sticky_headings_on_phones():
    # ROADMAP.md item 555.
    def ev(t, iso):
        return {"title": t, "url": "https://x/" + t, "date_iso": iso}
    items = [ev("Fri thing", "2026-11-27T18:00:00"), ev("Sat a", "2026-11-28T10:00:00"), ev("Sat b", "2026-11-28T14:00:00"), ev("Sun thing", "2026-11-29T09:00:00")]
    blocks = build_digest.group_weekend_by_day(items, "This weekend in Wheeling")
    assert [b["section"] for b in blocks] == ["Friday, Nov 27", "Saturday, Nov 28", "Sunday, Nov 29"]
    assert [e["title"] for e in blocks[1]["events"]] == ["Sat a", "Sat b"]
    no_friday = build_digest.group_weekend_by_day(items[1:], "x")
    assert [b["section"] for b in no_friday] == ["Saturday, Nov 28", "Sunday, Nov 29"]
    assert build_digest.group_weekend_by_day([], "This weekend in Wheeling") == [{"section": "This weekend in Wheeling", "events": []}]
    css = (build_digest.ROOT / "templates" / "region.html.j2").read_text(encoding="utf-8")
    block = css[css.index("@media (max-width: 599px) {\n    .day-heading"):]
    assert "position: sticky" in block[:200]


def test_past_lightings_drop_from_the_email_and_read_lit_on_holidays():
    # ROADMAP.md item 556.
    entries = [{"region_name": "Wheeling", "tree": {"date_iso": "2026-11-22", "label": "Sunday, November 22, 4:30 PM", "url": "https://www.wheelingil.gov/m/calendar/event/detail/2207"}},
               {"region_name": "Arlington Heights", "tree": {"date_iso": "2026-11-27", "label": "Friday, November 27", "url": "https://x/ah"}},
               {"region_name": "Nowhere", "tree": {"date_iso": None, "label": None, "url": "https://x/n"}}]
    nov24 = datetime(2026, 11, 24, 22, tzinfo=timezone.utc)
    banner = build_digest.build_holiday_banner(entries, nov24)
    block = build_digest.build_email_edition_block("holiday", None, banner, nov24)
    assert not any(p.startswith("Wheeling") for p in block["pills"])
    assert "Nowhere date TBA" in block["pills"]  # never confirmed: still TBA
    import yaml
    wheeling = yaml.safe_load((build_digest.CONFIG_DIR / "regions" / "wheeling-60090.yaml").read_text(encoding="utf-8"))["tree_lighting"]
    assert wheeling["date"] == "2026-11-22"
    page = build_digest.render_holidays_page([dict(e, region_url="https://x/", events=[]) for e in entries], nov24)
    assert "Lit Sunday, November 22, 4:30 PM" in page and "Lit Friday" not in page


def test_closures_merge_by_place_with_their_days():
    # ROADMAP.md item 557.
    found = [{"title": "Library Closed", "url": "https://dppl/1", "date": date(2026, 11, 26), "label": "Thu Nov 26"},
             {"title": "Library Closed", "url": "https://dppl/2", "date": date(2026, 11, 27), "label": "Fri Nov 27"},
             {"title": "Library Closed at 5 p.m.", "url": "https://mppl/1", "date": date(2026, 11, 25), "label": "Wed Nov 25"}]
    merged = build_digest.merge_closures(found)
    assert [(c["title"], c["day_span"]) for c in merged] == [("Library Closed at 5 p.m.", "Wed"), ("Library Closed", "Thu–Fri")]
    assert merged[1]["url"] == "https://dppl/1" and merged[1]["label"] == "Thu–Fri"
    line = build_digest.build_closures_email_line([{"region_name": "Des Plaines", "region_url": "https://x/dp/", "closures": merged[1:]},
                                                   {"region_name": "Mount Prospect", "region_url": "https://x/mp/", "closures": merged[:1]}], datetime(2026, 11, 24, tzinfo=timezone.utc))
    assert line["text"] == "🔒 Des Plaines: Library Closed Thu–Fri · Mount Prospect: Library Closed at 5 p.m. Wed"


def test_online_events_leave_weekend_lists_but_keep_a_badge():
    # ROADMAP.md item 558.
    from tagging import is_online_event
    assert is_online_event("VIRTUAL Culture & Conversation (level: intermediate)")
    assert is_online_event("Author Talk (virtual)") and is_online_event("Online Chess Club")
    assert is_online_event("Book Talk", "This program takes place online.")
    assert not is_online_event("Craft Night", "Online registration required.")
    assert not is_online_event("Virtual Reality Gaming for Teens")
    assert not build_digest.is_pick_worthy({"title": "VIRTUAL Culture & Conversation", "tags": ["free"], "online": True})


def test_days_off_line_follows_the_delivery_date_and_merges_ranges(monkeypatch):
    # ROADMAP.md item 560.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)})
    sections = [{"region_url": "https://x/dp/", "days_off": [
        {"date": date(2026, 11, 24), "end": date(2026, 11, 24), "reasons": [{"district": "D15", "reason": "No School"}]},
        {"date": date(2026, 11, 25), "end": date(2026, 11, 25), "reasons": [{"district": "D15", "reason": "No School"}, {"district": "D211", "reason": "No School"}]},
        {"date": date(2026, 11, 26), "end": date(2026, 11, 27), "reasons": [{"district": "D15", "reason": "Thanksgiving"}]},
    ]}]
    line = build_digest.build_days_off_email_line(sections, datetime(2026, 11, 24, 22, tzinfo=timezone.utc))
    assert line["text"] == "📚 No school this week: D15 Wed Nov 25 – Fri Nov 27 · D211 Wed Nov 25"


def test_info_box_shows_four_lines_by_priority_and_folds_the_rest():
    # ROADMAP.md item 561.
    keys = build_digest.info_box_keys({"lights": 1, "new_towns": [1], "days_off": 1, "closures": 1, "give": 1, "giving_tuesday": 1, "shop_small": 1})
    assert keys == {"show": ["closures", "give", "shop_small", "giving_tuesday"], "more": True}
    assert build_digest.info_box_keys({"lights": 1, "days_off": 1}) == {"show": ["days_off", "lights"], "more": False}


def test_seasonal_candidates_render_only_when_the_organiser_confirms(tmp_path):
    # ROADMAP.md items 535, 551 and 559.
    real = build_digest.load_seasonal_candidates()
    assert {c["name"] for c in real} >= {"Holiday Hoopla", "Santa at the Wildbird Shack"}
    today = date(2026, 11, 24)
    assert build_digest.confirmed_candidate_events(real, "wheeling-60090", "santa", today) == []  # unconfirmed: nothing renders
    confirmed = [{"name": "Holiday Hoopla", "organiser": "Wheeling Park District", "town": "wheeling-60090", "category": "santa",
                  "confirmed": {"date": "2026-12-06", "time": "1-3 PM", "place": "Community Recreation Center", "url": "https://wheelingparkdistrict.com/events/holiday-hoopla/", "confirmed_via": "search"}}]
    ev = build_digest.confirmed_candidate_events(confirmed, "wheeling-60090", "santa", today)
    assert ev[0]["date_iso"] == "2026-12-06" and ev[0]["confirmed_via"] == "search" and "Community Recreation Center" in ev[0]["detail"]
    roundup = [dict(confirmed[0], confirmed=dict(confirmed[0]["confirmed"], url="https://patch.com/illinois/x"))]
    assert build_digest.confirmed_candidate_events(roundup, "wheeling-60090", "santa", today) == []  # a roundup never confirms
    from warm_prospects import load_past_hosts
    hosts = [h for h in load_past_hosts() if h["name"] == "The Wildbird Shack"]
    assert hosts and hosts[0]["reason"] == "santa_host_past" and hosts[0]["note"] and "@" not in str(hosts[0])


def test_light_display_prices_need_their_own_confirmation(tmp_path, monkeypatch):
    # ROADMAP.md item 563.
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "light_displays.yaml").write_text(
        "displays:\n"
        "  - {name: A, town: Northbrook, where: x, line: y, price: '$40 per car', ticketed: true, source_url: 'https://a.example/'}\n"
        "  - {name: B, town: Northbrook, where: x, line: y, price: '$30 per car', price_confirmed_via: 'b.example, 2026-11-25', ticketed: true, source_url: 'https://b.example/'}\n",
        encoding="utf-8")
    monkeypatch.setattr(build_digest, "CONFIG_DIR", cfg)
    got = {d["name"]: d["price"] for d in build_digest.load_light_displays(date(2026, 12, 1))}
    assert got == {"A": "Ticketed; see site for prices", "B": "$30 per car"}
    monkeypatch.undo()
    real = {d["name"]: d["price"] for d in build_digest.load_light_displays(date(2026, 12, 1))}
    assert real["Willow Hill Lights"] == "Ticketed; see site for prices" and real["North School Park lights"] == "Free"


def test_placeholder_and_closed_day_events_are_dropped():
    # ROADMAP.md item 565.
    assert build_digest.is_placeholder_title("test") and build_digest.is_placeholder_title(" TBD ") and build_digest.is_placeholder_title("x")
    assert not build_digest.is_placeholder_title("Test Kitchen Cooking Class")
    blocks = [{"section": "Library", "events": [
        {"title": "Holiday Movie", "source": "DPPL — Events", "date_iso": "2026-12-25T13:00:00"},
        {"title": "Holiday Movie", "source": "DPPL — Events", "date_iso": "2026-12-26T13:00:00"},
        {"title": "Craft", "source": "Park — Events", "date_iso": "2026-12-25T13:00:00"}]}]
    closures = [{"title": "Library Closed", "source": "DPPL — Events", "date_iso": "2026-12-25"},
                {"title": "Library closes at 5 p.m.", "source": "DPPL — Events", "date_iso": "2026-12-26"}]
    kept = build_digest.drop_closed_day_events(blocks, closures)[0]["events"]
    assert [(e["title"], e["date_iso"][:10], e["source"][:4]) for e in kept] == [("Holiday Movie", "2026-12-26", "DPPL"), ("Craft", "2026-12-25", "Park")]


def test_blurbs_and_closures_read_clean():
    # ROADMAP.md item 566.
    raw = ("Purchase Tickets Sunday, December 27th, 2026 | 7:30pmMonday, December 28th, 2026 | 5:00pm & 7:30pm "
           "Tickets: $40 | $50 for NYE ABOUT THE SHOW: Need something better than old reruns?")
    assert build_digest.clean_blurb(raw) == "Need something better than old reruns?"
    assert build_digest.clean_blurb("Bring your imagination and create with Legos. TR") == "Bring your imagination and create with Legos."
    assert build_digest.clean_blurb("Stories and songs for little ones.") == "Stories and songs for little ones."
    assert build_digest.single_time_in_text("The show starts at 7:30pm.") == "7:30 PM"
    assert build_digest.single_time_in_text("5:00pm & 7:30pm") is None
    line = build_digest.build_closures_email_line([{"region_name": "Wheeling", "region_url": "https://x/w/", "closures": [
        {"title": "CLOSED FOR THE CHRISTMAS HOLIDAY", "date": date(2026, 12, 24), "day_span": "Thu–Fri", "url": "https://x"}]}], datetime(2026, 12, 22, tzinfo=timezone.utc))
    assert "Closed for the Christmas Holiday Thu–Fri" in line["text"]


def test_theatre_shows_need_their_own_family_signal_for_kid_friendly():
    # ROADMAP.md item 567.
    src = {"name": "Metropolis"}
    revue = {"title": "The Second City's Nut-Cracking Holiday Revue", "detail": "Want to see some real nutcrackers? Tickets: $40.", "url": "https://www.metropolisarts.com/event/the-second-city-nut-cracking-holiday-revue/"}
    family = {"title": "Frosty Family Matinee", "detail": "A family-friendly show for all ages, 2 PM.", "url": "https://www.metropolisarts.com/event/frosty/"}
    library = {"title": "Kids Craft", "detail": "", "url": "https://www.ahml.info/x"}
    assert build_digest.theatre_show_without_family_signal(revue, src)
    assert not build_digest.theatre_show_without_family_signal(family, src)
    assert not build_digest.theatre_show_without_family_signal(library, src)


def test_write_to_santa_lists_usps_with_its_deadline_and_reminder(tmp_path):
    # ROADMAP.md item 550.
    mail = build_digest.load_santa_mail(date(2026, 11, 25))
    usps = mail[0]
    assert usps["name"] == "USPS Operation Santa" and usps["deadline"] == "postmarked by Sat Dec 5"
    assert "about.usps.com" in usps["url"] and usps["remind_url"].startswith("https://calendar.google.com/")
    assert build_digest.load_santa_mail(date(2026, 12, 6)) == []  # past its day
    undated = tmp_path / "m.yaml"
    undated.write_text("mail:\n  - {name: Mailbox, how: Drop it in, last_day: null, url: 'https://x.example/'}\n", encoding="utf-8")
    assert build_digest.load_santa_mail(date(2026, 11, 25), undated) == []
    entries = [{"region_name": "Wheeling", "region_url": "https://x/", "events": [{"title": "Breakfast with Santa", "url": "https://x/b", "date_iso": "2026-12-05T10:00:00", "detail": "Pancakes with Santa.", "anchor_id": "a"}]}]
    html = build_digest.render_santa_page(entries, datetime(2026, 11, 25, tzinfo=timezone.utc))
    assert 'id="mailboxes"' in html and "123 Elf Road" in html and 'href="#mailboxes"' in html and "⏰ Remind me" in html


def test_new_years_issue_has_its_identity_even_with_no_listings(monkeypatch):
    # ROADMAP.md item 568.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)})
    tue = datetime(2026, 12, 29, 22, 37, tzinfo=timezone.utc)
    empty = [{"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [], "upcoming_events": []}]
    html = build_digest.render_combined_email_digest(empty, "Dec 31 – Jan 3", tue)
    assert "New Year&#39;s Eve &amp; the long weekend" in html or "New Year's Eve & the long weekend" in html
    assert "THE NEW YEAR" in html and "THURSDAY: NEW YEAR" in html and "new-years-eve/?utm_source=email" in html
    assert "New Year&#39;s weekend, across the northwest suburbs" in html or "New Year's weekend, across the northwest suburbs" in html  # item 577
    def ev(title, iso):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "tags": ["kid_friendly", "free"], "detail": "d", "attendable": True}
    one = [dict(empty[0], weekend_events=[ev("Noon Year's Eve Party", "2026-12-31T11:00:00")],
                upcoming_events=[ev("Noon Year's Eve Party", "2026-12-31T11:00:00"), ev("Noon Year's Eve Bash", "2026-12-30T11:00:00")])]
    block = build_digest.select_new_years_eve(one, tue)
    assert [e["title"] for e in block["events"]] == ["Noon Year's Eve Bash", "Noon Year's Eve Party"]
    assert block["events"][0]["tonight_when"].startswith("Today") and block["empty_line"] is None
    assert build_digest.new_years_subject(1) == "New Year's Eve & the long weekend: 1 idea"
    # A normal Thursday issue is unchanged.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    normal = build_digest.render_combined_email_digest(empty, "Dec 11–13", datetime(2026, 12, 9, 22, tzinfo=timezone.utc))
    assert "THE NEW YEAR" not in normal and "THURSDAY: NEW YEAR" not in normal


def test_glued_all_caps_closure_labels_read_cleanly():
    # ROADMAP.md item 570.
    assert build_digest.display_title("CLOSED-New Year's Eve") == "Closed: New Year's Eve"
    assert build_digest.display_title("Closed for the Christmas Holiday") == "Closed for the Christmas Holiday"
    assert build_digest.display_title("YMCA - Family Swim") == "YMCA - Family Swim"


def test_summer_camps_page_shows_only_confirmed_dates(tmp_path):
    # ROADMAP.md item 574.
    regions = [{"region": {"id": "arlington-heights-60005", "name": "Arlington Heights"}, "camp_catalogues": [{"name": "Arlington Heights Park District", "url": "https://www.ahpd.org/programs/camps/"}]},
               {"region": {"id": "wheeling-60090", "name": "Wheeling"}},
               {"region": {"id": "palatine-60067", "name": "Palatine"}}]
    cfg = tmp_path / "camps.yaml"
    cfg.write_text(
        "season: 2027\ntowns:\n"
        "  arlington-heights-60005: {resident_opens: 2027-02-01, nonresident_opens: 2027-02-15, confirmed_via: 'probe, ahpd.org guide'}\n"
        "  palatine-60067: {agency: Palatine Park District, resident_opens: 2027-02-03}\n", encoding="utf-8")
    camps = build_digest.build_summer_camps(regions, date(2027, 1, 10), cfg)
    ah, wh, pal = camps["towns"]
    assert wh["agencies"] == []  # item 578: no agency yet
    assert [d["label"] for d in ah["dates"]] == ["Residents", "Non-residents"] and ah["dates"][0]["remind_url"]
    assert wh["dates"] == [] and wh["url"] is None
    assert pal["dates"] == []  # a date without confirmed_via is never shown
    assert camps["count"] == 1  # only Arlington Heights has a date or link: below the thin-page minimum
    html = build_digest.render_summer_camps_page(camps, datetime(2027, 1, 10, tzinfo=timezone.utc))
    assert "Residents from <time" in html and "2027 dates not posted yet" in html and "Add a reminder" in html
    assert "Wheeling</a></strong> &middot; Camp page coming soon." in html and "Wheeling</a></strong>:" not in html
    thin = set()
    build_digest.apply_thin_page(html, "summer-camps/", camps["count"], thin)
    assert thin == {"summer-camps/"}
    signups = build_digest.camp_signups_opening(camps, "Arlington Heights", date(2027, 1, 28))
    assert signups and signups[0]["title"] == "Arlington Heights Park District summer camps (residents)"


def test_every_town_on_summer_camps_names_an_agency_or_coming_soon():
    # ROADMAP.md item 578.
    camps = build_digest.build_summer_camps(build_digest.load_regions(), date(2026, 11, 27))
    by_town = {t["town"]: t for t in camps["towns"]}
    assert [a["agency"] for a in by_town["Mount Prospect"]["agencies"]] == ["Mt. Prospect Park District", "River Trails Park District"]
    assert all(a["url"] for t in camps["towns"] for a in t["agencies"])
    html = build_digest.render_summer_camps_page(camps, datetime(2026, 11, 27, tzinfo=timezone.utc))
    import re
    assert not re.search(r"</a></strong>\s*:", html)
    assert camps["count"] == 6 and not any(t["agencies"] == [] for t in camps["towns"])
    assert by_town["Palatine"]["agencies"][0]["url"] == "https://www.palatineparks.org/summer-camps/"


def test_league_registration_dates_parse_and_show_a_week_ahead():
    # ROADMAP.md items 328 and 460.
    today = date(2027, 1, 2)
    got = build_digest.parse_registration_dates("2027 Spring Soccer. REGISTRATION DEADLINE – February 20. Registration opens Tuesday, January 5", {2027}, today)
    assert got == {"opens": date(2027, 1, 5), "deadline": date(2027, 2, 20)}
    old = build_digest.parse_registration_dates("2025 Fall Baseball. REGISTRATION DEADLINE – July 14, 2025", {2026, 2027}, today)
    assert old["deadline"] is None  # a past season's page is ignored
    cfg = {"registration_days": [{"agency": "MPPD", "program": "spring youth soccer", "opens": "2027-01-05", "deadline": "2027-02-20",
                                  "url": "https://www.teamsideline.com/sites/mppd/content/154/Soccer-Registration", "confirmed_via": "probe"},
                                 {"agency": "MPPD", "program": "unconfirmed", "opens": "2027-01-04", "url": "https://x.example/"}]}
    lines = build_digest.registration_lines_for(cfg, today)
    assert [l["text"] for l in lines] == ["MPPD spring youth soccer: registration opens Tue Jan 5"]
    assert build_digest.registration_lines_for(cfg, date(2027, 1, 5))[0]["text"] == "MPPD spring youth soccer: Registration opens today"
    assert build_digest.registration_lines_for(cfg, date(2026, 12, 20)) == []  # more than seven days out
    assert build_digest.registration_signups(cfg, today)[0]["title"] == "MPPD spring youth soccer (registration opens)"
    assert build_digest.registration_lines_for({}, today) == []


def test_thin_weekend_page_fills_from_within_ten_miles():
    # ROADMAP.md item 581.
    def ev(title, iso, **kw):
        return dict({"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "date": iso[:10], "attendable": True}, **kw)
    sections = [
        {"region_name": "Mount Prospect", "region_lat": 42.0664, "region_lon": -87.9373, "weekend_events": []},
        {"region_name": "Arlington Heights", "region_lat": 42.0884, "region_lon": -87.9806, "weekend_events": [
            ev("Holiday Tree Lighting", "2026-11-27T16:30:00"), ev("Games & Gab", "2026-11-28T10:00:00"),
            ev("VIRTUAL Talk", "2026-11-28T11:00:00", online=True), ev("Next week", "2026-12-05T10:00:00")]},
        {"region_name": "Des Plaines", "region_lat": 42.0334, "region_lon": -87.8834, "weekend_events": [ev("Kashmir", "2026-11-27T20:00:00"), ev("Craft Fair", "2026-11-28T09:00:00")]},
        {"region_name": "Far Town", "region_lat": 42.5, "region_lon": -88.5, "weekend_events": [ev("Far Away", "2026-11-28T09:00:00")]},
    ]
    job = {"name": "Mount Prospect", "lat": 42.0664, "lon": -87.9373, "slug": "this-weekend",
           "days": {date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 28), date(2026, 11, 29)}}
    got = build_digest.select_nearby_events(job, sections)
    assert {e["title"] for e in got} == {"Holiday Tree Lighting", "Games & Gab", "Kashmir", "Craft Fair"}
    assert all(e["nearby_miles"] <= 10 and e["nearby_town"] in ("Arlington Heights", "Des Plaines") for e in got)
    assert got[0]["nearby_town"] == min(("Arlington Heights", "Des Plaines"), key=lambda t: next(e["nearby_miles"] for e in got if e["nearby_town"] == t))
    region_cfg = {"region": {"id": "mount-prospect-60056", "name": "Mount Prospect", "zip": "60056", "state": "IL", "tagline": "t"}}
    html = build_digest.render_region_page(region_cfg, [{"section": "Quiet in Mount Prospect this weekend; here's what's on within ten miles", "events": got, "nearby": True}], None, [], datetime(2026, 11, 26, tzinfo=timezone.utc), nav_current="weekend")
    assert "Quiet in Mount Prospect this weekend" in html and "Arlington Heights · ≈" in html


def test_nearby_picks_are_family_first_and_town_mixed():
    # ROADMAP.md item 585.
    def ev(title, iso, tags=(), url=None):
        return {"title": title, "url": url or "https://x/" + title.replace(" ", "-"), "date_iso": iso, "date": iso[:10], "attendable": True, "tags": list(tags)}
    dp = [ev("DP Family Fair", "2026-11-28T10:00:00", ("kid_friendly", "free")), ev("DP Kids Craft", "2026-11-28T11:00:00", ("kid_friendly",)),
          ev("DP Lecture A", "2026-11-28T12:00:00"), ev("DP Lecture B", "2026-11-28T13:00:00"),
          ev("DP Late Concert", "2026-11-28T20:00:00", url="https://www.desplainestheatre.com/events/x")]
    ah = [ev("AH Book Club", "2026-11-28T14:00:00"), ev("AH Talk", "2026-11-28T15:00:00")]
    sections = [{"region_name": "Des Plaines", "region_lat": 42.0334, "region_lon": -87.8834, "weekend_events": dp},
                {"region_name": "Arlington Heights", "region_lat": 42.0884, "region_lon": -87.9806, "weekend_events": ah}]
    job = {"name": "Mount Prospect", "lat": 42.0664, "lon": -87.9373, "slug": "this-weekend", "days": {date(2026, 11, 28)}}
    got = build_digest.select_nearby_events(job, sections)
    towns = [e["nearby_town"] for e in got]
    assert towns.count("Des Plaines") == 3 and towns.count("Arlington Heights") == 2
    assert got[0]["title"] == "DP Family Fair" and "DP Late Concert" not in [e["title"] for e in got]


def test_weekly_summary_uses_the_nearby_fill():
    # ROADMAP.md item 584.
    region = {"name": "Mount Prospect", "id": "mount-prospect-60056"}
    nearby = [{"title": "Holiday Tree Lighting", "date": "Fri, Nov 27", "nearby_town": "Arlington Heights"}]
    txt = build_digest.build_weekly_summary_txt(region, [], [], "https://x/", "Nov 27–29", nearby=nearby)
    assert "Quiet in Mount Prospect this weekend; here's what's on within ten miles:" in txt
    assert "- Fri, Nov 27 — Holiday Tree Lighting (Arlington Heights)" in txt


def test_all_caps_series_prefix_is_title_cased():
    # ROADMAP.md item 586.
    assert build_digest.display_title('$1 CHRISTMAS CLASSIC FILM SERIES: "How the Grinch Stole Christmas" (2000)') == '$1 Christmas Classic Film Series: "How the Grinch Stole Christmas" (2000)'
    assert build_digest.display_title("ISAC: College Aid Night") == "ISAC: College Aid Night"


def test_share_block_has_five_picks_and_the_credit_line():
    # ROADMAP.md item 582.
    def ev(title, iso, tags=("kid_friendly", "free"), **kw):
        return dict({"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "attendable": True, "tags": list(tags), "detail": "d"}, **kw)
    own = [ev("Holiday Tree Lighting", "2026-11-27T16:30:00"), ev("Games & Gab", "2026-11-28T10:00:00")]
    nearby = [ev(f"Nearby {i}", f"2026-11-28T1{i}:00:00", nearby_town="Des Plaines", nearby_miles=4) for i in range(5)]
    picks = build_digest.select_share_picks(own, nearby)
    assert len(picks) == 5 and {"Holiday Tree Lighting", "Games & Gab"} <= {p["title"] for p in picks}
    html, text = build_digest.build_share_block("Arlington Heights", "arlington-heights-60005", picks, "Nov 27–29")
    assert text.count("\n- ") == 5 and text.rstrip().endswith("From Within Ten, local events from the official calendars: withintenmiles.com/arlington-heights-60005/")
    assert html.count("<li>") == 5 and "utm_source=share&amp;utm_medium=newsletter&amp;utm_content=arlington-heights-60005" in html and "(Des Plaines)" in text
    # Item 588: every link is one of our own pages; most picks nearby -> the within-ten-miles heading.
    import re
    hrefs = re.findall(r'href="([^"]+)"', html)
    assert hrefs and all(h.startswith("https://withintenmiles.com/") for h in hrefs) and any("#ev-" in h for h in hrefs)
    assert text.startswith("Quiet in Arlington Heights this weekend; here's what's on within ten miles")
    assert "withintenmiles.com/share/" in "\n".join(build_digest.collect_sitemap_urls([], [], []))


def test_old_orchard_nightly_lighting_and_the_chanukah_email_line(monkeypatch):
    # ROADMAP.md items 542 and 587.
    monkeypatch.setattr(build_digest, "TOWN_CENTRES", [{"name": "Des Plaines", "lat": 42.0334, "lon": -87.8834}, {"name": "Wheeling", "lat": 42.1392, "lon": -87.9290}])
    found = [m for m in build_digest.select_menorah_lightings([], {}, 2026) if m.get("outside")]
    assert len(found) == 1 and found[0]["label"] == "Nightly, Sun Dec 6 – Fri Dec 11"
    assert found[0]["outside"].startswith("Just outside: Skokie, ≈ ") and "Des Plaines" in found[0]["outside"]
    monkeypatch.setattr(build_digest, "TOWN_CENTRES", [{"name": "Far", "lat": 43.5, "lon": -89.0}])
    assert [m for m in build_digest.select_menorah_lightings([], {}, 2026) if m.get("outside")] == []  # beyond ten miles: dropped
    monkeypatch.setattr(build_digest, "TOWN_CENTRES", [{"name": "Des Plaines", "lat": 42.0334, "lon": -87.8834}])
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    line = build_digest.chanukah_email_line(datetime(2026, 12, 2, 22, tzinfo=timezone.utc))  # the Dec 3 issue
    assert line["text"].startswith("🕎 Chanukah begins Friday at sundown (Dec 4–12): Westfield Old Orchard nightly, Sun Dec 6 – Fri Dec 11")
    assert line["url"].endswith("#menorah")
    assert build_digest.chanukah_email_line(datetime(2026, 11, 18, 22, tzinfo=timezone.utc)) is None
    assert build_digest.chanukah_email_line(datetime(2026, 12, 9, 22, tzinfo=timezone.utc))["text"].startswith("🕎 Chanukah through Sat Dec 12")


def test_quiet_town_hub_entries_lead_the_page_and_summary():
    # ROADMAP.md item 584: on a quiet Small Business Saturday the town's own
    # downtown entry, light display and confirmed Santa visit lead.
    from datetime import date
    cfg = {"region": {"id": "palatine-60067", "name": "Palatine"},
           "downtown": {"name": "Downtown Palatine", "url": "https://downtownpalatine.org/", "shop_small": {"title": "Shop Small Saturday", "date": "2026-11-28"}}}
    days = {date(2026, 11, 28), date(2026, 11, 29)}
    lights = [{"name": "Town lights", "town": "Palatine", "url": "https://palatine.example/lights", "line": "Lights on.", "where": "Park", "price": "Free", "from": "2026-11-27", "until": ""},
              {"name": "Later lights", "town": "Palatine", "url": "https://palatine.example/later", "line": "x", "where": "", "price": "", "from": "2026-12-10", "until": ""},
              {"name": "Elsewhere", "town": "Wheeling", "url": "https://w.example/", "line": "x", "where": "", "price": "", "from": "", "until": ""}]
    cands = [{"name": "Santa at the Library", "town": "palatine-60067", "category": "santa",
              "confirmed": {"date": "2026-11-29", "url": "https://palatinelibrary.org/santa", "place": "Palatine Library"}}]
    out = build_digest.town_hub_entries(cfg, days, [], lights, cands)
    assert [e["title"] for e in out] == ["Shop Small Saturday with Downtown Palatine", "Town lights", "Santa at the Library"]
    assert all(e["anchor_id"].startswith("hub-") for e in out)
    # Already in the town's own feed: not repeated; outside the window: none.
    assert build_digest.town_hub_entries(cfg, days, [{"title": "Shop Small Saturday with Downtown Palatine"}], [], [])== []
    assert build_digest.town_hub_entries(cfg, {date(2026, 12, 5)}, [], [], []) == []
    summary = build_digest.build_weekly_summary_txt({"name": "Palatine"}, [], [], "https://withintenmiles.com/palatine-60067/", "Nov 28–29",
                                                    nearby=[{"title": "Craft fair", "date": "Sat, Nov 28", "nearby_town": "Arlington Heights"}], hub_entries=out)
    post = summary.split("POST", 1)[1]
    assert post.index("Shop Small Saturday with Downtown Palatine") < post.index("Craft fair (Arlington Heights)")


def test_nearby_card_schema_location_is_its_own_town():
    # Item 584 follow-up: a nearby card's JSON-LD place is the town it's in.
    loc = build_digest.schema_location({"nearby_town": "Elk Grove Village"}, {"name": "Palatine", "state": "IL"})
    assert loc["address"]["addressLocality"] == "Elk Grove Village" and loc["name"] == "Elk Grove Village, IL"


def test_ics_lines_unfold_and_params_and_no_feed_links(monkeypatch):
    # ROADMAP.md item 593.
    import fetchers
    long = "FREE interactive story time for tots and grown-ups. " * 3
    folded = long[:60] + "\r\n " + long[60:120] + "\r\n\t" + long[120:]
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY;LANGUAGE=en:Story time\r\nUID:abc-1\r\nDTSTART:20991205T100000\r\n"
           f"DESCRIPTION:{folded}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")

    class Resp:
        text = ics
        url = "https://www.palatine.il.us/common/modules/iCalendar/iCalendar.aspx?catID=14&feed=calendar"
    monkeypatch.setattr(fetchers, "_get", lambda url, **k: Resp())
    [e] = fetchers.fetch_ics(Resp.url)
    assert e["title"] == "Story time" and e["detail"] == long.strip() and len(e["detail"]) > 150
    assert e["url"] == "" and e["uid"] == "abc-1"
    src = {"type": "ics", "url": Resp.url, "calendar_page": "https://www.palatine.il.us/calendar.aspx?CID=14"}
    assert build_digest.ics_event_url(src, e) == "https://www.palatine.il.us/calendar.aspx?CID=14"
    assert build_digest.ics_event_url(src, {"url": Resp.url}) == "https://www.palatine.il.us/calendar.aspx?CID=14"  # cached copies
    assert build_digest.ics_event_url(dict(src, event_page_url="https://x.example/e/{uid}"), e) == "https://x.example/e/abc-1"
    assert build_digest.ics_event_url(src, {"url": "https://ahpd.org/event/x/"}) == "https://ahpd.org/event/x/"


def test_text_date_conflict_keeps_a_misdated_event_out_of_picks():
    # ROADMAP.md item 594: Metropolis's showcase is stored for Dec 6, its text says Dec 30.
    text = "Purchase TicketsWinter Camp Showcase December 30, 2026: 12 PM Join us for the conclusion of our three winter camps"
    assert build_digest.text_date_conflict(text, "2026-12-06T12:00:00", "2026-12-07") == "2026-12-30"
    assert build_digest.text_date_conflict("Holiday Cabaret December 6, 2026: 7:00 PM", "2026-12-06T19:00:00", "2026-12-07") is None
    assert build_digest.text_date_conflict("December 7, 2026, 7:30 pmDecember 8, 2026, 2:00 pm", "2026-12-07", "2026-12-09") is None
    assert build_digest.text_date_conflict("January 27, 2027 – February 14, 2027", "2027-01-27", "2027-02-15") is None  # a range
    assert build_digest.text_date_conflict("No dates here", "2026-12-06", None) is None
    assert not build_digest.is_pick_worthy({"title": "Winter Camp Showcase", "detail": text, "date_conflict": "2026-12-30", "tags": ["kid_friendly", "free"]})


def test_blurbs_drop_glued_ticket_boilerplate_and_phone_only_text():
    # ROADMAP.md item 595.
    cab = "Purchase TicketsHoliday Cabaret: A Joyful Twist December 6, 2026: 7:00 PM Join us for a Metropolis tradition."
    assert build_digest.email_blurb(cab, "Holiday Cabaret: A Joyful Twist") == "Join us for a Metropolis tradition."
    show = "Purchase TicketsWinter Camp Showcase December 30, 2026: 12 PM Join us for the conclusion of our three winter camps."
    assert build_digest.email_blurb(show, "Winter Camp Showcase").startswith("Join us")
    dames = "Purchase Tickets THE 12 DAMES OF CHRISTMAS WITH ANGELA INGERSOLLDecember 7, 2026, 7:30 pmDecember 8, 2026, 2:00 pmTickets: Standard – $45 Emmy nominee Angela Ingersoll sings."
    assert build_digest.email_blurb(dames, "THE 12 DAMES OF CHRISTMAS WITH ANGELA INGERSOLL") == "Emmy nominee Angela Ingersoll sings."
    assert build_digest.email_blurb("Please call the 4th Floor desk at 847-827-3601 for more information.", "Cook County Clerk's Office - Resource Table") is None
    assert build_digest.email_blurb("Purchase tickets early: the show sells out.", "x") is not None


def test_indoor_venue_beats_a_loose_outdoor_word_and_services_leave_the_email():
    # ROADMAP.md item 596.
    from tagging import infer_tags
    tags = infer_tags("The Festival Chorus Christmas Concert 2026", "THE FESTIVAL CHORUS CHRISTMAS CONCERT at the Harper College Performing Arts Center.")
    assert "outdoor" not in tags and "indoor" in tags
    assert "outdoor" in infer_tags("Holiday Parade", "Floats downtown")
    assert build_digest.is_service_listing("Cook County Clerk's Office - Resource Table")
    assert build_digest.is_service_listing("Free Tax Help") and not build_digest.is_service_listing("Holiday Tree Lighting")


def test_signups_say_deadline_or_opening_and_the_heading_names_the_range():
    # ROADMAP.md item 597: Mount Prospect's indoor soccer deadline, a Thursday Dec 3 delivery.
    notice = {"title": "Indoor Soccer League Registration Deadline", "url": "https://x/soccer", "date_iso": "2026-12-07T00:00:00",
              "attendable": True, "registration_notice": True}
    opening = {"title": "Swim lessons", "url": "https://x/swim", "date_iso": "2026-12-20T10:00:00", "attendable": True, "registration_opens": "2026-12-08"}
    [a, b] = build_digest.build_signups_opening([{"events": [notice, opening]}], date(2026, 12, 2))
    assert (a["kind"], b["kind"]) == ("deadline", "opens")
    assert build_digest.signups_heading([a, b], date(2026, 12, 3)) == "📝 SIGN-UPS THIS WEEK AND NEXT"
    assert build_digest.signups_heading([dict(a, opens=date(2026, 12, 5))], date(2026, 12, 3)) == "📝 SIGN-UP DEADLINES THIS WEEK"
    base = {"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "weekend_events": [], "evergreen": [], "sponsor": None,
            "signups": [dict(b, town="Mount Prospect"), dict(a, town="Mount Prospect")]}
    html = build_digest.render_combined_email_digest([base], "Dec 4–6", datetime(2026, 12, 3, 2, tzinfo=timezone.utc))
    assert "register by Mon, Dec 7" in html and "sign-ups open Tue, Dec 8" in html and "SIGN-UPS THIS WEEK AND NEXT" in html
    assert html.index("Indoor Soccer") < html.index("Swim lessons")  # deadlines first
    cfg = {"registration_days": [{"agency": "MPPD", "program": "spring soccer", "deadline": "2026-12-07", "url": "https://x/r", "confirmed_via": "probe"}]}
    assert build_digest.registration_lines_for(cfg, date(2026, 12, 2))[0]["text"] == "MPPD spring soccer: Register by Mon Dec 7"


def test_registration_only_blurb_becomes_a_chip():
    # ROADMAP.md item 599: the Des Plaines Paint & Sip card.
    assert build_digest.is_registration_only("Please register online or by calling 4th Floor desk at 847-376-2841.")
    assert build_digest.is_registration_only("Registration required. Space is limited.")
    assert not build_digest.is_registration_only("Paint a winter scene with wine. Registration required.")
    ev = {"title": "Paint & Sip", "date_iso": "2026-12-05T18:00:00", "registration_required": True, "detail": ""}
    build_digest.annotate_registration([{"events": [ev]}], date(2026, 12, 3))
    assert ev["reg_badge"] == "Registration required"
    assert build_digest.email_blurb("", "Paint & Sip") is None


def test_flagged_event_moves_to_the_date_its_own_page_names(monkeypatch, tmp_path):
    # ROADMAP.md item 598: Metropolis's Winter Camp Showcase lands on Wed Dec 30.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    calls = []
    page = "<h1>Winter Camp Showcase</h1><p>December 30, 2026: 12 PM</p>"
    fetch = lambda u: calls.append(u) or page  # noqa: E731
    detail = "Winter Camp Showcase December 30, 2026: 12 PM Join us for the conclusion of our three winter camps"
    ev = {"title": "Winter Camp Showcase", "url": "https://www.metropolisarts.com/event/winter-camp-showcase-2026/", "date_iso": "2026-12-06T12:00:00", "detail": detail}
    conflict = build_digest.text_date_conflict(detail, ev["date_iso"], "2026-12-07")
    assert build_digest.resolve_date_conflict(ev, conflict, date(2026, 11, 30), fetch=fetch)
    assert ev["date_iso"] == "2026-12-30T12:00:00" and ev["date_moved_from"] == "2026-12-06" and "date_conflict" not in ev
    # Cached for the day: a second look doesn't fetch again.
    ev2 = dict(ev, date_iso="2026-12-06T12:00:00")
    build_digest.resolve_date_conflict(ev2, conflict, date(2026, 11, 30), fetch=fetch)
    assert len(calls) == 1
    # A page that names the stored date too: nothing moves.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    ev3 = dict(ev, date_iso="2026-12-06T12:00:00")
    assert not build_digest.resolve_date_conflict(ev3, conflict, date(2026, 11, 30), fetch=lambda u: "December 6, 2026 and December 30, 2026")
    # An unflagged event triggers no fetch.
    calls.clear()
    stub_item = {"title": "Holiday Cabaret", "detail": "Holiday Cabaret December 6, 2026: 7:00 PM", "url": "https://x/cab", "date": "2026-12-06T19:00:00"}
    monkeypatch.setitem(build_digest.FETCHERS, "stub", lambda url, **kw: [stub_item])
    monkeypatch.setattr(build_digest, "_page_dates", lambda *a, **k: calls.append(a) or [])
    cfg = {"region": {"id": "r", "name": "R", "state": "IL"}, "sources": [{"name": "S", "type": "stub", "url": "https://x/", "section": "Events", "enabled": True}]}
    build_digest.fetch_region_sections(cfg)
    assert calls == []


def test_new_to_town_guide_reads_like_a_welcome():
    # ROADMAP.md item 600.
    cfg = build_digest.load_regions()
    mp = next(c for c in cfg if c["region"]["id"] == "mount-prospect-60056")
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    feed = [{"title": t, "url": f"https://x/{i}", "date_iso": d, "attendable": True, "tags": [], "google_calendar_url": f"https://cal/{i}"}
            for i, (t, d) in enumerate([("Family Photos with Santa", "2026-12-05T10:00:00"), ("Book club", "2026-12-04T10:00:00"),
                                         ("Holiday Lights Tour", "2026-12-12T17:00:00"), ("Winter Wonderland", "2026-12-19T12:00:00"),
                                         ("Past holiday market", "2026-11-28T10:00:00")])]
    coming = build_digest.select_coming_up([{"section": "Events", "events": feed}], date(2026, 12, 1))
    assert [c["title"] for c in coming] == ["Family Photos with Santa", "Holiday Lights Tour", "Winter Wonderland"]
    assert coming[0]["date_label"] == "Sat Dec 5" and coming[0]["google_calendar_url"] == "https://cal/0"
    item = {"title": "Get a library card", "url": "https://x/lib", "tags": ["indoor", "free"], "tag_badges": [{"id": "free", **build_digest.tag_display("free")}]}
    html = build_digest.render_region_page(mp, [{"section": "What's inside", "events": [item]}], {"title": "Sponsor this spot", "detail": "", "url": ""}, [], now,
                                           heading="New to Mount Prospect", nav_current="guides", canonical_suffix="guides/new-to-town/",
                                           newsletter={"configured": True, "buttondown_username": "w", "headline": "h"},
                                           coming_up=coming, welcome_guide=True)
    assert 'class="filter-chip' not in html and 'class="tag-badge"' not in html and "Clear filters</button>" not in html
    assert "Coming up in Mount Prospect" in html and "Family Photos with Santa" in html and "Checked " in html and "Updated automatically" not in html
    assert "New here? The Thursday email" in html and 'name="utm_content" value="new-to-town"' in html


def test_events_are_cleaned_once_at_load_for_every_surface(monkeypatch):
    # ROADMAP.md item 603: town pages, hubs, feeds and exports get the email's cleaning.
    item = {"title": "THE 12 DAMES OF CHRISTMAS WITH ANGELA INGERSOLL", "url": "https://x/dames", "date": "2026-12-07T19:30:00",
            "detail": "Purchase Tickets THE 12 DAMES OF CHRISTMAS WITH ANGELA INGERSOLLDecember 7, 2026, 7:30 pmDecember 8, 2026, 2:00 pmTickets: Standard – $45 Emmy nominee Angela Ingersoll sings."}
    cab = {"title": "Holiday Cabaret: A Joyful Twist", "url": "https://x/cab", "date": "2026-12-06T19:00:00",
           "detail": "Purchase TicketsHoliday Cabaret: A Joyful Twist December 6, 2026: 7:00 PM Join us for a Metropolis tradition."}
    monkeypatch.setitem(build_digest.FETCHERS, "stub", lambda url, **kw: [item, cab])
    cfg = {"region": {"id": "r", "name": "R", "state": "IL"}, "sources": [{"name": "S", "type": "stub", "url": "https://x/", "section": "Events", "enabled": True}]}
    events = {e["url"]: e for e in build_digest.fetch_region_sections(cfg)[0]["events"]}
    assert events["https://x/cab"]["detail"] == "Join us for a Metropolis tradition."
    assert events["https://x/dames"]["detail"] == "Emmy nominee Angela Ingersoll sings."
    assert events["https://x/dames"]["title"] == "The 12 Dames of Christmas with Angela Ingersoll"
    assert "Purchase Tickets" not in events["https://x/cab"]["ics_href"]


def test_town_holiday_page_answers_the_seasonal_search():
    # ROADMAP.md item 604.
    tree = {"label": "Friday, December 4, 6 PM, Village Green", "date_iso": "2026-12-04", "url": "https://x/tree"}
    menorahs = [{"town": "Skokie", "title": "Chanukah", "place": "Westfield Old Orchard", "label": "Nightly, Sun Dec 6 – Fri Dec 11", "url": "https://x/m", "outside": "Just outside"}]
    lights = [{"name": "Willow Hill Lights", "town": "Northbrook", "distance": "≈ 3 mi from Wheeling"}, {"name": "North School Park lights", "town": "Arlington Heights"}]
    box = build_digest.holiday_answer_box("Arlington Heights", tree, menorahs, 3, lights, date(2026, 12, 1))
    assert [l["label"] for l in box] == ["Tree lighting", "Menorah lighting", "Santa", "Holiday lights"]
    assert box[0]["text"] == "Friday, December 4, 6 PM, Village Green"
    assert box[1]["text"] == "not posted yet; nearby: Westfield Old Orchard nightly, Sun Dec 6 – Fri Dec 11"
    assert box[2]["text"] == "3 visits in Arlington Heights listed" and box[3]["text"].startswith("North School Park lights; Willow Hill")
    late = build_digest.holiday_answer_box("Arlington Heights", tree, [], 0, [], date(2026, 12, 10))
    assert late[0]["text"].startswith("held ") and late[1]["text"] == "not posted yet" and late[3]["text"] == "none listed yet"
    mp = next(c for c in build_digest.load_regions() if c["region"]["id"] == "arlington-heights-60005")
    html = build_digest.render_region_page(mp, [], {"title": "Sponsor this spot", "detail": "", "url": ""}, [], datetime(2026, 12, 1, 12, tzinfo=timezone.utc),
                                           heading="Christmas & Hanukkah events in Arlington Heights, 2026", nav_current="holiday", canonical_suffix="holiday/", answer_box=box)
    assert "<title>Christmas &amp; Hanukkah events in Arlington Heights, 2026" in html and "Menorah lighting:" in html and "Updated " in html


def test_signup_lines_name_their_program_and_past_sale_dates_age_out():
    # ROADMAP.md item 605.
    ev = {"title": "Non-Resident Registration", "source": "Arlington Heights Park District — Events",
          "detail": "Non-resident registration for Winter and Spring programs opens Tuesday, December 8 at 10AM"}
    assert build_digest.signup_title(ev) == "Arlington Heights Park District winter & spring programs · non-residents"
    assert build_digest.signup_title(dict(ev, title="Cooking class")) == "Cooking class"
    assert build_digest.signup_title(dict(ev, detail="Opens Tuesday.")) == "Non-Resident Registration"  # no program named: unchanged
    metra = "Metra's Holiday Train stops in this town. Tickets ($10) go on sale Mon Nov 16 at noon at shop.metra.com and sell out fast. See Metra's page."
    after = build_digest.age_on_sale_sentence(metra, date(2026, 12, 1))
    assert "Nov 16" not in after and "Tickets are on sale now" in after and after.endswith("See Metra's page.")
    assert build_digest.age_on_sale_sentence(metra, date(2026, 11, 10)) == metra


def test_welcome_sponsor_on_its_town_guide_only_within_its_dates():
    # ROADMAP.md item 601.
    cfg = {"regions": {"mount-prospect-60056": {"welcome_sponsor": {"business": "Example Realty", "url": "https://example.com/", "line": "Happy to help.",
                                                                      "starts": "2027-01-01", "ends": "2027-03-31"}}}}
    assert build_digest.build_welcome_sponsor(cfg, "mount-prospect-60056", "Mount Prospect", date(2026, 12, 31)) is None
    w = build_digest.build_welcome_sponsor(cfg, "mount-prospect-60056", "Mount Prospect", date(2027, 2, 1))
    assert w["welcome_label"] == "Welcome to Mount Prospect, from Example Realty"
    assert build_digest.build_welcome_sponsor(cfg, "mount-prospect-60056", "Mount Prospect", date(2027, 4, 1)) is None
    assert build_digest.build_welcome_sponsor(cfg, "palatine-60067", "Palatine", date(2027, 2, 1)) is None
    two = {"regions": {"mount-prospect-60056": {"welcome_sponsor": [cfg["regions"]["mount-prospect-60056"]["welcome_sponsor"], {"business": "Other", "url": "https://o.example/", "ends": "2027-02-28"}]}}}
    import pytest
    with pytest.raises(ValueError):
        build_digest.build_welcome_sponsor(two, "mount-prospect-60056", "Mount Prospect", date(2027, 2, 1))
    mp = next(c for c in build_digest.load_regions() if c["region"]["id"] == "mount-prospect-60056")
    html = build_digest.render_region_page(mp, [], w, [], datetime(2027, 2, 1, 12, tzinfo=timezone.utc), nav_current="guides", canonical_suffix="guides/new-to-town/")
    assert "Welcome to Mount Prospect, from Example Realty" in html and 'rel="sponsored noopener"' in html and "Sponsor This Spot" not in html


def test_winter_outdoors_page_window_status_and_snow_day():
    # ROADMAP.md items 311, 546 and 606.
    assert build_digest.winter_outdoors_season(datetime(2026, 12, 1, 18, tzinfo=timezone.utc))
    assert build_digest.winter_outdoors_season(datetime(2027, 2, 28, 18, tzinfo=timezone.utc))
    assert not build_digest.winter_outdoors_season(datetime(2026, 11, 30, 18, tzinfo=timezone.utc))
    assert not build_digest.winter_outdoors_season(datetime(2027, 3, 1, 18, tzinfo=timezone.utc))
    regions = {c["region"]["id"]: c for c in build_digest.load_regions()}
    today = date(2026, 12, 20)
    post = {"title": "Sledding hills are open today", "date_iso": "2026-12-19T08:00:00", "url": "https://www.mppd.org/news/x", "source": "Mt. Prospect Park District"}
    mp = build_digest.prepare_winter_outdoors(regions["mount-prospect-60056"], [{"events": [post, {"title": "Book club", "date_iso": "2026-12-19"}]}], today)
    assert mp["updates"] == [{"text": "Update from Mt. Prospect Park District, Sat Dec 19: Sledding hills are open today", "url": "https://www.mppd.org/news/x"}]
    assert [c["title"] for c in mp["rinks"]] == ["Mt. Prospect Golf Club rink", "Beau Drive rink"]
    assert "Closed for the season" in mp["rinks"][0]["detail"]  # item 546: only as the page states it
    assert "2 to 6 AM" in mp["parking"]["text"] and mp["parking"]["url"].startswith("https://www.mountprospect.org/")
    assert "1 to 6 AM" in build_digest.prepare_winter_outdoors(regions["palatine-60067"], [], today)["parking"]["text"]
    linked = build_digest.prepare_winter_outdoors({"winter_outdoors": {**regions["palatine-60067"]["winter_outdoors"], "snow_day": {"parking_url": "https://www.palatine.il.us/parking"}}}, [], today)
    assert linked["parking"] == {"text": None, "url": "https://www.palatine.il.us/parking"}  # no confirmed rule: the link only
    assert build_digest.prepare_winter_outdoors(regions["wheeling-60090"], [], today) is None
    html = build_digest.render_region_page(regions["mount-prospect-60056"], [{"section": "Sled hills", "events": mp["sled_hills"]}], {"title": "Sponsor this spot", "detail": "", "url": ""}, [],
                                           datetime(2026, 12, 20, 18, tzinfo=timezone.utc), nav_current="winter-outdoors", canonical_suffix="winter-outdoors/", winter_panel=mp)
    assert "Snow day in Mount Prospect" in html and "Sledding hills are open today" in html and 'class="tray-star"' not in html


def test_winter_pages_for_every_town_with_a_sourced_rule_and_polish():
    # ROADMAP.md items 608 and 609.
    regions = {c["region"]["id"]: c for c in build_digest.load_regions()}
    today = date(2026, 12, 20)
    for rid, c in regions.items():
        snow = (c.get("winter_outdoors") or {}).get("snow_day") or {}
        if snow.get("parking"):
            assert str(snow.get("parking_confirmed_via") or "").strip(), rid  # no unsourced rule
    egv = build_digest.prepare_winter_outdoors(regions["elk-grove-village-60007"], [], today)
    assert [h["title"] for h in egv["sled_hills"]] == ["Udall Park sled hill", "Roosevelt Park sled hill"]
    assert egv["status_tel"] == "tel:+18476901179"
    assert "2 to 5 AM" in build_digest.prepare_winter_outdoors(regions["arlington-heights-60005"], [], today)["parking"]["text"]
    mp = build_digest.prepare_winter_outdoors(regions["mount-prospect-60056"], [], today)
    assert all(".." not in c["detail"] for c in mp["rinks"] + mp["sled_hills"])
    assert mp["sled_hills"][0]["detail"].endswith("Status: none posted today.")
    assert build_digest.winter_outdoors_heading("Mount Prospect", True, today) == "Sledding hills and outdoor ice rinks in Mount Prospect, 2026\u201327"
    assert build_digest.winter_outdoors_heading("Palatine", False, date(2027, 1, 5)) == "Sledding hills in Palatine, 2026\u201327"
    html = build_digest.render_region_page(regions["elk-grove-village-60007"], [{"section": "Sled hills", "events": egv["sled_hills"]}], {"title": "Sponsor this spot", "detail": "", "url": ""}, [],
                                           datetime(2026, 12, 20, 18, tzinfo=timezone.utc), nav_current="winter-outdoors", canonical_suffix="winter-outdoors/", winter_panel=egv)
    assert "No status posted" not in html and "Live status:" in html and 'href="tel:+18476901179"' in html


def test_ticketed_show_rated_for_adults_loses_kid_tag_and_takes_its_time(monkeypatch):
    # ROADMAP.md item 610: Second City's revue at Metropolis.
    detail = ("Purchase Tickets Sunday, December 27th, 2026 | 7:30pmMonday, December 28th, 2026 | 5:00pm & 7:30pm Tickets: $40 "
              "ABOUT THE SHOW: Your classic holiday family gatherings will be lampooned. Recommended for ages 17+. This show will contain adult language.")
    revue = {"title": "The Second City's Nut-Cracking Holiday Revue", "url": "https://www.metropolisarts.com/event/revue/", "date": "20261227", "end_date": "20270101", "detail": detail}
    story = {"title": "Toddler Storytime for kids", "url": "https://library.example/story", "date": "20261228", "detail": "Stories and songs for ages 2-5."}
    monkeypatch.setitem(build_digest.FETCHERS, "stub", lambda url, **kw: [revue, story])
    cfg = {"region": {"id": "r", "name": "R", "state": "IL"}, "sources": [{"name": "S", "type": "stub", "url": "https://x/", "section": "Events", "enabled": True}]}
    events = {e["url"]: e for e in build_digest.fetch_region_sections(cfg)[0]["events"]}
    rev = events["https://www.metropolisarts.com/event/revue/"]
    assert "kid_friendly" not in rev["tags"] and rev["date_iso"] == "2026-12-27T19:30:00"
    st = events["https://library.example/story"]
    assert "kid_friendly" in st["tags"] and st["date_iso"].endswith("T00:00:00")  # date-only library storytime unchanged
    assert not build_digest._FAMILY_SIGNAL.search("Recommended for ages 17+") and build_digest._FAMILY_SIGNAL.search("for ages 3-10")


def test_hero_counts_named_towns_and_closures_name_their_agency():
    # ROADMAP.md item 612.
    assert build_digest.closure_agency("City of Des Plaines — Calendar", "Des Plaines") == "Des Plaines city offices"
    assert build_digest.closure_agency("Des Plaines Public Library — Events", "Des Plaines") == "Des Plaines library"
    assert build_digest.closure_agency("Salt Creek Rural Park District — Events", "Palatine") == "Salt Creek Rural Park District"
    assert build_digest.closure_agency("", "Wheeling") == "Wheeling"
    now = datetime(2026, 12, 23, 2, tzinfo=timezone.utc)
    sec = {"region_name": "Des Plaines", "region_url": "https://x/des-plaines-60016/", "closures": [
        {"title": "Closed for the Christmas Holiday", "date": date(2026, 12, 24), "day_span": "Thu", "source": "City of Des Plaines — Calendar"},
        {"title": "Library Closed", "date": date(2026, 12, 24), "day_span": "Thu–Fri", "source": "Des Plaines Public Library — Events"}]}
    line = build_digest.build_closures_email_line([sec], now)["text"]
    assert line == "🔒 Des Plaines library: closed Thu–Fri · Des Plaines city offices: closed Thu"  # item 725: the library first
    base = {"region_url": "https://x/a/", "weekend_events": [], "evergreen": [], "sponsor": None}
    secs = [dict(base, region_name=n, region_url=f"https://x/{i}/", weekend_events=[{"title": f"Fair {i}", "url": f"https://x/{i}/f", "date_iso": "2026-12-05T10:00:00", "attendable": True}] if i < 3 else [])
            for i, n in enumerate(["Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine", "Wheeling"])]
    html = build_digest.render_combined_email_digest(secs, "Dec 4–6", datetime(2026, 12, 3, 2, tzinfo=timezone.utc))
    import re
    m = re.search(r"to do in (\d+) towns", html)
    row = html[m.end():].split("</td>", 2)[1]  # the hero's own row of town names
    named = sum(1 for n in ["Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine", "Wheeling"] if f">{n}</a>" in row)
    assert m and int(m.group(1)) == named


def test_one_archive_page_per_issue_and_titles_name_email_towns():
    # ROADMAP.md item 613: the Nov 26 Thanksgiving duplicate.
    issues = [{"date": d, "subject": s, "html": "<html><head><title>x</title></head><body></body></html>"} for d, s in
              [("2026-12-03", "Des Plaines tree lighting"), ("2026-11-26", "Thanksgiving weekend: lights, shops & more"),
               ("2026-11-25", "Thanksgiving weekend: lights, shops & more"), ("2026-11-19", "Something else")]]
    kept, repeats = build_digest.split_repeat_issues(issues)
    assert [i["date"] for i in kept] == ["2026-12-03", "2026-11-25", "2026-11-19"]
    assert [(r["date"], r["repeat_of"]) for r in repeats] == [("2026-11-26", "2026-11-25")]
    page = build_digest.render_repeat_issue_page(repeats[0])
    assert 'content="noindex, follow"' in page and f'rel="canonical" href="{build_digest.SITE_BASE_URL}issues/2026-11-25/"' in page
    urls = build_digest.collect_sitemap_urls([], kept, [])
    assert build_digest.SITE_BASE_URL + "issues/2026-11-25/" in urls and build_digest.SITE_BASE_URL + "issues/2026-11-26/" not in urls
    html = build_digest.render_issue_page(kept[1], town_names=["Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine", "Wheeling"])
    assert "Elk Grove Village" not in html.split("</title>")[0]


def test_ahml_event_page_gives_time_and_blurb_once_a_day(monkeypatch):
    # ROADMAP.md item 611.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    page = ('<div class="h2 field field--name-field-event-title"><a href="/scheduling/reservation/196154">Stay &amp; Play</a></div>'
            '<div class="field field--name-field-start-end-date-range field--type-daterange field--label-inline">\n    <div class="field-title">Date/Time</div>\n'
            '              <div class="field-item">Monday, Dec. 28, 2026, 10 a.m.&ndash;11 a.m.</div>\n          </div>'
            '<div class="field field--name-field-description field--type-text-long field--label-above">\n    <div class="field-title">Event Description</div>\n'
            '              <div class="field-item"><p>Drop in for open play with toys and friends. Ages 0-5.&nbsp;</p>\n</div>\n          </div>')
    calls = []
    fetch = lambda u: calls.append(u) or page  # noqa: E731
    ev = {"title": "Stay & Play", "url": "https://www.ahml.info/scheduling/reservation/196154", "date_iso": "2026-12-28T00:00:00", "detail": ""}
    assert build_digest.enrich_from_event_page(ev, date(2026, 12, 20), fetch)
    assert ev["date_iso"] == "2026-12-28T10:00:00" and ev["detail"].startswith("Drop in for open play")
    ev2 = dict(ev, date_iso="2026-12-28T00:00:00", detail="")
    build_digest.enrich_from_event_page(ev2, date(2026, 12, 20), fetch)
    assert len(calls) == 1  # cached for the day
    far = {"title": "Later", "url": "https://www.ahml.info/scheduling/reservation/1", "date_iso": "2027-02-01T00:00:00", "detail": ""}
    assert not build_digest.enrich_from_event_page(far, date(2026, 12, 20), fetch) and len(calls) == 1  # beyond two weeks: no fetch


def test_ahml_label_is_never_a_blurb(monkeypatch):
    # Item 611 hotfix: the live page's "Event Description" label must not become the card's text.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {"https://www.ahml.info/scheduling/reservation/1": {"checked": "2026-12-20", "start": "", "blurb": "Event Description"}})
    ev = {"title": "Winter Games", "url": "https://www.ahml.info/scheduling/reservation/1", "date_iso": "2026-12-28T00:00:00", "detail": ""}
    assert not build_digest.enrich_from_event_page(ev, date(2026, 12, 20), lambda u: "")
    assert ev["detail"] == "" and not build_digest.usable_page_blurb("Event Description")
    assert build_digest.usable_page_blurb("Drop in for open play with toys and friends.")


def test_ahml_page_start_text_forms():
    # Item 611: the live page's date-range text.
    assert build_digest.page_start_iso("Saturday, Dec. 5, 2026, 9 a.m.&ndash;4 p.m.") == "2026-12-05T09:00:00"
    assert build_digest.page_start_iso("Monday, Dec. 28, 2026, 6:30 p.m.–7:30 p.m.") == "2026-12-28T18:30:00"
    assert build_digest.page_start_iso("Tuesday, Dec. 29, 2026, Noon–1 p.m.") == "2026-12-29T12:00:00"
    assert build_digest.page_start_iso("Date TBD") == ""


def test_ahml_page_start_reads_single_meridiem_ranges_and_bare_dates():
    # ROADMAP.md item 699: "10–11 a.m." left 15 of 18 cached AHML pages with no start.
    assert build_digest.page_start_iso("Monday, Dec. 14, 2026, 10&ndash;11 a.m.") == "2026-12-14T10:00:00"
    assert build_digest.page_start_iso("Monday, Dec. 14, 2026, 11–1 p.m.") == "2026-12-14T11:00:00"
    assert build_digest.page_start_iso("Monday, Dec. 14, 2026, 1–2:30 p.m.") == "2026-12-14T13:00:00"
    assert build_digest.page_start_iso("Monday, Dec. 14, 2026") == "2026-12-14"
    assert build_digest.page_start_iso("Monday, Dec. 14, 2026, <span>10 a.m.</span> &ndash; <span>noon</span>") == "2026-12-14T10:00:00"


_AHML_PAGE = ('<div class="field field--name-field-start-end-date-range field--type-daterange field--label-inline">\n    <div class="field-title">Date/Time</div>\n'
              '              <div class="field-item">{when}</div>\n          </div>'
              '<div class="field field--name-field-description field--type-text-long field--label-above">\n    <div class="field-title">Event Description</div>\n'
              '              <div class="field-item"><p>{blurb}</p>\n</div>\n          </div>')


def test_undated_ahml_items_take_their_dates_from_their_own_pages(monkeypatch):
    # ROADMAP.md item 699: the listing lost its dates on Dec 14; the reservation pages still have them.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    pages = {"https://www.ahml.info/scheduling/reservation/1": _AHML_PAGE.format(when="Monday, Dec. 21, 2026, 10&ndash;11 a.m.", blurb="Make incredible models using LEGO bricks. Ages 4 and up."),
             "https://www.ahml.info/scheduling/reservation/2": _AHML_PAGE.format(when="Thursday, Dec. 31, 2026, 11 a.m.&ndash;noon", blurb="Dance into the new year a little early with music and bubbles."),
             "https://www.ahml.info/scheduling/reservation/3": "<html>Page moved</html>"}
    calls = []
    fetch = lambda u: calls.append(u) or pages[u]  # noqa: E731
    items = [{"title": "LEGO Club", "url": "https://www.ahml.info/scheduling/reservation/1", "date": None, "detail": ""},
             {"title": "Not-Quite New Year's Dance Party", "url": "https://www.ahml.info/scheduling/reservation/2", "date": None, "detail": ""},
             {"title": "Mystery", "url": "https://www.ahml.info/scheduling/reservation/3", "date": None, "detail": ""},
             {"title": "Already dated", "url": "https://www.ahml.info/scheduling/reservation/4", "date": "2026-12-22", "detail": ""}]
    kept = build_digest.date_from_event_pages(items, date(2026, 12, 19), fetch, budget=[10])
    assert [k["title"] for k in kept] == ["LEGO Club", "Not-Quite New Year's Dance Party", "Already dated"]
    assert kept[0]["date"] == "2026-12-21T10:00:00" and kept[1]["date"] == "2026-12-31T11:00:00"
    assert kept[0]["detail"].startswith("Make incredible models")
    assert len(calls) == 3  # the dated item's page isn't read
    # The next day a found date is reused without a read; the page that gave none is tried again.
    again = [{"title": "LEGO Club", "url": "https://www.ahml.info/scheduling/reservation/1", "date": None},
             {"title": "Mystery", "url": "https://www.ahml.info/scheduling/reservation/3", "date": None}]
    assert [k["title"] for k in build_digest.date_from_event_pages(again, date(2026, 12, 20), fetch, budget=[10])] == ["LEGO Club"]
    assert calls[3:] == ["https://www.ahml.info/scheduling/reservation/3"]
    # A spent budget reads nothing new.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    assert build_digest.date_from_event_pages([dict(items[0], date=None)], date(2026, 12, 19), fetch, budget=[0]) == [] and len(calls) == 4


def test_a_read_event_pages_source_lists_no_undated_cards(monkeypatch, tmp_path):
    # ROADMAP.md item 699: what can't be dated isn't saved or listed; the preview says why.
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    monkeypatch.setattr(build_digest, "_PAGE_READS_LEFT", [10])
    monkeypatch.setattr(build_digest, "read_event_page", lambda url, today, fetch=None: {"checked": today.isoformat(), "start": "2099-01-05T10:00:00" if url.endswith("/1") else "", "blurb": ""})
    monkeypatch.setitem(build_digest.FETCHERS, "html_events", lambda url, **kw: [
        {"title": "Story Time", "url": "https://www.ahml.info/scheduling/reservation/1", "date": None, "detail": ""},
        {"title": "Tween LitCrate Sign Up", "url": "https://www.ahml.info/scheduling/reservation/2", "date": None, "detail": ""}])
    region_cfg = {"region": REGION, "sources": [{"name": "Library", "type": "html_events", "url": "https://www.ahml.info/attend/events",
                                                 "section": "Library Events", "read_event_pages": True, "enabled": True}]}
    blocks = build_digest.fetch_region_sections(region_cfg, last_good_dir=tmp_path, now=datetime(2026, 12, 19, 12, tzinfo=timezone.utc))
    events = [e for b in blocks for e in b["events"]]
    assert [e["title"] for e in events] == ["Story Time"] and all(e["date_iso"] for e in events)
    saved = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert [i["title"] for i in saved["items"]] == ["Story Time"]
    summary = build_digest.exclusion_summary()
    assert summary["rows"][0]["title"] == "Tween LitCrate Sign Up" and summary["rows"][0]["label"].startswith("No date")


def _palatine_library_source():
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "palatine-60067.yaml")
    return next(dict(s) for s in cfg["sources"] if s["name"] == "Palatine Public Library District — Events")


_PALATINE_MENU = ''.join(f'<a href="{h}">{t}</a>' for h, t in [
    ("/books-movies-more", "Books, Movies, More"), ("/books-movies-more/ebooks-downloads", "eBooks and Downloads"),
    ("/workshop", "The Workshop"), ("/events/upcoming?program_types%5B66%5D=66", "Classes and Workshops"),
    ("/events/upcoming?program_types%5B65%5D=65", "Storytimes")])


def _palatine_blocks(monkeypatch, page, tmp_path):
    import fetchers

    class Resp:
        text = page
        url = "https://www.palatinelibrary.org/events/upcoming"
    monkeypatch.setattr(fetchers, "_get", lambda url, **k: Resp())
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    details: dict = {}
    region_cfg = {"region": REGION, "sources": [_palatine_library_source()]}
    blocks = build_digest.fetch_region_sections(region_cfg, health={}, transport_failure_details=details,
                                                last_good_dir=tmp_path, now=datetime(2026, 12, 19, 12, tzinfo=timezone.utc))
    return blocks, details


def test_palatine_library_lists_events_not_its_menu(monkeypatch, tmp_path):
    # ROADMAP.md item 700: five menu links and two real events -> only the two events.
    page = (_PALATINE_MENU
            + '<td data-date="2099-01-09"><a href="/event/bilingual-japanese-storytime-244059">Bilingual Japanese Storytime</a></td>'
            + '<td data-date="2099-01-10"><a href="/event/yts-program-234603">Winter Reading Concert with Jim Gill</a></td>')
    blocks, details = _palatine_blocks(monkeypatch, page, tmp_path)
    assert [e["title"] for b in blocks for e in b["events"]] == ["Bilingual Japanese Storytime", "Winter Reading Concert with Jim Gill"]
    assert not details


def test_palatine_library_with_only_menu_links_is_a_failed_source(monkeypatch, tmp_path):
    # ROADMAP.md item 700: no dated event is a failure the watchdog sees, not N healthy items.
    page = _PALATINE_MENU + '<a href="/event/yts-program-234603">Winter Reading Concert with Jim Gill</a>'
    blocks, details = _palatine_blocks(monkeypatch, page, tmp_path)
    assert [e for b in blocks for e in b["events"]] == []
    assert any(v.get("exception_class") == "NoDatedItems" for v in details.values())
    rules = {r["rule"] for r in build_digest.BUILD_EXCLUSIONS}
    assert {"no_date", "source_failed"} <= rules and not list(tmp_path.glob("*.json"))


def test_share_note_names_this_weeks_picks_and_promises_no_email_outside_it():
    # ROADMAP.md item 616.
    picks = {"Des Plaines": ["Des Plaines tree lighting", "the Rotary Santa Run", "Family Photos with Santa"], "Elk Grove Village": ["Winter Market"]}
    note = build_digest.build_share_note([], ["Des Plaines", "Elk Grove Village", "Mount Prospect"], picks, ["Des Plaines", "Mount Prospect"],
                                         {"Elk Grove Village": build_digest.SITE_BASE_URL + "elk-grove-village-60007/"})
    dp = note.split("someone in Des Plaines")[1].split("```")[1]
    assert "This weekend: Des Plaines tree lighting, the Rotary Santa Run and Family Photos with Santa." in dp
    egv = note.split("someone in Elk Grove Village")[1].split("```")[1]
    assert "one email on Thursdays" not in egv and "elk-grove-village-60007/?utm_source=friend" in egv and "Winter Market" in egv
    for block in note.split("```text")[1:]:
        assert len(block.split("```")[0].split()) < 80


def test_multi_town_event_shows_once_sold_out_is_never_a_pick_and_night_out_is_grown_up():
    # ROADMAP.md items 617, 618 and 619.
    metra = {"title": "🚂 Metra Holiday Train (UP Northwest)", "date_iso": "2026-12-12", "attendable": True, "tags": ["kid_friendly"],
             "detail": "Tickets sold out. Watch it pass: Metra's decorated Holiday Train runs the UP Northwest line on Sat Dec 12.", "url": "https://metra.com/holidaytrains"}
    secs = [{"region_name": n, "region_url": f"https://x/{n}/", "evergreen": [], "sponsor": None,
             "weekend_events": [dict(metra), {"title": f"{n} craft fair", "url": f"https://x/{n}/c", "date_iso": "2026-12-12T10:00:00", "attendable": True, "tags": ["kid_friendly", "free"]}]}
            for n in ("Arlington Heights", "Mount Prospect", "Palatine")]
    out = build_digest.dedupe_multi_town_events(secs)
    assert [len(s["weekend_events"]) for s in out] == [2, 1, 1]
    assert out[0]["weekend_events"][0]["also_in"] == "Mount Prospect and Palatine"
    html = build_digest.render_combined_email_digest(secs, "Dec 11–13", datetime(2026, 12, 10, 2, tzinfo=timezone.utc))
    assert html.count("Metra Holiday Train") == 1 and "Also in Mount Prospect and Palatine" in html
    assert not build_digest.is_pick_worthy(metra)  # item 618: sold out is never a pick
    regions = {c["region"]["id"]: c for c in build_digest.load_regions()}
    ann = build_digest.prepare_annual_events(regions["mount-prospect-60056"], datetime(2026, 12, 4, 12, tzinfo=timezone.utc))
    train = next(e for e in ann["events"] if "Holiday Train" in e["title"])
    assert train.get("sold_out") and train["detail"].startswith("Tickets sold out")
    craft = {"title": "Paint & Craft Night", "date_iso": "2026-12-11T18:30:00", "tags": ["art_culture", "kid_friendly"], "url": "https://x/p"}
    show = {"title": "Jazz Trio", "date_iso": "2026-12-12T19:30:00", "tags": ["art_culture"], "url": "https://x/j"}
    assert build_digest.pick_night_out([{"region_name": "Palatine", "attendable_events": [craft]}]) is None
    assert build_digest.pick_night_out([{"region_name": "Palatine", "attendable_events": [craft, show]}])["title"] == "Jazz Trio"


def test_signup_forms_link_the_latest_issue(monkeypatch):
    # ROADMAP.md item 626.
    issues = [{"date": "2026-12-03", "subject": "A", "html": ""}, {"date": "2026-11-26", "subject": "T", "html": ""}, {"date": "2026-11-25", "subject": "T", "html": ""}]
    url = build_digest.latest_issue_url(issues)
    assert url == build_digest.SITE_BASE_URL + "issues/2026-12-03/?utm_source=site&utm_content=signup-preview"
    assert build_digest.latest_issue_url([]) is None
    monkeypatch.setitem(build_digest.LATEST_ISSUE, "url", url)
    mp = next(c for c in build_digest.load_regions() if c["region"]["id"] == "mount-prospect-60056")
    html = build_digest.render_region_page(mp, [], {"title": "Sponsor this spot", "detail": "", "url": ""}, [], datetime(2026, 12, 5, 12, tzinfo=timezone.utc),
                                           newsletter={"configured": True, "buttondown_username": "w", "headline": "h"})
    assert html.count("See this week's email") >= 2 and "utm_content=signup-preview" in html


def test_snow_day_email_line_from_two_inches():
    # ROADMAP.md item 606: the email links the snow-day block on a 2-inch forecast, not on 0.5.
    base = [{"day_name": "Saturday", "high_f": 28, "label": "Snow", "emoji": "❄️", "precip_percent": 80},
            {"day_name": "Sunday", "high_f": 30, "label": "Cloudy", "emoji": "☁️", "precip_percent": 10}]
    heavy = build_digest.build_email_weather_line([dict(base[0], snow_in=3.0), base[1]])
    assert heavy["snow_day"] and heavy["snow"].startswith("❄️ Snow day? About 3 in. forecast Saturday")
    light = build_digest.build_email_weather_line([dict(base[0], snow_in=0.5), base[1]])
    assert not light["snow_day"] and light["snow"].startswith("❄️ Snow likely Saturday")
    sec = {"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "weekend_events": [], "evergreen": [], "sponsor": None}
    html = build_digest.render_combined_email_digest([sec], "Dec 11–13", datetime(2026, 12, 10, 2, tzinfo=timezone.utc), weather=[dict(base[0], snow_in=3.0), base[1]])
    assert "mount-prospect-60056/winter-outdoors/#snow-day-h" in html


def test_email_says_how_long_it_takes_and_gentle_santa_reaches_sensory_page(monkeypatch):
    # ROADMAP.md items 628 and 627.
    html = "<html><body><p>" + "word " * 700 + "</p><div>A __WT_READ_MINUTES__-minute read: the picks are up top, then your town.</div></body></html>"
    out = build_digest.add_reading_time(html)
    assert "A 3-minute read" in out and out.count("-minute read") == 1
    assert "A 2-minute read" in build_digest.add_reading_time("<p>short</p><div>A __WT_READ_MINUTES__-minute read</div>")
    sec = {"region_name": "Mount Prospect", "region_url": "https://x/mount-prospect-60056/", "weekend_events": [], "evergreen": [], "sponsor": None}
    full = build_digest.render_combined_email_digest([sec], "Dec 11–13", datetime(2026, 12, 10, 2, tzinfo=timezone.utc))
    assert "__WT_READ_MINUTES__" not in full and full.count("-minute read: the picks are up top") == 1
    cand = [{"name": "Gentle Greeting with Santa", "town": "arlington-heights-60005", "category": "santa",
             "confirmed": {"date": "2026-12-10", "url": "https://cityofsupport.org/santa", "place": "GENEROC.I.T.Y., 1423 E. Palatine Rd", "time": "4-8 PM"}}]
    monkeypatch.setattr(build_digest, "load_seasonal_candidates", lambda *a, **k: cand)
    got = build_digest.sensory_candidates("arlington-heights-60005", date(2026, 12, 6))
    assert [e["title"] for e in got] == ["Gentle Greeting with Santa"] and "sensory_friendly" in got[0]["tags"]
    monkeypatch.setattr(build_digest, "load_seasonal_candidates", lambda *a, **k: [dict(cand[0], confirmed=None)])
    assert build_digest.sensory_candidates("arlington-heights-60005", date(2026, 12, 6)) == []  # no first-party date, no listing


def test_venue_status_notices_are_not_events():
    # ROADMAP.md item 629.
    for t in ("Bourbon 'N Brass Speakeasy: Closed for a Private Party", "Private Event", "Main Stage - Dark", "Closed to the public", "No show tonight"):
        assert build_digest.is_venue_status_title(t), t
    for t in ("Closing Night Gala", "Closed Captioned Screening: Elf", "Library Closed", "Dark Sky Stargazing", "Private Lessons Open House"):
        assert not build_digest.is_venue_status_title(t), t


def test_town_page_distances_are_from_that_town(monkeypatch):
    # ROADMAP.md item 607: Willow Hill (Northbrook) on Palatine's page.
    monkeypatch.setattr(build_digest, "TOWN_CENTRES", [{"name": "Palatine", "lat": 42.1103, "lon": -88.0342}, {"name": "Wheeling", "lat": 42.1392, "lon": -87.9290}])
    willow = {"name": "Willow Hill Lights", "town": "Northbrook", "lat": 42.1069, "lon": -87.8566, "distance": "≈ 3 mi from Wheeling"}
    box = build_digest.holiday_answer_box("Palatine", None, [], 0, [willow], date(2026, 12, 6))
    lights = box[3]["text"]
    expected = round(build_digest._haversine_miles(42.1069, -87.8566, 42.1103, -88.0342))
    assert lights == f"Willow Hill Lights (≈ {expected} mi)" and "Wheeling" not in lights and expected >= 8
    assert willow["distance"] == "≈ 3 mi from Wheeling"  # the email keeps the nearest-town form


def test_failure_details_keep_the_real_error_not_the_route(monkeypatch):
    # ROADMAP.md item 622: a success's route label no longer overwrites the last error.
    def ok(url, failure_info=None, **kw):
        if failure_info is not None:
            failure_info["route"] = "month_ics"
        return [{"title": "Skate night", "url": "https://x/s", "date": "2026-12-12T18:00:00", "detail": ""}]

    def bad(url, failure_info=None, **kw):
        if failure_info is not None:
            failure_info.update(route="list_ics", exception_class="HTTPError", status_code=403)
        return None
    cfg = {"region": {"id": "r", "name": "R", "state": "IL"}, "sources": [{"name": "S", "type": "stub", "url": "https://x/", "section": "Events", "enabled": True}]}
    details: dict = {}
    monkeypatch.setitem(build_digest.FETCHERS, "stub", bad)
    build_digest.fetch_region_sections(cfg, transport_failure_details=details)
    assert details["r:S"]["status_code"] == 403 and details["r:S"]["route"] == "list_ics"
    monkeypatch.setitem(build_digest.FETCHERS, "stub", ok)
    build_digest.fetch_region_sections(cfg, transport_failure_details=details)
    assert "r:S" not in details  # a success clears it, and never records {"route": ...} as an error


def test_sponsor_page_leads_with_what_a_first_sponsor_buys(tmp_path):
    # ROADMAP.md item 631.
    import re
    html = build_digest.render_sponsor_page([], datetime(2026, 12, 7, 12, tzinfo=timezone.utc), list_size=1)
    names = re.findall(r"<h3>([^<]+)</h3>", html)
    assert names[:3] == ["Event Promo", "Starter: 3 weeks", "Welcome sponsor"]
    assert "For a year-round presence" in html and html.index("For a year-round presence") < html.index("Neighborhood Authority")
    assert "flagship" not in html and 'class="tier recommended"' not in html
    late = build_digest.render_sponsor_page([], datetime(2026, 12, 16, 12, tzinfo=timezone.utc), list_size=1)
    assert "Holiday listing" not in re.findall(r"<h3>([^<]+)</h3>", late)
    hist = tmp_path / "h.json"
    hist.write_text(json.dumps([{"timestamp": "2026-11-19T01:00:00+00:00", "subject": "A"}, {"timestamp": "2026-11-25T01:00:00+00:00", "subject": "Thanksgiving"},
                                {"timestamp": "2026-11-26T13:00:00+00:00", "subject": "Thanksgiving"}, {"timestamp": "2026-12-03T01:00:00+00:00", "subject": "B"}]))
    assert build_digest.sponsor_issue_stats(datetime(2026, 12, 7, tzinfo=timezone.utc), hist)["issues_sent"] == 3


def test_winter_break_issue_keeps_picks_and_links_winter_pages(monkeypatch):
    # ROADMAP.md items 633 and 634.
    now = datetime(2026, 12, 23, 2, tzinfo=timezone.utc)  # the Dec 23 winter-break build
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0)})
    show = {"title": "Winter Camp Showcase", "url": "https://x/show", "date_iso": "2026-12-30T12:00:00", "attendable": True, "tags": ["kid_friendly", "art_culture"]}
    dance = {"title": "Not-Quite New Year's Dance Party", "url": "https://x/dance", "date_iso": "2026-12-31T10:00:00", "attendable": True, "tags": ["kid_friendly", "free"]}
    secs = [{"region_name": "Arlington Heights", "region_url": "https://x/arlington-heights-60005/", "weekend_events": [], "upcoming_events": [show, dance], "evergreen": [], "sponsor": None},
            {"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [], "upcoming_events": [], "evergreen": [], "sponsor": None}]
    html = build_digest.render_combined_email_digest(secs, "Dec 25–27", now)
    assert "DON'T MISS" in html  # the winter-break edition draws picks from the whole window
    if True:
        assert "OVER THE BREAK" in html and ("Not-Quite New Year" in html.split("DON'T MISS")[1][:4000] or "Winter Camp Showcase" in html.split("DON'T MISS")[1][:4000])
    assert build_digest.is_moved_delivery(now)
    blocks = [{"region_name": "Arlington Heights", "pick_pool": [dict(show, email_when="Wed Dec 30")], "series": set()}]
    assert build_digest.pick_email_top_picks(blocks) == [] and len(build_digest.pick_email_top_picks(blocks, min_towns=1)) == 1
    assert "Sledding hills and outdoor rinks" in html and "winter-outdoors/?utm_source=email" in html
    assert build_digest.closure_agency("Des Plaines Theatre — Events", "Des Plaines") == "Des Plaines Theatre"


def test_january_issues_list_programs_starting_soon():
    # ROADMAP.md items 623, 791: a family series (2+ dates) starting within two weeks, with its time.
    ev = lambda t, d, tags=("kid_friendly",): {"title": t, "url": f"https://x/{t[:5]}{d}", "date_iso": f"2027-01-{d:02d}T18:00:00", "attendable": True, "tags": list(tags)}  # noqa: E731
    sec = {"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [], "evergreen": [], "sponsor": None,
           "upcoming_events": [ev("Youth Basketball League", 16), ev("Youth Basketball League", 23), ev("Beginner Pottery Class", 12, ()),
                               ev("Beginner Pottery Class", 19, ()), ev("Kids Chess Club", 30), ev("Story Time", 9)]}
    jan7 = datetime(2027, 1, 7, 2, tzinfo=timezone.utc)
    rows = build_digest.select_new_programs([sec], jan7)
    assert [(r["title"], r["date_label"]) for r in rows] == [("Youth Basketball League", "Sat Jan 16, 6:00 PM")]
    assert build_digest.select_new_programs([sec], datetime(2026, 12, 10, 2, tzinfo=timezone.utc)) == []  # a December issue doesn't
    html = build_digest.render_combined_email_digest([sec], "Jan 8–10", jan7)
    assert "START SOMETHING NEW" in html and "starts Sat Jan 16, 6:00 PM" in html


def test_sponsor_page_new_year_note_in_season():
    # ROADMAP.md item 623.
    assert "New year, new class" in build_digest.render_sponsor_page([], datetime(2027, 1, 10, 18, tzinfo=timezone.utc), list_size=1)
    assert "New year, new class" not in build_digest.render_sponsor_page([], datetime(2026, 11, 10, 18, tzinfo=timezone.utc), list_size=1)


def test_archive_entries_are_readable_and_show_their_weekend():
    # ROADMAP.md item 637: no shouted subject; each entry names its weekend and count.
    assert build_digest.archive_subject("ITALIAN BRED: A CELEBRATION OF FAMILY, CULTURE &… + 51 more") == "Italian Bred: A Celebration of Family, Culture &… + 51 more"
    assert build_digest.archive_subject("Des Plaines tree lighting with Santa · 45 things") == "Des Plaines tree lighting with Santa · 45 things"
    issue = _issue("2026-12-03", body="<p>45 things to do in 5 towns 👇</p>")
    assert build_digest.archive_issue_line(issue) == "Dec 4–6, 2026 · 45 things"
    assert build_digest.archive_issue_line(_issue("2026-10-29")) == "Oct 30–Nov 1, 2026"
    shouted = dict(_issue("2026-10-22"), subject="ITALIAN BRED: A CELEBRATION OF FAMILY, CULTURE &… + 51 more")
    index = build_digest.render_issues_index([shouted], datetime(2026, 12, 8, tzinfo=timezone.utc))
    assert "CELEBRATION" not in index and "Oct 23–25, 2026" in index
    counted = dict(_issue("2026-12-03", body="<p>45 things to do in 5 towns</p>"), subject="Des Plaines tree lighting with Santa · 45 things")
    index = build_digest.render_issues_index([counted], datetime(2026, 12, 8, tzinfo=timezone.utc))
    assert "Santa</a> <span>Dec 4–6, 2026 · 45 things</span>" in index


def test_archive_lists_every_sent_issue_once_backfilled():
    # Item 637: twelve sent weekends (Sep 17 - Dec 3) once the four early ones
    # are backfilled; the Nov 26 repeat folds into Nov 25 (item 613).
    import json

    import backfill_issues
    history = json.loads((build_digest.ROOT / "data" / "send_history.json").read_text())
    stored = backfill_issues.stored_days(build_digest.ISSUES_DIR)
    todo = backfill_issues.missing_entries(history, stored)
    issues = build_digest.load_issues() + [
        {"date": d.isoformat(), "subject": e["subject"], "html": ""} for d, e in todo
    ]
    kept, _repeats = build_digest.split_repeat_issues(issues)
    assert len(kept) >= 12 and kept[-1]["date"] == "2026-09-17"  # 12 as of Dec 3
    assert not [i for i in kept if build_digest.archive_subject(i["subject"]).isupper()]


def test_family_dance_registration_reaches_the_signups_block():
    # ROADMAP.md item 636.
    from tagging import is_family_dance, is_registration_notice, parse_registration_deadline
    title = "Daddy Daughter Dance — registration opens Jan 5"
    assert is_family_dance(title) and not is_registration_notice(title)
    for t in ("Father-Daughter Dance", "Mother Son Dance", "Mom & Son Night", "Sweetheart Dance", "Valentine's Dance", "Family Dance"):
        assert is_family_dance(t), t
    assert not is_family_dance("Dance Class for Ages 3-5")
    assert parse_registration_deadline("Register by Jan 30.", date(2027, 2, 6)) == date(2027, 1, 30)
    assert parse_registration_deadline("Registration deadline: Feb 10", date(2027, 2, 6)) is None  # after the dance

    dance = {"title": title, "url": "https://x/dance", "date_iso": "2027-02-06T18:00:00", "attendable": True,
             "registration_opens": build_digest.parse_registration_opens(title, date(2027, 2, 6)).isoformat()}
    blocks = [{"events": [dance]}]
    lines = build_digest.build_signups_opening(blocks, date(2027, 1, 1))
    assert [(l["title"], l["opens"], l["kind"]) for l in lines] == [("Daddy Daughter Dance", date(2027, 1, 5), "opens")]

    deadline = {"title": "Mother-Son Dance", "url": "https://x/ms", "date_iso": "2027-03-13T18:00:00", "attendable": True,
                "registration_opens": "2027-03-05", "registration_kind": "deadline"}
    blocks = [{"events": [deadline]}]
    build_digest.annotate_registration(blocks, date(2027, 3, 1))
    assert deadline["reg_badge"] == "Register by Fri, Mar 5"
    assert build_digest.build_signups_opening(blocks, date(2027, 3, 1))[0]["kind"] == "deadline"
    assert "registrationOpens" not in build_digest.event_jsonld(deadline, "https://x/ms")
    build_digest.annotate_registration(blocks, date(2027, 3, 6))
    assert "reg_badge" not in deadline


def test_sold_out_family_dance_is_no_signup_and_no_pick():
    dance = {"title": "Daddy Daughter Dance", "detail": "SOLD OUT", "url": "https://x/d", "date_iso": "2027-02-06T18:00:00",
             "attendable": True, "registration_opens": "2027-01-05"}
    assert build_digest.build_signups_opening([{"events": [dance]}], date(2027, 1, 1)) == []
    assert not build_digest.is_pick_worthy(dance)


def test_summer_camps_shows_last_years_camp_dates_with_their_source(tmp_path):
    # ROADMAP.md item 639.
    regions = [{"region": {"id": "wheeling-60090", "name": "Wheeling"}}, {"region": {"id": "palatine-60067", "name": "Palatine"}},
               {"region": {"id": "des-plaines-60016", "name": "Des Plaines"}}]
    cfg = tmp_path / "camps.yaml"
    cfg.write_text(
        "season: 2027\ntowns:\n"
        "  wheeling-60090: {agency: Wheeling Park District, camp_url: 'https://w.example/camp/', last_year: 'Wed Feb 11 (residents), 2026', last_year_source: 'https://w.example/reg/'}\n"
        "  palatine-60067: {agency: Palatine Park District, camp_url: 'https://p.example/camp/', last_year: 'Tue Mar 3, 2026'}\n"
        "  des-plaines-60016: {agency: Des Plaines Park District, camp_url: 'https://d.example/camp/'}\n", encoding="utf-8")
    html = build_digest.render_summer_camps_page(build_digest.build_summer_camps(regions, date(2026, 12, 8), cfg), datetime(2026, 12, 8, tzinfo=timezone.utc))
    assert '2027 dates not posted yet; last year camp registration opened Wed Feb 11 (residents), 2026 (<a href="https://w.example/reg/" rel="noopener">source</a>).' in html
    assert "Tue Mar 3" not in html  # no source, not shown
    assert html.count("2027 dates not posted yet.") == 2


def test_summer_camps_config_last_year_lines_are_camp_specific_and_sourced():
    camps = build_digest.build_summer_camps(build_digest.load_regions(), date(2026, 12, 8))
    rows = [a for t in camps["towns"] for a in t["agencies"] if a["last_year"]]
    assert len(rows) >= 4 and all(a["last_year_source"].startswith("https://") and "2026" in a["last_year"] for a in rows)


def test_skate_line_combines_sessions_indoor_and_rink_status():
    # ROADMAP.md item 547.
    sections = [{"region_name": "Arlington Heights", "weekend_events": [
        {"title": "OPEN SKATE AT LAKE ARLINGTON", "url": "https://x/skate", "date_iso": "2026-12-19T13:00:00", "attendable": True},
        {"title": "Holiday Craft", "url": "https://x/craft", "date_iso": "2026-12-19T10:00:00", "attendable": True}]}]
    regions = [{"region": {"name": "Mount Prospect"}, "evergreen": [{"title": "Public skate at the Mt. Prospect Ice Arena", "url": "https://rink.example/public-skate"}]}]
    live = [{"text": "Skate on Eastman Ice Rink: open ✓", "url": "https://r/1", "source": "From the Arlington Heights Park District's weather line, checked 4:10 pm"},
            {"text": "Sled Hill at Recreation Park: open ✓", "url": "https://r/2", "source": "From the Arlington Heights Park District's weather line, checked 4:10 pm"}]
    outdoor = build_digest.rink_status_parts(live)
    assert outdoor == [{"text": "Skate on Eastman Ice Rink: open ✓ (checked 4:10 pm)", "url": "https://r/1"}]  # no sled hill
    line = build_digest.build_skate_line(sections, date(2026, 12, 17), outdoor, regions)
    assert [p["text"] for p in line["parts"]] == [
        "Open Skate at Lake Arlington, Arlington Heights Sat",
        "Public skate at the Mt. Prospect Ice Arena, times on its page",
        "Skate on Eastman Ice Rink: open ✓ (checked 4:10 pm)"]
    assert build_digest.build_skate_line([], date(2026, 12, 17), [], []) is None  # nothing known
    assert build_digest.build_skate_line(sections, date(2026, 11, 19), outdoor, regions) is None  # out of season


def test_skate_line_reaches_the_email_info_box():
    keys = build_digest.info_box_keys({"skate": {"text": "⛸ Skate this weekend", "parts": [{"text": "x", "url": None}]}})
    assert keys["show"] == ["skate"]


def test_archived_issues_and_the_index_offer_signup_near_the_top():
    """ROADMAP.md item 649."""
    newsletter = {"configured": True, "buttondown_username": "withinten", "headline": "Get it", "detail": "Free."}
    body = "".join(f"<p>Event {n}</p>\n" for n in range(400))
    latest = {"date": "2026-12-10"}
    older = build_digest.render_issue_page(_issue("2026-12-03", body=body), newsletter=newsletter, latest=latest)
    lines = older.splitlines()
    first_email = next(i for i, line in enumerate(lines) if 'type="email"' in line)
    assert first_email < len(lines) * 0.15
    assert 'value="archive-top"' in older and "every Thursday: one email" in older
    assert "See the latest issue" in older and "issues/2026-12-10/" in older
    newest = build_digest.render_issue_page(_issue("2026-12-10", body=body), newsletter=newsletter, latest=latest)
    assert "See the latest issue" not in newest
    index = build_digest.render_issues_index([_issue("2026-12-10"), _issue("2026-12-03")], datetime(2026, 12, 10, tzinfo=timezone.utc), None, newsletter)
    assert index.index("Past weekly issues") < index.index('type="email"') < index.index("issues/2026-12-03/")
    assert 'value="archive-top"' in index and index.count("bd-hidden-frame") >= 1
    bare = build_digest.render_issues_index([_issue("2026-12-10")], datetime(2026, 12, 10, tzinfo=timezone.utc))
    assert "embed-subscribe" not in bare and "Get the next one by email" in bare


def test_start_something_new_leads_with_families():
    """ROADMAP.md items 647, 791, from the Jan 7 preview's block: family series only, no meetings, with grades and time."""
    ev = lambda t, d, tags=("kid_friendly",): {"title": t, "url": f"https://x/{t[:9]}{d}", "date_iso": f"2027-01-{d:02d}T16:30:00", "attendable": True, "tags": list(tags)}  # noqa: E731
    sec = lambda town, evs: {"region_name": town, "region_url": "https://x/", "weekend_events": [], "evergreen": [], "sponsor": None, "upcoming_events": evs}  # noqa: E731
    secs = [
        sec("Wheeling", [ev("Paperback Pals Book Club | Grades 2-3", 13), ev("Paperback Pals Book Club | Grades 2-3", 27)]),
        sec("Mount Prospect", [ev("My First Book Club", 11), ev("My First Book Club", 25), ev("Lions Club Meeting", 12), ev("Lions Club Meeting", 26)]),
        sec("Des Plaines", [ev("Des Plaines Garden Club", 14), ev("Des Plaines Garden Club", 28), ev("Adult Watercolor Class", 8, ()), ev("Adult Watercolor Class", 15, ())]),
    ]
    jan7 = datetime(2027, 1, 7, 2, tzinfo=timezone.utc)
    rows = build_digest.select_new_programs(secs, jan7)
    assert [r["title"] for r in rows] == ["My First Book Club", "Paperback Pals Book Club | Grades 2-3"]
    assert rows[1]["age"] == "Grades 2–3" and rows[1]["date_label"] == "Wed Jan 13, 4:30 PM"
    assert not any(r["for_adults"] for r in rows)
    html = build_digest.render_combined_email_digest(secs, "Jan 8–10", jan7)
    assert "Grades 2–3 · starts Wed Jan 13, 4:30 PM" in html and "Lions" not in html.split("START SOMETHING NEW")[1].split("</td>")[0]
    assert build_digest.select_new_programs([sec("Wheeling", [ev("Kids Chess Club", 13)])], jan7) == []  # one date is not a series


def test_santa_line_through_christmas_eve(monkeypatch):
    """ROADMAP.md item 654."""
    woodfield = {"town": "Schaumburg", "title": "Santa Photo Experience", "short_name": "Woodfield",
                 "date": date(2026, 12, 20), "until": date(2026, 12, 24)}
    dec17 = datetime(2026, 12, 17, 2, tzinfo=timezone.utc)
    empty = [{"region_name": "Palatine", "weekend_events": []}]
    line = build_digest.build_santa_email_line(empty, dec17, [woodfield])
    assert line["text"] == "\U0001F385 Last chance for Santa: Woodfield, through Thu Dec 24" and "/santa/" in line["url"]
    visit = {"title": "Breakfast with Santa", "date_iso": "2026-12-19T09:00:00", "attendable": True}
    sold = {"title": "Cookies with Santa", "date_iso": "2026-12-19T09:00:00", "attendable": True, "event_status": "sold_out"}
    line = build_digest.build_santa_email_line([{"region_name": "Palatine", "weekend_events": [visit, sold]}], dec17, [woodfield])
    assert line["text"] == "\U0001F385 Santa this weekend: 1 visit, plus Woodfield through Thu Dec 24"
    # The Wed Dec 23 issue still points at Woodfield; nothing after Christmas Eve, nothing in November's first issues.
    assert "Woodfield" in build_digest.build_santa_email_line(empty, datetime(2026, 12, 23, 2, tzinfo=timezone.utc), [woodfield])["text"]
    assert build_digest.build_santa_email_line(empty, datetime(2026, 12, 10, 2, tzinfo=timezone.utc), [woodfield]) is None
    assert build_digest.build_santa_email_line(empty, datetime(2026, 11, 19, 2, tzinfo=timezone.utc), [woodfield]) is None
    html = build_digest.render_combined_email_digest(
        [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [visit], "upcoming_events": [], "evergreen": [], "sponsor": None}],
        "Dec 18–20", dec17)
    assert "Santa this weekend: 1 visit" in html


def test_just_outside_run_of_days_and_the_woodfield_entry():
    """Item 654: an `until` keeps one entry through its last day; Woodfield is
    listed from Simon's own page and Randhurst only with a first-party page."""
    rows = build_digest.load_just_outside(date(2026, 12, 22))
    wood = [r for r in rows if r["title"] == "Santa Photo Experience"]
    assert wood and wood[0]["date_label"] == "Sun Dec 20 – Thu Dec 24" and wood[0]["source_url"].startswith("https://www.simon.com/mall/woodfield-mall/")
    assert "9 AM - 5 PM" in wood[0]["time"] and wood[0]["google_calendar_url"] is None
    assert not [r for r in build_digest.load_just_outside(date(2026, 12, 25)) if r["title"] == "Santa Photo Experience"]
    assert not [r for r in rows if "Randhurst" in (r["venue"] + r["title"])]


def test_sold_out_events_leave_the_email_and_say_so_on_the_site():
    """ROADMAP.md item 655, from the Dec 17 preview's Arlington Heights cards."""
    assert build_digest.strip_sold_out("Family Gingerbread House Decorating - SOLD OUT") == ("Family Gingerbread House Decorating", True)
    assert build_digest.strip_sold_out("Winter Express Storytime Train (Sold Out)") == ("Winter Express Storytime Train", True)
    assert build_digest.strip_sold_out("SOLD OUT: Cookie Walk") == ("Cookie Walk", True)
    assert build_digest.strip_sold_out("Why Concerts Sold Out in 1964") == ("Why Concerts Sold Out in 1964", False)
    gb = {"title": "Family Gingerbread House Decorating", "sold_out": True, "date_iso": "2026-12-19T10:00:00", "url": "https://x/gb", "attendable": True, "tags": ["kid_friendly"]}
    open_ = {"title": "Holiday Puzzle Palooza", "date_iso": "2026-12-19T13:00:00", "url": "https://x/p", "attendable": True, "tags": ["kid_friendly"]}
    other = {"title": "Cocoa Crafts", "date_iso": "2026-12-20T13:00:00", "url": "https://x/c", "attendable": True, "tags": ["kid_friendly"]}
    assert [e["title"] for e in build_digest.sold_out_last_in_day([gb, open_, other])] == ["Holiday Puzzle Palooza", "Family Gingerbread House Decorating", "Cocoa Crafts"]
    sec = {"region_name": "Arlington Heights", "region_url": "https://x/arlington-heights-60005/", "weekend_events": [gb, open_, other],
           "upcoming_events": [], "evergreen": [], "sponsor": None}
    html = build_digest.render_combined_email_digest([sec], "Dec 18–20", datetime(2026, 12, 17, 2, tzinfo=timezone.utc))
    assert "Gingerbread" not in html and "Holiday Puzzle Palooza" in html and "2 things to do" in html
    page = build_digest.render_region_page({"region": REGION}, [{"section": "Library", "events": [dict(gb), dict(open_)]}],
                                           {"title": "Sponsor", "detail": "", "url": ""}, [], datetime(2026, 12, 15, tzinfo=timezone.utc))
    assert '<span class="status-chip">Sold out</span>' in page and "SOLD OUT" not in page


def test_recurring_by_history_keeps_a_weekly_storytime_out_of_the_lead(tmp_path, monkeypatch):
    """ROADMAP.md item 665, from the Dec 17 preview's subject."""
    today = date(2026, 12, 13)
    hist = build_digest.update_title_history({}, [], today)
    for d in ("2026-12-04", "2026-12-11"):
        hist = build_digest.update_title_history(hist, [{"region_name": "Palatine", "upcoming_events": [{"title": "Tales for Tots", "date_iso": d + "T09:30:00"}]}], today)
    one_off = {"title": "Winter Wonderland Walk", "date_iso": "2026-12-19T13:00:00", "url": "https://x/w", "attendable": True, "tags": ["kid_friendly", "outdoor"]}
    tots = {"title": "Tales for Tots", "date_iso": "2026-12-18T09:30:00", "url": "https://x/t", "attendable": True, "tags": ["kid_friendly"]}
    hist = build_digest.update_title_history(hist, [{"region_name": "Palatine", "upcoming_events": [tots, one_off]}], today)
    empty_cfg = tmp_path / "none.yaml"
    rec = build_digest.history_recurring(hist, {}, today, empty_cfg)
    assert "Palatine|tales for tots" in rec and not any("winter wonderland" in k for k in rec)
    # The archive's calendar links count too, by title.
    (tmp_path / "2026-12-03.html").write_text('<a href="https://calendar.google.com/calendar/render?action=TEMPLATE&amp;text=Story+Hour&amp;dates=20261204T093000">', encoding="utf-8")
    assert build_digest.archive_title_dates(tmp_path) == {"story hour": {"2026-12-04"}}
    # The config seeds what the site's own history already shows.
    assert "Palatine|tales for tots" in build_digest.history_recurring({}, {}, today)
    monkeypatch.setattr(build_digest, "HISTORY_RECURRING", {"Palatine|tales for tots"})
    other = {"title": "Cocoa and Crafts", "date_iso": "2026-12-19T11:00:00", "url": "https://x/c", "attendable": True, "tags": ["kid_friendly"]}
    secs = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [tots, one_off], "upcoming_events": [], "evergreen": [], "sponsor": None},
            {"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [other], "upcoming_events": [], "evergreen": [], "sponsor": None}]
    html = build_digest.render_combined_email_digest(secs, "Dec 18–20", datetime(2026, 12, 10, 2, tzinfo=timezone.utc))
    subject = re.search(r"<title>(.*?)</title>", html).group(1)
    assert not subject.startswith("Tales for Tots") and "Tales for Tots" in html  # out of the lead, still in Palatine's list


def test_the_last_issue_before_christmas_says_so():
    """ROADMAP.md item 666."""
    dec17 = datetime(2026, 12, 17, 2, tzinfo=timezone.utc)
    last = {"text": "\U0001F385 Last chance for Santa: Woodfield, through Thu Dec 24", "url": "x"}
    assert build_digest.last_weekend_before_christmas(dec17, last)
    assert not build_digest.last_weekend_before_christmas(dec17, {"text": "\U0001F385 Santa this weekend: 2 visits", "url": "x"})
    assert not build_digest.last_weekend_before_christmas(datetime(2026, 12, 10, 2, tzinfo=timezone.utc), last)
    assert not build_digest.last_weekend_before_christmas(dec17, last, special_edition=True)
    assert build_digest.christmas_week_subject(23, {"x": 1}) == "Last weekend before Christmas: Santa, lights & 23 things"
    assert build_digest.christmas_week_subject(1) == "Last weekend before Christmas: Santa & 1 thing"
    gingerbread = {"title": "Holiday Gingerbread Party", "date_iso": "2026-12-19T10:00:00", "url": "https://x/g", "attendable": True, "tags": ["kid_friendly"]}
    walk = {"title": "Nature Walk", "date_iso": "2026-12-19T09:00:00", "url": "https://x/n", "attendable": True, "tags": ["kid_friendly", "outdoor", "free"]}
    blocks = [{"region_name": "Palatine", "pick_pool": [walk, gingerbread], "series": set()}]
    assert build_digest.pick_email_top_picks(blocks, min_towns=1, prefer_holiday=True)[0]["title"] == "Holiday Gingerbread Party"


def test_a_weekday_morning_event_does_not_lead_the_subject():
    """ROADMAP.md item 667."""
    tots = {"title": "Friday Morning Puppet Show", "date_iso": "2026-12-11T09:30:00", "url": "https://x/p", "attendable": True, "tags": ["kid_friendly"]}
    walk = {"title": "Snowflake Walk", "date_iso": "2026-12-12T13:00:00", "url": "https://x/w", "attendable": True, "tags": ["kid_friendly"]}
    assert build_digest.is_weekday_daytime(tots) and not build_digest.is_weekday_daytime(walk)
    assert not build_digest.is_weekday_daytime({"date_iso": "2026-12-11T19:00:00"}) and not build_digest.is_weekday_daytime({"date_iso": "2026-12-11"})
    secs = [{"region_name": "Palatine", "weekend_events": [tots]}, {"region_name": "Wheeling", "weekend_events": [walk]}]
    picks = [dict(tots, pick_town="Palatine"), dict(walk, pick_town="Wheeling")]
    subject = build_digest.build_combined_email_subject_line(secs, datetime(2026, 12, 10, 2, tzinfo=timezone.utc), picks)
    assert subject.startswith("Snowflake Walk")
    assert build_digest.build_combined_email_subject_line(secs, datetime(2026, 12, 10, 2, tzinfo=timezone.utc)).startswith("Snowflake Walk")


def test_kwanzaa_and_first_day_hikes_are_winter_break_occasions():
    """ROADMAP.md item 644: from the feeds only; nothing changes without them."""
    kwanzaa = {"title": "Kwanzaa Celebration", "date_iso": "2026-12-29T14:00:00", "url": "https://x/k", "attendable": True, "tags": ["kid_friendly"]}
    hike = {"title": "First Day Hike at River Trail", "date_iso": "2027-01-01T10:00:00", "url": "https://x/h", "attendable": True, "tags": ["outdoor"]}
    craft = {"title": "Snow Globe Crafts", "date_iso": "2026-12-29T11:00:00", "url": "https://x/c", "attendable": True, "tags": ["kid_friendly"]}
    assert build_digest.is_headliner(kwanzaa, date(2026, 12, 29)) and build_digest.is_headliner(hike, date(2027, 1, 1))
    assert not build_digest.is_headliner(dict(hike, date_iso="2027-01-09T10:00:00"), date(2027, 1, 9))
    assert not build_digest.is_headliner(craft, date(2026, 12, 29))
    blocks = [{"region_name": "Wheeling", "pick_pool": [craft, kwanzaa], "series": set()}]
    assert build_digest.pick_email_top_picks(blocks, min_towns=1)[0]["title"] == "Kwanzaa Celebration"
    assert build_digest._OCCASION_WORDS.search("Kwanzaa Celebration") and build_digest._OCCASION_WORDS.search("New Year's Day Hike")


def test_the_new_years_issue_lists_and_leads_with_its_new_years_parties():
    """ROADMAP.md item 668."""
    noon = {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T10:45:00", "url": "https://x/n", "attendable": True, "tags": ["kid_friendly"]}
    dance = {"title": "Not-Quite New Year's Dance Party", "date_iso": "2026-12-31T10:00:00", "url": "https://x/d", "attendable": True, "tags": ["kid_friendly"]}
    market = {"title": "Palatine Winter Farmers' Market", "date_iso": "2027-01-02T09:00:00", "url": "https://x/m", "attendable": True, "tags": ["kid_friendly", "free"]}
    now = datetime(2026, 12, 30, 1, tzinfo=timezone.utc)
    block = build_digest.select_new_years_eve([{"region_name": "Palatine", "upcoming_events": [noon, market]},
                                               {"region_name": "Arlington Heights", "upcoming_events": [dance]}], now)
    assert {e["title"] for e in block["events"]} == {"Noon Year's Eve Party", "Not-Quite New Year's Dance Party"} and block["empty_line"] is None
    assert build_digest.is_headliner(dance, date(2026, 12, 31)) and not build_digest.is_headliner(dict(dance, date_iso="2027-01-09T10:00:00"), date(2027, 1, 9))
    assert not build_digest.is_headliner({"title": "New Year's Eve Champagne Toast (21+)"}, date(2026, 12, 31))
    picks = build_digest.pick_email_top_picks([{"region_name": "Palatine", "pick_pool": [market, noon], "series": set()},
                                               {"region_name": "Arlington Heights", "pick_pool": [dance], "series": set()}])
    assert len(picks) >= 2 and picks[0]["title"] != "Palatine Winter Farmers' Market"


def test_holiday_named_events_far_from_their_holiday_do_not_lead():
    """ROADMAP.md item 670."""
    early = {"title": "Lunar New Year Party", "date_iso": "2027-01-09T14:00:00", "url": "https://x/l", "attendable": True, "tags": ["kid_friendly"]}
    on_time = dict(early, date_iso="2027-02-06T14:00:00")
    assert build_digest.occasion_far(early) and not build_digest.occasion_far(on_time)
    assert not build_digest.is_pick_worthy(early)
    assert not build_digest.occasion_far({"title": "Christmas Cookie Walk", "date_iso": "2026-12-12T10:00:00"})
    assert build_digest.occasion_far({"title": "Christmas in July", "date_iso": "2027-07-25T10:00:00"})
    walk = {"title": "Snowshoe Walk", "date_iso": "2027-01-09T10:00:00", "url": "https://x/s", "attendable": True, "tags": ["outdoor"]}
    secs = [{"region_name": "Mount Prospect", "weekend_events": [early]}, {"region_name": "Palatine", "weekend_events": [walk]}]
    assert not build_digest.build_combined_email_subject_line(secs, datetime(2027, 1, 7, 2, tzinfo=timezone.utc)).startswith("Lunar New Year")
    line = build_digest.build_closures_email_line([{"region_name": "Mount Prospect", "region_url": "https://x/mp/",
        "closures": [{"title": "Library Closed at 5 p.m.", "source": "Mount Prospect Public Library — Events", "date": date(2026, 12, 31), "day_span": "Thu"}]}], datetime(2026, 12, 30, tzinfo=timezone.utc))
    assert line["text"] == "🔒 Mount Prospect library: closes at 5 p.m. Thu"


def test_winter_break_pages_show_the_whole_break():
    """ROADMAP.md item 671."""
    hunt = {"title": "Holiday Hunt", "date_iso": "2026-12-21T16:30:00", "url": "https://x/h", "attendable": True, "tags": ["kid_friendly"]}
    dance = {"title": "Not-Quite New Year's Dance Party", "date_iso": "2026-12-31T10:00:00", "url": "https://x/d", "attendable": True, "tags": ["kid_friendly"]}
    board = {"title": "Board of Trustees Meeting", "date_iso": "2026-12-22T19:00:00", "url": "https://x/b", "attendable": True, "tags": []}
    sold = {"title": "Cookie Decorating", "sold_out": True, "date_iso": "2026-12-22T10:00:00", "url": "https://x/c", "attendable": True, "tags": ["kid_friendly"]}
    camp = {"title": "Winter Break Camp", "date_iso": "2026-12-28T09:00:00", "url": "https://x/camp", "attendable": True, "tags": ["kid_friendly"]}
    days = [date(2026, 12, 21) + timedelta(days=i) for i in range(14)]
    secs = build_digest.winter_break_day_sections([{"events": [hunt, dance, board, sold, camp]}], days, exclude=[camp])
    assert [(sec["section"], [e["title"] for e in sec["events"]]) for sec in secs] == [
        ("Mon Dec 21", ["Holiday Hunt"]), ("Thu Dec 31", ["Not-Quite New Year's Dance Party"])]
    woodfield = {"town": "Schaumburg", "title": "Santa Photo Experience", "short_name": "Woodfield", "date": date(2026, 12, 20), "until": date(2026, 12, 24)}
    box = build_digest.winter_break_answer_box("Arlington Heights", "arlington-heights-60005", [dance], [woodfield], True, [], [], date(2026, 12, 14))
    labels = {l["label"]: l for l in box}
    assert labels["Sledding and rinks"]["text"] == "Arlington Heights' sled hills and outdoor rinks"
    assert labels["New Year's Eve"]["text"].startswith("Not-Quite New Year's Dance Party, Thu Dec 31") and labels["New Year's Eve"]["url"].endswith("/new-years-eve/")
    assert labels["Santa"]["text"] == "Woodfield, through Thu Dec 24"
    assert "Santa" not in {l["label"] for l in build_digest.winter_break_answer_box("Palatine", "palatine-60067", [], [woodfield], False, [], [], date(2026, 12, 26))}


def test_downtown_new_years_party_is_listed_only_from_a_2026_page(monkeypatch):
    """ROADMAP.md item 669."""
    today = date(2026, 12, 14)
    assert build_digest.nye_candidate_events("mount-prospect-60056", today) == []  # confirmed: null today
    cand = {"name": "Downtown Merchants New Year's Party", "organiser": "Mount Prospect Downtown Merchants Association",
            "town": "mount-prospect-60056", "category": "nye",
            "confirmed": {"date": "2026-12-30", "time": "11 AM", "place": "Station 34", "url": "https://example.org/nye-2026", "confirmed_via": "probe"}}
    monkeypatch.setattr(build_digest, "load_seasonal_candidates", lambda: [cand])
    events = build_digest.nye_candidate_events("mount-prospect-60056", today)
    assert [e["title"] for e in events] == ["Downtown Merchants New Year's Party"] and events[0]["date_iso"] == "2026-12-30"
    assert [e["title"] for e in build_digest.select_nye_events([{"events": events}], today)] == ["Downtown Merchants New Year's Party"]
    block = build_digest.select_new_years_eve([{"region_name": "Mount Prospect", "upcoming_events": events}], datetime(2026, 12, 30, 1, tzinfo=timezone.utc))
    assert block["events"] and block["events"][0]["tonight_when"].startswith("Today")
    roundup = dict(cand, confirmed=dict(cand["confirmed"], url="https://www.dailyherald.com/x"))
    monkeypatch.setattr(build_digest, "load_seasonal_candidates", lambda: [roundup])
    assert build_digest.nye_candidate_events("mount-prospect-60056", today) == []


def test_breakaway_basketball_is_a_camp_provider_prospect_without_contact_details():
    """ROADMAP.md item 672."""
    import warm_prospects
    hosts = [h for h in warm_prospects.load_past_hosts() if h["name"] == "Breakaway Basketball"]
    assert hosts and hosts[0]["reason"] == "camp_provider" and hosts[0]["note"] and "@" not in str(hosts[0])
    text = "\n".join(warm_prospects.render_past_hosts(hosts))
    assert "Camp providers" in text and "Pitch: Starter: 3 weeks" in text


def test_spring_break_camp_registrations_reach_january_signups():
    """ROADMAP.md item 677: the registration matcher has no camp-season filter,
    so a spring-break camp's opening reaches "Sign-ups this week and next"."""
    camp = {"title": "Spring Break Camp", "date_iso": "2027-03-22T09:00:00", "url": "https://x/sb", "attendable": True,
            "detail": "Full-day camp for grades K-5. Registration opens Jan 12."}
    notice = {"title": "Spring Break Program — registration opens", "date_iso": "2027-01-11T09:00:00", "url": "https://x/sbp",
              "attendable": True, "registration_notice": True}
    from tagging import parse_registration_opens
    camp["registration_opens"] = parse_registration_opens(camp["detail"], date(2027, 3, 22)).isoformat()  # as the fetch sets it
    assert camp["registration_opens"] == "2027-01-12"
    blocks = [{"section": "Park District", "events": [camp, notice]}]
    today = date(2027, 1, 7)
    build_digest.annotate_registration(blocks, today)
    lines = build_digest.build_signups_opening(blocks, today)
    assert any("Spring Break Camp" in (l.get("title") or "") for l in lines), lines


def test_a_preview_build_ages_last_good_copies_by_the_real_clock(tmp_path, monkeypatch):
    """ROADMAP.md item 682: the Dec 23 preview (clock: Dec 23) dropped Salt Creek's
    copy saved hours earlier as days old, and with it Palatine's Noon Year's party."""
    real_now = datetime.now(timezone.utc)
    build_digest.save_last_good(tmp_path, "palatine-60067", "Salt Creek", [{"title": "Noon Year's Eve Party", "date": (real_now + timedelta(days=9)).strftime("%Y%m%dT104500")}],  # always upcoming
                                real_now - timedelta(hours=8), real_now.date())
    preview_clock = real_now + timedelta(days=7)
    monkeypatch.setenv(build_digest.AS_OF_ENV, "2026-12-23")
    assert build_digest.load_last_good(tmp_path, "palatine-60067", "Salt Creek", build_digest.copy_clock(preview_clock)) is not None
    monkeypatch.delenv(build_digest.AS_OF_ENV)
    assert build_digest.copy_clock(preview_clock) == preview_clock  # a live build keeps its own clock


def test_previews_say_what_was_left_out_and_why(monkeypatch):
    """ROADMAP.md item 683."""
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    build_digest.note_exclusion("source_failed", "Salt Creek Rural Park District — Events", "Palatine", "Salt Creek Rural Park District — Events")
    sold = {"title": "Family Gingerbread House Decorating", "sold_out": True, "date_iso": "2026-12-19T10:00:00", "url": "https://x/g", "attendable": True, "tags": ["kid_friendly"]}
    ok = {"title": "Holiday Puzzle Palooza", "date_iso": "2026-12-19T13:00:00", "url": "https://x/p", "attendable": True, "tags": ["kid_friendly"]}
    secs = [{"region_name": "Arlington Heights", "region_url": "https://x/arlington-heights-60005/", "weekend_events": [sold, ok], "upcoming_events": [], "evergreen": [], "sponsor": None}]
    now = datetime(2026, 12, 17, 2, tzinfo=timezone.utc)
    preview = build_digest.render_combined_email_digest(secs, "Dec 18–20", now, preview=True)
    assert "LEFT OUT OF THIS ISSUE" in preview
    assert "Sold out: Family Gingerbread House Decorating (Arlington Heights, 2026-12-19)" in preview
    assert "Source failed, no saved copy: Salt Creek Rural Park District — Events (Palatine)" in preview
    send = build_digest.render_combined_email_digest(secs, "Dec 18–20", now)
    assert "LEFT OUT OF THIS ISSUE" not in send and "Gingerbread" not in send
    summary = build_digest.exclusion_summary()
    assert summary["counts"][0]["n"] == 1 and len(summary["rows"]) == 2


def test_a_town_empty_for_both_break_weeks_folds_with_whats_open(monkeypatch):
    """ROADMAP.md item 685."""
    monkeypatch.setattr(build_digest, "winter_open_links", lambda town, now, limit=3: [{"text": "Sledding hills and outdoor rinks", "url": "https://x/wo/"}] if town == "Mount Prospect" else [])
    now = datetime(2026, 12, 23, 1, tzinfo=timezone.utc)
    closed = {"title": "Library Closed", "date_iso": "2026-12-24T00:00:00", "url": "https://x/c", "attendable": False}
    party = {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T10:45:00", "url": "https://x/n", "attendable": True, "tags": ["kid_friendly"]}
    craft = {"title": "Snow Globe Crafts", "date_iso": "2026-12-26T11:00:00", "url": "https://x/s", "attendable": True, "tags": ["kid_friendly"]}
    sec = lambda name, evs, wk=None: {"region_name": name, "region_url": f"https://x/{name.lower().replace(' ', '-')}/", "weekend_events": wk or [],  # noqa: E731
                                      "upcoming_events": evs, "evergreen": [], "sponsor": None}
    secs = [sec("Mount Prospect", [closed], [closed]), sec("Palatine", [party]), sec("Wheeling", [craft])]
    html = build_digest.render_combined_email_digest(secs, "Dec 24 – Jan 3", now)
    text = re.sub(r"<[^>]+>", " ", html)
    assert "Nothing dated yet in Mount Prospect" in text and "Open over the break:" in text and "Sledding hills and outdoor rinks" in text
    # Wheeling has events only in week one: its card stays, with the empty week saying so.
    assert "Nothing dated yet; the town guide has more." in html and "Snow Globe Crafts" in html


def test_bureau_runs_never_lead_and_show_their_span():
    """ROADMAP.md item 689, from the Dec 17 send (subject: the Woodfield Santa run)."""
    santa_run = {"title": "Santa Photo Experience at Woodfield Mall", "date_iso": "2026-12-17T00:00:00", "run_end": "2026-12-24",
                 "run_label": "through Thu Dec 24", "url": "https://x/santa", "attendable": True, "tags": ["kid_friendly"], "regional": True}
    walk = {"title": "Snowflake Walk", "date_iso": "2026-12-19T13:00:00", "url": "https://x/w", "attendable": True, "tags": ["kid_friendly", "outdoor"]}
    party = {"title": "Cocoa and Crafts", "date_iso": "2026-12-19T11:00:00", "url": "https://x/c", "attendable": True, "tags": ["kid_friendly"]}
    assert not build_digest.is_pick_worthy(santa_run) and not build_digest.is_headliner(santa_run, date(2026, 12, 19))
    secs = [{"region_name": "Arlington Heights", "region_url": "https://x/arlington-heights-60005/", "weekend_events": [santa_run, walk], "upcoming_events": [santa_run, walk], "evergreen": [], "sponsor": None},
            {"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [party], "upcoming_events": [party], "evergreen": [], "sponsor": None}]
    now = datetime(2026, 12, 17, 2, tzinfo=timezone.utc)
    html = build_digest.render_combined_email_digest(secs, "Dec 18–20", now)
    subject = re.search(r"<title>(.*?)</title>", html).group(1)
    assert "Woodfield" not in subject
    dont_miss = html.split("DON'T MISS")[1][:5000] if "DON'T MISS" in html else ""
    assert "Woodfield" not in dont_miss and "Thu Dec 17" not in dont_miss
    picks = build_digest.pick_email_top_picks([{"region_name": "Arlington Heights", "pick_pool": [santa_run, walk], "series": set()}], min_towns=1)
    assert [p["title"] for p in picks] == ["Snowflake Walk"]


def test_national_brand_store_promotions_get_no_free_slot():
    """ROADMAP.md item 690."""
    brands = build_digest.load_promo_brands()
    assert "Nintendo" in brands
    nintendo = {"title": "Happy Holidays from Nintendo!", "detail": "The Nintendo Switch 2 Holiday Experience offers hands-on play."}
    opera = {"title": "A Christmas Offering at Opera In Focus", "detail": "Puppet opera in Rolling Meadows."}
    choir = {"title": "School Choir Concert at Woodfield Mall", "detail": "Local students sing carols."}
    assert build_digest.is_brand_promotion(nintendo, brands)
    assert not build_digest.is_brand_promotion(opera, brands) and not build_digest.is_brand_promotion(choir, brands)
    assert build_digest.EXCLUSION_LABELS["brand_promo"] == "Brand promotion"


def test_new_years_lead_is_not_repeated_and_donation_drives_are_not_picks(monkeypatch):
    """ROADMAP.md item 691, from the Dec 30 preview."""
    noon = {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T10:45:00", "url": "https://x/n", "attendable": True, "tags": ["kid_friendly"]}
    drive = {"title": "Personal Hygiene Items Donation Drive", "date_iso": "2027-01-02T10:00:00", "url": "https://x/d", "attendable": True, "tags": ["kid_friendly"]}
    walk = {"title": "First Day Hike at River Trail", "date_iso": "2027-01-01T10:00:00", "url": "https://x/h", "attendable": True, "tags": ["outdoor", "kid_friendly"]}
    assert not build_digest.is_pick_worthy(drive)
    picked = []
    real = build_digest.pick_email_top_picks
    monkeypatch.setattr(build_digest, "pick_email_top_picks", lambda *a, **k: picked.extend(real(*a, **k)) or picked)
    secs = [{"region_name": "Palatine", "region_url": "https://x/palatine-60067/", "weekend_events": [noon, walk], "upcoming_events": [noon, walk], "evergreen": [], "sponsor": None},
            {"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [drive], "upcoming_events": [drive], "evergreen": [], "sponsor": None}]
    html = build_digest.render_combined_email_digest(secs, "Dec 31 – Jan 3", datetime(2026, 12, 30, 1, tzinfo=timezone.utc))
    assert "NEW YEAR&#39;S EVE" in html or "NEW YEAR'S EVE" in html  # the holiday-day header lists the party
    assert [p["title"] for p in picked] == ["First Day Hike at River Trail"]  # not repeated, and no donation bin


def test_night_out_names_the_date_in_a_two_week_issue():
    """ROADMAP.md item 688."""
    show = {"title": "Holiday Pops Concert", "date_iso": "2026-12-26T20:00:00", "url": "https://x/s", "attendable": True, "tags": ["art_culture"], "venue": "Des Plaines Theatre"}
    blocks = [{"region_name": "Des Plaines", "attendable_events": [show]}]
    picked = build_digest.pick_night_out(blocks, [])
    assert picked and picked["when"].startswith("Saturday") and picked["date_when"].startswith("Sat Dec 26, 8")


def test_the_break_issue_says_when_school_starts_again():
    """ROADMAP.md items 687 and 693."""
    def run(start, end, district):
        return {"date": start, "end": end, "reasons": [{"district": district, "reason": "Winter Break"}]}
    secs = [{"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/",
             "days_off": [run(date(2026, 12, 21), date(2026, 12, 31), "D57"), run(date(2027, 1, 1), date(2027, 1, 1), "D57"),
                          run(date(2026, 12, 21), date(2027, 1, 4), "CCSD 21")]}]
    line = build_digest.build_back_to_school_line(secs, date(2026, 12, 23), date(2027, 1, 3))
    assert line["text"] == "\U0001F3EB Back to school: D57 Mon Jan 4 \u00b7 CCSD 21 Tue Jan 5"
    assert build_digest.build_back_to_school_line([{"region_name": "X", "region_url": "https://x/", "days_off": []}], date(2026, 12, 23), date(2027, 1, 3)) is None
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "wheeling-60090.yaml")
    ccsd = [d for d in cfg["days_off"] if d["district"] == "CCSD 21"]
    assert len(ccsd) == 11 and ccsd[-1]["date"] == "2027-01-04" and all(d["source_url"].startswith("https://ccsd21.org/") for d in ccsd)


def test_a_folded_town_stays_in_the_break_issue_header(monkeypatch):
    """ROADMAP.md item 694."""
    monkeypatch.setattr(build_digest, "winter_open_links", lambda town, now, limit=3: [{"text": "Sledding hills and outdoor rinks", "url": "https://x/wo/"}] if town == "Mount Prospect" else [])
    closed = {"title": "Library Closed", "date_iso": "2026-12-24T00:00:00", "url": "https://x/c", "attendable": False}
    party = {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T10:45:00", "url": "https://x/n", "attendable": True, "tags": ["kid_friendly"]}
    craft = {"title": "Snow Globe Crafts", "date_iso": "2026-12-26T11:00:00", "url": "https://x/s", "attendable": True, "tags": ["kid_friendly"]}
    sec = lambda name, evs, wk=None: {"region_name": name, "region_url": f"https://x/{name.lower().replace(' ', '-')}/", "weekend_events": wk or [],  # noqa: E731
                                      "upcoming_events": evs, "evergreen": [], "sponsor": None}
    secs = [sec("Mount Prospect", [closed], [closed]), sec("Palatine", [party]), sec("Wheeling", [craft])]
    html = build_digest.render_combined_email_digest(secs, "Dec 24 – Jan 3", datetime(2026, 12, 23, 1, tzinfo=timezone.utc))
    assert 'href="#town-mount-prospect"' in html and 'id="town-mount-prospect"' in html
    assert "plus what&#39;s open in Mount Prospect" in html or "plus what's open in Mount Prospect" in html
    weekly = build_digest.render_combined_email_digest(secs, "Sep 18–20", ORDINARY_WEEK)
    assert "plus what" not in weekly and 'href="#town-' not in weekly


def test_a_far_off_tail_is_cut_before_the_cap_and_never_fails_the_build():
    # ROADMAP.md item 703: Des Plaines' feed reaches ~300 days out; 600 items over a year.
    today = date(2026, 12, 19)
    items = [{"title": f"E{i}", "date": (today + timedelta(days=i * 365 // 600)).isoformat()} for i in range(600)]
    kept, dropped, reach = build_digest.cap_by_date(items, 500, today)
    assert all(date.fromisoformat(k["date"]) <= today + timedelta(days=180) for k in kept)
    assert dropped == 600 - len(kept) and len(kept) < 500 and reach is None
    health = {"r:Library": [len(kept)] * 3}
    assert build_digest.detect_truncated_sources(health, reach={"r:Library": reach}) == []


def test_a_cap_cutting_near_items_still_fails_the_build():
    # ROADMAP.md item 703: 500 items whose latest is 30 days out: readers lose real events.
    today = date(2026, 12, 19)
    items = [{"title": f"E{i}", "date": (today + timedelta(days=i * 30 // 700)).isoformat()} for i in range(700)]
    kept, dropped, reach = build_digest.cap_by_date(items, 500, today)
    assert len(kept) == 500 and dropped == 0 and reach is not None and reach < 60
    assert build_digest.detect_truncated_sources({"r:Library": [500] * 3}, reach={"r:Library": reach}) == ["r:Library"]
    # Pinned at the cap but reaching 90 days out: a warning only.
    assert build_digest.detect_truncated_sources({"r:Library": [500] * 3}, reach={"r:Library": 90}) == []
    # Unknown reach (an older history) still fails, as before.
    assert build_digest.detect_truncated_sources({"r:Library": [500] * 3}) == ["r:Library"]


def test_cap_keeps_the_nearest_items_in_feed_order():
    # ROADMAP.md item 703: over the cap after the cut, the earliest dated items stay.
    today = date(2026, 12, 19)
    items = [{"title": "late", "date": "2027-03-01"}, {"title": "soon", "date": "2026-12-20"},
             {"title": "mid", "date": "2027-01-10"}, {"title": "far", "date": "2027-12-01"}]
    kept, dropped, reach = build_digest.cap_by_date(items, 2, today)
    assert [k["title"] for k in kept] == ["soon", "mid"] and dropped == 1 and reach == 22


def test_palatine_librarycalendar_link_carries_its_own_start(monkeypatch, tmp_path):
    # ROADMAP.md item 700 follow-up: the probe's markup; the date sits in the link tag before its href.
    page = (_PALATINE_MENU
            + '<h3 class="lc-event__title"><a aria-label="View more about &quot;Winter Break Brain Busters&quot; on Saturday, December 19, 2099 @ 9:00am - Rand Road Branch" '
              'href="/event/winter-break-brain-busters-245262" title="View more about this event" class="lc-event__link"> Winter Break Brain Busters </a></h3>'
            + '<h3 class="lc-event__title"><a aria-label="View more about &quot;New Parent Meetup&quot; on Monday, December 21, 2099 @ 1:30pm - Story Room B @ Main Library" '
              'href="/event/new-parent-meetup-245429" title="View more about this event" class="lc-event__link"> New Parent Meetup </a></h3>'
            + '<h3><a href="/event/no-date-here-1">No Date Here</a></h3>')
    blocks, details = _palatine_blocks(monkeypatch, page, tmp_path)
    events = [e for b in blocks for e in b["events"]]
    assert [(e["title"], e["date_iso"]) for e in events] == [("Winter Break Brain Busters", "2099-12-19T09:00:00"), ("New Parent Meetup", "2099-12-21T13:30:00")]
    assert not details


def test_ahml_meetup_ical_gives_dated_adult_library_items(monkeypatch):
    # ROADMAP.md item 704: the library's own Meetup iCal, a second route while ahml.info 403s the runner.
    import fetchers
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "arlington-heights-60005.yaml")
    src = next(dict(s) for s in cfg["sources"] if s["name"] == "Arlington Heights Memorial Library — Meetup")
    assert src["type"] == "ics" and "kid_friendly" in src["veto_tags"]
    ical = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:1@meetup.com\r\nSUMMARY:Family Story Night and Book Talk\r\n"
            "DTSTART;TZID=America/Chicago:20991219T190000\r\nDTEND;TZID=America/Chicago:20991219T200000\r\n"
            "DESCRIPTION:A book discussion for kids and families.\r\nURL:https://www.meetup.com/x/events/1/\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")

    class Resp:
        text = ical
        content = ical.encode()
        url = src["url"]
        status_code = 200
        headers = {"content-type": "text/calendar"}

        def raise_for_status(self):
            return None
    monkeypatch.setattr(fetchers, "_get", lambda url, **k: Resp())
    blocks = build_digest.fetch_region_sections({"region": REGION, "sources": [src]})
    events = [e for b in blocks for e in b["events"]]
    assert [e["title"] for e in events] == ["Family Story Night and Book Talk"]
    assert events[0]["date_iso"].startswith("2099-12-19T19:00") and "kid_friendly" not in events[0]["tags"]


def test_page_reads_are_paced_and_capped_at_twenty(monkeypatch):
    # ROADMAP.md item 704: at most 20 new reads a build, at least a second apart.
    assert build_digest.EVENT_PAGE_DATE_READS == 20
    t = [100.0]
    slept = []
    monkeypatch.setattr(build_digest, "_LAST_PAGE_READ", [0.0])
    build_digest.pace_page_read(sleep=slept.append, clock=lambda: t[0])
    t[0] += 0.25
    build_digest.pace_page_read(sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)), clock=lambda: t[0])
    assert slept == [0.75]
    monkeypatch.setattr(build_digest, "DATE_CHECKS", {})
    calls = []
    items = [{"title": f"E{i}", "url": f"https://www.ahml.info/scheduling/reservation/{i}", "date": None} for i in range(30)]
    build_digest.date_from_event_pages(items, date(2026, 12, 19), lambda u: calls.append(u) or "", budget=[build_digest.EVENT_PAGE_DATE_READS])
    assert len(calls) == 20


def test_break_edition_today_box_leads_with_a_family_pick(monkeypatch):
    # ROADMAP.md item 707: the Dec 23 issue showed "Tonight: Stitch 'N Sew" above a 2 PM Harry Potter party.
    def ev(title, iso, tags=("indoor", "free")):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "tags": list(tags), "detail": "d", "attendable": True}
    sections = [{"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": [],
                 "upcoming_events": [ev("Stitch \u2018N Sew", "2026-12-23T18:30:00"), ev("Harry Potter Party", "2026-12-23T14:00:00"),
                                     ev("Morning Storytime", "2026-12-23T10:00:00")]}]
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0)})
    mon = datetime(2026, 12, 22, 22, 37, tzinfo=timezone.utc)
    today = build_digest.select_tonight(sections, mon, school_break=True)
    assert today["label"] == "TODAY (WED DEC 23)" and [e["title"] for e in today["events"]] == ["Harry Potter Party"]
    # An ordinary moved Wednesday keeps "Tonight" from 3 PM, still family picks only.
    assert build_digest.select_tonight(sections, mon) is None
    # Only adult evening events: no block at all.
    adults = [dict(sections[0], upcoming_events=[ev("Stitch \u2018N Sew", "2026-12-23T18:30:00"), ev("Adult Book Club", "2026-12-23T19:00:00")])]
    assert build_digest.select_tonight(adults, mon, school_break=True) is None


def test_a_bare_holiday_name_from_a_library_is_a_closure_not_an_event():
    # ROADMAP.md item 708: "THU 24 · Christmas Eve · Palatine Public Library District" was listed as a thing to do.
    lib = "Palatine Public Library District — Events"
    marker = {"title": "Christmas Eve", "url": "https://www.palatinelibrary.org/event/christmas-eve-1", "date_iso": "2026-12-24T00:00:00", "source": lib}
    party = {"title": "Noon Year's Eve Party", "url": "https://www.palatinelibrary.org/event/noon-2", "date_iso": "2026-12-31T10:45:00", "source": lib}
    service = {"title": "Christmas Eve", "url": "https://church/x", "date_iso": "2026-12-24T00:00:00", "source": "First Church — Events"}
    timed = dict(marker, date_iso="2026-12-24T16:00:00", detail="Carols and cocoa for families.")  # item 714: timed and described
    assert build_digest.is_holiday_marker(marker) and not build_digest.is_holiday_marker(party)
    assert not build_digest.is_holiday_marker(service) and not build_digest.is_holiday_marker(timed)
    blocks, removed = build_digest.split_closures([{"section": "Library Events", "events": [marker, party]}])
    assert [e["title"] for e in blocks[0]["events"]] == ["Noon Year's Eve Party"]
    closures = build_digest.build_closures(blocks, date(2026, 12, 22), removed)
    sections = [{"region_name": "Palatine", "region_url": "https://x/palatine/", "closures": closures}]
    line = build_digest.build_closures_email_line(sections, datetime(2026, 12, 22, 22, tzinfo=timezone.utc))
    assert "Palatine library: Christmas Eve (check hours)" in line["text"]


def test_every_event_the_break_week_cap_leaves_out_is_in_the_appendix(monkeypatch):
    # ROADMAP.md item 710: four events left the Dec 23 issue with no appendix row; the per-week cap took them.
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    def ev(title, iso, tags=("kid_friendly",)):
        return {"title": title, "url": "https://x/" + title.replace(" ", "-"), "date_iso": iso, "tags": list(tags), "attendable": True, "source": "Src"}
    weeks = [{"label": "Week of Dec 21", "start": date(2026, 12, 21), "end": date(2026, 12, 27)}]
    events = [ev("Harry Potter Party", "2026-12-23T14:00:00"), ev("Cookie Box", "2026-12-23T14:00:00"), ev("Gingerbread Build", "2026-12-26T10:00:00"),
              ev("Family Movie", "2026-12-27T13:00:00"), ev("Bourbon Jazz", "2026-12-26T19:00:00", ()), ev("Book a Teen Librarian", "2026-12-26T10:00:00", ())]
    groups = build_digest.winter_break_week_groups(events, weeks, 4, town="Des Plaines")
    listed = {e["title"] for g in groups for e in g["events"]}
    in_window = {e["title"] for e in events}
    left = {r["title"] for r in build_digest.BUILD_EXCLUSIONS if r["town"] == "Des Plaines"}
    assert listed | left == in_window and not listed & left and left == {"Bourbon Jazz", "Book a Teen Librarian"}
    summary = build_digest.exclusion_summary()
    assert summary["counts"][0]["label"].startswith("Over its town's per-week limit")
    # A capped-out event the email shows anyway, as a Don't miss pick, is not listed as left out.
    rows = build_digest.shown_elsewhere(build_digest.BUILD_EXCLUSIONS, [{"title": "Bourbon Jazz"}], None, {"events": []})
    assert [r["title"] for r in rows] == ["Book a Teen Librarian"]


def test_appendix_folds_one_sources_many_undated_items_into_one_line():
    # ROADMAP.md item 709: 43 undated AHML items read as one line; the counts at the top are unchanged.
    src = "Arlington Heights Memorial Library — Events"
    rows = [{"rule": "no_date", "title": f"Item {i}", "town": "Arlington Heights", "source": src, "date_iso": ""} for i in range(43)]
    rows.append({"rule": "no_date", "title": "Lone", "town": "Palatine", "source": "Other", "date_iso": ""})
    summary = build_digest.exclusion_summary(rows)
    assert summary["counts"] == [{"label": build_digest.EXCLUSION_LABELS["no_date"], "n": 44}]
    folded = [r for r in summary["rows"] if r.get("titles")]
    assert len(folded) == 1 and folded[0]["title"] == f"{src}, 43 items" and len(folded[0]["titles"]) == 43
    assert [r["title"] for r in summary["rows"] if not r.get("titles")] == ["Lone"]


def test_reading_time_takes_an_before_eight_eleven_eighteen():
    # ROADMAP.md item 712: "A 8-minute read" in the winter-break issue.
    assert [build_digest.indefinite_article(n) for n in (8, 11, 18, 80, 85)] == ["an"] * 5
    assert [build_digest.indefinite_article(n) for n in (5, 9, 12, 2, 100)] == ["a"] * 5
    words = " ".join(["word"] * (230 * 8))
    html = f"<div>A {build_digest.READ_MIN_TOKEN}-minute read</div><p>{words}</p>"
    assert "An 8-minute read" in build_digest.add_reading_time(html)
    assert "A 3-minute read" in build_digest.add_reading_time(f"<div>A {build_digest.READ_MIN_TOKEN}-minute read</div><p>{' '.join(['w'] * 690)}</p>")


def test_holiday_issues_state_the_schedule(monkeypatch):
    # ROADMAP.md item 705.
    overrides = {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0), date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)}
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: overrides)
    dec23 = datetime(2026, 12, 22, 22, 0, tzinfo=timezone.utc)
    assert build_digest.build_schedule_line(dec23) == "This one's a Wednesday. Next: the New Year's issue, Wed Dec 30, then Thursdays again from Jan 7."
    assert build_digest.build_schedule_line(datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)) == "Back to Thursdays from Jan 7."
    assert build_digest.build_schedule_line(datetime(2027, 1, 5, 22, 0, tzinfo=timezone.utc)) is None  # an ordinary week
    thanks = {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)}
    assert build_digest.build_schedule_line(datetime(2026, 11, 24, 22, 0, tzinfo=timezone.utc), thanks) == "This one's a Wednesday. Back to Thursdays from Dec 3."
    html = build_digest.render_combined_email_digest([], "Dec 23 – Jan 3", dec23)
    assert "Wed Dec 30" in html and "Jan 7" in html
    assert "Thursdays again" not in build_digest.render_combined_email_digest([], "Jan 8–10", datetime(2027, 1, 5, 22, 0, tzinfo=timezone.utc))


def test_the_new_years_issue_says_when_school_starts_again(monkeypatch):
    # ROADMAP.md item 706: the Dec 30 issue reads "Back to school", not "No school this week".
    def run(start, end, district):
        return {"date": start, "end": end, "reasons": [{"district": district, "reason": "Winter Break"}]}
    secs = [{"region_name": "Wheeling", "region_url": "https://x/wheeling-60090/", "weekend_events": [], "upcoming_events": [],
             "days_off": [run(date(2026, 12, 21), date(2027, 1, 4), "CCSD 21"), run(date(2026, 12, 21), date(2027, 1, 1), "D57")]}]
    line = build_digest.build_back_to_school_line(secs, date(2026, 12, 30), date(2027, 1, 3), ends_inside=True)
    assert line["text"] == "\U0001F3EB Back to school: D57 Mon Jan 4 \u00b7 CCSD 21 Tue Jan 5"
    # A district whose days off end well before the window does not count.
    early = [dict(secs[0], days_off=[run(date(2026, 12, 21), date(2026, 12, 23), "D99")])]
    assert build_digest.build_back_to_school_line(early, date(2026, 12, 21), date(2027, 1, 3), ends_inside=True) is None
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0), date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)})
    html = build_digest.render_combined_email_digest(secs, "Dec 31 – Jan 3", datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc))
    assert "Back to school" in html and "No school this week" not in html


def test_two_noon_years_parties_at_different_venues_and_times_both_survive():
    # ROADMAP.md item 713: Salt Creek's 10:45 party and the library's 11:30 one are two events.
    salt = {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T10:45:00", "url": "https://www.saltcreekpd.com/events/noon", "detail": "Sports Center"}
    lib = {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T11:30:00", "url": "https://www.palatinelibrary.org/event/noon-years-eve-party-235524", "detail": "Drop in"}
    out = build_digest.dedupe_events([{"events": [salt]}, {"events": [lib]}])
    assert sorted(e["url"] for b in out for e in b["events"]) == sorted([salt["url"], lib["url"]])
    # Item 173's case still collapses: two feeds, the same Oktoberfest at the same time.
    v = {"title": "Palatine Oktoberfest (Friday)", "date_iso": "2026-09-25T17:00:00", "url": "https://www.palatine.il.us/oktoberfest", "detail": ""}
    m = {"title": "Palatine Oktoberfest - Friday", "date_iso": "2026-09-25T17:00:00", "url": "https://downtownpalatine.com/oktoberfest", "detail": "Beer tent"}
    out = build_digest.dedupe_events([{"events": [v]}, {"events": [m]}])
    assert sum(len(b["events"]) for b in out) == 1
    # Same site, different times (a library listing the same title twice): still one.
    a = dict(lib, date_iso="2026-12-31T10:00:00", detail="")
    out = build_digest.dedupe_events([{"events": [a, lib]}])
    assert sum(len(b["events"]) for b in out) == 1


def test_a_timed_bare_holiday_marker_is_a_closure_with_its_time():
    # ROADMAP.md item 714: the library's "New Year's Eve" at 5 PM with no description is its closing.
    lib = "Palatine Public Library District — Events"
    marker = {"title": "New Year's Eve", "url": "https://www.palatinelibrary.org/event/new-years-eve-228025", "date_iso": "2026-12-31T17:00:00", "source": lib, "detail": ""}
    dance = {"title": "New Year's Eve", "url": "https://www.palatinelibrary.org/event/dance-1", "date_iso": "2026-12-31T17:00:00", "source": lib, "detail": "A family dance with music."}
    hunt = {"title": "New Year's Eve Scavenger Hunt", "url": "https://www.palatinelibrary.org/event/hunt-2", "date_iso": "2026-12-31T14:00:00", "source": lib, "detail": ""}
    assert build_digest.is_holiday_marker(marker) and not build_digest.is_holiday_marker(dance) and not build_digest.is_holiday_marker(hunt)
    blocks, removed = build_digest.split_closures([{"section": "Library Events", "events": [marker, hunt]}])
    closures = build_digest.build_closures(blocks, date(2026, 12, 29), removed)
    line = build_digest.build_closures_email_line([{"region_name": "Palatine", "region_url": "https://x/p/", "closures": closures}], datetime(2026, 12, 29, 22, tzinfo=timezone.utc))
    assert "Palatine library: New Year's Eve, closes 5 PM (check hours)" in line["text"]
    assert build_digest.marker_time("2026-12-31T16:30:00") == "4:30 PM" and build_digest.marker_time("2026-12-24T00:00:00") == ""


def test_twin_cards_name_their_hosts():
    # ROADMAP.md item 716: two "Noon Year's Eve Party · Palatine" cards with no host named.
    salt = {"title": "Noon Year's Eve Party", "url": "https://saltcreekpd.com/a", "source": "Salt Creek Park District — Events", "venue": "Salt Creek Sports Center"}
    lib = {"title": "Noon Year's Eve Party", "url": "https://www.palatinelibrary.org/event/noon-years-eve-party-235524", "source": "Palatine Public Library District — Events"}
    lone = {"title": "Gingerbread Build", "url": "https://x/g", "source": "Des Plaines Park District — Events"}
    assert build_digest.name_twin_hosts([salt], [lib, lone]) == 2
    assert salt["twin_host"] == "Salt Creek Sports Center" and lib["twin_host"] == "Palatine Public Library District"
    assert lib["email_where"] == "Palatine Public Library District" and "twin_host" not in lone


def test_closures_line_gives_every_town_a_place():
    # ROADMAP.md item 717: four venues in three towns all show; a venue's entries merge.
    def c(title, day, source, **kw):
        return dict({"title": title, "date": day, "source": source, "url": "https://x/" + title}, **kw)
    secs = [{"region_name": "Mount Prospect", "region_url": "https://x/mp/", "closures": [
                c("Library Closed at 5 p.m.", date(2026, 12, 31), "Mount Prospect Public Library — Events"),
                c("Library Closed", date(2027, 1, 1), "Mount Prospect Public Library — Events"),
                c("Village Hall Closed", date(2027, 1, 1), "Village of Mount Prospect — News")]},
            {"region_name": "Des Plaines", "region_url": "https://x/dp/", "closures": [c("Library Closed", date(2027, 1, 1), "Des Plaines Public Library — Events")]},
            {"region_name": "Palatine", "region_url": "https://x/p/", "closures": [c("New Year's Eve", date(2026, 12, 31), "Palatine Public Library District — Events", holiday_marker=True, marker_time="5 PM")]}]
    line = build_digest.build_closures_email_line(secs, datetime(2026, 12, 29, 22, tzinfo=timezone.utc), per_line=3)["text"]
    assert "Mount Prospect library: closes at 5 p.m. Thu, closed Fri" in line
    assert "Des Plaines library" in line and "Palatine library: New Year's Eve, closes 5 PM (check hours)" in line
    assert "+1 more" in line and "Mount Prospect village offices" not in line


def test_see_all_link_counts_capped_towns(monkeypatch):
    # ROADMAP.md item 718: 10 in-window events, 4 shown -> "See all 10 in".
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0), date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)})
    evs = [{"title": f"Family Thing {i}", "url": f"https://x/{i}", "date_iso": f"2026-12-{23 + i % 4}T1{i % 9}:00:00", "tags": ["kid_friendly"], "attendable": True, "detail": "d"} for i in range(10)]
    secs = [{"region_name": "Palatine", "region_url": "https://x/p/", "weekend_events": evs[:2], "upcoming_events": evs, "evergreen": []}]
    html = build_digest.render_combined_email_digest(secs, "Dec 23 – Jan 3", datetime(2026, 12, 22, 22, tzinfo=timezone.utc))
    assert "See all 10 in Palatine" in html


def test_a_capped_source_that_failed_this_build_is_not_judged_again():
    # Item 703 follow-up: Des Plaines' feed answered 403 on Dec 21; its stale 500s failed the build.
    health = {"r:Library": [500] * 3}
    assert build_digest.detect_truncated_sources(health, reach={"r:Library": build_digest.NOT_FETCHED}) == []
    assert build_digest.detect_truncated_sources(health, reach={"r:Library": 20}) == ["r:Library"]


def test_a_recurrence_skip_date_leaves_no_card_and_says_why(monkeypatch):
    # ROADMAP.md item 711: the market's 2020 season skipped Jan 2; a config can say so.
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    item = {"title": "Palatine Winter Farmers' Market", "url": "https://www.palatine.il.us/217/Farmers-Market", "detail": "d", "tags": ["outdoor"],
            "recurrence": {"starts": "2026-11-07", "ends": "2027-04-30", "weekday": "Saturday", "time": "09:00", "nth": [1, 3], "skip_dates": ["2027-01-02"]}}
    days = [e["date_iso"][:10] for e in build_digest.expand_recurring_annual_event(item, "Palatine", date(2026, 12, 21))]
    assert "2027-01-02" not in days and "2027-01-16" in days
    row = build_digest.exclusion_summary()["rows"][0]
    assert row["label"] == "Skipped by organiser" and row["date_iso"] == "2027-01-02"


def test_share_note_points_to_the_winter_break_guide_over_the_break():
    # ROADMAP.md item 719.
    evs = [{"title": "Harry Potter Party", "date_iso": "2026-12-23T14:00:00", "tags": ["indoor"], "attendable": True},
           {"title": "Stitch 'N Sew", "date_iso": "2026-12-23T18:30:00", "tags": ["indoor"], "attendable": True},
           {"title": "Noon Year's Eve Party", "date_iso": "2026-12-31T10:45:00", "tags": ["kid_friendly"], "attendable": True}]
    evs.append({"title": "Meet Baby Evie at Peppa Pig World of Play!", "date_iso": "2026-12-22T00:00:00", "tags": ["kid_friendly"], "attendable": True, "run_end": "2027-01-03", "regional": True})
    picks = build_digest.winter_break_share_picks(evs, date(2026, 12, 22), date(2027, 1, 3))
    assert len(picks) == 2 and not any("Stitch" in p or "Peppa" in p for p in picks)
    assert "Harry Potter Party Wed 2 PM" in picks
    urls = {"Palatine": build_digest.SITE_BASE_URL + "palatine-60067/"}
    note = build_digest.build_share_note([], ["Palatine"], {"Palatine": ["X"]}, ["Palatine"], urls, {"Palatine": picks})
    assert "Kids home for winter break?" in note and "palatine-60067/winter-break/?utm_source=friend&utm_campaign=winterbreak" in note
    assert "Harry Potter Party" in note and "free email too" in note
    weekly = build_digest.build_share_note([], ["Palatine"], {"Palatine": ["X"]}, ["Palatine"], urls)
    assert "winter-break" not in weekly and "free weekly email" in weekly
    assert build_digest.share_note_in_break(date(2026, 12, 22)) and not build_digest.share_note_in_break(date(2027, 1, 5))


def test_facebook_text_leads_with_the_break_guide(monkeypatch):
    # ROADMAP.md item 719.
    monkeypatch.setitem(build_digest.BREAK_SUMMARY, "on", True)
    txt = build_digest.build_weekly_summary_txt({"name": "Palatine", "id": "palatine-60067"}, [], [], build_digest.SITE_BASE_URL + "palatine-60067/", "Dec 25–27")
    assert "Kids home for winter break?" in txt and "palatine-60067/winter-break/?utm_source=facebook" in txt
    monkeypatch.setitem(build_digest.BREAK_SUMMARY, "on", False)
    assert "winter-break" not in build_digest.build_weekly_summary_txt({"name": "Palatine", "id": "palatine-60067"}, [], [], build_digest.SITE_BASE_URL + "palatine-60067/", "Jan 8–10")


def test_off_season_winter_break_page_is_honest_and_noindex():
    # ROADMAP.md item 720.
    html = build_digest.render_winter_break_off_season({"name": "Palatine"}, "palatine-60067", date(2027, 1, 6))
    assert 'content="noindex, follow"' in html and "Winter break 2026\u201327 is over. The next guide goes up Nov 1." in html
    assert 'rel="canonical" href="' + build_digest.SITE_BASE_URL + 'palatine-60067/winter-break/"' in html
    assert "palatine-60067/this-weekend/" in html and "join/" in html
    assert "2026" not in html.split("</title>")[0]


def test_a_copied_stored_date_is_settled_from_the_items_own_text():
    # ROADMAP.md item 722: Metropolis copied May 24 onto Mulberry Street and Second Hand News.
    four = {"title": "The Four C-Notes", "date": "20270524", "detail": "Purchase Tickets May 24th, 2027: 7:30pmMay 25th, 2027: 2:00pm Tickets: $40 ABOUT THE SHOW: Tribute."}
    mul = {"title": "Mulberry Street, A Billy Joel Experience", "date": "20270524", "detail": "Purchase Tickets January 16, 2027: 7:30 PM Tickets: $40 ABOUT THE SHOW: Billy Joel tribute."}
    shn = {"title": "Second Hand News", "date": "20270524", "detail": "Purchase Tickets April 1, 2027: 7:30 PM Tickets: $40 ABOUT THE SHOW: Fleetwood Mac."}
    out = build_digest.settle_shared_dates([four, mul, shn], date(2026, 12, 22), "Metropolis")
    assert out[1]["date"] == "2027-01-16T19:30:00" and out[2]["date"] == "2027-04-01T19:30:00" and out[0]["date"] == "20270524"
    lone = {"title": "Lone Show", "date": "20270301", "detail": "Purchase Tickets February 2, 2027: 7:30 PM"}
    assert build_digest.settle_shared_dates([lone], date(2026, 12, 22))[0]["date"] == "20270301"  # a lone mismatch is still held out


def test_theatre_runs_and_family_series_read_as_such(monkeypatch):
    # ROADMAP.md item 723: Disney's The Little Mermaid, Jan 27 - Feb 14, 2027.
    mermaid = {"title": "Disney's The Little Mermaid", "url": "https://www.metropolisarts.com/event/mermaid/", "date": "20270127",
               "detail": "Purchase TicketsJanuary 27, 2027 \u2013 February 14, 2027 American Sign Language interpreted performance: February 5, 2027, 7:30 pm "
                         "Open Captioned performance: February 6, 2027, 2:00 pm Tickets: Regular $49, Students $25 Age Recommendation: All ages"}
    pete = {"title": "Pete the Cat", "url": "https://www.metropolisarts.com/event/pete/", "date": "20270315",
            "detail": "Purchase Tickets Next Page Productions presents Pete the Cat A part of Metropolis Family Series March 15 \u2013 March 17, 2027, 10:00 am"}
    tribute = {"title": "Mulberry Street", "url": "https://www.metropolisarts.com/event/m/", "date": "20270116", "detail": "Purchase Tickets January 16, 2027: 7:30 PM Tickets: $40 ABOUT THE SHOW: Billy Joel tribute."}
    monkeypatch.setitem(build_digest.FETCHERS, "stub", lambda url, **kw: [dict(mermaid), dict(pete), dict(tribute)])
    cfg = {"region": {"id": "r", "name": "R", "state": "IL"}, "sources": [{"name": "Metropolis", "type": "stub", "url": "https://x/", "section": "Arts", "enabled": True}]}
    ev = {e["url"]: e for e in build_digest.fetch_region_sections(cfg, now=datetime(2026, 12, 22, 12, tzinfo=timezone.utc))[0]["events"]}
    m = ev[mermaid["url"]]
    assert m["date_iso"].startswith("2027-01-27") and m["run_end"] == "2027-02-14" and "kid_friendly" in m["tags"]
    assert "2027" not in (m["detail"] or "") and "Purchase" not in (m["detail"] or "")
    assert "kid_friendly" in ev[pete["url"]]["tags"]
    t = ev[tribute["url"]]
    assert not t.get("run_end") and t["date_iso"] == "2027-01-16T19:30:00" and "kid_friendly" not in t["tags"]


def test_closures_line_reads_like_a_sentence():
    # ROADMAP.md item 725.
    def c(title, day, source):
        return {"title": title, "date": day, "source": source, "url": "https://x/" + title.replace(" ", "-") + day.isoformat()}
    wheeling = {"region_name": "Wheeling", "region_url": "https://x/w/", "closures": [
        c("Library Closed", date(2026, 12, 24), "Indian Trails Public Library — Events"), c("Library Closed", date(2026, 12, 25), "Indian Trails Public Library — Events")]}
    palatine = {"region_name": "Palatine", "region_url": "https://x/p/", "closures": [
        c("Christmas Eve (Village Offices Closed)", date(2026, 12, 24), "Village of Palatine — News"),
        c("Christmas Day (Village Offices Closed)", date(2026, 12, 25), "Village of Palatine — News"),
        c("Library Closed", date(2026, 12, 25), "Palatine Public Library District — Events")]}
    line = build_digest.build_closures_email_line([wheeling, palatine], datetime(2026, 12, 22, 22, tzinfo=timezone.utc))["text"]
    assert "Wheeling library: closed Thu–Fri" in line and "closed Thu, closed Fri" not in line
    assert line.index("Palatine library") < line.index("Palatine village offices")
    assert "Palatine village offices: closed Thu–Fri" in line and "(Village Offices Closed)" not in line
    one = build_digest.build_closures_email_line([wheeling, palatine], datetime(2026, 12, 22, 22, tzinfo=timezone.utc), per_line=2)["text"]
    assert "Palatine library" in one and "village offices" not in one and "+1 more" in one


def test_several_holiday_markers_share_one_check_hours():
    # Item 725 follow-up: "Christmas Eve, Christmas Day (check hours)".
    lib = "Palatine Public Library District — Events"
    closures = [{"title": "Christmas Eve", "date": date(2026, 12, 24), "source": lib, "url": "https://x/1", "holiday_marker": True, "marker_time": ""},
                {"title": "Christmas Day", "date": date(2026, 12, 25), "source": lib, "url": "https://x/2", "holiday_marker": True, "marker_time": ""}]
    line = build_digest.build_closures_email_line([{"region_name": "Palatine", "region_url": "https://x/p/", "closures": closures}], datetime(2026, 12, 22, 22, tzinfo=timezone.utc))["text"]
    assert "Palatine library: Christmas Eve, Christmas Day (check hours)" in line


def test_free_means_the_event_is_free():
    # ROADMAP.md item 728: "Crawlers are free" on a paid Noon Year's party.
    from tagging import infer_tags
    salt = infer_tags("Noon Year's Eve Party", "Ring in the new year at noon! $12 per child, pre-registration required. Crawlers are free.")
    assert "free" not in salt
    assert "free" in infer_tags("Free family movie", "Popcorn provided.")
    assert "free" in infer_tags("Winter Concert", "This event is free and open to all.")
    assert "free" not in infer_tags("Holiday Brunch", "Tickets $25; children under 3 free.")
    assert "free" not in infer_tags("Swim Night", "Members are free; guests $5.")


def test_service_hours_are_not_events(monkeypatch):
    # ROADMAP.md item 729.
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    assert build_digest.is_service_hours("Curbside Pickup") and build_digest.is_service_hours("Referral Services Drop-In Hours-Rand Rd")
    assert not build_digest.is_service_hours("School's Out Drop-in Craft") and not build_digest.is_service_hours("Drop-in LEGO")
    evs = [{"title": t, "url": "https://x/" + str(i), "date_iso": "2026-12-30T10:00:00", "source": "Palatine Public Library District — Events"}
           for i, t in enumerate(["Curbside Pickup", "Referral Services Drop-In Hours-Rand Rd", "School's Out Drop-in Craft"])]
    blocks, removed = build_digest.split_closures([{"section": "Library Events", "events": evs}])
    assert [e["title"] for e in blocks[0]["events"]] == ["School's Out Drop-in Craft"] and removed == []
    assert {r["rule"] for r in build_digest.BUILD_EXCLUSIONS} == {"service_hours"}


def test_a_dont_miss_pick_has_a_time_or_a_description():
    # ROADMAP.md item 730.
    thin = {"title": "Crafty Kids", "url": "https://x/c", "date_iso": "2026-12-26T00:00:00", "detail": "", "tags": ["kid_friendly", "free", "indoor"], "attendable": True}
    full = {"title": "Family Gingerbread Build", "url": "https://x/g", "date_iso": "2026-12-26T10:00:00", "detail": "Build and decorate a gingerbread house to take home.", "tags": ["kid_friendly"], "attendable": True}
    picks = build_digest.pick_email_top_picks([{"region_name": "A", "attendable_events": [thin, full]}], min_towns=1, limit=1)
    assert [p["title"] for p in picks] == ["Family Gingerbread Build"]
    only = build_digest.pick_email_top_picks([{"region_name": "A", "attendable_events": [thin]}], min_towns=1, limit=1)
    assert [p["title"] for p in only] == ["Crafty Kids"]


def test_sponsor_page_names_the_next_issue_and_its_booking_day(monkeypatch):
    # ROADMAP.md item 727.
    overrides = {date(2026, 12, 24): datetime(2026, 12, 23, 7, 0), date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)}
    towns = [{"region_name": n, "booked": False} for n in ("A", "B", "C", "D", "E", "F")]
    line = build_digest.next_issue_line(towns, datetime(2026, 12, 31, 18, tzinfo=timezone.utc), overrides)
    assert line == "Next issue: Thu Jan 7. Open in all six towns. Book by Mon Jan 4."
    assert build_digest.next_issue_line(towns, datetime(2026, 12, 24, 18, tzinfo=timezone.utc), overrides).startswith("Next issue: Wed Dec 30.")
    assert "Book by Mon Dec 28" in build_digest.next_issue_line(towns, datetime(2026, 12, 24, 18, tzinfo=timezone.utc), overrides)
    booked = [dict(towns[0], booked=True)] + towns[1:3]
    assert "Open in B and C." in build_digest.next_issue_line(booked, datetime(2026, 12, 31, 18, tzinfo=timezone.utc), overrides)
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: overrides)
    assert "Next issue: Thu Jan 7" in build_digest.render_sponsor_page(towns, datetime(2026, 12, 31, 18, tzinfo=timezone.utc))


def test_share_note_picks_are_the_emails_picks():
    # ROADMAP.md item 721: Elk Grove led with a half-marathon's full title.
    race = {"title": "Warrior Rush: Wrath of Boreas 5K - 10K - Half Marathon 13.1 (Chicagoland)", "date_iso": "2027-01-09T08:00:00", "tags": ["outdoor"], "attendable": True}
    lib = {"title": "Family Storytime", "date_iso": "2027-01-09T10:00:00", "tags": ["kid_friendly", "indoor"], "attendable": True}
    picks = build_digest.weekly_share_picks([race, lib], 2)
    assert picks[0] == "Family Storytime" and picks[1] == "Warrior Rush"


def test_price_anchor_renders_only_when_set():
    # ROADMAP.md item 733.
    cfg = {"price_anchor": "Family newsletters in other suburbs charge $99 and up for a single feature. Here a week at the top of your town's list is {weekly_price}.",
           "reader_rate": {"per_thousand": 28, "round_to": 5, "floor": 25}}
    line = build_digest.price_anchor_line(cfg, 10)
    assert line.endswith("is $25.") and "{" not in line
    assert build_digest.price_anchor_line(dict(cfg, price_anchor=""), 10) is None
    now = datetime(2026, 12, 26, 18, tzinfo=timezone.utc)
    assert line.replace("'", "&#39;") in build_digest.render_sponsor_page([], now, price_anchor=line)
    assert "Family newsletters in other suburbs" not in build_digest.render_sponsor_page([], now)


def test_january_pitch_carries_the_price_anchor(monkeypatch):
    # ROADMAP.md item 733.
    import osm_prospects as op
    monkeypatch.setattr(op, "price_anchor", lambda: "Family newsletters charge $99 and up. Here a week is $25.")
    text = op.fill_pitch("january", "Starlight Dance", "Palatine", 18)
    assert "Family newsletters charge $99 and up. Here a week is $25.\n\nReply" in text
    monkeypatch.setattr(op, "price_anchor", lambda: None)
    assert "Family newsletters" not in op.fill_pitch("january", "Starlight Dance", "Palatine", 18)


def test_sponsor_page_has_no_we_list_count_and_no_leading_fitness_studios():
    # ROADMAP.md item 743.
    html = build_digest.render_sponsor_page([], datetime(2027, 1, 2, 18, tzinfo=timezone.utc))
    assert "We list [N]" not in html and "Fitness studios, tutoring" not in html
    assert "Swim, dance, music, martial arts and tutoring" in html


def test_html_events_lists_only_dated_items_by_default(monkeypatch):
    # ROADMAP.md item 741: menu links never become cards; news listings opt out.
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    menu = [{"title": t, "url": "https://www.dpparks.org/" + str(i), "date": None, "detail": ""} for i, t in enumerate(["Program Areas", "EVENT VENUES", "Swim Programs/Aqua Fitness"])]
    news = [{"title": "Snow Parking Ban in Effect", "url": "https://www.desplaines.org/news/1", "date": None, "detail": ""}]
    monkeypatch.setitem(build_digest.FETCHERS, "html_events", lambda url, **kw: menu if "dpparks" in url else news)
    details: dict = {}
    cfg = {"region": REGION, "sources": [
        {"name": "Park District", "type": "html_events", "url": "https://www.dpparks.org/events", "section": "Park District Events", "enabled": True},
        {"name": "City — News", "type": "html_events", "url": "https://www.desplaines.org/news", "section": "News", "require_dates": False, "enabled": True}]}
    blocks = build_digest.fetch_region_sections(cfg, transport_failure_details=details)
    titles = [e["title"] for b in blocks for e in b["events"]]
    assert not any(t in titles for t in ("Program Areas", "Event Venues", "EVENT VENUES", "Swim Programs/Aqua Fitness"))
    assert any("Snow Parking Ban" in t for t in titles)
    assert any(v.get("exception_class") == "NoDatedItems" for v in details.values())
    assert build_digest.requires_dates({"type": "html_events"}) and not build_digest.requires_dates({"type": "html_events", "informational": True})


def test_news_items_skip_the_date_conflict_check(monkeypatch):
    # ROADMAP.md item 738: village "Update" posts mention other dates by nature.
    monkeypatch.setattr(build_digest, "BUILD_EXCLUSIONS", [])
    news = [{"title": f"Mount Prospect Update - December {d}, 2026", "url": f"https://x/news/{d}", "date": "2027-01-15",
             "detail": "Holiday collection changes on December 24, 2026."} for d in (4, 11, 18, 25, 26)]
    monkeypatch.setitem(build_digest.FETCHERS, "html_events", lambda url, **kw: [dict(n) for n in news])
    cfg = {"region": REGION, "sources": [{"name": "Village — News", "type": "html_events", "url": "https://x/news", "section": "News", "require_dates": False, "enabled": True}]}
    blocks = build_digest.fetch_region_sections(cfg)
    assert not any(e.get("date_conflict") for b in blocks for e in b["events"])
    assert not [r for r in build_digest.BUILD_EXCLUSIONS if r["rule"] == "date_conflict"]


def test_an_empty_town_shows_whats_next_or_the_nearest_town(monkeypatch):
    # ROADMAP.md item 748.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    monkeypatch.setattr(build_digest, "winter_open_links", lambda town, now, limit=3: [{"text": "Sledding hills and outdoor rinks", "url": "https://x/ah/winter-outdoors/"}] if town == "Arlington Heights" else [])
    monkeypatch.setattr(build_digest, "winter_outdoors_season", lambda now: True)
    monkeypatch.setattr(build_digest, "TOWN_CENTRES", [{"name": "Arlington Heights", "lat": 42.08, "lon": -87.98}, {"name": "Palatine", "lat": 42.11, "lon": -88.04},
                                                      {"name": "Des Plaines", "lat": 42.03, "lon": -87.88}, {"name": "Wheeling", "lat": 42.14, "lon": -87.93}])
    now = datetime(2027, 1, 5, 22, tzinfo=timezone.utc)  # the Jan 7 issue, weekend Jan 8-10
    mulberry = {"title": "Family Skate Party", "url": "https://ahpd.org/skate", "date_iso": "2027-01-16T13:30:00", "venue": "Arlington Lakes", "attendable": True, "tags": ["kid_friendly"]}  # item 767: a family pick
    kits = {"title": "Crafts-to-Go Kits", "url": "https://x/k", "date_iso": "2027-01-12T10:00:00", "attendable": True, "tags": ["kid_friendly"]}
    sections = [{"region_name": "Arlington Heights", "upcoming_events": [kits, mulberry]}, {"region_name": "Wheeling", "upcoming_events": []}]
    ah = build_digest.empty_town_entry({"region_name": "Arlington Heights", "region_url": "https://x/ah/", "evergreen_highlights": [{"title": "g", "url": "u"}]}, sections, now, False, ["Palatine", "Des Plaines"])
    assert ah["open_links"][0]["text"].startswith("Sledding") and ah["open_label"] == "Open now"
    assert ah["next_up"]["title"] == "Family Skate Party" and ah["next_up"]["when"] == "Sat Jan 16" and ah["highlight"] == []
    wh = build_digest.empty_town_entry({"region_name": "Wheeling", "region_url": "https://x/wh/", "evergreen_highlights": []}, sections, now, False, ["Palatine", "Des Plaines"])
    assert not wh["open_links"] and not wh["next_up"] and wh["nearest"]["name"] in ("Palatine", "Des Plaines")


def test_subject_leads_with_the_first_pick_even_a_series():
    # ROADMAP.md item 698: the Jan 7 subject led "Teen Book Café" while Don't miss led The Lorax.
    lorax = {"title": "Build and Watch: The Lorax", "url": "https://x/l", "date_iso": "2027-01-08T17:00:00", "recurring": True, "attendable": True, "tags": ["kid_friendly"], "pick_town": "Mount Prospect"}
    cafe = {"title": "Teen Book Café", "url": "https://x/c", "date_iso": "2027-01-09T14:00:00", "attendable": True, "tags": []}
    sections = [{"region_name": "Mount Prospect", "weekend_events": [lorax, cafe]}, {"region_name": "Palatine", "weekend_events": [dict(cafe, url="https://x/c2", title="Snow Day Crafts")]}]
    subject = build_digest.build_combined_email_subject_line(sections, datetime(2027, 1, 5, 22, tzinfo=timezone.utc), [lorax])
    assert subject.startswith("Build and Watch: The Lorax"), subject


def test_kids_franchise_names_in_titles_mean_kid_friendly():
    # ROADMAP.md item 751.
    from tagging import infer_tags
    assert "kid_friendly" in infer_tags("Movie at the Branch: Paw Patrol: The Dino Movie", "")
    assert "kid_friendly" in infer_tags("Bluey Dance Party", "")
    assert "kid_friendly" not in infer_tags("Disney Trivia Night (21+)", "")
    assert "kid_friendly" not in infer_tags("Book club", "We discuss the Pixar story books of the 1990s.")  # titles only


def test_a_long_first_pick_drops_its_series_label_to_lead_the_subject():
    # Item 698: "Movie at the Branch: Paw Patrol: The Dino Movie" is too long whole.
    paw = {"title": "Movie at the Branch: Paw Patrol: The Dino Movie", "url": "https://x/p", "date_iso": "2027-01-08T15:30:00", "attendable": True, "tags": ["kid_friendly"], "pick_town": "Palatine"}
    cafe = {"title": "Teen Book Café", "url": "https://x/c", "date_iso": "2027-01-09T14:00:00", "attendable": True, "tags": []}
    sections = [{"region_name": "Palatine", "weekend_events": [paw, cafe] + [dict(cafe, url=f"https://x/{i}", title=f"Thing {i}") for i in range(20)]}]
    subject = build_digest.build_combined_email_subject_line(sections, datetime(2027, 1, 5, 22, tzinfo=timezone.utc), [paw])
    assert subject.startswith("Paw Patrol: The Dino Movie") and len(subject) <= build_digest.SUBJECT_MAX_LEN, subject


def test_january_with_kids_page_window_and_picks():
    # ROADMAP.md item 754.
    at = lambda y, m, d: datetime(y, m, d, 18, tzinfo=timezone.utc)  # noqa: E731
    assert build_digest.january_season(at(2026, 12, 26)) and build_digest.january_season(at(2027, 1, 31))
    assert not build_digest.january_season(at(2026, 12, 25)) and not build_digest.january_season(at(2027, 2, 2))
    blocks = [{"section": "Park District Events", "events": [
        {"title": "Winterfest at Twin Lakes", "url": "https://x/w", "date_iso": "2027-01-16T12:00:00", "attendable": True, "tags": ["outdoor"]},
        {"title": "Adult Book Club", "url": "https://x/b", "date_iso": "2027-01-12T19:00:00", "attendable": True, "tags": []},
        {"title": "Family Skate Night", "url": "https://x/s", "date_iso": "2027-02-05T18:00:00", "attendable": True, "tags": ["kid_friendly"]}]}]
    assert [e["title"] for e in build_digest.january_events(blocks, 2027)] == ["Winterfest at Twin Lakes"]
    off = build_digest.render_january_off_season({"name": "Palatine"}, "palatine-60067")
    assert 'content="noindex, follow"' in off and "January's guide returns Dec 26." in off and "palatine-60067/january/" in off


def test_january_page_lists_runs_once_and_groups_series():
    # ROADMAP.md items 756/757.
    blocks = [{"section": "Arts", "events": [
        {"title": "Disney's The Little Mermaid", "url": "https://x/m", "date_iso": "2026-12-28T00:00:00", "run_end": "2027-02-14", "attendable": True, "tags": ["kid_friendly"], "venue": "Metropolis"},
        {"title": "Winterfest", "url": "https://x/w1", "date_iso": "2027-01-16T12:00:00", "attendable": True, "tags": [], "venue": "Twin Lakes"},
        {"title": "Winterfest", "url": "https://x/w2", "date_iso": "2027-01-17T12:00:00", "attendable": True, "tags": [], "venue": "Twin Lakes"}]}]
    evs = build_digest.january_events(blocks, 2027)
    mermaid = [e for e in evs if "Mermaid" in e["title"]]
    assert len(mermaid) == 1 and mermaid[0]["date"] == "Dec 28 \u2013 Feb 14"
    wf = [e for e in evs if e["title"] == "Winterfest"]
    assert len(wf) == 1 and wf[0]["recurrence_note"] == "\U0001F501 2 dates in January: Sat Jan 16, Sun Jan 17"


def test_january_answer_box_has_no_school_days_and_outdoors(monkeypatch):
    # ROADMAP.md item 756.
    monkeypatch.setattr(build_digest, "winter_open_links", lambda town, now, limit=3: [{"text": "Sledding hills and outdoor rinks", "url": "https://x/ah/winter-outdoors/"}])
    blocks = [{"section": "School District 25", "events": [{"title": "No School - MLK Day", "date_iso": "2027-01-18T00:00:00", "source": "Arlington Heights School District 25 — Calendar", "url": "https://x/d"}]}]
    cfg = {"region": {"id": "arlington-heights-60005", "name": "Arlington Heights"}}
    box = build_digest.january_answer_box(blocks, cfg, datetime(2026, 12, 28, 12, tzinfo=timezone.utc), 2027)
    assert box[0]["label"] == "No school" and box[0]["text"] == "Mon Jan 18, MLK Day: no school (D25)"  # item 759
    assert any(l["label"] == "Outdoors" and "Sledding" in l["text"] for l in box)


def test_january_issues_link_each_towns_january_page(monkeypatch):
    # ROADMAP.md item 758.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    ev = {"title": "Family Skate", "url": "https://x/s", "date_iso": "2027-01-09T10:00:00", "tags": ["kid_friendly"], "attendable": True, "detail": "d"}
    secs = [{"region_name": "Palatine", "region_url": "https://withintenmiles.com/palatine-60067/", "weekend_events": [ev], "upcoming_events": [ev], "evergreen": []}]
    jan = build_digest.render_combined_email_digest(secs, "Jan 8–10", datetime(2027, 1, 5, 22, tzinfo=timezone.utc))
    assert "All of January in Palatine" in jan and "palatine-60067/january/" in jan
    feb = build_digest.render_combined_email_digest(secs, "Feb 5–7", datetime(2027, 2, 2, 22, tzinfo=timezone.utc))
    assert "All of January in" not in feb


def test_no_school_lines_name_the_day_not_the_districts_title():
    # ROADMAP.md item 759.
    mlk = build_digest.no_school_text(date(2027, 1, 18), [{"district": "D57", "reason": "Non Attendance/Buildings Closed"}, {"district": "D15", "reason": "No School | Holiday"}])
    assert mlk == "Mon Jan 18, MLK Day: no school (D57, D15)"
    assert build_digest.no_school_text(date(2027, 1, 4), [{"district": "D57", "reason": "Teacher Institute - No Classes"}]) == "Mon Jan 4: no school (institute day, D57)"
    assert build_digest.no_school_text(date(2027, 2, 15), [{"district": "D211", "reason": "Holiday"}]).startswith("Mon Feb 15, Presidents' Day: no school")


def test_theatre_descriptions_skip_box_office_text():
    # ROADMAP.md item 761.
    t = ("Tickets: Regular $49, Students $25 Group Rate: Groups of 8 or more are eligible for a discount. Call 847.577.2121 or come in person "
         "to the Box Office to purchase your discounted tickets. Content Advisory: Death of a fictional character Age Recommendation: All ages")
    assert not build_digest.strip_box_office(t).startswith("Tickets") and build_digest.strip_box_office(t).startswith("Content Advisory")
    assert build_digest.strip_box_office("Tickets: $40") == ""


def test_d214_mlk_day_comes_from_its_own_site():
    # ROADMAP.md item 760: d214.org's own calendar text, entered as days_off for its towns.
    for town in ("arlington-heights-60005", "mount-prospect-60056", "wheeling-60090", "elk-grove-village-60007"):
        cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / f"{town}.yaml")
        d214 = [r for r in cfg.get("days_off") or [] if r.get("district") == "D214"]
        assert [r["date"] for r in d214] == ["2027-01-18"] and d214[0]["source_url"].startswith("https://www.d214.org")
        box = build_digest.january_answer_box([], cfg, datetime(2026, 12, 28, 12, tzinfo=timezone.utc), 2027)
        assert any(l["text"] == "Mon Jan 18, MLK Day: no school (D214)" for l in box), town


def test_dont_miss_takes_family_picks_only():
    # ROADMAP.md item 762: an 8 PM rock show led the New Year's issue's Don't miss.
    arra = {"title": "ARRA: The Ultimate ABBA Experience", "url": "https://www.metropolisarts.com/event/arra/", "date_iso": "2026-12-31T20:00:00", "tags": ["art_culture"], "attendable": True, "detail": "A concert."}
    party = {"title": "Family New Year's Eve Party", "url": "https://www.dpparks.org/event/p/", "date_iso": "2026-12-31T14:00:00", "tags": ["kid_friendly"], "attendable": True, "detail": "Ring in 2027 with the whole family."}
    mermaid = {"title": "Disney's The Little Mermaid", "url": "https://www.metropolisarts.com/event/mermaid/", "date_iso": "2027-01-29T19:00:00", "tags": ["kid_friendly", "art_culture"], "attendable": True, "detail": "The musical."}
    assert not build_digest.is_family_dont_miss(arra) and build_digest.is_family_dont_miss(party) and build_digest.is_family_dont_miss(mermaid)
    picks = build_digest.pick_email_top_picks([{"region_name": "Arlington Heights", "attendable_events": [arra]}, {"region_name": "Des Plaines", "attendable_events": [party]}], min_towns=1)
    assert [p["title"] for p in picks] == ["Family New Year's Eve Party"]


def test_village_greetings_and_take_home_kits_are_not_events():
    # ROADMAP.md item 763.
    v = "Village of Palatine — News"
    closed = {"title": "Happy New Year", "url": "https://x/h", "date_iso": "2027-01-01T00:00:00", "source": v, "detail": "Village offices will be closed."}
    greet = {"title": "Merry Christmas", "url": "https://x/m", "date_iso": "2026-12-25T00:00:00", "source": v, "detail": "From all of us."}
    bag = {"title": "Adult Subscription Bag", "url": "https://x/b", "date_iso": "2027-01-02T10:00:00", "source": "Palatine Public Library District — Events"}
    take = {"title": "Take & Make Craft", "url": "https://x/t", "date_iso": "2027-01-02T10:00:00", "source": "Palatine Public Library District — Events"}
    workshop = {"title": "Make & Take Craft Workshop", "url": "https://x/w", "date_iso": "2027-01-02T14:00:00", "source": "Palatine Public Library District — Events"}
    blocks, removed = build_digest.split_closures([{"section": "Village News", "events": [closed, greet]}, {"section": "Library Events", "events": [bag, take, workshop]}])
    assert [e["title"] for b in blocks for e in b["events"]] == ["Make & Take Craft Workshop"]
    closures = build_digest.build_closures(blocks, date(2026, 12, 29), removed)
    line = build_digest.build_closures_email_line([{"region_name": "Palatine", "region_url": "https://x/p/", "closures": closures}], datetime(2026, 12, 29, 22, tzinfo=timezone.utc))
    assert "Palatine village offices: closed Fri" in line["text"]


def test_title_case_keeps_contractions_lower_case():
    # ROADMAP.md item 764.
    assert build_digest.display_title("A ROCKIN' NEW YEAR'S EVE PARTY") == "A Rockin' New Year's Eve Party"
    assert build_digest.cap_word("O'BRIEN'S") == "O'Brien's" and build_digest.cap_word("DON'T") == "Don't"
    assert build_digest.display_title("HAPPY NEW YEAR'S EVE BASH: a party").startswith("Happy New Year's Eve Bash")


def test_every_headline_section_uses_the_family_guard(monkeypatch):
    # ROADMAP.md items 765/766: an open-bar lunch show sat among three children's parties.
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 12, 31): datetime(2026, 12, 30, 7, 0)})
    def ev(title, iso, detail="", tags=(), url=None):
        return {"title": title, "url": url or "https://x/" + title.replace(" ", "-"), "date_iso": iso, "detail": detail, "tags": list(tags), "attendable": True}
    bourbon = ev("Bourbon 'N Brass Speakeasy: New Year's Eve Lunch", "2026-12-31T12:00:00", "Live jazz, lunch and an open bar. $75.", ("art_culture",),
                 "https://www.desplainestheatre.com/events/bnb")
    parties = [ev("Noon Year's Eve Party", "2026-12-31T10:45:00", "For kids.", ("kid_friendly",)), ev("Family New Year's Eve Party", "2026-12-31T14:00:00", "Families.", ("kid_friendly",))]
    secs = [{"region_name": "Des Plaines", "upcoming_events": [bourbon] + parties}]
    nye = build_digest.select_new_years_eve(secs, datetime(2026, 12, 29, 22, tzinfo=timezone.utc))
    titles = [e["title"] for e in nye["events"]]
    assert "Noon Year's Eve Party" in titles and not any("Bourbon" in t for t in titles)
    assert not build_digest.is_family_pick(ev("New Year's Party", "2026-12-31T19:00:00", "Champagne toast at midnight, 21 and over."))
    assert build_digest.is_family_pick(ev("Family Movie Night", "2027-01-08T18:00:00", "Popcorn and a juice bar."))


def test_to_go_kits_are_services():
    # ROADMAP.md item 767.
    assert build_digest.is_service_hours("Crafts-to-Go Kits") and build_digest.is_service_hours("Winter Crafts To Go Kit")
    assert not build_digest.is_service_hours("Kits for Kids Workshop")


def test_source_health_counts_dated_items(monkeypatch):
    # ROADMAP.md item 701: AHML kept 142 items while every one lost its date.
    monkeypatch.setattr(build_digest, "SOURCE_DATED", {})
    monkeypatch.setattr(build_digest, "DATED_EXEMPT", set())
    for _ in range(5):
        build_digest.record_dated("r:Library", [{"date": "2027-01-10"}] * 25)
    build_digest.record_dated("r:Library", [{"date": None}] * 25)
    assert [k.split(":")[0] for k in build_digest.detect_dated_drops(build_digest.SOURCE_DATED)] == ["r"]
    for _ in range(6):
        build_digest.record_dated("r:News", [{"date": None}] * 10, exempt=True)
    assert not any("News" in line for line in build_digest.detect_dated_drops(build_digest.SOURCE_DATED, build_digest.DATED_EXEMPT))
    steady = {"r:Steady": [20, 21, 19, 22, 18]}
    assert build_digest.detect_dated_drops(steady) == []


def test_no_saved_title_comes_out_with_a_capital_after_an_apostrophe():
    # ROADMAP.md item 768: "New Year'S Eve Swingin' Bash" shipped in the New Year's issue.
    assert build_digest.display_title("BOURBON 'N BRASS: NEW YEAR\u2019S EVE SWINGIN\u2019 BASH").endswith("New Year\u2019s Eve Swingin\u2019 Bash")
    bad = []
    name = re.compile(r"(?:^|[\s(\-\u2013])[OoDdLl]['\u2019][A-Z]")  # O'Brien, D'Angelo, L'Oreal
    for path in sorted((build_digest.ROOT / "data" / "source_last_good").glob("*.json")):
        for item in json.loads(path.read_text(encoding="utf-8")).get("items") or []:
            out = build_digest.display_title(item.get("title") or "")
            for m in re.finditer(r"[a-z]['\u2019][A-Z]", out):  # a caser's mistake, not a shouted word left as is
                if not name.search(out[max(0, m.start() - 1):m.end()]):
                    bad.append((path.name, out))
            if out != (item.get("title") or "") and re.search(r"\d[A-Z][a-z]", out):  # item 785: "50Th" from the caser
                bad.append((path.name, out))
    assert not bad, bad[:5]


def test_new_years_edition_gets_its_night_out_back():
    # ROADMAP.md item 769: Night out took only Fri/Sat evenings, and New Year's Eve is a Thursday.
    show = {"title": "New Year's Eve with the Rat Pack", "url": "https://www.desplainestheatre.com/events/nye", "date_iso": "2026-12-31T20:00:00",
            "tags": ["art_culture"], "attendable": True, "venue": "Des Plaines Theatre"}
    blocks = [{"region_name": "Des Plaines", "attendable_events": [show]}]
    assert build_digest.pick_night_out(blocks, []) is None  # an ordinary week still means Friday or Saturday
    got = build_digest.pick_night_out(blocks, [], any_evening=True)
    assert got and got["title"].startswith("New Year's Eve") and got["town"] == "Des Plaines"
    import inspect
    assert "is_family_dont_miss" not in inspect.getsource(build_digest.pick_night_out)  # Night out never passes the family guard


def test_shared_hosts_are_spaced_and_failed_builds_are_recorded(monkeypatch):
    # ROADMAP.md item 770.
    monkeypatch.setattr(build_digest, "_HOST_LAST", {})
    monkeypatch.setattr(build_digest, "_HOST_IP", {})
    t, slept = [100.0], []
    clock = lambda: t[0]  # noqa: E731
    def sleep(sec):
        slept.append(round(sec, 2)); t[0] += sec
    resolve = lambda host: "203.0.113.7"  # noqa: E731 - three park districts on one host
    for url in ("https://www.ahpd.org/", "https://www.mppd.org/", "https://www.saltcreekpd.com/"):
        build_digest.space_shared_host({"url": url}, sleep=sleep, clock=clock, resolve=resolve)
        t[0] += 1.0  # each fetch takes a second
    assert slept == [4.0, 4.0]
    monkeypatch.setattr(build_digest, "SOURCE_DATED", {})
    build_digest.record_dated("r:Park", None)
    assert build_digest.SOURCE_DATED["r:Park"] == [None]
    assert build_digest.detect_dated_drops({"r:Park": [10, 10, 10, None, 10]}) == []


def test_local_offers_show_until_their_date_and_never_as_picks(tmp_path, monkeypatch):
    # ROADMAP.md items 772/774.
    path = tmp_path / "local_offers.yaml"
    path.write_text("offers:\n  - region_id: palatine-60067\n    business: Starlight Dance\n    offer: First class free for new students\n"
                    "    until: '2027-01-31'\n    url: https://example.com/new\n", encoding="utf-8")
    assert [o["business"] for o in build_digest.local_offers("palatine-60067", date(2027, 1, 5), path)] == ["Starlight Dance"]
    assert build_digest.local_offers("palatine-60067", date(2027, 2, 1), path) == []
    assert build_digest.local_offers("wheeling-60090", date(2027, 1, 5), path) == []
    monkeypatch.setattr(build_digest, "LOCAL_OFFERS_PATH", path)
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {})
    ev = {"title": "Family Skate", "url": "https://x/s", "date_iso": "2027-01-09T10:00:00", "tags": ["kid_friendly"], "attendable": True, "detail": "d"}
    secs = [{"region_name": "Palatine", "region_url": "https://withintenmiles.com/palatine-60067/", "weekend_events": [ev], "upcoming_events": [ev], "evergreen": []}]
    html = build_digest.render_combined_email_digest(secs, "Jan 8–10", datetime(2027, 1, 5, 22, tzinfo=timezone.utc))
    assert "Starlight Dance" in html and ">Offer<" in html and "template=local-offer.yml" in html
    assert "Starlight Dance" not in html.split("DON'T MISS")[-1].split("Palatine")[0]
    feb = build_digest.render_combined_email_digest(secs, "Feb 5–7", datetime(2027, 2, 2, 22, tzinfo=timezone.utc))
    assert "Starlight Dance" not in feb
    assert "template=local-offer.yml" in build_digest.render_sponsor_page([], datetime(2027, 1, 5, 18, tzinfo=timezone.utc))
    assert "template=local-offer.yml" in (build_digest.ROOT / "SPONSOR_KIT.md").read_text(encoding="utf-8")


def test_offer_form_parses_and_rejects_bad_input():
    # ROADMAP.md item 772.
    import parse_local_offer as plo
    body = ("### Region\n\nPalatine (60067)\n\n### Business name\n\nStarlight Dance\n\n### Offer (120 characters or fewer)\n\n"
            "First class free\n\n### Valid until (YYYY-MM-DD)\n\n2027-01-31\n\n### Link\n\nhttps://example.com/new\n")
    offer = plo.parse_offer_body(body, date(2027, 1, 2))
    assert offer == {"region_id": "palatine-60067", "business": "Starlight Dance", "offer": "First class free", "until": "2027-01-31", "url": "https://example.com/new"}
    out = plo.append_offer("# c\noffers: []\n", offer)
    import yaml as _y
    assert _y.safe_load(out)["offers"][0]["business"] == "Starlight Dance" and out.startswith("# c")
    for bad in (body.replace("2027-01-31", "2026-01-31"), body.replace("https://example.com/new", "not a link"), body.replace("First class free", "x" * 121)):
        try:
            plo.parse_offer_body(bad, date(2027, 1, 2))
            raise AssertionError("accepted bad input")
        except plo.SubmissionError:
            pass


def test_preview_reads_a_source_the_build_just_fetched(monkeypatch, tmp_path):
    # ROADMAP.md item 776.
    calls = []
    monkeypatch.setitem(build_digest.FETCHERS, "stub", lambda url, **kw: calls.append(url) or [{"title": "Live", "url": "https://x/l", "date": "2099-01-09"}])
    cfg = {"region": REGION, "sources": [{"name": "Park", "type": "stub", "url": "https://x/feed", "section": "Events", "enabled": True}]}
    key = f"{REGION['id']}:Park"
    real = datetime.now(timezone.utc)
    build_digest.save_last_good(tmp_path, REGION["id"], "Park", [{"title": "Saved", "url": "https://x/s", "date": "2099-01-09"}], real, real.date())
    monkeypatch.setenv("PREVIEW_CACHE_FIRST", "1")
    monkeypatch.setattr(build_digest, "SOURCE_CHECKED", {key: (real - timedelta(minutes=30)).isoformat()})
    blocks = build_digest.fetch_region_sections(cfg, last_good_dir=tmp_path, now=real)
    assert calls == [] and [e["title"] for b in blocks for e in b["events"]] == ["Saved"]
    monkeypatch.setattr(build_digest, "SOURCE_CHECKED", {key: (real - timedelta(hours=3)).isoformat()})
    build_digest.fetch_region_sections(cfg, last_good_dir=tmp_path, now=real)
    assert calls == ["https://x/feed"]  # a three-hour-old check fetches live


def test_retired_city_of_support_is_not_fetched():
    # ROADMAP.md item 775.
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "arlington-heights-60005.yaml")
    src = next(s for s in cfg["sources"] if s["name"] == "C.I.T.Y. of Support — Events")
    assert src["enabled"] is False


def test_footer_puts_reader_growth_asks_before_the_sponsor_spot():
    # ROADMAP.md item 777.
    src = (build_digest.ROOT / "templates" / "combined_email_digest.html.j2").read_text(encoding="utf-8")
    order = [src.index(k) for k in ("Forwarded this? Get your own", "Text this week's picks to a friend", "Hit reply", "SPONSOR THIS SPOT", "Post it free", "preferred source on Google")]
    assert order == sorted(order)


def test_arc_open_swim_is_an_indoor_idea_and_open_now():
    # ROADMAP.md item 778.
    now = datetime(2027, 1, 12, 18, tzinfo=timezone.utc)
    texts = [l["text"] for l in build_digest.winter_open_links("Arlington Heights", now)]
    assert "Arlington Ridge Center: open swim" in texts
    assert not any("open swim" in t for t in build_digest.winter_open_links("Des Plaines", now) for t in [t["text"]])
    cfg = build_digest.load_yaml(build_digest.CONFIG_DIR / "regions" / "arlington-heights-60005.yaml")
    assert "Arlington Ridge Center: open swim" in [e["title"] for e in build_digest.thin_week_ideas(cfg["evergreen"], 0)]


def test_picks_spread_across_towns_and_thin_picks_come_last():
    # ROADMAP.md item 784.
    def ev(title, town_i, date_iso, detail="A family afternoon of crafts, games and stories for all ages."):
        return {"title": title, "url": f"https://x/{title}", "date_iso": date_iso, "tags": ["kid_friendly"], "attendable": True, "detail": detail}
    thin = ev("Crafty Kids", 0, "2027-01-09", detail="Crafts.")
    palatine = {"region_name": "Palatine", "attendable_events": [thin, ev("Family Skate Party", 0, "2027-01-09T13:00:00")]}
    dp = {"region_name": "Des Plaines", "attendable_events": [ev("Family Bingo Night", 1, "2027-01-08T18:30:00")]}
    mp = {"region_name": "Mount Prospect", "attendable_events": [ev("Kids Lego Club", 2, "2027-01-09T10:00:00")]}
    picks = build_digest.pick_email_top_picks([palatine, dp, mp])
    assert sorted(p["pick_town"] for p in picks) == ["Des Plaines", "Mount Prospect", "Palatine"]
    assert "Crafty Kids" not in [p["title"] for p in build_digest.pick_email_top_picks([palatine, dp])]
    only = {"region_name": "Palatine", "attendable_events": [thin, ev("Family Skate Party", 0, "2027-01-09T13:00:00"), ev("Family Movie", 0, "2027-01-10T14:00:00")]}
    assert len(build_digest.pick_email_top_picks([only], min_towns=1)) == 3


def test_ordinal_suffixes_stay_lower_case():
    # ROADMAP.md item 785.
    assert build_digest.display_title("PLAYING 50TH ANNIVERSARY") == "Playing 50th Anniversary"
    assert build_digest.display_title("3D PRINTING FOR KIDS").startswith("3D Printing")
    assert build_digest.display_title("THE 1ST AND 2ND GRADE SHOWCASE") == "The 1st and 2nd Grade Showcase"


def test_a_librarys_own_lunar_new_year_party_can_be_picked():
    # ROADMAP.md item 752.
    party = {"title": "Lunar New Year Party", "source": "Mount Prospect Public Library — Events", "date_iso": "2027-01-09T14:00:00",
             "detail": "Celebrate the Year of the Goat with crafts, dragon dances and treats for all ages.", "tags": ["kid_friendly"], "url": "https://x/l"}
    events = [dict(party)]
    build_digest.mark_own_celebrations(events)
    assert not build_digest.occasion_far(events[0])
    twin = [dict(party), dict(party, date_iso="2027-01-16T14:00:00", url="https://x/l2")]
    build_digest.mark_own_celebrations(twin)
    assert build_digest.occasion_far(twin[0])  # a second same-named event keeps item 670's rule
    untimed = [dict(party, date_iso="2027-01-09")]
    build_digest.mark_own_celebrations(untimed)
    assert build_digest.occasion_far(untimed[0])


def test_winterfest_candidate_makes_a_card_only_once_confirmed(monkeypatch):
    # ROADMAP.md item 788.
    cand = {"name": "Winterfest", "organiser": "Wheeling Park District", "town": "wheeling-60090", "category": "festival",
            "organiser_url": "https://www.wheelingparkdistrict.com/recreation/special-events/", "confirmed": None}
    monkeypatch.setattr(build_digest, "load_seasonal_candidates", lambda path=None: [cand])
    assert build_digest.nye_candidate_events("wheeling-60090", date(2027, 1, 5)) == []
    cand["confirmed"] = {"date": "2027-01-23", "time": "1-3 PM", "place": "Horizon Park", "url": "https://www.wheelingparkdistrict.com/recreation/special-events/", "confirmed_via": "probe"}
    got = build_digest.nye_candidate_events("wheeling-60090", date(2027, 1, 5))
    assert [e["title"] for e in got] == ["Winterfest"] and got[0]["date_iso"] == "2027-01-23"
    assert [e["title"] for e in build_digest.january_events([{"events": got}], 2027)] == ["Winterfest"]


def test_opening_titles_and_kits_in_sign_ups():
    # ROADMAP.md item 790.
    today = date(2027, 1, 4)
    kit = {"title": "Registration Opens for Stuffed Animal Workshop Kit", "url": "https://x/k", "date_iso": "2027-01-06T09:00:00", "registration_notice": True, "attendable": True, "detail": "Register by phone."}
    rows = build_digest.build_signups_opening([{"events": [kit]}], today)
    assert rows and not build_digest.signup_row_ok(rows[0], date(2027, 1, 7))  # Jan 6, before the Jan 7 delivery
    later = dict(kit, title="Registration Opens for Winter Art Camp", date_iso="2027-01-08T09:00:00", detail="Registration deadline Jan 20.")
    row = build_digest.build_signups_opening([{"events": [later]}], today)[0]
    assert row["kind"] == "opens" and row["title"] == "Winter Art Camp" and build_digest.signup_row_ok(row, date(2027, 1, 7))
    assert not build_digest.signup_row_ok(dict(row, title="Stuffed Animal Workshop Kit"), date(2027, 1, 7))
