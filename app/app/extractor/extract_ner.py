"""Predict attribute spans with the fine-tuned Hugging Face model.

The weights are far larger than a git repository should carry, so they are not part of
this package. Everything here is therefore optional and lazy: importing this module
never loads torch, and a deployment without weights answers `available() is False`
instead of failing to boot. The hybrid falls back to the catalog rules in that case.
"""
import json
from collections import OrderedDict
from http.client import HTTPException
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .gold import ner_dir
from .train import cli_family, load_config

_STATE = OrderedDict()
MAX_CACHED_MODELS = 4
_LOCK = threading.Lock()
MODEL_FILES = ("config.json", "tokenizer.json", "model.safetensors")
COLD_START_SECONDS = float(os.environ.get("CAPSTONE_MODEL_WAIT_SECONDS") or 120)
REQUEST_SECONDS = 20
RETRY_PAUSE_SECONDS = 3
RETRY_AFTER_SECONDS = 60
MAX_CACHED_RESPONSES = 4096
_REMOTE = {}
_REMOTE_LOCK = threading.Lock()


def remote_url():
    return os.environ.get("CAPSTONE_MODEL_URL", "").strip().rstrip("/")


def on_disk(cfg):
    if "ner_path" in cfg and not cfg["ner_path"]:
        return False
    directory = ner_dir(cfg)
    return all((directory / name).is_file() for name in MODEL_FILES)


def uses_remote(cfg):
    return bool(remote_url()) and not on_disk(cfg)


def _remote():
    url = remote_url()
    with _REMOTE_LOCK:
        if _REMOTE.get("url") != url:
            _REMOTE.clear()
            _REMOTE.update(url=url, families=None, error=None, retry_at=0, responses=OrderedDict())
        return _REMOTE


def _headers(url):
    token = os.environ.get("CAPSTONE_MODEL_TOKEN")
    if not token and (urllib.parse.urlsplit(url).hostname or "").endswith(".hf.space"):
        token = os.environ.get("HF_TOKEN")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer %s" % token.strip()
    return headers


def _tls():
    if "tls" not in _REMOTE:
        context = ssl.create_default_context()
        try:
            import certifi
            context.load_verify_locations(certifi.where())
        except (ImportError, OSError):
            pass
        _REMOTE["tls"] = context
    return _REMOTE["tls"]


def _call(path, payload=None):
    state = _remote()
    if time.monotonic() < state["retry_at"]:
        return None
    request = urllib.request.Request(
        state["url"] + path, headers=_headers(state["url"]),
        data=None if payload is None else json.dumps(payload).encode("utf-8"))
    deadline = time.monotonic() + (COLD_START_SECONDS if state["error"] is None else 0)
    while True:
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_SECONDS, context=_tls()) as response:
                body = json.loads(response.read().decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("unexpected answer")
            state.update(error=None, retry_at=0)
            return body
        except urllib.error.HTTPError as problem:
            error = "HTTP %d" % problem.code
            if problem.code not in (429, 502, 503, 504):
                break
        except (OSError, HTTPException, ValueError) as problem:
            error = str(getattr(problem, "reason", problem)) or type(problem).__name__
        if time.monotonic() + RETRY_PAUSE_SECONDS > deadline:
            break
        time.sleep(RETRY_PAUSE_SECONDS)
    state.update(error=error, retry_at=time.monotonic() + RETRY_AFTER_SECONDS)
    return None


def _remote_families():
    state = _remote()
    if state["families"] is None:
        body = _call("/health")
        if body is not None and isinstance(body.get("families"), list):
            state["families"] = set(body["families"])
    return state["families"] or set()


def _remote_predict(query, cfg):
    state = _remote()
    limit = cfg.get("gold", {}).get("max_query_tokens", 128)
    key = (cfg["family_name"], limit, query)
    with _REMOTE_LOCK:
        if key in state["responses"]:
            state["responses"].move_to_end(key)
            return state["responses"][key]
    body = _call("/predict", {"query": query, "family": cfg["family_name"], "max_tokens": limit})
    if body is None or not isinstance(body.get("spans"), list):
        return None
    with _REMOTE_LOCK:
        state["responses"][key] = body
        while len(state["responses"]) > MAX_CACHED_RESPONSES:
            state["responses"].popitem(last=False)
    return body


def remote_status():
    if not remote_url():
        return None
    state = _remote()
    return {"url": state["url"], "status": "unreachable" if state["error"] else "ok",
            "detail": state["error"], "families": sorted(state["families"] or [])}


def available(family=None):
    """True when a trained model is present on disk and torch can be imported."""
    cfg = load_config(family)
    if uses_remote(cfg):
        return cfg["family_name"] in _remote_families()
    if not on_disk(cfg):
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
    cfg = load_config(family)
    if uses_remote(cfg):
        body = _remote_predict(query, cfg)
        if body is None:
            return ("The cloud model service did not answer (%s); catalog fallback was used "
                    "and the full query needs review." % (_remote()["error"] or "no answer"))
        count, limit = body.get("tokens", 0), body.get("limit", 0)
    else:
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
    cfg = load_config(family)
    if uses_remote(cfg):
        spans = (_remote_predict(query, cfg) or {}).get("spans", [])
    else:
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
