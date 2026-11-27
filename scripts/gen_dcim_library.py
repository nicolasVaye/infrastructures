#!/usr/bin/env python3
"""Generate the DCIM image library (front/rear SVGs + library.json).

The library gives every rack/device model a ready-made façade and rear
picture, matched automatically by brand/model name in the frontend
(/dcim elevation map) — no upload needed. An explicit upload always wins.

Regenerate after editing MODELS below:
    python3 scripts/gen_dcim_library.py

Output: frontend/app/assets/dcim/<id>_<front|rear>.svg + library.json
(served by NiceGUI at /assets/dcim/... — app.add_static_files in main.py).
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "frontend/app/assets/dcim"
OUT.mkdir(parents=True, exist_ok=True)

BRAND_COLORS = {
    "dell": "#007DB8", "hpe": "#0096D6", "lenovo": "#E2231A",
    "cisco": "#049FD9", "arista": "#C4CED4", "netapp": "#0067A5",
    "rittal": "#E2001A", "apc": "#1DB954", "supermicro": "#213A8B",
    "generic": "#5A6B7B", "patchpanel": "#4A5560", "storage": "#0067A5",
}


def _svg(body: str, w: int, h: int) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
            f'preserveAspectRatio="xMidYMid meet">'
            f'<defs>'
            f'<pattern id="mesh" width="6" height="6" patternUnits="userSpaceOnUse">'
            f'<circle cx="1.5" cy="1.5" r="0.8" fill="#3a424b"/></pattern>'
            f'<pattern id="grille" width="5" height="5" patternUnits="userSpaceOnUse">'
            f'<circle cx="2.5" cy="2.5" r="1.6" fill="#14181c"/></pattern>'
            f'<linearGradient id="metal" x1="0" y1="0" x2="1" y2="0">'
            f'<stop offset="0" stop-color="#2a3138"/><stop offset="0.5" stop-color="#3d4750"/>'
            f'<stop offset="1" stop-color="#262c33"/></linearGradient>'
            f'</defs>{body}</svg>')


def _rack_front(brand: str, label: str, us: int) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    body = (
        '<rect width="200" height="640" rx="8" fill="url(#metal)"/>'
        '<rect x="6" y="6" width="188" height="628" rx="5" fill="#171b20"/>'
        f'<rect x="14" y="14" width="172" height="600" rx="3" fill="#22272d"/>'
        f'<rect x="14" y="14" width="172" height="600" fill="url(#mesh)"/>'
        # side rails
        '<rect x="10" y="14" width="6" height="600" fill="#31383f"/>'
        '<rect x="184" y="14" width="6" height="600" fill="#31383f"/>'
        # brand plate
        f'<rect x="30" y="26" width="140" height="34" rx="4" fill="{color}" '
        f'opacity="0.92"/>'
        f'<text x="100" y="49" text-anchor="middle" font-family="Arial,Helvetica,'
        f'sans-serif" font-size="16" font-weight="bold" fill="#fff">'
        f'{brand.upper()} {label}</text>'
        # U ruler ticks every U (640/U)
        + "".join(
            f'<line x1="14" x2="22" y1="{58 + i * (560 / us):.1f}" '
            f'y2="{58 + i * (560 / us):.1f}" stroke="#4c5661" stroke-width="1"/>'
            for i in range(us + 1))
        + # door handle
        '<rect x="170" y="300" width="8" height="70" rx="4" fill="#525b65"/>'
        '<rect x="16" y="608" width="168" height="6" rx="3" fill="#3c444d"/>'
        '<text x="100" y="633" text-anchor="middle" font-family="monospace" '
        f'font-size="11" fill="#7d8791">{us}U</text>')
    return _svg(body, 200, 640)


def _rack_rear(brand: str, label: str, us: int) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    body = (
        '<rect width="200" height="640" rx="8" fill="url(#metal)"/>'
        '<rect x="6" y="6" width="188" height="628" rx="5" fill="#171b20"/>'
        # open frame: two vertical rail pairs
        '<rect x="26" y="14" width="10" height="600" fill="#454e57"/>'
        '<rect x="164" y="14" width="10" height="600" fill="#454e57"/>'
        + "".join(
            f'<rect x="36" y="{20 + i * (600 / us):.1f}" width="128" height="3" '
            f'fill="#333a41"/>' for i in range(us))
        + # PDUs both sides
        '<rect x="8" y="80" width="14" height="420" rx="3" fill="#11151a"/>'
        + "".join(f'<circle cx="15" cy="{100 + i * 28}" r="3" fill="{color}" '
                  f'opacity="{0.35 + (i % 3) * 0.2}"/>' for i in range(14))
        + '<rect x="178" y="80" width="14" height="420" rx="3" fill="#11151a"/>'
        + "".join(f'<circle cx="185" cy="{100 + i * 28}" r="3" fill="{color}" '
                  f'opacity="{0.35 + (i % 3) * 0.2}"/>' for i in range(14))
        + # cable bundles at the bottom
        '<path d="M20 610 C60 590 90 630 130 605 C150 593 175 615 185 600" '
        'stroke="#0d7d3f" stroke-width="6" fill="none" stroke-linecap="round"/>'
        '<path d="M22 618 C62 600 92 638 132 613 C152 601 176 623 186 608" '
        'stroke="#b8322f" stroke-width="5" fill="none" stroke-linecap="round"/>'
        '<path d="M24 626 C64 610 94 646 134 621 C154 609 178 631 188 616" '
        'stroke="#3b6fb5" stroke-width="4" fill="none" stroke-linecap="round"/>'
        f'<text x="100" y="60" text-anchor="middle" font-family="Arial" '
        f'font-size="12" fill="#8d97a1">{brand.upper()} {label} — REAR</text>')
    return _svg(body, 200, 640)


def _server_front(brand: str, label: str, bays: int, rows: int = 2) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        f'<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        f'<rect x="2" y="2" width="6" height="76" fill="{color}"/>'
        # disk bays grid
        + "".join(
            f'<rect x="{16 + (i % (bays // rows)) * (200 / (bays // rows)):.1f}" '
            f'y="{18 + (i // (bays // rows)) * 24}" width="{200 / (bays // rows) - 5:.1f}" '
            f'height="20" rx="2" fill="#31383f"/>'
            f'<circle cx="{16 + (i % (bays // rows)) * (200 / (bays // rows)) + 6:.1f}" '
            f'cy="{28 + (i // (bays // rows)) * 24}" r="1.6" fill="#7ec8a0"/>'
            for i in range(bays))
        + # brand + LEDs
        f'<text x="226" y="16" text-anchor="end" font-family="Arial" font-size="9" '
        f'font-weight="bold" fill="{color}">{label}</text>'
        '<circle cx="222" cy="66" r="2.5" fill="#39d98a"/>'
        '<circle cx="230" cy="66" r="2.5" fill="#e8c547"/>')
    return _svg(body, 240, 80)


def _server_rear(brand: str, label: str) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        # PSU grilles both ends
        '<rect x="8" y="10" width="42" height="60" rx="3" fill="#171b20"/>'
        '<rect x="8" y="10" width="42" height="60" fill="url(#grille)"/>'
        '<rect x="190" y="10" width="42" height="60" rx="3" fill="#171b20"/>'
        '<rect x="190" y="10" width="42" height="60" fill="url(#grille)"/>'
        # I/O ports
        '<rect x="60" y="14" width="14" height="10" fill="#0c0f12"/>'
        '<rect x="60" y="30" width="14" height="10" fill="#0c0f12"/>'
        '<rect x="80" y="14" width="10" height="10" fill="#0c0f12"/>'
        '<rect x="80" y="30" width="10" height="10" fill="#0c0f12"/>'
        '<rect x="96" y="14" width="18" height="26" fill="#0c0f12"/>'
        '<rect x="120" y="14" width="26" height="10" fill="#0c0f12"/>'
        '<rect x="120" y="30" width="26" height="10" fill="#0c0f12"/>'
        '<rect x="152" y="14" width="20" height="26" fill="#0c0f12"/>'
        f'<rect x="120" y="52" width="26" height="14" rx="2" fill="{color}" '
        f'opacity="0.85"/>'
        f'<text x="120" y="76" text-anchor="middle" font-family="Arial" '
        f'font-size="8" fill="#8d97a1">{label} — REAR</text>')
    return _svg(body, 240, 80)


def _switch_front(brand: str, label: str, ports: int) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    cols = ports // 2
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        '<rect x="2" y="2" width="6" height="76" fill="#20262c"/>'
        + "".join(
            f'<rect x="{10 + (i % cols) * (220 / cols):.1f}" '
            f'y="{18 + (i // cols) * 22}" width="{220 / cols - 4:.1f}" '
            f'height="18" rx="1" fill="#101417" stroke="#3a424b" stroke-width="0.5"/>'
            for i in range(ports))
        + f'<text x="228" y="12" text-anchor="end" font-family="Arial" '
        f'font-size="8" font-weight="bold" fill="{color}">{label}</text>'
        '<circle cx="6" cy="66" r="2" fill="#39d98a"/>')
    return _svg(body, 240, 80)


def _switch_rear(brand: str, label: str) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        # fan + PSU modules
        '<rect x="10" y="10" width="52" height="60" rx="3" fill="#171b20"/>'
        '<rect x="10" y="10" width="52" height="60" fill="url(#grille)"/>'
        '<rect x="178" y="10" width="52" height="60" rx="3" fill="#171b20"/>'
        '<rect x="178" y="10" width="52" height="60" fill="url(#grille)"/>'
        # uplink cage
        f'<rect x="72" y="22" width="96" height="36" rx="2" fill="#101417" '
        f'stroke="{color}" stroke-width="1.2"/>'
        '<rect x="80" y="30" width="18" height="20" fill="#26313a"/>'
        '<rect x="102" y="30" width="18" height="20" fill="#26313a"/>'
        '<rect x="124" y="30" width="18" height="20" fill="#26313a"/>'
        '<rect x="146" y="30" width="16" height="20" fill="#26313a"/>'
        f'<text x="120" y="76" text-anchor="middle" font-family="Arial" '
        f'font-size="8" fill="#8d97a1">{label} — REAR</text>')
    return _svg(body, 240, 80)


def _storage_front(brand: str, label: str, disks: int = 24) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    cols = disks // 4
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        '<rect x="2" y="2" width="6" height="76" fill="#20262c"/>'
        + "".join(
            f'<rect x="{12 + (i % cols) * (216 / cols):.1f}" '
            f'y="{12 + (i // cols) * 16}" width="{216 / cols - 3:.1f}" '
            f'height="13" rx="1.5" fill="#333b43"/>'
            f'<circle cx="{12 + (i % cols) * (216 / cols) + 4:.1f}" '
            f'cy="{18 + (i // cols) * 16}" r="1.3" fill="#7ec8a0"/>'
            for i in range(disks))
        + f'<text x="228" y="76" text-anchor="end" font-family="Arial" '
        f'font-size="8" font-weight="bold" fill="{color}">{label}</text>')
    return _svg(body, 240, 80)


def _storage_rear(brand: str, label: str) -> str:
    color = BRAND_COLORS.get(brand, BRAND_COLORS["generic"])
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        # controller + PSU modules
        f'<rect x="8" y="10" width="70" height="60" rx="3" fill="#171b20" '
        f'stroke="{color}" stroke-width="1"/>'
        '<rect x="12" y="16" width="62" height="20" fill="url(#grille)"/>'
        '<rect x="12" y="42" width="62" height="22" fill="#10151a"/>'
        '<rect x="18" y="48" width="12" height="8" fill="#26313a"/>'
        '<rect x="36" y="48" width="12" height="8" fill="#26313a"/>'
        '<rect x="54" y="48" width="12" height="8" fill="#26313a"/>'
        '<rect x="86" y="10" width="34" height="60" rx="3" fill="#171b20"/>'
        '<rect x="86" y="10" width="34" height="60" fill="url(#grille)"/>'
        '<rect x="126" y="10" width="34" height="60" rx="3" fill="#171b20"/>'
        '<rect x="126" y="10" width="34" height="60" fill="url(#grille)"/>'
        # IOM cages
        '<rect x="168" y="22" width="62" height="36" rx="2" fill="#101417" '
        'stroke="#3a424b" stroke-width="1"/>'
        '<rect x="174" y="30" width="24" height="20" fill="#26313a"/>'
        '<rect x="202" y="30" width="22" height="20" fill="#26313a"/>'
        f'<text x="120" y="76" text-anchor="middle" font-family="Arial" '
        f'font-size="8" fill="#8d97a1">{label} — REAR</text>')
    return _svg(body, 240, 80)


def _patchpanel_front() -> str:
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        + "".join(
            f'<rect x="{10 + (i % 24) * 9.2:.1f}" y="{16 + (i // 24) * 30}" '
            f'width="7.5" height="26" rx="1" fill="#0d1013" '
            f'stroke="#4a545e" stroke-width="0.5"/>'
            for i in range(48))
        + '<text x="228" y="12" text-anchor="end" font-family="Arial" '
        'font-size="7" fill="#8d97a1">PATCH 48P</text>')
    return _svg(body, 240, 80)


def _patchpanel_rear() -> str:
    body = (
        '<rect width="240" height="80" rx="4" fill="url(#metal)"/>'
        '<rect x="2" y="2" width="236" height="76" rx="3" fill="#20262c"/>'
        + "".join(
            f'<rect x="{10 + (i % 24) * 9.2:.1f}" y="{20 + (i // 24) * 26}" '
            f'width="7.5" height="22" rx="1" fill="#10151a" '
            f'stroke="#3a424b" stroke-width="0.5"/>'
            for i in range(48))
        + '<path d="M8 78 C60 60 120 84 232 66" stroke="#0d7d3f" '
        'stroke-width="4" fill="none" stroke-linecap="round"/>')
    return _svg(body, 240, 80)


# kind: rack|device — match = lowercase substrings tested against
# "brand model_name" of the DCIM model entry.
MODELS: list[dict] = [
    {"id": "rittal-xr-42u", "kind": "rack", "brand": "rittal", "model": "XR 42U",
     "match": ["rittal xr", "rittal"],
     "gen": lambda: (_rack_front("rittal", "XR", 42), _rack_rear("rittal", "XR", 42))},
    {"id": "apc-ar-series-42u", "kind": "rack", "brand": "apc", "model": "NetShelter AR 42U",
     "match": ["apc", "netshelter ar"],
     "gen": lambda: (_rack_front("apc", "AR", 42), _rack_rear("apc", "AR", 42))},
    {"id": "hpe-g2-42u", "kind": "rack", "brand": "hpe", "model": "G2 42U",
     "match": ["hpe g2", "hpe rack"],
     "gen": lambda: (_rack_front("hpe", "G2", 42), _rack_rear("hpe", "G2", 42))},
    {"id": "dell-netshelter-42u", "kind": "rack", "brand": "dell", "model": "NetShelter 42U",
     "match": ["dell netshelter", "dell rack"],
     "gen": lambda: (_rack_front("dell", "NETSH", 42), _rack_rear("dell", "NETSH", 42))},
    {"id": "generic-42u", "kind": "rack", "brand": "", "model": "Generic 42U",
     "match": ["42u", "rack"],
     "gen": lambda: (_rack_front("generic", "", 42), _rack_rear("generic", "", 42))},
    {"id": "generic-48u", "kind": "rack", "brand": "", "model": "Generic 48U",
     "match": ["48u"],
     "gen": lambda: (_rack_front("generic", "", 48), _rack_rear("generic", "", 48))},

    {"id": "dell-poweredge-r760", "kind": "device", "brand": "dell", "model": "PowerEdge R760",
     "match": ["poweredge r760", "poweredge r750", "poweredge r740"],
     "gen": lambda: (_server_front("dell", "R760", 10), _server_rear("dell", "R760"))},
    {"id": "dell-poweredge-r650", "kind": "device", "brand": "dell", "model": "PowerEdge R650",
     "match": ["poweredge r650", "poweredge r640", "poweredge r630"],
     "gen": lambda: (_server_front("dell", "R650", 8), _server_rear("dell", "R650"))},
    {"id": "hpe-proliant-dl380", "kind": "device", "brand": "hpe", "model": "ProLiant DL380",
     "match": ["dl380", "dl360"],
     "gen": lambda: (_server_front("hpe", "DL380", 10), _server_rear("hpe", "DL380"))},
    {"id": "lenovo-thinksystem-sr650", "kind": "device", "brand": "lenovo",
     "model": "ThinkSystem SR650",
     "match": ["thinksystem sr", "thinksystem"],
     "gen": lambda: (_server_front("lenovo", "SR650", 10), _server_rear("lenovo", "SR650"))},
    {"id": "supermicro-generic", "kind": "device", "brand": "supermicro", "model": "Supermicro 1U/2U",
     "match": ["supermicro"],
     "gen": lambda: (_server_front("supermicro", "SM", 8), _server_rear("supermicro", "SM"))},
    {"id": "cisco-catalyst-9300", "kind": "device", "brand": "cisco", "model": "Catalyst 9300",
     "match": ["catalyst 9", "catalyst"],
     "gen": lambda: (_switch_front("cisco", "C9300", 48), _switch_rear("cisco", "C9300"))},
    {"id": "cisco-nexus-93180", "kind": "device", "brand": "cisco", "model": "Nexus 93180YC",
     "match": ["nexus 9", "nexus"],
     "gen": lambda: (_switch_front("cisco", "N9K", 48), _switch_rear("cisco", "N9K"))},
    {"id": "arista-7050x", "kind": "device", "brand": "arista", "model": "7050X",
     "match": ["arista"],
     "gen": lambda: (_switch_front("arista", "7050X", 48), _switch_rear("arista", "7050X"))},
    {"id": "netapp-fas", "kind": "device", "brand": "netapp", "model": "FAS / AFF",
     "match": ["netapp", "fas", "aff"],
     "gen": lambda: (_storage_front("netapp", "FAS"), _storage_rear("netapp", "FAS"))},
    {"id": "dell-powerstore", "kind": "device", "brand": "dell", "model": "PowerStore",
     "match": ["powerstore"],
     "gen": lambda: (_storage_front("dell", "PWRSTR"), _storage_rear("dell", "PWRSTR"))},
    {"id": "generic-server", "kind": "device", "brand": "", "model": "Generic server",
     "match": ["server"],
     "gen": lambda: (_server_front("generic", "SRV", 8), _server_rear("generic", "SRV"))},
    {"id": "generic-switch", "kind": "device", "brand": "", "model": "Generic switch",
     "match": ["switch"],
     "gen": lambda: (_switch_front("generic", "SW", 48), _switch_rear("generic", "SW"))},
    {"id": "generic-storage", "kind": "device", "brand": "", "model": "Generic storage",
     "match": ["storage"],
     "gen": lambda: (_storage_front("storage", "STOR"), _storage_rear("storage", "STOR"))},
    {"id": "generic-patchpanel", "kind": "device", "brand": "", "model": "Patch panel",
     "match": ["patchpanel", "patch panel", "patch"],
     "gen": lambda: (_patchpanel_front(), _patchpanel_rear())},
]


def main() -> None:
    index = []
    for entry in MODELS:
        front, rear = entry["gen"]()
        files = {"front": f"{entry['id']}_front.svg",
                 "rear": f"{entry['id']}_rear.svg"}
        (OUT / files["front"]).write_text(front)
        (OUT / files["rear"]).write_text(rear)
        index.append({
            "id": entry["id"], "kind": entry["kind"],
            "brand": entry["brand"], "model": entry["model"],
            "match": entry["match"], "files": files,
        })
        print("wrote", entry["id"])
    (OUT / "library.json").write_text(json.dumps(index, indent=1))
    print(f"library.json: {len(index)} entries, "
          f"{2 * len(index)} SVGs in {OUT}")


if __name__ == "__main__":
    main()
