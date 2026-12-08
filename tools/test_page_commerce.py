"""Pins the 2026-12-08 surface-page commerce contract: every product surface page
(/aspect/, /where-they-split/, /specs/, /fit/, /under/, /vs/) carries tracked
retailer links, the disclosure, and both measurement scripts; every data-out
anchor site-wide carries the full beacon contract (retailer + category)."""
import copy
import json
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

import build_axis_pages as AX
import build_divergence_pages as DIV
import build_price_band_pages as PB
import build_site as B
import build_spec_qa_pages as SQ
import build_usecase_fit_pages as UF
import build_vs_pages as VS
import page_commerce as PC

ROOT = Path(__file__).resolve().parent.parent
CARD = json.loads((ROOT / "data/cards/canon-100-400mm-f5-6.json").read_text())
OUT = re.compile(r"<a [^>]*data-out[^>]*>")


def _contract(html, min_links=1):
    outs = OUT.findall(html)
    assert len(outs) >= min_links
    for a in outs:
        assert re.search(r'data-retailer="(adorama|ebay|amazon)"', a), a
        assert 'data-category="' in a and 'data-category="unknown"' not in a, a
        assert 'rel="nofollow noopener sponsored"' in a, a
    assert PC.DISCLOSURE in html or "We earn a commission" in html
    assert B.CF_BEACON_TOKEN in html
    assert '<script src="/js/beacon.js" defer></script>' in html
    assert html.index("/js/beacon.js") > html.index("<body")
    return outs


def _retailers(outs):
    return sorted(re.search(r'data-retailer="(\w+)"', a).group(1) for a in outs)


def test_aspect_page():
    ax = next(AX._eligible_axes(CARD))
    html = AX.render_axis_page(CARD, ax, "https://askmaddi.com")
    outs = _contract(html, 3)
    assert _retailers(outs) == ["adorama", "amazon", "ebay"]
    assert 'data-category="lens"' in html.split("<body", 1)[1][:60]


def test_divergence_specs_fit_pages():
    html, _ = DIV._render_card_page(CARD, "https://askmaddi.com")
    _contract(html, 2)
    pairs = SQ.spec_qa_pairs(CARD)
    _contract(SQ.render_spec_qa_page(CARD, "https://askmaddi.com", pairs), 2)
    guide = {"id": "g", "display_name": "G"}
    _contract(UF._render_card_page(CARD, [(guide, 1, 3)], "https://askmaddi.com"), 2)


def test_amazon_rung_omitted_when_absent_and_never_priced():
    card = copy.deepcopy(CARD)
    card.setdefault("pricing", {})["amazon_absent"] = True
    assert 'data-retailer="amazon"' not in PC.retail_strip(card)
    for label in re.findall(r'data-retailer="amazon"[^>]*>([^<]*)', PC.retail_strip(CARD)):
        assert not re.search(r"[$\d]", label)


@pytest.mark.parametrize("channel,host", [("new", "prf.hn"), ("used", "ebay"),
                                          ("open-box", "ebay")])
def test_under_row_goes_where_the_price_is(channel, host):
    a = PC.row_price_link(CARD, channel)
    url = re.search(r'href="([^"]*)"', a).group(1).replace("&amp;", "&")
    assert host in urllib.parse.urlparse(url).hostname
    assert f"Shop {channel}" in a


def test_under_page_and_unknown_rows():
    rows = [(CARD["card_id"], "X", 575.0, "used"), ("not-a-card", "Y", 10.0, "new")]
    html = PB._render("https://askmaddi.com", "s", "t", "h", "i", rows,
                      cards_by_id={CARD["card_id"]: CARD})
    outs = _contract(html, 1)
    assert len(outs) == 1                      # the unknown row gets no link, no crash
    bare = PB._render("https://askmaddi.com", "s", "t", "h", "i", rows)
    assert "data-out" not in bare and "We earn a commission" not in bare


def test_vs_page_ctas_tracked():
    other = json.loads((ROOT / "data/cards/sony-a7iv.json").read_text())
    _contract(VS.render_vs_page(CARD, other), 4)


def test_full_build_every_data_out_anchor_has_contract(tmp_path):
    """The whole site, built the way the publish runner builds it."""
    r = subprocess.run([sys.executable, str(ROOT / "tools/build_site.py"),
                        "--cards-dir", str(ROOT / "data/cards"), "--output-dir", str(tmp_path),
                        "--guides-dir", str(ROOT / "data/guides"), "--manifest", "--sitemap"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    product_families = ("aspect", "where-they-split", "specs", "fit", "vs", "cards")
    for f in tmp_path.rglob("*.html"):
        html = f.read_text(encoding="utf-8")
        for a in OUT.findall(html):
            assert re.search(r'data-retailer="(adorama|ebay|amazon)"', a), (f, a)
        rel = f.relative_to(tmp_path).parts
        if len(rel) > 2 and rel[0] in product_families:   # product pages, not hubs
            assert OUT.search(html), f
            assert "/js/beacon.js" in html and B.CF_BEACON_TOKEN in html, f
