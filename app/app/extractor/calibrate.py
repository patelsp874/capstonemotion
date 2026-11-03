import argparse
import hashlib
import json
import math
import time
from functools import cache
from pathlib import Path

import numpy as np

from .gold import load_gold
from .train import derived_path, family_names, load_config

FLAGS = ("repaired", "uncatalogued", "overruled", "synonym", "boolean", "illegal", "converted")
MEASURES = ["model", "weakest", "rows", "form_rows", "share", "edits"]
FEATURES = ["has_model"] + MEASURES + list(FLAGS)


def typo(edits, text, repaired=False):
    return {"edits": edits / max(1, len(text.replace(" ", ""))), "repaired": repaired}


def status(confidence, cfg):
    return ("accepted" if confidence >= cfg["accept_threshold"]
            else "needs_review" if confidence >= cfg["review_threshold"] else "rejected")


def _logit(p, clip):
    p = min(max(p, clip), 1 - clip)
    return math.log(p / (1 - p))


def vector(signals, clip):
    model = signals.get("model")
    row = {"has_model": float(model is not None),
           "model": _logit(model, clip) if model is not None else 0.0,
           "weakest": _logit(signals.get("weakest", model), clip) if model is not None else 0.0,
           "rows": math.log1p(signals.get("rows", 0)),
           "form_rows": math.log1p(signals.get("form_rows", 0)),
           "share": signals.get("share", 0.0),
           "edits": signals.get("edits", 0.0)}
    for flag in FLAGS:
        row[flag] = float(bool(signals.get(flag)))
    return [row[name] for name in FEATURES]


def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-z))


def describe(signals):
    parts = []
    if signals.get("model") is not None:
        parts.append("model %.2f" % signals["model"])
    parts.append("%s catalog rows" % format(signals.get("rows", 0), ","))
    if signals.get("form_rows"):
        parts.append("%d%% of this form's rows" % round(100 * signals.get("share", 0.0)))
    if signals.get("edits"):
        parts.append("%d%% of letters edited" % round(100 * signals["edits"]))
    parts += [flag for flag in FLAGS if signals.get(flag)]
    return ", ".join(parts)


class Calibrator:
    def __init__(self, cfg, fitted=None):
        self.cfg = cfg
        self.clip = cfg.get("calibration", {}).get("probability_clip", 0.001)
        self.fitted = fitted
        if fitted:
            try:
                self.mean = np.asarray(fitted["mean"], dtype=float)
                self.scale = np.asarray(fitted["scale"], dtype=float)
                self.weights = np.asarray(fitted["weights"], dtype=float)
                self.bias = float(fitted["bias"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("invalid calibration parameters") from exc
            if (any(array.shape != (len(FEATURES),) or not np.isfinite(array).all()
                    for array in (self.mean, self.scale, self.weights))
                    or (self.scale <= 0).any() or not math.isfinite(self.bias)):
                raise ValueError("invalid calibration parameters: finite feature arrays and positive scales required")

    @classmethod
    def load(cls, cfg):
        relative = cfg.get("calibration", {}).get("path")
        path = derived_path(cfg, relative) if relative else None
        fitted = json.loads(path.read_text()) if path and path.exists() else None
        if fitted and (fitted.get("features") != FEATURES
                       or fitted.get("family", cfg["family_name"]) != cfg["family_name"]):
            fitted = None
        return cls(cfg, fitted)

    def probability(self, signals):
        if not self.fitted:
            return signals["model"] if signals.get("model") is not None \
                else signals.get("share", 0.0)
        x = (np.array(vector(signals, self.clip)) - self.mean) / self.scale
        return float(_sigmoid(self.bias + x @ self.weights))

    def finalize(self, assertions):
        for assertion in assertions:
            explicit_review = assertion.pop("_review_required", False)
            original_status = assertion.get("status")
            required = explicit_review
            top_had_signals = False
            for candidate in assertion["candidates"] + assertion.get("implies", []):
                signals = candidate.pop("_signals", None)
                if signals is None:
                    continue
                if candidate is assertion["candidates"][0]:
                    top_had_signals = True
                    required = required or any(signals.get(flag) for flag in ("repaired", "illegal", "overruled")) or signals.get("edits", 0) > 0
                probability = self.probability(signals)
                ceiling = candidate.pop("_confidence_ceiling", None)
                if ceiling is not None:
                    probability = min(probability, ceiling)
                candidate["confidence"] = round(probability, 3)
                candidate["evidence"].append(
                    ("confidence learned from: %s" if self.fitted
                     else "uncalibrated confidence from: %s") % describe(signals))
            # Exact reviewed values have no calibration signals. Their explicit
            # ambiguity decisions must not be recomputed from a threshold alone.
            if top_had_signals:
                assertion["status"] = status(assertion["candidates"][0]["confidence"], self.cfg)
            if (explicit_review and original_status == "needs_review") or (required and assertion.get("status") == "accepted"):
                assertion["status"] = "needs_review"
        return assertions


def fit(X, y, l2, max_iterations, tolerance):
    measured = np.array([name in MEASURES for name in FEATURES])
    mean = np.where(measured, X.mean(0), 0.0)
    scale = np.where(measured, X.std(0), 1.0)
    scale[scale == 0] = 1.0
    Z = np.hstack([np.ones((len(X), 1)), (X - mean) / scale])
    penalty = np.full(Z.shape[1], l2)
    penalty[0] = 0.0
    w = np.zeros(Z.shape[1])
    for _ in range(max_iterations):
        p = _sigmoid(Z @ w)
        gradient = Z.T @ (p - y) + penalty * w
        hessian = (Z.T * (p * (1 - p))) @ Z + np.diag(penalty)
        step = np.linalg.solve(hessian, gradient)
        w -= step
        if np.abs(step).max() < tolerance:
            break
    return {"mean": mean.tolist(), "scale": scale.tolist(), "bias": float(w[0]),
            "weights": w[1:].tolist()}


def _predict(fitted, X):
    Z = (X - np.array(fitted["mean"])) / np.array(fitted["scale"])
    return _sigmoid(fitted["bias"] + Z @ np.array(fitted["weights"]))


def _scores(p, y, clip):
    p = np.clip(p, clip, 1 - clip)
    return {"brier": round(float(np.mean((p - y) ** 2)), 4),
            "log_loss": round(float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), 4)}


def _fold(query, folds):
    return int(hashlib.sha1(query.lower().encode()).hexdigest(), 16) % folds


def _gold_attribute(engine, label):
    if label == engine.brand_role:
        return engine.brand_attribute
    return engine.rules.dict.get(label, label)


@cache
def _words(name):
    from .rules import NLP
    return frozenset(t.lemma_.lower() for t in NLP(name.replace("_", " "))
                     if t.is_alpha and not t.is_stop and t.lower_ != "attr")


def _names(engine):
    names = {}
    pairs = list(engine.rules.dict.items()) + [(a, a) for a in engine.rules.model["attributes"]]
    for header, attribute in pairs + [(engine.brand_role, engine.brand_attribute)]:
        names.setdefault(engine.rules.dict.get(attribute, attribute), set()).add(_words(header))
    return names


def _known_attributes(engine):
    return ({engine.rules.dict.get(a, a) for a in engine.rules.model["attributes"]}
            | {engine.brand_attribute})


def examples(engine, query, spans, labels, use_model):
    result = engine.extract(query, use_model=use_model, calibrated=False)
    names, known = _names(engine), _known_attributes(engine)

    def same(attribute, label):
        return (attribute == _gold_attribute(engine, label)
                or _words(label) in names.get(attribute, ()))

    annotated = {a for a in known if any(same(a, label) for label in labels
                                         if _gold_attribute(engine, label) in known)}
    rows = []
    for assertion in result["assertions"]:
        start, end = assertion["span"]
        named = [label for s, e, label in spans if s < end and start < e]
        truth = [label for label in named if _gold_attribute(engine, label) in known]
        if named and not truth:
            continue
        for candidate in assertion["candidates"]:
            if not truth and candidate["attribute"] not in annotated:
                continue
            if "_signals" in candidate:
                correct = any(same(candidate["attribute"], label) for label in truth)
                rows.append((candidate["_signals"], float(correct)))
    return rows


def main(family, gold_path=None):
    from .extract_hybrid import Engine
    cfg = load_config(family)
    if gold_path:
        cfg = dict(cfg, gold=dict(cfg["gold"], path=str(Path(gold_path).resolve())))
    settings = cfg["calibration"]
    started = time.perf_counter()
    data, labels = load_gold(cfg)
    engine = Engine(cfg["family_name"])
    held_out = data.get(cfg["gold"]["dev_split"], [])
    every = held_out + data.get(cfg["gold"]["train_split"], [])

    rows, groups = [], []
    for queries, use_model in ((held_out, True), (every, False)):
        for query, spans in queries:
            found = examples(engine, query, spans, labels, use_model)
            rows += found
            groups += [query] * len(found)
    if not rows:
        raise SystemExit("no assertions to learn from for %s" % cfg["family_name"])

    clip = settings["probability_clip"]
    X = np.array([vector(signals, clip) for signals, _ in rows])
    y = np.array([label for _, label in rows])
    raw = np.array([Calibrator(cfg).probability(signals) for signals, _ in rows])
    options = (settings["l2"], settings["max_iterations"], settings["tolerance"])

    folds = np.array([_fold(q, settings["folds"]) for q in groups])
    held = np.zeros(len(y))
    for k in range(settings["folds"]):
        test = folds == k
        if test.any() and (~test).any():
            held[test] = _predict(fit(X[~test], y[~test], *options), X[test])

    fitted = fit(X, y, *options)
    fitted.update(features=FEATURES, family=cfg["family_name"],
                  examples=len(y), correct=int(y.sum()),
                  held_out_queries=len(held_out), all_queries=len(every),
                  cross_validated={"uncalibrated": _scores(raw, y, clip),
                                   "calibrated": _scores(held, y, clip)})
    path = derived_path(cfg, settings["path"])
    path.write_text(json.dumps(fitted, indent=2) + "\n")

    print("%s: %d examples (%d correct) from %d queries | %.1f s"
          % (cfg["family_name"], len(y), y.sum(), len(set(groups)),
             time.perf_counter() - started))
    for name, scores in fitted["cross_validated"].items():
        print("  %-13s brier %.4f  log-loss %.4f" % (name, scores["brier"], scores["log_loss"]))
    for name, weight in sorted(zip(FEATURES, fitted["weights"]), key=lambda f: -abs(f[1])):
        print("  %-20s %+.3f" % (name, weight))
    print("wrote %s" % path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--family", action="append", choices=family_names())
    parser.add_argument("--gold")
    args = parser.parse_args()
    for name in args.family or family_names():
        main(name, args.gold)
