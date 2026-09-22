"""Predict attribute spans with the fine-tuned Hugging Face model.

The weights are far larger than a git repository should carry, so they are not part of
this package. Everything here is therefore optional and lazy: importing this module
never loads torch, and a deployment without weights answers `available() is False`
instead of failing to boot. The hybrid falls back to the catalog rules in that case.
"""
import json
import sys
import time

from .gold import NER_DIR
from .train import load_config

CFG = load_config()
LOAD_SECONDS = 0.0

_STATE = {}


def available():
    """True when a trained model is present on disk and torch can be imported."""
    if not (NER_DIR / "config.json").exists():
        return False
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    return True


def _load():
    """Load once, on first prediction, so import stays cheap and torch stays optional."""
    if _STATE:
        return _STATE
    if not available():
        raise RuntimeError(
            "No trained model at %s. Train one with:\n"
            "    python -m app.extractor.train_ner" % NER_DIR)
    global LOAD_SECONDS
    started = time.perf_counter()
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    model = AutoModelForTokenClassification.from_pretrained(NER_DIR)
    model.eval()
    _STATE.update(torch=torch, tokenizer=AutoTokenizer.from_pretrained(NER_DIR),
                  model=model,
                  id2tag={int(i): t for i, t in model.config.id2label.items()})
    LOAD_SECONDS = time.perf_counter() - started
    return _STATE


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


def predict(query, min_confidence=0.0):
    """[{span, text, attribute, confidence}] -- empty when no model is deployed."""
    if not available():
        return []
    state = _load()
    with state["torch"].no_grad():
        batch = state["tokenizer"](
            query, truncation=True, max_length=CFG["gold"]["max_query_tokens"],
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
                    "attribute": span["attribute"], "confidence": round(confidence, 3)})
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('usage: python -m app.extractor.extract_ner "black nitrile gloves"')
    text = " ".join(sys.argv[1:])
    print(json.dumps({"query": text, "model_available": available(),
                      "spans": predict(text)}, indent=2))
