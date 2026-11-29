"""Equip pane: fluid width + NetBox-style image aspect (v8.x).

NetBox renders rack elevations at a comfortable fixed/flex width and lets
each device IMAGE keep its natural aspect ratio inside its U span (anchored
to the U height, centered) — the column never shrinks to the image and the
image is never stretched. Here:
- the facade/rear elevation columns stay wide and grow with the pane
  (flex 1, capped 520px), the stock-cards column takes the remaining width;
- the elevation column is at least 3 x U-height wide (the library images
  are normalized 240x80 = 3:1), so a 1U image always fits WITHOUT crop;
- the block background-size is 'auto 100%' (height-anchored, aspect kept),
  NOT '100% 100%' (stretch) nor 'cover' (crop).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_equip_width.py
"""

import time

from _e2e import (api, check, free_spot, login_token, open_equip,
                  room_with_dims, run)


def _measure(page) -> dict:
    return page.evaluate("""() => {
        const q = s => document.querySelector(s);
        const r = el => el ? Math.round(el.getBoundingClientRect().width) : null;
        const rh = el => el ? Math.round(el.getBoundingClientRect().height) : null;
        const host = q('.plan-space .rack-equip');
        const uPx = host ? parseFloat(getComputedStyle(host)
            .getPropertyValue('--rack-u-px')) : null;
        const slot = q('[data-face="front"] .rack-u-slot');
        const elev = q('[data-face="front"] > div');
        const block = q('[data-face="front"] [data-rack-h]');
        return {
            pane: r(q('.plan-space .rack-equip')),
            faceF: r(q('.rack-equip-face')),
            elev: r(elev),
            slotH: rh(slot),
            uPx: uPx,
            blockW: r(block),
            blockBg: block ? getComputedStyle(block).backgroundSize : null,
            blockImg: block ? getComputedStyle(block).backgroundImage : null,
            stock: r(q('.rack-equip-stock')),
            card: r(q('.rack-equip .stock-card-loose')),
            table: r(q('.rack-equip .stock-card-loose table.q-table')),
        };
    }""")


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rack_model = api("GET", "/dcim/rack-models", tok=tok)[0]
    dm = api("GET", "/dcim/device-models", tok=tok)[0]
    sx, sy = free_spot(tok, room, rack_model)
    rack = api("POST", "/dcim/racks", tok=tok, payload={
        "room_id": room["id"], "rack_model_id": rack_model["id"],
        "name": "zz-width-rack", "x_m": sx, "y_m": sy})
    dev = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dm["id"], "hostname": "zz-width-dev",
        "rack_id": rack["id"], "rack_position_start": 1,
        "status": "active"})
    try:
        res = {}
        for w, h in [(1920, 1000), (2560, 1400), (1360, 900)]:
            page.set_viewport_size({"width": w, "height": h})
            open_equip(page, room["name"], rack["name"])
            time.sleep(2.5)
            res[w] = _measure(page)
        w1920, w2560, w1360 = res[1920], res[2560], res[1360]

        for w, m in res.items():
            # the elevation column is at least as wide as the natural
            # (3:1) image at the fitted U height -> the image fits with
            # NO crop and is centered, never stretched
            check(f"{w}: elevation width >= 3 x U-slot height "
                  f"(elev={m['elev']}, slotH={m['slotH']})",
                  (m["elev"] or 0) >= 3 * (m["slotH"] or 0) - 2, True)
        # Only meaningful when the block HAS a device image — on a fresh
        # seed whose device model matches no library image, the block is a
        # plain accent fill (backgroundSize 'auto').
        if "url" in (w1920["blockImg"] or ""):
            check("1920: block image background-size is 'auto 100%' "
                  "(height-anchored, aspect preserved), not a stretch",
                  (w1920["blockBg"] or "").split(",")[0].strip(), "auto 100%")
        else:
            check("1920: no library image for this model (plain accent "
                  "block) — background-size check skipped", True, True)
        check("1920: block fills the elevation column width",
              abs((w1920["blockW"] or 0) - (w1920["elev"] or 0)) <= 2, True)
        check("1920: facade column wide again (> 320px, old 260px fix)",
              (w1920["faceF"] or 0) > 320, True)
        check("1920: elevation column wide (> 300px)",
              (w1920["elev"] or 0) > 300, True)
        check("2560: facades at least as wide as at 1920",
              (w2560["faceF"] or 0) >= (w1920["faceF"] or 0), True)
        check("2560: elevation column at least as wide as at 1920",
              (w2560["elev"] or 0) >= (w1920["elev"] or 0), True)
        check("1920: stock column takes the remaining width (> 500px)",
              (w1920["stock"] or 0) > 500, True)
        check("1920: stock card fills its column",
              (w1920["card"] or 0) >= (w1920["stock"] or 0) - 30, True)
        check("1920: card table fills the card (padding/scrollbar aside)",
              (w1920["table"] or 0) >= (w1920["card"] or 0) - 60, True)
        check("1360: narrow pane still usable (stock >= its 280px min)",
              (w1360["stock"] or 0) >= 280, True)
        check("1360: stock cards full pane width when wrapped",
              (w1360["stock"] or 0) >= (w1360["pane"] or 0) - 30, True)
        check("no JS page errors", errors == [])
    finally:
        api("DELETE", f"/dcim/devices/{dev['id']}", tok=tok)
        api("DELETE", f"/dcim/racks/{rack['id']}", tok=tok)


if __name__ == "__main__":
    run(test)
