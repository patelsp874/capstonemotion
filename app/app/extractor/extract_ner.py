"""Predict attribute spans with the fine-tuned Hugging Face model.

The weights are far larger than a git repository should carry, so they are not part of
this package. Everything here is therefore optional and lazy: importing this module
never loads torch, and a deployment without weights answers `available() is False`
instead of failing to boot. The hybrid falls back to the catalog rules in that case.
"""
import json
from collections import OrderedDict
import sys
import threading

from .gold import ner_dir
from .train import cli_family, load_config

_STATE = OrderedDict()
MAX_CACHED_MODELS = 4
_LOCK = threading.Lock()


def available(family=None):
    """True when a trained model is present on disk and torch can be imported."""
    cfg = load_config(family)
    if "ner_path" in cfg and not cfg["ner_path"]:
        return False
    directory = ner_dir(cfg)
    if not all((directory / name).is_file() for name in
               ("config.json", "tokenizer.json", "model.safetensors")):
        return False
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


def _load(family):
    """Load once, on first prediction, so import stays cheap and torch stays optional."""
    cfg = load_config(family)
    name = str(ner_dir(cfg).resolve())
    with _LOCK:
        if name not in _STATE:
            _STATE[name] = _read(cfg)
        _STATE.move_to_end(name)
        result = _STATE[name]
        while len(_STATE) > MAX_CACHED_MODELS:
            _STATE.popitem(last=False)
        return result


def _read(cfg):
    name, directory = cfg["family_name"], ner_dir(cfg)
    if not available(name):
        raise RuntimeError(
            "No trained model at %s. Train one with:\n"
            "    python -m app.extractor.train_ner --family %s" % (directory, name))
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    model = AutoModelForTokenClassification.from_pretrained(directory, local_files_only=True)
    model.eval()
    return {"torch": torch, "tokenizer": AutoTokenizer.from_pretrained(directory, local_files_only=True),
            "model": model,
            "max_tokens": cfg.get("gold", {}).get("max_query_tokens", 128),
            "id2tag": {int(i): t for i, t in model.config.id2label.items()}}


def _runs(offsets, tags, probs, best):
    """Contiguous BIO runs, merged."""
    spans, current = [], None
    for index, (start, end) in enumerate(offsets):
        if start == end:
            continue
        tag = tags[best[index]]
        if tag == "O":
            current = None
            continue
        prefix, label = tag.split("-", 1)
        score = probs[index, best[index]].item()
        if prefix == "B" or current is None or current["attribute"] != label:
            current = {"span": [start, end], "attribute": label, "scores": [score]}
            spans.append(current)
        else:
            current["span"][1] = end
            current["scores"].append(score)
    return spans


def input_warning(query, family=None):
    """Explain a query that cannot fit the model, rather than accepting a prefix."""
    if not available(family):
        return None
    state = _load(family)
    limit = state["max_tokens"] or state["tokenizer"].model_max_length
    count = len(state["tokenizer"](query, truncation=False)["input_ids"])
    if count > limit:
        return ("Query has %d model tokens, exceeding the DistilBERT limit of %d; "
                "catalog fallback was used and the full query needs review." % (count, limit))
    return None


def predict(query, family=None, min_confidence=0.0):
    """[{span, text, attribute, confidence}] -- empty when no model is deployed."""
    if not available(family) or input_warning(query, family):
        return []
    state = _load(family)
    with state["torch"].no_grad():
        batch = state["tokenizer"](
            query, truncation=True, max_length=state["max_tokens"],
            return_offsets_mapping=True, return_tensors="pt")
        offsets = batch.pop("offset_mapping")[0].tolist()
        probs = state["model"](**batch).logits[0].softmax(-1)
        best = probs.argmax(-1).tolist()
        spans = _runs(offsets, state["id2tag"], probs, best)

    out = []
    for span in spans:
        confidence = sum(span["scores"]) / len(span["scores"])
        if confidence < min_confidence:
            continue
        start, end = span["span"]
        out.append({"span": [start, end], "text": query[start:end],
                    "attribute": span["attribute"], "confidence": round(confidence, 3),
                    "weakest": round(min(span["scores"]), 3)})
    return out


if __name__ == "__main__":
    families, args = cli_family(sys.argv[1:])
    if not args:
        sys.exit('usage: python -m app.extractor.extract_ner [--family NAME] "black nitrile gloves"')
    text = " ".join(args)
    print(json.dumps({"query": text, "family": families[0],
                      "model_available": available(families[0]),
                      "spans": predict(text, families[0])}, indent=2))
