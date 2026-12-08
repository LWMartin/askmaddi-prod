"""
Per-visitor rate limits behind Apache (2026-12-08).
====================================================
The limiter used to key on remote_addr, which behind Apache is 127.0.0.1 for
every visitor — one bucket for the whole site — and it sat only on /proxy,
which the frontend no longer uses. These tests pin the corrected shape:

  * the key is the LAST X-Forwarded-For entry (the one Apache appends), so two
    visitors get two buckets and a forged leading entry cannot pick a bucket;
  * requests without X-Forwarded-For (the box's own nightly tools calling
    127.0.0.1:5001) are never limited;
  * every route that spends an eBay call carries a limit, and so do the
    two write routes;
  * a limited request answers JSON with empty result lists, not HTML.

Offline: upstream calls and data writes are monkeypatched.
"""
import importlib

import pytest

pytest.importorskip('flask_limiter')


@pytest.fixture
def app_mod(monkeypatch):
    import app_production
    importlib.reload(app_production)
    assert app_production.HAS_LIMITER
    monkeypatch.setattr(app_production.analytics_log, 'log_event',
                        lambda *a, **k: {})
    monkeypatch.setattr(app_production.subscribers, 'add',
                        lambda *a, **k: 'added')
    if app_production.HAS_EBAY_API:
        monkeypatch.setattr(app_production.ebay_api, 'is_configured',
                            lambda: True)
        monkeypatch.setattr(app_production.ebay_api, 'search',
                            lambda q, limit=10, **k: [])
    return app_production


@pytest.fixture
def client(app_mod):
    return app_mod.app.test_client()


def _first_limit(n):
    """Parse the per-minute count out of a limit spec like '20 per minute;…'."""
    return int(n.split(';')[0].split()[0])


def ping(client, xff=None):
    headers = {'X-Forwarded-For': xff} if xff else {}
    return client.post('/ping', json={'event': 'outbound', 'category': 'lens',
                                      'retailer': 'amazon'}, headers=headers)


def test_two_visitors_get_two_buckets(app_mod, client):
    n = _first_limit(app_mod.PING_LIMIT)
    for _ in range(n):
        assert ping(client, '203.0.113.1').status_code == 200
    assert ping(client, '203.0.113.1').status_code == 429
    # A different visitor is unaffected by the first one's exhaustion.
    assert ping(client, '203.0.113.2').status_code == 200


def test_forged_leading_entry_cannot_pick_a_bucket(app_mod, client):
    n = _first_limit(app_mod.PING_LIMIT)
    # Apache appends what it saw; anything before that is client-supplied.
    for i in range(n):
        assert ping(client, f'10.0.0.{i}, 198.51.100.7').status_code == 200
    assert ping(client, '10.9.9.9, 198.51.100.7').status_code == 429


def test_local_callers_are_never_limited(app_mod, client):
    n = _first_limit(app_mod.PING_LIMIT)
    for _ in range(n * 3):
        assert ping(client).status_code == 200


@pytest.mark.parametrize('route', ['/ebay/search?q=sony+a7iv',
                                   '/search?q=sony+a7iv',
                                   '/ebay/resolve?item_id=v1|1|0'])
def test_every_upstream_route_is_limited(app_mod, client, monkeypatch, route):
    import sys
    import types
    # Stub the lane-A module and resolve's upstream so no network is touched;
    # the status of the call before the limit is irrelevant, only that the
    # limit eventually answers 429.
    lane = types.ModuleType('search_lane_a')
    lane.precise_search = lambda q, limit=25: {'results': [], 'sections': []}
    monkeypatch.setitem(sys.modules, 'search_lane_a', lane)
    if app_mod.HAS_EBAY_API:
        monkeypatch.setattr(app_mod.ebay_api, 'get_item',
                            lambda *a, **k: {}, raising=False)
    n = _first_limit(app_mod.SEARCH_LIMIT)
    h = {'X-Forwarded-For': '192.0.2.10'}
    codes = [client.get(route, headers=h).status_code for _ in range(n + 1)]
    assert 429 not in codes[:n]
    assert codes[n] == 429


def test_subscribe_is_limited(app_mod, client):
    n = _first_limit(app_mod.SUBSCRIBE_LIMIT)
    h = {'X-Forwarded-For': '192.0.2.20'}
    for _ in range(n):
        r = client.post('/subscribe', json={'email': 'a@example.com'},
                        headers=h)
        assert r.status_code == 200
    r = client.post('/subscribe', json={'email': 'a@example.com'}, headers=h)
    assert r.status_code == 429


def test_limited_answer_is_json_with_empty_results(app_mod, client):
    n = _first_limit(app_mod.PING_LIMIT)
    for _ in range(n):
        ping(client, '203.0.113.9')
    r = ping(client, '203.0.113.9')
    assert r.status_code == 429
    body = r.get_json()
    assert body['items'] == [] and body['results'] == []
    assert body['sections'] == []
