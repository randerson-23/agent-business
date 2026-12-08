import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_issues  # noqa: E402


def test_issue_day_is_the_thursday_the_send_was_for():
    assert backfill_issues.issue_day("2026-09-17T03:02:00+00:00") == date(2026, 9, 17)  # Wed night local
    assert backfill_issues.issue_day("2026-10-08T02:16:13+00:00") == date(2026, 10, 8)


def test_missing_entries_skips_stored_and_moved_issues():
    history = [
        {"timestamp": "2026-09-24T00:55:27+00:00", "mode": "schedule", "buttondown_id": "em_a", "subject": "A"},
        {"timestamp": "2026-10-15T00:54:02+00:00", "mode": "schedule", "buttondown_id": "em_b", "subject": "B"},
        {"timestamp": "2026-11-25T05:06:59+00:00", "mode": "schedule", "buttondown_id": "em_c", "subject": "C"},
        {"timestamp": "2026-10-01T01:33:14+00:00", "mode": "draft", "buttondown_id": "em_d", "subject": "D"},
    ]
    stored = [date(2026, 10, 15), date(2026, 11, 25)]  # the Thanksgiving issue moved to Wednesday
    assert [(d, e["buttondown_id"]) for d, e in backfill_issues.missing_entries(history, stored)] == [(date(2026, 9, 24), "em_a")]


def test_archive_html_keeps_the_body_and_refuses_template_tags():
    assert backfill_issues.archive_html("S", "<html><head><title>T</title></head></html>") == "<html><head><title>T</title></head></html>"
    assert backfill_issues.archive_html("A & B", "<html><head></head></html>") == "<html><head><title>A &amp; B</title></head></html>"
    assert backfill_issues.archive_html("S", "<p>{{ unsubscribe_url }}</p>") is None
    assert backfill_issues.archive_html("S", "") is None
