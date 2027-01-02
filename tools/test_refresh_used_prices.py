#!/usr/bin/env python3
"""Tests for tools/refresh_used_prices.py — run: python3 -m pytest tools/test_refresh_used_prices.py"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from refresh_used_prices import (
    compute_bands, condition_slug, listing_matches, significant_tokens,
    refresh_card, MIN_SAMPLE,
)


def _item(name, price, condition="Pre-owned", currency="USD"):
    return {"name": name, "price": str(price), "condition": condition,
            "currency": currency, "url": "https://www.ebay.com/itm/1"}


# ── condition mapping ────────────────────────────────────────────────────────
def test_condition_slugs():
    assert condition_slug("Open box") == "open_box"
    assert condition_slug("Excellent - Refurbished") == "refurbished"
    assert condition_slug("Pre-owned") == "pre_owned"
    assert condition_slug("Used") == "pre_owned"
    assert condition_slug("New") is None
    assert condition_slug("Brand New") is None
    assert condition_slug("For parts or not working") is None
    assert condition_slug("") is None


# ── title gating ─────────────────────────────────────────────────────────────
def test_blacklist_rejects_accessories():
    toks = significant_tokens("Sony A7 IV body")
    assert not listing_matches("Sony A7 IV battery 2-pack NP-FZ100", toks)
    assert not listing_matches("Body cap for Sony A7 IV", toks)
    assert not listing_matches("Sony A7 IV FOR PARTS cracked screen", toks)
    assert listing_matches("Sony Alpha A7 IV Mirrorless Camera", toks)


def test_token_gate_rejects_wrong_generation():
    toks = significant_tokens("Sony A7 IV body")
    assert not listing_matches("Sony Alpha A7 III Mirrorless Camera", toks)


def test_stopwords_not_required():
    assert "body" not in significant_tokens("Sony A7 IV body")
    assert "kit" not in significant_tokens("camera kit")
    # variant discriminators are NOT stopwords — they must bind (2026-06-10 fix)
    assert "carbon" in significant_tokens("Peak Design Travel Tripod carbon")


# ── band computation ─────────────────────────────────────────────────────────
def test_bands_min_per_condition_bucket():
    items = [
        _item("Sony A7 IV camera", 1500, "Pre-owned"),
        _item("Sony A7 IV camera", 1400, "Pre-owned"),
        _item("Sony A7 IV camera", 1650, "Open box"),
        _item("Sony A7 IV camera", 1550, "Excellent - Refurbished"),
    ]
    bands, n = compute_bands(items, "Sony A7 IV body")
    assert n == 4
    assert bands == {"pre_owned": 1400, "open_box": 1650, "refurbished": 1550}


def test_junk_floor_and_kit_ceiling_trim():
    items = [
        _item("Sony A7 IV camera", 1500, "Pre-owned"),
        _item("Sony A7 IV camera", 1450, "Pre-owned"),
        _item("Sony A7 IV camera", 1550, "Pre-owned"),
        _item("Sony A7 IV camera shutter unit", 90, "Pre-owned"),      # junk floor
        _item("Sony A7 IV camera 4 lens mega bundle", 5200, "Pre-owned"),  # kit ceiling
    ]
    bands, n = compute_bands(items, "Sony A7 IV body")
    assert n == 3
    assert bands["pre_owned"] == 1450  # the $90 part never becomes "from $90 used"


def test_sample_gate_returns_empty_bands():
    items = [_item("Sony A7 IV camera", 1500, "Pre-owned")] * (MIN_SAMPLE - 1)
    bands, n = compute_bands(items, "Sony A7 IV body")
    assert bands == {} and n == MIN_SAMPLE - 1


def test_new_listings_never_price_the_used_market():
    items = [_item("Sony A7 IV camera", 1998, "New")] * 10
    bands, _ = compute_bands(items, "Sony A7 IV body")
    assert bands == {}


def test_non_usd_excluded():
    items = [_item("Sony A7 IV camera", 1500, "Pre-owned", currency="EUR")] * 5
    bands, _ = compute_bands(items, "Sony A7 IV body")
    assert bands == {}


# ── card write + sold_last_90d honesty ───────────────────────────────────────
def test_refresh_card_writes_bands_and_never_fakes_sold_counts(tmp_path):
    card = {
        "identity": {"display_name": "Sony A7 IV"},
        "pricing": {"amazon_asin": "B09JZT6YK5", "used_query": "Sony A7 IV body"},
    }
    p = tmp_path / "sony-a7iv.json"
    p.write_text(json.dumps(card))
    items = [_item("Sony A7 IV camera", v, "Pre-owned") for v in (1500, 1450, 1600)]
    assert refresh_card(p, items)
    out = json.loads(p.read_text())
    um = out["pricing"]["used_market"]
    assert um["bands"]["pre_owned"] == 1450
    assert um["sample_size"] == 3 and um["source"] == "ebay"
    assert "price_updated_at" in um
    assert "sold_last_90d" not in um  # Browse API = active asks; never fabricate sold comps
    assert out["pricing"]["amazon_asin"] == "B09JZT6YK5"  # untouched


def test_refresh_card_gated_leaves_card_unmodified(tmp_path):
    card = {"identity": {"display_name": "Sony A7 IV"}, "pricing": {}}
    p = tmp_path / "c.json"
    p.write_text(json.dumps(card))
    assert not refresh_card(p, [_item("Sony A7 IV camera", 1500)])
    assert "used_market" not in json.loads(p.read_text())["pricing"]


# ── end-to-end: bands -> used_cta label ──────────────────────────────────────
def test_build_site_renders_from_price_label():
    from build_site import used_cta
    card = {
        "identity": {"display_name": "Sony A7 IV"},
        "pricing": {"used_market": {"source": "ebay",
                                    "bands": {"pre_owned": 1450, "open_box": 1650}}},
    }
    label, url = used_cta(card)
    assert label == "from $1450 used"
    assert "campid=5339138080" in url


def test_variant_token_binds_carbon_query_rejects_aluminum():
    toks = significant_tokens("Peak Design Travel Tripod carbon")
    assert "carbon" in toks
    assert not listing_matches("Peak Design Travel Tripod Aluminum", toks)
    assert listing_matches("Peak Design Travel Tripod Carbon Fiber TT-CB-5", toks)


# ─── vocabulary consolidation (2026-07-17) ────────────────────────────────────

def test_blacklist_is_firewall_superset_of_historical_list():
    """TITLE_BLACKLIST now sources from gateway/rebind_firewall (single
    canonical home). Every term of the pre-consolidation list must still be
    present — the consolidation may only ADD precision, never lose it."""
    historical = [
        "for parts", "parts only", "box only", "as-is", "as is", "broken",
        "cracked", "faulty", "not working", "read description", "repair",
        "cap", "strap", "manual", "battery", "charger", "case", "skin",
        "cover", "plate", "adapter", "screen protector", "grip", "hood",
        "filter", "mount ring", "replacement",
    ]
    import refresh_used_prices as rup
    missing = [t for t in historical if t not in rup.TITLE_BLACKLIST]
    assert missing == []


def test_blacklist_gains_empty_box_class():
    """The 2026-07-16 poison class now filters price bands too."""
    import refresh_used_prices as rup
    assert "empty box" in rup.TITLE_BLACKLIST


# ── Model-code boundary (2026-12-08, MADDI_USED_BOUNDARY) ─────────────────────
import os  # noqa: E402
import pytest  # noqa: E402

BOUNDARY_CASES = [
    # (query, title, matches with the boundary ON)
    ("Nikon Z70", "Nikon Z70 Mirrorless Camera Body", True),
    ("Nikon Z70", "Nikon Z 7II body + NIKKOR Z 70-200mm f/2.8", False),   # the live $869
    ("Nikon Z70", "Nikon Nikkor Z 70-200mm f/2.8 VR S", False),
    ("Nikon Z70", "Nikon Z70 + 16-50mm kit", True),
    ("Nikon Z7", "Nikon Z 7II Mirrorless", False),
    ("Nikon Z7", "Nikon Z7 II body", False),
    ("Nikon Z7", "Nikon Z 7 FX body", True),
    ("Sony A7 IV", "Sony A7IV body", True),            # glued into the next query token
    ("Sony A7 IV", "Sony A7R IV body", False),
    ("Fujifilm X100V", "Fujifilm X100VI", False),
    ("Canon EOS R5", "Canon EOS R5 Mark II", False),
    ("Sony FE 70-200mm f/2.8 GM OSS", "Sony FE 70-200 mm f/2.8 GM OSS lens", True),
    ("Canon RF 50mm f/1.2L", "Canon RF 50mm f1.2L USM", True),
    ("Peak Design Travel Tripod carbon", "Peak Design Travel Tripod Carbon Fiber", True),
    # v1 box-measure failures (62.5 % precision), each a v2 change:
    ("Canon EOS R6 Mark II", "Canon EOS R6 Mark II Mirrorless Camera (Body Only)", True),
    ("Canon EOS R6 Mark II", "Canon EOS R6 Mark III Mirrorless 32.5MP", False),
    ("Sony A7S III", "MINT - Sony A7S Mark III 3 Mirrorless Camera Body", True),
    ("Sigma 10 18mm f2.8", "Sigma 10-18mm F2.8 DC DN Contemporary for L Mount", True),
    ("Canon 18 150mm f3.5", "Canon EF-M 18-150mm f3.5-6.3 IS STM Lens #801", True),
    ("Sony FE 100-400mm f/4.5 GM OSS", "Sony FE 100-400mm f4.5-5.6 GM OSS Lens SEL100400GM", True),
    ("Sony A7 V", "Sony Alpha A7 V ILCE-7M5 33MP Mirrorless Camera Body Only - A7V", True),
    ("Sony A7 V", "Sony a7R V 61MP Mirrorless Digital Camera - Black (Body Only)", False),
    ("Sony A7 V", "Sony a7 IV body", False),
    ("Nikon NIKKOR Z 35mm f/1.8 S", "Nikon Nikkor Z 35mm F/1.8S brilliant optics", True),
    ("Nikon NIKKOR Z 35mm f/1.8 S", "Nikon AF-S NIKKOR 35mm f/1.8G ED DSLR Lens", False),
    ("Hasselblad 500C/M", "Hasselblad 500CM C/M Body Medium Format Camera", True),
    ("Fujifilm X-E3", "Fujifilm X-E3 X Series 24.3MP Mirrorless Camera Black", True),
    ("Fujifilm XF 27mm f/2.8", "Fujifilm Super EBC XF 27mm f/2.8 X mount Lens", True),
    # v2 range end: a prime's focal length inside a zoom's range
    ("Sony FE 400mm f/4.5 GM OSS", "Sony FE 100-400mm f4.5-5.6 GM OSS Lens SEL100400GM", False),
    ("Canon 400mm f5.6", "Canon RF100-400mm F5.6-8 is USM Lens", False),
    ("Nikon 200mm f2", "Nikon AF-S NIKKOR 70-200mm f2.8E FL ED VR Lens", False),
    ("Nikon 70 200mm f4", "Nikon Nikkor AF-S 70-200mm f4 G VR ED IF Lens", True),
]


@pytest.mark.parametrize("query,title,want", BOUNDARY_CASES)
def test_boundary_on(monkeypatch, query, title, want):
    monkeypatch.setenv("MADDI_USED_BOUNDARY", "1")
    assert listing_matches(title, significant_tokens(query)) is want


def test_boundary_is_on_by_default_and_0_restores_containment(monkeypatch):
    title, toks = "Nikon Nikkor Z 70-200mm f/2.8 VR S", significant_tokens("Nikon Z70")
    monkeypatch.delenv("MADDI_USED_BOUNDARY", raising=False)
    assert not listing_matches(title, toks)
    monkeypatch.setenv("MADDI_USED_BOUNDARY", "0")
    assert listing_matches(title, toks)


@pytest.mark.parametrize("query,title,_", BOUNDARY_CASES)
def test_boundary_only_ever_drops(monkeypatch, query, title, _):
    """ON is a subset of OFF: a title ON admits, OFF admitted too."""
    toks = significant_tokens(query)
    monkeypatch.setenv("MADDI_USED_BOUNDARY", "1")
    on = listing_matches(title, toks)
    monkeypatch.setenv("MADDI_USED_BOUNDARY", "0")
    assert not on or listing_matches(title, toks)


def test_measure_tool_reports_flips(tmp_path):
    import measure_used_boundary as mub
    cards, cap = tmp_path / "cards", tmp_path / "cap"
    cards.mkdir(), cap.mkdir()
    (cards / "nikon-z70.json").write_text(json.dumps(
        {"identity": {"display_name": "Nikon Z70"}, "pricing": {}}))
    it = lambda n, p: {"name": n, "price": str(p), "currency": "USD", "condition": "Used"}
    (cap / "nikon-z70.json").write_text(json.dumps({"query": "Nikon Z70", "items": [
        it("Nikon Z 7II body + NIKKOR Z 70-200mm f/2.8", 1900),
        it("Nikon Nikkor Z 70-200mm f/2.8 VR S", 1700),
        it("Nikon Z7 w/ Z 70-200 f4", 1500), it("Nikon Z70 body", 2100)]}))
    [r] = mub.measure(cards, cap)
    assert r["off_bands"] and not r["on_bands"]              # newly gated
    assert len(r["dropped"]) == 3 and not r["added"]
    assert os.environ.get("MADDI_USED_BOUNDARY") is None     # switch restored


# ── 2027-01-02: bracketed names, book grades, other makers' lenses ───────────
import refresh_used_prices as rup  # noqa: E402


def _listing(name, price, cond="Used"):
    return {"name": name, "price": str(price), "currency": "USD", "condition": cond}


def _card_file(tmp_path, name, category, bands=None, **pricing):
    used = {"bands": bands or {}}
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"identity": {"display_name": name, "category": category},
                             "pricing": dict(pricing, used_market=used)}), encoding="utf-8")
    return p


def _bands(p):
    return json.loads(p.read_text(encoding="utf-8"))["pricing"]["used_market"]["bands"]


def test_parenthesis_is_not_searched_for_or_required(tmp_path):
    p = _card_file(tmp_path, "Sony A7 IV (ILCE-7M4)", "body")
    card = json.loads(p.read_text(encoding="utf-8"))
    assert rup.used_query(card) == "Sony A7 IV"
    items = [_listing("Sony a7 IV ILCE-7M4 33MP Body", 1500 + i) for i in range(3)]
    assert rup.refresh_card(p, items) and _bands(p) == {"pre_owned": 1500.0}


def test_used_query_keeps_an_authored_query_and_plain_names():
    q = lambda name, **pr: rup.used_query({"identity": {"display_name": name}, "pricing": pr})
    assert q("X (Y)", used_query="Mine (kept)") == "Mine (kept)"
    assert q("Nikon 85mm f/1.4 (AF-S G / AF D / AI-S)") == "Nikon 85mm f/1.4"
    assert q("Canon EOS R5") == "Canon EOS R5"
    assert q("(only)") == "(only)"


def test_books_never_price_a_camera():
    books = [_listing("Canon EOS Rebel T2i / 550D For Dummies", 4.72, c)
             for c in ("Very Good", "Good", "Acceptable", "Like New")]
    cams = [_listing("Canon EOS Kiss X4 / Rebel T2i / 550D", 88 + i) for i in range(3)]
    assert rup.compute_bands(books + cams, "Canon EOS 550D") == ({"pre_owned": 88.0}, 3)
    assert rup.condition_slug("Very Good - Refurbished") == "refurbished"


def test_another_makers_lens_never_prices_a_lens_card():
    q = "Canon 24mm f/1.4"
    items = [_listing("Rokinon 24mm f1.4 Canon EF Lens", 225)] + [
        _listing("Canon EF 24mm f1.4 L II USM", 440 + i) for i in range(3)]
    assert rup.compute_bands(items, q, lens=True)[0] == {"pre_owned": 440.0}
    assert rup.compute_bands(items, q)[0] == {"pre_owned": 225.0}      # a body card: kits stay
    assert rup.other_maker("Sigma 24mm f1.4 Art for Canon", "Sigma 24mm f/1.4") is None
    assert rup.other_maker("Voigtl\u00e4nder Nokton 58mm for Nikon", "Nikon 58mm") == "voigtlander"
    assert rup.other_maker("Sony Zeiss Sonnar 35mm", "Sony Sonnar 35mm") is None


def test_price_set_by_another_maker_is_cleared_not_kept(tmp_path):
    p = _card_file(tmp_path, "Nikon 58mm f/1.4", "lens", bands={"pre_owned": 355.99})
    other = [_listing("Voigtlander Nokton 58mm f1.4 for Nikon", 356 + i) for i in range(7)]
    assert rup.refresh_card(p, other, dry_run=True) and _bands(p) == {"pre_owned": 355.99}
    assert rup.refresh_card(p, other) and _bands(p) == {}


def test_a_merely_thin_night_keeps_the_price(tmp_path):
    p = _card_file(tmp_path, "Nikon 58mm f/1.4", "lens", bands={"pre_owned": 900.0})
    assert not rup.refresh_card(p, [_listing("Nikon AF-S 58mm f1.4 G", 910)])
    assert _bands(p) == {"pre_owned": 900.0}


def test_a7r_iv_never_prices_the_a7_iv(tmp_path):
    p = _card_file(tmp_path, "Sony A7 IV (ILCE-7M4)", "body")
    items = [_listing("Sony Alpha a7R IV-A 61MP Mirrorless Digital Camera Body", 687.29)] + [
        _listing("Sony Alpha a7 IV Mirrorless Camera Body 33MP", 1200 + i) for i in range(3)]
    assert rup.refresh_card(p, items) and _bands(p) == {"pre_owned": 1200.0}


def test_bracketed_words_stay_the_cards_own():
    name = "Nikon 85mm f/1.4 (AF-S G / AF D / AI-S)"
    items = [_listing(t, 400) for t in ("Nikon AF NIKKOR 85mm f/1.4D IF",
                                        "Nikon AF-S NIKKOR 85mm f/1.4G", "Nikon Ai-S 85mm f/1.4")]
    assert rup.compute_bands(items, "Nikon 85mm f/1.4", lens=True, name=name)[1] == 3
    assert rup.compute_bands(items, "Nikon 85mm f/1.4", lens=True)[1] == 1


def test_price_set_by_a_longer_model_code_is_cleared(tmp_path):
    p = _card_file(tmp_path, "Sony FE 400mm f/4.5 GM OSS", "lens", bands={"pre_owned": 1174.0})
    zooms = [_listing("Sony FE 100-400mm F4.5-5.6 GM OSS Lens", 1174 + i) for i in range(9)]
    assert rup.refresh_card(p, zooms) and _bands(p) == {}


def test_a_junk_or_new_listing_is_not_grounds_to_clear(tmp_path):
    p = _card_file(tmp_path, "Nikon 58mm f/1.4", "lens", bands={"pre_owned": 900.0})
    assert not rup.refresh_card(p, [
        _listing("Voigtlander 58mm f1.4 for Nikon", 400, "New"),
        _listing("Voigtlander 58mm f1.4 lens cap for Nikon", 9)])
    assert _bands(p) == {"pre_owned": 900.0}


@pytest.mark.parametrize("query,title,other", [
    ("Nikon Nikkor 50mm f/2", "Nikon AF Nikkor 50mm f/1.8D", True),
    ("Nikon Nikkor 50mm f/2", "Nikon Micro Nikkor 50mm F2.8", True),
    ("Nikon Nikkor 50mm f/2", "Nikon Nikkor-H Auto 50mm f/2 Non-Ai", False),
    ("Nikon Nikkor 50mm f/2", "Nikon NIKKOR 50mm 1:2 for F2 camera", False),
    ("Nikon Nikkor 50mm f/2", "Nikon Nikkor 50mm F2.0 Ai", False),
    ("Nikon Nikkor 50mm f/2", "Nikon Nikkor 50mm lens", False),
    ("Nikon Nikkor 200mm f/4", "Nikon Nikkor 70-200mm f/4-5.6", False),
    ("Canon 24mm f/1.4", "Canon 24mm f/2.8", False),            # '1.4' is a required word already
])
def test_whole_number_aperture(query, title, other):
    assert rup.other_aperture(title, query) is other
