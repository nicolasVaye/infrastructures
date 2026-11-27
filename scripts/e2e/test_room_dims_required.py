"""Room dimensions (width/length/height) are REQUIRED at creation.

Backend: RoomCreate.width_m/length_m/height_m are mandatory (422 without
them). Frontend: the add-room dialog marks the three fields required —
clicking 'Créer' with only the name filled must show the 3 red labels,
keep the dialog open and send NO request; filling them clears the labels
and the room is created.

Run: PW=... uv run --with playwright -- python scripts/e2e/test_room_dims_required.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, "scripts/e2e")
from _e2e import api, check, click_tree_row, login_token, nav, run  # noqa: E402

DIALOG_JS = """() => [...document.querySelectorAll('.q-dialog')]
    .find(x => x.innerText.includes('Ajouter une salle')) || null"""

# args = [dialogTitleSubstring, fieldLabel]
FIELD_JS = """(args) => {
    const [title, label] = args;
    const d = [...document.querySelectorAll('.q-dialog')]
        .find(x => x.innerText.includes(title));
    if (!d) return 'no-dialog:' + title;
    const lbl = [...d.querySelectorAll('.field-label')]
        .find(x => x.textContent.trim() === label);
    if (!lbl) return 'no-label:' + label;
    const inp = lbl.nextElementSibling.querySelector('input');
    if (!inp) return 'no-input:' + label;
    inp.focus();
    return 'ok';
}"""

ERRORS_JS = """() => [...document.querySelectorAll(
        '.q-dialog .field-error')]
    .filter(e => getComputedStyle(e).display !== 'none'
                && e.getBoundingClientRect().height > 0).length"""

STATE_JS = """() => {
    const d = [...document.querySelectorAll('.q-dialog')]
        .find(x => x.innerText.includes('Ajouter une salle')) || null;
    return {
        open: !!d,
        errors: [...document.querySelectorAll('.q-dialog .field-error')]
            .filter(e => getComputedStyle(e).display !== 'none'
                        && e.getBoundingClientRect().height > 0).length,
    };
}"""

CREATE_BTN_JS = """() => {
    const d = [...document.querySelectorAll('.q-dialog')]
        .find(x => x.innerText.includes('Ajouter une salle'));
    if (!d) return false;
    const b = [...d.querySelectorAll('button')]
        .find(x => x.textContent.trim() === 'Créer');
    if (!b) return false;
    b.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    return true;
}"""

ADD_ROOM_BTN_JS = """() => {
    const panel = document.querySelector('.props-panel');
    const b = panel && [...panel.querySelectorAll('button')]
        .find(x => x.textContent.includes('Ajouter une salle'));
    if (b) b.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    return !!b;
}"""

CLICK_NAME_JS = """(name) => {
    const rows = [...document.querySelectorAll('.dcim-sites-tree tbody tr')];
    const tr = rows.find(r => r.textContent.includes(name));
    if (tr) tr.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    return !!tr;
}"""


def test(page, errors) -> None:
    tok = login_token()
    site = api("GET", "/dcim/sites", tok=tok)[0]
    rooms_before = api("GET", "/dcim/rooms", tok=tok)

    nav(page, "/dcim/sites", settle=3.0)
    page.wait_for_selector(".dcim-sites-tree", timeout=15000)
    check("site row clicked", page.evaluate(CLICK_NAME_JS, site["name"]))
    time.sleep(1.5)
    check("add-room button in the props panel",
          page.evaluate(ADD_ROOM_BTN_JS))
    time.sleep(1.2)
    check("add-room dialog open", page.evaluate(DIALOG_JS) is not None)

    # fill ONLY the name -> save must be blocked with 3 red labels
    check("name field focused",
          page.evaluate(FIELD_JS, ["Ajouter une salle", "Nom"]) == "ok")
    page.keyboard.type("zz-dims", delay=40)
    time.sleep(0.5)
    check("create button clicked", page.evaluate(CREATE_BTN_JS))
    time.sleep(2.0)
    state = page.evaluate(STATE_JS)
    rooms_after = api("GET", "/dcim/rooms", tok=tok)
    check("dialog stays open when dimensions are empty", state["open"], True)
    check("exactly the 3 dimension fields show the red label",
          state["errors"], 3)
    check("no room was created (save blocked)",
          len(rooms_after), len(rooms_before))

    # fill the three dimensions -> labels clear -> save goes through
    for label, val in (("Largeur (m)", "8"), ("Longueur (m)", "12"),
                       ("Hauteur (m)", "3.2")):
        check(f"field {label} focused",
              page.evaluate(FIELD_JS, ["Ajouter une salle", label]) == "ok")
        page.keyboard.type(val, delay=40)
        time.sleep(0.4)
    check("red labels clear once dimensions are filled",
          page.evaluate(ERRORS_JS), 0)
    check("create button clicked (2nd)", page.evaluate(CREATE_BTN_JS))
    time.sleep(2.5)
    rooms_final = api("GET", "/dcim/rooms", tok=tok)
    new = [r for r in rooms_final if r["name"] == "zz-dims"]
    check("room created once dimensions are filled",
          len(rooms_final) == len(rooms_before) + 1 and len(new) == 1)
    check("dialog closed after a valid save",
          page.evaluate(DIALOG_JS) is None)
    if new:
        check("created room carries the dimensions",
              (new[0]["width_m"], new[0]["length_m"], new[0]["height_m"])
              == (8.0, 12.0, 3.2))
        api("DELETE", f"/dcim/rooms/{new[0]['id']}", tok=tok)  # cleanup

    # --- edit case (the reported "salle verte" bug): on /dcim/racks, open
    #     the dimensions dialog of an existing room, CLEAR the height,
    #     save -> must be blocked (red label, no PUT, height unchanged) ---
    room0 = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r["name"] == "Salle A1")
    h0 = room0["height_m"]
    nav(page, "/dcim/sites", settle=3.0)
    click_tree_row(page, "Salle A1")
    page.wait_for_timeout(1.5)
    check("racks: 'Modifier les dimensions' button in the props panel",
          page.evaluate("""() => {
              const panel = document.querySelector('.props-panel');
              const b = panel && [...panel.querySelectorAll('button')]
                  .find(x => x.textContent.includes(
                      'Modifier les dimensions'));
              if (b) b.dispatchEvent(
                  new MouseEvent('click', {bubbles: true}));
              return !!b;
          }"""))
    time.sleep(1.2)
    check("racks: dimensions dialog open",
          page.evaluate("""() => !!([...document.querySelectorAll('.q-dialog')]
              .find(x => x.innerText.includes('Dimensions de la salle')))"""))
    check("racks: Hauteur field focused",
          page.evaluate(FIELD_JS,
                        ["Dimensions de la salle", "Hauteur (m)"]) == "ok")
    page.keyboard.press("Control+a")
    page.keyboard.press("Delete")
    time.sleep(0.5)
    check("racks: save (Enregistrer) clicked with empty height",
          page.evaluate("""() => {
              const d = [...document.querySelectorAll('.q-dialog')]
                  .find(x => x.innerText.includes('Dimensions de la salle'));
              if (!d) return false;
              const b = [...d.querySelectorAll('button')]
                  .find(x => x.textContent.trim() === 'Enregistrer');
              if (!b) return false;
              b.dispatchEvent(new MouseEvent('click', {bubbles: true}));
              return true;
          }"""))
    time.sleep(2.0)
    edit_state = page.evaluate("""() => ({
        open: !!([...document.querySelectorAll('.q-dialog')]
            .find(x => x.innerText.includes('Dimensions de la salle'))),
        errors: [...document.querySelectorAll('.q-dialog .field-error')]
            .filter(e => getComputedStyle(e).display !== 'none'
                        && e.getBoundingClientRect().height > 0).length,
    })""")
    room1 = next(r for r in api("GET", "/dcim/rooms", tok=tok)
                 if r["id"] == room0["id"])
    check("edit: dialog stays open with the height emptied",
          edit_state["open"], True)
    check("edit: exactly the height shows the red label",
          edit_state["errors"], 1)
    check("edit: height NOT wiped in the DB (save was blocked)",
          room1["height_m"], h0)
    page.keyboard.press("Escape")
    time.sleep(0.5)

    # API-level guard: POST without dimensions -> 422 (urllib raises)
    import urllib.error
    try:
        api("POST", "/dcim/rooms", tok=tok, payload={
            "site_id": site["id"], "name": "zz-nodims"})
        code = None
    except urllib.error.HTTPError as exc:
        code = exc.code
    check("API: POST /dcim/rooms without dimensions -> 422", code, 422)

    check("no JS page errors", errors == [])


def main() -> None:
    run(test)


if __name__ == "__main__":
    main()
