"""Every surface page wears the site chrome exactly once (page_shell, 2026-12-09).

The defect this guards: /fit/, /under/ and /aspect/ (3,234 pages) shipped with
no site stylesheet, header or footer, so a reader landing from search saw a
bare default-font page. Each family's card pages and hubs are checked.
"""
import re

import build_axis_pages as ax
import build_price_band_pages as pb
import build_usecase_fit_pages as uf

CHROME = (
    '<link rel="stylesheet" href="/css/maddi.css">',
    '<link rel="stylesheet" href="/css/cards-detail.css">',
    '<header class="header-compact">',
    'id="detail-search-input"',
    '<article class="card-detail shell-body">',
    '<footer class="card-footer">',
)


def _assert_shell(html, where):
    for marker in CHROME:
        assert html.count(marker) == 1, f"{where}: {marker!r} x{html.count(marker)}"
    # stylesheets load before any page-local <style>, so page rules refine them
    if "<style" in html:
        assert html.index("/css/cards-detail.css") < html.index("<style"), where
    # the page's content sits between header and footer, and the beacon after
    assert html.index("</header>") < html.index("<h1") < html.index("<footer"), where
    assert html.index("</footer>") < html.index("/js/beacon.js"), where
    # no page-local rule fights the container for the body's width or font
    for block in re.findall(r"<style>(.*?)</style>", html, flags=re.S):
        assert not re.search(r"(^|[}\s])body\s*\{", block), f"{where}: body rule in page <style>"


def _fit_card(cid):
    return {"card_id": cid, "identity": {"display_name": cid, "category": "body"}}


def test_fit_pages_wear_shell(tmp_path):
    cards = [_fit_card("sony-a7iv")]
    guides = [{"id": "cameras-for-street", "display_name": "Street",
               "ranked": [{"card_id": "sony-a7iv"}]}]
    uf.build_pages(cards, guides, str(tmp_path), "https://x.com")
    _assert_shell((tmp_path / "fit" / "sony-a7iv" / "index.html").read_text(), "fit card")
    _assert_shell((tmp_path / "fit" / "index.html").read_text(), "fit hub")


def test_under_pages_wear_shell(tmp_path):
    cards = [{"card_id": f"c{i}", "identity": {"category": "body", "display_name": f"c{i}"},
              "pricing": {"current_new_usd": p}} for i, p in enumerate((100, 200, 300))]
    pb.build_pages(cards, [], str(tmp_path), "https://x.com")
    _assert_shell((tmp_path / "under" / "cameras-under-500" / "index.html").read_text(),
                  "under band")
    _assert_shell((tmp_path / "under" / "index.html").read_text(), "under hub")


def test_aspect_pages_wear_shell(tmp_path):
    srcs = [{"source_id": f"s{i}", "source_type": "youtube", "url": f"https://x/{i}",
             "weight": 1.0, "quote_excerpt": f"take {i}"} for i in range(6)]
    card = {"card_id": "sony-a7iv", "identity": {"display_name": "Sony A7 IV"},
            "sources": [], "detail_axes": [],
            "lead_axes": [{"axis_id": "video_capability", "display_name": "Video",
                           "sentiment": {"pos": 65, "neu": 25, "neg": 17, "total": 107,
                                         "sources": srcs}}]}
    ax.build_pages([card], str(tmp_path), "https://x.com")
    _assert_shell((tmp_path / "aspect" / "sony-a7iv" / "video_capability" / "index.html")
                  .read_text(), "aspect")
