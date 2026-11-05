import json

import numpy as np
import pytest

from app.extractor import extract
from app.extractor.calibrate import FEATURES, Calibrator, typo
from app.extractor.extract_hybrid import engine
from app.extractor.train import load_config


def thickness(query):
    [found] = [a for a in extract(query)["assertions"]
               if a["candidates"][0]["attribute"] == "Thickness"]
    return found


def test_neighbouring_measurements_score_alike(monkeypatch):
    # Exercise calibration with stable model evidence without distributing checkpoint weights.
    from app.extractor import extract_ner
    monkeypatch.setattr(extract_ner, 'predict', lambda query, *args: [{
        'span': [0, query.index(' nitrile')], 'text': query[:query.index(' nitrile')],
        'attribute': 'Thickness', 'confidence': .96, 'weakest': .95}])
    five, six = thickness("5 mil nitrile gloves"), thickness("6 mil nitrile gloves")
    assert abs(five["candidates"][0]["confidence"] - six["candidates"][0]["confidence"]) < 0.05
    assert five["status"] == six["status"]


def test_a_typo_costs_by_how_much_of_the_word_it_changed():
    calibrator = engine("gloves").rules.calibrator
    base = {"model": 0.99, "weakest": 0.98, "rows": 284, "form_rows": 2300, "share": 0.12}
    scores = [calibrator.probability(dict(base, **typo(n, "nitrile"))) for n in range(3)]
    assert scores[0] > scores[1] > scores[2]
    assert scores[0] - scores[1] != scores[1] - scores[2]
    one_in_a_long_word = calibrator.probability(dict(base, **typo(1, "polyurethane")))
    assert scores[1] < one_in_a_long_word < scores[0]


def test_an_uncatalogued_value_is_scored_not_demoted():
    cfg = load_config("gloves")
    fitted = {"features": FEATURES, "mean": [0.0] * len(FEATURES),
              "scale": [1.0] * len(FEATURES), "bias": 0.0,
              "weights": [1.0 if name == "model" else 0.0 for name in FEATURES]}
    candidate = {"attribute": "Thickness", "value": 6.0, "confidence": 0.96, "evidence": [],
                 "_signals": {"model": 0.96, "uncatalogued": True}}
    [assertion] = Calibrator(cfg, fitted).finalize([{"candidates": [candidate]}])
    assert candidate["confidence"] == 0.96 and assertion["status"] == "accepted"


def test_without_a_calibration_file_the_raw_evidence_is_the_score():
    calibrator = Calibrator(load_config("gloves"))
    assert calibrator.probability({"model": 0.9, "share": 0.4}) == 0.9
    assert calibrator.probability({"share": 0.4}) == 0.4


@pytest.mark.parametrize("family, query", [("gloves", "blakc nitrle gloves 15 guage"),
                                           ("bearings", "6205-2rs shielded ball bearing")])
def test_the_rules_only_fallback_is_calibrated_too(family, query):
    result = engine(family).extract(query, use_model=False)
    assert result["engine"] == "rules" and result["assertions"]
    for assertion in result["assertions"]:
        for candidate in assertion["candidates"]:
            assert 0.0 <= candidate["confidence"] <= 1.0 and "_signals" not in candidate
        assert assertion["status"] in {"accepted", "needs_review", "rejected"}


def test_the_api_shape_is_unchanged(client, monkeypatch):
    from app import extract_api
    monkeypatch_result = engine("gloves").extract("large nitrle glove 15 guage")
    class Backend:
        def predict(self, query):
            return monkeypatch_result
    monkeypatch.setattr(extract_api, "get_backend", lambda: Backend())
    body = client.post("/api/extract", json={"query": "large nitrle glove 15 guage"}).get_json()
    assert "_signals" not in json.dumps(body)
    for assertion in body["assertions"]:
        assert set(assertion) >= {"span", "text", "op", "status", "source", "candidates"}
        assert {"attribute", "value", "confidence", "evidence"} <= set(assertion["candidates"][0])


def test_training_learns_which_evidence_predicts_a_correct_pick():
    from app.extractor.calibrate import MEASURES
    from app.extractor.train_calibrator import fit, predict

    model, overruled = FEATURES.index("model"), FEATURES.index("overruled")
    X = np.zeros((40, len(FEATURES)))
    X[:, model] = np.linspace(-3, 3, 40)
    X[::4, overruled] = 1.0
    y = ((X[:, model] > 0) & (X[:, overruled] == 0)).astype(float)
    fitted = fit(X, y, l2=1.0, max_iterations=100, tolerance=1e-6)

    assert fitted["weights"][model] > 0 > fitted["weights"][overruled]
    assert fitted["scale"][overruled] == 1.0 and "overruled" not in MEASURES
    assert predict(fitted, X[y == 1]).mean() > predict(fitted, X[y == 0]).mean()


def test_a_cross_validation_fold_with_one_outcome_does_not_stop_training():
    from app.extractor.train_calibrator import cross_validate, fold_of

    queries = ["query %d" % n for n in range(60)]
    X = np.zeros((60, len(FEATURES)))
    X[:, FEATURES.index("model")] = np.linspace(-3, 3, 60)
    held_out = fold_of(queries[0], 5)
    y = np.array([0.0 if fold_of(q, 5) == held_out else 1.0 for q in queries])
    settings = {"folds": 5, "l2": 1.0, "max_iterations": 100, "tolerance": 1e-6}
    predicted = cross_validate(X, y, queries, settings)
    assert ((0.0 <= predicted) & (predicted <= 1.0)).all()
    assert predicted[y == 0.0].max() == 1.0


@pytest.mark.parametrize("held_out, rows, message", [
    (0, 0, "held-out queries"),
    (1, 1, "examples to learn from"),
    (1, 4, "both correct and wrong"),
])
def test_too_little_data_does_not_fit_a_confidence_model(monkeypatch, held_out, rows, message):
    from app.extractor import train_calibrator
    settings = {"min_held_out_queries": 1, "min_examples": 2, "probability_clip": .001}
    monkeypatch.setattr(train_calibrator, "collect_examples",
                        lambda *args: ([({"model": .9}, 1.)] * rows, ["query"] * rows))
    with pytest.raises(train_calibrator.NotEnoughExamples, match=message):
        train_calibrator.learn(None, {"family_name": "gloves", "calibration": settings}, [("q", [])] * held_out, [], [])
