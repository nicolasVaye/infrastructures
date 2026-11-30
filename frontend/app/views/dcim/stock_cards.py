"""Shared THREE-CARD stock representation (v8.x UI homogeneity).

Both middle panes of /dcim/sites render the available hardware the SAME
way, as three ALWAYS-present cards (even when empty), each carrying its
title INSIDE (.card-title) and its devices as a category-grouped
tree_table:

  1. the "own" card    — green  (STOCK_SEL_TINT = the stock-row selection
                        color): the SELECTED stock in the STOCK pane
                        (sites.py stock_view), the stocks of the RACK'S
                        ROOM in the EQUIP pane (rack_view.rack_visual);
  2. the "others" card — blue   (SITE_SEL_TINT = the site-row selection
                        color): one table section per OTHER stock of the
                        same site (a clickable stock header row selects
                        it in the STOCK pane);
  3. the "loose" card  — amber  (LOOSE_ZONE_TINT): the loose spares (not
                        racked, no stock), grouped by device category.

Every card/section is a DnD drop target (.stock-drop-target +
data-stock=<id>|"loose"): a dragged device row rings the target green
(.stock-hl) and the drop is a NiceGUI event handled by the caller's
``on_drop(sid)``. Device rows are draggable (whole name AND model cells,
``.dcim-drag-dev``) so a device can be dragged between cards — or, in the
EQUIP pane, onto a free U slot of the rack elevation (the drag footprint
height rides on the row's ``rack_h`` field, rendered as a ``data-rack-h``
attribute by tree_table's slots).

A shared search field (.stock-search, ``search_input``) filters the
device rows of all three cards server-side: the input lives OUTSIDE the
refreshable that renders the cards, so typing never loses focus; the
query is kept in ``state[search_key]`` and re-applied on every rebuild.

The DnD JS/CSS assets (_STOCK_DND_JS/_STOCK_DND_CSS, moved here from
sites.py in v8.x) are injected once per page by inject_stock_cards_assets()
— called for every DCIM page (dcim_content) so the overview's rack dialog
gets them too.
"""

from __future__ import annotations

from nicegui import ui

import ui_kit

from components.tree_table import tree_table
from services.i18n import t
from views.dcim_assets import (
    _CATEGORIES,
    _STOCK_LABEL_ICON,
    _TREE_ACTIONS_SLOT,
    LOOSE_ZONE_TINT,
    SITE_SEL_TINT,
    STOCK_SEL_TINT,
)
from views.dcim.common import _badge

def cols() -> list:
    """Columns of every card table: name / model+height (info) / actions.
    Built LAZILY: t() at module import time would create NiceGUI's pseudo
    script client (i18n reads the request context) and ui.run would then
    refuse to start ('UI defined in the global scope')."""
    return [
        {'name': 'name', 'label': t('dcim.col.name'), 'field': 'name',
         'align': 'left'},
        {'name': 'info', 'label': t('dcim.col.model'), 'field': 'info',
         'align': 'left', 'headerStyle': 'width: 45%'},
        {'name': 'actions', 'label': '', 'field': 'actions', 'align': 'right'},
    ]


def evt_row(e) -> dict:
    """Normalize a Quasar row event args to the row dict."""
    args = e.args
    if isinstance(args, dict):
        return args.get('row') if isinstance(args.get('row'), dict) else args
    if (isinstance(args, list) and len(args) >= 2
            and isinstance(args[1], dict)):
        return args[1]
    return {}


def dev_info(d: dict, models: dict) -> str:
    m = models.get(d.get('device_model_id'), {})
    info = f"{m.get('brand', '')} {m.get('model_name', '')}".strip()
    if m.get('height_u'):
        info = f"{info} · {m['height_u']}U".strip(' ·')
    return info


def filter_devices(devs: list, models: dict, q: str) -> list:
    """Case-insensitive substring match on hostname / serial / asset tag /
    IP / model brand+name / category label (translated) and raw key."""
    if not q:
        return devs
    q = q.lower()
    out = []
    for d in devs:
        m = models.get(d.get('device_model_id'), {})
        cat = d.get('category') or 'other'
        cat_key = _CATEGORIES.get(cat, ('dcim.cat.other',))[0]
        hay = ' '.join([
            str(d.get(k) or '') for k in
            ('hostname', 'serial', 'asset_tag', 'ip_address', 'ip')
        ] + [f"{m.get('brand', '')} {m.get('model_name', '')}",
             t(cat_key), cat]).lower()
        if q in hay:
            out.append(d)
    return out


def search_input(state: dict, key: str, on_change) -> None:
    """The shared .stock-search field. Lives OUTSIDE the cards
    refreshable: on each keystroke the query is stored in state[key] and
    on_change() (the cards' refresh) re-renders the tables filtered —
    the input itself is not rebuilt, so the focus is kept."""
    inp = ui_kit.input(value=state.get(key) or '',
                   placeholder=t('dcim.rack.stock_search'))         .classes('w-full stock-search')         .props('dense outlined clearable')

    def _ch(e) -> None:
        state[key] = e.value or ''
        on_change()

    inp.on_value_change(_ch)
    return inp


def cat_rows(devs: list, models: dict, *, admin: bool,
             action: str | None = None, collapsed: set | None = None,
             force_expand: bool = False, row_extra=None) -> list:
    """Flat tree rows for a device list: one foldable category row per
    category, its devices indented beneath. ``action`` ('addstock' /
    'remstock') adds the row's +/- button (admin only); ``row_extra(d,
    row)`` lets the caller decorate device rows (equip pane: rack_h +
    tooltip)."""
    by_cat: dict = {}
    for d in devs:
        by_cat.setdefault(d.get('category') or 'other', []).append(d)
    order = [c for c in _CATEGORIES if c in by_cat]         + sorted(c for c in by_cat if c not in _CATEGORIES)
    rows = []
    for cat in order:
        items = sorted(by_cat[cat],
                       key=lambda d: (d.get('hostname') or d.get('serial')
                                      or ''))
        cat_key, cat_icon = _CATEGORIES.get(cat, ('dcim.cat.other', 'widgets'))
        expanded = force_expand or collapsed is None or cat not in collapsed
        rows.append({
            'uid': f'cat-{cat}', 'kind': 'cat', 'cat': cat,
            'name': t(cat_key),
            'icon_html': ('<i class="material-icons" '
                          'style="font-size:1rem">' + cat_icon + '</i>'),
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
                        'color': 'positive', 'tip': t('dcim.stock.add_to')}]
            elif admin and action == 'remstock':
                act = [{'event': 'remstock', 'icon': 'remove',
                        'color': 'negative', 'tip': t('dcim.stock.remove')}]
            row = {
                'uid': f"dev-{d['id']}", 'kind': 'dev', 'dev_id': d['id'],
                'name': (d.get('hostname') or d.get('serial')
                         or f"#{d['id']}"),
                'indent': 22,
                'info': dev_info(d, models),
                'actions': act,
                # device rows are DRAGGABLE (admin): onto another card
                # (stock move) or, in the equip pane, onto a free U slot
                'draggable': bool(admin),
                'row_class': 'dcim-drag-dev' if admin else '',
            }
            if row_extra is not None:
                row_extra(d, row)
            rows.append(row)
    return rows


def dev_tree(rows: list, handlers: dict, css: str):
    tbl = tree_table(rows, cols(), handlers=handlers,
                     css_classes=f'w-full dcim-table {css}'.strip())
    tbl.add_slot('body-cell-actions', _TREE_ACTIONS_SLOT)
    return tbl


def drop_target(el, sid, admin: bool, on_drop) -> None:
    """Make a card/section a drop target for dragged device rows (admin
    only): data-stock=<id>|"loose" + dragover.prevent + drop -> on_drop."""
    if not admin or on_drop is None:
        return
    el.classes('stock-drop-target').props(f'data-stock="{sid}"')
    el.on('dragover.prevent', lambda: None)
    el.on('drop', lambda _s=sid: on_drop(_s))


def render_stock_cards(*, admin: bool, state: dict, models: dict,
                       search_key: str | None,
                       collapsed_key: str = 'collapsed_stock_cats',
                       own: dict, others: list, loose: list,
                       on_dev_click=None, on_stock_click=None,
                       on_addstock=None, on_remstock=None,
                       on_devdrag=None, on_drop=None,
                       row_extra=None, refresh=None) -> None:
    """Render the three stock cards (see module docstring).

    ``own``    = {'title', 'icon', 'badge', 'badge_cls', 'meta',
                  'sections': [{'stock', 'devs', 'action', 'header',
                                'room'}], 'empty_key', 'drop'}
    ``others`` = [{'stock', 'devs', 'action', 'header', 'room'}, ...]
    ``loose``  = [device, ...]
    Callbacks: on_dev_click(dev_id, row), on_stock_click(stock_id),
    on_addstock(row), on_remstock(row), on_devdrag(row), on_drop(sid).
    """
    collapsed = state.setdefault(collapsed_key, set())
    q = (state.get(search_key) or '').strip() if search_key else ''

    def _toggle_cat(e) -> None:
        row = evt_row(e)
        if row.get('kind') != 'cat':
            return
        cat = row.get('cat')
        if cat in collapsed:
            collapsed.discard(cat)
        else:
            collapsed.add(cat)
        if refresh is not None:
            refresh()

    def _row_click(e) -> None:
        row = evt_row(e)
        kind = row.get('kind')
        if kind == 'cat':
            _toggle_cat(e)
        elif kind == 'stock' and on_stock_click is not None:
            on_stock_click(row.get('stock_id'))
        elif kind == 'dev' and on_dev_click is not None:
            on_dev_click(row.get('dev_id'), row)

    handlers = {'toggle': _toggle_cat, 'rowClick': _row_click}
    if on_devdrag is not None:
        # the table handler receives the EVENT — normalize to the row dict
        handlers['rowdragstart'] = lambda e: on_devdrag(evt_row(e))
    if on_addstock is not None:
        handlers['addstock'] = lambda e: on_addstock(evt_row(e))
    if on_remstock is not None:
        handlers['remstock'] = lambda e: on_remstock(evt_row(e))

    def _tree(devs: list, action: str | None, css: str,
              header_stock: dict | None = None,
              header_room: dict | None = None):
        rows = []
        if header_stock is not None:
            s = header_stock
            cnt = t('dcim.stock.count').format(
                n=s.get('device_count', len(devs)))
            info = (f"{header_room['name']} · {cnt}" if header_room
                    else cnt)
            rows.append({
                'uid': f"stock-{s['id']}", 'kind': 'stock',
                'stock_id': s['id'],
                'name': s.get('name') or f"#{s['id']}",
                'icon_html': _STOCK_LABEL_ICON,
                'has_children': False, 'chevron': '',
                'indent': 0, 'name_class': 'font-semi text-sm',
                'info': info, 'actions': [],
                # the stock HEADER row reads like a category line: plain
                # arrow on BOTH columns (the row stays clickable through
                # the rowClick handler — no cursor-pointer class)
                'row_class': '',
            })
        rows += cat_rows(filter_devices(devs, models, q), models,
                         admin=admin, action=action, collapsed=collapsed,
                         force_expand=bool(q), row_extra=row_extra)
        return dev_tree(rows, handlers, css)

    # ---- card 1: the "own" stocks (green = stock-row selection tint) ----
    with ui.element('div').classes('card p-3 w-full stock-card-in')             .style(f'background:{STOCK_SEL_TINT} !important;') as in_card:
        with ui.row().classes('items-center gap-2'):
            if own.get('icon'):
                ui.html(own['icon']).style('display:inline-flex;line-height:0;')
            ui.label(own['title']).classes('card-title')
            if own.get('badge'):
                _badge(own['badge'], own.get('badge_cls', 'badge-success'))
            if own.get('meta'):
                ui.label(own['meta']).classes('text-xs text-muted')
        secs = own.get('sections') or []
        if not secs:
            ui.label(t(own.get('empty_key', 'dcim.stock.view.empty')))                 .classes('text-xs text-muted')
        elif len(secs) == 1 and not secs[0].get('header'):
            # single stock: the card title already names it — the devices
            # go straight into the card as a category-grouped table
            if not secs[0]['devs']:
                ui.label(t(own.get('empty_key', 'dcim.stock.view.empty')))                     .classes('text-xs text-muted')
            else:
                _tree(secs[0]['devs'], secs[0].get('action'),
                      'dcim-stock-in')
        else:
            for s in secs:
                with ui.element('div').classes('w-full stock-other-wrap')                         .style('margin-bottom:8px;') as swrap:
                    tbl = _tree(s['devs'], s.get('action'), 'dcim-stock-in',
                                header_stock=s.get('stock'),
                                header_room=s.get('room'))
                # one drop target PER STOCK SECTION (green outline while
                # dragging over it — the user aims at the right stock)
                drop_target(swrap, s['stock']['id'], admin, on_drop)
    drop_target(in_card, own.get('drop', 'loose'), admin, on_drop)

    # ---- card 2: the OTHER stocks of the same site (blue = site tint) ----
    with ui.element('div').classes('card p-3 w-full stock-card-others')             .style(f'background:{SITE_SEL_TINT} !important;'):
        ui.label(t('dcim.stock.view.others')).classes('card-title')
        if not others:
            ui.label(t('dcim.stock.view.others_empty'))                 .classes('text-xs text-muted')
        else:
            for s in others:
                with ui.element('div').classes('w-full stock-other-wrap')                         .style('margin-bottom:8px;'):
                    # the TABLE ITSELF is the drop target (one green
                    # outline PER TABLE, so the user aims at the right
                    # stock)
                    tbl = _tree(s['devs'], s.get('action'),
                                'dcim-stock-others',
                                header_stock=s.get('stock'),
                                header_room=s.get('room'))
                    drop_target(tbl, s['stock']['id'], admin, on_drop)

    # ---- card 3: the loose spares (amber, shared with the equip pane) ----
    with ui.element('div').classes('card p-3 w-full stock-card-loose')             .style(f'background:{LOOSE_ZONE_TINT} !important;') as loose_card:
        ui.label(t('dcim.stock.view.loose')).classes('card-title')
        if not loose:
            ui.label(t('dcim.stock.view.loose_empty'))                 .classes('text-xs text-muted')
        else:
            _tree(loose, 'addstock' if on_addstock is not None else None,
                  'dcim-stock-loose')
    drop_target(loose_card, 'loose', admin, on_drop)


def inject_stock_cards_assets() -> None:
    """One-time-per-page injection of the stock-cards DnD JS + CSS (row
    cursors, drag highlight, drop targets). Called for every DCIM page
    from dcim_content, so both the /dcim/sites panes AND the overview's
    rack dialog get them."""
    ui.run_javascript(_STOCK_DND_JS)
    ui.add_css(_STOCK_DND_CSS)


# Stock-cards DnD (v7.65, shared by the STOCK and EQUIP panes — v8.x): device rows (.dcim-drag-dev, draggable) can be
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
    // dropEffect='move' here too (harmless): the PAGE-WIDE drag cursor is
    // owned by DRAG_CURSOR_JS (dcim_assets.py, injected by main.py) — it
    // cancels every dragover and forces dropEffect='move' while a drag is
    // active, because the browser ignores the CSS cursor during a native
    // drag (body.dcim-dragging grabbing is only a fallback).
    if (window.__stockDrag && e.dataTransfer) {
      try { e.dataTransfer.dropEffect = 'move'; } catch (_) {}
    }
    document.querySelectorAll('.stock-hl')
      .forEach(x => x.classList.remove('stock-hl'));
    if (!window.__stockDrag) return;
    const tgt = e.target.closest ? e.target.closest('.stock-drop-target') : null;
    if (tgt) tgt.classList.add('stock-hl');
  }, true);
  // Quasar puts .cursor-pointer on EVERY <tr> of a clickable table, so the
  // whole row (info cell included) inherited the pointing hand — stylesheet
  // overrides lose against the layered utility rule. Force the cursor per
  // row with an INLINE !important style (beats every stylesheet rule):
  // grab on draggable device rows (name AND model cells, same icon),
  // pointer on clickable rows, plain arrow on category rows. Re-applied
  // by a MutationObserver because Vue re-creates the rows on each refresh.
  const rowCursor = tr => {
    const grab = !!tr.querySelector('.dcim-drag-dev');
    const ptr = !grab && !!tr.querySelector('.row.cursor-pointer');
    tr.style.setProperty('cursor',
      grab ? 'grab' : (ptr ? 'pointer' : 'default'), 'important');
    if (grab)
      // draggable row: its text must NOT be selectable — otherwise a grab
      // that fails to start a drag falls back to a text selection across
      // the UI (seen when chaining a 2nd drag from the destination table)
      tr.style.setProperty('user-select', 'none', 'important');
    else
      // Vue reuses <tr> elements across refreshes: undo on rows that are
      // no longer device rows
      tr.style.removeProperty('user-select');
  };
  const applyRowCursors = root => {
    if (!root || root.nodeType !== 1) return;
    if (root.matches && root.matches('.stock-cards .dcim-table tbody tr'))
      rowCursor(root);
    root.querySelectorAll('.stock-cards .dcim-table tbody tr')
      .forEach(rowCursor);
  };
  applyRowCursors(document);
  new MutationObserver(muts => {
    for (const m of muts)
      m.addedNodes.forEach(n => applyRowCursors(n));
  }).observe(document.body, {childList: true, subtree: true});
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
/* Quasar puts .cursor-pointer (cursor:pointer !important) on EVERY <tr>
   that has a rowClick handler — the whole row inherits the pointing hand,
   including the info (count/model) cell. Override at the TR level inside
   the stock cards: category rows = plain arrow on BOTH columns, device
   rows = grab on BOTH columns (same icon), clickable rows stay pointer.
   !important needed against quasar.important.css; the .stock-cards
   prefix keeps the specificity above .cursor-pointer. */
.stock-cards .dcim-table tbody tr,
.stock-cards .dcim-table table.q-table tbody tr { cursor: default !important; }
.stock-cards .dcim-table tbody tr:has(.dcim-drag-dev),
.stock-cards .dcim-table table.q-table tbody tr:has(.dcim-drag-dev) {
    cursor: grab !important;
}
.stock-cards .dcim-table tbody tr:has(.row.cursor-pointer),
.stock-cards .dcim-table table.q-table tbody tr:has(.row.cursor-pointer) {
    cursor: pointer !important;
}
/* draggable device rows: text not selectable (a grab that fails to start a
   drag must not fall back to a UI-wide text selection) */
.stock-cards .dcim-table tbody tr:has(.dcim-drag-dev),
.stock-cards .dcim-table table.q-table tbody tr:has(.dcim-drag-dev) {
    user-select: none;
}
body.dcim-dragging, body.dcim-dragging * { cursor: grabbing !important; }
'''



