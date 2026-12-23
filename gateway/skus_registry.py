"""
skus.json registry writer — eBay-resolved canonical identity layer.
===================================================================
Demand-factory Stage 1 (maddi-skus-registry spec). Holds eBay-resolved
canonical identity ALONGSIDE the editorial contamination registry, bridged by
a `contamination_key` field — it does NOT subsume editorial judgment
(decision #1). One entry per card slug; lossless identity from resolve()
(decision #2).

The writer is the primitive both the back-fill tool and the future
/ebay/resolve route call. Per decision #3 it is:
  - idempotent      same tapped item twice -> no fork, no double-write
  - atomic-write    temp file + os.replace, never a half-written registry
  - concurrency-tolerant   last-write-wins; two near-simultaneous resolves of
                           one SKU converge to one entry
Internal join key is `epid or slug` (locked slug-rule decision): epid is the
preferred machine key but can be null, so slug is the universal fallback.

skus.json lives at askmaddi-prod data/skus.json, beside data/cards/.
"""
import json
import os
import re
import tempfile
import time
from pathlib import Path

SKUS_PATH = Path(__file__).parent.parent / 'data' / 'skus.json'
SCHEMA_VERSION = '0.1.0'


def _empty_registry():
    return {
        '_description': (
            'eBay-resolved canonical identity layer. Bridges to the editorial '
            'contamination registry via contamination_key; does not subsume it.'
        ),
        'version': SCHEMA_VERSION,
        'as_of': time.strftime('%Y-%m-%d', time.gmtime()),
        'skus': {},
    }


def load_registry(path=SKUS_PATH):
    """Return the registry dict, or a fresh empty one if absent.

    Tolerant of a missing file (first run) but not of a corrupt one — a
    malformed skus.json is a real error the caller should see, not silently
    overwrite.
    """
    path = Path(path)
    if not path.exists():
        return _empty_registry()
    return json.loads(path.read_text(encoding='utf-8'))


def _atomic_write(registry, path=SKUS_PATH):
    """Write registry to `path` atomically (temp in same dir + os.replace),
    GROUP-READABLE.

    Same-directory temp guarantees os.replace is a same-filesystem rename
    (atomic), so a reader never observes a half-written file.

    CROSS-USER READ (found live 2026-07-15, canon-r6/r5 imageless cards):
    since images-on-spine step 4 (2026-07-09), factory builds running as
    phantomops READ this store via build_card --spine. mkstemp creates temps
    0600 and os.replace carries that mode onto the store, so any full rewrite
    by askmaddi (upsert, set_gtin, set_override, set_image_catalog) strips
    phantomops's read — and build_card's missing-spine path degrades
    SILENTLY to pre-spine cards (no image, no subcategory, no display_name).
    The 16:46Z image-sweep commit did exactly this. fchmod 0o640 keeps the
    store group-readable across every rewrite (the data/ dir's setgid bit
    keeps it in the pipeline group); group WRITE stays off — the spine is
    written by askmaddi alone, and that half of the old assumption still
    holds. Same class as work_queue's 0664 fix, one seam over.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.skus-', suffix='.tmp')
    try:
        os.fchmod(fd, 0o640)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(registry, fh, indent=2, ensure_ascii=False)
            fh.write('\n')
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ── Substrate shape accessors (Axis A/B, migration-tolerant) ───────────────
#
# The substrate migration hoists identity.gtin -> entry.gtin (Axis A anchor),
# identity.{epid,legacy_item_id} -> marketplace_ids.*, category -> facet, and
# identity.ebay_category_id -> marketplace_categories.* (spec:
# maddi-product-substrate, migration note). These accessors read the NEW shape
# first and fall back to the old one, so every reader stays correct across the
# pull-lag window and over a mixed registry (new-shape mints landing before
# migrate_substrate.py runs on the box). WRITERS are strictly new-shape; only
# reads tolerate both. Once the live spine is migrated and verified, the
# fallbacks are dead code that can be retired in a later cleanup.

def get_gtin(entry):
    """The Axis A identity anchor. New shape: entry.gtin; old: identity.gtin."""
    if 'gtin' in entry:
        return entry.get('gtin')
    return (entry.get('identity') or {}).get('gtin')


def get_facet(entry):
    """The authored role vocab (body/lens/support/...). New: facet; old: category."""
    if 'facet' in entry:
        return entry.get('facet')
    return entry.get('category')


def get_marketplace_id(entry, key):
    """A marketplace identity shadow. `key` in {'ebay_epid',
    'ebay_legacy_item_id', 'amazon_asin'}. Old-shape fallback maps to the
    identity-block names (epid / legacy_item_id) or affiliate.amazon_asin."""
    mids = entry.get('marketplace_ids')
    if isinstance(mids, dict):
        return mids.get(key)
    if key == 'amazon_asin':
        return (entry.get('affiliate') or {}).get('amazon_asin')
    old = {'ebay_epid': 'epid', 'ebay_legacy_item_id': 'legacy_item_id'}[key]
    return (entry.get('identity') or {}).get(old)


def get_marketplace_category(entry, key='ebay_category_id'):
    """A marketplace classification shadow (Axis B demoted evidence)."""
    mcats = entry.get('marketplace_categories')
    if isinstance(mcats, dict):
        return mcats.get(key)
    return (entry.get('identity') or {}).get(key)


# Seller MPN placeholders — text sellers type into the MPN slot to mean "none".
# Treating these as identity FALSE-MERGES unrelated products (the live proof:
# DJI Avata 2 and DJI Mavic 4 Pro both carried 'Dose not apply', so an
# MPN-keyed dedup would collapse two different drones into one card). Normalised
# to alphanumeric-lower before the membership test, so punctuation/case/typo
# variants ('N/A', 'n.a.', 'Does Not Apply', the recurring 'Dose not apply'
# misspelling) all resolve to a placeholder and are dropped from identity.
# ONE set (2026-11-18): a second, shorter definition further down this module
# rebound the name at import, so the placeholders only this list carried
# ('nan', 'no', 'donotapply', 'notavailable', 'noapplicable') never applied -
# an MPN of 'NaN' or 'Not Available' read as a real part number. Union of both.
_MPN_PLACEHOLDERS = frozenset({
    '', 'na', 'nan', 'none', 'null', 'nil', 'no', 'notapplicable',
    'doesnotapply', 'dosenotapply', 'donotapply', 'unknown', 'unbranded',
    'generic', 'tbd', 'notavailable', 'noapplicable', 'nompn',
})


def _is_placeholder_mpn(mpn):
    """True if an MPN is a seller placeholder, not a real part number.

    The single arbiter of "is this MPN identity-bearing?" — used by
    `_same_identity`, `find_by_product_identity`, and (via import) resolve_sku's
    `_norm_mpn`, so the placeholder judgement is made in exactly one place."""
    norm = re.sub(r'[^a-z0-9]', '', str(mpn or '').lower())
    return norm in _MPN_PLACEHOLDERS


def _identity_mpn(entry):
    """The entry's MPN, or '' if absent OR a placeholder (never a join key)."""
    mpn = (entry.get('identity') or {}).get('mpn', '')
    return '' if _is_placeholder_mpn(mpn) else mpn


def _same_identity(a, b):
    """True if two entries carry the same canonical identity (idempotency check).

    Compares the stable identity keys — epid + legacy_item_id + mpn. price_seen
    and resolved_at are expected to drift between resolves of the same item and
    are NOT part of identity; comparing them would defeat idempotency. Reads
    through the substrate accessors so old-shape and new-shape entries of the
    same product compare equal (upsert stays idempotent across the migration).

    Placeholder MPNs are normalised to '' first (via _identity_mpn), so two
    entries that both carry 'Does Not Apply' do NOT get an accidental MPN match
    — they must still agree on epid + item_id, which distinct listings never do.
    """
    return (get_marketplace_id(a, 'ebay_epid') == get_marketplace_id(b, 'ebay_epid')
            and get_marketplace_id(a, 'ebay_legacy_item_id')
                == get_marketplace_id(b, 'ebay_legacy_item_id')
            and _identity_mpn(a) == _identity_mpn(b))


def find_by_product_identity(mpn=None, gtin=None, epid=None, *,
                             exclude_slug=None, registry=None, path=None):
    """Slugs of existing spine entries sharing a NON-placeholder PRODUCT identity.

    The cross-slug dedup key the same-slug rebind firewall cannot see: two
    different eBay LISTINGS (distinct legacy_item_ids) of the SAME product carry
    the same MPN / GTIN / epid. resolve_proposal mints one slug per novel title,
    so a resurrected dup ('DJI Avata 2 USA In Stock...' vs 'DJI Avata 2 Fly
    More...') slips slug-dedup and re-mints. This joins on product identity
    instead: any existing entry (other than exclude_slug) whose GTIN, MPN, or
    eBay epid matches a given non-placeholder id.

    Placeholder MPNs are never a join key (both sides normalised via
    _is_placeholder_mpn); empty GTIN/epid never match. Returns [] when the caller
    has no identity-bearing id to join on."""
    want_mpn = None if _is_placeholder_mpn(mpn) else _norm_join_mpn(mpn)
    want_gtin = re.sub(r'\D', '', str(gtin or '')) or None
    want_epid = (str(epid or '').strip() or None)
    if not (want_mpn or want_gtin or want_epid):
        return []
    reg = registry if registry is not None else load_registry(path or SKUS_PATH)
    hits = []
    for slug, e in (reg.get('skus') or {}).items():
        if slug == exclude_slug:
            continue
        e_mpn = _identity_mpn(e)
        e_mpn = _norm_join_mpn(e_mpn) if e_mpn else None
        e_gtin = re.sub(r'\D', '', str(get_gtin(e) or '')) or None
        e_epid = (str(get_marketplace_id(e, 'ebay_epid') or '').strip() or None)
        if ((want_mpn and e_mpn and want_mpn == e_mpn)
                or (want_gtin and e_gtin and want_gtin == e_gtin)
                or (want_epid and e_epid and want_epid == e_epid)):
            hits.append(slug)
    return hits


def _norm_join_mpn(x):
    """Alphanumeric-upper MPN for join comparison ('ILCE-7SM3' == 'ilce7sm3').
    Mirrors resolve_sku._norm_mpn's shape so both sides of a dedup compare equal;
    placeholder-stripping is the caller's job (via _is_placeholder_mpn)."""
    return re.sub(r'[^A-Z0-9]', '', str(x or '').upper())


# ── Contamination-join resolution (structural guard, 2026-08-27) ──────────────
#
# contamination.json lives in the phantom-ops workspace (the gateway box checks
# out both repos; the factory reaches build_card.py by the same route). Overridable
# via env so tests/sandbox never depend on the box layout — mirrors card_factory's
# DEFAULT_BUILD_CARD.
_CONTAMINATION_REL = Path(
    'phantom-ops/claude/workspace/aggregator-build/fixtures/manifests/contamination.json')
DEFAULT_CONTAMINATION_JSON = Path.home() / _CONTAMINATION_REL
# The box (2026-12-22): resolve_pass runs as `askmaddi`, whose home holds no
# phantom-ops checkout, so the home default alone was never found there and the
# mint gate failed open on every mint since 2026-08-27. The absolute path is the
# one tools/test_contamination_bridge.py already reads as `askmaddi`.
CONTAMINATION_CANDIDATES = (
    DEFAULT_CONTAMINATION_JSON,
    Path('/home/phantomops') / _CONTAMINATION_REL,
)


def _generic_key(name):
    """'<name>-generic' in the registry's slug form, or None for empty input.
    Mirrors build_card._generic_key so registration and build agree by construction."""
    if not name or not name.strip():
        return None
    slug = name.strip().lower().replace(' ', '-').replace('_', '-')
    return f'{slug}-generic'


def _load_contamination_products(contam_path=None):
    """The contamination.json `products` map, or None if unreadable — the resolver
    then FAILS OPEN (an infra hiccup must never block a live mint; the nightly
    registry_join_check bridge stays the backstop)."""
    named = contam_path or os.environ.get('ASKMADDI_CONTAMINATION_JSON')
    # A path someone named is the only one tried; the defaults are searched.
    for p in ((Path(named),) if named else CONTAMINATION_CANDIDATES):
        try:
            return json.loads(p.read_text(encoding='utf-8')).get('products', {})
        except (OSError, ValueError):
            continue
    return None


def contamination_same_product(key, *, contam_path=None):
    """The registry key that names the SAME product under another spelling, or
    None: same letters with different hyphens, or the same words reordered or
    repeated (dji-goggles-n3-goggles ~ dji-goggles-n3, 2026-12-23). None when
    `key` is itself in the registry, or the registry is unreadable.

    The near-match rule of phantom-ops registry_join_check.check(), whose
    reordered half gates every machine commit (test_no_token_reordered_keys).
    tools/test_contamination_bridge.py pins the two together.
    """
    products = _load_contamination_products(contam_path)
    if not key or not products or key in products:
        return None
    squash = lambda s: re.sub(r'[^a-z0-9]', '', s.lower())
    words = frozenset(key.split('-'))
    return (next((c for c in products if squash(c) == squash(key)), None)
            or next((c for c in products if frozenset(c.split('-')) == words), None))


def contamination_dead_end(key, vendor, facet, *, contam_path=None):
    """True when a build of this entry would FATAL: it has a facet, and neither
    its key, its brand nor its category is in the contamination registry.

    The same rule as tools/test_contamination_bridge.py, asked BEFORE the write.
    That test gates every machine commit, so one such entry blocks all of them
    (akaso-ek7000, 2026-12-20..22). Every door that can create one asks here:
    mint (resolve_sku), promote (review_queue) and correct_facet.

    False without a facet (build_card parks needs_category before the ladder)
    and when the registry is unreadable (fail open; the test is the backstop).
    """
    if not str(facet or '').strip():
        return False
    return resolve_contamination_key(
        key, vendor, facet, contam_path=contam_path)[1] == 'unresolved'


def resolve_contamination_key(slug, vendor, facet, *, contam_path=None):
    """Find what a key resolves to, via the same ladder
    build_card._require_contamination_join uses at build time:

        specific(slug)  ->  {vendor}-generic  ->  {facet}-generic

    A mint does NOT store the generic this finds (2026-12-22): it stores its own
    slug, so a specific entry authored later joins by itself. The build walks
    this ladder again anyway. Returns (key, tier):

      'specific' | 'brand_generic' | 'facet_generic'
          `key` is the entry it resolves to. brand/facet tiers are coverage-debt
          (coarser relevance; a specific entry is worth authoring later).
      'unresolved'
          nothing in the ladder resolved; `key` echoes the slug. The caller must
          NOT store it silently — route to review so a human authors an entry.
      'unknown'
          contamination.json unreadable (infra); FAIL OPEN — `key` is the slug and
          the caller proceeds exactly as before (the nightly bridge still guards).
    """
    products = _load_contamination_products(contam_path)
    if products is None:
        return slug, 'unknown'
    if slug in products:
        return slug, 'specific'
    bg = _generic_key(vendor)
    if bg and bg in products:
        return bg, 'brand_generic'
    fg = _generic_key((facet or '').split('/')[0])
    if fg and fg in products:
        return fg, 'facet_generic'
    return slug, 'unresolved'


def build_entry(slug, vendor, model, facet, contamination_key,
                resolved, amazon_asin=None,
                source='resolved', minted_needs_review=False,
                contamination_tier=None):
    """Assemble one skus.json entry from a resolve() result — SUBSTRATE SHAPE.

    `resolved` is the dict returned by ebay_api.resolve():
      {'identity': {...}, 'affiliate_url': ..., '_raw': ...}
    The entry persists the identity block + the affiliate/editorial bridges.
    `_raw` is intentionally NOT persisted into skus.json (it's large and the
    schema fields already capture what downstream needs); callers that want it
    can archive it separately.

    SUBSTRATE (spec: maddi-product-substrate; formerly `category`, now `facet`
    — verbatim vocab, renamed param, three call sites updated):
      Axis A — `gtin` hoisted to the top-level anchor (from _extract_identity's
        write into resolved identity; null if unresolved). `gtin_provenance`
        STAYS in the identity block: the anchor is canonical, the receipt is
        evidence, and the architecture demotes evidence deliberately.
        identity.{epid, legacy_item_id} land in `marketplace_ids` as demoted
        per-marketplace shadows; affiliate.amazon_asin is mirrored there
        (affiliate block itself unchanged — it serves the affiliate flow).
      Axis B — `facet` is the authored role vocab; `unspsc` starts null until
        the Gemma mapper backfills; identity.ebay_category_id lands in
        `marketplace_categories`.
      `needs_review` — the substrate's per-entry contract: any unmapped anchor
        (gtin null | unspsc null) forces true. Distinct from the slug-level
        SlugResolution.needs_review and from minted_needs_review, which keep
        their existing meanings.

    PROVENANCE (minting wire, 2026-06-30):
      source : 'resolved' | 'generated'
        How this entry's slug came to be. 'resolved' (default) = a tapped/
        hand-curated slug that was already a registry fact when enriched — the
        historical path, and what the four frozen entries implicitly are.
        'generated' = the slug was MINTED by slug_normalizer.resolve_slug from a
        demand-discovered vendor/model that had no prior registry entry. The
        publish review surfaces this so Lee knows to look harder at a machine-
        minted card before it goes live.
      minted_needs_review : bool
        True only on the mint path (a generated slug, or a mint whose facet
        came back unknown). Rides into the entry so the /admin publish view can
        badge it. The publish gate is the air-gap review; this flag tells the
        reviewer WHICH cards are machine-originated. The four frozen entries lack
        the field entirely -> read as the trusted default (False) via .get().
    """
    identity = dict(resolved.get('identity', {}))
    gtin = identity.pop('gtin', None)
    marketplace_ids = {
        'ebay_epid': identity.pop('epid', ''),
        'ebay_legacy_item_id': identity.pop('legacy_item_id', ''),
        'amazon_asin': amazon_asin,
    }
    marketplace_categories = {
        'ebay_category_id': identity.pop('ebay_category_id', ''),
    }
    unspsc = None
    entry = {
        'contamination_key': contamination_key,
        'vendor': vendor,
        'model': model,
        'gtin': gtin,
        'marketplace_ids': marketplace_ids,
        'unspsc': unspsc,
        'facet': facet,
        'marketplace_categories': marketplace_categories,
        'identity': identity,
        'affiliate': {
            'ebay_epn_url': resolved.get('affiliate_url', ''),
            'amazon_asin': amazon_asin,
        },
        'needs_review': gtin is None or unspsc is None,
        'source': source,
        'minted_needs_review': minted_needs_review,
        'resolved_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    # Coverage-debt breadcrumb: a brand/facet-generic contamination_key means the
    # relevance gate runs at coarse (brand/category) precision — worth a specific
    # entry later. Recorded only when it's debt (a generic tier), so /admin can
    # surface the queue; a 'specific' resolve (the good case) adds no field.
    if contamination_tier in ('brand_generic', 'facet_generic'):
        entry['contamination_tier'] = contamination_tier
    return entry


def _merge_enrichment(existing, entry):
    """Carry enrichment layers across an identity-change replace. Returns a copy.

    upsert()'s 'updated' path replaces the entry wholesale because identity
    genuinely changed (typically an eBay listing rotation flipping
    legacy_item_id). But a fresh build_entry() carries ONLY what THIS
    morning's resolve fetched — every layer written by other authors would
    silently die in the replace. Found live 2026-07-16: one listing rotation
    erased the 7/15 image-sweep rescues (identity.image_provenance), collapsed
    gtin_provenance.observations to [], and would have erased adjudications
    and Gemma-backfilled unspsc had any existed on the rotated entries.

    Each rule below mirrors the doctrine its surgical writer already enforces
    — this function makes the bulldozer obey the same law as the scalpels:

    - overrides             HUMAN layer (D3, images-on-spine): /admin-only
                            author; resolve never writes it. Carried whenever
                            the incoming entry lacks one.
    - gtin + gtin_provenance  set_gtin doctrine: an existing non-null anchor
                            is NEVER overwritten by a machine pass, and an
                            adjudicated provenance (human ruling) is terminal.
                            A null incoming anchor never clobbers a non-null
                            existing one; an adjudicated existing provenance
                            survives regardless of what resolve found.
                            An incoming anchor that CONFLICTS with the
                            existing one does not silently win — the existing
                            anchor stays, and the incoming receipt is
                            preserved under gtin_provenance.superseded for
                            /admin visibility (disagreement = CONFLICT,
                            never silent-pick).
    - image_catalog + image_provenance  set_image_catalog doctrine: a capture
                            on the spine is never clobbered by a pass that
                            arrives empty-handed. An incoming NON-EMPTY
                            capture wins (fresh resolve-time evidence for the
                            new listing); an incoming empty one carries the
                            existing capture + its provenance forward.
    - unspsc                Gemma-mapper backfill (Axis B): build_entry always
                            emits null; a non-null existing classification
                            carries forward.
    - mpn + mpn_provenance  set_mpn / correct_mpn doctrine (AUTHORED anchor):
      brand + brand_provenance  correct_brand doctrine. A receipt is written
                            ONLY by those surgical doors, so its presence marks
                            the value as authored — verified against the feed
                            or ruled by a human. An authored value is terminal
                            against a machine pass, INCLUDING an authored empty
                            MPN (a contaminated anchor deliberately cleared):
                            the existing value + receipt survive the replace.
                            An incoming value that DIFFERS is not silently
                            dropped either — it is kept under
                            <field>_provenance.superseded for /admin, the same
                            disagreement-is-visible rule as gtin. Found live
                            2026-11-05: canon-r6's 09-02 MPN correction was
                            undone by a 09-15 listing rotation (the eBay item
                            sold), which re-stamped the R6 Mark II's part
                            number and put the Mark II's price on the R6 card.
    - spec_surface          AUTHORED curation (R10, maddi-naming-register):
                            the per-SKU URL fragments that fill the brand
                            table's template. resolve never writes it, so an
                            incoming entry never carries one. Held as its OWN
                            key rather than inside `overrides` because that
                            dict is the top layer of the card-identity merge
                            (maddi-images-on-spine D1/D3) — a fragment placed
                            there reaches the reader-facing identity block.
                            One key per concern, as the four rules above.

    needs_review is recomputed after the merge so a carried gtin/unspsc
    clears the flag exactly as build_entry would have set it.
    """
    entry = dict(entry)
    identity = dict(entry.get('identity') or {})
    entry['identity'] = identity
    old_identity = existing.get('identity') or {}

    # HUMAN layer (existing behavior, D3)
    prior_overrides = existing.get('overrides')
    if prior_overrides and not entry.get('overrides'):
        entry['overrides'] = prior_overrides

    # AUTHORED curation layer (R10) — same doctrine as overrides: resolve is
    # not its author, so a fresh build_entry never carries one and the
    # existing layer survives the replace.
    prior_spec_surface = existing.get('spec_surface')
    if prior_spec_surface and not entry.get('spec_surface'):
        entry['spec_surface'] = prior_spec_surface

    # AUTHORED facet correction (correct_facet, 2026-12-08): the reviewed facet
    # and its receipt are terminal against a machine pass.
    prior_facet_prov = existing.get('facet_provenance')
    if prior_facet_prov:
        entry['facet'] = get_facet(existing)
        entry['facet_provenance'] = prior_facet_prov

    # CLEARED GTINs (clear_gtin doctrine, 2026-12-08): receipts of anchors a
    # human proved were another product's. Carried across every replace, and
    # an incoming resolve carrying one arrives empty-handed: its anchor and
    # receipt are dropped before the anchor rules below run.
    prior_cleared = existing.get('cleared_gtins')
    if prior_cleared:
        seen_c = {r.get('gtin') for r in (entry.get('cleared_gtins') or [])}
        entry['cleared_gtins'] = list(entry.get('cleared_gtins') or []) + [
            r for r in prior_cleared if r.get('gtin') not in seen_c]
    if _is_cleared_gtin(entry, get_gtin(entry)):
        entry['gtin'] = None
        identity.pop('gtin', None)
        identity.pop('gtin_provenance', None)

    # GTIN anchor + receipt
    old_gtin = get_gtin(existing)
    old_prov = old_identity.get('gtin_provenance')
    old_adjudicated = isinstance(old_prov, dict) and old_prov.get('adjudications')
    new_gtin = entry.get('gtin')
    if old_adjudicated or (old_gtin and not new_gtin):
        # Human ruling terminal, or machine arrived empty-handed against a
        # standing anchor: existing anchor + receipt survive intact.
        entry['gtin'] = old_gtin
        if old_prov is not None:
            identity['gtin_provenance'] = old_prov
    elif old_gtin and new_gtin and new_gtin != old_gtin:
        # Conflict: never silent-pick. Existing anchor stands; the fresh
        # receipt is preserved for /admin adjudication.
        entry['gtin'] = old_gtin
        merged = dict(old_prov) if isinstance(old_prov, dict) else {}
        merged['superseded'] = identity.get('gtin_provenance')
        merged['conflict'] = True
        identity['gtin_provenance'] = merged
    elif not new_gtin and isinstance(old_prov, dict) and (
            old_prov.get('observations') or old_prov.get('conflict')):
        # Null-anchor receipt (set_gtin doctrine: gtin may be None WITH a
        # provenance receipt — a persisted CONFLICT-DROP flag or gathered
        # evidence awaiting adjudication). An incoming empty-handed resolve
        # must not erase the /admin-visible receipt.
        new_prov = identity.get('gtin_provenance')
        incoming_empty = not (isinstance(new_prov, dict) and (
            new_prov.get('observations') or new_prov.get('conflict')))
        if incoming_empty:
            identity['gtin_provenance'] = old_prov

    # Catalog image + rescue receipt
    if not (identity.get('image_catalog') or '').strip():
        old_img = (old_identity.get('image_catalog') or '').strip()
        if old_img:
            identity['image_catalog'] = old_img
            if 'image_provenance' in old_identity:
                identity['image_provenance'] = old_identity['image_provenance']

    # Axis B classification
    if entry.get('unspsc') is None and existing.get('unspsc') is not None:
        entry['unspsc'] = existing['unspsc']

    # AUTHORED identity anchors (set_mpn / correct_mpn / correct_brand): the
    # receipt marks the value as authored; it survives a machine replace.
    for field, norm in (('mpn', _norm_join_mpn), ('brand', lambda v: str(v or '').strip())):
        prov_key = field + '_provenance'
        old_prov = old_identity.get(prov_key)
        if not isinstance(old_prov, dict):
            continue
        old_val = old_identity.get(field)
        incoming = identity.get(field)
        kept = dict(old_prov)
        if field == 'mpn':
            differs = _is_real_mpn(incoming) and norm(incoming) != norm(old_val)
        else:
            differs = bool(norm(incoming)) and norm(incoming) != norm(old_val)
        if differs:
            kept['superseded'] = {field: incoming, 'resolved_at': entry.get('resolved_at')}
        identity[field] = old_val
        identity[prov_key] = kept

    # AUTHORED contamination_key (correct_contamination_key doctrine): resolve
    # keeps an existing key on enrich, but a wholesale replace carries only what
    # build_entry wrote — the receipt would die and the key would be unguarded.
    old_ck_prov = existing.get('contamination_key_provenance')
    if isinstance(old_ck_prov, dict):
        kept = dict(old_ck_prov)
        incoming_ck = entry.get('contamination_key')
        if incoming_ck and incoming_ck != existing.get('contamination_key'):
            kept['superseded'] = {'contamination_key': incoming_ck,
                                  'resolved_at': entry.get('resolved_at')}
        entry['contamination_key'] = existing.get('contamination_key')
        entry['contamination_key_provenance'] = kept
        if 'contamination_tier' in existing:
            entry['contamination_tier'] = existing['contamination_tier']
        else:
            entry.pop('contamination_tier', None)

    # UNBOUND listings (unbind_listing doctrine): receipts of listings a human
    # took OFF this entry as the wrong product. resolve never writes them; they
    # survive every replace so the firewall can refuse the same listing again.
    prior_unbound = existing.get('unbound_listings')
    if prior_unbound:
        seen = {r.get('item_id') for r in (entry.get('unbound_listings') or [])}
        entry['unbound_listings'] = list(entry.get('unbound_listings') or []) + [
            r for r in prior_unbound if r.get('item_id') not in seen]

    # BOUND listings (bind_listing doctrine): receipts of listings bound by a
    # verified part-number match. Audit trail only; carried like unbound.
    prior_bound = existing.get('bound_listings')
    if prior_bound:
        seen_b = {r.get('item_id') for r in (entry.get('bound_listings') or [])}
        entry['bound_listings'] = list(entry.get('bound_listings') or []) + [
            r for r in prior_bound if r.get('item_id') not in seen_b]

    entry['needs_review'] = entry.get('gtin') is None or entry.get('unspsc') is None
    return entry


def upsert(slug, entry, path=SKUS_PATH):
    """Insert or update one SKU entry, idempotently and atomically.

    Returns one of: 'created', 'updated', 'unchanged'.
      - created    slug was absent
      - unchanged  slug present with the same canonical identity (idempotent
                   re-resolve) -> registry not rewritten, no churn
      - updated    slug present but identity differs (the item genuinely
                   changed) -> last-write-wins

    The 'unchanged' short-circuit is what makes a double-resolve a no-op: we
    skip the write entirely, so file mtime and content are stable.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    existing = skus.get(slug)

    if existing is not None and _same_identity(existing, entry):
        return 'unchanged'

    status = 'updated' if existing is not None else 'created'
    if existing is not None:
        entry = _merge_enrichment(existing, entry)
    skus[slug] = entry
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return status


def delist(slug, path=SKUS_PATH):
    """Remove one SKU entry from the spine entirely. REMOVAL PRIMITIVE.

    The spine has been append-and-upgrade-only: mint (upsert), then correct in
    place (set_gtin, set_override, adjudicate_gtin). There was no removal door,
    by design — identity is durable. But a durable identity that is WRONG has
    no exit: two SKUs minted onto one GTIN (a variant that scraped its sibling's
    barcode, or the same product minted twice under two slugs) collide, and
    neither of the in-place writers can resolve a collision because the anchor
    they would rewrite is immutable-once-assigned. The designed resolution is to
    drop the redundant twin, and this is that door.

    Deliberately NARROW: it removes the whole entry and nothing else. It does
    not touch card files, image registries, or the work queue — those are other
    surfaces with other owners (see tools/delist_card.py, which orchestrates the
    full retirement and calls this for the spine leg). Keeping the primitive to
    one store keeps the resolve_sku doctrine (spine writes live in this module)
    and the atomic-write perms guarantee intact.

    Returns: 'delisted' | 'missing-slug'. Atomic via the same _atomic_write as
    upsert, so the store stays askmaddi:pipeline 0640 across the rewrite.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    if slug not in skus:
        return 'missing-slug'
    skus.pop(slug)
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'delisted'


def set_gtin(slug, gtin, provenance, path=SKUS_PATH):
    """Surgically write the GTIN anchor + its receipt for one SKU. UPGRADE-ONLY.

    The GTIN second-pass sweep's writer (substrate Amendment A / step 5b).
    This exists as a SEPARATE function because upsert() cannot carry a
    gtin-only change: gtin is deliberately NOT one of the identity
    idempotency keys (epid, legacy_item_id, mpn), so upsert would return
    'unchanged' and silently skip the write. Widening upsert's keys would
    change idempotency semantics for all three mint paths — wrong fix.
    Spine writes stay in this module (resolve_sku doctrine), so the field
    writer lives here, not in the sweep tool.

    SUBSTRATE SHAPE: the anchor is written to the TOP-LEVEL `gtin` (Axis A);
    the receipt goes to identity.gtin_provenance (evidence layer). On a
    not-yet-migrated entry this yields a legal mixed shape the accessors read
    correctly, and migrate_substrate.py normalizes on its pass.

    UPGRADE-ONLY: refuses to touch an entry whose gtin anchor is already
    non-null (read through get_gtin, so an old-shape identity.gtin blocks the
    write exactly as a new-shape anchor does). A first-pass (L1) GTIN is never
    overwritten by a recovered one. `gtin` may be None with a provenance
    receipt — that persists a CONFLICT-DROP flag for /admin visibility while
    the anchor stays null (disagreement = CONFLICT, never silent-pick).

    ADJUDICATION-TERMINAL: also refuses an entry whose provenance carries an
    `adjudications` event (see adjudicate_gtin). A dismissed conflict has
    gtin=null but a human ruling on record — a later machine sweep must not
    clobber that ruling with a fresh wholesale provenance write. Human
    judgment is terminal against machine writes; append-only discipline.

    Returns: 'written' | 'skipped-has-gtin' | 'skipped-adjudicated' |
    'missing-slug'. Atomic via the same _atomic_write as upsert.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'

    identity = entry.setdefault('identity', {})
    if get_gtin(entry):
        return 'skipped-has-gtin'
    existing_prov = identity.get('gtin_provenance')
    if isinstance(existing_prov, dict) and existing_prov.get('adjudications'):
        return 'skipped-adjudicated'
    if _is_cleared_gtin(entry, gtin):
        return 'skipped-cleared'   # clear_gtin firewall: a human took it off

    entry['gtin'] = gtin
    identity.pop('gtin', None)      # single anchor location, no stale shadow
    identity['gtin_provenance'] = provenance
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'written'


# eBay item specifics are littered with junk MPN placeholders — a real anchor is
# none of these (compared on alphanumerics only, so 'N/A', 'n / a', 'Dose Not
# Apply' typo all collapse). Used to treat a placeholder as ABSENT: it must never
# block a recovered real MPN, nor stand in as a dedup anchor.
def _is_real_mpn(v):
    """A usable MPN anchor: non-empty and not a seller placeholder like
    'Does Not Apply' / 'N/A' / the common typo 'Dose not apply'. Reads the
    one placeholder set through _is_placeholder_mpn."""
    if not v:
        return False
    return not _is_placeholder_mpn(v)


def set_mpn(slug, mpn, provenance, path=SKUS_PATH):
    """Surgically write the MPN anchor + its receipt for one SKU. UPGRADE-ONLY.

    Sibling of set_gtin, for the OTHER identity anchor. MPN *is* an idempotency
    key (see same_identity: epid + legacy_item_id + mpn), so upsert() would treat
    an mpn addition as a NEW identity and could mint a duplicate rather than amend
    the existing entry in place — wrong for stamping a recovered id onto a known
    slug. This writes `identity.mpn` directly, the field the dedup anchors on, so
    an identity-gap survivor (a kept slug with no product id) becomes joinable —
    the field the dormant resolve_multisource matcher will read. Spine writes stay
    in this module (resolve_sku doctrine).

    UPGRADE-ONLY: refuses to overwrite a REAL existing mpn (a first-pass id is
    never clobbered by a recovered one). A seller PLACEHOLDER ('Does Not Apply' /
    'N/A' / the typo 'Dose not apply') counts as absent — the eBay identity-gap
    survivors carry these, and a placeholder must be replaced by a recovered real
    id, never left to block it. Provenance receipt goes to identity.mpn_provenance
    (evidence layer), mirroring gtin_provenance.

    Returns: 'written' | 'skipped-has-mpn' | 'missing-slug'. Atomic.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'

    identity = entry.setdefault('identity', {})
    if _is_real_mpn(identity.get('mpn')):
        return 'skipped-has-mpn'

    identity['mpn'] = mpn
    identity['mpn_provenance'] = provenance
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'written'


def correct_mpn(slug, new_mpn, provenance, expect_mpn, path=SKUS_PATH):
    """Overwrite a WRONG-but-real identity.mpn with a verified correction.

    set_mpn is UPGRADE-ONLY and never clobbers a real id — correct for stamping a
    recovered id, wrong when the existing id is CONTAMINATED: an eBay resolve that
    stamped a DIFFERENT product's part number (canon-r6 carrying the R6 Mark II's
    5666C002; sony-a7r carrying the a7R V's ILCE7RM5B). A contaminated anchor is
    worse than absent — it false-matches the feed (ships another product's price)
    and collides with the real product on the dedup key. This is the correction
    door for that class.

    COMPARE-AND-SWAP for safety: the write lands only if the current normalized
    mpn equals normalized `expect_mpn` (the specific wrong value the caller
    verified). If it has since changed, returns 'stale-expect' rather than a blind
    overwrite — a correction is never a wholesale clobber. Records the receipt to
    identity.mpn_provenance (mirroring set_mpn), carrying corrected_from so the
    swap is auditable on the spine.

    Returns 'corrected' | 'stale-expect' | 'no-op' | 'missing-slug'. Atomic.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'

    identity = entry.setdefault('identity', {})
    current = identity.get('mpn')
    norm = lambda v: re.sub(r"[^a-z0-9]", "", str(v or "").lower())
    if norm(current) != norm(expect_mpn):
        return 'stale-expect'
    if norm(current) == norm(new_mpn):
        return 'no-op'

    prov = dict(provenance or {})
    prov.setdefault('corrected_from', current)
    identity['mpn'] = new_mpn
    identity['mpn_provenance'] = prov
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'corrected'


def correct_contamination_key(slug, new_key, provenance, expect_key, *,
                              contam_path=None, path=SKUS_PATH):
    """Re-point a spine entry's contamination_key to a verified registry product.

    contamination_key is the bridge from a spine slug to the editorial
    contamination registry; build_card reads it from the spine
    (_spine_contamination_key) and the relevance gate runs at whatever precision
    that product carries. A mint stores the first rung of the ladder that
    resolves (specific -> vendor-generic -> facet-generic), so a card minted
    before its specific entry existed stays gated at BRAND level for good:
    resolve keeps an existing key on enrich and never re-derives it.
    sony-fe-35mm-f1-4-gm sat on sony-generic while a first-class sony-35-f14-gm
    entry existed for the same lens (2026-11-19). This is the correction door.

    COMPARE-AND-SWAP like correct_mpn / correct_brand: the write lands only if
    the current key equals `expect_key` exactly. The new key must be a product
    in the contamination registry; an unreadable registry REFUSES (fail closed:
    a correction is deliberate, so it may wait, where a mint fails open). The
    coverage-debt breadcrumb `contamination_tier` follows the new key: dropped
    on a specific key, set on a generic one. The receipt goes to
    contamination_key_provenance with corrected_from; _merge_enrichment treats
    it as authored and carries it through a machine replace.

    Returns 'corrected' | 'stale-expect' | 'no-op' | 'missing-slug'
          | 'unknown-key' | 'registry-unreadable'. Atomic.
    """
    new_key = str(new_key or '').strip()
    if not new_key:
        raise ValueError('correct_contamination_key requires a non-empty key')
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'
    current = entry.get('contamination_key')
    if str(current or '').strip() != str(expect_key or '').strip():
        return 'stale-expect'
    if current == new_key:
        return 'no-op'
    products = _load_contamination_products(contam_path)
    if products is None:
        return 'registry-unreadable'
    if new_key not in products:
        return 'unknown-key'

    prov = dict(provenance or {})
    prov.setdefault('corrected_from', current)
    entry['contamination_key'] = new_key
    entry['contamination_key_provenance'] = prov
    if new_key == _generic_key(entry.get('vendor')):
        entry['contamination_tier'] = 'brand_generic'
    elif new_key == _generic_key((entry.get('facet') or '').split('/')[0]):
        entry['contamination_tier'] = 'facet_generic'
    else:
        entry.pop('contamination_tier', None)
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'corrected'


# Listing-bound fields: what an eBay resolve stamps from the ONE listing it
# bound. Product-level fields (brand, mpn, gtin, facet, category) are not here;
# they have their own doors.
_LISTING_IDENTITY_FIELDS = ('market_title', 'image', 'image_catalog',
                            'image_provenance', 'price_seen')


def unbind_listing(slug, expect_item_id, provenance, path=SKUS_PATH):
    """Take a WRONG-PRODUCT eBay listing off a spine entry, keeping a receipt.

    An eBay resolve binds one listing and stamps everything it carries onto
    the entry: title, photo, catalog image, price, item id, affiliate link.
    When that listing is another product (sony-a7s bound to an A7S II listing
    on 2026-09-15; fujifilm-x100v to an X100VI; sigma-85mm-f1-2 to a Zhongyi
    Mitakon), correct_mpn fixes the part number but the A7S II's title, photo
    and link stay — and image_catalog_sweep deliberately never replaces an
    existing catalog image. This is the door that removes them.

    COMPARE-AND-SWAP on the bound listing: the write lands only if the entry's
    current ebay_legacy_item_id equals `expect_item_id` (the listing the caller
    verified is wrong). A rotated listing returns 'stale-expect' rather than
    clearing something nobody looked at.

    What is cleared: identity.{market_title, image, image_catalog,
    image_provenance, price_seen}, marketplace_ids.{ebay_legacy_item_id,
    ebay_epid}, affiliate.ebay_epn_url. What stays: brand, mpn, gtin, facet,
    categories, overrides — product-level, each with its own door.

    The receipt lands on `unbound_listings` (a list; a top-level key so it is
    outside the identity the card renders). _merge_enrichment carries it across
    every replace, and rebind_firewall rejects a rebind to any listed item —
    otherwise the next resolve could bind the same wrong listing straight back.
    With the listing gone, image_catalog_sweep selects the entry again and
    searches by brand + mpn, so correct the mpn FIRST.

    Returns 'unbound' | 'stale-expect' | 'no-listing' | 'missing-slug'. Atomic.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'
    current = str(get_marketplace_id(entry, 'ebay_legacy_item_id') or '').strip()
    if not current:
        return 'no-listing'
    if current != str(expect_item_id or '').strip():
        return 'stale-expect'

    identity = entry.setdefault('identity', {})
    ids = entry.setdefault('marketplace_ids', {})
    affiliate = entry.setdefault('affiliate', {})
    receipt = {
        'item_id': current,
        'epid': get_marketplace_id(entry, 'ebay_epid') or '',
        'affiliate_url': affiliate.get('ebay_epn_url', ''),
        'unbound_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    for field in _LISTING_IDENTITY_FIELDS:
        if field in identity:
            receipt[field] = identity.pop(field)
    receipt.update(dict(provenance or {}))
    for old_key in ('legacy_item_id', 'epid'):  # old-shape shadows
        identity.pop(old_key, None)
    ids['ebay_legacy_item_id'] = ''
    ids['ebay_epid'] = ''
    affiliate['ebay_epn_url'] = ''
    entry.setdefault('unbound_listings', []).append(receipt)
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'unbound'


# What a DEAD listing takes with it: only the things that point AT the listing.
_DEAD_LISTING_IDENTITY_FIELDS = ('price_seen',)


def retire_dead_listing(slug, expect_item_id, provenance, path=SKUS_PATH):
    """Take an ENDED eBay listing off a spine entry, keeping its photo.

    The sibling of unbind_listing for the other way a listing goes bad
    (2026-12-08: image_health_check found 74 spine listings answering getItem
    404). unbind_listing is for a WRONG-PRODUCT listing, so it clears the
    listing's photo, catalog image and title with it. A dead listing was the
    RIGHT product: its photo still shows the right thing, and the card keeps
    serving it until a live listing replaces it (or eBay purges the image,
    which image_health_check reports as dead-url). Clearing it here would
    blank a correct hero for nothing.

    Cleared: marketplace_ids.ebay_legacy_item_id, affiliate.ebay_epn_url,
    identity.price_seen (a price from a listing that no longer exists).
    Kept: identity.{image, image_catalog, image_provenance, market_title},
    marketplace_ids.ebay_epid (a catalog id, not a listing), and everything
    product-level.

    The receipt lands on `unbound_listings` with reason 'dead-listing', so the
    existing readers all do the right thing with no change: rebind_firewall
    and bind_listing refuse that item id, and tools/bind_listing.py
    --all-unbound selects the entry (receipt + empty slot) and binds a live
    listing that STATES the part number — writing its photo over the old one.

    COMPARE-AND-SWAP on the bound listing, as unbind_listing. The caller is
    responsible for having confirmed the 404; this door only writes.

    Returns 'retired' | 'stale-expect' | 'no-listing' | 'missing-slug'. Atomic.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'
    current = str(get_marketplace_id(entry, 'ebay_legacy_item_id') or '').strip()
    if not current:
        return 'no-listing'
    if current != str(expect_item_id or '').strip():
        return 'stale-expect'

    epid = get_marketplace_id(entry, 'ebay_epid') or ''
    identity = entry.setdefault('identity', {})
    ids = entry.setdefault('marketplace_ids', {})
    # An old-shape entry kept its catalog id on identity.epid; creating the
    # marketplace_ids block would hide it from get_marketplace_id. Carry it.
    ids.setdefault('ebay_epid', epid)
    affiliate = entry.setdefault('affiliate', {})
    receipt = {
        'item_id': current,
        'epid': epid,
        'affiliate_url': affiliate.get('ebay_epn_url', ''),
        'reason': 'dead-listing',
        'kept_photo': True,
        'unbound_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    for field in _DEAD_LISTING_IDENTITY_FIELDS:
        if field in identity:
            receipt[field] = identity.pop(field)
    receipt.update(dict(provenance or {}))
    receipt['reason'] = 'dead-listing'   # provenance may annotate, never relabel
    identity.pop('legacy_item_id', None)  # old-shape shadow of the item id
    ids['ebay_legacy_item_id'] = ''
    affiliate['ebay_epn_url'] = ''
    entry.setdefault('unbound_listings', []).append(receipt)
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'retired'


def cleared_gtin_set(entry):
    """The digit-normalised GTINs a human cleared off this entry (clear_gtin
    receipts). Every GTIN writer refuses these — the firewall that keeps a
    proven-wrong anchor from walking back in."""
    return {re.sub(r'\D', '', str(r.get('gtin') or '')).lstrip('0')
            for r in (entry.get('cleared_gtins') or [])} - {''}


def _is_cleared_gtin(entry, gtin):
    g = re.sub(r'\D', '', str(gtin or '')).lstrip('0')
    return bool(g) and g in cleared_gtin_set(entry)


def clear_gtin(slug, expect_gtin, provenance, path=SKUS_PATH):
    """Take a WRONG-PRODUCT GTIN off a spine entry, keeping a receipt.

    unbind_listing leaves product-level anchors alone by design, but an eBay
    resolve stamps the GTIN from the SAME listing it binds (item aspect or the
    listing's catalog product). When that listing was another product, the
    GTIN is that product's too: nikon-z70 carried the Z 7II's 018208016532
    (Nikon's item reference 01653 is the Z 7II body; the Z70 is 2029), and
    the 2026-11-18 / 12-08 re-points left six more (audited 2026-12-08). A
    contaminated anchor is worse than absent (correct_mpn doctrine): the GTIN
    is the first join in search_identity and a dedup key in
    find_by_product_identity, so it routes the other product's feed rows and
    price onto this card and collides with the real product on a mint.

    CLEAR, not correct: the replacement is not hand-typed. With the anchor null
    the GTIN second pass selects the entry again and re-derives it from the
    corrected part number through its four-clause gate.

    COMPARE-AND-SWAP on the digit-normalised anchor; a changed anchor returns
    'stale-expect'. The anchor and its identity.gtin_provenance move into a
    receipt on `cleared_gtins` (top-level, carried across every replace like
    unbound_listings). set_gtin, adjudicate_gtin and _merge_enrichment refuse
    a cleared GTIN, so no later resolve or sweep can stamp it back.

    Returns 'cleared' | 'stale-expect' | 'no-gtin' | 'missing-slug'. Atomic.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'
    current = get_gtin(entry)
    if not current:
        return 'no-gtin'
    norm = lambda v: re.sub(r'\D', '', str(v or '')).lstrip('0')
    if norm(current) != norm(expect_gtin) or not norm(expect_gtin):
        return 'stale-expect'

    identity = entry.setdefault('identity', {})
    receipt = {
        'gtin': current,
        'gtin_provenance': identity.pop('gtin_provenance', None),
        'cleared_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    receipt.update(dict(provenance or {}))
    entry['gtin'] = None
    identity.pop('gtin', None)          # old-shape shadow
    entry.setdefault('cleared_gtins', []).append(receipt)
    entry['needs_review'] = True
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'cleared'


def bind_listing(slug, resolved, provenance, path=SKUS_PATH):
    """Bind a verified eBay listing onto an UNBOUND spine entry. The inverse of
    unbind_listing, and as narrow.

    Why (2026-11-18): unbind_listing took 16 wrong-product listings off re-
    pointed cards, and nothing ever bound a right one back - resolve_pass only
    resolves new proposals, no cron revisits an existing entry, and a rebuild
    reads the spine's image without re-resolving. Those cards had no eBay link,
    seller photo or used price. The caller (tools/bind_listing.py) judges the
    listing; this writes it.

    COMPARE-AND-SWAP on "unbound": refuses an entry that has a listing now
    ('already-bound'), so a concurrent resolve is never overwritten. Refuses a
    listing that is on the entry's unbound_listings ('previously-unbound') - the
    same rule the rebind firewall enforces, held here too so the writer cannot
    be the hole.

    Writes exactly the fields unbind_listing clears, from `resolved` (an
    ebay_api.resolve() result): identity.{market_title, image, price_seen},
    marketplace_ids.{ebay_legacy_item_id, ebay_epid}, affiliate.ebay_epn_url;
    identity.image_catalog only when the entry has none (set_image_catalog
    doctrine: a capture on the spine is never clobbered). Never touches brand,
    mpn, gtin, facet, overrides or any receipt. Appends a receipt to
    `bound_listings`.

    Returns 'bound' | 'already-bound' | 'previously-unbound' | 'no-listing-id'
    | 'missing-slug'. Atomic.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'
    if str(get_marketplace_id(entry, 'ebay_legacy_item_id') or '').strip():
        return 'already-bound'
    r_ident = dict((resolved or {}).get('identity') or {})
    item_id = str(r_ident.get('legacy_item_id') or '').strip()
    if not item_id:
        return 'no-listing-id'
    if item_id in {str(r.get('item_id') or '').strip()
                   for r in (entry.get('unbound_listings') or [])}:
        return 'previously-unbound'

    identity = entry.setdefault('identity', {})
    ids = entry.setdefault('marketplace_ids', {})
    affiliate = entry.setdefault('affiliate', {})
    for field in ('market_title', 'image', 'price_seen'):
        if r_ident.get(field):
            identity[field] = r_ident[field]
    if not (identity.get('image_catalog') or '').strip() and r_ident.get('image_catalog'):
        identity['image_catalog'] = r_ident['image_catalog']
    ids['ebay_legacy_item_id'] = item_id
    ids['ebay_epid'] = str(r_ident.get('epid') or '')
    affiliate['ebay_epn_url'] = (resolved or {}).get('affiliate_url', '') or ''
    receipt = {
        'item_id': item_id,
        'epid': ids['ebay_epid'],
        'title': r_ident.get('market_title', ''),
        'listing_mpn': r_ident.get('mpn', ''),
        'bound_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    receipt.update(dict(provenance or {}))
    entry.setdefault('bound_listings', []).append(receipt)
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'bound'


def correct_brand(slug, new_brand, provenance, expect_brand, path=SKUS_PATH):
    """Overwrite a WRONG identity.brand with a verified correction.

    identity.brand is load-bearing twice: the Adorama matcher's MPN fallback
    requires it to EQUAL the feed row's brand (the guard that stopped canon-r5
    shipping a Manfrotto spigot's price), and spine_identity() renders it as the
    card's brand — the hero descriptor, the "More <brand>" link, and the JSON-LD
    Product.brand. eBay resolve stamps whatever the seller typed: 'Sony' on a
    TTArtisan lens, 'Unbranded' on a Canon PowerShot, a product name
    ('INSTA360 GO3') as the brand. This is the correction door for that class.

    COMPARE-AND-SWAP like correct_mpn: the write lands only if the current brand
    equals `expect_brand` EXACTLY (stripped; case kept — brand is rendered text,
    so 'OLYMPUS' and 'Olympus' are different values). If it has since changed,
    returns 'stale-expect'. Records the receipt to identity.brand_provenance with
    corrected_from; _merge_enrichment treats that receipt as an authored anchor
    and carries it through a machine replace.

    Returns 'corrected' | 'stale-expect' | 'no-op' | 'missing-slug'. Atomic.
    """
    new_brand = str(new_brand or '').strip()
    if not new_brand:
        raise ValueError('correct_brand requires a non-empty brand')
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'

    identity = entry.setdefault('identity', {})
    current = str(identity.get('brand') or '').strip()
    if current != str(expect_brand or '').strip():
        return 'stale-expect'
    if current == new_brand:
        return 'no-op'

    prov = dict(provenance or {})
    prov.setdefault('corrected_from', identity.get('brand'))
    identity['brand'] = new_brand
    identity['brand_provenance'] = prov
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'corrected'


# Roles a spine entry may carry (`facet`). The build reads the facet to pick
# the extraction vocabulary and the card category (2026-12-01 ruling: "spine
# facet decides build category"), so a wrong facet re-extracts a camera with
# lens axes or an action cam with body axes.
FACETS = frozenset({'body', 'lens', 'support', 'drone', 'action_cam', 'gimbal', 'flash'})


def correct_facet(slug, new_facet, provenance, expect_facet, path=SKUS_PATH):
    """Overwrite a WRONG facet with a reviewed correction (2026-12-08).

    Demand mints take the facet from eBay's category, and eBay files action
    cams, a lens (Olympus 17mm f/1.2) and cinema bodies under "Digital
    Cameras" / camcorders. This is the correction door for that class, the
    same COMPARE-AND-SWAP as correct_brand: lands only if the current facet
    equals `expect_facet`, else 'stale-expect'. Records `facet_provenance`
    (with corrected_from), which _merge_enrichment carries across a listing
    rotation; the facet itself survives because resolve re-reads the standing
    entry's facet.

    Returns 'corrected' | 'stale-expect' | 'no-op' | 'missing-slug'
          | 'no-contamination-entry' (the build would FATAL under the new facet;
            author an entry first). Atomic.
    """
    new_facet = str(new_facet or '').strip()
    if new_facet not in FACETS:
        raise ValueError(f'unknown facet {new_facet!r}; known: {sorted(FACETS)}')
    registry = load_registry(path)
    entry = (registry.setdefault('skus', {})).get(slug)
    if entry is None:
        return 'missing-slug'
    current = str(get_facet(entry) or '').strip()
    if current != str(expect_facet or '').strip():
        return 'stale-expect'
    if current == new_facet:
        return 'no-op'
    if contamination_dead_end(entry.get('contamination_key') or slug,
                              entry.get('vendor'), new_facet):
        return 'no-contamination-entry'
    prov = dict(provenance or {})
    prov.setdefault('corrected_from', current)
    entry['facet'] = new_facet
    entry.pop('category', None)          # old-shape twin must not disagree
    entry['facet_provenance'] = prov
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'corrected'


# The vocabulary `overrides` may carry. CO-DECLARED with
# aggregator-build/assemble_card.py's CARD_IDENTITY_FIELDS, which is the read
# side; tools/backfill_spec_fragments.py refuses to run if the two disagree.
#
# Duplicated deliberately rather than imported: phantom-ops is not a dependency
# of this repo, and the set is safe to duplicate precisely BECAUSE it does not
# grow with the catalogue. Axes, facts, labels and aliases vary by product type
# and must never be copied; identity does not — a drone and a tripod carry
# these same ten fields. Adding a vertical does not touch this. (body_type,
# added 2026-12-08, is identity for every camera body and None elsewhere.)
#
# WHY A GATE EXISTS AT ALL (2026-07-29): `overrides` is the top layer of the
# card-identity merge (spec maddi-images-on-spine, D1/D3), and that merge is
# field-generic by design. So the layer's contract — "these keys are card
# identity" — was held only by the /admin route being its sole writer. An
# operator tool writing through this generic API put a spec-surface fragment
# in, and it would have surfaced in the reader-facing identity block. The
# route restricted; nothing structural did. This is the structural half.
CARD_IDENTITY_FIELDS = frozenset({
    'body_type',
    'display_name', 'brand', 'model', 'sku_alt_names',
    'category', 'subcategory', 'year_introduced',
    'image_thumb', 'image_source',
})


def set_override(slug, field, value, path=SKUS_PATH):
    """Surgically write one card-identity override field for one SKU (D3).

    The gate's paste-to-replace writer (spec: maddi-images-on-spine). The
    writable hand-curation layer lives ON THE SPINE as a per-entry
    `overrides: {}` dict — written ONLY by /admin actions, read by
    spine_identity() as the top merge layer over the mapped identity. It is
    a SEPARATE writer for the same reason set_gtin is: upsert cannot carry
    an override-only change (overrides are deliberately not identity
    idempotency keys), and resolve must never author this layer.

    Field names are CARD-identity vocabulary (image_thumb, subcategory,
    year_introduced, ...) — the mapper merges them verbatim, so what the
    gate writes is exactly what the card build reads.

    `value=None` DELETES the override (the mapper treats None as absent
    anyway; deleting keeps the spine honest rather than accumulating null
    tombstones). Deleting the last override drops the empty dict.

    Returns: 'written' | 'cleared' | 'no-op' | 'missing-slug'.
    Atomic via the same _atomic_write as upsert.
    """
    if not field or not isinstance(field, str):
        raise ValueError('set_override requires a non-empty string field name')
    if value is not None and field not in CARD_IDENTITY_FIELDS:
        # Clearing (value=None) stays open for ANY field, so a foreign key
        # written before this gate existed can still be removed. Only new
        # writes are constrained — a gate that also blocked cleanup would
        # strand exactly the entries it was added because of.
        raise ValueError(
            f'{field!r} is not a card-identity field, and `overrides` is the '
            f'top layer of the card-identity merge — writing it here would '
            f'put it in the rendered card. Authored non-identity curation '
            f'gets its own carried key (see _merge_enrichment). Known fields: '
            f'{sorted(CARD_IDENTITY_FIELDS)}')
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'

    overrides = entry.setdefault('overrides', {})
    if value is None:
        if field not in overrides:
            if not overrides:
                entry.pop('overrides', None)
            return 'no-op'
        overrides.pop(field)
        if not overrides:
            entry.pop('overrides', None)
        status = 'cleared'
    else:
        if overrides.get(field) == value:
            return 'no-op'
        overrides[field] = value
        status = 'written'

    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return status


def set_spec_surface(slug, fragments, path=SKUS_PATH):
    """Write the authored spec-surface fragments for one SKU (R10).

    A SEPARATE writer from set_override for the same reason set_override is
    separate from upsert: this layer has a different author and a different
    contract. The brand table (phantom-ops `spec_surfaces.py`) owns the host
    and the URL template; a SKU owes only the fragments that fill it.

    Its own top-level key, NOT a field inside `overrides`. That dict is the
    top layer of the card-identity merge (maddi-images-on-spine D1/D3), which
    merges field-generically, so a fragment placed there reaches the rendered
    identity block. The carry list already keeps four concerns in four keys;
    this is the fifth.

    `fragments=None` DELETES the layer. Returns:
    'written' | 'cleared' | 'no-op' | 'missing-slug'.
    """
    if fragments is not None and not isinstance(fragments, dict):
        raise ValueError('spec_surface fragments must be a dict or None')
    registry = load_registry(path)
    entry = (registry.setdefault('skus', {})).get(slug)
    if entry is None:
        return 'missing-slug'

    if fragments is None:
        if 'spec_surface' not in entry:
            return 'no-op'
        entry.pop('spec_surface')
        status = 'cleared'
    else:
        if entry.get('spec_surface') == fragments:
            return 'no-op'
        entry['spec_surface'] = fragments
        status = 'written'

    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return status


def set_image_catalog(slug, url, provenance=None, path=SKUS_PATH):
    """Surgically write a rescued catalog image onto one SKU's identity block.

    The image-second-pass writer (sibling of set_gtin — spine writes stay in
    this module, evidence-gathering lives in image_secondpass.py). A targeted
    field write, NOT an upsert: image_catalog is deliberately not an identity
    idempotency key, so this never disturbs the 'unchanged' short-circuit and
    never forces a re-resolve — which is exactly why the F2 veteran backfill
    can land through here on entries whose bound listings are long dead.

    UPGRADE-ONLY: refuses to overwrite a non-empty identity.image_catalog —
    a resolve-time capture (or an earlier rescue) is never clobbered by a
    later sweep. HUMAN-TERMINAL: refuses an entry carrying an
    overrides.image_thumb hand-curation (the /admin paste-box outranks any
    machine write; same doctrine as GTIN adjudication terminality).

    `provenance` (the rescue receipt) lands additively at
    identity.image_provenance so a swept image is always distinguishable
    from a resolve-time one.

    Returns: 'written' | 'skipped-has-catalog' | 'skipped-override' |
    'missing-slug' | 'bad-url'. Atomic via the same _atomic_write as upsert.
    """
    if not url or not isinstance(url, str) or not url.strip():
        return 'bad-url'
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'
    if ((entry.get('overrides', {}) or {}).get('image_thumb')):
        return 'skipped-override'
    identity = entry.setdefault('identity', {})
    if (identity.get('image_catalog') or '').strip():
        return 'skipped-has-catalog'

    identity['image_catalog'] = url.strip()
    if provenance is not None:
        identity['image_provenance'] = provenance
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'written'


def set_rebind_rejection(slug, receipt, path=SKUS_PATH):
    """Park a firewall-rejected rebind as a receipt on the standing entry.

    The rebind firewall's writer (sibling of set_gtin / set_image_catalog —
    spine writes stay in this module, judgment lives in rebind_firewall.py).
    The standing identity is NOT touched; the fresh-but-suspect identity is
    preserved at the top-level `rebind_rejected` key for /admin visibility,
    mirroring how GTIN conflicts persist a receipt rather than silent-pick.

    IDEMPOTENT: the resolve pass runs daily and will re-offer the same junk
    listing every morning — re-parking an identical rejection (same item_id,
    same signals) skips the write entirely so the daily pass never churns
    the file (same discipline as upsert's 'unchanged' short-circuit).

    Lifecycle: a later LAWFUL rebind replaces the entry wholesale via
    upsert, and `rebind_rejected` is neither in build_entry's shape nor in
    _merge_enrichment's carry list — the receipt dies with the identity it
    warned about, by construction.

    Returns: 'written' | 'unchanged' | 'missing-slug'.
    """
    registry = load_registry(path)
    skus = registry.setdefault('skus', {})
    entry = skus.get(slug)
    if entry is None:
        return 'missing-slug'

    standing = entry.get('rebind_rejected')
    if (isinstance(standing, dict)
            and standing.get('item_id') == receipt.get('item_id')
            and standing.get('signals') == receipt.get('signals')):
        return 'unchanged'

    entry['rebind_rejected'] = receipt
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'written'


ADJUDICATE_ACTIONS = ('assign', 'dismiss')

DISMISS_REASONS = ('variant_ambiguous', 'wrong_product', 'insufficient_evidence')


def adjudicate_gtin(slug, action, gtin=None, reason=None, actor='admin',
                    path=SKUS_PATH):
    """Resolve a GTIN conflict receipt by human judgment. APPEND-ONLY.

    The abstain->human contract's writing half. The original conflict receipt
    (chosen_source, conflict flag, observations, recovery block) is NEVER
    mutated — resolution is an event appended to `gtin_provenance.adjudications`
    (list, created on first use). Readers get the full history: what the
    machine saw, what it refused to decide, and what the human ruled.

    Actions:
      'assign'  — set identity.gtin to `gtin`. The value MUST be one of the
                  receipt's evidenced GTINs (the disagreeing set) — a hand
                  adjudication picks among presented evidence, it does not
                  introduce a new identity claim. Free-text GTINs are a
                  different, heavier operation this deliberately does not offer.
      'dismiss' — leave gtin null with a structured `reason`; the SKU falls to
                  the substrate's Gemma+title fallback identity (the designed
                  behavior for genuinely unresolvable cases, e.g. a slug that
                  is itself ambiguous between two real variants). The event is
                  the terminal marker: /admin stops rendering it and set_gtin
                  refuses machine re-writes over it.

    Preconditions (all fail closed with a status, never a partial write):
      entry exists; identity.gtin is null; provenance is a dict with
      conflict=True; no prior adjudication event (one ruling per receipt —
      re-adjudication is a registry-surgery operation, not an /admin one).

    Returns: 'assigned' | 'dismissed' | 'missing-slug' | 'not-in-conflict' |
    'already-adjudicated' | 'gtin-not-evidenced' | 'bad-action' | 'bad-reason'.
    """
    if action not in ADJUDICATE_ACTIONS:
        return 'bad-action'

    registry = load_registry(path)
    entry = registry.setdefault('skus', {}).get(slug)
    if entry is None:
        return 'missing-slug'

    identity = entry.setdefault('identity', {})
    prov = identity.get('gtin_provenance')
    if (get_gtin(entry) or not isinstance(prov, dict)
            or prov.get('conflict') is not True):
        return 'not-in-conflict'
    if prov.get('adjudications'):
        return 'already-adjudicated'

    event = {
        'action': action,
        'actor': actor,
        'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }

    if action == 'assign':
        evidenced = _evidenced_gtins(prov)
        if not gtin or gtin not in evidenced or _is_cleared_gtin(entry, gtin):
            return 'gtin-not-evidenced'
        event['gtin'] = gtin
        entry['gtin'] = gtin            # the null->value upgrade, human path
        identity.pop('gtin', None)      # single anchor location (substrate)
    else:  # dismiss
        if reason not in DISMISS_REASONS:
            return 'bad-reason'
        event['reason'] = reason

    prov.setdefault('adjudications', []).append(event)
    registry['as_of'] = time.strftime('%Y-%m-%d', time.gmtime())
    _atomic_write(registry, path)
    return 'assigned' if action == 'assign' else 'dismissed'


def _evidenced_gtins(prov):
    """The GTIN set a receipt actually evidences — the only legal assign
    targets. L2 receipts carry the gate's distinct_gtins; L1 receipts derive
    from valid observations (same derivation the conflict flag used)."""
    recovery = prov.get('recovery')
    if isinstance(recovery, dict) and recovery.get('distinct_gtins'):
        return {g for g in recovery['distinct_gtins'] if g}
    return {o.get('gtin14') for o in prov.get('observations', ())
            if isinstance(o, dict) and o.get('valid') and o.get('gtin14')}
