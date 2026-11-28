"""Rack view stock zone: the SAME 3 stock cards as the stock view.

v8.x: the equip pane's stock zone is rendered by the shared stock_cards
module — three always-present cards, in order:
1. GREEN card "Stocks de la salle <room>": one table section per stock
   of the rack's OWN room (stock header row + count + its devices);
2. BLUE card "Autres stocks du site": one table per other same-site
   stock (stock header row + its devices);
3. AMBER card "Pièces détachées libres": the loose spares by category.
A stock of ANOTHER site never appears (backend rejects it too).
The search field filters the device rows of all three cards.
Clicking a device row still racks the device on the first free U.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_stock_groups.py
"""

import time

from _e2e import (api, check, cleanup_delete, click_tree_row, free_spot,
                  login_token, nav, open_equip, room_with_dims, run)


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    # a second room in the SAME site, with its own stock
    room2 = api("POST", "/dcim/rooms", tok=tok, payload={
        "site_id": room["site_id"], "name": "zz-room2",
        "kind": "room", "width_m": 6.0, "length_m": 8.0, "height_m": 3.0})
    stock_a = api("POST", "/dcim/stocks", tok=tok,
                  payload={"room_id": room["id"], "name": "zz-rackstock-a"})
    stock_b = api("POST", "/dcim/stocks", tok=tok,
                  payload={"room_id": room2["id"], "name": "zz-rackstock-b"})
    dev_a = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-dev-a",
        "stock_id": stock_a["id"], "status": "stock"})
    dev_b = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-dev-b",
        "stock_id": stock_b["id"], "status": "stock"})
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-group-rack", "x_m": sx, "y_m": sy})
    try:
        check("equip pane opens for the rack",
              open_equip(page, room["name"], rack["name"]), True)

        def zone() -> str:
            return page.evaluate("""() => {
                const z = document.querySelector(
                    '.plan-space .rack-equip .stock-cards');
                return z ? z.innerText : '';
            }""")

        z = zone()
        # 1) the rack's own-room stock is a named section in the GREEN card
        check("own-room stock section shown in the green card",
              "zz-rackstock-a" in z, True)
        check("own-room stock device listed", "zz-dev-a" in z, True)
        green = page.evaluate("""() => {
            const c = document.querySelector(
                '.plan-space .rack-equip .stock-card-in');
            return c ? {title: (c.querySelector('.card-title') || {})
                               .textContent,
                        hasA: c.innerText.includes('zz-rackstock-a'),
                        hasDevA: c.innerText.includes('zz-dev-a')} : null;
        }""")
        check("green card titled with the room stocks", green["title"],
              None)  # truthy
        check("green card contains the own-room stock", green["hasA"], True)
        check("green card contains the stock's device", green["hasDevA"],
              True)
        # 2) the other same-site stock is a section in the BLUE card
        blue = page.evaluate("""() => {
            const c = document.querySelector(
                '.plan-space .rack-equip .stock-card-others');
            return c ? {title: (c.querySelector('.card-title') || {})
                               .textContent,
                        hasB: c.innerText.includes('zz-rackstock-b'),
                        hasDevB: c.innerText.includes('zz-dev-b')} : null;
        }""")
        check("blue card titled 'Autres stocks du site'",
              (blue or {}).get("title"), "Autres stocks du site")
        check("blue card contains the other stock", (blue or {}).get("hasB"),
              True)
        check("blue card contains the other stock's device",
              (blue or {}).get("hasDevB"), True)
        # card order: green (own room) BEFORE blue (others) in the DOM
        check("own-room card before the other-stocks card",
              page.evaluate("""() => {
                  const a = document.querySelector(
                      '.rack-equip .stock-card-in');
                  const b = document.querySelector(
                      '.rack-equip .stock-card-others');
                  return !!a && !!b
                      && (a.compareDocumentPosition(b)
                          & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
              }"""), True)
        # 3) the amber loose card exists too (3 cards always rendered)
        check("loose-spares (amber) card rendered",
              page.evaluate("""() => !!document.querySelector(
                  '.rack-equip .stock-card-loose')"""), True)

        # 4) the search field filters the device rows of the 3 cards
        page.fill('.plan-space .rack-equip .stock-search input', 'zz-dev-b')
        time.sleep(1.5)
        filt = page.evaluate("""() => {
            const z = document.querySelector(
                '.plan-space .rack-equip .stock-cards');
            return {b: z.innerText.includes('zz-dev-b'),
                    aHidden: !z.innerText.includes('zz-dev-a')};
        }""")
        check("search 'zz-dev-b' keeps its row", filt["b"], True)
        check("search 'zz-dev-b' hides zz-dev-a", filt["aHidden"], True)
        page.fill('.plan-space .rack-equip .stock-search input', '')
        time.sleep(1.5)
        check("clearing the search shows all rows again",
              "zz-dev-a" in zone(), True)

        # 5) clicking a device row racks the device from its stock
        page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.plan-space .rack-equip .stock-cards tbody tr:has(.dcim-drag-dev)')]
                .find(r => r.textContent.includes('zz-dev-a'));
            if (tr) tr.dispatchEvent(
                new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(2.0)
        d = api("GET", f"/dcim/devices/{dev_a['id']}", tok=tok)
        check("row click racked the device from its stock",
              (d["rack_id"], d["stock_id"], d["status"]),
              (rack["id"], None, "active"))

        check("no JS page errors", errors == [])
    finally:
        cleanup_delete(f"/dcim/devices/{dev_a['id']}", tok)
        cleanup_delete(f"/dcim/devices/{dev_b['id']}", tok)
        cleanup_delete(f"/dcim/racks/{rack['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock_a['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock_b['id']}", tok)
        cleanup_delete(f"/dcim/rooms/{room2['id']}", tok)


if __name__ == "__main__":
    run(test)
