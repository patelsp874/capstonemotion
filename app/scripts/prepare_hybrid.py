#!/usr/bin/env python3
"""Prepare a separate immutable runtime from this project's historical hybrid artifacts."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def rename_directory(source, target):
    for attempt in range(20):
        try:
            return source.rename(target)
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.5)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def attribute_names(model, dictionary, booleans):
    """Make the retained legacy namespace explicit, without approving a new map."""
    internal = set(model["attributes"]) | set(booleans) | set(dictionary.values())
    internal.update(attr for entry in model["forms"].values() for attr in entry["attrs"])
    result = {}
    for identity in sorted(internal):
        aliases = [header for header, target in dictionary.items() if target == identity]
        if identity.startswith("ATTR_"):
            suffix = identity[5:].replace("_", " ").casefold()
            exact = [header for header in aliases if header.casefold() == suffix]
            display = (exact or sorted(aliases, key=lambda name: (-len(name), name))
                       or [identity[5:].replace("_", " ").title()])[0]
        else:
            display = identity
        result[identity] = display
    spellings = {}
    for identity in sorted(result, key=lambda key: (not key.startswith("ATTR_"), key)):
        display = result[identity]
        result[identity] = spellings.setdefault(display.casefold(), display)
    return result


def prepare(source, output):
    source, output = Path(source).expanduser().resolve(), Path(output).expanduser().resolve()
    if output.exists():
        raise ValueError(f"Refusing to overwrite {output}; choose a new --output directory")
    extractor = source / "app/app/extractor"
    if not extractor.is_dir():
        extractor = source / "app/extractor"
    if not extractor.is_dir():
        raise ValueError("--source must be the local project or its app directory")
    config = json.loads((extractor / "config.json").read_text(encoding="utf-8"))
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".hybrid-demo-", dir=output.parent))
    try:
        config["derived_dir"] = "derived/{family}"
        config["family"]["profile_path"] = "derived/families.json"
        if config.get("taxonomy"):
            config["taxonomy"]["profile_path"] = "derived/taxonomy.json"
            config["taxonomy"]["source"] = None
        entries = []
        for name, settings in config["families"].items():
            if not name or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for char in name):
                raise ValueError("category IDs must use lowercase letters, numbers, underscores or hyphens")
            origin = extractor / "derived" / name
            destination = staging / "derived" / name
            destination.mkdir(parents=True)
            needed = ("model.json", config["dictionary_path"], config["dictionary"]["boolean_path"],
                      config["brand"]["file"], "value_rules.json")
            for filename in needed:
                shutil.copyfile(origin / filename, destination / filename)
            calibration = config.get("calibration", {}) | settings.get("calibration", {})
            calibration_name = calibration.get("path")
            if calibration_name:
                calibration_source = (origin / calibration_name).resolve()
                if not calibration_source.is_relative_to(origin.resolve()):
                    raise ValueError("calibration path must stay inside its category artifact directory")
                if calibration_source.is_file():
                    calibration_target = destination / calibration_name
                    calibration_target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(calibration_source, calibration_target)
            model = json.loads((destination / "model.json").read_text(encoding="utf-8"))
            dictionary = json.loads((destination / config["dictionary_path"]).read_text(encoding="utf-8"))
            booleans = json.loads((destination / config["dictionary"]["boolean_path"]).read_text(encoding="utf-8"))
            mapping = attribute_names(model, dictionary, booleans)
            display_name = settings.get("display_name") or {"gloves": "Gloves", "bearings": "Ball Bearings"}.get(
                name, name.replace("_", " ").replace("-", " ").title())
            settings["display_name"] = display_name
            settings["data_path"] = None
            if settings.get("search_log"):
                settings["search_log"]["path"] = None
            if settings.get("value_rules"):
                settings["value_rules"]["path"] = None
            if settings.get("gold"):
                settings["gold"]["path"] = None
            ner = (extractor / settings["ner_path"]).resolve() if settings.get("ner_path") else origin / "ner"
            # This is an explicit artifact migration binding, never a fallback
            # model for arbitrary newly configured product categories.
            if not ner.is_dir() and name == "gloves":
                ner = extractor / "derived/ner"
            remote = bool(os.environ.get("CAPSTONE_MODEL_URL", "").strip())
            missing = [required for required in ("config.json", "tokenizer.json", "model.safetensors")
                       if not (ner / required).is_file()]
            if ner.is_dir() and missing and not remote:
                raise ValueError(f"incomplete declared model for {display_name}: {missing[0]}")
            if ner.is_dir() and not missing:
                shutil.copytree(ner, destination / "ner", ignore=shutil.ignore_patterns("*.onnx"))
                settings["ner_path"] = f"derived/{name}/ner"
            elif (name == "gloves" or settings.get("ner_path")) and not remote:
                raise ValueError(f"configured historical model is missing for {display_name}")
            else:
                settings["ner_path"] = None
            aliases = defaultdict(set)
            for internal, display in mapping.items():
                if internal != display:
                    aliases[display].add(internal)
            relative = f"dictionaries/{name}.json"
            write_json(staging / relative, {"category": display_name,
                       "provenance": "Retained historical catalog namespace; not a new field-map approval.",
                       "attributes": [{"name": display, "aliases": sorted(aliases[display])}
                                      for display in sorted(set(mapping.values()))]})
            entries.append({"id": name, "name": display_name, "dictionary": relative,
                            "dictionary_sha256": sha256(staging / relative),
                            "attribute_names": mapping,
                            "mapping_provenance": "retained historical catalog mapping"})
        for filename in ("families.json", "taxonomy.json"):
            if filename == "taxonomy.json" and not config.get("taxonomy"):
                continue
            shutil.copyfile(extractor / "derived" / filename, staging / "derived" / filename)
        write_json(staging / "extractor.json", config)
        files = {path.relative_to(staging).as_posix(): sha256(path)
                 for path in sorted(staging.rglob("*")) if path.is_file()}
        try:
            commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            commit = None
        registry = {"format_version": 2, "backend": "hybrid", "config_path": "extractor.json",
                    "categories": entries, "files": files,
                    "provenance": {"kind": "historical catalog and glove DistilBERT demo seed",
                                   "source_commit": commit,
                                   "model_training_query_audit": "unavailable for historical DistilBERT",
                                   "heldout_accuracy": "unavailable without verified independent human review",
                                   "reviewed_training": "no new labels trained during runtime preparation"}}
        write_json(staging / "runtime.json", registry)
        for path in [staging, *staging.rglob("*")]:
            path.chmod(0o755 if path.is_dir() else 0o644)
        rename_directory(staging, output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"runtime_dir": str(output), "categories": [entry["name"] for entry in entries],
            "models": {entry["name"]: bool(config["families"][entry["id"]].get("ner_path")) for entry in entries},
            "artifact_files": len(files), "artifact_bytes": sum((output / name).stat().st_size for name in files),
            "provenance": registry["provenance"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "instance/hybrid-demo")
    args = parser.parse_args()
    try:
        report = prepare(args.source, args.output)
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Preparation failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
