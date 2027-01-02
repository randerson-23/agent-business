import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import owner_issue as oi  # noqa: E402
from datetime import date, datetime, timezone  # noqa: E402

# These tests read the real ROADMAP.md, whose dated asks expire (item 621: step
# 3, the Meta test, ends after Dec 13): they read it as of a fixed day.
AS_OF = date(2026, 12, 5)


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def test_steps_parse_from_the_real_roadmap():
    steps = oi.parse_steps((ROOT / "ROADMAP.md").read_text(encoding="utf-8"), AS_OF)
    assert [s["n"] for s in steps] == [1, 2, 3, 4, 5, 6]  # item 747 adds step 6
    assert all(s["minutes"] > 0 for s in steps) and steps[0]["title"] == "Two secrets"


def test_step_4_detected_from_config_and_step_2_first_under_20_subscribers():
    steps = oi.parse_steps((ROOT / "ROADMAP.md").read_text(encoding="utf-8"), AS_OF)
    assert not oi.auto_done(4, {"owner_name": "", "mailing_address": ""}, {})
    assert oi.auto_done(4, {"owner_name": "R", "mailing_address": "PO Box 1"}, {})
    assert not oi.auto_done(1, {}, {"HAS_BING_KEY": "false", "HAS_GOATCOUNTER_TOKEN": "true"})
    assert oi.auto_done(1, {}, {"HAS_BING_KEY": "true", "HAS_GOATCOUNTER_TOKEN": "true"})
    title, body = oi.build_issue(steps, set(), 1, [("palatine-60067", "https://withintenmiles.com/palatine-60067/weekly-summary.txt")])
    assert title.startswith("This week's one thing (6 left") and "## Next: step 2" in body and "weekly-summary.txt" in body
    title, body = oi.build_issue(steps, {2, 4}, 25, [])
    assert "(4 left" in title and "## Next: step 1" in body and "- [x] Step 4" in body


def test_ticks_are_read_back_and_a_rerun_edits_the_same_issue(monkeypatch):
    monkeypatch.setattr(oi, "datetime", _FixedDatetime)
    assert oi.ticked("- [x] Step 3: Meta\n- [ ] Step 5: x\n- [X] Step 2: y") == {2, 3}
    calls = []

    class R:
        def __init__(self, data):
            self._d = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._d

    existing = [{"number": 523, "title": "Workflow failing: x"}, {"number": 530, "title": "This week's one thing (5 left, about 19 min)", "body": "- [x] Step 3: Meta"}]
    get = lambda url, **k: R(existing)  # noqa: E731
    patch = lambda url, **k: calls.append(("patch", url, k["json"])) or R({"number": 530})  # noqa: E731
    post = lambda url, **k: calls.append(("post", url, k["json"])) or R({"number": 531})  # noqa: E731
    assert oi.main({"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}, post=post, patch=patch, get=get) == 0
    assert [c[0] for c in calls] == ["patch"] and calls[0][1].endswith("/issues/530")
    assert "- [x] Step 3" in calls[0][2]["body"] and "(5 left" in calls[0][2]["title"]
    calls.clear()
    assert oi.main({"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}, post=post, patch=patch, get=lambda url, **k: R([])) == 0
    assert calls[0][0] == "post" and calls[0][2]["labels"] == ["owner"]


def test_dated_asks_expire_and_links_read_town_names():
    # ROADMAP.md item 621.
    from datetime import date
    text = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    assert [s["n"] for s in oi.parse_steps(text, date(2026, 12, 5))] == [1, 2, 3, 4, 5, 6]
    late = oi.parse_steps(text, date(2026, 12, 14))
    assert [s["n"] for s in late] == [1, 2, 4, 5, 6]  # the Meta test ran until Dec 13
    step4 = {s["n"]: s for s in oi.parse_steps(text, date(2026, 12, 16))}[4]
    assert "Holiday listing" not in step4["text"] and "free first Event Promo." in step4["text"] and "<!--" not in step4["text"]
    title, body = oi.build_issue(late, set(), 1, [("Wheeling", "https://withintenmiles.com/wheeling-60090/weekly-summary.txt")])
    assert "(5 left" in title and "- Wheeling: https://" in body
    assert oi.town_names()["palatine-60067"] == "Palatine"


def test_step_two_gets_the_winter_break_line_over_the_break():
    # ROADMAP.md item 719: same step, same minutes.
    import owner_issue
    from datetime import date as _date
    steps = [{"n": 2, "title": "Share", "text": "Send the note.", "minutes": 10}]
    _, body = owner_issue.build_issue(steps, set(), 3, [], today=_date(2026, 12, 22))
    assert "winter-break ideas now" in body
    _, body = owner_issue.build_issue(steps, set(), 3, [], today=_date(2027, 1, 5))
    assert "winter-break ideas" not in body


def test_ahml_calendar_step_renders_with_its_note():
    """ROADMAP.md item 747."""
    import owner_issue
    from datetime import date as _date
    steps = owner_issue.parse_steps(owner_issue.ROADMAP.read_text(encoding="utf-8"), _date(2026, 12, 26))
    ahml = next(s for s in steps if "Arlington Heights Memorial Library" in s["title"])
    assert ahml["minutes"] == 5 and "WithinTen/1.0 (+https://withintenmiles.com/)" in ahml["text"] and "iCal or RSS feed" in ahml["text"]
    _, body = owner_issue.build_issue(steps, {1}, 3, [], today=_date(2026, 12, 26))
    assert "Ask Arlington Heights Memorial Library" in body
    assert len([s for s in steps if s["n"] != 1]) <= 5


def test_an_unchanged_issue_is_not_edited_again(monkeypatch):
    """ROADMAP.md item 755: the workflow now also runs on ROADMAP.md pushes."""
    import owner_issue
    monkeypatch.setattr(owner_issue, "subscriber_count", lambda: 3)
    monkeypatch.setattr(owner_issue, "busiest_towns", lambda: [])
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}

    class Resp:
        def __init__(self, data=None):
            self.data = {"number": 529} if data is None else data
            self.status_code = 200
        def json(self):
            return self.data
        def raise_for_status(self):
            return None
    posted = []
    owner_issue.main(env=env, post=lambda url, **k: posted.append(k["json"]) or Resp(), patch=lambda *a, **k: Resp(), get=lambda *a, **k: Resp([]))
    existing = {"number": 529, "title": posted[0]["title"], "body": posted[0]["body"]}
    calls = []
    owner_issue.main(env=env, post=lambda *a, **k: calls.append("post") or Resp(), patch=lambda *a, **k: calls.append("patch") or Resp(),
                     get=lambda *a, **k: Resp([existing]))
    assert calls == []
    wf = (owner_issue.ROOT / ".github" / "workflows" / "owner-issue.yml").read_text(encoding="utf-8")
    assert '"ROADMAP.md"' in wf


def test_skipped_send_line_shows_and_clears():
    # ROADMAP.md item 783.
    import owner_issue as oi
    line = oi.skipped_line("2026-12-31 22:04 UTC", "Failed step: build / Build digest")
    assert line == "⚠️ This week's send was skipped: the site build failed at 2026-12-31 22:04 UTC (Failed step: build / Build digest)."
    steps = [{"n": 1, "title": "One", "text": "Do one.", "minutes": 5}]
    _, body = oi.build_issue(steps, set(), 1, [], skip=line)
    assert body.startswith("⚠️ This week's send was skipped") and oi.carried_skip(body) == line
    _, clean = oi.build_issue(steps, set(), 1, [])
    assert oi.carried_skip(clean) is None
