#!/usr/bin/env python3
"""ROADMAP.md item 569: fail when a future special delivery has no preview, or
its preview is older than MAX_AGE (judged by the build date the preview carries,
so "older than 36 hours" means built before yesterday). Run by send-watchdog.yml;
a failed run emails the owner."""
from __future__ import annotations

import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PREVIEWS_DIR = ROOT / "docs" / "previews"
MAX_AGE = timedelta(hours=36)
# Item 651: after a Thursday delivery, the preview job needs a build or its
# cron to move on to next week's issue; give it this long before alarming.
NEXT_PREVIEW_GRACE = timedelta(hours=12)


def stale_previews(today: date, overrides: dict, previews_dir: Path = PREVIEWS_DIR, max_age: timedelta = MAX_AGE,
                   include_regular: bool = False, now: datetime | None = None) -> list[str]:
    """include_regular (item 590): the next regular Thursday needs a fresh
    preview too."""
    problems = []
    oldest_ok = today - timedelta(days=max(1, max_age.days + (1 if max_age.seconds else 0)) - 1)
    deliveries = set()
    for moved in (overrides or {}).values():
        try:
            deliveries.add(datetime.fromisoformat(str(moved)).date())
        except ValueError:
            continue
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_preview import delivered, delivery_moment, next_regular_delivery
    if include_regular:
        # Item 651: the next undelivered Thursday, but only once the previous
        # delivery is NEXT_PREVIEW_GRACE old, so the preview job has had time.
        nxt = next_regular_delivery(today, overrides, now)
        prev = nxt - timedelta(days=7)
        if now is None or now - delivery_moment(prev, overrides) >= NEXT_PREVIEW_GRACE:
            deliveries.add(nxt)
    for delivery in sorted(deliveries):
        if delivery < today or delivered(delivery, overrides, now):
            continue  # an issue already out needs no preview (the builder drops its folder that day)
        page = previews_dir / delivery.isoformat() / "combined-email-preview.html"
        if not page.exists():
            problems.append(f"{delivery}: no preview")
            continue
        m = re.search(r'name="preview-built" content="([0-9-]+)"', page.read_text(encoding="utf-8"))
        built = date.fromisoformat(m.group(1)) if m else None
        if built is None or built < oldest_ok:
            problems.append(f"{delivery}: preview built {built or 'unknown'}, older than {max_age.total_seconds() / 3600:.0f} hours")
    return problems


def main() -> int:
    cfg = yaml.safe_load((ROOT / "config" / "newsletter.yaml").read_text(encoding="utf-8")) or {}
    now = datetime.now(timezone.utc)
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_preview import LOCAL_TZ
    problems = stale_previews(now.astimezone(LOCAL_TZ).date(), cfg.get("delivery_overrides") or {}, include_regular=True, now=now)
    for p in problems:
        print(f"::error::Issue preview stale: {p}. Check preview-issue.yml's recent runs.")
    if not problems:
        print("OK: the next regular issue and every future special delivery have a fresh preview.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
