import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_send_history  # noqa: E402
import send_newsletter  # noqa: E402
import unschedule_email  # noqa: E402


class Resp:
    def __init__(self, data, ok=True, status=200):
        self._data, self.ok, self.status_code, self.text = data, ok, status, str(data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            import requests
            raise requests.HTTPError(str(self.status_code))


def test_unschedule_takes_a_scheduled_email_back_to_draft_and_refuses_a_sent_one():
    # ROADMAP.md item 571.
    state = {"status": "scheduled"}
    calls = []

    def get(url, **kw):
        return Resp(dict(state, id="em_1"))

    def patch(url, json=None, **kw):
        calls.append(json)
        state["status"] = json["status"]
        return Resp(dict(state))
    out = unschedule_email.unschedule("em_1", "k", get=get, patch=patch)
    assert out["status"] == "draft" and calls == [{"status": "draft", "publish_date": None}]
    sent = lambda url, **kw: Resp({"status": "sent"})
    try:
        unschedule_email.unschedule("em_2", "k", get=sent, patch=patch)
        raise AssertionError("a sent email must be refused")
    except unschedule_email.UnscheduleError as exc:
        assert "can't be taken back" in str(exc)
    history = [{"buttondown_id": "em_1", "mode": "schedule", "timestamp": "2026-11-26T04:22:43+00:00"}]
    assert unschedule_email.mark_cancelled(history, "em_1", datetime(2026, 11, 26, 6, tzinfo=timezone.utc))
    assert send_newsletter.recent_delivery(history, datetime(2026, 11, 27, tzinfo=timezone.utc)) is None


def test_the_repeat_guard_asks_buttondown():
    # ROADMAP.md item 572.
    delivery = datetime(2026, 11, 26, 13, 0, tzinfo=timezone.utc)
    scheduled = {"results": [{"id": "em_x", "subject": "Thanksgiving", "status": "scheduled", "publish_date": "2026-11-25T13:00:00Z"}]}
    get = lambda url, params=None, **kw: Resp(scheduled if params["status"] == "scheduled" else {"results": []})
    assert send_newsletter.buttondown_conflict("k", delivery, get=get)["id"] == "em_x"
    empty = lambda url, params=None, **kw: Resp({"results": []})
    assert send_newsletter.buttondown_conflict("k", delivery, get=empty) is None
    far = {"results": [{"id": "em_y", "status": "scheduled", "publish_date": "2026-12-03T13:00:00Z"}]}
    assert send_newsletter.buttondown_conflict("k", delivery, get=lambda url, params=None, **kw: Resp(far if params["status"] == "scheduled" else {"results": []})) is None
    import requests
    try:
        send_newsletter.buttondown_conflict("k", delivery, get=lambda url, **kw: Resp({}, ok=False, status=500))
        raise AssertionError("an API error must surface so the caller falls back to history")
    except requests.RequestException:
        pass


def test_duplicate_deliveries_fail_the_watchdog_until_cancelled():
    # ROADMAP.md item 573.
    history = [{"timestamp": "2026-11-25T05:06:59+00:00", "mode": "schedule", "buttondown_id": "em_a", "subject": "T"},
               {"timestamp": "2026-11-26T04:22:43+00:00", "mode": "schedule", "buttondown_id": "em_b", "subject": "T"}]
    now = datetime(2026, 11, 26, 9, tzinfo=timezone.utc)
    pairs = check_send_history.find_duplicate_deliveries(history, now=now)
    assert [(a["buttondown_id"], b["buttondown_id"]) for a, b in pairs] == [("em_a", "em_b")]
    assert check_send_history.find_duplicate_deliveries([history[0], dict(history[1], cancelled="2026-11-26T06:00:00+00:00")], now=now) == []
    assert check_send_history.find_duplicate_deliveries(history, now=now + timedelta(days=5)) == []  # an old pair stops alarming


def _fake_send_env(monkeypatch, tmp_path, now, buttondown):
    """Item 641: main() with Buttondown and the clock replaced. `buttondown`
    holds the emails "Buttondown" has; posts and patches are recorded."""
    sn = send_newsletter
    calls = {"post": [], "patch": []}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(sn, "datetime", Clock)
    monkeypatch.setattr(sn, "SEND_HISTORY_PATH", tmp_path / "history.json")
    monkeypatch.setattr(sn, "ISSUES_DIR", tmp_path / "issues")
    monkeypatch.setattr(sn, "load_send_history", lambda path=None: sn.json.loads((tmp_path / "history.json").read_text()) if (tmp_path / "history.json").exists() else [])
    monkeypatch.setattr(sn, "save_send_history", lambda h, path=None: (tmp_path / "history.json").write_text(sn.json.dumps(h)))
    monkeypatch.setattr(sn, "load_send_config", lambda path=None: {"enabled": True, "region": "combined", "mode": "schedule"})
    monkeypatch.setattr(sn, "load_delivery_overrides", lambda path=None: {})
    monkeypatch.setattr(sn, "read_built_email", lambda region, docs_dir=None: (buttondown.get("next_subject", "Issue"), "<html><title>Issue</title></html>"))
    monkeypatch.setattr(sn, "per_reader_verified", lambda path=None: False)
    monkeypatch.setattr(sn, "read_build_timestamp", lambda docs_dir=None: now)
    monkeypatch.setattr(sn, "read_weekend_event_count", lambda region, path=None: 30)
    monkeypatch.setattr(sn, "fetch_subscriber_count", lambda key, kind, url=None: 5)
    monkeypatch.setattr(sn, "check_free_plan_cap", lambda n: None)
    monkeypatch.setattr(sn, "buttondown_conflict", lambda key, delivery, window=None, get=None: next(
        ({"id": e["id"], "subject": e["subject"], "status": e["status"], "publish_date": e["publish_date"]} for e in buttondown["emails"]
         if abs(datetime.fromisoformat(e["publish_date"].replace("Z", "+00:00")) - delivery) <= sn.REPEAT_WINDOW), None))

    def post(subject, html, key, mode, now=None, overrides=None):
        calls["post"].append(subject)
        email = {"id": f"em_{len(buttondown['emails'])}", "subject": subject, "status": "scheduled",
                 "publish_date": sn.next_delivery(now, {}).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        buttondown["emails"].append(email)
        return {"id": email["id"]}

    def patch(email_id, subject, html, key, patch=None):
        calls["patch"].append((email_id, subject))
        return {"id": email_id}

    monkeypatch.setattr(sn, "post_to_buttondown", post)
    monkeypatch.setattr(sn, "patch_buttondown_email", patch)
    monkeypatch.setenv("BUTTONDOWN_API_KEY", "k")
    return calls


def test_monday_schedules_once_then_later_runs_refresh_and_freeze(monkeypatch, tmp_path):
    # ROADMAP.md item 641.
    buttondown = {"emails": []}
    monday = datetime(2026, 12, 14, 22, 37, tzinfo=timezone.utc)
    assert send_newsletter.issue_is_due(monday, {})
    calls = _fake_send_env(monkeypatch, tmp_path, monday, buttondown)
    assert send_newsletter.main([]) == 0
    assert calls["post"] == ["Issue"] and calls["patch"] == []
    history = send_newsletter.json.loads((tmp_path / "history.json").read_text())
    assert history[-1]["publish_date"] == "2026-12-17T13:00:00Z"

    buttondown["next_subject"] = "Fresher issue"
    wednesday = datetime(2026, 12, 16, 22, 37, tzinfo=timezone.utc)
    calls = _fake_send_env(monkeypatch, tmp_path, wednesday, buttondown)
    assert send_newsletter.main([]) == 0
    assert calls["post"] == [] and calls["patch"] == [("em_0", "Fresher issue")]
    history = send_newsletter.json.loads((tmp_path / "history.json").read_text())
    assert len(history) == 1 and history[0]["subject"] == "Fresher issue" and history[0]["refreshed_at"]

    late = datetime(2026, 12, 17, 12, 30, tzinfo=timezone.utc)  # 30 minutes before 07:00 CT
    calls = _fake_send_env(monkeypatch, tmp_path, late, buttondown)
    assert send_newsletter.main([]) == 0
    assert calls == {"post": [], "patch": []}


def test_a_sent_or_other_delivery_is_still_a_clash():
    delivery = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    assert send_newsletter.refreshable({"status": "sent", "publish_date": "2026-12-17T13:00:00Z"}, delivery, now) == "clash"
    assert send_newsletter.refreshable({"status": "scheduled", "publish_date": "2026-12-16T13:00:00Z"}, delivery, now) == "clash"
    assert send_newsletter.refreshable({"mode": "schedule", "timestamp": "2026-12-14T22:37:00+00:00"}, delivery, now) == "clash"  # no publish date recorded
    assert send_newsletter.refreshable({"mode": "schedule", "publish_date": "2026-12-17T13:00:00Z"}, delivery, now) == "refresh"


def test_watchdog_fails_when_nothing_is_scheduled_by_wednesday_noon():
    # ROADMAP.md item 641.
    wed_noon = datetime(2026, 12, 16, 18, 30, tzinfo=timezone.utc)  # 12:30 CT
    assert check_send_history.unscheduled_delivery([], wed_noon).isoformat() == "2026-12-17T07:00:00-06:00"
    assert check_send_history.unscheduled_delivery([], datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)) is None  # Tuesday: not yet
    scheduled = [{"mode": "schedule", "timestamp": "2026-12-14T23:00:00+00:00", "publish_date": "2026-12-17T13:00:00Z"}]
    assert check_send_history.unscheduled_delivery(scheduled, wed_noon) is None
    last_week = [{"mode": "schedule", "timestamp": "2026-12-08T23:00:00+00:00", "publish_date": "2026-12-10T13:00:00Z"}]
    assert check_send_history.unscheduled_delivery(last_week, wed_noon) is not None
    old_record = [{"mode": "schedule", "timestamp": "2026-12-16T03:00:00+00:00"}]  # no publish_date, made this week
    assert check_send_history.unscheduled_delivery(old_record, wed_noon) is None


def test_a_refresh_restores_a_lost_record(monkeypatch, tmp_path):
    # Item 641, Dec 9: Buttondown held the scheduled issue but its record never reached the history.
    buttondown = {"emails": [{"id": "em_lost", "subject": "Issue", "status": "scheduled", "publish_date": "2026-12-10T13:00:00Z"}]}
    now = datetime(2026, 12, 9, 22, 37, tzinfo=timezone.utc)
    calls = _fake_send_env(monkeypatch, tmp_path, now, buttondown)
    assert send_newsletter.main([]) == 0
    assert calls["post"] == [] and calls["patch"] == [("em_lost", "Issue")]
    history = send_newsletter.json.loads((tmp_path / "history.json").read_text())
    assert [(h["buttondown_id"], h["mode"], h["publish_date"]) for h in history] == [("em_lost", "schedule", "2026-12-10T13:00:00Z")]
    assert check_send_history.unscheduled_delivery(history, datetime(2026, 12, 9, 18, 30, tzinfo=timezone.utc)) is None
