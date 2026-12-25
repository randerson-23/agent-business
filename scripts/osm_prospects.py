"""Build OUTREACH_PROSPECTS.md from OpenStreetMap (ROADMAP.md item 306).

Run by .github/workflows/osm-prospects.yml on a GitHub runner (this sandbox
has no web access). One Overpass query per town for shops and eateries inside
the town's own `admin_level=8` boundary, written as one table per town:
name, category and website. No emails and no phone numbers, even when OSM
has them. A row with no website is marked "visit in person". Ordered by how
likely the category is to buy a holiday listing. Data (c) OpenStreetMap
contributors, ODbL; for outreach use only, never republished.
"""

from __future__ import annotations

import json
import re
import sys
from urllib.parse import quote_plus, urlparse
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

import pitches
import warm_prospects

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT / "OUTREACH_PROSPECTS.md"
LAST_GOOD_DIR = ROOT / "data" / "osm_last_good"
RETRY_DELAYS = (30, 120)  # seconds before the 2nd and 3rd attempt
TOWN_SPACING = 10  # seconds between town queries: Overpass rate-limits bursts
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "WithinTenBot/1.0 (+https://withintenmiles.com; outreach prospect list)"
TOWNS = ["Arlington Heights", "Des Plaines", "Elk Grove Village", "Mount Prospect", "Palatine", "Wheeling"]  # item 489 note: Elk Grove added with town six
STATE = "Illinois"  # Wheeling, WV and Palatine, TX exist too
MAX_ROWS_PER_TOWN = 80

# Highest holiday-buying first.
SHOP_ORDER = ["gift", "toys", "books", "florist", "jewelry", "boutique", "clothes", "chocolate", "confectionery", "bakery"]
AMENITY_ORDER = ["ice_cream", "cafe", "restaurant"]
CATEGORY_LABEL = {
    "gift": "Gift shop", "toys": "Toy shop", "books": "Bookshop", "florist": "Florist", "jewelry": "Jeweller",
    "boutique": "Boutique", "clothes": "Clothes", "chocolate": "Chocolate", "confectionery": "Sweets",
    "bakery": "Bakery", "ice_cream": "Ice cream", "cafe": "Cafe", "restaurant": "Restaurant",
}
# ROADMAP.md item 657: January's buyers. Fitness studios, swim and martial-arts
# schools, dance, music lessons and tutoring decide in December, so from Dec 1
# to Jan 31 they lead each town's list under their own heading; the rest of the
# year they follow the holiday categories.
JANUARY_ORDER = ["fitness_centre", "swimming", "martial_arts", "gymnastics", "climbing", "dance", "music_school", "language_school", "tutoring"]
CATEGORY_LABEL.update({
    "fitness_centre": "Fitness studio", "swimming": "Swim school", "martial_arts": "Martial arts", "gymnastics": "Gymnastics",
    "climbing": "Climbing gym", "dance": "Dance", "music_school": "Music lessons", "language_school": "Language school",
    "tutoring": "Tutoring",
})
JANUARY_HEADING = "New year, new class: pitch a Weekly Spot or the Starter 3 weeks for January"
SPORT_CATEGORY = {"swimming": "swimming", "martial_arts": "martial_arts", "karate": "martial_arts", "taekwondo": "martial_arts",
                  "judo": "martial_arts", "jiu-jitsu": "martial_arts", "gymnastics": "gymnastics", "climbing": "climbing"}
CATEGORY_LABEL["birthday_party"] = "Birthday parties"  # item 732
RANK = {key: i for i, key in enumerate(SHOP_ORDER + AMENITY_ORDER + JANUARY_ORDER + ["birthday_party"])}
BIRTHDAY_WHY = "Birthday parties: families plan a month out"


def birthday_category(tags: dict) -> str | None:
    """ROADMAP.md item 732: trampoline parks, indoor play, party shops, and
    event venues with "party" in the name. Year-round."""
    name = tags.get("name") or ""
    if tags.get("leisure") in ("trampoline_park", "indoor_play") or tags.get("shop") == "party":
        return "birthday_party"
    if tags.get("amenity") == "events_venue" and re.search(r"\bpart(?:y|ies)\b", name, re.IGNORECASE):
        return "birthday_party"
    return None


def january_season(now: datetime) -> bool:
    """Item 657: Dec 1 - Jan 31, when class and fitness businesses buy."""
    return now.month in (12, 1)


def _sport_category(tags: dict) -> str | None:
    for sport in str(tags.get("sport") or "").split(";"):
        cat = SPORT_CATEGORY.get(sport.strip().lower())
        if cat:
            return cat
    return None


# Item 659: an ambiguous OSM tag corrected by the business's own name.
NAME_CATEGORY = [
    (re.compile(r"\b(?:dance|dancing|beat|ballet|tap|hip ?hop)\b", re.IGNORECASE), "dance"),
    (re.compile(r"\b(?:karate|taekwondo|tae kwon do|jiu|jitsu|judo|kung fu|martial|mma|kickboxing)\b", re.IGNORECASE), "martial_arts"),
    (re.compile(r"\b(?:swim|swimming|aquatic|aquatics)\b", re.IGNORECASE), "swimming"),
    (re.compile(r"\b(?:music|piano|guitar|violin|drum|voice lessons)\b", re.IGNORECASE), "music_school"),
    (re.compile(r"\b(?:climb|climbing|boulder|bouldering|ascent)\b", re.IGNORECASE), "climbing"),
    (re.compile(r"\b(?:gymnastics|tumbling|cheer)\b", re.IGNORECASE), "gymnastics"),
]
# Item 659: a park district's or village's own pool or rec centre is not a prospect.
PUBLIC_OPERATOR = re.compile(r"\b(?:park district|village of|city of|school district|township|ymca)\b", re.IGNORECASE)
PUBLIC_SITE = re.compile(r"(?:^|\.)(?:[a-z]*pd|[a-z]*parks?|[a-z]*parkdistrict|[a-z]*\.gov)\.(?:org|com|us)$|\.gov$", re.IGNORECASE)


def january_category(tags: dict) -> str | None:
    """Item 657: the January category of an OSM element, or None. A sports
    centre counts only with a class-type sport (a park district's centre
    without one is not a prospect)."""
    leisure, amenity = tags.get("leisure"), tags.get("amenity")
    if leisure == "fitness_centre":
        return _sport_category(tags) or "fitness_centre"
    if leisure == "sports_centre":
        return _sport_category(tags)
    if leisure == "dance" or amenity == "dancing_school":
        return "dance"
    if amenity in ("music_school", "language_school"):
        return amenity
    if amenity == "prep_school" or tags.get("office") == "educational_institution":
        return "tutoring"
    return None


def build_query(town: str) -> str:
    shops = "|".join(SHOP_ORDER)
    amenities = "|".join(AMENITY_ORDER)
    return (
        "[out:json][timeout:60];\n"
        f'area["name"="{STATE}"]["admin_level"="4"]->.state;\n'
        f'area["name"="{town}"]["admin_level"="8"](area.state)->.town;\n'
        "(\n"
        f'  nwr["shop"~"^({shops})$"]["name"](area.town);\n'
        f'  nwr["amenity"~"^({amenities})$"]["name"](area.town);\n'
        '  nwr["leisure"~"^(fitness_centre|sports_centre|dance)$"]["name"](area.town);\n'  # item 657
        '  nwr["amenity"~"^(music_school|dancing_school|language_school|prep_school)$"]["name"](area.town);\n'
        '  nwr["office"="educational_institution"]["name"](area.town);\n'
        '  nwr["leisure"~"^(trampoline_park|indoor_play)$"]["name"](area.town);\n'  # item 732
        '  nwr["shop"="party"]["name"](area.town);\n'
        '  nwr["amenity"="events_venue"]["name"~"[Pp]art(y|ies)"](area.town);\n'
        ");\nout tags center;"
    )


def row_from_element(el: dict) -> dict | None:
    """One prospect row from an Overpass element; None when it has no name or
    a category we do not list. Website only: contact details are dropped."""
    tags = el.get("tags") or {}
    name = (tags.get("name") or "").strip()
    category = tags.get("shop") if tags.get("shop") in SHOP_ORDER else tags.get("amenity") if tags.get("amenity") in AMENITY_ORDER else (january_category(tags) or birthday_category(tags))
    if not name or category is None:
        return None
    website = (tags.get("website") or tags.get("contact:website") or tags.get("url") or "").strip()
    if website and not website.startswith(("http://", "https://")):
        website = "https://" + website
    row = {"name": name, "category": category, "website": website}
    if category in JANUARY_ORDER:  # item 659
        if PUBLIC_OPERATOR.search(f"{tags.get('operator') or ''} {name}") or PUBLIC_SITE.search(urlparse(website).hostname or ""):
            return None
        for pattern, fixed in NAME_CATEGORY:
            if pattern.search(name):
                row["category"] = fixed
                break
    brand = (tags.get("brand") or "").strip()
    if brand or tags.get("brand:wikidata"):  # item 659: a franchise location carries a required local budget
        row["brand"] = brand or name
        brand_site = (tags.get("brand:website") or "").strip()
        if brand_site and not brand_site.startswith(("http://", "https://")):
            brand_site = "https://" + brand_site
        if brand_site:
            row["brand_website"] = brand_site
    return row


FRANCHISE_BRANDS_PATH = ROOT / "config" / "franchise_brands.yaml"
FRANCHISE_WHY = "Franchise location: required local marketing budget"
CHAIN_WHY = "Chain studio: pitch the local manager; budgets are usually central"


def load_franchise_brands(path: Path | None = None) -> dict[str, list[str]]:
    """ROADMAP.md item 662: {"franchise": [...], "company_owned": [...]}, lower-cased names."""
    import yaml

    try:
        data = yaml.safe_load((path or FRANCHISE_BRANDS_PATH).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    out = {kind: [str(b.get("name") or "").strip().lower() for b in data.get(kind) or [] if isinstance(b, dict) and b.get("name")]
           for kind in ("franchise", "company_owned")}
    # Items 734/735: kids' brands, and national brands' promotions (never a warm host).
    out["kids"] = [str(b.get("name") or "").strip().lower() for kind in ("franchise", "company_owned") for b in data.get(kind) or []
                   if isinstance(b, dict) and b.get("name") and b.get("kids")]
    out["promo"] = [str(b).strip().lower() for b in data.get("promo_brands") or [] if str(b).strip()]
    return out


def chain_kind(row: dict, brands: dict[str, list[str]] | None = None) -> str | None:
    """Item 662: "franchise", "company_owned", "chain" (a brand tag only: no
    budget claim) or None for an independent business."""
    brands = load_franchise_brands() if brands is None else brands
    names = [n.lower() for n in (row.get("brand"), row.get("name")) if n]
    for kind in ("franchise", "company_owned"):
        if any(n.startswith(b) for n in names for b in brands.get(kind) or []):
            return kind
    return "chain" if row.get("brand") else None


def contact_cell(row: dict, town: str) -> str | None:
    """Item 659: where the owner writes to this business: its own site; for a
    franchise without one, the brand's site, or failing that a labelled web
    search for that location (never a guessed address); None when there is
    no way to reach it on the web."""
    if row.get("website"):
        return f"<{row['website']}>"
    if row.get("brand"):
        if row.get("brand_website"):
            return f"<{row['brand_website']}> (brand site: use its location finder for {town})"
        q = quote_plus(f"{row['brand']} {town} IL")
        return f"[search: {row['brand']} {town}](https://duckduckgo.com/?q={q})"
    return None


def rows_for_town(elements: list[dict]) -> list[dict]:
    seen, rows = set(), []
    for el in elements:
        row = row_from_element(el)
        key = (row["name"].lower(), row["category"]) if row else None
        if row and key not in seen:
            seen.add(key)
            rows.append(row)
    rows.sort(key=lambda r: (RANK[r["category"]], not r["website"], r["name"].lower()))
    return rows


SHORTLIST_HEADING = "## Send these ten this month"
SHORTLIST_SIZE, SHORTLIST_PER_TOWN = 10, 2
WEEKEND_SIGNAL_PATH = ROOT / "data" / "weekend_signal.json"
# Item 662: schools, churches and agencies are community hosts, never sales prospects.
COMMUNITY_HOST = re.compile(
    r"\b(?:immanuel|lutheran|catholic|methodist|presbyterian|baptist|episcopal|church|parish|chapel|ministr\w*|"
    r"st\.|saint|temple|synagogue|mosque|kindergarten|preschool|montessori|school|academy|park district|library|"
    r"boosters?|pta|pto|parent[- ]teacher|foundation|high school|alumni)\b",  # item 734: school groups
    re.IGNORECASE)
_NOT_A_PROSPECT = re.compile(r"\b(?:mall|shopping cent(?:er|re)|outlets?)\b", re.IGNORECASE)  # item 734: Woodfield Mall
KIDS_CATEGORIES = {"swimming", "martial_arts", "gymnastics", "dance", "music_school", "tutoring", "language_school"}  # item 735
ADULT_GYM_ROWS = 1  # item 735: at most one fitness_centre row in the ten


def town_counts(path: Path | None = None) -> dict[str, int]:
    """Item 662: this weekend's event count per town name, from the build's
    data/weekend_signal.json ({"region_counts": {"palatine-60067": 4, ...}})."""
    try:
        counts = json.loads((path or WEEKEND_SIGNAL_PATH).read_text(encoding="utf-8")).get("region_counts") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for town in TOWNS:
        slug = town.lower().replace(" ", "-")
        n = next((v for k, v in counts.items() if k.startswith(slug + "-")), None)
        if isinstance(n, int) and n > 0:
            out[town] = n
    return out


def _day_label(iso: str) -> str:
    d = datetime.fromisoformat(iso[:10])
    return f"{d.strftime('%a %b')} {d.day}"


def fill_pitch(product: str, name: str, town: str, count: int | None, event: str | None = None, event_date: str | None = None,
               today: datetime | None = None) -> str:
    """Item 662: the row's pitch with every [bracket] filled, ready to paste."""
    text = pitches.pitch(product)
    if event and event_date:
        when = _day_label(event_date)
        past = today is not None and event_date[:10] < today.strftime("%Y-%m-%d")
        text = text.replace("Your [event] on [date] could lead", f"Your next event, like {event} on {when}, could lead" if past
                            else f"Your {event} on {when} could lead")
    elif event:
        text = text.replace("Your [event] on [date] could lead", f"Your next {event} could lead")
    else:
        text = text.replace("Your [event] on [date] could lead", "Your next event could lead")
    if count and count >= MIN_COUNT_TO_QUOTE:
        text = text.replace("[N] things", f"{count} things")
    else:  # item 731: no small counts
        text = text.replace("This week we list [N] things to do in [Town], so first place matters.",
                            "It's the free weekly guide families in [Town] use, so first place matters.")
        text = re.sub(r"(?:: )?\[N\] things[^.]*\.", ".", text)
    for slot, value in (("[Your classes / your season]", "Your classes"), ("[Your shop / your season]", "Your shop"),
                        ("[your studio / your classes]", "your classes"), ("[a dentist / an agent / a mover]", "local services")):
        text = text.replace(slot, value)
    if product == "january":  # item 733: the price anchor, when config sets one
        anchor = price_anchor()
        if anchor:
            text = text.replace("\n\nReply ", f"\n\n{anchor}\n\nReply ", 1)
    return text.replace("[Business]", name).replace("[Town]", town)


def price_anchor() -> str | None:
    """Item 733: config/sponsors.yaml's price anchor with the live weekly price."""
    try:
        import yaml
        import build_digest
        cfg = yaml.safe_load((ROOT / "config" / "sponsors.yaml").read_text(encoding="utf-8")) or {}
        return build_digest.price_anchor_line(cfg, build_digest.current_list_size())
    except Exception:  # noqa: BLE001 - a pitch without the anchor is still a pitch
        return None


MIN_COUNT_TO_QUOTE = 10  # item 731: "we list 6 things" undersells; say what the guide is instead
EVENT_LEAD_DAYS = 7  # item 731: a pitch cites an event at least a week out
ADULT_HOST_SLOTS = 2  # item 731: bars, comedy clubs, karaoke
AGENCY_SOURCE = re.compile(r"\b(?:park district|library|village of|city of|school|district \d+|township|forest preserve)\b", re.IGNORECASE)  # item 737


def is_agency_host(host: dict) -> bool:
    """ROADMAP.md item 737: every event of the host comes from a park-district,
    library, village or school source (Twin Lakes' Winterfest, from Salt
    Creek): the agency is the host, not a business. A host with any event of
    unknown source is not judged an agency."""
    events = host.get("events") or []
    return bool(events) and all(AGENCY_SOURCE.search(str(e.get("source") or "")) for e in events)


def month_end(now: datetime):
    from datetime import date as _date, timedelta as _td
    first_next = _date(now.year + (now.month == 12), now.month % 12 + 1, 1)
    return first_next - _td(days=1)
_FAMILY_HOST_WORDS = re.compile(r"\b(?:famil(?:y|ies)|kids?|children|child|toddlers?|tweens?|teens?|youth|baby|babies|storytime|story time|"
                                r"camp|swim|dance class|lego|craft|puppet|magic|santa|parents?|mommy|daddy|preschool|junior)\b", re.IGNORECASE)


def is_family_host(host: dict) -> bool:
    """ROADMAP.md item 731: a warm host with at least one family event (a kid
    tag from the shared tagger, or a family word in the title)."""
    from tagging import infer_tags
    for ev in host.get("events") or []:
        title = ev.get("title") or ""
        if _FAMILY_HOST_WORDS.search(title) or {"kid_friendly", "toddler", "elementary"} & set(infer_tags(title)):
            return True
    return False


def upcoming_event(host: dict, now: datetime, lead_days: int = EVENT_LEAD_DAYS) -> dict | None:
    """Item 731: the host's next event at least `lead_days` after the build."""
    cutoff = (now.date() if hasattr(now, "date") else now).toordinal() + lead_days
    future = [e for e in host.get("events") or [] if e.get("date") and datetime.fromisoformat(e["date"][:10]).date().toordinal() >= cutoff]
    return min(future, key=lambda e: e["date"]) if future else None


def build_shortlist(towns: dict[str, list[dict] | None], warm: dict | None, now: datetime, past_hosts: list[dict] | None = None,
                    venue_keys: set[str] | None = None, counts: dict[str, int] | None = None,
                    brands: dict[str, list[str]] | None = None) -> list[dict]:
    """ROADMAP.md items 660/662: at most ten prospects, two per town, each
    with its reason and its pitch filled in. Businesses already hosting public
    events first (never a school, church or agency), then (Dec - Jan)
    franchise gyms and studios, independents with a website, and company-owned
    chain studios last; then past seasonal hosts."""
    counts = town_counts() if counts is None else counts
    brands = load_franchise_brands() if brands is None else brands
    picks: list[dict] = []
    per_town: dict[str, int] = {}
    seen: set[str] = set()

    def add(name: str, town: str, why: str, product: str, contact: str = "", event: str | None = None, event_date: str | None = None) -> None:
        key = warm_prospects.host_key(name)
        if len(picks) >= SHORTLIST_SIZE or per_town.get(town, 0) >= SHORTLIST_PER_TOWN or key in seen:
            return
        seen.add(key)
        per_town[town] = per_town.get(town, 0) + 1
        picks.append({"name": name, "town": town, "why": why, "product": product, "contact": contact,
                      "pitch": fill_pitch(product, name, town, counts.get(town), event, event_date, now)})

    venue_keys = venue_keys or set()
    promo = brands.get("promo") or []
    hosts = [(key, host) for key, host in sorted((warm or {}).items(), key=lambda kv: (-len(kv[1]["events"]), kv[1]["name"].lower()))
             if key not in venue_keys and not COMMUNITY_HOST.search(host["name"]) and not _NOT_A_PROSPECT.search(host["name"])
             and not any(host["name"].lower().startswith(b) for b in promo)
             and not is_agency_host(host)  # item 737
             and upcoming_event(host, now, 0)]  # item 734: a host with only past events isn't warm

    def add_host(host: dict) -> None:
        nxt = upcoming_event(host, now)  # items 731/734: only an event at least a week ahead is cited
        soon = upcoming_event(host, now, 0)
        add(host["name"], host["town"], f"Already hosts public events: next, {soon['title']} ({soon['date']})", "event_promo", "",
            warm_prospects.short_title(nxt["title"]) if nxt else None, nxt["date"] if nxt else None)

    owned = lambda h: chain_kind({"name": h["name"]}, brands) == "company_owned"  # noqa: E731  item 736
    family = sorted([h for _, h in hosts if is_family_host(h)], key=owned)
    adult = [h for _, h in hosts if not is_family_host(h) and upcoming_event(h, now)]  # item 737: a week out, as 734
    for host in family:  # item 731: family buyers first
        add_host(host)
    if january_season(now):
        order = {"franchise": 0, None: 1, "chain": 2, "company_owned": 3}
        jan = [(town, r) for town, rows in towns.items() for r in rows or [] if r["category"] in JANUARY_ORDER]
        kids_brands = brands.get("kids") or []

        def audience(r: dict) -> int:  # item 735: kids' programs, then climbing, then adult gyms
            names = [n.lower() for n in (r.get("brand"), r.get("name")) if n]
            if r["category"] in KIDS_CATEGORIES or any(n.startswith(b) for n in names for b in kids_brands):
                return 0
            return 1 if r["category"] == "climbing" else 2

        gyms = 0
        for town, r in sorted(jan, key=lambda tr: (audience(tr[1]), order[chain_kind(tr[1], brands)], not tr[1]["website"], RANK[tr[1]["category"]], tr[1]["name"].lower())):
            contact = contact_cell(r, town)
            if contact is None:
                continue
            if audience(r) == 2 and gyms >= ADULT_GYM_ROWS:
                continue
            kind = chain_kind(r, brands)
            why = FRANCHISE_WHY if kind == "franchise" else CHAIN_WHY if kind == "company_owned" else f"{CATEGORY_LABEL[r['category']]}: January sign-ups"
            n = len(picks)
            add(r["name"], town, why, "january", contact)
            if audience(r) == 2 and len(picks) > n:
                gyms += 1
    for town, rows in towns.items():  # item 732: one birthday venue where no January studio filled the pair
        if per_town.get(town, 0) >= SHORTLIST_PER_TOWN:
            continue
        for r in sorted([r for r in rows or [] if r["category"] == "birthday_party"], key=lambda r: (not r["website"], r["name"].lower())):
            contact = contact_cell(r, town)
            if contact is not None:
                add(r["name"], town, BIRTHDAY_WHY, "birthday", contact)
                break
    before = len(picks)
    for host in adult:  # item 731: adult-only hosts take at most two slots, after family and January rows
        if len(picks) - before >= ADULT_HOST_SLOTS:
            break
        add_host(host)
    for h in past_hosts or []:
        product = pitches.REASON_PRODUCT.get(h.get("reason") or "")
        if product == "holiday" and now.month not in (11, 12):  # item 737: no holiday listing after Dec 31
            continue
        if h.get("season_end"):  # item 737: a season ending inside the shortlist's month isn't pitched
            try:
                if datetime.fromisoformat(str(h["season_end"])[:10]).date() <= month_end(now):
                    continue
            except ValueError:
                pass
        if product and not COMMUNITY_HOST.search(h["name"]):
            add(h["name"], h["town"], (h.get("note") or h["reason"]).split(":")[0], product, "", h.get("event") or None)
    return picks


def render_shortlist(picks: list[dict]) -> list[str]:
    if not picks:
        return []
    lines = [SHORTLIST_HEADING, "",
             f"At most {SHORTLIST_SIZE}, two per town, each with its reason and its email filled in, ready to paste "
             "(ROADMAP.md items 660, 662). The full lists are below.", "",
             "| # | Name | Town | Why | Pitch | Website |", "|---|---|---|---|---|---|"]
    for i, p in enumerate(picks, 1):
        lines.append(f"| {i} | {p['name'].replace('|', '/')} | {p['town']} | {p['why'].replace('|', '/')} | "
                     f"{pitches.PRODUCTS[p['product']][0]} | {p['contact'] or 'see the warm list below'} |")
    lines.append("")
    for i, p in enumerate(picks, 1):
        lines += [f"<details><summary>{i}. Email to {p['name'].replace('<', '')}</summary>", "", "```text", p["pitch"], "```", "", "</details>", ""]
    return lines


def render_markdown(towns: dict[str, list[dict] | None], now: datetime, warm: dict | None = None, stale: dict[str, str] | None = None) -> str:
    lines = [
        "# Outreach prospects (OpenStreetMap)",
        "",
        f"Generated {now.strftime('%Y-%m-%d')} by `scripts/osm_prospects.py` (ROADMAP.md item 306).",
        "",
        "> Data (c) OpenStreetMap contributors, available under the Open Database Licence (ODbL). "
        "**For outreach use only; never share or republish this file.** Names and websites only: "
        "no emails or phone numbers are kept, even where OSM has them. Order is the likelihood of "
        "buying a holiday listing (gifts, toys and books first, restaurants last); from Dec 1 to Jan 31, "
        "fitness, swim, dance, music and tutoring businesses lead each town (item 657). OSM coverage is "
        "volunteer-made: treat a missing shop as unknown, not as closed, and check the business's own "
        "site or a visit before writing to it.",
        "",
    ]
    past = warm_prospects.load_past_hosts() if warm is not None else []
    lines += render_shortlist(build_shortlist(towns, warm, now, past, warm_prospects.venue_source_keys() if warm is not None else set()))  # item 660
    if warm is not None:  # item 387: hosts already running public events lead the file
        lines += warm_prospects.render_section(warm, warm_prospects.venue_source_keys())
    for town, rows in towns.items():
        if warm and rows is not None:  # a business already listed as warm is not repeated below
            rows = [r for r in rows if warm_prospects.host_key(r["name"]) not in warm]
        lines += [f"## {town}", ""]
        if stale and town in stale:
            lines += [f"(from the {stale[town]} run; today's refresh failed)", ""]
        if rows is None:
            lines += ["The OpenStreetMap query for this town failed; re-run the workflow.", ""]
            continue
        if not rows:
            lines += ["Nothing came back for this town: OSM coverage is thin here. Use the downtown group's own member list instead.", ""]
            continue
        if len(rows) < 10:
            lines += [f"Only {len(rows)} named shops and eateries came back, so OSM coverage is thin. Do not treat this as the full list.", ""]
        no_contact: list[dict] = []  # item 659: no website and no brand: kept out of the tables
        if january_season(now):  # item 657: January's buyers first, under their own heading
            jan = [r for r in rows if r["category"] in JANUARY_ORDER]
            rows = [r for r in rows if r["category"] not in JANUARY_ORDER]
            if jan:
                # Item 659: franchise locations first (a required local marketing budget), then independents.
                brands = load_franchise_brands()
                order = {"franchise": 0, None: 1, "chain": 2, "company_owned": 3}  # item 662: franchises, independents, chains
                jan.sort(key=lambda r: (order[chain_kind(r, brands)], RANK[r["category"]], not r["website"], r["name"].lower()))
                lines += [f"### {JANUARY_HEADING}", "",
                          "Franchise locations lead: each owner is required to spend a local marketing budget, so a $25 Weekly Spot "
                          "or the Starter is an easy local line item. Company-owned chains come last: their budgets are usually central.", "",
                          "<details><summary>Pitch: New year, new class (copy, fill the [brackets])</summary>", "",
                          "```text", pitches.pitch("january"), "```", "", "</details>", "",
                          "| Name | Category | Website |", "|---|---|---|"]
                for r in jan[:MAX_ROWS_PER_TOWN]:
                    site = contact_cell(r, town)
                    if site is None:
                        no_contact.append(r)
                        continue
                    kind = chain_kind(r, brands)
                    label = CATEGORY_LABEL[r["category"]] + (" · Franchise: required local marketing budget" if kind == "franchise"
                                                             else " · Chain studio: pitch the local manager" if kind == "company_owned" else "")
                    lines.append(f"| {r['name'].replace('|', '/')} | {label} | {site} |")
                lines += ["", "### Holiday and year-round buyers", ""]
        shown = rows[:MAX_ROWS_PER_TOWN]
        lines += ["| Name | Category | Website |", "|---|---|---|"]
        for r in shown:
            site = contact_cell(r, town)
            if site is None:
                no_contact.append(r)
                continue
            lines.append(f"| {r['name'].replace('|', '/')} | {CATEGORY_LABEL[r['category']]} | {site} |")
        if len(rows) > len(shown):
            lines += ["", f"{len(rows) - len(shown)} more not shown (lower-priority categories)."]
        if no_contact:  # item 659: listed, folded away, for a visit or a look-up by hand
            names = ", ".join(f"{r['name'].replace('|', '/')} ({CATEGORY_LABEL[r['category']]})" for r in no_contact)
            lines += ["", f"<details><summary>No web contact found ({len(no_contact)})</summary>", "", names, "", "</details>"]
        lines.append("")
    lines += [
        "## Cross-check (not yet done)",
        "",
        "Item 306 asks for five names per town to be checked against the downtown groups' own pages. "
        "That needs live pages the build cannot read; do it by hand before relying on a town's list.",
        "",
    ]
    return "\n".join(lines)


def fetch_town(town: str, post=requests.post) -> list[dict] | None:
    try:
        resp = post(OVERPASS_URL, data={"data": build_query(town)}, headers={"User-Agent": USER_AGENT}, timeout=90)
        resp.raise_for_status()
        return rows_for_town(resp.json().get("elements") or [])
    except Exception as exc:  # noqa: BLE001 - a failed town is stated in the file, not hidden
        print(f"{town}: Overpass failed ({exc})")
        return None


def fetch_town_with_retry(town: str, post=requests.post, sleep=time.sleep) -> list[dict] | None:
    """Item 392: up to three attempts, waiting 30 s then 120 s between them."""
    rows = fetch_town(town, post)
    for delay in RETRY_DELAYS:
        if rows is not None:
            break
        sleep(delay)
        rows = fetch_town(town, post)
    return rows


def load_last_good(town: str, directory: Path = LAST_GOOD_DIR) -> dict | None:
    try:
        data = json.loads((directory / f"{town.lower().replace(' ', '-')}.json").read_text(encoding="utf-8"))
        return data if isinstance(data.get("rows"), list) and data.get("date") else None
    except (OSError, ValueError, AttributeError):
        return None


def save_last_good(town: str, rows: list[dict], today: str, directory: Path = LAST_GOOD_DIR) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{town.lower().replace(' ', '-')}.json").write_text(json.dumps({"date": today, "rows": rows}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def gather_towns(now: datetime, fetch=None, sleep=None, directory: Path | None = None) -> tuple[dict, dict]:
    """Each town's rows, a failed query falling back to that town's last good
    result (item 392). Returns (towns, stale), `stale` mapping a town shown from
    an earlier run to that run's date ("Oct 23")."""
    fetch = fetch or (lambda t: fetch_town_with_retry(t, sleep=sleep or time.sleep))
    sleep = sleep or time.sleep
    directory = directory or LAST_GOOD_DIR
    towns, stale = {}, {}
    for i, town in enumerate(TOWNS):
        if i:
            sleep(TOWN_SPACING)
        rows = fetch(town)
        if rows is not None:
            save_last_good(town, rows, now.strftime("%Y-%m-%d"), directory)
        else:
            previous = load_last_good(town, directory)
            if previous:
                rows = previous["rows"]
                day = datetime.fromisoformat(previous["date"])
                stale[town] = f"{day.strftime('%b')} {day.day}"
        towns[town] = rows
    return towns, stale


def main() -> int:
    now = datetime.now(timezone.utc)
    towns, stale = gather_towns(now)
    if all(rows is None for rows in towns.values()):
        print("Every Overpass query failed; leaving OUTREACH_PROSPECTS.md as it was.")
        return 1
    OUTPUT_PATH.write_text(render_markdown(towns, now, warm_prospects.load_registry(), stale), encoding="utf-8")
    print("Wrote", OUTPUT_PATH, {t: (len(r) if r is not None else None) for t, r in towns.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
