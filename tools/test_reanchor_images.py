"""reanchor_images: plan the published cards whose photo trails the spine, show
them for review, and apply exactly what was reviewed — the photo and nothing else."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reanchor_images as RI  # noqa: E402

OLD = 'https://i.ebayimg.com/images/g/OLD/s-l1600.jpg'
NEW = 'https://i.ebayimg.com/images/g/NEW/s-l1600.jpg'
CAT = 'https://i.ebayimg.com/images/g/CAT/s-l1600.jpg'


def _card(slug, img):
    return {'card_id': slug, 'identity': {'display_name': slug.title(), 'image_thumb': img},
            'pricing': {'used_market': {'bands': {'good': 400}}},
            'freshness': {'last_built': '2026-11-01'},
            'facts': {'conflicts': [{'field': 'identity.image_thumb', 'canonical': img}]}}


@pytest.fixture
def site(tmp_path):
    cards = tmp_path / 'cards'
    cards.mkdir()
    spec = {
        'moved':      (OLD, {'identity': {'image': NEW}}),
        'catalog':    (OLD, {'identity': {'image': NEW, 'image_catalog': CAT}}),
        'override':   (OLD, {'identity': {'image': NEW}, 'overrides': {'image_thumb': CAT}}),
        'same':       (NEW, {'identity': {'image': NEW}}),
        'empty':      (OLD, {'identity': {}}),
        'hero':       (OLD, {'identity': {'image': NEW}}),
        'selfhosted': (OLD, {'identity': {'image': NEW}}),
        'unpublished': (OLD, {'identity': {'image': NEW}}),
        'drifted':    (OLD, {'identity': {'image': NEW}}),   # page shows NEW, file holds OLD
    }
    for slug, (img, _) in spec.items():
        (cards / f'{slug}.json').write_text(json.dumps(_card(slug, img), indent=2))
    skus = {s: e for s, (_, e) in spec.items()}
    manifest = {'cards': [{'card_id': s, 'image_thumb': NEW if s == 'drifted' else img}
                          for s, (img, _) in spec.items() if s != 'unpublished']}
    return {'cards': cards, 'skus': skus, 'manifest': manifest,
            'heroes': {'hero': {'url': 'https://upload.wikimedia.org/x.jpg'}},
            'selfhost': {'selfhosted': {'file': 'images/heroes/selfhosted.jpg'}}}


def _plan(site):
    return RI.plan(site['cards'], site['skus'], site['manifest'], site['heroes'], site['selfhost'])


def test_plan_lists_only_published_cards_that_trail_the_spine(site):
    rows, empty = _plan(site)
    by = {r['slug']: r for r in rows}
    assert set(by) == {'moved', 'catalog', 'override', 'hero', 'selfhosted', 'drifted'}
    assert by['moved']['new'] == NEW and by['moved']['old'] == OLD
    # the spine's pick rule: override > image_catalog > image
    assert by['catalog']['new'] == CAT and by['override']['new'] == CAT
    assert empty == ['empty']                      # never blanks a card


def test_plan_says_which_changes_a_visitor_sees(site):
    shown = {r['slug']: r['shown'] for r in _plan(site)[0]}
    assert shown['moved'] == 'card photo'
    assert shown['hero'] == 'hidden by clean hero'
    assert shown['selfhosted'] == 'hidden by self-hosted copy'
    # leica-50mm-f2 2026-12-08: the page already shows the spine photo; the
    # card FILE drifted, and the next rebuild would have reverted the page.
    assert shown['drifted'] == 'page already shows it'


def test_apply_writes_the_photo_and_nothing_else(site):
    rows, _ = _plan(site)
    path = site['cards'] / 'moved.json'
    before = json.loads(path.read_text())
    counts = RI.apply_plan([r for r in rows if r['slug'] == 'moved'], site['cards'],
                           site['skus'], out=lambda s: None)
    assert counts == {'written': 1}
    after = json.loads(path.read_text())
    assert after['identity']['image_thumb'] == NEW
    after['identity']['image_thumb'] = OLD
    assert after == before                         # prices, freshness, facts untouched
    text = path.read_text()
    assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False)  # byte-exact, no trailing newline


def test_apply_is_compare_and_swap(site):
    rows, _ = _plan(site)
    row = next(r for r in rows if r['slug'] == 'moved')
    # card changed since review
    p = site['cards'] / 'moved.json'
    c = json.loads(p.read_text()); c['identity']['image_thumb'] = 'https://x/other.jpg'
    p.write_text(json.dumps(c, indent=2))
    assert RI.apply_plan([row], site['cards'], site['skus'], out=lambda s: None) == \
        {'refused: card changed since review': 1}
    # spine changed since review
    c['identity']['image_thumb'] = OLD
    p.write_text(json.dumps(c, indent=2))
    skus = dict(site['skus']); skus['moved'] = {'identity': {'image': 'https://x/newer.jpg'}}
    assert RI.apply_plan([row], site['cards'], skus, out=lambda s: None) == \
        {'refused: spine changed since review': 1}
    # applied twice: the second is a no-op
    assert RI.apply_plan([row], site['cards'], site['skus'], out=lambda s: None) == {'written': 1}
    assert RI.apply_plan([row], site['cards'], site['skus'], out=lambda s: None) == {'already': 1}


def test_sheet_shows_both_photos_and_separates_hidden_rows(site):
    rows, _ = _plan(site)
    page = RI.sheet_html(rows, 't')
    assert OLD in page and NEW in page and CAT in page
    assert 'Visitors will see the change (3)' in page
    assert 'No visible change (the page already shows it, or shows another photo) (3)' in page


def test_main_dry_run_writes_plan_and_sheet_but_no_cards(site, tmp_path):
    for k in ('skus', 'manifest', 'heroes', 'selfhost'):
        wrap = {'skus': {'skus': site['skus']}, 'manifest': site['manifest'],
                'heroes': {'heroes': site['heroes']}, 'selfhost': {'images': site['selfhost']}}[k]
        (tmp_path / f'{k}.json').write_text(json.dumps(wrap))
    snap = {p.name: p.read_text() for p in site['cards'].iterdir()}
    args = ['--cards-dir', str(site['cards'])] + sum(
        [[f'--{k}', str(tmp_path / f'{k}.json')] for k in ('skus', 'manifest', 'heroes', 'selfhost')], [])
    assert RI.main(args + ['--plan-out', str(tmp_path / 'plan.json'),
                           '--sheet-out', str(tmp_path / 'sheet.html')]) == 0
    assert {p.name: p.read_text() for p in site['cards'].iterdir()} == snap
    plan = json.loads((tmp_path / 'plan.json').read_text())
    assert len(plan['rows']) == 6
    assert RI.main(args + ['--plan', str(tmp_path / 'plan.json'), '--apply']) == 0
    assert json.loads((site['cards'] / 'moved.json').read_text())['identity']['image_thumb'] == NEW
    with pytest.raises(SystemExit):
        RI.main(args + ['--apply'])
