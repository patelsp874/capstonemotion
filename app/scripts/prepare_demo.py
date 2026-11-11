#!/usr/bin/env python3
"""Copy the trusted, minimum serving bundle into an ignored local runtime folder."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

RUNTIME_FILES = ("weights.joblib", "manifest.json", "normalization.json", "dictionary_value_aliases.json")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Source path escapes the selected project: {relative}")
    return path


def prepare(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.exists():
        raise ValueError(f"Refusing to overwrite {output}; select a new --output directory")
    state = json.loads((source / "data/state.json").read_text(encoding="utf-8"))
    model = inside(source, state["active_model"])
    manifest = json.loads((model / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format_version") != 1:
        raise ValueError("Unsupported model format")
    categories = manifest["categories"]
    if not categories or len(set(categories)) != len(categories):
        raise ValueError("Model categories must be nonempty and unique")
    # Older manifests did not name the category in each source record. Recover
    # that provenance from the trusted audit, without copying any training rows.
    if any("category" not in item for item in manifest["sources"]):
        workbook_categories = {}
        for line in (model / "training_examples.jsonl").read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            example = json.loads(line)
            workbook = Path(example["source"]["workbook"]).name
            workbook_categories.setdefault(workbook, set()).add(example["category"])
        for item in manifest["sources"]:
            owners = workbook_categories.get(Path(item["workbook"]).name, set())
            if len(owners) != 1:
                raise ValueError("Cannot recover category provenance; use an audited or newly trained manifest")
            item["category"] = next(iter(owners))
    source_hashes = {name: set() for name in categories}
    for item in manifest["sources"]:
        if item["category"] not in source_hashes:
            raise ValueError("Training provenance refers to an untrained category")
        source_hashes[item["category"]].add(item["dictionary_sha256"])
    selected = []
    for index, name in enumerate(categories):
        dictionary = inside(source, state["categories"][name]["dictionary"])
        digest = sha256(dictionary)
        if source_hashes[name] != {digest}:
            raise ValueError(f"{name}: approved dictionary differs from the one used in training")
        selected.append((name, dictionary, f"dictionaries/{index + 1:02d}.json", digest))
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".category-demo-", dir=output.parent))
    try:
        (staging / "model").mkdir()
        (staging / "dictionaries").mkdir()
        inventory = []
        for name in RUNTIME_FILES:
            origin, target = model / name, staging / "model" / name
            if name == "manifest.json":
                target.write_text(json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            else:
                shutil.copyfile(origin, target)
            inventory.append({"path": target.relative_to(staging).as_posix(), "bytes": target.stat().st_size,
                              "sha256": sha256(target), "source": str(origin)})
        registry = []
        for name, origin, relative, digest in selected:
            target = staging / relative
            shutil.copyfile(origin, target)
            registry.append({"name": name, "dictionary": relative, "dictionary_sha256": digest})
            inventory.append({"path": relative, "bytes": target.stat().st_size,
                              "sha256": digest, "source": str(origin)})
        config = {"format_version": 1, "model_dir": "model", "categories": registry}
        (staging / "runtime.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        (staging / "artifact-inventory.json").write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
        # The container serves as UID 65532; a read-only bind mount must be readable
        # by that user too. mkdtemp otherwise leaves the root directory at 0700.
        for directory in [staging, staging / "model", staging / "dictionaries"]:
            directory.chmod(0o755)
        for file in staging.rglob("*"):
            if file.is_file():
                file.chmod(0o644)
        staging.rename(output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"runtime_dir": str(output), "categories": categories, "files": inventory,
            "artifact_bytes": sum(item["bytes"] for item in inventory)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="Trusted Capstone Project folder")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "instance/category-demo")
    args = parser.parse_args()
    try:
        report = prepare(args.source, args.output)
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Preparation failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
