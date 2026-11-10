import hmac
import os
import threading

import torch
from flask import Flask, abort, jsonify, request
from huggingface_hub import snapshot_download
from transformers import AutoModelForTokenClassification, AutoTokenizer

REPO = os.environ.get("WEIGHTS_REPO", "debugbeagle/attributeextractor-weights")
FAMILIES = [name for name in os.environ.get("FAMILIES", "gloves,bearings").split(",") if name]
WEIGHTS_DIR = os.environ.get("WEIGHTS_DIR")
TOKEN = os.environ.get("MODEL_TOKEN")

app = Flask(__name__)
models = {}
lock = threading.Lock()


def load():
    folder = WEIGHTS_DIR or snapshot_download(REPO, allow_patterns=["%s/ner/*" % name for name in FAMILIES],
                                              ignore_patterns=["*.onnx"])
    for name in FAMILIES:
        directory = os.path.join(folder, name, "ner")
        model = AutoModelForTokenClassification.from_pretrained(directory)
        model.eval()
        models[name] = {"model": model, "tokenizer": AutoTokenizer.from_pretrained(directory),
                        "id2tag": {int(i): tag for i, tag in model.config.id2label.items()}}


def runs(offsets, tags, probs, best):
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


@app.before_request
def authorize():
    if TOKEN and request.path != "/health" and not hmac.compare_digest(
            request.headers.get("Authorization", ""), "Bearer %s" % TOKEN):
        abort(401)


@app.get("/health")
def health():
    return jsonify({"families": sorted(models)})


@app.post("/predict")
def predict():
    body = request.get_json(silent=True) or {}
    query, family = body.get("query"), body.get("family")
    if not isinstance(query, str) or family not in models:
        abort(400)
    state = models[family]
    limit = body.get("max_tokens") or state["tokenizer"].model_max_length
    count = len(state["tokenizer"](query, truncation=False)["input_ids"])
    if count > limit:
        return jsonify({"tokens": count, "limit": limit, "spans": []})
    with lock, torch.no_grad():
        batch = state["tokenizer"](query, truncation=True, max_length=limit,
                                   return_offsets_mapping=True, return_tensors="pt")
        offsets = batch.pop("offset_mapping")[0].tolist()
        probs = state["model"](**batch).logits[0].softmax(-1)
        spans = runs(offsets, state["id2tag"], probs, probs.argmax(-1).tolist())
    return jsonify({"tokens": count, "limit": limit, "spans": spans})


load()
