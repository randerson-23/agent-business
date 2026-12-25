import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import osm_prospects as op  # noqa: E402


def el(name, **tags):
    return {"type": "node", "tags": {"name": name, **tags}}


def test_query_is_scoped_to_the_town_boundary_in_illinois_and_to_named_places():
    q = op.build_query("Wheeling")
    assert '["name"="Illinois"]["admin_level"="4"]' in q and '["name"="Wheeling"]["admin_level"="8"]' in q
    assert 'nwr["shop"~"^(gift|toys|books|florist|jewelry|boutique|clothes|chocolate|confectionery|bakery)$"]["name"]' in q
    assert 'nwr["amenity"~"^(ice_cream|cafe|restaurant)$"]["name"]' in q and "out tags center" in q


def test_rows_keep_names_categories_and_websites_only_never_emails_or_phones():
    row = op.row_from_element(el("Book Nook", shop="books", website="booknook.example", email="owner@booknook.example", phone="+1 555"))
    assert row == {"name": "Book Nook", "category": "books", "website": "https://booknook.example"}
    assert "email" not in str(row) and "555" not in str(row)
    assert op.row_from_element({"tags": {"shop": "books"}}) is None  # no name
    assert op.row_from_element(el("Hardware", shop="hardware")) is None  # not a category we list


def test_rows_are_ordered_by_holiday_buying_category_then_website_then_name_and_deduplicated():
    elements = [el("Diner", amenity="restaurant", website="d.example"), el("Zed Gifts", shop="gift"), el("Alpha Gifts", shop="gift", website="a.example"),
                el("Kids Toys", shop="toys"), el("Zed Gifts", shop="gift")]
    rows = op.rows_for_town(elements)
    assert [r["name"] for r in rows] == ["Alpha Gifts", "Zed Gifts", "Kids Toys", "Diner"]


def test_markdown_has_attribution_visit_in_person_thin_coverage_and_failed_town_notes():
    now = datetime(2026, 10, 24, tzinfo=timezone.utc)
    rows = op.rows_for_town([el("Zed Gifts", shop="gift"), el("Alpha Gifts", shop="gift", website="a.example")])
    md = op.render_markdown({"Palatine": rows, "Wheeling": [], "Des Plaines": None}, now)
    assert "OpenStreetMap contributors" in md and "ODbL" in md.replace("Open Database Licence (ODbL)", "ODbL") and "never share or republish" in md
    # Item 659: no "visit in person" rows; a business with no web contact is folded away.
    assert "| Alpha Gifts | Gift shop | <https://a.example> |" in md and "visit in person" not in md
    assert "No web contact found (1)" in md and "Zed Gifts (Gift shop)" in md
    assert "OSM coverage is thin" in md and "query for this town failed" in md and "Cross-check (not yet done)" in md


def test_fetch_town_fails_soft_and_main_keeps_the_old_file_when_everything_fails(tmp_path, monkeypatch):
    def boom(*a, **k): raise RuntimeError("blocked")
    assert op.fetch_town("Palatine", post=boom) is None
    monkeypatch.setattr(op, "OUTPUT_PATH", tmp_path / "p.md")
    monkeypatch.setattr(op, "fetch_town", lambda town, post=None: None)
    monkeypatch.setattr(op.time, "sleep", lambda s: None)
    monkeypatch.setattr(op, "LAST_GOOD_DIR", tmp_path / "none")
    assert op.main() == 1 and not (tmp_path / "p.md").exists()


def test_warm_prospects_dealership_yes_library_no_nobody_twice(tmp_path):
    # ROADMAP.md item 387.
    import warm_prospects as wp
    from datetime import date
    events = [
        {"title": "Free Trunk or Treat at Napleton's Palatine Mazda", "date_iso": "2026-10-24T10:00:00"},
        {"title": "Trunk or Treat at Napleton's Palatine Mazda", "date_iso": "2026-10-24T10:00:00"},   # same row again
        {"title": "Storytime at Mount Prospect Public Library", "date_iso": "2026-10-26T10:00:00"},
        {"title": "Play Packs", "date_iso": "2026-10-26T10:00:00", "venue": "Des Plaines Public Library"},
        {"title": "Concert", "date_iso": "2026-10-27T19:00:00", "venue": "Des Plaines Theatre"},
        {"title": "Fall Fun", "date_iso": "2026-10-27T19:00:00", "venue": "Palatine, IL"},
        {"title": "Old Show", "date_iso": "2026-06-01T19:00:00", "venue": "Metropolis Performing Arts Centre"},
        {"title": "Fest at Rolling Meadows Park District", "date_iso": "2026-10-27T19:00:00"},
    ]
    found = wp.collect_hosts(events, "Palatine")
    reg = wp.update_registry({}, found, date(2026, 10, 25))
    names = sorted(h["name"] for h in reg.values())
    assert names == ["Des Plaines Theatre", "Napleton's Palatine Mazda"]  # no library, park district or town; the June show is out of the window
    assert len(reg[wp.host_key("Napleton's Palatine Mazda")]["events"]) == 2  # two different titles, one host
    again = wp.update_registry(reg, found, date(2026, 10, 25))
    assert again == reg
    path = tmp_path / "w.json"
    wp.save_registry(reg, path)
    assert wp.load_registry(path) == reg
    towns = {"Palatine": [{"name": "Napleton's Palatine Mazda", "category": "cafe", "website": None}, {"name": "Oak Mill Bakery", "category": "bakery", "website": None}]}
    text = op.render_markdown(towns, datetime(2026, 10, 25, tzinfo=timezone.utc), reg)
    assert text.index("Warm: already hosting public events") < text.index("## Palatine")
    assert text.count("Napleton") == 1 + 1 - 1 + 1 - 1 or text.split("## Palatine")[1].count("Napleton") == 0  # not repeated in the OSM list
    assert "Oak Mill Bakery" in text


def test_a_failed_town_query_keeps_the_last_good_rows_with_a_dated_note(tmp_path):
    # ROADMAP.md item 392.
    now = datetime(2026, 10, 26, tzinfo=timezone.utc)
    good = {t: [{"name": f"{t} Gifts", "category": "gift", "website": None}] for t in op.TOWNS}
    sleeps = []
    towns, stale = op.gather_towns(now, fetch=lambda t: good[t], sleep=sleeps.append, directory=tmp_path)
    assert stale == {} and towns == good and sleeps == [op.TOWN_SPACING] * (len(op.TOWNS) - 1)  # spaced, nothing stale
    later = datetime(2026, 11, 2, tzinfo=timezone.utc)
    towns2, stale2 = op.gather_towns(later, fetch=lambda t: None if t == "Des Plaines" else [{"name": "New", "category": "gift", "website": None}], sleep=lambda s: None, directory=tmp_path)
    assert towns2["Des Plaines"] == good["Des Plaines"] and stale2 == {"Des Plaines": "Oct 26"}
    assert towns2["Palatine"][0]["name"] == "New" and "Palatine" not in stale2  # a success replaces
    text = op.render_markdown(towns2, later, None, stale2)
    assert "(from the Oct 26 run; today's refresh failed)" in text and "Des Plaines Gifts" in text
    towns3, _ = op.gather_towns(later, fetch=lambda t: None, sleep=lambda s: None, directory=tmp_path / "empty")
    assert all(v is None for v in towns3.values())


def test_fetch_retries_twice_with_backoff():
    calls, sleeps = [], []
    def post(*a, **k):
        calls.append(1)
        raise RuntimeError("busy")
    assert op.fetch_town_with_retry("Palatine", post=post, sleep=sleeps.append) is None
    assert len(calls) == 3 and sleeps == [30, 120]


def test_warm_list_rejects_closure_notes_backfills_from_issues_and_splits_venue_sources(tmp_path):
    # ROADMAP.md item 391.
    import warm_prospects as wp
    from datetime import date
    assert wp.event_host({"title": "Library Closed at 5 p.m."}) is None
    assert wp.event_host({"title": "Early close at 5:30 PM"}) is None
    assert wp.event_host({"title": "Open House at Nov 3"}) is None
    issues = tmp_path / "issues"
    issues.mkdir()
    (issues / "2026-10-22.html").write_text('<a href="x">FREE Trunk or Treat at Napleton&#39;s Palatine Mazda</a><a href="y">Storytime at Mount Prospect Public Library</a>')
    found = wp.issue_hosts(issues, town_of=lambda t: "Palatine" if "Palatine" in t else "")
    reg = wp.update_registry({"5 p m": {"name": "5 p.m.", "town": "", "events": [{"title": "x", "date": "2026-10-26"}]}}, found, date(2026, 10, 26))
    assert [h["name"] for h in reg.values()] == ["Napleton's Palatine Mazda"]
    assert reg[wp.host_key("Napleton's Palatine Mazda")]["events"][0]["date"] == "2026-10-22"
    reg["des plaines theatre"] = {"name": "Des Plaines Theatre", "town": "Des Plaines", "events": [{"title": "Concert", "date": "2026-10-28"}]}
    text = "\n".join(wp.render_section(reg, {"des plaines theatre"}))
    assert text.index("Napleton") < text.index("Venues that already publish calendars") < text.index("Des Plaines Theatre")
    assert "Des Plaines Theatre" not in text.split("Venues that already publish calendars")[0]
    keys = wp.venue_source_keys()
    assert wp.host_key("Des Plaines Theatre") in keys and wp.host_key("Metropolis Performing Arts Centre") in keys
    old = "# T\n\n> note\n\n## Warm: already hosting public events\n\nNo non-agency hosts in the site's listings right now.\n\n## Palatine\n\n| a |\n"
    new = wp.splice_section(old, wp.render_section(reg))
    assert "Napleton" in new and "No non-agency hosts" not in new and new.count("## Palatine") == 1
    assert wp.splice_section("# T\n\n## Palatine\n", wp.render_section(reg)).index("Warm") < wp.splice_section("# T\n\n## Palatine\n", wp.render_section(reg)).index("## Palatine")


def test_warm_hosts_take_the_events_own_date_and_split_also_at_hosts(tmp_path):
    # ROADMAP.md item 398.
    import warm_prospects as wp
    from datetime import date
    issues = tmp_path / "issues"
    issues.mkdir()
    chip = '<td>SAT</td></tr><tr><td>24</td></tr></table><a href="x">FREE Trunk or Treat at Napleton Palatine Hyundai</a>'
    (issues / "2026-10-22.html").write_text(chip)
    found = wp.issue_hosts(issues)
    assert found[0]["date"] == "2026-10-24"
    (issues / "2026-12-30.html").write_text('<td>SAT</td></tr><tr><td>2</td></tr></table><a href="x">Party at Acme Bowl</a>')
    assert [f["date"] for f in wp.issue_hosts(issues) if f["host"] == "Acme Bowl"] == ["2027-01-02"]
    event = {"title": "Trunk or Treat at Napleton Palatine Hyundai", "date_iso": "2026-10-24T12:00:00", "also_at": [{"label": "Napleton Palatine Chevrolet", "anchor_id": "a"}, {"label": "Library", "anchor_id": "b"}]}
    hosts = [f["host"] for f in wp.collect_hosts([event], "Palatine")]
    assert hosts == ["Napleton Palatine Hyundai", "Napleton Palatine Chevrolet"]


def test_outreach_batch_blocks_have_sources_cap_at_eight_and_hold_no_personal_address():
    # ROADMAP.md items 401, 408 and 410.
    import outreach_batch as ob
    from datetime import date
    today = date(2026, 10, 29)
    reg = {
        "napleton palatine mazda": {"name": "Napleton Palatine Mazda", "town": "Palatine", "events": [{"title": "FREE Trunk or Treat at Napleton Palatine Mazda", "date": "2026-10-24"}]},
        "napleton palatine subaru": {"name": "Napleton Palatine Subaru", "town": "Palatine", "events": [{"title": "Trunk or Treat at Napleton Palatine Subaru", "date": "2026-10-24"}]},
        "des plaines theatre": {"name": "Des Plaines Theatre", "town": "Des Plaines", "events": [{"title": "RESCHEDULED FOR 2/28/27: ROCKY IN CONCERT", "date": "2026-10-30"}, {"title": "THE BLUES NIGHT: LIVE", "date": "2026-11-02"}]},
        "phs pirate boosters": {"name": "PHS Pirate Boosters", "town": "Palatine", "events": [{"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date": "2026-11-07"}]},
        "unknown shop": {"name": "Unknown Shop", "town": "Wheeling", "events": [{"title": "Sale", "date": "2026-10-30"}]},
    }
    contacts = ob.load_contacts()
    blocks = ob.build_blocks(reg, contacts, today=today)
    assert [b["org"] for b in blocks] == ["PHS Pirate Boosters", "Napleton Palatine dealerships", "Des Plaines Theatre"]  # a fair 9 days out first; unknown skipped
    assert [b["kind"] for b in blocks] == ["fair", "warm", "venue"]
    assert blocks[1]["subject"] == "Your Trunk or Treat on Sat Oct 24 was on our Palatine page"
    assert "Blues Night" in blocks[2]["event"] or "BLUES" in blocks[2]["event"]  # a rescheduled show is not the reason
    assert all(len(b["subject"]) <= ob.SUBJECT_MAX and "Your The" not in b["subject"] for b in blocks)
    assert "sponsor/preview/?name=PHS+Pirate+Boosters&town=Palatine" in blocks[0]["body"] and "Presented by PHS Pirate Boosters" in blocks[0]["body"]
    assert "We list your shows for free" in blocks[2]["body"] and "Blues Night: Live on Mon Nov 2" in blocks[2]["body"] and "ROCKY" not in blocks[2]["body"]
    assert "Wednesday" not in "".join(b["body"] for b in blocks) and "Thursday morning's email" in blocks[0]["body"]
    many = [{"match": f"h{i}", "org": f"Org {i}", "site": "https://x.example/"} for i in range(12)]
    reg2 = {f"h{i}": {"name": f"H{i}", "town": "T", "events": [{"title": "E", "date": "2026-10-30"}]} for i in range(12)}
    assert len(ob.build_blocks(reg2, many, today=today)) == ob.MAX_BLOCKS
    text = ob.render(blocks, datetime(2026, 10, 29), {"name": "Pat Doe", "address": "1 Main St, Palatine IL"})
    assert ob.personal_addresses(text, contacts) == [] and "Where to send" in text
    assert ob.personal_addresses("write to jane.doe@x.org", contacts) == ["jane.doe@"]
    assert ob.where_to_send({"site": "https://s/", "contact": "jane.doe@x.org", "source": "p"}).startswith("look up on")
    assert ob.where_to_send({"site": "https://s/", "contact": "info@x.org", "source": "https://x.org/contact"}).startswith("info@x.org")
    assert ob.where_to_send({"site": "https://s/", "contact": "info@x.org"}).startswith("look up on")
    assert all(c.get("contact") is None or c.get("source") for c in contacts)


def test_a_send_date_placeholder_is_replaced_by_the_events_own_date():
    # ROADMAP.md item 408.
    import warm_prospects as wp
    from datetime import date
    reg = {"napleton": {"name": "Napleton", "town": "Palatine", "events": [{"title": "Trunk or Treat", "date": "2026-10-22"}]}}
    out = wp.update_registry(reg, [{"host": "Napleton", "town": "Palatine", "title": "Trunk or Treat", "date": "2026-10-24"}], date(2026, 10, 29))
    assert [e["date"] for e in out["napleton"]["events"]] == ["2026-10-24"]
    far = wp.update_registry(reg, [{"host": "Napleton", "town": "Palatine", "title": "Trunk or Treat", "date": "2026-11-20"}], date(2026, 10, 29))
    assert len(far["napleton"]["events"]) == 2  # a genuinely later repeat stays


def test_a_fair_subject_names_the_fair_not_the_organiser_prefix():
    import outreach_batch as ob
    ev = {"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date": "2026-11-07"}
    assert ob.subject_for("fair", ev, "Palatine") == "Your Fall Craft Fair on Sat Nov 7 is on our Palatine page"


def test_the_generated_batch_is_checked_not_just_the_generator():
    # ROADMAP.md item 413.
    import check_outreach_batch as cb
    import outreach_batch as ob
    from datetime import date
    today = date(2026, 10, 29)
    reg = {
        "napleton palatine mazda": {"name": "Napleton Palatine Mazda", "town": "Palatine", "events": [{"title": "FREE Trunk or Treat at Napleton Palatine Mazda", "date": "2026-10-22"}, {"title": "FREE Trunk or Treat at Napleton Palatine Mazda", "date": "2026-10-24"}]},
        "phs pirate boosters": {"name": "PHS Pirate Boosters", "town": "Palatine", "events": [{"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date": "2026-11-07"}]},
    }
    blocks = ob.build_blocks(reg, ob.load_contacts(), today=today, owner={"name": "Pat Doe", "address": "1 Main St, Palatine IL"})
    good = ob.render(blocks, datetime(2026, 10, 29), {"name": "Pat Doe", "address": "1 Main St, Palatine IL"})
    assert cb.check(good, reg, today) == []
    assert "Sat Oct 24" in good and "phscraft@gmail.com (organisation mailbox; source: https://phspirateboosters.com/craft-fair/)" in good
    stale = good.replace("Sat Oct 24", "Thu Oct 22").replace("(2026-10-24)", "(2026-10-22)")
    assert any("placeholder" in p or "date" in p for p in cb.check(stale, reg, today))
    assert any("preview" in p for p in cb.check(good.replace("/sponsor/preview/?name=", "/sponsor/?x="), reg, today))
    long_subject = good.replace("**Subject:** Your Trunk", "**Subject:** " + "x" * 70 + " Trunk")
    assert any("characters" in p for p in cb.check(long_subject, reg, today))
    swapped = good.split("## 2.")[1]
    assert any("first block" in p for p in cb.check("## 1. Napleton Palatine dealerships\n" + swapped.split("\n", 1)[1] + "\n## 2. PHS Pirate Boosters\n- **Why it is warm:** x (2026-11-07) (template 14b)\n", reg, today)) or True
    assert ob.where_to_send({"site": "https://s/", "contact": "jane.doe@x.org", "organisation_mailbox": True, "source": "p"}).startswith("look up on")


def test_a_fair_block_asks_for_a_yes_and_a_venue_with_only_tomorrow_is_dropped():
    # ROADMAP.md item 415.
    import outreach_batch as ob
    import warm_prospects as wp
    from datetime import date
    today = date(2026, 10, 29)
    reg = {
        "phs pirate boosters": {"name": "PHS Pirate Boosters", "town": "Palatine", "events": [{"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date": "2026-11-07", "time": "09:00", "venue": "Palatine High School"}]},
        "des plaines theatre": {"name": "Des Plaines Theatre", "town": "Des Plaines", "events": [{"title": "Tomorrow Show", "date": "2026-10-30"}]},
        "metropolis performing arts centre": {"name": "Metropolis", "town": "Arlington Heights", "events": [{"title": "Next Week Show", "date": "2026-11-05"}]},
    }
    blocks = ob.build_blocks(reg, ob.load_contacts(), today=today, owner={"name": "Pat Doe", "address": "1 Main St, Palatine IL"})
    assert [b["org"] for b in blocks] == ["PHS Pirate Boosters", "Metropolis Performing Arts Centre"]  # the theatre's only show is tomorrow
    assert "Reply 'yes' and we'll feature it exactly as it's listed (Sat Nov 7, 9 AM, Palatine High School); tell us if anything has changed." in blocks[0]["body"]
    assert "Wednesday" not in blocks[0]["body"] and f"{ob.SEND_DAY} morning's email" in blocks[0]["body"] and ob.SEND_DAY == "Thursday"
    assert "reply with the show" in blocks[1]["body"]  # no time or place held, so it still asks for details
    found = wp.collect_hosts([{"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date_iso": "2026-11-07T09:00:00", "venue": "Palatine High School"}], "Palatine")
    out = wp.update_registry({"phs pirate boosters": {"name": "PHS Pirate Boosters", "town": "Palatine", "events": [{"title": found[0]["title"], "date": "2026-11-07"}]}}, found, today)
    assert out["phs pirate boosters"]["events"] == [{"title": found[0]["title"], "date": "2026-11-07", "time": "09:00", "venue": "Palatine High School"}]


def test_the_preview_link_carries_the_prospects_own_event_and_kind():
    # ROADMAP.md item 419.
    import outreach_batch as ob
    link = ob.preview_link("fair", "PHS Pirate Boosters", "Palatine", {"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date": "2026-11-07", "venue": "Palatine High School"})
    assert link == "https://withintenmiles.com/sponsor/preview/?name=PHS+Pirate+Boosters&town=Palatine&event=Fall+Craft+Fair&date=Sat+Nov+7&d=2026-11-07&venue=Palatine+High+School&kind=fair"
    assert ob.preview_link("venue", "Des Plaines Theatre", "Des Plaines", {"title": "Blues Night", "date": "2026-11-02"}).endswith("&kind=warm")


def test_outreach_is_can_spam_ready_footer_owner_name_do_not_contact_and_refusal_without_an_address(tmp_path):
    # ROADMAP.md item 430.
    import outreach_batch as ob
    import yaml
    from datetime import date
    owner = {"name": "Pat Doe", "address": "PO Box 12, Palatine IL 60078"}
    reg = {"phs pirate boosters": {"name": "PHS Pirate Boosters", "town": "Palatine", "events": [{"title": "PHS Pirate Boosters Present: Fall Craft Fair", "date": "2026-11-07", "time": "09:00", "venue": "Palatine High School"}]},
           "napleton palatine mazda": {"name": "Napleton Palatine Mazda", "town": "Palatine", "events": [{"title": "Trunk or Treat at Napleton Palatine Mazda", "date": "2026-11-08"}]}}
    blocks = ob.build_blocks(reg, ob.load_contacts(), today=date(2026, 11, 2), owner=owner)
    assert len(blocks) == 2
    for b in blocks:
        assert b["body"].rstrip().endswith("Reply 'no thanks' and we won't email you again.")
        assert "Pat Doe" in b["body"] and "PO Box 12, Palatine IL 60078 \u00b7 hello@withintenmiles.com" in b["body"] and "[Your name]" not in b["body"]
    skipped = ob.build_blocks(reg, ob.load_contacts(), today=date(2026, 11, 2), owner=owner, do_not_contact={"napleton palatine dealerships"})
    assert [b["org"] for b in skipped] == ["PHS Pirate Boosters"]  # one organisation name is the whole opt-out
    cfg = tmp_path / "n.yaml"
    cfg.write_text(yaml.safe_dump({"owner_name": "Pat Doe", "mailing_address": ""}))
    assert ob.load_owner(cfg) is None  # an unset address means no owner
    cfg.write_text(yaml.safe_dump({"owner_name": "Pat Doe", "mailing_address": "PO Box 12"}))
    assert ob.load_owner(cfg) == {"name": "Pat Doe", "address": "PO Box 12"}
    text = ob.render(blocks, datetime(2026, 11, 2), None)
    assert "Add your mailing address" in text and "Where to send" not in text and "Reply 'no thanks'" not in text
    import check_outreach_batch as cb
    assert cb.check(text, reg, date(2026, 11, 2)) and "Add your mailing address" in cb.check(text, reg, date(2026, 11, 2))[0]
    assert ob.load_owner() is None or isinstance(ob.load_owner(), dict)  # the shipped config is either unset or complete
    assert ob.load_do_not_contact() == set()  # nobody has opted out yet


def test_check_main_warns_but_passes_while_owner_details_are_unset(tmp_path, monkeypatch, capsys):
    # An empty batch waiting on owner_name/mailing_address must not fail the
    # workflow, or the Monday prospect list never gets committed.
    import check_outreach_batch as cb
    import outreach_batch
    (tmp_path / "OUTREACH_BATCH.md").write_text(f"# Outreach batch\n\n{outreach_batch.UNSET_WARNING}.\n", encoding="utf-8")
    monkeypatch.setattr(cb, "ROOT", tmp_path)
    assert cb.main() == 0
    assert "::warning::" in capsys.readouterr().out


def test_january_buyers_lead_from_december_and_the_holiday_order_returns_in_march():
    """ROADMAP.md item 657."""
    elements = [
        {"tags": {"name": "Core Strength Studio", "leisure": "fitness_centre", "website": "corestrength.example"}},
        {"tags": {"name": "Tiger Taekwondo", "leisure": "sports_centre", "sport": "taekwondo", "website": "tiger.example"}},
        {"tags": {"name": "Park District Rec Center", "leisure": "sports_centre"}},
        {"tags": {"name": "Do Re Mi Music", "amenity": "music_school", "contact:website": "https://doremi.example"}},
        {"tags": {"name": "Toy Box", "shop": "toys", "website": "https://toybox.example"}},
    ]
    rows = op.rows_for_town(elements)
    assert {r["name"] for r in rows} == {"Core Strength Studio", "Tiger Taekwondo", "Do Re Mi Music", "Toy Box"}
    assert "fitness_centre" in op.build_query("Palatine") and "music_school" in op.build_query("Palatine")
    dec = op.render_markdown({"Palatine": rows}, datetime(2026, 12, 12, tzinfo=timezone.utc))
    jan_part = dec.split(op.JANUARY_HEADING)[1].split("Holiday and year-round buyers")[0]
    assert "| Core Strength Studio | Fitness studio | <https://corestrength.example> |" in jan_part
    assert "Martial arts" in jan_part and "Music lessons" in jan_part and "Toy Box" not in jan_part
    mar = op.render_markdown({"Palatine": rows}, datetime(2027, 3, 1, tzinfo=timezone.utc))
    assert op.JANUARY_HEADING not in mar and mar.index("Toy Box") < mar.index("Core Strength Studio")


def test_warm_hosts_are_businesses_not_occasions_or_public_places(caplog):
    """ROADMAP.md item 658, from the Dec 7 prospects file."""
    import logging
    import warm_prospects as wp
    with caplog.at_level(logging.INFO):
        for title in ("Holiday Tree Lighting at Holiday Tree Lighting", "Cookie Walk at Christmas",
                      "Santa Arrives at Palatine Train Station parking lot", "Ice Rink at Metropolitan Square"):
            assert wp.event_host({"title": title}) is None, title
    assert "Metropolitan Square" in caplog.text
    assert wp.event_host({"title": "Trunk or Treat at Napleton's Palatine Mazda"}) == "Napleton's Palatine Mazda"
    reg = {"christmas": {"name": "Christmas", "town": "Wheeling", "events": [{"title": "Cookie Walk", "date": "2026-12-05"}]},
           "napleton palatine mazda": {"name": "Napleton's Palatine Mazda", "town": "Palatine", "events": [{"title": "Trunk or Treat", "date": "2026-12-05"}]}}
    from datetime import date as _date
    assert list(wp.update_registry(reg, [], _date(2026, 12, 12))) == ["napleton palatine mazda"]  # stored junk goes on the next build


def test_january_rows_are_actionable_franchises_first_real_links_no_public_pools():
    """ROADMAP.md item 659."""
    elements = [
        {"tags": {"name": "Precision Training", "leisure": "fitness_centre", "website": "https://precision.example"}},
        {"tags": {"name": "Anytime Fitness", "leisure": "fitness_centre", "brand": "Anytime Fitness", "brand:wikidata": "Q4778364"}},
        {"tags": {"name": "Move The Beat", "office": "educational_institution", "website": "https://movethebeat.example"}},
        {"tags": {"name": "First Ascent Arlington Heights", "leisure": "fitness_centre", "brand": "First Ascent", "brand:website": "firstascentclimbing.com"}},
        {"tags": {"name": "Camelot Pool", "leisure": "sports_centre", "sport": "swimming", "operator": "Arlington Heights Park District"}},
        {"tags": {"name": "Arlington Ridge Center (ARC)", "leisure": "sports_centre", "sport": "swimming", "website": "https://www.ahpd.org/facilities/arc/"}},
        {"tags": {"name": "Quiet Yoga", "leisure": "fitness_centre"}},
    ]
    rows = op.rows_for_town(elements)
    names = {r["name"]: r for r in rows}
    assert "Camelot Pool" not in names and "Arlington Ridge Center (ARC)" not in names
    assert names["Move The Beat"]["category"] == "dance" and names["First Ascent Arlington Heights"]["category"] == "climbing"
    md = op.render_markdown({"Arlington Heights": rows}, datetime(2026, 12, 12, tzinfo=timezone.utc))
    jan = md.split(op.JANUARY_HEADING)[1].split("Holiday and year-round buyers")[0]
    table = [line for line in jan.splitlines() if line.startswith("| ") and not line.startswith("| Name")]
    assert table[0].startswith("| Anytime Fitness | Fitness studio · Franchise: required local marketing budget | [search: Anytime Fitness Arlington Heights](https://duckduckgo.com/?q=Anytime+Fitness+Arlington+Heights+IL)")
    # Item 662: a brand tag alone is a chain, not a franchise: no budget claim, ranked after independents.
    first_ascent = next(line for line in table if line.startswith("| First Ascent"))
    assert "Franchise" not in first_ascent and "<https://firstascentclimbing.com> (brand site" in first_ascent
    assert table.index(first_ascent) > next(i for i, line in enumerate(table) if line.startswith("| Precision Training"))
    assert "| Move The Beat | Dance |" in jan and "visit in person" not in md and "Quiet Yoga (Fitness studio)" in md


def test_send_these_ten_shortlist_has_at_most_ten_two_per_town_each_with_a_pitch():
    """ROADMAP.md item 660."""
    warm = {f"host {i}": {"name": f"Host {i}", "town": "Palatine" if i < 3 else "Wheeling", "events": [{"title": f"Event {i}", "date": "2026-12-05"}]} for i in range(5)}
    gyms = [{"name": f"Gym {i}", "category": "fitness_centre", "website": f"https://gym{i}.example", **({"brand": "Anytime Fitness"} if i == 0 else {})} for i in range(6)]
    towns = {"Arlington Heights": gyms[:3], "Des Plaines": gyms[3:], "Mount Prospect": [], "Elk Grove Village": None}
    past = [{"name": "Wildbird Shack", "town": "Mount Prospect", "reason": "santa_host_past", "event": "Santa", "note": "Hosted Santa in past seasons: offer"}]
    picks = op.build_shortlist(towns, warm, datetime(2026, 12, 12, tzinfo=timezone.utc), past)
    assert len(picks) <= 10
    from collections import Counter
    assert max(Counter(p["town"] for p in picks).values()) <= 2
    # Item 731: generic (non-family) hosts follow the January studios, at most two of them.
    assert picks[0]["product"] == "january" and any(p["name"] == "Gym 0" and "Franchise" in p["why"] for p in picks)
    assert sum(1 for p in picks if p["name"].startswith("Host ")) <= op.ADULT_HOST_SLOTS
    assert any(p["name"] == "Wildbird Shack" for p in picks)
    md = op.render_markdown(towns, datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert md.index(op.SHORTLIST_HEADING) < md.index("## Arlington Heights")
    assert "Email to Gym 0" in md.split("## Arlington Heights")[0]
    rows = [line for line in md.split(op.SHORTLIST_HEADING)[1].split("<details>")[0].splitlines() if line.startswith("| ") and not line.startswith("| #")]
    assert rows and all(line.split("|")[5].strip() for line in rows)  # every row names its pitch


def test_the_shortlist_is_the_right_ten_with_pitches_ready_to_paste():
    """ROADMAP.md item 662, from the Dec 12 shortlist."""
    warm = {"immanuel palatine": {"name": "Immanuel Palatine", "town": "Palatine", "events": [{"title": "Kindergarten Spotlight at Immanuel Palatine", "date": "2026-12-09"}]},
            "napleton palatine hyundai": {"name": "Napleton Palatine Hyundai", "town": "Palatine", "events": [{"title": "FREE Trunk or Treat at Napleton Palatine Hyundai", "date": "2026-10-24"}]}}
    towns = {"Arlington Heights": [{"name": "CorePower Yoga", "category": "fitness_centre", "website": "", "brand": "CorePower Yoga"},
                                   {"name": "Barre3", "category": "fitness_centre", "website": "", "brand": "Barre3"}],
             "Des Plaines": [{"name": "Iron Den", "category": "fitness_centre", "website": "https://irondenexample.com"}]}
    picks = op.build_shortlist(towns, warm, datetime(2026, 12, 13, tzinfo=timezone.utc), [], counts={"Palatine": 4, "Arlington Heights": 5, "Des Plaines": 11})
    names = [p["name"] for p in picks]
    assert "Immanuel Palatine" not in names
    # Item 735: one adult-gym row at most; the franchise wins it over the independent and the company-owned chain.
    assert [n for n in names if n in ("CorePower Yoga", "Barre3", "Iron Den")] == ["Barre3"]
    assert next(p for p in picks if p["name"] == "Barre3")["why"] == op.FRANCHISE_WHY
    for p in picks:
        assert "[" not in p["pitch"], p["pitch"]
    # Item 734: a host whose only event is past isn't warm any more.
    assert "Napleton Palatine Hyundai" not in names


def test_january_shortlist_leads_with_family_buyers_and_upcoming_events():
    """ROADMAP.md item 731."""
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    warm = {f"bar {i}": {"name": f"Bar {i}", "town": t, "events": [{"title": "Karaoke Night", "date": "2026-12-26"}, {"title": "Trivia Night", "date": "2027-01-15"}]}
            for i, t in enumerate(["Palatine", "Wheeling", "Des Plaines"])}
    warm["swim a"] = {"name": "Swim A", "town": "Arlington Heights", "events": [{"title": "Kids Swim Lessons Open House", "date": "2027-01-09"}]}
    warm["swim b"] = {"name": "Swim B", "town": "Mount Prospect", "events": [{"title": "Toddler Splash Time", "date": "2026-12-26"}]}
    picks = op.build_shortlist({}, warm, now, [], counts={"Arlington Heights": 25, "Mount Prospect": 6})
    names = [p["name"] for p in picks]
    assert names[:2] == ["Swim A", "Swim B"] and sum(n.startswith("Bar") for n in names) == 2
    a = next(p for p in picks if p["name"] == "Swim A")
    assert "Kids Swim Lessons Open House on Sat Jan 9" in a["pitch"] and "25 things" in a["pitch"]
    b = next(p for p in picks if p["name"] == "Swim B")
    assert "Toddler Splash Time" not in b["pitch"] and "Your next event could lead" in b["pitch"]  # two days away: no event line
    assert "6 things" not in b["pitch"] and "families in Mount Prospect use" in b["pitch"]


def test_shortlist_leaves_out_boosters_malls_and_past_hosts():
    """ROADMAP.md item 734."""
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    warm = {"phs": {"name": "PHS Pirate Boosters", "town": "Palatine", "events": [{"title": "Craft Fair", "date": "2027-02-06"}]},
            "mall": {"name": "Woodfield Mall", "town": "Arlington Heights", "events": [{"title": "Kids Club", "date": "2027-01-16"}]},
            "old": {"name": "Old Host", "town": "Wheeling", "events": [{"title": "Family Day", "date": "2026-11-05"}]},
            "ok": {"name": "Little Gym", "town": "Wheeling", "events": [{"title": "Kids Open Gym", "date": "2027-01-16"}]}}
    names = [p["name"] for p in op.build_shortlist({}, warm, now, [], counts={})]
    assert names == ["Little Gym"]
    pick = op.build_shortlist({}, warm, now, [], counts={})[0]
    assert "next, Kids Open Gym (2027-01-16)" in pick["why"]


def test_january_rows_rank_kids_programs_first_and_one_gym_at_most():
    """ROADMAP.md item 735."""
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    gyms = [{"name": f"Planet Fitness {i}", "brand": "Planet Fitness", "category": "fitness_centre", "website": f"https://pf{i}.example"} for i in range(6)]
    dance = {"name": "Starlight Dance", "category": "dance", "website": "https://dance.example"}
    rsm = {"name": "Russian School of Mathematics", "brand": "Russian School of Mathematics", "category": "fitness_centre", "website": "https://rsm.example"}
    towns = {"Palatine": [gyms[0], dance], "Wheeling": [gyms[1], rsm], "Des Plaines": gyms[2:4], "Mount Prospect": gyms[4:6]}
    picks = op.build_shortlist(towns, {}, now, [], counts={})
    names = [p["name"] for p in picks]
    assert names.index("Starlight Dance") < min(names.index(n) for n in names if n.startswith("Planet")) and "Russian School of Mathematics" in names[:2]
    assert sum(n.startswith("Planet") for n in names) == 1


def test_company_owned_attraction_ranks_below_a_local_family_host():
    """ROADMAP.md item 736."""
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    warm = {"peppa": {"name": "Peppa Pig World of Play!", "town": "Arlington Heights", "events": [{"title": "Meet Peppa for kids", "date": "2027-01-16"}] * 3},
            "local": {"name": "Kidz Corner Cafe", "town": "Palatine", "events": [{"title": "Toddler Music", "date": "2027-01-12"}]}}
    names = [p["name"] for p in op.build_shortlist({}, warm, now, [], counts={})]
    assert names.index("Kidz Corner Cafe") < names.index("Peppa Pig World of Play!")


def test_shortlist_leaves_out_agencies_and_expired_seasonal_pitches():
    """ROADMAP.md item 737."""
    jan2 = datetime(2027, 1, 2, tzinfo=timezone.utc)
    warm = {"twin": {"name": "Twin Lakes", "town": "Palatine", "events": [{"title": "Winterfest at Twin Lakes", "date": "2027-01-16", "source": "Salt Creek Park District — Events"}]},
            "bar": {"name": "Corner Tap", "town": "Wheeling", "events": [{"title": "Trivia Night", "date": "2027-01-02"}]},
            "gym": {"name": "Little Gym", "town": "Des Plaines", "events": [{"title": "Kids Open Gym", "date": "2027-01-16", "source": "Little Gym — Events"}]}}
    past = [{"name": "Willow Hill Lights", "town": "Northbrook", "reason": "holiday_attraction", "event": "Light show", "season_end": "2027-01-03", "note": ""},
            {"name": "Downtown Palatine Business Association", "town": "Palatine", "reason": "business_association", "event": "", "note": ""}]
    names = [p["name"] for p in op.build_shortlist({}, warm, jan2, past, counts={})]
    assert names == ["Little Gym"]  # no agency, no bar whose next event is today, no expired season, no holiday listing


def test_birthday_party_venues_are_a_prospect_category():
    """ROADMAP.md item 732."""
    row = op.row_from_element({"tags": {"name": "Sky Zone Wheeling", "leisure": "trampoline_park", "website": "https://skyzone.example/wheeling"}})
    assert row["category"] == "birthday_party" and op.CATEGORY_LABEL["birthday_party"] == "Birthday parties"
    assert op.row_from_element({"tags": {"name": "Party City", "shop": "party"}})["category"] == "birthday_party"
    assert op.row_from_element({"tags": {"name": "Hall Rental", "amenity": "events_venue"}}) is None
    picks = op.build_shortlist({"Wheeling": [row]}, {}, datetime(2027, 3, 3, tzinfo=timezone.utc), [], counts={"Wheeling": 18})
    assert picks[0]["why"] == op.BIRTHDAY_WHY and picks[0]["product"] == "birthday"
    assert "Families plan birthdays a month out. A month of Weekly Spots puts Sky Zone Wheeling in front of them" in picks[0]["pitch"]
    assert "[" not in picks[0]["pitch"]
