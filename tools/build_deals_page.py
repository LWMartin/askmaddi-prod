"""build_deals_page.py — /deals/: Adorama coupon deals that still hold tonight.

Reads data/deals.json (added by hand with `tools/deals.py add`), checks each
deal against the newest Adorama feed snapshot (deals.judge: 14-day cap, listed
New and in stock, price unchanged), and writes:

  browser/deals/index.html  the page, in the site shell
  browser/deals/live.json   the live set (for card badges); both change only when it does

Runs nightly from nightly_used_prices.sh, independent of whether any card
changed, because a deal ages out on the calendar, not on a price move. Prints
every hidden deal with its reason. No snapshot = no deals shown (fail closed).

    python3 tools/build_deals_page.py [--store DIR] [--today YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import build_site as B
import deals as D
import page_commerce as PC
import page_shell as PS

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = "/home/phantomops/feed-snapshots/adorama"

DEALS_CSS = (
    ".deal{border:1px solid var(--color-border-light,#e7e2dc);border-radius:12px;"
    "padding:1rem 1.1rem;margin:1rem 0;background:var(--color-surface,#fff)}"
    ".deal h2{font-size:1.05rem;margin:0 0 .5rem;line-height:1.35}"
    ".deal-price{font-size:1.5rem;font-weight:700;margin:.25rem 0}"
    ".deal-was{color:#8a8580;font-size:.95rem;font-weight:400;margin-left:.4rem}"
    ".deal-code{display:inline-block;font-family:ui-monospace,Menlo,monospace;font-weight:700;"
    "letter-spacing:.04em;border:1px dashed #e07a50;border-radius:6px;padding:.1rem .45rem;"
    "background:#fdf3ee}"
    ".deal-meta{color:#8a8580;font-size:.8rem;margin:.6rem 0 0}"
    ".deal .mc-btns{margin-top:.75rem}"
    ".deal::after{content:'';display:block;clear:both}"
    ".deal-img{float:right;width:150px;height:150px;object-fit:contain;margin:0 0 .5rem 1rem;"
    "background:#fff;border-radius:8px}"
    "@media (max-width:600px){.deal-img{float:none;display:block;width:100%;height:200px;margin:0 0 .75rem}}"
    ".deal-review{display:inline-block;margin-top:.5rem;font-weight:600}"
)


def _fmt_date(iso):
    d = date.fromisoformat(iso)
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def _money(x):
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"


def render_deal(d):
    save = round(d["orig_price"] - d["deal_price"], 2)   # 749.95-349.95 is 400.00000000000006
    pct = round(save / d["orig_price"] * 100)
    review = (f'<a class="deal-review" href="/cards/{B.esc(d["card_id"])}/">'
              f'Our sourced review →</a>' if d.get("card_id") else "")
    link = PC.cta_anchor("See it at Adorama", d.get("link_url") or d["affiliate_url"],
                         d.get("category") or "deal", "mc-btn mc-new")
    img = (f'<img class="deal-img" src="{B.esc(d["image_url"])}" alt="{B.esc(d["title"])}" '
           f'loading="lazy" referrerpolicy="no-referrer">' if d.get("image_url") else "")
    if d.get("ends_on"):
        when = (f"Adorama's promotion runs through {_fmt_date(d['ends_on'])}; this deal comes "
                f"down then. We check the listing and its list price against Adorama's feed "
                f"every night.")
    else:
        when = (f"Codes carry no end date, so if it's refused at checkout, the promotion has "
                f"ended. We check the listing and its list price against Adorama's feed every "
                f"night; this deal comes down by {_fmt_date(d['expires_on'])}.")
    return f"""
      <section class="deal">
        {img}
        <h2>{B.esc(d["title"])}</h2>
        <p class="deal-price">{_money(d["deal_price"])} with code <span class="deal-code">{B.esc(d["coupon_code"])}</span>
          <span class="deal-was">list {_money(d["orig_price"])} · save {_money(save)} ({pct}%)</span></p>
        <div class="mc-btns">{link}</div>
        {review}
        <p class="deal-meta">Adorama sent us this code on {_fmt_date(d["sent_on"])}. {when}</p>
      </section>"""


def render_page(live, base_url=B.BASE_URL):
    canonical = f"{base_url}/deals/"
    # An empty deals page is thin: keep it out of the index until a deal is live
    # (build_site also lists /deals/ in the sitemap only while one is).
    robots = "" if live else '\n<meta name="robots" content="noindex">'
    body = ("\n".join(render_deal(d) for d in live) if live else
            '\n      <p class="deal-none">No live deals right now. When Adorama sends us a coupon, '
            'it appears here for up to two weeks.</p>')
    desc = ("Camera gear deals and coupon codes on cameras, lenses and optics from Adorama, "
            "each checked nightly against Adorama's own listing and price.")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Camera Gear Deals &amp; Coupon Codes | AskMaddi</title>
<link rel="canonical" href="{B.esc(canonical)}">{robots}
<meta name="description" content="{B.esc(desc)}">
<meta property="og:title" content="Camera Gear Deals &amp; Coupon Codes — AskMaddi">
<meta property="og:url" content="{B.esc(canonical)}">
{PS.head_assets()}<style>{PC.STRIP_CSS}{DEALS_CSS}</style>
</head>
<body data-page="deals">
{PS.open_page()}      <h1>Camera Gear Deals &amp; Coupon Codes</h1>
      <p class="g-criteria-intro">Current coupon codes on cameras, lenses and optics from Adorama,
        shown only while Adorama's own listing and list price still match the deal they sent us.
        We check every deal against Adorama's feed nightly and take it down when it no longer holds.
        We don't pick these for quality — follow a product to its sourced review for that.</p>
{body}
      <p class="mc-disc">{PC.DISCLOSURE}</p>
{PS.close_page()}{PC.measure_tags()}</body>
</html>
"""


def build(deals_path, store, out_dir, today):
    deals = D.load_deals(deals_path)
    wanted = {d.get("sku") for d in deals if d.get("sku")}
    sdate, index = D.snapshot_rows(store, wanted, today) if wanted else (None, "no deals")
    live, hidden = D.judge(deals, today, (sdate, index))
    # A photo we host ourselves (browser/images/deals/<sku>.webp, added by hand)
    # wins over the feed's image link: it can't break or change under us.
    for d in live:
        if (Path(out_dir) / "images" / "deals" / f"{d.get('sku')}.webp").is_file():
            d["image_url"] = f"/images/deals/{d['sku']}.webp"
    out = Path(out_dir) / "deals"
    out.mkdir(parents=True, exist_ok=True)
    page = render_page(live)
    live_json = json.dumps({"deals": live}, indent=2) + "\n"
    for name, text in (("index.html", page), ("live.json", live_json)):
        p = out / name
        if not p.exists() or p.read_text(encoding="utf-8") != text:
            p.write_text(text, encoding="utf-8")   # untouched when unchanged: no heartbeat dirt
    return live, hidden


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build /deals/ from data/deals.json.")
    ap.add_argument("--deals", default=str(D.DEALS_PATH))
    ap.add_argument("--store", default=DEFAULT_STORE, help="Adorama feed snapshot store")
    ap.add_argument("--output-dir", default=str(ROOT / "browser"))
    ap.add_argument("--today", default=None, help="YYYY-MM-DD (default: today)")
    a = ap.parse_args(argv)
    today = date.fromisoformat(a.today) if a.today else date.today()
    live, hidden = build(a.deals, a.store, a.output_dir, today)
    print(f"deals: {len(live)} live, {len(hidden)} hidden")
    for h in hidden:
        print(f"  hidden: {h.get('title', '?')[:60]} — {h['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
