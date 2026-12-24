from app.extractor import extract_hybrid
from app.extractor.train import use_language
from app.hybrid_backend import CLOUD_DOWN, MAX_CACHED_ANSWERS, HybridBackend


def answering(backend, results):
    calls = []

    def predict(query):
        calls.append(query)
        return results(query)
    backend._predict = predict
    return calls


def test_a_repeated_query_is_answered_from_memory_and_cannot_be_changed_by_the_caller(tmp_path):
    backend = HybridBackend(tmp_path)
    calls = answering(backend, lambda q: {"query": q, "extractions": [{"text": q}], "review_candidates": []})
    first = backend.predict("b60 belt")
    first["extractions"].clear()
    second = backend.predict("b60 belt")
    assert calls == ["b60 belt"]
    assert second["extractions"] == [{"text": "b60 belt"}]


def test_an_answer_made_while_the_cloud_model_was_down_is_not_kept(tmp_path):
    backend = HybridBackend(tmp_path)
    down = {"review_candidates": [{"reason": "The " + CLOUD_DOWN + " (timeout); catalog fallback was used",
                                   "status": "needs_review"}]}
    calls = answering(backend, lambda q: down)
    backend.predict("6205 bearing")
    backend.predict("6205 bearing")
    assert calls == ["6205 bearing", "6205 bearing"]


def test_the_answer_memory_keeps_only_the_most_recent_queries(tmp_path):
    backend = HybridBackend(tmp_path)
    calls = answering(backend, lambda q: {"review_candidates": []})
    for n in range(MAX_CACHED_ANSWERS + 1):
        backend.predict(f"q{n}")
    backend.predict("q0")
    assert calls.count("q0") == 2
    assert len(backend._answers) == MAX_CACHED_ANSWERS


def test_a_lookup_key_is_parsed_once_per_unit_spelling_set(monkeypatch):
    engine = extract_hybrid.Engine.__new__(extract_hybrid.Engine)
    engine._keys = {}
    parsed = []
    real = extract_hybrid.rules.NLP
    monkeypatch.setattr(extract_hybrid.rules, "NLP", lambda text: parsed.append(text) or real(text))
    inch = {**extract_hybrid.language(), "unit_spellings": {"in": "in"}}
    with use_language(inch):
        assert engine._lookup_key("5 in") == engine._lookup_key("5 in")
    assert parsed == ["5 in"]
    with use_language({**inch}):
        engine._lookup_key("5 in")
    assert parsed == ["5 in", "5 in"]
