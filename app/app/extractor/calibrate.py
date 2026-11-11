import json
import math

import numpy as np

from .train import derived_path

FLAGS = ("repaired", "uncatalogued", "overruled", "synonym", "boolean", "illegal", "converted")
MEASURES = ["model", "weakest", "rows", "form_rows", "share", "edits"]
FEATURES = ["has_model"] + MEASURES + list(FLAGS)


def typo(edits, text, repaired=False):
    letters = len(text.replace(" ", ""))
    return {"edits": edits / max(1, letters), "repaired": repaired}


def status(confidence, cfg):
    if confidence >= cfg["accept_threshold"]:
        return "accepted"
    if confidence >= cfg["review_threshold"]:
        return "needs_review"
    return "rejected"


def was_corrected(signals):
    return bool(signals.get("repaired")) or signals.get("edits", 0.0) > 0


def needs_a_trained_score(signals):
    return was_corrected(signals) or bool(signals.get("overruled") or signals.get("uncatalogued"))


def log_odds(probability, clip):
    probability = min(max(probability, clip), 1 - clip)
    return math.log(probability / (1 - probability))


def feature_values(signals, clip):
    model = signals.get("model")
    has_model = model is not None
    values = {
        "has_model": float(has_model),
        "model": log_odds(model, clip) if has_model else 0.0,
        "weakest": log_odds(signals.get("weakest", model), clip) if has_model else 0.0,
        "rows": math.log1p(signals.get("rows", 0)),
        "form_rows": math.log1p(signals.get("form_rows", 0)),
        "share": signals.get("share", 0.0),
        "edits": signals.get("edits", 0.0),
    }
    for flag in FLAGS:
        values[flag] = float(bool(signals.get(flag)))
    return [values[name] for name in FEATURES]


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


def read_parameters(fitted):
    try:
        mean, scale, weights = (np.asarray(fitted[name], dtype=float)
                                for name in ("mean", "scale", "weights"))
        bias = float(fitted["bias"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid calibration parameters") from exc
    valid_arrays = all(array.shape == (len(FEATURES),) and np.isfinite(array).all()
                       for array in (mean, scale, weights))
    if not valid_arrays or (scale <= 0).any() or not math.isfinite(bias):
        raise ValueError("invalid calibration parameters")
    return mean, scale, weights, bias


class Calibrator:
    def __init__(self, cfg, fitted=None):
        self.cfg = cfg
        self.clip = cfg.get("calibration", {}).get("probability_clip", 0.001)
        self.fitted = fitted
        if fitted:
            self.mean, self.scale, self.weights, self.bias = read_parameters(fitted)

    @classmethod
    def load(cls, cfg):
        relative = cfg.get("calibration", {}).get("path")
        path = derived_path(cfg, relative) if relative else None
        fitted = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else None
        if fitted and (fitted.get("features") != FEATURES
                       or fitted.get("family", cfg["family_name"]) != cfg["family_name"]):
            fitted = None
        return cls(cfg, fitted)

    def probability(self, signals):
        if not self.fitted:
            model = signals.get("model")
            return model if model is not None else signals.get("share", 0.0)
        standardized = (np.array(feature_values(signals, self.clip)) - self.mean) / self.scale
        log_odds_of_correct = self.bias + standardized @ self.weights
        return float(1 / (1 + np.exp(-log_odds_of_correct)))

    def score_candidate(self, candidate):
        signals = candidate.pop("_signals")
        probability = self.probability(signals)
        ceiling = candidate.pop("_confidence_ceiling", None)
        if ceiling is not None:
            probability = min(probability, ceiling)
        candidate["confidence"] = round(probability, 3)
        label = "confidence learned from" if self.fitted else "uncalibrated confidence from"
        candidate["evidence"].append("%s: %s" % (label, describe(signals)))

    def finalize(self, assertions):
        for assertion in assertions:
            review_required = assertion.pop("_review_required", False)
            was_in_review = assertion.get("status") == "needs_review"
            top = assertion["candidates"][0]
            top_signals = top.get("_signals")
            for candidate in assertion["candidates"] + assertion.get("implies", []):
                if "_signals" in candidate:
                    self.score_candidate(candidate)
            if top_signals is not None:
                assertion["status"] = status(top["confidence"], self.cfg)
                if assertion["status"] == "rejected" and was_corrected(top_signals):
                    assertion["status"] = "needs_review"
                if assertion["status"] == "accepted" and not self.fitted and needs_a_trained_score(top_signals):
                    assertion["status"] = "needs_review"
            if review_required and (was_in_review or assertion.get("status") == "accepted"):
                assertion["status"] = "needs_review"
        return assertions
