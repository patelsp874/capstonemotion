import argparse
import hashlib
import json
from functools import cache
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss

from .calibrate import FEATURES, MEASURES, Calibrator, feature_values
from .extract_hybrid import Engine
from .gold import load_gold
from .rules import NLP
from .train import derived_path, family_names, load_config


def fit(X, y, l2, max_iterations, tolerance):
    measured = np.array([name in MEASURES for name in FEATURES])
    mean = np.where(measured, X.mean(0), 0.0)
    scale = np.where(measured, X.std(0), 1.0)
    scale[scale == 0] = 1.0
    model = LogisticRegression(C=1 / l2, max_iter=max_iterations, tol=tolerance)
    model.fit((X - mean) / scale, y)
    return {"mean": mean.tolist(), "scale": scale.tolist(),
            "bias": float(model.intercept_[0]), "weights": model.coef_[0].tolist()}


def predict(fitted, X):
    standardized = (X - np.array(fitted["mean"])) / np.array(fitted["scale"])
    log_odds = fitted["bias"] + standardized @ np.array(fitted["weights"])
    return 1 / (1 + np.exp(-log_odds))


def errors(predicted, y, clip):
    predicted = np.clip(predicted, clip, 1 - clip)
    return {"brier": round(float(brier_score_loss(y, predicted)), 4),
            "log_loss": round(float(log_loss(y, predicted, labels=[0.0, 1.0])), 4)}


def fold_of(query, folds):
    return int(hashlib.sha1(query.lower().encode()).hexdigest(), 16) % folds


def cross_validate(X, y, queries, settings):
    options = (settings["l2"], settings["max_iterations"], settings["tolerance"])
    folds = np.array([fold_of(query, settings["folds"]) for query in queries])
    predicted = np.zeros(len(y))
    for fold in range(settings["folds"]):
        test = folds == fold
        if not test.any() or test.all():
            continue
        if len(set(y[~test])) < 2:
            predicted[test] = y[~test].mean()
        else:
            predicted[test] = predict(fit(X[~test], y[~test], *options), X[test])
    return predicted


def attribute_of_label(engine, label):
    if label == engine.brand_role:
        return engine.brand_attribute
    return engine.rules.dict.get(label, label)


@cache
def content_words(name):
    return frozenset(token.lemma_.lower() for token in NLP(name.replace("_", " "))
                     if token.is_alpha and not token.is_stop and token.lower_ != "attr")


def names_of_attributes(engine):
    names = {}
    pairs = list(engine.rules.dict.items()) + [(a, a) for a in engine.rules.model["attributes"]]
    for header, attribute in pairs + [(engine.brand_role, engine.brand_attribute)]:
        names.setdefault(engine.rules.dict.get(attribute, attribute), set()).add(content_words(header))
    return names


def known_attributes(engine):
    catalog = {engine.rules.dict.get(a, a) for a in engine.rules.model["attributes"]}
    return catalog | {engine.brand_attribute}


def labelled_examples(engine, query, spans, labels, use_model):
    names, known = names_of_attributes(engine), known_attributes(engine)

    def is_same(attribute, label):
        return (attribute == attribute_of_label(engine, label)
                or content_words(label) in names.get(attribute, ()))

    usable_labels = [label for label in labels if attribute_of_label(engine, label) in known]
    annotated = {a for a in known if any(is_same(a, label) for label in usable_labels)}
    result = engine.extract(query, use_model=use_model, calibrated=False)
    rows = []
    for assertion in result["assertions"]:
        start, end = assertion["span"]
        overlapping = [label for s, e, label in spans if s < end and start < e]
        truth = [label for label in overlapping if attribute_of_label(engine, label) in known]
        if overlapping and not truth:
            continue
        for candidate in assertion["candidates"]:
            if not truth and candidate["attribute"] not in annotated:
                continue
            if "_signals" in candidate:
                correct = any(is_same(candidate["attribute"], label) for label in truth)
                rows.append((candidate["_signals"], float(correct)))
    return rows


class NotEnoughExamples(ValueError):
    pass


def collect_examples(engine, held_out, every, labels):
    rows, queries = [], []
    for split, use_model in ((held_out, True), (every, False)):
        for query, spans in split:
            found = labelled_examples(engine, query, spans, labels, use_model)
            rows += found
            queries += [query] * len(found)
    return rows, queries


def learn(engine, cfg, held_out, every, labels):
    settings = cfg["calibration"]
    clip = settings["probability_clip"]
    name = cfg["family_name"]
    if len(held_out) < settings["min_held_out_queries"]:
        raise NotEnoughExamples("%s has %d held-out queries and needs %d"
                                % (name, len(held_out), settings["min_held_out_queries"]))
    rows, queries = collect_examples(engine, held_out, every, labels)
    if len(rows) < settings["min_examples"]:
        raise NotEnoughExamples("%s has %d examples to learn from and needs %d"
                                % (name, len(rows), settings["min_examples"]))
    X = np.array([feature_values(signals, clip) for signals, _ in rows])
    y = np.array([correct for _, correct in rows])
    if len(set(y)) < 2:
        raise NotEnoughExamples("%s needs both correct and wrong examples to learn from" % name)
    uncalibrated = [Calibrator(cfg).probability(signals) for signals, _ in rows]
    fitted = fit(X, y, settings["l2"], settings["max_iterations"], settings["tolerance"])
    fitted.update(features=FEATURES, family=name,
                  examples=len(y), correct=int(y.sum()),
                  held_out_queries=len(held_out), all_queries=len(every),
                  cross_validated={"uncalibrated": errors(uncalibrated, y, clip),
                                   "calibrated": errors(cross_validate(X, y, queries, settings), y, clip)})
    return fitted


def main(family, gold_path=None):
    cfg = load_config(family)
    if gold_path:
        cfg = dict(cfg, gold=dict(cfg["gold"], path=str(Path(gold_path).resolve())))
    data, labels = load_gold(cfg)
    held_out = data.get(cfg["gold"]["dev_split"], [])
    every = held_out + data.get(cfg["gold"]["train_split"], [])
    try:
        fitted = learn(Engine(cfg["family_name"]), cfg, held_out, every, labels)
    except NotEnoughExamples as exc:
        raise SystemExit(str(exc))
    path = derived_path(cfg, cfg["calibration"]["path"])
    path.write_text(json.dumps(fitted, indent=2) + "\n", encoding="utf-8")

    print("%s: %d examples, %d correct" % (cfg["family_name"], fitted["examples"], fitted["correct"]))
    print("error before and after: %s" % fitted["cross_validated"])
    for name, weight in sorted(zip(FEATURES, fitted["weights"]), key=lambda pair: -abs(pair[1])):
        print("  %-20s %+.3f" % (name, weight))
    print("wrote %s" % path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--family", action="append", choices=family_names())
    parser.add_argument("--gold")
    args = parser.parse_args()
    for name in args.family or family_names():
        main(name, args.gold)
