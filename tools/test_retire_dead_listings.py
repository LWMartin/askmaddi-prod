"""retire_dead_listing (door) + retire_dead_listings (tool).

The door clears only what points at the ended listing and keeps the photo; the
receipt makes the existing rebind path (bind_listing --all-unbound) pick the
entry up. The tool retires only what answers 404 NOW.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'gateway'))

import bind_listing as bl  # noqa: E402
import retire_dead_listings as rdl  # noqa: E402
import skus_registry as sr  # noqa: E402

PHOTO = 'https://i.ebayimg.com/images/g/OLD/s-l1600.jpg'
CATALOG = 'https://i.ebayimg.com/images/g/CAT/s-l1600.jpg'


def _entry(item='111', **ident_over):
    ident = {'brand': 'Canon', 'mpn': '2101C002', 'market_title': 'Canon EF 40mm f/2.8 STM',
             'image': PHOTO, 'image_catalog': CATALOG,
             'image_provenance': {'query': 'Canon 2101C002'},
             'price_seen': {'value': '129.00', 'currency': 'USD', 'as_of': 't'}}
    ident.update(ident_over)
    return {'vendor': 'Canon', 'model': '40mm f2.8', 'facet': 'lens',
            'identity': ident,
            'marketplace_ids': {'ebay_legacy_item_id': item, 'ebay_epid': 'E40'},
            'affiliate': {'ebay_epn_url': f'https://ebay/itm/{item}?campid=1'}}


def _spine(tmp_path, entries):
    p = tmp_path / 'skus.json'
    p.write_text(json.dumps({'version': sr.SCHEMA_VERSION, 'skus': entries}))
    return p


def _load(p, slug):
    return json.loads(p.read_text())['skus'][slug]


# ─── the door ───────────────────────────────────────────────────────────────

def test_retire_clears_the_listing_and_keeps_the_photo(tmp_path):
    p = _spine(tmp_path, {'canon-40mm-f2-8': _entry()})
    assert sr.retire_dead_listing('canon-40mm-f2-8', '111', {'method': 't'}, path=p) == 'retired'
    e = _load(p, 'canon-40mm-f2-8')
    assert e['marketplace_ids']['ebay_legacy_item_id'] == ''
    assert e['affiliate']['ebay_epn_url'] == ''
    assert 'price_seen' not in e['identity']
    # kept: the right product's photo, catalog image, title, catalog id
    assert e['identity']['image'] == PHOTO
    assert e['identity']['image_catalog'] == CATALOG
    assert e['identity']['image_provenance'] == {'query': 'Canon 2101C002'}
    assert e['identity']['market_title'] == 'Canon EF 40mm f/2.8 STM'
    assert e['marketplace_ids']['ebay_epid'] == 'E40'
    assert e['identity']['mpn'] == '2101C002' and e['facet'] == 'lens'
    [r] = e['unbound_listings']
    assert r['item_id'] == '111' and r['reason'] == 'dead-listing' and r['kept_photo'] is True
    assert r['price_seen']['value'] == '129.00'
    assert r['affiliate_url'].startswith('https://ebay/itm/111')


def test_retire_is_compare_and_swap(tmp_path):
    p = _spine(tmp_path, {'canon-40mm-f2-8': _entry()})
    before = p.read_text()
    assert sr.retire_dead_listing('canon-40mm-f2-8', '999', {}, path=p) == 'stale-expect'
    assert sr.retire_dead_listing('canon-40mm-f2-8', '', {}, path=p) == 'stale-expect'
    assert sr.retire_dead_listing('ghost', '111', {}, path=p) == 'missing-slug'
    assert p.read_text() == before
    assert sr.retire_dead_listing('canon-40mm-f2-8', '111', {}, path=p) == 'retired'
    assert sr.retire_dead_listing('canon-40mm-f2-8', '111', {}, path=p) == 'no-listing'


def test_provenance_cannot_relabel_the_reason(tmp_path):
    p = _spine(tmp_path, {'canon-40mm-f2-8': _entry()})
    sr.retire_dead_listing('canon-40mm-f2-8', '111', {'reason': 'wrong product'}, path=p)
    assert _load(p, 'canon-40mm-f2-8')['unbound_listings'][0]['reason'] == 'dead-listing'


def test_old_shape_entry_keeps_its_catalog_id(tmp_path):
    e = _entry()
    del e['marketplace_ids']
    e['identity'].update({'legacy_item_id': '111', 'epid': 'E40'})
    p = _spine(tmp_path, {'old': e})
    assert sr.retire_dead_listing('old', '111', {}, path=p) == 'retired'
    after = _load(p, 'old')
    assert sr.get_marketplace_id(after, 'ebay_legacy_item_id') == ''
    assert sr.get_marketplace_id(after, 'ebay_epid') == 'E40'
    assert 'legacy_item_id' not in after['identity']


def test_retired_entry_rebinds_through_the_existing_path(tmp_path):
    """The point of the receipt: bind_listing --all-unbound selects the entry,
    refuses the dead item, and a live listing's photo replaces the old one."""
    p = _spine(tmp_path, {'canon-40mm-f2-8': _entry()})
    sr.retire_dead_listing('canon-40mm-f2-8', '111', {}, path=p)
    skus = sr.load_registry(p)['skus']
    assert bl.selected(skus, all_unbound=True) == (['canon-40mm-f2-8'], [])
    dead = {'identity': {'legacy_item_id': '111', 'market_title': 'x', 'image': 'y'}}
    assert sr.bind_listing('canon-40mm-f2-8', dead, {}, path=p) == 'previously-unbound'
    live = {'identity': {'legacy_item_id': '222', 'epid': 'E40', 'mpn': '2101C002',
                         'market_title': 'Canon EF 40mm f/2.8 STM pancake',
                         'image': 'https://i.ebayimg.com/images/g/NEW/s-l1600.jpg',
                         'image_catalog': 'https://other',
                         'price_seen': {'value': '119.00'}},
            'affiliate_url': 'https://ebay/itm/222?campid=1'}
    assert sr.bind_listing('canon-40mm-f2-8', live, {}, path=p) == 'bound'
    e = _load(p, 'canon-40mm-f2-8')
    assert e['identity']['image'].endswith('/NEW/s-l1600.jpg')
    assert e['identity']['image_catalog'] == CATALOG     # a capture is never clobbered
    assert e['marketplace_ids']['ebay_legacy_item_id'] == '222'


# ─── the tool ───────────────────────────────────────────────────────────────

def _signal(tmp_path, findings, name='image-health-1796704713.json'):
    d = tmp_path / 'signals'
    d.mkdir(exist_ok=True)
    f = d / name
    f.write_text(json.dumps({'ts': 't', 'tool': 'image_health_check',
                             'findings': findings, 'inconclusive': []}))
    return d, f


def _resolver(states):
    """item_id -> 'dead' | 'alive' | 'throttle' | 'boom'"""
    calls = []

    def resolve(v1):
        item = v1.split('|')[1]
        calls.append(item)
        s = states[item]
        if s == 'alive':
            return 200, {}
        if s == 'dead':
            return 502, {'upstream_status': 404}
        if s == 'throttle':
            return 502, {'upstream_status': 429}
        raise RuntimeError('gateway down')
    resolve.calls = calls
    return resolve


def _setup(tmp_path):
    p = _spine(tmp_path, {
        'dead-now': _entry('1'),
        'came-back': _entry('2'),
        'throttled': _entry('3'),
        'gateway-down': _entry('4'),
        'rotated': _entry('55'),
    })
    findings = [{'slug': s, 'kind': 'dead-listing', 'item_id': i, 'detail': ''}
                for s, i in (('dead-now', '1'), ('came-back', '2'), ('throttled', '3'),
                             ('gateway-down', '4'), ('rotated', '5'), ('gone', '6'),
                             ('dead-now', '1'))]
    findings.append({'slug': 'x', 'kind': 'mismatch', 'detail': ''})
    d, f = _signal(tmp_path, findings)
    res = _resolver({'1': 'dead', '2': 'alive', '3': 'throttle', '4': 'boom'})
    return p, d, f, res


def test_dry_run_classifies_and_writes_nothing(tmp_path):
    p, d, _, res = _setup(tmp_path)
    before = p.read_text()
    lines = []
    assert rdl.run(signals_dir=d, path=p, resolve=res, sleep=lambda s: None,
                   out=lines.append) == 0
    assert p.read_text() == before
    verdicts = {l.split()[1]: l.split()[0] for l in lines if l.startswith('  ')}
    assert verdicts == {'dead-now': 'retire', 'came-back': 'alive-now',
                        'throttled': 'unknown-now', 'gateway-down': 'unknown-now',
                        'rotated': 'rotated', 'gone': 'missing'}
    # only entries still bound to the reported item are checked, each once
    assert sorted(res.calls) == ['1', '2', '3', '4']


def test_apply_retires_only_what_answers_404_now(tmp_path):
    p, d, _, res = _setup(tmp_path)
    assert rdl.run(signals_dir=d, path=p, resolve=res, sleep=lambda s: None,
                   apply=True, out=lambda s: None) == 0
    skus = json.loads(p.read_text())['skus']
    assert skus['dead-now']['marketplace_ids']['ebay_legacy_item_id'] == ''
    assert skus['dead-now']['identity']['image'] == PHOTO
    r = skus['dead-now']['unbound_listings'][0]
    assert r['method'] == 'retire_dead_listings' and r['signal'] == 'image-health-1796704713.json'
    for kept, item in (('came-back', '2'), ('throttled', '3'), ('gateway-down', '4'), ('rotated', '55')):
        assert skus[kept]['marketplace_ids']['ebay_legacy_item_id'] == item
        assert 'unbound_listings' not in skus[kept]


def test_checks_are_paced(tmp_path):
    p, d, _, res = _setup(tmp_path)
    sleeps = []
    rdl.run(signals_dir=d, path=p, resolve=res, sleep=sleeps.append, out=lambda s: None)
    assert sleeps == [rdl.PACE_S] * 3        # between 4 checks, not before the first


def test_latest_signal_is_used(tmp_path):
    p, d, _, res = _setup(tmp_path)
    _signal(tmp_path, [], name='image-health-1700000000.json')   # older, empty
    assert rdl.latest_signal(d).name == 'image-health-1796704713.json'


def test_no_signal_or_no_findings_exits_2(tmp_path):
    p = _spine(tmp_path, {})
    assert rdl.run(signals_dir=tmp_path / 'none', path=p, resolve=_resolver({}),
                   out=lambda s: None) == 2
    d, _ = _signal(tmp_path, [{'slug': 'x', 'kind': 'mismatch', 'detail': ''}])
    assert rdl.run(signals_dir=d, path=p, resolve=_resolver({}), out=lambda s: None) == 2
