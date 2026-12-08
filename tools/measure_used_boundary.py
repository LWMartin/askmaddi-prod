#!/usr/bin/env python3
"""
measure_used_boundary.py — offline measure of the used-price model-code boundary
(refresh_used_prices.MADDI_USED_BOUNDARY), switch OFF vs ON, on the SAME captured
gateway responses. Makes no network call and writes no card.

Capture first (one gateway call per card, paced; dry run writes no card):

    python3 tools/refresh_used_prices.py --cards-dir data/cards/ --dry-run \
        --capture /tmp/used_capture --sleep 1

Then:

    python3 tools/measure_used_boundary.py --cards-dir data/cards/ \
        --capture /tmp/used_capture --flips /tmp/used_flips.tsv

Prints per card whose survivor set changes: n OFF -> n ON, bands OFF -> ON
(GATED when ON falls under MIN_SAMPLE), and each dropped listing. The TSV has one
row per dropped listing for labelling (card, query, price, condition, title).
Pre-registration: phantom-ops
claude/notes/2026-12-08-askmaddi-used-price-boundary-preregistration.md
"""
import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refresh_used_prices as rup  # noqa: E402


@contextlib.contextmanager
def switch(on):
    old = os.environ.get(rup.BOUNDARY_ENV)
    os.environ[rup.BOUNDARY_ENV] = '1' if on else '0'
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(rup.BOUNDARY_ENV, None)
        else:
            os.environ[rup.BOUNDARY_ENV] = old


def survivors(items, query):
    """The listings compute_bands would admit before trimming: (title, price, cond)."""
    toks = rup.significant_tokens(query)
    out = []
    for it in items:
        if rup.condition_slug(it.get('condition')) is None:
            continue
        title = it.get('name') or ''
        if not rup.listing_matches(title, toks):
            continue
        price = rup.parse_price(it)
        if price is None:
            continue
        out.append((title, price, it.get('condition') or ''))
    return out


def measure(cards_dir, capture_dir):
    """[{card, query, off_n, on_n, off_bands, on_bands, dropped, added}] for every
    captured card (changed or not)."""
    rows = []
    for fx in sorted(Path(capture_dir).glob('*.json')):
        card_path = Path(cards_dir) / fx.name
        if not card_path.is_file():
            continue
        data = json.loads(fx.read_text(encoding='utf-8'))
        card = json.loads(card_path.read_text(encoding='utf-8'))
        query = data.get('query') or ((card.get('pricing') or {}).get('used_query')
                                      or card['identity']['display_name'])
        items = data.get('items') or []
        with switch(False):
            s_off = survivors(items, query)
            b_off, n_off = rup.compute_bands(items, query)
        with switch(True):
            s_on = survivors(items, query)
            b_on, n_on = rup.compute_bands(items, query)
        k_on = {(t, p) for t, p, _ in s_on}
        k_off = {(t, p) for t, p, _ in s_off}
        rows.append({
            'card': fx.stem, 'query': query, 'items': len(items),
            'off_n': n_off, 'on_n': n_on, 'off_bands': b_off, 'on_bands': b_on,
            'off_kept': len(s_off), 'on_kept': len(s_on),
            'dropped': [x for x in s_off if (x[0], x[1]) not in k_on],
            'added': [x for x in s_on if (x[0], x[1]) not in k_off],
        })
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument('--cards-dir', default='data/cards/')
    ap.add_argument('--capture', required=True)
    ap.add_argument('--flips', help='write one TSV row per dropped listing')
    a = ap.parse_args(argv)
    rows = measure(a.cards_dir, a.capture)
    changed = [r for r in rows if r['dropped'] or r['added']]
    for r in changed:
        lo = lambda b: f"${int(min(b.values()))}" if b else 'GATED'
        print(f"\n{r['card']}  q={r['query']!r}  matched {r['off_kept']}->{r['on_kept']}"
              f"  from {lo(r['off_bands'])} -> {lo(r['on_bands'])}")
        for t, p, c in r['dropped']:
            print(f"    - ${p:>8.2f}  {c[:14]:14}  {t}")
        for t, p, c in r['added']:
            print(f"    + ${p:>8.2f}  {c[:14]:14}  {t}")
    n_drop = sum(len(r['dropped']) for r in rows)
    n_add = sum(len(r['added']) for r in rows)
    gated = [r['card'] for r in rows if r['off_bands'] and not r['on_bands']]
    moved = [r['card'] for r in rows if r['off_bands'] and r['on_bands']
             and min(r['off_bands'].values()) != min(r['on_bands'].values())]
    print(f"\n{len(rows)} cards measured; {len(changed)} changed; "
          f"{n_drop} listings dropped, {n_add} added")
    print(f"newly gated ({len(gated)}): {' '.join(gated)}")
    print(f"'from' price moved ({len(moved)}): {' '.join(moved)}")
    if a.flips:
        with open(a.flips, 'w', encoding='utf-8') as fh:
            fh.write('card\tquery\tprice\tcondition\ttitle\n')
            for r in rows:
                for t, p, c in r['dropped']:
                    fh.write(f"{r['card']}\t{r['query']}\t{p}\t{c}\t{t}\n")
        print(f'flips: {a.flips}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
