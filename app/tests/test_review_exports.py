from io import BytesIO
import json
import shutil
from zipfile import ZipFile

import pytest

from app import create_app
from app.hybrid_training import resolve_inputs, train_candidate, training_summary
from app.review_exports import MANIFEST, WORKBOOK, main, training_config
from app.workflow_store import digest
from test_hybrid_training import tiny_checkpoint  # noqa: F401 (shared synthetic fixture)
from test_management_workflow import post, prepared


def laptop(folder, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app()
    app.config.update(TESTING=True, CAPSTONE_STORAGE_DIR=str(folder / "storage"),
                      CAPSTONE_RUNTIME_DIR=str(folder / "missing-runtime"),
                      CAPSTONE_REVIEW_EXPORT_DIR=str(folder / "exports"))
    return app.test_client()


def reviewed_batch(client, name, noun):
    prepared(client, name, noun)
    batches = client.get("/api/workflow/review-batches").json["batches"]
    return next(item for item in batches if item["category_name"] == name)


def team_export(client, batch):
    response = post(client, f"/review-batches/{batch['id']}/team-export", json={})
    assert response.status_code == 201, response.json
    return response.json


def manifests(root):
    return sorted(root.glob(f"*/*/{MANIFEST}"))


def test_export_writes_a_checked_folder_and_a_matching_zip(tmp_path, monkeypatch):
    client = laptop(tmp_path, monkeypatch)
    batch = reviewed_batch(client, "Synthetic Gloves", "gloves")
    result = team_export(client, batch)

    [path] = manifests(tmp_path / "exports")
    assert str(path.parent) == result["folder"]
    assert path.parent.parent.name == "synthetic-gloves"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["category"] == "Synthetic Gloves"
    assert manifest["reviewers"] == ["Synthetic Test Reviewer"]
    assert manifest["counts"]["eligible"] == 4
    assert {name: digest(path.parent / name) for name in manifest["files"]} == manifest["files"]
    assert {"reviewed.xlsx", "dictionary.json", "attribute_map.json", "catalog.csv"} <= set(manifest["files"])

    download = client.get(result["zip"]["download_url"])
    assert download.status_code == 200
    with ZipFile(BytesIO(download.data)) as bundle:
        relative = path.parent.relative_to(tmp_path / "exports").as_posix()
        assert sorted(bundle.namelist()) == sorted(f"{relative}/{item.name}" for item in path.parent.iterdir())


def test_nothing_is_exported_before_a_human_approves(tmp_path, monkeypatch):
    from test_annotation_review import imported
    client = laptop(tmp_path, monkeypatch)
    _, _, response = imported(client)
    batch = response.json["batches"][0]
    assert post(client, f"/review-batches/{batch['id']}/team-export", json={}).status_code == 400
    assert not manifests(tmp_path / "exports")


def test_exporting_a_batch_again_replaces_it(tmp_path, monkeypatch):
    client = laptop(tmp_path, monkeypatch)
    batch = reviewed_batch(client, "Synthetic Gloves", "gloves")
    team_export(client, batch)
    full = client.get(f"/api/workflow/review-batches/{batch['id']}").json
    card = full["cards"][0]
    response = post(client, f"/review-batches/{batch['id']}/queries/{card['query_id']}", json={
        "revision": full["revision"], "status": "skipped", "labels": [], "reviewed_by": "Synthetic Test Reviewer"})
    assert response.status_code == 200, response.json
    team_export(client, batch)

    [path] = manifests(tmp_path / "exports")
    assert json.loads(path.read_text(encoding="utf-8"))["counts"]["eligible"] == 3


def test_two_laptops_share_by_push_and_zip_then_train_one_model(tmp_path, monkeypatch, tiny_checkpoint):  # noqa: F811
    first, second = tmp_path / "first", tmp_path / "second"
    gloves = laptop(first, monkeypatch)
    bearings = laptop(second, monkeypatch)
    team_export(gloves, reviewed_batch(gloves, "Synthetic Gloves", "gloves"))
    sent = team_export(bearings, reviewed_batch(bearings, "Synthetic Bearings", "bearings"))

    shared = tmp_path / "repo" / "review_exports"
    shutil.copytree(first / "exports", shared)
    with ZipFile(BytesIO(bearings.get(sent["zip"]["download_url"]).data)) as bundle:
        bundle.extractall(shared)

    config = training_config(shared)
    assert sorted(item["name"] for item in config["categories"]) == ["Synthetic Bearings", "Synthetic Gloves"]
    config["initial_model"] = str(tiny_checkpoint)
    config["epochs"] = 1
    resolved = resolve_inputs(config, tmp_path)
    report = training_summary(resolved)
    assert report["valid"] and report["reviewed_queries"] == 8
    assert all(row["eligible_queries"] == 4 for row in report["categories"])

    output = tmp_path / "merged-runtime"
    train_candidate(resolved, output)
    registry = json.loads((output / "runtime.json").read_text(encoding="utf-8"))
    assert sorted(item["name"] for item in registry["categories"]) == ["Synthetic Bearings", "Synthetic Gloves"]


def test_two_batches_of_one_category_train_together(tmp_path, monkeypatch):
    client = laptop(tmp_path, monkeypatch)
    team_export(client, reviewed_batch(client, "Synthetic Gloves", "gloves"))
    [path] = manifests(tmp_path / "exports")
    shutil.copytree(path.parent, path.parent.parent / "later-batch")

    [entry] = training_config(tmp_path / "exports")["categories"]
    assert len(entry["workbooks"]) == 2


def test_a_changed_file_is_refused(tmp_path, monkeypatch):
    client = laptop(tmp_path, monkeypatch)
    team_export(client, reviewed_batch(client, "Synthetic Gloves", "gloves"))
    [path] = manifests(tmp_path / "exports")
    (path.parent / WORKBOOK).write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed or is missing"):
        training_config(tmp_path / "exports")


def test_different_dictionaries_for_one_category_are_refused(tmp_path, monkeypatch):
    client = laptop(tmp_path, monkeypatch)
    team_export(client, reviewed_batch(client, "Synthetic Gloves", "gloves"))
    [path] = manifests(tmp_path / "exports")
    other = path.parent.parent / "other-laptop"
    shutil.copytree(path.parent, other)
    (other / "dictionary.json").write_text('["Different"]', encoding="utf-8")
    manifest = json.loads((other / MANIFEST).read_text(encoding="utf-8"))
    manifest["files"]["dictionary.json"] = digest(other / "dictionary.json")
    (other / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="different approved dictionaries"):
        training_config(tmp_path / "exports")


def test_an_empty_folder_is_refused(tmp_path):
    with pytest.raises(ValueError, match="No review exports"):
        training_config(tmp_path)


def test_command_writes_a_config_the_trainer_can_read(tmp_path, monkeypatch, capsys):
    client = laptop(tmp_path, monkeypatch)
    team_export(client, reviewed_batch(client, "Synthetic Gloves", "gloves"))
    output = tmp_path / "training.json"
    monkeypatch.setattr("sys.argv", ["review_exports", "--exports", str(tmp_path / "exports"), "--output", str(output)])
    main()
    assert "Synthetic Gloves: 1 export(s)" in capsys.readouterr().out
    resolved = resolve_inputs(json.loads(output.read_text(encoding="utf-8")), output.parent)
    assert resolved["categories"][0]["name"] == "Synthetic Gloves"
