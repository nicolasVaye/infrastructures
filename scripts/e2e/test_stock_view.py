"""Stock rows in the treeview + the STOCK middle-pane mode.

A stock created on a room appears as a tree row under its room (box
icon 'inventory_2', device count in the Nbre column, green selection
band when selected). Clicking it switches the middle pane to STOCK
mode (neither map nor plan; the Carte/Plan/Stock toggle gains a Stock
segment): THREE always-rendered cards under the section header (stock
name + count + room + site): the stock's own devices (card tinted with
the stock-row selection GREEN, no inner title), the OTHER stocks of the
same site (card tinted with the site-row selection BLUE, clickable rows),
then the LOOSE spares (amber card, not racked, not in any stock) with an
admin add button (PATCH stock_id) / remove button (PATCH stock_id=null).
The right panel shows the stock card (room/site/count + admin
rename/delete). Re-clicking the selected stock row STAYS on the stock
view (same rule as a rack: clicking a selected row never toggles back).

Run: PW=... uv run --with playwright -- python scripts/e2e/test_stock_view.py
"""

import time

from _e2e import (api, check, cleanup_delete, click_tree_row, login_token,
                  nav, room_with_dims, run)


def _dnd_dispatch(page, phase: str, src_sel: str, src_text: str,
                  tgt_sel: str, tgt_text: str = "") -> bool:
    """Dispatch one synthetic HTML5 DnD phase ('dragstart' on the source
    row, 'dragover'/'drop' on the target). NiceGUI forwards native dom
    events, so synthetic DragEvents drive the same handlers."""
    return page.evaluate("""([phase, srcSel, srcText, tgtSel, tgtText]) => {
        const src = [...document.querySelectorAll(srcSel)]
            .find(el => el.textContent.includes(srcText));
        let tgt = null;
        if (tgtText) {
            tgt = [...document.querySelectorAll(tgtSel)]
                .find(el => el.textContent.includes(tgtText));
        } else {
            tgt = document.querySelector(tgtSel);
        }
        if (!src || !tgt) return false;
        const el = phase === 'dragstart' ? src : tgt;
        el.dispatchEvent(new DragEvent(phase, {bubbles: true,
                                               cancelable: true}));
        return true;
    }""", [phase, src_sel, src_text, tgt_sel, tgt_text])


def _dnd(page, src_sel, src_text, tgt_sel, tgt_text="") -> None:
    """Full synthetic drag&drop: dragstart on the source row (let the
    websocket carry it server-side), then dragover+drop on the target."""
    ok = _dnd_dispatch(page, "dragstart", src_sel, src_text, tgt_sel, tgt_text)
    time.sleep(1.2)
    _dnd_dispatch(page, "dragover", src_sel, src_text, tgt_sel, tgt_text)
    time.sleep(0.3)
    ok2 = _dnd_dispatch(page, "drop", src_sel, src_text, tgt_sel, tgt_text)
    check(f"DnD events dispatched ({src_text} -> {tgt_text or tgt_sel})",
          ok and ok2, True)
    time.sleep(2.0)
    # a real browser ALWAYS fires dragend at the end of a drag — dispatch it
    # too, else body.dcim-dragging stays set and every cell shows "grabbing"
    _dnd_dispatch(page, "dragend", src_sel, src_text, tgt_sel, tgt_text)
    time.sleep(0.3)


def _row_button(page, text: str, icon: str) -> None:
    """Click the round icon-button `icon` inside the .plan-space row
    whose text contains `text`. The row is either a tree-table <tr>
    (loose spares, grouped by category) or a plain ui.row div (in-stock
    devices) — match on the closest <tr>, else on the direct parent."""
    page.evaluate("""([text, icon]) => {
        const btns = [...document.querySelectorAll('.plan-space .q-btn')]
            .filter(b => b.querySelector('.q-icon')
                     && b.querySelector('.q-icon').textContent === icon);
        const btn = btns.find(b => {
            const scope = b.closest('tr') || b.parentElement;
            return scope && scope.innerText.includes(text);
        });
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""", [text, icon])


def test(page, errors) -> None:
    tok = login_token()
    room = room_with_dims(tok)
    dev_model = api("GET", "/dcim/device-models", tok=tok)[0]
    stock = api("POST", "/dcim/stocks", tok=tok,
                payload={"room_id": room["id"], "name": "zz-view-stock"})
    stock2 = api("POST", "/dcim/stocks", tok=tok,
                 payload={"room_id": room["id"], "name": "zz-view-stock2"})
    dev_in2 = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-ins2",
        "stock_id": stock2["id"], "status": "stock"})
    dev_in = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-ins",
        "stock_id": stock["id"], "status": "stock"})
    dev_loose = api("POST", "/dcim/devices", tok=tok, payload={
        "device_model_id": dev_model["id"], "hostname": "zz-loose",
        "status": "stock"})
    try:
        nav(page, "/dcim/sites")
        check("room row clicked", click_tree_row(page, room["name"],
                                                 wait=15.0), True)
        time.sleep(1.0)
        check("stock row visible in the tree",
              click_tree_row(page, "zz-view-stock", wait=15.0), True)
        time.sleep(2.0)

        # tree row carries the box icon + the count column
        icon = page.evaluate("""() => {
            const tr = [...document.querySelectorAll('.dcim-table tbody tr')]
                .find(r => r.textContent.includes('zz-view-stock'));
            return tr ? !!tr.querySelector('.material-icons')
                && tr.querySelector('.material-icons').textContent : null;
        }""")
        check("stock row has the inventory_2 icon", icon, "inventory_2")
        row_txt = page.evaluate("""() => {
            const tr = [...document.querySelectorAll('.dcim-table tbody tr')]
                .find(r => r.textContent.includes('zz-view-stock'));
            return tr ? tr.innerText : '';
        }""")
        check("stock row shows its device count", "1" in row_txt, True)
        # selected row is flagged + bold (single-band green rule)
        sel = page.evaluate("""() => {
            const tr = document.querySelector(
                '.dcim-table tbody tr:has(td .stock-sel-flag)');
            return tr ? getComputedStyle(tr.querySelector('td')).fontWeight
                      : null;
        }""")
        check("selected stock row is bold (700)", sel, "700")

        # middle pane = STOCK view: in-stock device + loose spare listed
        mid = page.evaluate(
            "() => (document.querySelector('.plan-space') || {})"
            ".innerText || ''")
        check("stock view lists the in-stock device", "zz-ins" in mid, True)
        check("stock view lists the loose spare", "zz-loose" in mid, True)
        # v7.65: EVERY card shows its equipment content as a table
        check("in-stock (green) card shows a category TABLE with zz-ins",
              page.evaluate("""() => {
                  const c = document.querySelector(
                      '.plan-space .stock-card-in');
                  const tbl = c && c.querySelector('table.q-table');
                  const tr = tbl && [...tbl.querySelectorAll('tbody tr')]
                      .find(r => r.textContent.includes('zz-ins'));
                  return !!tr;
              }"""), True)
        check("other-stocks (blue) card shows a TABLE per stock: "
              "zz-view-stock2 row + its device zz-ins2",
              page.evaluate("""() => {
                  const c = document.querySelector(
                      '.plan-space .stock-card-others');
                  if (!c) return false;
                  const trs = [...c.querySelectorAll('table.q-table tbody tr')];
                  return trs.some(r => r.textContent.includes(
                             'zz-view-stock2'))
                      && trs.some(r => r.textContent.includes('zz-ins2'));
              }"""), True)
        check("stock name is the TITLE INSIDE the green card (v7.65)",
              page.evaluate("""() => {
                  const t = document.querySelector(
                      '.plan-space .stock-card-in .card-title');
                  return t ? t.textContent : null;
              }"""), "zz-view-stock")
        check("no 'Dans ce stock' label anymore",
              "Dans ce stock" not in mid, True)
        check("stock view section labels (fr): other-stocks + loose cards",
              "Autres stocks du site" in mid
              and "Pièces détachées libres" in mid, True)
        check("no map / no plan mounted in stock mode",
              page.evaluate("""() => !document.querySelector(
                  '.plan-space .nicegui-leaflet')
                  && !document.querySelector('.plan-space .room-plan-host')"""),
              True)
        # toggle gained the Stock segment — and DROPS Plan: a stock has
        # no 2D plan, only Carte/Stock are offered
        check("toggle has a Stock segment", page.evaluate(
            """() => [...document.querySelectorAll('.plan-space .q-btn-toggle')]
                .some(tg => tg.innerText.includes('Stock'))"""), True)
        check("toggle has NO Plan segment while a stock is selected",
              page.evaluate(
                  """() => ![...document.querySelectorAll(
                      '.plan-space .q-btn-toggle')]
                      .some(tg => tg.innerText.includes('Plan'))"""), True)

        # props panel = stock card (name, room, count)
        panel = page.evaluate(
            "() => (document.querySelector('.props-panel') || {})"
            ".innerText || ''")
        check("props panel shows the stock card",
              "zz-view-stock" in panel and room["name"] in panel, True)
        check("stock view badge shows the device count",
              "1 équipement(s)" in mid, True)

        # v8.x: the stock view has the SAME search field as the equip pane
        # — it filters the device rows of all 3 cards (state kept server-
        # side, so the input keeps the focus while typing)
        check("stock view search field present",
              page.evaluate("""() => !!document.querySelector(
                  '.plan-space .stock-cards .stock-search input')"""),
              True)
        page.fill('.plan-space .stock-cards .stock-search input', 'zz-loose')
        time.sleep(1.5)
        filt = page.evaluate("""() => {
            const z = document.querySelector('.plan-space .stock-cards');
            return {loose: z.innerText.includes('zz-loose'),
                    insHidden: !z.innerText.includes('zz-ins')};
        }""")
        check("search 'zz-loose' keeps the loose row", filt["loose"], True)
        check("search 'zz-loose' hides the in-stock row", filt["insHidden"],
              True)
        page.fill('.plan-space .stock-cards .stock-search input', '')
        time.sleep(1.5)
        check("clearing the search shows all rows again",
              "zz-ins" in page.evaluate(
                  "() => document.querySelector('.plan-space')"
                  ".innerText"), True)

        # admin action: place the loose spare INTO the stock
        _row_button(page, "zz-loose", "add")
        time.sleep(2.0)
        d = api("GET", f"/dcim/devices/{dev_loose['id']}", tok=tok)
        check("loose spare placed in the stock via UI",
              (d["stock_id"], d["status"]), (stock["id"], "stock"))
        stocks = api("GET", f"/dcim/stocks?room_id={room['id']}", tok=tok)
        check("stock device_count now 2",
              next(s for s in stocks if s["id"] == stock["id"])
              ["device_count"], 2)

        # admin action: take the device back OUT of the stock
        _row_button(page, "zz-ins", "remove")
        time.sleep(2.0)
        d = api("GET", f"/dcim/devices/{dev_in['id']}", tok=tok)
        check("device taken out of the stock (loose)",
              d["stock_id"] is None, True)

        # the stock is now EMPTY: both cards must still be rendered
        # ("Dans ce stock" card + "Pièces détachées libres" card)
        check("empty stock still shows ALL 3 cards (in + others + loose)",
              page.evaluate("""() => !!document.querySelector(
                  '.plan-space .stock-card-in')
                  && !!document.querySelector('.plan-space .stock-card-others')
                  && !!document.querySelector('.plan-space .stock-card-loose')"""),
              True)

        # v7.65 card tints = the treeview row-selection colors:
        # own stock = stock-row green, other stocks of the site = site-row
        # blue, loose spares = the amber of the rack-assignment dialog
        bg = page.evaluate("""() => {
            const g = s => { const c = document.querySelector(s);
                return c ? getComputedStyle(c).backgroundColor : null; };
            return {inStock: g('.plan-space .stock-card-in'),
                    others: g('.plan-space .stock-card-others'),
                    loose: g('.plan-space .stock-card-loose')};
        }""")
        check("own-stock card tinted like a selected STOCK row "
              "(green rgba(34,197,94,.18))",
              (bg or {}).get("inStock"), "rgba(34, 197, 94, 0.18)")
        check("other-stocks card tinted like a selected SITE row "
              "(blue rgba(59,130,246,.20))",
              (bg or {}).get("others"), "rgba(59, 130, 246, 0.2)")
        check("loose card tinted amber rgba(245,158,11,.10) like the "
              "rack-assignment dialog",
              (bg or {}).get("loose"), "rgba(245, 158, 11, 0.1)")

        # v7.65 affordances: cursor on rows, drag cursor, green outline on
        # the hovered drop target, bottom margin between per-stock tables
        cur = page.evaluate("""() => {
            const devTr = document.querySelector(
                '.stock-card-in tbody tr:has(.dcim-drag-dev)');
            const catTr = [...document.querySelectorAll(
                '.stock-card-in tbody tr')]
                .find(tr => !tr.querySelector('.dcim-drag-dev'));
            const infoTd = tr => tr ? tr.querySelectorAll('td')[1] : null;
            const dev = devTr && devTr.querySelector('.row');
            const cat = catTr && catTr.querySelector('.row');
            const di = infoTd(devTr), ci = infoTd(catTr);
            return {dev: dev ? getComputedStyle(dev).cursor : null,
                    cat: cat ? getComputedStyle(cat).cursor : null,
                    devInfo: di ? getComputedStyle(di).cursor : null,
                    catInfo: ci ? getComputedStyle(ci).cursor : null,
                    devInfoDrag: di ? di.getAttribute('draggable') : null,
                    catInfoDrag: ci ? ci.getAttribute('draggable') : null,
                    devTr: devTr ? getComputedStyle(devTr).cursor : null,
                    catTr: catTr ? getComputedStyle(catTr).cursor : null};
        }""")
        check("device row NAME cell cursor is grab (draggable)",
              cur["dev"], "grab")
        check("category row NAME cell cursor is default (NOT the hand)",
              cur["cat"], "default")
        check("device row MODEL cell cursor is grab (SAME icon as name)",
              cur["devInfo"], "grab")
        check("category row NUMBER cell cursor is default (NOT the hand)",
              cur["catInfo"], "default")
        check("device row <tr> cursor is grab (whole row)", cur["devTr"], "grab")
        check("category row <tr> cursor is default (whole row)",
              cur["catTr"], "default")
        check("device row MODEL cell is draggable too (drag from model)",
              cur["devInfoDrag"], "true")
        check("category row NUMBER cell is NOT draggable",
              cur["catInfoDrag"], "false")
        dragsrc = page.evaluate("""() => {
            const td = document.querySelector(
                '.stock-card-loose tbody tr:has(.dcim-drag-dev) td.dcim-drag-dev');
            if (!td) return null;
            const dt = new DataTransfer();
            td.dispatchEvent(new DragEvent('dragstart',
                {bubbles: true, cancelable: true, dataTransfer: dt}));
            const r = {stockDrag: window.__stockDrag === true,
                       ghost: !!document.querySelector('[data-dcim-ghost]')};
            document.dispatchEvent(new DragEvent('dragend',
                {bubbles: true, cancelable: true, dataTransfer: dt}));
            return r;
        }""")
        check("dragstart from the MODEL cell is recognized (__stockDrag)",
              dragsrc["stockDrag"], True)
        check("custom drag ghost chip created at dragstart (drag visible)",
              dragsrc["ghost"], True)
        mb = page.evaluate("""() => {
            const w = document.querySelector('.stock-other-wrap');
            return w ? getComputedStyle(w).marginBottom : null;
        }""")
        check("small bottom margin between the per-stock tables",
              mb, "8px")
        page.evaluate("""() => {
            const dev = document.querySelector('.stock-card-loose .dcim-drag-dev');
            dev.dispatchEvent(new DragEvent('dragstart',
                {bubbles: true, cancelable: true}));
        }""")
        time.sleep(1.0)
        check("dragstart -> body.dcim-dragging (grabbing cursor during drag)",
              page.evaluate(
                  "() => document.body.classList.contains('dcim-dragging')"),
              True)
        page.evaluate("""() => {
            document.querySelector('.stock-card-in').dispatchEvent(
                new DragEvent('dragover', {bubbles: true, cancelable: true}));
        }""")
        time.sleep(0.3)
        check("dragover a target -> green outline (.stock-hl) applied",
              page.evaluate("""() => document.querySelector('.stock-card-in')
                  .classList.contains('stock-hl')"""), True)
        # per-TABLE outline inside the others card (one per stock)
        page.evaluate("""() => {
            const tbl = [...document.querySelectorAll(
                '.stock-card-others table.q-table')]
                .find(t => t.textContent.includes('zz-view-stock2'));
            if (tbl) tbl.dispatchEvent(new DragEvent('dragover',
                {bubbles: true, cancelable: true}));
        }""")
        time.sleep(0.3)
        check("dragover an other-stock TABLE -> outline on THAT table "
              "(one per stock)",
              page.evaluate("""() => {
                  const tbl = [...document.querySelectorAll(
                      '.stock-card-others table.q-table')]
                      .find(t => t.textContent.includes('zz-view-stock2'));
                  const tgt = tbl && tbl.closest('.stock-drop-target');
                  const card = document.querySelector('.stock-card-in');
                  return tgt && tgt.classList.contains('stock-hl')
                      && !card.classList.contains('stock-hl');
              }"""), True)
        page.evaluate("""() => document.dispatchEvent(
            new DragEvent('dragend', {bubbles: true, cancelable: true}))""")
        time.sleep(0.5)
        check("dragend -> grabbing cursor + outline removed",
              page.evaluate("""() => !document.body.classList.contains(
                  'dcim-dragging') && !document.querySelector('.stock-hl')"""),
              True)

        # v8.x: during a NATIVE drag the browser ignores the CSS cursor —
        # the icon comes from dataTransfer.dropEffect and only sticks when
        # dragover is canceled. DRAG_CURSOR_JS (injected by main.py) must
        # cancel every dragover page-wide and force dropEffect='move'
        # while a drag is active, so the cursor icon changes for the whole
        # gesture. Synthetic DragEvents WITH a real DataTransfer let us
        # assert defaultPrevented + dropEffect after dispatch.
        cur = page.evaluate("""() => {
            const dev = document.querySelector('.stock-card-loose .dcim-drag-dev')
                     || document.querySelector('.dcim-drag-dev');
            if (!dev) return null;
            const dt = new DataTransfer();
            // Chromium RESETS dropEffect/effectAllowed on synthetic events
            // (no real drag session), so a readback always shows 'none' —
            // spy the setters instead to prove the handlers assign 'move'
            // (on a real drag that assignment is what changes the cursor).
            const seen = {allowed: null, effect: null};
            Object.defineProperty(dt, 'effectAllowed', {configurable: true,
                set(v) { seen.allowed = v; }, get() { return 'none'; }});
            Object.defineProperty(dt, 'dropEffect', {configurable: true,
                set(v) { seen.effect = v; }, get() { return 'none'; }});
            dev.dispatchEvent(new DragEvent('dragstart',
                {bubbles: true, cancelable: true, dataTransfer: dt}));
            const over = new DragEvent('dragover',
                {bubbles: true, cancelable: true, dataTransfer: dt});
            document.body.dispatchEvent(over);
            const drop = new DragEvent('drop',
                {bubbles: true, cancelable: true, dataTransfer: dt});
            document.body.dispatchEvent(drop);
            const r = {on: window.__dcimDragOn === true,
                       overPrevented: over.defaultPrevented,
                       dropPrevented: drop.defaultPrevented,
                       effect: seen.effect, allowed: seen.allowed};
            document.dispatchEvent(new DragEvent('dragend',
                {bubbles: true, cancelable: true, dataTransfer: dt}));
            r.after = window.__dcimDragOn === false;
            return r;
        }""")
        check("dragstart -> __dcimDragOn set (global drag-cursor handler)",
              cur["on"], True)
        check("dragover canceled page-wide (defaultPrevented on body)",
              cur["overPrevented"], True)
        check("dropEffect assigned 'move' during dragover -> drag cursor icon",
              cur["effect"], "move")
        check("effectAllowed assigned 'move' at dragstart (Firefox setData)",
              cur["allowed"], "move")
        check("drop outside any target canceled (no default action)",
              cur["dropPrevented"], True)
        check("dragend -> __dcimDragOn cleared", cur["after"], True)

        # v7.65: devices move between stocks with the "+" button or DnD.
        # state here: zz-view-stock (selected) holds zz-loose; stock2 holds
        # zz-ins2; zz-ins is loose.
        # a) "+" on an other-stock device row -> into the SELECTED stock
        page.evaluate("""() => {
            const wrap = [...document.querySelectorAll(
                '.plan-space .stock-other-wrap')]
                .find(w => w.textContent.includes('zz-view-stock2'));
            const tr = wrap && [...wrap.querySelectorAll('tbody tr')]
                .find(r => r.textContent.includes('zz-ins2'));
            const btn = tr && [...tr.querySelectorAll('.q-btn')]
                .find(b => b.querySelector('.q-icon')
                    && b.querySelector('.q-icon').textContent === 'add');
            if (btn) btn.dispatchEvent(
                new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(2.0)
        d = api("GET", f"/dcim/devices/{dev_in2['id']}", tok=tok)
        check("'+' on an other-stock device row -> moved into the "
              "selected stock",
              d["stock_id"], stock["id"])

        # b) DnD: loose device (zz-ins) -> the other-stock TABLE (stock2)
        _dnd(page, '.stock-card-loose .dcim-drag-dev', 'zz-ins',
             '.stock-other-wrap table.q-table', 'zz-view-stock2')
        d = api("GET", f"/dcim/devices/{dev_in['id']}", tok=tok)
        check("DnD loose -> other stock section: device landed in stock2",
              d["stock_id"], stock2["id"])

        # v8.x: a CHAINED drag starting from the DESTINATION table must work
        # too — the whole name cell (padding included) is a drag source, not
        # only the inner .row div; otherwise grabbing the cell edge finds no
        # draggable ancestor and the browser falls back to TEXT SELECTION
        chain = page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.stock-other-wrap tbody tr')]
                .find(r => r.textContent.includes('zz-ins')
                           && r.querySelector('.dcim-drag-dev'));
            if (!tr) return null;
            const tds = [...tr.querySelectorAll('td')];
            const dt = new DataTransfer();
            tds[0].dispatchEvent(new DragEvent('dragstart',
                {bubbles: true, cancelable: true, dataTransfer: dt}));
            const r = {td0drag: tds[0].getAttribute('draggable'),
                       td1drag: tds[1] ? tds[1].getAttribute('draggable') : null,
                       userSelect: getComputedStyle(tr).userSelect,
                       stockDrag: window.__stockDrag === true};
            document.dispatchEvent(new DragEvent('dragend',
                {bubbles: true, cancelable: true, dataTransfer: dt}));
            return r;
        }""")
        check("chained drag: moved row NAME cell is draggable (whole cell)",
              chain["td0drag"], "true")
        check("chained drag: moved row MODEL cell is draggable",
              chain["td1drag"], "true")
        check("chained drag: device row text is NOT selectable (no text "
              "selection fallback)", chain["userSelect"], "none")
        check("chained drag: dragstart on the NAME cell recognized "
              "(__stockDrag)", chain["stockDrag"], True)

        # c) DnD: other-stock section -> the selected (green) card
        _dnd(page, '.stock-other-wrap .dcim-drag-dev', 'zz-ins',
             '.stock-card-in')
        d = api("GET", f"/dcim/devices/{dev_in['id']}", tok=tok)
        check("DnD other stock -> green card: device landed in the "
              "selected stock",
              d["stock_id"], stock["id"])

        # d) DnD: green card -> loose card (stock_id back to NULL)
        _dnd(page, '.stock-card-in .dcim-drag-dev', 'zz-loose',
             '.stock-card-loose')
        d = api("GET", f"/dcim/devices/{dev_loose['id']}", tok=tok)
        check("DnD green card -> loose card: device is loose again",
              d["stock_id"] is None, True)

        # e) no-op drop (dropped back on its ORIGIN card): no PATCH, no
        #    success toast — nothing moved
        _dnd(page, '.stock-card-loose .dcim-drag-dev', 'zz-loose',
             '.stock-card-loose')
        d = api("GET", f"/dcim/devices/{dev_loose['id']}", tok=tok)
        check("no-op drop (same origin): stock_id unchanged (still loose)",
              d["stock_id"] is None, True)
        check("no-op drop -> NO success toast",
              page.evaluate("""() => ![...document.querySelectorAll('.toast')]
                  .some(t => t.textContent.includes('déplacé'))"""), True)

        # re-click the selected stock row -> STAYS on the stock view
        # (same rule as a rack: clicking a selected row never toggles
        # back to the room)
        click_tree_row(page, "zz-view-stock", wait=15.0)
        time.sleep(2.0)
        check("re-click stock row -> STAYS in STOCK view",
              page.evaluate("""() => !!document.querySelector(
                  '.plan-space .stock-card-loose')
                  && !document.querySelector('.plan-space .room-plan-host')"""),
              True)
        check("stock row still flagged selected after re-click",
              page.evaluate(
                  "() => document.querySelectorAll("
                  "'tr:has(td .stock-sel-flag)').length"), 1)

        # v7.65: the OTHER-stocks card lists the site's other stocks, and a
        # click on a row selects that stock (stock view switches to it)
        check("others card lists the site's other stock (zz-view-stock2)",
              page.evaluate("""() => {
                  const c = document.querySelector(
                      '.plan-space .stock-card-others');
                  return c ? c.innerText.includes('zz-view-stock2') : false;
              }"""), True)
        # v8.x: the stock HEADER row in the others card reads like a category
        # line — plain arrow on BOTH columns (name + count), no pointing hand
        oc = page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.plan-space .stock-card-others tbody tr')]
                .find(x => x.textContent.includes('zz-view-stock2')
                           && !x.querySelector('.dcim-drag-dev'));
            if (!tr) return null;
            const td1 = tr.querySelectorAll('td')[1];
            return {tr: getComputedStyle(tr).cursor,
                    td1: td1 ? getComputedStyle(td1).cursor : null,
                    row: tr.querySelector('.row')
                        ? getComputedStyle(tr.querySelector('.row')).cursor
                        : null};
        }""")
        check("others-card stock header row: <tr> cursor is default (no hand)",
              oc["tr"], "default")
        check("others-card stock header row: COUNT column cursor is default",
              oc["td1"], "default")
        check("others-card stock header row: NAME cell cursor is default",
              oc["row"], "default")
        page.evaluate("""() => {
            const tr = [...document.querySelectorAll(
                '.plan-space .stock-card-others tbody tr')]
                .find(x => x.textContent.includes('zz-view-stock2'));
            if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }""")
        time.sleep(2.5)
        check("click on an other-stock row -> stock view switches to it",
              page.evaluate("""() => {
                  const el = document.querySelector(
                      '.plan-space .stock-card-in .card-title');
                  return el ? el.textContent.includes('zz-view-stock2') : false;
              }"""), True)

        # map (Carte): badge LIVE update on a DEDICATED stock-less room
        # (global counts are fragile: seed/other rooms may carry stocks)
        room2 = api("POST", "/dcim/rooms", tok=tok, payload={
            "site_id": room["site_id"], "name": "zz-badgeroom", "kind": "room",
            "latitude": 46.9, "longitude": 2.9,
            "width_m": 6.0, "length_m": 6.0, "height_m": 3.0})
        try:
            click_tree_row(page, "zz-badgeroom", wait=15.0)
            time.sleep(2.0)
            page.evaluate("""() => {
                const tg = [...document.querySelectorAll(
                    '.plan-space .q-btn-toggle')]
                    .find(t => t.innerText.includes('Carte'));
                const b = tg && [...tg.querySelectorAll('.q-btn')]
                    .find(x => x.innerText.includes('Carte'));
                if (b) b.dispatchEvent(new MouseEvent('click',
                                                       {bubbles: true}));
            }""")
            time.sleep(3.0)

            def pin_badge() -> bool | None:
                # the selected room is flown to: its pin is the marker
                # nearest the map center
                return page.evaluate("""() => {
                    const map = document.querySelector('.leaflet-container');
                    const mr = map.getBoundingClientRect();
                    const cx = mr.left + mr.width / 2;
                    const cy = mr.top + mr.height / 2;
                    let best = null, bd = 1e9;
                    for (const m of document.querySelectorAll(
                            '.leaflet-marker-icon')) {
                        const r = m.getBoundingClientRect();
                        const d = Math.hypot(r.left + r.width / 2 - cx,
                                             r.top + r.height / 2 - cy);
                        if (d < bd) { bd = d; best = m; }
                    }
                    return best ? best.innerHTML.includes('inventory_2')
                                : null;
                }""")

            check("no badge on a stock-less room", pin_badge(), False)
            st2 = api("POST", "/dcim/stocks", tok=tok,
                      payload={"room_id": room2["id"], "name": "zz-live"})
            time.sleep(4.0)  # SSE -> _redraw_map_layers on the live map
            check("badge appears live on stock creation",
                  pin_badge(), True)
            api("DELETE", f"/dcim/stocks/{st2['id']}", tok=tok)
            time.sleep(4.0)
            check("badge disappears live on stock deletion",
                  pin_badge(), False)
        finally:
            api("DELETE", f"/dcim/rooms/{room2['id']}", tok=tok)

        check("no JS page errors", errors == [])
    finally:
        cleanup_delete(f"/dcim/devices/{dev_in['id']}", tok)
        cleanup_delete(f"/dcim/devices/{dev_in2['id']}", tok)
        cleanup_delete(f"/dcim/devices/{dev_loose['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock['id']}", tok)
        cleanup_delete(f"/dcim/stocks/{stock2['id']}", tok)


if __name__ == "__main__":
    run(test)
