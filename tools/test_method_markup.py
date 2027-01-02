"""The method, said in markup and links (2026-12-14): WebPage JSON-LD on every
card (isBasedOn the source reviews, publisher.publishingPrinciples -> /method/),
/method/ in the sitemap and llms.txt, footers pointing there, and still no
rating markup anywhere (the Aug 17 / Sep 2 ruling)."""
import json
import re
from pathlib import Path

import build_site as B

ROOT = Path(__file__).resolve().parent.parent


def _card(n_src=3):
    return {"card_id": "x", "identity": {"display_name": "Sony A7 IV", "brand": "Sony"},
            "sources": [{"url": f"https://www.youtube.com/watch?v={i}"} for i in range(n_src)]
            + [{"url": "https://www.youtube.com/watch?v=0"}, {"url": ""}]}


def test_webpage_jsonld_states_basis_and_principles():
    d = json.loads(B.webpage_jsonld(_card(), "https://askmaddi.com/cards/x/"))
    assert d["@type"] == "WebPage" and d["about"]["name"] == "Sony A7 IV"
    assert d["isBasedOn"] == [f"https://www.youtube.com/watch?v={i}" for i in range(3)]  # deduped, blanks out
    assert d["publisher"]["publishingPrinciples"] == "https://askmaddi.com/method/"
    assert "star rating" in d["description"]
    assert len(json.loads(B.webpage_jsonld(_card(60), "u"))["isBasedOn"]) == 40


def test_no_rating_markup_in_any_card_jsonld():
    out = B.webpage_jsonld(_card(), "u") + B.breadcrumb_jsonld(_card(), "u")
    assert not re.search(r"ratingValue|aggregateRating", out, re.I)


def test_sitemap_llms_and_footers_point_to_method(tmp_path):
    assert "/method/" in B.SITEMAP_STATIC_PAGES
    B.write_llms_txt(tmp_path, [])
    assert "https://askmaddi.com/method/" in (tmp_path / "llms.txt").read_text()
    src = (ROOT / "tools" / "build_site.py").read_text()
    assert 'href="/mission.html">Our method' not in src
    assert src.count('href="/method/">Our method') >= 6
    page = (ROOT / "browser" / "method" / "index.html").read_text()
    assert "<h1>How AskMaddi counts reviews</h1>" in page and "ratingValue" not in page


def test_no_page_type_emits_a_bare_product():
    """Google treats every Product node as a product snippet and wants offers,
    review or aggregateRating on it (Search Console critical issue, 2027-01-02).
    Only the card page's own schema_org_jsonld may say Product."""
    import re
    from pathlib import Path
    tools = Path(__file__).resolve().parent
    found = {p.name: len(re.findall(r"""['"]@type['"]\s*:\s*['"]Product['"]""", p.read_text(encoding="utf-8")))
             for p in tools.glob("build_*.py")}
    assert {k: n for k, n in found.items() if n} == {"build_site.py": 1}

