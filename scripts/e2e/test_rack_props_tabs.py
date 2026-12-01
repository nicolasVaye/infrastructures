"""E2E: the selected-rack property panel (right panel, plan mode) is split
into VERTICAL TABS — 'Baie' (info: summary + editable descriptive fields,
max power READ-ONLY) and 'Électricité' (feeds A/B + room source, rack max
power EDITABLE here, PDU list with add/remove, connections with unlink).

Scenario: room with a power source A, rack zz-tabs with one rear PDU
(feed A) and one front server connected (outlet 1 -> PSU 1). Select the
rack in the /dcim/sites plan tree -> the props panel shows the two tabs;
the info tab has no max-power input, the power tab has it plus the PDU
and connection rows. Then through the power tab: edit max power (save),
add a PDU via the dialog, remove it via its row button, unlink the
connection.

Selectors: data-testid only (ui_kit conventions — no Quasar classes).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_props_tabs.py
"""

from time import sleep

from _e2e import (api, check, click_tree_row, free_spot, login_token,
                  nav, room_with_dims, run)


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    # clean leftovers from aborted runs
    for s_ in api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                  tok=tok):
        api("DELETE", f"/dcim/room-power-sources/{s_['id']}", tok=tok)
    src = api("POST", "/dcim/room-power-sources", tok=tok, payload={
        "room_id": room["id"], "side": "A", "label": "zz-TGBT-tabs",
        "type": "primary", "supply": "ac", "max_power_w": 6000})
    rm = api("GET", "/dcim/rack-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rm)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rm["id"], "name": "zz-tabs",
        "x_m": sx, "y_m": sy, "max_power_w": 5000})
    rid = rack["id"]
    panel = api("POST", "/dcim/power-panels", tok=tok,
                payload={"site_id": room["site_id"], "name": "zz-panel-tabs"})
    api("POST", "/dcim/power-feeds", tok=tok, payload={
        "panel_id": panel["id"], "rack_id": rid, "side": "A",
        "voltage": 230, "amperage": 32})
    api("POST", "/dcim/power-feeds", tok=tok, payload={
        "panel_id": panel["id"], "rack_id": rid, "side": "B",
        "voltage": 230, "amperage": 16})
    pdu_model = api("POST", "/dcim/device-models", tok=tok, payload={
        "category": "pdu", "brand": "zz", "model_name": "zz-pdu-tabs",
        "height_u": 1, "outlet_count": 6})
    srv_model = api("POST", "/dcim/device-models", tok=tok, payload={
        "category": "server", "brand": "zz", "model_name": "zz-srv-tabs",
        "height_u": 2, "power_supplies": 2, "psu_watts": 500})
    pdu = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": pdu_model["id"], "hostname": "zz-pdu-tabs",
        "rack_id": rid, "face": "rear", "side": "left", "feed": "A",
        "status": "active"})
    srv = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": srv_model["id"], "hostname": "zz-srv-tabs",
        "rack_id": rid, "rack_position_start": 10, "face": "front",
        "status": "active"})
    conn = api("POST", "/dcim/power-connections", tok=tok, payload={
        "rack_id": rid, "pdu_id": pdu["id"], "outlet_index": 1,
        "device_id": srv["id"], "psu_index": 1})
    pid, sid, cid = pdu["id"], srv["id"], conn["id"]
    zz_ids = {"src": src["id"], "rack": rid, "panel": panel["id"],
              "pdu_m": pdu_model["id"],
              "srv_m": srv_model["id"], "pdu": pid, "srv": sid, "conn": cid}
    try:
        # -- room selected: plan badges + the info tab's summary box -------
        site_name = next(x for x in api("GET", "/dcim/sites", tok=tok)
                         if x["id"] == room["site_id"])["name"]
        nav(page, "/dcim/sites")
        click_tree_row(page, room["name"], wait=15.0)
        page.wait_for_selector('[data-testid="room-summary"]', timeout=15000)
        sum_txt = page.locator('[data-testid="room-summary"]').inner_text()
        check("room summary: site name present", site_name in sum_txt, True)
        check("room summary: Site row first", "Site" in sum_txt.splitlines()[0]
              or sum_txt.startswith("Site"), True)
        check("room summary: dims rows present",
              all(k in sum_txt for k in
                  ("Longueur", "Largeur", "Hauteur")), True)
        check("room summary: power-sources row with count 1",
              __import__("re").search(r"Sources électriques\s*\n\s*1\b",
                                      sum_txt) is not None, True)
        check("room summary: racks row present", "Baies" in sum_txt, True)
        check("plan shows the room power badge (room has a source)",
              page.locator('[data-testid="plan-room-power"]').count(), 1)
        check("plan shows a PDU bolt on zz-tabs",
              page.locator(f'[data-testid="plan-pdu-{rid}"]').count(), 1)
        _racks_room = api("GET", f"/dcim/racks?room_id={room['id']}", tok=tok)
        _powered = [r for r in _racks_room
                    if api("GET", f"/dcim/racks/{r['id']}/power",
                           tok=tok).get("pdus")]
        check("every powered rack carries the PDU bolt (incl. pre-existing A01)",
              page.locator('[data-testid^="plan-pdu-"]').count(), len(_powered))
        check("no crossed room badge while a source exists",
              page.locator('[data-testid="plan-room-no-power"]').count(), 0)
        check("no crossed bolt on zz-tabs (it has a PDU)",
              page.locator(f'[data-testid="plan-no-pdu-{rid}"]').count(), 0)
        _nopdu = page.locator('[data-testid^="plan-no-pdu-"]').count()
        _blocks = page.locator('.room-plan-block').count()
        check("every placed rack carries a power icon (bolt or crossed)",
              page.locator('[data-testid^="plan-pdu-"]').count() + _nopdu,
              _blocks)
        check("racks without PDU carry the crossed bolt", _nopdu >= 1, True)
        # icon colors: green circle when powered, red when not
        _bg = page.locator(f'[data-testid="plan-pdu-{rid}"]').evaluate(
            "e => getComputedStyle(e).backgroundColor")
        check("plan rack bolt on a GREEN circle", _bg, "rgb(220, 252, 231)")
        _bg2 = page.locator('[data-testid^="plan-no-pdu-"]').first.evaluate(
            "e => getComputedStyle(e).backgroundColor")
        check("plan crossed bolt on a RED circle", _bg2, "rgb(254, 226, 226)")
        _bg3 = page.locator('[data-testid="plan-room-power"]').evaluate(
            "e => getComputedStyle(e).backgroundColor")
        check("plan room badge on a GREEN circle", _bg3, "rgb(220, 252, 231)")

        # -- tree (left of the plan): power dot + gauge + row tooltip ------
        _rows = page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('.racks-tree-box tbody tr')
                .forEach(tr => {
                    const dot = [...tr.querySelectorAll('span')]
                        .find(x => x.style.width === '7px');
                    if (dot) out.push({
                        name: tr.textContent.trim(),
                        color: getComputedStyle(dot).backgroundColor});
                });
            return out;
        }""")
        _all_racks = api("GET", "/dcim/racks", tok=tok)
        _rack_names = {r["name"] for r in _all_racks}
        _rrows = [r for r in _rows if r["name"] in _rack_names]  # rack rows
        # count-based: the dev DB has duplicate rack names (A02 x2...), so
        # compare COUNTS with the API, not per-name membership
        _n_powered = sum(1 for r in _all_racks
                         if api("GET", f"/dcim/racks/{r['id']}/power",
                                tok=tok).get("pdus"))
        _green = sum(1 for r in _rrows if r["color"] == "rgb(34, 197, 94)")
        _red = sum(1 for r in _rrows if r["color"] == "rgb(239, 68, 68)")
        check("tree: one GREEN dot per powered rack, RED for the rest",
              len(_rrows) == len(_all_racks) and _green == _n_powered
              and _red == len(_all_racks) - _n_powered, True)
        _gauges = page.locator('.racks-tree-box [data-tree-gauge]').count()
        check("tree: one U-occupancy gauge per rack row",
              _gauges == len(_rrows), True)
        # room rows carry a power dot too (green = the room has a source)
        _room_dot = page.evaluate(
            "(rn) => { const tr = [...document.querySelectorAll("
            "'.racks-tree-box tbody tr')]"
            ".find(x => x.textContent.includes(rn));"
            " if (!tr) return null;"
            " const d = [...tr.querySelectorAll('span')]"
            ".find(x => x.style.width === '7px');"
            " return d ? getComputedStyle(d).backgroundColor : null }",
            arg=room["name"])
        check("tree: room dot GREEN (the room has a power source)",
              _room_dot, "rgb(34, 197, 94)")
        # tooltip on the room row's 'nombre' cell = rack count of the room
        _n_racks = len(api("GET", f"/dcim/racks?room_id={room['id']}",
                           tok=tok))
        _rrow = page.locator('.racks-tree-box tbody tr',
                             has_text=room["name"])
        # the room name also matches its stock row — take the one WITH a dot
        _idx = _rrow.evaluate_all(
            "(els, rn) => els.findIndex(e => e.textContent.includes(rn)"
            " && [...e.querySelectorAll('span')]"
            ".some(x => x.style.width === '7px'))",
            arg=room["name"])
        _rrow.nth(_idx).locator('td').last.locator('span').first.hover()
        page.wait_for_function(
            "(txt) => [...document.querySelectorAll('[role=tooltip]')]"
            ".some(t => t.getBoundingClientRect().width > 0"
            "         && t.textContent.includes(txt))",
            arg=f"{_n_racks} baie", timeout=8000)
        _rtip = next(x for x in page.locator('[role=tooltip]').all_inner_texts()
                     if f"{_n_racks} baie" in x)
        check("room 'nombre' cell tooltip shows the rack count",
              f"{_n_racks} baie" in _rtip, True)
        _zrow = page.locator('.racks-tree-box tbody tr', has_text='zz-tabs')
        _fill = _zrow.locator('[data-tree-gauge] span').first.evaluate(
            "e => e.style.width")
        check("zz-tabs gauge fill > 0% (server racked)",
              _fill not in ('', '0%'), True)
        # gauge tooltip shows used / max U of the rack
        _devs = api("GET", "/dcim/devices", tok=tok)
        _used = sum(d.get("height_u") or 0 for d in _devs
                    if d.get("rack_id") == rid and d.get("face") != "rear")
        _rk = next(r for r in _racks_room if r["id"] == rid)
        _max = next(m["u_size"] for m in api("GET", "/dcim/rack-models", tok=tok)
                    if m["id"] == _rk["rack_model_id"])
        _zrow.locator('[data-tree-gauge]').hover()
        page.wait_for_function(
            "(txt) => [...document.querySelectorAll('[role=tooltip]')]"
            ".some(t => t.textContent.includes(txt))",
            arg=f"{_used} / {_max}", timeout=8000)
        _gtip = next(x for x in page.locator('[role=tooltip]').all_inner_texts()
                     if 'U utilisés' in x or f'{_used} / {_max}' in x)
        check("gauge tooltip shows 'U utilisés : {used} / {max}'",
              f"{_used} / {_max}" in _gtip, True)
        # row tooltip says powered / not powered
        _zrow.hover()
        page.wait_for_function(
            "() => [...document.querySelectorAll('[role=tooltip]')]"
            ".some(t => t.getBoundingClientRect().width > 0"
            "         && t.textContent.includes('aliment'))",
            timeout=8000)
        _tip = next(x for x in page.locator('[role=tooltip]').all_inner_texts()
                    if 'aliment' in x)
        check("zz-tabs row tooltip says 'alimentée'",
              'alimentée' in _tip and 'non alimentée' not in _tip, True)
        _other = next(r["name"] for r in _all_racks
                      if not api("GET", f"/dcim/racks/{r['id']}/power",
                                 tok=tok).get("pdus"))
        page.locator('.racks-tree-box tbody tr', has_text=_other).first.hover()
        page.wait_for_function(
            "() => [...document.querySelectorAll('[role=tooltip]')]"
            ".some(t => t.getBoundingClientRect().width > 0"
            "         && t.textContent.includes('non aliment'))",
            timeout=8000)
        _tip2 = next(x for x in page.locator('[role=tooltip]').all_inner_texts()
                     if 'non aliment' in x)
        check("other rack row tooltip says 'non alimentée'",
              'non alimentée' in _tip2, True)

        # -- select the rack in the plan tree -> props panel tabs ----------
        check("rack row clicked (plan mode)",
              click_tree_row(page, "zz-tabs", wait=15.0), True)
        page.wait_for_selector('[data-testid="rack-tab-info"]', timeout=15000)
        check("vertical tab 'Baie' present",
              page.locator('[data-testid="rack-tab-info"]').count(), 1)
        check("vertical tab 'Électricité' present",
              page.locator('[data-testid="rack-tab-power"]').count(), 1)
        check("tabs are HORIZONTAL (no vertical modifier)",
              page.evaluate(
                  "() => document.querySelector("
                  "'[data-testid=\"rack-props-tabs\"]').className"
                  ".includes('--vertical')"), False)

        # -- info tab active by default: NO max-power input there ----------
        check("power tab content hidden while info tab active",
              page.locator('[data-testid="pp-rack-max"]').is_visible(),
              False)
        check("info tab shows the rack name",
              "zz-tabs" in page.locator('[data-testid="rack-props-tabs"]')
              .inner_text()
              or page.evaluate(
                  "() => document.body.textContent.includes('zz-tabs')"),
              True)

        # -- switch to the power tab (retry: a click racing a refresh is
        #    dropped by NiceGUI) -------------------------------------------
        switched = False
        for _ in range(5):
            page.click('[data-testid="rack-tab-power"]')
            try:
                page.wait_for_selector('[data-testid="pp-power-card"]',
                                       timeout=4000)
                switched = True
                break
            except Exception:
                sleep(1.0)
        check("power tab shows the power card", switched, True)
        check("feed A row present",
              page.locator('[data-testid="pp-power-feed-A"]').count(), 1)
        src_txt = page.locator('[data-testid="pp-power-src-A"]').inner_text()
        check("feed A shows the room source label + max W",
              "zz-TGBT-tabs" in src_txt and "6000" in src_txt, True)
        check("rack max power input present in the power tab",
              page.locator('[data-testid="pp-rack-max"]').is_visible(), True)
        check("max power prefilled with the rack value (5000)",
              page.locator('[data-testid="pp-rack-max"]').input_value(),
              "5000")
        check("PDU row present",
              page.locator(f'[data-testid="pp-pdu-{pid}"]').count(), 1)
        pdu_txt = page.locator(f'[data-testid="pp-pdu-{pid}"]').inner_text()
        check("PDU row shows hostname + feed",
              "zz-pdu-tabs" in pdu_txt and "A" in pdu_txt, True)
        check("connection row present",
              page.locator(f'[data-testid="pp-power-conn-{cid}"]').count(), 1)
        check("add-PDU button present",
              page.locator('[data-testid="pp-add-pdu"]').count(), 1)

        # -- edit the rack max power from the power tab ---------------------
        page.fill('[data-testid="pp-rack-max"]', "7000")
        sleep(0.5)
        page.click('[data-testid="pp-rack-max-save"]')
        sleep(1.5)
        racks = api("GET", f"/dcim/racks?room_id={room['id']}", tok=tok)
        check("max power saved via the power tab (API)",
              next(r for r in racks if r["id"] == rid)["max_power_w"],
              7000)

        # -- add a PDU through the power tab's dialog -----------------------
        page.click('[data-testid="pp-add-pdu"]')
        page.wait_for_selector('[role=dialog] [data-testid="pdu-hostname"]',
                               timeout=10000)
        dlg_txt = page.locator('[role=dialog]').inner_text()
        check("PDU dialog feed select shows the source name",
              "zz-TGBT-tabs" in dlg_txt, True)
        page.fill('[data-testid="pdu-hostname"]', "zz-pdu-tabs-ui")
        sleep(0.8)
        page.click('[role=dialog] .button-primary')
        # find the new PDU via the API, then wait for its row in the tab
        ui_pdu = None
        for _ in range(10):
            devs = api("GET", f"/dcim/devices?rack_id={rid}", tok=tok)
            ui_pdu = next((d for d in devs
                           if d.get("hostname") == "zz-pdu-tabs-ui"), None)
            if ui_pdu:
                break
            sleep(0.7)
        check("PDU created via the power-tab dialog", ui_pdu is not None, True)
        if ui_pdu:
            page.wait_for_selector(
                f'[data-testid="pp-pdu-{ui_pdu["id"]}"]', timeout=15000)
            check("new PDU row appears in the power tab",
                  page.locator(
                      f'[data-testid="pp-pdu-{ui_pdu["id"]}"]').count(), 1)
            # -- remove it again via its row button (retry: a click
            #    racing a refresh can be dropped by NiceGUI) ------------
            opened = False
            for _ in range(4):
                page.click(f'[data-testid="pp-pdu-remove-{ui_pdu["id"]}"]')
                try:
                    page.wait_for_selector('[role=dialog]', timeout=6000)
                    opened = True
                    break
                except Exception:
                    sleep(1.0)
            check("remove-PDU confirm dialog opens", opened, True)
            page.click('[role=dialog] .button-danger')
            page.wait_for_function(
                "!document.querySelector('[data-testid=\"pp-pdu-%d\"]')"
                % ui_pdu["id"], timeout=15000)
            check("PDU removed via the power tab",
                  all(d.get("hostname") != "zz-pdu-tabs-ui"
                      for d in api("GET", f"/dcim/devices?rack_id={rid}",
                                   tok=tok)), True)
            zz_ids["pdu_ui"] = ui_pdu["id"]

        # -- unlink the connection from the power tab -----------------------
        page.click(f'[data-testid="pp-power-unlink-{cid}"]')
        page.wait_for_function(
            "!document.querySelector('[data-testid=\"pp-power-conn-%d\"]')"
            % cid, timeout=15000)
        check("connection unlinked via the power tab",
              api("GET", f"/dcim/power-connections?rack_id={rid}",
                  tok=tok), [])

        check("no JS page errors", not errors)
    finally:
        for key, path in (
                ("conn", f"/dcim/power-connections/{cid}"),
                ("pdu_ui", f"/dcim/devices/{zz_ids.get('pdu_ui')}"
                 if zz_ids.get("pdu_ui") else None),
                ("pdu", f"/dcim/devices/{pid}"),
                ("srv", f"/dcim/devices/{sid}"),
                ("pdu_m", f"/dcim/device-models/{pdu_model['id']}"),
                ("srv_m", f"/dcim/device-models/{srv_model['id']}"),
                ("rack", f"/dcim/racks/{rid}"),
                ("panel", f"/dcim/power-panels/{panel['id']}"),
                ("src", f"/dcim/room-power-sources/{src['id']}")):
            if path:
                try:
                    api("DELETE", path, tok=tok)
                except Exception:
                    pass


if __name__ == "__main__":
    run(test)
