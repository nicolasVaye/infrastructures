"""Perf/cancellation contract of the async geocoding used by the map search
(views/dcim_assets.py).

Regression tests for the "search box on the map is very slow" bug: the sync
urllib calls ran in asyncio.to_thread, which CANNOT be cancelled — fast
typing stacked several 5 s-timeout requests (Photon alone measured ~5 s from
this network) and triggered Nominatim 429 cascades. The async httpx2 path
must: cap each provider at _GEO_TIMEOUT, skip Photon when the BAN answered,
answer the next keystroke from the prefix cache, and cancel immediately.
"""

import asyncio
import time

import views.dcim_assets as geo


def _hit(name='Marcheprime', lat='45.7601', lon='4.8301', type='street'):
    return {'lat': lat, 'lon': lon, 'display_name': name, 'name': name,
            'type': type, 'icon': 'place'}


def setup_function(_):
    geo._GEOCODE_CACHE.clear()


def test_provider_timeout_is_short():
    assert geo._GEO_TIMEOUT <= 2.5      # was 5 s per provider
    assert geo._SUGGEST_MIN_LEN == 3    # no autocomplete below 3 chars


async def test_suggest_caps_each_provider_at_geo_timeout(monkeypatch):
    async def hang(*a, **k):
        await asyncio.sleep(30)
        return []
    monkeypatch.setattr(geo, '_ban_hits_async', hang)
    monkeypatch.setattr(geo, '_photon_hits_async', hang)
    monkeypatch.setattr(geo, '_nominatim_search_async', hang)
    t0 = time.monotonic()
    out = await geo._geocode_suggest_async('zzzzzz', 5, 'fr', None)
    dt = time.monotonic() - t0
    assert out == []
    # Photon (5 s leash) and Nominatim (2 s) run in PARALLEL, so the wait
    # is ~max(providers), NOT the old sequential 5+5+5 s stack
    assert dt < geo._PHOTON_TIMEOUT + 1.5


async def test_photon_and_nominatim_skipped_when_ban_answers(monkeypatch):
    calls = []

    async def ban(query, limit):
        return [_hit()]

    async def photon(query, limit, lang):
        calls.append(('photon', query))
        return []

    async def nom(query, limit, lang):
        calls.append(('nominatim', query))
        return []

    monkeypatch.setattr(geo, '_ban_hits_async', ban)
    monkeypatch.setattr(geo, '_photon_hits_async', photon)
    monkeypatch.setattr(geo, '_nominatim_search_async', nom)
    out = await geo._geocode_suggest_async('12 rue de la république 69100',
                                           5, 'fr', None)
    assert out and out[0]['name'] == 'Marcheprime'
    assert calls == []  # Photon (the slow one) never called


async def test_suggest_task_cancels_immediately(monkeypatch):
    async def hang(query, limit, lang):
        await asyncio.sleep(30)
        return []
    monkeypatch.setattr(geo, '_photon_hits_async', hang)
    monkeypatch.setattr(geo, '_nominatim_search_async', hang)
    # 'abcdef' is not French-looking -> BAN skipped, Photon hangs
    task = asyncio.create_task(
        geo._geocode_suggest_async('abcdef', 5, None, None))
    await asyncio.sleep(0.2)
    t0 = time.monotonic()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    # cancellation is immediate — not after the 30 s hang
    assert time.monotonic() - t0 < 1.0


async def test_prefix_cache_answers_next_keystroke_without_network(monkeypatch):
    geo._GEOCODE_CACHE[('suggest', 'marchep', 5, 'fr', None)] = [
        _hit('Marcheprime'), _hit('Marchepied')]

    async def boom(*a, **k):
        raise AssertionError('network called despite prefix cache')

    monkeypatch.setattr(geo, '_ban_hits_async', boom)
    monkeypatch.setattr(geo, '_photon_hits_async', boom)
    monkeypatch.setattr(geo, '_nominatim_search_async', boom)
    out = await geo._geocode_suggest_async('marcheprime', 5, 'fr', None)
    # prefix hits filtered by the typed text, no provider called
    assert [h['name'] for h in out] == ['Marcheprime']


async def test_suggest_stores_prefix_keys_for_next_keystroke(monkeypatch):
    async def ban(query, limit):
        return [_hit()]
    monkeypatch.setattr(geo, '_ban_hits_async', ban)
    await geo._geocode_suggest_async('12 rue 69100', 5, 'fr', None)
    assert ('suggest', '12 r', 5, 'fr', None) in geo._GEOCODE_CACHE
    assert ('suggest', '12 rue 69100', 5, 'fr', None) in geo._GEOCODE_CACHE


async def test_hit_async_skips_nominatim_when_ban_hits(monkeypatch):
    calls = []

    async def ban(query, limit):
        return [_hit(type='house')]

    async def nom(query, limit, lang):
        calls.append(query)
        return []

    monkeypatch.setattr(geo, '_ban_hits_async', ban)
    monkeypatch.setattr(geo, '_nominatim_search_async', nom)
    hit = await geo._geocode_hit_async('12 rue de la république 69100')
    assert hit and hit['type'] == 'house'
    assert calls == []


async def test_reverse_async_prefers_ban_label(monkeypatch):
    async def fake_http(url, params, timeout=None):
        if 'api-adresse' in url:
            return {'features': [{'properties': {
                'label': '12 Rue de la République, 69100 Villeurbanne'}}]}
        return {'display_name': 'Rue de la République, 69100 Villeurbanne'}
    monkeypatch.setattr(geo, '_http_json_async', fake_http)
    out = await geo._reverse_geocode_async(45.7601, 4.8301)
    assert out == '12 Rue de la République, 69100 Villeurbanne'


async def test_with_timeout_caps_but_propagates_cancel():
    async def hang():
        await asyncio.sleep(30)
    t0 = time.monotonic()
    assert await geo._with_timeout(hang(), timeout=0.2, default=[]) == []
    assert time.monotonic() - t0 < 1.0
    task = asyncio.create_task(geo._with_timeout(hang(), timeout=30,
                                                 default=None))
    await asyncio.sleep(0.1)
    task.cancel()
    try:
        await task
        raised = False
    except asyncio.CancelledError:
        raised = True
    assert raised  # CancelledError is NOT swallowed
