"""Tests for admin_surface.py Piece 4 — the Review Ready PUBLISH gate.

The slug-review surface (test_admin_surface.py) adjudicates ambiguous IDENTITY
into the spine. This file covers the SECOND gate, different in kind: a clean-
built card (work_queue state review_ready) the human renders live (publish) or
declines (reject-card). What these lock down:

  - Auth is mandatory here too — publish RENDERS LIVE, the highest-consequence
    action after a spine write. No ADMIN_TOKEN => 503; wrong/absent => 401.
  - The provenance trace is the robust treatment: a curated entry reads quietly;
    a machine-minted entry gets the loud badge PLUS the trace (source, eBay
    category id); a mint whose category fell back to '' gets the explicit
    "look harder" alert.
  - The option-2 integrity gate: a review_ready card with NO spine entry (or an
    unreadable card.json) is VISIBLE but publish-DISABLED — and the server-side
    /admin/publish route re-asserts that gate, so a stale form can't bypass it.
  - Render-before-state-advance ordering: mark_published runs ONLY after a clean
    render. A render failure leaves the record review_ready (retry-able), never
    promoted-with-no-live-card.
  - reject-card goes through work_queue.reject_card with a CARD_REJECT_REASONS
    code; an unknown reason is a banner, not a 500; nothing is published.
  - The cockpit reads work_queue.counts(); the failed panel reads
    load_by_state('failed') — a build CRASH, distinct from a content reject.
"""
import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import work_queue          # noqa: E402
import skus_registry       # noqa: E402
import admin_surface       # noqa: E402

from flask import Flask    # noqa: E402


TOKEN = 'test-admin-secret'


# ── path-repoint helper (work_queue/skus bind path as a frozen default) ─────

def _repoint(monkeypatch, func, **newdefaults):
    if func.__defaults__:
        names = func.__code__.co_varnames[
            func.__code__.co_argcount - len(func.__defaults__):
            func.__code__.co_argcount]
        new = tuple(newdefaults.get(n, d)
                    for n, d in zip(names, func.__defaults__))
        monkeypatch.setattr(func, '__defaults__', new)
    if func.__kwdefaults__:
        kw = dict(func.__kwdefaults__)
        for n, v in newdefaults.items():
            if n in kw:
                kw[n] = v
        monkeypatch.setattr(func, '__kwdefaults__', kw)


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """Redirect work_queue + skus_registry persistence to temp files, and point
    the admin surface's spine reads at the same temp skus.json."""
    wpath = tmp_path / 'work_queue.json'
    spath = tmp_path / 'skus.json'
    spath.write_text(json.dumps({
        '_description': 'test', 'version': '0.1.0', 'as_of': '2026-06-30',
        'skus': {}}))

    monkeypatch.setattr(work_queue, 'WORK_QUEUE_PATH', wpath)
    monkeypatch.setattr(skus_registry, 'SKUS_PATH', spath)

    for fn in (work_queue.load_queue, work_queue._atomic_write, work_queue.enroll,
               work_queue.claim_next, work_queue.mark_review_ready,
               work_queue.mark_published, work_queue.reject_card,
               work_queue.mark_failed_or_retry,
               work_queue.load_by_state, work_queue.counts, work_queue.get,
               work_queue.cap_remaining):
        _repoint(monkeypatch, fn, path=wpath)
    for fn in (skus_registry.load_registry, skus_registry._atomic_write,
               skus_registry.upsert, skus_registry.set_override):
        _repoint(monkeypatch, fn, path=spath)

    return {'work': wpath, 'skus': spath, 'tmp': tmp_path}


class _Render:
    """Injectable fake publish render runner: callable(card_path) -> (rc, detail).

    Records every call so tests assert render-before-state-advance ordering and
    that a render failure leaves state untouched. Default succeeds; flip .rc to
    simulate a build_site failure."""
    def __init__(self, rc=0, detail='ok'):
        self.rc = rc
        self.detail = detail
        self.calls = []

    def __call__(self, card_path, on_live=None):
        # Same contract as build_site_runner: on_live fires the moment the
        # card is live (a clean render), before the soft legs.
        self.calls.append(card_path)
        if self.rc == 0 and on_live is not None:
            on_live()
        return self.rc, self.detail


@pytest.fixture
def render():
    return _Render()


@pytest.fixture
def client(stores, render, monkeypatch):
    monkeypatch.setenv('ADMIN_TOKEN', TOKEN)
    app = Flask(__name__)
    admin_surface.register_admin(app, render_runner=render)
    app.config['TESTING'] = True
    return app.test_client()


# ── builders ────────────────────────────────────────────────────────────────

def _card_json(stores, slug, **over):
    """Write an assembled card.json under tmp and return its path."""
    card = {
        'card_version': '1.0', 'card_id': slug, 'vertical': 'photography',
        'identity': {
            'display_name': over.get('display_name', 'Sigma 35mm f/1.4 DG DN Art'),
            'brand': 'Sigma', 'model': '35mm f/1.4 DG DN Art',
            'category': 'lens', 'subcategory': 'prime',
            'image_thumb': 'https://img/sigma.png',
        },
        'pricing': {'current_new_usd': over.get('price', 899.0)},
        'freshness': {'source_count': 42, 'build_model': 'claude-test'},
        'confidence': {'overall': 'medium'},
    }
    # Optional `_build_provenance` block (build_card.py writes this on every
    # real card). Additive: tests that don't pass one get a card without it,
    # which is exactly what a pre-2026-07-30 card looks like.
    if 'build_provenance' in over:
        card['_build_provenance'] = over['build_provenance']
    p = stores['tmp'] / f'card-{slug}.json'
    p.write_text(json.dumps(card))
    return str(p)


def _spine(stores, slug, *, source='resolved', minted_needs_review=False,
           category='lens', ebay_category_id='3323'):
    """Write a spine entry for `slug` directly into the temp skus.json."""
    reg = json.loads(stores['skus'].read_text())
    reg['skus'][slug] = {
        'contamination_key': slug, 'vendor': 'Sigma', 'model': '35 Art',
        'category': category,
        'identity': {'epid': '', 'ebay_category_id': ebay_category_id,
                     'brand': 'Sigma', 'mpn': '304965'},
        'affiliate': {'ebay_epn_url': '', 'amazon_asin': None},
        'source': source, 'minted_needs_review': minted_needs_review,
        'resolved_at': '2026-06-30T00:00:00Z',
    }
    stores['skus'].write_text(json.dumps(reg))


def _enroll_ready(stores, slug, *, card_path=None, with_spine=True, **spine_kw):
    """Drive a slug to review_ready: enroll -> claim -> mark_review_ready, attach
    a card_path, and (optionally) write its spine entry."""
    work_queue.enroll(slug, f'{slug} label', 'lens')
    work_queue.claim_next()
    work_queue.mark_review_ready(slug)
    cp = card_path if card_path is not None else _card_json(stores, slug)
    # attach card_path the way card_factory._attach_card_path does
    q = work_queue.load_queue()
    q['queue'][slug]['card_path'] = cp
    work_queue._atomic_write(q)
    if with_spine:
        _spine(stores, slug, **spine_kw)


def _auth(user='admin', password=TOKEN):
    raw = base64.b64encode(f'{user}:{password}'.encode()).decode()
    return {'Authorization': f'Basic {raw}'}


# ── auth: publish renders live, so the gate is mandatory ────────────────────

def test_publish_routes_fail_closed_without_token(stores, render, monkeypatch):
    monkeypatch.delenv('ADMIN_TOKEN', raising=False)
    app = Flask(__name__)
    admin_surface.register_admin(app, render_runner=render)
    c = app.test_client()
    assert c.post('/admin/publish', headers=_auth()).status_code == 503
    assert c.post('/admin/reject-card', headers=_auth()).status_code == 503


def test_publish_routes_challenge_without_creds(client):
    assert client.post('/admin/publish').status_code == 401
    assert client.post('/admin/reject-card').status_code == 401


def test_publish_routes_reject_wrong_creds(client):
    bad = _auth(password='nope')
    assert client.post('/admin/publish', headers=bad,
                       data={'slug': 's'}).status_code == 401


# ── render: the Review Ready section + cockpit ──────────────────────────────

def test_review_ready_card_renders_with_content(client, stores):
    _enroll_ready(stores, 'sigma-35-art')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'Review Ready' in body
    assert 'Sigma 35mm f/1.4 DG DN Art' in body   # display_name from card.json
    assert '42 sources' in body                    # freshness.source_count
    assert 'Publish live' in body
    # cockpit reads counts(): one review_ready
    assert 'review ready' in body


def test_empty_review_ready_section(client, stores):
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'nothing review-ready' in body


# ── provenance: the robust trace ────────────────────────────────────────────

def test_curated_entry_reads_quietly(client, stores):
    _enroll_ready(stores, 'sigma-35-art', source='resolved',
                  minted_needs_review=False)
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'curated identity' in body
    assert 'machine-minted' not in body


def test_minted_entry_gets_badge_and_trace(client, stores):
    _enroll_ready(stores, 'sigma-50-art', source='generated',
                  minted_needs_review=True, category='lens',
                  ebay_category_id='3323')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'machine-minted' in body          # the loud badge
    assert 'source' in body and 'generated' in body
    assert '3323' in body                     # eBay category id in the trace
    assert 'derived from eBay' in body


def test_minted_category_fallback_triggers_look_harder(client, stores):
    # category == '' on a mint => the eBay category id didn't map to vocab.
    _enroll_ready(stores, 'tamron-x', source='generated',
                  minted_needs_review=True, category='',
                  ebay_category_id='99999')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'category fell back to empty' in body
    assert 'NO' in body  # "this card has NO category"


# ── option-2 integrity gate: visible but publish-disabled ───────────────────

def test_review_ready_without_spine_is_publish_disabled(client, stores):
    _enroll_ready(stores, 'orphan-slug', with_spine=False)
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'orphan-slug' in body                  # visible
    assert 'no spine entry' in body               # reason shown
    assert 'disabled' in body                     # publish button disabled
    assert 'no provenance' in body


def test_review_ready_unreadable_card_is_publish_disabled(client, stores):
    _enroll_ready(stores, 'badcard', card_path='/nonexistent/card.json')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'badcard' in body
    assert 'missing or unreadable' in body


def test_publish_route_reasserts_integrity_gate(client, stores, render):
    # A forged/stale form posting a slug with no spine entry must be refused
    # server-side even though the page would have disabled the button.
    _enroll_ready(stores, 'orphan-slug', with_spine=False)
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'orphan-slug'})
    assert resp.status_code == 200
    assert 'no spine entry' in resp.get_data(as_text=True)
    assert render.calls == []                       # never rendered
    assert work_queue.get('orphan-slug')['state'] == 'review_ready'  # unchanged


# ── publish: render-before-state-advance ────────────────────────────────────

def test_publish_renders_then_promotes(client, stores, render):
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'sigma-35-art'})
    assert resp.status_code == 200
    assert 'is live' in resp.get_data(as_text=True)
    assert len(render.calls) == 1                    # rendered exactly once
    assert work_queue.get('sigma-35-art')['state'] == 'promoted'


def test_publish_render_failure_leaves_review_ready(client, stores, render):
    render.rc, render.detail = 1, 'build_site exploded'
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'sigma-35-art'})
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'Render failed' in body
    assert 'build_site exploded' in body
    # NOT promoted — render failed, state untouched, retry-able
    assert work_queue.get('sigma-35-art')['state'] == 'review_ready'


def test_publish_success_banner_carries_the_runner_detail(client, stores, render):
    # The soft legs (indexnow, bank) append to `detail` after rc is fixed at 0,
    # so the SUCCESS path is the only one on which their outcome exists. The
    # runner-level suite asserts that loudness; this pins that it survives the
    # handler and reaches a human.
    render.detail = 'ok (+indexnow) (+bank)'
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'sigma-35-art'})
    body = resp.get_data(as_text=True)
    assert 'is live' in body
    assert 'ok (+indexnow) (+bank)' in body


def test_publish_banner_shows_a_failed_bank_on_a_live_card(client, stores, render):
    # rc 0 with a failed bank is the 2026-07-20 tree-dirt shape: the card is
    # live and correct, nothing was committed, and the banner said only "live".
    # The card MUST still promote — bank failure never gates the publish — but
    # the human must be able to see it happened.
    render.detail = 'ok (bank: [bot:admin_publish] BLOCKED — gate failed)'
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'sigma-35-art'})
    body = resp.get_data(as_text=True)
    assert 'BLOCKED' in body
    assert 'is live' in body
    assert work_queue.get('sigma-35-art')['state'] == 'promoted'


def test_publish_banner_shows_a_skipped_bank(client, stores, render):
    # A missing writeback snapshot is prod misconfiguration and must surface;
    # the runner calls it a loud skip, which was inaudible before this.
    render.detail = 'ok (bank: skipped — no snapshot at /nope/writeback.json)'
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'sigma-35-art'})
    body = resp.get_data(as_text=True)
    assert 'skipped' in body and '/nope/writeback.json' in body


# ── 2026-12-04: a worker killed in the soft legs must leave the card recorded ─

class _WorkerKilled(BaseException):
    """Stands in for gunicorn aborting the worker at its timeout. BaseException
    so Flask's error handling cannot swallow it — like the real abort, nothing
    after the raise point in the request runs."""


def test_publish_is_recorded_before_the_soft_legs(stores, monkeypatch):
    # The 12-04 case: build_site succeeded (card live), then the worker was
    # killed inside the bank's push (Apache 502 at 16:00:42 and 16:02:13).
    # Before the fix the record was written only after the runner returned,
    # so both cards stayed review_ready while live. Now it is written at
    # go-live, so the kill cannot undo it.
    seen_at_soft_leg = {}

    def runner(card_path, on_live=None):
        on_live()                                       # card is live
        seen_at_soft_leg['state'] = work_queue.get('sigma-35-art')['state']
        raise _WorkerKilled()                           # killed in the bank

    monkeypatch.setenv('ADMIN_TOKEN', TOKEN)
    app = Flask(__name__)
    admin_surface.register_admin(app, render_runner=runner)
    c = app.test_client()
    _enroll_ready(stores, 'sigma-35-art')
    with pytest.raises(_WorkerKilled):
        c.post('/admin/publish', headers=_auth(), data={'slug': 'sigma-35-art'})
    assert seen_at_soft_leg['state'] == 'promoted'
    rec = work_queue.get('sigma-35-art')
    assert rec['state'] == 'promoted' and rec.get('published_at')


def test_publish_records_when_runner_never_calls_on_live(stores, monkeypatch):
    # A runner that reports rc 0 without calling on_live (an older or minimal
    # runner) must still get the card recorded, after the fact as before.
    def runner(card_path, on_live=None):
        return 0, 'ok'

    monkeypatch.setenv('ADMIN_TOKEN', TOKEN)
    app = Flask(__name__)
    admin_surface.register_admin(app, render_runner=runner)
    c = app.test_client()
    _enroll_ready(stores, 'sigma-35-art')
    resp = c.post('/admin/publish', headers=_auth(), data={'slug': 'sigma-35-art'})
    assert 'is live' in resp.get_data(as_text=True)
    assert work_queue.get('sigma-35-art')['state'] == 'promoted'


def test_publish_state_advance_failure_is_loud(stores, monkeypatch):
    # on_live reached a record that is no longer review_ready (e.g. promoted
    # by a concurrent publish): the card is live, the banner must say the
    # advance failed rather than "is live".
    def runner(card_path, on_live=None):
        q = work_queue.load_queue()
        q['queue']['sigma-35-art']['state'] = 'promoted'
        work_queue._atomic_write(q)
        on_live()
        return 0, 'ok'

    monkeypatch.setenv('ADMIN_TOKEN', TOKEN)
    app = Flask(__name__)
    admin_surface.register_admin(app, render_runner=runner)
    c = app.test_client()
    _enroll_ready(stores, 'sigma-35-art')
    body = c.post('/admin/publish', headers=_auth(),
                  data={'slug': 'sigma-35-art'}).get_data(as_text=True)
    assert 'Rendered live but state advance failed' in body


def test_publish_unknown_slug_banner(client, stores):
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'ghost'})
    assert resp.status_code == 200
    assert 'no work-queue record' in resp.get_data(as_text=True)


def test_publish_non_review_ready_banner(client, stores, render):
    # enroll only (state 'resolved'), then try to publish
    work_queue.enroll('justresolved', 'label', 'lens')
    _spine(stores, 'justresolved')
    resp = client.post('/admin/publish', headers=_auth(),
                       data={'slug': 'justresolved'})
    assert resp.status_code == 200
    assert 'not review_ready' in resp.get_data(as_text=True)
    assert render.calls == []


# ── reject-card: content-quality signal, publishes nothing ──────────────────

def test_reject_card_parks_rejected_publishes_nothing(client, stores, render):
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/reject-card', headers=_auth(),
                       data={'slug': 'sigma-35-art', 'reason': 'thin_sources'})
    assert resp.status_code == 200
    assert 'Rejected' in resp.get_data(as_text=True)
    assert work_queue.get('sigma-35-art')['state'] == 'rejected'
    assert render.calls == []                        # nothing published


def test_reject_card_bad_reason_banner(client, stores):
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/reject-card', headers=_auth(),
                       data={'slug': 'sigma-35-art', 'reason': 'because'})
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'not in' in body or 'structured' in body
    # untouched — still review_ready
    assert work_queue.get('sigma-35-art')['state'] == 'review_ready'


def test_reject_reasons_rendered_in_dropdown(client, stores):
    _enroll_ready(stores, 'sigma-35-art')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    for reason in work_queue.CARD_REJECT_REASONS:
        assert reason in body


# ── failed panel: a build CRASH, distinct from a content reject ─────────────

def test_failed_panel_shows_crashed_builds(client, stores):
    # Force a slug into `failed`: enroll, claim, exhaust retries.
    work_queue.enroll('brokenbuild', 'label', 'lens', max_attempts=1)
    work_queue.claim_next()
    work_queue.mark_failed_or_retry('brokenbuild', 'fetch stage 500')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'failed build' in body
    assert 'brokenbuild' in body
    assert 'fetch stage 500' in body


# ── image on the gate: badge + paste-to-replace (images-on-spine step 6) ────

def test_ready_card_renders_image_source_badge(client, stores):
    slug = 'sigma-35-art'
    cp = _card_json(stores, slug)
    card = json.loads(Path(cp).read_text())
    card['identity']['image_source'] = 'ebay_catalog'
    Path(cp).write_text(json.dumps(card))
    _enroll_ready(stores, slug, card_path=cp)
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'imgsrc ebay_catalog' in body
    assert '>ebay_catalog<' in body


def test_ready_card_renders_override_form(client, stores):
    _enroll_ready(stores, 'sigma-35-art')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert '/admin/set-override' in body
    assert 'name="field" value="image_thumb"' in body
    assert 'paste replacement image URL' in body


def test_pending_note_when_spine_override_differs_from_baked_image(client, stores):
    slug = 'sigma-35-art'
    _enroll_ready(stores, slug)
    reg = json.loads(stores['skus'].read_text())
    reg['skus'][slug]['overrides'] = {'image_thumb': 'https://example.com/new.jpg'}
    stores['skus'].write_text(json.dumps(reg))
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 're-assemble to bake it in' in body


def test_set_override_writes_spine_and_prompts_reassemble(client, stores):
    slug = 'sigma-35-art'
    _enroll_ready(stores, slug)
    resp = client.post('/admin/set-override', headers=_auth(), data={
        'slug': slug, 'field': 'image_thumb',
        'value': 'https://example.com/hand.jpg'})
    body = resp.get_data(as_text=True)
    assert 'Override written' in body and 're-assemble' in body
    reg = json.loads(stores['skus'].read_text())
    assert reg['skus'][slug]['overrides']['image_thumb'] == \
        'https://example.com/hand.jpg'
    # Publish stays behind the gate: nothing rendered, state untouched.
    assert work_queue.get(slug)['state'] == 'review_ready'


def test_set_override_empty_value_clears(client, stores):
    slug = 'sigma-35-art'
    _enroll_ready(stores, slug)
    client.post('/admin/set-override', headers=_auth(), data={
        'slug': slug, 'field': 'image_thumb', 'value': 'https://example.com/x.jpg'})
    resp = client.post('/admin/set-override', headers=_auth(), data={
        'slug': slug, 'field': 'image_thumb', 'value': ''})
    assert 'Override cleared' in resp.get_data(as_text=True)
    reg = json.loads(stores['skus'].read_text())
    assert 'overrides' not in reg['skus'][slug]


def test_set_override_rejects_non_whitelisted_field(client, stores):
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/set-override', headers=_auth(), data={
        'slug': 'sigma-35-art', 'field': 'brand', 'value': 'Sneaky'})
    assert 'not overridable' in resp.get_data(as_text=True)
    reg = json.loads(stores['skus'].read_text())
    assert 'overrides' not in reg['skus']['sigma-35-art']


def test_set_override_rejects_non_http_image_url(client, stores):
    _enroll_ready(stores, 'sigma-35-art')
    resp = client.post('/admin/set-override', headers=_auth(), data={
        'slug': 'sigma-35-art', 'field': 'image_thumb',
        'value': 'javascript:alert(1)'})
    assert 'http(s) URL' in resp.get_data(as_text=True)
    reg = json.loads(stores['skus'].read_text())
    assert 'overrides' not in reg['skus']['sigma-35-art']


def test_set_override_missing_slug_banner(client, stores):
    resp = client.post('/admin/set-override', headers=_auth(), data={
        'slug': 'ghost', 'field': 'image_thumb',
        'value': 'https://example.com/x.jpg'})
    assert 'missing-slug' in resp.get_data(as_text=True)


def test_set_override_requires_auth(client, stores):
    resp = client.post('/admin/set-override', data={
        'slug': 'x', 'field': 'image_thumb', 'value': 'https://e.com/x.jpg'})
    assert resp.status_code == 401


# ── build provenance reaches the gate (2026-07-30) ─────────────────────────
#
# build_card.py has always written `_build_provenance`, and until now NOTHING
# read it: the only thing enforcing "a mock-enriched card is not shippable"
# was a stdout print aimed at a human running build_card by hand, invisible in
# the drip where the factory runs it as a subprocess. These pin the reader.

def _ready_with_prov(stores, slug, prov):
    _enroll_ready(stores, slug,
                  card_path=_card_json(stores, slug, build_provenance=prov))


def test_mock_enriched_card_is_publish_disabled(client, stores):
    """The claim build_card has always made, now actually enforced."""
    _ready_with_prov(stores, 'mockcard', {
        'blockers': ['MOCK ENRICH — toolchain proof only, NOT a shippable card.'],
        'warnings': [], 'shippable': False})
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'mockcard' in body
    assert 'MOCK ENRICH' in body
    assert 'Publish disabled' in body


def test_facts_skipped_for_no_spine_is_publish_disabled(client, stores):
    """Lee 2026-07-30: no spine means the resolver never ran — useless card."""
    _ready_with_prov(stores, 'nospine', {
        'blockers': ['FACTS SKIPPED — no --spine, so no spec surface could be '
                     'resolved.'],
        'warnings': [], 'shippable': False})
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'FACTS SKIPPED' in body
    assert 'Publish disabled' in body


def test_carried_facts_warn_but_stay_publishable(client, stores):
    """A deliberate re-assemble legitimately carries its bundle. Visible,
    never barred — the human decides with the fact in front of them."""
    _ready_with_prov(stores, 'carried', {
        'blockers': [],
        'warnings': ['Facts CARRIED from an earlier build — not re-fetched '
                     'this run.'],
        'shippable': True})
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'CARRIED' in body
    assert 'Publish disabled' not in body


def test_a_clean_build_shows_neither_banner(client, stores):
    _ready_with_prov(stores, 'clean', {
        'blockers': [], 'warnings': [], 'shippable': True})
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'clean' in body
    assert 'Publish disabled' not in body
    assert 'Heads up' not in body


def test_a_card_with_no_provenance_block_still_renders(client, stores):
    """Cards built before 2026-07-30 carry no block at all. The reader must
    treat that as 'nothing to report', not as a fault."""
    _enroll_ready(stores, 'legacy')
    body = client.get('/admin', headers=_auth()).get_data(as_text=True)
    assert 'legacy' in body
    assert 'Publish disabled' not in body
