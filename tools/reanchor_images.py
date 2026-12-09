#!/usr/bin/env python3
"""
reanchor_images — bring a published card's photo up to the spine's current pick.

Why (2026-12-08): a card page takes its photo from the card JSON
(identity.image_thumb), never from the spine at build time. When the spine's
photo changes — a dead listing retired and a live one bound (32 cards on
2026-12-08), an image_catalog capture, an override — the page keeps the old
photo. image_health_check flags these nightly as `mismatch` (39 on 2026-12-08)
and, by design (spec maddi-images-on-spine D5), never republishes on its own:
a photo change goes live only after a person approves it. This tool is that
approval path, in the reanchor_names shape: plan -> human review -> apply.

One fix = identity.image_thumb := the spine pick (image_health_check.spine_pick,
the single copy of the pick rule: override > image_catalog > image). Nothing
else moves: not freshness, not prices, not facts.conflicts (a build-time
record of what the factory chose, never rendered).

  dry run       python3 tools/reanchor_images.py [--plan-out P] [--sheet-out S]
  apply         python3 tools/reanchor_images.py --plan P --apply

--sheet-out writes a before/after photo sheet (HTML) for the review. Rows whose
page shows a different photo anyway (a clean hero in data/hero_images.json, or a
self-hosted copy) are still fixed — so the nightly mismatch flag clears — but
listed separately, because they change nothing a visitor sees.

APPLY IS COMPARE-AND-SWAP per row: written only if the card still holds the
plan's `old` AND the spine still picks the plan's `new` — what was reviewed is
what lands. A spine with no photo never blanks a card ('spine-empty', skipped).

Run on the box as askmaddi from /opt/askmaddi-prod — the DRY RUN too. Card data
is /opt-live (9/02 design): 7 card files are skip-worktree on the box, so their
GitHub copies are stale and git cannot see the difference. A plan built from a
clone carries stale `old` values for them; compare-and-swap refuses those rows
(hasselblad-500-cm, 2026-12-09), but the plan is still wrong. Generate the plan
where the data lives:

  sudo -u askmaddi /usr/bin/python3 tools/reanchor_images.py --plan-out /tmp/plan.json

The nightly rebuild fires on any data/cards diff and banks it
(nightly_used_prices.sh stage 2); skip-worktree cards stay box-only by design.

py3.9-safe, stdlib only.
"""
import argparse
import html
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
from image_health_check import spine_pick  # noqa: E402
from rename_cards import write_card_atomic  # noqa: E402


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _published(manifest):
    cards = manifest.get('cards') if isinstance(manifest, dict) else manifest
    return [c.get('card_id') for c in (cards or []) if c.get('card_id')]


def current_image(card):
    return ((card.get('identity') or {}).get('image_thumb') or '').strip()


def _page_images(manifest):
    cards = manifest.get('cards') if isinstance(manifest, dict) else manifest
    return {c.get('card_id'): (c.get('image_thumb') or '').strip() for c in (cards or [])}


def plan(cards_dir, skus, manifest, heroes, selfhost):
    """(rows, spine_empty) over published cards whose photo differs from the spine.

    `page` is what the published page shows now (the manifest). It can differ
    from the card file: leica-50mm-f2 on 2026-12-08 showed the spine's photo
    while its card file held another, so the next rebuild would have reverted
    the page. Such a card is fixed too, and marked 'page already shows it'."""
    rows, spine_empty = [], []
    pages = _page_images(manifest)
    for slug in _published(manifest):
        path = Path(cards_dir) / f'{slug}.json'
        entry = skus.get(slug)
        if entry is None or not path.exists():
            continue
        card = json.loads(path.read_text(encoding='utf-8'))
        old, new = current_image(card), spine_pick(entry)
        if old == new:
            continue
        if not new:
            spine_empty.append(slug)
            continue
        if slug in heroes:
            shown = 'hidden by clean hero'
        elif slug in selfhost:
            shown = 'hidden by self-hosted copy'
        elif pages.get(slug) == new:
            shown = 'page already shows it'
        else:
            shown = 'card photo'
        rows.append({'slug': slug,
                     'name': (card.get('identity') or {}).get('display_name') or slug,
                     'old': old, 'new': new, 'page': pages.get(slug) or old,
                     'shown': shown})
    return rows, spine_empty


def sheet_html(rows, generated_at):
    def block(title, items):
        if not items:
            return ''
        cells = []
        for r in items:
            cells.append(
                '<div class="row"><div class="name">%s<br><code>%s</code></div>'
                '<figure><img src="%s" loading="lazy"><figcaption>now</figcaption></figure>'
                '<figure><img src="%s" loading="lazy"><figcaption>proposed</figcaption></figure></div>'
                % (html.escape(r['name']), html.escape(r['slug']),
                   html.escape(r.get('page') or r['old'] or ''), html.escape(r['new'])))
        return '<h2>%s (%d)</h2>%s' % (html.escape(title), len(items), ''.join(cells))
    visible = [r for r in rows if r['shown'] == 'card photo']
    hidden = [r for r in rows if r['shown'] != 'card photo']
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>AskMaddi photo review</title><style>'
            'body{font:15px/1.4 -apple-system,Segoe UI,sans-serif;margin:24px;color:#1e2430}'
            '.row{display:grid;grid-template-columns:220px 1fr 1fr;gap:16px;align-items:center;'
            'border-top:1px solid #ddd;padding:12px 0}'
            'img{max-width:100%%;max-height:220px;object-fit:contain;background:#f4f4f4}'
            'figure{margin:0;text-align:center}figcaption{font-size:12px;color:#666}'
            'code{font-size:12px;color:#666}</style></head><body>'
            '<h1>Card photo review</h1><p>Generated %s. Each row: the photo the card shows now, '
            'and the spine\'s current photo. Approve the plan file only if every proposed photo '
            'shows the named product.</p>%s%s</body></html>'
            % (html.escape(generated_at),
               block('Visitors will see the change', visible),
               block('No visible change (the page already shows it, or shows another photo)', hidden)))


def apply_plan(plan_rows, cards_dir, skus, out=print):
    counts = {}
    for r in plan_rows:
        slug = r['slug']
        path = Path(cards_dir) / f'{slug}.json'
        entry = skus.get(slug)
        if entry is None or not path.exists():
            result = 'missing'
        else:
            card = json.loads(path.read_text(encoding='utf-8'))
            have, pick = current_image(card), spine_pick(entry)
            if have == r['new']:
                result = 'already'
            elif have != r['old']:
                result = 'refused: card changed since review'
            elif pick != r['new']:
                result = 'refused: spine changed since review'
            else:
                card.setdefault('identity', {})['image_thumb'] = r['new']
                write_card_atomic(path, card)
                result = 'written'
        counts[result] = counts.get(result, 0) + 1
        out('  %-36s %s' % (result, slug))
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('--cards-dir', default=str(REPO / 'data' / 'cards'))
    ap.add_argument('--skus', default=str(REPO / 'data' / 'skus.json'))
    ap.add_argument('--manifest', default=str(REPO / 'browser' / 'cards-manifest.json'))
    ap.add_argument('--heroes', default=str(REPO / 'data' / 'hero_images.json'))
    ap.add_argument('--selfhost', default=str(REPO / 'data' / 'selfhost_images.json'))
    ap.add_argument('--plan-out', help='write the plan (JSON) here')
    ap.add_argument('--sheet-out', help='write the before/after photo sheet (HTML) here')
    ap.add_argument('--plan', help='a reviewed plan to apply')
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args(argv)

    skus = _load(a.skus, {}).get('skus', {})
    if a.apply:
        if not a.plan:
            ap.error('--apply needs --plan (a reviewed plan file)')
        rows = _load(a.plan, {}).get('rows')
        if rows is None:
            print('cannot read plan %s' % a.plan)
            return 2
        counts = apply_plan(rows, a.cards_dir, skus)
        print('APPLIED: ' + ', '.join('%s %d' % kv for kv in sorted(counts.items())))
        if counts.get('written'):
            print('pages refresh on the next nightly rebuild (fires on any data/cards diff)')
        return 0

    rows, spine_empty = plan(a.cards_dir, skus, _load(a.manifest, {}),
                             _load(a.heroes, {}).get('heroes', {}),
                             _load(a.selfhost, {}).get('images', {}))
    generated = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    for r in rows:
        print('  %-28s %s' % (r['shown'], r['slug']))
    for s in spine_empty:
        print('  %-28s %s' % ('spine-empty (skipped)', s))
    vis = sum(1 for r in rows if r['shown'] == 'card photo')
    print('DRY RUN: %d to refresh (%d visible), %d spine-empty' % (len(rows), vis, len(spine_empty)))
    if a.plan_out:
        Path(a.plan_out).write_text(json.dumps({'generated_at': generated, 'rows': rows},
                                               indent=2, ensure_ascii=False), encoding='utf-8')
        print('plan -> %s' % a.plan_out)
    if a.sheet_out:
        Path(a.sheet_out).write_text(sheet_html(rows, generated), encoding='utf-8')
        print('sheet -> %s' % a.sheet_out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
