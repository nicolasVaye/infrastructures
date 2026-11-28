"""Rack elevation: true U scale, U-number gutter, drag footprint.

In the assignment window (rack view):
- a racked device BLOCK is exactly height_u x U px tall and a free
  slot exactly U px (U = the measured --rack-u-px, v8.x floor 40 px):
  devices are drawn at their true U scale (a 4U block is twice as tall
  as a 2U one);
- a SINGLE U-number gutter sits BETWEEN the front and rear elevations
  (not duplicated on each face), one U-tall cell per U, first cell =
  u_size;
- hovering a free U shows a green outline; while dragging a chip/block
  (data-rack-h), the target footprint (h U slots) gets the green
  .rack-u-hl class, clamped to the rack bounds — and the drop lands at
  exactly that clamped top U;
- the "Modifier" (edit) button is gone from this window (rack editing
  lives in the right-hand property panel).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_rack_elevation_scale.py
"""

import time

from _e2e import (api, check, cleanup_delete, free_spot, login_token,
                  open_equip, room_with_dims, run)

# v8.x: one U = the CSS var --rack-u-px, clamped [20..56] then DOUBLED
# (effective [40..112], default 40 px at a normal window). The test measures
# the real slot height instead of hardcoding a pixel value.
U_PX_FLOOR = 40


def _open_rack_view(page, room, rack) -> None:
    # v8.x: the rack view is the 'equip' middle-pane mode (no more dialog)
    open_equip(page, room["name"], rack["name"])


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    rm = api("GET", "/dcim/rack-models", tok=tok)[0]
    u_size = rm.get("u_size") or 42
    models = api("GET", "/dcim/device-models", tok=tok)
    # tallest model that still fits in this rack, capped at 12U to keep
    # the elevation dialog readable (a 44U chassis does not fit a 42U
    # rack — the devicetype-library import can bring those in)
    fitting = [m for m in models if 1 <= (m.get("height_u") or 1) <= u_size]
    pool = [m for m in fitting if 2 <= (m.get("height_u") or 1) <= 12] or fitting
    dm = max(pool, key=lambda m: m.get("height_u") or 1)
    h = dm.get("height_u") or 1
    # remove leftovers from a previous crashed run (same names)
    for d in api("GET", "/dcim/devices", tok=tok):
        if (d.get("hostname") or "").startswith("zz-scale"):
            api("DELETE", f"/dcim/devices/{d['id']}", tok=tok)
    for r in api("GET", "/dcim/racks", tok=tok):
        if r["name"].startswith("zz-scale"):
            api("DELETE", f"/dcim/racks/{r['id']}", tok=tok)
    rack = dev = dev2 = None
    try:
        sx, sy = free_spot(tok, room, rm)
        rack = api("POST", "/dcim/racks", tok=tok, payload={
            "room_id": room["id"], "rack_model_id": rm["id"],
            "name": "zz-scale-rack", "x_m": sx, "y_m": sy})
        dev = api("POST", "/dcim/devices", tok=tok, payload={
            "device_model_id": dm["id"], "hostname": "zz-scale-dev",
            "rack_id": rack["id"], "rack_position_start": 1,
            "status": "active"})
        dev2 = api("POST", "/dcim/devices", tok=tok, payload={
            "device_model_id": dm["id"], "hostname": "zz-scale-loose",
            "status": "stock"})
        _open_rack_view(page, room, rack)
        dlg_txt = page.evaluate(
            "() => (document.querySelector('.plan-space .rack-equip') || {})"
            ".innerText || ''")
        check("no 'Modifier' button in the assignment window",
              "Modifier" not in dlg_txt, True)

        # --- true U scale: block = h * U, slot = U (measured) ------------
        # NB: a block WITH a device image carries no text (v8.x NetBox-style
        # image-only blocks) — find it by its data-u-start attribute, not
        # by hostname text.
        scale = page.evaluate("""() => {
            const pane = document.querySelector('.plan-space .rack-equip');
            const blk = pane && pane.querySelector('[data-u-start]');
            const slot = pane && pane.querySelector('.rack-u-slot');
            return {
                block_h: blk ? blk.getBoundingClientRect().height : null,
                block_attr: blk ? blk.getAttribute('data-rack-h') : null,
                slot_h: slot ? slot.getBoundingClientRect().height : null,
                varVal: pane ? parseFloat(getComputedStyle(pane)
                    .getPropertyValue('--rack-u-px')) : null,
            };
        }""")
        check("racked block height == h * U (true scale)",
              scale["block_h"] is not None
              and abs(scale["block_h"] - h * scale["slot_h"]) <= 2, True)
        check("block carries data-rack-h", scale["block_attr"], str(h))
        check("free slot height == --rack-u-px (>= the 40px v8.x floor)",
              scale["slot_h"] is not None
              and abs(scale["slot_h"] - scale["varVal"]) <= 1
              and scale["slot_h"] >= U_PX_FLOOR, True)

        # --- SINGLE U-number gutter BETWEEN the two faces -----------------
        gut = page.evaluate("""() => {
            const dlg = document.querySelector('.plan-space .rack-equip');
            const g = dlg.querySelector('.rack-u-gutter');
            if (!g) return {found: false};
            const cells = [...g.children];
            const cols = [...dlg.querySelectorAll('[data-face]')]
                .map(f => f.querySelector(':scope > div'));
            const gr = g.getBoundingClientRect();
            const fr = cols[0].getBoundingClientRect();
            const rr = cols[1].getBoundingClientRect();
            return {found: true,
                    n: cells.length,
                    first: cells[0] ? cells[0].innerText : null,
                    cell_h: cells[0]
                        ? cells[0].getBoundingClientRect().height : null,
                    // right of the front slot column; and left of the rear
                    // column when both faces share a line (v8.x: on a narrow
                    // pane the rear face wraps BELOW the front one)
                    sameLine: Math.abs(fr.top - rr.top) < 5,
                    between: gr.left >= fr.right - 2
                          && gr.right <= fr.right + 30
                          && (Math.abs(fr.top - rr.top) >= 5
                              || gr.right <= rr.left + 2)};
        }""")
        check("exactly one gutter in the dialog",
              page.evaluate(
                  "() => document.querySelectorAll('.plan-space .rack-equip .rack-u-gutter').length") == 1,
              True)
        check("gutter found", gut.get("found"), True)
        check("gutter has one cell per U", gut.get("n"), u_size)
        check("gutter top cell == u_size", gut.get("first"), str(u_size))
        check("gutter cells are U tall (aligned with slots)",
              gut.get("cell_h") is not None
              and abs(gut["cell_h"] - scale["slot_h"]) <= 1, True)
        check("gutter sits BETWEEN front and rear",
              gut.get("between"), True)

        # --- v8.x: occupied U numbers are RED + centered; free ones not ---
        gstyle = page.evaluate("""() => {
            const pane = document.querySelector('.plan-space .rack-equip');
            const cells = [...pane.querySelectorAll('.rack-u-gutter > *')];
            const used = cells.find(c => c.textContent === '1');   // U1 occupied
            const free = cells.find(c => c.textContent === String(
                document.querySelector('.plan-space [data-face="front"]')
                    .getAttribute('data-u-size')));                 // top U free
            const cs = el => el ? getComputedStyle(el) : null;
            return {usedCls: used && used.className,
                    usedColor: cs(used) ? cs(used).color : null,
                    usedAlign: cs(used) ? cs(used).textAlign : null,
                    freeCls: free && free.className,
                    freeColor: cs(free) ? cs(free).color : null,
                    freeAlign: cs(free) ? cs(free).textAlign : null};
        }""")
        check("occupied U number carries .rack-u-used",
              "rack-u-used" in (gstyle["usedCls"] or ""), True)
        check("occupied U number is RED rgb(239,68,68)",
              gstyle["usedColor"], "rgb(239, 68, 68)")
        check("occupied U number is CENTERED", gstyle["usedAlign"], "center")
        check("free U number has NO .rack-u-used",
              "rack-u-used" not in (gstyle["freeCls"] or ""), True)
        check("free U number stays right-aligned", gstyle["freeAlign"],
              "right")

        # --- v8.x: a device IMAGE block is height-anchored (auto 100%) ------
        # (a block whose model has no image is a plain accent block — the
        # background-size check only applies when there IS an image)
        bgs = page.evaluate("""() => {
            const blk = document.querySelector(
                '.plan-space .rack-equip [data-u-start]');
            if (!blk) return null;
            const cs = getComputedStyle(blk);
            return {img: cs.backgroundImage, size: cs.backgroundSize};
        }""")
        if bgs and "url" in (bgs["img"] or ""):
            # computed value has one entry per background layer
            check("block image background-size == auto 100% (NetBox-style: "
                  "height-anchored, natural aspect kept, never stretched)",
                  (bgs["size"] or "").split(",")[0].strip(), "auto 100%")
        else:
            check("no device image in this environment (plain accent block) "
                  "— background-size check skipped", True, True)

        # --- v8.x: elevation column WIDE enough for the natural image ------
        # library device SVGs are viewBox 240x80 (3:1 per U): the elevation
        # column must be at least 3 x U-height wide so the height-anchored
        # image fits without crop (it is centered, never deformed)
        aspect = page.evaluate("""() => {
            const face = document.querySelector(
                '.plan-space .rack-equip [data-face="front"]');
            const elev = face.querySelector(':scope > div');
            const slot = face.querySelector('.rack-u-slot');
            const er = elev.getBoundingClientRect();
            const sr = slot.getBoundingClientRect();
            return {w: er.width, h: sr.height,
                    ratio: sr.height ? er.width / sr.height : 0};
        }""")
        check("elevation width >= 3 x U-slot height (image fits uncropped), "
              f"got ratio {aspect['ratio']:.2f}", aspect["ratio"] >= 3.0 - 0.05,
              True)

        # --- hover green outline on a free U ------------------------------
        slot = page.locator(".plan-space .rack-equip .rack-u-slot").first
        slot.hover()
        time.sleep(0.5)
        shadow = page.evaluate("""() => {
            const s = document.querySelector('.plan-space .rack-equip .rack-u-slot');
            return getComputedStyle(s).boxShadow;
        }""")
        check("hovered free U gets the green outline",
              "rgb(34, 197, 94)" in shadow, True)

        # --- drag footprint: green when free, RED on overlap --------------
        occ_attr = page.evaluate("""() => document.querySelector(
            '.plan-space .rack-equip [data-face="front"]').getAttribute('data-occupied')""")
        check("face row publishes its occupied U ranges",
              occ_attr, f"1-{h}")

        def _drag_over(u_slot: int) -> dict:
            return page.evaluate("""(u) => {
                const chip = [...document.querySelectorAll(
                    '.plan-space .rack-equip .stock-cards td.dcim-drag-dev[data-rack-h]')]
                    .find(b => b.innerText.includes('zz-scale-loose'));
                if (!chip) return {found: false};
                chip.dispatchEvent(new Event('dragstart', {bubbles: true}));
                const dragH = window.__rackDragH;
                const face = document.querySelector(
                    '.plan-space .rack-equip [data-face="front"]');
                const slot = face.querySelector(
                    '.rack-u-slot[data-u="' + u + '"]');
                if (!slot) return {found: false, dragH};
                slot.dispatchEvent(new Event('dragover', {bubbles: true,
                                                          cancelable: true}));
                const pick = cls => [...face.querySelectorAll(
                    '.rack-u-slot.' + cls)]
                    .map(s => parseInt(s.getAttribute('data-u')))
                    .sort((a, b) => b - a);
                return {found: true, dragH, hl: pick('rack-u-hl'),
                        bad: pick('rack-u-bad'), u};
            }""", u_slot)

        check("chip dragstart sets the drag height",
              _drag_over(u_size).get("dragH"), h)

        # free area (bottom of the rack): GREEN footprint, clamped
        ok_hl = _drag_over(u_size)
        start_ok = max(1, min(u_size - h + 1, u_size - h + 1))
        check("free footprint is GREEN (rack-u-hl)",
              ok_hl.get("hl"),
              list(range(start_ok + h - 1, start_ok - 1, -1)))
        check("free footprint has no RED slot", ok_hl.get("bad"), [])

        # overlapping area (slot just above the racked block, U h+2):
        # start = h-1, range h-1..h+2 intersects the occupied 1..h -> RED
        ov = _drag_over(h + 2)
        start_ov = max(1, min(h + 2 - h + 1, u_size - h + 1))
        # only FREE slots of the footprint can carry the class (U1..h are
        # the racked block, not slots) — the block must be red too
        exp_bad = [u for u in range(start_ov + h - 1, start_ov - 1, -1)
                   if u > h]
        check("overlapping footprint is RED on the free slots (rack-u-bad)",
              ov.get("bad"), exp_bad)
        check("overlapping footprint has no GREEN slot", ov.get("hl"), [])
        blk_red = page.evaluate("""() => {
            const blk = document.querySelector(
                '.plan-space .rack-equip [data-u-start]');
            return blk ? blk.classList.contains('rack-u-bad') : null;
        }""")
        check("the overlapped BLOCK turns red too", blk_red, True)

        # drop on the overlapping slot -> backend 409 + LOCALIZED toast
        page.evaluate("""(u) => {
            const face = document.querySelector('.plan-space .rack-equip [data-face="front"]');
            const slot = face.querySelector('.rack-u-slot[data-u="' + u + '"]');
            slot.dispatchEvent(new Event('drop', {bubbles: true,
                                                  cancelable: true}));
        }""", h + 2)
        time.sleep(2.0)
        d2 = api("GET", f"/dcim/devices/{dev2['id']}", tok=tok)
        check("overlapping drop rejected (device stays unracked)",
              d2["rack_id"] is None, True)
        toast = page.evaluate("""() => [...document.querySelectorAll('.toast')]
            .map(x => x.innerText).join(' | ')""")
        check("409 overlap toast is LOCALIZED (fr)",
              "Chevauchement de U" in toast and "overlap" not in toast, True)
        check("toast names the occupied range",
              f"U1-U{h}" in toast, True)

        # drop on the free bottom slot -> lands at the clamped top U
        res = page.evaluate("""() => {
            const face = document.querySelector('.plan-space .rack-equip [data-face="front"]');
            const slot = face.querySelector('.rack-u-slot[data-u="' + %d + '"]');
            slot.dispatchEvent(new Event('dragover', {bubbles: true,
                                                      cancelable: true}));
            const marked = [...face.querySelectorAll('.rack-u-slot.rack-u-hl')]
                .map(s => parseInt(s.getAttribute('data-u'))).sort((a, b) => b - a);
            slot.dispatchEvent(new Event('drop', {bubbles: true,
                                                  cancelable: true}));
            return {marked};
        }""" % u_size)
        expected_start = u_size - h + 1
        time.sleep(2.0)
        d2 = api("GET", f"/dcim/devices/{dev2['id']}", tok=tok)
        check("drop lands at the clamped top U (matches green footprint)",
              (d2["rack_id"], d2["rack_position_start"]),
              (rack["id"], expected_start))
        check("footprint before drop == slots start..start+h-1",
              res["marked"],
              list(range(expected_start + h - 1, expected_start - 1, -1)))

        # --- v8.x height fit: --rack-u-px grows with the window height ---
        def _u_px() -> dict:
            return page.evaluate("""() => {
                const pane = document.querySelector('.plan-space .rack-equip');
                const slot = pane.querySelector('.rack-u-slot');
                const gut = pane.querySelector('.rack-u-gutter > *');
                const blk = pane.querySelector('[data-u-start]');
                const h = blk ? parseInt(blk.getAttribute('data-rack-h')) : 1;
                return {varVal: getComputedStyle(pane)
                                 .getPropertyValue('--rack-u-px').trim(),
                        slot: slot ? slot.getBoundingClientRect().height : null,
                        gutter: gut ? gut.getBoundingClientRect().height : null,
                        block: blk ? blk.getBoundingClientRect().height : null,
                        h};
            }""")
        d = _u_px()
        check("default window: U height stays at the 40px v8.x floor",
              d["slot"], float(U_PX_FLOOR))
        check("gutter cell aligned with the slot", d["gutter"], d["slot"])
        check("block height == h * U height", d["block"],
              float(d["h"] * d["slot"]))
        page.set_viewport_size({"width": 1920, "height": 1400})
        time.sleep(2.5)
        t = _u_px()
        check("tall window (1400px): U height grew beyond the 40px floor",
              (t["slot"] or 0) > U_PX_FLOOR, True)
        check("tall window: gutter still aligned with the slot",
              t["gutter"], t["slot"])
        check("tall window: block still h * U height",
              t["block"], float(t["h"] * t["slot"]))
        page.set_viewport_size({"width": 1280, "height": 720})
        time.sleep(2.0)

        check("no JS page errors", errors == [])
    finally:
        if dev:
            cleanup_delete(f"/dcim/devices/{dev['id']}", tok)
        if dev2:
            cleanup_delete(f"/dcim/devices/{dev2['id']}", tok)
        if rack:
            cleanup_delete(f"/dcim/racks/{rack['id']}", tok)


if __name__ == "__main__":
    run(test)
