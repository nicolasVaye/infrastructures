"""Add-rack via the BUTTON without coords: auto-place, not invisible.

The plan RIGHT-CLICK prefills x/y (the rack lands under the cursor);
the "Ajouter une baie" button flow did not — the rack was created
UNPLACED (invisible on the plan, only a chip). The save now falls back
to a FIRST-FIT position (10 cm scan, top-left to bottom-right, touches
allowed like the backend) when neither coord is typed.
"""

import time

from _e2e import api, check, click_tree_row, login_token, nav


def test(page) -> None:

    tok = login_token()
    room = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                if r["name"] == "Salle A1")
    nav(page, "/dcim/sites")
    click_tree_row(page, "Salle A1")
    time.sleep(1.2)
    page.evaluate("""() => {
        const btn = [...document.querySelectorAll('button')].find(
            b => b.textContent.includes('Ajouter une baie'));
        if (btn) btn.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(1.2)
    # model select then the name only (NO x/y typed).
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        const sels = [...d.querySelectorAll('.q-select')];
        if (sels[1]) sels[1].dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(0.7)
    page.evaluate("""() => {
        const item = document.querySelector('.q-menu .q-item');
        if (item) item.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    }""")
    time.sleep(0.5)
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        const lbl = [...d.querySelectorAll('.field-label')]
            .find(x => x.textContent.trim() === 'Nom');
        const inp = lbl.nextElementSibling.querySelector('input');
        inp.focus();
    }""")
    page.keyboard.type("zz-autoplace")
    time.sleep(0.4)
    page.evaluate("""() => {
        const d = [...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Créer'));
        [...d.querySelectorAll('button')]
            .find(b => b.textContent.trim() === 'Créer').click();
    }""")
    time.sleep(2.5)
    r = next((k for k in api("GET", "/dcim/racks", tok=tok)
              if k["name"] == "zz-autoplace"), None)
    check("rack created", r is not None, True)
    check("auto-placed (x/y set)",
          (r is not None and r["x_m"] is not None
           and r["y_m"] is not None), True)
    check("placement inside the room (8x12)",
          (r is not None and 0 <= r["x_m"] and r["x_m"] + 0.6 <= 8.0
           and 0 <= r["y_m"] and r["y_m"] + 1.2 <= 12.0), True)
    # the block IS drawn on the plan
    seen = page.evaluate("""() => [...document.querySelectorAll(
        '.room-plan-block')].some(b => b.innerText.includes('zz-autoplace'))""")
    check("block visible on the plan", seen, True)
    api("DELETE", f"/dcim/racks/{r['id']}", tok=tok)

if __name__ == "__main__":
    from _e2e import run
    run(test)
