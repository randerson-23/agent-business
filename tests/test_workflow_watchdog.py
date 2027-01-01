

def test_alarm_issue_body_lists_alarms_and_closes_when_clear():
    # ROADMAP.md item 782.
    import workflow_watchdog as ww
    body = ww.alarm_issue_body({"built_at": "2027-01-01T06:00:00+00:00", "alarms": [{"kind": "health regression", "source": "r:S"}]})
    assert "health regression" in body and "`r:S`" in body and "never block the send" in body
    assert ww.alarm_issue_body({"alarms": []}) is None
