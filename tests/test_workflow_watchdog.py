

def test_alarm_issue_body_lists_alarms_and_closes_when_clear():
    # ROADMAP.md item 782.
    import workflow_watchdog as ww
    body = ww.alarm_issue_body({"built_at": "2027-01-01T06:00:00+00:00", "alarms": [{"kind": "health regression", "source": "r:S"}]})
    assert "health regression" in body and "`r:S`" in body and "never block the send" in body
    assert ww.alarm_issue_body({"alarms": []}) is None


def test_recovery_closes_and_a_new_failure_reopens_the_same_issue():
    # ROADMAP.md item 786.
    import workflow_watchdog as ww
    runs = lambda *cs: [{"status": "completed", "conclusion": c, "created_at": f"2027-01-0{i + 1}T06:00:00Z"} for i, c in enumerate(cs)]  # noqa: E731 - newest first
    issue = {"number": 622, "title": "Workflow failing: Build region digests (since 2026-12-31)"}
    assert ww.decide({"Build region digests": runs("success", "failure", "failure")}, [issue])["close"] == [622]
    assert ww.decide({"Build region digests": runs("failure", "failure", "success")}, [])["open"]
    closed = [dict(issue, closed_at="2027-01-01T15:54:59Z"), {"number": 9, "title": "Workflow failing: Other (since 2026-11-01)", "closed_at": "2026-11-02"}]
    assert ww.reopen_candidate("Build region digests", closed)["number"] == 622
    assert ww.reopen_candidate("Send weekly newsletter", closed) is None
