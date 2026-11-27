"""Offline tests for the devicetype-library parser/mapper (shared.devicetype).

The real library is fetched by scripts/import_devicetype_library.py; here we
only exercise the pure functions against YAML samples shaped like the real
device-types/<Manufacturer>/*.yaml files (Dell PowerEdge R760, Cisco
Catalyst 9300-48P).
"""

from __future__ import annotations

import pytest

from shared.devicetype import (CATEGORIES, guess_category, image_paths,
                               map_to_device_model, parse_device_type)

R760_YAML = """
---
manufacturer: Dell
model: PowerEdge R760
slug: dell-poweredge-r760
u_height: 2
is_full_depth: true
weight: 25.1
weight_unit: kg
airflow: front-to-rear
front_image: true
rear_image: true
comments: |
  [Specsheet](https://example.com/r760.pdf)
module-bays:
  - name: PSU-1
    position: '1'
  - name: PSU-2
    position: '2'
  - name: NUMA 0 - PCIe slot 1
    position: PCIe-1
interfaces:
  - name: Gig-E 1
    type: 1000base-t
"""

C9300_YAML = """
---
manufacturer: Cisco
model: Catalyst 9300-48P
part_number: C9300-48P
slug: cisco-c9300-48p
u_height: 1
front_image: true
rear_image: true
power-ports:
  - name: PSU-1
    type: iec-60320-c14
    maximum_draw: 350
  - name: PSU-2
    type: iec-60320-c14
    maximum_draw: 350
"""


def test_parse_r760() -> None:
    p = parse_device_type(R760_YAML)
    assert p["manufacturer"] == "Dell"
    assert p["model"] == "PowerEdge R760"
    assert p["slug"] == "dell-poweredge-r760"
    assert p["u_height"] == 2
    assert p["front_image"] is True and p["rear_image"] is True
    # PSU module-bays are counted, PCIe bays are not
    assert p["psu_bays"] == 2
    assert p["power_port_count"] == 0
    assert p["interface_count"] == 1
    assert "Specsheet" in p["comments"]


def test_parse_power_ports() -> None:
    p = parse_device_type(C9300_YAML)
    assert p["power_port_count"] == 2
    assert p["max_draw_watts"] == 350
    assert p["part_number"] == "C9300-48P"


def test_parse_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        parse_device_type("- just\n- a\n- list\n")
    with pytest.raises(ValueError):
        parse_device_type("manufacturer: Dell\n")  # no model
    with pytest.raises(ValueError):
        parse_device_type("{not: valid: yaml:")


def test_guess_category() -> None:
    assert guess_category("PowerEdge R760", "Dell") == "server"
    assert guess_category("Catalyst 9300-48P", "Cisco") == "switch"
    assert guess_category("ISR 4451", "Cisco") == "router"
    assert guess_category("PowerVault ME5", "Dell") == "storage"
    assert guess_category("24-port patch panel", "") == "patchpanel"
    assert guess_category("Some Frobnicator 9000", "ACME") == "other"


def test_map_to_device_model() -> None:
    p = parse_device_type(R760_YAML)
    m = map_to_device_model(p)
    assert m["brand"] == "Dell"
    assert m["model_name"] == "PowerEdge R760"
    assert m["category"] == "server"
    assert m["height_u"] == 2
    assert m["power_supplies"] == 2      # from PSU module-bays
    assert m["psu_watts"] is None        # no power-ports -> no watts
    assert m["specs"]["source"] == "netbox-devicetype-library"
    assert m["specs"]["slug"] == "dell-poweredge-r760"
    assert m["specs"]["airflow"] == "front-to-rear"

    p2 = parse_device_type(C9300_YAML)
    m2 = map_to_device_model(p2, category="router")  # forced override
    assert m2["category"] == "router"
    assert m2["power_supplies"] == 2
    assert m2["psu_watts"] == 350
    # every category we emit must be in the allowed set
    for cat in CATEGORIES:
        assert map_to_device_model(p, category=cat)["category"] == cat
    assert map_to_device_model(p, category="bogus")["category"] == "other"


def test_image_paths() -> None:
    p = parse_device_type(R760_YAML)
    urls = image_paths(p)
    assert urls["front"].endswith(
        "/elevation-images/Dell/dell-poweredge-r760.front.png")
    assert urls["rear"].endswith(
        "/elevation-images/Dell/dell-poweredge-r760.rear.png")
    p_noimg = parse_device_type(C9300_YAML.replace(
        "front_image: true\nrear_image: true\n", ""))
    assert image_paths(p_noimg) == {}
