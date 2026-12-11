"""page_commerce.py — the retailer strip + measurement tags for the surface pages.

Why this exists (2026-12-08): of 4,394 served pages, the 4,042 surface pages
(/aspect/, /where-they-split/, /specs/, /fit/, /under/, /vs/) carried no
retailer button a reader could click, or carried one the beacon could not see,
and none loaded the Cloudflare beacon. Search and AI crawlers land readers on
exactly these pages, so a reader who arrived there could neither buy nor be
counted.

One module so every surface renders the SAME thing the card page renders:
  - CTAs come from build_site.new_cta / used_cta / amazon_cta, never a local
    copy — the Adorama-priced / Amazon-price-free doctrine lives there.
  - every anchor carries data-out + data-retailer + data-category, which is the
    whole contract beacon.js reads (outbound clicks → /ping → analytics_log).
  - the disclosure sits inside the strip, next to the links it discloses.

Surface pages are inline-styled and do not all load maddi.css, so the strip
carries its own small stylesheet (scoped .mc-* classes, no collisions).
"""
import build_site as B

DISCLOSURE = ("Disclosure: We earn a commission when you buy through links on "
              "this page, at no cost to you.")

STRIP_CSS = (
    ".mc-strip{margin:1rem 0 1.25rem;padding:.75rem .85rem;border:1px solid #e7e2dc;"
    "border-radius:10px;background:#fbf9f7}"
    ".mc-btns{display:flex;flex-wrap:wrap;gap:.5rem}"
    ".mc-btn{flex:1 1 9rem;text-align:center;padding:.55rem .8rem;border-radius:8px;"
    "font-weight:600;font-size:.9rem;text-decoration:none;border:1px solid #d9d2ca;"
    "color:#2b2b2b;background:#fff}"
    ".mc-btn.mc-new{background:#e07a50;border-color:#e07a50;color:#fff}"
    ".mc-disc{margin:.55rem 0 0;color:#8a8580;font-size:.75rem}"
)


def page_category(card):
    """The card's own lowercase category — the value the card page writes."""
    ident = card.get("identity") or {}
    return (ident.get("category") or card.get("category") or "unknown").strip().lower()


def cta_anchor(label, url, category, cls="mc-btn"):
    """One tracked affiliate anchor. The beacon contract is the three data-*
    attributes; the link itself is a plain direct href (no redirect hop)."""
    return (f'<a class="{cls}" href="{B.esc(url)}" target="_blank" '
            f'rel="nofollow noopener sponsored" data-out '
            f'data-retailer="{B.retailer_from_url(url)}" '
            f'data-category="{B.esc(category)}">{B.esc(label)} →</a>')


def retail_strip(card):
    """New (Adorama) · used (eBay) · Amazon (price-free, omitted when the card
    says it isn't sold there) — plus the disclosure, in one block."""
    cat = page_category(card)
    new_label, new_url = B.new_cta(card)
    used_label, used_url = B.used_cta(card)
    links = [cta_anchor(new_label, new_url, cat, "mc-btn mc-new"),
             cta_anchor(used_label, used_url, cat)]
    rung = B.amazon_cta(card)
    if rung:
        links.append(cta_anchor(rung[0], rung[1], cat))
    return (f'<style>{STRIP_CSS}</style>\n'
            f'<div class="mc-strip"><div class="mc-btns">{"".join(links)}</div>'
            f'<p class="mc-disc">{DISCLOSURE}</p></div>')


ROW_CSS = (".mc-row-link{margin-left:.6rem;font-weight:600;font-size:.85rem;"
           "color:#c4602f;text-decoration:none;white-space:nowrap}")


def row_price_link(card, channel):
    """One link for a list row, sent to WHERE the shown price is: 'new' →
    the Adorama rung, 'used'/'open-box' → the eBay rung. A row that says
    "$400 used" must not open a $700 new listing."""
    _, url = B.new_cta(card) if channel == "new" else B.used_cta(card)
    return cta_anchor(f"Shop {channel}", url, page_category(card), "mc-row-link")


def measure_tags():
    """Cloudflare Web Analytics + beacon.js (outbound clicks, AI referrals)
    + deals-badge.js (the /deals/ starburst, shown only while a deal is live).
    Goes just before </body>."""
    return (B.cf_beacon_tag() + '  <script src="/js/beacon.js" defer></script>\n'
            + '  <script src="/js/deals-badge.js" defer></script>\n')
