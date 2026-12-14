"""Tests for deals.py + build_deals_page.py — Adorama coupon deals.

The email fixture is the real 2026-12-09 Adorama email, verbatim.
"""
import json
from datetime import date

import build_deals_page as BD
import deals as D

EMAIL = """Fujifilm instax mini Evo Cinema 3-in-1 Hybrid Instant Camera, Bundle with Daylight 20 Exposure Film Pack, 32GB microSDHC Memory Card and OTG Card Reader





Orig Price: $409.00

Price After Coupon Code: $299.00

Coupon Code: ADORAMA110

Link: https://www.adorama.com/fujifilm-instax-mini-evo-cinema-instant-camera/p/fjimnevocia

COPY ENTIRE LINK

Link with Tracking: https://prf.hn/click/camref:1101l5Pw9q/creativeref:1011l227819

Partnerize Creative ID: 1011l227819
"""
TODAY = date(2026, 12, 9)


def _deal(**kw):
    e, problems = D.parse_email(EMAIL)
    assert not problems
    e["sent_on"] = "2026-12-09"
    e.update(kw)
    return e


def _row(sku="fjimnevocia", price="409.00", condition="N", stock="In Stock"):
    return {"product_url": f"https://www.adorama.com/x/p/{sku}", "price": price,
            "condition": condition, "stock_status": stock}


def _snap(tmp_path, rows, day="2026-12-09"):
    store = tmp_path / "store"
    store.mkdir(exist_ok=True)
    (store / f"{day}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return store


# ── parsing ────────────────────────────────────────────────────────────────
def test_parses_the_real_email():
    e, problems = D.parse_email(EMAIL)
    assert problems == []
    assert e["title"].startswith("Fujifilm instax mini Evo Cinema")
    assert (e["orig_price"], e["deal_price"]) == (409.0, 299.0)
    assert e["coupon_code"] == "ADORAMA110"
    assert e["sku"] == "fjimnevocia"
    assert e["affiliate_url"] == "https://prf.hn/click/camref:1101l5Pw9q/creativeref:1011l227819"
    assert e["creative_id"] == "1011l227819"


def test_refuses_a_link_off_our_account_and_a_non_saving():
    bad = EMAIL.replace("camref:1101l5Pw9q", "camref:999xyz").replace("$299.00", "$409.00")
    _, problems = D.parse_email(bad)
    assert any("our account" in p for p in problems)
    assert any("not below the original" in p for p in problems)


def test_refuses_an_email_missing_the_code():
    _, problems = D.parse_email(EMAIL.replace("Coupon Code: ADORAMA110", ""))
    assert "missing coupon_code" in problems


def test_sku_of_reads_wrapped_and_plain_urls():
    assert D.sku_of("https://www.adorama.com/a-b/p/CA1428AF2U") == "ca1428af2u"
    assert D.sku_of("https://adorama.prf.hn/click/camref:1/destination:"
                    "https%3A%2F%2Fwww.adorama.com%2Fx%2Fp%2Fnk5018afdu") == "nk5018afdu"
    assert D.sku_of("https://prf.hn/click/camref:1101l5Pw9q/creativeref:1011l227819") == ""


def test_repaste_replaces_and_resets_the_clock():
    old = _deal(sent_on="2026-11-20")
    new = _deal(sent_on="2026-12-09")
    out = D.add_deal([old], new)
    assert len(out) == 1 and out[0]["sent_on"] == "2026-12-09"


# ── the nightly check ──────────────────────────────────────────────────────
def _judge(tmp_path, deals, rows, day="2026-12-09", today=TODAY):
    store = _snap(tmp_path, rows, day)
    snap = D.snapshot_rows(store, {d["sku"] for d in deals}, today)
    return D.judge(deals, today, snap)


def test_live_when_listed_in_stock_at_the_original_price(tmp_path):
    live, hidden = _judge(tmp_path, [_deal()], [_row()])
    assert [d["sku"] for d in live] == ["fjimnevocia"] and hidden == []
    assert live[0]["expires_on"] == "2026-12-23"


def test_cap_is_14_days(tmp_path):
    live, _ = _judge(tmp_path, [_deal(sent_on="2026-11-25")], [_row()])   # day 14: shown
    assert len(live) == 1
    live, hidden = _judge(tmp_path, [_deal(sent_on="2026-11-24")], [_row()])  # day 15: hidden
    assert live == [] and "cap 14" in hidden[0]["reason"]


def test_hidden_when_absent_out_of_stock_or_used(tmp_path):
    for rows in ([], [_row(stock="Out of Stock")], [_row(condition="U")], [_row(sku="other")]):
        live, hidden = _judge(tmp_path, [_deal()], rows)
        assert live == [] and "not listed New and in stock" in hidden[0]["reason"]


def test_hidden_when_adorama_moved_the_list_price(tmp_path):
    live, hidden = _judge(tmp_path, [_deal()], [_row(price="379.00")])
    assert live == [] and "no longer matches" in hidden[0]["reason"]
    live, _ = _judge(tmp_path, [_deal()], [_row(price="409.95")])   # within $1
    assert len(live) == 1


def test_fails_closed_without_a_fresh_snapshot(tmp_path):
    live, hidden = _judge(tmp_path, [_deal()], [_row()], day="2026-12-05")
    assert live == [] and "older than 2 days" in hidden[0]["reason"]
    snap = D.snapshot_rows(tmp_path / "nowhere", {"fjimnevocia"}, TODAY)
    live, hidden = D.judge([_deal()], TODAY, snap)
    assert live == [] and "no fresh feed snapshot" in hidden[0]["reason"]


# ── the page ───────────────────────────────────────────────────────────────
def _build(tmp_path, deals, rows, today=TODAY):
    dp = tmp_path / "deals.json"
    dp.write_text(json.dumps({"deals": deals}))
    store = _snap(tmp_path, rows)
    out = tmp_path / "browser"
    BD.build(str(dp), str(store), str(out), today)
    return out / "deals"


def test_page_shows_code_prices_and_honest_meta(tmp_path):
    d = _build(tmp_path, [_deal()], [_row()])
    html = (d / "index.html").read_text()
    assert "ADORAMA110" in html and "$299" in html and "list $409" in html
    assert "save $110 (27%)" in html
    assert "Adorama sent us this code on Dec 9, 2026" in html
    assert "comes down by Dec 23, 2026" in html
    assert 'href="https://prf.hn/click/camref:1101l5Pw9q/creativeref:1011l227819"' in html
    assert 'rel="nofollow noopener sponsored" data-out data-retailer="adorama"' in html
    assert '<header class="header-compact">' in html and '<footer class="card-footer">' in html
    assert json.loads((d / "live.json").read_text())["deals"][0]["sku"] == "fjimnevocia"


def test_page_empty_state_and_no_rewrite_when_unchanged(tmp_path):
    d = _build(tmp_path, [_deal(sent_on="2026-11-01")], [_row()])
    page = d / "index.html"
    assert "No live deals right now" in page.read_text()
    before = page.stat().st_mtime_ns
    _build(tmp_path, [_deal(sent_on="2026-11-01")], [_row()])
    assert page.stat().st_mtime_ns == before      # unchanged page is not rewritten


# ── the card badge (build_site) ────────────────────────────────────────────
import build_site as B


def _card(cid, new_url=""):
    return {"card_id": cid, "pricing": {"current_new_url": new_url} if new_url else {}}


def _live(tmp_path, deals):
    p = tmp_path / "live.json"
    p.write_text(json.dumps({"deals": deals}))
    return p


def test_overlay_matches_exact_sku_or_card_id_only(tmp_path):
    live = _live(tmp_path, [_deal(), _deal(sku="zz9", coupon_code="X", card_id="nikon-z8")])
    cards = [
        _card("instax", "https://adorama.prf.hn/click/camref:1101l5Pw9q/destination:"
                        "https%3A%2F%2Fwww.adorama.com%2Ffuji-x%2Fp%2FFJIMNEVOCIA"),
        _card("nikon-z8"),
        _card("near-miss", "https://www.adorama.com/fuji-x/p/fjimnevociab"),
        _card("no-price"),
    ]
    B.apply_deals_overlay(cards, live)
    got = {c["card_id"]: c.get("deal", {}).get("coupon_code") for c in cards}
    assert got == {"instax": "ADORAMA110", "nikon-z8": "X", "near-miss": None, "no-price": None}


def test_overlay_absent_file_is_a_no_op(tmp_path):
    cards = [_card("instax", "https://www.adorama.com/x/p/fjimnevocia")]
    B.apply_deals_overlay(cards, tmp_path / "missing.json")
    assert "deal" not in cards[0]


def test_badge_renders_code_and_prices_and_degrades_on_bad_data():
    html = B.deal_badge({"deal": _deal()})
    assert "ADORAMA110" in html and "$299" in html and "$409" in html
    assert 'href="/deals/"' in html
    assert B.deal_badge({}) == ""
    assert B.deal_badge({"deal": _deal(deal_price=409.0)}) == ""   # not a saving
    assert B.deal_badge({"deal": {"coupon_code": "X"}}) == ""        # missing prices


# ── 2026-12-11: stated windows, feed image, our tracked link ───────────────
BINOC = """Save $400 on the Fujinon Techno-Stabi 16x28 Waterproof Porro Prism Binoculars with 4 Degree Angle of View





Orig Price: $949

Price After Coupon Code: $549

Coupon Code: ADORAMA400

Link: https://www.adorama.com/fujinon-16-x-28-techno-stabi-image-stabilized-binoculars/p/fu600022987?

COPY ENTIRE LINK

Link with Tracking: https://prf.hn/click/camref:1101l5Pw9q/creativeref:1011l227818

Partnerize Creative ID: 1011l227818

11/27-11/30
"""
OUR = ("https://adorama.prf.hn/click/camref:1101l5Pw9q/creativeref:1110l15401/destination:"
       "https%3A%2F%2Fwww.adorama.com%2Fx%2Fp%2Ffjimnevocia")


def test_parses_the_binocular_email_and_ignores_its_date_line(tmp_path):
    e, problems = D.parse_email(BINOC)
    assert problems == []
    assert e["title"].startswith("Fujinon Techno-Stabi 16x28")       # "Save $400 on the" dropped
    assert (e["orig_price"], e["deal_price"], e["sku"]) == (949.0, 549.0, "fu600022987")
    em = tmp_path / "e.txt"
    em.write_text(BINOC)
    dp = tmp_path / "deals.json"
    assert D.main(["add", "--email", str(em), "--sent-on", "2026-12-09",
                   "--deals", str(dp), "--apply"]) == 0
    (d,) = json.loads(dp.read_text())["deals"]
    assert "ends_on" not in d                 # "11/27-11/30" rode on a Dec 9 email: not a window
    assert D.main(["add", "--email", str(em), "--sent-on", "2026-12-09", "--ends-on",
                   "2026-12-20", "--deals", str(dp), "--apply"]) == 0
    (d,) = json.loads(dp.read_text())["deals"]
    assert d["ends_on"] == "2026-12-20"       # set by hand only


def test_a_stated_end_hides_the_deal_after_it(tmp_path):
    deal = _deal(sent_on="2026-11-27", ends_on="2026-11-30")
    live, _ = _judge(tmp_path, [deal], [_row()], day="2026-11-30", today=date(2026, 11, 30))
    assert live and live[0]["expires_on"] == "2026-11-30"              # last day: still up
    live, hidden = _judge(tmp_path, [deal], [_row()], day="2026-12-01", today=date(2026, 12, 1))
    assert live == [] and "promotion ended 2026-11-30" in hidden[0]["reason"]


def test_live_deal_takes_image_and_our_link_from_the_feed_row(tmp_path):
    row = dict(_row(), product_url=OUR, image_url="http://www.adorama.com/images/x.jpg")
    live, _ = _judge(tmp_path, [_deal()], [row])
    assert live[0]["link_url"] == OUR                                  # our creative, exact product
    assert live[0]["image_url"] == "https://www.adorama.com/images/x.jpg"
    other = dict(row, product_url="https://www.adorama.com/x/p/fjimnevocia")   # not tracked
    live, _ = _judge(tmp_path, [_deal()], [other])
    assert live[0]["link_url"] == _deal()["affiliate_url"]             # falls back to the email's


def test_page_shows_image_window_and_uses_our_link(tmp_path):
    row = dict(_row(), product_url=OUR, image_url="https://img/x.jpg")
    d = _build(tmp_path, [_deal(ends_on="2026-12-15")], [row])
    html = (d / "index.html").read_text()
    assert '<img class="deal-img" src="https://img/x.jpg"' in html
    assert f'href="{OUR}"' in html
    assert "runs through Dec 15, 2026" in html and "carry no end date" not in html


def test_self_hosted_photo_wins_over_the_feed_image(tmp_path):
    row = dict(_row(), image_url="https://img/feed.jpg")
    (tmp_path / "browser" / "images" / "deals").mkdir(parents=True)
    (tmp_path / "browser" / "images" / "deals" / "fjimnevocia.webp").write_bytes(b"RIFF")
    d = _build(tmp_path, [_deal()], [row])
    html = (d / "index.html").read_text()
    assert 'src="/images/deals/fjimnevocia.webp"' in html and "img/feed.jpg" not in html


def test_saving_is_rounded_to_cents(tmp_path):
    deal = _deal(orig_price=749.95, deal_price=349.95)
    html = (_build(tmp_path, [deal], [_row(price="749.95")]) / "index.html").read_text()
    assert "save $400 (53%)" in html


# ── 2026-12-14: named for search; indexed only while a deal is live ────────
def test_page_named_for_search_and_indexable_while_live(tmp_path):
    html = (_build(tmp_path, [_deal()], [_row()]) / "index.html").read_text()
    assert "<title>Camera Gear Deals &amp; Coupon Codes | AskMaddi</title>" in html
    assert "<h1>Camera Gear Deals &amp; Coupon Codes</h1>" in html
    assert 'name="robots"' not in html


def test_empty_page_is_noindex(tmp_path):
    html = (_build(tmp_path, [_deal(sent_on="2026-11-01")], [_row()]) / "index.html").read_text()
    assert '<meta name="robots" content="noindex">' in html


def test_sitemap_lists_deals_only_while_live(tmp_path):
    (tmp_path / "deals").mkdir()
    (tmp_path / "deals" / "live.json").write_text(json.dumps({"deals": [_deal()]}))
    assert B.live_deal_count(tmp_path) == 1
    B.write_sitemap(tmp_path, [], deals_live=True)
    assert "https://askmaddi.com/deals/" in (tmp_path / "sitemap.xml").read_text()
    B.write_sitemap(tmp_path, [], deals_live=False)
    assert "/deals/" not in (tmp_path / "sitemap.xml").read_text()
    assert B.live_deal_count(tmp_path / "nowhere") == 0
