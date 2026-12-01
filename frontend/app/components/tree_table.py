"""Unified emulated-tree table (v7.97 treeview unification).

QTable has no native tree mode and ag-Grid's is enterprise-only, so both
DCIM trees (sites/rooms on /dcim/sites, site>room>rack on /dcim/racks)
emulate one with FLAT rows. They used to carry two hand-written,
drifting name-slot templates; this component replaces them with ONE
template driven by explicit row conventions:

Row fields consumed by the generic name slot
--------------------------------------------
- ``indent``:      left padding in px (depth-driven by the builder);
- ``flag``:        hidden-flag CSS class (``site-sel-flag``...) painted
  when ``selected`` — the page CSS ``tr:has(td .flag)`` does the row
  highlight, UNCHANGED by this component;
- ``icon_html``:   raw SVG string rendered with v-html (map pins/labels);
- ``picto``:       ``{'bg':..., 'border':...}`` renders the small status
  block (rack rows) instead of an icon; ``dot`` (count) adds the green
  occupancy dot on the picto;
- ``has_children``/``expanded``: fold state;
- ``chevron``:     ``'before'`` (icon toggles, sites), ``'after'``
  (whole ROW toggles — the click lives on the row div, chevron is
  display-only at the end, racks sites), or ``''`` (leaf);
- ``name_class``:  text styling (bold site rows, plain leaves);
- ``expand_tip``/``collapse_tip``: chevron tooltips (optional);
- ``tip``:        whole-row tooltip (optional) — e.g. the rack rows
  carry "Rack <name> (<status>) — empty / N device(s)".

The toggle ALWAYS emits ``toggle`` with the row; row clicks stay the
page's business (``rowClick`` handler passed by the caller) — selection,
map/plan binding and fold-state persistence are NOT part of the
component.
"""

from __future__ import annotations

from nicegui import ui

import ui_kit

TREE_NAME_SLOT = '''
    <!-- v8.x: the WHOLE name cell is the drag source (not just the inner
         .row div) — grabbing the cell padding used to find no draggable
         ancestor and fell back to TEXT SELECTION instead of a drag. The
         @dragstart lives on the q-td (not the div) so it fires whichever
         element inside the cell actually started the drag. -->
    <!-- v8.x: data-rack-h carries the device height in U when the row is a
         rack-view drag source — the delegated dragover listener
         (__rackDndHl) reads it to paint the U footprint. Null removes
         the attribute, so plain tree rows are unaffected. -->
    <q-td :props="props"
          :class="props.row.draggable ? 'dcim-drag-dev' : ''"
          :draggable="!!props.row.draggable"
          :data-rack-h="props.row.rack_h != null ? String(props.row.rack_h) : null"
          @dragstart="$parent.$emit('rowdragstart', props.row)">
        <div v-if="props.row.flag && props.row.selected"
             :class="props.row.flag" style="display:none"></div>
        <!-- NO @click on the row div: a conditional @click.stop swallowed
             every rowClick (the .stop modifier is unconditional) and
             killed row selection (v7.99 regression of the unification).
             Row-level toggling is handled by the PAGE's rowClick
             handler (see racks.py _tree_click), so the click always
             propagates to the <tr>. -->
        <div class="row items-center no-wrap"
             :class="props.row.row_class || ''"
             :style="'padding-left:' + (props.row.indent || 0) + 'px; gap: 4px;'">
            <q-icon v-if="props.row.has_children && props.row.chevron === 'before'"
                    :name="props.row.expanded ? 'keyboard_arrow_down'
                                              : 'keyboard_arrow_right'"
                    size="1.2rem" color="grey-7" class="cursor-pointer"
                    @click.stop="$parent.$emit('toggle', props.row)">
                <q-tooltip v-if="props.row.expand_tip">{{
                    props.row.expanded ? (props.row.collapse_tip
                                          || props.row.expand_tip)
                                       : props.row.expand_tip }}</q-tooltip>
            </q-icon>
            <span style="position:relative;display:inline-flex;flex-shrink:0;">
                <span v-if="props.row.icon_html" v-html="props.row.icon_html"
                      style="display:inline-flex;line-height:0;"></span>
                <span v-else-if="props.row.picto"
                      :style="'width:8px;height:14px;background:'
                              + (props.row.picto.bg || 'var(--accent)')
                              + ';border:1px solid '
                              + (props.row.picto.border || 'var(--border)')
                              + ';border-radius:2px;display:inline-block;'"></span>
                <span v-if="props.row.dot"
                      :style="'position:absolute;top:-3px;right:-4px;width:7px;'
                              + 'height:7px;border-radius:50%;background:'
                              + (props.row.dot_color || '#22c55e')
                              + ';border:1px solid #fff;'"></span>
            </span>
            <span :class="props.row.name_class || 'text-sm'">{{
                props.row.name }}</span>
            <q-icon v-if="props.row.has_children && props.row.chevron === 'after'"
                    :name="props.row.expanded ? 'keyboard_arrow_down'
                                              : 'keyboard_arrow_right'"
                    size="1.2rem" color="grey-7"></q-icon>
            <q-tooltip v-if="props.row.tip">{{ props.row.tip }}</q-tooltip>
        </div>
    </q-td>
'''


# Info column (count / model): when the row is draggable, the WHOLE cell
# is a drag source (not just the name cell) and carries the dcim-drag-dev
# class so the delegated dragstart handler (closest('.dcim-drag-dev'))
# recognizes it (v8.x: drag must start from the model column too).
TREE_INFO_SLOT = '''
    <q-td :props="props"
          :class="props.row.draggable ? 'dcim-drag-dev' : ''"
          :draggable="!!props.row.draggable"
          :data-rack-h="props.row.rack_h != null ? String(props.row.rack_h) : null"
          @dragstart="$parent.$emit('rowdragstart', props.row)">
        <span v-if="props.row.gauge != null" data-tree-gauge
              style="display:inline-block;width:46px;height:7px;
                     background:var(--faint);border-radius:4px;
                     overflow:hidden;vertical-align:middle;">
            <span :style="'display:block;height:100%;width:'
                          + Math.min(100, Math.max(0, props.row.gauge)) + '%;'
                          + 'background:' + (props.row.gauge >= 80 ? '#ef4444'
                                           : props.row.gauge >= 60 ? '#f59e0b'
                                           : '#22c55e') + ';'"></span>
            <q-tooltip v-if="props.row.gauge_tip">{{ props.row.gauge_tip }}</q-tooltip>
        </span>
        <span v-else-if="props.row.info_tip">{{ props.value }}
            <q-tooltip>{{ props.row.info_tip }}</q-tooltip>
        </span>
        <template v-else>{{ props.value }}</template>
    </q-td>
'''


def tree_table(rows: list, columns: list, handlers: dict,
               css_classes: str = 'w-full dcim-table',
               info_column: str = 'info'):
    """One emulated-tree ui.table: flat rows, pagination disabled (a
    branch must never end up on a separate page from its parent) and the
    generic name slot. ``handlers`` maps event names to the page's own
    callbacks (rowClick, toggle, row actions...)."""
    # Trees are never sortable: row order IS the hierarchy (sorting would
    # scatter children away from their parent), and the sort icon in the
    # header cell overflowed by a few px -> a permanent horizontal
    # scrollbar on .q-table__middle at ANY card width.
    columns = [{**c, 'sortable': c.get('sortable', False)} for c in columns]
    tbl = ui_kit.table(columns=columns, rows=rows, row_key='uid',
                   pagination=0).classes(css_classes)
    tbl.add_slot('body-cell-name', TREE_NAME_SLOT)
    if any(c.get('name') == info_column for c in columns):
        tbl.add_slot(f'body-cell-{info_column}', TREE_INFO_SLOT)
    for event, handler in handlers.items():
        tbl.on(event, handler)
    return tbl
