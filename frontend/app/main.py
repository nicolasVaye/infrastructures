"""Application entry point: page routing, shared layout decorator and run targets."""

import json
import logging
import os
import secrets
from functools import wraps
from pathlib import Path

from fastapi import Request, Response
from fastapi.responses import FileResponse

# engine.io caps how many socket packets one HTTP payload may carry (16 by
# default). After a server restart, the browser's socket.io client replays its
# whole queued event buffer over long-polling and the payload is rejected with
# 'ValueError: Too many packets in payload' — every UI event (and the click
# that triggered it) is then silently lost. Raise the cap BEFORE importing
# nicegui (recommended fix, see zauberzeug/nicegui#209).
from engineio.payload import Payload
Payload.max_decode_packets = 500

from nicegui import app, ui

import header
from core import security
from core.database import init_db
from core.logging_config import setup_logging
from services import i18n

# Served as a static file and linked with an mtime cache-buster, so editing the
# stylesheet only needs a browser refresh, not a server restart.
_CSS_PATH = Path(__file__).parent / 'assets' / 'css' / 'global-css.css'


_SHARED_HEAD_ADDED = False


def _add_global_css(shared: bool = False) -> None:
    # The shared head HTML is NOT idempotent in NiceGUI: with_base_layout
    # runs on every page build and each call appended ANOTHER <link> —
    # after ~10 navigations the stylesheet was loaded 10 times (every rule
    # fought itself 10-fold). The guard keeps ONE link per browser load.
    global _SHARED_HEAD_ADDED
    if shared and _SHARED_HEAD_ADDED:
        return
    version = int(_CSS_PATH.stat().st_mtime)
    ui.add_head_html(f'<link rel="stylesheet" href="/assets/css/global-css.css?v={version}">', shared=shared)
    if shared:
        _SHARED_HEAD_ADDED = True

# Configure application-wide rolling logging before anything else emits records
setup_logging()

logger = logging.getLogger(__name__)

# Initialize the database and seed the default admin (admin/admin) on first run
init_db()

# Apply middlewares
app.add_middleware(security.AuthMiddleware)
app.add_middleware(security.SecurityHeadersMiddleware)

# CookieRotationGuard must sit OUTERMOST (outside NiceGUI's session
# middleware, which appends Set-Cookie to every response it sees) — it is
# registered on startup, AFTER ui.run() has added the session middlewares.
# Starlette refuses add_middleware once the stack is built (first lifespan
# call), so invalidate it first: the NEXT request rebuilds the chain with
# the guard outermost, able to strip Set-Cookie from session-less public
# routes. See the class docstring for why this matters (WebKitGTK favicon
# probes rotated the session cookie → F5 logout in Epiphany).
def _install_cookie_guard() -> None:
    app.middleware_stack = None
    app.add_middleware(security.CookieRotationGuard)


app.on_startup(_install_cookie_guard)

# Health check endpoint: bypasses auth middleware, always returns 200
@app.get('/health')
async def health() -> Response:
    return Response(content='ok', media_type='text/plain', status_code=200)


@app.post('/sidebar-width')
async def set_sidebar_width(request: Request) -> Response:
    """Persist the drawer width chosen with the sidebar splitter.

    The splitter drag/click runs client-side (see _SIDEBAR_SPLITTER_JS) for
    smooth live resizing; this endpoint only stores the final width so the
    next page render (any tab, storage is per user) restores it.
    """
    try:
        payload = await request.json()
        width = int(payload.get('width', 240))
    except Exception:  # noqa: BLE001  malformed payloads fall back to default
        width = 240
    width = max(56, min(400, width))  # 56 = icon-only mini width
    from core.database import set_ui_pref
    set_ui_pref('sidebar-width', width)  # local storage + backend JSON
    return Response(content='{"ok": true}', media_type='application/json')


@app.post('/dcim-plan-widths')
async def set_dcim_plan_widths(request: Request) -> Response:
    """Persist one /dcim column state (vertical splitters):
    side='left' = the tree selection box, side='right' = the property
    panel. ``width`` = the dragged column width; ``collapsed`` = the
    splitter was CLICKED (mini strip) — stored separately so the last
    real width survives a collapse."""
    try:
        payload = await request.json()
        side = payload.get('side')
        # PER-PAGE keys: the column widths are separate for /dcim/sites
        # and /dcim/racks (the plain keys remain as the fallback).
        page = payload.get('page') if payload else 'racks'
        page = page if page in ('sites', 'racks') else 'racks'
    except Exception:  # noqa: BLE001
        return Response(content='{"ok": false}', media_type='application/json')
    from core.database import set_ui_pref
    if side in ('left', 'right'):
        if 'collapsed' in payload:
            set_ui_pref(f'dcim-collapsed-{side}-{page}',
                        bool(payload.get('collapsed')))
        if payload.get('width'):
            width = max(48, min(520, int(payload['width'])))
            key = (f'dcim-tree-width-{page}' if side == 'left'
                   else f'dcim-panel-width-{page}')
            set_ui_pref(key, width)
    return Response(content='{"ok": true}', media_type='application/json')


@app.post('/dcim-plan-height')
async def set_dcim_plan_height(request: Request) -> Response:
    """Persist the measured PLAN AREA height (the .room-plan-wrap, which
    fills the full-height middle pane on /dcim/sites: row height minus
    the toggle row and the plan header card), so the room-plan fit scale
    follows the real pane (the __planSizeRow JS in _PLAN_JS posts it on
    resize and on entering plan mode)."""
    try:
        payload = await request.json()
        height = int(payload.get('height', 420))
    except Exception:  # noqa: BLE001
        height = 420
    # Floor 100 (was 200): the clamp must stay BELOW the smallest real wrap
    # — at a short viewport the wrap can be ~180 px, and clamping the posted
    # height to 200 made the fit canvas (posted-16) overflow the wrap at
    # 100% zoom. The plan area scrolls/zooms anyway, a degenerate floor only
    # breaks the fit invariant.
    height = max(100, min(2400, height))
    from core.database import set_ui_pref
    set_ui_pref('dcim-plan-height', height)
    return Response(content='{"ok": true}', media_type='application/json')


@app.post('/dcim-map-size')
async def set_dcim_map_size(request: Request) -> Response:
    """Persist the measured LEAFLET viewport size (clientWidth/Height in
    px), posted by _MAP_SIZE_JS on map init, window resize and splitter
    drags (ResizeObserver). The server needs it to tell whether a
    selected site/room is ALREADY inside the viewport, so selecting it
    does not recenter/re-zoom the map when unnecessary (v7.65)."""
    try:
        payload = await request.json()
        w = max(0, min(4000, int(payload.get('w') or 0)))
        h = max(0, min(4000, int(payload.get('h') or 0)))
    except Exception:  # noqa: BLE001
        w = h = 0
    if w and h:
        from core.database import set_ui_pref
        set_ui_pref('dcim-map-size', {'w': w, 'h': h})
    return Response(content='{"ok": true}', media_type='application/json')


@app.get('/avatar')
async def avatar() -> Response:
    """Serve the connected user's avatar image, straight from the backend.

    The session cookie (app.storage.user) never carries the avatar itself —
    only a version counter — so the browser always loads it from here. The
    route is protected by the auth middleware like any page; the browser
    sends the session cookie along with the <img> request.

    v2: /auth/me no longer embeds the (potentially huge) base64 avatar —
    the image now comes from the dedicated GET /users/{id}/avatar route.
    """
    from fastapi.responses import Response as _Resp
    from core.database import make_client, sync_tokens_to_storage

    client = make_client()
    try:
        me = client.get('/auth/me') or {}
        if not me.get('has_avatar'):
            return _Resp(status_code=404)
        raw = client.get_raw(f"/users/{me['id']}/avatar")
    except Exception:  # noqa: BLE001 — backend down / auth expired
        return _Resp(status_code=404)
    finally:
        sync_tokens_to_storage(client)
        client.close()
    return _Resp(
        content=raw.content, media_type=raw.headers.get('content-type') or 'image/png',
        headers={'Cache-Control': 'private, max-age=86400'},
    )


@app.get('/users/{user_id}/avatar')
async def user_avatar(user_id: int) -> Response:
    """Serve ANY user's avatar (admin views: Users and Sessions tables).

    Same pattern as /avatar: the browser <img> carries only the session
    cookie; this route forwards the viewer's backend token server-side. The
    backend enforces access (self avatar, or admin for anyone else's).
    """
    from fastapi.responses import Response as _Resp
    from core.database import make_client, sync_tokens_to_storage

    client = make_client()
    try:
        raw = client.get_raw(f'/users/{user_id}/avatar')
    except Exception:  # noqa: BLE001 — backend down / auth expired / 403-404
        return _Resp(status_code=404)
    finally:
        sync_tokens_to_storage(client)
        client.close()
    return _Resp(
        content=raw.content, media_type=raw.headers.get('content-type') or 'image/png',
        headers={'Cache-Control': 'private, max-age=86400'},
    )


@app.get('/dcim-attachment/{attachment_id}')
async def dcim_attachment(attachment_id: int, inline: bool = False) -> Response:
    """Proxy a DCIM document download (quote, PO, maintenance, invoice, photos).

    Same pattern as /avatar: the browser download request carries only the
    session cookie; the viewer's backend token is forwarded server-side and
    the backend enforces authentication. The Content-Disposition returned
    by the API already carries the original filename. `?inline=1` serves the
    attachment inline (<img> display: model photos in the rack elevation map)
    instead of forcing a download.
    """
    from fastapi.responses import Response as _Resp
    from core.database import make_client, sync_tokens_to_storage

    client = make_client()
    try:
        raw = client.get_raw(f'/dcim/attachments/{attachment_id}/download')
    except Exception:  # noqa: BLE001 — backend down / auth expired / 404
        return _Resp(status_code=404)
    finally:
        sync_tokens_to_storage(client)
        client.close()
    return _Resp(
        content=raw.content,
        media_type=raw.headers.get('content-type') or 'application/octet-stream',
        headers={
            'Content-Disposition':
                ('inline' if inline else
                 raw.headers.get('content-disposition')
                 or f'attachment; filename="attachment-{attachment_id}"'),
            'Cache-Control': 'private, no-cache',
        },
    )


# Application logo, straight from the backend's app_settings table (uploaded
# by the admin on the App Settings page). Public and unauthenticated: the
# browser needs it for the favicon and the login page BEFORE any sign-in.
# Falls back to the bundled asset when no custom logo is configured; the
# process-level TTL cache (core.backend_assets) keeps the 404 "no logo"
# misses out of the backend logs — one probe per minute instead of one per
# page load — and is invalidated by the settings page right after an upload.
_LOGO_FALLBACK = Path(__file__).parent / 'assets' / 'images' / 'logo.svg'


def _backend_logo(path: str) -> tuple[bytes, str] | None:
    """Fetch a logo payload from the backend (unauthenticated, public route)."""
    from core.backend_assets import backend_asset
    return backend_asset(path)


@app.get('/logo')
async def logo() -> Response:
    fetched = _backend_logo('/app/logo')
    if fetched is None:
        return FileResponse(_LOGO_FALLBACK, media_type='image/svg+xml',
                            headers={'Cache-Control': 'no-cache'})
    raw, mime = fetched
    return Response(content=raw, media_type=mime,
                    headers={'Cache-Control': 'no-cache'})


@app.get('/favicon.ico')
async def favicon() -> Response:
    """Serve the tab icon: the admin-uploaded logo (ICO generated server-side),
    falling back to the bundled SVG logo."""
    fetched = _backend_logo('/app/logo.ico')
    if fetched is not None:
        raw, _mime = fetched
        return Response(content=raw, media_type='image/x-icon',
                        headers={'Cache-Control': 'no-cache'})
    return FileResponse(_LOGO_FALLBACK, media_type='image/svg+xml',
                        headers={'Cache-Control': 'no-cache'})


# PWA / apple icons, regenerated server-side from the uploaded logo (see
# backend GET /app/logo/icons/{name}). The old static PNGs under
# assets/icons were deleted: they went stale as soon as the admin uploaded a
# new logo. When no PNG exists (SVG logo, or none configured) the bundled
# logo.svg is served instead — browsers accept SVG icons everywhere except
# the apple-touch-icon, which iOS then simply ignores.
# FileResponse extends Response, so the annotation stays Response (a
# Response | FileResponse union is not a valid Pydantic response model).
def _serve_icon(name: str) -> Response:
    fetched = _backend_logo(f'/app/logo/icons/{name}')
    if fetched is not None:
        raw, _mime = fetched
        return Response(content=raw, media_type='image/png',
                        headers={'Cache-Control': 'no-cache'})
    return FileResponse(_LOGO_FALLBACK, media_type='image/svg+xml',
                        headers={'Cache-Control': 'no-cache'})


@app.get('/icon-192.png')
async def icon_192() -> Response:
    return _serve_icon('icon-192.png')


@app.get('/icon-512.png')
async def icon_512() -> Response:
    return _serve_icon('icon-512.png')


@app.get('/icon-maskable-512.png')
async def icon_maskable_512() -> Response:
    return _serve_icon('icon-maskable-512.png')


@app.get('/apple-touch-icon.png')
async def apple_touch_icon() -> Response:
    return _serve_icon('apple-touch-icon.png')

from views import (
    dashboard_content,
    design_system_content,
    shipping_content,
    production_content,
    orders_content,
    pallets_content,
    packings_content,
    icons_content,
    examples_content,
    demo_content,
    passwords_content,
    settings_content,
    user_settings_content,
    users_content,
    audit_content,
    sessions_content,
    jobs_content,
    idps_content,
    dcim_content,
    print_demo_content,
    workers_content,
    job_secrets_content,
    job_sources_content,
)
from views.dcim import devices_netbox as devices_netbox_content
import views.login_content  # noqa: F401  registers the /login route
import views.oidc_callback_content  # noqa: F401  registers the /auth/oidc/callback route
import views.change_password_content  # noqa: F401  registers the /change-password route
from components import print_component

# Config (resolved next to this file so the app also boots from any cwd,
# e.g. pytest's NiceGUI user-simulation which runs app/main.py via runpy)
with open(Path(__file__).parent / 'config.json') as f:
    config = json.load(f)

appName    = config["appName"]
appVersion = config["appVersion"]
appPort    = config["appPort"]

# Absolute (next to this file) so the app boots from any cwd (pytest simulation)
app.add_static_files('/assets', str(Path(__file__).parent / 'assets'))


# Progressive Web App: manifest, service worker and install/head tags.
# /manifest.json and /sw.js are allow-listed in core.security so they bypass auth.
_SW_PATH = Path(__file__).parent / 'assets' / 'pwa' / 'sw.js'


@app.get('/manifest.json')
async def pwa_manifest() -> Response:
    # Icons come from the logo upload (backend-generated PNGs). When the
    # logo is an SVG — or none is configured — no PNG exists and the SVG
    # itself is the icon (served by the /icon-*.png routes).
    fetched = _backend_logo('/app/logo/icons/icon-192.png')
    if fetched is not None:
        icons = [
            {'src': '/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
            {'src': '/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
            {'src': '/icon-maskable-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
        ]
    else:
        icons = [{'src': '/logo', 'sizes': 'any', 'type': 'image/svg+xml', 'purpose': 'any'}]
    manifest = {
        'name': appName,
        'short_name': appName,
        'description': f'{appName} progressive web app.',
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'orientation': 'any',
        'background_color': '#ffffff',
        'theme_color': '#18181b',
        'icons': icons,
    }
    return Response(content=json.dumps(manifest), media_type='application/manifest+json')


@app.get('/sw.js')
async def pwa_service_worker() -> FileResponse:
    # Served from root so its scope covers the whole origin.
    return FileResponse(
        _SW_PATH,
        media_type='application/javascript',
        headers={'Service-Worker-Allowed': '/', 'Cache-Control': 'no-cache'},
    )


_PWA_HEAD = f'''<link rel="manifest" href="/manifest.json">
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="icon" href="/logo" type="image/svg+xml">
<meta name="theme-color" content="#18181b">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="{appName}">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<script>
if ('serviceWorker' in navigator) {{
  window.addEventListener('load', function () {{
    navigator.serviceWorker.register('/sw.js').then(function (reg) {{
      // Check for an updated worker on EVERY load: without this, browsers
      // only re-fetch sw.js every ~24h and users keep a stale CSS/JS cache
      // after a deploy ("the fix changed nothing" although it shipped).
      reg.update().catch(function () {{}});
    }}).catch(function (e) {{ console.error('SW registration failed', e); }});
  }});
}}
</script>'''

ui.add_head_html(_PWA_HEAD, shared=True)


# Watches for a logout happening in another tab of the same browser. The
# logging-out tab writes localStorage['infra-logout-at']; the 'storage' event
# fires instantly in every OTHER tab (shared NiceGUI storage.user means the
# heartbeat alone cannot detect this — the first tab to react clears the
# shared storage and the others are left with nothing to check).
_LOGOUT_WATCHER_JS = '''<script>
window.addEventListener('storage', function (e) {
  if (e.key === 'infra-logout-at' && e.newValue) { window.location.href = '/login'; }
});
</script>'''


# Sidebar splitter: the vertical handle on the drawer's right border can be
# DRAGGED to resize the nav bar live (56–400 px) or CLICKED to toggle between
# icon-only (100 px) and standard (240 px) width. Everything happens in the
# browser for smoothness; only the final width is POSTed to /sidebar-width so
# the server-side render (and every other tab of the same user) restores it.
# Label visibility is CSS-driven: 'sidebar-wide' on <body> shows the text
# labels, otherwise the labels collapse to icons and the hover hints show.
_SIDEBAR_SPLITTER_JS = '''<script>
(function () {
  var MINW = 56, MAXW = 400, TOGGLE = 240, WIDE = 180;
  // Must match the drawer's breakpoint=1024 prop (header.py): below it
  // Quasar switches the drawer to overlay/mobile mode and owns its width —
  // our inline overrides only apply in standard mode.
  var BREAKPOINT = 1024;
  function inStandardMode() { return window.innerWidth >= BREAKPOINT; }

  // Last width APPLIED to the drawer (its CSS target). getBoundingClientRect
  // must never feed a new gesture: mid-animation it returns a transient
  // value, which made the handle jump and drift away from the drawer edge.
  var currentW = 0;
  // rAF follower id while the drawer's CSS transition runs (click-toggle).
  var follower = 0;

  function get(name) { return document.querySelector(name); }
  // The drawer carries data-testid=nav-drawer (header.py): select it and
  // the page container WITHOUT any Quasar .q-* class literal, so this
  // file can leave LEGACY_APP_Q_FILES (ui_kit conventions).
  // header.py puts data-testid=nav-drawer on the drawer CONTENT div; the
  // <aside> drawer itself is its closest('aside'), wrapped in a container
  // div whose nextElementSibling is the page container.
  function drawerEl() {
    var c = get('[data-testid=nav-drawer]');
    return c ? (c.closest('aside') || c) : null;
  }
  function pageContainer() {
    var d = drawerEl();
    var w = d ? d.parentElement : null;
    return w ? w.nextElementSibling : null;
  }

  function apply(w, persist) {
    currentW = w;
    var handle = get('.sidebar-collapse-handle');
    var drawer = drawerEl();
    if (handle) {
      // The handle itself is anchored to the drawer by CSS (absolute,
      // right: -5px): its position needs NO sync here — it follows the
      // drawer through every phase, drag, animation or model restore.
      var icon = handle.querySelector('.sidebar-collapse-handle-icon');
      if (icon) { icon.textContent = (w >= WIDE) ? 'chevron_left' : 'chevron_right'; }
    }
    if (drawer) { drawer.style.width = w + 'px'; }
    // Quasar sizes the page container from the DRAWER MODEL width; our JS
    // resize diverges from it, so the padding must follow manually —
    // without this the sub-pages never gained/lost space on resize.
    var container = pageContainer();
    if (container) { container.style.paddingLeft = w + 'px'; }
    var wide = w >= WIDE;
    document.querySelectorAll('.sidebar-label').forEach(function (l) {
      l.classList.toggle('expanded', wide);
      l.classList.toggle('collapsed', !wide);
    });
    document.body.classList.toggle('sidebar-wide', wide);
    if (persist) {
      fetch('/sidebar-width', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ width: w })
      }).catch(function () {});
    }
  }

  // While the drawer animates (click-toggle), keep the page container's
  // padding glued to the drawer's LIVE width each frame: Quasar sizes it
  // from the drawer MODEL, so our JS-driven target width must be tracked
  // manually until the transition lands (the handle needs no tracking —
  // CSS anchors it to the drawer edge).
  function followDrawer() {
    if (follower) { cancelAnimationFrame(follower); }
    function step() {
      var drawer = drawerEl();
      var container = pageContainer();
      if (!drawer) { follower = 0; return; }
      var w = Math.round(drawer.getBoundingClientRect().width);
      if (container) { container.style.paddingLeft = w + 'px'; }
      if (Math.abs(w - currentW) > 0.5) {
        follower = requestAnimationFrame(step);
      } else {
        if (container) { container.style.paddingLeft = currentW + 'px'; }
        follower = 0;
      }
    }
    follower = requestAnimationFrame(step);
  }

  // Initial sync: server-side rendering sets the drawer width but not the
  // body's sidebar-wide state (label visibility), so reflect both once the
  // drawer hits the DOM. The handle needs nothing: CSS anchors it.
  var tries = 0;
  var initTimer = setInterval(function () {
    var drawer = drawerEl();
    if (drawer) {
      currentW = Math.round(drawer.getBoundingClientRect().width) || TOGGLE;
      document.body.classList.toggle('sidebar-wide', currentW >= WIDE);
      clearInterval(initTimer);
      // Re-sync on any FOREIGN width change of the drawer: entering the
      // tablet/phone breakpoint hides it, and coming back above the
      // breakpoint Quasar re-renders it at the MODEL width — the labels
      // and the page-container padding then no longer match. Dragging and
      // the click-toggle animation are excluded (they drive the width
      // themselves).
      if (typeof ResizeObserver !== 'undefined') {
        var ro = new ResizeObserver(function () {
          if (dragging || follower || !currentW) { return; }
          var d = drawerEl();
          if (!d) { return; }
          var w = Math.round(d.getBoundingClientRect().width);
          if (!w || w === currentW) { return; }
          // FOREIGN width change (Quasar re-rendering the drawer at its
          // MODEL width after a breakpoint round-trip, e.g. window shrunk
          // below 1024 then maximized): our currentW is the user's truth —
          // RE-ASSERT it, do NOT adopt the model's width (adopting+persisting
          // silently undid the user's collapse to mini after a maximize).
          if (inStandardMode()) { apply(currentW, false); }
        });
        ro.observe(drawer);
        // QLayout also re-asserts the page container's padding-left from the
        // drawer MODEL width on layout updates that are neither window
        // resizes nor drawer resizes — e.g. OPENING A QDIALOG (body gets
        // q-body--prevent-scroll): drawer 56px + padding 240px = the page
        // visibly "resizes" when a popup opens, and stays wrong after close.
        // The drawer element itself keeps our inline width, so watching the
        // drawer (ResizeObserver above) never fires — watch the container's
        // inline style directly and re-assert our width.
        var cont = pageContainer();
        if (cont && typeof MutationObserver !== 'undefined') {
          new MutationObserver(function () {
            if (dragging || follower || !currentW) { return; }
            if (!inStandardMode()) { return; }
            if (cont.style.paddingLeft !== currentW + 'px') {
              apply(currentW, false);
            }
          }).observe(cont, { attributes: true, attributeFilter: ['style'] });
        }
      }
    } else if (++tries > 150) { clearInterval(initTimer); }
  }, 200);

  // QLayout re-asserts the page container's padding-left from the drawer's
  // MODEL width on EVERY window resize (maximize included) — our inline
  // padding is overwritten while the drawer element keeps our inline width:
  // drawer 56 px + padding 240 px = the big empty gap between nav-bar and
  // content after maximizing a collapsed sidebar. Re-assert both inline
  // values from currentW after each resize (rAF + a debounced pass, so we
  // run AFTER QLayout's own resize handler whatever the registration order),
  // but only in standard mode — in overlay/mobile mode Quasar owns the layout.
  function reassert() {
    if (dragging || follower || !currentW) { return; }
    if (!inStandardMode()) { return; }
    apply(currentW, false);
  }
  var resizeT = 0;
  window.addEventListener('resize', function () {
    requestAnimationFrame(reassert);
    if (resizeT) { clearTimeout(resizeT); }
    resizeT = setTimeout(reassert, 150);
  });

  var dragging = false, moved = false, startX = 0, startW = TOGGLE;

  function beginDrag(x) {
    if (follower) { cancelAnimationFrame(follower); follower = 0; }
    dragging = true; moved = false;
    startX = x;
    startW = currentW || TOGGLE;  // never read a mid-animation rect here
    var drawer = drawerEl();
    if (drawer) { drawer.style.transition = 'none'; }
  }

  function moveDrag(x) {
    if (!dragging) { return; }
    var dx = x - startX;
    if (Math.abs(dx) > 3) { moved = true; }
    apply(Math.min(MAXW, Math.max(MINW, startW + dx)), false);
  }

  function endDrag(x) {
    if (!dragging) { return; }
    dragging = false;
    var drawer = drawerEl();
    if (drawer) { drawer.style.transition = ''; }
    var w;
    if (moved) {
      w = Math.round(Math.min(MAXW, Math.max(MINW, startW + x - startX)));
      apply(w, false);
    } else {
      // Simple click: toggle icon-only <-> standard width. The drawer then
      // ANIMATES: the rAF follower keeps the page-container padding glued
      // to the drawer's live width (the handle follows on its own).
      w = (startW < WIDE) ? TOGGLE : MINW;
      apply(w, false);
      followDrawer();
    }
    fetch('/sidebar-width', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ width: w })
    }).catch(function () {});
  }

  document.addEventListener('mousedown', function (ev) {
    if (ev.target.closest && ev.target.closest('.sidebar-collapse-handle')) {
      ev.preventDefault();
      beginDrag(ev.clientX);
    }
  });
  document.addEventListener('mousemove', function (ev) { moveDrag(ev.clientX); });
  document.addEventListener('mouseup', function (ev) { endDrag(ev.clientX); });

  document.addEventListener('touchstart', function (ev) {
    if (ev.target.closest && ev.target.closest('.sidebar-collapse-handle')) {
      beginDrag(ev.touches[0].clientX);
    }
  }, { passive: true });
  document.addEventListener('touchmove', function (ev) {
    if (dragging) { moveDrag(ev.touches[0].clientX); }
  }, { passive: true });
  document.addEventListener('touchend', function (ev) {
    if (dragging) { endDrag((ev.changedTouches[0] || {}).clientX || startX); }
  });
})();
</script>'''


# Base layout decorator: applies theme, global CSS and sidebar shell
def with_base_layout(route_handler):
    @wraps(route_handler)
    def wrapper(*args, **kwargs):
        from services import theme as theme_service
        theme_service.apply(theme_service.current())
        _add_global_css(shared=True)
        if not getattr(_add_global_css, '_icons_added', False):
            ui.add_head_html('<link rel="stylesheet" href="/assets/css/icons.css">', shared=True)
            ui.add_head_html(_LOGOUT_WATCHER_JS, shared=True)
            _add_global_css._icons_added = True

        # Preload avoids a layout-shift flash when the sidebar logo first renders
        ui.add_head_html('<link rel="preload" href="/logo" as="image">')



        # Merge the durable per-user UI prefs (backend JSON) into the
        # session storage BEFORE any default is applied — once per session.
        if app.storage.user.get('authenticated', False):
            from core.database import load_ui_prefs
            load_ui_prefs()
        if 'sidebar-width' not in app.storage.user:
            app.storage.user['sidebar-width'] = 240
        ui.add_head_html(_SIDEBAR_SPLITTER_JS, shared=True)
        # Page-wide drag cursor: during a native HTML5 drag the cursor icon
        # comes from dropEffect (CSS cursor is ignored), so force
        # 'move' + cancel dragover page-wide while a drag is active.
        from views.dcim_assets import DRAG_CURSOR_JS
        ui.add_head_html(DRAG_CURSOR_JS, shared=True)

        # Heartbeat so the backend knows this client is connected. It also
        # watches for session revocation (logout/kick in another tab) and
        # redirects to /login when it happens — hence the short interval.
        if app.storage.user.get('authenticated', False):
            from services import api_client
            from views._common import debug_timer
            debug_timer(15.0, api_client.heartbeat, 'heartbeat',
                        page_scoped=False)
            # Live push (SSE per tab): instant propagation of avatar/name
            # changes, session revocations and job updates.
            from services import events_client
            events_client.install_event_listener()
            # Admin elevation dialog (2FA): created once per client in
            # the stable layout context so any 403 handler can open it.
            # install() also primes the elevation gauge poll — the gauge
            # itself lives in the header account button's background.
            from components.elevation import ensure_dialog, install
            ensure_dialog()
            install()

        # Identity propagation across tabs: app.storage.user is per-BROWSER,
        # so a login or logout performed in ANOTHER tab swaps the identity
        # under this page's feet. The already-built header/nav snapshot stays
        # stale until F5 (wrong name in the account dropdown, admin links
        # missing/present for the wrong role) — the user has no reason to
        # guess a refresh is needed. Watch the storage fingerprint this page
        # was BUILT with and reload when it no longer matches: the reload
        # rebuilds header, sidebar and role-gated widgets consistently.
        def _identity_fingerprint():
            if not app.storage.user.get('authenticated', False):
                return None
            return (app.storage.user.get('user_id'),
                    app.storage.user.get('role'))

        # Stable container for dialogs opened from refreshable contexts:
        # NiceGUI's Dialog attaches a weakref canary to its CREATION context
        # — a dialog created inside a @ui.refreshable is GC'd (self-deletes)
        # on the next refresh, and repeated opens pile up in the refreshable
        # (the 2FA QR stacking bug). Re-registered on EVERY page build (same
        # pattern as dcim_content) so the anchor always lives in the CURRENT
        # layout, which page refreshes never clear. Pages with their own
        # anchor (dcim) overwrite it after this, at body-build time.
        app.storage.client['dialog_anchor'] = ui.column()

        app.storage.client['identity_seen'] = _identity_fingerprint()

        def _watch_identity() -> None:
            fp = _identity_fingerprint()
            if fp != app.storage.client.get('identity_seen'):
                app.storage.client['identity_seen'] = fp
                logger.info('Identity changed from another tab — reloading page')
                ui.run_javascript('window.location.reload()')

        from views._common import debug_timer as _debug_timer
        _debug_timer(2.0, _watch_identity, 'identity-watch',
                     page_scoped=False)

        with header.frame(title=appName, version=appVersion):
            # Server-side page build time — the best proxy for the
            # *perceived* display time of a NiceGUI page: the element tree
            # pushed over the websocket is what the user waits for. Slow
            # builds (N+1 REST calls, eager heavy tabs…) surface at WARNING
            # so they stand out in the logs and can be triaged.
            import time as _time
            _t0 = _time.perf_counter()
            try:
                return route_handler(*args, **kwargs)
            finally:
                _dt_ms = (_time.perf_counter() - _t0) * 1000
                # Session id prefix + username expose WHICH storage file
                # drives this page — the key diagnostic when tabs of the
                # same browser end up on different session cookies
                # (identity swap vs independent sessions, see AGENTS.md).
                _session = str(app.storage.browser.get('id') or '?')[:8]
                _user = app.storage.user.get('username') or 'anonymous'
                logging.getLogger('pages').log(
                    logging.WARNING if _dt_ms > 1500 else logging.INFO,
                    "Page '%s' built in %.0f ms (session=%s user=%s)",
                    route_handler.__name__, _dt_ms, _session, _user,
                )
    return wrapper

# Page and sub-page routing
@ui.page('/')
@with_base_layout
def root():
    from nicegui import context
    from components.notifications import dismiss_toast
    # Persistent toasts live on <body> and SURVIVE the SPA navigation, and
    # with_base_layout runs only ONCE per browser load (all pages are
    # sub_pages of this single route). The router hook is the only place
    # that fires on every URL change: kill the DCIM "move in progress"
    # toast there — a move mode never belongs to the next URL.
    context.client.sub_pages_router.on_path_changed(
        lambda _path: dismiss_toast('dcim-move-toast'))
    ui.sub_pages({
    '/': index,
    '/design-system': design_system,
    '/shipping': shipping,
    '/production': production,
    '/production/{searchFilter}' : production_search,
    '/orders' : orders,
    '/pallets' : pallets,
    '/packing' : packing,
    '/icons'      : icons,
    '/print-demo' : print_demo,
    '/examples'   : examples,
    '/settings'   : settings,
    '/account'    : account,
    '/jobs'       : jobs_list,
    '/workers'    : workers_page,
    '/job-secrets': job_secrets_page,
    '/job-sources': job_sources_page,
    '/dcim'       : dcim_page,
    '/dcim/sites' : dcim_sites_page,
    '/dcim/racks' : dcim_racks_page,   # legacy URL -> redirects to /dcim/sites
    '/dcim/devices': dcim_devices_page,
    '/dcim/devices-netbox': dcim_devices_netbox_page,
    '/dcim/devices-netbox/{device_id}': dcim_device_netbox_detail_page,
    '/dcim/models': dcim_models_page,
    **{f'/demo-{i}': (lambda i=i: _localized(demo_content.content, i)) for i in range(2, 9)},
    '/passwords' : passwords,
    '/demo-3/{branch}': demo_branch,
    })


# Sub-page handlers

def _localized(build, *args, **kwargs):
    """Render a view inside a refreshable so it rebuilds live on language change."""
    view = ui.refreshable(lambda: build(*args, **kwargs))
    view()
    i18n.register_view_refresh(view.refresh)


def index():
    _localized(dashboard_content.content)

def design_system():
    _localized(design_system_content.content)

def shipping():
    _localized(shipping_content.content)

def production():
    _localized(production_content.content, searchFilter='')

def orders():
    _localized(orders_content.content)

def pallets():
    _localized(pallets_content.content)

def packing():
    _localized(packings_content.content)

def icons():
    _localized(icons_content.content)

def passwords():
    _localized(passwords_content.content)


def print_demo():
    _localized(print_demo_content.content)

def examples():
    _localized(examples_content.content)

def demo_branch(branch: str):
    _localized(demo_content.content, 3, branch)

def settings():
    from models.enums import UserRole
    if app.storage.user.get('role') != UserRole.ADMIN.value:
        ui.navigate.to('/')
        return
    _localized(settings_content.content)


def account():
    user_settings_content.content()

def _admin_guard():
    from models.enums import UserRole
    if app.storage.user.get('role') != UserRole.ADMIN.value:
        ui.navigate.to('/')
        return True
    return False


def jobs_list():
    if _admin_guard():
        return
    _localized(jobs_content.content)


def workers_page():
    if _admin_guard():
        return
    _localized(workers_content.content)


def job_secrets_page():
    if _admin_guard():
        return
    _localized(job_secrets_content.content)


def job_sources_page():
    if _admin_guard():
        return
    _localized(job_sources_content.content)


def dcim_page(page: str = 'overview'):
    """DCIM hub: every authenticated user can VIEW; writes are admin-only
    (gated in the view AND re-checked by the backend). /dcim is the
    overview; each section is its own sub-page (sidebar sub-menu)."""
    _localized(dcim_content.content, page=page)

def dcim_sites_page():
    dcim_page('sites')

def dcim_racks_page():
    # v8: /dcim/racks is merged into /dcim/sites (Carte/Plan toggle) —
    # keep the old URL alive as a redirect so bookmarks don't 404.
    ui.navigate.to('/dcim/sites')

def dcim_devices_page():
    dcim_page('devices')

def dcim_devices_netbox_page():
    """NetBox-style device list (visual comparison page)."""
    _localized(devices_netbox_content.content)

def dcim_device_netbox_detail_page(device_id: int):
    """NetBox-style device detail fiche (opened by clicking the Name)."""
    _localized(devices_netbox_content.detail, device_id)

def dcim_models_page():
    dcim_page('models')

def production_search(searchFilter):
    _localized(production_content.content, searchFilter=searchFilter)


# Standalone print route: no sidebar, no header, no layout wrapper
@ui.page('/print/{data}')
def print_standalone(data: str):
    _add_global_css()
    print_component.content(data)


def _get_storage_secret() -> str:
    """Return the session-signing secret.

    Prefers the STORAGE_SECRET environment variable, otherwise falls back to a
    strong random secret persisted (with restrictive permissions) under data/ so
    cookies survive restarts. Never a weak hardcoded value.
    """
    env_secret = os.environ.get('STORAGE_SECRET')
    if env_secret:
        return env_secret

    secret_file = Path(__file__).parent / 'data' / '.storage_secret'
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    if secret_file.exists():
        return secret_file.read_text().strip()

    secret = secrets.token_hex(32)
    secret_file.write_text(secret)
    try:
        os.chmod(secret_file, 0o600)
    except OSError:
        pass
    logging.getLogger(__name__).warning(
        'STORAGE_SECRET not set — generated a persistent random secret at %s. '
        'Set STORAGE_SECRET in the environment for production deployments.',
        secret_file,
    )
    return secret


# Entry point: uncomment exactly one target

# 1) Development: auto-reload on file changes
'''
ui.run(root, storage_secret=_get_storage_secret(), title=appName, port=appPort,
       favicon='favicon.ico', reconnect_timeout=20)
'''
#2) Production — no auto-reload
ui.run(root, host='0.0.0.0', storage_secret=_get_storage_secret(), title=appName, port=appPort,
        favicon='favicon.ico', reconnect_timeout=20, reload=False)

'''
#3) Production over HTTPS — no auto-reload + self-signed TLS certs (see certs/)
ui.run(root, host='0.0.0.0', storage_secret=_get_storage_secret(), title=appName, port=appPort,
        favicon='favicon.ico', reconnect_timeout=20, reload=False,
        ssl_certfile='certs/cert.pem', ssl_keyfile='certs/key.pem')
'''

'''
#4) Docker — STORAGE_SECRET is resolved via _get_storage_secret(); HOST comes from docker-compose.yaml
ui.run(root, storage_secret=_get_storage_secret(), host=os.environ['HOST'], title=appName,
        port=appPort, favicon='favicon.ico', reconnect_timeout=20, reload=False)
'''
# python -m PyInstaller --name 'ProductionSuite' --onedir main.py --add-data '...\nicegui;nicegui' --noconfirm --clean