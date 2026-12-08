"""Tests for tools/derive_body_types.py (2026-12-08)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from derive_body_types import adorama_type, decide, run  # noqa: E402


def test_film_category_wins_over_any_type():
    assert decide("15230", "SLR", None)[:2] == ("Film", "auto")
    assert decide("15230", "Digital SLR", "x Mirrorless Camera")[0] == "Film"


def test_ebay_values_seen_on_the_live_probe_normalize():
    for v, want in (("Mirrorless Interchangeable Lens", "Mirrorless"), ("Mirroless", "Mirrorless"),
                    ("Digital SLR", "DSLR"), ("Point & Shoot", "Compact"), ("Bridge", "Compact"),
                    ("Camera; Compact", "Compact"), ("Medium Format", "Medium format")):
        assert decide("31388", v, None)[:2] == (want, "auto"), v


def test_agreement_auto_disagreement_review():
    assert decide("31388", "Digital SLR", "Nikon D780 FX-Format DSLR Camera")[:2] == ("DSLR", "auto")
    t, status, why = decide("31388", "Mirrorless Camera", "Nikon D780 DSLR Camera")
    assert (t, status) == (None, "review") and "Adorama" in why


def test_ambiguous_junk_and_missing_go_to_review():
    for v in ("SLR", "Interchangeable Lens Camera", "Not Available", "Various", "Canon", "Action"):
        assert decide("31388", v, None)[1] == "review", v
    assert decide("31388", None, None)[1] == "review"
    assert decide("31388", None, "Canon PowerShot V1 Digital Camera")[:2] == ("Compact", "auto")


def test_adorama_title_reading():
    assert adorama_type("Sony Alpha a7 IV Mirrorless Camera") == "Mirrorless"
    assert adorama_type("Nikon D780 FX-Format DSLR Camera") == "DSLR"
    assert adorama_type("Sony RX10 V Digital Camera") == "Compact"
    assert adorama_type("Fujifilm GFX100 II Medium Format Mirrorless Camera") == "Mirrorless"
    assert adorama_type(None) is None


def test_run_end_to_end(tmp_path):
    cards = tmp_path / "cards"
    cards.mkdir()
    for slug, cat in (("d780", "body"), ("a7iv", "body"), ("film", "body"), ("dead", "body"), ("lens", "lens")):
        (cards / f"{slug}.json").write_text(json.dumps({"card_id": slug, "identity": {
            "category": cat, "display_name": slug.upper()}}))
    spine = tmp_path / "skus.json"
    spine.write_text(json.dumps({"skus": {
        "d780": {"gtin": "0018208016181", "marketplace_categories": {"ebay_category_id": "31388"}},
        "a7iv": {"gtin": "", "marketplace_categories": {"ebay_category_id": "31388"}},
        "film": {"marketplace_categories": {"ebay_category_id": "15230"}},
        "dead": {"marketplace_categories": {"ebay_category_id": "31388"}}}}))
    (tmp_path / "asp-d780.json").write_text(json.dumps({"d780": {"verdict": "ITEM-ONLY",
        "catalog_keys": [], "item_keys": [{"key": "Type", "value": "Digital SLR"}]}}))
    (tmp_path / "asp-a7iv.json").write_text(json.dumps({"a7iv": {"verdict": "ASPECTS",
        "catalog_keys": [{"key": "Type", "section": "", "value": "Mirrorless Interchangeable Lens"}],
        "item_keys": [{"key": "Type", "value": "Compact"}]}}))   # catalog preferred
    (tmp_path / "asp-dead.json").write_text(json.dumps({"dead": {"verdict": "RESOLVE-FAILED"}}))
    feed = tmp_path / "feed"
    feed.mkdir()
    (feed / "2026-12-08.jsonl").write_text(json.dumps(
        {"gtin": "018208016181", "model": "Nikon D780 FX-Format DSLR Camera"}) + "\n")
    out = []

    class W:
        def write(self, s): out.append(s)
    plan = tmp_path / "plan.json"
    rows = {r["slug"]: r for r in run(cards, spine, str(tmp_path / "asp-*.json"), feed, plan, out=W())}
    assert set(rows) == {"d780", "a7iv", "film", "dead"}
    assert (rows["d780"]["proposed"], rows["d780"]["status"]) == ("DSLR", "auto")
    assert rows["d780"]["adorama_title"].startswith("Nikon D780")
    assert rows["a7iv"]["proposed"] == "Mirrorless"
    assert rows["film"]["proposed"] == "Film"
    assert rows["dead"]["status"] == "review"
    assert json.loads(plan.read_text())["labels"][0] == "Mirrorless"
