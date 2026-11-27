"""Address geocoding, used to fill the GPS coordinates of rooms at
creation/edition time.

Two sources:
- the Base Adresse Nationale (api-adresse.data.gouv.fr) for FRENCH
  addresses — house-number precise, unlike Nominatim which stops at the
  street segment centroid (a pin can then sit at no. 12 while the address
  says 120 of the same street);
- Nominatim (OpenStreetMap) for everything else (worldwide), with an
  identified User-Agent and sparing requests — hence the module-level
  cache (negative results included) and a short timeout. ``urllib``
  blocks, so callers run it in a worker thread (``asyncio.to_thread``).
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

_USER_AGENT = 'infrastructures-dcim/1.0 (site map)'
_TIMEOUT = 5
_BAN = 'https://api-adresse.data.gouv.fr'

_CACHE: dict = {}


def _looks_french(query: str) -> bool:
    """Heuristic for routing to the BAN: a 5-digit postal code or the word
    'france'. The BAN only covers France, so it is queried only for
    queries that look French."""
    q = (query or '').casefold()
    return bool(re.search(r'\b\d{5}\b', q)) or 'france' in q


def _ban_candidates(query: str) -> list:
    """Query variants for the BAN. Long Nominatim-style display names
    ('120, Rue de France, Gratte-Ciel, Villeurbanne, ..., 69100, France')
    don't parse: retry as '<number> <street> <postcode>'."""
    cands = [query]
    if ',' in query:
        segs = [x.strip() for x in query.split(',') if x.strip()]
        m = re.search(r'\b(\d{5})\b', query)
        if len(segs) >= 2 and m:
            cands.append(f'{segs[0]} {segs[1]} {m.group(1)}')
        cands.append(f'{segs[0]} {segs[1]}' if len(segs) >= 2 else segs[0])
    return cands


def ban_search(query: str, limit: int = 5):
    """Best (lat, lon) from the Base Adresse Nationale for ``query``
    (trying the candidate variants of _ban_candidates). When the query
    starts with a number (a house number), a 'housenumber' feature is
    preferred over a bare street/locality centroid. None on no match /
    network failure. Cached like geocode()."""
    if not query:
        return None
    for cand in _ban_candidates(query):
        key = ('ban', cand, limit)
        if key in _CACHE:
            if _CACHE[key] is not None:
                return _CACHE[key]
            continue
        result = None
        try:
            url = (_BAN + '/search/?'
                   + urllib.parse.urlencode({'q': cand, 'limit': str(limit)}))
            req = urllib.request.Request(url, headers={'User-Agent': _USER_AGENT})
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                feats = (json.load(resp) or {}).get('features') or []
            if feats:
                f = feats[0]
                if cand.strip()[:1].isdigit():
                    for x in feats:
                        if (x.get('properties') or {}).get('type') == 'housenumber':
                            f = x
                            break
                coords = (f.get('geometry') or {}).get('coordinates') or []
                if len(coords) >= 2:
                    result = (float(coords[1]), float(coords[0]))
        except Exception:  # noqa: BLE001 — offline / throttled
            result = None
        _CACHE[key] = result
        if result is not None:
            return result
    return None


def geocode(query: str):
    """(lat, lon) for a free-text query, or None. Cached per query forever
    (site addresses change rarely; Nominatim asks for sparing requests)."""
    if not query:
        return None
    if query in _CACHE:
        return _CACHE[query]
    try:
        url = ('https://nominatim.openstreetmap.org/search?q='
               + urllib.parse.quote(query) + '&format=json&limit=1')
        req = urllib.request.Request(url, headers={'User-Agent': _USER_AGENT})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            hits = json.load(resp)
        result = ((float(hits[0]['lat']), float(hits[0]['lon']))
                  if hits else None)
    except Exception:  # noqa: BLE001 — offline / throttled: no coordinates
        result = None
    _CACHE[query] = result
    return result


def geocode_address(address: str):
    """(lat, lon) for a postal address. French-looking addresses go to the
    BAN first (house-number precision); otherwise Nominatim, full address
    first then the trailing 'postal-code + city' part — industrial estates
    often don't resolve at street level. None when nothing resolves."""
    address = (address or '').strip()
    if not address:
        return None
    if _looks_french(address):
        loc = ban_search(address)
        if loc is not None:
            return loc
    loc = geocode(address)
    if loc is None and ',' in address:
        loc = geocode(address.split(',')[-1].strip())
    return loc
