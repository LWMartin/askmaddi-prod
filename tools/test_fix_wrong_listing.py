"""fix_wrong_listing: refuses unless the spine holds exactly the wrong values
named; dry run writes nothing; apply corrects the mpn THEN unbinds."""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'gateway'))
import fix_wrong_listing as f  # noqa: E402

# The real entries as they stood BEFORE the corrections, frozen. Reading the
# live data/skus.json broke the bank gate on 2026-11-19: the correction this tool
# exists to make was applied on the box, so the live entry no longer held the
# wrong values and every nightly's bot_push gate failed here.
FROZEN = Path(__file__).resolve().parent / 'fixtures' / 'fix_wrong_listing_entries.json'
ARGS = dict(slug='sony-a7s', expect_item='358393938452', reason='listing is the A7S II',
            mpn='ILCE7S/B', expect_mpn='ILCE7SM2/B')


def _spine(tmp_path):
    """The real sony-a7s entry, verbatim, frozen before the correction."""
    entry = json.loads(FROZEN.read_text())['entries']['sony-a7s']
    p = tmp_path / 'skus.json'
    p.write_text(json.dumps({'version': '0.1.0', 'skus': {'sony-a7s': entry}}))
    return p


def test_dry_run_writes_nothing(tmp_path):
    p = _spine(tmp_path)
    before = p.read_text()
    assert f.run(path=p, **ARGS) == 0
    assert p.read_text() == before


def test_apply_on_the_real_entry(tmp_path):
    p = _spine(tmp_path)
    assert f.run(path=p, apply=True, **ARGS) == 0
    e = json.loads(p.read_text())['skus']['sony-a7s']
    assert e['identity']['mpn'] == 'ILCE7S/B'
    assert e['identity']['mpn_provenance']['corrected_from'] == 'ILCE7SM2/B'
    assert 'market_title' not in e['identity'] and 'image_catalog' not in e['identity']
    assert e['affiliate']['ebay_epn_url'] == ''
    assert e['unbound_listings'][0]['item_id'] == '358393938452'
    # second apply: the listing is gone -> refused, nothing rewritten
    before = p.read_text()
    assert f.run(path=p, apply=True, **ARGS) == 1
    assert p.read_text() == before


def test_refuses_a_different_listing_or_mpn(tmp_path):
    p = _spine(tmp_path)
    before = p.read_text()
    assert f.run(path=p, apply=True, **dict(ARGS, expect_item='1')) == 1
    assert f.run(path=p, apply=True, **dict(ARGS, expect_mpn='ILCE7SM3/B', mpn='X')) == 1
    assert p.read_text() == before


def test_missing_slug(tmp_path):
    p = _spine(tmp_path)
    assert f.run(path=p, **dict(ARGS, slug='ghost')) == 2


def test_plan_mode_runs_every_row_and_reports_the_worst(tmp_path):
    p = _spine(tmp_path)
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps({'repoints': [
        dict(ARGS),
        dict(ARGS, slug='ghost')]}))
    before = p.read_text()
    assert f.run_plan(plan, path=p) == 2          # ghost: missing slug
    assert p.read_text() == before                # dry run
    assert f.run_plan(plan, apply=True, path=p) == 2
    e = json.loads(p.read_text())['skus']['sony-a7s']
    assert e['identity']['mpn'] == 'ILCE7S/B'     # the good row still applied


def test_real_repoint_plan_rows_are_well_formed():
    plan = Path(__file__).resolve().parent / 'rename_plans' / '2026-11-18-repoint.json'
    rows = json.loads(plan.read_text())['repoints']
    # Membership is checked against the spine as it was when the plan ran, not the
    # live one: a re-pointed card may later be delisted, and that must not fail
    # the bank gate.
    known = set(json.loads(FROZEN.read_text())['repoint_plan_slugs_in_spine'])
    for r in rows:
        assert {'slug', 'expect_item', 'expect_mpn', 'mpn', 'reason', 'new_name'} <= set(r)
        assert r['slug'] in known


# ── re-point clears the old new-price pin (2026-11-18) ───────────────────────
EF50 = ('https://adorama.prf.hn/click/camref:x/destination:https%3A%2F%2Fwww.adorama.com'
        '%2Fcanon-ef-50-mm-f-1-2l-usm-lens%2Fp%2Fca5012afu')
EF50_DEST = 'https://www.adorama.com/canon-ef-50-mm-f-1-2l-usm-lens/p/ca5012afu'


def _c50(tmp_path, pin=EF50):
    entry = json.loads(FROZEN.read_text())['entries']['canon-50mm-f1-2']
    p = tmp_path / 'skus.json'
    p.write_text(json.dumps({'version': '0.1.0', 'skus': {'canon-50mm-f1-2': entry}}))
    cards = tmp_path / 'cards'
    cards.mkdir()
    card = {'identity': {'display_name': 'Canon RF 50mm f/1.2L USM', 'model': '50mm f1.2'},
            'pricing': {'current_new_usd': 1349.0, 'current_new_url': pin, 'affiliate_url': pin,
                        'current_new_source': 'adorama_feed', 'used_market': {'bands': {'A': 1}}},
            'freshness': {'last_built': 'x'}}
    (cards / 'canon-50mm-f1-2.json').write_text(json.dumps(card, indent=2))
    item = entry['marketplace_ids']['ebay_legacy_item_id']
    args = dict(slug='canon-50mm-f1-2', expect_item=item, reason='reviews are the RF 50mm f/1.2L',
                mpn='2959C002', expect_mpn=entry['identity']['mpn'], expect_new_pin=EF50_DEST,
                cards_dir=cards)
    return p, cards / 'canon-50mm-f1-2.json', args


def test_repoint_clears_the_old_pin_and_nothing_else_on_the_card(tmp_path):
    p, cp, args = _c50(tmp_path)
    assert f.run(path=p, apply=True, **args) == 0
    pr = json.loads(cp.read_text())['pricing']
    assert pr['current_new_usd'] is None and pr['current_new_url'] is None
    assert pr['affiliate_url'] is None and pr['current_new_source'] is None
    assert pr['withdrawn_pin']['url'] == EF50 and pr['withdrawn_pin']['price'] == 1349.0
    assert pr['used_market'] == {'bands': {'A': 1}}
    assert json.loads(cp.read_text())['freshness'] == {'last_built': 'x'}
    assert json.loads(p.read_text())['skus']['canon-50mm-f1-2']['identity']['mpn'] == '2959C002'


def test_repoint_refuses_when_pinned_elsewhere_and_writes_nothing(tmp_path):
    other = EF50.replace('ca5012afu', 'ca5012zzz')
    p, cp, args = _c50(tmp_path, pin=other)
    spine0, card0 = p.read_text(), cp.read_text()
    assert f.run(path=p, apply=True, **args) == 1
    assert p.read_text() == spine0 and cp.read_text() == card0


def test_repoint_dry_run_names_the_pin_and_writes_nothing(tmp_path):
    p, cp, args = _c50(tmp_path)
    spine0, card0 = p.read_text(), cp.read_text()
    lines = []

    class W:
        def write(self, s): lines.append(s)
    assert f.run(path=p, out=W(), **args) == 0
    assert "would clear the card's new-price pin" in ''.join(lines)
    assert p.read_text() == spine0 and cp.read_text() == card0


# ── already-unbound row: the part number follows the unbind (2026-12-08) ─────
PLANS = Path(__file__).resolve().parent / 'rename_plans'


def _sirui_after_unbind(tmp_path):
    """The real sirui-15mm-f1-6 entry, frozen before the 12-08 re-point, put
    through that plan's own unbind-only row — the state the box now holds."""
    entry = json.loads(FROZEN.read_text())['entries']['sirui-15mm-f1-6']
    p = tmp_path / 'skus.json'
    p.write_text(json.dumps({'version': '0.1.0', 'skus': {'sirui-15mm-f1-6': entry}}))
    rows = json.loads((PLANS / '2026-12-08-lens-repoint.json').read_text())['repoints']
    row = next(r for r in rows if r['slug'] == 'sirui-15mm-f1-6')
    assert row['mpn'] is None
    assert f.run(row['slug'], row['expect_item'], row['reason'], None, None,
                 apply=True, path=p, cards_dir=tmp_path) == 0
    e = json.loads(p.read_text())['skus']['sirui-15mm-f1-6']
    assert e['marketplace_ids']['ebay_legacy_item_id'] == '' and e['identity']['mpn'] == ''
    return p


def test_mpn_plan_dry_run_names_the_receipt_and_writes_nothing(tmp_path):
    p = _sirui_after_unbind(tmp_path)
    before = p.read_text()
    lines = []

    class W:
        def write(self, s): lines.append(s)
    assert f.run_plan(PLANS / '2026-12-08-sirui-mpn.json', path=p, out=W(),
                      cards_dir=tmp_path) == 0
    text = ''.join(lines)
    assert "would correct mpn '' -> 'AU15-E'" in text
    assert 'already unbound (receipt on the spine)' in text
    assert p.read_text() == before


def test_mpn_plan_apply_sets_the_part_number_and_keeps_the_receipt(tmp_path):
    p = _sirui_after_unbind(tmp_path)
    assert f.run_plan(PLANS / '2026-12-08-sirui-mpn.json', apply=True, path=p,
                      cards_dir=tmp_path) == 0
    e = json.loads(p.read_text())['skus']['sirui-15mm-f1-6']
    assert e['identity']['mpn'] == 'AU15-E'
    assert e['identity']['mpn_provenance']['corrected_from'] == ''
    assert [r['item_id'] for r in e['unbound_listings']] == ['820137297525']
    # a re-run refuses (strict swap: the part number is no longer '') and writes nothing
    before = p.read_text()
    assert f.run_plan(PLANS / '2026-12-08-sirui-mpn.json', apply=True, path=p,
                      cards_dir=tmp_path) == 1
    assert p.read_text() == before


def test_already_unbound_needs_the_receipt_for_that_item(tmp_path):
    p = _sirui_after_unbind(tmp_path)
    before = p.read_text()
    args = dict(slug='sirui-15mm-f1-6', reason='r', mpn='AU15-E', expect_mpn='')
    assert f.run(expect_item='999', apply=True, path=p, **args) == 1   # no receipt for 999
    assert f.run(expect_item='820137297525', apply=True, path=p,
                 **dict(args, mpn=None, expect_mpn=None)) == 1         # nothing to write
    assert p.read_text() == before


def test_already_unbound_swap_is_strict(tmp_path):
    # before the unbind, an mpn already at the target passes the screen (old rule);
    # after it, only the named wrong value does — so dry run and apply agree.
    p = _sirui_after_unbind(tmp_path)
    reg = json.loads(p.read_text())
    reg['skus']['sirui-15mm-f1-6']['identity']['mpn'] = 'AU15-E'
    p.write_text(json.dumps(reg))
    before = p.read_text()
    assert f.run('sirui-15mm-f1-6', '820137297525', 'r', 'AU15-E', '', path=p) == 1
    assert p.read_text() == before


# ── expect_gtin (2026-12-08): the wrong listing's GTIN comes off too ──────────
Z70_FROZEN = Path(__file__).resolve().parent / 'fixtures' / 'clear_gtin_z70_entry.json'
Z70 = dict(slug='nikon-z70', expect_item='206642264954', mpn='2029', expect_mpn='Z7IIBKUS',
           reason='listing, part number and GTIN are the Z 7II', expect_gtin='00018208016532')


def _z70(tmp_path):
    entry = json.loads(Z70_FROZEN.read_text())['nikon-z70']
    p = tmp_path / 'skus.json'
    p.write_text(json.dumps({'version': '0.1.0', 'skus': {'nikon-z70': entry}}))
    return p


def test_z70_row_dry_run_writes_nothing(tmp_path):
    p = _z70(tmp_path)
    before = p.read_text()
    assert f.run(path=p, **Z70) == 0
    assert p.read_text() == before


def test_z70_row_applies_mpn_unbind_and_gtin(tmp_path):
    import skus_registry
    p = _z70(tmp_path)
    assert f.run(path=p, apply=True, **Z70) == 0
    e = json.loads(p.read_text())['skus']['nikon-z70']
    assert e['identity']['mpn'] == '2029'
    assert e['marketplace_ids'] == dict(e['marketplace_ids'], ebay_legacy_item_id='', ebay_epid='')
    assert skus_registry.get_gtin(e) is None
    assert e['cleared_gtins'][0]['gtin'] == '00018208016532'
    assert e['unbound_listings'][0]['item_id'] == '206642264954'
    before = p.read_text()
    assert f.run(path=p, apply=True, **Z70) == 1      # re-run refused
    assert p.read_text() == before


def test_z70_row_refuses_a_different_gtin(tmp_path):
    p = _z70(tmp_path)
    before = p.read_text()
    assert f.run(path=p, apply=True, **dict(Z70, expect_gtin='00018208015917')) == 1
    assert p.read_text() == before


def test_gtin_only_row_on_an_already_unbound_entry(tmp_path):
    """The six earlier re-points: listing unbound and part number corrected
    long ago; the row names only the listing (receipt) and the GTIN."""
    import skus_registry
    p = _z70(tmp_path)
    assert f.run(path=p, apply=True, **dict(Z70, expect_gtin=None)) == 0
    assert skus_registry.get_gtin(json.loads(p.read_text())['skus']['nikon-z70'])
    row = dict(slug='nikon-z70', expect_item='206642264954', mpn=None, expect_mpn=None,
               reason='GTIN is the Z 7II', expect_gtin='018208016532')
    before = p.read_text()
    assert f.run(path=p, **row) == 0 and p.read_text() == before     # dry run
    assert f.run(path=p, apply=True, **row) == 0
    e = json.loads(p.read_text())['skus']['nikon-z70']
    assert skus_registry.get_gtin(e) is None and e['identity']['mpn'] == '2029'
    assert f.run(path=p, apply=True, **row) == 1                     # gone -> refused


def test_gtin_only_row_after_a_correct_listing_was_rebound(tmp_path):
    """sony-100mm-f2-8 and four more: wrong listing unbound, the right one bound
    later by bind_listing (which never writes a GTIN). The receipt proves the
    unbind; the GTIN still comes off. A part-number row stays strict."""
    import skus_registry
    p = _z70(tmp_path)
    assert f.run(path=p, apply=True, **dict(Z70, expect_gtin=None)) == 0
    reg = json.loads(p.read_text())
    reg['skus']['nikon-z70']['marketplace_ids']['ebay_legacy_item_id'] = '555'
    p.write_text(json.dumps(reg))
    strict = dict(Z70, mpn='2029X', expect_mpn='2029', expect_gtin=None)
    assert f.run(path=p, apply=True, **strict) == 1                   # mpn row: strict
    row = dict(slug='nikon-z70', expect_item='206642264954', mpn=None, expect_mpn=None,
               reason='GTIN is the Z 7II', expect_gtin='00018208016532')
    assert f.run(path=p, apply=True, **row) == 0
    e = json.loads(p.read_text())['skus']['nikon-z70']
    assert skus_registry.get_gtin(e) is None
    assert e['marketplace_ids']['ebay_legacy_item_id'] == '555'      # right listing kept
    row_wrong_receipt = dict(row, expect_item='1')
    assert f.run(path=p, apply=True, **row_wrong_receipt) == 1
