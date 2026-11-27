"""Persistent Ctrl+Z undo stack for the DCIM pages (v8.25).

The stack lives in ``app.storage.user`` (NOT in the per-page ``state`` dict)
so the history survives page reloads and tab switches. Entries are plain
JSON-serializable descriptors — closures would not survive storage:

    {'op': 'patch'|'put'|'post'|'delete'|'restore',
     'path': '/dcim/racks/3',            # restore: POST <path>/restore
     'json': {...} | None,               # replayed payload (None for delete)
     'msg': 'dcim.undo.action',          # toast i18n key
     'label': 'R01'}                     # optional {name} for the toast

Shared by the sites page (map moves, site/room/stock edits + deletes) and
the room plan (rack moves/rotations/nudges, rack add/edit/delete, room
edits) — one global history, LIFO.
"""

from __future__ import annotations

from nicegui import app

from components.notifications import notify
from services.i18n import t

_STACK_KEY = 'dcim_undo_stack'
_MAX = 50  # bounded: a stale session must not grow the storage forever


def _stack() -> list:
    st = app.storage.user.get(_STACK_KEY)
    if not isinstance(st, list):
        st = []
    return st


def push(entry: dict) -> None:
    st = _stack()
    st.append(entry)
    app.storage.user[_STACK_KEY] = st[-_MAX:]


def push_edit(method: str, path: str, prev: dict,
              msg: str = 'dcim.undo.action') -> None:
    """Undo of an EDIT: replay the previous field values."""
    push({'op': method, 'path': path, 'json': prev, 'msg': msg})


def push_restore(kind: str, obj_id: int) -> None:
    """Undo of a DELETE: the backend soft-deletes (deleted_at), so the
    undo is a restore of the SAME row (id, position, links preserved)."""
    push({'op': 'restore', 'path': f'/dcim/{kind}s/{obj_id}',
          'msg': 'dcim.undo.action'})


def push_remove(path: str) -> None:
    """Undo of a CREATE (catalog entries stay hard-deleted): soft/hard
    delete the freshly created row."""
    push({'op': 'delete', 'path': path, 'json': None,
          'msg': 'dcim.undo.action'})


def undo_last() -> None:
    """Ctrl+Z: pop and replay the last entry (repeatable, one per press)."""
    st = _stack()
    if not st:
        notify(t('dcim.map.nothing_undo'), type='info')
        return
    entry = st.pop()
    app.storage.user[_STACK_KEY] = st
    from views.dcim.common import _call  # lazy: common imports this module
    op = entry.get('op')
    path = entry.get('path') or ''
    js = entry.get('json')
    if op == 'restore':
        ok = _call('post', path + '/restore')
    elif js is not None:
        ok = _call(op, path, json=js)
    else:
        ok = _call(op, path)
    if ok:
        msg = t(entry.get('msg') or 'dcim.undo.action')
        label = entry.get('label')
        if label and '{name}' in msg:
            msg = msg.format(name=label)
        notify(msg, type='positive')
