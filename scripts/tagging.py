"""Heuristic, best-effort tagging for events and evergreen items.

Same philosophy as fetchers.py: never fatal, never blocks the build. A
missing or wrong tag is a minor quality issue, not a bug - worst case an
event just doesn't show up under a filter it arguably belongs in.

Curated content (evergreen entries in config/regions/*.yaml) can set tags
explicitly; fetched events get tags inferred from their title+detail text.
"""
from __future__ import annotations

import re as _re
from datetime import date as _date

# Order matters only for readability; a piece of text can match many tags.
# Keep keywords lowercase - matching is done against lowercased text.
TAG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "kid_friendly": (
        # " kid " (not bare "kid"), same substring-false-positive fix as
        # "art"/"hall"/"pup" below - unpadded, "kid" is a literal prefix
        # of "kidney", so a real fetched title ("Kidney Foundation Walk")
        # was tagging as kid-friendly. "kids" (plural, below) already
        # covers the far more common phrasing ("Kids' Night", "Kids Fun
        # Run") without this risk, since no common word is "kids" + more
        # letters the way "kidney" extends "kid".
        " kid ", "kids", "child", "children", "family", "toddler", "preschool",
        "storytime", "story time", "youth", "playgroup", "craft",
        "decorating", " lego",  # ROADMAP.md item 674: when no adult age is stated
    ),
    "dog_friendly": (
        # " pup " (not bare "pup") - unpadded, "pup" is a literal prefix
        # of "puppet"/"puppetry", so a library puppet show (a genuinely
        # common, non-dog kids' program) was tagging as dog-friendly.
        # "puppy" (below) already covers the common phrasing.
        "dog", "dogs", " pup ", "puppy", "canine", "pet friendly", "pet-friendly",
    ),
    # Item 728: bare " free " is gone ("Crawlers are free" on a paid party); see _FREE_ADMISSION.
    "free": ("free admission", "free event", "no cost", "no charge"),
    "indoor": (
        # " hall " (not bare "hall") - unpadded, "hall" is a literal
        # prefix of "Halloween", so any Halloween event (usually an
        # outdoor parade or trick-or-treat, the opposite of indoor) was
        # tagging as indoor purely from that substring.
        "library", "indoor", "museum", "theater", "theatre", "gym", " hall ",
        "performing arts center", "performing arts centre", "auditorium",  # item 596
    ),
    "outdoor": (
        "outdoor", "trail", "farmers market", "festival", "parade",
        "concert in the park", "5k", "fireworks",
    ),
    "food": ("food", "tasting", "restaurant", "brewery", "bakery", "farmers market"),
    # ROADMAP.md item 442: volunteering and service-hour sessions.
    "volunteer": ("volunteer", "service hours"),
    "art_culture": (
        # " art" (leading space only, no trailing space needed) - unpadded,
        # "art" is a literal substring of "party"/"smart"/"start"/
        # "apartment"/"heart"/"chart"/"depart" (any word with "art"
        # preceded by a letter), so common event titles like "Block
        # Party" were tagging as arts & culture. Leading-space-only still
        # matches "arts", "artist", "artistic", "artwork" - only a word
        # that *starts* with "art" should match, and none of those false
        # positives do.
        " art", "museum", "gallery", "concert", "music", "theater", "theatre", "exhibit",
    ),
    # Age bands, orthogonal to kid_friendly (which stays the broad 0-17
    # umbrella) - ROADMAP.md Phase 11 #45. "Kid-friendly" spans a 17-year
    # range; Red Tricycle's flagship improvement on acquisition by
    # Tinybeans was personalizing by a child's actual age, not just a
    # blanket "family" flag. A single event can match more than one band
    # (rare but real, e.g. a mixed-age storytime) - not deduplicated,
    # same as every other tag here.
    "toddler": (
        # " baby " (not bare "baby") - unpadded, "baby" is a literal
        # prefix of "babysitting"/"babysitter"/"babysit", so a real,
        # common library/park district program ("Babysitting Basics
        # Certification Course", usually aimed at tweens/teens learning
        # to care for younger kids, not the toddlers themselves) was
        # tagging as a toddler event purely from that substring. "babies"
        # (plural, below) already covers the common phrasing without
        # this risk - no common word is "babies" + more letters.
        "toddler", " baby ", "babies", "infant", "little ones", "ages 0-2", "ages 1-3", "ages 2-3",
    ),
    "elementary": (
        "elementary", "school age", "school-age", "kindergarten", "grade school",
        "ages 5-10", "ages 6-10", "grades k-5",
    ),
    "teen": (
        # Bare "teen"/"tween" are padded with spaces, same trick as
        # "free" above - unpadded they're substrings of number words
        # (thir-TEEN, four-TEEN, be-TWEEN), a real false-positive risk
        # any event description mentioning a headcount would hit. Their
        # plural/derived forms don't have this problem (no word ends in
        # "-teens" or "-tweens"), so those stay unpadded.
        " teen ", "teens", "teenager", " tween ", "tweens", "middle school",
        "high school", "young adult", "grades 6-12",
    ),
}

# Display metadata for rendering filter chips/badges - label, emoji, and a
# `hue` naming one of the badge color variants defined in the page CSS
# (--hue-<name> custom properties), kept separate from the matching
# keywords above so wording/styling can change freely without touching
# the inference logic.
TAG_DISPLAY: dict[str, dict[str, str]] = {
    "kid_friendly": {"label": "Kid-friendly", "emoji": "🧒", "hue": "pink"},
    "dog_friendly": {"label": "Dog-friendly", "emoji": "🐕", "hue": "amber"},
    "free": {"label": "Free", "emoji": "💵", "hue": "green"},
    "indoor": {"label": "Indoor", "emoji": "🏠", "hue": "blue"},
    "outdoor": {"label": "Outdoor", "emoji": "🌳", "hue": "teal"},
    "food": {"label": "Food & drink", "emoji": "🍽️", "hue": "orange"},
    "volunteer": {"label": "Volunteer", "emoji": "🤝", "hue": "amber"},
    "art_culture": {"label": "Arts & culture", "emoji": "🎨", "hue": "purple"},
    "toddler": {"label": "Toddler", "emoji": "👶", "hue": "lime"},
    "elementary": {"label": "Elementary age", "emoji": "🎒", "hue": "cyan"},
    "teen": {"label": "Teen", "emoji": "🧑", "hue": "indigo"},
    "sensory_friendly": {"label": "Sensory-friendly", "emoji": "🌿", "hue": "teal"},
}

# ROADMAP.md item 502: sessions the organiser describes as sensory-friendly.
# Bare "sensory" is not enough (a toddler "sensory play" class is the opposite),
# and "calm" counts only alongside "sensory".
SENSORY_FRIENDLY = _re.compile(
    r"sensory[- ]friendly|sensory[- ]inclusive|sensory storytime|sensory story time|quiet hours?|low[- ]sensory|"
    r"autism[- ]friendly|neurodivergent|neurodiverse|gentle (?:greeting with )?santa|gentle santa",
    _re.IGNORECASE,
)
_CALM_SENSORY = _re.compile(r"\bcalm\b.*\bsensory\b|\bsensory\b.*\bcalm\b", _re.IGNORECASE | _re.DOTALL)


_NOT_A_KIDS_CRAFT = _re.compile(r"hand-?craft(?:ed)?|craft (?:beer|cocktail|brew|spirit|distill)\w*")
ADULT_SIGNALS: tuple[str, ...] = (
    "21+", "ages 21", "speakeasy", "bourbon", "cocktail", "wine tasting", "beer tasting",
    "brewery", "happy hour", "bar crawl", "adults only",
    # ROADMAP.md item 610: a stated adult rating ("Recommended for ages 17+").
    "17+", "18+", "ages 17", "ages 18", "adult language", "innuendo", "mature audiences", "mature content",
    # ROADMAP.md item 766: description phrases that mark an adult event.
    "open bar", "cash bar", "champagne toast", "21 and over", "must be 21", "id required",
)
# Item 766: the same signals, for the family test of titles and descriptions.
ADULT_TEXT = _re.compile(r"21\s*\+|\b21 and over\b|\bmust be 21\b|\bages? 21\b|\bopen bar\b|\bcash bar\b|\bchampagne toast\b|"
                         r"\bid required\b|\bcocktails?\b|\bwine tasting\b|\bbeer tasting\b|\bhappy hour\b|\bbar crawl\b|\badults only\b|\bspeakeasy\b|\bbourbon\b",
                         _re.IGNORECASE)


# ROADMAP.md item 354: "park" means a place outdoors only as a word of its own,
# never "Park District", "Park Ridge", "parking", "parker" or "parkway".
_OUTDOOR_PARK = _re.compile(r"(?<![a-z])park(?![a-z])(?!\s+(?:district|ridge|avenue|ave\b|street|st\b|road|rd\b|place|plaza))")


_INDOOR_VENUE = _re.compile(r"performing arts cent(?:er|re)|auditorium|\blibrary\b|\btheat(?:er|re)\b|\bgym(?:nasium)?\b|\bconcert hall\b|\bball ?room\b|\bfieldhouse\b")


# ROADMAP.md item 728: "free" only when the event itself is: admission phrases,
# "this event is free", or a title/description that starts "Free ". A qualifier
# ("crawlers are free", "children under 2 free", "members are free") is not.
_FREE_ADMISSION = _re.compile(
    r"\bfree for all\b|\bfree and open to\b|\bfree to attend\b|\badmission is free\b|\bfree of charge\b|\bfree (?:admission|entry)\b|"
    r"\b(?:this|the|our|it|it's|its)\s+(?:event|program|programme|class|show|concert|party|workshop|session|festival|market|movie|activity|storytime)?\s*(?:is|are)\s+(?:always\s+)?free\b|"
    r"\bit'?s free\b|\b(?:events?|programs?|classes|activities) (?:is|are) free\b",
    _re.IGNORECASE,
)


def is_free_event(*text_parts: str) -> bool:
    """Item 728: the event is free, by an admission phrase or a leading "Free "."""
    parts = [p for p in text_parts if p]
    if any(p.lstrip().lower().startswith("free ") for p in parts):
        return True
    return bool(_FREE_ADMISSION.search(" ".join(parts)))


# ROADMAP.md item 751: kids' franchise names in a title mean kid-friendly (titles
# only, whole words); an adult signal still wins.
_KIDS_FRANCHISE = _re.compile(
    r"\b(?:paw patrol|bluey|pj masks|peppa|pete the cat|dr\.? seuss|lorax|lego|pok[eé]mon|minecraft|mario|"
    r"disney|pixar|sesame|daniel tiger)\b", _re.IGNORECASE)
_ADULT_TITLE = _re.compile(r"\b21\s*\+|\btrivia night\b|\badults?\b|\bbeer\b|\bwine\b|\bcocktails?\b", _re.IGNORECASE)


def infer_tags(*text_parts: str, section: str = "") -> list[str]:
    """Infer tags from the title and description (`text_parts`), plus the
    source's section name (`section`) for every tag except "outdoor": a
    section called "Park District Events" says where the listing came from,
    not that the event is outdoors (item 354).

    Returns a sorted list of tag ids for stable output/testing.
    """
    text = " " + " ".join(p for p in text_parts if p).lower() + " "
    haystack = " " + " ".join(p for p in (*text_parts, section) if p).lower() + " "
    if not haystack.strip():
        return []
    # ROADMAP.md item 333: "craft" in a drinks sense is not a kids' craft.
    kid_haystack = _NOT_A_KIDS_CRAFT.sub(" ", haystack)
    matched = set()
    for tag, keywords in TAG_KEYWORDS.items():
        hay = kid_haystack if tag == "kid_friendly" else text if tag == "outdoor" else haystack
        if any(keyword in hay for keyword in keywords) or (tag == "outdoor" and _OUTDOOR_PARK.search(text)):
            matched.add(tag)
    if is_free_event(*text_parts):  # item 728
        matched.add("free")
    title = text_parts[0] if text_parts else ""
    if title and _KIDS_FRANCHISE.search(title) and not _ADULT_TITLE.search(title):  # item 751
        matched.add("kid_friendly")
    if SENSORY_FRIENDLY.search(text) or _CALM_SENSORY.search(text):  # item 502
        matched.add("sensory_friendly")
    # ROADMAP.md item 596: a named indoor venue beats a loose outdoor word
    # ("The Festival Chorus ... at the Performing Arts Center"); only the
    # word "outdoor(s)" itself keeps the tag.
    if "outdoor" in matched and _INDOOR_VENUE.search(text) and "outdoor" not in text:
        matched.discard("outdoor")
    # ROADMAP.md item 674: a stated age or grade range decides: kid-friendly when
    # it starts at 12 or younger ("Ages 3-12", "ages 5 and older"), never when it
    # starts at 13 or older ("Recommended ages 16+", item 610). Without one, "all
    # ages", "families" or "with a caregiver" say kid-friendly, and a programme
    # "for adults" says not.
    youngest = stated_youngest_age(text)
    if youngest is not None:
        if youngest <= 12:
            matched.add("kid_friendly")
        else:
            matched.discard("kid_friendly")
    elif _ALL_AGES.search(text):
        matched.add("kid_friendly")
    elif _FOR_ADULTS.search(text):
        matched.discard("kid_friendly")
    # An adult signal only ever removes the kid-friendly tag.
    if "kid_friendly" in matched and any(signal in haystack for signal in ADULT_SIGNALS):
        matched.discard("kid_friendly")
    return sorted(matched)


_AGE_FROM = _re.compile(r"\bages?\s*:?\s*(\d{1,2})(?=\s*(?:[-\u2013\u2014]|to\b|\+|and\b|&|or\b|years?\b|yrs?\b|\)|,|\.|\s|$))", _re.IGNORECASE)
_GRADE_FROM = _re.compile(r"\bgrades?\s*:?\s*(pre-?k|k|kindergarten|\d{1,2})(?:st|nd|rd|th)?\b", _re.IGNORECASE)
_ALL_AGES = _re.compile(r"\ball[- ]ages\b|\bfamilies\b|\bfamily[- ]friendly\b|\bwith (?:a |an |their )?(?:caregiver|parent|grown[- ]?up|adult)\b", _re.IGNORECASE)
_FOR_ADULTS = _re.compile(r"\b(?:for|just for|adults? only)\s+adults?\b|^\s*adults?\b|\badult (?:program|class|coloring|craft|book club|workshop)", _re.IGNORECASE)


def stated_youngest_age(text: str) -> int | None:
    """Item 674: the youngest age an event's text states ("Ages 3-12" -> 3,
    "ages 5 and older" -> 5, "grades K-5" -> 5, "Recommended ages 16+" -> 16),
    or None when it states none. A grade counts as its usual age (grade + 5)."""
    ages = [int(m.group(1)) for m in _AGE_FROM.finditer(text or "")]
    for m in _GRADE_FROM.finditer(text or ""):
        g = m.group(1).lower()
        ages.append(4 if g.startswith("pre") else 5 if g in ("k", "kindergarten") else int(g) + 5)
    return min(ages) if ages else None


# A real thing worth knowing about, but not something to plan an outing
# around - a school half-day, a holiday trash-pickup shift, an office
# closure (ROADMAP.md Phase 11 #90, found from a real send: the subject
# line advertised "Half-Day Student Attendance" as if it were an event).
# Deliberately specific phrases, not a bare "holiday" or "closing" -
# either would misclassify a real event like a "Holiday Craft Fair" or a
# seasonal exhibit's "closing weekend".
INFORMATIONAL_KEYWORDS: tuple[str, ...] = (
    "no school", "half day", "half-day", "early dismissal", "institute day",
    "e-learning day", "remote learning day", "no refuse collection",
    "trash pickup", "recycling pickup", "office closed", "village hall closed",
    "closed for the holiday", "school closed", "schools closed",
)


# ROADMAP.md item 541: a listing that announces registration rather than an
# outing ("Youth Services Registration for December Programs", "Registration
# opens", "Sign up for ...", "Registration deadline"). "Registration-free" and
# "no registration" never match.
REGISTRATION_NOTICE = _re.compile(
    r"(?<![-\w])registration(?:\s+(?:for|opens?|begins?|deadline|is\s+open|now\s+open)\b|\s*$)|^\s*sign[- ]?ups?\s+(?:for|opens?|begins?)\b|\bsign[- ]?ups?\s+(?:open|begin)s?\b",
    _re.IGNORECASE,
)


# ROADMAP.md item 636: park-district family dances (daddy-daughter around
# Valentine's weekend, mother-son in spring) register weeks ahead and sell out.
FAMILY_DANCE = _re.compile(
    r"\b(?:daddy|father|dad)(?:[- ]|\s*(?:&|and)\s*)daughter\b|\b(?:mother|mom|mommy)(?:[- ]|\s*(?:&|and)\s*)son\b"
    r"|\bfamily\s+dance\b|\bvalentine'?s?\s+dance\b|\bsweetheart(?:s)?\s+(?:dance|ball)\b",
    _re.IGNORECASE,
)


def is_family_dance(title: str | None) -> bool:
    return bool(title) and bool(FAMILY_DANCE.search(title))


def is_registration_notice(title: str | None) -> bool:
    if is_family_dance(title):  # item 636: "Daddy Daughter Dance - registration opens Jan 5" is the dance itself
        return False
    return bool(title) and bool(REGISTRATION_NOTICE.search(title)) and not _re.search(r"registration[- ]free|no registration", title, _re.IGNORECASE)


# ROADMAP.md item 558: an event held online, not a place to go. The title says
# VIRTUAL, Zoom, Webinar or "(virtual)/(online)", or starts with "Online"; or the
# description says it is held online or on Zoom. "Online registration" never counts.
_ONLINE_TITLE = _re.compile(r"\b(?:virtual|zoom|webinar)\b|\((?:virtual|online)\)|^\s*online\b", _re.IGNORECASE)
_ONLINE_DETAIL = _re.compile(r"\b(?:held|takes place|meets|hosted|presented)\s+(?:online|virtually|on zoom|via zoom)\b|\b(?:join|attend)\s+(?:us\s+)?(?:on|via)\s+zoom\b|^\s*(?:virtual|online) (?:event|program|class)\b", _re.IGNORECASE)


def is_online_event(title: str | None, detail: str | None = "") -> bool:
    if _ONLINE_TITLE.search(title or ""):
        return not _re.search(r"virtual reality|\bvr\b", title or "", _re.IGNORECASE)
    return bool(_ONLINE_DETAIL.search(detail or ""))


def is_informational(*text_parts: str) -> bool:
    """True for a school-closure/office-closure/no-collection notice - real
    content the D57-style school-calendar feed is deliberately not
    filtered out for (ROADMAP.md Phase 11's config comments call it "a
    real gap no local competitor covers"), but which must never headline
    a subject line or a weekend highlight the way an actual event does.
    """
    haystack = " " + " ".join(p for p in text_parts if p).lower() + " "
    return any(kw in haystack for kw in INFORMATIONAL_KEYWORDS)


def merge_default_tags(default_tags, inferred: list[str]) -> list[str]:
    """Merge a source-level `default_tags` list into the per-item inferred
    tags.

    Some venues' programming is uniformly one way - a shopping centre's
    community events are free, a library's are indoor - and a per-source
    default is more reliable than hoping each listing's wording happens to
    contain a matching keyword. Defaults only ever *add*: they never
    remove a tag the heuristic inferred, and the heuristic can still add
    others on top.

    Same fail-soft philosophy as the rest of this module: a non-list or
    empty value is simply ignored rather than raising.
    """
    if not default_tags or not isinstance(default_tags, (list, tuple)):
        return inferred
    merged = list(inferred)
    for tag in default_tags:
        if isinstance(tag, str) and tag and tag not in merged:
            merged.append(tag)
    return merged


def tag_display(tag_id: str) -> dict[str, str]:
    """Display metadata for a tag id, with a safe fallback for unknown tags
    (e.g. a manually curated tag in config that isn't in TAG_DISPLAY yet).
    """
    return TAG_DISPLAY.get(
        tag_id, {"label": tag_id.replace("_", " ").title(), "emoji": "🏷️", "hue": "gray"}
    )


# ROADMAP.md item 327: a registration-opens date, only from explicit phrases.
_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True)) + "|" + "|".join(m[:3] for m in _MONTHS if m != "may") + "|sept"
_DATE_RE = rf"(?:(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)[a-z]*\.?,?\s+)?({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?"
_REGISTRATION_PHRASES = (
    r"registration\s*(?:is\s+)?(?:required\s*[,;:.-]?\s*)?(?:begin|begins|beginning|opens|open|starts|start|starting)\s+(?:on\s+)?",
    r"sign[- ]?ups?\s+(?:begin|begins|beginning|opens|open|starts|start|starting)\s+(?:on\s+)?",
    r"register(?:ing)?\s+(?:begins|beginning|opens|starts|starting)\s+(?:on\s+)?",
)
_REGISTRATION_RE = _re.compile("(?:" + "|".join(_REGISTRATION_PHRASES) + ")" + _DATE_RE, _re.IGNORECASE)


_DEADLINE_PHRASES = (
    r"register\s+by\s+",
    r"registration\s+(?:deadline\s*(?:is\s*)?[:,-]?\s*|closes\s+(?:on\s+)?|ends\s+(?:on\s+)?)",
    r"last\s+day\s+to\s+(?:register|sign\s+up)\s*(?:is\s*)?[:,-]?\s*",
)
_DEADLINE_RE = _re.compile("(?:" + "|".join(_DEADLINE_PHRASES) + ")" + _DATE_RE, _re.IGNORECASE)


def parse_registration_deadline(text: str | None, event_date: _date | None) -> _date | None:
    """ROADMAP.md item 636: the registration deadline, from "register by Jan
    30", "registration deadline: Jan 30" or "last day to register is Jan 30".
    Same rules as parse_registration_opens: one date, before the event."""
    return _single_date_before(_DEADLINE_RE, text, event_date)


def parse_registration_opens(text: str | None, event_date: _date | None) -> _date | None:
    """The date registration opens, from phrases like "registration begins
    October 21", "registration required, beginning Oct. 21st" or "sign up
    starting Oct 21". The year is the event's (or the year written). Only a
    date strictly earlier than the event is accepted; anything ambiguous or
    later is dropped, never guessed."""
    return _single_date_before(_REGISTRATION_RE, text, event_date)


def _single_date_before(pattern: "_re.Pattern[str]", text: str | None, event_date: _date | None) -> _date | None:
    if not text or event_date is None:
        return None
    found = set()
    for m in pattern.finditer(text):
        month = _MONTHS.get(m.group(1).lower()) or next((n for name, n in _MONTHS.items() if name.startswith(m.group(1).lower()[:3])), None)
        try:
            found.add(_date(int(m.group(3)) if m.group(3) else event_date.year, month, int(m.group(2))))
        except (ValueError, TypeError):
            continue
    if len(found) != 1:
        return None
    opens = found.pop()
    return opens if opens < event_date else None
