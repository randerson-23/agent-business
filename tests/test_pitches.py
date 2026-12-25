"""ROADMAP.md item 632: one short pitch per product, used everywhere."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pitches  # noqa: E402
import outreach_batch  # noqa: E402
import warm_prospects  # noqa: E402


def test_each_pitch_is_short_has_a_proof_number_and_one_reply_action():
    for key, (name, text) in pitches.PRODUCTS.items():
        assert pitches.words(text) <= pitches.MAX_WORDS, key
        assert ("[N]" in text or key == "january") and "[Town]" in text, key  # item 743: the January pitch names what the guide is, not a count
        last = text.strip().splitlines()[-1]
        assert last.startswith("Reply") and text.count("Reply") == 1, key


def test_the_sponsor_kit_carries_the_same_pitches():
    assert pitches.kit_markdown() in (ROOT / "SPONSOR_KIT.md").read_text(encoding="utf-8")


def test_each_prospect_reason_gets_its_matching_pitch():
    assert pitches.for_reason("santa_host_past")[0] == "Event Promo"
    assert pitches.for_reason("camp_provider")[0] == "Starter: 3 weeks"
    assert pitches.for_reason("new_mover_advertiser")[0] == "Welcome sponsor"
    assert pitches.for_reason("no_such_reason") is None
    lines = warm_prospects.render_past_hosts([{"name": "Wildbird Shack", "town": "Palatine", "event": "Santa (2025)", "reason": "santa_host_past", "note": "Hosted Santa: offer the promo"}])
    text = "\n".join(lines)
    assert "Pitch: Event Promo" in text and pitches.pitch("event_promo") in text


def test_outreach_batch_emails_stay_under_150_words_for_every_kind():
    ev = {"title": "Holiday Craft Fair", "date": "2026-12-19", "time": "10:00", "venue": "Palatine High School"}
    owner = {"name": "Owner Name", "address": "1 Main St, Palatine IL 60067"}
    for kind in ("warm", "fair", "venue"):
        body = outreach_batch.body_for(kind, "Palatine Boosters", ev, "Palatine", "https://withintenmiles.com/sponsor/preview/?x=1", owner)
        assert pitches.words(body) <= pitches.MAX_WORDS, (kind, pitches.words(body))
        assert pitches.REASON_PRODUCT[kind] == "event_promo"


def test_sponsor_copy_has_no_count_line_and_leads_kids_first():
    """ROADMAP.md item 743."""
    assert "We list [N]" not in pitches.pitch("january") and "families in [Town] use" in pitches.pitch("january")
