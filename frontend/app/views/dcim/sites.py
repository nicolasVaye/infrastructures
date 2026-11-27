"""DCIM sites & rooms sub-page (map + merged tree)."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from pathlib import Path

from nicegui import app, ui

from components.dialogs import confirm_dialog
from components.edit_dialog import EditDialog
from components.notifications import dismiss_toast, notify, notify_ongoing
from core.database import get_session
from models.enums import UserRole
from services.i18n import current_language, t
from views._common import page_header, safe_auto_refresh

# Fallback poll: SSE normally refreshes instantly, but a stalled stream
# (backend restart, network hiccup) must not leave a stale table on screen.
from views.dcim_assets import (  # noqa: F401 — module split (v7.96)
    _ACTIONS_SLOT,
    _ARROWS_ONLY,
    _CATEGORIES,
    _CIRCLE_PX,
    _CLICK_PX,
    _CLUSTER_PX,
    _DCIM_TABLE_STYLE,
    _GEOCODE_CACHE,
    _ICON_ROOM,
    _ICON_ROOM_MOVE,
    _ICON_SITE,
    _ICON_SITE_MOVE,
    _LIB_DIR,
    _MAP_MAX_ZOOM,
    _MOVE_ARROWS,
    _MOVE_GLOBE,
    _MOVE_HOME,
    _PLAN_JS,
    _RACK_STATUS_COLORS,
    _ROOM_FAN_RADIUS_PX,
    _ROOM_FAN_ZOOM,
    _DC_LABEL_ICON,
    _ROOM_LABEL_ICON,
    _ROOM_BUTTON_ICON,
    _ROOM_MOVING,
    _ROOM_PIN,
    KIND_COLOR,
    LOOSE_ZONE_TINT,
    SELECTION_COLOR,
    SITE_SEL_TINT,
    STOCK_SEL_TINT,
    _SITE_GLOBE_VIOLET,
    _SITE_LABEL_ICON,
    _SITE_MOVING,
    _SITE_PIN,
    _STOCK_LABEL_ICON,
    _TREE_ACTIONS_SLOT,
    _cluster_layout,
    _dist_m,
    _div_icon,
    _fan_stacked_rooms,
    _geocode,
    _geocode_hit,
    _geocode_suggest,
    _icon_for,
    _keep_scroll,
    _TREE_SCROLL_JS,
    _lib_cache,
    _lib_match,
    _lib_url,
    _library,
    _mercator_px,
    _reverse_geocode,
    _search_marker,
    _zoom_for_hit,
)

from components.tree_table import tree_table
from views.dcim import plan as dcim_plan
from views.dcim.common import (  # noqa: F401
    POLL_SECONDS, _MOVE_TOAST_ID, _SECTION_TITLES,
    _act, _api_error_toast, _badge, _call, _fetch,
    _fetch_cached,
    _is_admin, _owner_cell, _room_stocks, _stocks_section,  _write,
    mark_address_mismatch, persist_dcim_state, restore_dcim_state,
)
from views.dcim.undo import push, push_edit, push_remove, push_restore, undo_last

# Dismiss the map-search suggestions dropdown: Escape anywhere, or a
# pointerdown outside the search wrap (clicking a suggestion or the
# search button itself is INSIDE the wrap and keeps the dropdown).
# Installed once per browser (guard) — document-delegated, so it
# survives SPA page rebuilds and finds the CURRENT wrap each event.
_SUGG_DISMISS_JS = """
if (!window.__suggDismiss) {
  window.__suggDismiss = true;
  // The hide goes THROUGH THE SERVER (custom event on the wrap handled
  // by search_wrap.on('suggdismiss')): NiceGUI 3.18 stores styles in a
  // dict and only pushes them when the dict CHANGES, so a JS-side
  // style.display='none' desynced server/client — the next
  // style('display: flex') was deduped and never reached the browser
  // (dropdown stuck closed after Escape + more typing).
  const dismissSugg = () => {
    const wrap = document.querySelector('.map-search-wrap');
    if (wrap) wrap.dispatchEvent(new CustomEvent('suggdismiss'));
  };
  document.addEventListener('pointerdown', (ev) => {
    const wrap = document.querySelector('.map-search-wrap');
    if (wrap && !wrap.contains(ev.target)) dismissSugg();
  }, true);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') dismissSugg();
  }, true);
}
"""

# Report the LEAFLET viewport size (clientWidth/Height in px) to
# POST /dcim-map-size on map init, window resize and splitter drags
# (ResizeObserver on the map container, debounced). The server needs it
# to tell whether a selected site/room is ALREADY inside the viewport,
# so selecting it does not recenter/re-zoom the map when unnecessary
# (v7.65). Installed once per browser (guard); the container may not
# exist yet at script time, so the observer attach retries briefly.
_MAP_SIZE_JS = """
if (!window.__mapSizeJs) {
  window.__mapSizeJs = true;
  let __mapSizeT = 0;
  const reportMapSize = () => {
    const c = document.querySelector('.dcim-map-wrap .leaflet-container');
    if (!c || !c.clientWidth || !c.clientHeight) return;
    fetch('/dcim-map-size', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({w: c.clientWidth, h: c.clientHeight})
    }).catch(() => {});
  };
  const debMapSize = () => {
    if (__mapSizeT) clearTimeout(__mapSizeT);
    __mapSizeT = setTimeout(reportMapSize, 250);
  };
  window.addEventListener('resize', debMapSize);
  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(debMapSize);
    let tries = 0;
    const iv = setInterval(() => {
      const c = document.querySelector('.dcim-map-wrap .leaflet-container');
      if (c) { ro.observe(c); reportMapSize(); clearInterval(iv); }
      else if (++tries > 40) clearInterval(iv);
    }, 250);
  }
}
"""

# Stock-view DnD (v7.65): device rows (.dcim-drag-dev, draggable) can be
# dropped on the stock cards / per-stock sections (.stock-drop-target,
# data-stock=<id>|"loose"). Delegated capture listeners, guarded once per
# browser: dragstart remembers the drag (and setData — REQUIRED for
# Firefox to start the drag at all), dragover rings the target under the
# cursor green (.stock-hl), dragend clears. The drop itself is a NiceGUI
# event on the target element (dragover.prevent + drop, see _drop_target).
_STOCK_DND_JS = """
if (!window.__stockDndJs) {
  window.__stockDndJs = true;
  document.addEventListener('dragstart', e => {
    const el = e.target.closest ? e.target.closest('.dcim-drag-dev') : null;
    window.__stockDrag = !!el;
    if (el) document.body.classList.add('dcim-dragging');
    if (el && e.dataTransfer) {
      try {
        e.dataTransfer.setData('text/plain', 'dcim-dev');
        e.dataTransfer.effectAllowed = 'move';
      } catch (_) {}
    }
  }, true);
  document.addEventListener('dragend', () => {
    window.__stockDrag = false;
    document.body.classList.remove('dcim-dragging');
    document.querySelectorAll('.stock-hl')
      .forEach(x => x.classList.remove('stock-hl'));
  }, true);
  document.addEventListener('dragover', e => {
    // the "move" drop effect drives the drag CURSOR icon (not the hand)
    if (window.__stockDrag && e.dataTransfer) {
      try { e.dataTransfer.dropEffect = 'move'; } catch (_) {}
    }
    document.querySelectorAll('.stock-hl')
      .forEach(x => x.classList.remove('stock-hl'));
    if (!window.__stockDrag) return;
    const tgt = e.target.closest ? e.target.closest('.stock-drop-target') : null;
    if (tgt) tgt.classList.add('stock-hl');
  }, true);
}
"""

# CSS for the stock-view DnD (added once per page build, like _PLAN_JS).
# - drop target under a dragged device: clear GREEN OUTLINE (.stock-hl);
#   no background — the cards carry an inline !important tint that wins.
# - cursor: only DRAGGABLE rows show the grab hand; category rows keep the
#   plain arrow (cursor is inherited — set it explicitly on the row div).
# - while a drag is in progress the whole page switches to the grabbing
#   cursor (body class, survives every Vue patch).
_STOCK_DND_CSS = '''
.stock-drop-target { border-radius: 6px; }
.stock-drop-target.stock-hl {
    box-shadow: inset 0 0 0 2px #22c55e !important;
    outline: 2px solid #22c55e !important;
    outline-offset: -2px;
    position: relative;
    z-index: 2;
}
.stock-cards .dcim-table tbody tr .row { cursor: default; }
.stock-cards .dcim-table tbody tr .row.dcim-drag-dev { cursor: grab; }
.stock-cards .dcim-table tbody tr .row.cursor-pointer { cursor: pointer; }
body.dcim-dragging, body.dcim-dragging * { cursor: grabbing !important; }
'''


# ================================================================== sites
def sites_tab(_add_rack_dialog, _delete_guarded_flow, _delete_room_flow,
              _rack_visual, _site_label, _dialog_scope, admin, cache,
              refreshers, state) -> None:
    def _site_dialog(site: dict | None) -> None:
        """Add/edit dialog — a site is a pure LOGICAL GROUP (v8.24):
        no address, no GPS. It appears on the map only through its
        placed rooms; a site without rooms is simply empty, not an
        error."""
        dlg = EditDialog(t('dcim.site.edit') if site else t('dcim.site.add'))
        name = dlg.text(t('dcim.col.name'),
                        site['name'] if site else '', required=True)

        def _save():
            payload = {'name': name.value}
            if site:
                updated = _write('put', f"/dcim/sites/{site['id']}",
                                 json=payload)
                if updated:
                    push_edit('put', f"/dcim/sites/{site['id']}",
                              {'name': site['name']})
            else:
                updated = _write('post', '/dcim/sites', json=payload)
                if updated:
                    push_remove(f"/dcim/sites/{updated['id']}")
            if updated:
                _patch_cache('sites', updated)
                dlg.close()
                notify(t('dcim.saved'), type='positive')

        dlg.track(name)
        dlg.footer(_save,
                   save_label=None if site else t('common.create'))
        dlg.open()

    def _room_dialog(site: dict, room: dict | None = None,
                     coords: tuple | None = None,
                     reverse: tuple | None = None) -> None:
        """Add/edit ROOM — the physical entity (v8.24): it carries the
        ADDRESS and its own GPS point. ``coords`` pre-fills the point
        of the map right-click; with ``reverse`` the dialog opens
        INSTANTLY (coords only) and the reverse-geocoded street address
        fills the field in the background — the Nominatim round-trip
        (up to 5 s) never blocks the popup."""
        dlg = EditDialog(t('dcim.room.edit') if room else t('dcim.room.add'))
        name = dlg.text(t('dcim.col.name'),
                        room['name'] if room else '', required=True)
        kind = dlg.select(
            t('dcim.col.kind'),
            {'room': t('dcim.kind.room'),
             'datacenter': t('dcim.kind.datacenter')},
            room.get('kind') if room else 'room')
        with dlg.field(t('dcim.col.address')):
            address_in = ui.textarea(
                value=(room.get('address') if room else '') or '') \
                .props('outlined dense autogrow') \
                .classes('w-full address-area')
        if reverse is not None:
            address_in.props('loading')

            async def _fill_address() -> None:
                rev = await asyncio.to_thread(_reverse_geocode, *reverse)
                try:
                    address_in.value = rev or ''
                    # NiceGUI 3.18: there is NO Element.remove_props()
                    # (that is a JS-side method) — calling it raises
                    # AttributeError, which the bare except swallowed, so
                    # the 'loading' spinner stayed on FOREVER next to the
                    # filled address. The Python API is props(remove=...).
                    address_in.props(remove='loading')
                    address_in.update()
                except Exception:  # noqa: BLE001 — dialog already closed
                    pass

            asyncio.create_task(_fill_address())
        # Prefill with the EFFECTIVE position: the room's own point,
        # else the right-clicked point (no site fallback anymore: a
        # room without coordinates is simply not on the map).
        effective = _room_coords(room) if room else coords
        latitude = dlg.number(
            t('dcim.col.latitude'),
            effective[0] if effective else None,
            min=-90, max=90, step=0.00001)
        longitude = dlg.number(
            t('dcim.col.longitude'),
            effective[1] if effective else None,
            min=-180, max=180, step=0.00001)
        # Rectangular footprint (meters) — REQUIRED, create AND edit:
        # without all three the room cannot host positioned racks (the
        # /dcim/racks 2D plan is drawn from them) and the backend
        # rejects null dimensions (RoomCreate required, RoomUpdate
        # forbids explicit null + partial states).
        width = dlg.number(t('dcim.plan.width'),
                           room.get('width_m') if room else None,
                           min=0.1, step=0.1, required=True)
        length = dlg.number(t('dcim.plan.length'),
                            room.get('length_m') if room else None,
                            min=0.1, step=0.1, required=True)
        height = dlg.number(t('dcim.plan.height'),
                            room.get('height_m') if room else None,
                            min=0.1, step=0.1, required=True)

        def _num(v) -> float | None:
            return float(v) if v not in (None, '') else None

        def _save():
            payload = {'name': name.value, 'kind': kind.value,
                       'address': (address_in.value or '').strip() or None,
                       'latitude': _num(latitude.value),
                       'longitude': _num(longitude.value),
                       'width_m': width.value, 'length_m': length.value,
                       'height_m': height.value}
            if room:
                prev = {'name': room['name'], 'kind': room['kind'],
                        'address': room.get('address'),
                        'latitude': room.get('latitude'),
                        'longitude': room.get('longitude'),
                        'width_m': room.get('width_m'),
                        'length_m': room.get('length_m'),
                        'height_m': room.get('height_m')}
                updated = _write('put', f"/dcim/rooms/{room['id']}",
                                 json=payload)
                if updated:
                    push_edit('put', f"/dcim/rooms/{room['id']}", prev)
            else:
                updated = _write('post', '/dcim/rooms',
                                 json=dict(payload, site_id=site['id']))
                if updated:
                    push_remove(f"/dcim/rooms/{updated['id']}")
            if updated:
                _patch_cache('rooms', updated)
                dlg.close()
                notify(t('dcim.saved'), type='positive')

        dlg.track(name, kind, address_in, latitude, longitude,
                  width, length, height)
        dlg.footer(_save,
                   save_label=None if room else t('common.create'))
        dlg.open()

    # Table row events pass the ROW as e.args (see _ACTIONS_SLOT).
    # The handler MUST be async and await confirm_dialog directly —
    # the previous "fire and forget" _run() coroutine was never
    # awaited (RuntimeWarning in the logs, delete did NOTHING). The
    # confirm dialog is created in the stable anchor so a table
    # refresh cannot close it mid-confirmation.
    async def _delete_site_flow(site: dict) -> None:
        with _dialog_scope():
            ok = await confirm_dialog(
                t('dcim.site.delete_confirm').format(name=site['name']),
                title=t('dcim.delete'), danger=True)
        if not ok:
            return
        site_id = site['id']
        if _call('delete', f"/dcim/sites/{site_id}"):
            push_restore('site', site_id)  # soft delete: undo = restore
            notify(t('dcim.site.deleted'), type='positive')

    def _room_coords(room) -> tuple | None:
        """Position of a room: its OWN point (v8.24 — no site fallback
        anymore: sites have no coordinates). A room without GPS is
        simply not on the map."""
        if room.get('latitude') is not None \
                and room.get('longitude') is not None:
            return (float(room['latitude']), float(room['longitude']))
        return None

    def _located_rooms() -> list:
        """(room, coords) for every room that can be placed."""
        located = [(r, _room_coords(r)) for r in (cache['rooms'] or [])]
        return [(r, loc) for r, loc in located if loc]

    def _site_zone(site) -> tuple | None:
        """A site has NO coordinates of its own: its zone is drawn from
        its PLACED ROOMS — (centroid, radius in METERS) so the circle is
        a real geographic extent (L.circle), stable at every zoom."""
        pts = [_room_coords(r) for r in (cache['rooms'] or [])
               if r['site_id'] == site['id']]
        pts = [pt for pt in pts if pt]
        if not pts:
            return None
        lat = sum(p[0] for p in pts) / len(pts)
        lon = sum(p[1] for p in pts) / len(pts)
        radius = 25.0
        for p in pts:
            radius = max(radius, _dist_m((lat, lon), p) + 14.0)
        return (lat, lon), radius

    def _px_to_latlng(x: float, y: float, z: float) -> tuple:
        """Inverse Web-Mercator: screen px -> latlng at zoom z."""
        n = 256.0 * (2.0 ** z)
        lng = x / n * 360.0 - 180.0
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
        return (lat, lng)

    def _site_zone_px(site, rooms_loc: list, zoom: float) -> dict | None:
        """Zone of a site in SCREEN px at the current zoom: a circle
        enclosing all the site's DISPLAYED room points, enlarged so it
        ALSO encloses the site name label placed above them. Returned
        as px center/radii + the geographic center (for the marker).
        The zone is drawn as a circleMarker (radius in SCREEN px): a
        meter-based L.circle shrinks to sub-pixel when zooming out
        (100 m < 1 px at z6 — the dashed circle used to vanish) and
        EXPLODES during a flyTo animation (fixed meter radius scaled by
        the animating zoom — a 2.8M-px SVG path froze the page). A px
        radius stays constant at every zoom and is recomputed at each
        moveend."""
        pts = [_mercator_px(loc[0], loc[1], zoom)
               for r, loc in rooms_loc if r['site_id'] == site['id']]
        if not pts:
            return None
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        # rooms' bounding circle + pin half-size, with a floor so a
        # single-room site still shows a visible circle at low zoom
        r_rooms = max(max(math.hypot(x - cx, y - cy) for x, y in pts) + 18.0,
                      30.0)
        r_full = r_rooms + 52.0  # room for the label + its arrow above
        center = _px_to_latlng(cx, cy, zoom)
        return {'cx': cx, 'cy': cy, 'r_rooms': r_rooms, 'r_full': r_full,
                'center': center}

    def _zones_px(rooms_loc: list, zoom: float) -> dict:
        """Per-site px zone circles at this zoom, cached in
        state['zone_px'] and shared by _zone_layers_draw (the dashed
        circle) and _cluster_layers_draw (the label anchors), so both
        always agree. Recomputed on every zoom/data redraw."""
        state['zone_px'] = {
            s['id']: zp
            for s in (cache['sites'] or [])
            if (zp := _site_zone_px(s, rooms_loc, zoom)) is not None
        }
        return state['zone_px']

    def _zone_fits(site_id, center, z) -> bool:
        """True when every placed room of the site lies within ~170
        screen px of the zone center at zoom z."""
        cx, cy = _mercator_px(center[0], center[1], z)
        for r, loc in _located_rooms():
            if r['site_id'] != site_id:
                continue
            x, y = _mercator_px(loc[0], loc[1], z)
            if math.hypot(x - cx, y - cy) > 170:
                return False
        return True

    def _zone_view(site_id, keep: float | None = None):
        """Fly target for a selected site: the zone centroid + the
        largest zoom where the whole zone fits in ~170 screen px (or
        the site's stored point when no room is placed yet). With
        ``keep`` (the current zoom), that zoom is REUSED when the zone
        already fits in it — selecting a site right after one of its
        rooms must not zoom back out (and vice versa)."""
        site = next((s for s in (cache['sites'] or [])
                     if s['id'] == site_id), None)
        if site is None:
            return None
        zone = _site_zone(site)
        if zone is None:
            # A site without placed rooms has nothing to show (v8.24):
            # not an error, it is just empty.
            return None
        center, radius = zone
        if keep is not None and keep > 5 and _zone_fits(site_id, center,
                                                          keep):
            return center, keep
        # Never above _MAP_MAX_ZOOM: a flyTo to z=19+ leaves an empty
        # (grey) tile pane instead of clamping to the OSM max zoom.
        for z in range(_MAP_MAX_ZOOM, 5, -1):
            if _zone_fits(site_id, center, z):
                return center, z
        return center, 5

    def _solo_zoom(loc, base: int = 13) -> int:
        """Smallest zoom at which this point shows as a SINGLE pin —
        farther than _CLUSTER_PX from every other site — so the
        selected site never lands on the map in clustered mode."""
        others = [l for _r, l in _located_rooms() if l != loc]
        if not others:
            return min(base, _MAP_MAX_ZOOM)
        for z in range(base, _MAP_MAX_ZOOM + 1):
            x, y = _mercator_px(loc[0], loc[1], z)
            ok = True
            for l in others:
                ox, oy = _mercator_px(l[0], l[1], z)
                if math.hypot(ox - x, oy - y) < _CLUSTER_PX:
                    ok = False
                    break
            if ok:
                return z
        return _MAP_MAX_ZOOM

    def _map_size_px() -> tuple:
        """Last reported Leaflet viewport size (w, h) in client px, from
        the _MAP_SIZE_JS ResizeObserver -> POST /dcim-map-size -> pref
        'dcim-map-size' (v7.65). (0, 0) when unknown."""
        size = app.storage.user.get('dcim-map-size') or {}
        try:
            return float(size.get('w') or 0), float(size.get('h') or 0)
        except (TypeError, ValueError):
            return 0.0, 0.0

    def _map_visible(lat, lng, zoom=None, margin: float = 30.0) -> bool:
        """True when (lat, lng) is ALREADY inside the current map
        viewport (with a margin) at this zoom — selection of such an
        object must NOT recenter/re-zoom the map (v7.65). Conservative:
        when the viewport size or the current view is unknown, returns
        False so the historical flyTo behavior is kept."""
        w, h = _map_size_px()
        mv = state.get('map_view')
        if not w or not h or not mv:
            return False
        z = float(zoom if zoom is not None else (mv[1] or 13))
        cx, cy = _mercator_px(mv[0][0], mv[0][1], z)
        x, y = _mercator_px(lat, lng, z)
        return (abs(x - cx) <= w / 2 - margin
                and abs(y - cy) <= h / 2 - margin)

    def _zone_visible(site_id, zoom, margin: float = 30.0) -> bool:
        """True when EVERY placed room of the site is inside the current
        viewport at this zoom — selecting the site then needs no fly
        (v7.65). Display positions (after cluster fan-out) are used when
        known, the raw coordinates otherwise."""
        w, h = _map_size_px()
        mv = state.get('map_view')
        if not w or not h or not mv:
            return False
        cx, cy = _mercator_px(mv[0][0], mv[0][1], zoom)
        disp = state.get('map_rooms') or {}
        for r, loc in _located_rooms():
            if r['site_id'] != site_id:
                continue
            d = disp.get(r['id']) or loc
            x, y = _mercator_px(d[0], d[1], zoom)
            if (abs(x - cx) > w / 2 - margin
                    or abs(y - cy) > h / 2 - margin):
                return False
        return True

    def _layout_signature(located: list, zoom: float):
        """Identity of the cluster layout at this zoom: markers that
        merged into / split from a cluster change it, panning never
        does. Drives the map rebuilds after a zoom."""
        clusters, singles = _cluster_layout(located, zoom)
        return (
            round(float(zoom), 2),  # site label anchors are px-based at
                                    # this zoom -> redraw them on zoom too
            tuple((round(c['lat'], 4), round(c['lon'], 4), c['n'])
                  for c in clusters),
            tuple((s['id'], round(loc[0], 4), round(loc[1], 4))
                  for s, loc in singles),
        )

    def _halo_layer(m, loc, radius: float = 24,
                   color: str = SELECTION_COLOR, dashed: bool = False):
        """Selection ring around a room/datacenter pin — SOLID, one single
        soft red (SELECTION_COLOR) for BOTH kinds: no amber/blue
        distinction on selection (the kind color stays on the pin icon
        and its label only). Distinct from the rose search pin so e2e
        selectors never collide."""
        opts = {'radius': radius, 'color': color, 'weight': 3,
                'fill': False}
        if dashed:
            opts['dashArray'] = '4 4'
        return m.generic_layer(
            name='circleMarker',
            args=[{'lat': loc[0], 'lng': loc[1]}, opts])

    def _site_ring_radius(site_id, loc) -> float:
        """A site is a ZONE: the selection ring must enclose every room
        of the site, not just its pin. Screen-pixel radius at the
        CURRENT zoom (the rebuild after a flyTo re-computes it)."""
        zoom = float((state.get('map_view') or (None, 13))[1] or 13)
        sx, sy = _mercator_px(loc[0], loc[1], zoom)
        radius = 24.0
        for r, rl in _located_rooms():
            if r['site_id'] != site_id:
                continue
            # DISPLAY position first: stacked rooms are fanned out on
            # screen (22px at z16 ≈ 176px at max zoom) — the ring must
            # enclose what the user SEES, not the hidden true point.
            disp = (state.get('map_rooms') or {}).get(r['id']) or rl
            x, y = _mercator_px(disp[0], disp[1], zoom)
            radius = max(radius, math.hypot(x - sx, y - sy) + 14)
        return radius

    def _remove_layer(m, layer) -> None:
        """Remove a layer from the LIVE map FOR SURE. NiceGUI's
        remove_layer() does list.remove(layer) FIRST and raises
        ValueError when the layer is not in m.layers (created on a
        previous map build, already removed…) — the JS removal is then
        NEVER sent and orphaned markers + permanent tooltips pile up on
        every zoom redraw until the page freezes (the reported 'map
        locked, no more dashed circle'). So: always send the JS
        remove_layer(id), unbind the tooltip first (else its DOM node
        survives the marker), then drop the Python reference."""
        try:
            layer.run_method('unbindTooltip')
        except Exception:
            pass
        m.run_method('remove_layer', layer.id)
        try:
            m.layers.remove(layer)
        except ValueError:
            pass

    def _drop_halo() -> None:
        """Remove the selection ring from the LIVE map (never rebuild
        the map for a selection: ui.refreshable.refresh() is
        fire-and-forget, the rebuild lands in a background task and
        anything read right after it is still the OLD element)."""
        m = state.get('map_el')
        halo = state.get('halo')
        if m is not None and halo is not None:
            _remove_layer(m, halo)
        state['halo'] = None

    def _clear_search() -> None:
        """Reset the map SEARCH mode: forget the result location (so the
        next map render does not redraw the rose pin), remove the pin
        from the LIVE map if there is one, and empty the search box.
        Called when a site/room/rack/stock selection takes over the map,
        on empty-ground click, when the rose pin itself is clicked, and
        from the search box's clear button."""
        state.pop('search_loc', None)
        state.pop('map_query', None)
        state.pop('sugg_applied', None)
        marker = state.pop('search_marker', None)
        m = state.get('map_el')
        if marker is not None and m is not None and m.is_initialized:
            _remove_layer(m, marker)
        box = state.get('search_input')
        if box is not None:
            try:
                box.value = ''  # fires value_change -> hides suggestions
            except Exception:
                pass  # page navigated meanwhile
        btn = state.get('search_clear_btn')
        if btn is not None:
            try:
                btn.style('display: none;')
            except Exception:
                pass

    def _select_site(site_id, fly: bool = True) -> None:
        """Select a site: highlight its table row, move the selection
        ring on the LIVE map (no rebuild), and fly to the site at a
        zoom where it shows as a single pin. Shared by row and map
        clicks."""
        prev_room = state.get('selected_room')
        prev_mode = state.get('middle_mode')
        _keep_scroll()
        _clear_search()  # a selection takes over the map: drop the old search pin
        state['selected'] = site_id
        state['selected_room'] = None
        # Site selection leaves plan mode: the middle pane shows the map
        state['filter_room'] = None
        state['selected_rack'] = None
        state['selected_stock'] = None
        state['middle_mode'] = 'map'
        persist_dcim_state(state)
        # A site has no pin: the target is its ZONE (the view that fits
        # all its placed rooms — see _zone_view). Coming from one of the
        # site's OWN rooms, the current zoom is kept when the zone
        # still fits in it: no zoom ping-pong site <-> room.
        mv = state.get('map_view')
        cur_z = float(mv[1]) if mv and mv[1] else None
        keep = None
        if prev_room is not None and cur_z:
            proom = next((r for r in (cache['rooms'] or [])
                         if r['id'] == prev_room), None)
            if proom and proom.get('site_id') == site_id:
                keep = cur_z
        view = _zone_view(site_id, keep=keep)
        # v7.65: when the whole zone is ALREADY inside the viewport AND
        # the current zoom is at least the target one (no zoom-in
        # needed), keep the current view — selecting the site only
        # repaints the zone fill, no recenter, no re-zoom. At a lower
        # zoom everything is "visible" but unreadable: the fly still
        # happens to zoom onto the zone.
        if (view is not None and cur_z and cur_z >= float(view[1])
                and _zone_visible(site_id, cur_z)):
            view = None
        m = state.get('map_el')
        # v7.65: live path whenever the map is already shown (prev_mode
        # 'map') and stays shown (site selection always sets 'map') —
        # even right after a ROOM selection (the toggle then HIDES, but it
        # has its own refreshable middle_toggle, so the pane — and the
        # ui.leaflet element — is NOT rebuilt: no grey tile flash).
        if (fly and prev_mode == 'map'
                and m is not None and m.is_initialized):
            # Same pane, map already live: ANIMATED flyTo on the live
            # map, NO middle_pane.refresh() — the Leaflet element and its
            # tiles are not rebuilt. map_view is set here AND by moveend.
            # The selection is now the SITE: drop a possible room halo
            # (the old code rebuilt the pane, which simply never redrew it).
            _drop_halo()
            if view is not None:
                state.pop('pending_fly', None)
                state['map_view'] = (tuple(view[0]), view[1])
                m.run_map_method('flyTo', view[0], view[1])
                _redraw_zones(m, float(view[1]))  # zone gets the violet fill
            else:
                # Zone already visible: repaint the fill at the current
                # view — the live map is NOT moved at all.
                _redraw_zones(m, cur_z or 13.0)
            sites_table.refresh()
            props_panel.refresh()
            _map_hint.refresh()
            middle_toggle.refresh()
            return
        # Otherwise the middle pane is refreshed and the Leaflet element
        # RE-CREATED: initialize it at the CURRENT view (map_view left
        # untouched) and let the new map's 'init' hook fly (animated) to
        # the site's zone. Setting map_view to the target here would make
        # the new map jump straight there with no flyTo animation.
        if view is not None:
            state['pending_fly'] = (tuple(view[0]), view[1])
        else:
            # No fly (zone already visible, or nothing to show): drop a
            # stale pending_fly so the rebuilt map stays on the view.
            state.pop('pending_fly', None)
        sites_table.refresh()
        props_panel.refresh()
        _map_hint.refresh()
        middle_toggle.refresh()
        middle_pane.refresh()

    def _pref_mode(kind: str, default: str) -> str:
        """The last middle-pane mode the USER explicitly chose with the
        Carte/Plan/Stock toggle WHILE a selection of this ``kind``
        ('room' | 'rack' | 'stock') was active — persisted per kind in
        the UI prefs (dcim-mode-<kind>), so each type remembers its OWN
        choice independently. Legacy 'dcim-middle-mode' is the fallback."""
        m = app.storage.user.get(f'dcim-mode-{kind}')
        if m is None:
            m = app.storage.user.get('dcim-middle-mode', default)
        return m if m in ('map', 'plan', 'stock') else default

    def _select_room(room_id, fly: bool = True,
                     mode: str | None = None, kind: str = 'room') -> None:
        """Select a room: highlight the room's row AND its site's row
        (the site context follows), ring + fly to the room's spot.

        ``mode``: the middle-pane mode to switch to. None = the mode the
        USER last picked with the Carte/Plan toggle for THIS kind of
        selection (``kind`` = 'room', or 'rack' when a rack row was
        clicked — persisted per kind as 'dcim-mode-<kind>'), defaulting
        to 'plan' (the historical auto-switch). 'stock' is not renderable
        without a selected stock: a room/rack falls back to 'plan'."""
        room = next((r for r in (cache['rooms'] or [])
                     if r['id'] == room_id), None)
        if room is None:
            return
        prev_site = state.get('selected')
        prev_room = state.get('selected_room')
        prev_mode = state.get('middle_mode')
        _keep_scroll()
        _clear_search()  # a selection takes over the map: drop the old search pin
        state['selected_room'] = room_id
        state['selected'] = room['site_id']
        # The plan reads state['filter_room'].
        state['filter_room'] = room_id
        state['selected_rack'] = None
        state['selected_stock'] = None
        # Selecting a ROOM restores the last USER-CHOSEN mode for this
        # selection kind instead of resetting the pane on every click.
        _m = mode or _pref_mode(kind, 'plan')
        if _m == 'stock':
            _m = 'plan'
        state['middle_mode'] = _m
        persist_dcim_state(state)
        # Tree table: the room's row lives UNDER its site — make sure
        # the site is expanded, else the highlight would be invisible.
        state['collapsed_sites'].discard(room['site_id'])
        sites_table.refresh()
        props_panel.refresh()
        m = state.get('map_el')
        # Display position first (stacked rooms are fanned out on the
        # map — the ring must sit where the square is VISIBLE), true
        # point otherwise.
        loc = (state.get('map_rooms') or {}).get(room_id) \
            or _room_coords(room)
        if loc is None:
            middle_toggle.refresh()
            middle_pane.refresh()
            return
        # A room of the ALREADY-selected site keeps the current
        # zoom (the site's zone view already shows it) — no zoom
        # out-and-back when toggling site <-> its room.
        mv = state.get('map_view')
        cur_z = float(mv[1]) if mv and mv[1] else None
        z = (cur_z if prev_site == room['site_id'] and cur_z
             else _solo_zoom(loc, base=15))
        # v7.65: skip the fly only when the room is ALREADY inside the
        # viewport AND the current zoom is at least the target one (no
        # zoom-in needed) — then the selection ring is drawn where the
        # room already is: no recenter, no re-zoom. At a lower zoom the
        # room is "visible" but lost in a cluster: the fly still happens.
        if (cur_z is not None and cur_z >= z
                and _map_visible(loc[0], loc[1], cur_z)):
            target = None
        else:
            target = (tuple(loc), z)
        # Same contract as _select_site: when the map is ALREADY live and
        # the pane stays in 'map' mode, do NOT rebuild the pane — a
        # middle_pane.refresh() would re-create ui.leaflet and its tiles
        # would FLASH GREY while reloading (v7.65, the map-click path
        # arrives here with fly=False). The toggle has its OWN refreshable
        # (middle_toggle) so it can appear without touching the map.
        # Animated flyTo (only when fly AND a target) + selection ring on
        # the LIVE map instead.
        if (state.get('middle_mode') == 'map' and prev_mode == 'map'
                and m is not None and m.is_initialized):
            if target is not None and fly:
                state.pop('pending_fly', None)
                state['map_view'] = target
                m.run_map_method('flyTo', target[0], target[1])
            _map_hint.refresh()
            _drop_halo()
            state['halo'] = _halo_layer(m, loc)  # soft-red selection ring
            _redraw_zones(m, z)  # the site zone loses its "selected" fill
            middle_toggle.refresh()
            return
        # Otherwise the pane is (re)built. With fly=True do NOT move
        # map_view: the next map render starts from the user's CURRENT
        # view and _fly_after_init ANIMATES to the room (pending_fly) —
        # the same fly_to as a site selection, no jump-cut when the
        # pane switches plan -> map (Carte toggle). When the room is
        # already visible (target None) the view is left untouched and a
        # stale pending_fly is dropped.
        if target is not None:
            if fly:
                state['pending_fly'] = target
            else:
                state['map_view'] = target
        else:
            state.pop('pending_fly', None)
        middle_toggle.refresh()
        middle_pane.refresh()

    def _deselect_site() -> None:
        _keep_scroll()
        _clear_search()
        prev_mode = state.get('middle_mode')
        state['selected'] = None
        state['selected_room'] = None
        state['filter_room'] = None
        state['selected_rack'] = None
        state['selected_stock'] = None
        state['middle_mode'] = 'map'
        state.pop('pending_fly', None)
        persist_dcim_state(state)
        sites_table.refresh()
        props_panel.refresh()
        _map_hint.refresh()
        m = state.get('map_el')
        # v7.65: empty-ground click on a LIVE map = deselect WITHOUT
        # rebuilding the pane (no grey tile flash): just drop the halo,
        # repaint the zones and hide the toggle.
        if (prev_mode == 'map' and m is not None and m.is_initialized):
            mv = state.get('map_view')
            _drop_halo()
            _redraw_zones(m, float(mv[1]) if mv and mv[1] else 13.0)
            middle_toggle.refresh()
            return
        middle_toggle.refresh()
        middle_pane.refresh()
        _drop_halo()

    def _select_stock(stock_id) -> None:
        """Select a STOCK row in the tree: the middle pane switches to the
        STOCK view (neither map nor plan — it lists the stock's devices
        and the loose spares that can be placed into it) and the props
        panel shows the stock card. The room context stays selected and
        expanded. The pane follows the last USER-CHOSEN mode FOR THE
        STOCK kind (persisted per kind as 'dcim-mode-stock'): an explicit
        CARTE choice keeps the map across stock selections, an explicit
        STOCK choice keeps the stock view — independently of the
        room/rack choices."""
        stock = next((s for s in (_fetch_cached(cache, '/dcim/stocks') or [])
                      if s['id'] == stock_id), None)
        room = next((r for r in (cache['rooms'] or [])
                     if stock and r['id'] == stock['room_id']), None)
        if stock is None or room is None:
            return
        _keep_scroll()
        _clear_search()
        state['selected_stock'] = stock_id
        state['selected_rack'] = None
        state['selected_room'] = room['id']
        state['selected'] = room['site_id']
        state['filter_room'] = room['id']
        # The stock view is the natural pane for a stock, but the USER's
        # explicit choice FOR THE STOCK kind (dcim-mode-stock: 'map' or
        # 'stock') wins and is reused across stock selections.
        state['middle_mode'] = (
            'map' if _pref_mode('stock', 'stock') == 'map' else 'stock')
        state['collapsed_sites'].discard(room['site_id'])
        state['collapsed_rooms'].discard(room['id'])
        persist_dcim_state(state)
        # When the user switches back to Carte, the map FLIES to the
        # stock's room (same as a plain room selection): pending_fly is
        # consumed by _fly_after_init on the next map render.
        loc = (state.get('map_rooms') or {}).get(room['id']) \
            or _room_coords(room)
        if loc is not None:
            state['pending_fly'] = (tuple(loc), _solo_zoom(loc, base=15))
        sites_table.refresh()
        props_panel.refresh()
        middle_toggle.refresh()
        middle_pane.refresh()

    # -- Ctrl+click "pick up / drop" move mode (sites AND rooms) --------
    def _start_move(kind: str, entity: dict) -> None:
        # Stored coordinates (None = the position came from address
        # geocoding): what Ctrl+Z will restore if the move is undone.
        state['moving'] = {'kind': kind, 'id': entity['id'],
                           'name': entity['name'],
                           'prev': (entity.get('latitude'),
                                    entity.get('longitude')),
                           'prev_address': entity.get('address')}
        # Visual feedback, twofold: the OBJECT's marker swaps to its
        # "arrows" variant, and the map-wide cursor becomes "move".
        # The cursor is toggled with run_javascript on the BODY (never
        # via element classes: the props push blanks the tiles, and the
        # class on the leaflet div does not survive Vue's patches).
        # Rooms only (v8.24): sites have no coordinates and no pin.
        marker = (state.get('room_markers') or {}).get(entity['id'])
        if marker is not None:
            marker.run_method(':setIcon', _icon_for(kind, moving=True))
        ui.run_javascript(
            "document.body.classList.add('dcim-map-moving')")
        # PERSISTENT toast: visible for the WHOLE move (drop on the
        # map, Esc, a failed drop or a page change dismiss it — a
        # transient toast vanished long before the user drops).
        notify_ongoing(
            t('dcim.map.move_ongoing'),
            title=t('dcim.map.move_title')
                .format(name=state['moving']['name']),
            position='top', type='warning', toast_id=_MOVE_TOAST_ID)

    def _restore_moved_icon() -> None:
        """Put the entity's normal pin back (cancel / failed drop)."""
        mv = state.get('moving') or {}
        marker = (state.get('room_markers') or {}).get(mv.get('id'))
        if marker is not None:
            marker.run_method(':setIcon',
                              _icon_for(mv.get('kind') or 'room',
                                        moving=False))

    def _cancel_move() -> None:
        if state.get('moving'):
            _restore_moved_icon()
            state['moving'] = None
            ui.run_javascript(
                "document.body.classList.remove('dcim-map-moving')")
            dismiss_toast(_MOVE_TOAST_ID)
            notify(t('dcim.map.move_cancelled'), type='info')

    async def _drop_move(lat: float, lon: float) -> None:
        mv = state.get('moving')
        if not mv:
            return
        # Rooms only (v8.24): sites have no coordinates.
        path = f"/dcim/rooms/{mv['id']}"
        ui.run_javascript(
            "document.body.classList.remove('dcim-map-moving')")
        # The address FOLLOWS the pin: reverse-geocode the drop spot
        # (cached Nominatim round-trip) and send it with the coords.
        # When the geocode fails, the previous address is kept, not
        # wiped.
        rev = await asyncio.to_thread(_reverse_geocode, lat, lon)
        payload = {'latitude': lat, 'longitude': lon}
        if rev:
            payload['address'] = rev
        updated = _write('put', path, json=payload)
        if not updated:
            # keep the entity where it is: pin + mode back to normal
            _restore_moved_icon()
            state['moving'] = None
            dismiss_toast(_MOVE_TOAST_ID)
            return
        if isinstance(updated, dict):
            _patch_cache('rooms', updated)
        # undo history (Ctrl+Z, persistent stack — undo.py): every
        # COMPLETED move can be reverted to its previous pin position
        prev = mv.get('prev') or (None, None)
        push({'op': 'put', 'path': f"/dcim/rooms/{mv['id']}",
              'json': {'latitude': prev[0], 'longitude': prev[1],
                       'address': mv.get('prev_address')},
              'msg': 'dcim.map.move_undone', 'label': mv['name']})
        state['moving'] = None
        dismiss_toast(_MOVE_TOAST_ID)
        notify(t('dcim.map.moved'), type='positive')
        # local repaint (cache patched with the new address) — the SSE
        # dcim_changed event refreshes tables + map (the pins are
        # redrawn with their normal icon at the new position)
        _refresh_sites()

    @ui.refreshable
    def _map_hint() -> None:
        """Right-click hint: what the right-click will create depends
        on the SELECTED site (a room) or the absence of selection (a
        site). Refreshed by _select_site/_deselect_site."""
        sel = next((s for s in (cache['sites'] or [])
                    if s['id'] == state.get('selected')), None)
        if sel is not None:
            ui.label(t('dcim.map.add_hint_room').format(site=sel['name'])) \
                .classes('text-xs text-muted')
        else:
            ui.label(t('dcim.map.add_hint')) \
                .classes('text-xs text-muted')

    def _cluster_layers_draw(m, rooms_loc, zoom, binds=None) -> None:
        """(Re)draw the ZOOM-DEPENDENT layers (room clusters + single
        room markers) on map m, tracked in state['cluster_layers'] so
        _cluster_layers_clear() can remove them later WITHOUT touching
        the map element (tiles/zoom/pan stay — no flicker).
        During the initial build the map is not initialized yet
        (run_method would be a NullResponse no-op): pass the render's
        `binds` list; on a live map (zoom-driven redraw) pass None and
        the run_methods apply immediately."""
        _zones_px(rooms_loc, zoom)  # px zone circles shared with
                                     # _zone_layers_draw (label anchors)
        clusters, singles = _cluster_layout(rooms_loc, zoom)
        # Clustering: at low zoom overlapping ROOM pins merge into a
        # single circle carrying the count.
        state['clusters'] = clusters
        # hit-test: only the VISIBLE single rooms (clustered rooms
        # are reached by zooming the cluster in)
        state['map_rooms'] = {r['id']: loc for r, loc in singles}
        # v7.65: clicking a room's LABEL must behave like clicking its
        # pin. The permanent label sits ~18 px right of the pin and
        # extends by its text width, so the per-room hit radius covers
        # pin + label (the label tooltip is pointer-events:none, the
        # click already reaches the map at the label position).
        state['map_room_hit'] = {}
        # site label anchors (lat, lng) — a site has no pin, its label
        # pill above the zone circle is its click target on the map
        state['map_site_labels'] = {}
        state['room_markers'] = {}
        state['layout_sig'] = _layout_signature(rooms_loc, zoom)
        layers: list = []
        state['cluster_layers'] = layers

        def _defer(layer, method, *margs) -> None:
            if binds is not None and not m.is_initialized:
                binds.append((layer, method, *margs))
            else:
                layer.run_method(method, *margs)

        for c in clusters:
            # Neutral slate: blue now means "datacenter", a cluster of
            # mixed rooms must not read as one.
            circle = m.generic_layer(
                name='circleMarker',
                args=[{'lat': c['lat'], 'lng': c['lon']},
                      {'radius': 18, 'color': '#64748b', 'weight': 2,
                       'fillColor': '#64748b', 'fillOpacity': 0.85}])
            layers.append(circle)
            _defer(circle, 'bindTooltip', str(c['n']),
                   {'permanent': True, 'direction': 'center',
                    'className': 'cluster-count'})

        moving = (state.get('moving') or {})
        room_has_stock = {s_['room_id'] for s_ in
                          (_fetch_cached(cache, '/dcim/stocks') or [])}
        for r, loc in singles:
            # No dashed identity ring around the pin anymore (visual
            # clutter): the kind color lives on the pin icon + label, and
            # the selection is the single soft-red halo.
            # Non-interactive: a click on the pin must reach the MAP
            # (Leaflet layer clicks are not reliably bridged to
            # map-click); _map_click's proximity hit-test selects the
            # room instead.
            mk = m.marker(latlng=loc, options={'interactive': False})
            state['room_markers'][r['id']] = mk
            layers.append(mk)
            # estimated width of the right-side name label (10 px font):
            # the click hit box = pin circle + label box to the right
            state['map_room_hit'][r['id']] = 12.0 + len(r['name']) * 6.2
            is_moving = (moving.get('kind') == 'room'
                         and moving.get('id') == r['id'])
            _defer(mk, ':setIcon',
                   _icon_for(('room_dc'
                              if r['kind'] == 'datacenter'
                              else 'room'), is_moving,
                             has_stock=r['id'] in room_has_stock))
            # Non-interactive layers cannot open tooltips on hover:
            # permanent label instead, right of the square (the site
            # label sits ABOVE the zone). Label pill follows the kind
            # color (amber room / blue datacenter).
            _defer(mk, 'bindTooltip', r['name'],
                   {'permanent': True, 'direction': 'right',
                    'offset': (18, 8),
                    'className': ('room-name-label label-dc'
                                  if r['kind'] == 'datacenter'
                                  else 'room-name-label')})

        # Site NAME labels: one invisible anchor per zone, in SCREEN px
        # 28 px ABOVE the rooms' bounding circle (state['zone_px']) at
        # the CURRENT zoom. The drawn zone circle is enlarged to also
        # enclose this label, so label and circle move together at
        # every zoom and the label never falls back onto central pins.
        for s in (cache['sites'] or []):
            zone = (state.get('zone_px') or {}).get(s['id'])
            if zone is None:
                continue
            lat, lng = _px_to_latlng(zone['cx'],
                                     zone['cy'] - zone['r_rooms'] - 28.0,
                                     zoom)
            # the label pill rides on this anchor: it IS the site's
            # click target on the map (a site has no pin of its own)
            state['map_site_labels'][s['id']] = (lat, lng)
            anchor = m.marker(latlng=(lat, lng),
                              options={'interactive': False})
            layers.append(anchor)
            _defer(anchor, ':setIcon',
                   "L.divIcon({className: 'site-label-anchor', html: '', "
                   "iconSize: [0, 0], iconAnchor: [0, 0]})")
            # Site label = violet globe glyph + name in one violet pill
            # (sites have no coordinates of their own: the zone circle is
            # their pin, the label rides above it).
            globe = _SITE_GLOBE_VIOLET.replace('width="30" height="30"',
                                               'width="11" height="11"')
            _defer(anchor, 'bindTooltip',
                   '<span style="display:inline-flex;align-items:center;'
                   'gap:3px;line-height:0">' + globe
                   + '<span>' + str(s['name']) + '</span></span>',
                   {'permanent': True, 'direction': 'center',
                    'className': 'site-code-label'})

    def _zone_layers_draw(m, rooms_loc, zoom, binds=None) -> None:
        """(Re)draw the site zone circles on map m, tracked in
        state['zone_layers'] so the in-place redraw can remove them
        without touching the map element. The circles are computed in
        SCREEN px at the CURRENT zoom (state['zone_px'] via _zones_px):
        each encloses the site's room pins AND its name label at every
        zoom — a meter-based radius vanished below ~z10 (100 m < 1 px).
        Same binds contract as _cluster_layers_draw (defer during the
        initial build)."""
        layers: list = []
        state['zone_layers'] = layers
        zones = _zones_px(rooms_loc, zoom)

        def _defer(layer, method, *margs) -> None:
            if binds is not None and not m.is_initialized:
                binds.append((layer, method, *margs))
            else:
                layer.run_method(method, *margs)

        for s in (cache['sites'] or []):
            zone = zones.get(s['id'])
            if zone is None:
                continue
            # circleMarker: radius in SCREEN px (constant during zoom
            # animations — an L.circle with meter radius would explode
            # mid-flyTo and shrink to nothing at low zoom). Site zones
            # are VIOLET dashed (KIND_COLOR['site']): blue is the
            # datacenter. The SELECTED site's zone is FILLED with a
            # semi-transparent violet (0.18) — that fill IS the site
            # selection indicator (a site has no pin/halo of its own).
            sel = (state.get('selected') == s['id']
                   and state.get('selected_room') is None)
            circle = m.generic_layer(
                name='circleMarker',
                args=[{'lat': zone['center'][0], 'lng': zone['center'][1]},
                      {'radius': zone['r_full'],
                       'color': KIND_COLOR['site'],
                       'weight': 2.0 if sel else 1.5, 'dashArray': '6 6',
                       'fill': True, 'fillColor': KIND_COLOR['site'],
                       'fillOpacity': 0.18 if sel else 0.03,
                       'interactive': False}])
            layers.append(circle)
            # NOTE: the site NAME label is drawn by _cluster_layers_draw
            # from the same state['zone_px'] (anchor 26 px above the
            # rooms' bounding circle, INSIDE this enlarged zone).

    def _zone_layers_clear() -> None:
        m = state.get('map_el')
        for layer in (state.get('zone_layers') or []):
            if m is not None:
                _remove_layer(m, layer)
        state['zone_layers'] = []

    def _redraw_zones(m, zoom) -> None:
        """Redraw the site zone circles ON THE LIVE MAP. A pure selection
        change does not alter the zoom/layout signature, so moveend does
        NOT redraw them — the selected-site violet fill needs this
        explicit pass (called from the live selection paths)."""
        rooms_loc = _fan_stacked_rooms(_located_rooms())
        _zone_layers_clear()
        _zone_layers_draw(m, rooms_loc, float(zoom))

    def _redraw_halo() -> None:
        """Redraw the selected room's selection ring ON THE LIVE MAP.

        Lives at sites_tab scope ON PURPOSE: it is called from BOTH
        _redraw_map_layers (SSE/poll data refresh — the ring must follow
        a room dropped at a new position) and the map's moveend handler
        (the ring is defined in SCREEN PIXELS, so a zoom change — flyTo
        included — must recompute it, even when no cluster-layout change
        triggers a rebuild). It used to be nested inside sites_map():
        _redraw_map_layers then raised NameError AFTER the pins had been
        redrawn, leaving the stale ring at the room's OLD position
        (caught by safe_auto_refresh, so only the logs knew)."""
        if state.get('selected') is None:
            return
        m = state.get('map_el')
        if m is None or not m.is_initialized:
            return
        # Only ROOMS are physical: the selection ring follows the
        # selected room; a selected SITE has no ring (its permanent
        # zone circle is already on the map).
        if state.get('selected_room') is not None:
            room = next((r for r in (cache['rooms'] or [])
                         if r['id'] == state['selected_room']), None)
            loc = ((state.get('map_rooms') or {})
                   .get(state['selected_room'])
                   or (_room_coords(room) if room else None))
            if loc is not None:
                _drop_halo()
                state['halo'] = _halo_layer(m, loc)  # soft-red selection ring

    def _redraw_map_layers() -> None:
        """The map DATA changed (SSE/poll) with the map ALIVE: redraw
        the data layers IN PLACE — recreating the ui.leaflet reloaded
        the tiles, which read like a laggy freeze after every room
        drop (the toast was suspected, but the tile reload was the
        real culprit). Falls back to a full refresh when the map
        element is not usable (first build)."""
        m = state.get('map_el')
        if m is None or not m.is_initialized:
            sites_map.refresh()
            return
        rooms_loc = _fan_stacked_rooms(_located_rooms())
        zoom = float((state.get('map_view') or (None, 13))[1] or 13)
        _zone_layers_clear()
        _zone_layers_draw(m, rooms_loc, zoom)
        _cluster_layers_clear()
        _cluster_layers_draw(m, rooms_loc, zoom)
        _redraw_halo()

    def _cluster_layers_clear() -> None:
        """Remove the zoom-dependent layers from the LIVE map. The map
        element, its tiles, zoom and pan are untouched: a full
        sites_map.refresh() recreated the ui.leaflet and the tile
        reload made the map flicker after every zoom change."""
        m = state.get('map_el')
        for layer in (state.get('cluster_layers') or []):
            if m is not None:
                _remove_layer(m, layer)
        state['cluster_layers'] = []

    @ui.refreshable
    def sites_map() -> None:
        # SITES have no position of their own: only the ROOMS are
        # physical. The map draws the rooms (with room clusters) and a
        # PERMANENT dashed geographic circle per site enclosing all
        # its placed rooms.
        rooms_loc = _fan_stacked_rooms(_located_rooms())
        zones = []
        for s in (cache['sites'] or []):
            zone = _site_zone(s)
            if zone is not None:  # a site without placed rooms has no zone
                zones.append((s, zone[0], zone[1]))
        if rooms_loc or zones or admin:
            with ui.column().classes('card w-full gap-1 p-4') \
                    .style('flex:1 1 auto;min-height:0;'):
                with ui.row().classes('items-center gap-2'):
                    ui.icon('map', size='0.9rem').classes('text-muted')
                    ui.label(t('dcim.map.title')).classes('card-title')
                if admin:
                    # The "clic spécial": with a site selected, a
                    # right-click adds a ROOM for that site; without
                    # one, it adds a SITE. The label says which —
                    # refreshed on every selection change.
                    _map_hint()
                    ui.label(t('dcim.map.move_hint')) \
                        .classes('text-xs text-muted')
                # The user's view (pan/zoom) survives rebuilds: every
                # moveend updates state['map_view'], reused as the
                # center/zoom of the next render instead of snapping
                # back to the initial position.
                if state.get('map_view'):
                    center, zoom = state['map_view']
                elif zones:
                    center, zoom = zones[0][1], (13 if len(zones) == 1 else 6)
                elif rooms_loc:
                    center, zoom = rooms_loc[0][1], 13
                else:
                    # No placed room yet: a generic France view so the
                    # admin can still right-click somewhere.
                    center, zoom = (46.6, 2.4), 5
                # Height persisted per user (corner drag handle). The
                # height lives on the WRAPPER, NOT on the leaflet: every
                # moveend makes NiceGUI re-push the leaflet's props and
                # its SERVER-side style — a client-side height on the
                # map element itself was overwritten (snap back to the
                # pre-drag value). The wrapper is never updated by
                # NiceGUI, so the drag result sticks.
                with ui.element('div').classes('dcim-map-wrap') \
                        .style('position: relative; width: 100%; '
                               'flex: 1 1 auto; min-height: 0;'):
                    # minZoom + world maxBounds: without them Leaflet
                    # REPEATS the globe horizontally at extreme low
                    # zooms (several world copies side by side) and the
                    # OSM tiles keep rendering past +/-180 degrees.
                    map_el = ui.leaflet(
                        center=center, zoom=zoom,
                        options={
                            'minZoom': 3,
                            # maxZoom = OSM tile max: a flyTo past it does
                            # not clamp and leaves a grey, tile-less map.
                            'maxZoom': _MAP_MAX_ZOOM,
                            'maxBounds': [[-85.0, -180.0], [85.0, 180.0]],
                            'maxBoundsViscosity': 1.0,
                        }) \
                        .classes('w-full').style(
                            'height: 100%; border-radius: 8px; '
                            'z-index: 0;')

                    # -- place/address search (Nominatim, cached) ----
                    # Find a city/an address FIRST, then right-click to
                    # add the site there. ui.keyboard ignores inputs, so
                    # typing here never disturbs the Ctrl-move tracking.
                    # The input has an AUTOCOMPLETE dropdown: suggestions
                    # (up to 5 Nominatim hits) appear while typing
                    # (debounced 450 ms); Enter / the button fly to the
                    # best hit.
                    def _sugg_hide() -> None:
                        try:
                            sugg_box.style('display: none;')
                        except Exception:
                            pass  # page navigated meanwhile

                    def _apply_hit(hit) -> None:
                        """Fly to a Nominatim hit + drop the rose result
                        marker (shared by Enter/button and the suggestion
                        dropdown)."""
                        loc = (float(hit['lat']), float(hit['lon']))
                        state['search_loc'] = loc
                        _sugg_hide()
                        m = state.get('map_el')
                        if m is not None and m.is_initialized:
                            old_marker = state.get('search_marker')
                            if old_marker is not None:
                                _remove_layer(m, old_marker)
                            state['search_marker'] = _search_marker(m, loc)
                            m.run_map_method('flyTo', loc,
                                            _zoom_for_hit(hit))
                        btn = state.get('search_clear_btn')
                        if btn is not None:
                            try:
                                btn.style('display: inline-block;')
                            except Exception:
                                pass

                    async def _fetch_sugg(q: str, lang: str) -> None:
                        """Autocomplete fetch: suggestions for the query
                        at the time the debounce fired; a response that
                        arrived after the query changed again is dropped.
                        Runs as a DETACHED task: the slot stack is empty, so
                        every DOM touch goes through an explicit
                        `with sugg_box:` (and the language is captured by
                        the caller — current_language() needs a slot)."""
                        try:
                            mv = state.get('map_view')
                            near = tuple(mv[0]) if mv and mv[0] else None
                            hits = await asyncio.to_thread(
                                _geocode_suggest, q, 5, lang, near)
                        except Exception:
                            hits = []
                        if (search_in.value or '').strip() != q:
                            return  # stale response
                        try:
                            with sugg_box:  # explicit slot for the task
                                sugg_box.clear()
                                for h in hits:
                                    label = (h.get('display_name')
                                             or '').strip()
                                    if not label:
                                        continue

                                    def _pick(h=h, label=label) -> None:
                                        # setting .value re-fires value_change
                                        # -> guard so the dropdown does not
                                        # reopen right after a pick
                                        state['sugg_applied'] = label
                                        search_in.value = label
                                        _apply_hit(h)

                                    b = ui.button(on_click=_pick) \
                                        .props('flat dense no-caps align=left') \
                                        .classes('w-full sugg-item')
                                    dm = h.get('dist_m')
                                    if dm is not None:
                                        b.props(f'data-dist={round(dm)}')
                                    with b:
                                        with ui.row().classes(
                                                'items-center no-wrap '
                                                'gap-2 w-full'):
                                            ui.icon(h.get('icon') or 'place',
                                                    size='18px') \
                                                .classes('text-muted')
                                            ui.label(label) \
                                                .classes('sugg-label')
                                sugg_box.style('display: flex;' if hits
                                               else 'display: none;')
                        except Exception:
                            pass  # page navigated meanwhile

                    def _on_query_change(e) -> None:
                        q = (e.value or '').strip()
                        if q and q == state.get('sugg_applied'):
                            state['sugg_applied'] = None  # consume once
                            return
                        old = state.get('sugg_timer')
                        if old is not None:
                            old.cancel()
                        if not q:
                            _sugg_hide()
                            return
                        lang = current_language()  # event context: slot OK
                        state['sugg_timer'] = ui.timer(
                            0.45,
                            lambda q=q, lang=lang: asyncio.create_task(
                                _fetch_sugg(q, lang)),
                            once=True)

                    async def _map_search() -> None:
                        # ASYNC HANDLER (not a background task):
                        # t()/notify() need the event's slot context —
                        # a detached task has an EMPTY slot stack and
                        # crashed on the no-result toast.
                        query = (search_in.value or '').strip()
                        if not query:
                            return
                        state['map_query'] = query
                        _sugg_hide()
                        # blocking urllib: off the event loop.
                        # Prefix-aware suggestions first (Photon), then the
                        # Nominatim single hit as fallback.
                        # Enter/button = "go to <place>": pure relevance
                        # (no near) so searching a city name flies to the
                        # city, not to a same-named street at the map edge.
                        hits = await asyncio.to_thread(
                            _geocode_suggest, query, 1, current_language())
                        hit = hits[0] if hits else await asyncio.to_thread(
                            _geocode_hit, query)
                        if hit is None:
                            notify(t('dcim.map.search_none'),
                                   type='warning')
                            return
                        _apply_hit(hit)

                    with ui.element('div').classes('map-search-wrap').style(
                            # top-RIGHT: Leaflet's zoom control lives
                            # top-left, the search must not cover it
                            'position: absolute; top: 10px; right: 10px; '
                            'z-index: 500;') as search_wrap:
                        with ui.element('div').style(
                                'background: var(--bg); '
                                'border: 1px solid var(--border); '
                                'border-radius: 8px; padding: 4px 6px; '
                                'display: flex; gap: 4px; align-items: center; '
                                'box-shadow: 0 2px 6px rgba(0,0,0,.15);'):
                            search_in = ui.input(
                                placeholder=t('dcim.map.search'),
                                value=state.get('map_query', '')) \
                                .props('dense borderless standout '
                                       'input-style="background: transparent"') \
                                .style('width: 240px;')
                            search_in.on('keydown.enter', _map_search)
                            search_in.on_value_change(_on_query_change)
                            state['search_input'] = search_in
                            ui.button(icon='search', on_click=_map_search) \
                                .props('flat dense round') \
                                .tooltip(t('dcim.tip.search'))
                            # Clear button: resets the search mode (rose pin
                            # + query) — visible only while a search is active.
                            clear_btn = ui.button(icon='close',
                                                  on_click=_clear_search) \
                                .props('flat dense round') \
                                .tooltip(t('dcim.map.search_clear'))
                            state['search_clear_btn'] = clear_btn
                            if not (state.get('search_loc')
                                    or state.get('map_query')):
                                clear_btn.style('display: none;')
                        # autocomplete dropdown under the search box
                        sugg_box = ui.column().classes('sugg-box').style(
                            'position: absolute; top: calc(100% + 4px); '
                            'right: 0; width: 360px; max-width: 80vw; '
                            'max-height: 260px; overflow-y: auto; '
                            'background: var(--bg); '
                            'border: 1px solid var(--border); '
                            'border-radius: 8px; padding: 4px; '
                            'display: none; '
                            'box-shadow: 0 4px 12px rgba(0,0,0,.2);')
                        # Escape / click-outside (JS, see _SUGG_DISMISS_JS)
                        # arrives here and hides through the server, keeping
                        # the style dict in sync so the next show IS pushed.
                        search_wrap.on('suggdismiss',
                                       lambda e=None: _sugg_hide())
                        ui.run_javascript(_SUGG_DISMISS_JS)
                        # v7.65: report the real map viewport size so the
                        # server can skip the flyTo when the selected
                        # site/room is already visible.
                        ui.run_javascript(_MAP_SIZE_JS)
                zoom = float(zoom)
                # The render's view IS the current view: keep it in
                # state (moveend only updates it after interactions).
                state['map_view'] = (tuple(center), zoom)
                state['map_el'] = map_el
                state['halo'] = None  # the old map's layers are gone

                # Tooltips (and the room icons) must be bound AFTER the
                # map's init event: Leaflet.run_method is a no-op
                # (NullResponse) before the map is initialized, so the
                # layer run_methods of the build phase were dropped.
                binds: list = []  # (layer, method, *args) run after init

                # Site zones: a dashed circle enclosing the site's room
                # pins AND its name label, recomputed in SCREEN px at
                # the current zoom (a meter radius vanished when zooming
                # out). Never interactive: a site is a grouping, not a
                # clickable object. Shared with _redraw_map_layers and
                # _map_view (in-place redraws, no tile reload).
                _zone_layers_draw(map_el, rooms_loc, zoom, binds)

                # Clusters + single room markers: ZOOM-DEPENDENT
                # layers, shared with _map_view's in-place redraw (a
                # zoom merges/splits clusters without any data change).
                _cluster_layers_draw(map_el, rooms_loc, zoom, binds)

                # Search result pin (survives map rebuilds)
                if state.get('search_loc'):
                    state['search_marker'] = _search_marker(
                        map_el, state['search_loc'])

                # Selection ring for the selected room, if visible
                sel = state.get('selected_room')
                if sel is not None and sel in state['map_rooms']:
                    state['halo'] = _halo_layer(
                        map_el, state['map_rooms'][sel])  # soft-red ring

                async def _bind_after_init() -> None:
                    await map_el.initialized()
                    for bind in binds:
                        layer, method, *margs = bind
                        layer.run_method(method, *margs)

                asyncio.create_task(_bind_after_init())

                async def _fly_after_init() -> None:
                    # A selection recorded a fly target while the map was
                    # unmounted/rebuilding: once THIS map is initialized,
                    # fly there — animated from the current view.
                    await map_el.initialized()
                    pf = state.pop('pending_fly', None)
                    if pf is not None and state.get('map_el') is map_el:
                        map_el.run_map_method('flyTo', pf[0], pf[1])

                asyncio.create_task(_fly_after_init())

                def _map_view(e) -> None:
                    args = e.args or {}
                    if args.get('center') and args.get('zoom') is not None:
                        state['map_view'] = (tuple(args['center']),
                                             args['zoom'])
                        _redraw_halo()
                        # The zoom may have merged/split clusters:
                        # re-render only when the layout really changed.
                        rooms_loc_now = _fan_stacked_rooms(
                            _located_rooms())
                        sig = _layout_signature(rooms_loc_now,
                                                float(args['zoom']))
                        if sig != state.get('layout_sig'):
                            # Zoom merged/split clusters: redraw ONLY
                            # the zoom-dependent layers ON THE LIVE MAP.
                            # (The signature was once computed from
                            # _located_sites() while the render used
                            # the ROOMS: it never matched and every
                            # zoom rebuilt the whole ui.leaflet —
                            # the tile reload made the map flicker.)
                            m = state.get('map_el')
                            if m is not None and m.is_initialized:
                                # The sig includes the zoom: the px-based
                                # zone circles and label anchors are
                                # recomputed at the new zoom too (in place —
                                # the map element and its tiles stay).
                                _zone_layers_clear()
                                _zone_layers_draw(
                                    m, rooms_loc_now, float(args['zoom']))
                                _cluster_layers_clear()
                                _cluster_layers_draw(
                                    m, rooms_loc_now, float(args['zoom']))
                                _redraw_halo()


                map_el.on('map-moveend', _map_view)

                # While a ZOOM animates (flyTo, wheel zoom), Leaflet scales
                # the map pane per frame and the px-radius circleMarkers
                # (zone circles, selection ring, search pin) explode over
                # the whole map (measured >1M px wide mid-flyTo) until
                # zoomend re-projects them. Hide the overlay pane for the
                # whole zoom animation — pure pans don't scale, so only
                # zoomstart/zoomend toggle it. (The .leaflet-zoom-anim CSS
                # rule covers the CSS-transition zoom path.)
                def _overlay_pane(hidden: bool) -> None:
                    ui.run_javascript(
                        "document.querySelectorAll('.leaflet-overlay-pane')"
                        ".forEach(p => p.style.visibility = "
                        + ("'hidden'" if hidden else "''") + ");")

                map_el.on('map-zoomstart',
                          lambda e: _overlay_pane(True))
                map_el.on('map-zoomend',
                          lambda e: _overlay_pane(False))

                async def _map_click(e) -> None:
                    """Marker/cluster clicks: Leaflet propagates layer
                    clicks to the map, so the nearest VISIBLE marker
                    (or cluster circle) within a few pixels is the
                    intended target; clicking empty ground deselects.

                    Move mode STARTS and ENDS with Ctrl+click: a plain
                    click never drops anything, so the map stays free
                    (pan, select…) while a move is pending."""
                    _sugg_hide()
                    args = e.args or {}
                    latlng = args.get('latlng') or {}
                    zoom = args.get('zoom')
                    try:
                        lat = float(latlng.get('lat'))
                        lon = float(latlng.get('lng'))
                        zoom = float(zoom)
                    except (TypeError, ValueError):
                        return
                    # Ctrl+click: DROPS the pending move, wherever it
                    # lands (start = Ctrl+click on a pin, end = Ctrl
                    # +click on the target spot).
                    if state.get('ctrl'):
                        if state.get('moving'):
                            await _drop_move(lat, lon)
                            return
                        # no move pending: fall through to the pick-up
                        # hit-tests below.
                    elif state.get('moving'):
                        # Plain click with a move pending: IGNORED
                        # (the user is panning/inspecting — only a
                        # Ctrl+click or Esc ends the move).
                        return
                    cx, cy = _mercator_px(lat, lon, zoom)
                    # The rose SEARCH pin is interactive:false, so clicks on
                    # it reach the map: clicking it CLEARS the search (the
                    # only way to remove the result point besides the clear
                    # button / an empty-ground click / a new selection).
                    sloc = state.get('search_loc')
                    if sloc is not None:
                        sx, sy = _mercator_px(sloc[0], sloc[1], zoom)
                        if math.hypot(sx - cx, sy - cy) < _CLICK_PX:
                            _clear_search()
                            return
                    # rooms first: they sit on top of the site pins.
                    # v7.65: the hit area also covers the name LABEL pinned
                    # right of the icon (clicking the label selects/moves
                    # the room exactly like the pin) — as a BOX to the
                    # right of the pin, not a big circle: a circle would
                    # swallow the site label pill sitting above the zone.
                    hit_w = state.get('map_room_hit') or {}
                    best_room, best_d = None, None
                    for rid, loc in (state.get('map_rooms') or {}).items():
                        x, y = _mercator_px(loc[0], loc[1], zoom)
                        dx, dy = cx - x, cy - y
                        d = math.hypot(dx, dy)
                        w = hit_w.get(rid, 0.0)
                        hit = (d < _CLICK_PX
                               or (-8 < dy < 24 and 0 < dx < 20 + w))
                        if hit and (best_d is None or d < best_d):
                            best_room, best_d = rid, d
                    if best_room is not None:
                        room = next((r for r in (cache['rooms'] or [])
                                     if r['id'] == best_room), None)
                        if room is not None:
                            if state.get('ctrl'):
                                _start_move(
                                    ('room_dc'
                                     if room['kind'] == 'datacenter'
                                     else 'room'), room)
                            elif state.get('selected_room') != best_room:
                                _select_room(best_room, fly=False)
                        return
                    # cluster circle → zoom two levels in on it
                    for c in state.get('clusters') or []:
                        x, y = _mercator_px(c['lat'], c['lon'], zoom)
                        if math.hypot(x - cx, y - cy) < _CIRCLE_PX:
                            state['map_el'].run_map_method(
                                'flyTo', (c['lat'], c['lon']),
                                min(zoom + 2, _MAP_MAX_ZOOM))
                            return
                    # v7.65: SITE label pill (a site has no pin — its
                    # label above the zone circle is its map target):
                    # click selects the site, re-click toggles it off
                    # (same as its tree row).
                    best_site, best_sd = None, 42.0
                    for sid, (la, lo) in (state.get('map_site_labels')
                                          or {}).items():
                        x, y = _mercator_px(la, lo, zoom)
                        d = math.hypot(x - cx, y - cy)
                        if d < best_sd:
                            best_site, best_sd = sid, d
                    if best_site is not None:
                        if (state.get('selected') == best_site
                                and state.get('selected_room') is None):
                            _deselect_site()
                        else:
                            # fly=True: when the map is already live this
                            # takes the in-place path (flyTo + zone fill,
                            # no leaflet rebuild)
                            _select_site(best_site, fly=True)
                        return
                    # empty ground → deselect
                    if state.get('selected') is not None:
                        _deselect_site()

                map_el.on('map-click', _map_click)

                if admin:
                    def _map_context_add(e) -> None:
                        latlng = (e.args or {}).get('latlng') or {}
                        try:
                            lat = float(latlng.get('lat'))
                            lon = float(latlng.get('lng'))
                        except (TypeError, ValueError):
                            return
                        sel = next((s for s in (cache['sites'] or [])
                                    if s['id'] == state.get('selected')),
                                   None)
                        if sel is not None:
                            # A site is selected: the right-click adds
                            # a ROOM for it at the clicked spot — the
                            # reverse-geocoded street address fills
                            # the field in the background.
                            _room_dialog(sel, coords=(lat, lon),
                                         reverse=(lat, lon))
                        else:
                            # No selection: nothing to attach a room
                            # to — a site is a pure name (created via
                            # the "+ site" button), not a map point.
                            notify(t('dcim.map.pick_site_first'),
                                   type='info')

                    map_el.on('map-contextmenu', _map_context_add)

    def _map_signature():
        """Identity of the MAP content (sites AND rooms): any change
        here rebuilds the map, anything else never does (the map used
        to snap back to its initial zoom/pan every 30s poll or SSE
        event because the whole table refresh rebuilt it)."""
        return (
            tuple((s['id'], s['name'])
                  for s in (cache['sites'] or [])),
            tuple((r['id'], r['name'], r.get('kind'),
                   r.get('latitude'), r.get('longitude'),
                   r.get('address'))
                  for r in (cache['rooms'] or [])),
            # rooms with >= 1 stock carry the badge on their pin: a
            # stock created/deleted must redraw the markers too
            tuple(sorted({s_['room_id'] for s_ in
                          (_fetch_cached(cache, '/dcim/stocks') or [])})),
        )

    def _patch_cache(key: str, record: dict) -> None:
        """Replace one record in cache[key] IN PLACE. Without this, the
        panel re-render right after a local save read the PRE-SAVE cache
        (old kind/name/address shown), until the next SSE reloaded it —
        the 'old value then new value' flicker in the type combo."""
        items = cache.get(key) or []
        cache[key] = [record if r.get('id') == record.get('id') else r
                      for r in items]

    def _refresh_sites() -> None:
        if _map_signature() != state.get('map_sig'):
            state['map_sig'] = _map_signature()
            _redraw_map_layers()
        sites_table.refresh()
        props_panel.refresh()
        # In PLAN mode the middle pane hosts the 2D room plan: SSE/poll
        # refreshes must reach it too (racks created/moved elsewhere
        # repaint live). The map pane is NOT rebuilt here on purpose
        # (only its layers redrawn) — Leaflet keeps the user's viewport.
        if state.get('middle_mode') == 'plan':
            plan['room_plan'].refresh()
        elif state.get('middle_mode') == 'stock':
            stock_view.refresh()

    @ui.refreshable
    def sites_table() -> None:
        sites = cache['sites'] or []
        rooms = cache['rooms'] or []
        racks = _fetch_cached(cache, '/dcim/racks') or []
        devices = _fetch_cached(cache, '/dcim/devices') or []
        room_site = {r['id']: r['site_id'] for r in rooms}
        rack_room = {r['id']: r['room_id'] for r in racks}
        dev_counts = {}
        for d in devices:
            if d.get('rack_id'):
                dev_counts[d['rack_id']] = dev_counts.get(d['rack_id'], 0) + 1
        racks_by_room = {}
        for k in racks:
            racks_by_room.setdefault(k['room_id'], []).append(k)
        stocks = _fetch_cached(cache, '/dcim/stocks') or []
        stocks_by_room = {}
        for st in stocks:
            stocks_by_room.setdefault(st['room_id'], []).append(st)

        with ui.row().classes('items-center justify-between w-full mb-2') \
                .style('flex:none;'):
            with ui.row().classes('items-center gap-1.5'):
                ui.html(_SITE_LABEL_ICON).style(
                    'display:inline-flex;line-height:0;')
                ui.label(t('dcim.sites.count').format(n=len(sites))
                         + ' · '
                         + t('dcim.rooms.count').format(n=len(rooms))) \
                    .classes('text-sm text-muted')
            if admin:
                ui.button(t('dcim.site.add'), icon='add',
                          on_click=lambda: _site_dialog(None)) \
                    .props('no-caps').classes('button button-primary')

        # -- merged sites/rooms tree table -----------------------------
        # Flat rows emulating a treeview: a SITE row followed by its
        # indented ROOM rows (only when the site is expanded). Room
        # rows live under their site — selecting either stays bound
        # both ways with the map, exactly as before the merge.
        collapsed = state.setdefault('collapsed_sites', set())
        collapsed_rooms = state.setdefault('collapsed_rooms', set())
        site_rows = []
        for s in sites:
            s_rooms = [r for r in rooms if r['site_id'] == s['id']]
            expanded = s['id'] not in collapsed
            site_rows.append({
                'uid': f"site-{s['id']}", 'id': s['id'], 'kind': 'site',
                'name': s['name'], 'icon_html': _SITE_LABEL_ICON,
                'has_children': bool(s_rooms), 'expanded': expanded,
                'chevron': 'before', 'indent': 0 if s_rooms else 22,
                'flag': 'site-sel-flag', 'name_class': 'font-semi text-sm',
                'expand_tip': t('dcim.tree.expand'),
                'collapse_tip': t('dcim.tree.collapse'),
                'kindlabel': '',
                'rooms': len(s_rooms),
                'racks': sum(1 for r in racks
                             if room_site.get(rack_room.get(r['id'])) == s['id']),
                # Selection flag consumed by the name slot (the selected
                # row gets a highlight via CSS :has). SINGLE-BAND rule:
                # only the most specific selected row is flagged — a
                # selected room/rack no longer lights its site's row
                # (that stacked band made the selected line ambiguous).
                'selected': (s['id'] == state.get('selected')
                             and state.get('selected_room') is None),
            })
            if not expanded:
                continue
            for r in s_rooms:
                r_racks = racks_by_room.get(r['id'], [])
                r_stocks = stocks_by_room.get(r['id'], [])
                r_expanded = r['id'] not in collapsed_rooms
                site_rows.append({
                    'uid': f"room-{r['id']}", 'id': r['id'], 'kind': 'room',
                    'name': r['name'],
                    'icon_html': (_DC_LABEL_ICON
                                  if r['kind'] == 'datacenter'
                                  else _ROOM_LABEL_ICON),
                    'indent': 30,
                    'chevron': 'before' if (r_racks or r_stocks) else '',
                    'has_children': bool(r_racks or r_stocks),
                    'expanded': r_expanded,
                    'expand_tip': t('dcim.tree.expand'),
                    'collapse_tip': t('dcim.tree.collapse'),
                    'flag': 'room-sel-flag', 'name_class': 'text-sm',
                    'kindlabel': t('dcim.kind.' + r['kind']),
                    'rooms': '',
                    'racks': len(r_racks),
                    'address': r.get('address') or '—',
                    'selected': (r['id'] == state.get('selected_room')
                                 and state.get('selected_rack') is None
                                 and state.get('selected_stock') is None),
                })
                if not r_expanded:
                    continue
                for k in r_racks:
                    rbg, rbord = _RACK_STATUS_COLORS.get(
                        k['status'], _RACK_STATUS_COLORS['active'])
                    ndev = dev_counts.get(k['id'], 0)
                    tip = (t('dcim.rack.tip.empty') if not ndev
                           else t('dcim.rack.tip.count')).format(
                        n=ndev, name=k['name'],
                        status=t(f"dcim.rack.status.{k['status']}"))
                    site_rows.append({
                        'uid': f"rack-{k['id']}", 'id': k['id'],
                        'kind': 'rack', 'room_id': r['id'],
                        'name': k['name'], 'icon_html': '',
                        'picto': {'bg': rbg, 'border': rbord},
                        'dot': ndev,
                        'indent': 60, 'chevron': '', 'has_children': False,
                        'expanded': False,
                        'flag': 'rack-sel-flag', 'name_class': 'text-sm',
                        'kindlabel': '', 'rooms': '', 'racks': ndev,
                        'address': '', 'tip': tip,
                        'selected': k['id'] == state.get('selected_rack'),
                    })
                for st in r_stocks:
                    nst = st.get('device_count', 0)
                    site_rows.append({
                        'uid': f"stock-{st['id']}", 'id': st['id'],
                        'kind': 'stock', 'room_id': r['id'],
                        'name': st['name'], 'icon_html': _STOCK_LABEL_ICON,
                        'indent': 60, 'chevron': '', 'has_children': False,
                        'expanded': False,
                        'flag': 'stock-sel-flag', 'name_class': 'text-sm',
                        'kindlabel': '', 'rooms': '', 'racks': nst,
                        'address': '',
                        'tip': t('dcim.stock.tip').format(
                            name=st['name'], n=nst),
                        'selected': st['id'] == state.get('selected_stock'),
                    })
        # tree_table: pagination=0 — folding several sites easily
        # exceeds Quasar's default page size and rooms must never end
        # up on a separate page from their site (unified component, see
        # components/tree_table.py).
        # COMPACT tree (the /dcim/racks-like 340 px column): the ROW
        # ICON carries the kind (house vs datacenter cabinet), the
        # ADDRESS lives in the property panel (right column) — a 340 px
        # tree with a full address column is useless ellipsis soup.
        # SELECTION BOX only — the property panel (right column)
        # carries the actions, like the /dcim/racks tree.
        with ui.element('div').classes('w-full sites-tree-scroll') \
                .style('flex:1 1 auto;min-height:0;overflow-y:auto;'):
            table = tree_table(site_rows, [
                {'name': 'name', 'label': t('dcim.col.name'), 'field': 'name',
                 'align': 'left'},
                # 'Baies' header needs 70 px: the old fixed 52 px
                # truncated it to 'B...' and never grew when the tree
                # was widened. A plain % IS honored by table-layout:
                # fixed (calc()/max() are NOT resolved there -> 50/50
                # split); 32% keeps the header readable down to
                # ~220 px of table and scales the column with the card.
                {'name': 'racks', 'label': t('dcim.col.nb'),
                 'field': 'racks', 'align': 'left', 'headerStyle': 'width: 32%'},
            ], handlers={},
                css_classes='w-full dcim-table dcim-sites-tree')
        # Re-apply the tree's scroll position after EVERY rebuild of this
        # refreshable (selection clicks but also SSE/poll refreshes): the
        # container is cleared for a frame and the browser clamps the
        # scrollTop to 0, hiding the selected row at the bottom of a long
        # tree. Recorded by _TREE_SCROLL_JS on scroll events.
        ui.run_javascript(
            'window.__dcimRestoreTreeScroll'
            ' && window.__dcimRestoreTreeScroll()')
        if True:
            def _toggle_site(e) -> None:
                """Chevron click: fold/unfold the site's room rows (a
                plain refresh — the selection never changes)."""
                row = e.args if isinstance(e.args, dict) else {}
                kind = row.get('kind')
                if kind == 'site':
                    collapsed = state.setdefault('collapsed_sites', set())
                elif kind == 'room':
                    collapsed = state.setdefault('collapsed_rooms', set())
                else:
                    return
                if row['id'] in collapsed:
                    collapsed.discard(row['id'])
                else:
                    collapsed.add(row['id'])
                _keep_scroll()
                persist_dcim_state(state)
                sites_table.refresh()

            table.on('toggle', _toggle_site)
            # Row click → select (site or room) + fly the map (the
            # action buttons and the chevron stop propagation, see
            # _TREE_ACTIONS_SLOT / _TREE_NAME_SLOT).
            table.on('rowClick', lambda e: _row_click(e))

        def _row_click(e) -> None:
            args = e.args
            row = None
            if isinstance(args, dict):
                row = args.get('row') if isinstance(args.get('row'), dict) else args
            elif isinstance(args, list) and len(args) >= 2 and isinstance(args[1], dict):
                row = args[1]
            if row and row.get('id') is not None:
                if row.get('kind') == 'room':
                    _select_room(row['id'])
                    return
                if row.get('kind') == 'rack' and row.get('room_id'):
                    # A rack selects its room and the rack itself; the pane
                    # follows the last USER-CHOSEN Carte/Plan mode FOR THE
                    # RACK kind (dcim-mode-rack), independent of the room's.
                    _select_room(row['room_id'], kind='rack')
                    state['selected_rack'] = row['id']
                    persist_dcim_state(state)
                    plan['refresh']()
                    return
                if row.get('kind') == 'stock' and row.get('room_id'):
                    # A stock switches the middle pane to the STOCK view —
                    # and STAYS there on re-click, exactly like a rack
                    # (v8.x coherence: clicking a selected row never
                    # toggles back). Deselecting goes through the site
                    # row (toggle) or the map's empty-ground click.
                    _select_stock(row['id'])
                    return
                # Toggle: clicking the SELECTED row deselects it (the
                # site row highlighted through a ROOM selection is
                # first re-selected cleanly).
                if (state.get('selected') == row['id']
                        and state.get('selected_room') is None):
                    _deselect_site()
                else:
                    _select_site(row['id'])

    @ui.refreshable
    def props_panel() -> None:
        """Right column: the SELECTED site/room and its editable fields —
        the /dcim/racks-like property box (descriptive fields + a
        dirty-gated Save; the spatial stuff belongs to the map).
        In PLAN mode the panel adapts to the selection: a selected RACK
        gets the rack card, else the plan's room card."""
        st_id = state.get('selected_stock')
        if st_id is not None:
            stock = next((s for s in (_fetch_cached(cache, '/dcim/stocks') or [])
                          if s['id'] == st_id), None)
            if stock is not None:
                _stock_props_card(stock)
                return
        if state.get('middle_mode') == 'plan' \
                and state.get('selected_room') is not None:
            room = next((r for r in (cache['rooms'] or [])
                         if r['id'] == state['selected_room']), None)
            if room is not None:
                rk_id = state.get('selected_rack')
                if rk_id is not None:
                    racks = _fetch('/dcim/racks',
                                   params={'room_id': room['id']}) or []
                    rack = next((r for r in racks if r['id'] == rk_id),
                                None)
                    if rack is not None:
                        plan['rack_card'](rack)
                        return
                plan['room_card'](room)
                return
        rid = state.get('selected_room')
        room = next((r for r in (cache['rooms'] or [])
                     if r['id'] == rid), None) if rid is not None \
            else None
        if room is not None:
            _room_props_card(room)
            return
        sid = state.get('selected')
        site = next((x for x in (cache['sites'] or [])
                     if x['id'] == sid), None) if sid is not None \
            else None
        if site is not None:
            _site_props_card(site)
            return
        with ui.column().classes('w-full items-center py-10 gap-2'):
            ui.icon('touch_app', size='1.6rem').classes('text-muted')
            ui.label(t('dcim.props.none_site')) \
                .classes('text-sm text-muted').style('text-align:center;')

    async def _add_room(site: dict) -> None:
        _room_dialog(site)

    def _room_picto_button(on_click) -> None:
        # The add-room button carries the ROOM PICTO (inline SVG like
        # the former tree action — the promise "add-room button shows
        # the room picto" moved to the panel with it). The picto goes
        # BEFORE the label, like every other button's icon (children of
        # an empty-label button render in order).
        btn = ui.button(on_click=on_click) \
            .props('no-caps outline').classes(
                'button button-ghost w-full justify-start')
        with btn:
            ui.html(_ROOM_BUTTON_ICON + '<span>'
                    + t('dcim.room.add').replace('<', '&lt;')
                    + '</span>') \
                .style('display:inline-flex;align-items:center;'
                       'gap:4px;line-height:1;')

    def _site_props_card(site: dict) -> None:
        rooms_here = [r for r in (cache['rooms'] or [])
                      if r['site_id'] == site['id']]
        ui.label(site['name']).classes('card-title')
        with ui.row().classes('w-full items-center gap-1'):
            _badge(t('dcim.rooms.count').format(n=len(rooms_here)),
                   'badge-info')

        ui.label(t('dcim.col.name')).classes('field-label')
        name = ui.input(value=site['name']) \
            .props('outlined dense').classes('w-full')

        _init = {'name': site['name']}

        def _sync() -> None:
            dirty = name.value != _init['name']
            (save_btn.enable if dirty else save_btn.disable)()

        def _save() -> None:
            payload = {'name': name.value.strip()}
            updated = _write('put', f"/dcim/sites/{site['id']}",
                             json=payload)
            if updated:
                push_edit('put', f"/dcim/sites/{site['id']}",
                          {'name': _init['name']})
                _patch_cache('sites', updated)
                notify(t('dcim.saved'), type='positive')
                _refresh_sites()

        if admin:
            async def _delete_this_site() -> None:
                await _delete_site_flow(site)

            # A ~320 px panel cannot fit three buttons on one row: the
            # site actions stack as FULL-WIDTH buttons (regular,
            # aligned) — the add-room keeps its picto on the LEFT.
            with ui.column().classes('w-full gap-2'):
                _room_picto_button(lambda: _add_room(site))
                ui.button(t('dcim.delete'), icon='delete',
                          on_click=_delete_this_site) \
                    .props('no-caps outline color=negative') \
                    .classes('button button-ghost w-full')
        save_btn = ui.button(t('common.save'), icon='save',
                             on_click=_save) \
            .props('no-caps').classes(
                'button button-primary w-full' if admin
                else 'button button-primary')
        save_btn.disable()
        if not admin:
            name.disable()
            save_btn.set_visibility(False)
        name.on_value_change(lambda _e: _sync())
        # NOTE: no 'address' here — since v8.24 a site is a pure logical
        # group; the address lives on the ROOM (see _room_props_card).

    def _room_props_card(room: dict) -> None:
        site = next((x for x in (cache['sites'] or [])
                     if x['id'] == room['site_id']), None)
        racks_here = [k for k in (_fetch('/dcim/racks',
                                        params={'room_id': room['id']})
                                  or [])]
        is_dc = room['kind'] == 'datacenter'
        ui.label(room['name']).classes('card-title')
        with ui.row().classes('w-full items-center gap-1'):
            # The kind is FIRST-CLASS: an amber "Salle" house or a blue
            # "Datacenter" cabinet — the same shape/color pair as the
            # tree icon and the map pin.
            ui.html(_DC_LABEL_ICON if is_dc else _ROOM_LABEL_ICON) \
                .style('display:inline-flex;line-height:0;')
            _badge(t('dcim.kind.' + room['kind']),
                   'badge-info' if is_dc else 'badge-warning')
        with ui.element('div').style(
                'background:var(--faint);border-radius:6px;'
                'padding:8px 10px;margin:10px 0;'
                'display:flex;flex-direction:column;gap:4px;') \
                .classes('w-full'):
            for label, value in (
                    (t('dcim.col.room'), site['name'] if site else '—'),
                    (t('dcim.col.kind'), t('dcim.kind.' + room['kind'])),
                    (t('dcim.col.racks'), str(len(racks_here)))):
                with ui.row().classes('w-full justify-between items-center'):
                    ui.label(label).classes('text-xs text-muted')
                    ui.label(str(value)).classes('text-xs') \
                        .style('font-weight:500;text-align:right;'
                               'overflow:hidden;text-overflow:ellipsis;'
                               'white-space:nowrap;max-width:60%;')

        # Named stocks attached to this room (admin can add/delete);
        # devices placed in them can only be racked by rooms of the
        # SAME site (backend-enforced).
        _stocks_section(cache, room, admin, on_change=props_panel.refresh)

        ui.label(t('dcim.col.name')).classes('field-label')
        name = ui.input(value=room['name']) \
            .props('outlined dense').classes('w-full')
        ui.label(t('dcim.col.kind')).classes('field-label')
        kind = ui.select(
            {'room': t('dcim.kind.room'),
             'datacenter': t('dcim.kind.datacenter')},
            value=room['kind']) \
            .props('outlined dense').classes('w-full')
        ui.label(t('dcim.col.address')).classes('field-label')
        # AUTOGROW + .address-area: same recipe as the room dialog —
        # the box grows WITH its content, minimum 3 lines (the CSS
        # rule; Quasar's autogrow ignores the `rows` prop).
        address = ui.textarea(value=room.get('address') or '') \
            .props('outlined dense autogrow') \
            .classes('w-full address-area')
        # pastel-orange + tooltip when the address geocodes far from the
        # room's pin (async, cached geocode)
        asyncio.create_task(mark_address_mismatch(address, room))

        _init = {'name': room['name'], 'kind': room['kind'],
                 'address': room.get('address') or ''}

        def _sync() -> None:
            dirty = (name.value != _init['name']
                     or kind.value != _init['kind']
                     or (address.value or '') != _init['address'])
            (save_btn.enable if dirty else save_btn.disable)()

        def _save() -> None:
            updated = _write('put', f"/dcim/rooms/{room['id']}",
                             json={'name': name.value.strip(),
                                   'kind': kind.value,
                                   'address': (address.value or '').strip()
                                   or None})
            if updated:
                push_edit('put', f"/dcim/rooms/{room['id']}", {
                    'name': _init['name'], 'kind': _init['kind'],
                    'address': _init['address']})
                # the re-render below must show the NEW kind at once,
                # not the pre-save cache until the next SSE
                _patch_cache('rooms', updated)
                notify(t('dcim.saved'), type='positive')
                _refresh_sites()
                # an edited address re-pins the room (the backend
                # geocodes it): fly the map to the new spot in map mode
                m = state.get('map_el')
                if (state.get('middle_mode') == 'map' and m is not None
                        and m.is_initialized
                        and updated.get('latitude') is not None):
                    mv = state.get('map_view')
                    z = float(mv[1]) if mv and mv[1] else 15.0
                    m.run_map_method(
                        'flyTo', (updated['latitude'], updated['longitude']),
                        z)

        with ui.element('div').classes(
                'card-footer justify-between' if admin
                else 'card-footer justify-end') \
                .style('flex-wrap:nowrap;' if admin else ''):
            if admin:
                async def _delete_this_room() -> None:
                    await _delete_room_flow(room)

                ui.button(t('dcim.delete'), icon='delete',
                          on_click=_delete_this_room) \
                    .props('no-caps outline color=negative') \
                    .classes('button button-ghost')
            save_btn = ui.button(t('common.save'), icon='save',
                                 on_click=_save) \
                .props('no-caps').classes('button button-primary')
        save_btn.disable()
        if not admin:
            name.disable()
            kind.disable()
            address.disable()
            save_btn.set_visibility(False)
        name.on_value_change(lambda _e: _sync())
        kind.on_value_change(lambda _e: _sync())
        address.on_value_change(lambda _e: _sync())

    def _stock_props_card(stock: dict) -> None:
        """Selected-stock properties (treeview stock row): summary
        (room/site/device count) + admin rename + delete (the stock's
        devices become loose spares)."""
        room = next((r for r in (cache['rooms'] or [])
                     if r['id'] == stock['room_id']), None)
        site = next((s for s in (cache['sites'] or [])
                     if room and s['id'] == room['site_id']), None)
        ui.label(stock['name']).classes('card-title')
        with ui.row().classes('w-full items-center gap-1'):
            ui.html(_STOCK_LABEL_ICON) \
                .style('display:inline-flex;line-height:0;')
            _badge(t('dcim.col.stock'), 'badge-success')
        with ui.element('div').style(
                'background:var(--faint);border-radius:6px;'
                'padding:8px 10px;margin:10px 0;'
                'display:flex;flex-direction:column;gap:4px;') \
                .classes('w-full'):
            for label, value in (
                    (t('dcim.col.room'), room['name'] if room else '—'),
                    (t('dcim.col.site'), site['name'] if site else '—'),
                    (t('dcim.rack.devices'),
                     str(stock.get('device_count', 0)))):
                with ui.row().classes('w-full justify-between items-center'):
                    ui.label(label).classes('text-xs text-muted')
                    ui.label(str(value)).classes('text-xs') \
                        .style('font-weight:500;text-align:right;'
                               'overflow:hidden;text-overflow:ellipsis;'
                               'white-space:nowrap;max-width:60%;')

        ui.label(t('dcim.stock.name')).classes('field-label')
        name = ui.input(value=stock['name']) \
            .props('outlined dense').classes('w-full')

        _init = {'name': stock['name']}

        def _sync() -> None:
            (save_btn.enable if name.value != _init['name']
             else save_btn.disable)()

        def _save() -> None:
            updated = _write('patch', f"/dcim/stocks/{stock['id']}",
                             json={'name': (name.value or '').strip()})
            if updated:
                push_edit('patch', f"/dcim/stocks/{stock['id']}",
                          {'name': _init['name']})
                _init['name'] = updated['name']
                notify(t('dcim.saved'), type='positive')
                sites_table.refresh()
                props_panel.refresh()
                middle_toggle.refresh()
                middle_pane.refresh()

        async def _do_delete() -> None:
            with _dialog_scope():
                ok = await confirm_dialog(
                    t('dcim.stock.delete_confirm').format(name=stock['name']),
                    title=t('dcim.delete'), danger=True)
            if not ok:
                return
            if _call('delete', f"/dcim/stocks/{stock['id']}"):
                push_restore('stock', stock['id'])  # soft delete: undo = restore
                notify(t('dcim.stock.deleted'), type='positive')
                state['selected_stock'] = None
                _select_room(stock['room_id'])

        with ui.element('div').classes(
                'card-footer justify-between' if admin
                else 'card-footer justify-end'):
            if admin:
                ui.button(t('dcim.delete'), icon='delete',
                          on_click=_do_delete) \
                    .props('no-caps outline color=negative') \
                    .classes('button button-ghost')
            save_btn = ui.button(t('common.save'), icon='save',
                                 on_click=_save) \
                .props('no-caps').classes('button button-primary')
            save_btn.disable()
            if not admin:
                name.disable()
                save_btn.set_visibility(False)
        name.on_value_change(lambda _e: _sync())

    # The REFRESH method, not the function: calling the refreshable
    # here re-RENDERED a whole new table block on every poll/SSE
    # event (the sites list appended itself endlessly). The map has
    # its own guarded refresh (see _refresh_sites): an unchanged
    # sites list never rebuilds it, so the zoom/pan survives.
    refreshers['sites'] = _refresh_sites
    state['map_sig'] = _map_signature()

    # -- shared 2D room-plan machinery (former /dcim/racks page) ---------
    # In 'plan' mode the middle pane renders plan['room_plan']; the plan
    # refreshes itself and calls _refresh_plan_side for tree + panel.
    def _refresh_plan_side() -> None:
        sites_table.refresh()
        props_panel.refresh()
        middle_toggle.refresh()
        middle_pane.refresh()

    plan = dcim_plan.build_plan(
        _add_rack_dialog, _delete_guarded_flow, _delete_room_flow,
        _rack_visual, _site_label, admin, cache, refreshers, state,
        refresh_others=_refresh_plan_side)

    @ui.refreshable
    def stock_view() -> None:
        """Middle pane in STOCK mode (a stock row selected in the tree):
        the stock's devices, then the LOOSE spares (not racked, not in
        any stock) that an admin can place into this stock with one
        click (PATCH stock_id) — and take back out (PATCH stock_id null,
        backend-supported). Read-only for non-admins."""
        st_id = state.get('selected_stock')
        stock = next((s for s in (_fetch_cached(cache, '/dcim/stocks') or [])
                      if s['id'] == st_id), None)
        if stock is None:
            with ui.column().classes('w-full items-center py-10 gap-2'):
                ui.icon('inventory_2', size='1.6rem').classes('text-muted')
                ui.label(t('dcim.stock.none_selected')) \
                    .classes('text-sm text-muted')
            return
        room = next((r for r in (cache['rooms'] or [])
                     if r['id'] == stock['room_id']), None)
        devices = _fetch_cached(cache, '/dcim/devices') or []
        models = {m['id']: m for m in
                  (_fetch_cached(cache, '/dcim/device-models') or [])}
        in_stock = [d for d in devices if d.get('stock_id') == stock['id']]
        loose = [d for d in devices
                 if not d.get('rack_id') and not d.get('stock_id')]

        def _add_to_stock(d: dict) -> None:
            if _call('patch', f"/dcim/devices/{d['id']}",
                     json={'stock_id': stock['id']}):
                push_edit('patch', f"/dcim/devices/{d['id']}",
                          {'stock_id': d.get('stock_id')})
                notify(t('dcim.saved'), type='positive')
                stock_view.refresh()

        def _remove_from_stock(d: dict) -> None:
            # explicit stock_id=None: back to a loose spare
            if _call('patch', f"/dcim/devices/{d['id']}",
                     json={'stock_id': None}):
                push_edit('patch', f"/dcim/devices/{d['id']}",
                          {'stock_id': stock['id']})
                notify(t('dcim.saved'), type='positive')
                stock_view.refresh()

        with ui.column().classes('w-full gap-2 stock-scroll stock-cards') \
                .style('flex:1 1 auto;min-height:0;overflow-y:auto;'):
            # Shared tree-table machinery for the cards below (v7.65):
            # EVERY card shows its equipment CONTENT as a table — flat
            # rows grouped by device category (foldable), exactly like the
            # loose-spares tree.
            collapsed_cats = state.setdefault('collapsed_stock_cats', set())
            _COLS = [
                {'name': 'name', 'label': t('dcim.col.name'), 'field': 'name',
                 'align': 'left'},
                {'name': 'info', 'label': t('dcim.col.model'), 'field': 'info',
                 'align': 'left', 'headerStyle': 'width: 45%'},
                {'name': 'actions', 'label': '', 'field': 'actions',
                 'align': 'right'},
            ]

            def _evt_row(e) -> dict:
                args = e.args
                if isinstance(args, dict):
                    return (args.get('row')
                            if isinstance(args.get('row'), dict) else args)
                if (isinstance(args, list) and len(args) >= 2
                        and isinstance(args[1], dict)):
                    return args[1]
                return {}

            def _toggle_cat(e) -> None:
                # a CATEGORY row click folds/unfolds it (rowClick too)
                row = _evt_row(e)
                if row.get('kind') != 'cat':
                    return
                cat = row.get('cat')
                if cat in collapsed_cats:
                    collapsed_cats.discard(cat)
                else:
                    collapsed_cats.add(cat)
                stock_view.refresh()

            def _dev_info(d: dict) -> str:
                m = models.get(d.get('device_model_id'), {})
                info = (f"{m.get('brand', '')} "
                        f"{m.get('model_name', '')}").strip()
                if m.get('height_u'):
                    info = f"{info} · {m['height_u']}U".strip(' ·')
                return info

            def _cat_rows(devs: list, action: str | None) -> list:
                """Flat tree rows for a device list: one foldable category
                row per category, its devices indented beneath."""
                by_cat: dict = {}
                for d in devs:
                    by_cat.setdefault(d.get('category') or 'other',
                                      []).append(d)
                order = [c for c in _CATEGORIES if c in by_cat] \
                    + sorted(c for c in by_cat if c not in _CATEGORIES)
                rows = []
                for cat in order:
                    items = sorted(by_cat[cat], key=lambda d: (
                        d.get('hostname') or d.get('serial') or ''))
                    cat_key, cat_icon = _CATEGORIES.get(
                        cat, ('dcim.cat.other', 'widgets'))
                    expanded = cat not in collapsed_cats
                    rows.append({
                        'uid': f'cat-{cat}', 'kind': 'cat', 'cat': cat,
                        'name': t(cat_key),
                        'icon_html': ('<i class="material-icons" '
                                      'style="font-size:1rem">' + cat_icon
                                      + '</i>'),
                        'has_children': True, 'expanded': expanded,
                        'chevron': 'before', 'indent': 0,
                        'name_class': 'font-semi text-sm',
                        'info': str(len(items)),
                        'actions': [],
                    })
                    if not expanded:
                        continue
                    for d in items:
                        act = []
                        if admin and action == 'addstock':
                            act = [{'event': 'addstock', 'icon': 'add',
                                    'color': 'positive',
                                    'tip': t('dcim.stock.add_to')}]
                        elif admin and action == 'remstock':
                            act = [{'event': 'remstock', 'icon': 'remove',
                                    'color': 'negative',
                                    'tip': t('dcim.stock.remove')}]
                        rows.append({
                            'uid': f"dev-{d['id']}", 'kind': 'dev',
                            'dev_id': d['id'],
                            'name': (d.get('hostname') or d.get('serial')
                                     or f"#{d['id']}"),
                            'indent': 22,
                            'info': _dev_info(d),
                            'actions': act,
                            # v7.65: device rows are DRAGGABLE (admin) onto
                            # the stock cards / sections (drop targets)
                            'draggable': bool(admin),
                            'row_class': 'dcim-drag-dev' if admin else '',
                        })
                return rows

            def _on_addstock(e) -> None:
                # the "+" button: move the device INTO the selected stock
                # (works from the loose card AND from an other-stock row)
                row = _evt_row(e)
                d = next((x for x in devices
                          if x['id'] == row.get('dev_id')), None)
                if d is not None:
                    _add_to_stock(d)

            def _on_remstock(e) -> None:
                row = _evt_row(e)
                d = next((x for x in in_stock
                          if x['id'] == row.get('dev_id')), None)
                if d is not None:
                    _remove_from_stock(d)

            def _on_devdrag(e) -> None:
                state['drag_dev'] = _evt_row(e).get('dev_id')

            def _drop_dev(sid) -> None:
                """DnD drop of a device row on a stock card/table
                (data-stock=<id> or "loose"): PATCH stock_id (None = loose
                spare). The backend re-checks the same-site rule (409 ->
                error toast, view unchanged). Dropping back on the ORIGIN
                (same stock_id) is a NO-OP: no PATCH, no success toast."""
                did = state.pop('drag_dev', None)
                if did is None:
                    return
                d = next((x for x in devices if x['id'] == did), None)
                if d is None:
                    return
                new_sid = None if sid == 'loose' else int(sid)
                if d.get('stock_id') == new_sid:
                    return  # dropped where it already was: nothing to move
                if _call('patch', f"/dcim/devices/{did}",
                         json={'stock_id': new_sid}):
                    push_edit('patch', f"/dcim/devices/{did}",
                              {'stock_id': d.get('stock_id')})
                    notify(t('dcim.drag.moved'), type='positive')
                    stock_view.refresh()

            def _drop_target(el, sid) -> None:
                """Make a card/section a drop target for dragged device
                rows (admin only)."""
                if admin:
                    el.classes('stock-drop-target') \
                        .props(f'data-stock="{sid}"')
                    el.on('dragover.prevent', lambda: None)
                    el.on('drop', lambda _s=sid: _drop_dev(_s))

            def _dev_tree(devs: list, action: str | None, css: str) -> None:
                tbl = tree_table(_cat_rows(devs, action), _COLS,
                                 handlers={'toggle': _toggle_cat,
                                           'rowClick': _toggle_cat,
                                           'addstock': _on_addstock,
                                           'remstock': _on_remstock,
                                           'rowdragstart': _on_devdrag},
                                 css_classes=f'w-full dcim-table {css}')
                tbl.add_slot('body-cell-actions', _TREE_ACTIONS_SLOT)

            # THREE CARDS, ALWAYS rendered (even when empty). Each card
            # carries its TITLE INSIDE (v7.65) — the green one shows the
            # stock name + count badge + room + site, exactly like the
            # other two cards show their section title. Card tints = the
            # treeview row-selection colors: own stock = stock-row green,
            # other stocks of the site = site-row blue, loose spares =
            # amber. The inline !important is needed: .card sets
            # background with !important.
            with ui.element('div').classes('card p-3 w-full stock-card-in') \
                    .style(f'background:{STOCK_SEL_TINT} !important;') as in_card:
                with ui.row().classes('items-center gap-2'):
                    ui.html(_STOCK_LABEL_ICON) \
                        .style('display:inline-flex;line-height:0;')
                    ui.label(stock['name']).classes('card-title')
                    _badge(t('dcim.stock.count').format(
                        n=stock.get('device_count', len(in_stock))),
                        'badge-success')
                    if room:
                        ui.label(f"{room['name']} · "
                                 f"{_site_label(room['site_id'])}") \
                            .classes('text-xs text-muted')
                if not in_stock:
                    ui.label(t('dcim.stock.view.empty')) \
                        .classes('text-xs text-muted')
                else:
                    # the stock's CONTENT as a category-grouped table
                    _dev_tree(in_stock, 'remstock', 'dcim-stock-in')
            # DnD: dropping a device row on this card moves it INTO this stock
            _drop_target(in_card, stock['id'])
            # The OTHER stocks of the same SITE (v7.65), tinted like a
            # selected SITE row: one TABLE SECTION per stock — a clickable
            # stock row (selects it) with its devices indented beneath.
            all_stocks = _fetch_cached(cache, '/dcim/stocks') or []
            room_site = {r['id']: r.get('site_id')
                         for r in (cache['rooms'] or [])}
            site_id = room.get('site_id') if room else None
            other_stocks = sorted(
                (s for s in all_stocks
                 if s['id'] != stock['id'] and site_id is not None
                 and room_site.get(s.get('room_id')) == site_id),
                key=lambda s: (s.get('name') or ''))
            with ui.element('div').classes(
                    'card p-3 w-full stock-card-others') \
                    .style(f'background:{SITE_SEL_TINT} !important;'):
                ui.label(t('dcim.stock.view.others')).classes('card-title')
                if not other_stocks:
                    ui.label(t('dcim.stock.view.others_empty')) \
                        .classes('text-xs text-muted')
                else:
                    # ONE TABLE PER STOCK (v7.65): each stock gets its own
                    # wrapped section — a DnD drop target (data-stock=<id>)
                    # around a small tree table: a clickable stock row
                    # (selects it) + its device rows ("+" = into the selected
                    # stock, draggable themselves).
                    for s in other_stocks:
                        sroom = next((r for r in (cache['rooms'] or [])
                                      if r['id'] == s.get('room_id')), None)
                        sdevs = [d for d in devices
                                 if d.get('stock_id') == s['id']]
                        n = s.get('device_count', len(sdevs))
                        cnt = t('dcim.stock.count').format(n=n)
                        info = f"{sroom['name']} · {cnt}" if sroom else cnt
                        with ui.element('div').classes(
                                'w-full stock-other-wrap') \
                                .style('margin-bottom:8px;') as swrap:
                            orows = [{
                                'uid': f"stock-{s['id']}", 'kind': 'stock',
                                'stock_id': s['id'],
                                'name': s.get('name') or f"#{s['id']}",
                                'icon_html': ('<i class="material-icons" '
                                              'style="font-size:1rem;'
                                              'color:#16a34a">'
                                              'inventory_2</i>'),
                                'has_children': False, 'chevron': '',
                                'indent': 0, 'name_class': 'font-semi text-sm',
                                'info': info, 'actions': [],
                                'row_class': 'cursor-pointer',
                            }]
                            for d in sorted(sdevs, key=lambda d: (
                                    d.get('hostname') or d.get('serial')
                                    or '')):
                                act = ([{'event': 'addstock', 'icon': 'add',
                                         'color': 'positive',
                                         'tip': t('dcim.stock.add_to')}]
                                       if admin else [])
                                orows.append({
                                    'uid': f"dev-{d['id']}", 'kind': 'sdev',
                                    'dev_id': d['id'],
                                    'name': (d.get('hostname')
                                             or d.get('serial')
                                             or f"#{d['id']}"),
                                    'indent': 22,
                                    'info': _dev_info(d),
                                    'actions': act,
                                    'draggable': bool(admin),
                                    'row_class': ('dcim-drag-dev'
                                                  if admin else ''),
                                })

                            def _others_click(e, _sid=s['id']) -> None:
                                row = _evt_row(e)
                                if row.get('kind') == 'stock':
                                    _select_stock(_sid)

                            otbl = tree_table(
                                orows, _COLS,
                                handlers={'rowClick': _others_click,
                                          'rowdragstart': _on_devdrag,
                                          'addstock': _on_addstock},
                                css_classes='w-full dcim-table '
                                            'dcim-stock-others')
                            otbl.add_slot('body-cell-actions',
                                          _TREE_ACTIONS_SLOT)
                            # DnD: the TABLE ITSELF is the drop target (one
                            # green outline PER TABLE, so the user aims at
                            # the right stock) — dropping a device row here
                            # moves it INTO this other stock
                            _drop_target(otbl, s['id'])
            # v7.65: the loose-spares card gets the SAME pastel amber as
            # the loose zone of the rack-assignment dialog (LOOSE_ZONE_TINT
            # in dcim_assets) — one zone, one color everywhere. The inline
            # !important is needed: .card sets background with !important.
            with ui.element('div').classes('card p-3 w-full stock-card-loose') \
                    .style(f'background:{LOOSE_ZONE_TINT} !important;') as loose_card:
                ui.label(t('dcim.stock.view.loose')).classes('card-title')
                if not loose:
                    ui.label(t('dcim.stock.view.loose_empty')) \
                        .classes('text-xs text-muted')
                else:
                    # the loose spares as a category-grouped table, same
                    # shape as the stock's own card
                    _dev_tree(loose, 'addstock', 'dcim-stock-loose')
            # DnD: dropping a device row here makes it a LOOSE spare
            _drop_target(loose_card, 'loose')
        # Re-apply this pane's scroll position after every rebuild
        # (fold/unfold, SSE refresh) — see _TREE_SCROLL_JS.
        ui.run_javascript(
            'window.__dcimRestoreTreeScroll'
            ' && window.__dcimRestoreTreeScroll()')

    refreshers['stock'] = stock_view.refresh

    # Restore the persisted view state (selection + mode + tree folds)
    # so navigating away from /dcim/sites and back — or a reload — lands
    # exactly where the user left. Stale ids are dropped by the helper.
    _restored = restore_dcim_state(state, cache)
    if state.get('middle_mode') == 'map' and (_restored.get('room')
                                              or _restored.get('site')):
        # The freshly built map flies to the restored selection once its
        # Leaflet element is initialized (consumed by _fly_after_init).
        if _restored.get('room') is not None:
            _r = next((r for r in (cache['rooms'] or [])
                       if r['id'] == _restored['room']), None)
            _loc = _room_coords(_r) if _r else None
            if _loc is not None:
                state['pending_fly'] = (tuple(_loc), _solo_zoom(_loc, base=15))
        else:
            _view = _zone_view(_restored['site'])
            if _view is not None:
                state['pending_fly'] = (tuple(_view[0]), _view[1])

    # /dcim/racks-like LAYOUT, FULL HEIGHT: [tree | map | property panel].
    # The row carries the SHARED machinery classes (plan-fullrow +
    # racks-tree-box + props-panel): _PLAN_JS's __planSizeRow fills the
    # viewport (and stacks the three areas on narrow screens), the
    # splitters resize the columns and PERSIST the widths across both
    # pages. The map fills its column — no drag handle anymore.
    def _vsplit(side: str) -> None:
        ui.element('div').classes(f'plan-vsplit plan-vsplit-{side}') \
            .style('flex:0 0 6px;width:6px;cursor:col-resize;'
                   'align-self:stretch;background:var(--faint);'
                   'border-radius:3px;')

    # PER-PAGE widths (sites vs racks): dragging a splitter here must
    # not change /dcim/racks' columns (keys suffixed with the page).
    tree_w = app.storage.user.get('dcim-tree-width-sites',
                                  app.storage.user.get('dcim-tree-width',
                                                       340))
    panel_w = app.storage.user.get('dcim-panel-width-sites',
                                   app.storage.user.get('dcim-panel-width',
                                                        320))
    # Collapsed (mini) state, persisted per side+page: the column renders
    # as a thin strip with a restore icon instead of its content.
    COL_MIN = 48
    tree_coll = bool(app.storage.user.get('dcim-collapsed-left-sites', False))
    panel_coll = bool(app.storage.user.get('dcim-collapsed-right-sites',
                                           False))
    tree_eff = COL_MIN if tree_coll else tree_w
    panel_eff = COL_MIN if panel_coll else panel_w
    with ui.row().classes(
            'w-full no-wrap plan-fullrow sites-fullrow sites-page') \
            .style('align-items:stretch;gap:12px;'):
        with ui.element('div').classes(
                'card p-3 racks-tree-box sites-tree-box'
                + (' plan-collapsed' if tree_coll else '')) \
                .style(f'flex:0 0 {tree_eff}px;width:{tree_eff}px;'
                       'display:flex;flex-direction:column;'
                       'overflow:hidden;'):
            with ui.element('div').classes('col-restore-hint'):
                ui.icon('keyboard_arrow_right', size='1.1rem') \
                    .tooltip(t('dcim.col.restore'))
            sites_table()
            # The refreshable container fills the card so the tree table
            # can take the FULL remaining height even with few rows.
            for _t in sites_table.targets:
                _t.container.style(
                    'flex:1 1 auto;min-height:0;width:100%;'
                    'display:flex;flex-direction:column;')
        _vsplit('left')
        with ui.element('div').classes('plan-space').style(
                'flex:1 1 auto;min-width:0;display:flex;'
                'flex-direction:column;'):
            def _set_middle_mode(m) -> None:
                state['middle_mode'] = m
                # Persist the USER's explicit Carte/Plan/Stock choice PER
                # SELECTION KIND (room / rack / stock): each type remembers
                # its OWN mode independently (dcim-mode-<kind>), restored
                # by the matching treeview click (see _select_room /
                # _select_stock). The legacy global key is mirrored too.
                # The whole view state is ALSO mirrored (dcim-view).
                if m in ('map', 'plan', 'stock'):
                    from core.database import set_ui_pref
                    kind = ('stock' if state.get('selected_stock') is not None
                            else 'rack' if state.get('selected_rack') is not None
                            else 'room')
                    valid = ('map', 'stock') if kind == 'stock' else ('map', 'plan')
                    if m in valid:
                        set_ui_pref(f'dcim-mode-{kind}', m)
                        set_ui_pref('dcim-middle-mode', m)
                persist_dcim_state(state)
                middle_toggle.refresh()
                middle_pane.refresh()

            @ui.refreshable
            def middle_toggle() -> None:
                """The Carte/Plan/Stock segmented switch, right-aligned
                ABOVE the pane. Its OWN refreshable (v7.65): it must be
                able to appear/disappear/change value when the SELECTION
                changes (a room gains a plan, a site loses it) WITHOUT
                refreshing middle_pane — a middle_pane.refresh() re-creates
                ui.leaflet and the tiles flash grey while reloading."""
                mode = state.get('middle_mode', 'map')
                stock_sel = state.get('selected_stock') is not None
                # The row is ALWAYS rendered (fixed min-height) — toggle
                # only when a ROOM is selected: a site has no 2D plan, so
                # 'plan' mode would be meaningless for it. A constant row
                # height keeps the map container size STABLE when the
                # toggle appears/disappears, so Leaflet never re-pans the
                # view on a mere selection change (v7.65).
                with ui.row().classes(
                        'items-center justify-end gap-2 w-full mb-1') \
                        .style('min-height: 30px'):
                    if state.get('selected_room') is not None:
                        modes = {'map': t('dcim.middle.map')}
                        if stock_sel:
                            modes['stock'] = t('dcim.middle.stock')
                        else:
                            modes['plan'] = t('dcim.middle.plan')
                        ui.toggle(modes,
                                  value=mode if mode in modes else 'map') \
                            .props('dense no-caps unelevated size=sm') \
                            .on_value_change(
                                lambda e: _set_middle_mode(e.value))

            @ui.refreshable
            def middle_pane() -> None:
                """Middle pane: CARTE (Leaflet) or PLAN (2D room plan of
                the selected room). Auto: a room selection switches to
                'plan', a site/deselect switches back to 'map'; the
                segmented toggle (middle_toggle, its own refreshable)
                overrides manually."""
                mode = state.get('middle_mode', 'map')
                # A STOCK has no 2D plan: when one is selected the toggle
                # offers only Carte/Stock and 'plan' falls back to 'stock'.
                # Conversely 'stock' without a selected stock (e.g. a
                # persisted mode restored for a plain room) falls back to
                # 'plan' — the stock view needs a stock context.
                stock_sel = state.get('selected_stock') is not None
                if stock_sel and mode == 'plan':
                    mode = 'stock'
                if mode == 'stock' and not stock_sel:
                    mode = 'plan' if state.get('selected_room') else 'map'
                if mode == 'plan':
                    plan['room_plan']()  # renders a .room-plan-host flex
                    # column filling the middle pane (see plan.py)
                elif mode == 'stock':
                    stock_view()
                else:
                    sites_map()
            middle_toggle()
            middle_pane()
        _vsplit('right')
        with ui.element('div').classes(
                'card p-3 props-panel sites-props-box'
                + (' plan-collapsed' if panel_coll else '')) \
                .style(f'flex:0 0 {panel_eff}px;width:{panel_eff}px;'
                       'overflow-y:auto;'):
            with ui.element('div').classes('col-restore-hint'):
                ui.icon('keyboard_arrow_left', size='1.1rem') \
                    .tooltip(t('dcim.col.restore'))
            props_panel()
    # The splitters' drag listeners are DOCUMENT-delegated and guarded
    # once per browser (_PLAN_JS): installing the plan JS on this page
    # too makes the sites splitters work even in a session that never
    # visited /dcim/racks (the plan-specific listeners find no plan
    # elements and no-op).
    ui.run_javascript(_PLAN_JS)
    # Stock-view DnD highlight (device rows -> stock cards/sections).
    ui.run_javascript(_STOCK_DND_JS)
    ui.add_css(_STOCK_DND_CSS)
    # Tree-table scroll recorder/restorer (see _keep_scroll): keeps the
    # selected row visible across table rebuilds.
    ui.run_javascript(_TREE_SCROLL_JS)
    # Publish the persisted column widths so __planSizeRow's wide branch
    # can RESTORE them after a narrow (stacked) pass overwrote the inline
    # styles with 100%.
    ui.run_javascript(
        f'window.__planColW = {{left: {tree_eff}, right: {panel_eff}}};')

    if admin:
        def _undo_move() -> None:
            """Ctrl+Z: revert the LAST completed action — the stack is
            persistent (app.storage.user, undo.py), so it survives page
            reloads. The SSE refresh redraws at the restored position."""
            undo_last()

        # Ctrl tracking for the map "pick up / drop" (Ctrl+click a pin
        # then click the map to move a site/room), Escape cancels,
        # Ctrl+Z undoes the last completed move.
        async def _on_key(e) -> None:
            # In PLAN mode the keyboard belongs to the plan (arrows nudge
            # the selected rack, Suppr deletes it, Ctrl+Z undoes).
            if state.get('middle_mode') == 'plan':
                await plan['plan_key'](e)
                return
            # KeyEventArguments: e.action.keydown/keyup, e.key.name,
            # e.modifiers.ctrl (NOT e.args — it is not a raw dict event).
            if e.key.name == 'Control':
                state['ctrl'] = e.action.keydown
            else:
                state['ctrl'] = bool(e.modifiers.ctrl)
            if e.key.escape and e.action.keydown:
                _cancel_move()
            if (e.key.name == 'z' and e.action.keydown
                    and e.modifiers.ctrl):
                _undo_move()

        ui.keyboard(on_key=_on_key)

