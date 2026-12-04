import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import owner_issue as oi  # noqa: E402


def test_steps_parse_from_the_real_roadmap():
    steps = oi.parse_steps((ROOT / "ROADMAP.md").read_text(encoding="utf-8"))
    assert [s["n"] for s in steps] == [1, 2, 3, 4, 5]
    assert all(s["minutes"] > 0 for s in steps) and steps[0]["title"] == "Two secrets"


def test_step_4_detected_from_config_and_step_2_first_under_20_subscribers():
    steps = oi.parse_steps((ROOT / "ROADMAP.md").read_text(encoding="utf-8"))
    assert not oi.auto_done(4, {"owner_name": "", "mailing_address": ""}, {})
    assert oi.auto_done(4, {"owner_name": "R", "mailing_address": "PO Box 1"}, {})
    assert not oi.auto_done(1, {}, {"HAS_BING_KEY": "false", "HAS_GOATCOUNTER_TOKEN": "true"})
    assert oi.auto_done(1, {}, {"HAS_BING_KEY": "true", "HAS_GOATCOUNTER_TOKEN": "true"})
    title, body = oi.build_issue(steps, set(), 1, [("palatine-60067", "https://withintenmiles.com/palatine-60067/weekly-summary.txt")])
    assert title.startswith("This week's one thing (5 left") and "## Next: step 2" in body and "weekly-summary.txt" in body
    title, body = oi.build_issue(steps, {2, 4}, 25, [])
    assert "(3 left" in title and "## Next: step 1" in body and "- [x] Step 4" in body


def test_ticks_are_read_back_and_a_rerun_edits_the_same_issue(monkeypatch):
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
    assert "- [x] Step 3" in calls[0][2]["body"] and "(4 left" in calls[0][2]["title"]
    calls.clear()
    assert oi.main({"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}, post=post, patch=patch, get=lambda url, **k: R([])) == 0
    assert calls[0][0] == "post" and calls[0][2]["labels"] == ["owner"]
