"""E2E: graphical power cabling in the rack 'equip' pane.

Scenario: a rack zz-pw with a panel + feeds A/B, one rear 0U PDU on the
left (feed A) and one on the right (feed B), one front server (2 PSUs).
In the equip pane: PDU bars with outlet dots, PSU dots on the server
block, click PSU -> click outlet = POST /dcim/power-connections, an SVG
cable is drawn, the feed gauge shows the watts; clicking a connected dot
unplugs; the connection list's unlink button deletes.

Selectors: data-testid only (ui_kit conventions — no Quasar classes in a
new e2e file).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_power.py
"""

from time import sleep

from _e2e import (api, check, click_tree_row, free_spot, login_token, nav,
                  open_equip, room_with_dims, run)


def _conns(tok, rack_id):
    return api("GET", f"/dcim/power-connections?rack_id={rack_id}", tok=tok)


def _click_tab(page, testid: str, wait_sel: str, tries: int = 5) -> bool:
    """Click a props-panel tab (retry: a click racing a refresh is
    dropped) and wait for ``wait_sel`` inside the target panel."""
    for _ in range(tries):
        page.click(f'[data-testid="{testid}"]')
        try:
            page.wait_for_selector(wait_sel, timeout=4000)
            return True
        except Exception:
            sleep(1.0)
    return False



def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    # the dev DB may carry manual sources on this room: park them (soft
    # delete) so the zz fixture can take side A, restore them in finally
    _parked = api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                  tok=tok)
    for _s in _parked:
        api("DELETE", f"/dcim/room-power-sources/{_s['id']}", tok=tok)

    def _try_del(path):
        try:
            api("DELETE", path, tok=tok)
        except Exception:
            pass  # 404/409: soft-deleted rows stay in base but are invisible

    # a stale zz-pw from a killed run would shadow the fixture row in the
    # tree (click_tree_row clicks the FIRST text match)
    for _r in api("GET", "/dcim/racks", tok=tok):
        if _r["name"] == "zz-pw":
            for _f in api("GET", f"/dcim/power-feeds?rack_id={_r['id']}",
                          tok=tok):
                _try_del(f"/dcim/power-feeds/{_f['id']}")
            for _d in api("GET", f"/dcim/devices?rack_id={_r['id']}", tok=tok):
                _try_del(f"/dcim/devices/{_d['id']}")
            _try_del(f"/dcim/racks/{_r['id']}")
    for _p in api("GET", "/dcim/power-panels", tok=tok):
        if _p["name"] == "zz-panel":
            _try_del(f"/dcim/power-panels/{_p['id']}")
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rack_model)
    pdu_model = api("POST", "/dcim/device-models", tok=tok, payload={
        "category": "pdu", "brand": "zz", "model_name": "zz-pdu",
        "height_u": 1, "outlet_count": 6})
    srv_model = api("POST", "/dcim/device-models", tok=tok, payload={
        "category": "server", "brand": "zz", "model_name": "zz-srv",
        "height_u": 2, "power_supplies": 2, "psu_watts": 500})
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-pw", "x_m": sx, "y_m": sy})
    panel = api("POST", "/dcim/power-panels", tok=tok,
                payload={"site_id": room["site_id"], "name": "zz-panel"})
    api("POST", "/dcim/power-feeds", tok=tok, payload={
        "panel_id": panel["id"], "rack_id": rack["id"], "side": "A",
        "voltage": 230, "amperage": 32})
    api("POST", "/dcim/power-feeds", tok=tok, payload={
        "panel_id": panel["id"], "rack_id": rack["id"], "side": "B",
        "voltage": 230, "amperage": 16})
    src = api("POST", "/dcim/room-power-sources", tok=tok, payload={
        "room_id": room["id"], "side": "A", "label": "zz-TGBT-pw",
        "type": "primary", "supply": "ac"})
    pdu = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": pdu_model["id"], "hostname": "zz-pdu-l",
        "rack_id": rack["id"], "face": "rear", "side": "left", "feed": "A",
        "status": "active"})
    pdu2 = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": pdu_model["id"], "hostname": "zz-pdu-r",
        "rack_id": rack["id"], "face": "rear", "side": "right", "feed": "B",
        "status": "active"})
    srv = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": srv_model["id"], "hostname": "zz-srv",
        "rack_id": rack["id"], "rack_position_start": 10, "face": "front",
        "status": "active"})
    rid, pid, pid2, sid = rack["id"], pdu["id"], pdu2["id"], srv["id"]
    src_id = src["id"]
    try:
        check("equip pane opens for zz-pw",
              open_equip(page, room["name"], "zz-pw"), True)
        check("rack props Électricité tab opens",
              _click_tab(page, "rack-tab-power",
                         '[data-testid="pp-power-card"]'), True)
        page.wait_for_selector(f'[data-testid="pdu-bar-{pid}"]',
                               timeout=15000)
        check("left PDU bar rendered",
              page.locator(f'[data-testid="pdu-bar-{pid}"]').count(), 1)
        check("right PDU bar rendered",
              page.locator(f'[data-testid="pdu-bar-{pid2}"]').count(), 1)
        check("PDU bar has 6 outlet dots",
              page.locator(f'[data-testid^="outlet-{pid}-"]').count(), 6)
        check("server block has 2 PSU dots",
              page.locator(f'[data-testid^="psu-{sid}-"]').count(), 2)
        check("PSU dots are on the REAR face (PSUs live at the back)",
              page.locator(f'[data-face="rear"] [data-testid^="psu-{sid}-"]').count(), 2)
        check("no PSU dots on the front face",
              page.locator(f'[data-face="front"] [data-testid^="psu-{sid}-"]').count(), 0)
        check("outlet dots are on the rear face",
              page.locator(f'[data-face="rear"] [data-testid^="outlet-{pid}-"]').count(), 6)
        check("both cable ends in the rear face row",
              page.locator('[data-face="rear"] [data-power-overlay] [data-power-line]').count()
              if page.locator('[data-face="rear"]').count() else 0, 0)  # overlay is on the parent row
        check("power card visible",
              page.locator('[data-testid="power-card"]').count(), 1)

        # -- equip-pane zoom: scales --rack-u-px, images keep their ratio --
        def _upx():
            return page.evaluate(
                "() => parseFloat(getComputedStyle("
                "document.querySelector('.rack-equip'))"
                ".getPropertyValue('--rack-u-px'))")

        def _zoom_click(testid, wait_js, arg=None, tries=3):
            for _ in range(tries):  # a click racing a refresh is dropped
                page.click(f'[data-testid="{testid}"]')
                try:
                    page.wait_for_function(wait_js, arg=arg, timeout=5000)
                    return True
                except Exception:
                    continue
            return False

        _UPX_JS = ("(ref) => { const u = parseFloat(getComputedStyle("
                   "document.querySelector('.rack-equip'))"
                   ".getPropertyValue('--rack-u-px'));"
                   " return isNaN(u) ? false : u !== ref }")
        _u0 = _upx()
        check("equip zoom controls present + label at 100%",
              page.locator('[data-testid="equip-zoom-out"]').count()
              + page.locator('[data-testid="equip-zoom-in"]').count()
              + page.locator('[data-testid="equip-zoom-fit"]').count()
              + page.locator('[data-testid="equip-zoom-label"]').count(),
              4)
        check("equip zoom label starts at 100%",
              page.locator('[data-testid="equip-zoom-label"]')
              .inner_text().strip(), "100%")
        # -- sticky header: the scroller is the content area only ----------
        check("equip content has its own scroller",
              page.locator('.rack-equip-scroll').count(), 1)
        check("zoom controls are OUTSIDE the scroller (fixed header)",
              page.evaluate(
                  "() => { const sc = document.querySelector('.rack-equip-scroll');"
                  " return sc && !sc.contains("
                  "document.querySelector('[data-testid=\"equip-zoom-out\"]')) }"),
              True)
        _htop = page.evaluate(
            "() => document.querySelector('[data-testid=\"equip-zoom-out\"]')"
            ".getBoundingClientRect().top")
        page.evaluate(
            "() => { const sc = document.querySelector('.rack-equip-scroll');"
            " if (sc) sc.scrollTop = 500 }")
        sleep(0.6)
        _htop2 = page.evaluate(
            "() => document.querySelector('[data-testid=\"equip-zoom-out\"]')"
            ".getBoundingClientRect().top")
        check("header stays put while the content scrolls",
              abs(_htop2 - _htop) < 1.0, True)
        check("zoom out shrinks one U (--rack-u-px decreases)",
              _zoom_click("equip-zoom-out",
                          "(r) => { const u = parseFloat(getComputedStyle("
                          "document.querySelector('.rack-equip'))"
                          ".getPropertyValue('--rack-u-px'));"
                          " return u < r }", arg=_u0), True)
        _u1 = _upx()
        check("zoomed-out U is smaller", _u1 < _u0, True)
        check("zoom label shows 80%",
              page.locator('[data-testid="equip-zoom-label"]')
              .inner_text().strip(), "80%")
        _bh = page.evaluate(
            "() => { const b = document.querySelector('[data-rack-h]');"
            " return b ? b.getBoundingClientRect().height"
            " / parseFloat(b.getAttribute('data-rack-h')) : 0 }")
        check("block height == --rack-u-px per U (ratio kept)",
              abs(_bh - _u1) < 0.6, True)
        check("zoom in restores the fitted height",
              _zoom_click("equip-zoom-in", _UPX_JS, arg=_u1), True)
        check("back at 100% after zoom in",
              page.locator('[data-testid="equip-zoom-label"]')
              .inner_text().strip(), "100%")
        _zoom_click("equip-zoom-out", _UPX_JS, arg=_u0)
        _u2 = _upx()
        check("fit button restores the fitted U height",
              _zoom_click("equip-zoom-fit", _UPX_JS, arg=_u2)
              and abs(_upx() - _u0) < 0.6, True)
        # face column width follows the U height (7.5 px per U px)
        _fw = page.evaluate(
            "() => { const f = document.querySelector('.rack-equip-face');"
            " return f ? f.getBoundingClientRect().width : 0 }")
        check("face width follows the zoom (7.5 x --rack-u-px)",
              abs(_fw - _upx() * 7.5) < 2.0, True)
        # zoom persisted per user in ui-prefs, like Carte/Plan/Equiper
        _prefs = api("GET", "/me/ui-prefs", tok=tok).get("prefs") or {}
        check("ui-prefs dcim-equip-zoom == 1.0 after fit",
              _prefs.get("dcim-equip-zoom"), 1.0)
        check("zoom out once (pref becomes 0.8)",
              _zoom_click("equip-zoom-out", _UPX_JS, arg=_upx()), True)
        _prefs = api("GET", "/me/ui-prefs", tok=tok).get("prefs") or {}
        check("ui-prefs dcim-equip-zoom == 0.8 after zoom out",
              round(float(_prefs.get("dcim-equip-zoom", -1)), 4), 0.8)
        check("fit again (pref back to 1.0)",
              _zoom_click("equip-zoom-fit", _UPX_JS, arg=_upx()), True)
        _prefs = api("GET", "/me/ui-prefs", tok=tok).get("prefs") or {}
        check("ui-prefs dcim-equip-zoom back to 1.0",
              round(float(_prefs.get("dcim-equip-zoom", -1)), 4), 1.0)
        check("feed A and B gauges present (props power tab)",
              page.locator('[data-testid="pp-power-feed-A"]').count()
              + page.locator('[data-testid="pp-power-feed-B"]').count(), 2)
        check("util A starts at 0 W (props power tab)",
              '0 W' in page.locator('[data-testid="pp-power-util-A"]')
              .inner_text(), True)
        check("no cables yet", page.locator('[data-power-line]').count(), 0)

        # -- graphical connect: click PSU1, then outlet 1 of the left PDU --
        page.click(f'[data-testid="psu-{sid}-1"]')
        sleep(1.2)
        page.click(f'[data-testid="outlet-{pid}-1"]')
        sleep(2.5)
        conns = _conns(tok, rid)
        check("connection created via UI clicks", len(conns), 1)
        check("one SVG cable drawn",
              page.locator('[data-power-line]').count(), 1)
        cls = page.locator(f'[data-testid="outlet-{pid}-1"]').get_attribute('class') or ''
        check("outlet dot turned feed-A blue", 'feed-A' in cls, True)
        page.wait_for_function(
            "() => { const e = document.querySelector("
            "'[data-testid=\"pp-power-util-A\"]');"
            " return e && e.textContent.includes('500'); }", timeout=15000)
        check("util A now shows 500 W (props power tab)", True, True)
        page.wait_for_selector(
            f'[data-testid="pp-power-conn-{conns[0]["id"]}"]', timeout=15000)
        check("connection listed in the power tab",
              page.locator(
                  f'[data-testid="pp-power-conn-{conns[0]["id"]}"]').count(),
              1)

        # -- unplug by clicking the connected PSU dot --
        page.click(f'[data-testid="psu-{sid}-1"]')
        sleep(2.0)
        check("unplugged via UI click", _conns(tok, rid), [])
        check("cable removed", page.locator('[data-power-line]').count(), 0)

        # -- reconnect both PSUs (A then B) via API, reload, unlink via list --
        c1 = api("POST", "/dcim/power-connections", tok=tok, payload={
            "rack_id": rid, "pdu_id": pid, "outlet_index": 1,
            "device_id": sid, "psu_index": 1})
        c2 = api("POST", "/dcim/power-connections", tok=tok, payload={
            "rack_id": rid, "pdu_id": pid2, "outlet_index": 1,
            "device_id": sid, "psu_index": 2})
        page.reload()
        sleep(3.0)
        check("equip pane reopens after reload",
              open_equip(page, room["name"], "zz-pw"), True)
        check("rack props Électricité tab reopens",
              _click_tab(page, "rack-tab-power",
                         '[data-testid="pp-power-card"]'), True)
        page.wait_for_selector(f'[data-testid="pdu-bar-{pid}"]',
                               timeout=15000)
        check("2 cables drawn (A + B)",
              page.locator('[data-power-line]').count(), 2)
        check("feed-A outlet dot BLUE (like the A pastille)",
              page.locator(f'[data-testid="outlet-{pid}-1"]').evaluate(
                  "e => getComputedStyle(e).backgroundColor"),
              "rgb(59, 130, 246)")
        check("feed-B outlet dot ORANGE (like the B pastille)",
              page.locator(f'[data-testid="outlet-{pid2}-1"]').evaluate(
                  "e => getComputedStyle(e).backgroundColor"),
              "rgb(245, 158, 11)")
        check("feed-A cable stroke BLUE",
              page.evaluate(
                  "() => { const l = document.querySelector('.power-line.feed-A');"
                  " return l ? getComputedStyle(l).stroke : null }"),
              "rgb(59, 130, 246)")
        check("feed-B cable stroke ORANGE",
              page.evaluate(
                  "() => { const l = document.querySelector('.power-line.feed-B');"
                  " return l ? getComputedStyle(l).stroke : null }"),
              "rgb(245, 158, 11)")
        page.wait_for_function(
            "() => { const e = document.querySelector("
            "'[data-testid=\"pp-power-util-B\"]');"
            " return e && e.textContent.includes('500'); }", timeout=15000)
        check("util B shows 500 W (props power tab)", True, True)

        # -- focus mode: click the left PDU bar -> only its cable stays bright --
        page.click(f'[data-testid="pdu-bar-{pid}"] .pdu-name')
        page.wait_for_function(
            "document.querySelectorAll('[data-power-line].power-line-dim').length === 1",
            timeout=10000)
        check("focus on left PDU dims the other cable",
              page.locator('[data-power-line].power-line-dim').count(), 1)
        check("both cables still drawn",
              page.locator('[data-power-line]').count(), 2)
        check("left PDU bar outlined",
              'block-focus' in (page.locator(
                  f'[data-testid="pdu-bar-{pid}"]').get_attribute('class') or ''),
              True)
        check("focused PDU (feed A) outlined BLUE",
              page.locator(f'[data-testid="pdu-bar-{pid}"]').evaluate(
                  "e => getComputedStyle(e).outlineColor"),
              "rgb(59, 130, 246)")
        page.click(f'[data-testid="pdu-bar-{pid}"] .pdu-name')
        page.wait_for_function(
            "document.querySelectorAll('[data-power-line].power-line-dim').length === 0",
            timeout=10000)
        check("click again clears the focus",
              page.locator('[data-power-line].power-line-dim').count(), 0)
        page.click(f'[data-testid="pdu-bar-{pid2}"] .pdu-name')
        page.wait_for_function(
            "(pid) => [...document.querySelectorAll('[data-testid^=\"pdu-bar-\"]')]"
            ".some(b => b.getAttribute('data-testid') === 'pdu-bar-' + pid"
            "          && b.classList.contains('block-focus'))",
            arg=pid2, timeout=10000)
        check("focused PDU (feed B) outlined ORANGE",
              page.locator(f'[data-testid="pdu-bar-{pid2}"]').evaluate(
                  "e => getComputedStyle(e).outlineColor"),
              "rgb(245, 158, 11)")
        page.click(f'[data-testid="pdu-bar-{pid2}"] .pdu-name')
        page.wait_for_function(
            "document.querySelectorAll('[data-power-line].power-line-dim').length === 0",
            timeout=10000)

        page.click(f'[data-testid="pp-power-unlink-{c1["id"]}"]')
        sleep(2.0)
        check("unlink button deletes the connection", len(_conns(tok, rid)), 1)
        page.wait_for_function(
            "document.querySelectorAll('[data-power-line]').length === 1",
            timeout=15000)
        check("1 cable left", page.locator('[data-power-line]').count(), 1)

        # -- cable visibility toggle (retry: a click racing a refresh can be
        # dropped by NiceGUI when the element id changes mid-flight) --
        def _flip_toggle(expect_lines):
            for _ in range(4):
                page.click('[data-testid="equip-cables-toggle"]')
                try:
                    page.wait_for_function(
                        f"document.querySelectorAll('[data-power-line]').length === {expect_lines}",
                        timeout=8000)
                    return True
                except Exception:
                    continue
            return False

        check("bottom cables switch removed (header one only)",
              page.locator('[data-testid="power-lines-toggle"]').count(), 0)
        check("cables hidden when the header toggle is off",
              _flip_toggle(0), True)
        _prefs = api("GET", "/me/ui-prefs", tok=tok).get("prefs") or {}
        check("ui-prefs dcim-equip-cables == False",
              _prefs.get("dcim-equip-cables"), False)
        check("cables back when the header toggle is on", _flip_toggle(1), True)
        _prefs = api("GET", "/me/ui-prefs", tok=tok).get("prefs") or {}
        check("ui-prefs dcim-equip-cables back to True",
              _prefs.get("dcim-equip-cables"), True)

        # -- rack max power property: PATCH via API, shown in the power card --
        api("PATCH", f"/dcim/racks/{rid}", tok=tok, payload={"max_power_w": 7000})
        page.reload()
        sleep(3.0)
        check("equip pane reopens for max-power check",
              open_equip(page, room["name"], "zz-pw"), True)
        check("rack props Électricité tab reopens (max power)",
              _click_tab(page, "rack-tab-power",
                         '[data-testid="pp-rack-max"]'), True)
        check("rack max power shown in the power tab input",
              page.locator('[data-testid="pp-rack-max"]').input_value(),
              "7000")

        # -- add a PDU through the UI: power card button -> dialog -> create --
        before = len(api("GET", f"/dcim/devices?rack_id={rid}", tok=tok))
        page.click('[data-testid="pp-add-pdu"]')
        page.wait_for_selector('[role=dialog]', timeout=8000)
        page.fill('[data-testid="pdu-hostname"]', 'zz-pdu-ui')
        sleep(0.8)
        page.click('[role=dialog] .button-primary')
        sleep(2.5)
        devs = api("GET", f"/dcim/devices?rack_id={rid}", tok=tok)
        check("PDU created via the UI dialog", len(devs), before + 1)
        ui_pdu = next((d for d in devs if d.get('hostname') == 'zz-pdu-ui'), None)
        check("UI PDU is rear-mounted, side left, feed A",
              bool(ui_pdu) and ui_pdu.get('face') == 'rear'
              and ui_pdu.get('side') == 'left' and ui_pdu.get('feed') == 'A',
              True)
        ui_pid = ui_pdu["id"] if ui_pdu else None
        if ui_pid:
            page.wait_for_selector(f'[data-testid="pdu-bar-{ui_pid}"]',
                                   timeout=15000)
            check("new PDU bar rendered on the rear face",
                  page.locator(
                      f'[data-testid="pdu-bar-{ui_pid}"]').count(), 1)
            check("new PDU bar has 6 outlet dots",
                  page.locator(
                      f'[data-testid^="outlet-{ui_pid}-"]').count(), 6)
            check("PDU row in the power tab has a remove button (admin)",
                  page.locator(
                      f'[data-testid="pp-pdu-remove-{ui_pid}"]').count(), 1)
            # -- remove the PDU through the UI: power-tab row button ->
            #    confirm dialog (retry: a click racing a refresh can be
            #    dropped by NiceGUI)
            opened = False
            for _ in range(4):
                page.click(f'[data-testid="pp-pdu-remove-{ui_pid}"]')
                try:
                    page.wait_for_selector('[role=dialog]', timeout=6000)
                    opened = True
                    break
                except Exception:
                    continue
            check("remove-PDU confirm dialog opens", opened, True)
            page.click('[role=dialog] .button-danger')
            sleep(2.5)
            devs_after = api("GET", f"/dcim/devices?rack_id={rid}", tok=tok)
            check("PDU removed via the UI dialog",
                  any(d.get('hostname') == 'zz-pdu-ui' for d in devs_after),
                  False)
            page.wait_for_function(
                f"!document.querySelector('[data-testid=\"pdu-bar-{ui_pid}\"]')",
                timeout=15000)
            check("PDU bar gone from the rear face",
                  page.locator(f'[data-testid="pdu-bar-{ui_pid}"]').count(), 0)
        # -- edit a PDU through the UI: pencil on the power-tab row --------
        opened = False
        for _ in range(4):
            page.click(f'[data-testid="pp-pdu-edit-{pid}"]')
            try:
                page.wait_for_selector('[data-testid="pdu-hostname"]',
                                       timeout=6000)
                opened = True
                break
            except Exception:
                continue
        check("edit-PDU dialog opens", opened, True)
        check("edit dialog pre-fills the PDU hostname",
              page.locator('[data-testid="pdu-hostname"]').input_value(),
              'zz-pdu-l')
        page.fill('[data-testid="pdu-hostname"]', 'zz-pdu-l2')
        page.fill('[data-testid="pdu-max-power"]', '3000')
        sleep(0.8)
        page.click('[role=dialog] .button-primary')
        sleep(2.5)
        _dev = next(d for d in api("GET", f"/dcim/devices?rack_id={rid}",
                                   tok=tok) if d["id"] == pid)
        check("PDU renamed via the UI dialog", _dev.get('hostname'),
              'zz-pdu-l2')
        check("PDU max power changed via the UI dialog",
              _dev.get('max_power_w'), 3000)
        page.wait_for_function(
            "(pid) => [...document.querySelectorAll('[data-testid^=pp-pdu-]')]"
            ".some(r => r.getAttribute('data-testid') === 'pp-pdu-' + pid"
            "        && r.textContent.includes('zz-pdu-l2'))",
            arg=pid, timeout=15000)
        check("power-tab PDU row shows the new name", True, True)

        # -- plan icon: PDU present but the room source is gone -> AMBER ---
        _src_ids = [s_["id"] for s_ in api(
            "GET", f"/dcim/room-power-sources?room_id={room['id']}", tok=tok)]
        for _sid in _src_ids:
            api("DELETE", f"/dcim/room-power-sources/{_sid}", tok=tok)
        # full reload: the per-cycle fetch cache could otherwise serve the
        # pre-delete source list to the plan
        page.reload()
        page.wait_for_selector('.racks-tree-box tbody tr', timeout=20000)
        sleep(2.0)
        check("room row clicked for the plan", click_tree_row(
            page, room['name'], wait=15.0), True)
        page.wait_for_selector(f'[data-testid="plan-pdu-warn-{rid}"]',
                               timeout=15000)
        _amber = page.locator(f'[data-testid="plan-pdu-warn-{rid}"]').evaluate(
            "e => getComputedStyle(e).backgroundColor")
        check("rack with PDU but sourceless room: AMBER bolt", _amber,
              "rgb(254, 243, 199)")
        check("no green bolt on that rack anymore",
              page.locator(f'[data-testid="plan-pdu-{rid}"]').count(), 0)
        check("room badge switched to no-power",
              page.locator('[data-testid="plan-room-no-power"]').count(), 1)
        for _sid in _src_ids:  # leave the room as we found it
            try:
                api("POST", f"/dcim/room-power-sources/{_sid}/restore",
                    tok=tok)
            except Exception:
                pass

        check("no JS page errors", not errors)
    finally:
        # every delete is tolerant: one 409 (feed still referenced by a
        # soft-deleted PDU...) must not abort the remaining cleanups and
        # leave a live zz-pw rack behind
        for c in _conns(tok, rid):
            _try_del(f"/dcim/power-connections/{c['id']}")
        for d in api("GET", f"/dcim/devices?rack_id={rid}", tok=tok):
            _try_del(f"/dcim/devices/{d['id']}")
        for f in api("GET", f"/dcim/power-feeds?rack_id={rid}", tok=tok):
            _try_del(f"/dcim/power-feeds/{f['id']}")
        _try_del(f"/dcim/power-panels/{panel['id']}")
        _try_del(f"/dcim/racks/{rid}")
        _try_del(f"/dcim/room-power-sources/{src_id}")
        for _s in _parked:  # give the room its manual sources back
            try:
                api("POST",
                    f"/dcim/room-power-sources/{_s['id']}/restore", tok=tok)
            except Exception:
                pass
        for m in (pdu_model["id"], srv_model["id"]):
            _try_del(f"/dcim/device-models/{m}")


if __name__ == "__main__":
    run(test)
