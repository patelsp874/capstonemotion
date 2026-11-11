from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from .annotation_review import summary
from .workflow_store import digest, inside, public_file

FORMAT_VERSION = 1
MANIFEST = "manifest.json"
WORKBOOK = "reviewed.xlsx"
DICTIONARY = "dictionary.json"
ATTRIBUTE_MAP = "attribute_map.json"
CATALOG = "catalog"
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "review_exports"


def export_root(app):
    return Path(app.config.get("CAPSTONE_REVIEW_EXPORT_DIR") or os.environ.get("CAPSTONE_REVIEW_EXPORT_DIR")
                or DEFAULT_ROOT).expanduser().resolve()


WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *("com%d" % n for n in range(1, 10)), *("lpt%d" % n for n in range(1, 10))}


def folder_name(category_name):
    name = re.sub(r"[^a-z0-9]+", "-", category_name.casefold()).strip("-") or "category"
    return name + "-category" if name in WINDOWS_RESERVED else name


def package_sources(storage, connection, category, approval, workbook):
    sources = {WORKBOOK: storage.path(storage.get(connection, "file", workbook["id"])),
               DICTIONARY: storage.path(storage.get(connection, "file", approval["dictionary_id"]))}
    if category.get("catalog_id") and approval.get("map_id"):
        catalog = storage.path(storage.get(connection, "file", category["catalog_id"]))
        sources[CATALOG + catalog.suffix] = catalog
        sources[ATTRIBUTE_MAP] = storage.path(storage.get(connection, "file", approval["map_id"]))
    return sources


def manifest_for(batch, category, sources):
    reviewers = {card["decision"]["reviewed_by"] for card in batch["cards"]
                 if card["decision"] and card["decision"]["status"] in {"approved", "empty"}}
    return {"format_version": FORMAT_VERSION, "category": category["name"], "review_batch_id": batch["id"],
            "review_revision": batch["revision"], "reviewers": sorted(reviewers), "counts": summary(batch)["counts"],
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": {name: digest(path) for name, path in sources.items()}}


def write_folder(root, relative, sources, manifest):
    target = Path(root) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".export-", dir=target.parent))
    try:
        for name, source in sources.items():
            shutil.copyfile(source, staging / name)
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if target.exists():
            shutil.rmtree(target)
        os.replace(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return target


def write_zip(storage, connection, category, relative, folder):
    key, path = storage.new_path(connection, ".zip")
    with ZipFile(path, "x", ZIP_DEFLATED) as bundle:
        for item in sorted(folder.iterdir()):
            bundle.write(item, f"{relative}/{item.name}")
    return storage.register(connection, key, path, f"{folder_name(category['name'])}-review-export.zip",
                            "review_export", category["id"])


def export_for_team(storage, connection, batch, category, approval, workbook, root):
    sources = package_sources(storage, connection, category, approval, workbook)
    relative = f"{folder_name(category['name'])}/{batch['id']}"
    folder = write_folder(root, relative, sources, manifest_for(batch, category, sources))
    return {"folder": str(folder), "zip": public_file(write_zip(storage, connection, category, relative, folder))}


def read_package(path):
    folder = path.parent
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("format_version") != FORMAT_VERSION:
        raise ValueError(f"{folder}: unsupported review export format")
    for name, checksum in manifest["files"].items():
        item = inside(folder, name)
        if not item.is_file() or digest(item) != checksum:
            raise ValueError(f"{folder}: {name} changed or is missing; export it again")
    return manifest


def training_config(root, parent_runtime=None):
    entries, shared = {}, {}
    for path in sorted(Path(root).glob(f"*/*/{MANIFEST}")):
        manifest = read_package(path)
        name, folder = manifest["category"], path.parent.resolve()
        support = {key: value for key, value in manifest["files"].items() if key != WORKBOOK}
        if shared.setdefault(name, support) != support:
            raise ValueError(f"{name}: exports use different approved dictionaries or catalogues; review them against one approval")
        entry = entries.setdefault(name, {"name": name, "dictionary": str(folder / DICTIONARY), "workbooks": []})
        entry["workbooks"].append(str(folder / WORKBOOK))
        for key in support:
            if key.startswith(CATALOG + "."):
                entry["catalog"] = str(folder / key)
            elif key == ATTRIBUTE_MAP:
                entry["attribute_map"] = str(folder / key)
    if not entries:
        raise ValueError(f"No review exports found in {root}")
    config = {"categories": list(entries.values())}
    if parent_runtime:
        config["parent_runtime"] = str(Path(parent_runtime).resolve())
    return config


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exports", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--parent-runtime", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = training_config(args.exports, args.parent_runtime)
    args.output.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for entry in config["categories"]:
        print("%s: %d export(s)" % (entry["name"], len(entry["workbooks"])))
    print("wrote %s" % args.output)


if __name__ == "__main__":
    main()
