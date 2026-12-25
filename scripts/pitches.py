"""One short pitch per sponsor product (ROADMAP.md item 632).

Each pitch is under 150 words, opens with the buyer's own event or category,
gives one proof number (events listed in their town this week) and ends with
a single reply action. Placeholders in [brackets] are for the owner to fill
in their own email: the business, its event, the town and that week's count
from the town page. SPONSOR_KIT.md, /sponsor/'s "Copy a pitch" toggle and the
outreach files all use these same texts, so they cannot drift apart.
"""
from __future__ import annotations

MAX_WORDS = 150

PRODUCTS = {
    "event_promo": ("Event Promo", (
        "Hi [Business],\n\n"
        "Your [event] on [date] could lead [Town]'s section of Within Ten, the free weekly guide to what's on "
        "within ten miles. This week we list [N] things to do in [Town], so first place matters.\n\n"
        "An Event Promo puts your event first on the [Town] page and in Thursday morning's email, labelled "
        "\"Presented by [Business]\", until the day itself. It's $20, and while our founding offer lasts your "
        "first one is free.\n\n"
        "Reply \"yes\" with the link you want it to open, and I'll set it up."
    )),
    "starter": ("Starter: 3 weeks", (
        "Hi [Business],\n\n"
        "Families in [Town] plan their weekends from Within Ten, the free weekly guide to what's on within ten "
        "miles: [N] things to do there this week. [Your classes / your season] fit right next to them.\n\n"
        "The Starter is three Weekly Spots in a row: your name, two sentences and a link at the top of each "
        "Thursday issue, at 10% off the weekly rate. Three weeks is long enough to see which clicks it brings.\n\n"
        "Reply with the week you'd like to start, and I'll send the details."
    )),
    "weekly_spot": ("Weekly Spot", (
        "Hi [Business],\n\n"
        "[Your shop / your season] is exactly what families in [Town] look for on a weekend. Within Ten, the free "
        "weekly guide to what's on within ten miles, lists [N] things to do there this week.\n\n"
        "A Weekly Spot puts your name, two sentences and a link at the top of one Thursday issue. No contract: "
        "book one week and see.\n\n"
        "Reply with the week you want, and I'll hold it."
    )),
    # ROADMAP.md item 732: birthday-party venues, year-round.
    "birthday": ("Weekly Spot: birthdays", (
        "Hi [Business],\n\n"
        "Families plan birthdays a month out. A month of Weekly Spots puts [Business] in front of them: your name, "
        "two sentences and a link at the top of each Thursday issue of Within Ten, the free weekly guide to what's "
        "on within ten miles: [N] things to do in [Town] this week.\n\n"
        "No contract: book four weeks and see which clicks they bring.\n\n"
        "Reply with the week you'd like to start, and I'll hold it."
    )),
    "holiday": ("Holiday listing", (
        "Hi [Business],\n\n"
        "Families in [Town] are planning December now, and Within Ten's [Town] holiday page lists the tree "
        "lightings, markets and Santa visits they're looking for: [N] things this week.\n\n"
        "A holiday listing adds your shop under them: name, one line, address and link, live through Dec 31.\n\n"
        "Reply with the line you'd like, and I'll put it up."
    )),
    "welcome": ("Welcome sponsor", (
        "Hi [Business],\n\n"
        "New families in [Town] find Within Ten's New to Town guide when they search for refuse pickup, library "
        "cards and school districts. They're choosing [a dentist / an agent / a mover] in the same weeks.\n\n"
        "The Welcome sponsor puts \"Welcome to [Town], from [Business]\" on that guide: your name, one line and "
        "a link, one business per town, $150 a quarter. Within Ten lists [N] things to do in [Town] this week, "
        "so the guide stays current.\n\n"
        "Reply \"yes\", and I'll check that [Town] is still open."
    )),
    "january": ("New year, new class", (
        "Hi [Business],\n\n"
        "January is when [Town] families sign up for something new, and Within Ten's January issues carry a "
        "\"Start something new\" block of programs starting soon. It's the free weekly guide families in [Town] use.\n\n"
        "A Weekly Spot or the three-week Starter puts [your studio / your classes] at the top of those Thursday "
        "issues, with a link to your schedule, while families are choosing.\n\n"
        "Reply with your first January session, and I'll set it up."
    )),
}

# Item 632: which pitch fits a prospect's reason (config/past_hosts.yaml notes,
# config/seasonal_candidates.yaml warm_reason, and the outreach batch's kinds).
REASON_PRODUCT = {
    "santa_host_past": "event_promo", "santa_host_2025": "event_promo", "fair_organiser_2026": "event_promo",
    "warm": "event_promo", "fair": "event_promo", "venue": "event_promo",
    "holiday_attraction": "weekly_spot", "winter_attraction": "weekly_spot",
    "business_association": "holiday", "camp_provider": "starter",
    "new_mover_advertiser": "welcome", "january_class": "january", "birthday_party": "birthday",
}


def words(text: str) -> int:
    return len(text.split())


def pitch(product: str) -> str:
    return PRODUCTS[product][1]


def for_reason(reason: str) -> tuple[str, str] | None:
    """(product name, pitch) for a prospect's reason, or None when none fits."""
    product = REASON_PRODUCT.get(reason)
    return (PRODUCTS[product][0], PRODUCTS[product][1]) if product else None


def kit_markdown() -> str:
    """The SPONSOR_KIT.md section, written from the same texts."""
    lines = ["## Pitches (copy into your own emails)", "",
             "One per product, each under 150 words (ROADMAP.md item 632). Fill the [brackets]: the business, its event, "
             "the town and that town's count from its page this week. Generated from `scripts/pitches.py`; edit there.", ""]
    for _key, (name, text) in PRODUCTS.items():
        lines += [f"### {name}", "", "```text", text, "```", ""]
    return "\n".join(lines)
