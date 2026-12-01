"""E2E: room power sources (A/B) + the room 'kind' removal.

Scenario: on /dcim/sites, select a room -> its property card shows the
"Sources électriques" section with an add button per side (A/B). Fill
label + max power, save -> POST /dcim/room-power-sources; the card
switches to edit mode (save + delete buttons). Then open the equip pane
of a rack in that room: the power card's feed-A line shows the source
label and its max power. Also asserts rooms no longer carry a 'kind'.

Selectors: data-testid only (ui_kit conventions — no Quasar classes).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_room_sources.py
"""

from time import sleep

from _e2e import (api, check, click_tree_row, free_spot, login_token,
                  nav, open_equip, room_with_dims, run)


def _click_tab(page, testid: str, wait_sel: str, tries: int = 5) -> bool:
    """Click a props-panel tab (retry: a click racing a refresh is
    dropped) and wait for ``wait_sel`` to become visible in the panel."""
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
    # drop any leftover source on this room (previous aborted runs)
    for s in api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                 tok=tok):
        api("DELETE", f"/dcim/room-power-sources/{s['id']}", tok=tok)
    rm = api("GET", "/dcim/rack-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rm)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rm["id"], "name": "zz-src",
        "x_m": sx, "y_m": sy})
    rid = rack["id"]
    zz_room = None
    zz_pdu_model = None
    if not any((m.get("category") or "") == "pdu"
               for m in api("GET", "/dcim/device-models", tok=tok)):
        zz_pdu_model = api("POST", "/dcim/device-models", tok=tok, payload={
            "category": "pdu", "brand": "zz", "model_name": "zz-pdu-src",
            "height_u": 1, "outlet_count": 6})["id"]
    try:
        # -- the room kind (room/datacenter) is gone -------------------------
        r = next(x for x in api("GET", "/dcim/rooms", tok=tok)
                 if x["id"] == room["id"])
        check("room payload has no 'kind' field", "kind" in r, False)
        r = api("POST", "/dcim/rooms", tok=tok, payload={
            "site_id": room["site_id"], "name": "zz-kindless",
            "kind": "datacenter",  # ignored extra — must not 422 nor persist
            "width_m": 5.0, "length_m": 6.0, "height_m": 3.0})
        check("creating a room with kind=datacenter still works (ignored)",
              r.get("id") is not None, True)
        check("created room has no 'kind'", "kind" in r, False)
        zz_room = r["id"]

        # -- UI: the room card has the power-sources section ------------------
        nav(page, "/dcim/sites")
        check("room row clicked",
              click_tree_row(page, room["name"], wait=15.0), True)
        page.wait_for_selector('[data-testid="room-tab-power"]', timeout=15000)
        check("room card has the Électricité tab",
              page.locator('[data-testid="room-tab-power"]').count(), 1)
        check("room power tab opens (sources card visible)",
              _click_tab(page, "room-tab-power",
                         '[data-testid="src-save-A"]'), True)
        check("source A add button present (no source yet)",
              page.locator('[data-testid="src-save-A"]').count(), 1)
        check("no delete button before creation",
              page.locator('[data-testid="src-del-A"]').count(), 0)

        # fill label + max power, save -> POST
        page.fill('[data-testid="src-label-A"]', "zz-TGBT-A")
        page.fill('[data-testid="src-max-A"]', "6000")
        sleep(0.5)
        page.click('[data-testid="src-save-A"]')
        page.wait_for_function(
            "!!document.querySelector('[data-testid=\"src-del-A\"]')",
            timeout=15000)
        srcs = api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                   tok=tok)
        src_a = next((s for s in srcs if s["side"] == "A"), None)
        check("source A created via the UI",
              bool(src_a) and src_a.get("label") == "zz-TGBT-A"
              and src_a.get("max_power_w") == 6000
              and src_a.get("type") == "primary", True)
        check("card switched to edit mode (delete button)",
              page.locator('[data-testid="src-del-A"]').count(), 1)
        check("label field prefilled after save",
              page.locator('[data-testid="src-label-A"]').input_value(), "zz-TGBT-A")

        # duplicate side A via API -> 409
        import urllib.error
        try:
            api("POST", "/dcim/room-power-sources", tok=tok, payload={
                "room_id": room["id"], "side": "A"})
            dup = None
        except urllib.error.HTTPError as exc:
            dup = exc.code
        check("second source on side A rejected (409)", dup, 409)

        # -- delete source A via the UI (confirm dialog), then RE-ADD it:
        #    regression — the soft-deleted row used to keep occupying side A
        #    (plain unique constraint) and the re-create failed with 409
        page.click('[data-testid="src-del-A"]')
        page.wait_for_selector('[role=dialog]', timeout=10000)
        page.click('[role=dialog] .button-danger')  # confirm the delete
        page.wait_for_function(
            "!document.querySelector('[data-testid=\"src-del-A\"]')",
            timeout=15000)
        check("source A deleted via UI (card back to add mode)",
              page.locator('[data-testid="src-save-A"]').count(), 1)
        srcs = api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                   tok=tok)
        check("source A invisible in the API after delete",
              all(x["side"] != "A" for x in srcs), True)
        page.wait_for_function(
            "!!document.querySelector('[data-testid=\"plan-room-no-power\"]')",
            timeout=15000)
        check("plan flips to the CROSSED bolt (room without source)",
              page.locator('[data-testid="plan-room-no-power"]').count(), 1)
        check("positive room badge gone",
              page.locator('[data-testid="plan-room-power"]').count(), 0)

        # -- while the room has NO source, no PDU can be added ---------------
        check("equip pane opens (room without source)",
              open_equip(page, room["name"], "zz-src"), True)
        check("rack props Électricité tab opens",
              _click_tab(page, "rack-tab-power",
                         '[data-testid="pp-add-pdu"]'), True)
        page.click('[data-testid="pp-add-pdu"]')
        sleep(1.5)
        check("PDU dialog BLOCKED when the room has no source",
              page.locator('[role=dialog]').count(), 0)

        # -- back on the room card: re-create source A via the UI -------------
        check("room row clicked again",
              click_tree_row(page, room["name"], wait=15.0), True)
        check("room power tab reopens",
              _click_tab(page, "room-tab-power",
                         '[data-testid="src-save-A"]'), True)
        page.fill('[data-testid="src-label-A"]', "zz-TGBT-A")
        page.fill('[data-testid="src-max-A"]', "6000")
        sleep(0.5)
        page.click('[data-testid="src-save-A"]')
        page.wait_for_function(
            "!!document.querySelector('[data-testid=\"src-del-A\"]')",
            timeout=15000)
        srcs = api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                   tok=tok)
        check("source A RE-created after delete (no more 409)",
              any(x["side"] == "A" and x.get("label") == "zz-TGBT-A"
                  for x in srcs), True)

        # -- the PDU dialog's feed select now shows the source name -----------
        check("equip pane opens (room with source)",
              open_equip(page, room["name"], "zz-src"), True)
        check("rack props Électricité tab opens again",
              _click_tab(page, "rack-tab-power",
                         '[data-testid="pp-add-pdu"]'), True)
        page.click('[data-testid="pp-add-pdu"]')
        page.wait_for_selector('[role=dialog] [data-testid="pdu-feed"]',
                               timeout=10000)
        check("PDU dialog feed select shows the source name",
              "zz-TGBT-A" in page.locator('[role=dialog]').inner_text(), True)
        page.click('[role=dialog] .button-outline')  # cancel
        page.wait_for_function("!document.querySelector('[role=dialog]')",
                               timeout=10000)

        # -- equip pane of a rack in this room: feed A shows the source -------
        check("equip pane opens for zz-src",
              open_equip(page, room["name"], "zz-src"), True)
        check("rack props Électricité tab shows the source",
              _click_tab(page, "rack-tab-power",
                         '[data-testid="pp-power-src-A"]'), True)
        txt_a = page.locator('[data-testid="pp-power-src-A"]').inner_text()
        check("power card feed A shows source label + max W",
              "zz-TGBT-A" in txt_a and "6000" in txt_a, True)
        txt_b = page.locator('[data-testid="pp-power-src-B"]').inner_text()
        check("feed B has no source defined",
              "zz-TGBT-A" not in txt_b, True)

        # /power payload carries the sources too
        power = api("GET", f"/dcim/racks/{rid}/power", tok=tok)
        check("/power exposes the room sources",
              [s["side"] for s in power.get("sources", [])], ["A"])
        util_a = next(u for u in power["utilization"] if u["side"] == "A")
        check("feed A capacity = source max (6000 W)",
              util_a["capacity_w"], 6000)

        check("no JS page errors", not errors)
    finally:
        for s in api("GET", f"/dcim/room-power-sources?room_id={room['id']}",
                     tok=tok):
            api("DELETE", f"/dcim/room-power-sources/{s['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rid}", tok=tok)
        if zz_pdu_model:
            try:
                api("DELETE", f"/dcim/device-models/{zz_pdu_model}", tok=tok)
            except Exception:
                pass
        if zz_room:
            try:
                api("DELETE", f"/dcim/rooms/{zz_room}", tok=tok)
            except Exception:
                pass


if __name__ == "__main__":
    run(test)
