#!/usr/bin/env python3
"""How late GitHub's scheduler runs each workflow (ROADMAP.md item 642).

The Dec 2 send cron fired 23 hours late (item 641). This measures every
scheduled workflow over the last seven days: each expected cron time is
paired, in order, with the next `schedule` run created at or after it and
before the following cron time. That gives the lateness (run start minus
cron time). An expected time more than a day old with no such run is
counted as missing (dropped, or later than the next cron). A workflow is
flagged when its median lateness passes half its tolerance: 12 hours for
the send, whose delivery is about a day after its Wednesday cron, and
half the shortest gap between its crons for the rest.

Pure functions here; workflow_watchdog.py fetches the runs and writes
`data/schedule_lateness.json`.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
OUTPUT = ROOT / "data" / "schedule_lateness.json"
WINDOW = timedelta(days=7)
MISSING_AFTER = timedelta(hours=24)
FLAG_AT = {"send-newsletter.yml": timedelta(hours=12)}  # half of a day's tolerance before delivery
MAX_FLAG = timedelta(hours=12)


def _field(text: str, low: int, high: int) -> set[int] | None:
    if text == "*":
        return set(range(low, high + 1))
    out = set()
    for part in text.split(","):
        if not re.fullmatch(r"\d+", part):
            return None  # step or range syntax: not measured
        out.add(int(part))
    return out


def cron_times(cron: str, start: datetime, end: datetime) -> list[datetime]:
    """Expected UTC fire times of a five-field cron in [start, end). Only
    plain numbers, comma lists and "*" are understood; [] otherwise."""
    fields = cron.split()
    if len(fields) != 5 or fields[2] != "*" or fields[3] != "*":
        return []
    minutes, hours, days = _field(fields[0], 0, 59), _field(fields[1], 0, 23), _field(fields[4], 0, 7)
    if minutes is None or hours is None or days is None:
        return []
    days = {d % 7 for d in days}  # cron: 0 and 7 are Sunday
    out = []
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        if (day.isoweekday() % 7) in days:
            for h in sorted(hours):
                for m in sorted(minutes):
                    t = day.replace(hour=h, minute=m)
                    if start <= t < end:
                        out.append(t)
        day += timedelta(days=1)
    return out


def workflow_crons(directory: Path = WORKFLOWS_DIR) -> dict[str, list[str]]:
    out = {}
    for path in sorted(directory.glob("*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        on = doc.get("on", doc.get(True)) or {}  # PyYAML reads a bare `on:` as True
        crons = [str(s["cron"]) for s in (on.get("schedule") or []) if isinstance(on, dict) and isinstance(s, dict) and s.get("cron")]
        if crons:
            out[path.name] = crons
    return out


def _created(run: dict) -> datetime:
    return datetime.fromisoformat(str(run["created_at"]).replace("Z", "+00:00"))


def measure(crons: list[str], runs: list[dict], now: datetime, flag_at: timedelta | None = None) -> dict:
    """One workflow's week: expected times paired in order with its schedule
    runs; lateness in hours, missing count, median, and whether it's flagged."""
    start = now - WINDOW
    expected = sorted({t for c in crons for t in cron_times(c, start, now)})
    times = sorted(_created(r) for r in runs if r.get("event") == "schedule" and _created(r) >= start - timedelta(minutes=5))
    late, missing, i = [], 0, 0
    for n, t in enumerate(expected):
        while i < len(times) and times[i] < t - timedelta(minutes=5):
            i += 1  # a run before its time belongs to an earlier cron
        nxt = expected[n + 1] if n + 1 < len(expected) else None
        if i < len(times) and (nxt is None or times[i] < nxt - timedelta(minutes=5)):
            late.append((times[i] - t).total_seconds() / 3600)
            i += 1
        elif now - t > MISSING_AFTER:
            missing += 1  # dropped, or so late it ran after the next cron time
    gaps = [b - a for a, b in zip(expected, expected[1:]) if b > a]
    threshold = flag_at or min([g / 2 for g in gaps] + [MAX_FLAG])
    med = median(late) if late else None
    return {
        "expected": len(expected), "ran": len(late), "missing": missing,
        "median_hours_late": round(med, 1) if med is not None else None,
        "max_hours_late": round(max(late), 1) if late else None,
        "flag_hours": round(threshold.total_seconds() / 3600, 1),
        "flagged": bool((med is not None and med > threshold.total_seconds() / 3600) or missing),
    }


def build_report(crons_by_file: dict[str, list[str]], runs_by_file: dict[str, list[dict]], now: datetime) -> dict:
    workflows = {name: measure(crons, runs_by_file.get(name) or [], now, FLAG_AT.get(name)) for name, crons in crons_by_file.items()}
    return {"measured_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "window_days": WINDOW.days,
            "flagged": sorted(n for n, w in workflows.items() if w["flagged"]), "workflows": workflows}


def summary_line(report: dict | None) -> str | None:
    """One line for the owner issue's collapsed section."""
    if not report or not report.get("workflows"):
        return None
    send = report["workflows"].get("send-newsletter.yml") or {}
    parts = [f"GitHub's scheduler, last {report['window_days']} days"]
    if send.get("median_hours_late") is not None:
        parts.append(f"send runs a median {send['median_hours_late']} h late")
    flagged = report.get("flagged") or []
    if flagged:
        worst = sorted(flagged, key=lambda n: -((report["workflows"][n].get("median_hours_late") or 0) + 100 * report["workflows"][n].get("missing", 0)))[:3]
        parts.append(f"{len(flagged)} of {len(report['workflows'])} workflows flagged (worst: {', '.join(n.removesuffix('.yml') for n in worst)})")
    else:
        parts.append("nothing flagged")
    return " · ".join(parts) + f" (measured {report['measured_at'][:10]})."


def write_report(report: dict, path: Path = OUTPUT) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_report(path: Path = OUTPUT) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
