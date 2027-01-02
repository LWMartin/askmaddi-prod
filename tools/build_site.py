#!/usr/bin/env python3
"""
build_site.py — AskMaddi static card-detail page generator (Phase 2 + Phase 4).

Reads full card JSON (the pipeline's card.vN.json shape) and emits a static,
crawlable detail page at  browser/cards/{card_id}/index.html  plus refreshes
browser/cards-manifest.json (the teaser-grid summary the homepage consumes).

Design: pure static HTML + the existing browser/css/maddi.css design system.
No client-side JSON loading — fast, shareable, SEO-friendly. Card detail uses
a small dedicated stylesheet (cards-detail.css) that extends, not replaces, the
shared tokens in maddi.css.

Usage:
    python tools/build_site.py --cards-dir data/cards/ --output-dir browser/
    python tools/build_site.py --card path/to/card.v4.json --output-dir browser/

Real-data discipline (the v1 photography corpus is honest about its gaps):
  - Missing pricing (0.0 / None)  -> render a "Check current price" CTA, never "$0".
  - confidence == "low"           -> show an honest confidence badge, don't hide it.
  - issue_clusters empty          -> omit the section rather than show an empty box.
  - We render exactly what the card says; we never invent data to fill the template.
"""

import argparse
import collections
import html
import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from product_aliases import catalog_aliases, key as alias_key, visible_aliases


# ─── Affiliate tags (match the live frontend / cards-manifest) ──────────────
# 2026-07-27: Associates REINSTATED after the no-traffic suspension; Lee
# reapplied at Amazon's direction. New tracking id is askmaddi20-20 (the old
# askmaddi-20 is dead and must never reappear — note it is NOT a substring of
# the new one, so any tripwire grepping the old string is silently useless).
AMAZON_TAG = "askmaddi20-20"
EBAY_CAMPID = "5339138080"
EBAY_RID = "711-53200-19255-0"

# ─── Amazon display doctrine while we have NO catalog API ───────────────────
# PA-API 5.0 is retired (May 2026) and closed to new registrations; the
# successor is the Creators API, whose eligibility floor is 10 qualifying sales
# in the TRAILING 30 DAYS — a recurring bar, not a one-time unlock. Separately,
# 3 qualifying sales in the first 180 days is what keeps the ASSOCIATES ACCOUNT
# alive; that is the clock that expired on us the first time. Until we hold API
# credentials the Associates agreement permits exactly one thing: a tagged link
# to a product detail page. It forbids displaying Amazon price, availability,
# star ratings, review counts, and Amazon-hosted imagery sourced any other way.
#
# THE INVARIANT: the Amazon rung is a LINK, never a price. amazon_cta() returns
# a fixed "See price on Amazon" label with no numeric ever interpolated. If you
# are about to put a number on the Amazon button, you are about to lose the
# account for the second time. The priced 'new' rung is Adorama, whose feed we
# are licensed to display — that asymmetry is deliberate, not an oversight.
#
# ASINs are exempt from the caching ban (storable indefinitely FOR LINKING),
# which is why data/asin_registry.json remains lawful and useful right now.

# ─── Adorama (Partnerize / prf.hn) — the priced 'buy new' affiliate network ──
# Partnerize 'tagging' is a URL WRAP (a deep-link that carries a destination
# adorama.com URL), NOT a query param like amazon/ebay — see partnerize_wrap().
PARTNERIZE_CAMREF = "1101l5Pw9q"
PARTNERIZE_CLICK_BASE = f"https://adorama.prf.hn/click/camref:{PARTNERIZE_CAMREF}"
PARTNERIZE_SHORT = "https://prf.hn/l/PlDklJx/"  # generic homepage fallback

# ─── Site identity (canonical URLs, OG, sitemap) ────────────────────────────
BASE_URL = "https://askmaddi.com"
SITE_NAME = "AskMaddi"

# ─── Cloudflare Web Analytics beacon (in-repo injection) ─────────────────────
# askmaddi.com is PROXIED (orange cloud), but Cloudflare's AUTOMATIC beacon
# injection never fired — confirmed absent a full day after the flip (a known
# free-plan / recently-flipped-zone soft spot). So we inject the beacon
# OURSELVES, in-repo, which is reliable and testable. The token is PUBLIC (it
# ships in client HTML, not a secret). If CF's automatic injection is ever
# enabled AND starts working, blank this token (or disable the CF auto-site) to
# avoid double-counting. Static hand-maintained pages (index.html, mission.html,
# …) carry the identical snippet hardcoded — keep them in sync on token rotation.
CF_BEACON_TOKEN = "babeddd948a14911ba69f569b7ecd6e1"


def cf_beacon_tag():
    """Cloudflare Web Analytics <script> (trailing newline), or '' when unset.
    Matches the exact snippet Cloudflare's dashboard emits (type=module)."""
    if not CF_BEACON_TOKEN:
        return ""
    return ('  <script type="module" '
            'src="https://static.cloudflareinsights.com/beacon.min.js" '
            f'data-cf-beacon=\'{{"token": "{CF_BEACON_TOKEN}"}}\'></script>\n')


def abs_url(path_or_url):
    """Absolute URL for OG/JSON-LD/sitemap. Pass-through if already absolute."""
    if not path_or_url:
        return ""
    if path_or_url.startswith(("http://", "https://")):
        return path_or_url
    return BASE_URL + ("" if path_or_url.startswith("/") else "/") + path_or_url


def fmt_date_human(iso_str):
    """ISO timestamp -> 'Jun 10, 2026'. Empty string on anything unparseable."""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        return f"{dt:%b} {dt.day}, {dt.year}"
    except (ValueError, TypeError):
        return ""


def days_since(iso_str):
    """Whole days between an ISO timestamp and now, or None if unparseable.

    Computed at RENDER, never read from the card. freshness.staleness_days is
    stored at build time and frozen — it reads 0 on a card five weeks old,
    because it was 0 the moment it was written. A derived value with a clock in
    it must not be persisted. (That field has no readers anywhere in either
    repo; it is scheduled for removal from the factory writer.)
    """
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - dt).days)


def synthesis_asof(card):
    """(date, days_ago) for the REVIEW SYNTHESIS — a different clock from price.

    The two must never be collapsed into one 'Last updated' stamp. Prices
    refresh nightly and cheaply; synthesis requires re-extracting every source
    and re-running the models, which does not scale nightly once the catalog
    reaches hundreds of cards. Showing one date implies the expensive clock
    ticks as fast as the cheap one — which would be advertising staleness to a
    recency-weighting engine, and would simply be untrue.
    """
    fresh = card.get("freshness", {}) or {}
    raw = fresh.get("last_built") or ""
    return fmt_date_human(raw), days_since(raw)


def used_price_asof(card):
    """ISO date the used band was fetched, or '' (honest absence, no fallback
    to build time — a build is not a price observation)."""
    pricing = card.get("pricing", {}) or {}
    used = pricing.get("used_market", {}) or {}
    return used.get("price_updated_at") or ""


def _iso_date(raw):
    """Date-grain (YYYY-MM-DD) from an ISO timestamp, or '' if unparseable."""
    if not raw:
        return ""
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).date().isoformat()
    except (ValueError, TypeError):
        return ""


def schema_published_date(card):
    """schema.org datePublished — the card's first-build date (freshness.
    created_at). Stable across rebuilds: when the page first entered the web."""
    return _iso_date((card.get("freshness", {}) or {}).get("created_at"))


def schema_modified_date(card):
    """schema.org dateModified — a PAGE-LEVEL 'content last changed' signal for
    recency-weighting answer engines (Lee's ruling 2026-08-10: nightly build).

    Anchored to real data timestamps — max(last_built, used-price refresh) —
    never build-time now(): the nightly rebuild is change-gated ('an unchanged
    price is not an event'), so these advance only on an actual change. That
    keeps this stamp honest AND rides the nightly price tick for priced cards,
    while unpriced cards truthfully show their real last-change date.

    Distinct from the two VISIBLE clocks (synthesis_asof / used_price_asof),
    which stay deliberately separate on the page — this is machine-readable
    page freshness, not a synthesis claim, so collapsing them here is correct."""
    fresh = card.get("freshness", {}) or {}
    used = (card.get("pricing", {}) or {}).get("used_market", {}) or {}
    dates = [d for d in (_iso_date(fresh.get("last_built")),
                         _iso_date(used.get("price_updated_at"))) if d]
    if not dates:
        # No build/price timestamp at all — fall back to first-build so the
        # field is still present and never post-dates publication.
        return schema_published_date(card)
    return max(dates)


def ensure_affiliate_tag(url):
    """Guarantee the affiliate tag on any amazon/ebay URL, idempotently.

    Cards built on-demand carry raw product URLs in pricing.current_new_url
    (cron populates affiliate_url later, or never for fresh builds). Every
    CTA URL must pass through here so no untagged link reaches the page.
    Sets params via urllib so existing tags are overwritten, never doubled.
    """
    if not url:
        return url
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = parts.netloc.lower()
    q = dict(parse_qsl(parts.query, keep_blank_values=True))
    # Amazon tagging RESTORED 2026-07-27 (Associates reinstated). Tagging a
    # link is always permitted; it is DISPLAYING Amazon data that is API-gated,
    # and that restriction is enforced in amazon_cta(), not here. eBay is
    # unchanged; Adorama tagging is a URL wrap (partnerize_wrap), not a param.
    if "amazon." in host:
        q["tag"] = AMAZON_TAG
    elif "ebay." in host:
        q["campid"] = EBAY_CAMPID
        q.setdefault("mkcid", "1")
        q.setdefault("mkrid", EBAY_RID)
    else:
        return url
    return urlunsplit(parts._replace(query=urlencode(q)))

# Source-type display grouping for the Sources section.
SOURCE_TYPE_LABELS = {
    "lab": ("\U0001F52C", "Lab & Measurement"),       # microscope
    "pro": ("\U0001F4F9", "Pro Reviews"),             # video camera
    "youtube": ("\U0001F4F9", "YouTube"),
    "blog": ("\U0001F4F0", "Blogs & Publications"),   # newspaper
    "editorial": ("\U0001F4F0", "Editorial"),
    "reddit": ("\U0001F4AC", "Reddit & Forums"),      # speech balloon
    "forum": ("\U0001F4AC", "Forums"),
    "manufacturer": ("\U0001F3ED", "Manufacturer"),   # factory
}
SOURCE_TYPE_FALLBACK = ("\U0001F517", "Other Sources")  # link


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def _reviewer_from_source_id(source_id):
    """Derive a readable reviewer name from a source_id slug.

    e.g. 'youtube-tony-chelsea-northrup-sigma-35-mm-...' -> 'Tony Chelsea Northrup'.
    Strips the leading platform token and any trailing product/year tokens by
    keeping only the name-ish prefix (up to the first product keyword).
    Best-effort: the goal is a tidy attribution, not perfect parsing.
    """
    if not source_id:
        return "source"
    parts = source_id.split("-")
    # drop leading platform/ingest token (youtube/blog/reddit/rss/feed/etc.).
    # 'rss' + 'feed' + 'podcast' were missing, so RSS-ingested source_ids like
    # 'rss-dpreview-gps-media-the-photos-that-made-...' kept the whole publisher
    # + article-title tail and title-cased into a garble line. This is only the
    # last-ditch fallback now (axis_block resolves the curated sources[] name
    # first); hardened so the fallback degrades to something tidy, not word soup.
    if parts and parts[0] in {"youtube", "blog", "reddit", "lab", "forum",
                              "editorial", "pro", "manufacturer", "yt",
                              "rss", "feed", "podcast"}:
        parts = parts[1:]
    # keep tokens until we hit something that looks like product/spec noise
    name_tokens = []
    for tok in parts:
        if tok.isdigit() or re.match(r"^\d", tok) or tok in {"mm", "f", "sigma", "sony", "canon", "nikon", "vs", "review", "lens"}:
            break
        name_tokens.append(tok)
    if not name_tokens:
        name_tokens = parts[:3]
    # Cap at a name-length worth of tokens: a person/outlet name is ~1-4 words.
    # Without this an ID with no product-noise break token (e.g. an RSS article
    # slug) spills the whole headline into the byline.
    name_tokens = name_tokens[:4]
    return " ".join(t.capitalize() for t in name_tokens) or "source"


def _source_reviewer_map(sources):
    """{source_id: reviewer} for the card's sources that carry a curated
    reviewer name. The featured-quote render prefers this over deriving a name
    from the source_id slug — the curated name ('DPReview (GPS Media)') is what
    the ingest already resolved, and the slug derivation is lossy by nature."""
    out = {}
    for s in sources or []:
        sid = s.get("source_id")
        rev = (s.get("reviewer") or "").strip()
        if sid and rev:
            out[sid] = rev
    return out


def pct(pos, total):
    """Single share, rounded independently. Retained for callers that need ONE
    number against an arbitrary denominator. NOT for rendering a pos/neu/neg
    split — use pct_triple, which is the only thing that keeps three shares
    consistent with each other."""
    return round(100 * pos / total) if total else 0


def pct_triple(pos, neu, neg):
    """Integer pos/neu/neg percentages summing to EXACTLY 100.

    Rounding each share independently sums to 99 or 101 whenever two shares
    carry fractional parts above .5 — live on 2 of 11 cards when this landed
    (sigma-35 optical performance printed 71/14/16; sony-a7c mount
    compatibility printed 50/48/3). The stat line is the sentence built to be
    lifted whole by an extractor, so shares that do not total 100 discredit
    exactly the surface that was supposed to be checkable.

    Largest-remainder (Hamilton) apportionment: floor every share, hand the
    leftover point(s) to the largest fractional parts. The index tie-break
    keeps output byte-stable for a given input, which the determinism
    invariant depends on.

    PORTED, NOT INVENTED — this is `_dist_pcts` from the aggregator's
    synthesize_classifier.py, which has rendered the paragraph's shares
    correctly since 2026-07-24. The two live in separate repos and cannot
    import each other, so equivalence is pinned by an exhaustive-grid test
    (test_build_site_pct_triple.py) in the same way select_teaser_axes is
    pinned against axis_roles. If you change one, the test fails until you
    change the other.

    Denominator is the polar total (pos+neu+neg), not sentiment.total, so a
    card whose total field disagrees with its own counts cannot bend the
    shares."""
    denom = (pos or 0) + (neu or 0) + (neg or 0)
    if denom <= 0:
        return (0, 0, 0)
    raw = [100 * (pos or 0) / denom, 100 * (neu or 0) / denom,
           100 * (neg or 0) / denom]
    floors = [int(x) for x in raw]
    order = sorted(range(3), key=lambda i: (raw[i] - floors[i], -i),
                   reverse=True)
    for i in range(100 - sum(floors)):
        floors[order[i]] += 1
    return (floors[0], floors[1], floors[2])


# Two focal lengths joined by a dash or (slug-style) a space, ending in mm. The
# lookbehind stops an aperture's digits ("f1.4 21mm") reading as a range start.
BODY_TYPES = ("Mirrorless", "DSLR", "Compact", "Film", "Medium format")

_FOCAL_RANGE = re.compile(r"(?<![\w./])\d+(?:\.\d+)?\s*(?:-|\u2013|\s)\s*\d+(?:\.\d+)?\s*mm", re.I)


def display_subtype(card):
    """The reader-facing subtype, or '' when we hold none we can stand behind.

    identity.subcategory is NOT a product type: it is the extraction-vocabulary
    facet the category resolver picked (lens/prime, body/mirrorless), and on
    the 2026-12-08 corpus it read 'prime' on all 152 typed lenses (52 of them
    zooms) and 'mirrorless' on all 111 typed bodies (DSLRs, compacts and film
    cameras among them). Printing it put a wrong claim under the product name.

      lens  -> derived from the name: a focal RANGE ("70-200mm", "18 150mm")
               is a zoom, a single focal length is a prime.
      body  -> identity.body_type, the AUTHORED type (Lee-ruled vocabulary
               2026-12-08: Mirrorless, DSLR, Compact, Film, Medium format;
               tools/apply_body_types.py); '' when a body has none.
      other -> the facet as written (tripod, drone, gimbal, action camera),
               '' for 'unknown'.
    """
    ident = card.get("identity", {}) or {}
    cat = (ident.get("category") or "").strip().lower()
    sub = (ident.get("subcategory") or "").replace("-", " ").replace("_", " ").strip()
    if cat == "lens":
        name = ident.get("display_name") or ident.get("model") or ""
        return "Zoom" if _FOCAL_RANGE.search(name) else "Prime"
    if cat == "body":
        bt = (ident.get("body_type") or "").strip()
        return bt if bt in BODY_TYPES else ""
    if sub.lower() in ("", "unknown"):
        return ""
    # "Drone · Drone", "Action cam · Action camera": a subtype that only
    # restates the category adds nothing.
    a, b = re.sub(r"[^a-z]", "", sub.lower()), re.sub(r"[^a-z]", "", cat)
    if a.startswith(b) or b.startswith(a):
        return ""
    return sub.title()


def card_name(card):
    """The product's display name — question-form headings need it in helper
    sections that only receive the card."""
    return (card.get("identity", {}) or {}).get("display_name") or ""


def specs_heading(card):
    """Question-form specs heading, degrading to the unnamed form.

    Two branches rather than string interpolation with a possibly-empty name:
    the naive version renders "What are the  specifications?" with a doubled
    space on any card lacking a display name. A heading is the most-read line
    in its section — it does not get to be almost right."""
    name = card_name(card)
    return (f"What are the {name} specifications?" if name
            else "What are the full specifications?")


def used_price_heading(card):
    """Question-form used-market heading, degrading to the unnamed form."""
    name = card_name(card)
    return (f"What does a used {name} cost?" if name
            else "What does this cost on the used market?")


def sentiment_triple(sent):
    """All three shares, or nothing. Never one alone.

    A single share is not a fact about an axis. Before 2026-07-27 the A7 IV
    card led with "524 claims, 32% positive" on video capability — an axis that
    is 62% NEGATIVE. The number was accurate and the sentence was misleading,
    because a lone positive share reads as mild approval and there is no
    denominator visible to correct it. Worse, that sentence is also the meta
    description and the schema.org description, so the ungrounded figure was
    reaching three surfaces at once.

    Pos/neu/neg together are the only grounded form. The neutral share is not
    filler either: a high neutral rate means the coverage is descriptive rather
    than evaluative, which changes how much weight the other two deserve.

    Returns "" when there is nothing to divide by — no claims means no shares,
    and inventing 0%/0%/0% would assert a measurement that was never made."""
    pos = sent.get("pos", 0) or 0
    neu = sent.get("neu", 0) or 0
    neg = sent.get("neg", 0) or 0
    total = sent.get("total") or (pos + neu + neg)
    if not total:
        return ""
    p, n, g = pct_triple(pos, neu, neg)
    return f"{p}% positive, {n}% neutral, {g}% negative"


def most_discussed_axis(card):
    """The axis carrying the most claims — the one the answer block leads on.

    Ranked by claim VOLUME, not by sentiment. What reviewers spend their words
    on is the honest headline; picking the most favourable axis instead would
    be the editorial thumb on the scale the whole synthesis-not-opinion posture
    exists to avoid."""
    best, best_total = None, 0
    for axis in (card.get("lead_axes") or []) + (card.get("detail_axes") or []):
        sent = axis.get("sentiment") or {}
        total = sent.get("total") or (
            (sent.get("pos", 0) or 0) + (sent.get("neu", 0) or 0)
            + (sent.get("neg", 0) or 0))
        if total > best_total:
            best, best_total = axis, total
    return best


def asof_phrase(card):
    """"As of June 2026" — OUR observation moment, never the sources'.

    The distinction is load-bearing. A heading like "What do reviewers say
    about the A7 IV in 2026?" implies the reviews are from 2026. They are not:
    sources[].publication_date is present on every source and EMPTY on every
    source (55/55 on the A7 IV card), so we hold no publication dates at all.
    The only date we own is ingested_at — when we fetched — and the years
    inferable from source-id slugs run 2021, 2022, 2025 and 2026. The corpus is
    five years wide, so a bare year attached to "what reviewers say" asserts a
    recency the data contradicts.

    Attaching the date to the ANALYSIS instead claims only what we can defend:
    this is the state of the evidence as we read it, on this date. Month grain,
    not day: a synthesis drawn from a multi-week corpus does not earn
    day-level precision, and the exact build date is already on the hero line
    for anyone who wants it.

    Returns "" when there is no synthesis date — no date claim at all beats a
    manufactured one."""
    date, _days = synthesis_asof(card)
    if not date:
        return ""
    try:
        parsed = datetime.strptime(date, "%b %d, %Y")
    except ValueError:
        return ""
    return f"As of {parsed.strftime('%B %Y')}"


def analysis_year(card):
    """The year OUR analysis was built, or None. Not the sources' year."""
    date, _days = synthesis_asof(card)
    try:
        return datetime.strptime(date, "%b %d, %Y").year if date else None
    except ValueError:
        return None


def answer_stat_line(card, source_count):
    """The extractable stat sentence: countable, denominated, dated.

    Literal text near the top of the page, in the plainest possible form, so an
    extractor can lift it whole and a reader can check it. Every number carries
    what it is a share OF."""
    axis = most_discussed_axis(card)
    if axis is None:
        return ""
    sent = axis.get("sentiment") or {}
    total = sent.get("total") or (
        (sent.get("pos", 0) or 0) + (sent.get("neu", 0) or 0)
        + (sent.get("neg", 0) or 0))
    triple = sentiment_triple(sent)
    if not triple:
        return ""
    name = axis.get("display_name") or axis.get("axis_id", "")
    # Two scope qualifiers, doing different jobs:
    #
    #   "among the N reviews we compiled" bounds COVERAGE. We are not
    #   exhaustive and cannot be — this is the slice we assembled, not the
    #   review landscape. "N claims across N sources" was exact and still
    #   overclaimed, because a bare denominator reads as the whole population.
    #
    #   "which we read as" attributes CLASSIFICATION. The counts are exact
    #   within the corpus, but the pos/neu/neg split is a model's reading of
    #   each claim, not a fact the reviewers stated. Owning that is what makes
    #   the number trustworthy rather than merely confident.
    #
    # Both are scope, not hedging: every figure stays concrete and extractable.
    # Softening the numbers themselves would cost the citation value AND the
    # honesty, since the counts are not the uncertain part.
    # On-axis coverage, inherited from the retired paragraph S1 (2026-07-28).
    # The stat line now OWNS the anchor claim outright, so the one datum S1
    # carried that this sentence lacked has to come with it or it is lost:
    # how many of the compiled reviews actually touched this axis. Without it
    # the compiled-review count silently doubles as the on-axis count, which
    # was wrong on all 11 live cards — by 1 to 8 sources.
    #
    # Emitted only when it is BOTH known and smaller than the corpus. Equal
    # counts would render "341 claims from 55 of them" beside "the 55 reviews
    # we compiled", which is noise; a missing count is not written as a guess.
    covered = (axis.get("convergence") or {}).get("source_count")
    on_axis = (f" from {covered} of them"
               if covered and source_count and covered < source_count else "")
    body = (f"among the {source_count} reviews we compiled, {name.lower()} "
            f"drew the most discussion: {total} claims{on_axis}, "
            f"which we read as {triple}.")
    # The date qualifier LEADS. An extractor lifting the first clause gets the
    # scope of the claim with it, rather than a bare statistic that reads as
    # timeless.
    asof = asof_phrase(card)
    return f"{asof}, {body}" if asof else f"{body[0].upper()}{body[1:]}"


META_DESC_LIMIT = 155


def meta_description(card, source_count, name, synth, limit=META_DESC_LIMIT):
    """The <meta description> / og / twitter / schema.org description.

    COMPOSED, never sliced. This was `synth[:155] + "…"`, which cut mid-word on
    all 11 live cards — every one ended "…Reviewers are most posi…". A blind
    slice also inherited whatever the paragraph happened to open with, so the
    single most-syndicated sentence on the site was decided by sentence order
    in a different repo.

    Three tiers, each a WHOLE claim:

      1. A compact form of the anchor stat, built from the same numbers as the
         stat line. Names the product (the stat line does not — it sits under
         an <h1> that already does, but a description travels alone into a
         SERP), and carries the on-axis denominator. The stat line itself
         cannot be reused verbatim: it runs 172-183 chars against a 155 slot.
      2. Whole sentences from the synthesis paragraph, packed greedily and cut
         only at a sentence boundary. Never a partial claim.
      3. The generic line, which asserts only what is always true.

    A description that overruns is truncated by the search engine, so the
    limit is enforced here where we can choose WHERE it ends."""
    axis = most_discussed_axis(card)
    if axis is not None and name:
        sent = axis.get("sentiment") or {}
        total = sent.get("total") or (
            (sent.get("pos", 0) or 0) + (sent.get("neu", 0) or 0)
            + (sent.get("neg", 0) or 0))
        triple = sentiment_triple(sent)
        label = (axis.get("display_name") or axis.get("axis_id", "")).lower()
        covered = (axis.get("convergence") or {}).get("source_count")
        scope = (f"{covered} of {source_count} reviews"
                 if covered and source_count and covered < source_count
                 else f"{source_count} reviews")
        if triple and total and label:
            candidate = (f"{name}: {total} claims on {label} across {scope} "
                         f"we compiled \u2014 {triple}.")
            if len(candidate) <= limit:
                return candidate

    # Tier 2 — whole sentences only. Split on the sentence boundary the
    # templates actually emit ('. '), which leaves intra-token periods such as
    # 'af performance.video' intact.
    if synth:
        packed = ""
        for part in synth.split(". "):
            piece = part if part.endswith(".") else part + "."
            nxt = piece if not packed else f"{packed} {piece}"
            if len(nxt) > limit:
                break
            packed = nxt
        if packed:
            return packed

    return f"{name} \u2014 reviews synthesized from {source_count} sources."


# ─── Pricing helpers (degrade gracefully on missing data) ───────────────────
def adorama_search_url(display_name):
    """Adorama on-site search for a product name — the Adorama analogue of
    ebay_search_url. Lands the buyer on Adorama results scoped to this product;
    partnerize_wrap() then makes it an affiliate link. Swap for an exact product
    URL (pricing.adorama_url) once the Partnerize feed / direct API supplies one."""
    q = urllib.parse.quote_plus(display_name.strip())
    return f"https://www.adorama.com/l/?searchinfo={q}"


def partnerize_wrap(destination_url):
    """Wrap an adorama.com destination in the Partnerize camref deep-link — the
    affiliate 'tag' for Adorama is a URL WRAP, not a query param. Idempotent: an
    already-wrapped prf.hn link returns unchanged; a NON-adorama destination is
    left untouched (never silently mis-attributed to Adorama). Empty → the
    generic homepage short link, so a CTA is never dead."""
    if not destination_url:
        return PARTNERIZE_SHORT
    try:
        host = urllib.parse.urlsplit(destination_url).netloc.lower()
    except ValueError:
        return destination_url
    if "prf.hn" in host:            # already a Partnerize link
        return destination_url
    if "adorama." not in host:      # only wrap Adorama destinations
        return destination_url
    return f"{PARTNERIZE_CLICK_BASE}/destination:{destination_url}"


def ebay_search_url(display_name, category_id=None):
    """Tagged eBay website-search CTA, scoped to `display_name`.

    For RANGE cards (e.g. Peak Design Pro = Lite/Pro/Tall) there is no single
    canonical product page, so a search that shows all variants is the honest
    target — but a bare keyword search drags in accessories (the live Browse
    probe returned a leveling base, a quick-release plate, and a backpack under
    "Peak Design Pro Tripod"). Pinning eBay's category via `_sacat` is the
    durable fix: it leans on eBay's own taxonomy instead of brittle hand-tuned
    `-plate -base` keyword exclusions that silently over-filter and rot. Camera
    Tripods & Monopods = 30093. Affiliate params stamped by ensure_affiliate_tag.
    """
    q = re.sub(r"\s+", "+", display_name.strip().lower())
    sacat = f"&_sacat={category_id}" if category_id else ""
    return (
        f"https://www.ebay.com/sch/i.html?_nkw={q}{sacat}"
        f"&mkcid=1&mkrid={EBAY_RID}&campid={EBAY_CAMPID}"
    )


# eBay leaf category ids for CTA scoping (eBay's own taxonomy, stable).
EBAY_CATEGORY = {
    "support": "30093",   # Camera Tripods & Monopods
}


def ebay_product_url(epid):
    """Direct eBay catalog (EPID) product page — lands the buyer on the catalog
    product page instead of search results. Affiliate params are stamped by
    ensure_affiliate_tag (campid/mkcid/mkrid), same as every other eBay CTA.
    EPID is eBay's durable catalog id; a single listing can vanish but the
    catalog entry persists, so this is the right rung to store in the registry.
    """
    return f"https://www.ebay.com/p/{epid}"


def amazon_product_url(asin):
    """Canonical Amazon detail-page URL for an ASIN. Affiliate params are
    stamped by ensure_affiliate_tag (tag=), same as every other CTA. ASINs are
    the one piece of Amazon data we may store indefinitely, and only for this
    purpose — linking. Never a search URL when an ASIN is known: Amazon strips
    the tag on an in-site click-through from results to a product page."""
    return f"https://www.amazon.com/dp/{asin}"


def amazon_search_url(display_name):
    """Product-scoped Amazon search — the no-ASIN fallback rung. Weaker than a
    /dp/ deep link (see amazon_product_url) but still tagged and still lawful."""
    q = urllib.parse.quote_plus(display_name.strip())
    return f"https://www.amazon.com/s?k={q}"


def amazon_cta(card):
    """Return (label, url) for the Amazon rung, or None when there is no rung.

    Returns None in exactly two cases:
      1. pricing.amazon_absent — the card is VERIFIED not sold on Amazon
         (data/asin_registry.json 'absent' list). Linking a close-match page
         for an absent product is the e930bea wrong-product trap; skip it.
      2. No display_name to scope a search with.

    The label is a CONSTANT. It carries no price, no star rating, no review
    count — see the display-doctrine block at the top of this module. Amazon
    permits the link and forbids the data until we hold Creators API
    credentials, so the honest rendering is an invitation to go look.
    """
    pricing = card.get("pricing", {}) or {}
    if pricing.get("amazon_absent"):
        return None
    name = (card.get("identity", {}) or {}).get("display_name") or ""
    asin = pricing.get("amazon_asin")
    if asin:
        url = amazon_product_url(asin)
    elif name.strip():
        url = amazon_search_url(name)
    else:
        return None
    return "See price on Amazon", ensure_affiliate_tag(url)


def new_cta(card):
    """Return (label, url) for the 'buy new' CTA → Adorama (Partnerize).

    Adorama stays the PRICED new-gear rung and this function stays Amazon-free
    by design. We are licensed to display Adorama's feed pricing; we are not
    licensed to display Amazon's without Creators API credentials. The Amazon
    rung is therefore a separate, deliberately price-free button — amazon_cta()
    — rather than a second destination inside this ladder. Do not merge them.

    Destination preference:
      pre-wrapped prf.hn affiliate_url (feed/registry) > exact Adorama product
      URL (pricing.adorama_url, populated by the Partnerize feed later) >
      a product-scoped Adorama SEARCH.
    All are Partnerize-wrapped (partnerize_wrap: a deep-link, not a query param),
    so every new-CTA click is tracked. eBay remains the USED domain (used_cta);
    Amazon ASIN data may still sit in the card but is never linked.
    """
    pricing = card.get("pricing", {})
    name = card["identity"]["display_name"]
    explicit = pricing.get("affiliate_url")
    if explicit and "prf.hn" in explicit:
        url = explicit  # already an affiliate link (feed/registry) — honour as-is
    else:
        dest = pricing.get("adorama_url") or adorama_search_url(name)
        url = partnerize_wrap(dest)
    price = pricing.get("current_new_usd") or pricing.get("msrp_usd") or 0
    label = f"${int(price)} new" if price and price > 0 else "Check price at Adorama"
    return label, url


def new_offer(card):
    """schema.org Offer for the priced 'buy new' rung, or None.

    Emitted ONLY for a feed-sourced Adorama price (pricing.current_new_source ==
    'adorama_feed'): the nightly writeback keeps such a price only while the
    card's pinned product is New and in stock in the same-day feed, and
    withdraws it otherwise (price_writeback EVIDENCE RULE) — which is what
    makes `InStock` an honest claim. Never MSRP (a list price is not an offer),
    never a hand-set price, never Amazon (no licence to display its pricing).

    Price and url come from new_cta(), the visible button, so the markup can
    never disagree with what the page shows — a mismatch is what Google
    penalises. Price is the same whole-dollar number the label renders."""
    pricing = card.get("pricing", {}) or {}
    price = pricing.get("current_new_usd")
    if pricing.get("current_new_source") != "adorama_feed" or not price or price <= 0:
        return None
    _, url = new_cta(card)
    return {
        "@type": "Offer",
        "price": f"{int(price)}.00",
        "priceCurrency": "USD",
        "itemCondition": "https://schema.org/NewCondition",
        "availability": "https://schema.org/InStock",
        "url": url,
        "seller": {"@type": "Organization", "name": "Adorama"},
    }


def used_cta(card):
    """Return (label, url) for the 'used' CTA, honest about missing price."""
    pricing = card.get("pricing", {})
    used = pricing.get("used_market", {}) or {}
    name = card["identity"]["display_name"]
    ebay_cat = EBAY_CATEGORY.get(card.get("category"))
    url = ensure_affiliate_tag(
        used.get("affiliate_url") or used.get("search_url") or ebay_search_url(name, ebay_cat)
    )
    # Prefer a representative band midpoint if present; else just label "used".
    bands = used.get("bands", {}) or {}
    band_prices = [v for v in bands.values() if isinstance(v, (int, float)) and v > 0]
    if band_prices:
        label = f"from ${int(min(band_prices))} used"
    else:
        label = "See used"
    return label, url


# ─── HTML fragment builders ─────────────────────────────────────────────────
def confidence_badge(level):
    level = (level or "unknown").lower()
    cls = {
        "high": "conf-high",
        "medium": "conf-med",
        "med": "conf-med",
        "low": "conf-low",
    }.get(level, "conf-unknown")
    return f'<span class="conf-badge {cls}">{esc(level)} confidence</span>'


def axis_block(axis, source_map=None):
    """One axis: label + confidence + sentiment bar + counts + top quote."""
    name = axis.get("display_name") or axis.get("axis_id", "")
    sent = axis.get("sentiment", {}) or {}
    pos, neu, neg = sent.get("pos", 0), sent.get("neu", 0), sent.get("neg", 0)
    total = sent.get("total", pos + neu + neg)
    # Bar geometry comes from the SAME apportionment the sentence text uses.
    # Independently rounded widths let the bar contradict the words beside it:
    # sigma-35 rendered pos:71% + neg:16%, leaving a 13% neutral gap under a
    # sentence that said 14% neutral. Neutral is the implicit remainder here,
    # so the three widths total 100 by construction and the bar cannot overflow.
    p, _n_neu, n = pct_triple(pos, neu, neg)

    # Card-face blurb: the pipeline stamps a gated `face_quote` per axis
    # (unambiguous-subset doctrine, 2026-06-10) with a display-ready
    # excerpt and a joined review URL. The renderer shows it or shows
    # NOTHING — it never scans raw evidence refs for display text, so an
    # axis without a gate-passing quote suppresses its blurb and the
    # sentiment bar carries the axis alone. When a URL is present the
    # whole blurb is the link (like what you hear -> click through).
    quote_html = ""
    fq = axis.get("face_quote") or {}
    q = str(fq.get("quote_excerpt") or "").strip()
    if q:
        sid = fq.get("source_id", "")
        # Prefer the inline reviewer, then the card's curated sources[] name,
        # then the lossy slug derivation as a last resort. Before this, a
        # face_quote without an inline reviewer skipped straight to the slug
        # and rendered publisher+headline soup ('Rss Dpreview Gps Media The
        # Photos That Made ...') on 10/12 live cards.
        reviewer = (fq.get("reviewer")
                    or (source_map or {}).get(sid)
                    or _reviewer_from_source_id(sid))
        url = fq.get("url", "")
        cite = f'<span class="quote-cite">\u2014 {esc(reviewer)}</span>'
        if url:
            quote_html = (
                f'<blockquote class="axis-quote axis-quote-linked">'
                f'<a class="quote-link" href="{esc(url)}" target="_blank" '
                f'rel="nofollow noopener">\u201c{esc(q)}\u201d {cite}</a>'
                f'</blockquote>'
            )
        else:
            quote_html = (
                f'<blockquote class="axis-quote">\u201c{esc(q)}\u201d {cite}</blockquote>'
            )

    return f"""
        <div class="detail-axis">
          <div class="detail-axis-head">
            <span class="detail-axis-name">{esc(name)}</span>
          </div>
          <div class="axis-row">
            <div class="axis-bar">
              <div class="bar-pos" style="width:{p}%"></div>
              <div class="bar-neg" style="width:{n}%"></div>
            </div>
            <span class="axis-counts">{pos} pos · {neu} neu · {neg} neg</span>
          </div>
          {quote_html}
        </div>"""


def sources_section(sources):
    """Group sources by type, each a clickable link to the original."""
    groups = {}
    for s in sources:
        st = (s.get("source_type") or s.get("platform") or "other").lower()
        groups.setdefault(st, []).append(s)

    blocks = []
    for st, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        icon, label = SOURCE_TYPE_LABELS.get(st, SOURCE_TYPE_FALLBACK)
        links = []
        for s in items:
            title = s.get("title") or s.get("reviewer") or s.get("source_id", "source")
            reviewer = s.get("reviewer", "")
            url = s.get("url", "")
            byline = f' <span class="src-by">{esc(reviewer)}</span>' if reviewer else ""
            if url:
                links.append(
                    f'<li><a href="{esc(url)}" target="_blank" rel="nofollow noopener">{esc(title)}</a>{byline}</li>'
                )
            else:
                links.append(f"<li>{esc(title)}{byline}</li>")
        blocks.append(
            f'<div class="src-group"><h3 class="src-group-head">{icon} {esc(label)} '
            f'<span class="src-count">({len(items)})</span></h3>'
            f'<ul class="src-list">{"".join(links)}</ul></div>'
        )
    return f'<div class="src-grid">{"".join(blocks)}</div>'


def price_history_section(card):
    used = (card.get("pricing", {}) or {}).get("used_market", {}) or {}
    bands = used.get("bands", {}) or {}
    if not bands:
        return ""
    cells = []
    for band, price in bands.items():
        val = f"${int(price)}" if isinstance(price, (int, float)) and price > 0 else "\u2014"
        cells.append(f'<div class="band"><span class="band-label">{esc(band)}</span><span class="band-price">{val}</span></div>')
    sold = used.get("sold_last_90d", 0)
    sold_line = f'<p class="band-note">{sold} sold in the last 90 days on {esc(used.get("source","eBay"))}.</p>' if sold else ""
    asof = fmt_date_human(used.get("price_updated_at") or "")
    asof_line = f'<p class="band-note">Prices as of {esc(asof)} — lowest active listing per condition.</p>' if asof else ""
    return f"""
      <section class="card-section">
        <h2 class="card-section-head">{esc(used_price_heading(card))}</h2>
        <div class="band-grid">{"".join(cells)}</div>
        {sold_line}
        {asof_line}
      </section>"""


def on_sale_badge(card):
    """Render the on-sale price-drop badge when a card carries an approved one.

    The DISPLAY half of the feed price-drop program (spec:
    maddi-feed-price-drop-signals W3). `on_sale` is an OVERLAY field set by
    apply_on_sale_registry (keyed by card_id) — a human PROMOTES a nightly
    feed_card_refresh proposal into data/on_sale_badges.json, never auto-applied.
    Absent -> '' (a card that is not on sale shows nothing, never "$0 off").
    Renders only a genuine drop (now < was, both positive) so a stale/bad overlay
    entry degrades to no badge rather than a nonsense "was $900, now $1200"."""
    deal = card.get("on_sale")
    if not isinstance(deal, dict):
        return ""
    was, now = deal.get("was"), deal.get("now")
    if not (isinstance(was, (int, float)) and isinstance(now, (int, float))):
        return ""
    if was <= 0 or not (now < was):
        return ""
    pct = deal.get("drop_pct")
    if not isinstance(pct, (int, float)):
        pct = (was - now) / was
    pct_label = f"{round(pct * 100)}%"
    return (
        f'<p class="on-sale-badge" role="status">'
        f'<span class="on-sale-flag">On sale</span> '
        f'<span class="on-sale-was">${int(was)}</span> '
        f'→ <span class="on-sale-now">${int(now)}</span> '
        f'<span class="on-sale-drop">↓{esc(pct_label)}</span>'
        f'</p>'
    )



def deal_badge(card):
    """A live Adorama coupon deal for this product (tools/deals.py; set by
    apply_deals_overlay from browser/deals/live.json, which the nightly deals
    step rewrites only when the live set changes, and a change triggers this
    rebuild — so the badge comes down with the deal). Absent -> ''."""
    deal = card.get("deal")
    if not isinstance(deal, dict):
        return ""
    try:
        now, was = float(deal["deal_price"]), float(deal["orig_price"])
        code = str(deal["coupon_code"])
    except (KeyError, TypeError, ValueError):
        return ""
    if not (0 < now < was) or not code:
        return ""
    return (
        f'<p class="on-sale-badge deal-badge" role="status">'
        f'<span class="on-sale-flag">Coupon</span> '
        f'<span class="on-sale-now">${now:,.0f}</span> with code '
        f'<span class="deal-badge-code">{esc(code)}</span> at Adorama '
        f'<span class="on-sale-was">${was:,.0f}</span> '
        f'<a href="/deals/">details</a>'
        f'</p>'
    )

# ─── Specs (product-forward; honest about absence) ──────────────────────────
# Specs are a facts-pipeline output (fact-pipeline §3). On an external card they
# live under `facts.specs` as a {slug: FactValue} map — FactValue is the dict
# {value, low, high, anchor, anchor_source, unit}. Numeric facts carry an honest
# spread (§3.3): the anchor (manufacturer value) is shown first, and a genuine
# [low, high] range is appended when third-party sources widen it. Categorical
# facts use `value`. When absent or empty the section is omitted entirely (same
# discipline as pricing/issue_clusters), never rendered as an empty box.

# Slugs that carry a canonical casing the naive title-case would mangle.
_SPEC_LABEL_OVERRIDES = {
    "iso": "ISO", "gtin": "GTIN", "mpn": "MPN", "af": "AF", "ois": "OIS",
    "ibis": "IBIS", "nd": "ND", "led": "LED", "usb": "USB", "hdmi": "HDMI",
    "fps": "FPS", "mp": "MP", "ev": "EV", "id": "ID",
    "evf": "EVF", "lcd": "LCD", "io": "I/O", "gps": "GPS", "nfc": "NFC",
    "cipa": "CIPA", "4k": "4K", "8k": "8K",
}

# A slot slug ends in its unit ("focal_length_mm", "lcd_resolution_dots"), but
# the value already carries it ("70-200 mm"), so the label read "Focal Length
# Mm". A trailing unit word is dropped from the LABEL only (2026-12-08).
_SPEC_LABEL_UNIT_SUFFIX = {"mm", "g", "kg", "ms", "mp", "dots", "s", "sec",
                           "w", "v", "mah", "wh", "fps", "in", "cm", "pct",
                           "deg", "min", "km", "m"}


def _spec_label(slug):
    """Humanize a spec slug (e.g. 'sensor_resolution' -> 'Sensor Resolution',
    'iso' -> 'ISO'). Known acronyms keep their canonical casing."""
    words = str(slug).replace("_", " ").replace("-", " ").split()
    if len(words) > 1 and words[-1].lower() in _SPEC_LABEL_UNIT_SUFFIX:
        words = words[:-1]
    return " ".join(_SPEC_LABEL_OVERRIDES.get(w.lower(), w.capitalize())
                    for w in words) or str(slug)


def _fmt_fact_num(n):
    """Render a numeric fact without false precision: drop a trailing '.0'
    (665.0 -> '665') but keep genuine decimals (66.5 -> '66.5')."""
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return esc(n)
    if isinstance(n, float) and n.is_integer():
        return str(int(n))
    return str(n)


def _fact_display(fv):
    """One FactValue -> display string, or '' if it carries nothing renderable.
    Accepts a plain scalar too (legacy flat {label: value} cards)."""
    if fv is None:
        return ""
    if not isinstance(fv, dict):
        # Legacy flat value — already a display-ready scalar.
        return "" if fv in ("", []) else esc(fv)
    unit = str(fv.get("unit") or "").strip()
    suffix = f" {esc(unit)}" if unit else ""
    anchor, low, high = fv.get("anchor"), fv.get("low"), fv.get("high")
    is_num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    if is_num(anchor) or is_num(low) or is_num(high):
        primary = anchor if is_num(anchor) else low
        out = f"{_fmt_fact_num(primary)}{suffix}"
        # Only surface the spread when sources genuinely disagree.
        if is_num(low) and is_num(high) and low != high:
            out += f" ({_fmt_fact_num(low)}–{_fmt_fact_num(high)})"
        return out
    value = fv.get("value")
    if value in (None, "", []):
        return ""
    return f"{esc(value)}{suffix}"


def _specs_provenance_line(facts):
    """Subtle 'specs: manufacturer · wikidata' subtitle (§3.2/§8) — the distinct
    sources backing the block, in first-seen order. '' when none recorded."""
    prov = facts.get("provenance") if isinstance(facts, dict) else None
    if not isinstance(prov, dict):
        return ""
    seen = []
    for key, entry in prov.items():
        # This is the "specs:" line — reflect ONLY spec sources. The provenance
        # map also carries identity.* entries (image/gtin/mpn fold, § wire);
        # those must not masquerade as a spec source here.
        if not str(key).startswith("specs."):
            continue
        src = (entry or {}).get("source") if isinstance(entry, dict) else None
        if src and src not in seen:
            seen.append(src)
    if not seen:
        return ""
    return (f'<p class="spec-provenance">specs: '
            f'{esc(" · ".join(seen))}</p>')


def specs_section(card):
    facts = card.get("facts") if isinstance(card.get("facts"), dict) else {}
    # Prefer the external envelope location; fall back to a top-level `specs`
    # for legacy/internal cards that never went through facts_from_card.
    specs = facts.get("specs") or card.get("specs") or {}
    rows = []
    if isinstance(specs, dict):
        items = specs.get("items", specs) if "items" in specs else specs
        if isinstance(items, dict):
            for slug, fv in items.items():
                disp = _fact_display(fv)
                if disp:
                    rows.append((_spec_label(slug), disp))
        elif isinstance(items, list):
            for d in items:
                disp = _fact_display(d.get("value"))
                if disp:
                    rows.append((d.get("label", ""), disp))
    elif isinstance(specs, list):
        for d in specs:
            disp = _fact_display(d.get("value"))
            if disp:
                rows.append((d.get("label", ""), disp))
    if not rows:
        return ""
    cells = "".join(
        f'<div class="spec-row"><span class="spec-label">{esc(label)}</span>'
        f'<span class="spec-value">{value}</span></div>'
        for label, value in rows
    )
    prov_html = _specs_provenance_line(facts)
    return f"""
      <section class="card-section">
        <h2 class="card-section-head">{esc(specs_heading(card))}</h2>
        <div class="spec-grid">{cells}</div>{prov_html}
      </section>"""


def _has_sentiment(axis):
    """True if an axis carries any rated sentiment. Axes with total==0 are
    empty (no reviewer touched them) and are suppressed from the page entirely
    rather than rendered as a 0/0/0 bar."""
    return ((axis.get("sentiment", {}) or {}).get("total", 0) or 0) > 0


# Meta-axes suppressed from the card page entirely (ratified 2026-06-05).
# generation_context is extractor discourse-context, not a product quality —
# rendering it as a sentiment bar misleads. Distinct from TEASER_META_AXES:
# price stays visible on the page, it is only barred from teaser high/low roles.
CARD_HIDDEN_META_AXES = {"generation_context"}


def _card_visible(axis):
    return (_has_sentiment(axis)
            and (axis.get("axis_id") or "") not in CARD_HIDDEN_META_AXES)


# ─── C6: review-authority JSON-LD (use-case-guides Phase-0) ───────────────────
# Doctrine (Lee's ruling 2026-08-17, resolving the old "Offers only" guardrail):
# we make the review coverage MACHINE-VISIBLE without ever emitting a rating
# number. A number is a verdict; the witness-stance forbids AskMaddi crowning a
# product. So we emit two honest, rating-free signals:
#   1. attributed schema.org Review items  — "these named sources reviewed this"
#   2. positiveNotes / negativeNotes lists — pros/cons stated as sourced COUNTS
#      ("62 positive vs 39 critical mentions (12 sources)"), never a score.
# Counts are facts (same discipline as the on-page "N claims across N sources");
# a star value would be an invented judgment. No ratingValue / AggregateRating
# is emitted anywhere by design.

# A pro/con is only asserted with enough evidence to be a fact, not noise.
_PROSCON_MIN_TOTAL = 4      # min claim mentions on the axis to speak at all
_PROSCON_MAX_ITEMS = 6      # cap each list so the JSON-LD stays tidy


def _axis_source_count(axis):
    """Distinct sources that touched an axis (coverage, not claim volume)."""
    srcs = (axis.get("sentiment", {}) or {}).get("sources", []) or []
    return len({s.get("source_id") for s in srcs if s.get("source_id")})


# High-precision sponsor-read markers. The upstream face_quote gate occasionally
# lets a YouTube sponsor read ("Storyblocks has you covered…") pass as a product
# claim; on-page it is a soft blurb, but as a schema.org Review it asserts "this
# creator reviewed this product on this aspect" to answer engines — a stronger,
# embarrassing claim. This is a Phase-0 BACKSTOP for the structured-data path
# only; the real fix is the face_quote gate in phantom-ops card build (flagged
# 2026-08-17). Kept deliberately narrow (named sponsors + explicit sponsorship
# phrasing) so it never drops a genuine review quote.
_SPONSOR_READ_MARKERS = (
    "storyblocks", "squarespace", "skillshare", "nordvpn", "expressvpn",
    "surfshark", "use code", "promo code", "discount code",
    "link in the description", "this video is sponsored", "today's sponsor",
    "sponsor of this", "thanks to our sponsor",
)


def _is_sponsor_read(text):
    t = (text or "").lower()
    return any(m in t for m in _SPONSOR_READ_MARKERS)


def schema_reviews(card, source_map):
    """Attributed schema.org Review items from the gated per-axis face_quotes.

    author = the real source (never AskMaddi — we witness, we don't review),
    reviewBody = the display-gated excerpt, reviewAspect = the axis. NO
    reviewRating: the source said it, we quote it; we do not score it.
    Sponsor reads are dropped from this structured surface (see markers)."""
    out = []
    for axis in (card.get("lead_axes", []) or []) + (card.get("detail_axes", []) or []):
        if not _card_visible(axis):
            continue
        fq = axis.get("face_quote") or {}
        quote = str(fq.get("quote_excerpt") or "").strip()
        if not quote or _is_sponsor_read(quote):
            continue
        sid = fq.get("source_id", "")
        reviewer = (fq.get("reviewer")
                    or source_map.get(sid)
                    or _reviewer_from_source_id(sid))
        review = {
            "@type": "Review",
            "author": {"@type": "Organization", "name": reviewer},
            "reviewBody": quote,
            "reviewAspect": axis.get("display_name") or axis.get("axis_id") or "",
        }
        if fq.get("url"):
            review["url"] = fq["url"]
        out.append(review)
    return out


def _proscon_note(axis):
    """One pros/cons line for an axis, stated as sourced counts, or None.

    Returns (net, text): net>0 -> a strength, net<0 -> a weakness. The text is
    the literal sentiment split + source coverage — a fact, not a rating."""
    sent = axis.get("sentiment", {}) or {}
    pos, neg = sent.get("pos", 0) or 0, sent.get("neg", 0) or 0
    total = sent.get("total", 0) or 0
    net = pos - neg
    if total < _PROSCON_MIN_TOTAL or net == 0:
        return None
    name = axis.get("display_name") or axis.get("axis_id") or "aspect"
    n_src = _axis_source_count(axis)
    src_clause = f" ({n_src} source{'s' if n_src != 1 else ''})" if n_src else ""
    text = f"{name} — {pos} positive vs {neg} critical mentions{src_clause}"
    return net, text


def _notes_itemlist(pairs):
    """schema.org ItemList of pros/cons note strings (highest-signal first)."""
    return {
        "@type": "ItemList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": text}
            for i, (_, text) in enumerate(pairs)
        ],
    }


def schema_pros_cons(card):
    """(positiveNotes, negativeNotes) ItemLists from the sentiment split, or
    (None, None) when there is nothing evidenced to say. Pros = net-positive
    axes, cons = net-negative, each capped and ordered by evidence strength."""
    pros, cons = [], []
    for axis in (card.get("lead_axes", []) or []) + (card.get("detail_axes", []) or []):
        if not _card_visible(axis):
            continue
        note = _proscon_note(axis)
        if not note:
            continue
        (pros if note[0] > 0 else cons).append(note)
    pros.sort(key=lambda p: p[0], reverse=True)          # strongest strengths
    cons.sort(key=lambda p: p[0])                         # strongest weaknesses
    pros, cons = pros[:_PROSCON_MAX_ITEMS], cons[:_PROSCON_MAX_ITEMS]
    return (_notes_itemlist(pros) if pros else None,
            _notes_itemlist(cons) if cons else None)


# ─── Page assembly ──────────────────────────────────────────────────────────
# ─── schema.org Product/Offer JSON-LD ────────────────────────────────────────
# Honesty discipline carries through markup: we only assert prices we display.
# Used bands (eBay active asks, precision-gated upstream) -> AggregateOffer
# with UsedCondition. No bands -> Product without offers (Sigma-style gating).
# Ratings: still NO ratingValue/AggregateRating — a star value is a verdict and
# our pos/neg split is not a star scale. But per C6 (Lee 2026-08-17) we DO make
# the review coverage machine-visible without a number: attributed Review items
# + pros/cons as sourced counts (see schema_reviews / schema_pros_cons).
def schema_org_jsonld(card, canonical_url, img_url, description):
    ident = card["identity"]
    obj = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": ident["display_name"],
        "url": canonical_url,
    }
    if ident.get("brand"):
        obj["brand"] = {"@type": "Brand", "name": ident["brand"]}
    # Other names readers search for (apply_spine_aliases). Brand-prefixed so
    # each stands alone as a product name.
    aliases = card.get("_page_aliases") or []
    if aliases:
        b = ident.get("brand", "")
        obj["alternateName"] = [f"{b} {a}".strip() for a in aliases]
    if card.get("_page_mpn"):
        obj["mpn"] = card["_page_mpn"]
    if img_url:
        obj["image"] = abs_url(img_url)
    if description:
        obj["description"] = description

    # Freshness for recency-weighting answer engines (maddi-distribution §4.8:
    # "the freshness machinery is a GEO weapon iff surfaced"). datePublished is
    # the first-build date; dateModified rides the change-gated nightly rebuild.
    # Both are date-grain and honest — see schema_modified_date. Widely read on
    # Product by consumers even though the property's schema.org home is
    # CreativeWork; schema.org domains are advisory, not enforced.
    published = schema_published_date(card)
    modified = schema_modified_date(card)
    if published:
        obj["datePublished"] = published
    if modified:
        obj["dateModified"] = modified

    # C6 review-authority signal (rating-free — see the doctrine note above).
    reviews = schema_reviews(card, _source_reviewer_map(card.get("sources", []) or []))
    if reviews:
        obj["review"] = reviews
    pos_notes, neg_notes = schema_pros_cons(card)
    if pos_notes:
        obj["positiveNotes"] = pos_notes
    if neg_notes:
        obj["negativeNotes"] = neg_notes

    used = (card.get("pricing", {}) or {}).get("used_market", {}) or {}
    bands = used.get("bands", {}) or {}
    prices = [v for v in bands.values() if isinstance(v, (int, float)) and v > 0]
    if prices:
        _, used_url = used_cta(card)
        offer = {
            "@type": "AggregateOffer",
            "priceCurrency": "USD",
            "lowPrice": f"{min(prices):.2f}",
            "highPrice": f"{max(prices):.2f}",
            "itemCondition": "https://schema.org/UsedCondition",
            "availability": "https://schema.org/InStock",
            "url": used_url,
        }
        sample = used.get("sample_size")
        if isinstance(sample, int) and sample > 0:
            offer["offerCount"] = sample
        obj["offers"] = offer

    # Priced New rung (Adorama feed) — see new_offer(). One offer stays a plain
    # object (unchanged shape for used-only cards); new + used becomes a list.
    new = new_offer(card)
    if new:
        obj["offers"] = [new, obj["offers"]] if "offers" in obj else new

    # Rich-result eligibility tripwire (GSC: "Either offers, review, or
    # aggregateRating should be specified"). We never emit aggregateRating —
    # a star is a verdict (doctrine above) — so a Product is eligible only via
    # `review` or `offers`. Zero live cards are bare today; warn loud if one
    # ever ships, so it surfaces in the build log rather than silently accruing
    # Search Console warnings on a page that can't rich-render anyway.
    if "review" not in obj and "offers" not in obj:
        print(f"  ! {obj.get('name', '?')}: Product JSON-LD has neither review "
              "nor offers — not rich-result eligible.", file=sys.stderr)

    # `</` escaped so card text can never close the script element.
    return json.dumps(obj, indent=2).replace("</", "<\\/")


# ─── schema.org BreadcrumbList JSON-LD ────────────────────────────────────────
# A second, orthogonal structured-data item: the Home -> product trail. Both
# nodes are REAL served pages (no invented category page — that would be the
# same result-picking dishonesty the ratings markup refuses), so the trail is
# honest. Answer engines and SERP breadcrumbs read it for page context; it costs
# nothing and asserts nothing we don't display. Emitted in its own <script>, so
# the Product item and its tests are untouched.
def breadcrumb_jsonld(card, canonical_url):
    ident = card["identity"]
    obj = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home",
             "item": abs_url("/")},
            {"@type": "ListItem", "position": 2, "name": ident["display_name"],
             "item": canonical_url},
        ],
    }
    return json.dumps(obj, indent=2).replace("</", "<\\/")



# ─── schema.org WebPage JSON-LD: the METHOD, said in markup ──────────────────
# The rating ruling (Aug 17 / Sep 2: no ratingValue / AggregateRating — a star
# is a verdict) leaves search engines without the usual "this is a review page"
# signal. This item states what the page IS instead (Lee, 2026-12-14: "is there
# a way to get across our method?"): a synthesis whose basis is the linked
# source reviews (isBasedOn), published under stated principles
# (publisher.publishingPrinciples -> /method/). It asserts nothing the page
# does not show. Its own <script>, so the Product item and its tests are
# untouched.
METHOD_URL = "/method/"
METHOD_SUMMARY = (
    "A synthesis of independent reviews, not a review: each reviewer's claims "
    "are classified positive, neutral or negative per aspect and counted, with "
    "every claim linked to its source. No star rating or verdict."
)


def webpage_jsonld(card, canonical_url):
    ident = card["identity"]
    urls = []
    for s in card.get("sources", []) or []:
        u = (s or {}).get("url")
        if isinstance(u, str) and u.startswith("http") and u not in urls:
            urls.append(u)
    obj = {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "name": f"{ident['display_name']} — review synthesis",
        "url": canonical_url,
        # Thing, not Product: Google reads every Product node as a product snippet
        # and demands offers/review on it (GSC, 2027-01-02). The page's one Product
        # is schema_org_jsonld's.
        "about": {"@type": "Thing", "name": ident["display_name"], "url": canonical_url},
        "description": METHOD_SUMMARY,
        "publisher": {
            "@type": "Organization",
            "name": "AskMaddi",
            "url": abs_url("/"),
            "publishingPrinciples": abs_url(METHOD_URL),
        },
    }
    if urls:
        obj["isBasedOn"] = urls[:40]
    return json.dumps(obj, indent=2).replace("</", "<\\/")

def render_page(card, image_url=None, surface_map=None):
    ident = card["identity"]
    name = ident["display_name"]
    brand = ident.get("brand", "")
    subcat = display_subtype(card)
    cat = (ident.get("category") or "").replace("_", " ").title()
    if cat == "Body" and subcat:
        cat = "Camera"          # "Compact Camera", not "Compact Body"
    year = ident.get("year_introduced") or ""
    descriptor = " · ".join([x for x in [brand, f"{subcat} {cat}".strip(), str(year)] if x])
    # "Also known as" — one readable spelling per other name, none the title
    # already shows (apply_spine_aliases; absent on single-card builds).
    _aka = visible_aliases(name, card.get("_page_aliases") or [], brand)
    aka_html = (f'\n          <p class="hero-aka">Also known as: {esc(" · ".join(_aka))}</p>'
                if _aka else "")
    # Topical internal link to the card's brand hub (browse-by-brand IA).
    _bslug = brand_slug(brand)
    brand_footer_link = (
        f'<span>·</span>\n      <a href="/brands/{esc(_bslug)}/">More {esc(brand)} →</a>'
        if _bslug else "")

    # Phase B — inbound links from the card into the guides it's ranked in and
    # its own derived surfaces (divergence / spec-Q&A / use-case-fit). This is
    # the card-as-hub that carries crawl authority out to the long-tail pages.
    # Populated only on whole-corpus builds via surface_map; a single --card
    # publish renders "" until the next nightly rebuild. Voice: "Featured in",
    # never a verdict.
    _cid = card["card_id"]
    _sm = (surface_map or {}).get(_cid) or {}
    _feat = [f'<a href="/gear-for/{esc(g.get("id"))}/">{esc(g.get("display_name") or g.get("id"))}</a>'
             for g in _sm.get("guides", []) if g.get("id")]
    _more = []
    if _sm.get("divergence"):
        _more.append(f'<a href="/where-they-split/{esc(_cid)}/">Where reviewers split</a>')
    if _sm.get("specs"):
        _more.append(f'<a href="/specs/{esc(_cid)}/">Specs, answered</a>')
    if _sm.get("fit"):
        _more.append(f'<a href="/fit/{esc(_cid)}/">Use-case fit</a>')
    # Per-axis "reviewer takes" pages — one link each, the card carrying crawl
    # authority out to its long-tail aspect pages.
    _aspect_links = [
        f'<a href="/aspect/{esc(_cid)}/{esc(a)}/">{esc(a.replace("_", " "))}</a>'
        for a in (_sm.get("aspects") or [])]
    surface_footer_html = (
        (f'<div class="card-featured-in">Featured in: {" · ".join(_feat)}</div>' if _feat else "")
        + (f'<div class="card-more-surfaces">More on the {esc(name)}: {" · ".join(_more)}</div>'
           if _more else "")
        + (f'<div class="card-aspect-takes">Reviewer takes: {" · ".join(_aspect_links)}</div>'
           if _aspect_links else ""))

    fresh = card.get("freshness", {}) or {}
    source_count = fresh.get("source_count", len(card.get("sources", [])))

    conf = (card.get("confidence", {}) or {}).get("overall", "unknown")

    # Two clocks, deliberately labelled apart (see synthesis_asof). The hero
    # meta carries the SYNTHESIS date; price recency is rendered separately by
    # asof_html. "Last updated" was ambiguous — a reader takes it for the whole
    # page, so a nightly price tick would appear to vouch for month-old
    # synthesis. Naming the clock is both honest and the stronger claim.
    # Parallel phrasing with the price line ("Used price as of …") is doing
    # real work here: two clauses of identical shape and different nouns read
    # as two distinct facts, where one generic stamp read as a claim about the
    # whole page.
    synth_date, synth_days = synthesis_asof(card)
    if synth_date and synth_days is not None:
        if synth_days == 0:
            synth_meta = f"· Analysis as of {esc(synth_date)} (today)"
        elif synth_days == 1:
            synth_meta = f"· Analysis as of {esc(synth_date)} (1 day ago)"
        else:
            synth_meta = f"· Analysis as of {esc(synth_date)} ({synth_days} days ago)"
    elif synth_date:
        synth_meta = f"· Analysis as of {esc(synth_date)}"
    else:
        synth_meta = ""

    new_label, new_url = new_cta(card)
    used_label, used_url = used_cta(card)
    amazon_rung = amazon_cta(card)

    synth = (card.get("synthesis", {}) or {}).get("consensus_paragraph", "")

    # Phase 1 (maddi-distribution): year interpolated at RENDER, never stored,
    # so the heading rolls over at the year boundary with no rebuild. Kept out
    # of the <h1>: that stays the bare product name, which is the branded-search
    # anchor and the schema.org `name` — a churning heading buys nothing the
    # title tag isn't already getting.
    # Year in the title carries the citation gain, but it must describe OUR
    # analysis rather than the sources: publication_date is empty across every
    # source we hold, and slug-inferable years span 2021-2026. "review in 2026"
    # would claim a recency the corpus contradicts.
    _analysis_year = analysis_year(card)
    title_asof = f", analyzed {_analysis_year}" if _analysis_year else ""
    stat_line = answer_stat_line(card, source_count)

    # Empty axes (sentiment.total == 0) are suppressed entirely — no reviewer
    # touched them, so rendering a 0/0/0 bar is noise, not information.
    # Meta-axes in CARD_HIDDEN_META_AXES are likewise suppressed from the page.
    lead = [a for a in (card.get("lead_axes", []) or []) if _card_visible(a)]
    detail = [a for a in (card.get("detail_axes", []) or []) if _card_visible(a)]

    source_map = _source_reviewer_map(card.get("sources", []) or [])
    lead_html = "\n".join(axis_block(a, source_map) for a in lead)
    detail_html = "\n".join(axis_block(a, source_map) for a in detail)

    # Issue clusters — omit entirely if empty (don't render an empty box).
    clusters = (card.get("synthesis", {}) or {}).get("issue_clusters", []) or []
    clusters_html = ""
    if clusters:
        items = "".join(
            f'<li class="issue"><span class="issue-warn">\u26a0</span> {esc(c.get("label", c.get("aspect","")))} '
            f'<span class="issue-cites">({c.get("citations", c.get("count",0))} citations)</span></li>'
            for c in clusters
        )
        clusters_html = f"""
      <section class="card-section">
        <h2 class="card-section-head">What problems do reviewers report?</h2>
        <ul class="issue-list">{items}</ul>
      </section>"""

    sources_html = sources_section(card.get("sources", []) or [])
    price_html = price_history_section(card)
    on_sale_html = on_sale_badge(card) + deal_badge(card)
    specs_html = specs_section(card)

    # Key Axes header only renders if at least one non-empty lead axis survives.
    lead_section = (
        f'''<section class="card-section">
        <h2 class="card-section-head">What do reviewers praise and criticize?</h2>
        <div class="axes-stack">{lead_html}</div>
      </section>''' if lead else ''
    )

    # Product image — use card identity image if present, else a placeholder block.
    # Product image precedence: card's own fields first (Phase 3 will populate
    # identity.image_hero), then an explicitly supplied URL (e.g. the
    # manufacturer shot already in cards-manifest.json), then placeholder.
    img_url = (ident.get("image_hero") or ident.get("image_thumb")
               or card.get("image_thumb") or image_url)
    img_html = (
        f'<img class="hero-product-img" src="{esc(img_url)}" alt="{esc(name)}" loading="eager">'
        if img_url else '<div class="hero-product-img placeholder">No image yet</div>'
    )

    meta_desc = meta_description(card, source_count, name, synth)

    canonical = f"{BASE_URL}/cards/{card['card_id']}/"
    asof_human = fmt_date_human(used_price_asof(card))
    _used_bands = ((card.get("pricing", {}) or {}).get("used_market", {}) or {}).get("bands", {}) or {}
    has_used_band = any(isinstance(v, (int, float)) and v > 0 for v in _used_bands.values())
    asof_html = (
        f'<p class="price-asof">Used price as of {esc(asof_human)} · active listings</p>'
        if (asof_human and has_used_band) else ""
    )
    jsonld = schema_org_jsonld(card, canonical, img_url, meta_desc)
    breadcrumb_ld = breadcrumb_jsonld(card, canonical)
    webpage_ld = webpage_jsonld(card, canonical)
    twitter_card = "summary_large_image" if img_url else "summary"

    # Share block (maddi-distribution: humans post, machines only draft). The
    # card already carries ready-to-paste export.reddit / export.discord (built
    # upstream in phantom-ops card_export.build_export_artifacts). Render them
    # into a JSON payload the /js/share.js clipboard handler reads — never an
    # auto-post, just a copy the person pastes where the question came up. Only
    # rendered when the card actually carries share text.
    _export = card.get("export", {}) or {}
    _share_reddit = _export.get("reddit", "")
    _share_discord = _export.get("discord", "")
    _share_permalink = _export.get("permalink") or canonical
    share_html = ""
    if _share_reddit or _share_discord:
        _share_payload = json.dumps(
            {"reddit": _share_reddit, "discord": _share_discord,
             "permalink": _share_permalink},
            ensure_ascii=False,
        ).replace("<", "\\u003c")  # never let content close the <script> early
        _share_buttons = ""
        if _share_reddit:
            _share_buttons += ('<button class="btn-share" type="button" '
                               'data-share="reddit">Copy for Reddit</button>')
        if _share_discord:
            _share_buttons += ('<button class="btn-share" type="button" '
                               'data-share="discord">Copy for Discord</button>')
        _share_buttons += ('<button class="btn-share btn-share-link" type="button" '
                           'data-share="permalink">Copy link</button>')
        share_html = f"""
      <section class="card-section card-share">
        <h2 class="card-section-head">Share this card</h2>
        <p class="share-intro">Copy a ready-to-paste summary — the consensus, the source count, the link, and an honest “I built this” disclosure — then post it where the question came up.</p>
        <div class="share-actions">{_share_buttons}</div>
        <p class="share-note" data-share-note aria-live="polite"></p>
        <script type="application/json" data-share-payload>{_share_payload}</script>
      </section>"""

    # Phase 0 measurement seam (maddi-distribution v2.0): the BUILD writes the
    # category and per-CTA retailer as data-attributes; the beacon only ever
    # reads them. Category is the card's own lowercase category — never user
    # input — matching the /ping "category only, never the query" line.
    page_category = (ident.get("category") or "unknown").strip().lower()
    new_retailer = retailer_from_url(new_url)
    used_retailer = retailer_from_url(used_url)

    # Amazon rung: omitted ENTIRELY when amazon_cta() returns None (absent-list
    # card, or no name to scope). Same doctrine as empty issue_clusters — we
    # render what the card supports, never an empty box.
    amazon_html = ""
    if amazon_rung:
        az_label, az_url = amazon_rung
        amazon_html = (
            f'<a class="btn-affiliate btn-buy-amazon" href="{esc(az_url)}" '
            f'target="_blank" rel="nofollow noopener sponsored" data-out '
            f'data-retailer="{retailer_from_url(az_url)}" '
            f'data-category="{esc(page_category)}">{esc(az_label)} \u2192</a>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(name)} review — {source_count} sources{title_asof} | AskMaddi</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta property="og:title" content="{esc(name)} — AskMaddi">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:type" content="product">
  <meta property="og:url" content="{esc(canonical)}">
  <meta property="og:site_name" content="{SITE_NAME}">
  {f'<meta property="og:image" content="{esc(abs_url(img_url))}">' if img_url else ''}
  <meta name="twitter:card" content="{twitter_card}">
  <meta name="twitter:title" content="{esc(name)} — AskMaddi">
  <meta name="twitter:description" content="{esc(meta_desc)}">
  {f'<meta name="twitter:image" content="{esc(abs_url(img_url))}">' if img_url else ''}
  <script type="application/ld+json">
{jsonld}
  </script>
  <script type="application/ld+json">
{breadcrumb_ld}
  </script>
  <script type="application/ld+json">
{webpage_ld}
  </script>
  <link rel="icon" type="image/png" href="/images/logo.png">
  <link rel="stylesheet" href="/css/maddi.css">
  <link rel="stylesheet" href="/css/cards-detail.css">
{cf_beacon_tag()}</head>
<body data-category="{esc(page_category)}">
  <div class="affiliate-disclosure-bar">Disclosure: We earn a commission when you buy through links on this page, at no cost to you.</div>
  <div class="container">

    <header class="header-compact">
      <a href="/" class="logo-title"><img src="/images/logo.png" alt="AskMaddi" class="site-logo">AskMaddi</a>
      <div class="search-box">
        <input type="text" id="detail-search-input" placeholder="Search another product\u2026" onkeydown="if(event.key==='Enter')document.getElementById('detail-search-button').click()">
        <button id="detail-search-button" onclick="location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)">Ask Maddi</button>
      </div>
    </header>

    <article class="card-detail">

      <section class="card-hero">
        <div class="hero-media">{img_html}</div>
        <div class="hero-body">
          <h1 class="hero-title">{esc(name)}</h1>{aka_html}
          <p class="hero-descriptor">{esc(descriptor)}</p>
          {on_sale_html}
          <div class="hero-actions">
            <a class="btn-affiliate btn-buy-new" href="{esc(new_url)}" target="_blank" rel="nofollow noopener sponsored" data-out data-retailer="{new_retailer}" data-category="{esc(page_category)}">{esc(new_label)} \u2192</a>
            <a class="btn-affiliate btn-buy-used" href="{esc(used_url)}" target="_blank" rel="nofollow noopener sponsored" data-out data-retailer="{used_retailer}" data-category="{esc(page_category)}">{esc(used_label)} \u2192</a>
            {amazon_html}
          </div>
          {asof_html}
          <p class="hero-meta">
            Synthesized from <strong>{source_count}</strong> reviewer sources
            {synth_meta}
          </p>
        </div>
      </section>

      {f'''<section class="card-section answer-first">
        <h2 class="card-section-head">What do reviewers say about the {esc(name)}?</h2>
        {f'<p class="answer-stats">{esc(stat_line)}</p>' if stat_line else ''}
        {f'<p class="synthesis-text">{esc(synth)}</p>' if synth else ''}
      </section>''' if (stat_line or synth) else ''}

      {specs_html}

      {lead_section}

      {clusters_html}

      {f'''<section class="card-section">
        <details class="detail-axes-toggle">
          <summary><h2 class="card-section-head inline">More detail — {len(detail)} additional axes</h2></summary>
          <div class="axes-stack">{detail_html}</div>
        </details>
      </section>''' if detail else ''}

      {price_html}

      <section class="card-section" id="sources">
        <h2 class="card-section-head">Which reviews is this based on? <span class="src-total">({source_count})</span></h2>
        <p class="src-intro">Every claim above traces to these original reviews. We don't write opinions \u2014 we synthesize theirs.</p>
        {sources_html}
      </section>
      {share_html}

    </article>

    <section class="card-section subscribe-section">
      <h2 class="card-section-head">New cards weekly</h2>
      <p class="subscribe-intro">Get each new review synthesis as it publishes. No spam, unsubscribe anytime.</p>
      <form data-subscribe class="subscribe-form" autocomplete="off">
        <input type="email" name="email" placeholder="you@example.com" required aria-label="Email address">
        <input type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true" style="position:absolute;left:-9999px;opacity:0;height:0;width:0;">
        <button type="submit">Subscribe</button>
      </form>
      <p class="subscribe-note" aria-live="polite"></p>
    </section>

    {surface_footer_html}
    <footer class="card-footer">
      <a href="/">\u2190 Back to AskMaddi</a>
      {brand_footer_link}
      <span>·</span>
      <a href="/method/">Our method</a>
      <span>·</span>
      <a href="/why.html">Why AskMaddi</a>
      <span>·</span>
      <a href="/bookmarklet.html">Bookmarklet</a>
    </footer>

  </div>
  <script src="/js/beacon.js" defer></script>
  <script src="/js/deals-badge.js" defer></script>
  <script src="/js/share.js" defer></script>
</body>
</html>
"""


# ─── Manifest (teaser grid) regeneration ────────────────────────────────────

# Axes excluded from the highest-rated / biggest-gripe teaser slots. These are
# meta-axes (relative context, value-for-money) — true but uninformative as a
# headline "high" or "low" next to concrete product qualities. They remain
# eligible for the most-discussed slot and always render on the detail page.
# Excluding CATEGORIES of axis by role is a design rule, not result-picking.
TEASER_META_AXES = {"generation_context", "price"}

TEASER_ROLE_MOST = "most_discussed"
TEASER_ROLE_HIGH = "highest_rated"
# Renamed from "biggest_gripe" 2026-07-28. It is computed as the WORST
# POSITIVE RATIO, which is not criticism: an axis can hold the lowest positive
# share while carrying almost no negatives, because neutral claims describe
# rather than judge. sony-a7s-iii shipped mount compatibility tagged
# "biggest gripe" on THREE negative claims out of 67 -- its lowest negative
# share -- because 55% of that axis was neutral.
#
# The metric is kept, because the teaser's job is a coherent comparison:
# highest_rated and lowest_rated are the two ends of ONE measure, and mixing
# a negative-share metric into a three-bar triple would compare incomparable
# things. Only the name was lying. The paragraph's criticism sentence is a
# separate, properly-gated selection (phantom-ops axis_roles.most_criticised).
TEASER_ROLE_LOW = "lowest_rated"


def _teaser_axes_from_card(card, axes):
    """Resolve the card's own axis_roles block into (axis, role) pairs.

    Returns None when the card predates the block or carries it unpopulated,
    which sends the caller to the legacy computation. An axis_id naming an
    axis that is not on the card is treated as no answer rather than a crash:
    a stale block should degrade to recomputation, not take the page down.
    """
    block = card.get("axis_roles") or {}
    if not block.get("computed_by"):
        return None
    by_id = {}
    for a in axes:
        key = a.get("axis_id") or a.get("display_name")
        if key is not None:
            by_id.setdefault(key, a)

    picks, used = [], set()
    for role in (TEASER_ROLE_MOST, TEASER_ROLE_HIGH, TEASER_ROLE_LOW):
        axis_id = block.get(role)
        if axis_id is None:
            continue
        axis = by_id.get(axis_id)
        if axis is None or id(axis) in used:
            continue
        used.add(id(axis))
        picks.append((axis, role))
    return picks or None


def select_teaser_axes(card):
    """Pick three role-based teaser axes (2026-06-03 design):

      1. most_discussed — highest claim volume (meta-axes eligible)
      2. highest_rated  — best pos-ratio among qualifying non-meta axes
      3. lowest_rated   — worst pos-ratio among qualifying non-meta axes
         (the low end of the SAME measure as highest_rated — not a
          criticism claim; see TEASER_ROLE_LOW)

    Qualifying = sentiment.total >= max(15, 0.1 * top axis volume). The
    relative floor scales across corpus sizes; the absolute floor stops a
    4-claim axis headlining a slot on noise.

    Collisions resolve to the next distinct axis (an axis fills one slot
    only). If fewer than three axes qualify, remaining slots fill in plain
    volume order with role=None (renderer shows no label on those).

    Returns a list of (axis_dict, role_or_None), length <= 3.

    THE CARD DECIDES (2026-07-28). A card carrying an `axis_roles` block was
    told which axis fills each slot by the pipeline, using the shared
    selectors in phantom-ops aggregator-build/axis_roles.py. We honour that
    rather than re-deriving it here, because two computations of one selection
    is how "biggest_gripe" came to mean "worst positive ratio" on this side
    with nothing checking it against the other.

    The block below is the FALLBACK, for cards built before the block existed.
    test_build_site.py asserts the two paths agree on every live card, so this
    can be deleted once the catalog has turned over rather than lingering as
    an unexamined second opinion.
    """
    axes = (card.get("lead_axes") or []) + (card.get("detail_axes") or [])
    from_card = _teaser_axes_from_card(card, axes)
    if from_card is not None:
        return from_card
    scored = []
    for a in axes:
        s = a.get("sentiment", {}) or {}
        total = s.get("total", 0) or 0
        if total <= 0:
            continue
        scored.append((a, total, (s.get("pos", 0) or 0) / total))
    if not scored:
        return []
    scored.sort(key=lambda t: t[1], reverse=True)
    floor = max(15, 0.1 * scored[0][1])
    qualifying = [t for t in scored if t[1] >= floor]
    # Floor gate (2026-09-14): a card where NO axis clears the floor is too thinly
    # reviewed to headline teaser axes — return none rather than fill sub-floor
    # axes on noise. Matches the legacy selector (which never fills below the
    # floor); keeps the block/fallback equivalence the transitional test asserts.
    if not qualifying:
        return []

    def _aid(a):
        return a.get("axis_id") or a.get("display_name") or id(a)

    picks, used = [], set()

    def take(entry, role):
        used.add(_aid(entry[0]))
        picks.append((entry[0], role))

    if qualifying:
        take(qualifying[0], TEASER_ROLE_MOST)

    def pool():
        return [t for t in qualifying
                if _aid(t[0]) not in used
                and (t[0].get("axis_id") or "") not in TEASER_META_AXES]

    cands = pool()
    if cands:
        take(max(cands, key=lambda t: t[2]), TEASER_ROLE_HIGH)
    cands = pool()
    if cands:
        take(min(cands, key=lambda t: t[2]), TEASER_ROLE_LOW)

    # Sparse-card fallback: fill remaining slots in volume order, unlabeled.
    for t in scored:
        if len(picks) >= 3:
            break
        if _aid(t[0]) not in used:
            take(t, None)

    return picks


_GRID_CATEGORY_RANK = {"body": 0, "lens": 1, "support": 2, "drone": 3}


def order_cards_for_grid(cards):
    """Order cards for the homepage grid: newest card first (hero), then the
    rest grouped body -> lens -> support -> drone -> other, newest-first within
    each group. Never mutates the input; returns a new list of the same length.
    """
    def created_at(card):
        return (card.get("freshness") or {}).get("created_at") or ""

    def category_rank(card):
        cat = ((card.get("identity") or {}).get("category") or "").lower()
        return _GRID_CATEGORY_RANK.get(cat, 4)

    by_id = sorted(cards, key=lambda c: c["card_id"])
    newest_first = sorted(by_id, key=created_at, reverse=True)

    if not newest_first:
        return []

    hero, rest = newest_first[0], newest_first[1:]
    grouped = sorted(rest, key=category_rank)
    return [hero] + grouped


def teaser_entry(card):
    ident = card["identity"]
    # cards.js reads pricing.new_price / used_price (numbers) and runs its own
    # formatPrice() -> "$899" or "Check price" on zero/null. It appends the
    # " new" / " used" suffix itself, so we hand it raw numerics + URLs, NOT
    # the pre-labelled strings the detail page uses.
    pricing = card.get("pricing", {}) or {}
    new_price = pricing.get("current_new_usd") or pricing.get("msrp_usd") or 0
    _, new_url = new_cta(card)
    used = pricing.get("used_market", {}) or {}
    used_bands = [v for v in (used.get("bands", {}) or {}).values()
                  if isinstance(v, (int, float)) and v > 0]
    used_price = min(used_bands) if used_bands else 0
    _, used_url = used_cta(card)
    # Amazon rung for the matched-card view in search results. URL only — the
    # LABEL is a constant baked into cards.js, never a price, and never derived
    # from card data. Empty string when there is no rung (absent-list card), so
    # cards.js omits the button rather than rendering a dead one.
    az = amazon_cta(card)
    amazon_url = az[1] if az else ""
    top = select_teaser_axes(card)
    return {
        "card_id": card["card_id"],
        "display_name": ident["display_name"],
        "brand": ident.get("brand", ""),
        "category": (ident.get("category") or "").title(),
        "subcategory": display_subtype(card),
        "image_thumb": ident.get("image_thumb") or card.get("image_thumb") or "",
        "source_count": card.get("freshness", {}).get("source_count", len(card.get("sources", []))),
        "confidence": card.get("confidence", {}).get("overall", "unknown"),
        "top_axes": [
            {
                "axis": a.get("display_name") or a.get("axis_id"),
                "pos": (a.get("sentiment", {}) or {}).get("pos", 0),
                # neu rides with its siblings: a teaser bar that carries only
                # pos and neg lets a reader infer the remainder is negative
                # space rather than neutral judgement. Same rule as the card
                # body -- every share travels with the other two.
                "neu": (a.get("sentiment", {}) or {}).get("neu", 0),
                "neg": (a.get("sentiment", {}) or {}).get("neg", 0),
                "total": (a.get("sentiment", {}) or {}).get("total", 0),
                "role": role,
            }
            for a, role in top
        ],
        "pricing": {
            "new_price": int(new_price) if new_price else 0, "new_url": new_url,
            "used_price": int(used_price) if used_price else 0, "used_url": used_url,
            "amazon_url": amazon_url,
        },
        "card_url": f"cards/{card['card_id']}/",
    }


def load_cards(args):
    cards = []
    if args.card:
        cards.append(json.loads(Path(args.card).read_text(encoding="utf-8")))
    if args.cards_dir:
        for p in sorted(Path(args.cards_dir).glob("*.json")):
            cards.append(json.loads(p.read_text(encoding="utf-8")))
    return cards


ASIN_REGISTRY_PATH = Path(__file__).parent.parent / "data" / "asin_registry.json"
EBAY_EPID_REGISTRY_PATH = Path(__file__).parent.parent / "data" / "ebay_epid_registry.json"
HERO_REGISTRY_PATH = Path(__file__).parent.parent / "data" / "hero_images.json"


def apply_asin_registry(cards):
    """Inject durable Amazon ASINs into each card's pricing block.

    Aggregator rebuilds regenerate data/cards/*.json from extraction output,
    which carries no amazon_asin — so a backfilled ASIN is lost on every
    rebuild, and new_cta() falls through to a search-results URL (the tag
    survives but Amazon strips it on click-through to a product). The registry
    (data/asin_registry.json, keyed by card_id) is the durable source of truth
    re-applied at build time. A card that already carries an ASIN wins (a fresh
    PA-API value should never be clobbered by a static registry entry).
    """
    try:
        reg = json.loads(ASIN_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cards  # registry optional; absence degrades to prior behavior
    asins = reg.get("asins", {})
    absent = set(reg.get("absent", []))
    for card in cards:
        cid = card.get("card_id")
        if cid in absent:
            card.setdefault("pricing", {})["amazon_absent"] = True
        asin = asins.get(cid)
        if not asin:
            continue
        pricing = card.setdefault("pricing", {})
        if not pricing.get("amazon_asin"):
            pricing["amazon_asin"] = asin
    return cards


SKUS_SPINE_PATH = Path(__file__).parent.parent / "data" / "skus.json"


def apply_spine_gtins(cards):
    """Inject the spine's verified GTIN into each card's pricing block.

    Third sibling of the registry-merge pair below, but sourced from the
    LIVE spine (data/skus.json) rather than a hand-kept registry — GTINs
    are machine-verified with provenance receipts and survive rebuilds on
    the spine by construction. The gtin is the cross-source join key (Adorama
    Partnerize feed + Icecat specs); a card already carrying a gtin wins.
    """
    try:
        skus = json.loads(SKUS_SPINE_PATH.read_text(encoding="utf-8")).get("skus", {})
    except (OSError, ValueError):
        return cards  # spine optional here; absence degrades the rung away
    for card in cards:
        entry = skus.get(card.get("card_id")) or {}
        g = entry.get("gtin")
        if g:
            pricing = card.setdefault("pricing", {})
            if not pricing.get("gtin"):
                pricing["gtin"] = g
    return cards


def apply_spine_aliases(cards, whole_corpus):
    """Attach the page's alias names (tools/product_aliases.py) to each card,
    in memory only — never written back. The names a reader actually types
    ("a7 4", "a7 m4" for the A7 IV; GSC 2026-11-17) go on the page as a small
    visible "Also known as" line and as schema.org alternateName.

    Page-only by design: identity.sku_alt_names drives the review gather and
    the backfill scorer (2026-11-05: a wrong alias there pulled a sibling's
    reviews), so derived spellings must not be written into it.

    Whole-corpus builds only: the collision guard needs every card in view, so
    a single --card publish carries no aliases until the next nightly rebuild
    (same pattern as the surfaces precompute). The MPN is emitted to Product
    JSON-LD only where the display name already shows it — the spine carries
    known-wrong part numbers (sony-a7-v holds the A7R V's), so a spine MPN is
    not yet a claim the page can make on its own."""
    if not whole_corpus:
        return cards
    try:
        skus = json.loads(SKUS_SPINE_PATH.read_text(encoding="utf-8")).get("skus", {})
    except (OSError, ValueError):
        skus = {}
    mpns = {}
    for card in cards:
        mpn = ((skus.get(card.get("card_id")) or {}).get("identity") or {}).get("mpn")
        if mpn:
            mpns[card.get("card_id")] = mpn
    per_card = catalog_aliases(cards, mpns)
    for card in cards:
        cid = card.get("card_id")
        card["_page_aliases"] = per_card.get(cid, [])
        mpn = mpns.get(cid)
        shown = re.findall(r"\(([^)]*)\)", (card.get("identity") or {}).get("display_name", ""))
        if mpn and alias_key(mpn) in {alias_key(p) for p in shown}:
            card["_page_mpn"] = mpn
    return cards


def apply_ebay_epid_registry(cards):
    """Inject durable eBay catalog EPIDs into each card's pricing block.

    The eBay analogue of apply_asin_registry. Same rebuild-survival rationale:
    aggregator rebuilds drop marketplace ids, so the durable EPID lives in
    data/ebay_epid_registry.json (keyed by card_id) and is re-applied here at
    build time. A card that already carries an ebay_epid wins (a live-resolved
    value should never be clobbered by a static registry entry). Absence is
    fine — new_cta() then degrades a no-ASIN card to a tagged eBay search rather
    than an eBay /p/ deep-link, which is still correct and earning-capable.
    """
    try:
        reg = json.loads(EBAY_EPID_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cards  # registry optional; absence degrades to prior behavior
    epids = reg.get("epids", {})
    for card in cards:
        cid = card.get("card_id")
        epid = epids.get(cid)
        if not epid:
            continue
        pricing = card.setdefault("pricing", {})
        if not pricing.get("ebay_epid"):
            pricing["ebay_epid"] = epid
    return cards


def apply_hero_registry(cards):
    """Overlay a clean product photo (Wikipedia/Commons) onto each card's hero.

    The de-eBay pass. 24 of 25 cards front an i.ebayimg.com listing thumbnail;
    nearly every body has a CC-BY-SA lead photo on Wikipedia. The durable hero
    lives in data/hero_images.json (keyed by card_id, stamped by phantom-ops
    stamp_wikipedia_hero) and is re-applied here at build, same rebuild-survival
    rationale as apply_ebay_epid_registry. Written to identity.image_hero, which
    render_page already prefers over identity.image_thumb — so a stamped card
    shows the clean shot and an unstamped one keeps its eBay thumb (correct
    degrade, not a gap). A card already carrying its own image_hero wins.
    """
    try:
        reg = json.loads(HERO_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cards  # registry optional; absence keeps prior (eBay-thumb) behavior
    heroes = reg.get("heroes", {})
    for card in cards:
        entry = heroes.get(card.get("card_id"))
        url = entry.get("url") if isinstance(entry, dict) else None
        if not url:
            continue
        identity = card.setdefault("identity", {})
        if not identity.get("image_hero"):
            identity["image_hero"] = url
            identity["image_hero_source"] = entry.get("source") or "wikimedia_commons"
    return cards


SELFHOST_REGISTRY_PATH = Path(__file__).parent.parent / "data" / "selfhost_images.json"


def apply_selfhost_registry(cards):
    """Second-tier image overlay below apply_hero_registry: a self-hosted copy of
    the eBay fallback photo, served from our own /images/heroes/ so the
    i.ebayimg.com host never lands in Product image / og:image / the page, and the
    hero survives eBay listing churn (their thumb URLs rotate when a listing ends).

    Applied ONLY when a card has no clean Wikipedia/Commons hero — that registry
    is set first and wins here via the `if not image_hero` guard, so the self-host
    copy is a floor that auto-upgrades the moment a clean photo is stamped. Same
    rebuild-survival rationale as apply_hero_registry; registry is optional.
    """
    try:
        reg = json.loads(SELFHOST_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cards  # optional; absence keeps prior (eBay-thumb) behavior
    images = reg.get("images", {})
    for card in cards:
        entry = images.get(card.get("card_id"))
        rel = entry.get("file") if isinstance(entry, dict) else None
        if not rel:
            continue
        identity = card.setdefault("identity", {})
        if not identity.get("image_hero"):
            identity["image_hero"] = "/" + rel.lstrip("/")
            identity["image_hero_source"] = "ebay_selfhost"
    return cards


ON_SALE_REGISTRY_PATH = Path(__file__).parent.parent / "data" / "on_sale_badges.json"


def apply_on_sale_registry(cards):
    """Overlay a human-approved on-sale badge onto each card (spec:
    maddi-feed-price-drop-signals W3).

    The nightly feed_card_refresh emits per-card price-DROP proposals
    (on-sale-badges.json in the feed store, from ingest.on_sale_badges.build_badges).
    A human PROMOTES approved drops into data/on_sale_badges.json — keyed by card_id
    (== the proposal's slug): {was, now, drop_pct, affiliate_url} under a top-level
    "badges" map — and this re-applies them at build, same rebuild-survival + human-
    gate rationale as apply_hero_registry. NEVER auto-applied: build renders only what
    the approved overlay carries. Written to card['on_sale'], which on_sale_badge()
    renders in the hero. Absent registry -> no-op (no card shows a badge). Only a
    genuine drop (now < was, both positive) is applied — a bad entry degrades to no
    badge. A card already carrying on_sale wins."""
    try:
        reg = json.loads(ON_SALE_REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cards  # registry optional; absence keeps the no-badge default
    badges = reg.get("badges", {})
    for card in cards:
        if card.get("on_sale"):
            continue
        entry = badges.get(card.get("card_id"))
        if not isinstance(entry, dict):
            continue
        was, now = entry.get("was"), entry.get("now")
        if not (isinstance(was, (int, float)) and isinstance(now, (int, float))):
            continue
        if was <= 0 or not (now < was):
            continue  # only a genuine drop; a bad entry degrades to no badge
        drop_pct = entry.get("drop_pct")
        if not isinstance(drop_pct, (int, float)):
            drop_pct = round((was - now) / was, 4)
        card["on_sale"] = {"was": was, "now": now, "drop_pct": drop_pct,
                           "affiliate_url": entry.get("affiliate_url")}
    return cards



def _adorama_sku(url):
    """Adorama SKU (the /p/<sku> tail, lowercased) of a possibly prf.hn-wrapped
    product URL — the same reading tools/deals.py uses for the feed match."""
    u = urllib.parse.unquote(url or "")
    u = u.split("destination:", 1)[-1].split("?")[0].split("#")[0].rstrip("/")
    m = re.search(r"/p/([A-Za-z0-9_-]+)$", u)
    return m.group(1).lower() if m else ""


def apply_deals_overlay(cards, live_path):
    """Attach a live Adorama coupon deal to the card for the same product.

    Match is EXACT: the deal's `card_id`, else its Adorama SKU equal to the SKU
    of the card's own Adorama link (pricing.current_new_url / affiliate_url) —
    never a name match. live.json is written by tools/build_deals_page.py from
    the nightly feed check; absent or unreadable -> no card shows a deal."""
    try:
        live = json.loads(Path(live_path).read_text(encoding="utf-8")).get("deals", [])
    except (OSError, ValueError, AttributeError):
        return cards
    by_id = {d["card_id"]: d for d in live if isinstance(d, dict) and d.get("card_id")}
    by_sku = {d["sku"]: d for d in live if isinstance(d, dict) and d.get("sku")}
    for card in cards:
        deal = by_id.get(card.get("card_id"))
        if deal is None:
            pr = card.get("pricing") or {}
            for url in (pr.get("current_new_url"), pr.get("affiliate_url")):
                deal = by_sku.get(_adorama_sku(url))
                if deal:
                    break
        if deal:
            card["deal"] = deal
    return cards


GUIDE_SEARCH_TOP = 24  # enough rank depth that a brand-filtered use-case search still fills its 8


def guide_search_entries(guides):
    """The gear guides as the search box needs them (cards.js matchGuides):
    one per built /gear-for/ page, with the kind it ranks, its own name words
    as triggers, and its top GUIDE_SEARCH_TOP rankable card_ids in rank order.
    A guide without applies_to body|lens is left out."""
    out = []
    for g in guides or []:
        gid = g.get("id") or ""
        kinds = [k for k in (g.get("applies_to") or []) if k in ("body", "lens")]
        if not gid or not kinds:
            continue
        kind = kinds[0]
        name = g.get("display_name") or gid
        topic = re.sub(r"^(cameras|lenses)-for-", "", gid).replace("-", " ")
        noun = "Lenses" if kind == "lens" else "Cameras"
        ranked = sorted((r for r in g.get("ranked") or []
                         if isinstance(r, dict) and r.get("rankable") and r.get("card_id")),
                        key=lambda r: r.get("rank") or 10**6)
        out.append({"id": gid, "name": name, "topic": topic, "kind": kind,
                    "title": f"{noun} for {name}", "url": f"/gear-for/{gid}/",
                    "ranked": [r["card_id"] for r in ranked[:GUIDE_SEARCH_TOP]]})
    return out

def card_lastmod(card):
    """Most recent observation date for a card: max(content build, price fetch).
    YYYY-MM-DD or '' — sitemap omits lastmod rather than inventing one."""
    fresh = (card.get("freshness", {}) or {}).get("last_built") or ""
    price = used_price_asof(card)
    best = max(d for d in (str(fresh), str(price), "")) if (fresh or price) else ""
    return best[:10]


SITEMAP_STATIC_PAGES = ["/", "/method/", "/mission.html", "/privacy.html", "/terms.html",
                        "/review-badge.html"]


def live_deal_count(out_dir):
    """How many deals browser/deals/live.json holds (0 when absent/unreadable)."""
    try:
        deals = json.loads((Path(out_dir) / "deals" / "live.json").read_text(encoding="utf-8"))
        return len(deals.get("deals") or [])
    except (OSError, ValueError, AttributeError):
        return 0


# Spin-off page families Google is asked not to list (decided 2027-01-02).
# Each page repeats a slice of a card in ~100-200 words; together they were ~9 in
# 10 of our URLs, and Search Console showed 2,500 "Crawled - currently not
# indexed". Visitors, Bing and the AI crawlers keep them: the tag names googlebot
# only. robots.txt must NOT block these paths, or Google can never read the tag.
GOOGLE_SKIP_FAMILIES = ("aspect", "where-they-split", "specs", "fit")
GOOGLE_SKIP_TAG = '<meta name="googlebot" content="noindex">'


def is_google_skip_url(url):
    """True for a URL inside a family that carries GOOGLE_SKIP_TAG."""
    path = url.split("://", 1)[-1]
    parts = path.split("/")
    return len(parts) > 1 and parts[1] in GOOGLE_SKIP_FAMILIES


def mark_google_skip(out_dir):
    """Put GOOGLE_SKIP_TAG on every page of GOOGLE_SKIP_FAMILIES under out_dir.

    Works from the files on disk, not the list just built, so old pages the
    corpus no longer builds are covered too. Idempotent. Returns pages changed."""
    changed = 0
    for fam in GOOGLE_SKIP_FAMILIES:
        base = Path(out_dir) / fam
        for page in (sorted(base.rglob("index.html")) if base.exists() else []):
            html = page.read_text(encoding="utf-8")
            if GOOGLE_SKIP_TAG in html:
                continue
            if "</title>" not in html:
                raise ValueError(f"{page}: no </title> to place the googlebot tag after")
            page.write_text(html.replace("</title>", "</title>\n" + GOOGLE_SKIP_TAG, 1),
                            encoding="utf-8")
            changed += 1
    return changed


def write_sitemap(out_dir, cards, guides=None, brands=None, vs_slugs=None,
                  surface_urls=None, deals_live=False):
    """browser/sitemap.xml — static pages + every card page + every use-case
    guide + the brand index and each brand page, lastmod from card data.
    Derived artifact: regenerates from cards + guides + brands, so Stage 6
    additions, new guides, and new brands are indexed for free."""
    card_mods = {c["card_id"]: card_lastmod(c) for c in cards}
    home_mod = max([m for m in card_mods.values() if m], default="")

    def url_el(loc, lastmod=""):
        lm = f"\n    <lastmod>{lastmod}</lastmod>" if lastmod else ""
        return f"  <url>\n    <loc>{loc}</loc>{lm}\n  </url>"

    def brand_mod(b):
        return max([card_lastmod(c) for c in b["cards"] if card_lastmod(c)], default="")

    entries = [url_el(BASE_URL + "/", home_mod)]
    entries += [url_el(BASE_URL + p) for p in SITEMAP_STATIC_PAGES[1:]]
    entries += [url_el(f"{BASE_URL}/cards/{cid}/", mod) for cid, mod in sorted(card_mods.items())]
    if guides:
        entries += [url_el(f"{BASE_URL}/gear-for/", home_mod)]  # guides browse hub
    entries += [url_el(f"{BASE_URL}/gear-for/{g['id']}/")
                for g in sorted(guides or [], key=lambda g: g.get("id", "")) if g.get("id")]
    if brands:
        entries += [url_el(f"{BASE_URL}/brands/", home_mod)]
        entries += [url_el(f"{BASE_URL}/brands/{b['slug']}/", brand_mod(b))
                    for b in sorted(brands, key=lambda b: b["slug"])]
    if vs_slugs:
        entries += [url_el(f"{BASE_URL}/vs/", home_mod)]
        entries += [url_el(f"{BASE_URL}/vs/{slug}/", home_mod)
                    for slug in sorted(vs_slugs)]
    if deals_live:
        # /deals/ is listed only while it holds a live deal: an empty deals page
        # is thin (it also carries noindex then — build_deals_page.py).
        entries += [url_el(f"{BASE_URL}/deals/")]
    if surface_urls:
        # Price-band lists only. The GOOGLE_SKIP_FAMILIES pages stay live and
        # linked but are left out: a sitemap lists pages we want listed.
        # (indexnow_ping.py still sends Bing the ones it was sent before.)
        surface_urls = [u for u in surface_urls if not is_google_skip_url(u)]
        entries += [url_el(u, home_mod) for u in sorted(set(surface_urls))]

    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
           + "\n".join(entries) + "\n</urlset>\n")
    path = Path(out_dir) / "sitemap.xml"
    path.write_text(xml, encoding="utf-8")
    return path


def out_attrs(url, card):
    """data-retailer + data-category for a data-out anchor — the rest of the
    beacon contract. A bare data-out is still counted, but as retailer 'other'
    and the page's category, so brand/guide clicks were indistinguishable
    (2026-12-08)."""
    cat = ((card.get("identity") or {}).get("category") or "unknown").strip().lower()
    return f'data-retailer="{retailer_from_url(url)}" data-category="{esc(cat)}"'


def retailer_from_url(url):
    """'amazon' | 'ebay' | 'adorama' | 'other' from a CTA href's hostname.

    Feeds the data-retailer attribute the beacon reads; the gateway whitelists
    the same four values server-side (analytics_log.RETAILERS), so a surprise
    hostname degrades to 'other' at both ends rather than ever landing as
    free text. Hostname match, not substring-in-url: a search URL whose QUERY
    mentions amazon must not count as an Amazon click.

    Adorama's new-goods CTAs are Partnerize URL-wraps: the click host is
    'adorama.prf.hn' (deep-link) or 'prf.hn' (the generic short link), with
    'adorama.com' only when an un-wrapped destination slips through. AskMaddi
    uses Partnerize solely for Adorama, so prf.hn maps to 'adorama' for us."""
    try:
        host = urllib.parse.urlparse(url or "").hostname or ""
    except ValueError:
        return "other"
    host = host.lower()
    if host == "amazon.com" or host.endswith(".amazon.com"):
        return "amazon"
    if host == "ebay.com" or host.endswith(".ebay.com"):
        return "ebay"
    if (host == "adorama.com" or host.endswith(".adorama.com")
            or host == "prf.hn" or host.endswith(".prf.hn")):
        return "adorama"
    return "other"


def write_llms_txt(out_dir, cards, guides=None):
    """browser/llms.txt — the two-minute lottery ticket (maddi-distribution
    v2.0 §10 correction 1: crawlers overwhelmingly skip this file; shipped
    because it costs one function and might matter to future agents, carried
    with ZERO priority weight and no maintenance promise beyond this
    regeneration). Derived artifact like the sitemap: regenerates from cards
    and use-case guides. The guides section is the direct answer to the
    citability gap (maddi-use-case-guides §1): it hands an LLM a clean map of
    which use-cases we cover and the ranked, sourced products per use-case —
    the exact comparative shape demand concentrates on."""
    lines = [
        "# AskMaddi",
        "",
        "> AskMaddi synthesizes product reviews from dozens of independent",
        "> sources into per-product cards: claim-level sentiment on concrete",
        "> axes, every claim attributed and linked to its original review,",
        "> used-price bands refreshed nightly. We aggregate others' assessments",
        "> and never write our own opinions; a human gate reviews every card",
        "> before publish. Affiliate-supported, disclosed on every page.",
        "",
        f"How the counting works: [Our method]({BASE_URL}/method/) — claims"
        " classified positive / neutral / negative per aspect and counted; no"
        " star ratings or verdicts.",
        "",
        "## Cards",
        "",
    ]
    for c in sorted(cards, key=lambda c: c.get("card_id", "")):
        cid = c.get("card_id", "")
        name = ((c.get("identity", {}) or {}).get("display_name") or cid)
        n_src = c.get("freshness", {}).get("source_count",
                                           len(c.get("sources", []) or []))
        lines.append(f"- [{name}]({BASE_URL}/cards/{cid}/): review synthesis"
                     f" from {n_src} sources")
    if guides:
        lines += [
            "",
            "## Buying guides",
            "",
            "> Ranked, sourced comparisons for specific use-cases. Each guide",
            "> ranks eligible cameras on the criteria that use-case demands,",
            "> with the reviewer evidence behind every position. We present fit,",
            "> not a verdict.",
            "",
        ]
        for g in sorted(guides, key=lambda g: g.get("id", "")):
            gid = g.get("id", "")
            if not gid:
                continue
            disp = g.get("display_name") or gid
            crit = ", ".join(c.get("display", "") for c in g.get("criteria", []))
            ranked = " · ".join(
                f"{r.get('rank')}. {r.get('display_name')}"
                for r in g.get("ranked", []))
            gear = "Lenses" if g.get("applies_to") == ["lens"] else "Cameras"
            line = f"- [{gear} for {disp}]({BASE_URL}/gear-for/{gid}/)"
            if crit:
                line += f": ranked on {crit}"
            if ranked:
                line += f". {ranked}"
            lines.append(line)
    lines += [
        "",
        "## By budget",
        "",
        "> Same cards and guides, filtered by price ceiling — the "
        "> \"[category] under $X\" and \"[use-case] under $X\" shape. A filter, "
        "> not a ranking; each entry shows its actual price and channel.",
        "",
        f"- [Gear by budget]({BASE_URL}/under/): cameras & lenses under $500 /"
        f" $1000 / $2000 / $3000, and each use-case guide filtered to a budget.",
        "",
        "## Reviewer takes by aspect",
        "",
        f"- Per-aspect syntheses at {BASE_URL}/aspect/<product>/<aspect>/ "
        f"(e.g. autofocus, video, low-light): the sourced pos/mixed/critical "
        f"counts and quotes for one product on one axis.",
        "",
        "## Method",
        "",
        f"- [Why AskMaddi]({BASE_URL}/why.html): editorial philosophy",
        f"- [Our method]({BASE_URL}/mission.html): how synthesis works",
        "",
    ]
    path = Path(out_dir) / "llms.txt"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ─── server-rendered recent-cards nav ────────────────────────────────────────
# A crawlable, JS-independent path into the catalog on the homepage: real <a>
# links for internal-link equity and an LLM/no-JS fallback for the JS card grid.
# Injected into a marked region of browser/index.html on a whole-corpus
# --manifest build (never --card: same clobber discipline as manifest/sitemap).
RECENT_CARDS_START = "<!-- RECENT-CARDS:START -->"
RECENT_CARDS_END = "<!-- RECENT-CARDS:END -->"
RECENT_CARDS_LIMIT = 12


def render_recent_cards_list(cards, limit=RECENT_CARDS_LIMIT):
    """<li><a> items for the most-recent cards, ordered like the homepage grid."""
    items = []
    for c in order_cards_for_grid(cards)[:limit]:
        cid = c["card_id"]
        name = esc((c.get("identity") or {}).get("display_name") or cid)
        items.append(f'            <li><a href="/cards/{cid}/">{name}</a></li>')
    return "\n".join(items)


def inject_recent_cards(out_dir, cards, limit=RECENT_CARDS_LIMIT):
    """Refresh the RECENT-CARDS marked region in browser/index.html. Idempotent;
    warns and no-ops if the file or markers are absent (never corrupts the page).
    Returns the index.html Path on success, else None."""
    idx = Path(out_dir) / "index.html"
    if not idx.exists():
        print(f"  ! {idx}: absent — skipped recent-cards inject", file=sys.stderr)
        return None
    html_text = idx.read_text(encoding="utf-8")
    if RECENT_CARDS_START not in html_text or RECENT_CARDS_END not in html_text:
        print(f"  ! {idx}: RECENT-CARDS markers absent — skipped inject",
              file=sys.stderr)
        return None
    pre, _, rest = html_text.partition(RECENT_CARDS_START)
    _, _, post = rest.partition(RECENT_CARDS_END)
    body = render_recent_cards_list(cards, limit)
    idx.write_text(
        f"{pre}{RECENT_CARDS_START}\n{body}\n            {RECENT_CARDS_END}{post}",
        encoding="utf-8")
    return idx


# ─── Use-case guides (spec: maddi-use-case-guides — C5 render half) ──────────
#
# A guide RANKS, it does not CROWN (maddi-witness-stance). Three rules hold the
# render honest and are load-bearing, not cosmetic:
#   1. No "best" in prose or title — present FIT ("suited to", "how they
#      compare on the criteria"), never a verdict. The URL is /gear-for/, not
#      /best/ (askmaddi-present-dont-rate-voice).
#   2. No ratingValue / AggregateRating anywhere. A number is a verdict; the
#      ItemList JSON-LD lists ranked Products by position only (same reversal as
#      C6 on the card).
#   3. Every rank position shows its work — the axis evidence (pos/neg of total,
#      confidence) and a sourced quote behind it. No axis, no rank (enforced
#      upstream in the engine; the render just surfaces it).
# The ranked/excluded/pending buckets come pre-computed in the guide artifact;
# this function renders, it does not decide.

def _guide_net_pct(s):
    """Net sentiment as a signed percentage — (pos-neg)/total already in [-1,1]."""
    return int(round((s or 0) * 100))


def _guide_rationale_html(rationale):
    rows = []
    for r in rationale:
        net = _guide_net_pct(r.get("s"))
        cls = "net-pos" if net > 0 else ("net-neg" if net < 0 else "net-flat")
        flags = []
        if r.get("thin"):
            flags.append("thin evidence")
        if r.get("contested"):
            flags.append("contested")
        flag_html = f' <span class="g-flag">({esc(", ".join(flags))})</span>' if flags else ""
        rows.append(
            f'<li><span class="g-axis">{esc(r.get("axis_display") or r.get("axis"))}</span>'
            f'<span class="g-net {cls}">{net:+d}%</span>'
            f'<span class="g-counts">{r.get("pos",0)}▲ / {r.get("neg",0)}▼ of {r.get("total",0)} '
            f'· {esc(r.get("confidence") or "?")}</span>{flag_html}</li>'
        )
    return '<ul class="g-rationale">' + "".join(rows) + "</ul>"


def _guide_lead_quote_html(row):
    """Headline blockquote for a ranked card.

    Prefer the pre-selected `lead_quote` (use_cases.lead_quote — an evaluative pick,
    not the highest mention-weight quote which is often a spec-dump or video filler).
    Fall back to the first available source quote so guide artifacts built before
    lead selection existed still render."""
    lead = row.get("lead_quote") or {}
    q = (lead.get("quote") or "").strip()
    src_id = lead.get("source_id") or ""
    if not q:
        for r in row.get("rationale", []):
            for src in (r.get("top_sources") or []):
                cand = (src.get("quote") or "").strip()
                if cand:
                    q, src_id = cand, (src.get("source_id") or "")
                    break
            if q:
                break
    if not q:
        return ""
    who = _reviewer_from_source_id(src_id) if src_id else ""
    attr = f' <cite class="g-cite">— {esc(who)}</cite>' if who else ""
    return f'<blockquote class="g-quote">"{esc(q)}"{attr}</blockquote>'


def _guide_comparison_table(guide):
    crit = guide.get("criteria", [])
    ranked = guide.get("ranked", [])
    if not crit or not ranked:
        return ""
    head = "".join(f"<th>{esc(c['display'])}</th>" for c in crit)
    body = []
    for row in ranked:
        by_axis = {r["axis"]: r for r in row.get("rationale", [])}
        cells = []
        for c in crit:
            r = by_axis.get(c["axis"])
            if not r:
                cells.append('<td class="g-na">—</td>')
                continue
            net = _guide_net_pct(r.get("s"))
            cls = "net-pos" if net > 0 else ("net-neg" if net < 0 else "net-flat")
            cells.append(f'<td class="{cls}">{net:+d}%</td>')
        name = esc(row.get("display_name"))
        body.append(f'<tr><th scope="row">{row.get("rank")}. {name}</th>{"".join(cells)}</tr>')
    return (
        '<div class="g-table-wrap"><table class="g-compare">'
        f'<thead><tr><th scope="col">Camera</th>{head}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table>'
        '<p class="g-table-note">Net reviewer sentiment per criterion '
        '(share positive minus share negative). A blank means no reviewer '
        'evidence on that axis for that camera — a gap, not a zero.</p></div>'
    )


def _guide_caveats_html(guide):
    parts = []
    excluded = guide.get("excluded", [])
    pending = guide.get("pending_backfill", [])
    if excluded:
        items = "".join(
            f'<li><strong>{esc(e["display_name"])}</strong> — '
            f'{esc("; ".join(e.get("reasons", [])))}</li>' for e in excluded)
        parts.append(
            '<h3 class="g-caveat-head">Not ranked — outside the criteria</h3>'
            f'<ul class="g-caveat-list">{items}</ul>')
    if pending:
        items = "".join(
            f'<li><strong>{esc(p["display_name"])}</strong> — '
            f'{esc("; ".join(p.get("unknowns", [])))}</li>' for p in pending)
        parts.append(
            '<h3 class="g-caveat-head">Pending — a spec we\'re still sourcing</h3>'
            '<p class="g-caveat-intro">These earned a review card but are held out '
            'until we confirm a spec the criteria gate on. That is a data gap on '
            'our side, not a mark against the camera.</p>'
            f'<ul class="g-caveat-list">{items}</ul>')
    if not parts:
        return ""
    return '<section class="card-section g-caveats">' + "".join(parts) + "</section>"


def guide_jsonld(guide, canonical):
    """ItemList of the ranked products — positions only, NO ratings (witness-
    stance: a rating is a verdict). This is the C6 guide variant."""
    elements = []
    for row in guide.get("ranked", []):
        cid = row.get("card_id")
        elements.append({
            "@type": "ListItem",
            "position": row.get("rank"),
            "url": f"{BASE_URL}/cards/{cid}/",
            "name": row.get("display_name"),
        })
    obj = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": f"Cameras for {guide.get('display_name')}",
        "url": canonical,
        "numberOfItems": len(elements),
        "itemListOrder": "https://schema.org/ItemListOrderDescending",
        "itemListElement": elements,
    }
    return json.dumps(obj, indent=2)


_GUIDE_CSS = """
.g-hero{padding:1.5rem 0 .5rem}
.g-hero h1{margin:0 0 .4rem}
.g-criteria-intro{color:var(--muted,#555);max-width:60ch;line-height:1.5}
.g-rank{list-style:none;padding:0;margin:1.25rem 0;display:flex;flex-direction:column;gap:1rem}
.g-card{border:1px solid #e4e4e7;border-radius:12px;padding:1rem 1.15rem;background:#fff}
.g-card-head{display:flex;align-items:baseline;gap:.6rem;flex-wrap:wrap}
.g-pos{font-weight:700;font-size:1.15rem;color:#0a7d3f;min-width:1.4rem}
.g-name{font-size:1.15rem;font-weight:650;text-decoration:none;color:inherit}
.g-name:hover{text-decoration:underline}
.g-why{color:#444;margin:.35rem 0 .5rem;line-height:1.5}
.g-rationale{list-style:none;padding:0;margin:.5rem 0;display:grid;gap:.3rem}
.g-rationale li{display:flex;align-items:center;gap:.6rem;font-size:.9rem;flex-wrap:wrap}
.g-axis{min-width:11rem;font-weight:600;color:#c4623f}
.g-net{font-variant-numeric:tabular-nums;font-weight:700;min-width:3rem}
.net-pos{color:#0a7d3f}.net-neg{color:#b3261e}.net-flat{color:#6b7280}
.g-counts{color:#6b7280}.g-flag{color:#92400e;font-style:italic}
.g-quote{border-left:3px solid #d4d4d8;margin:.5rem 0 .25rem;padding:.15rem 0 .15rem .8rem;color:#3f3f46;font-size:.92rem}
.g-cite{color:#71717a;font-style:normal;font-size:.85rem}
.g-ctas{display:flex;gap:.6rem;flex-wrap:wrap;margin-top:.6rem}
.g-table-wrap{overflow-x:auto;margin:1rem 0}
.g-compare{border-collapse:collapse;width:100%;font-size:.9rem}
.g-compare th,.g-compare td{border:1px solid #e4e4e7;padding:.45rem .6rem;text-align:center}
.g-compare tbody th{text-align:left;font-weight:600;white-space:nowrap}
.g-compare td{font-variant-numeric:tabular-nums;font-weight:600}
.g-na{color:#a1a1aa}
.g-table-note{font-size:.82rem;color:#6b7280;margin:.4rem 0}
.g-caveats{margin-top:1.5rem}
.g-caveat-head{font-size:1rem;margin:.8rem 0 .3rem}
.g-caveat-intro{color:#555;font-size:.9rem;margin:.2rem 0 .4rem}
.g-caveat-list{margin:.2rem 0;padding-left:1.2rem;color:#3f3f46;font-size:.92rem}
.g-caveat-list li{margin:.2rem 0}
"""


def render_guide(guide, cards_by_id, bands=None):
    disp = guide.get("display_name", "")
    gid = guide.get("id", "")
    canonical = f"{BASE_URL}/gear-for/{gid}/"
    # Breadcrumb: Home → Gear guides (/gear-for/) → this guide. Real pages only.
    breadcrumb_ld = json.dumps({
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": abs_url("/")},
            {"@type": "ListItem", "position": 2, "name": "Gear guides",
             "item": abs_url("/gear-for/")},
            {"@type": "ListItem", "position": 3, "name": disp, "item": canonical},
        ]}, indent=2).replace("</", "<\\/")
    crit_names = [c["display"] for c in guide.get("criteria", [])]
    if len(crit_names) > 1:
        crit_phrase = ", ".join(crit_names[:-1]) + f" and {crit_names[-1]}"
    else:
        crit_phrase = crit_names[0] if crit_names else ""
    n = len(guide.get("ranked", []))
    # Gear noun from the profile's applies_to: a lens guide must read "Lenses for
    # X", not "Cameras for X" (the finer camera/lens guide split, 2026-09-14).
    gear = "Lenses" if guide.get("applies_to") == ["lens"] else "Cameras"
    gear_l = gear.lower()
    title = f"{gear} for {disp} — {n} ranked by reviewer evidence | AskMaddi"
    meta_desc = (
        f"How {n} {gear_l} compare for {disp.lower()}, ranked on the criteria the "
        f"work leans on — {crit_phrase.lower()} — with the sourced reviewer "
        f"evidence behind every position. AskMaddi synthesizes reviews; it does "
        f"not rate.")
    intro = (
        f"On the criteria {disp.lower()} leans on — {esc(crit_phrase)} — here is "
        f"how the reviewed {gear_l} compare, with the sourced evidence behind each "
        f"position. We don't crown a winner; we show the fit and let you decide.")

    rank_items = []
    for row in guide.get("ranked", []):
        cid = row.get("card_id")
        card = cards_by_id.get(cid)
        # "Why it fits" = the two axes contributing most positive support.
        pos_axes = sorted(
            [r for r in row.get("rationale", []) if (r.get("s") or 0) > 0],
            key=lambda r: r.get("contribution", 0), reverse=True)[:2]
        if pos_axes:
            names = " and ".join(esc(a.get("axis_display") or a.get("axis")) for a in pos_axes)
            why = f'Strongest reviewer support on {names}.'
        else:
            why = "Mixed reviewer sentiment across the criteria — see the evidence below."
        ctas = ""
        if card:
            nl, nu = new_cta(card)
            ul, uu = used_cta(card)
            ctas = (
                f'<div class="g-ctas">'
                f'<a class="btn-affiliate btn-buy-new" href="{esc(nu)}" target="_blank" '
                f'rel="nofollow noopener sponsored" data-out {out_attrs(nu, card)}>{esc(nl)} →</a>'
                f'<a class="btn-affiliate btn-buy-used" href="{esc(uu)}" target="_blank" '
                f'rel="nofollow noopener sponsored" data-out {out_attrs(uu, card)}>{esc(ul)} →</a></div>')
        name_html = (
            f'<a class="g-name" href="/cards/{esc(cid)}/">{esc(row.get("display_name"))}</a>'
            if card else f'<span class="g-name">{esc(row.get("display_name"))}</span>')
        rank_items.append(
            f'<li class="g-card"><div class="g-card-head">'
            f'<span class="g-pos">{row.get("rank")}</span>{name_html}</div>'
            f'<p class="g-why">{why}</p>'
            f'{_guide_rationale_html(row.get("rationale", []))}'
            f'{_guide_lead_quote_html(row)}'
            f'{ctas}</li>')
    rank_html = '<ol class="g-rank">' + "".join(rank_items) + "</ol>"

    # Guide → price-band cross-link (only bands that actually have a page).
    band_html = ""
    if bands:
        blinks = " · ".join(
            f'<a href="/under/{esc(gid)}-under-{b}/">under ${b:,}</a>'
            for b in sorted(bands))
        band_html = (f'<p class="g-budget">Shopping to a budget? {gear} for '
                     f'{esc(disp.lower())} {blinks}.</p>')

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta property="og:title" content="{gear} for {esc(disp)} — AskMaddi">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:type" content="website">
  <meta property="og:url" content="{esc(canonical)}">
  <meta property="og:site_name" content="{SITE_NAME}">
  <script type="application/ld+json">
{guide_jsonld(guide, canonical)}
  </script>
  <script type="application/ld+json">
{breadcrumb_ld}
  </script>
  <link rel="icon" type="image/png" href="/images/logo.png">
  <link rel="stylesheet" href="/css/maddi.css">
  <link rel="stylesheet" href="/css/cards-detail.css">
  <style>{_GUIDE_CSS}</style>
{cf_beacon_tag()}</head>
<body data-page="guide">
  <div class="affiliate-disclosure-bar">Disclosure: We earn a commission when you buy through links on this page, at no cost to you.</div>
  <div class="container">
    <header class="header-compact">
      <a href="/" class="logo-title"><img src="/images/logo.png" alt="AskMaddi" class="site-logo">AskMaddi</a>
      <div class="search-box">
        <input type="text" id="detail-search-input" placeholder="Search a product…" onkeydown="if(event.key==='Enter')document.getElementById('detail-search-button').click()">
        <button id="detail-search-button" onclick="location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)">Ask Maddi</button>
      </div>
    </header>

    <article class="card-detail">
      <section class="g-hero">
        <h1>{gear} for {esc(disp)}</h1>
        <p class="g-criteria-intro">{intro}</p>
        {band_html}
      </section>

      <section class="card-section">
        <h2 class="card-section-head">Ranked on the evidence</h2>
        {rank_html}
      </section>

      <section class="card-section">
        <h2 class="card-section-head">Side by side</h2>
        {_guide_comparison_table(guide)}
      </section>

      {_guide_caveats_html(guide)}

      <section class="card-section">
        <p class="src-intro">Every position above traces to the reviewer claims on each product's card. We don't write opinions — we synthesize theirs, and we present fit rather than a verdict.</p>
      </section>
    </article>

    <footer class="card-footer">
      <a href="/">← Back to AskMaddi</a>
      <span>·</span>
      <a href="/method/">Our method</a>
      <span>·</span>
      <a href="/why.html">Why AskMaddi</a>
    </footer>
  </div>
  <script src="/js/beacon.js" defer></script>
  <script src="/js/deals-badge.js" defer></script>
</body>
</html>
"""


def load_guides(guides_dir):
    """Load use-case guide artifacts (*.guide.json or *.json) from a directory."""
    out = []
    d = Path(guides_dir)
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError) as e:
            print(f"  ! skip guide {p.name}: {e}", file=sys.stderr)
    return out


def prune_guides_to_cards(guides, card_ids):
    """Each guide's `ranked` list, cut to cards that exist; ranks renumbered 1..n.

    A guide artifact (data/guides/*.json) is generated from the corpus at some
    point and names its ranked cards by id. When a card is later DELISTED
    (tools/delist_card.py — a phantom product, a duplicate, an off-brand mint),
    the guide data still names it, and every surface that reads `ranked` (the
    guide page, its price-band pages, the card's use-case-fit page, the guides
    index count, the llms/sitemap guide lists) would keep showing that product:
    rank, name, rationale and reviewer quotes — for a page that no longer
    exists. Found 2026-11-05: delisting the 'Nikon 35mm f5' (a Nikon F5 film
    body minted as a lens) would have left it ranked in all 10 camera guides.

    Pruned ONCE at load, on whole-corpus builds, so every reader sees the same
    list and none can drift. Returns new guide dicts; the data files are not
    touched (the next guide generation drops the id at the source).
    """
    out = []
    for g in guides:
        # EVERY card list the guide carries (ranked / excluded / pending_backfill
        # today): any list of entries with a card_id. The "didn't qualify" list
        # names products too — found when the first version pruned only `ranked`.
        lists = [k for k, v in g.items()
                 if isinstance(v, list) and v and all(isinstance(e, dict) and "card_id" in e for e in v)]
        gone, new = set(), {}
        for k in lists:
            kept = [e for e in g[k] if e.get("card_id") in card_ids]
            if len(kept) != len(g[k]):
                gone |= {e.get("card_id") for e in g[k]} - set(card_ids)
                if k == "ranked":
                    kept = [dict(r, rank=i + 1) if "rank" in r else r for i, r in enumerate(kept)]
                new[k] = kept
        if new:
            print(f"  guide {g.get('id')}: dropped card(s) with no card: {', '.join(sorted(map(str, gone)))}")
            g = dict(g, **new)
            counts = g.get("counts")
            if isinstance(counts, dict):
                # Artifact invariant (all 17 guides, 2026-11-05): each count is its
                # list's length and in_scope is their sum — kept exact after pruning.
                counts = dict(counts)
                for k in lists:
                    if k in counts:
                        counts[k] = len(g[k])
                if "in_scope" in counts:
                    counts["in_scope"] = sum(len(g[k]) for k in lists if k in counts)
                g["counts"] = counts
        out.append(g)
    return out


# ─── Brand landing pages (browse-by-brand IA) ───────────────────────────────
# Derived, whole-corpus artifacts like the sitemap/manifest: one page per brand
# at /brands/<slug>/ plus a /brands/ index, grouped by category. Pure derivation
# from identity.brand + identity.category — no new spine data, no hand-authoring.
# Grouped by SLUG (not raw brand string) so casing variants — Fujifilm vs
# FUJIFILM — collapse into one page instead of clobbering /brands/fujifilm/.

# Friendly category labels + display order for the on-page grouping.
BRAND_CATEGORY_LABELS = {
    "body": "Cameras",
    "lens": "Lenses",
    "drone": "Drones",
    "action_cam": "Action Cameras",
    "support": "Tripods & Support",
}
BRAND_CATEGORY_ORDER = ["body", "lens", "drone", "action_cam", "support"]
_OTHER_CATEGORY_LABEL = "Other Gear"
# Singular forms for count phrasing ("1 lens", not "1 lenses").
BRAND_CATEGORY_SINGULAR = {
    "Cameras": "camera", "Lenses": "lens", "Drones": "drone",
    "Action Cameras": "action camera", "Tripods & Support": "support item",
    _OTHER_CATEGORY_LABEL: "item",
}

_BRAND_CSS = """
.brand-hero{padding:1.5rem 0 .5rem}
.brand-hero h1{margin:0 0 .4rem}
.brand-intro{color:var(--color-text-secondary,#555);max-width:62ch;line-height:1.55}
.brand-cat{scroll-margin-top:64px;margin:1.5rem 0 2rem}
.brand-cat-head{font-size:15px;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:var(--color-text-muted,#9a938c);margin-bottom:1rem}
.brand-index-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:var(--space-md,16px);margin-top:1.25rem}
.brand-tile{display:block;background:var(--color-surface,#fff);border:1px solid var(--color-border-light,#f0ece8);border-radius:var(--radius-lg,16px);padding:var(--space-lg,24px);text-decoration:none;color:inherit;transition:box-shadow .25s ease,transform .25s ease,border-color .25s ease}
.brand-tile:hover{box-shadow:var(--shadow-card-hover,0 6px 20px rgba(45,42,38,.12));transform:translateY(-3px);border-color:var(--color-border,#e5e0db)}
.brand-tile .brand-name{font-size:1.15rem;font-weight:650;margin-bottom:.2rem}
.brand-tile .brand-count{color:var(--color-text-muted,#9a938c);font-size:.9rem}
.brand-tile .brand-breakdown{color:var(--color-text-secondary,#6b6560);font-size:.82rem;margin-top:.4rem}
.brand-backlink{display:inline-block;margin:.2rem 0 .6rem;font-size:.9rem;color:var(--color-primary-dark,#c4623f);text-decoration:none}
.brand-backlink:hover{text-decoration:underline}
"""


def brand_slug(name):
    """URL-safe slug for a brand: 'Peak Design' -> 'peak-design'."""
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


def collect_brands(cards):
    """Group cards by brand slug. Returns a list of dicts sorted by card count
    desc then display name, each: {slug, display, cards, count, by_category}.

    display = the most frequent raw casing of the brand (so Fujifilm wins over
    FUJIFILM 6-to-2); by_category maps category -> [cards] in grid order."""
    buckets = {}
    for card in cards:
        brand = (card.get("identity", {}) or {}).get("brand") or ""
        slug = brand_slug(brand)
        if not slug:
            continue
        b = buckets.setdefault(slug, {"slug": slug, "cards": [], "_names": collections.Counter()})
        b["cards"].append(card)
        b["_names"][brand] += 1

    brands = []
    for slug, b in buckets.items():
        display = b["_names"].most_common(1)[0][0]
        by_cat = collections.defaultdict(list)
        for card in b["cards"]:
            cat = (card.get("identity", {}) or {}).get("category") or ""
            by_cat[cat if cat in BRAND_CATEGORY_LABELS else "_other"].append(card)
        for cat in by_cat:
            by_cat[cat].sort(key=lambda c: card_name(c).lower())
        brands.append({
            "slug": slug, "display": display, "cards": b["cards"],
            "count": len(b["cards"]), "by_category": dict(by_cat),
        })
    brands.sort(key=lambda x: (-x["count"], x["display"].lower()))
    return brands


def _brand_category_sections(brand):
    """Ordered (label, cat_key, cards) tuples for the categories a brand has."""
    out = []
    for cat in BRAND_CATEGORY_ORDER:
        if brand["by_category"].get(cat):
            out.append((BRAND_CATEGORY_LABELS[cat], cat, brand["by_category"][cat]))
    if brand["by_category"].get("_other"):
        out.append((_OTHER_CATEGORY_LABEL, "_other", brand["by_category"]["_other"]))
    return out


def _brand_category_phrase(brand):
    """'cameras and lenses' — lowercased friendly labels of present categories,
    for the SEO title/intro. Falls back to 'gear'."""
    labels = [lbl.lower() for lbl, _c, _cs in _brand_category_sections(brand)
              if lbl != _OTHER_CATEGORY_LABEL]
    if not labels:
        return "gear"
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + f" and {labels[-1]}"


def _brand_teaser_card(card):
    """Server-rendered teaser card for a brand grid — reuses the maddi.css
    .teaser-card classes the client grid uses, so brand pages look native."""
    cid = card["card_id"]
    ident = card.get("identity", {}) or {}
    name = card_name(card)
    img = (ident.get("image_hero") or ident.get("image_thumb")
           or card.get("image_thumb") or "")
    meta = display_subtype(card) or (ident.get("category") or "").replace("_", " ").title()
    if img:
        media = (f'<a class="card-image" href="/cards/{esc(cid)}/">'
                 f'<img src="{esc(img)}" alt="{esc(name)}" loading="lazy"></a>')
    else:
        media = (f'<a class="card-image" href="/cards/{esc(cid)}/">'
                 f'<span class="image-placeholder">📷</span></a>')
    nl, nu = new_cta(card)
    ul, uu = used_cta(card)
    return (
        f'<div class="teaser-card">'
        f'{media}'
        f'<div class="card-body">'
        f'<a class="product-name" href="/cards/{esc(cid)}/">{esc(name)}</a>'
        f'<div class="product-meta">{esc(meta)}</div>'
        f'<div class="card-actions">'
        f'<a class="btn-affiliate btn-buy-new" href="{esc(nu)}" target="_blank" '
        f'rel="nofollow noopener sponsored" data-out {out_attrs(nu, card)}>{esc(nl)} →</a>'
        f'<a class="btn-affiliate btn-buy-used" href="{esc(uu)}" target="_blank" '
        f'rel="nofollow noopener sponsored" data-out {out_attrs(uu, card)}>{esc(ul)} →</a>'
        f'</div></div></div>')


def brand_jsonld(brand, canonical):
    """CollectionPage + ItemList of the brand's products (name + card URL)."""
    items = [
        {"@type": "ListItem", "position": i + 1,
         "url": f"{BASE_URL}/cards/{c['card_id']}/",
         "name": card_name(c)}
        for i, c in enumerate(brand["cards"])
    ]
    doc = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": f"{brand['display']} — reviewed camera gear",
        "url": canonical,
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": BASE_URL + "/"},
        "mainEntity": {"@type": "ItemList", "numberOfItems": len(items),
                       "itemListElement": items},
    }
    return json.dumps(doc, indent=2)


def render_brand_page(brand):
    disp = brand["display"]
    slug = brand["slug"]
    n = brand["count"]
    canonical = f"{BASE_URL}/brands/{slug}/"
    phrase = _brand_category_phrase(brand)
    title = f"{disp} {phrase} — {n} reviewed on the evidence | AskMaddi"
    meta_desc = (
        f"Every {disp} product AskMaddi has synthesized independent reviews for "
        f"— {n} {phrase}, grouped by type, each with claim-level reviewer "
        f"sentiment and sourced evidence. We aggregate others' assessments; we "
        f"don't rate.")
    intro = (
        f"Every {esc(disp)} product AskMaddi has synthesized independent reviews "
        f"for, grouped by type. Each links to its full card — claim-level "
        f"sentiment on concrete axes, every claim attributed. We present the "
        f"evidence and let you decide; we don't crown a winner.")

    sections = []
    for label, cat_key, cat_cards in _brand_category_sections(brand):
        grid = "".join(_brand_teaser_card(c) for c in cat_cards)
        anchor = cat_key if cat_key != "_other" else "other"
        sections.append(
            f'<section class="brand-cat" id="{esc(anchor)}">'
            f'<h2 class="brand-cat-head">{esc(label)} ({len(cat_cards)})</h2>'
            f'<div class="card-grid">{grid}</div></section>')
    sections_html = "\n".join(sections)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta property="og:title" content="{esc(disp)} gear — AskMaddi">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:type" content="website">
  <meta property="og:url" content="{esc(canonical)}">
  <meta property="og:site_name" content="{SITE_NAME}">
  <script type="application/ld+json">
{brand_jsonld(brand, canonical)}
  </script>
  <link rel="icon" type="image/png" href="/images/logo.png">
  <link rel="stylesheet" href="/css/maddi.css">
  <link rel="stylesheet" href="/css/cards-detail.css">
  <style>{_BRAND_CSS}</style>
{cf_beacon_tag()}</head>
<body data-page="brand">
  <div class="affiliate-disclosure-bar">Disclosure: We earn a commission when you buy through links on this page, at no cost to you.</div>
  <div class="container">
    <header class="header-compact">
      <a href="/" class="logo-title"><img src="/images/logo.png" alt="AskMaddi" class="site-logo">AskMaddi</a>
      <div class="search-box">
        <input type="text" id="detail-search-input" placeholder="Search a product…" onkeydown="if(event.key==='Enter')document.getElementById('detail-search-button').click()">
        <button id="detail-search-button" onclick="location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)">Ask Maddi</button>
      </div>
    </header>

    <article class="card-detail">
      <a class="brand-backlink" href="/brands/">← All brands</a>
      <section class="brand-hero">
        <h1>{esc(disp)} — {n} reviewed</h1>
        <p class="brand-intro">{intro}</p>
      </section>
      {sections_html}
    </article>

    <footer class="card-footer">
      <a href="/">← Back to AskMaddi</a>
      <span>·</span>
      <a href="/brands/">All brands</a>
      <span>·</span>
      <a href="/method/">Our method</a>
    </footer>
  </div>
  <script src="/js/beacon.js" defer></script>
  <script src="/js/deals-badge.js" defer></script>
</body>
</html>
"""


def render_brands_index(brands):
    canonical = f"{BASE_URL}/brands/"
    n = len(brands)
    title = f"Browse camera gear by brand — {n} brands | AskMaddi"
    meta_desc = (
        f"Browse AskMaddi's reviewed camera gear by brand — {n} brands, from "
        f"Canon and Sony to Leica and Hasselblad. Claim-level reviewer sentiment "
        f"and sourced evidence on every product. We synthesize reviews; we don't "
        f"rate.")
    intro = ("Browse the catalogue by maker. Every brand page collects that "
             "maker's reviewed gear, grouped by type, each with the sourced "
             "reviewer evidence behind it.")

    tiles = []
    for b in brands:
        parts = [f"{len(cs)} "
                 f"{BRAND_CATEGORY_SINGULAR[lbl] if len(cs) == 1 else lbl.lower()}"
                 for lbl, _c, cs in _brand_category_sections(b)]
        breakdown = " · ".join(parts)
        tiles.append(
            f'<a class="brand-tile" href="/brands/{esc(b["slug"])}/">'
            f'<div class="brand-name">{esc(b["display"])}</div>'
            f'<div class="brand-count">{b["count"]} '
            f'{"product" if b["count"] == 1 else "products"}</div>'
            f'<div class="brand-breakdown">{esc(breakdown)}</div></a>')
    tiles_html = "".join(tiles)

    items = [
        {"@type": "ListItem", "position": i + 1,
         "url": f"{BASE_URL}/brands/{b['slug']}/", "name": b["display"]}
        for i, b in enumerate(brands)
    ]
    jsonld = json.dumps({
        "@context": "https://schema.org", "@type": "CollectionPage",
        "name": "Camera gear by brand", "url": canonical,
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": BASE_URL + "/"},
        "mainEntity": {"@type": "ItemList", "numberOfItems": len(items),
                       "itemListElement": items},
    }, indent=2)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta property="og:title" content="Browse camera gear by brand — AskMaddi">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:type" content="website">
  <meta property="og:url" content="{esc(canonical)}">
  <meta property="og:site_name" content="{SITE_NAME}">
  <script type="application/ld+json">
{jsonld}
  </script>
  <link rel="icon" type="image/png" href="/images/logo.png">
  <link rel="stylesheet" href="/css/maddi.css">
  <link rel="stylesheet" href="/css/cards-detail.css">
  <style>{_BRAND_CSS}</style>
{cf_beacon_tag()}</head>
<body data-page="brands-index">
  <div class="affiliate-disclosure-bar">Disclosure: We earn a commission when you buy through links on this page, at no cost to you.</div>
  <div class="container">
    <header class="header-compact">
      <a href="/" class="logo-title"><img src="/images/logo.png" alt="AskMaddi" class="site-logo">AskMaddi</a>
      <div class="search-box">
        <input type="text" id="detail-search-input" placeholder="Search a product…" onkeydown="if(event.key==='Enter')document.getElementById('detail-search-button').click()">
        <button id="detail-search-button" onclick="location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)">Ask Maddi</button>
      </div>
    </header>

    <article class="card-detail">
      <section class="brand-hero">
        <h1>Browse by brand</h1>
        <p class="brand-intro">{intro}</p>
      </section>
      <div class="brand-index-grid">{tiles_html}</div>
    </article>

    <footer class="card-footer">
      <a href="/">← Back to AskMaddi</a>
      <span>·</span>
      <a href="/method/">Our method</a>
      <span>·</span>
      <a href="/why.html">Why AskMaddi</a>
    </footer>
  </div>
  <script src="/js/beacon.js" defer></script>
  <script src="/js/deals-badge.js" defer></script>
</body>
</html>
"""


_BADGE_TOOL_CSS = (
    ".badge-tool{max-width:640px;margin:0 auto}"
    ".badge-tool label{display:block;font-weight:600;margin:14px 0 6px}"
    ".badge-tool select{width:100%;padding:9px 10px;border:1px solid #d9dce1;"
    "border-radius:8px;font-size:15px;background:#fff}"
    ".badge-preview{margin:18px 0;padding:22px;border:1px dashed #cfd3d8;"
    "border-radius:10px;display:flex;justify-content:center;background:#f7f8fa}"
    ".badge-code{width:100%;min-height:120px;padding:10px;border:1px solid #d9dce1;"
    "border-radius:8px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;"
    "font-size:12px;line-height:1.5;white-space:pre-wrap;word-break:break-all}"
    ".badge-copy{margin-top:10px;padding:10px 18px;border:0;border-radius:8px;"
    "background:#1a1d21;color:#fff;font-size:14px;font-weight:600;cursor:pointer}"
    ".badge-copy:hover{background:#000}"
    ".badge-how{margin-top:26px;color:#4a4f56;font-size:14px;line-height:1.6}"
)


def render_review_badge_page(cards):
    """/review-badge.html — the passive BACKLINK ENGINE (embed-widget sell page).

    Partners pick a product + theme and copy a self-contained, inline-styled,
    FOLLOWABLE anchor they paste on their own review / blog / forum post. Every
    install is an authority link back to the matching card — the off-page lever a
    young domain needs. Zero infra, zero cost, no account: pure static HTML + JS,
    card data inlined at build time (no runtime fetch / CORS). Indexable + sitemap-
    listed so it also ranks for 'review badge / embed' intent."""
    rows = []
    for c in cards:
        te = teaser_entry(c)
        rows.append({"id": te["card_id"], "name": te["display_name"],
                     "count": te.get("source_count") or 0})
    rows.sort(key=lambda r: r["name"].lower())
    cards_js = json.dumps(rows, ensure_ascii=False)
    canonical = f"{BASE_URL}/review-badge.html"
    title = "Free review badge — embed a neutral AskMaddi synthesis | AskMaddi"
    meta_desc = ("Add a free AskMaddi review badge to your site: a neutral, sourced "
                 "synthesis link for any camera or lens, drawn from dozens of "
                 "independent reviews. One line of HTML, no account, no cost.")
    jsonld = json.dumps({
        "@context": "https://schema.org", "@type": "WebPage",
        "name": "AskMaddi review badge", "url": canonical,
        "description": meta_desc,
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": BASE_URL + "/"},
    }, indent=2)

    tpl = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>__TITLE__</title>
  <meta name="description" content="__DESC__">
  <link rel="canonical" href="__CANONICAL__">
  <meta property="og:title" content="Free AskMaddi review badge">
  <meta property="og:description" content="__DESC__">
  <meta property="og:type" content="website">
  <meta property="og:url" content="__CANONICAL__">
  <meta property="og:site_name" content="__SITE__">
  <script type="application/ld+json">
__JSONLD__
  </script>
  <link rel="icon" type="image/png" href="/images/logo.png">
  <link rel="stylesheet" href="/css/maddi.css">
  <link rel="stylesheet" href="/css/cards-detail.css">
  <style>__CSS__</style>
__BEACON__</head>
<body data-page="review-badge">
  <div class="affiliate-disclosure-bar">Disclosure: We earn a commission when you buy through links on this page, at no cost to you.</div>
  <div class="container">
    <header class="header-compact">
      <a href="/" class="logo-title"><img src="/images/logo.png" alt="AskMaddi" class="site-logo">AskMaddi</a>
      <div class="search-box">
        <input type="text" id="detail-search-input" placeholder="Search a product…" onkeydown="if(event.key==='Enter')document.getElementById('detail-search-button').click()">
        <button id="detail-search-button" onclick="location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)">Ask Maddi</button>
      </div>
    </header>

    <article class="card-detail">
      <section class="brand-hero">
        <h1>Add a free review badge to your site</h1>
        <p class="brand-intro">A small, neutral badge that links to AskMaddi's sourced
        synthesis for any camera or lens — what dozens of independent reviews actually
        said, with every claim attributed. Drop it next to your own review as a credibility
        reference. Free, no account, one line of HTML.</p>
      </section>

      <div class="badge-tool">
        <label for="bcard">Product</label>
        <select id="bcard"></select>
        <label for="btheme">Theme</label>
        <select id="btheme">
          <option value="light">Light</option>
          <option value="dark">Dark</option>
        </select>

        <div class="badge-preview" id="bprev"></div>

        <label for="bcode">Copy this HTML and paste it where you want the badge:</label>
        <textarea class="badge-code" id="bcode" readonly></textarea>
        <button class="badge-copy" id="bcopy" type="button">Copy HTML</button>

        <div class="badge-how">
          <p><strong>How it works:</strong> paste the HTML anywhere on your page. The badge
          links to the neutral AskMaddi card for that product. The link is a normal,
          followable link — no tricks, no nofollow. We don't track your visitors and
          there's nothing to install.</p>
        </div>
      </div>
    </article>

    <footer class="card-footer">
      <a href="/">← Back to AskMaddi</a>
      <span>·</span>
      <a href="/brands/">Browse by brand</a>
      <span>·</span>
      <a href="/method/">Our method</a>
    </footer>
  </div>

  <script>
  (function(){
    var CARDS = __CARDS__;
    var BASE = "__BASE__";
    function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
    function buildSnippet(id,name,count,theme){
      var dark = theme==='dark';
      var bg = dark?'#1a1d21':'#ffffff', fg = dark?'#f2f4f7':'#1a1d21';
      var sub = dark?'#9aa0a6':'#5b6168', bd = dark?'#343a40':'#d9dce1';
      var url = BASE+'/cards/'+id+'/?utm_source=review_badge&utm_medium=embed';
      var line = 'Synthesized from '+count+' independent review'+(count==1?'':'s')+' · AskMaddi';
      return '<a href="'+url+'" target="_blank" rel="noopener" '+
        'style="display:inline-flex;align-items:center;gap:10px;max-width:360px;'+
        'padding:10px 14px;border:1px solid '+bd+';border-radius:10px;background:'+bg+';'+
        'color:'+fg+';font:14px/1.3 -apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;'+
        'text-decoration:none;box-sizing:border-box;">'+
        '<img src="'+BASE+'/images/logo.png" alt="AskMaddi" width="28" height="28" '+
        'style="border-radius:6px;flex:none;">'+
        '<span style="display:flex;flex-direction:column;">'+
        '<strong style="font-weight:600;">'+esc(name)+'</strong>'+
        '<span style="color:'+sub+';font-size:12px;">'+esc(line)+'</span>'+
        '</span></a>';
    }
    var sel=document.getElementById('bcard'), th=document.getElementById('btheme');
    var prev=document.getElementById('bprev'), code=document.getElementById('bcode');
    CARDS.forEach(function(c,i){var o=document.createElement('option');o.value=i;o.textContent=c.name;sel.appendChild(o);});
    function render(){
      var c=CARDS[sel.value||0]; if(!c)return;
      var html=buildSnippet(c.id,c.name,c.count,th.value);
      prev.innerHTML=html; code.value=html;
    }
    sel.addEventListener('change',render); th.addEventListener('change',render);
    document.getElementById('bcopy').addEventListener('click',function(){
      code.select();
      try{navigator.clipboard.writeText(code.value);}catch(e){document.execCommand('copy');}
      this.textContent='Copied!'; var b=this; setTimeout(function(){b.textContent='Copy HTML';},1500);
    });
    render();
  })();
  </script>
</body>
</html>
"""
    return (tpl.replace("__TITLE__", esc(title))
               .replace("__DESC__", esc(meta_desc))
               .replace("__CANONICAL__", canonical)
               .replace("__SITE__", esc(SITE_NAME))
               .replace("__JSONLD__", jsonld)
               .replace("__CSS__", _BADGE_TOOL_CSS)
               .replace("__CARDS__", cards_js)
               .replace("__BEACON__", cf_beacon_tag())
               .replace("__BASE__", BASE_URL))


def write_brand_pages(out_dir, cards):
    """Emit /brands/<slug>/index.html for every brand + /brands/index.html.
    Returns the list of brand dicts (for sitemap wiring)."""
    brands = collect_brands(cards)
    out = Path(out_dir)
    for b in brands:
        bdir = out / "brands" / b["slug"]
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "index.html").write_text(render_brand_page(b), encoding="utf-8")
    idx = out / "brands"
    idx.mkdir(parents=True, exist_ok=True)
    (idx / "index.html").write_text(render_brands_index(brands), encoding="utf-8")
    return brands


def _guide_gear_noun(guide):
    return "Lenses" if guide.get("applies_to") == ["lens"] else "Cameras"


def render_guides_index(guides):
    """The /gear-for/ hub — a friendly browse landing for every use-case guide.
    Reuses the brand-index tile styling. Voice: present fit, never rate."""
    canonical = f"{BASE_URL}/gear-for/"
    n = len(guides)
    title = f"Gear guides by use case — {n} sourced guides | AskMaddi"
    meta_desc = (
        f"Pick what you shoot — {n} AskMaddi gear guides (astrophotography, "
        f"wildlife, street, real estate and more), each showing the cameras or "
        f"lenses that fit, ranked by reviewer evidence. We synthesize reviews; we "
        f"don't rate.")
    intro = ("Pick what you shoot. Each guide shows the gear that fits the job — "
             "ordered by the reviewer evidence behind it, not by our opinion. "
             "We chart the terrain; you decide.")
    # Sort so a use-case's cameras + lenses sit together; real-estate leads.
    def _key(g):
        d = (g.get("display_name") or g.get("id") or "").lower()
        return (0 if "real estate" in d or "architecture" in d else 1, d,
                0 if _guide_gear_noun(g) == "Cameras" else 1)
    tiles = []
    for g in sorted(guides, key=_key):
        gid = g.get("id")
        if not gid:
            continue
        nm = f"{_guide_gear_noun(g)} for {g.get('display_name') or gid}"
        cnt = len(g.get("ranked", []))
        tiles.append(
            f'<a class="brand-tile" href="/gear-for/{esc(gid)}/">'
            f'<div class="brand-name">{esc(nm)}</div>'
            f'<div class="brand-count">{cnt} ranked</div>'
            f'<div class="brand-breakdown">by reviewer evidence</div></a>')
    tiles_html = "".join(tiles)
    items = [{"@type": "ListItem", "position": i + 1,
              "url": f"{BASE_URL}/gear-for/{g['id']}/",
              "name": f"{_guide_gear_noun(g)} for {g.get('display_name') or g['id']}"}
             for i, g in enumerate(sorted(guides, key=_key)) if g.get("id")]
    jsonld = json.dumps({
        "@context": "https://schema.org", "@type": "CollectionPage",
        "name": "Gear guides by use case", "url": canonical,
        "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": BASE_URL + "/"},
        "mainEntity": {"@type": "ItemList", "numberOfItems": len(items),
                       "itemListElement": items},
    }, indent=2)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{esc(canonical)}">
  <meta property="og:title" content="Gear guides by use case — AskMaddi">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:type" content="website">
  <meta property="og:url" content="{esc(canonical)}">
  <meta property="og:site_name" content="{SITE_NAME}">
  <script type="application/ld+json">
{jsonld}
  </script>
  <link rel="icon" type="image/png" href="/images/logo.png">
  <link rel="stylesheet" href="/css/maddi.css">
  <link rel="stylesheet" href="/css/cards-detail.css">
  <style>{_BRAND_CSS}</style>
{cf_beacon_tag()}</head>
<body data-page="guides-index">
  <div class="affiliate-disclosure-bar">Disclosure: We earn a commission when you buy through links on this page, at no cost to you.</div>
  <div class="container">
    <header class="header-compact">
      <a href="/" class="logo-title"><img src="/images/logo.png" alt="AskMaddi" class="site-logo">AskMaddi</a>
      <div class="search-box">
        <input type="text" id="detail-search-input" placeholder="Search a product…" onkeydown="if(event.key==='Enter')document.getElementById('detail-search-button').click()">
        <button id="detail-search-button" onclick="location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)">Ask Maddi</button>
      </div>
    </header>

    <article class="card-detail">
      <section class="brand-hero">
        <h1>Gear guides by use case</h1>
        <p class="brand-intro">{intro}</p>
      </section>
      <div class="brand-index-grid">{tiles_html}</div>
    </article>

    <footer class="card-footer">
      <a href="/">← Back to AskMaddi</a>
      <span>·</span>
      <a href="/method/">Our method</a>
      <span>·</span>
      <a href="/why.html">Why AskMaddi</a>
    </footer>
  </div>
  <script src="/js/beacon.js" defer></script>
  <script src="/js/deals-badge.js" defer></script>
</body>
</html>
"""


def write_guides_hub(out_dir, guides):
    """Emit /gear-for/index.html — the guides browse hub. Returns True if written."""
    if not guides:
        return False
    idx = Path(out_dir) / "gear-for"
    idx.mkdir(parents=True, exist_ok=True)
    (idx / "index.html").write_text(render_guides_index(guides), encoding="utf-8")
    return True


def main():
    ap = argparse.ArgumentParser(description="Generate AskMaddi card detail pages.")
    ap.add_argument("--card", help="Path to a single card JSON.")
    ap.add_argument("--cards-dir", help="Directory of card JSONs (*.json).")
    ap.add_argument("--output-dir", default="browser", help="Output root (default: browser/).")
    ap.add_argument("--manifest", action="store_true", help="Also regenerate cards-manifest.json.")
    ap.add_argument("--sitemap", action="store_true", help="Also regenerate sitemap.xml.")
    ap.add_argument("--image-url", help="Fallback product image URL when the card carries none "
                                        "(single-card builds only; card fields take precedence).")
    ap.add_argument("--guides-dir", help="Directory of use-case guide artifacts (*.json) to "
                                         "render at /gear-for/<id>/ (spec: maddi-use-case-guides).")
    args = ap.parse_args()

    if not args.card and not args.cards_dir:
        ap.error("provide --card or --cards-dir")

    # ─── Clobber guard (2026-07-09 decision; in code 2026-07-15) ─────────────
    # cards-manifest.json and sitemap.xml are WHOLE-FILE outputs regenerated
    # from only the cards loaded THIS run. Composed with --card that means
    # "replace the site's entire grid/sitemap with this one card" — which is
    # never the intent and shrank the live homepage to a single card on the
    # gate's first real publish (7/03). Publishing a single card correctly is
    # admit-to-corpus THEN full --cards-dir rebuild (admin_surface.
    # build_site_runner does exactly this). Fail loud with the recipe.
    if args.card and (args.manifest or args.sitemap):
        ap.error(
            "--manifest/--sitemap regenerate WHOLE files from only the cards "
            "loaded this run; composed with --card they would replace the "
            "entire grid/sitemap with one entry. Use --cards-dir for "
            "manifest/sitemap builds. To publish one card: admit it into the "
            "corpus dir first, then rebuild with "
            "--cards-dir <corpus> --manifest --sitemap."
        )

    out = Path(args.output_dir)
    cards = load_cards(args)
    if not cards:
        print("No cards found.", file=sys.stderr)
        return 1
    apply_asin_registry(cards)
    apply_ebay_epid_registry(cards)
    apply_spine_gtins(cards)
    apply_spine_aliases(cards, whole_corpus=bool(args.cards_dir))
    apply_hero_registry(cards)
    apply_selfhost_registry(cards)   # de-eBay floor; clean hero above already won
    apply_on_sale_registry(cards)
    apply_deals_overlay(cards, Path(args.output_dir) / "deals" / "live.json")

    written = []

    # \u2500\u2500 Surfaces precompute (whole-corpus builds only) \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
    # Load guides + generate the 3 derived surfaces UP FRONT so the card loop can
    # link each card to the guides it's ranked in AND to its own divergence/spec/
    # fit pages (Phase B inbound authority). Also yields the surface URLs for the
    # sitemap. Single --card publish: stays empty; card gets the links at the next
    # nightly whole-corpus rebuild. Additive \u2014 never rewrites a card page.
    guides = load_guides(args.guides_dir) if args.guides_dir else []
    if args.cards_dir:
        # Whole-corpus only: a single --card build holds one card, and pruning
        # against it would empty every guide.
        guides = prune_guides_to_cards(guides, {c["card_id"] for c in cards})
    surface_urls = []
    surface_map = {}
    guide_bands = {}
    if args.cards_dir:
        def _surface_urls(items):
            urls = []
            for it in items:
                s = str(it)
                if "://" in s:
                    urls.append(s if s.endswith("/") else s + "/")
                else:
                    rel = Path(s).resolve().relative_to(out.resolve()).parent
                    urls.append(f"{BASE_URL}/{rel.as_posix()}/")
            return urls

        def _cid_of(item):
            s = str(item).rstrip("/")
            if s.endswith("index.html"):
                s = s[:-len("index.html")].rstrip("/")
            return s.rsplit("/", 1)[-1]
        import build_divergence_pages as _div
        import build_spec_qa_pages as _sq
        import build_usecase_fit_pages as _uf
        import build_price_band_pages as _pb
        import build_axis_pages as _ax
        _dp = _div.build_pages(cards, str(out), BASE_URL)
        _sp = _sq.build_pages(cards, str(out), BASE_URL)
        _fp = _uf.build_pages(cards, guides, str(out), BASE_URL)
        # Per-axis micro-pages (/aspect/<cid>/<axis>/), evidence-gated. Returns
        # absolute URLs; the per-card aspect list for the card→aspect inbound
        # link is derived from the URL shape below.
        _ap = _ax.build_pages(cards, str(out), BASE_URL)
        # Price-banded lists ("[category|guide] under $X"). Derived from pricing
        # the corpus already carries + the guide artifacts already loaded, so a
        # newly-built/priced card auto-appears in its bands on this whole-corpus
        # run — no per-card sorting step. Returns absolute URLs already.
        _pb_urls = _pb.build_pages(cards, guides, str(out), BASE_URL)
        n_skip = mark_google_skip(out)
        print(f"  \u2713 googlebot noindex \u2192 {n_skip} spin-off page(s) tagged")
        surface_urls = (_surface_urls(_dp) + _surface_urls(_sp)
                        + _surface_urls(_fp) + list(_pb_urls) + list(_ap))
        # guide → which price-bands actually got a page, for the guide→band
        # cross-link. Guide×band slugs carry "-for-" (cameras-FOR-wildlife-under-N);
        # category slugs (cameras-under-N) do not, so they're excluded.
        for u in _pb_urls:
            slug = u.rstrip("/").rsplit("/", 1)[-1]
            if "-for-" in slug and "-under-" in slug:
                _g, _b = slug.rsplit("-under-", 1)
                if _b.isdigit():
                    guide_bands.setdefault(_g, []).append(int(_b))
        _div_ids = {_cid_of(x) for x in _dp}
        _spec_ids = {_cid_of(x) for x in _sp}
        _fit_ids = {_cid_of(x) for x in _fp}
        # aspect URLs are /aspect/<cid>/<axis>/ — group axis_ids per card for the
        # card→aspect inbound link ("Reviewer takes").
        _aspect_by_cid = {}
        for u in _ap:
            parts = u.rstrip("/").split("/")
            if len(parts) >= 2:
                _aspect_by_cid.setdefault(parts[-2], []).append(parts[-1])
        for _c in cards:
            _cid = _c["card_id"]
            surface_map[_cid] = {
                "guides": [g for g in guides
                           if any(r.get("card_id") == _cid for r in g.get("ranked", []))],
                "divergence": _cid in _div_ids,
                "specs": _cid in _spec_ids,
                "fit": _cid in _fit_ids,
                "aspects": sorted(_aspect_by_cid.get(_cid, [])),
            }
        written += [str(out / "where-they-split"), str(out / "specs"),
                    str(out / "fit"), str(out / "under"), str(out / "aspect")]
        print(f"  \u2713 surfaces \u2192 divergence {len(_dp)}, spec-Q&A {len(_sp)}, "
              f"use-case-fit {len(_fp)}, price-band {len(_pb_urls)}, "
              f"aspect {len(_ap)} page(s)")

    for card in cards:
        cid = card["card_id"]
        page_dir = out / "cards" / cid
        page_dir.mkdir(parents=True, exist_ok=True)
        page = page_dir / "index.html"
        page.write_text(render_page(card, image_url=args.image_url,
                                    surface_map=surface_map), encoding="utf-8")
        written.append(str(page))
        print(f"  \u2713 {cid} \u2192 {page}")

    if args.guides_dir:
        cards_by_id = {c["card_id"]: c for c in cards}
        for guide in guides:
            gid = guide.get("id")
            if not gid:
                print("  ! guide missing 'id', skipped", file=sys.stderr)
                continue
            gdir = out / "gear-for" / gid
            gdir.mkdir(parents=True, exist_ok=True)
            gpage = gdir / "index.html"
            gpage.write_text(render_guide(guide, cards_by_id,
                                          bands=guide_bands.get(gid)), encoding="utf-8")
            written.append(str(gpage))
            c = guide.get("counts", {})
            print(f"  ✓ guide {gid} → {gpage} "
                  f"({c.get('ranked', 0)} ranked, {c.get('excluded', 0)} excluded, "
                  f"{c.get('pending_backfill', 0)} pending)")
        # Guides browse hub (/gear-for/) — the top-level discovery page linking
        # every guide, so they are reachable from the homepage browse-nav.
        if write_guides_hub(out, guides):
            written.append(str(out / "gear-for" / "index.html"))
            print(f"  ✓ guides hub → {out}/gear-for/ ({len(guides)} guides)")

    # Brand landing pages: derived whole-corpus IA. Built on --cards-dir runs
    # (never a single --card build, which would emit just one brand's page).
    brands = []
    vs_slugs = []
    if args.cards_dir:
        brands = write_brand_pages(out, cards)
        written.append(str(out / "brands"))
        print(f"  ✓ brands → {out}/brands/ "
              f"({len(brands)} brand page(s) + index)")

        # Curated '<A> vs <B>' comparison pages. Lazy import to avoid the
        # circular (build_vs_pages imports build_site). Reads the ratified seed
        # data/vs_pairs.json; renders each grounded side-by-side into browser/vs/
        # so every existing whole-corpus build path (crons, admin publish) gets
        # them and they land in the sitemap below.
        import build_vs_pages as _vs
        vs_slugs, vs_skipped, vs_mode = _vs.build_pages(cards, out / "vs")
        written.append(str(out / "vs"))
        print(f"  ✓ vs-pages [{vs_mode}] → {out}/vs/ ({len(vs_slugs)} page(s))")
        for a_id, b_id, why in vs_skipped:
            print(f"    ! skipped {a_id} vs {b_id}: {why}", file=sys.stderr)
        # Embed/backlink badge sell page — the passive BACKLINK ENGINE. A self-
        # contained, inline-styled, FOLLOWABLE anchor partners paste on their own
        # sites; every install is an authority link back. Zero infra / cost.
        bpath = out / "review-badge.html"
        bpath.write_text(render_review_badge_page(cards), encoding="utf-8")
        written.append(str(bpath))
        print(f"  ✓ review-badge → {bpath} (embed backlink sell page, {len(cards)} cards)")
        # (The 3 long-tail surfaces are generated in the precompute block above,
        # before the card loop, so cards can link to them — surface_urls set there.)

    if args.manifest:
        manifest = {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "cards": [teaser_entry(c) for c in order_cards_for_grid(cards)],
            "guides": guide_search_entries(guides),
        }
        mpath = out / "cards-manifest.json"
        mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(f"  \u2713 manifest \u2192 {mpath} ({len(cards)} cards)")

        # Homepage recent-cards SSR list rides the manifest flag: same whole-
        # corpus semantics and the same --card clobber guard above.
        ipath = inject_recent_cards(out, cards)
        if ipath:
            print(f"  \u2713 recent-cards \u2192 {ipath} "
                  f"({min(RECENT_CARDS_LIMIT, len(cards))} links)")

    if args.sitemap:
        spath = write_sitemap(out, cards, guides=guides, brands=brands,
                              vs_slugs=vs_slugs, surface_urls=surface_urls,
                              deals_live=live_deal_count(out) > 0)
        print(f"  \u2713 sitemap \u2192 {spath} ({len(cards)} card urls + {len(guides)} guide urls "
              f"+ {len(brands)} brand urls + {len(vs_slugs)} vs urls "
              f"+ {len(surface_urls)} surface urls + {len(SITEMAP_STATIC_PAGES)} static)")
        # llms.txt rides the sitemap flag deliberately: identical whole-file
        # semantics (regenerated from the cards loaded THIS run), so it gets
        # the same --card clobber guard for free and no caller can rebuild
        # one without the other drifting.
        lpath = write_llms_txt(out, cards, guides=guides)
        print(f"  \u2713 llms.txt \u2192 {lpath} ({len(cards)} cards + {len(guides)} guides)")

    print(f"\nDone. {len(written)} card page(s) written.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

