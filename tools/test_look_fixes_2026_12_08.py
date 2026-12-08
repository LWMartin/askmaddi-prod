"""2026-12-08 look fixes: reader-facing subtype, styled specs pages, and the
homepage tile contract (tracked buttons, full pos/neu/neg, short sections)."""
import json
import re
from pathlib import Path

import build_site as B
import build_spec_qa_pages as SQ

ROOT = Path(__file__).resolve().parent.parent


def _card(cat, sub, name, model=""):
    return {"card_id": "x", "identity": {"category": cat, "subcategory": sub,
                                         "display_name": name, "model": model}}


def test_lens_zoom_or_prime_from_the_name():
    zoom = ["Canon EF 70-200mm f/4L USM", "Canon 18 150mm f3.5", "Sony FE 8-14mm f/3.5 Fisheye G",
            "Canon EF 200-400mm f/4L IS USM Extender 1.4x", "Sigma 16–300mm f/3.5-6.7"]
    prime = ["Voigtlander 21mm f1.4", "Canon EF 100mm f/2.8 Macro USM", "Sony FE 50mm f/1.2 GM",
             "Canon RF 600mm f/11 IS STM", "Leica 50mm f2", "Pentax 45mm f2.8"]
    for n in zoom:
        assert B.display_subtype(_card("lens", "prime", n)) == "Zoom", n
    for n in prime:   # 'prime' facet and no facet alike
        assert B.display_subtype(_card("lens", "prime", n)) == "Prime", n
        assert B.display_subtype(_card("lens", "unknown", n)) == "Prime", n


def test_aperture_digits_are_not_a_focal_range():
    # "f1.4 21mm" (model appended to name) once read as a 1.4-21mm zoom.
    assert B.display_subtype(_card("lens", "prime", "", "f1.4 21mm")) == "Prime"


def test_body_subtype_withheld_and_restatements_dropped():
    assert B.display_subtype(_card("body", "mirrorless", "Nikon D3200")) == ""
    assert B.display_subtype(_card("drone", "drone", "DJI Neo 2")) == ""
    assert B.display_subtype(_card("action_cam", "action-camera", "GoPro HERO9")) == ""
    assert B.display_subtype(_card("gimbal", "gimbal", "DJI Pocket 2")) == ""
    assert B.display_subtype(_card("support", "tripod", "Peak Design Travel Tripod")) == "Tripod"
    assert B.display_subtype(_card("support", "unknown", "Ulanzi F38")) == ""


def test_corpus_has_no_zoom_labelled_prime():
    for f in (ROOT / "data/cards").glob("*.json"):
        card = json.loads(f.read_text())
        ident = card["identity"]
        if ident.get("category") != "lens":
            continue
        name = ident.get("display_name", "")
        ranged = re.search(r"\d+\s*-\s*\d+\s*mm", name)
        if ranged:
            assert B.display_subtype(card) == "Zoom", name


def test_card_hero_descriptor_uses_derived_subtype():
    card = json.loads((ROOT / "data/cards/canon-70-200mm-f4.json").read_text())
    html = B.render_page(card)
    assert "Zoom Lens" in html and "Prime Lens" not in html


def test_specs_page_loads_site_css():
    card = json.loads((ROOT / "data/cards/canon-100-400mm-f5-6.json").read_text())
    html = SQ.render_spec_qa_page(card, "https://askmaddi.com", SQ.spec_qa_pairs(card))
    assert '<link rel="stylesheet" href="/css/maddi.css">' in html
    assert 'class="header-compact"' in html


def test_homepage_tile_contract():
    js = (ROOT / "browser/js/cards.js").read_text()
    # both priced buttons carry the beacon contract
    for cls in ("btn-buy-new", "btn-buy-used"):
        block = js.split(f'class="btn-affiliate {cls}"', 1)[1][:200]
        assert "data-out" in block and "data-retailer=" in block and "data-category=" in block
    assert 'data-category="${cat}" class="btn-affiliate btn-buy-amazon"' in js
    # the visible figure is the triple, not a lone positive share
    assert 'pct-pos">${posPct}' in js and 'pct-neu">${neuPct}' in js and 'pct-neg">${negPct}' in js
    assert ">${posPct}%</span>" not in js
    # sections are previews with a Show all
    assert "SECTION_PREVIEW" in js and "cat-more" in js
    assert "${newLabel} new" not in js            # the old "Check price new"
    idx = (ROOT / "browser/index.html").read_text()
    app = (ROOT / "browser/js/app.js").read_text()
    # one cards.js module instance, cache-busted in both importers
    v_idx = re.search(r"js/cards\.js\?v=(\d+)", idx).group(1)
    v_app = re.search(r"\./cards\.js\?v=(\d+)", app).group(1)
    assert v_idx == v_app


def test_body_shows_its_authored_type_only():
    c = _card("body", "mirrorless", "Nikon D780")
    assert B.display_subtype(c) == ""                       # eBay-map facet is not a type
    c["identity"]["body_type"] = "DSLR"
    assert B.display_subtype(c) == "DSLR"
    c["identity"]["body_type"] = "Rangefinder"              # outside the ruled vocabulary
    assert B.display_subtype(c) == ""


def test_hero_reads_type_camera():
    card = json.loads((ROOT / "data/cards/nikon-d780.json").read_text())
    card["identity"]["body_type"] = "DSLR"
    html = B.render_page(card)
    assert "DSLR Camera" in html and "Mirrorless" not in html.split("<body", 1)[1][:4000]
