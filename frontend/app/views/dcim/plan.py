"""DCIM racks & rooms sub-page (2D plan + tree + panel)."""

from __future__ import annotations

import asyncio
import base64
import json
import math
from pathlib import Path

from nicegui import app, ui

import ui_kit

from components.dialogs import confirm_dialog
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

from components.tree_table import tree_table
from views.dcim.common import (  # noqa: F401
    POLL_SECONDS, _MOVE_TOAST_ID, _SECTION_TITLES,
    _act, _api_error_toast, _badge, _call, _fetch,
    _fetch_cached,
    _is_admin, _owner_cell, _room_min_extent, _room_sources_card,
    _stocks_section, _write, rack_power_tab, room_summary_rows,
    mark_address_mismatch, persist_dcim_state,
)
from views.dcim.undo import push, push_edit, push_restore, undo_last


def build_plan(_add_rack_dialog, _delete_guarded_flow, _delete_room_flow,
               _site_label, admin, cache, refreshers, state,
               refresh_others=None) -> dict:
    """Build the SHARED 2D room-plan machinery (pane + property cards +
    keyboard handler) used by /dcim/sites' middle pane in 'plan' mode.

    ``refresh_others`` is called by the signature-guarded _refresh_views
    to refresh the HOST page's tree/panel (the plan pane refreshes
    itself). Returns the handles the host wires in.
    """
    async def _delete_rack_flow(rack: dict) -> None:
        """Delete a rack (tree action, Suppr key, panel button all
        share this flow): the SHARED guarded flow, plus a Ctrl+Z
        entry that recreates the rack when the deletion succeeded."""
        deleted = await _delete_guarded_flow(
            'rack', rack, precheck=('/dcim/devices', 'rack_id'))
        if not deleted:
            return

        # v8.25: DELETE is a soft delete — the undo is a RESTORE of the
        # same row (id and position preserved), not a re-create.
        push_restore('rack', rack['id'])

    async def _delete_rack(e) -> None:
        await _delete_rack_flow(e.args['rack'])

    # -- 2D room plan (option B) ----------------------------------------
    # Top-down plan of the SELECTED room, ABOVE the tree: meter grid,
    # placed racks as draggable blocks (front face marked), rotation
    # by double-click, right-click to add a positioned rack, click to
    # select (bidirectional with the tree).
    ui.run_javascript(_PLAN_JS)

    def _footprint(r: dict) -> tuple:
        """Rack footprint in METERS (width along x, depth along y),
        swapped for 90/270 rotations — mirrors the backend rules."""
        m = next((x for x in cache['rack_models'] or []
                  if x['id'] == r.get('rack_model_id')), {})
        fw = (m.get('width_mm') or 600) / 1000.0
        fd = (m.get('depth_mm') or 1000) / 1000.0
        if (r.get('rotation') or 0) in (90, 270):
            fw, fd = fd, fw
        return fw, fd

    def _plan_room() -> dict | None:
        return next((r for r in cache['rooms'] or []
                     if r['id'] == state.get('filter_room')), None)

    def _plan_scale(width_m: float, length_m: float) -> float:
        """Pixels per meter: fit the room in the PLAN AREA — the middle
        pane's full-height wrap (the row is full page height like the
        tree and the props panel; _PLAN_JS measures the wrap and posts
        its height to /dcim-plan-height), minus a small padding —
        multiplied by the current ZOOM (1.0 = fit)."""
        space = app.storage.user.get('dcim-plan-height', 420) - 16
        return min(1000.0 / width_m, space / length_m, 56.0) \
            * state.get('plan_zoom', 1.0)

    async def _zoom(factor: float) -> None:
        """Zoom the room plan (1.0 = fit). factor 0 resets; the plan
        is REBUILT at the new scale — unlike Leaflet there are no tiles
        to reload, so a rebuild is instant. ASYNC: clearing the anchor
        is an awaited run_javascript — in a SYNC handler the
        coroutine is never awaited and the persistent anchor survived
        the fit button (residual translate measured)."""
        if factor == 0:
            # the fit BUTTON is the one explicit recenter: drop the
            # persistent view anchor or the rebuild would restore the
            # panned/zoomed view instead of centering the room.
            await ui.run_javascript('window.__planAnchor = null;')
        z = state.get('plan_zoom', 1.0)
        state['plan_zoom'] = 1.0 if factor == 0 else max(
            0.5, min(4.0, round(z * factor, 2)))
        room_plan_middle.refresh()  # the refreshable (was room_plan on
        # the old /dcim/racks page — renamed in the v8 merge)

    def _room_racks() -> list:
        # No room selected: NO room_id param at all (a None value is
        # sent as an EMPTY string by the client -> backend 422, which
        # propagated up through _views_sig and ABORTED _refresh_views
        # mid-flight — deselecting the room left a stale drawn plan).
        rid = state.get('filter_room')
        return _fetch('/dcim/racks',
                      **({'params': {'room_id': rid}}
                         if rid is not None else {}))

    def _room_dims_dialog(room: dict) -> None:
        """Describe/edit the room's rectangular footprint (meters) —
        a room without dimensions has no plan, nothing placeable."""
        dlg = EditDialog(t('dcim.plan.room_dims').format(name=room['name']))
        width = dlg.number(t('dcim.plan.width'),
                           room.get('width_m'), min=0.1, step=0.1,
                           required=True)
        length = dlg.number(t('dcim.plan.length'),
                            room.get('length_m'), min=0.1, step=0.1,
                            required=True)
        # ALL THREE are required (the backend RoomCreate/RoomUpdate
        # reject null dimensions): height used to be optional here and a
        # save with an empty height silently wiped it to NULL.
        height = dlg.number(t('dcim.plan.height'),
                            room.get('height_m'), min=0.1, step=0.1,
                            required=True)
        dlg.track(width, length, height)

        def _save():
            # The room can never shrink BELOW its placed racks — the
            # SAME rule as the plan's draggable edges (_room_min_extent)
            # and the same constraint the backend arbitrates (422).
            # Pre-checked here so the user gets the explanation BEFORE
            # the round-trip instead of a raw error.
            racks = [r for r in (_fetch_cached(cache, '/dcim/racks') or [])
                     if r['room_id'] == room['id']]
            min_w, min_l = _room_min_extent(
                racks, _fetch_cached(cache, '/dcim/rack-models') or [])
            if (width.value or 0) < min_w - 1e-6 \
                    or (length.value or 0) < min_l - 1e-6:
                notify(t('dcim.plan.dims_blocked')
                       .format(w=f"{min_w:.1f}", l=f"{min_l:.1f}"),
                       type='warning')
                return
            prev = {'width_m': room.get('width_m'),
                    'length_m': room.get('length_m'),
                    'height_m': room.get('height_m')}
            if _call('put', f"/dcim/rooms/{room['id']}",
                     json={'width_m': width.value,
                           'length_m': length.value,
                           'height_m': height.value}):
                push_edit('put', f"/dcim/rooms/{room['id']}", prev)
                dlg.close()
                notify(t('dcim.saved'), type='positive')

        dlg.footer(_save)
        dlg.open()

    plan_drag: dict = {'id': None}

    def _rotate_rack(r: dict) -> None:
        if not admin:
            return
        state['rack_nudge_streak'] = None  # new gesture breaks the streak
        rot = ((r.get('rotation') or 0) + 90) % 360
        _undo_prev_placement(r)
        if _call('patch', f"/dcim/racks/{r['id']}", json={'rotation': rot}):
            notify(t('dcim.plan.rack_rotated'), type='positive')
            _refresh_views()

    _SNAP_M = 0.25  # magnetic alignment threshold, in meters

    def _snap(x: float, y: float, fw: float, fd: float,
              W: float, L: float, others: list,
              snap_m: float | None = None) -> tuple:
        """Magnetic alignment: within snap_m the rack's near edge is
        pulled onto the room WALLS and the OTHER racks' edges — rows,
        columns and back-to-back sticking come for free (a candidate
        per edge pair: left-left, left-right, right-left, right-right).
        ``snap_m`` overrides _SNAP_M: the keyboard NUDGE passes a much
        SMALLER threshold (the 25cm default would absorb a 10cm fine
        step near any aligned edge — the rack could never leave the
        wall by arrow keys)."""
        threshold = _SNAP_M if snap_m is None else snap_m
        cand_x = [0.0, W - fw]   # flush against the left / right wall
        cand_y = [0.0, L - fd]
        for o in others:
            if o.get('x_m') is None or o.get('y_m') is None:
                continue
            ow, od = _footprint(o)
            ox, oy = float(o['x_m']), float(o['y_m'])
            cand_x += [ox, ox + ow, ox - fw, ox + ow - fw]
            cand_y += [oy, oy + od, oy - fd, oy + od - fd]

        def _best(v, cands):
            best_v, best_d = v, threshold
            for c in cands:
                if abs(v - c) < best_d:
                    best_v, best_d = c, abs(v - c)
            return best_v

        return _best(x, cand_x), _best(y, cand_y)

    def _apply_rack_move(rack: dict, x: float, y: float,
                         push_undo: bool = True,
                         moved_toast: bool = True,
                         snap_m: float | None = None) -> None:
        """Shared tail of every rack move (mouse drag, chip drop or a
        keyboard NUDGE): clamp inside the room, SNAP to the walls and
        the other racks' edges, optionally push the undo entry, PATCH —
        the backend arbitrates (422/409 -> error toast). ``push_undo``
        is False for the NON-FIRST nudges of a streak (one Ctrl+Z entry
        per streak, not per arrow press); ``moved_toast`` is False for
        nudges (the block moving on the plan IS the feedback — key
        repeat would shower toasts)."""
        room = _plan_room()
        if room is None or not (room.get('width_m')
                                and room.get('length_m')):
            return
        W, L = float(room['width_m']), float(room['length_m'])
        fw, fd = _footprint(rack)
        x = max(0.0, min(x, W - fw))
        y = max(0.0, min(y, L - fd))
        x, y = _snap(x, y, fw, fd, W, L,
                     [r for r in _room_racks()
                      if r['id'] != rack['id']], snap_m=snap_m)
        x = max(0.0, min(x, W - fw))
        y = max(0.0, min(y, L - fd))
        if round(x, 2) == round(float(rack.get('x_m') or 0), 2) \
                and round(y, 2) == round(float(rack.get('y_m') or 0), 2):
            return  # no actual change: nothing to PATCH or undo
        if push_undo:
            _undo_prev_placement(rack)
        if _call('patch', f"/dcim/racks/{rack['id']}",
                 json={'x_m': round(x, 2), 'y_m': round(y, 2)}):
            state['selected_rack'] = rack['id']
            persist_dcim_state(state)
            if moved_toast:
                notify(t('dcim.plan.rack_moved'), type='positive')
            _refresh_views()

    _SNAP_NUDGE_M = 0.05  # nudge alignment: small enough to never
    #                    swallow a 10 cm arrow step near an edge

    def _nudge(rack: dict, dx: float, dy: float) -> None:
        """Fine placement of the SELECTED rack: one arrow press = 10 cm
        (Shift = 1 m). Reuses the draggable path (clamp/PATCH), so the
        backend still arbitrates overlaps; the snap threshold is much
        smaller than for drags. Consecutive nudges of the SAME rack
        coalesce into ONE Ctrl+Z entry — any other action (drag, drop,
        rotation) breaks the streak."""
        fresh = state.get('rack_nudge_streak') != rack['id']
        state['rack_nudge_streak'] = rack['id']
        _apply_rack_move(rack,
                         (float(rack.get('x_m') or 0)) + dx,
                         (float(rack.get('y_m') or 0)) + dy,
                         push_undo=fresh, moved_toast=False,
                         snap_m=_SNAP_NUDGE_M)

    def _nudge_selected(dx: float, dy: float) -> None:
        rid = state.get('selected_rack')
        if rid is None:
            return
        # Fresh rack dict each call (STACK of arrows must move
        # cumulatively, not restart from the first stale position).
        rack = next((r for r in _room_racks() if r['id'] == rid), None)
        if rack is not None:
            _nudge(rack, dx, dy)

    async def _rack_mouseup() -> None:
        """Mouse drag of a rack block ended: the JS carried the LIVE
        position (meters, top-left corner) — the same path applies the
        snap/undo/PATCH."""
        info = await ui.run_javascript('window.__planMove')
        if not info or not info.get('id'):
            return
        state['rack_nudge_streak'] = None
        rack = next((r for r in _room_racks()
                     if r['id'] == info['id']), None)
        if rack is None:
            return
        _apply_rack_move(rack, float(info['x']), float(info['y']))

    async def _plan_drop() -> None:
        """HTML5 drop of an UNPLACED-rack CHIP onto the plan: the
        footprint is CENTERED under the cursor. (Placed blocks use the
        mouse-drag path — an HTML5 drag never emits mousemove, so no
        live tracking would be possible during it.)"""
        pos = await ui.run_javascript('window.__planEvt')
        if not pos or plan_drag['id'] is None:
            return
        rid = plan_drag['id']
        plan_drag['id'] = None
        state['rack_nudge_streak'] = None  # new gesture breaks the streak
        room = _plan_room()
        rack = next((r for r in _room_racks() if r['id'] == rid), None)
        if room is None or rack is None \
                or not (room.get('width_m') and room.get('length_m')):
            return
        scale = _plan_scale(float(room['width_m']),
                            float(room['length_m']))
        fw, fd = _footprint(rack)
        _apply_rack_move(rack, pos['x'] / scale - fw / 2,
                         pos['y'] / scale - fd / 2)

    async def _plan_contextmenu() -> None:
        """Right-click on the plan: add a rack PRE-POSITIONED at the
        clicked spot (backend validates the final placement)."""
        if not admin:
            return
        pos = await ui.run_javascript('window.__planEvt')
        if not pos:
            return
        room = _plan_room()
        if room is None or not (room.get('width_m') and room.get('length_m')):
            return
        scale = _plan_scale(float(room['width_m']), float(room['length_m']))
        _add_rack_dialog(coords=(round(pos['x'] / scale, 2),
                                 round(pos['y'] / scale, 2)))

    def _views_sig() -> tuple:
        """Everything the plan + tree display: if nothing changed
        since the last render, a refresh would only FLASH (a local
        refresh is always followed by the SSE refresh of the same
        data — the double render the user saw)."""
        room = _plan_room()
        return (
            (room or {}).get('width_m'), (room or {}).get('length_m'),
            (room or {}).get('height_m'),
            (room or {}).get('name'),
            tuple((r['id'], r.get('x_m'), r.get('y_m'),
                   r.get('rotation'), r.get('status'), r.get('name'),
                   r.get('owner_type'), r.get('owner_tenant_id'),
                   r.get('acquisition_cost'))
                  for r in _room_racks()),
            state.get('filter_room'), state.get('selected_rack'),
            # device placements: the tree glyph dot (empty/occupied)
            # must follow assignments — without this fingerprint an
            # SSE refresh found the signature unchanged and skipped.
            tuple(sorted((d['id'], d.get('rack_id'))
                         for d in _fetch_cached(cache,
                                             '/dcim/devices') or [])),
            state.get('plan_zoom'),
            tuple(sorted(state.get('tree_collapsed') or ())),
            app.storage.user.get('dcim-plan-height'),
        )

    def _refresh_views() -> None:
        """Plan + tree refresh, SIGNATURE-GUARDED: identical data
        renders nothing (the SSE event that follows a local change
        carries the same state — rebuilding twice made the plan flash
        old-then-new)."""
        sig = _views_sig()
        if sig == state.get('views_sig'):
            return
        state['views_sig'] = sig
        room_plan_middle.refresh()
        if refresh_others is not None:
            refresh_others()

    def _select_room(rid) -> None:
        """The room drives the plan and filters the table (toggle)."""
        state['filter_room'] = rid
        state['selected_rack'] = None
        persist_dcim_state(state)
        if rid is not None:
            room = next((r for r in cache['rooms'] or []
                         if r['id'] == rid), None)
            if room is not None:
                # a selected room is always VISIBLE in the tree
                state['tree_collapsed'].discard(
                    f"site-{room['site_id']}")
        _keep_scroll()
        _refresh_views()

    def _select_rack(rid) -> None:
        """Bidirectional plan ↔ tree ↔ table selection."""
        state['selected_rack'] = rid
        _keep_scroll()
        persist_dcim_state(state)
        _refresh_views()

    async def _plan_bg_click() -> None:
        """Click on the room's EMPTY space (the canvas background):
        the ROOM becomes the selected object — the rack selection
        is dropped and the property panel falls back to the room
        card. It must NEVER deselect the ROOM itself (the room is
        deselected by re-clicking its row in the tree, the table
        toggle). The click's real target is read from the DOM flag
        `__planClickOnBlock` — set FRESH by a capture listener on
        every click — so a click on a RACK never deselects it and
        NiceGUI's re-delivered events cannot leave a stale flag."""
        on_block = await ui.run_javascript(
            'window.__planClickOnBlock === true')
        if on_block:
            return  # the click landed on a rack block, not the room
        if state.get('selected_rack') is not None:
            _select_rack(None)


    async def _refit() -> None:
        """Re-fit after a resize: _PLAN_JS clicks the hidden .plan-refit
        button when the measured plan-area height changed and the user is
        at fit zoom (label 100%). The stored height is part of the views
        signature, so _refresh_views() re-renders at the new fit scale."""
        if state.get('plan_zoom', 1.0) == 1.0:
            _refresh_views()

    async def _commit_zoom() -> None:
        """The wheel zoom lives CLIENT-side (instant, cursor-anchored,
        like Leaflet — see _PLAN_JS); the client commits the final
        value here once the gesture ends: ONE rebuild rendered at
        exactly the zoom the user already sees — no visual change."""
        z = await ui.run_javascript('window.__planZ')
        if z is None:
            return
        z = max(0.5, min(4.0, round(float(z), 2)))
        if z == state.get('plan_zoom', 1.0):
            return
        state['plan_zoom'] = z
        _refresh_views()

    async def _edge_resized() -> None:
        """A room edge (any of the 4 sides) has been dragged: resize
        the room. Right/bottom change width/length only; LEFT/TOP move
        the room's ORIGIN — every placed rack shifts with it so it
        stays physically where it is (x/y relative to the top-left).
        The room can never shrink BELOW its placed racks: the clamp is
        the SHARED rule (_room_min_extent, cf. common.py) — the backend
        arbitrates the very same constraint on every resize path."""
        info = await ui.run_javascript('window.__planEdge')
        if not info:
            return
        room = _plan_room()
        if room is None:
            return
        placed = [r for r in _room_racks()
                  if r.get('x_m') is not None and r.get('y_m') is not None]
        min_w, min_l = _room_min_extent(placed,
                                        cache['rack_models'] or [])
        ek, m = info.get('edge'), info['m']
        shift = 0.0
        if ek == 'right':
            key, val = 'width_m', max(m, min_w)
        elif ek == 'left':
            old = float(room.get('width_m') or 0)
            near = min((float(r['x_m']) for r in placed), default=0.0)
            key, val = 'width_m', max(m, max(1.0, old - near))
            shift = val - old
        elif ek == 'bottom':
            key, val = 'length_m', max(m, min_l)
        else:  # top
            old = float(room.get('length_m') or 0)
            near = min((float(r['y_m']) for r in placed), default=0.0)
            key, val = 'length_m', max(m, max(1.0, old - near))
            shift = val - old
        val = round(min(val, 200.0), 1)
        if abs(val - float(room.get(key) or 0)) < 0.05 \
                and abs(shift) < 0.05:
            _refresh_views()  # unchanged: revert the live preview
            return
        # Single ATOMIC PUT: on a left/top (origin) move the server
        # shifts every placed rack by the room's own delta IN THE SAME
        # transaction and validates the shifted geometry — the old
        # two-step (PUT the room, then PATCH each rack) made the
        # contains-racks arbitration run PRE-shift and reject legal
        # moves with a raw English 422.
        old_val = float(room.get(key) or 0)
        payload = {key: val}
        if abs(shift) >= 0.05:
            payload['shift_placed_racks'] = True
        if not _call('put', f"/dcim/rooms/{room['id']}",
                    json=payload):
            _refresh_views()  # revert the live preview to the truth
            return
        # undo: replay the old dimension; when the origin moved, the
        # server shifted the placed racks — replay with the same flag
        # so they shift back in the same transaction.
        undo_json = {key: old_val}
        if abs(shift) >= 0.05:
            undo_json['shift_placed_racks'] = True
        push_edit('put', f"/dcim/rooms/{room['id']}", undo_json)
        # The plan reads the room from cache['rooms']: patch it NOW so
        # the local refresh renders the NEW size (the cache reload
        # only happens with the SSE round trip).
        room[key] = val
        notify(t('dcim.plan.room_resized'), type='positive')
        _refresh_views()

    def _undo_prev_placement(r: dict) -> None:
        """Ctrl+Z entry for a MOVE/ROTATION: replay the placement
        captured BEFORE the change (null coords = back to unplaced)."""
        push({'op': 'patch', 'path': f"/dcim/racks/{r['id']}",
              'json': {'x_m': r.get('x_m'), 'y_m': r.get('y_m'),
                       'rotation': r.get('rotation')},
              'msg': 'dcim.map.move_undone', 'label': r['name']})

    def _undo_last() -> None:
        """Ctrl+Z: revert the LAST completed action (repeatable, one
        press per undone change)."""
        undo_last()
        _refresh_views()


    @ui.refreshable
    def room_plan_middle() -> None:
        """Refreshable wrapper: renders the plan inside a REAL host div
        (the refreshable container itself is virtual — <slot></slot> —
        so it cannot carry a style). The host is a flex column filling
        the .plan-space middle column, so the plan wrap (flex:1 1 auto)
        takes the FULL page height like the tree table and the props
        panel."""
        with ui.element('div').classes('room-plan-host').style(
                'flex:1 1 auto;min-height:0;width:100%;'
                'display:flex;flex-direction:column;'):
            _room_plan_body()

    def _room_plan_body() -> None:
        """The 2D room-plan PANE (middle column of the host page): same
        canvas, rack blocks, guides, zoom and edge-drag as the former
        /dcim/racks page — WITHOUT the tree and property panel, which
        the host page owns."""
        room = _plan_room()
        if room is None or not (room.get('width_m') and room.get('length_m')):
            with ui.row().classes('items-center gap-2 mb-2 w-full'):
                ui_kit.icon('grid_on', size='0.9rem').classes('text-muted')
                ui.label(t('dcim.plan.title')).classes('card-title')
            with ui.element('div').classes('room-plan-wrap plan-space').style(
                    'flex:1 1 auto;min-height:0;min-width:0;display:flex;'
                    'align-items:center;justify-content:center;'
                    'border:1px dashed var(--border);border-radius:6px;'):
                ui.label(t('dcim.tree2.no_room') if room is None else
                         t('dcim.plan.no_dims').format(name=room['name'])) \
                    .classes('text-sm text-muted')
            return
        W, L = float(room['width_m']), float(room['length_m'])
        scale = _plan_scale(W, L)
        pw, ph = round(W * scale), round(L * scale)
        racks = _room_racks()
        placed = [r for r in racks if r.get('x_m') is not None
                  and r.get('y_m') is not None]
        unplaced = [r for r in racks if r.get('x_m') is None
                    or r.get('y_m') is None]
        # Power indicators on the plan: which racks of this room have a
        # rear PDU (one devices call, cached), and the room's electrical
        # sources (A/B) for the room-level badge.
        _devices = _fetch_cached(cache, '/dcim/devices') or []
        pdu_rack_ids = {d['rack_id'] for d in _devices
                        if d.get('face') == 'rear' and d.get('rack_id')}
        room_srcs = _fetch('/dcim/room-power-sources',
                           params={'room_id': room['id']}) or []
        # The card fills the .room-plan-host flex column; the plan wrap
        # (flex:1 1 auto;min-height:0) then takes the FULL remaining
        # height like the tree table and the props panel.
        with ui.element('div').classes('card w-full p-4').style(
                'flex:1 1 auto;min-height:0;'
                'display:flex;flex-direction:column;'):
            with ui.row().classes(
                    'items-center justify-between w-full mb-2 gap-2'):
                with ui.row().classes('items-center gap-2'):
                    ui_kit.icon('grid_on', size='0.9rem').classes('text-muted')
                    ui.label(f"{room['name']} — {W:g} m × {L:g} m") \
                        .classes('card-title')
                with ui.row().classes('items-center gap-1'):
                    ui_kit.button(icon='remove', on_click=lambda: _zoom(1 / 1.25)) \
                        .props('flat dense round').tooltip(t('dcim.plan.zoom_out'))
                    ui.label(f"{int(state.get('plan_zoom', 1.0) * 100)}%") \
                        .classes('text-xs text-muted plan-zoom-label') \
                        .style('min-width:38px;text-align:center;')
                    ui_kit.button(icon='add', on_click=lambda: _zoom(1.25)) \
                        .props('flat dense round').tooltip(t('dcim.plan.zoom_in'))
                    if state.get('plan_zoom', 1.0) != 1.0:
                        ui_kit.button(icon='fit_screen', on_click=lambda: _zoom(0)) \
                            .props('flat dense round') \
                            .tooltip(t('dcim.plan.zoom_fit'))
                with ui.row().classes('items-center gap-2'):
                    if unplaced:
                        ui.label(t('dcim.plan.unplaced')
                                 .format(n=len(unplaced))) \
                            .classes('text-xs text-muted')
                    if admin:
                        # Fine-placement pad: a PLAN gesture (immediate
                        # save, unlike the descriptive panel form), so
                        # it lives with the plan controls — visible
                        # only while a rack is selected.
                        if state.get('selected_rack') is not None:
                            with ui.element('div').style(
                                    'display:flex;align-items:center;'
                                    'gap:2px;'):
                                for _icon, _dx, _dy in (
                                        ('keyboard_arrow_up', 0, -1),
                                        ('keyboard_arrow_left', -1, 0),
                                        ('keyboard_arrow_right', 1, 0),
                                        ('keyboard_arrow_down', 0, 1)):
                                    ui_kit.button(icon=_icon) \
                                        .props('flat dense round size=10px') \
                                        .on_click(lambda _e, dx=_dx, dy=_dy:
                                                  _nudge_selected(
                                                      dx * state.get(
                                                          'nudge_pad_step',
                                                          0.1),
                                                      dy * state.get(
                                                          'nudge_pad_step',
                                                          0.1))) \
                                        .tooltip(t('dcim.plan.nudge_hint'))
                                def _set_step(e) -> None:
                                    state['nudge_pad_step'] = \
                                        float(e.value or 0.1)
                                ui.toggle({0.1: '10 cm', 1.0: '1 m'},
                                          value=state.get('nudge_pad_step',
                                                          0.1),
                                          on_change=_set_step) \
                                    .props('dense no-caps unelevated'
                                           ' size=sm') \
                                    .tooltip(t('dcim.plan.nudge_step_hint'))
                        # Add rack: ABOVE the property panel (the
                        # header's right end sits over the panel).
                        ui_kit.button(t('dcim.rack.add'), icon='add',
                                  on_click=lambda _e:
                                      _add_rack_dialog()) \
                            .props('no-caps') \
                            .classes('button button-primary')
            # PLAN SPACE (same UX as the sites map): a resizable
            # area (corner handle, height persisted per user) hosting
            # the room RECTANGLE (white canvas) centered in it; at
            # zoom the room exceeds the space and scrolls inside it.
            with ui.element('div').classes('room-plan-wrap plan-space') \
                    .style(f'position:relative;flex:1 1 auto;'
                           f'min-height:0;min-width:0;'
                           f'background:var(--faint);'
                           f'border-radius:6px;overflow:hidden;'):
                scroll = ui.element('div').classes('room-plan-scroll') \
                    .style('overflow:auto;width:100%;height:100%;'
                           'display:flex;')
                with scroll:
                    # margin:auto centers WITHOUT the flex-clipping
                    # bug; the CSS custom properties feed the JS edge
                    # drag (scale + current room size in meters).
                    canvas = ui.element('div') \
                        .classes('room-plan-canvas') \
                        .style(f'position:relative;width:{pw}px;'
                               f'height:{ph}px;background:#fff;'
                               f'border:1px solid var(--border);'
                               f'border-radius:6px;margin:auto;'
                               f'flex-shrink:0;'
                               f'--plan-scale:{scale:.4f};'
                               f'--plan-w:{W:g};--plan-l:{L:g};'
                               f'--plan-zoom:'
                               f'{state.get("plan_zoom", 1.0):.4f};'
                               'box-shadow:0 1px 3px rgba(0,0,0,.08);')
                # Wheel zoom is CLIENT-side (_PLAN_JS): this hidden
                # button is its commit channel — one rebuild after
                # the gesture, at the exact zoom already displayed.
                ui_kit.button(on_click=_commit_zoom) \
                    .classes('plan-zoom-commit').style('display:none')
                # Resize re-fit channel (clicked by _PLAN_JS when the
                # measured plan area changed at fit zoom).
                ui_kit.button(on_click=_refit) \
                    .classes('plan-refit').style('display:none')
                if admin:
                    # Room EDGES, ALL FOUR SIDES: drag to resize the
                    # room (live size badge client-side; the JS carries
                    # the edge in the class — plain-div data-* props
                    # are not reliably rendered by NiceGUI).
                    with canvas:
                        _edge_css = {
                            'right': 'top:0;bottom:0;right:0;'
                                     'width:7px;cursor:ew-resize;',
                            'left': 'top:0;bottom:0;left:0;'
                                    'width:7px;cursor:ew-resize;',
                            'bottom': 'left:0;right:0;bottom:0;'
                                      'height:7px;cursor:ns-resize;',
                            'top': 'left:0;right:0;top:0;'
                                   'height:7px;cursor:ns-resize;',
                        }
                        for _ek, _css in _edge_css.items():
                            _edge = ui.element('div') \
                                .classes(f'room-edge room-edge-{_ek}') \
                                .style('position:absolute;z-index:5;'
                                       + _css) \
                                .tooltip(t('dcim.plan.edge_hint'))
                            _edge.on('mouseup', _edge_resized)
            with canvas:
                # Meter grid as a background SVG (5 m when the room
                # is too large for 1 m to stay readable).
                step = 1.0 if scale >= 18 else 5.0
                lines = []
                v = step
                while v < W:
                    lines.append(f'<line x1="{v * scale:.1f}" y1="0" '
                                 f'x2="{v * scale:.1f}" y2="{ph}"/>')
                    v += step
                u = step
                while u < L:
                    lines.append(f'<line x1="0" y1="{u * scale:.1f}" '
                                 f'x2="{pw}" y2="{u * scale:.1f}"/>')
                    u += step
                ui.html('<svg xmlns="http://www.w3.org/2000/svg" '
                        f'width="{pw}" height="{ph}" '
                        'style="position:absolute;inset:0;">'
                        '<g stroke="#e4e4e7" stroke-width="0.5" '
                        'stroke-dasharray="3 3" opacity="0.7">'
                        + ''.join(lines) + '</g></svg>')
                with canvas:
                    if room_srcs:
                        # room HAS electrical sources: GREEN circular bolt
                        # badge in the top-right corner of the room rectangle
                        _labels = ', '.join(
                            f"{x.get('label') or x['side']} ({x['side']})"
                            for x in room_srcs)
                        ui_kit.tag(ui_kit.icon('bolt', size='1.05rem'),
                                   testid='plan-room-power') \
                            .style('position:absolute;top:4px;right:4px;'
                                   'z-index:4;color:#15803d;'
                                   'background:#dcfce7;border-radius:50%;'
                                   'width:26px;height:26px;'
                                   'display:flex;align-items:center;'
                                   'justify-content:center;'
                                   'pointer-events:none;') \
                            .tooltip(t('dcim.col.power_sources') + ': '
                                     + _labels)
                    else:
                        # NO source: crossed bolt on a RED circle
                        ui_kit.tag(ui_kit.icon('flash_off', size='1.05rem'),
                                   testid='plan-room-no-power') \
                            .style('position:absolute;top:4px;right:4px;'
                                   'z-index:4;color:#b91c1c;'
                                   'background:#fee2e2;border-radius:50%;'
                                   'width:26px;height:26px;'
                                   'display:flex;align-items:center;'
                                   'justify-content:center;'
                                   'pointer-events:none;') \
                            .tooltip(t('dcim.plan.no_room_source'))
                for r in placed:
                    fw, fd = _footprint(r)
                    x, y = float(r['x_m']) * scale, float(r['y_m']) * scale
                    w, h = fw * scale, fd * scale
                    sel = state.get('selected_rack') == r['id']
                    bg, border = _RACK_STATUS_COLORS.get(
                        r['status'], _RACK_STATUS_COLORS['active'])
                    rot = r.get('rotation') or 0
                    with ui.element('div') \
                        .classes('room-plan-block'
                                 + (' room-plan-sel' if sel else '')
                                 + (' room-plan-admin' if sel and admin
                                    else '')) \
                        .style(f'position:absolute;left:{x:.1f}px;'
                               f'top:{y:.1f}px;width:{w:.1f}px;'
                               f'height:{h:.1f}px;background:{bg};'
                               f'--plan-id:{r["id"]};'
                               f'--plan-fw:{fw};--plan-fd:{fd};'
                               f'border:2px solid {border};'
                               f'border-radius:4px;overflow:hidden;'
                               'display:flex;align-items:center;'
                               'justify-content:center;'
                               + ('box-shadow:0 0 0 3px rgba(59,130,246,.5);'
                                  'z-index:2;' if sel else '')
                               + ('cursor:grab;user-select:none;'
                                  if admin else 'cursor:pointer;')) as blk:
                        # Front-face marker (rotation 0 = front south).
                        fcss = {0: 'bottom:0;left:0;right:0;height:4px;',
                                180: 'top:0;left:0;right:0;height:4px;',
                                90: 'left:0;top:0;bottom:0;width:4px;',
                                270: 'right:0;top:0;bottom:0;width:4px;'}[rot]
                        ui.element('div').style(
                            f'position:absolute;{fcss}background:{border};')
                        ui.label(r['name']).classes('text-xs') \
                            .style('white-space:nowrap;overflow:hidden;'
                                   'text-overflow:ellipsis;max-width:95%;'
                                   'font-weight:500;pointer-events:none;')
                        if w >= 18:
                            # power state in the block's corner — only once
                            # the block is wide enough at the current zoom
                            # (re-evaluated on each rebuild, i.e. after each
                            # committed zoom gesture). GREEN circle when
                            # powered, RED circle with a crossed bolt when
                            # not; both carry a tooltip.
                            if r['id'] in pdu_rack_ids:
                                if room_srcs:
                                    # room fed + PDU: the "all good" GREEN
                                    _ptid = f"plan-pdu-{r['id']}"
                                    _pc, _pb = '#15803d', '#dcfce7'
                                    _ptip = t('dcim.plan.rack_has_pdu')
                                else:
                                    # PDU present but the room has no live
                                    # source: AMBER bolt, not the green one
                                    _ptid = f"plan-pdu-warn-{r['id']}"
                                    _pc, _pb = '#b45309', '#fef3c7'
                                    _ptip = t('dcim.plan.rack_pdu_no_room_source')
                                ui_kit.tag(ui_kit.icon('bolt', size='0.8rem'),
                                           testid=_ptid) \
                                    .style('position:absolute;top:1px;right:1px;'
                                           f'color:{_pc};background:{_pb};'
                                           'border-radius:50%;width:18px;'
                                           'height:18px;display:flex;'
                                           'align-items:center;'
                                           'justify-content:center;'
                                           'pointer-events:none;') \
                                    .tooltip(_ptip)
                            else:
                                ui_kit.tag(ui_kit.icon('flash_off',
                                                     size='0.8rem'),
                                           testid=f"plan-no-pdu-{r['id']}") \
                                    .style('position:absolute;top:1px;right:1px;'
                                           'color:#b91c1c;background:#fee2e2;'
                                           'border-radius:50%;width:18px;'
                                           'height:18px;display:flex;'
                                           'align-items:center;'
                                           'justify-content:center;'
                                           'pointer-events:none;') \
                                    .tooltip(t('dcim.plan.rack_no_pdu'))
                    blk.on('click', lambda _e, _r=r:
                            _select_rack(_r['id']))
                    blk.on('dblclick', lambda _e, _r=r: _rotate_rack(_r))
                    blk.tooltip(t('dcim.plan.rotate_hint'))
                    if admin:
                        # Mouse drag (not HTML5 DnD): an HTML5 drag
                        # never emits mousemove, so the live distance
                        # guides would be impossible.
                        blk.on('mouseup', _rack_mouseup)
            # Distance guides: the selected rack's gap to each wall.
            sel_rack = next((r for r in placed
                             if r['id'] == state.get('selected_rack')), None)
            if sel_rack is not None:
                fw, fd = _footprint(sel_rack)
                sx, sy = float(sel_rack['x_m']), float(sel_rack['y_m'])
                mx, my = (sx + fw / 2) * scale, (sy + fd / 2) * scale
                rx = (sx + fw) * scale
                by = (sy + fd) * scale

                glines = []
                gtexts = []

                def _guide(x1, y1, x2, y2, label, tx, ty):
                    glines.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" '
                                  f'x2="{x2:.1f}" y2="{y2:.1f}"/>')
                    gtexts.append(f'<text x="{tx:.1f}" y="{ty:.1f}" '
                                  f'text-anchor="middle">{label}</text>')

                _guide(0, my, sx * scale, my, f'{sx:.2f} m',
                       sx * scale / 2, my - 6)
                _guide(rx, my, pw, my, f'{W - sx - fw:.2f} m',
                       (rx + pw) / 2, my - 6)
                _guide(mx, 0, mx, sy * scale, f'{sy:.2f} m',
                       mx - 14, sy * scale / 2)
                _guide(mx, by, mx, ph, f'{L - sy - fd:.2f} m',
                       mx - 14, (by + ph) / 2)
                with canvas:
                    ui.html('<svg xmlns="http://www.w3.org/2000/svg" '
                            f'width="{pw}" height="{ph}" '
                            'style="position:absolute;inset:0;'
                            'pointer-events:none;z-index:3;">'
                            '<g stroke="#3b82f6" stroke-width="1" '
                            'stroke-dasharray="4 4">'
                            + ''.join(glines)
                            + '</g><g fill="#3b82f6" font-size="10">'
                            + ''.join(gtexts) + '</g></svg>')
            canvas.on('contextmenu', _plan_contextmenu)
            canvas.on('drop', _plan_drop)
            canvas.on('click', _plan_bg_click)
            if admin:
                ui.label(t('dcim.plan.drag_hint')) \
                    .classes('text-xs text-muted mt-2')
                if unplaced:
                    with ui.row().classes(
                            'items-center gap-2 mt-1 flex-wrap'):
                        for r in unplaced:
                            chip = ui.element('div') \
                                .style('border:1px solid var(--border);'
                                       'padding:2px 8px;'
                                       'background:var(--faint);'
                                       'border-radius:4px;cursor:grab;') \
                                .tooltip(t('dcim.plan.unplaced_hint'))
                            with chip:
                                ui.label(r['name']).classes('text-xs')
                            chip.props('draggable') \
                                .style('user-select:none;')
                            chip.on('dragstart', lambda _e, _r=r:
                                    plan_drag.update(id=_r['id']))


    def _props_row(label: str, value: str) -> None:
        """Compact read-only summary row (label left, value right)."""
        with ui.row().classes('w-full justify-between items-center'):
            ui.label(label).classes('text-xs text-muted')
            ui.label(value).classes('text-xs') \
                .style('font-weight:500;text-align:right;')

    def _summary_card(rows: list, testid: str | None = None) -> None:
        """The property panel's read-only summary block (faint box,
        one _props_row per entry) — shared by the rack and room
        cards so the look cannot drift apart."""
        with ui_kit.tag(ui.element('div'), testid=testid).style(
                'background:var(--faint);border-radius:6px;'
                'padding:8px 10px;margin:10px 0;'
                'display:flex;flex-direction:column;gap:4px;') \
                .classes('w-full'):
            for label, value in rows:
                _props_row(label, value)

    def _rack_props_card(rack: dict) -> None:
        """Selected-rack properties in the right panel as VERTICAL TABS:
        'Baie' (info) = placement summary + editable descriptive fields —
        the max power is NOT an input there anymore, only read-only in
        the summary; 'Électricité' (power) = feeds A/B + room sources,
        rack max power (editable HERE), PDU add/remove, connections
        (shared rack_power_tab)."""
        from views.dcim.rack_view import _add_pdu_dialog
        # NOT cache['rack_models']: that key is lazily loaded per page and
        # is absent on /dcim/sites — the card must fetch its own model.
        model = next((m for m in
                      (_fetch_cached(cache, '/dcim/rack-models') or [])
                      if m['id'] == rack['rack_model_id']), None)
        room = next((r for r in cache['rooms'] or []
                     if r['id'] == rack['room_id']), None)
        # the active tab survives the props panel's refreshes: keep it in
        # the page state and use it as the initial value on rebuild
        state.setdefault('rack_props_tab', 'info')
        with ui.column().classes('w-full gap-1'):
            with ui_kit.tabs(testid='rack-props-tabs').classes(
                    'w-full tabs-bar').on_value_change(
                    lambda e: state.update(rack_props_tab=e.value)) as _tabs:
                ui_kit.tab('info', label=t('dcim.rack.tab.info'),
                           icon='info', testid='rack-tab-info')
                ui_kit.tab('power', label=t('dcim.rack.tab.power'),
                           icon='bolt', testid='rack-tab-power')
            with ui.tab_panels(_tabs,
                               value=state.get('rack_props_tab', 'info')) \
                    .classes('w-full'):
                with ui.tab_panel('info'):
                    with ui.row().classes(
                            'w-full items-center justify-between'):
                        ui.label(rack['name']).classes('card-title')
                        # v8.x: NO "assign equipment" button here anymore —
                        # the rack view (elevations + hardware catalog)
                        # lives in the middle pane's 'equip' mode.
                    x, y = rack.get('x_m'), rack.get('y_m')
                    # HARDWARE identity of the rack (model type, U count,
                    # dimensions) lives in the SUMMARY — the budget
                    # (acquisition cost) is handled elsewhere, it is
                    # deliberately NOT in this panel anymore.
                    dims = '—'
                    if model and model.get('width_mm') and model.get('depth_mm'):
                        h_mm = round((model['u_size'] or 0) * 44.45)
                        dims = (f"{model['width_mm']} × {model['depth_mm']}"
                                f" × {h_mm} mm")
                    _summary_card([
                        (t('dcim.select.rack_model'),
                         f"{model['brand']} {model['model_name']}"
                         if model else '—'),
                        (t('dcim.col.usize'),
                         f"{model['u_size']}U" if model else '—'),
                        (t('dcim.col.dims'), dims),
                        (t('dcim.col.room'), room['name'] if room else '—'),
                        (t('dcim.col.site'),
                         _site_label(room['site_id']) if room else '—'),
                        (t('dcim.col.x_m'),
                         f'{x:.2f} · {y:.2f} m'
                         if x is not None and y is not None else '—'),
                        # SPATIAL properties are READ-ONLY here (the plan
                        # edits them with an immediate save — drag,
                        # double-click, arrows; the form only carries
                        # descriptive fields).
                        (t('dcim.col.rotation'),
                         f"{rack.get('rotation') or 0}°"),
                        # max power: READ-ONLY here — the editable field
                        # lives in the 'Électricité' tab
                        (t('dcim.col.max_power_w'),
                         f"{rack['max_power_w']:g} W"
                         if rack.get('max_power_w') is not None else '—'),
                        (t('dcim.rack.devices'),
                         str(len(_fetch_cached(cache, '/dcim/devices',
                                        params={'rack_id': rack['id']})
                                     or []))),
                    ])

                    ui.label(t('dcim.col.name')).classes('field-label')
                    name = ui_kit.input(value=rack['name']) \
                        .props('outlined dense').classes('w-full')
                    ui.label(t('dcim.col.status')).classes('field-label')
                    status = ui_kit.select(
                        ['active', 'reserved', 'decommissioned', 'zrr'],
                        value=rack['status']) \
                        .props('outlined dense').classes('w-full')
                    ui.label(t('dcim.col.owner')).classes('field-label')
                    owner = ui_kit.select(
                        {'operator': t('dcim.owner.operator'),
                         'tenant': t('dcim.owner.tenant')},
                        value=rack.get('owner_type', 'operator')) \
                        .props('outlined dense').classes('w-full')
                    ui.label(t('dcim.col.tenant_id')).classes('field-label')
                    tenant_id = ui.number(value=rack.get('owner_tenant_id')) \
                        .props('outlined dense').classes('w-full')

                    _init = {'name': rack['name'],
                             'status': rack['status'],
                             'owner': rack.get('owner_type', 'operator'),
                             'tenant': rack.get('owner_tenant_id')}

                    def _sync() -> None:
                        dirty = (
                            name.value != _init['name']
                            or status.value != _init['status']
                            or owner.value != _init['owner']
                            or tenant_id.value != _init['tenant'])
                        (save_btn.enable if dirty else save_btn.disable)()

                    def _save() -> None:
                        # No acquisition_cost and no max_power_w here on
                        # purpose: budget lives elsewhere, power lives in
                        # the 'Électricité' tab; RackUpdate is
                        # exclude_unset so untouched fields stay as-is.
                        payload = {'name': name.value,
                                   'status': status.value,
                                   'owner_type': owner.value,
                                   'owner_tenant_id': int(tenant_id.value)
                                   if owner.value == 'tenant' else None}
                        if _call('patch', f"/dcim/racks/{rack['id']}",
                                 json=payload):
                            notify(t('dcim.saved'), type='positive')
                            push_edit('patch', f"/dcim/racks/{rack['id']}", {
                                'name': _init['name'],
                                'status': _init['status'],
                                'owner_type': _init['owner'],
                                'owner_tenant_id': _init['tenant']})
                            _refresh_views()

                    async def _do_delete() -> None:
                        await _delete_rack_flow(rack)

                    with ui.element('div').classes(
                            'card-footer justify-between' if admin
                            else 'card-footer justify-end'):
                        if admin:
                            ui_kit.button(t('dcim.delete'), icon='delete',
                                          on_click=_do_delete) \
                                .props('no-caps outline color=negative') \
                                .classes('button button-ghost')
                        save_btn = ui_kit.button(t('common.save'), icon='save',
                                                 on_click=_save) \
                            .props('no-caps') \
                            .classes('button button-primary')
                        save_btn.disable()
                        if not admin:
                            for c in (name, status, owner, tenant_id):
                                c.disable()
                            save_btn.set_visibility(False)
                    for c in (name, status, owner, tenant_id):
                        c.on_value_change(lambda _e: _sync())
                with ui.tab_panel('power'):
                    rack_power_tab(rack, admin, cache, _refresh_views,
                                   _add_pdu_dialog)

    def _room_props_card(room: dict) -> None:
        """Selected-room properties (no rack selected) as HORIZONTAL TABS:
        'Salle' (info) = summary + stocks + editable name/address,
        'Électricité' (power) = the room's power sources A/B
        (_room_sources_card)."""
        state.setdefault('room_props_tab', 'info')
        with ui.column().classes('w-full gap-1'):
            with ui_kit.tabs(testid='room-props-tabs').classes(
                    'w-full tabs-bar').on_value_change(
                    lambda e: state.update(room_props_tab=e.value)) as _tabs:
                ui_kit.tab('info', label=t('dcim.room.tab.info'),
                           icon='info', testid='room-tab-info')
                ui_kit.tab('power', label=t('dcim.room.tab.power'),
                           icon='bolt', testid='room-tab-power')
            with ui.tab_panels(_tabs,
                               value=state.get('room_props_tab', 'info')) \
                    .classes('w-full'):
                with ui.tab_panel('info'):
                    ui.label(room['name']).classes('card-title')
                    _summary_card(
                        room_summary_rows(room, _site_label(room['site_id']),
                                          len(_room_racks())),
                        testid='room-summary')
                    # Named stocks attached to this room (admin can
                    # add/delete) — part of the room's INFO tab
                    _stocks_section(cache, room, admin,
                                    on_change=_refresh_views)

                    ui.label(t('dcim.col.name')).classes('field-label')
                    name = ui_kit.input(value=room['name']) \
                        .props('outlined dense').classes('w-full')
                    # The ADDRESS lives on the room (v8.24) — shown here
                    # too, so a room selected from the tree shows the same
                    # properties as in map mode (the map move also
                    # refreshes it by reverse geocoding).
                    ui.label(t('dcim.col.address')).classes('field-label')
                    address = ui.textarea(value=room.get('address') or '') \
                        .props('outlined dense autogrow') \
                        .classes('w-full address-area')
                    # pastel-orange + tooltip when the address geocodes far
                    # from the room's pin (async, cached geocode)
                    asyncio.create_task(mark_address_mismatch(address, room))
                    if admin:
                        # SPATIAL properties never ride the buffered form:
                        # the dedicated dimensions dialog (explicit
                        # resize) and the plan's draggable edges own them,
                        # with an immediate save.
                        ui_kit.button(t('dcim.plan.edit_dims'),
                                      icon='straighten',
                                      on_click=lambda: _room_dims_dialog(room)) \
                            .props('no-caps outline') \
                            .classes('button button-secondary w-full')

                    _init = {'name': room['name'],
                             'address': room.get('address') or ''}

                    def _sync() -> None:
                        dirty = (
                            name.value != _init['name']
                            or (address.value or '') != _init['address'])
                        (save_btn.enable if dirty else save_btn.disable)()

                    def _save() -> None:
                        payload = {'name': name.value,
                                   'address': (address.value or '').strip()
                                   or None}
                        if _call('put', f"/dcim/rooms/{room['id']}",
                                 json=payload):
                            push_edit('put', f"/dcim/rooms/{room['id']}", {
                                'name': _init['name'],
                                'address': _init['address']})
                            notify(t('dcim.saved'), type='positive')
                            _refresh_views()

                    async def _do_delete() -> None:
                        await _delete_room_flow(room)

                    with ui.element('div').classes(
                            'card-footer justify-between' if admin
                            else 'card-footer justify-end'):
                        if admin:
                            ui_kit.button(t('dcim.delete'), icon='delete',
                                          on_click=_do_delete) \
                                .props('no-caps outline color=negative') \
                                .classes('button button-ghost')
                        save_btn = ui_kit.button(t('common.save'),
                                                 icon='save',
                                                 on_click=_save) \
                            .props('no-caps') \
                            .classes('button button-primary')
                        save_btn.disable()
                        if not admin:
                            for c in (name, address):
                                c.disable()
                            save_btn.set_visibility(False)
                    for c in (name, address):
                        c.on_value_change(lambda _e: _sync())
                with ui.tab_panel('power'):
                    # the room's electrical SOURCES (A/B) — the PDU feeds of
                    # the racks plug into them
                    _room_sources_card(room, admin, on_change=_refresh_views)

    # Ctrl+Z reverts the last rack move/rotation on the plan (the
    # keyboard lives per page: the sites page has its own for the map).

    async def _plan_key(e) -> None:
        if not e.action.keydown:
            return
        if e.key.name == 'z' and e.modifiers.ctrl:
            _undo_last()
        elif e.key.name.lower() == 'delete':
            # Suppr: delete the rack SELECTED ON THE PLAN (the
            # keyboard ignores inputs, so typing in the property
            # panel fields never triggers it).
            rid = state.get('selected_rack')
            if rid is not None:
                rack = next((r for r in _room_racks()
                              if r['id'] == rid), None)
                if rack is not None:
                    await _delete_rack_flow(rack)
        else:
            # Arrow keys: FINE placement of the selected rack —
            # 10 cm per press, Shift = 1 m (ui.keyboard ignores
            # inputs: the property panel fields never nudge).
            k = e.key.name.lower().replace('arrow', '').strip()
            if k in ('up', 'down', 'left', 'right'):
                step = 1.0 if e.modifiers.shift else 0.1
                _nudge_selected(
                    {'left': -step, 'right': step}.get(k, 0.0),
                    {'up': -step, 'down': step}.get(k, 0.0))

    return {
        'room_plan': room_plan_middle,
        'refresh': _refresh_views,
        'select_room': _select_room,
        'select_rack': _select_rack,
        'rack_card': _rack_props_card,
        'room_card': _room_props_card,
        'plan_key': _plan_key,
        'dims_dialog': _room_dims_dialog,
    }
