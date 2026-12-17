from datetime import date, datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_digest  # noqa: E402
import build_preview  # noqa: E402


def test_as_of_clock_is_the_evening_before_and_drives_the_delivery(monkeypatch):
    # ROADMAP.md item 553.
    now = build_digest.as_of_clock("2026-11-25")
    assert now == datetime(2026, 11, 25, 2, 0, tzinfo=timezone.utc)  # Tue Nov 24, 8 PM Central
    monkeypatch.setattr(build_digest, "load_delivery_overrides", lambda: {date(2026, 11, 26): datetime(2026, 11, 25, 7, 0)})
    assert build_digest.email_delivery_time(now) == datetime(2026, 11, 25, 7, 0)
    assert build_digest.giving_tuesday_email_line(now) is not None
    assert build_digest.as_of_clock("2026-12-23").astimezone(build_digest.LOCAL_TZ).date() == date(2026, 12, 22)


def test_next_special_delivery_reads_the_overrides():
    overrides = {"2026-11-26": "2026-11-25T07:00", "2026-12-24": "2026-12-23T07:00", "2026-12-31": "2026-12-30T07:00"}
    assert build_preview.next_special_delivery(date(2026, 11, 23), overrides) == date(2026, 11, 25)
    assert build_preview.next_special_delivery(date(2026, 11, 26), overrides) is None  # Dec 23 is 27 days out
    assert build_preview.next_special_delivery(date(2026, 12, 14), overrides) == date(2026, 12, 23)
    assert build_preview.next_special_delivery(date(2026, 12, 24), overrides) == date(2026, 12, 30)


def test_previews_are_noindex_and_only_email_files_are_copied(tmp_path):
    assert build_preview.add_noindex("<html><head><title>x</title>").startswith("<html><head>" + build_preview.NOINDEX)
    once = build_preview.add_noindex("<head></head>")
    assert build_preview.add_noindex(once) == once
    docs = tmp_path / "docs"
    (docs / "email-preview").mkdir(parents=True)
    (docs / "combined-email-preview.html").write_text("a")
    (docs / "email-preview" / "palatine-60067.html").write_text("b")
    (docs / "index.html").write_text("live page")
    names = [n for _, n in build_preview.preview_files(docs)]
    assert names == ["combined-email-preview.html", "email-preview/palatine-60067.html"]


def test_all_specials_skips_past_overrides():
    # ROADMAP.md item 562.
    overrides = {"2026-11-26": "2026-11-25T07:00", "2026-12-24": "2026-12-23T07:00", "2026-12-31": "2026-12-30T07:00"}
    assert build_preview.future_specials(date(2026, 11, 26), overrides) == [date(2026, 12, 23), date(2026, 12, 30)]
    assert build_preview.future_specials(date(2027, 1, 1), overrides) == []


def test_preview_header_names_build_and_delivery_dates():
    html = build_preview.add_preview_header("<html><body><p>x</p></body></html>", date(2026, 11, 25), date(2026, 12, 23))
    assert "Preview built Nov 25; data may change before Wed Dec 23." in html
    assert 'name="preview-built" content="2026-11-25"' in html and html.index("<body>") < html.index("Preview built")


def test_previews_index_lists_each_folder_newest_delivery_first(tmp_path):
    # ROADMAP.md item 564.
    for day, built in (("2026-12-23", "2026-11-25"), ("2026-12-30", "2026-11-25")):
        d = tmp_path / day / "email-preview"
        d.mkdir(parents=True)
        (tmp_path / day / "combined-email-preview.html").write_text(build_preview.add_preview_header("<body></body>", date.fromisoformat(built), date.fromisoformat(day)))
        (d / "palatine-60067.html").write_text("x")
    out = build_preview.write_index(tmp_path).read_text()
    assert out.index("Wed Dec 30, 2026") < out.index("Wed Dec 23, 2026")
    assert build_preview.NOINDEX in out and "built 2026-11-25" in out and "2026-12-23/email-preview/palatine-60067.html" in out


def test_preview_freshness_flags_missing_and_old_previews(tmp_path):
    # ROADMAP.md item 569.
    import check_preview_freshness as c
    overrides = {"2026-12-24": "2026-12-23T07:00", "2026-12-31": "2026-12-30T07:00", "2026-11-26": "2026-11-25T07:00"}
    (tmp_path / "2026-12-23").mkdir()
    (tmp_path / "2026-12-23" / "combined-email-preview.html").write_text(build_preview.add_preview_header("<body></body>", date(2026, 11, 26), date(2026, 12, 23)))
    problems = c.stale_previews(date(2026, 11, 27), overrides, tmp_path)
    assert problems == ["2026-12-30: no preview"]  # Dec 23's is from yesterday: fine; Nov 25 is past
    assert c.stale_previews(date(2026, 11, 29), {"2026-12-24": "2026-12-23T07:00"}, tmp_path)[0].startswith("2026-12-23: preview built 2026-11-26")


def test_next_regular_issue_is_previewed_alongside_the_specials(tmp_path):
    # ROADMAP.md item 590: on Sun Nov 29, previews for Dec 3, Dec 23 and Dec 30.
    overrides = {"2026-11-26": "2026-11-25T07:00", "2026-12-24": "2026-12-23T07:00", "2026-12-31": "2026-12-30T07:00"}
    assert build_preview.next_regular_delivery(date(2026, 11, 29), overrides) == date(2026, 12, 3)
    assert build_preview.next_regular_delivery(date(2026, 12, 3), overrides) == date(2026, 12, 3)
    assert build_preview.next_regular_delivery(date(2026, 12, 18), overrides) == date(2027, 1, 7)  # Dec 24 and 31 are moved
    assert build_preview.upcoming_deliveries(date(2026, 11, 29), overrides) == [date(2026, 12, 3), date(2026, 12, 23), date(2026, 12, 30)]
    for day in ("2026-11-25", "2026-12-03"):
        (tmp_path / day).mkdir()
    (tmp_path / "index.html").write_text("x")
    assert build_preview.prune_past(date(2026, 11, 29), tmp_path) == ["2026-11-25"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2026-12-03", "index.html"]


def test_freshness_check_covers_the_next_regular_issue(tmp_path):
    import check_preview_freshness as c
    overrides = {"2026-12-24": "2026-12-23T07:00"}
    problems = c.stale_previews(date(2026, 11, 29), overrides, tmp_path, include_regular=True)
    assert problems == ["2026-12-03: no preview", "2026-12-23: no preview"]


def test_email_artifacts_are_noindex_and_disallowed():
    # ROADMAP.md item 592.
    for name in ("combined_email_digest.html.j2", "email_digest.html.j2"):
        assert '<meta name="robots" content="noindex, nofollow">' in (ROOT / "templates" / name).read_text()
    robots = build_digest.build_robots_txt()
    for path in ("/*email-preview", "/*email-send", "/*email-conditional", "/previews/"):
        assert f"Disallow: {path}" in robots
    assert build_preview.add_noindex('<head><meta name="robots" content="noindex, nofollow">').count('name="robots"') == 1


def test_the_first_issue_after_the_specials_is_previewed_a_month_out():
    """Item 643: on Dec 9 the Jan 7 issue is previewed with Dec 10, 23 and 30."""
    overrides = {"2026-12-24": "2026-12-23T07:00", "2026-12-31": "2026-12-30T07:00"}
    assert build_preview.upcoming_deliveries(date(2026, 12, 9), overrides) == [
        date(2026, 12, 10), date(2026, 12, 23), date(2026, 12, 30), date(2027, 1, 7)]
    # More than 30 days out, it waits.
    assert build_preview.first_regular_after_specials(date(2026, 12, 7), overrides) is None
    # With no special to come, nothing extra.
    assert build_preview.first_regular_after_specials(date(2027, 1, 2), overrides) is None


def test_on_delivery_day_the_preview_moves_to_next_week(tmp_path):
    """ROADMAP.md item 651."""
    from datetime import datetime, timezone
    overrides = {"2026-12-24": "2026-12-23T07:00", "2026-12-31": "2026-12-30T07:00"}
    thu = date(2026, 12, 10)
    evening = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)
    noon = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)  # 06:00 Chicago, before the send
    assert build_preview.upcoming_deliveries(thu, overrides, evening) == [date(2026, 12, 17), date(2026, 12, 23), date(2026, 12, 30), date(2027, 1, 7)]
    assert build_preview.upcoming_deliveries(thu, overrides, noon)[0] == date(2026, 12, 10)
    # A special drops on its own day once it has gone out.
    wed = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)
    assert date(2026, 12, 23) not in build_preview.upcoming_deliveries(date(2026, 12, 23), overrides, wed)
    for day in ("2026-12-10", "2026-12-17"):
        (tmp_path / day).mkdir()
    assert build_preview.prune_past(thu, tmp_path, now=noon, overrides=overrides) == []
    assert build_preview.prune_past(thu, tmp_path, now=evening, overrides=overrides) == ["2026-12-10"]


def test_the_watchdog_waits_a_little_after_delivery_for_next_weeks_preview(tmp_path):
    """Item 651: the Dec 11 02:53 UTC alarm ("2026-12-17: no preview") came
    before any preview run could build it; within twelve hours of the send the
    watchdog still expects only what the builder had to make."""
    from datetime import datetime, timezone
    import check_preview_freshness as c
    (tmp_path / "2026-12-10").mkdir()
    (tmp_path / "2026-12-10" / "combined-email-preview.html").write_text('<meta name="preview-built" content="2026-12-10">')
    soon = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    assert c.stale_previews(date(2026, 12, 10), {}, tmp_path, include_regular=True, now=soon) == []
    later = datetime(2026, 12, 11, 2, 53, tzinfo=timezone.utc)
    assert c.stale_previews(date(2026, 12, 10), {}, tmp_path, include_regular=True, now=later) == ["2026-12-17: no preview"]


def test_the_watchdog_never_asks_for_the_preview_of_an_issue_already_sent(tmp_path):
    """Item 651 follow-up: the Dec 17 16:03 UTC alarm asked for the Dec 17
    preview three hours after that issue went out (and its folder was dropped)."""
    from datetime import datetime, timezone
    import check_preview_freshness as c
    after_send = datetime(2026, 12, 17, 16, 3, tzinfo=timezone.utc)
    assert c.stale_previews(date(2026, 12, 17), {}, tmp_path, include_regular=True, now=after_send) == []
    next_morning = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)  # 17 h after the send
    assert c.stale_previews(date(2026, 12, 18), {}, tmp_path, include_regular=True, now=next_morning) == ["2026-12-24: no preview"]
    before_send = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
    assert c.stale_previews(date(2026, 12, 17), {}, tmp_path, include_regular=True, now=before_send) == ["2026-12-17: no preview"]
