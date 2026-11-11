import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

import pytest

import launch
from app.extractor import extract_ner
from app.extractor.train import use_runtime
from app.hybrid_backend import HybridBackend
from test_hybrid_runtime_core import seed
from test_hybrid_upstream_integration import prepare, preparation_source

QUERY = "red nitrile gloves"
OFFSETS = [[0, 0], [0, 3], [4, 7], [7, 11], [12, 18], [0, 0]]
TAGS = {0: "O", 1: "B-Color", 2: "B-Material", 3: "I-Material"}
ROWS = [[.97, .01, .01, .01], [.02, .91, .04, .03], [.05, .05, .83, .07],
        [.1, .02, .14, .74], [.88, .04, .04, .04], [.97, .01, .01, .01]]


class Probs:
    def __init__(self, rows):
        self.rows = rows

    def argmax(self, axis):
        return SimpleNamespace(tolist=lambda: [row.index(max(row)) for row in self.rows])

    def __getitem__(self, key):
        return SimpleNamespace(item=lambda: self.rows[key[0]][key[1]])


def local_state():
    def tokenizer(query, **options):
        if options.get("return_offsets_mapping"):
            return {"offset_mapping": [SimpleNamespace(tolist=lambda: OFFSETS)]}
        return {"input_ids": list(range(len(OFFSETS)))}
    logits = SimpleNamespace(softmax=lambda axis: Probs(ROWS))
    return {"torch": SimpleNamespace(no_grad=contextlib.nullcontext), "tokenizer": tokenizer,
            "model": lambda **batch: SimpleNamespace(logits=[logits]), "max_tokens": 128, "id2tag": TAGS}


def served_spans():
    probs = Probs(ROWS)
    return extract_ner._runs(OFFSETS, TAGS, probs, probs.argmax(-1).tolist())


class Service:
    def __init__(self):
        self.calls = []
        self.failures = 0
        self.down = False
        self.families = ["same"]
        self.answer = lambda body: {"tokens": len(OFFSETS), "limit": body["max_tokens"], "spans": served_spans()}
        service = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                service.calls.append((self.path, body, self.headers.get("Authorization")))
                if service.down or service.failures > 0:
                    service.failures -= 1
                    self.send_response(503)
                    self.end_headers()
                    return
                data = {"families": service.families} if self.path == "/health" else service.answer(body)
                payload = json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = reply

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True).start()

    def paths(self):
        return [call[0] for call in self.calls]


@pytest.fixture
def service(monkeypatch):
    stub = Service()
    monkeypatch.setenv("CAPSTONE_MODEL_URL", stub.url + "/")
    monkeypatch.delenv("CAPSTONE_MODEL_TOKEN", raising=False)
    monkeypatch.setenv("HF_TOKEN", "hf-secret")
    monkeypatch.setattr(extract_ner, "_REMOTE", {})
    monkeypatch.setattr(extract_ner, "COLD_START_SECONDS", .5)
    monkeypatch.setattr(extract_ner, "RETRY_PAUSE_SECONDS", .01)
    yield stub
    stub.server.shutdown()
    stub.server.server_close()


def test_the_cloud_model_gives_the_same_spans_as_local_weights(tmp_path, monkeypatch, service):
    root = seed(tmp_path)
    with use_runtime(root / "extractor.json"):
        with monkeypatch.context() as local:
            local.delenv("CAPSTONE_MODEL_URL")
            local.setattr(extract_ner, "available", lambda family=None: True)
            local.setattr(extract_ner, "_load", lambda family: local_state())
            expected = extract_ner.predict(QUERY, "same")
        assert [item["text"] for item in expected] == ["red", "nitrile"]
        assert service.calls == []
        assert extract_ner.available("same") is True
        assert extract_ner.predict(QUERY, "same") == expected
        assert extract_ner.predict(QUERY, "same", .9) == [expected[0]]
        assert extract_ner.input_warning(QUERY, "same") is None
    assert service.paths() == ["/health", "/predict"]
    assert service.calls[1][1] == {"query": QUERY, "family": "same", "max_tokens": 128}


def test_the_hugging_face_token_only_goes_to_hugging_face(tmp_path, monkeypatch, service):
    assert "Authorization" not in extract_ner._headers(service.url)
    assert extract_ner._headers("https://team-model.hf.space")["Authorization"] == "Bearer hf-secret"
    monkeypatch.setenv("CAPSTONE_MODEL_TOKEN", "service-secret")
    with use_runtime(seed(tmp_path) / "extractor.json"):
        assert extract_ner.available("same") is True
    assert service.calls[0][2] == "Bearer service-secret"


def test_local_weights_are_used_before_the_cloud_model(tmp_path, service):
    root = seed(tmp_path)
    with use_runtime(root / "extractor.json"):
        cfg = dict(extract_ner.load_config("same"), ner_path=str(tmp_path / "ner"))
        assert extract_ner.uses_remote(cfg) is True
        (tmp_path / "ner").mkdir()
        for name in extract_ner.MODEL_FILES:
            (tmp_path / "ner" / name).write_text("{}", encoding="utf-8")
        assert extract_ner.uses_remote(cfg) is False


def test_a_category_the_service_does_not_have_uses_the_catalog(tmp_path, service):
    service.families = ["other"]
    backend = HybridBackend(seed(tmp_path))
    assert backend.health()["category_modes"] == {"Same": "catalog fallback"}
    assert any(item["attribute"] == "Color" for item in backend.predict("red gloves")["extractions"])
    assert service.paths() == ["/health"]


def test_a_query_too_long_for_the_cloud_model_is_sent_for_review(tmp_path, service):
    service.answer = lambda body: {"tokens": 200, "limit": body["max_tokens"], "spans": []}
    result = HybridBackend(seed(tmp_path)).predict("red gloves")
    assert any(item["attribute"] == "Color" for item in result["extractions"])
    assert any("exceeding" in item.get("reason", "") for item in result["review_candidates"])


def test_the_service_is_given_time_to_wake_up(tmp_path, service):
    service.failures = 3
    health = HybridBackend(seed(tmp_path)).health()
    assert health["model"] is True
    assert health["category_modes"] == {"Same": "cloud DistilBERT + catalog"}
    assert health["model_service"]["status"] == "ok"
    assert "weights on this computer" in health["model_service"]["training"]
    assert service.paths() == ["/health"] * 4


def test_an_unreachable_service_falls_back_to_the_catalog(tmp_path, service):
    service.down = True
    backend = HybridBackend(seed(tmp_path))
    health = backend.health()
    assert health["model"] is False
    assert health["category_modes"] == {"Same": "catalog fallback"}
    assert health["model_service"]["status"] == "unreachable"
    assert health["model_service"]["detail"] == "HTTP 503"
    asked = len(service.calls)
    result = backend.predict("red gloves")
    assert any(item["attribute"] == "Color" for item in result["extractions"])
    assert len(service.calls) == asked


def test_a_service_that_stops_answering_is_reported_on_the_query(tmp_path, service):
    backend = HybridBackend(seed(tmp_path))
    assert backend.health()["model"] is True
    service.down = True
    result = backend.predict("red gloves")
    assert any(item["attribute"] == "Color" for item in result["extractions"])
    assert any("cloud model service did not answer" in item.get("reason", "") for item in result["review_candidates"])
    assert backend.health()["model_service"]["status"] == "unreachable"
    asked = len(service.calls)
    backend.predict("blue gloves")
    assert len(service.calls) == asked
    service.down = False
    extract_ner._REMOTE["retry_at"] = 0
    result = backend.predict("red gloves")
    assert not any("did not answer" in item.get("reason", "") for item in result["review_candidates"])
    assert backend.health()["model_service"]["status"] == "ok"


def test_a_stopped_service_is_reported_without_waiting(tmp_path, monkeypatch, service):
    service.server.shutdown()
    service.server.server_close()
    monkeypatch.setattr(extract_ner, "COLD_START_SECONDS", 0)
    health = HybridBackend(seed(tmp_path)).health()
    assert health["model_service"]["status"] == "unreachable"
    assert health["model_service"]["detail"]


def test_the_runtime_is_prepared_without_weights_for_the_cloud_model(tmp_path, monkeypatch):
    source = preparation_source(tmp_path)
    (source / "app/app/extractor/derived/ner/model.safetensors").unlink()
    with pytest.raises(ValueError, match="incomplete declared model for Gloves: model.safetensors"):
        prepare(source, tmp_path / "local")
    monkeypatch.setenv("CAPSTONE_MODEL_URL", "https://model.example")
    assert prepare(source, tmp_path / "tokenizer-only")["models"] == {"Gloves": False, "Ball Bearings": False}
    assert not (tmp_path / "tokenizer-only/derived/gloves/ner").exists()
    shutil.rmtree(source / "app/app/extractor/derived/ner")
    assert prepare(source, tmp_path / "no-folder")["models"] == {"Gloves": False, "Ball Bearings": False}


def test_training_explains_that_it_needs_local_weights(monkeypatch):
    from app.hybrid_training import checkpoint_for
    monkeypatch.setenv("CAPSTONE_MODEL_URL", "https://model.example")
    with pytest.raises(ValueError, match="training needs the model weights on this computer"):
        checkpoint_for({"name": "Gloves"}, {}, None, {})
    monkeypatch.delenv("CAPSTONE_MODEL_URL")
    with pytest.raises(ValueError, match="initial-model checkpoint"):
        checkpoint_for({"name": "Gloves"}, {}, None, {})


def test_the_launcher_reads_settings_without_replacing_existing_ones(tmp_path, monkeypatch):
    settings = tmp_path / ".env"
    settings.write_text("﻿# cloud model\nCAPSTONE_MODEL_URL = \"https://model.example\" \n\nHF_TOKEN=from-file\n"
                        "not a setting\nEXAMPLE_QUOTED='a=b'\n", encoding="utf-8")
    monkeypatch.delenv("CAPSTONE_MODEL_URL", raising=False)
    monkeypatch.delenv("EXAMPLE_QUOTED", raising=False)
    monkeypatch.setenv("HF_TOKEN", "already-set")
    launch.load_environment(settings)
    assert launch.model_url() == "https://model.example"
    assert launch.os.environ["HF_TOKEN"] == "already-set"
    assert launch.os.environ["EXAMPLE_QUOTED"] == "a=b"
    assert "not a setting" not in launch.os.environ
    launch.load_environment(tmp_path / "missing.env")


def test_the_launcher_starts_without_weights_when_the_cloud_model_is_set(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(launch, "EXTRACTOR", tmp_path)
    monkeypatch.delenv("CAPSTONE_MODEL_URL", raising=False)
    with pytest.raises(launch.CannotStart, match="weights are missing") as problem:
        launch.check_weights(Path("python"))
    assert "CAPSTONE_MODEL_URL=" in str(problem.value)
    monkeypatch.setenv("CAPSTONE_MODEL_URL", "https://model.example")
    launch.check_weights(Path("python"))
    assert "cloud model service at https://model.example" in capsys.readouterr().out
