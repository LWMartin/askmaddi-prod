#!/usr/bin/env python3
"""Retire ended eBay listings from the spine, keeping their photos.

WHY (2026-12-08)
The nightly image_health_check reports `dead-listing` (getItem 404) for spine
entries whose bound eBay listing has ended — 74 on 2026-12-08. Nothing acted on
it. The cards still render, because every card's used button is an eBay SEARCH,
but a dead listing is a dead anchor: no live price, and a seller photo eBay will
eventually purge. tools/bind_listing.py can bind a live listing, but only onto
an entry whose slot is empty and that carries a receipt — and the only door that
empties a slot, unbind_listing, is for WRONG-product listings and clears the
photo too. skus_registry.retire_dead_listing is the dead-listing door: it clears
the item id, affiliate link and seen price, keeps the photo, and leaves a
'dead-listing' receipt.

WHAT THIS DOES
1. Reads the dead-listing findings from an image-health signal (the latest in
   --signals, or --signal FILE).
2. Skips any entry whose bound listing is no longer the one reported (rotated).
3. RE-CHECKS every listing now through the local gateway and retires only those
   that answer 404 today. 'alive' and 'unknown' (throttle, outage) are left
   alone and reported — a stale or wrong signal can never remove a live listing.
   Paced 0.5 s between checks.
4. Dry run by default; --apply writes, one compare-and-swap per entry.

Then: tools/bind_listing.py --all-unbound selects these entries and binds a live
listing that states the part number (its photo replaces the old one). Cards pick
up the change on their next render through the publish gate.

MUST RUN ON THE BOX AS askmaddi (the spine's only writer):

  sudo -u askmaddi python3 tools/retire_dead_listings.py
  sudo -u askmaddi python3 tools/retire_dead_listings.py --apply

Exit 0 = done (or would be). Exit 2 = no signal / no findings to read.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'gateway'))
sys.path.insert(0, str(ROOT / 'tools'))

import skus_registry  # noqa: E402
from image_health_check import listing_state, _gateway_resolver  # noqa: E402

DEFAULT_SIGNALS = '/home/askmaddi/.askmaddi-bot/signals'
DEFAULT_GATEWAY = 'http://127.0.0.1:5001'
PACE_S = 0.5


def latest_signal(signals_dir):
    files = sorted(Path(signals_dir).glob('image-health-*.json'))
    return files[-1] if files else None


def dead_findings(signal_path):
    """[(slug, item_id)] from one signal file, first occurrence per slug."""
    data = json.loads(Path(signal_path).read_text(encoding='utf-8'))
    out, seen = [], set()
    for f in data.get('findings') or []:
        if f.get('kind') != 'dead-listing':
            continue
        slug, item = f.get('slug'), str(f.get('item_id') or '').strip()
        if slug and item and slug not in seen:
            seen.add(slug)
            out.append((slug, item))
    return out


def plan(findings, skus, resolve, sleep=time.sleep, pace=PACE_S):
    """Classify each finding: retire | rotated | missing | alive-now | unknown-now."""
    rows = []
    checked = 0
    for slug, item in findings:
        entry = skus.get(slug)
        if entry is None:
            rows.append((slug, item, 'missing'))
            continue
        bound = str(skus_registry.get_marketplace_id(entry, 'ebay_legacy_item_id') or '').strip()
        if bound != item:
            rows.append((slug, item, 'rotated'))
            continue
        if checked:
            sleep(pace)
        checked += 1
        state = listing_state(item, resolve)
        rows.append((slug, item, {'dead': 'retire', 'alive': 'alive-now'}.get(state, 'unknown-now')))
    return rows


def run(*, signal=None, signals_dir=DEFAULT_SIGNALS, gateway=DEFAULT_GATEWAY,
        apply=False, path=None, resolve=None, sleep=time.sleep, out=print):
    sig = Path(signal) if signal else latest_signal(signals_dir)
    if not sig or not sig.exists():
        out(f'no image-health signal found ({signal or signals_dir})')
        return 2
    findings = dead_findings(sig)
    if not findings:
        out(f'{sig.name}: no dead-listing findings')
        return 2
    reg_path = path or skus_registry.SKUS_PATH
    skus = skus_registry.load_registry(reg_path).get('skus', {})
    resolve = resolve or _gateway_resolver(gateway)
    rows = plan(findings, skus, resolve, sleep=sleep)

    verified_at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    counts = {}
    for slug, item, verdict in rows:
        result = verdict
        if verdict == 'retire' and apply:
            result = skus_registry.retire_dead_listing(
                slug, item,
                {'method': 'retire_dead_listings', 'signal': sig.name,
                 'verified_404_at': verified_at},
                path=reg_path)
        counts[result] = counts.get(result, 0) + 1
        out(f'  {result:12} {slug}  (item {item})')

    mode = 'APPLIED' if apply else 'DRY RUN'
    out(f'{mode} from {sig.name}: ' + ', '.join(f'{k} {v}' for k, v in sorted(counts.items())))
    if apply and counts.get('retired'):
        out('next: sudo -u askmaddi python3 tools/bind_listing.py --all-unbound   (dry run, then --commit)')
    elif not apply and counts.get('retire'):
        out('re-run with --apply to retire them')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('--signal', help='one image-health signal file (default: latest in --signals)')
    ap.add_argument('--signals', default=DEFAULT_SIGNALS)
    ap.add_argument('--gateway', default=DEFAULT_GATEWAY)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--path', default=None, help='skus.json (default: the spine)')
    a = ap.parse_args(argv)
    return run(signal=a.signal, signals_dir=a.signals, gateway=a.gateway,
               apply=a.apply, path=a.path)


if __name__ == '__main__':
    sys.exit(main())
