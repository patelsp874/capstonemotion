"""Serving contract tests use synthetic bundles, never private client assets."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import create_app
from app.category_backend import CategoryBackend, RuntimeUnavailable, get_backend


@pytest.fixture()
def runtime(tmp_path, monkeypatch):
    import query_pipeline.__main__ as pipeline

    names = ["AC Motors", "Ball Bearings", "Gloves", "Industrial Hoses"]
    (tmp_path / "model").mkdir()
    (tmp_path / "dictionaries").mkdir()
    entries, sources = [], []
    for index, name in enumerate(names):
        relative = f"dictionaries/{index}.json"
        path = tmp_path / relative
        path.write_text(json.dumps(["Color", f"{name} only"]), encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append({"name": name, "dictionary": relative, "dictionary_sha256": digest})
        sources.append({"category": name, "dictionary_sha256": digest})
    registry = {"format_version": 1, "model_dir": "model", "categories": entries}
    (tmp_path / "runtime.json").write_text(json.dumps(registry), encoding="utf-8")
    manifest = {"format_version": 1, "categories": names, "sources": sources,
                "reviewed_queries": 12}
    (tmp_path / "model" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    weights = {"router": SimpleNamespace(classes_=names),
               "models": {name: (None, SimpleNamespace(classes_=["O", "B::ATTRIBUTE::Color"]))
                          for name in names}}
    bundle = (manifest, weights, {name: {"ATTRIBUTE::Color": {}} for name in names}, {})
    calls = []

    def load(path):
        calls.append(Path(path))
        return bundle

    monkeypatch.setattr(pipeline, "load_bundle", load)
    return SimpleNamespace(root=tmp_path, registry=registry, bundle=bundle, loads=calls)


def test_category_api_returns_canonical_prediction_and_loads_once(client, runtime, monkeypatch):
    import query_pipeline.__main__ as pipeline

    client.application.config["CAPSTONE_RUNTIME_DIR"] = str(runtime.root)
    result = {"query": "blue gloves", "category": "Gloves", "category_scores": {"Gloves": .9},
              "category_reason": "model prediction", "extractions": [
                  {"role": "ATTRIBUTE", "attribute": "Color", "normalized_value": "Blue",
                   "request_type": "Wanted", "confidence": .8, "text": "blue", "start": 0, "end": 4}],
              "review_candidates": []}
    seen = []

    def predict(bundle, query):
        seen.append((bundle, query))
        return result

    monkeypatch.setattr(pipeline, "predict_one", predict)
    assert client.post("/api/extract", json={"query": "blue gloves"}).get_json() == result
    assert client.get("/api/extract/?q=blue+gloves").get_json() == result
    health = client.get("/api/extract/health")
    assert health.status_code == 200
    assert health.json["backend"] == "category-first"
    assert health.json["model"] is True
    assert health.json["categories"] == runtime.bundle[0]["categories"]
    assert len(runtime.loads) == 1
    assert len(seen) == 2
    assert all(bundle is runtime.bundle and query == "blue gloves" for bundle, query in seen)


def test_uncertain_category_and_review_candidates_are_preserved(client, runtime, monkeypatch):
    import query_pipeline.__main__ as pipeline

    client.application.config["CAPSTONE_RUNTIME_DIR"] = runtime.root
    result = {"query": "unknown", "category": None, "category_scores": {"Gloves": .3},
              "category_reason": "category confidence or margin too low", "extractions": [],
              "review_candidates": []}
    monkeypatch.setattr(pipeline, "predict_one", lambda bundle, query: result)
    assert client.get("/api/extract?query=unknown").json == result
    result.update(category="Gloves", review_candidates=[{"text": "latex", "reason": "uncertain value"}])
    assert client.post("/api/extract", json={"q": "unknown"}).json == result


@pytest.mark.parametrize("payload", [None, [], "gloves", 1, {}, {"query": None},
                                      {"query": 42}, {"query": []}, {"query": "   "}])
def test_invalid_post_payloads_are_client_errors(client, payload):
    response = client.post("/api/extract", json=payload)
    assert response.status_code == 400


@pytest.mark.parametrize("field", ["family", "category"])
def test_category_override_is_refused_even_if_empty(client, field):
    assert client.post("/api/extract", json={"query": "gloves", field: ""}).status_code == 400
    assert client.get("/api/extract", query_string={"query": "gloves", field: "Gloves"}).status_code == 400


def test_invalid_get_and_oversized_queries(client):
    assert client.get("/api/extract").status_code == 400
    assert client.get("/api/extract?query=%20").status_code == 400
    assert client.post("/api/extract", json={"query": "a" * 513}).status_code == 413
    assert client.get("/api/extract", query_string={"q": "a" * 513}).status_code == 413


def test_missing_bundle_degrades_extraction_without_affecting_liveness(client, tmp_path):
    client.application.config["CAPSTONE_RUNTIME_DIR"] = tmp_path / "missing"
    assert client.get("/healthz").status_code == 200
    assert client.get("/demo").status_code == 200
    health = client.get("/api/extract/health")
    assert health.status_code == 503 and health.json["status"] == "degraded"
    response = client.post("/api/extract", json={"query": "gloves"})
    assert response.status_code == 503
    assert "prepare_hybrid.py" in response.json["detail"]


def test_backend_is_isolated_per_app(runtime, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    first, second = create_app(), create_app()
    first.config["CAPSTONE_RUNTIME_DIR"] = runtime.root
    second.config["CAPSTONE_RUNTIME_DIR"] = runtime.root / "different"
    with first.app_context():
        one = get_backend()
        assert get_backend() is one
        assert one.health()["model"] is True
    with second.app_context():
        two = get_backend()
        assert two is not one
        assert two.runtime_dir != one.runtime_dir
        with pytest.raises(RuntimeUnavailable, match="prepare_hybrid.py"):
            two.health()
        assert one.health()["model"] is True


@pytest.mark.parametrize("fault", ["dictionary_hash", "training_hash", "categories", "attribute", "path", "swapped_dictionaries"])
def test_inconsistent_runtime_is_unavailable(client, runtime, fault):
    client.application.config["CAPSTONE_RUNTIME_DIR"] = runtime.root
    if fault == "dictionary_hash":
        (runtime.root / "dictionaries/0.json").write_text('["Unapproved"]', encoding="utf-8")
    elif fault == "training_hash":
        manifest_path = runtime.root / "model/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["sources"] = []
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif fault == "categories":
        runtime.registry["categories"].pop()
        (runtime.root / "runtime.json").write_text(json.dumps(runtime.registry), encoding="utf-8")
    elif fault == "swapped_dictionaries":
        first, second = runtime.registry["categories"][:2]
        for field in ["dictionary", "dictionary_sha256"]:
            first[field], second[field] = second[field], first[field]
        (runtime.root / "runtime.json").write_text(json.dumps(runtime.registry), encoding="utf-8")
    elif fault == "attribute":
        runtime.bundle[1]["models"]["Gloves"][1].classes_ = ["B::ATTRIBUTE::Unapproved"]
    else:
        runtime.registry["model_dir"] = "../escape"
        (runtime.root / "runtime.json").write_text(json.dumps(runtime.registry), encoding="utf-8")
    assert client.get("/api/extract/health").status_code == 503
    assert client.post("/api/extract", json={"query": "blue gloves"}).status_code == 503
    assert client.get("/healthz").status_code == 200


def test_failed_load_can_recover_after_preparation(runtime):
    backend = CategoryBackend(runtime.root)
    registry = runtime.root / "runtime.json"
    registry.unlink()
    from app.category_backend import RuntimeUnavailable

    with pytest.raises(RuntimeUnavailable):
        backend.bundle()
    registry.write_text(json.dumps(runtime.registry), encoding="utf-8")
    assert backend.health()["model"] is True
