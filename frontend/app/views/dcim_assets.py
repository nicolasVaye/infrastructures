"""Static assets & pure helpers for the DCIM pages.

Everything here is MODULE-LEVEL on purpose: the big JS/CSS blobs (map,
room plan), the Quasar table slots, the pin SVG library, the picture
library matcher and the Nominatim geocoding are page-independent — they
were extracted from views/dcim_content.py (v7.96) so the page module
only keeps the UI builders that need the content() closure.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from pathlib import Path

import httpx2
from nicegui import ui

# -- integrated picture library (assets/dcim/library.json) -------------------

# Built-in image library (scripts/gen_dcim_library.py): ready-made
# front/rear pictures for common rack/server/switch models, auto-matched
# by brand/model name. An uploaded photo always wins over the library.
_LIB_DIR = Path(__file__).parent / 'assets' / 'dcim'


_lib_cache: list | None = None


def _library() -> list:
    global _lib_cache
    if _lib_cache is None:
        try:
            _lib_cache = json.loads((_LIB_DIR / 'library.json').read_text())
        except (OSError, ValueError):
            _lib_cache = []
    return _lib_cache


def _lib_match(kind: str, brand: str, model_name: str) -> dict | None:
    """First library entry whose keywords appear in 'brand model_name'.

    Most specific entries first in library.json (Rittal XR before the
    generic 42U), so the first hit is the best hit."""
    text = f"{brand or ''} {model_name or ''}".lower()
    if not text.strip():
        return None
    for entry in _library():
        if entry['kind'] != kind:
            continue
        if any(kw in text for kw in entry['match']):
            return entry
    return None


def _lib_url(entry: dict | None, face: str) -> str | None:
    if not entry:
        return None
    return f"/assets/dcim/{entry['files'][face]}"


_CATEGORIES = {
    'server': ('dcim.cat.server', 'dns'),
    'switch': ('dcim.cat.switch', 'lan'),
    'storage': ('dcim.cat.storage', 'database'),
    'patchpanel': ('dcim.cat.patchpanel', 'settings_ethernet'),
    'router': ('dcim.cat.router', 'router'),
    'other': ('dcim.cat.other', 'widgets'),
}


_ACTIONS_SLOT = '''
    <q-td :props="props" auto-width>
        <q-btn v-for="btn in props.row.actions" :key="btn.event" flat dense round
               :icon="btn.icon" :color="btn.color || 'primary'"
               @click="$parent.$emit(btn.event, props.row)">
            <q-tooltip>{{ btn.tip }}</q-tooltip>
        </q-btn>
    </q-td>
'''




# Actions + hidden selection flag for the merged tree table: SITE rows flag
# BLUE, ROOM rows flag ORANGE (the flag class is what the CSS tr:has(...)
# selectors key on); the buttons STOP click propagation so picking an
# icon does not also select the row (rowClick fires on the whole <tr>).
_TREE_ACTIONS_SLOT = '''
    <q-td :props="props" auto-width>
        <q-btn v-for="btn in props.row.actions" :key="btn.event" flat dense round
               :color="btn.color || 'primary'"
               @click.stop="$parent.$emit(btn.event, props.row)">
            <span v-if="btn.html" v-html="btn.html"
                  style="display:inline-flex;line-height:0;"></span>
            <q-icon v-else :name="btn.icon"></q-icon>
            <q-tooltip>{{ btn.tip }}</q-tooltip>
        </q-btn>
    </q-td>
'''


# Racks TREE (/dcim/racks): sites > rooms > racks. The ROOM drives the
# plan (orange flag), the RACK selects on plan + table (blue flag); the
# chevron toggles a branch, a site ROW only toggles (click stopped).
# Rack block colors by status: the room plan AND the tree glyphs share
# the same palette so a row and its block always read identically.
_RACK_STATUS_COLORS = {'active': ('#dbeafe', '#3b82f6'),
                       'reserved': ('#fef3c7', '#d97706'),
                       'decommissioned': ('#f4f4f5', '#a1a1aa'),
                       'zrr': ('#fee2e2', '#ef4444')}




# JS capture of the pointer position relative to the 2D room plan canvas:
# NiceGUI's dom events do not carry offsetX/offsetY, so delegated capture
# listeners record the last drop/contextmenu point (px, canvas-relative)
# in window.__planEvt right BEFORE the websocket handler runs.
_PLAN_JS = '''
(function () {
  if (window.__planJsInstalled) { return; }
  window.__planJsInstalled = true;
  window.__planEvt = null;    // canvas-relative px (drop / contextmenu)
  window.__planZ = null;      // client wheel zoom (null = follow server)
  window.__planPending = false; // wheel zoom not committed yet
  window.__planCenter = 0;   // scroll the plan to center on a selection
  window.__planEdge = null;   // {edge, m} live room size on mouseup
  window.__planMove = null;   // {id, x, y} live rack position on mouseup

  // Arrow-key NUDGE: when an admin-selected rack block exists on the
  // plan, the arrows belong to it — the browser must not scroll the
  // sub-page nor walk the caret through selectable text (preventDefault
  // in capture, BEFORE the browser acts). Never inside inputs/textareas
  // (the caret in the property panel fields keeps its native behavior)
  // and never for a NON-ADMIN selection (read-only users keep scrolling
  // with arrows everywhere).
  document.addEventListener('keydown', function (ev) {
    if (!ev.key || ev.key.indexOf('Arrow') !== 0) { return; }
    var t = ev.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA'
              || t.tagName === 'SELECT' || t.isContentEditable)) { return; }
    if (document.querySelector(
            '.room-plan-block.room-plan-sel.room-plan-admin')) {
      ev.preventDefault();
    }
  }, true);

  var roomEl = function () { return document.querySelector('.room-plan-canvas'); };
  var roomData = function (room) {
    var cs = getComputedStyle(room);
    return {
      scale: parseFloat(cs.getPropertyValue('--plan-scale')) || 40,
      w: parseFloat(cs.getPropertyValue('--plan-w')) || 1,
      l: parseFloat(cs.getPropertyValue('--plan-l')) || 1,
    };
  };
  // Client wheel-zoom factor: the canvas is RENDERED server-side at
  // --plan-zoom; between a gesture and its commit the client multiplies
  // it with the CSS `zoom` property — zoom changes LAYOUT (unlike
  // transform), so the scroll container really overflows.
  var planZf = function (room) {
    var R = parseFloat(getComputedStyle(room)
      .getPropertyValue('--plan-zoom')) || 1;
    return window.__planZ == null ? 1 : window.__planZ / R;
  };
  var planRect = function (room) {
    // canvas box in PRE-zoom css px (the units of style.left/width and
    // the svg guides INSIDE the zoomed canvas)
    var r = room.getBoundingClientRect();
    var zf = planZf(room);
    return { w: r.width / zf, h: r.height / zf };
  };

  // -- capture: drop / contextmenu stay canvas-relative -----------------
  var rel = function (e) {
    var c = e.target.closest && e.target.closest('.room-plan-canvas');
    if (!c) { return false; }
    var r = c.getBoundingClientRect();
    var zf = planZf(c);
    window.__planEvt = {x: (e.clientX - r.left) / zf,
                        y: (e.clientY - r.top) / zf};
    return true;
  };
  document.addEventListener('drop', rel, true);
  document.addEventListener('dragover', function (e) {
    if (e.target.closest && e.target.closest('.room-plan-canvas')) {
      e.preventDefault();
    }
  }, true);
  document.addEventListener('contextmenu', function (e) {
    if (rel(e)) { e.preventDefault(); }
  }, true);

  // -- wheel zoom: CLIENT-side, like Leaflet ------------------------------
  // A tick NEVER reaches the server: the CSS `zoom` property scales the
  // canvas layout instantly (real overflow, real scrolling), the room
  // point under the cursor STAYS under the cursor, zero rebuild, zero
  // flicker. The final value is COMMITTED after the gesture (400 ms
  // idle, hidden .plan-zoom-commit button): the server renders at
  // exactly the zoom the user already sees and the observer reconciles
  // the CSS zoom back to identity — no visual change.
  document.addEventListener('wheel', function (e) {
    var c = e.target.closest && e.target.closest('.room-plan-canvas');
    if (!c) { return; }
    e.preventDefault();
    var r = c.getBoundingClientRect();
    var R = parseFloat(getComputedStyle(c)
      .getPropertyValue('--plan-zoom')) || 1;
    var z = window.__planZ == null ? R : window.__planZ;
    var f = e.deltaY < 0 ? 1.2 : 1 / 1.2;
    var nz = Math.max(0.5, Math.min(4.0, Math.round(z * f * 100) / 100));
    if (nz === z) { return; }
    window.__planZ = nz;
    window.__planPending = true;
    c.style.zoom = String(nz / R);
    // ANCHOR in canvas FRACTIONS + the cursor offset INSIDE the scroll
    // container (not viewport coordinates!): the sub-page scrollbar
    // moves the whole wrap in the viewport — a viewport-absolute anchor
    // went stale and the next rebuild repositioned the plan "by itself"
    // by exactly the page-scroll delta. Container-relative offsets are
    // invariant under page scroll.
    var sw = document.querySelector('.room-plan-scroll');
    var swr = sw ? sw.getBoundingClientRect() : r;
    window.__planAnchor = {fx: (e.clientX - r.left) / r.width,
                           fy: (e.clientY - r.top) / r.height,
                           offx: e.clientX - (swr ? swr.left : 0),
                           offy: e.clientY - (swr ? swr.top : 0),
                           ts: Date.now()};
    window.__applyPlanAnchor();
    var lbl = document.querySelector('.plan-zoom-label');
    if (lbl) { lbl.textContent = Math.round(nz * 100) + '%'; }
    if (window.__planCommitT) { clearTimeout(window.__planCommitT); }
    window.__planCommitT = setTimeout(function () {
      var btn = document.querySelector('.plan-zoom-commit');
      if (btn) { btn.click(); }
    }, 400);
  }, { passive: false, capture: true });

  // -- pan tracking: the anchor follows manual scrollbar pans -------------
  // While a wheel gesture owns the view (fresh CURSOR anchor) the
  // scroll events fired by our own anchor applies are ignored; once it
  // is stale, any user pan records a CENTER anchor (30 s) so later
  // rebuilds (SSE, selection, commit) restore the panned view instead
  // of snapping back to the default centered state. While a background
  // DRAG-PAN owns the scroll (__planPanning), recording is suspended:
  // each scroll event would record a mid-drag anchor and the observer
  // would re-apply it, fighting the drag (jitter while the cursor is
  // outside the frame). One fresh anchor is recorded on mouseup.
  window.__recordPlanCenter = function (s) {
    var c = document.querySelector('.room-plan-canvas');
    if (!s || !c) { return; }
    var sr = s.getBoundingClientRect();
    var cr = c.getBoundingClientRect();
    window.__planAnchor = {
      fx: (sr.left + s.clientWidth / 2 - cr.left) / cr.width,
      fy: (sr.top + s.clientHeight / 2 - cr.top) / cr.height,
      offx: s.clientWidth / 2,
      offy: s.clientHeight / 2,
      center: true, ts: Date.now()
    };
  };
  document.addEventListener('scroll', function (e) {
    var s = e.target;
    if (!s.classList || !s.classList.contains('room-plan-scroll')) { return; }
    if (window.__planPanning) { return; }
    var a = window.__planAnchor;
    if (a && !a.center && Date.now() - a.ts < 1500) { return; }
    window.__recordPlanCenter(s);
  }, true);

  // -- anchor + zoom reconciliation after every DOM patch (rebuilds) -----
  window.__applyPlanAnchor = function () {
    if (window.__planPanning) { return; }  // a drag-pan owns the scroll
    var a = window.__planAnchor;
    if (!a) { return; }
    // A CURSOR anchor (wheel gesture) is short-lived; a CENTER anchor
    // (recorded pan or converted view) is PERMANENT — a rebuild more
    // than 30 s after a pan used to snap the view back to the default
    // centered state ("the view recenters every X seconds"): SSE
    // dcim_changed rebuilds must always restore the user's view.
    if (!a.center && Date.now() - a.ts > 1500) { return; }
    var s = document.querySelector('.room-plan-scroll');
    var c = document.querySelector('.room-plan-canvas');
    if (!s || !c) { return; }
    // NO recenter at zoom 1.0: clearing margins/scroll when a dezoom
    // crossed exactly 100% made the whole plan JUMP. The fit BUTTON is
    // the explicit way back to the centered view.
    var sr = s.getBoundingClientRect();
    var cr = c.getBoundingClientRect();
    var zf = planZf(c);
    // UNIVERSAL anchor — canvas.x = sr.left + d EXACTLY, at any zoom,
    // fitting or overflowing, same as Leaflet. Three regions per AXIS:
    //   d >= 0            -> margin = d (canvas pushed right/down)
    //   d < 0, overflow   -> scroll = -d (scroll space exists)
    //   d < 0, fits       -> scroll is IMPOSSIBLE (no negative scroll
    //                        origin) — the old code clamped to the left
    //                        edge: the anchored object DRIFTED every
    //                        tick and SNAPPED back when overflow finally
    //                        appeared ("everything shifts at 250%").
    //                        transform: translate(d) shifts the canvas
    //                        beyond the scroll origin instead — the
    //                        room hangs off the left/top edge, exactly
    //                        what a map viewport does.
    // The continuity holds: at the fits->overflow transition the scroll
    // takes -d and the translate returns to 0 — the position is
    // identical, no jump. Margins and translate are in the ZOOMED
    // element's PRE-zoom px (the layout multiplies them by zf) — divide
    // by zf; scrollLeft/Top are in the UNZOOMED container, no divide.
    var d = a.offx - a.fx * cr.width;
    var tx = 0;
    if (d >= 0 || cr.width > s.clientWidth) {
        c.style.marginLeft = (Math.max(0, d) / zf) + 'px';
        s.scrollLeft = Math.max(0, -d);
    } else {
        c.style.marginLeft = '0px';
        s.scrollLeft = 0;
        tx = d / zf;
    }
    var dv = a.offy - a.fy * cr.height;
    var ty = 0;
    if (dv >= 0 || cr.height > s.clientHeight) {
        c.style.marginTop = (Math.max(0, dv) / zf) + 'px';
        s.scrollTop = Math.max(0, -dv);
    } else {
        c.style.marginTop = '0px';
        s.scrollTop = 0;
        ty = dv / zf;
    }
    c.style.transform = 'translate(' + tx + 'px,' + ty + 'px)';
    // Persist the just-applied view as a PERMANENT center anchor: the
    // next rebuild (SSE event, 30 s poll, commit, selection) re-applies
    // it instead of snapping back to the default centered view. Fresh
    // cursor anchors still win during a gesture (re-captured per tick).
    var cr2 = c.getBoundingClientRect();
    window.__planAnchor = {
      fx: (s.getBoundingClientRect().left + s.clientWidth / 2 - cr2.left) / cr2.width,
      fy: (s.getBoundingClientRect().top + s.clientHeight / 2 - cr2.top) / cr2.height,
      offx: s.clientWidth / 2,
      offy: s.clientHeight / 2,
      center: true, ts: Date.now()
    };
  };
  window.__reconcilePlanZoom = function () {
    var c = roomEl();
    if (!c) { return; }
    var R = parseFloat(getComputedStyle(c)
      .getPropertyValue('--plan-zoom')) || 1;
    if (window.__planZ == null) { window.__planZ = R; return; }
    if (Math.abs(window.__planZ - R) < 0.005) {
      // the commit landed: drop the CSS zoom, the server renders at the
      // same value — no visual change
      window.__planZ = R;
      window.__planPending = false;
      c.style.zoom = '';
    } else if (!window.__planPending) {
      // the SERVER changed the zoom (buttons, fit): follow it
      window.__planZ = R;
      c.style.zoom = '';
    } else {
      // foreign rebuild (SSE/selection) during the pending window:
      // keep the client zoom on the fresh canvas
      c.style.zoom = String(window.__planZ / R);
    }
  };
  var moPending = false;
  new MutationObserver(function () {
    if (moPending) { return; }
    moPending = true;
    requestAnimationFrame(function () {
      moPending = false;
      window.__planSizeRow();
      window.__reconcilePlanZoom();
      window.__applyPlanAnchor();
      // A selection made in the TREE must scroll the plan to the
      // selected rack (or center the room when no rack is selected) —
      // the marker is set server-side and consumed ONCE, as soon as a
      // canvas exists (the rebuild is fire-and-forget).
      if (window.__planCenter) {
        var s2 = document.querySelector('.room-plan-scroll');
        var tgt = document.querySelector('.room-plan-sel')
               || document.querySelector('.room-plan-canvas');
        if (s2 && tgt) {
          var tr = tgt.getBoundingClientRect();
          var sr2 = s2.getBoundingClientRect();
          s2.scrollLeft += (tr.left + tr.width / 2)
                        - (sr2.left + s2.clientWidth / 2);
          s2.scrollTop += (tr.top + tr.height / 2)
                        - (sr2.top + s2.clientHeight / 2);
          window.__planCenter = 0;
        }
      }
    });
  }).observe(document.body, { childList: true, subtree: true });

  // -- helpers: live overlays -------------------------------------------
  var badgeEl = function () {
    // FIXED and following the cursor: pinned to the wrap's far corner it
    // was invisible to the user, whose eyes are on the dragged EDGE.
    var d = document.getElementById('plan-size-badge');
    if (!d) {
      d = document.createElement('div');
      d.id = 'plan-size-badge';
      d.style.cssText = 'position:fixed;z-index:99999;'
        + 'background:#1f2937;color:#fff;padding:4px 12px;'
        + 'border-radius:6px;font-size:12px;font-weight:500;'
        + 'pointer-events:none;box-shadow:0 2px 6px rgba(0,0,0,.25);'
        + 'display:none;white-space:nowrap;';
      document.body.appendChild(d);
    }
    return d;
  };
  var guidesEl = function (room) {
    var g = room.querySelector(':scope > svg.plan-live-guides');
    if (!g) {
      g = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      g.setAttribute('class', 'plan-live-guides');
      g.style.cssText = 'position:absolute;inset:0;pointer-events:none;z-index:6;';
      room.appendChild(g);
    }
    var pr = planRect(room);
    g.setAttribute('width', pr.w);
    g.setAttribute('height', pr.h);
    return g;
  };
  var drawGuides = function (room, x, y, fw, fd, d) {
    var g = guidesEl(room);
    var pr = planRect(room), pw = pr.w, ph = pr.h, s = d.scale;
    var mx = (x + fw / 2) * s, my = (y + fd / 2) * s;
    var rx = (x + fw) * s, by = (y + fd) * s;
    var ln = '', tx = '';
    ln += '<line x1="0" y1="' + my + '" x2="' + (x * s) + '" y2="' + my + '"/>';
    tx += '<text x="' + (x * s / 2) + '" y="' + (my - 5) + '" text-anchor="middle">' + x.toFixed(2) + ' m</text>';
    ln += '<line x1="' + rx + '" y1="' + my + '" x2="' + pw + '" y2="' + my + '"/>';
    tx += '<text x="' + ((rx + pw) / 2) + '" y="' + (my - 5) + '" text-anchor="middle">' + (d.w - x - fw).toFixed(2) + ' m</text>';
    ln += '<line x1="' + mx + '" y1="0" x2="' + mx + '" y2="' + (y * s) + '"/>';
    tx += '<text x="' + (mx - 12) + '" y="' + (y * s / 2) + '" text-anchor="middle">' + y.toFixed(2) + ' m</text>';
    ln += '<line x1="' + mx + '" y1="' + by + '" x2="' + mx + '" y2="' + ph + '"/>';
    tx += '<text x="' + (mx - 12) + '" y="' + ((by + ph) / 2) + '" text-anchor="middle">' + (d.l - y - fd).toFixed(2) + ' m</text>';
    g.innerHTML = '<g stroke="#3b82f6" stroke-width="1" stroke-dasharray="4 4">'
      + ln + '</g><g fill="#3b82f6" font-size="10">' + tx + '</g>';
  };
  var clearGuides = function (room) {
    var g = room && room.querySelector(':scope > svg.plan-live-guides');
    if (g) { g.remove(); }
  };

  // -- room edge drag: 4 sides, live size badge ---------------------------
  var edge = null;
  document.addEventListener('mousedown', function (e) {
    if (e.button !== 0) { return; }
    var h = e.target.closest && e.target.closest('.room-edge');
    if (!h) { return; }
    e.preventDefault();
    var room = roomEl();
    if (!room) { return; }
    var d = roomData(room);
    var k = 'bottom';
    if (h.classList.contains('room-edge-right')) { k = 'right'; }
    else if (h.classList.contains('room-edge-left')) { k = 'left'; }
    else if (h.classList.contains('room-edge-top')) { k = 'top'; }
    edge = { k: k, scale: d.scale, w: d.w, l: d.l,
             start: (k === 'right' || k === 'left') ? d.w : d.l,
             sx: e.clientX, sy: e.clientY, el: h };
  });
  document.addEventListener('mousemove', function (e) {
    if (!edge) { return; }
    var d, m, room = roomEl();
    if (!room) { return; }
    if (edge.k === 'right') {
      m = Math.max(0.5, Math.round((edge.start + (e.clientX - edge.sx) / edge.scale) * 10) / 10);
    } else if (edge.k === 'bottom') {
      m = Math.max(0.5, Math.round((edge.start + (e.clientY - edge.sy) / edge.scale) * 10) / 10);
    } else if (edge.k === 'left') {
      m = Math.max(0.5, Math.round((edge.start - (e.clientX - edge.sx) / edge.scale) * 10) / 10);
    } else {
      m = Math.max(0.5, Math.round((edge.start - (e.clientY - edge.sy) / edge.scale) * 10) / 10);
    }
    window.__planEdge = { edge: edge.k, m: m };
    // Live preview: the rectangle shows the new SIZE anchored on its
    // top-left corner. The left/top edges do NOT shift the origin during
    // the preview (a negative margin pushed the room out of the scroll
    // area, half-clipped, unscrollable) — the final render after the
    // mouseup re-renders everything shifted properly.
    if (edge.k === 'right' || edge.k === 'left') {
      room.style.width = (m * edge.scale) + 'px';
    } else {
      room.style.height = (m * edge.scale) + 'px';
    }
    var b = badgeEl();
    if (b) {
      var W = (edge.k === 'right' || edge.k === 'left') ? m : edge.w;
      var L = (edge.k === 'top' || edge.k === 'bottom') ? m : edge.l;
      b.style.display = 'block';
      b.textContent = W.toFixed(1) + ' m \u00d7 ' + L.toFixed(1) + ' m';
      b.style.left = (e.clientX + 16) + 'px';
      b.style.top = (e.clientY - 34) + 'px';
    }
  });
  document.addEventListener('mouseup', function () {
    if (!edge) { return; }
    var el = edge.el, b = badgeEl();
    edge = null;
    if (b) { b.style.display = 'none'; }
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  });

  // -- rack block drag: live distances to the walls ------------------------
  var rackDrag = null;
  document.addEventListener('mousedown', function (e) {
    if (e.button !== 0) { return; }
    var b = e.target.closest && e.target.closest('.room-plan-block');
    if (!b) { return; }
    var room = roomEl();
    if (!room) { return; }
    e.preventDefault();
    // A NEW press invalidates any previous drag's value: without this,
    // every double-click read a STALE __planMove on mouseup, PATCHed the
    // rack back to its old spot and rebuilt the plan — destroying the
    // block before the browser could relay the dblclick.
    window.__planMove = null;
    var d = roomData(room);
    var cs = getComputedStyle(b);
    var rb = b.getBoundingClientRect();
    var rr = room.getBoundingClientRect();
    rackDrag = {
      el: b, room: room, d: d,
      id: parseInt(cs.getPropertyValue('--plan-id')) || null,
      fw: parseFloat(cs.getPropertyValue('--plan-fw')) || 0.6,
      fd: parseFloat(cs.getPropertyValue('--plan-fd')) || 1.0,
      offX: e.clientX - rb.left, offY: e.clientY - rb.top,
      left0: rb.left - rr.left, top0: rb.top - rr.top,
      sx: e.clientX, sy: e.clientY, moved: false,
      start: {x: parseFloat(cs.getPropertyValue('--plan-x')) || 0,
               y: parseFloat(cs.getPropertyValue('--plan-y')) || 0},
    };
  });
  document.addEventListener('mousemove', function (e) {
    if (!rackDrag) { return; }
    var rd = rackDrag, room = rd.room, s = rd.d.scale;
    if (Math.abs(e.clientX - rd.sx) + Math.abs(e.clientY - rd.sy) > 3) {
      rd.moved = true;
    }
    // Mouse coordinates are POST-zoom screen px, but style.left/top and
    // the svg guides live INSIDE the zoomed canvas (pre-zoom px).
    var zf = planZf(room);
    var pr = planRect(room);
    var rr = room.getBoundingClientRect();
    var left = Math.max(0, Math.min((e.clientX - rd.offX - rr.left) / zf,
                                    pr.w - rd.fw * s));
    var top = Math.max(0, Math.min((e.clientY - rd.offY - rr.top) / zf,
                                   pr.h - rd.fd * s));
    rd.el.style.left = left + 'px';
    rd.el.style.top = top + 'px';
    var x = left / s, y = top / s;
    window.__planMove = { id: rd.id, x: x, y: y };
    drawGuides(room, x, y, rd.fw, rd.fd, rd.d);
  });
  var savedMove = null;
  // CAPTURE: the REAL mouseup's first consumers (the block's handler on
  // the target path, or ANOTHER block if released over one) must see
  // NOTHING — only the synthetic dispatch below delivers the value.
  document.addEventListener('mouseup', function () {
    if (!rackDrag || !window.__planMove) { return; }
    savedMove = window.__planMove;
    window.__planMove = null;
  }, true);
  document.addEventListener('mouseup', function () {
    if (!rackDrag) { return; }
    var el = rackDrag.el, room = rackDrag.room;
    // A REAL move swallows the trailing CLICK: the browser fires click
    // right after mouseup, the selection refresh raced the (async) move
    // PATCH and rendered the plan ONCE MORE before the new position
    // landed — the old-then-new flash. The move itself selects the rack.
    if (rackDrag.moved) { window.__swallowBlockClick = true; }
    rackDrag = null;
    clearGuides(room);
    // Single consumer: restore the saved value ONLY for the synthetic
    // dispatch — the real mouseup already passed through the handlers.
    if (savedMove) {
      window.__planMove = savedMove;
      savedMove = null;
      el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
    }
  });
  // -- background PAN: dragging the EMPTY plan (no rack block and no
  //    room edge under the cursor) scrolls it in X/Y, like a map.
  //    Rack blocks and edges keep their own drags (checked first).
  var pan = null;
  document.addEventListener('mousedown', function (e) {
    if (e.button !== 0) { return; }
    if (rackDrag || edge) { return; }
    var s = e.target.closest && e.target.closest('.room-plan-scroll');
    if (!s) { return; }
    if (e.target.closest('.room-plan-block')
        || e.target.closest('.room-edge')) { return; }
    pan = { el: s, sx: e.clientX, sy: e.clientY,
            sl: s.scrollLeft, st: s.scrollTop, moved: false };
    s.style.cursor = 'grab';
  });
  document.addEventListener('mousemove', function (e) {
    if (!pan) { return; }
    var dx = e.clientX - pan.sx, dy = e.clientY - pan.sy;
    if (!pan.moved && Math.abs(dx) + Math.abs(dy) > 3) {
      pan.moved = true;
      window.__planPanning = true;  // suspend anchor record/apply while
      pan.el.style.cursor = 'grabbing';  // the drag owns the scroll
    }
    if (pan.moved) {
      pan.el.scrollLeft = pan.sl - dx;
      pan.el.scrollTop = pan.st - dy;
    }
  });
  document.addEventListener('mouseup', function () {
    if (!pan) { return; }
    if (pan.moved) {
      // A real pan swallows the trailing CLICK: the browser fires click
      // right after mouseup and the canvas background handler would
      // DESELECT the room (bg click = drop the rack selection).
      window.__swallowPlanClick = true;
      // The pan is over: record ONE fresh center anchor from the final
      // view so later rebuilds (SSE/poll) restore it instead of the
      // mid-drag anchors (suspended above, which made the view jitter
      // while the cursor was outside the frame).
      window.__planPanning = false;
      // re-query: a rebuild (SSE) during the pan may have detached pan.el
      var s2 = document.querySelector('.room-plan-scroll');
      if (s2) { window.__recordPlanCenter(s2); }
    }
    if (pan.el.isConnected) { pan.el.style.cursor = ''; }
    pan = null;
  });
  // Click-target flag, FRESH on every click, read by the server's
  // canvas background handler. The previous latch (set by the block
  // handler, popped by the canvas handler of the same click) was
  // fragile: NiceGUI RE-DELIVERS events queued during a rebuild, so the
  // block click was sometimes processed TWICE and the re-posed latch
  // ate the NEXT real background click (one click "did nothing").
  document.addEventListener('click', function (e) {
    if (window.__swallowPlanClick) {
      // click trailing a background PAN: report "on block" so the
      // server's bg-click handler ignores it (a pan must not deselect)
      window.__planClickOnBlock = true;
      window.__swallowPlanClick = false;
    } else {
      window.__planClickOnBlock =
        !!(e.target.closest && e.target.closest('.room-plan-block'));
    }
  }, true);
  document.addEventListener('click', function (e) {
    // Room-edge clicks must NEVER reach the canvas (an edge drag ends
    // with a click on the handle: it would DESELECT the room on the
    // plan). Stopped in CAPTURE: the edge never sees the click either —
    // edge interactions only use mousedown/mousemove/mouseup.
    if (e.target.closest && e.target.closest('.room-edge')) {
      e.stopPropagation();
      return;
    }
    if (!window.__swallowBlockClick) { return; }
    if (e.target.closest && e.target.closest('.room-plan-block')) {
      window.__swallowBlockClick = false;
      e.stopPropagation();
      e.preventDefault();
    }
  }, true);

  // -- vertical splitters: tree / plan / panel column widths --------------
  // DRAG resizes the column live; a simple CLICK toggles it between a
  // very reduced MINIMUM width (the map/plan takes almost the whole row)
  // and the width it had before collapsing (kept in __planPrevColW).
  var TREE_MIN = 48, PANEL_MIN = 48;
  // Apply one column width (drag or toggle) to its element.
  function colEl(side) {
    return side === 'left' ? document.querySelector('.racks-tree-box')
                           : document.querySelector('.props-panel');
  }
  function applyColW(side, w) {
    var el = colEl(side);
    if (el) {
      el.style.width = w + 'px';
      el.style.flex = '0 0 ' + w + 'px';
    }
  }
  // CLICK toggle of one column: mini strip <-> previous width. The
  // collapse is persisted as a FLAG (dcim-collapsed-<side>-<page>), the
  // last real width is kept; the restore persists both.
  function colToggle(side, page) {
    var el = colEl(side);
    if (!el) { return; }
    var min = side === 'left' ? TREE_MIN : PANEL_MIN;
    var cur = Math.round(el.getBoundingClientRect().width);
    var key = side + '-' + (page || 'racks');
    window.__planPrevColW = window.__planPrevColW || {};
    // Previous width: the session var first, then the width PERSISTED at
    // render time (data-prev-w) — after a reload the session var is gone
    // and the strip click must restore the persisted width, not the
    // hardcoded default.
    var prev = window.__planPrevColW[key]
               || parseInt(el.getAttribute('data-prev-w'), 10)
               || (side === 'left' ? 340 : 320);
    var collapsing = cur > min + 8;
    var target = collapsing ? min : Math.max(min, Math.round(prev));
    if (collapsing) { window.__planPrevColW[key] = cur; }
    applyColW(side, target);
    window.__planColW = window.__planColW || {};
    window.__planColW[side] = target;
    el.classList.toggle('plan-collapsed', target <= min + 8);
    fetch('/dcim-plan-widths', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(collapsing
          ? { side: side, page: page || 'racks', collapsed: true }
          : { side: side, page: page || 'racks', collapsed: false,
              width: target })
    }).catch(function () {});
    window.__planSizeRow();
  }
  // Clicking a COLLAPSED column strip restores the previous width —
  // same as clicking its splitter.
  document.addEventListener('click', function (ev) {
    var box = ev.target.closest && ev.target.closest(
        '.racks-tree-box.plan-collapsed, .props-panel.plan-collapsed');
    if (!box) { return; }
    var row = box.closest('.plan-fullrow');
    var page = row && row.classList.contains('sites-page') ? 'sites' : 'racks';
    colToggle(box.classList.contains('racks-tree-box') ? 'left' : 'right', page);
  });
  var vDrag = null;
  document.addEventListener('mousedown', function (ev) {
    if (ev.button !== 0) { return; }
    var h = ev.target.closest && ev.target.closest('.plan-vsplit');
    if (!h) { return; }
    ev.preventDefault();
    var row = h.closest('.plan-fullrow');
    var tree = document.querySelector('.racks-tree-box');
    var panel = document.querySelector('.props-panel');
    vDrag = {
      side: h.classList.contains('plan-vsplit-right') ? 'right' : 'left',
      page: row && row.classList.contains('sites-page') ? 'sites' : 'racks',
      sx: ev.clientX,
      treeW: tree ? tree.getBoundingClientRect().width : 280,
      panelW: panel ? panel.getBoundingClientRect().width : 320,
      w: 0, moved: false
    };
  });
  document.addEventListener('mousemove', function (ev) {
    if (!vDrag) { return; }
    var tree = document.querySelector('.racks-tree-box');
    var panel = document.querySelector('.props-panel');
    if (Math.abs(ev.clientX - vDrag.sx) > 3) { vDrag.moved = true; }
    if (vDrag.side === 'left' && tree) {
      var w = Math.round(Math.min(480, Math.max(
          TREE_MIN, vDrag.treeW + ev.clientX - vDrag.sx)));
      tree.style.width = w + 'px';
      tree.style.flex = '0 0 ' + w + 'px';
      vDrag.w = w;
    } else if (vDrag.side === 'right' && panel) {
      var w2 = Math.round(Math.min(520, Math.max(
          PANEL_MIN, vDrag.panelW - (ev.clientX - vDrag.sx))));
      panel.style.width = w2 + 'px';
      panel.style.flex = '0 0 ' + w2 + 'px';
      vDrag.w = w2;
    }
  });
  document.addEventListener('mouseup', function () {
    if (!vDrag) { return; }
    var d = vDrag;
    vDrag = null;
    if (d.w && d.moved) {
      window.__planColW = window.__planColW || {};
      window.__planColW[d.side] = d.w;
      fetch('/dcim-plan-widths', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // page: the column widths are SEPARATE per page (/dcim/sites vs
        // /dcim/racks) — widening the Sites panel must not resize the
        // Racks columns (v8.21).
        body: JSON.stringify(
            { side: d.side, width: d.w, page: d.page || 'racks' })
      }).catch(function () {});
      // The map's container just changed width but this drag only
      // touched INLINE STYLES — the body MutationObserver watches
      // childList only, so nothing will re-measure Leaflet: the tiles
      // would stop at the pre-drag width (empty band at the new edge).
      // One re-size pass per drag (grow AND shrink cases).
      window.__planSizeRow();
    } else {
      // CLICK on the splitter (no real drag): toggle the column between
      // the mini strip and its previous width (persisted as a flag).
      colToggle(d.side, d.page);
    }
  });

  // -- FULL-HEIGHT row: the [tree | plan | panel] row fills the rest of
  // the viewport; the columns stretch to the row height. In plan mode
  // the measured PLAN AREA height (.room-plan-wrap, which fills the
  // middle pane like the tree/panel) is persisted (POST
  // /dcim-plan-height) so the SERVER-side fit scale follows the real
  // full-height pane, not a hardcoded 420.
  // Post the measured PLAN AREA height (the .room-plan-wrap when the
  // plan is shown, else the row height) so the server-side fit scale
  // (_plan_scale) follows the real full-height pane. When the value
  // changed and the user is at fit zoom (label 100%), click the hidden
  // .plan-refit button so the plan re-fits at the new size.
  window.__planPostPlanH = function (planH) {
    // Debounced: a resize fires __planSizeRow several times while the
    // layout settles — coalesce the burst and post only the FINAL height
    // (an intermediate value made the canvas re-fit too large/small).
    window.__planPendingH = planH;
    if (window.__planPostTimer) { return; }
    window.__planPostTimer = setTimeout(function () {
      window.__planPostTimer = null;
      var h = window.__planPendingH;
      if (!h || Math.abs(h - (window.__planPostedH || 0)) <= 5) { return; }
      window.__planPostedH = h;
      fetch('/dcim-plan-height', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ height: h })
      }).then(function () {
        var btn = document.querySelector('.plan-refit');
        var lbl = document.querySelector('.plan-zoom-label');
        if (btn && (!lbl || lbl.textContent.trim() === '100%')) { btn.click(); }
      }).catch(function () {});
    }, 250);
  };

  // Observe the .room-plan-wrap itself: its SETTLED height is what the
  // server-side fit scale must use. __planSizeRow measures right after
  // setting the row height, but the wrap can still shrink a few px later
  // (card header wrapping, rebuild) — a stale posted height made the
  // canvas overflow the wrap at fit zoom on small viewports. The RO
  // re-posts the settled value; __planPostPlanH's debounce (>5 px) and
  // the refit click keep this loop-free.
  window.__planObserveWrap = function () {
    if (!window.ResizeObserver) { return; }
    if (!window.__planWrapRO) {
      window.__planWrapRO = new ResizeObserver(function () {
        var w = document.querySelector('.room-plan-wrap');
        if (w) { window.__planPostPlanH(Math.round(w.getBoundingClientRect().height)); }
      });
    }
    var w = document.querySelector('.room-plan-wrap');
    if (w && w.__planRO !== window.__planWrapRO) {
      window.__planWrapRO.observe(w);
      w.__planRO = window.__planWrapRO;
    }
  };

  window.__planSizeRow = function () {
    window.__planObserveWrap();
    var row = document.querySelector('.plan-fullrow');
    if (!row) { return; }
    var tree = document.querySelector('.racks-tree-box');
    var panel = document.querySelector('.props-panel');
    var space = row.querySelector('.plan-space')
              || row.querySelector('[style*="flex:1 1 auto"]');
    var splits = document.querySelectorAll('.plan-vsplit');
    // NOTE: the old keep()/restore() mechanism (re-imposing inline
    // styles captured ONCE per element) was a RESET BUG: NiceGUI/Vue
    // REUSES the row's DOM elements across refreshable rebuilds, so
    // el.__sv stayed at the FIRST build's widths forever — any action
    // (map click, selection) rebuilt the row and restore() snapped the
    // columns back to the stale defaults, right after the server had
    // patched in the freshly persisted splitter widths.
    if (window.innerWidth < 1000) {
      // TABLET / narrow: the three areas STACK (the page scrolls), the
      // splitters are useless at 100% widths so they hide.
      row.style.height = '';
      row.style.flexWrap = 'wrap';
      for (var i = 0; i < splits.length; i++) {
        splits[i].style.display = 'none';
      }
      if (tree) {
        tree.style.flex = '0 0 100%'; tree.style.width = '100%';
        tree.style.height = '200px';
        tree.classList.remove('plan-collapsed');  // stacked = full content
      }
      if (space) {
        space.style.flex = '0 0 100%';
        space.style.height =
          Math.max(300, Math.round(window.innerHeight * 0.55)) + 'px';
      }
      if (panel) {
        panel.style.flex = '0 0 100%'; panel.style.width = '100%';
        panel.style.height = 'auto';
        panel.classList.remove('plan-collapsed');
      }
      var wrapN = row.querySelector('.room-plan-wrap');
      window.__planPostPlanH(wrapN
        ? Math.round(wrapN.getBoundingClientRect().height)
        : (space ? Math.round(space.getBoundingClientRect().height) : 0));
      return;
    }
    row.style.flexWrap = '';
    for (var j = 0; j < splits.length; j++) {
      splits[j].style.display = '';
    }
    // The narrow branch overwrote the columns' inline flex/width/height
    // with 100% stacking — restore the persisted widths (published by the
    // page render in window.__planColW, updated on every splitter drag) so
    // going back from tablet to desktop does not leave the columns stuck
    // at 100%.
    var colw = window.__planColW || {};
    if (tree) {
      tree.style.flex = '0 0 ' + (colw.left || 340) + 'px';
      tree.style.width = (colw.left || 340) + 'px';
      tree.style.height = '';
      // keep the collapsed strip visual in sync with the width
      tree.classList.toggle('plan-collapsed', (colw.left || 340) <= 56);
    }
    if (space) {
      space.style.flex = '1 1 auto';
      space.style.width = '';
      space.style.height = '';
    }
    if (panel) {
      panel.style.flex = '0 0 ' + (colw.right || 320) + 'px';
      panel.style.width = (colw.right || 320) + 'px';
      panel.style.height = '';
      panel.classList.toggle('plan-collapsed', (colw.right || 320) <= 56);
    }
    var top = row.getBoundingClientRect().top;
    var h = Math.round(Math.max(300, window.innerHeight - top - 16));
    row.style.height = h + 'px';
    // Leaflet maps must re-measure their container (invalidateSize) or
    // the tiles stop at the size the map had at INIT: gray band at the
    // bottom (row grown after init) or at the new right edge (splitter
    // drag made the map WIDER — inline-style changes trigger NO
    // MutationObserver pass, it watches childList only, v8.23).
    // Leaflet tracks window resize (trackResize), so dispatch one
    // whenever the map box's dimensions CHANGED — DIMS-KEY and not
    // height-only: the very first pass (prevH used to be empty = no
    // dispatch) and width-only changes must dispatch too. RECURSION
    // GUARD: dispatchEvent is synchronous and this very handler
    // listens to the same event; the key is set BEFORE dispatching so
    // the re-entry is a no-op.
    var sp = space ? space.getBoundingClientRect() : null;
    var key = h + 'x' + (sp ? Math.round(sp.width) + 'x'
                              + Math.round(sp.height) : '0');
    if (window.__planDimKey !== key && !window.__planDispatching) {
      window.__planDimKey = key;
      window.__planDispatching = true;
      try { window.dispatchEvent(new Event('resize')); }
        catch (e) { /* noop */ }
      window.__planDispatching = false;
    }
    var wrap = row.querySelector('.room-plan-wrap');
    window.__planPostPlanH(wrap
      ? Math.round(wrap.getBoundingClientRect().height) : h);
  };
  window.addEventListener('resize', window.__planSizeRow);
})();
'''


# Map clustering geometry (screen pixels at the CURRENT zoom).
_CLUSTER_PX = 48.0   # sites closer than this on screen form a cluster


_CLICK_PX = 26.0     # a map click within this radius hits a marker

# OSM tiles stop at z=18 (the default ui.leaflet tile layer maxZoom): a
# programmatic flyTo BEYOND it does not clamp cleanly and Leaflet ends up
# with an EMPTY tile pane (grey map). Every flyTo/zoom target must stay
# <= _MAP_MAX_ZOOM, and the map itself declares the same maxZoom.
_MAP_MAX_ZOOM = 18


_CIRCLE_PX = 22.0    # ... or a cluster circle


def _mercator_px(lat: float, lon: float, zoom: float):
    """Web-Mercator pixel position of a point at the given zoom (256px
    tiles): the unit to compare on-screen distances, zoom-independent."""
    n = 256.0 * (2.0 ** zoom)
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad))
         / math.pi) / 2.0 * n
    return x, y


# Rooms stacked at the SAME point (inherited site coordinates) would be
# drawn one behind the other — only the last would be visible/clickable.
# They are spread on a small circle around the shared point. Offsets are
# computed at a FIXED reference zoom, so the latlng positions are stable
# across map rebuilds/zooms (no jump between renders).
_ROOM_FAN_ZOOM = 16.0


_ROOM_FAN_RADIUS_PX = 22.0


def _keep_scroll() -> None:
    """Re-assert the page scroll for ~800 ms: the refreshable refreshes
    CLEAR their container for a frame (the page shrinks, the browser
    clamps scrollTop) and the scroll position was lost on every
    select/deselect. The rAF loop keeps re-applying the captured offset
    until the rebuilt content settles. It also arms the tree-table
    restore (window.__dcimTreeScroll.toSel, see _TREE_SCROLL_JS) so the
    SELECTED row is scrolled back into view after the rebuild."""
    ui.run_javascript("""
        (function () {
            if (window.__dcimTreeScroll) { window.__dcimTreeScroll.toSel = true; }
            var el = document.scrollingElement;
            var y = el.scrollTop;
            var n = 0;
            var restore = function () {
                if (el.scrollTop !== y) { el.scrollTop = y; }
                if (window.__dcimRestoreTreeScroll) {
                    window.__dcimRestoreTreeScroll();
                }
                if (++n < 110) { requestAnimationFrame(restore); }
            };
            restore();
        })()
    """)


# Installed once per page load (guard flag): records the tree table's
# internal scroll position on every scroll event and re-applies it after
# each table rebuild (the refreshable clears its container for a frame,
# which clamps scrollTop to 0 — the selected row at the bottom of a long
# tree vanished on every selection/SSE refresh). When armed by
# _keep_scroll (toSel), the selected row is scrolled into view instead.
_TREE_SCROLL_JS = """
    (function () {
        if (window.__dcimTreeScroll) { return; }
        var rec = window.__dcimTreeScroll = {pos: {}, toSel: false};
        var SELS = ['.sites-tree-scroll', '.racks-tree-box .q-table__middle',
                    '.stock-scroll'];
        document.addEventListener('scroll', function (e) {
            var el = e.target;
            if (!el || !el.matches) { return; }
            for (var i = 0; i < SELS.length; i++) {
                if (el.matches(SELS[i])) {
                    rec.pos[SELS[i]] = el.scrollTop;
                    return;
                }
            }
        }, true);
        window.__dcimRestoreTreeScroll = function () {
            for (var i = 0; i < SELS.length; i++) {
                var el = document.querySelector(SELS[i]);
                var y = rec.pos[SELS[i]];
                if (el && y !== undefined && el.scrollTop !== y) {
                    el.scrollTop = y;
                }
            }
            if (rec.toSel) {
                rec.toSel = false;
                var flag = document.querySelector(
                    '.dcim-table .site-sel-flag, .dcim-table .room-sel-flag,'
                    + ' .dcim-table .rack-sel-flag, .dcim-table .stock-sel-flag');
                if (flag) {
                    var tr = flag.closest('tr');
                    if (tr) { tr.scrollIntoView({block: 'nearest'}); }
                }
            }
        };
    })()
"""


def _fan_stacked_rooms(rooms_loc: list) -> list:
    """Spread rooms sharing the exact same point on a small circle."""
    groups: list = []
    for r, loc in rooms_loc:
        for g in groups:
            if (abs(g[0][1][0] - loc[0]) < 1e-7
                    and abs(g[0][1][1] - loc[1]) < 1e-7):
                g.append((r, loc))
                break
        else:
            groups.append([(r, loc)])
    if all(len(g) == 1 for g in groups):
        return rooms_loc
    n = 256.0 * (2.0 ** _ROOM_FAN_ZOOM)
    deg_lon_px = 360.0 / n
    out: list = []
    for g in groups:
        if len(g) == 1:
            out.append(g[0])
            continue
        # stable order so each room keeps its slot across renders
        g = sorted(g, key=lambda it: it[0]['id'])
        import math as _m
        lat_rad = _m.radians(g[0][1][0])
        deg_lat_px = deg_lon_px * _m.cos(lat_rad)
        count = len(g)
        for i, (r, loc) in enumerate(g):
            ang = 2.0 * _m.pi * i / count - _m.pi / 2.0
            dx = _m.cos(ang) * _ROOM_FAN_RADIUS_PX * deg_lon_px
            dy = -_m.sin(ang) * _ROOM_FAN_RADIUS_PX * deg_lat_px
            out.append((r, (loc[0] + dy, loc[1] + dx)))
    return out


# DCIM table hover/selection rules, INLINE. The app's own global CSS
# paints a grey hover band ON THE CELLS (`table.q-table tbody tr:hover td
# -> var(--faint) !important`) — a tr-level selection tint sits under it.
# The kill AND the selection bands therefore act at the td level, with
# maximum specificity. Injected inline (websocket, per page build): the
# shared CSS travels through the service-worker cache and a stale cache
# kept showing the grey band after the fixes.
_DCIM_TABLE_STYLE = '''
<style>
.dcim-table tbody tr:hover td,
.dcim-table table.q-table tbody tr:hover td {
    background: none !important;
}
.dcim-table table.q-table tbody tr:has(td .site-sel-flag) td,
.dcim-table table.q-table tbody tr:has(td .site-sel-flag):hover td {
    background: rgba(59, 130, 246, 0.20) !important;
    font-weight: 700;
}
.dcim-table table.q-table tbody tr:has(td .room-sel-flag) td,
.dcim-table table.q-table tbody tr:has(td .room-sel-flag):hover td {
    background: rgba(245, 158, 11, 0.22) !important;
    font-weight: 700;
}
.dcim-table table.q-table tbody tr:has(td .site-sel-flag) td:first-child {
    box-shadow: inset 3px 0 0 #3b82f6;
}
.dcim-table table.q-table tbody tr:has(td .room-sel-flag) td:first-child {
    box-shadow: inset 3px 0 0 #f59e0b;
}
.dcim-table table.q-table tbody tr:has(td .rack-sel-flag) td,
.dcim-table table.q-table tbody tr:has(td .rack-sel-flag):hover td {
    background: rgba(59, 130, 246, 0.20) !important;
    font-weight: 700;
}
.dcim-table table.q-table tbody tr:has(td .rack-sel-flag) td:first-child {
    box-shadow: inset 3px 0 0 #3b82f6;
}
.dcim-table table.q-table tbody tr:has(td .stock-sel-flag) td,
.dcim-table table.q-table tbody tr:has(td .stock-sel-flag):hover td {
    background: rgba(34, 197, 94, 0.18) !important;
    font-weight: 700;
}
.dcim-table table.q-table tbody tr:has(td .stock-sel-flag) td:first-child {
    box-shadow: inset 3px 0 0 #22c55e;
}
/* /dcim/sites tree: FIXED layout so the table shrinks WITH the window.
   Every column has a % width (see sites_table) except ADDRESS — the
   elastic one: it absorbs the whole shrink and truncates with an
   ellipsis (body-cell-address slot) instead of pushing a horizontal
   scrollbar. Cells clip their overflow; the actions cell never wraps. */
.dcim-sites-tree table.q-table { table-layout: fixed; }
.dcim-sites-tree .q-table__middle,
.racks-tree-box .q-table__middle { overflow-x: hidden; }
.dcim-sites-tree table.q-table th,
.racks-tree-box table.q-table th {
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
/* full-height tree: the table block fills the scroll area even with
   few rows (min-height:100% of the flex-sized wrapper); with many rows
   it grows and the wrapper scrolls */
.sites-tree-scroll > div { min-height: 100%; }
.dcim-sites-tree table.q-table td {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}
/* map search autocomplete items: icon left + single-line left-aligned
   label (Quasar centers .q-btn__content by default — that was the
   centered look) */
.sugg-item .q-btn__content {
    justify-content: flex-start !important;
    white-space: nowrap;
}
.sugg-item .sugg-label {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    text-align: left;
}
/* Px-radius vector layers (site zone circles, selection ring, search
   pin) live in the overlay pane. During an ANIMATED zoom (flyTo) Leaflet
   scales the panes with a CSS transform while the circleMarker paths
   keep their px radius: a 24px ring transiently explodes over the whole
   map (measured 7751px wide mid-fly) and is only re-projected at moveend.
   Hide the overlay pane while the zoom animates — same mechanism as
   Leaflet's own ".leaflet-zoom-anim .leaflet-zoom-hide" rule. */
.leaflet-zoom-anim .leaflet-overlay-pane {
    visibility: hidden;
}
</style>
'''


def _dist_m(a: tuple, b: tuple) -> float:
    """Haversine distance in METERS between two (lat, lon) points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = (math.sin(dlat / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2)
    return 6371000.0 * 2 * math.asin(math.sqrt(h))


def _cluster_layout(located: list, zoom: float):
    """Group located sites whose pins overlap at this zoom (greedy seeding
    in list order — stable and enough at fleet sizes). Returns (clusters,
    singles): clusters are dicts {lat, lon, n} at the members' centroid,
    singles are the (site, coords) that stay individual pins."""
    clusters: list = []
    singles: list = []
    if not located:
        return clusters, singles
    pts = []
    for s, loc in located:
        x, y = _mercator_px(loc[0], loc[1], zoom)
        pts.append((s, loc, x, y))
    used = [False] * len(pts)
    for i, (s, loc, x, y) in enumerate(pts):
        if used[i]:
            continue
        used[i] = True
        members = [(s, loc)]
        for j in range(i + 1, len(pts)):
            if used[j]:
                continue
            s2, loc2, x2, y2 = pts[j]
            if math.hypot(x2 - x, y2 - y) < _CLUSTER_PX:
                used[j] = True
                members.append((s2, loc2))
        if len(members) == 1:
            singles.append((s, loc))
        else:
            clusters.append({
                'lat': sum(m[1][0] for m in members) / len(members),
                'lon': sum(m[1][1] for m in members) / len(members),
                'n': len(members)})
    return clusters, singles


# -- site geocoding (map) ------------------------------------------------------
_GEOCODE_CACHE: dict = {}
_BAN_BASE = 'https://api-adresse.data.gouv.fr'
_GEO_TIMEOUT = 2.0      # per-provider HTTP timeout (s) — was 5: Photon
                        # alone ate the whole budget from this network
_GEO_RETRY_SLEEP = 0.3  # BAN 429 retry backoff (was 1.0 s)
_SUGGEST_MIN_LEN = 3    # autocomplete does not fire below 3 chars
_PHOTON_TIMEOUT = 5.0   # Photon leash (s): slow (~5 s here) but the only
                        # prefix-matching provider — kept cancellable


def _looks_french(q: str) -> bool:
    """Heuristic for routing to the BAN: a 5-digit postal code or the word
    'france'. The BAN only covers France."""
    q = (q or '').casefold()
    return bool(re.search(r'\b\d{5}\b', q)) or 'france' in q


def _ban_features(query: str, limit: int) -> list:
    """Raw BAN GeoJSON features (api-adresse.data.gouv.fr). House-number
    PRECISE — unlike Nominatim, which stops at the street segment centroid
    (a pin can sit at no. 12 while the address says 120 of the same
    street). [] on no match / network failure."""
    import time
    import urllib.parse
    import urllib.request
    for attempt in (1, 2):  # one retry: the BAN rate-limits (429) bursts
        try:
            url = (_BAN_BASE + '/search/?'
                   + urllib.parse.urlencode({'q': query,
                                              'limit': str(limit)}))
            req = urllib.request.Request(
                url, headers={'User-Agent':
                              'infrastructures-dcim/1.0 (site map)'})
            with urllib.request.urlopen(req, timeout=_GEO_TIMEOUT) as resp:
                return (json.load(resp) or {}).get('features') or []
        except Exception:  # noqa: BLE001 — offline / throttled
            if attempt == 2:
                return []
            time.sleep(_GEO_RETRY_SLEEP)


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
        if len(segs) >= 2:
            cands.append(f'{segs[0]} {segs[1]}')
    return cands


def _ban_point(query: str):
    """Best (lat, lon) from the BAN (candidate variants included); prefers
    a 'housenumber' feature when the query starts with a digit. None when
    nothing resolves."""
    for cand in _ban_candidates(query):
        feats = _ban_features(cand, 5)
        if not feats:
            continue
        f = feats[0]
        if cand.strip()[:1].isdigit():
            for x in feats:
                if (x.get('properties') or {}).get('type') == 'housenumber':
                    f = x
                    break
        c = (f.get('geometry') or {}).get('coordinates') or []
        if len(c) >= 2:
            return (float(c[1]), float(c[0]))
    return None


_BAN_TYPE_MAP = {  # BAN type -> (nominatim-like type, class, addresstype)
    'housenumber': ('house', 'place', 'house'),
    'street': ('street', 'place', 'street'),
    'intersection': ('street', 'place', 'street'),
    'locality': ('suburb', 'place', 'suburb'),
    'municipality': ('city', 'boundary', 'city'),
}


def _ban_hit(f: dict):
    """One BAN feature shaped like a Nominatim hit, so _hit_icon /
    _zoom_for_hit / the suggestion ranking work unchanged."""
    p = f.get('properties') or {}
    c = (f.get('geometry') or {}).get('coordinates') or []
    if len(c) < 2:
        return None
    btype = (p.get('type') or '').lower()
    ntype, nclass, atype = _BAN_TYPE_MAP.get(
        btype, (btype or 'place', 'place', btype or 'place'))
    name = ' '.join(x for x in (p.get('housenumber'),
                                p.get('name') or p.get('street')) if x)
    shaped = {'osm_key': nclass, 'osm_value': ntype, 'class': nclass,
              'type': ntype, 'addresstype': atype}
    return {'lat': str(c[1]), 'lon': str(c[0]),
            'display_name': p.get('label') or name,
            'name': name,
            'type': ntype, 'class': nclass, 'addresstype': atype,
            'icon': _hit_icon(shaped)}


def _ban_hits(query: str, limit: int) -> list:
    return [h for h in (_ban_hit(f) for f in _ban_features(query, limit))
            if h]


def _ban_reverse(lat: float, lon: float):
    """Precise French address label for a point via the BAN reverse
    endpoint (house number included). None outside France / on failure."""
    import urllib.parse
    import urllib.request
    try:
        url = (_BAN_BASE + '/reverse/?'
               + urllib.parse.urlencode({'lat': lat, 'lon': lon}))
        req = urllib.request.Request(
            url, headers={'User-Agent': 'infrastructures-dcim/1.0 (site map)'})
        with urllib.request.urlopen(req, timeout=_GEO_TIMEOUT) as resp:
            feats = (json.load(resp) or {}).get('features') or []
        if feats:
            return (feats[0].get('properties') or {}).get('label')
    except Exception:  # noqa: BLE001 — offline / throttled
        pass
    return None


def _geocode(query: str):
    """(lat, lon) for a free-text query via Nominatim (OpenStreetMap),
    cached per query. None on no match / network failure. If the full
    text does not resolve, retry with the trailing 'postal-code + city'
    part — the SAME fallback as the backend's geocode_address (industrial
    estates often don't resolve at street level). The cache is forever:
    site addresses change rarely and Nominatim's usage policy asks for
    sparing, identified requests."""
    import urllib.parse
    import urllib.request
    if not query:
        return None
    key = ('pt', query)  # namespaced: _geocode_hit caches a dict under 'hit'
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]

    def _search(q: str):
        try:
            url = ('https://nominatim.openstreetmap.org/search?q='
                   + urllib.parse.quote(q) + '&format=json&limit=1')
            req = urllib.request.Request(
                url,
                headers={'User-Agent':
                         'infrastructures-dcim/1.0 (site map)'})
            with urllib.request.urlopen(req, timeout=_GEO_TIMEOUT) as resp:
                hits = json.load(resp)
            return ((float(hits[0]['lat']), float(hits[0]['lon']))
                    if hits else None)
        except Exception:  # noqa: BLE001 — offline / throttled
            return None

    # French addresses: BAN first (house-number precise), then Nominatim
    result = _ban_point(query) if _looks_french(query) else None
    if result is None:
        result = _search(query)
        if result is None and ',' in query:
            result = _search(query.split(',')[-1].strip())
    if result is not None:  # never cache a failure: a transient throttle
        _GEOCODE_CACHE[key] = result  # must not stick until restart
    return result


def _reverse_geocode(lat: float, lon: float):
    """Free-text address for a (lat, lon) point via Nominatim reverse
    geocoding, cached per rounded point. None on no match / failure."""
    import urllib.request
    if lat is None or lon is None:
        return None
    key = ('rev', round(lat, 5), round(lon, 5))
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    result = _ban_reverse(lat, lon)  # France: house-number precise
    if result is not None:
        _GEOCODE_CACHE[key] = result
        return result
    try:
        url = (f'https://nominatim.openstreetmap.org/reverse?lat={lat}'
               f'&lon={lon}&format=json&limit=1')
        req = urllib.request.Request(
            url, headers={'User-Agent': 'infrastructures-dcim/1.0 (site map)'})
        with urllib.request.urlopen(req, timeout=_GEO_TIMEOUT) as resp:
            data = json.load(resp)
        result = data.get('display_name') if data else None
    except Exception:  # noqa: BLE001 — offline / throttled: no address
        result = None
    if result is not None:
        _GEOCODE_CACHE[key] = result
    return result


def _geocode_hit(query: str):
    """Full Nominatim hit for the map SEARCH box: the map search needs the
    place TYPE (city vs house number) to pick the flyTo zoom; the plain
    _geocode keeps returning bare coordinates for site geocoding.
    Only successful hits are cached — a transient failure (429/403,
    offline) must be retried on the next search, not remembered."""
    key = ('hit', query)  # namespaced: _geocode caches a tuple under 'pt'
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    import urllib.parse
    import urllib.request
    if not query:
        return None
    if _looks_french(query):  # BAN: house-number precise hit
        ban = _ban_hits(query, 1)
        if ban:
            _GEOCODE_CACHE[key] = ban[0]
            return ban[0]
    try:
        url = ('https://nominatim.openstreetmap.org/search?q='
               + urllib.parse.quote(query) + '&format=json&limit=1'
               + '&addressdetails=0')
        req = urllib.request.Request(
            url, headers={'User-Agent': 'infrastructures-dcim/1.0 (site map)'})
        with urllib.request.urlopen(req, timeout=_GEO_TIMEOUT) as resp:
            hits = json.load(resp)
        hit = hits[0] if hits else None
    except Exception:  # noqa: BLE001 — offline / throttled: no result
        hit = None
    if hit is not None:
        _GEOCODE_CACHE[key] = hit
    return hit


def _hit_icon(props: dict) -> str:
    """Material icon for one suggestion, Google-Maps style: a category
    icon for POIs (restaurant, shop, hotel… via osm_key/osm_value or
    nominatim class/type), a city icon for administrative places, a pin
    for streets/addresses."""
    key = (props.get('osm_key') or props.get('class') or '').lower()
    val = (props.get('osm_value') or props.get('type') or '').lower()
    atype = (props.get('addresstype') or '').lower()
    if val in ('restaurant', 'fast_food', 'cafe', 'bar', 'pub',
               'food_court'):
        return 'restaurant'
    if key == 'shop' or val in ('mall', 'supermarket', 'department_store'):
        return 'storefront'
    if val in ('hotel', 'hostel', 'motel', 'guest_house', 'camp_site'):
        return 'hotel'
    if key == 'amenity' and val in ('hospital', 'clinic', 'doctors',
                                    'pharmacy'):
        return 'local_hospital'
    if val in ('school', 'university', 'college', 'kindergarten'):
        return 'school'
    if val == 'fuel':
        return 'local_gas_station'
    if key == 'leisure' and val in ('park', 'garden', 'playground'):
        return 'park'
    if key == 'tourism' and val == 'museum':
        return 'museum'
    if key == 'tourism':
        return 'photo_camera'
    if val in ('bank', 'atm'):
        return 'account_balance'
    if val in ('post_office', 'townhall'):
        return 'local_post_office'
    if key in ('place', 'boundary') or atype in (
            'city', 'town', 'village', 'hamlet', 'suburb', 'borough',
            'municipality', 'administrative'):
        return 'location_city'
    return 'place'


def _fold(s) -> str:
    """Case/punctuation-insensitive fold for name matching: 'Saint-André'
    and 'saint andré' must compare equal (hyphens/accents are noise)."""
    return re.sub(r'\s+', ' ', re.sub(r'[^0-9a-z\u00e0-\u00ff]+', ' ',
                                      (s or '').casefold())).strip()


def _photon_hit(f: dict) -> dict | None:
    """One Photon GeoJSON feature shaped like a Nominatim hit (shared by the
    sync and the async suggest paths). None when the feature has no point."""
    props = f.get('properties') or {}
    coords = (f.get('geometry') or {}).get('coordinates') or []
    if len(coords) < 2:
        return None
    lon, lat = coords[0], coords[1]
    # display name from the parts, skipping repeated parts
    parts = [props.get('name'), props.get('housenumber'),
             props.get('street'),
             props.get('city') or props.get('town')
             or props.get('village') or props.get('district'),
             props.get('state'), props.get('country')]
    label, seen = [], set()
    for part in parts:
        if part and str(part).casefold() not in seen:
            seen.add(str(part).casefold())
            label.append(str(part))
    # name carries the house number too ('12 Rue de France'),
    # so the house-number boost in _rank also fires on Photon
    # hits (props['name'] alone is the bare street name)
    name = ' '.join(x for x in (props.get('housenumber'),
                                props.get('name')
                                or props.get('street')) if x)
    return {'lat': str(lat), 'lon': str(lon),
            'display_name': ', '.join(label),
            'name': name,
            'type': props.get('type') or '',
            'icon': _hit_icon(props)}


def _nominatim_hit(h: dict) -> dict:
    """One raw Nominatim search hit, shaped like a suggestion (shared by the
    sync and the async paths)."""
    return {'lat': h.get('lat'), 'lon': h.get('lon'),
            'display_name': h.get('display_name') or '',
            'name': h.get('name') or '',
            'type': h.get('type') or '',
            'class': h.get('class') or '',
            'addresstype': h.get('addresstype') or '',
            'icon': _hit_icon(h)}


def _finalize_suggest(hits: list, query: str, limit: int, near, key) -> list:
    """Rank + dedupe raw provider hits (shared by sync/async suggest).
    Caches the result under `key` AND under every prefix of the query
    (>= _SUGGEST_MIN_LEN chars, same limit/lang/near) so the NEXT keystroke
    can be answered from cache without a network call (_suggest_prefix_hit).
    Only successful non-empty responses are cached — a transient 429/403
    must be retried on the next keystroke, not remembered."""
    qfold = _fold(query)

    if near:
        for h in hits:
            try:
                h['dist_m'] = _dist_m(
                    (float(near[0]), float(near[1])),
                    (float(h['lat']), float(h['lon'])))
            except (TypeError, ValueError):
                h['dist_m'] = None

    qwords = qfold.split()

    def _rank(h) -> tuple:
        name = _fold(h.get('name'))
        exact = 0 if name == qfold else (1 if name.startswith(qfold) else 2)
        # house-number query ('12 rue de france 69100'): the matching
        # HOUSE must lead, not the surrounding streets/places — Photon
        # happily returns '... en France ...' places matching the word
        # 'france'. A house whose number AND street prefix-match the
        # query is an exact hit.
        if qwords and qwords[0].isdigit() \
                and (h.get('type') or '').lower() == 'house':
            hwords = name.split()
            if hwords and hwords[0] == qwords[0]:
                exact = 0 if qfold.startswith(' '.join(hwords)) else 1
        trank = {'city': 0, 'town': 1, 'village': 2, 'hamlet': 2,
                 'suburb': 2, 'district': 3, 'locality': 3, 'street': 4,
                 'house': 5}.get((h.get('type') or '').lower(), 6)
        dist = h.get('dist_m')
        dist = float('inf') if dist is None else dist
        if near:  # proximity leads: coarse bucket, then fine distance
            bucket = 0 if dist < 50_000 else (1 if dist < 500_000 else 2)
            return (bucket, exact, trank, dist, _fold(h.get('display_name')))
        return (exact, trank, dist, _fold(h.get('display_name')))

    seen_label, seen_pt, out = set(), set(), []
    for h in sorted(hits, key=_rank):
        lab = _fold(h.get('display_name'))
        try:
            pt = (round(float(h['lat']), 4), round(float(h['lon']), 4))
        except (TypeError, ValueError):
            continue
        if not lab or lab in seen_label or pt in seen_pt:
            continue
        seen_label.add(lab)
        seen_pt.add(pt)
        out.append(h)
        if len(out) >= limit:
            break
    if out:
        _GEOCODE_CACHE[key] = out
        lang, near_key = key[3], key[4]
        for n in range(_SUGGEST_MIN_LEN, len(query) + 1):
            _GEOCODE_CACHE[('suggest', query[:n], limit, lang, near_key)] = out
    return out


def _suggest_prefix_hit(query: str, limit: int, lang, near_key):
    """Longest cached PREFIX (>= _SUGGEST_MIN_LEN chars) of `query` with the
    same limit/lang/near, its hits filtered by the typed text: answers the
    next keystroke without any network call. None when no usable prefix."""
    qfold = _fold(query)
    for n in range(len(query) - 1, _SUGGEST_MIN_LEN - 1, -1):
        pkey = ('suggest', query[:n], limit, lang, near_key)
        if pkey in _GEOCODE_CACHE:
            out = [h for h in _GEOCODE_CACHE[pkey]
                   if qfold in _fold(h.get('display_name'))
                   or qfold in _fold(h.get('name'))]
            return out[:limit] if out else None
    return None


def _geocode_suggest(query: str, limit: int = 5,
                     lang: str | None = None,
                     near: tuple | None = None) -> list:
    """Autocomplete suggestions for the map search box.

    Photon (photon.komoot.io) does real PREFIX matching — Nominatim's
    /search does not ('marchep' -> [] while 'marcheprime' matches), which
    was the 'no suggestion for partial words' bug. Nominatim stays as a
    fallback when Photon is unreachable.

    Results are DEDUPLICATED (same label or same rounded point) and
    SORTED: with ``near`` (the map's current center, (lat, lon)) a
    COARSE DISTANCE BUCKET comes first (<50 km, <500 km, else) so the
    hits around the zoomed area lead the list — Google-Maps style —
    then exact name match, name prefix, place rank (city > town >
    street > house), then exact distance, then alphabetically.
    Without ``near``: relevance only (exact, prefix, rank, alpha).
    Each kept hit carries 'dist_m' (meters to near, None without
    near). Only
    successful non-empty responses are cached (keyed with the near
    point rounded to ~1 km, so panning inside that cell reuses the
    cache) — a transient 429/403 must be retried on the next keystroke,
    not remembered."""
    import urllib.parse
    import urllib.request
    if not query:
        return []
    near_key = (round(float(near[0]), 2), round(float(near[1]), 2)) if near \
        else None
    key = ('suggest', query, limit, lang, near_key)
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    hits: list = []
    if _looks_french(query):  # BAN: exact French addresses lead the list
        hits.extend(_ban_hits(query, limit))
    if not hits:  # Photon (prefix matching) only when BAN did not answer —
        try:      # Photon is the slow provider (~5 s from some networks)
            params = {'q': query, 'limit': str(limit * 2)}
            if lang:
                params['lang'] = lang
            url = ('https://photon.komoot.io/api/?'
                   + urllib.parse.urlencode(params))
            req = urllib.request.Request(
                url, headers={'User-Agent':
                              'infrastructures-dcim/1.0 (site map)'})
            with urllib.request.urlopen(req, timeout=_PHOTON_TIMEOUT) as resp:
                data = json.load(resp)
            for f in data.get('features', []):
                h = _photon_hit(f)
                if h is not None:
                    hits.append(h)
        except Exception:  # noqa: BLE001 — Photon down: fall back below
            pass  # keep any BAN hits already collected
    if not hits:  # Photon unreachable or empty: Nominatim full-text
        try:
            params = {'q': query, 'format': 'json', 'limit': str(limit),
                      'addressdetails': '0'}
            if lang:
                params['accept-language'] = lang
            url = ('https://nominatim.openstreetmap.org/search?'
                   + urllib.parse.urlencode(params))
            req = urllib.request.Request(
                url, headers={'User-Agent':
                              'infrastructures-dcim/1.0 (site map)'})
            with urllib.request.urlopen(req, timeout=_GEO_TIMEOUT) as resp:
                for h in json.load(resp):
                    hits.append(_nominatim_hit(h))
        except Exception:  # noqa: BLE001 — offline: no suggestion
            hits = []
    return _finalize_suggest(hits, query, limit, near, key)


# -- async geocoding for the map search box ---------------------------------
# The search box needs REAL cancellation + short timeouts: the sync urllib
# calls run in asyncio.to_thread, which CANNOT be cancelled — fast typing
# stacked several 5 s-timeout requests and triggered Nominatim 429 cascades.
# httpx2 tasks are cancelled on the next keystroke (sites.py cancels the
# previous sugg task). Provider order: BAN (France, house-number precise) ->
# Photon (prefix matching, skipped when the BAN answered — it is the slow
# one) -> Nominatim (fallback). Every provider is capped at _GEO_TIMEOUT.

_GEO_UA = {'User-Agent': 'infrastructures-dcim/1.0 (site map)'}


async def _http_json_async(url: str, params: dict,
                           timeout: float = _GEO_TIMEOUT):
    """GET url?params as JSON via httpx2 (cancellable, short timeout).
    Raises on HTTP error / timeout — callers treat any exception as
    'provider unavailable'."""
    async with httpx2.AsyncClient(timeout=timeout, headers=_GEO_UA) as client:
        r = await client.get(url, params=params)
        r.raise_for_status()
        return r.json()


async def _with_timeout(coro, timeout: float = _GEO_TIMEOUT, default=None):
    """await coro capped at `timeout`; TimeoutError/HTTP errors -> `default`.
    CancelledError (BaseException) propagates: cancellation must work."""
    try:
        return await asyncio.wait_for(coro, timeout)
    except TimeoutError:  # asyncio.TimeoutError is this alias on 3.11+
        return default
    except Exception:  # noqa: BLE001 — provider down / throttled
        return default


async def _ban_features_async(query: str, limit: int) -> list:
    """Raw BAN GeoJSON features; one quick retry on failure (429 rate-limit).
    [] on failure — the caller falls through to the next provider."""
    for attempt in (1, 2):
        try:
            data = await _http_json_async(
                _BAN_BASE + '/search/', {'q': query, 'limit': limit})
            return (data or {}).get('features') or []
        except Exception:  # noqa: BLE001 — offline / throttled
            if attempt == 2:
                return []
            await asyncio.sleep(_GEO_RETRY_SLEEP)
    return []


async def _ban_hits_async(query: str, limit: int) -> list:
    feats = await _ban_features_async(query, limit)
    return [h for h in (_ban_hit(f) for f in feats) if h]


async def _photon_hits_async(query: str, limit: int,
                             lang: str | None) -> list:
    params: dict = {'q': query, 'limit': limit}
    if lang:
        params['lang'] = lang
    try:
        data = await _http_json_async('https://photon.komoot.io/api/', params,
                                      timeout=_PHOTON_TIMEOUT)
    except Exception:  # noqa: BLE001 — Photon down: caller falls back
        return []
    return [h for h in (_photon_hit(f) for f in data.get('features', []))
            if h is not None]


async def _nominatim_search_async(query: str, limit: int,
                                  lang: str | None) -> list:
    params: dict = {'q': query, 'format': 'json', 'limit': limit,
                    'addressdetails': '0'}
    if lang:
        params['accept-language'] = lang
    try:
        data = await _http_json_async(
            'https://nominatim.openstreetmap.org/search', params)
    except Exception:  # noqa: BLE001 — offline: no suggestion
        return []
    return [_nominatim_hit(h) for h in data]


async def _geocode_suggest_async(query: str, limit: int = 5,
                                 lang: str | None = None,
                                 near: tuple | None = None) -> list:
    """Async twin of _geocode_suggest for the map search box: cancellable,
    _GEO_TIMEOUT per provider, Photon skipped when the BAN answered, and a
    prefix cache (the next keystroke reuses the previous result, filtered
    by the typed text). Returns the same shaped hit list."""
    if not query:
        return []
    near_key = (round(float(near[0]), 2), round(float(near[1]), 2)) if near \
        else None
    key = ('suggest', query, limit, lang, near_key)
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    pre = _suggest_prefix_hit(query, limit, lang, near_key)
    if pre is not None:
        return pre
    hits: list = []
    if _looks_french(query):  # BAN: exact French addresses lead the list
        hits = await _with_timeout(_ban_hits_async(query, limit), default=[])
    if not hits:  # BAN did not answer: Photon + Nominatim in PARALLEL —
        # Photon wins when it answers (prefix matching), else Nominatim.
        # Photon gets the longer _PHOTON_TIMEOUT leash; both stay cancellable.
        photon, nom = await asyncio.gather(
            _with_timeout(_photon_hits_async(query, limit * 2, lang),
                          timeout=_PHOTON_TIMEOUT, default=[]),
            _with_timeout(_nominatim_search_async(query, limit, lang),
                          default=[]))
        hits = photon or nom
    return _finalize_suggest(hits, query, limit, near, key)


async def _geocode_hit_async(query: str):
    """Async twin of _geocode_hit: cancellable, _GEO_TIMEOUT per provider,
    BAN first for French queries (house-number precise hit). Caches only
    successful hits — a transient 429/403 must be retried, not remembered."""
    key = ('hit', query)
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    if not query:
        return None
    hit = None
    if _looks_french(query):
        ban = await _with_timeout(_ban_hits_async(query, 1), default=[])
        if ban:
            hit = ban[0]
    if hit is None:
        nom = await _with_timeout(_nominatim_search_async(query, 1, None),
                                  default=[])
        hit = nom[0] if nom else None
    if hit is not None:
        _GEOCODE_CACHE[key] = hit
    return hit


async def _reverse_geocode_async(lat: float, lon: float):
    """Async twin of _reverse_geocode: BAN reverse (house number) and
    Nominatim reverse in parallel, BAN wins. Cached per rounded point;
    failures are never cached."""
    if lat is None or lon is None:
        return None
    key = ('rev', round(lat, 5), round(lon, 5))
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]

    async def _ban_rev():
        try:
            data = await _http_json_async(_BAN_BASE + '/reverse/',
                                          {'lat': lat, 'lon': lon})
            feats = (data or {}).get('features') or []
            return (feats[0].get('properties') or {}).get('label') \
                if feats else None
        except Exception:  # noqa: BLE001 — outside France / offline
            return None

    async def _nom_rev():
        try:
            data = await _http_json_async(
                'https://nominatim.openstreetmap.org/reverse',
                {'lat': lat, 'lon': lon, 'format': 'json', 'limit': 1})
            return data.get('display_name') if data else None
        except Exception:  # noqa: BLE001 — offline
            return None

    ban, nom = await asyncio.gather(
        _with_timeout(_ban_rev(), default=None),
        _with_timeout(_nom_rev(), default=None))
    result = ban or nom
    if result is not None:
        _GEOCODE_CACHE[key] = result
    return result


def _zoom_for_hit(hit) -> int:
    """Zoom that shows WHAT WAS SEARCHED: a whole city at 12, a street or
    a house number close enough to read the address (17)."""
    kind = (hit.get('type') or hit.get('class') or '').lower()
    if kind in ('city', 'administrative', 'region', 'state', 'county'):
        return 12
    if kind in ('town', 'village', 'suburb', 'borough', 'municipality'):
        return 14
    if kind in ('street', 'locality', 'district'):
        return 15
    return 17


def _search_marker(m, loc):
    """Rose marker pinning the search result — the flyTo alone would move
    the view without showing WHERE the result is."""
    return m.generic_layer(
        name='circleMarker',
        args=[{'lat': loc[0], 'lng': loc[1]},
              {'radius': 12, 'color': '#e11d48', 'weight': 3,
               'fillColor': '#e11d48', 'fillOpacity': 0.9,
               'interactive': False}])


# -- Map iconography (divIcons): a pin per entity kind, and a "moving"
# variant with four-direction arrows while a Ctrl+click move is pending.
# className is emptied: Leaflet's default .leaflet-div-icon paints a
# white box + border behind the SVG.
# SITE = a geographic zone: a GLOBE (blue disc, white meridians).
_SITE_PIN = ('<svg width="30" height="30" viewBox="0 0 24 24">'
             '<circle cx="12" cy="12" r="10.5" fill="#3b82f6" '
             'stroke="#fff" stroke-width="1.5"/>'
             '<ellipse cx="12" cy="12" rx="4.5" ry="10.5" fill="none" '
             'stroke="#fff" stroke-width="1.1"/>'
             '<line x1="1.5" y1="12" x2="22.5" y2="12" stroke="#fff" '
             'stroke-width="1.1"/>'
             '<path d="M4.2 7.2h15.6M4.2 16.8h15.6" fill="none" '
             'stroke="#fff" stroke-width="1.1"/>'
             '</svg>')


# ROOM = a HOME inside a rounded pastille (amber) — CENTERED on the
# point (unlike the former teardrop whose TIP anchored the point), so
# the square sits nicely inside the round selection halo.
_ROOM_PIN = ('<svg width="28" height="28" viewBox="0 0 24 24">'
             '<rect x="1" y="1" width="22" height="22" rx="7" '
             'fill="#f59e0b" stroke="#fff" stroke-width="1.5"/>'
             '<path d="M12 4.5 L3 11.5 h2.5 v8 h4.5 v-5 h4 v5 h4.5 '
             'v-8 H21 Z" fill="#fff"/>'
             '</svg>')


_ARROWS_ONLY = ('<polygon points="12 2.5,16.5 8,7.5 8" fill="#fff"/>'
                '<polygon points="12 21.5,7.5 16,16.5 16" fill="#fff"/>'
                '<polygon points="2.5 12,8 7.5,8 16.5" fill="#fff"/>'
                '<polygon points="21.5 12,16 7.5,16 16.5" fill="#fff"/>')


# center glyph per entity kind: a mini globe for a site move…
_MOVE_GLOBE = ('<circle cx="12" cy="12" r="5.5" fill="#fff"/>'
               '<ellipse cx="12" cy="12" rx="2.2" ry="5.5" fill="none" '
               'stroke="#3b82f6" stroke-width="1"/>'
               '<line x1="6.5" y1="12" x2="17.5" y2="12" '
               'stroke="#3b82f6" stroke-width="1"/>')


# …a mini home for a room move (the pastille keeps its identity while
# the four arrows say "moving")
_MOVE_HOME = ('<path d="M12 7.2 L8 10.6 v4.8 h2.4 v-2.6 h3.2 v2.6 '
              'H16 v-4.8 Z" fill="#fff"/>')


_MOVE_ARROWS = _ARROWS_ONLY + _MOVE_HOME


_SITE_MOVING = ('<svg width="36" height="36" viewBox="0 0 24 24">'
                '<rect x="1" y="1" width="22" height="22" rx="6" '
                'fill="#3b82f6" stroke="#fff" stroke-width="1.5"/>'
                + _ARROWS_ONLY + _MOVE_GLOBE + '</svg>')


# DATACENTER room: a distinct kind needs a distinct pin — a blue
# "rack cabinet" glyph instead of the amber house (rooms and datacenter
# rooms share the tree and the map; the shape + color say which is
# which at a glance).
# Datacenter pin: blue pastille with a white HALL (pitched roof) holding
# two rack columns with status LEDs — reads as a datacenter building,
# not a bare server stack. Outer rect color unchanged (#3b82f6) —
# test_room_kind_map_icon asserts it.
_DATACENTER_PIN = ('<svg width="28" height="28" viewBox="0 0 24 24">'
                   '<rect x="1" y="1" width="22" height="22" rx="4" '
                   'fill="#3b82f6" stroke="#fff" stroke-width="1.5"/>'
                   '<path d="M12 4.4 L19 8.2 V19.2 H5 V8.2 Z" fill="#fff"/>'
                   '<rect x="7.1" y="10" width="3.7" height="7.2" rx="0.8" '
                   'fill="#3b82f6"/>'
                   '<rect x="13.2" y="10" width="3.7" height="7.2" rx="0.8" '
                   'fill="#3b82f6"/>'
                   '<circle cx="9" cy="11.7" r="0.62" fill="#22c55e"/>'
                   '<circle cx="9" cy="13.7" r="0.62" fill="#22c55e"/>'
                   '<circle cx="9" cy="15.7" r="0.62" fill="#ef4444"/>'
                   '<circle cx="15.1" cy="11.7" r="0.62" fill="#22c55e"/>'
                   '<circle cx="15.1" cy="13.7" r="0.62" fill="#ef4444"/>'
                   '<circle cx="15.1" cy="15.7" r="0.62" fill="#22c55e"/>'
                   '</svg>')


_DC_LABEL_ICON = _DATACENTER_PIN.replace('width="28" height="28"',
                                         'width="14" height="14"')


# Map identity palette per entity kind — icon + label share the kind's
# color: room = amber, datacenter = blue, site = violet (a third color so
# sites no longer share the datacenter blue). The per-pin dashed IDENTITY
# rings are GONE (useless clutter) — only the pins/labels keep kind colors.
KIND_COLOR = {'room': '#f59e0b', 'datacenter': '#3b82f6',
              'site': '#8b5cf6'}
# Selection ring color for a room/datacenter pin: ONE soft red for BOTH
# kinds (no amber/blue distinction on selection). Kept distinct from the
# rose search-result pin (#e11d48) so e2e selectors never collide.
SELECTION_COLOR = '#ef4444'
# Pastel amber tint of the LOOSE SPARES zone ("pièces détachées libres",
# stock_id NULL): shared by the rack-assignment dialog (rack_view.py) and
# the stock view's loose card (sites.py stock_view) so the same zone reads
# the same color everywhere (v7.65).
LOOSE_ZONE_TINT = 'rgba(245,158,11,.10)'
# Treeview row-SELECTION tints — must stay in sync with the
# .stock-sel-flag / .site-sel-flag rules in _DCIM_TABLE_STYLE below —
# reused as CARD tints in the stock view (sites.py stock_view) so a card
# reads with the color of its tree row: the stock's own card = stock-row
# green, the other-stocks-of-the-site card = site-row blue (v7.65).
STOCK_SEL_TINT = 'rgba(34,197,94,.18)'
SITE_SEL_TINT = 'rgba(59,130,246,.20)'

# Page-wide drag CURSOR (v8.x): during a NATIVE HTML5 drag the browser
# IGNORES the CSS `cursor` property — the pointer icon is driven by
# dataTransfer.dropEffect and only sticks when the dragover event is
# CANCELED (preventDefault). Without the global preventDefault below, the
# cursor stays the "no-drop" sign outside the real targets and nothing
# shows that a drag is in progress (the body.dcim-dragging grabbing rule
# in sites.py is dead code during a native drag). This handler cancels
# EVERY dragover while a drag is active and forces dropEffect='move', so
# the whole page shows the move-drag cursor for the entire gesture; the
# capture 'drop' handler cancels drops landing outside the real targets
# (silent no-op, no default navigation). setData at dragstart is
# REQUIRED for Firefox to start the drag at all. Guarded once per
# browser page; every HTML5 drag in the app is one of ours (all are
# moves), so treating any dragstart as ours is safe. Injected once per
# page via main.py (add_head_html shared=True).
DRAG_CURSOR_JS = '''<script>
if (!window.__dcimDragCursor) {
  window.__dcimDragCursor = true;
  window.__dcimDragOn = false;
  document.addEventListener('dragstart', e => {
    window.__dcimDragOn = true;
    if (!e.dataTransfer) return;
    try {
      e.dataTransfer.setData('text/plain', 'dcim-drag');
      e.dataTransfer.effectAllowed = 'move';
      // Custom drag GHOST: a small chip with the dragged label follows the
      // cursor. On Linux the platform 'move' drag cursor is often a plain
      // arrow, so the ghost is what unmistakably symbolizes the ongoing
      // drag. data-dcim-ghost lets e2e assert it; removed on next tick
      // (setDragImage snapshots the element synchronously).
      const src = e.target.closest
        ? e.target.closest('[draggable="true"]') : null;
      const label = src
        ? (src.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 48)
        : 'drag';
      const ghost = document.createElement('div');
      ghost.setAttribute('data-dcim-ghost', '1');
      ghost.textContent = label;
      ghost.style.cssText = 'position:fixed;top:-1000px;left:-1000px;'
        + 'padding:4px 10px;background:var(--surface,#fff);'
        + 'color:var(--fg,#111);border:1px solid var(--border,#ccc);'
        + 'border-radius:6px;font:12px sans-serif;box-shadow:0 2px 8px rgba(0,0,0,.25);'
        + 'z-index:99999;pointer-events:none;white-space:nowrap;';
      document.body.appendChild(ghost);
      try { e.dataTransfer.setDragImage(ghost, 12, 12); } catch (_) {}
      setTimeout(() => ghost.remove(), 50);
    } catch (_) {}
  }, true);
  document.addEventListener('dragover', e => {
    if (!window.__dcimDragOn) return;
    e.preventDefault();  // dropEffect only sticks on a CANCELED dragover
    if (e.dataTransfer) {
      try { e.dataTransfer.dropEffect = 'move'; } catch (_) {}
    }
  }, true);
  document.addEventListener('drop', e => {
    if (!window.__dcimDragOn) return;
    e.preventDefault();  // drop outside any target = silent no-op
  }, true);
  document.addEventListener('dragend', () => {
    window.__dcimDragOn = false;
  }, true);
}
</script>'''
# Globe glyph for the site label, in the site color (the pin variant
# _SITE_PIN stays blue for the legacy 'site' pin icon).
_SITE_GLOBE_VIOLET = _SITE_PIN.replace('#3b82f6', KIND_COLOR['site'])


# Mini cabinet glyph for the moving variant (four white arrows around
# it, same recipe as the room's _MOVE_HOME).
_MOVE_DC = ('<rect x="8.6" y="8.6" width="6.8" height="6.8" rx="1.4" '
            'fill="#fff"/>'
            '<rect x="10" y="10" width="4" height="1" fill="#3b82f6"/>')


_ROOM_MOVING = ('<svg width="28" height="28" viewBox="0 0 24 24">'
                '<rect x="1" y="1" width="22" height="22" rx="5" '
                'fill="#f59e0b" stroke="#fff" stroke-width="1.5"/>'
                + _MOVE_ARROWS + '</svg>')


def _div_icon(html: str, size: list, anchor: list) -> str:
    """JS expression for marker.run_method(':setIcon', ...) — the ':'
    prefix evaluates the string client-side (constructors like L.divIcon
    cannot travel as JSON)."""
    return ('L.divIcon({html: ' + json.dumps(html)
            + ', iconSize: ' + json.dumps(size)
            + ', iconAnchor: ' + json.dumps(anchor)
            + ', className: ""})')


_ICON_DC = _div_icon(_DATACENTER_PIN, [28, 28], [14, 14])


_DATACENTER_MOVING = ('<svg width="28" height="28" viewBox="0 0 24 24">'
                      '<rect x="1" y="1" width="22" height="22" rx="5" '
                      'fill="#3b82f6" stroke="#fff" stroke-width="1.5"/>'
                      + _ARROWS_ONLY + _MOVE_DC + '</svg>')


_ICON_DC_MOVE = _div_icon(_DATACENTER_MOVING, [36, 36], [18, 18])


_ICON_SITE = _div_icon(_SITE_PIN, [30, 30], [15, 15])


_ICON_SITE_MOVE = _div_icon(_SITE_MOVING, [36, 36], [18, 18])


_ICON_ROOM = _div_icon(_ROOM_PIN, [28, 28], [14, 14])


_ICON_ROOM_MOVE = _div_icon(_ROOM_MOVING, [28, 28], [14, 14])


# Inline mini-icons for the page labels ("N site(s)", "Salles de X"): the
# SAME pictograms as on the map, scaled down (the viewBox scales cleanly).
_SITE_LABEL_ICON = _SITE_PIN.replace('width="30" height="30"',
                                      'width="15" height="15"')


_ROOM_LABEL_ICON = _ROOM_PIN.replace('width="28" height="28"',
                                      'width="14" height="14"')

# Stock rows in the tree: a Material box icon (the Quasar icon font is
# always loaded) tinted green, sized like the 14px label pictos.
_STOCK_LABEL_ICON = ('<i class="material-icons" '
                     'style="font-size:15px;line-height:1;'
                     'color:#16a34a;">inventory_2</i>')

# Same room picto at ACTION-BUTTON size: the "add a room" button on the
# sites tree used the 14px label icon and looked next to the ~20px
# Material icons of its edit/delete siblings. 24px = the rendered size
# of a Material icon inside the same dense round q-btn (measured).
_ROOM_BUTTON_ICON = _ROOM_PIN.replace('width="28" height="28"',
                                      'width="24" height="24"')


def _icon_for(kind: str, moving: bool, has_stock: bool = False) -> str:
    """Map pin icon as a L.divIcon JS expression. has_stock=True overlays
    a small green box badge on the pin: the room/datacenter has one or
    more named stocks (L.divIcon does not clip, the badge overflows)."""
    if kind == 'site':
        html, size, anchor = ((_SITE_MOVING, [36, 36], [18, 18]) if moving
                              else (_SITE_PIN, [30, 30], [15, 15]))
    elif kind == 'room_dc':
        html, size, anchor = ((_DATACENTER_MOVING, [36, 36], [18, 18])
                              if moving
                              else (_DATACENTER_PIN, [28, 28], [14, 14]))
    else:
        html, size, anchor = ((_ROOM_MOVING, [28, 28], [14, 14]) if moving
                              else (_ROOM_PIN, [28, 28], [14, 14]))
    if has_stock and not moving:
        html = ('<div style="position:relative;width:%dpx;height:%dpx">%s'
                '<i class="material-icons" style="position:absolute;'
                'right:-5px;bottom:-5px;width:13px;height:13px;'
                'border-radius:50%%;background:#16a34a;color:#fff;'
                'font-size:9px;line-height:13px;text-align:center;'
                'border:1px solid #fff">inventory_2</i></div>'
                % (size[0], size[1], html))
    return _div_icon(html, size, anchor)
