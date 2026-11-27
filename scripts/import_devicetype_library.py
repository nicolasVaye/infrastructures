#!/usr/bin/env python3
"""Import the NetBox community devicetype-library into the DCIM catalog.

The library (github.com/netbox-community/devicetype-library) is the de-facto
free reference of hardware models. This script downloads it (tarball from
codeload — no git needed) or reads a local checkout (--from-dir), parses
every device-types/<Manufacturer>/*.yaml and upserts the matching
device-model through the REST API (create or update, matched on
brand + model name). Elevation images declared by the YAML
(front_image/rear_image -> elevation-images/<Manufacturer>/<slug>.front.png)
are downloaded and stored as the model's image_front / image_rear
attachments (replacing any existing one of that face).

Usage:
  SEED_BASE=http://127.0.0.1:8000 SEED_PASSWORD=... \
      python3 scripts/import_devicetype_library.py [--manufacturer Dell]
      [--category server] [--limit 50] [--no-images] [--dry-run]
      [--from-dir /path/to/devicetype-library]

Idempotent: re-running updates the specs/height of existing models and
replaces their images. Use --dry-run to only print what would be imported.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent
                      / "shared" / "src"))

from shared.devicetype import (  # noqa: E402
    DEVICETYPE_LIBRARY_TARBALL,
    image_paths,
    map_to_device_model,
    parse_device_type,
)

BASE = os.environ.get("SEED_BASE", "http://127.0.0.1:8000").rstrip("/")
USER = os.environ.get("SEED_USER", "admin")
PASSWORD = os.environ.get("SEED_PASSWORD", "")

TOKEN: str | None = None


def call(method: str, path: str, body: dict | None = None,
         expect: tuple[int, ...] = (200, 201)) -> dict | list | None:
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        if e.code in expect:
            return json.loads(detail or "null")
        print(f"  !! {method} {path} -> {e.code}: {detail}", file=sys.stderr)
        raise SystemExit(1) from None
    return data


def fetch_bytes(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "infra-dcim/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_library(dest: Path) -> Path:
    """Download the library tarball and extract it; returns the repo root."""
    print(f"downloading {DEVICETYPE_LIBRARY_TARBALL} ...")
    blob = fetch_bytes(DEVICETYPE_LIBRARY_TARBALL, timeout=300)
    with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tmp:
        tmp.write(blob)
        tar_path = tmp.name
    with tarfile.open(tar_path) as tar:
        tar.extractall(dest, filter="data")
    os.unlink(tar_path)
    # tarball extracts to <dest>/devicetype-library-master/
    roots = [p for p in dest.iterdir() if p.is_dir()]
    return roots[0]


def iter_yaml(root: Path, manufacturer_filter: str | None):
    """Yield (manufacturer, path) for every device-types/<Mfr>/*.yaml."""
    dt = root / "device-types"
    for mfr_dir in sorted(dt.iterdir()):
        if not mfr_dir.is_dir():
            continue
        if manufacturer_filter and manufacturer_filter.lower() not in mfr_dir.name.lower():
            continue
        for f in sorted(mfr_dir.glob("*.y*ml")):
            yield mfr_dir.name, f


def upsert_model(parsed: dict, category: str | None, dry_run: bool,
                 existing: list | None = None) -> tuple[dict, bool]:
    """Create or update the device model. Returns (model, created)."""
    payload = map_to_device_model(parsed, category)
    if existing is None:
        existing = call("GET", "/dcim/device-models")
    match = next((m for m in existing
                  if m["brand"].lower() == payload["brand"].lower()
                  and m["model_name"].lower() == payload["model_name"].lower()),
                 None)
    if dry_run:
        print(f"  [{'update' if match else 'create'}] "
              f"{payload['brand']} {payload['model_name']} "
              f"({payload['category']}, {payload['height_u']}U, "
              f"psu={payload['power_supplies']}, {payload['psu_watts']}W)")
        return (match or {**payload, "id": None}), bool(match is None)
    if match:
        model = call("PUT", f"/dcim/device-models/{match['id']}", payload)
        print(f"  [update] {payload['brand']} {payload['model_name']} "
              f"-> id={model['id']} ({payload['height_u']}U)")
        return model, False
    model = call("POST", "/dcim/device-models", payload)
    print(f"  [create] {payload['brand']} {payload['model_name']} "
          f"-> id={model['id']} ({payload['category']}, {payload['height_u']}U)")
    return model, True


def sync_images(parsed: dict, model_id: int, repo_root: Path | None,
                with_images: bool, dry_run: bool) -> None:
    """Store the declared front/rear images as image_front/image_rear
    attachments of the model (replacing existing ones of that face)."""
    urls = image_paths(parsed)
    if not with_images or not urls:
        return
    face_kind = {"front": "image_front", "rear": "image_rear"}
    for face, url in urls.items():
        kind = face_kind[face]
        # local checkout: read from elevation-images/<Mfr>/<slug>.<face>.png
        if repo_root is not None:
            local = (repo_root / "elevation-images" / parsed["manufacturer"]
                     / f"{parsed['slug']}.{face}.png")
            if not local.exists():
                continue
            raw = local.read_bytes()
        else:
            try:
                raw = fetch_bytes(url)
            except Exception as exc:
                print(f"    image {url} skipped: {exc}", file=sys.stderr)
                continue
        if len(raw) > 5 * 1024 * 1024:
            print(f"    image {url} skipped: > 5 MB", file=sys.stderr)
            continue
        if dry_run:
            print(f"    [image] {face} ({len(raw)} bytes)")
            continue
        # replace any existing attachment of that face
        atts = call("GET", f"/dcim/attachments?entity_type=device_model"
                           f"&entity_id={model_id}")
        for att in atts:
            if att.get("kind") == kind:
                call("DELETE", f"/dcim/attachments/{att['id']}",
                     expect=(204,))
        call("POST", "/dcim/attachments", {
            "entity_type": "device_model", "entity_id": model_id,
            "kind": kind,
            "filename": f"{parsed['slug']}.{face}.png",
            "mime": "image/png",
            "data": base64.b64encode(raw).decode(),
        })
        print(f"    [image] {face} stored ({len(raw)} bytes)")


def main() -> None:
    global TOKEN
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from-dir", type=Path, default=None,
                    help="local checkout of devicetype-library (offline)")
    ap.add_argument("--manufacturer", default=None,
                    help="only this manufacturer (case-insensitive substring)")
    ap.add_argument("--category", default=None,
                    choices=["server", "switch", "storage", "patchpanel",
                             "router", "other"],
                    help="force this category instead of the guessed one")
    ap.add_argument("--limit", type=int, default=None,
                    help="max number of models to import")
    ap.add_argument("--no-images", action="store_true",
                    help="skip elevation images")
    ap.add_argument("--dry-run", action="store_true",
                    help="parse and print only, no API writes")
    args = ap.parse_args()

    if args.from_dir:
        root = args.from_dir
        if not (root / "device-types").is_dir():
            sys.exit(f"{root} does not look like a devicetype-library checkout")
        _run(args, root)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            _run(args, download_library(Path(tmp)))


def _run(args, root: Path) -> None:
    global TOKEN
    if not args.dry_run:
        if not PASSWORD:
            sys.exit("SEED_PASSWORD required (admin password of the stack); "
                     "or use --dry-run")
        TOKEN = call("POST", "/auth/login",
                     {"username": USER, "password": PASSWORD})["access_token"]
        print(f"logged in as {USER}")

    existing = None if args.dry_run else call("GET", "/dcim/device-models")
    created = updated = skipped = 0
    for mfr, path in iter_yaml(root, args.manufacturer):
        if args.limit is not None and created + updated >= args.limit:
            break
        try:
            parsed = parse_device_type(path.read_text())
        except ValueError as exc:
            skipped += 1
            print(f"  [skip] {mfr}/{path.name}: {exc}", file=sys.stderr)
            continue
        model, was_created = upsert_model(parsed, args.category, args.dry_run,
                                          existing)
        if was_created:
            created += 1
        else:
            updated += 1
        if not args.dry_run and isinstance(model, dict) and model.get("id"):
            sync_images(parsed, model["id"],
                        root if args.from_dir else None,
                        not args.no_images, args.dry_run)
    print(f"done: {created} created, {updated} updated, {skipped} skipped")


if __name__ == "__main__":
    main()
