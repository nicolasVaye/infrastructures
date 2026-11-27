"""Parser/mapper for the NetBox community devicetype-library.

The library (https://github.com/netbox-community/devicetype-library) is the
de-facto free reference of hardware models. Layout:

- ``device-types/<Manufacturer>/<File>.yaml`` — one YAML per device type
  (flat per manufacturer directory), with fields ``manufacturer``, ``model``,
  ``slug``, ``u_height``, ``is_full_depth``, ``weight``, ``airflow``,
  ``front_image``/``rear_image`` (booleans), ``power-ports`` (with
  ``maximum_draw`` in watts), ``module-bays`` (PSU slots among others),
  ``interfaces``, ``comments``, optional ``part_number``.
  NOTE: physical dimensions in mm are NOT part of the device-type schema
  (only rack-types carry a width, in inches) — so width_mm/depth_mm stay
  None unless a YAML carries a non-standard ``dimensions`` block.
- ``elevation-images/<Manufacturer>/<slug>.front.png`` / ``.rear.png`` —
  flat per manufacturer, referenced by the front_image/rear_image booleans.

This module turns one YAML into our DeviceModel payload. It is pure
(no I/O) so backend tests can exercise it offline; the actual fetching /
API upsert lives in scripts/import_devicetype_library.py.
"""

from __future__ import annotations

import re

import yaml

DEVICETYPE_LIBRARY_REPO = "netbox-community/devicetype-library"
DEVICETYPE_LIBRARY_RAW = (
    "https://raw.githubusercontent.com/"
    f"{DEVICETYPE_LIBRARY_REPO}/master"
)
DEVICETYPE_LIBRARY_TARBALL = (
    f"https://codeload.github.com/{DEVICETYPE_LIBRARY_REPO}"
    "/tar.gz/refs/heads/master"
)

# Categories allowed on DeviceModel (keep in sync with the pydantic
# pattern in shared.models.dcim and _CATEGORIES in the frontend).
CATEGORIES = ("server", "switch", "storage", "patchpanel", "router", "other")

# Keyword heuristics: the library has no explicit category field (NetBox
# uses device ROLES, not types), so we guess from the model name. Order
# matters — first match wins.
_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("router", ("router", "isr", "asr", "mx", "wan edge")),
    ("switch", ("switch", "catalyst", "nexus", "procurve", "powerconnect",
                "arista", "extreme", "fortiswitch")),
    ("storage", ("storage", "powervault", "powermax", "storewize",
                 "netapp", "san", "nas", "disk array", "flash")),
    ("patchpanel", ("patch", "patchpanel", "fiber panel", "brassage")),
    ("server", ("server", "poweredge", "proliant", "thinksystem",
                "power system", "ucs", "blade", "synergy", "dell emc",
                "thinkagile", "apollo")),
)


def guess_category(model: str, manufacturer: str = "") -> str:
    """Best-effort category from the model/manufacturer name."""
    text = f"{manufacturer} {model}".lower()
    for cat, keywords in _CATEGORY_KEYWORDS:
        if any(re.search(rf"\b{re.escape(kw)}", text) for kw in keywords):
            return cat
    return "other"


def parse_device_type(text: str) -> dict:
    """Parse one devicetype-library YAML into a normalized dict.
    Raises ValueError on a malformed/insufficient definition."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("not a mapping")
    manufacturer = (data.get("manufacturer") or "").strip()
    model = (data.get("model") or "").strip()
    if not manufacturer or not model:
        raise ValueError("missing manufacturer/model")
    slug = (data.get("slug") or "").strip() or None
    u_height = data.get("u_height") or 1
    try:
        u_height = int(u_height)
    except (TypeError, ValueError):
        u_height = 1
    power_ports = data.get("power-ports") or []
    module_bays = data.get("module-bays") or []
    psu_bays = sum(
        1 for b in module_bays
        if isinstance(b, dict) and re.match(r"(?i)^psu", str(b.get("name", "")))
    )
    dims = data.get("dimensions") or {}
    return {
        "manufacturer": manufacturer,
        "model": model,
        "slug": slug,
        "part_number": data.get("part_number"),
        "u_height": u_height,
        "is_full_depth": bool(data.get("is_full_depth", True)),
        "weight": data.get("weight"),
        "weight_unit": data.get("weight_unit"),
        "airflow": data.get("airflow"),
        "front_image": bool(data.get("front_image")),
        "rear_image": bool(data.get("rear_image")),
        "power_port_count": len(power_ports) if power_ports else 0,
        "max_draw_watts": max(
            (p.get("maximum_draw") or 0 for p in power_ports
             if isinstance(p, dict)), default=0) or None,
        "psu_bays": psu_bays,
        "interface_count": len(data.get("interfaces") or []),
        "comments": (data.get("comments") or "").strip() or None,
        "width_mm": dims.get("width") if isinstance(dims, dict) else None,
        "depth_mm": dims.get("depth") if isinstance(dims, dict) else None,
    }


def map_to_device_model(parsed: dict, category: str | None = None) -> dict:
    """Map a parsed library entry to our DeviceModelCreate payload
    (brand/model_name/height_u/... + specs carrying the NetBox source)."""
    cat = category or guess_category(parsed["model"], parsed["manufacturer"])
    if cat not in CATEGORIES:
        cat = "other"
    power_supplies = parsed["power_port_count"] or parsed["psu_bays"] or None
    slug = parsed.get("slug")
    return {
        "category": cat,
        "brand": parsed["manufacturer"],
        "model_name": parsed["model"],
        "height_u": parsed["u_height"],
        "width_mm": parsed.get("width_mm"),
        "depth_mm": parsed.get("depth_mm"),
        "power_supplies": power_supplies,
        "psu_watts": parsed.get("max_draw_watts"),
        "specs": {
            "source": "netbox-devicetype-library",
            "source_repo": DEVICETYPE_LIBRARY_REPO,
            "slug": slug,
            "part_number": parsed.get("part_number"),
            "is_full_depth": parsed.get("is_full_depth"),
            "weight": parsed.get("weight"),
            "weight_unit": parsed.get("weight_unit"),
            "airflow": parsed.get("airflow"),
            "interface_count": parsed.get("interface_count"),
            "comments": parsed.get("comments"),
            "source_url": (
                f"{DEVICETYPE_LIBRARY_RAW}/device-types/"
                f"{parsed['manufacturer']}/" if slug is None else
                f"https://github.com/{DEVICETYPE_LIBRARY_REPO}/blob/master/"
                f"device-types/{parsed['manufacturer']}/"
            ),
        },
    }


def image_paths(parsed: dict) -> dict[str, str]:
    """Raw URLs of the front/rear elevation images declared by the entry
    ({'front': url, 'rear': url}) — only for the faces flagged true."""
    manufacturer = parsed["manufacturer"]
    slug = parsed.get("slug")
    if not slug:
        return {}
    base = f"{DEVICETYPE_LIBRARY_RAW}/elevation-images/{manufacturer}/{slug}"
    out = {}
    if parsed.get("front_image"):
        out["front"] = f"{base}.front.png"
    if parsed.get("rear_image"):
        out["rear"] = f"{base}.rear.png"
    return out
