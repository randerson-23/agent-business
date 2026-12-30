#!/usr/bin/env python3
"""ROADMAP.md item 772: turn a "Post a free local offer" Issue Form submission
(.github/ISSUE_TEMPLATE/local-offer.yml) into an entry in
config/local_offers.yaml, for a person to review in a pull request. Nothing
here merges or publishes anything: the form is public, so a person always
reviews first. Reuses parse_event_submission's field extraction, heading
check and $GITHUB_OUTPUT quoting, for the same reasons given there.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_event_submission import REGION_LABEL_TO_ID, SubmissionError, _extract_field, format_github_output  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OFFERS_PATH = ROOT / "config" / "local_offers.yaml"
OFFER_MAX_CHARS = 120
FIELD_LABELS = {
    "region": "Region",
    "business": "Business name",
    "offer": "Offer (120 characters or fewer)",
    "until": "Valid until (YYYY-MM-DD)",
    "url": "Link",
}


def parse_offer_body(body: str, today: date | None = None) -> dict:
    """{"region_id", "business", "offer", "until", "url"}; SubmissionError on
    anything that can't safely become an entry."""
    headings = len(re.findall(r"^###\s+", body, re.MULTILINE))
    if headings != len(FIELD_LABELS):
        raise SubmissionError(f"Expected {len(FIELD_LABELS)} form-field headings, found {headings}; remove any line starting with '###'.")
    region_id = REGION_LABEL_TO_ID.get(_extract_field(body, FIELD_LABELS["region"]) or "")
    if not region_id:
        raise SubmissionError("Unrecognized region")
    business = (_extract_field(body, FIELD_LABELS["business"]) or "").strip()
    offer = re.sub(r"\s+", " ", _extract_field(body, FIELD_LABELS["offer"]) or "").strip()
    if not business or not offer:
        raise SubmissionError("Missing business name or offer")
    if len(offer) > OFFER_MAX_CHARS:
        raise SubmissionError(f"The offer is {len(offer)} characters; please keep it to {OFFER_MAX_CHARS}.")
    try:
        until = date.fromisoformat((_extract_field(body, FIELD_LABELS["until"]) or "").strip())
    except ValueError:
        raise SubmissionError("Valid-until must be a date like 2027-01-31") from None
    if until < (today or date.today()):
        raise SubmissionError("The valid-until date has already passed")
    url = (_extract_field(body, FIELD_LABELS["url"]) or "").strip()
    if not re.match(r"^https?://\S+$", url):
        raise SubmissionError("Missing or invalid link")
    return {"region_id": region_id, "business": business, "offer": offer, "until": until.isoformat(), "url": url}


def append_offer(text: str, offer: dict) -> str:
    """Append one entry under `offers:` as safe_dump'ed YAML (never hand-spliced
    submitter text), keeping the file's comments."""
    block = yaml.safe_dump([offer], sort_keys=False, allow_unicode=True, default_flow_style=False)
    block = "".join("  " + line if line.strip() else line for line in block.splitlines(keepends=True))
    if re.search(r"^offers:\s*\[\]\s*$", text, re.MULTILINE):
        text = re.sub(r"^offers:\s*\[\]\s*$", "offers:", text, count=1, flags=re.MULTILINE)
    return text.rstrip("\n") + "\n" + block


def main() -> int:
    body = os.environ.get("ISSUE_BODY")
    if body is None:
        print("ISSUE_BODY environment variable not set", file=sys.stderr)
        return 1
    try:
        offer = parse_offer_body(body)
    except SubmissionError as exc:
        print(format_github_output("SUBMISSION_ERROR", str(exc)))
        return 1
    OFFERS_PATH.write_text(append_offer(OFFERS_PATH.read_text(encoding="utf-8"), offer), encoding="utf-8")
    print(format_github_output("BUSINESS", offer["business"]))
    print(format_github_output("REGION_ID", offer["region_id"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
