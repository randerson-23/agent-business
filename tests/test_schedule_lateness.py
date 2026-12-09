import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import schedule_lateness as sl  # noqa: E402


def _run(t: datetime) -> dict:
    return {"event": "schedule", "created_at": t.strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_a_weekly_cron_23_hours_late_is_flagged():
    # ROADMAP.md item 642: the Dec 2 send.
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    cron_time = datetime(2026, 12, 2, 22, 37, tzinfo=timezone.utc)
    report = sl.build_report({"send-newsletter.yml": ["37 22 * * 3"]}, {"send-newsletter.yml": [_run(cron_time + timedelta(hours=23, minutes=10))]}, now)
    send = report["workflows"]["send-newsletter.yml"]
    assert send["median_hours_late"] == 23.2 and send["flagged"] and report["flagged"] == ["send-newsletter.yml"]
    assert "send runs a median 23.2 h late" in sl.summary_line(report)


def test_punctual_runs_pass_and_a_missing_run_is_counted():
    now = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
    crons = ["23 6 * * *"]
    expected = sl.cron_times(crons[0], now - sl.WINDOW, now)
    assert len(expected) == 7 and expected[0].hour == 6 and expected[0].minute == 23
    runs = [_run(t + timedelta(minutes=40)) for t in expected]
    assert not sl.measure(crons, runs, now)["flagged"]
    gone = sl.measure(crons, runs[:3] + runs[4:], now)
    assert gone["missing"] == 1 and gone["flagged"]


def test_cron_parsing_lists_weekdays_and_skips_steps():
    start = datetime(2026, 12, 7, tzinfo=timezone.utc)  # a Monday
    assert [t.hour for t in sl.cron_times("43 13,23 * * *", start, start + timedelta(days=1))] == [13, 23]
    assert [t.strftime("%a") for t in sl.cron_times("13 15 * * 0", start, start + timedelta(days=7))] == ["Sun"]
    assert sl.cron_times("*/5 * * * *", start, start + timedelta(days=1)) == []


def test_every_workflow_cron_in_the_repo_is_understood():
    crons = sl.workflow_crons()
    assert "send-newsletter.yml" in crons and "37 22 * * 1" in crons["send-newsletter.yml"]
    start = datetime(2026, 12, 7, tzinfo=timezone.utc)
    assert all(sl.cron_times(c, start, start + timedelta(days=7)) for cs in crons.values() for c in cs)
