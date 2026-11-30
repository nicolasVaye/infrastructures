"""E2E regression: kanban job cards must never overflow their column or
overlap each other (/jobs).

Bug: `.truncate` was used on card labels but never defined in global-css.css
(Quasar only ships `.ellipsis`), and the cards had no min-w-0/overflow-hidden —
a long unbreakable token (error dict, URL) made a card wider than its column
and it visually overlapped the neighbouring column.

Checks (at the reporter's 1316px viewport):
  1. every job card's rect stays inside its kanban column rect;
  2. no two job cards intersect;
  3. same invariants after injecting a synthetic card with a 400-char
     unbreakable error token (deterministic stress, works on a fresh DB too).
"""

from _e2e import api, check, login_token, nav, run

_INVARIANTS = """() => {
  const cols = [...document.querySelectorAll('div')]
    .filter(d => d.style.minWidth === '260px');
  const cards = [...document.querySelectorAll('.card')]
    .filter(c => /^#\\d+$/.test((c.querySelector('.font-semi') || {}).textContent || ''));
  const outside = [];
  for (const card of cards) {
    let colEl = card.parentElement;
    while (colEl && colEl.style.minWidth !== '260px') colEl = colEl.parentElement;
    if (!colEl) { outside.push('card sans colonne'); continue; }
    const r = card.getBoundingClientRect(), cr = colEl.getBoundingClientRect();
    if (r.right > cr.right + 1 || r.left < cr.left - 1)
      outside.push(`card right=${r.right.toFixed(0)} > col right=${cr.right.toFixed(0)}`);
  }
  const overlaps = [];
  for (let i = 0; i < cards.length; i++)
    for (let j = i + 1; j < cards.length; j++) {
      const a = cards[i].getBoundingClientRect(), b = cards[j].getBoundingClientRect();
      if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1)
        overlaps.push([i, j]);
    }
  return {cols: cols.length, cards: cards.length, outside, overlaps};
}"""


def test(page, errors) -> None:
    nav(page, '/jobs')
    page.set_viewport_size({'width': 1316, 'height': 768})
    page.wait_for_timeout(2500)
    # make sure the board has at least one card even on a fresh database
    tok = login_token()
    api('POST', '/jobs', payload={'job_type': 'demo.sleep', 'params': {'seconds': 1}},
        tok=tok)
    page.reload()
    page.wait_for_timeout(3000)

    res = page.evaluate(_INVARIANTS)
    print(f"  (colonnes={res['cols']} cards={res['cards']})")
    check('au moins une colonne kanban', res['cols'] >= 1)
    check('au moins une card job', res['cards'] >= 1)
    check('cards dans leur colonne', res['outside'], [])
    check('aucun chevauchement de cards', res['overlaps'], [])

    # stress: inject a card with a 400-char unbreakable error token
    page.evaluate("""() => {
      const card = [...document.querySelectorAll('.card')]
        .find(c => /^#\\d+$/.test((c.querySelector('.font-semi') || {}).textContent || ''));
      if (!card) return;
      const clone = card.cloneNode(true);
      const err = clone.querySelector('.text-negative') || clone;
      err.textContent = 'X'.repeat(400);
      err.classList.add('truncate');
      card.parentElement.appendChild(clone);
    }""")
    page.wait_for_timeout(500)
    res2 = page.evaluate(_INVARIANTS)
    check('cards dans leur colonne (stress token 400 chars)', res2['outside'], [])
    check('aucun chevauchement de cards (stress)', res2['overlaps'], [])
    page.evaluate("""() => {
      const cards = [...document.querySelectorAll('.card')]
        .filter(c => /^#\\d+$/.test((c.querySelector('.font-semi') || {}).textContent || ''));
      const last = cards[cards.length - 1];
      if (last && last.textContent.includes('XXXX')) last.remove();
    }""")


if __name__ == '__main__':
    run(test)
