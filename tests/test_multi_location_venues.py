"""ROADMAP.md item 646: a multi-location source keeps only nearby venues."""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_digest as bd  # noqa: E402

COVERED = ["Arlington Heights", "Des Plaines", "Mount Prospect", "Palatine", "Wheeling", "Elk Grove Village"]
TOWNS = [{"name": "Arlington Heights", "lat": 42.0884, "lon": -87.9806}]


def _keep(items, venues=None):
    return bd.keep_nearby_venues(items, "C.I.T.Y. of Support — Events", COVERED, TOWNS, venues)


def test_the_gail_borden_playgroup_is_dropped_and_the_ahml_one_kept(caplog):
    items = [
        {"title": "Developmental Playgroup at Gail Borden Library", "detail": ""},
        {"title": "Developmental Playgroup", "detail": "Join us at Arlington Heights Memorial Library, 2nd Tuesday."},
        {"title": "Developmental Playgroup at Elmhurst Public Library", "detail": ""},
    ]
    with caplog.at_level(logging.INFO):
        kept = _keep(items)
    assert [k["detail"] for k in kept] == ["Join us at Arlington Heights Memorial Library, 2nd Tuesday."]
    assert "Gail Borden Public Library (Elgin)" in caplog.text


def test_an_unknown_library_is_logged_and_left_out(caplog):
    with caplog.at_level(logging.INFO):
        kept = _keep([{"title": "Developmental Playgroup at Schaumburg Township District Library", "detail": ""}])
    assert kept == []
    assert "unknown venue 'Schaumburg Township District Library'" in caplog.text


def test_an_event_naming_no_venue_stays():
    item = {"title": "Gentle Greeting with Santa", "detail": "A quiet, sensory-friendly visit."}
    assert _keep([item]) == [item]


def test_a_venue_just_outside_with_its_own_coordinates_is_kept_with_its_distance():
    venues = [{"name": "Somewhere Library", "town": "Nearby", "names": ["Somewhere Library"], "lat": 42.10, "lon": -88.05}]
    kept = _keep([{"title": "Playgroup at Somewhere Library", "detail": "Fun."}], venues)
    assert kept and kept[0]["distance_note"].startswith("Somewhere Library (Nearby) · ≈ 4 mi from Arlington Heights")


def test_the_arlington_heights_source_is_marked_multi_location():
    cfg = bd.load_yaml(bd.CONFIG_DIR / "regions" / "arlington-heights-60005.yaml")
    city = [s for s in cfg["sources"] if s["name"].startswith("C.I.T.Y. of Support")]
    assert city and city[0].get("multi_location") is True
