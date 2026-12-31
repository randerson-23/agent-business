#!/usr/bin/env python3
"""Preview a future issue (ROADMAP.md item 553).

`python scripts/build_preview.py --as-of 2026-11-25` builds the whole site in a
throwaway copy of the repository with the build clock set to the evening before
that delivery (build_digest.as_of_clock), then copies only the email previews
into docs/previews/<date>/: the shared preview and one per town. The live pages,
data files, sitemap and the send are never touched, and a preview build never
submits anything to IndexNow or Bing.

`--next-special` picks the next moved delivery from config/newsletter.yaml's
`delivery_overrides` within the next 10 days (the Thanksgiving, winter-break and
New Year's issues); with none due it does nothing. `--upcoming` (item 590,
what preview-issue.yml runs) builds the next regular Thursday too, plus every
future special and (item 643) the first regular Thursday after them when it is
within 30 days, and drops previews whose delivery has passed.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
PREVIEWS_DIR = ROOT / "docs" / "previews"
COPY_IGNORE = shutil.ignore_patterns(".git", "docs", "__pycache__", ".pytest_cache", "node_modules")
NOINDEX = '<meta name="robots" content="noindex">'
LOCAL_TZ = ZoneInfo("America/Chicago")
DELIVERY_HOUR = 7  # Thursday 07:00 America/Chicago, the regular send


def delivery_moment(day: date, overrides: dict | None = None) -> datetime:
    """ROADMAP.md item 651: when an issue dated `day` lands: a moved
    delivery's own time from `delivery_overrides`, else 07:00 Chicago."""
    for moved in (overrides or {}).values():
        try:
            when = datetime.fromisoformat(str(moved))
        except ValueError:
            continue
        if when.date() == day:
            return when.replace(tzinfo=LOCAL_TZ) if when.tzinfo is None else when
    return datetime(day.year, day.month, day.day, DELIVERY_HOUR, tzinfo=LOCAL_TZ)


def delivered(day: date, overrides: dict | None, now: datetime | None) -> bool:
    """Item 651: the issue dated `day` has gone out by `now` (None: judge by
    date alone, as before)."""
    return now is not None and now >= delivery_moment(day, overrides)


def next_special_delivery(today: date, overrides: dict, days: int = 10) -> date | None:
    """The soonest moved delivery (an override's new date) from today to
    `days` ahead, or None."""
    found = []
    for _, moved in (overrides or {}).items():
        try:
            day = datetime.fromisoformat(str(moved)).date()
        except ValueError:
            continue
        if today <= day <= today + timedelta(days=days):
            found.append(day)
    return min(found) if found else None


def future_specials(today: date, overrides: dict, now: datetime | None = None) -> list[date]:
    """ROADMAP.md item 562: every moved delivery from today on, soonest first,
    whatever the distance; past ones are skipped (item 651: by `now`, once
    delivered, when given)."""
    days = set()
    for moved in (overrides or {}).values():
        try:
            day = datetime.fromisoformat(str(moved)).date()
        except ValueError:
            continue
        if day >= today and not delivered(day, overrides, now):
            days.add(day)
    return sorted(days)


def next_regular_delivery(today: date, overrides: dict, now: datetime | None = None) -> date:
    """ROADMAP.md item 590: the next Thursday from today that isn't moved by a
    delivery override (a moved one is previewed as a special). Item 651: with
    `now`, a Thursday whose 07:00 Chicago delivery has passed counts as sent,
    so on delivery day the next issue is the following week's."""
    moved = set()
    for orig in (overrides or {}):
        try:
            moved.add(datetime.fromisoformat(str(orig)).date())
        except ValueError:
            continue
    day = today + timedelta(days=(3 - today.weekday()) % 7)
    while day in moved or delivered(day, overrides, now):
        day += timedelta(days=7)
    return day


def first_regular_after_specials(today: date, overrides: dict, within: int = 30, now: datetime | None = None) -> date | None:
    """ROADMAP.md item 643: the first regular Thursday after the last future
    moved delivery (Jan 7 after the winter-break specials), when it is within
    `within` days, so a format change there is seen well ahead. None when no
    special is still to come or that Thursday is further out."""
    specials = future_specials(today, overrides, now)
    if not specials:
        return None
    day = next_regular_delivery(specials[-1], overrides)
    if day <= specials[-1]:
        day = next_regular_delivery(specials[-1] + timedelta(days=1), overrides)
    return day if day <= today + timedelta(days=within) else None


def upcoming_deliveries(today: date, overrides: dict, now: datetime | None = None) -> list[date]:
    """Item 590: the next regular issue plus every future special, soonest
    first; item 643 adds the first regular issue after the specials."""
    days = set(future_specials(today, overrides, now)) | {next_regular_delivery(today, overrides, now)}
    after = first_regular_after_specials(today, overrides, now=now)
    if after:
        days.add(after)
    return sorted(days)


def prune_past(today: date, previews_dir: Path = PREVIEWS_DIR, now: datetime | None = None, overrides: dict | None = None) -> list[str]:
    """Item 590: drop preview folders whose delivery has passed (item 651: by
    the delivery moment when `now` is given, so a Thursday's goes that day)."""
    gone = []
    for d in previews_dir.glob("*"):
        try:
            day = date.fromisoformat(d.name)
        except ValueError:
            continue
        if d.is_dir() and (day < today or delivered(day, overrides, now)):
            shutil.rmtree(d)
            gone.append(d.name)
    return sorted(gone)


def add_preview_header(html: str, built: date, delivery: date) -> str:
    """Item 562: say when the preview was built and that the data can change."""
    note = (f'<meta name="preview-built" content="{built.isoformat()}">'
            f'<div style="font:14px sans-serif;background:#fff4c2;color:#3a2c00;padding:8px 12px;text-align:center;">'
            f'Preview built {built.strftime("%b")} {built.day}; data may change before {delivery.strftime("%a %b")} {delivery.day}.</div>')
    i = html.lower().find("<body")
    if i < 0:
        return note + html
    j = html.find(">", i) + 1
    return html[:j] + note + html[j:]


def write_index(previews_dir: Path = PREVIEWS_DIR) -> Path | None:
    """ROADMAP.md item 564: docs/previews/index.html (noindex, linked from
    nowhere public), one line per preview folder, newest delivery first."""
    import re

    rows = []
    for d in sorted((p for p in previews_dir.glob("*") if p.is_dir()), reverse=True):
        try:
            delivery = date.fromisoformat(d.name)
        except ValueError:
            continue
        shared = d / "combined-email-preview.html"
        if not shared.exists():
            continue
        m = re.search(r'name="preview-built" content="([0-9-]+)"', shared.read_text(encoding="utf-8"))
        built = m.group(1) if m else "unknown"
        towns = " · ".join(f'<a href="{d.name}/email-preview/{t.name}">{t.stem.rsplit("-", 1)[0].replace("-", " ").title()}</a>' for t in sorted((d / "email-preview").glob("*.html")))
        rows.append(f'<li><strong><a href="{d.name}/combined-email-preview.html">{delivery.strftime("%a %b")} {delivery.day}, {delivery.year}</a></strong> &middot; built {built}'
                    + (f'<br><small>{towns}</small>' if towns else "") + "</li>")
    if not rows:
        return None
    page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">" + NOINDEX +
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Issue previews</title>"
            "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:640px;margin:24px auto;padding:0 16px}li{margin:0 0 12px}</style></head>"
            "<body><h1>Upcoming issue previews</h1><p>Built as of each delivery date. Not linked from the site.</p><ul>" + "".join(rows) + "</ul></body></html>\n")
    out = previews_dir / "index.html"
    out.write_text(page, encoding="utf-8")
    return out


def add_noindex(html: str) -> str:
    """A preview is for reading, not search: noindex once, right after <head>."""
    if NOINDEX in html or '<meta name="robots" content="noindex' in html:  # item 592: the email carries its own
        return html
    i = html.lower().find("<head>")
    return html[: i + 6] + NOINDEX + html[i + 6 :] if i >= 0 else NOINDEX + html


def preview_files(built_docs: Path) -> list[tuple[Path, str]]:
    """(source, name under docs/previews/<date>/) for each preview the build wrote."""
    out = []
    shared = built_docs / "combined-email-preview.html"
    if shared.exists():
        out.append((shared, "combined-email-preview.html"))
    for town in sorted((built_docs / "email-preview").glob("*.html")):
        out.append((town, f"email-preview/{town.name}"))
    return out


def build_preview(delivery: date) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(ROOT, work, ignore=COPY_IGNORE)
        (work / "docs").mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("BING_WEBMASTER_API_KEY",)}
        env["AS_OF"] = delivery.isoformat()
        env["PREVIEW_CACHE_FIRST"] = "1"  # item 776: read sources the build fetched in the last two hours
        result = subprocess.run([sys.executable, str(work / "scripts" / "build_digest.py")], cwd=work, env=env)
        files = preview_files(work / "docs")
        if not files:
            raise SystemExit(f"The preview build wrote no email preview (exit {result.returncode}).")
        dest = PREVIEWS_DIR / delivery.isoformat()
        shutil.rmtree(dest, ignore_errors=True)
        built = datetime.now(timezone.utc).date()
        for src, name in files:
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(add_preview_header(add_noindex(src.read_text(encoding="utf-8")), built, delivery), encoding="utf-8")
        write_index()
        print(f"Wrote {len(files)} preview file(s) to {dest.relative_to(ROOT)} (build exit {result.returncode}).")
        return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--as-of", help="delivery date, YYYY-MM-DD")
    group.add_argument("--next-special", action="store_true", help="the next moved delivery within 10 days")
    group.add_argument("--all-specials", action="store_true", help="every moved delivery from today on (item 562)")
    group.add_argument("--upcoming", action="store_true", help="the next regular issue and every future special; past previews are dropped (item 590)")
    args = parser.parse_args(argv)
    if args.upcoming:
        cfg = yaml.safe_load((ROOT / "config" / "newsletter.yaml").read_text(encoding="utf-8")) or {}
        now = datetime.now(timezone.utc)
        today = now.astimezone(LOCAL_TZ).date()
        overrides = cfg.get("delivery_overrides") or {}
        gone = prune_past(today, now=now, overrides=overrides)
        if gone:
            print("Dropped past previews: " + ", ".join(gone))
        for day in upcoming_deliveries(today, overrides, now):
            build_preview(day)
        write_index()
        return 0
    if args.all_specials:
        cfg = yaml.safe_load((ROOT / "config" / "newsletter.yaml").read_text(encoding="utf-8")) or {}
        days = future_specials(datetime.now(timezone.utc).date(), cfg.get("delivery_overrides") or {})
        if not days:
            print("No future special delivery; nothing to preview.")
            return 0
        for day in days:
            build_preview(day)
        return 0
    if args.as_of:
        delivery = date.fromisoformat(args.as_of)
    else:
        cfg = yaml.safe_load((ROOT / "config" / "newsletter.yaml").read_text(encoding="utf-8")) or {}
        delivery = next_special_delivery(datetime.now(timezone.utc).date(), cfg.get("delivery_overrides") or {})
        if delivery is None:
            print("No special delivery in the next 10 days; nothing to preview.")
            return 0
    build_preview(delivery)
    return 0


if __name__ == "__main__":
    sys.exit(main())
