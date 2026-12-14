#!/usr/bin/env python3
"""set_card_photo — put a photo WE host on a card's spine entry, from a plan.

Why (2026-12-14): two brand-new cameras (Canon EOS R8 Mark II, Panasonic LUMIX
SHX1) had a wrong-product listing photo; once that listing was unbound,
image_catalog_sweep found no eBay catalog photo (too new). Lee supplied clean
product photos. They are committed at browser/images/heroes/<slug>.jpg and
served from askmaddi.com; this writes that URL as the entry's image_catalog
through skus_registry.set_image_catalog (upgrade-only; refuses an entry with a
human /admin override), with a provenance receipt.

The card photo then follows the usual reviewed path:
  tools/reanchor_images.py --plan-out ... (review the sheet) ... --apply

A row is refused unless: the slug is on the spine, the URL is exactly
https://askmaddi.com/images/heroes/<slug>.jpg, and that file is in the repo.

Usage (on the box, as askmaddi, from /opt/askmaddi-prod):
  /usr/bin/python3 tools/set_card_photo.py tools/image_plans/<plan>.json           # dry run
  /usr/bin/python3 tools/set_card_photo.py tools/image_plans/<plan>.json --apply

py3.9-safe, stdlib only.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'gateway'))

import skus_registry  # noqa: E402

BASE = 'https://askmaddi.com/images/heroes/'


def check(row, skus, repo=ROOT):
    slug, url = row.get('slug', ''), row.get('url', '')
    if slug not in skus:
        return f'{slug!r} is not on the spine'
    if url != f'{BASE}{slug}.jpg':
        return f'url must be {BASE}{slug}.jpg, not {url!r}'
    if not (Path(repo) / 'browser' / 'images' / 'heroes' / f'{slug}.jpg').is_file():
        return f'browser/images/heroes/{slug}.jpg is not in the repo'
    if not row.get('reason'):
        return 'reason required'
    return None


def run(plan_path, apply=False, path=skus_registry.SKUS_PATH, repo=ROOT, out=sys.stdout):
    plan = json.loads(Path(plan_path).read_text(encoding='utf-8'))
    skus = skus_registry.load_registry(path).get('skus', {})
    worst = 0
    for row in plan['photos']:
        slug = row.get('slug', '?')
        problem = check(row, skus, repo)
        if problem:
            print(f'REFUSED  {slug}: {problem}', file=out)
            worst = 1
            continue
        if not apply:
            cur = (skus[slug].get('identity') or {}).get('image_catalog') or ''
            print(f'ok       {slug}: would set image_catalog '
                  f'{cur or "(empty)"} -> {row["url"]}', file=out)
            continue
        prov = {'method': 'supplied-photo', 'reason': row['reason'],
                'tool': 'set_card_photo', 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        r = skus_registry.set_image_catalog(slug, row['url'], prov, path=path)
        print(f'{r:<8} {slug}: {row["url"]}', file=out)
        if r != 'written':
            worst = 1
    print(('APPLIED' if apply else 'DRY RUN (add --apply)') + f'; worst exit {worst}', file=out)
    return worst


def main():
    ap = argparse.ArgumentParser(description='Set a self-hosted photo on spine entries.')
    ap.add_argument('plan')
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--path', default=str(skus_registry.SKUS_PATH))
    a = ap.parse_args()
    return run(a.plan, a.apply, path=a.path)


if __name__ == '__main__':
    sys.exit(main())
