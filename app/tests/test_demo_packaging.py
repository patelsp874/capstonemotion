"""The portable serving snapshot excludes raw data and supports non-root mounts."""
import hashlib
import json
import os
import stat

import pytest

from scripts.prepare_demo import prepare, RUNTIME_FILES


def source_project(tmp_path):
    root = tmp_path / "source"
    (root / "data").mkdir(parents=True)
    (root / "models/current").mkdir(parents=True)
    dictionary = root / "data/approved.json"
    dictionary.write_text('["Color"]', encoding="utf-8")
    digest = hashlib.sha256(dictionary.read_bytes()).hexdigest()
    (root / "data/state.json").write_text(json.dumps({"active_model": "models/current",
        "categories": {"Gloves": {"dictionary": "data/approved.json"}}}), encoding="utf-8")
    for filename in RUNTIME_FILES:
        (root / "models/current" / filename).write_text('{}', encoding="utf-8")
    (root / "models/current/manifest.json").write_text(json.dumps({"format_version": 1,
        "categories": ["Gloves"], "sources": [{"category": "Gloves", "dictionary_sha256": digest}]}), encoding="utf-8")
    (root / "data/private-query-export.csv").write_text('must stay out', encoding="utf-8")
    (root / "models/current/training_examples.jsonl").write_text('must stay out', encoding="utf-8")
    return root


def test_preparation_copies_only_minimum_artifacts_and_refuses_overwrite(tmp_path):
    source = source_project(tmp_path)
    output = tmp_path / "runtime"
    report = prepare(source, output)
    files = {path.relative_to(output).as_posix() for path in output.rglob('*') if path.is_file()}
    assert files == {*(f"model/{name}" for name in RUNTIME_FILES),
                     "dictionaries/01.json", "runtime.json", "artifact-inventory.json"}
    assert report["artifact_bytes"] == sum(item["bytes"] for item in report["files"])
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) == 0o755
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o644 for path in output.rglob('*') if path.is_file())
    with pytest.raises(ValueError, match="overwrite"):
        prepare(source, output)


def test_preparation_refuses_a_changed_approved_dictionary(tmp_path):
    source = source_project(tmp_path)
    (source / "data/approved.json").write_text('["Material"]', encoding="utf-8")
    with pytest.raises(ValueError, match="differs"):
        prepare(source, tmp_path / "runtime")
    assert not (tmp_path / "runtime").exists()


def test_legacy_manifest_recovers_category_from_audit_without_copying_rows(tmp_path):
    source = source_project(tmp_path)
    manifest_path = source / "models/current/manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sources"][0].pop("category")
    manifest["sources"][0]["workbook"] = "/original/reviewed/gloves.xlsx"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (source / "models/current/training_examples.jsonl").write_text(json.dumps({
        "category": "Gloves", "source": {"workbook": "gloves.xlsx"}, "query": "private query"}) + "\n", encoding="utf-8")
    output = tmp_path / "runtime"
    prepare(source, output)
    assert json.loads((output / "model/manifest.json").read_text(encoding="utf-8"))["sources"][0]["category"] == "Gloves"
    assert not (output / "model/training_examples.jsonl").exists()
    assert all("private query" not in file.read_text(encoding="utf-8") for file in output.rglob('*') if file.is_file())


def test_preparation_rejects_category_swapped_dictionaries(tmp_path):
    source = source_project(tmp_path)
    other = source / "data/hoses-approved.json"
    other.write_text('["Color", "Material"]', encoding="utf-8")
    manifest_path = source / "models/current/manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["categories"].append("Industrial Hoses")
    manifest["sources"].append({"category": "Industrial Hoses", "dictionary_sha256": hashlib.sha256(other.read_bytes()).hexdigest()})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    state_path = source / "data/state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["categories"]["Industrial Hoses"] = {"dictionary": "data/approved.json"}
    state["categories"]["Gloves"]["dictionary"] = "data/hoses-approved.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="differs"):
        prepare(source, tmp_path / "runtime")
