from pathlib import Path

import pytest

from app.extractor import extract_ner
from app.extractor.calibrate import FEATURES, Calibrator
from app.extractor.extract_hybrid import engine


def fitted(bias):
    return {"features": FEATURES, "family": "same", "mean": [0.0] * len(FEATURES),
            "scale": [1.0] * len(FEATURES), "weights": [0.0] * len(FEATURES), "bias": bias}


def finalized(bias, signals):
    cfg = {"family_name": "same", "accept_threshold": .7, "review_threshold": .35}
    candidate = {"attribute": "Color", "value": "Red", "confidence": .5, "evidence": [], "_signals": signals}
    return Calibrator(cfg, fitted(bias)).finalize([{"candidates": [candidate]}])[0]["status"]


@pytest.mark.parametrize("signals", [{"edits": .1}, {"repaired": True}])
def test_a_corrected_typo_with_a_low_score_goes_to_review(signals):
    assert finalized(-8.0, signals) == "needs_review"
    assert finalized(8.0, signals) == "accepted"


def test_a_low_score_with_no_correction_is_still_rejected():
    assert finalized(-8.0, {"model": .99}) == "rejected"


@pytest.mark.parametrize("query, text", [("nitrle gloves", "nitrle"), ("leatrher gloves", "leatrher")])
def test_a_misspelled_word_reaches_review_on_the_rules_path(query, text):
    result = engine("gloves").extract(query, use_model=False)
    assert next(a for a in result["assertions"] if a["text"] == text)["status"] == "needs_review"


@pytest.mark.parametrize("bias", [8.0, -8.0])
def test_a_disallowed_value_always_goes_to_review(monkeypatch, bias):
    glove = engine("gloves")
    monkeypatch.setattr(glove.values, "allowed_value", lambda *args: False)
    monkeypatch.setattr(glove.values, "normalize", lambda *args: None)
    assertion = {"text": "red", "status": "accepted", "candidates": [
        {"attribute": "Color", "value": "Red", "confidence": .9, "evidence": [], "_signals": {"model": .99}}]}
    glove._apply_value_rules([assertion])
    cfg = {"family_name": "same", "accept_threshold": .7, "review_threshold": .35}
    assert Calibrator(cfg, fitted(bias)).finalize([assertion])[0]["status"] == "needs_review"
    assert any("allowed values" in line for line in assertion["candidates"][0]["evidence"])


def test_the_demo_says_from_only_for_a_real_range():
    page = (Path(__file__).parents[1] / "app/static/demo.js").read_text(encoding="utf-8")
    assert 'between: "between"' in page
    assert 'a.op === "between" && top.range ? "from" : OPS[a.op]' in page
    assert "range: entry.range" in page


def stub(monkeypatch, text, attribute, family="gloves"):
    def predict(query, name=None):
        if name != family or text not in query:
            return []
        begin = query.index(text)
        return [{"span": [begin, begin + len(text)], "text": text, "attribute": attribute,
                 "confidence": .9, "weakest": .9}]
    monkeypatch.setattr(extract_ner, "predict", predict)


def test_a_model_span_inside_an_unknown_number_stays_in_review(monkeypatch):
    stub(monkeypatch, "23", "Glove Size")
    result = engine("gloves").extract("style 12345 gloves")
    reading = next(a for a in result["assertions"] if a["text"] == "23")
    assert reading["status"] == "needs_review"
    assert any("falls inside a token" in warning for warning in result["warnings"])


def test_a_model_span_cut_by_only_punctuation_does_not_widen(monkeypatch):
    stub(monkeypatch, "12", "Glove Size")
    result = engine("gloves").extract("12.gloves")
    assert not any(a["text"].startswith("12.") and a["status"] == "accepted" for a in result["assertions"])


def test_a_model_span_inside_a_known_measurement_still_widens(monkeypatch):
    stub(monkeypatch, ".15 mm", "Thickness")
    reading = next(a for a in engine("gloves").extract("0.15 mm gloves")["assertions"]
                   if a["candidates"][0]["attribute"] == "Thickness")
    assert reading["text"] == "0.15 mm"


@pytest.mark.parametrize("signals", [{"model": .99, "edits": .1}, {"model": .99, "overruled": True},
                                     {"model": .99, "uncatalogued": True}])
def test_without_a_trained_score_risky_values_wait_for_a_person(signals):
    cfg = {"family_name": "same", "accept_threshold": .7, "review_threshold": .35}
    candidate = {"attribute": "Color", "value": "Red", "confidence": .5, "evidence": [], "_signals": signals}
    assert Calibrator(cfg).finalize([{"candidates": [candidate]}])[0]["status"] == "needs_review"


def test_without_a_trained_score_a_plain_value_is_still_accepted():
    cfg = {"family_name": "same", "accept_threshold": .7, "review_threshold": .35}
    candidate = {"attribute": "Color", "value": "Red", "confidence": .5, "evidence": [],
                 "_signals": {"model": .99, "rows": 10, "share": 1.0}}
    assert Calibrator(cfg).finalize([{"candidates": [candidate]}])[0]["status"] == "accepted"
