"""Rack view (front/rear elevation + stock catalog) and the rack
edit/add dialogs."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from pathlib import Path

from nicegui import app, ui

import ui_kit
from nicegui.elements.tooltip import Tooltip

from components.edit_dialog import EditDialog
from components.notifications import dismiss_toast, notify, notify_ongoing
from core.database import get_session
from models.enums import UserRole
from services.i18n import t
from views._common import page_header, safe_auto_refresh

# Fallback poll: SSE normally refreshes instantly, but a stalled stream
# (backend restart, network hiccup) must not leave a stale table on screen.
from views.dcim_assets import (  # noqa: F401 — module split (v7.96)
    _ACTIONS_SLOT,
    _ARROWS_ONLY,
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
    _MOVE_ARROWS,
    _MOVE_GLOBE,
    _MOVE_HOME,
    _PLAN_JS,
    _RACK_STATUS_COLORS,
    _ROOM_FAN_RADIUS_PX,
    _ROOM_FAN_ZOOM,
    _ROOM_LABEL_ICON,
    _ROOM_MOVING,
    _ROOM_PIN,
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
    _icon_for,
    _keep_scroll,
    _lib_cache,
    _lib_match,
    _lib_url,
    _library,
    _mercator_px,
    _reverse_geocode,
    _search_marker,
    _zoom_for_hit,
)

from views.dcim import stock_cards as _stock_cards
from views.dcim.common import (  # noqa: F401
    POLL_SECONDS, _MOVE_TOAST_ID, _SECTION_TITLES,
    _act, _api_error_toast, _badge, _call, _fetch,
    _fetch_cached,
    _is_admin, _owner_cell, _room_stocks, _site_stock_ids,  _write,
)
from views.dcim.undo import push_edit, push_remove

# ================================================================== racks

def inject_rack_view_assets() -> None:
    """One-time-per-page injection of the rack-view CSS + the delegated
    DnD JS, shared by the overview dialog and the /dcim/sites 'equip'
    middle pane. Called once from dcim_content at page build (the pane
    refreshes often — the assets must NOT be re-added per refresh)."""
    ui.add_css('''
.rack-u-slot:hover, .rack-u-slot.rack-u-hl {
box-shadow: inset 0 0 0 2px #22c55e !important;
border-color: #22c55e !important;
background: rgba(34, 197, 94, 0.14) !important;
position: relative;
z-index: 2;
}
/* overlapping footprint: RED (the backend would 409) — slots AND the
   racked blocks it intersects */
.rack-u-bad {
box-shadow: inset 0 0 0 3px #ef4444 !important;
border-color: #ef4444 !important;
position: relative;
z-index: 2;
}
.rack-u-slot.rack-u-bad {
background: rgba(239, 68, 68, 0.16) !important;
}
.rack-u-gutter {
user-select: none;
}
/* stock drop targets (right panel): GREEN outline while a device is
   dragged over a valid stock group / the loose area */
.stock-drop-target {
border-radius: 6px;
}
.stock-drop-target.stock-hl {
box-shadow: inset 0 0 0 2px #22c55e !important;
background: rgba(34, 197, 94, 0.14) !important;
position: relative;
z-index: 2;
}
.stock-drop-target.stock-bad {
box-shadow: inset 0 0 0 3px #ef4444 !important;
position: relative;
z-index: 2;
}
/* power cabling (rear view): PSU dots on device blocks, outlet dots on
   the PDU bars, and SVG cables drawn across the elevation row */
.psu-dot, .outlet-dot {
width: 11px; height: 11px; border-radius: 50%;
border: 1.5px solid var(--bg, #fff);
box-sizing: border-box; flex: none;
}
.psu-dot { cursor: default; }
.outlet-dot, .psu-dot.clickable { cursor: pointer; }
.psu-dot.free, .outlet-dot.free { background: #9ca3af; }
.psu-dot.feed-A, .outlet-dot.feed-A, .power-line.feed-A { stroke: #3b82f6; background: #3b82f6; }
.psu-dot.feed-B, .outlet-dot.feed-B, .power-line.feed-B { stroke: #f59e0b; background: #f59e0b; }
.psu-dot.pending {
outline: 2px solid #f59e0b; outline-offset: 1px;
background: #f59e0b;
}
.power-line { stroke-width: 2.5; fill: none; opacity: .9; }
.power-line.feed-none { stroke: #9ca3af; background: none; }
.pdu-bar {
border: 1px solid var(--border); border-radius: 4px;
background: var(--faint); box-sizing: border-box;
}
.pdu-bar .pdu-name {
font-size: 9px; color: var(--text-muted, #888);
writing-mode: vertical-rl; text-orientation: mixed;
overflow: hidden; white-space: nowrap;
}
.power-util-bar {
flex: 1; height: 8px; border-radius: 4px;
background: var(--faint); overflow: hidden; min-width: 60px;
}
.power-util-fill { height: 100%; border-radius: 4px; }
/* focus mode: click a device block (or a PDU bar) — only its own cables
   stay bright, everything else dims (the full-rack cable spaghetti stays
   readable). Pure CSS classes toggled by the injected JS, no re-render. */
.power-line.power-line-dim { opacity: .08; }
[data-rack-block].block-focus { outline: 2px solid var(--focus-c, #6366f1); outline-offset: 1px; }
[data-rack-block].block-dim { opacity: .45; }
    ''')
    ui.run_javascript('''
if (!window.__rackDndHl) {
  window.__rackDndHl = true;
  document.addEventListener('dragstart', e => {
const el = e.target.closest ? e.target.closest('[data-rack-h]') : null;
window.__rackDragH = el ? (parseInt(el.getAttribute('data-rack-h')) || 1) : 0;
  }, true);
  document.addEventListener('dragend', () => {
window.__rackDragH = 0;
document.querySelectorAll(
  '.rack-u-hl, .rack-u-bad, .stock-hl, .stock-bad')
  .forEach(x => x.classList.remove(
    'rack-u-hl', 'rack-u-bad', 'stock-hl', 'stock-bad'));
  }, true);
  document.addEventListener('dragover', e => {
document.querySelectorAll(
  '.rack-u-hl, .rack-u-bad, .stock-hl, .stock-bad')
  .forEach(x => x.classList.remove(
    'rack-u-hl', 'rack-u-bad', 'stock-hl', 'stock-bad'));
const h = window.__rackDragH || 0;
// stock drop target under the cursor (a named stock group or the
// loose area): GREEN while a device is dragged — every stock shown
// in this zone satisfies the same-site rule, so it is always valid
const tgt = e.target.closest ? e.target.closest('.stock-drop-target') : null;
if (tgt && h) tgt.classList.add('stock-hl');
const slot = e.target.closest ? e.target.closest('.rack-u-slot') : null;
if (!slot || !h) return;
const face = slot.closest('[data-face]');
if (!face) return;
const maxU = parseInt(face.getAttribute('data-u-size')) || 42;
const u = parseInt(slot.getAttribute('data-u'));
let start = Math.min(u - h + 1, maxU - h + 1);
if (start < 1) start = 1;
const end = start + h - 1;
// occupied U ranges of this face (data-occupied="1-4,20-21"): if the
// footprint intersects one, the highlight goes RED, not green
const occ = (face.getAttribute('data-occupied') || '')
  .split(',').filter(Boolean).map(r => r.split('-').map(Number));
const bad = occ.some(([a, b]) => start <= b && a <= end);
face.querySelectorAll('.rack-u-slot').forEach(s => {
  const su = parseInt(s.getAttribute('data-u'));
  if (su >= start && su <= end)
    s.classList.add(bad ? 'rack-u-bad' : 'rack-u-hl');
});
if (bad) face.querySelectorAll('[data-u-start]').forEach(b => {
  const a = parseInt(b.getAttribute('data-u-start'));
  const z = parseInt(b.getAttribute('data-u-end'));
  if (a <= end && z >= start) b.classList.add('rack-u-bad');
});
  }, true);
}
// v8.x HEIGHT fit: the U height is the CSS var --rack-u-px (default 40).
// __rackFitU sizes it so the whole elevation fits the available height of
// the equip pane (or the dialog on wide/short windows), clamped
// [20..56] then DOUBLED (v8.x: U slots twice as tall, so the device images
// are bigger and fill more of the elevation width) — effective [40..112],
// never smaller than the 40px default (a short window scrolls instead of
// shrinking the drop targets). Slots, blocks and the U gutter
// all read the same var, so they stay aligned. Re-run on window resize
// and after every Vue rebuild of the elevation (MutationObserver on
// childList only — the var is an inline STYLE, so no attribute loop).
if (!window.__rackFitUJs) {
  window.__rackFitUJs = true;
  window.__rackZoom = window.__rackZoom || 1;
  window.__rackSetZoom = function (z) {
    window.__rackZoom = z;
    window.__rackFitU();
    if (window.__rackPowerDraw) window.__rackPowerDraw();
  };
  window.__rackFitU = function () {
    document.querySelectorAll('[data-face]').forEach(face => {
      const uSize = parseInt(face.getAttribute('data-u-size'), 10) || 42;
      const host = face.closest('.rack-equip') || face.closest('.login-card');
      if (!host) return;
      let avail;
      if (host.classList.contains('rack-equip')) {
        // the header row is fixed: fit against the inner scroll area
        const scroller = host.querySelector('.rack-equip-scroll') || host;
        const rel = face.getBoundingClientRect().top
                  - scroller.getBoundingClientRect().top + scroller.scrollTop;
        avail = scroller.clientHeight - rel - 10;
      } else {
        // overview dialog: fixed overlay, use the window below the face
        avail = window.innerHeight - 28 - face.getBoundingClientRect().top;
      }
      let u = Math.floor(avail / uSize);
      if (!isFinite(u) || u < 20) u = 20;
      if (u > 56) u = 56;
      u = u * 2; // v8.x: U slots twice as tall (bigger images)
      // equip-pane zoom: scales the whole elevation (slots, blocks,
      // gutter, PDU bars all read --rack-u-px); device images are
      // 'auto 100%' so they follow the U height and keep their ratio
      u = Math.round(u * (window.__rackZoom || 1));
      if (u < 8) u = 8;
      if (u > 320) u = 320;
      host.style.setProperty('--rack-u-px', u);
    });
  };
  window.addEventListener('resize', () => {
    window.__rackFitU();
    if (window.__rackPowerDraw) window.__rackPowerDraw();
  });
  let __fitRaf = 0;
  new MutationObserver(() => {
    if (__fitRaf) return;
    __fitRaf = requestAnimationFrame(() => {
      __fitRaf = 0;
      window.__rackFitU();
      if (window.__rackPowerDraw) window.__rackPowerDraw();
    });
  }).observe(document.body, {childList: true, subtree: true});
  window.__rackFitU();
}
// power cables: draw one SVG line per connection between its PSU dot and
// its outlet dot, inside the [data-power-overlay] svg of the row carrying
// data-power-lines='[{psu, outlet, feed}]'. Re-run after every rebuild
// (the observer above) and on resize. No Quasar class selectors — only
// data-testid / data-* attributes (ui_kit conventions).
if (!window.__rackPowerJs) {
  window.__rackPowerJs = true;
  window.__rackPowerDraw = function () {
    document.querySelectorAll('[data-power-overlay]').forEach(svg => {
      const row = svg.closest('[data-power-lines]');
      if (!row) return;
      let lines = [];
      try { lines = JSON.parse(row.getAttribute('data-power-lines') || '[]'); }
      catch (e) { lines = []; }
      const r = svg.getBoundingClientRect();
      while (svg.firstChild) svg.removeChild(svg.firstChild);
      lines.forEach(l => {
        const a = document.querySelector('[data-testid="' + l.psu + '"]');
        const b = document.querySelector('[data-testid="' + l.outlet + '"]');
        if (!a || !b) return;
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
        line.setAttribute('x1', ra.left + ra.width / 2 - r.left);
        line.setAttribute('y1', ra.top + ra.height / 2 - r.top);
        line.setAttribute('x2', rb.left + rb.width / 2 - r.left);
        line.setAttribute('y2', rb.top + rb.height / 2 - r.top);
        line.setAttribute('class', 'power-line feed-' + (l.feed || 'none'));
        line.setAttribute('data-power-line', l.psu + '>' + l.outlet);
        // focus mode (window.__rackFocusDev): dim every cable that does
        // NOT belong to the focused device or PDU
        const focus = window.__rackFocusDev || 0;
        if (focus && l.dev != focus && l.pdu != focus) {
          line.classList.add('power-line-dim');
        }
        svg.appendChild(line);
      });
    });
  };
  // focus mode: one delegated click listener — click a [data-rack-block]
  // (device block or PDU bar) to highlight ONLY its cables, click it again
  // (or click empty space) to clear. Dot clicks (psu/outlet/remove) are
  // ignored so cabling gestures don't toggle the focus.
  if (!window.__rackFocusClick) {
    window.__rackFocusClick = true;
    document.addEventListener('click', e => {
      if (e.target.closest('[data-testid^="psu-"]') ||
          e.target.closest('[data-testid^="outlet-"]') ||
          e.target.closest('[data-testid^="pdu-remove-"]')) return;
      const blk = e.target.closest('[data-rack-block]');
      const cur = window.__rackFocusDev || 0;
      const next = blk ? (parseInt(blk.getAttribute('data-rack-block')) || 0) : 0;
      window.__rackFocusDev = (next && next === cur) ? 0 : next;
      document.querySelectorAll('[data-rack-block]').forEach(b => {
        const bid = b.getAttribute('data-rack-block');
        const focused = window.__rackFocusDev && bid === String(window.__rackFocusDev);
        b.classList.toggle('block-focus', !!focused);
        b.classList.toggle('block-dim', !!window.__rackFocusDev && !focused);
        // a focused PDU is outlined in ITS feed color (A blue / B orange)
        const feed = b.getAttribute('data-feed') || '';
        b.style.setProperty('--focus-c',
          focused ? (feed === 'A' ? '#3b82f6' : feed === 'B' ? '#f59e0b' : '#6366f1')
                  : '');
      });
      if (window.__rackPowerDraw) window.__rackPowerDraw();
    });
  }
}
    ''')



def rack_visual(_dialog_scope, _rack_dialog, admin, cache,
                rack: dict, pane: bool = False,
                state: dict | None = None) -> None:
    """Graphical rack view: front/rear elevation with the model photos,
    and for admins drag & drop of devices between U slots (native HTML5
    DnD, the Trello-cards pattern: draggable blocks + dragover.prevent /
    drop slots). The backend re-validates every placement (fit + overlap)
    and answers 409/422 → error toast, the view simply stays as it was.

    ``pane=True`` (v8.x 'equip' middle-pane mode): the SAME content is
    rendered INLINE in the middle pane of /dcim/sites instead of a modal
    dialog — no _dialog_scope, no fixed min-width, no Close button, no
    dialog.open(). The CSS/JS assets are injected once per page by
    inject_rack_view_assets() (called from dcim_content), NOT here."""
    import contextlib
    # v8.x: the page's per-session dict (search query + folded categories
    # of the stock cards), passed by dcim_content's partials
    state = state if state is not None else {}
    dragged: dict = {'id': None, 'height': 1, 'racked': False}
    # pending power connection: click a PSU dot, then an outlet dot
    pending: dict = {'psu': None,
                     'cables': bool(app.storage.user.get('dcim-equip-cables', True))}
    # Dark text on a translucent white pill: readable on the flat accent
    # background AND on top of a device photo.
    _TAG = ('color:#111;background:rgba(255,255,255,.85);border-radius:3px;'
            'padding:0 4px;white-space:nowrap;overflow:hidden;'
            'text-overflow:ellipsis')
    # One U = U_PX px by DEFAULT, for the free SLOTS, the racked BLOCKS and
    # the U-number gutter alike: a 4U device is then exactly as tall as 4
    # slots (the drop footprint matches what the eye sees). NetBox's rack
    # elevations work the same way (devices drawn at their true U height).
    # v8.x: the real height is the CSS var --rack-u-px (fallback U_PX),
    # re-fitted by __rackFitU (inject_rack_view_assets) to the pane/window
    # height — slots, blocks and gutter all read the same var, so they
    # stay aligned whatever the scale.
    U_PX = 40  # v8.x: one U = 40 px by DEFAULT (twice the old 20 px)
    # Green outline on the hovered free U + on the whole drop footprint
    # while dragging (the .rack-u-hl class is toggled by the delegated
    # dragover listener below, per face column).
    with contextlib.ExitStack() as _stack:
        if pane:
            # 'equip' mode: plain column filling the middle pane
            dialog = None
            _stack.enter_context(
                ui.column().classes('rack-equip w-full gap-3').style(
                    'height:100%;overflow:hidden;display:flex;flex-direction:column;padding:2px 4px;'))
        else:
            _stack.enter_context(_dialog_scope())
            dialog = _stack.enter_context(ui_kit.dialog())
            _stack.enter_context(
                ui.column().classes('login-card gap-3')
                .style('min-width:1060px;max-width:1240px'))
        with ui.row().classes('items-center gap-2 w-full shrink-0'):
            ui_kit.icon('view_module', size='1.2rem').classes('text-muted')
            ui.label(rack['name']).classes('section-title')
            _owner_cell(rack)
            ui.element('div').style('flex:1')

            def _set_cables(v) -> None:
                pending['cables'] = bool(v)
                from core.database import set_ui_pref
                set_ui_pref('dcim-equip-cables', bool(v))
                elevation.refresh()

            ui_kit.switch(t('dcim.power.show_cables'),
                          value=pending.get('cables', True),
                          testid='equip-cables-toggle') \
                .on_value_change(lambda e: _set_cables(e.value))
            # zoom of the elevation: scales --rack-u-px (100% = fit the
            # pane height); device images keep their aspect ratio.
            # Persisted per user in ui-prefs (dcim-equip-zoom), like the
            # Carte/Plan/Equiper modes.
            _z0 = float(app.storage.user.get('dcim-equip-zoom',
                                            state.get('equip_zoom', 1.0)))

            def _set_zoom(z: float) -> None:
                z = max(0.25, min(4.0, round(z, 4)))
                state['equip_zoom'] = z
                from core.database import set_ui_pref
                set_ui_pref('dcim-equip-zoom', z)
                _zlabel.set_text(f"{int(round(z * 100))}%")
                ui.run_javascript(
                    f"window.__rackSetZoom && window.__rackSetZoom({z})")

            _zlabel = ui_kit.tag(
                ui.label(f"{int(round(_z0 * 100))}%"),
                testid='equip-zoom-label').classes('text-xs text-muted')
            ui_kit.button(icon='zoom_out', testid='equip-zoom-out',
                          on_click=lambda: _set_zoom(
                              float(state.get('equip_zoom', 1.0)) / 1.25)) \
                .props('flat dense round size=sm') \
                .tooltip(t('dcim.equip.zoom_out'))
            ui_kit.button(icon='zoom_in', testid='equip-zoom-in',
                          on_click=lambda: _set_zoom(
                              float(state.get('equip_zoom', 1.0)) * 1.25)) \
                .props('flat dense round size=sm') \
                .tooltip(t('dcim.equip.zoom_in'))
            ui_kit.button(icon='fit_screen', testid='equip-zoom-fit',
                          on_click=lambda: _set_zoom(1.0)) \
                .props('flat dense round size=sm') \
                .tooltip(t('dcim.equip.zoom_fit'))
            ui.run_javascript(
                f"window.__rackSetZoom && window.__rackSetZoom({_z0})")

        def _drop(u: int) -> None:
            # The U the block is dropped on becomes its TOP U, clamped to
            # the rack height exactly like the green drag footprint.
            if dragged['id'] is None:
                return
            u_size = dragged.get('u_size') or 42
            h = dragged['height']
            start = max(1, min(u - h + 1, u_size - h + 1))
            payload: dict = {'rack_position_start': start}
            if not dragged['racked']:
                payload['rack_id'] = rack['id']
            if _call('patch', f"/dcim/devices/{dragged['id']}", json=payload):
                dragged.update(id=None, height=1, racked=False)
                notify(t('dcim.drag.moved'), type='positive')
                elevation.refresh()

        def _drop_to_stock(sid: str) -> None:
            # Drop on a SPECIFIC stock group (data-stock="<id>") or on the
            # loose area (data-stock="loose" = empty stock): unrack the
            # dragged device there, or move an already-stocked chip from
            # one stock to another. The backend re-checks the same-site
            # rule (409 → error toast, the view stays as it was).
            if dragged['id'] is None:
                return
            payload: dict = {'stock_id': None if sid == 'loose' else int(sid)}
            if dragged['racked']:
                payload.update(rack_id=None, rack_position_start=None,
                               status='stock')
            was_racked = dragged['racked']
            if _call('patch', f"/dcim/devices/{dragged['id']}", json=payload):
                dragged.update(id=None, height=1, racked=False)
                notify(t('dcim.drag.unracked') if was_racked
                       else t('dcim.drag.moved'), type='positive')
                elevation.refresh()

        # v8.0 perf pass: the view is shared by the overview and the racks
        # page — it must NOT rely on the page's preloaded cache keys, it
        # fetches its own lists through the per-cycle dedup cache.
        device_models = _fetch_cached(cache, '/dcim/device-models')
        rack_models = _fetch_cached(cache, '/dcim/rack-models')

        @ui.refreshable
        def elevation() -> None:
            occ = _fetch(f"/dcim/racks/{rack['id']}/occupancy")
            power = _fetch(f"/dcim/racks/{rack['id']}/power") or {}
            power_pdus = power.get('pdus', [])
            power_conns = power.get('connections', [])
            conn_by_psu = {(c['device_id'], c['psu_index']): c
                           for c in power_conns}
            conn_by_outlet = {(c['pdu_id'], c['outlet_index']): c
                              for c in power_conns}
            pdu_by_id = {p['device_id']: p for p in power_pdus}

            def _on_psu(dev_id: int, psu_idx: int) -> None:
                if not admin:
                    return
                c = conn_by_psu.get((dev_id, psu_idx))
                if c is not None:  # connected: click unplugs
                    if _call('delete', f"/dcim/power-connections/{c['id']}"):
                        notify(t('dcim.power.link_deleted'), type='positive')
                        pending['psu'] = None
                        elevation.refresh()
                    return
                pending['psu'] = (dev_id, psu_idx)  # first click: arm
                elevation.refresh()

            def _on_outlet(pdu_id: int, outlet_idx: int) -> None:
                if not admin:
                    return
                c = conn_by_outlet.get((pdu_id, outlet_idx))
                if c is not None:  # connected: click unplugs
                    if _call('delete', f"/dcim/power-connections/{c['id']}"):
                        notify(t('dcim.power.link_deleted'), type='positive')
                        elevation.refresh()
                    return
                if pending.get('psu'):  # second click: connect
                    dev_id, psu_idx = pending['psu']
                    ok = _call('post', '/dcim/power-connections', json={
                        'rack_id': rack['id'], 'pdu_id': pdu_id,
                        'outlet_index': outlet_idx, 'device_id': dev_id,
                        'psu_index': psu_idx})
                    if ok:
                        notify(t('dcim.power.link_created'),
                               type='positive')
                        pending['psu'] = None
                        elevation.refresh()
                else:
                    notify(t('dcim.power.hint'), type='info')

            def _pdu_bars(side: str) -> None:
                """One vertical bar per rear 0U PDU of this side, with one
                clickable outlet dot per outlet."""
                for pdu in power_pdus:
                    if pdu.get('side') != side:
                        continue
                    n = pdu.get('outlet_count') or 0
                    with ui.column().classes(
                            'pdu-bar gap-1 items-center p-1') \
                            .style('width:30px;flex:none;'
                                   f'height:calc(var(--rack-u-px,40)*'
                                   f'{u_size}px);') as bar:
                        ui_kit.tag(bar, testid=f"pdu-bar-{pdu['device_id']}")
                        bar.props[f'data-rack-block'] = str(pdu['device_id'])
                        bar.props[f'data-feed'] = pdu.get('feed') or ''
                        _pn = pdu.get('hostname') or f"PDU {pdu['device_id']}"
                        if pdu.get('max_power_w') is not None:
                            bar.tooltip(t('dcim.power.pdu_max_tip').format(
                                name=_pn, feed=pdu.get('feed') or '—',
                                max=round(pdu['max_power_w'])))
                        else:
                            bar.tooltip(t('dcim.power.pdu_label').format(
                                name=_pn, feed=pdu.get('feed') or '—'))
                        ui.label(_pn).classes('pdu-name')
                        for oi in range(1, n + 1):
                            c = conn_by_outlet.get((pdu['device_id'], oi))
                            cls = (f"feed-{c['feed']}" if c and c.get('feed')
                                   else ('feed-none' if c else 'free'))
                            dot = ui_kit.tag(ui.element('div'),
                                             testid=f"outlet-{pdu['device_id']}-{oi}")
                            dot.classes(f'outlet-dot {cls}'
                                        + (' clickable' if admin else ''))
                            dot.tooltip(t('dcim.tip.outlet').format(n=oi))
                            if admin:
                                dot.on('click',
                                       lambda _p=pdu['device_id'], _o=oi:
                                       _on_outlet(_p, _o))
            devices = _fetch_cached(cache, '/dcim/devices')
            racked = {d['id']: d for d in devices
                      if d.get('rack_id') == rack['id']}
            # STOCK zone = devices of the stocks of the rack's room's
            # SITE (the same-site rule) + loose spares (stock_id NULL,
            # the legacy global stock). A stock of ANOTHER site never
            # shows up here — and the backend rejects racking it anyway.
            rooms = _fetch_cached(cache, '/dcim/rooms') or []
            room = next((r for r in rooms if r['id'] == rack['room_id']),
                        {})
            allowed = _site_stock_ids(cache, room.get('site_id'))
            all_stocks = _fetch_cached(cache, '/dcim/stocks') or []
            # STOCK zone groups, in display order: the stocks of the
            # rack's OWN room first (each with its name), then the OTHER
            # stocks of the same site (collapsed), then the loose spares
            # (stock_id NULL). A stock of ANOTHER site never shows up
            # here — and the backend rejects racking it anyway.
            room_stocks = [s for s in all_stocks
                           if s['room_id'] == rack['room_id']]
            other_stocks = [s for s in all_stocks
                            if s['id'] in allowed
                            and s['room_id'] != rack['room_id']]
            by_stock: dict = {}
            loose: list = []
            for d in devices:
                if d.get('rack_id'):
                    continue
                sid = d.get('stock_id')
                if sid is None:
                    loose.append(d)
                elif sid in allowed:
                    by_stock.setdefault(sid, []).append(d)
            heights = {m['id']: m.get('height_u') or 1
                       for m in device_models or []}
            # One photo attachment id per face per model, for the blocks.
            images: dict = {}
            for d in list(racked.values()):
                mid = d.get('device_model_id')
                if mid and mid not in images:
                    atts = _fetch('/dcim/attachments', params={
                        'entity_type': 'device_model', 'entity_id': mid})
                    images[mid] = {
                        face: next((a['id'] for a in atts
                                   if a['kind'] == f'image_{face}'), None)
                        for face in ('front', 'rear')
                    }
            u_size = occ.get('u_size') or 42
            dragged['u_size'] = u_size
            cover = {}
            for o in occ['occupied']:
                for u in range(o['start'], o['end'] + 1):
                    cover[u] = o
            # rear blocks (PDUs mounted at a U on the rear face, no side):
            # merged over the mirrored front cover for the rear column only
            rear_cover = {}
            for p in power_pdus:
                st = p.get('rack_position_start')
                if st is None or p.get('side'):
                    continue
                d = racked.get(p['device_id']) or {}
                h = heights.get(d.get('device_model_id'), 1)
                end = st + h - 1
                for uu in range(st, end + 1):
                    rear_cover[uu] = {'device_id': p['device_id'],
                                      'hostname': p.get('hostname'),
                                      'start': st, 'end': end}

            # v8.x fluid width (NetBox-style): the row fills the pane and
            # wraps below when too narrow. The facade/rear elevation columns
            # stay COMFORTABLY WIDE (flex 1, capped) — the device images are
            # NOT stretched to the column: they are height-anchored
            # (background 'auto 100%', centered) so they keep their natural
            # aspect ratio inside the wide slots. The stock cards column
            # flexes to take ALL the remaining width.
            lines = ([{'psu': f"psu-{c['device_id']}-{c['psu_index']}",
                       'outlet': f"outlet-{c['pdu_id']}-{c['outlet_index']}",
                       'feed': c.get('feed') or '',
                       'dev': c['device_id'], 'pdu': c['pdu_id']}
                      for c in power_conns]
                     if pending.get('cables', True) else [])
            with ui.row().classes('gap-3 items-start w-full rack-equip-row') \
                    .style('flex-wrap:wrap;position:relative;') as _row:
                _row.props['data-power-lines'] = json.dumps(
                    lines, separators=(',', ':'))
                # SVG overlay the cables are drawn into by __rackPowerDraw
                ui.html('<svg data-power-overlay '
                        'style="position:absolute;inset:0;width:100%;'
                        'height:100%;pointer-events:none;z-index:6;">'
                        '</svg>')
                for face in ('front', 'rear'):
                    with ui.column().classes('gap-0 p-0 rack-equip-face') \
                            .style('flex:0 0 auto;'
                                   # width follows the U height so the zoom
                                   # scales the whole elevation: 40px/U ->
                                   # 300px wide, exactly the old flex basis
                                   'width:calc(var(--rack-u-px,40)*7.5px);'
                                   'min-width:180px;'):
                        ui.label(t(f'dcim.face.{face}')) \
                            .classes('text-xs text-muted mb-1')
                        occ_attr = ','.join(
                            f"{o['start']}-{o['end']}" for o in occ['occupied'])
                        cv = cover if face == 'front' \
                            else {**cover, **rear_cover}
                        with ui.row().classes(
                                'gap-1 items-start no-wrap w-full') \
                                .props(f'data-face="{face}" '
                                       f'data-u-size="{u_size}"'
                                       + (f' data-occupied="{occ_attr}"'
                                          if occ_attr else '')):
                            if face == 'rear':
                                _pdu_bars('left')
                            with ui.column().classes('gap-0 p-0') \
                                    .style('flex:1 1 auto;min-width:180px;'):
                                u = u_size
                                while u >= 1:
                                    if u in cv:
                                        o = cv[u]
                                        h = o['end'] - o['start'] + 1
                                        d = racked.get(o['device_id']) or {}
                                        mid = d.get('device_model_id')
                                        aid = (images.get(mid) or {}).get(face)
                                        dm = next((x for x in device_models or []
                                                   if x['id'] == mid), None)
                                        if aid:
                                            bg = (f"background:url("
                                                  f"'/dcim-attachment/{aid}?inline=1')"
                                                  # v8.x NetBox-style: auto 100% =
                                                  # the image is anchored to the
                                                  # block HEIGHT (which follows
                                                  # --rack-u-px) and keeps its
                                                  # natural aspect ratio, centered
                                                  # horizontally — never stretched,
                                                  # never cropped, whatever the
                                                  # column width
                                                  ' center / auto 100% no-repeat,'
                                                  ' var(--accent)')
                                        else:
                                            entry = _lib_match(
                                                'device',
                                                dm.get('brand') if dm else '',
                                                dm.get('model_name') if dm else '')
                                            url = _lib_url(entry, face)
                                            bg = (f"background:url('{url}')"
                                                  # same as attachments: auto 100%
                                                  # (height-anchored, aspect kept)
                                                  ' center / auto 100% no-repeat,'
                                                  ' var(--accent)'
                                                  if url else
                                                  'background:var(--accent)')
                                        name = o.get('hostname') or f"#{o['device_id']}"
                                        model_txt = ' '.join(
                                            str((dm or {}).get(k) or '')
                                            for k in ('brand', 'model_name')
                                        ).strip()
                                        # racked BLOCK: exactly h U tall (U_PX
                                        # per U), data-rack-h drives the drag
                                        # footprint highlight
                                        with ui.element('div').classes('w-full') \
                                                .props(f'data-rack-h="{h}" '
                                                       f'data-u-start="{o["start"]}" '
                                                       f'data-u-end="{o["end"]}"') \
                                                .style(f'{bg};border:1px solid var(--border);'
                                                       f'box-sizing:border-box;'
                                                       'position:relative;'
                                                       # v8.x: U height is the CSS var
                                                       # --rack-u-px (default U_PX),
                                                       # re-fitted by __rackFitU to the
                                                       # available pane height
                                                       f'height:calc(var(--rack-u-px,40)*{h}px);'
                                                       'overflow:hidden') \
                                                as block:
                                            # power dots on the block's bottom-right,
                                            # on the REAR face only (PSUs and PDU
                                            # outlets both live at the back):
                                            # PSU dots on mirrored device blocks,
                                            # outlet dots on rear PDU blocks
                                            if face == 'rear':
                                                if (dm or {}).get('category') == 'pdu':
                                                    n_dots = (dm.get('outlet_count')
                                                              or 0) if dm else 0
                                                    kind, prefix = 'outlet', 'outlet'
                                                else:
                                                    n_dots = (dm.get('power_supplies')
                                                              or 1) if dm else 1
                                                    kind, prefix = 'psu', 'psu'
                                            else:
                                                n_dots = 0
                                            if n_dots:
                                                with ui.element('div').style(
                                                        'position:absolute;'
                                                        'right:2px;bottom:2px;'
                                                        'display:flex;gap:2px;'):
                                                    for di in range(1, n_dots + 1):
                                                        if kind == 'psu':
                                                            c = conn_by_psu.get(
                                                                (o['device_id'], di))
                                                        else:
                                                            c = conn_by_outlet.get(
                                                                (o['device_id'], di))
                                                        cls = (f"feed-{c['feed']}"
                                                               if c and c.get('feed')
                                                               else ('feed-none'
                                                                     if c else 'free'))
                                                        if kind == 'psu' and pending['psu'] == (o['device_id'], di):
                                                            cls += ' pending'
                                                        dot = ui_kit.tag(
                                                            ui.element('div'),
                                                            testid=f"{prefix}-{o['device_id']}-{di}")
                                                        dot.classes(
                                                            f'{kind}-dot {cls}'
                                                            + (' clickable' if admin else ''))
                                                        dot.tooltip(t(
                                                            f'dcim.tip.{kind}').format(n=di))
                                                        if admin:
                                                            if kind == 'psu':
                                                                dot.on('click',
                                                                       lambda _d=o['device_id'], _i=di: _on_psu(_d, _i))
                                                            else:
                                                                dot.on('click',
                                                                       lambda _d=o['device_id'], _i=di: _on_outlet(_d, _i))
                                            # NetBox-style: with a device IMAGE,
                                            # NO text overlay on the block —
                                            # the image alone fills the U span
                                            # (name + U range + model are in
                                            # the tooltip below). The name is
                                            # only rendered on a plain accent
                                            # block (no image) so the device
                                            # stays identifiable.
                                            if 'url(' not in bg:
                                                ui.label(name).classes('text-xs') \
                                                    .style(_TAG
                                                           + ';line-height:calc('
                                                             f'var(--rack-u-px,40)*{h} - 2px);')
                                            # tooltip line 1 = name + U range,
                                            # line 2 = model (brand + model name)
                                            tip = Tooltip()
                                            tip.props['target'] = f'#{block.html_id}'
                                            with tip:
                                                with ui.column().classes('gap-0 p-0'):
                                                    ui.label(f"{name} · "
                                                             f"U{o['start']}-U{o['end']}")
                                                    if model_txt:
                                                        ui.label(model_txt) \
                                                            .classes('text-xs')
                                        block.props[f'data-rack-block'] = str(o['device_id'])
                                        if admin:
                                            block.props('draggable') \
                                                .style('cursor:grab;user-select:none')
                                            block.on('dragstart',
                                                     lambda _o=o: dragged.update(
                                                         id=_o['device_id'],
                                                         height=_o['end']
                                                                - _o['start'] + 1,
                                                         racked=True))
                                        u -= h
                                    else:
                                        # free SLOT: exactly ONE U tall
                                        slot = ui.element('div') \
                                            .classes('w-full rack-u-slot') \
                                            .props(f'data-u="{u}"') \
                                            .style('background:var(--faint);'
                                                   'box-sizing:border-box;'
                                                   'height:calc(var(--rack-u-px,40)*1px);'
                                                   'border:1px dashed var(--border)') \
                                            .tooltip(t('dcim.u.free').format(u=u))
                                        if admin:
                                            slot.on('dragover.prevent',
                                                    lambda: None)
                                            slot.on('drop',
                                                    lambda _u=u: _drop(_u))
                                        u -= 1
                            if face == 'rear':
                                _pdu_bars('right')
                            # U-number GUTTER, rendered ONCE between the
                            # front and rear elevations (not on each face):
                            # one cell per U, same U_PX height, so each number
                            # lines up with its slot (destination of a drag).
                            if face == 'front':
                                with ui.column().classes(
                                        'gap-0 p-0 rack-u-gutter') \
                                        .style('width:24px;flex:none;'):
                                    for gu in range(u_size, 0, -1):
                                        # v8.x: an OCCUPIED U number is RED and
                                        # CENTERED in its cell; a free U keeps
                                        # the muted right-aligned look
                                        if gu in cover:
                                            ui.label(str(gu)).classes(
                                                'text-xs rack-u-used') \
                                                .style('height:calc(var(--rack-u-px,40)*1px);'
                                                       'line-height:calc(var(--rack-u-px,40)*1px);'
                                                       'text-align:center;width:100%;'
                                                       'box-sizing:border-box;'
                                                       'color:#ef4444;font-weight:600;')
                                        else:
                                            ui.label(str(gu)) \
                                                .classes('text-xs text-muted') \
                                                .style('height:calc(var(--rack-u-px,40)*1px);'
                                                       'line-height:calc(var(--rack-u-px,40)*1px);'
                                                       'text-align:right;width:100%;'
                                                       'box-sizing:border-box;')

                with ui.column().classes('gap-2 rack-equip-stock') \
                        .style('flex:1 1 240px;min-width:200px;'):
                    used = sum(o['end'] - o['start'] + 1
                               for o in occ['occupied'])
                    ui.label(t('dcim.occupancy').format(used=used, total=u_size))
                    ui.label(t('dcim.col.status') + ': ' + rack['status']) \
                        .classes('text-xs text-muted')

                    # -- cabling controls only: the electrical MANAGEMENT
                    # (feeds A/B + sources, rack max power, PDU add/remove,
                    # connections list) now lives in the right props
                    # panel's 'Électricité' tab. Here the elevations keep
                    # the GRAPHICAL cabling (PSU dots -> outlet dots) and
                    # its show/hide switch --
                    ui.element('div').classes('divider my-1')
                    with ui_kit.tag(ui.row().classes(
                            'items-center gap-2 w-full'),
                            testid='power-card'):
                        ui_kit.icon('cable', size='1rem') \
                            .classes('text-muted')
                        # the show/hide cables switch lives ONLY in the
                        # fixed header (equip-cables-toggle), next to the
                        # zoom — not duplicated down here
                        ui.label(t('dcim.power.show_cables')) \
                            .classes('text-xs text-muted ml-auto')
                    ui.label(t('dcim.power.focus_hint')) \
                        .classes('text-xs text-muted')
                    if admin:
                        ui.label(t('dcim.power.hint')) \
                            .classes('text-xs text-muted')

                    # Rack model photos (front/rear) when uploaded.
                    ratts = _fetch('/dcim/attachments', params={
                        'entity_type': 'rack_model',
                        'entity_id': rack.get('rack_model_id')})
                    rm = next((x for x in rack_models or []
                               if x['id'] == rack.get('rack_model_id')), None)
                    for face in ('front', 'rear'):
                        aid = next((a['id'] for a in ratts
                                    if a['kind'] == f'image_{face}'), None)
                        url = (f'/dcim-attachment/{aid}?inline=1' if aid
                               else _lib_url(_lib_match(
                                   'rack', rm.get('brand') if rm else '',
                                   rm.get('model_name') if rm else ''), face))
                        if url:
                            ui.label(t(f'dcim.face.{face}')).classes('text-xs text-muted')
                            ui.image(url) \
                                .style('max-width:180px;max-height:110px;'
                                       'object-fit:contain')

                    ui.element('div').classes('divider my-1')
                    # v8.x: AVAILABLE HARDWARE as the SAME three stock
                    # cards as the stock view (shared stock_cards module):
                    # green = the stocks of the rack's OWN room, blue =
                    # the OTHER stocks of the same site, amber = the loose
                    # spares. A device row can be DRAGGED onto a free U
                    # (rack_h drives the footprint highlight) or CLICKED
                    # to land on the first U that fits; dropping a racked
                    # block on a card unracks the device into that stock.
                    ui.label(t('dcim.drag.stock')).classes('text-xs text-muted')

                    def _assign_to_free(d: dict) -> None:
                        h = heights.get(d.get('device_model_id'), 1)
                        free = next((u for u in range(1, u_size + 1)
                                     if u + h - 1 <= u_size
                                     and all(u + k not in cover
                                             for k in range(h))), None)
                        if free is None:
                            notify(t('dcim.rack.no_free_u')
                                   .format(h=h), type='warning')
                            return
                        if _call('patch', f"/dcim/devices/{d['id']}",
                                 json={'rack_id': rack['id'],
                                       'rack_position_start': free,
                                       'status': 'active'}):
                            notify(t('dcim.saved'), type='positive')
                            elevation.refresh()

                    def _dev_drag(row: dict) -> None:
                        # dragstart on a stock-card device row: remember the
                        # dragged device + its U height for the drops
                        d = next((x for x in devices
                                  if x['id'] == row.get('dev_id')), None)
                        if d is not None:
                            dragged.update(
                                id=d['id'],
                                height=heights.get(d.get('device_model_id'),
                                                   1),
                                racked=False)

                    def _dev_click(dev_id, row) -> None:
                        # click a stock device row: land it on the first
                        # free U that fits its height
                        d = next((x for x in devices if x['id'] == dev_id),
                                 None)
                        if d is not None:
                            _assign_to_free(d)

                    def _row_extra(d: dict, row: dict) -> None:
                        # drag footprint height (rendered as data-rack-h by
                        # the tree_table slots) + the drag hint tooltip
                        row['rack_h'] = heights.get(d.get('device_model_id'), 1)
                        row['tip'] = t('dcim.drag.stock_hint')

                    with ui.column().classes(
                            'w-full gap-2 stock-cards equip-stock-cards'):
                        # the search field sits OUTSIDE the cards' refreshable
                        # so typing keeps the focus; it filters the device
                        # rows of all three cards (state['equip_stock_q'])
                        _zone_ref: dict = {}

                        def _on_search() -> None:
                            if _zone_ref.get('refresh'):
                                _zone_ref['refresh']()

                        _stock_cards.search_input(state, 'equip_stock_q',
                                                  on_change=_on_search)

                        @ui.refreshable
                        def zone() -> None:
                            models = {m['id']: m
                                      for m in device_models or []}
                            site_name = next(
                                (s['name'] for s in
                                 (_fetch_cached(cache, '/dcim/sites') or [])
                                 if s['id'] == room.get('site_id')), '?')
                            own_secs = [{
                                'stock': st,
                                'devs': by_stock.get(st['id'], []),
                                'action': None, 'header': True,
                                'room': room,
                            } for st in room_stocks]
                            other_secs = [{
                                'stock': st,
                                'devs': by_stock.get(st['id'], []),
                                'action': None, 'header': True,
                                'room': next((r for r in rooms
                                              if r['id'] == st.get('room_id')),
                                             None),
                            } for st in other_stocks]
                            _stock_cards.render_stock_cards(
                                admin=admin, state=state, models=models,
                                search_key='equip_stock_q',
                                collapsed_key='collapsed_equip_cats',
                                own={
                                    'title': t('dcim.rack.stock.own').format(
                                        room=room.get('name') or '?'),
                                    'icon': _STOCK_LABEL_ICON,
                                    'badge': (
                                        t('dcim.stock.count').format(
                                            n=sum(len(by_stock.get(s['id'], []))
                                                  for s in room_stocks))
                                        if room_stocks else None),
                                    'meta': site_name if room else None,
                                    'sections': own_secs,
                                    'empty_key': 'dcim.rack.stock.empty',
                                    'drop': (room_stocks[0]['id']
                                             if room_stocks else 'loose'),
                                },
                                others=other_secs,
                                loose=loose,
                                on_dev_click=_dev_click if admin else None,
                                on_devdrag=_dev_drag,
                                on_drop=_drop_to_stock,
                                row_extra=_row_extra,
                                refresh=zone.refresh)
                        _zone_ref['refresh'] = zone.refresh
                        zone()

        # the elevation + stocks scroll UNDER the fixed header row
        with ui.column().classes('rack-equip-scroll w-full') \
                .style('flex:1;min-height:0;overflow-y:auto;overflow-x:auto;'):
            elevation()
        if admin:
            ui.label(t('dcim.drag.hint')).classes('text-xs text-muted')
        if dialog is not None:
            with ui.row().classes('justify-end gap-2 w-full'):
                ui_kit.button(t('common.close'), on_click=dialog.close) \
                    .props('no-caps').classes('button button-secondary')
    if dialog is not None:
        dialog.open()


def _add_pdu_dialog(rack: dict, cache: dict, on_done,
                    pdu: dict | None = None) -> None:
    """Add a rear 0U PDU to a rack (from the equip pane's power card), or
    EDIT an existing PDU when ``pdu`` (a full device dict) is given:
    hostname, rear side, feed and rated max power are editable — the
    model is fixed at creation. The backend validates face/side/feed
    (feed only on category 'pdu')."""
    editing = pdu is not None
    models = [m for m in (_fetch_cached(cache, '/dcim/device-models') or [])
              if (m.get('category') or '') == 'pdu']
    if not models:
        notify(t('dcim.power.no_pdu_model'), type='warning')
        return
    srcs = {s_['side']: s_ for s_ in (
        _fetch('/dcim/room-power-sources',
               params={'room_id': rack['room_id']}) or [])}
    if not srcs and not editing:
        # a PDU plugs into a room power source: none defined -> no PDU
        notify(t('dcim.power.no_room_source'), type='warning')
        return
    feed_opts = {}
    for _sd in ('A', 'B'):
        _s = srcs.get(_sd)
        if not _s:
            continue  # only sides WITH a defined source are offered
        _lbl = _s.get('label') or t('dcim.feed.' + _sd)
        feed_opts[_sd] = (
            f"{_lbl} ({t('dcim.source.type.' + (_s.get('type') or 'primary'))}"
            f" · {t('dcim.source.supply.' + (_s.get('supply') or 'ac'))})")
    if editing:
        # the PDU's current feed must stay selectable even if its source
        # was deleted meanwhile (edit mode must not be locked out)
        _pf = pdu.get('feed')
        if _pf and _pf not in feed_opts:
            feed_opts[_pf] = t('dcim.feed.' + _pf)
    if not feed_opts:
        feed_opts = {'A': t('dcim.feed.A'), 'B': t('dcim.feed.B')}
    dlg = EditDialog(
        t('dcim.power.edit_pdu_title').format(
            name=pdu.get('hostname') or pdu['id'])
        if editing
        else t('dcim.power.add_pdu_title').format(rack=rack['name']))
    model = dlg.select(
        t('dcim.power.model'),
        {m['id']: f"{m['brand']} {m['model_name']} "
                  f"({t('dcim.power.outlets').format(n=m.get('outlet_count') or 0)})"
         for m in models},
        (pdu.get('device_model_id') if editing else None) or models[0]['id'],
        required=True)
    if editing:
        model.disable()  # the model is fixed at creation
    hostname = dlg.text(t('dcim.col.hostname'),
                        pdu.get('hostname') if editing else None,
                        required=True, testid='pdu-hostname')
    side = dlg.select(t('dcim.col.side'),
                      {'left': t('dcim.side.left'),
                       'right': t('dcim.side.right')},
                      (pdu.get('side') if editing else None) or 'left',
                      required=True)
    feed = dlg.select(t('dcim.col.feed'), feed_opts,
                      (pdu.get('feed') if editing else None)
                      or next(iter(feed_opts)),
                      required=True, testid='pdu-feed')
    max_power = dlg.number(t('dcim.col.max_power_w'),
                           pdu.get('max_power_w') if editing else None,
                           min=0, step=50, testid='pdu-max-power')

    def _save():
        if editing:
            payload = {'hostname': hostname.value, 'side': side.value,
                       'feed': feed.value, 'max_power_w': max_power.value}
            if _call('patch', f"/dcim/devices/{pdu['id']}", json=payload):
                dlg.close()
                push_edit('patch', f"/dcim/devices/{pdu['id']}", {
                    'hostname': pdu.get('hostname'), 'side': pdu.get('side'),
                    'feed': pdu.get('feed'),
                    'max_power_w': pdu.get('max_power_w')})
                notify(t('dcim.saved'), type='positive')
                on_done()
            return
        payload = {'device_model_id': model.value,
                   'hostname': hostname.value,
                   'rack_id': rack['id'], 'face': 'rear',
                   'side': side.value, 'feed': feed.value,
                   'status': 'active', 'max_power_w': max_power.value}
        created = _write('post', '/dcim/devices', json=payload)
        if created:
            dlg.close()
            notify(t('dcim.power.pdu_added'), type='positive')
            push_remove(f"/dcim/devices/{created['id']}")
            on_done()

    dlg.track(model, hostname, side, feed, max_power)
    dlg.footer(_save,
               save_label=t('common.save') if editing else t('common.create'))
    dlg.open()


def _rack_dialog(rack: dict) -> None:
    """Rack edit form (admin) — the visual map lives in _rack_visual."""
    dlg = EditDialog(t('dcim.rack.edit') + ' — ' + rack['name'])
    name = dlg.text(t('dcim.col.name'), rack['name'], required=True)
    status = dlg.select(
        t('dcim.col.status'),
        ['active', 'reserved', 'decommissioned', 'zrr'],
        rack['status'])
    owner = dlg.select(
        t('dcim.col.owner'),
        {'operator': t('dcim.owner.operator'),
         'tenant': t('dcim.owner.tenant')},
        rack.get('owner_type', 'operator'))
    tenant_id = dlg.number(t('dcim.col.tenant_id'),
                           rack.get('owner_tenant_id'))
    cost = dlg.number(t('dcim.col.cost'),
                      rack.get('acquisition_cost'))
    max_power = dlg.number(t('dcim.col.max_power_w'),
                           rack.get('max_power_w'), min=0, step=50)
    # SPATIAL properties (position, front-face rotation) are NOT in the
    # form: the plan owns them with an immediate save (drag, nudge
    # arrows, double-click to rotate) — one rule, no dual semantics.

    def _save():
        payload = {'name': name.value,
                   'status': status.value,
                   'owner_type': owner.value,
                   'owner_tenant_id': int(tenant_id.value)
                   if owner.value == 'tenant' else None,
                   'acquisition_cost': cost.value,
                   'max_power_w': max_power.value}
        if _call('patch', f"/dcim/racks/{rack['id']}", json=payload):
            dlg.close()
            notify(t('dcim.saved'), type='positive')
            push_edit('patch', f"/dcim/racks/{rack['id']}", {
                'name': rack['name'], 'status': rack['status'],
                'owner_type': rack.get('owner_type', 'operator'),
                'owner_tenant_id': rack.get('owner_tenant_id'),
                'acquisition_cost': rack.get('acquisition_cost'),
                'max_power_w': rack.get('max_power_w')})

    dlg.track(name, status, owner, tenant_id, cost, max_power)
    dlg.footer(_save)
    dlg.open()


def _add_rack_dialog(_site_label, cache, state,
                     coords: tuple | None = None) -> None:
    rooms = _fetch_cached(cache, '/dcim/rooms')
    rack_models = _fetch_cached(cache, '/dcim/rack-models')
    dlg = EditDialog(t('dcim.rack.add'))
    room = dlg.select(
        t('dcim.select.room'),
        {r['id']: f"{_site_label(r['site_id'])} › {r['name']}"
         for r in rooms},
        state.get('filter_room'), required=True)
    model = dlg.select(
        t('dcim.select.rack_model'),
        {m['id']: f"{m['brand']} {m['model_name']} ({m['u_size']}U)"
         for m in rack_models}, required=True)
    name = dlg.text(t('dcim.col.name'), required=True)
    status = dlg.select(t('dcim.col.status'),
                        ['active', 'reserved', 'zrr'], 'active')
    owner = dlg.select(
        t('dcim.col.owner'),
        {'operator': t('dcim.owner.operator'),
         'tenant': t('dcim.owner.tenant')}, 'operator')
    tenant_id = dlg.number(t('dcim.col.tenant_id'))
    cost = dlg.number(t('dcim.col.cost'))
    max_power = dlg.number(t('dcim.col.max_power_w'), None, min=0, step=50)
    # Plan position (meters): prefilled by the room plan RIGHT-CLICK
    # (the clicked spot); the backend validates bounds/overlap.
    x_m = dlg.number(t('dcim.col.x_m'),
                     coords[0] if coords else None, min=0, step=0.01)
    y_m = dlg.number(t('dcim.col.y_m'),
                     coords[1] if coords else None, min=0, step=0.01)

    def _auto_place(room_id: int, model_id: int) -> tuple | None:
        """First free position (meters) for a rack created WITHOUT coords
        (the "Add a rack" button flow — the plan RIGHT-CLICK prefills
        them). Scans the room top-left to bottom-right in 10 cm steps;
        racks that merely TOUCH stay legal (the backend allows them),
        so a small epsilon keeps float noise from reading as overlap.
        None = no dimensioned room or no free spot: the rack stays
        unplaced (the plan's chips band carries it)."""
        rm = next((r for r in rooms if r['id'] == room_id), None)
        if rm is None or not (rm.get('width_m') and rm.get('length_m')):
            return None
        W, L = float(rm['width_m']), float(rm['length_m'])
        mm = next((m for m in rack_models if m['id'] == model_id), {})
        fw = (mm.get('width_mm') or 600) / 1000.0
        fd = (mm.get('depth_mm') or 1000) / 1000.0
        boxes = []
        for r in _fetch_cached(cache, '/dcim/racks'):
            if r['room_id'] != room_id or r.get('x_m') is None \
                    or r.get('y_m') is None:
                continue
            m2 = next((m for m in rack_models if m['id'] == r['rack_model_id']),
                       {})
            ow = (m2.get('width_mm') or 600) / 1000.0
            od = (m2.get('depth_mm') or 1000) / 1000.0
            if (r.get('rotation') or 0) in (90, 270):
                ow, od = od, ow
            boxes.append((float(r['x_m']), float(r['y_m']), ow, od))

        def _hits(x: float, y: float) -> bool:
            for bx, by, bw, bd in boxes:
                if (x < bx + bw - 1e-6 and x + fw > bx + 1e-6) \
                        and (y < by + bd - 1e-6 and y + fd > by + 1e-6):
                    return True
            return False

        step = 0.1
        y = 0.0
        while y + fd <= L + 1e-6:
            x = 0.0
            while x + fw <= W + 1e-6:
                if not _hits(x, y):
                    return round(x, 2), round(y, 2)
                x += step
            y += step
        return None

    def _save():
        # Empty position = AUTO-PLACE (first free spot) instead of an
        # invisible unplaced rack — only the plan right-click (coords)
        # or an explicit x/y entry pin the exact position.
        px, py = x_m.value, y_m.value
        if px is None and py is None:
            spot = _auto_place(room.value, model.value)
            if spot:
                px, py = spot
        payload = {'room_id': room.value, 'rack_model_id': model.value,
                   'name': name.value,
                   'status': status.value, 'owner_type': owner.value,
                   'owner_tenant_id': int(tenant_id.value)
                   if owner.value == 'tenant' else None,
                   'acquisition_cost': cost.value,
                   'max_power_w': max_power.value,
                   'x_m': px, 'y_m': py}
        created = _write('post', '/dcim/racks', json=payload)
        if created:
            dlg.close()
            notify(t('dcim.saved'), type='positive')
            # undo of an ADD = delete the fresh rack (soft delete, so it
            # stays restorable); the stack lives in storage.user (undo.py)
            push_remove(f"/dcim/racks/{created['id']}")

    dlg.track(room, model, name, status, owner, tenant_id,
              cost, max_power, x_m, y_m)
    dlg.footer(_save, save_label=t('common.create'))
    dlg.open()

