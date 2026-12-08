"""clear_gtin (2026-12-08): a wrong-product GTIN comes off with a receipt, and
every GTIN writer refuses it afterwards. Fixture: the real nikon-z70 entry as it
stood 2026-12-08 (Z 7II listing, part number and GTIN), frozen."""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skus_registry as reg  # noqa: E402

FROZEN = Path(__file__).resolve().parent.parent / 'tools' / 'fixtures' / 'clear_gtin_z70_entry.json'
Z7II = '00018208016532'
PROV = {'method': 'clear-wrong-product-gtin', 'reason': 'Z 7II GTIN', 'tool': 'test'}


def _spine(tmp_path):
    entry = json.loads(FROZEN.read_text())['nikon-z70']
    p = tmp_path / 'skus.json'
    p.write_text(json.dumps({'version': '0.1.0', 'skus': {'nikon-z70': entry}}))
    return p


def _e(p):
    return json.loads(p.read_text())['skus']['nikon-z70']


def test_clear_moves_anchor_and_receipt(tmp_path):
    p = _spine(tmp_path)
    old_prov = _e(p)['identity']['gtin_provenance']
    assert reg.clear_gtin('nikon-z70', '018208016532', PROV, path=p) == 'cleared'
    e = _e(p)
    assert reg.get_gtin(e) is None and 'gtin_provenance' not in e['identity']
    [r] = e['cleared_gtins']
    assert r['gtin'] == Z7II and r['gtin_provenance'] == old_prov and r['reason'] == 'Z 7II GTIN'
    assert e['needs_review'] is True
    # nothing else moved
    assert e['identity']['mpn'] == 'Z7IIBKUS' and e['facet'] == 'body'


def test_clear_is_compare_and_swap(tmp_path):
    p = _spine(tmp_path)
    before = p.read_text()
    assert reg.clear_gtin('nikon-z70', '00018208015917', PROV, path=p) == 'stale-expect'
    assert reg.clear_gtin('nikon-z70', '', PROV, path=p) == 'stale-expect'
    assert reg.clear_gtin('ghost', Z7II, PROV, path=p) == 'missing-slug'
    assert p.read_text() == before
    assert reg.clear_gtin('nikon-z70', Z7II, PROV, path=p) == 'cleared'
    assert reg.clear_gtin('nikon-z70', Z7II, PROV, path=p) == 'no-gtin'


def test_set_gtin_refuses_a_cleared_gtin_and_admits_another(tmp_path):
    p = _spine(tmp_path)
    reg.clear_gtin('nikon-z70', Z7II, PROV, path=p)
    assert reg.set_gtin('nikon-z70', '018208016532', {'x': 1}, path=p) == 'skipped-cleared'
    assert reg.get_gtin(_e(p)) is None
    assert reg.set_gtin('nikon-z70', '00018208020297', {'x': 1}, path=p) == 'written'


def test_a_resolve_carrying_the_cleared_gtin_arrives_empty_handed(tmp_path):
    """A replace (rebind to another Z 7II listing) must not stamp it back, and
    the receipt rides along."""
    p = _spine(tmp_path)
    incoming = copy.deepcopy(_e(p))
    reg.clear_gtin('nikon-z70', Z7II, PROV, path=p)
    incoming['marketplace_ids']['ebay_legacy_item_id'] = '999'
    merged = reg._merge_enrichment(_e(p), incoming)
    assert reg.get_gtin(merged) is None
    assert 'gtin_provenance' not in merged['identity']
    assert [r['gtin'] for r in merged['cleared_gtins']] == [Z7II]


def test_a_resolve_with_a_different_gtin_still_lands(tmp_path):
    p = _spine(tmp_path)
    incoming = copy.deepcopy(_e(p))
    reg.clear_gtin('nikon-z70', Z7II, PROV, path=p)
    incoming['gtin'] = '00018208020297'
    merged = reg._merge_enrichment(_e(p), incoming)
    assert reg.get_gtin(merged) == '00018208020297'
    assert merged['cleared_gtins'][0]['gtin'] == Z7II


def test_cleared_entry_leaves_the_identity_joins(tmp_path):
    """The point of the door: a Z 7II GTIN no longer routes to nikon-z70."""
    p = _spine(tmp_path)
    assert reg.find_by_product_identity(gtin=Z7II, path=p) == ['nikon-z70']
    reg.clear_gtin('nikon-z70', Z7II, PROV, path=p)
    assert reg.find_by_product_identity(gtin=Z7II, path=p) == []
