"""Query-only category routing and category-specific span classifiers."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from sklearn.feature_extraction import DictVectorizer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline

from .workbooks import TOKEN, query_key, value_key


class SpanAlignmentError(ValueError):
    """A reviewed character span cannot be represented by the token model."""


def token_features(tokens, index):
    text = tokens[index].group()
    lower = text.casefold()
    previous = tokens[index - 1].group().casefold() if index else "<START>"
    before = tokens[index - 2].group().casefold() if index > 1 else "<START>"
    following = tokens[index + 1].group().casefold() if index + 1 < len(tokens) else "<END>"
    after = tokens[index + 2].group().casefold() if index + 2 < len(tokens) else "<END>"
    return {"word": lower, "prefix2": lower[:2], "prefix3": lower[:3],
            "suffix2": lower[-2:], "suffix3": lower[-3:],
            "previous": previous, "before": before, "next": following, "after": after,
            "has_digit": bool(re.search(r"\d", text)), "all_digit": text.isdigit(),
            "has_hyphen": "-" in text, "has_slash": "/" in text,
            "shape": re.sub(r"[A-Z]", "A", re.sub(r"[a-z]", "a", re.sub(r"\d", "0", text)))[:12],
            "position": "first" if index == 0 else "last" if index == len(tokens) - 1 else "middle"}


def label_id(label):
    return label["role"] + ("::" + label["attribute"] if label["role"] == "ATTRIBUTE" else "")


def labeled_tokens(example):
    query = example["query"]
    tokens = list(TOKEN.finditer(query))
    tags = ["O"] * len(tokens)
    for label in example["labels"]:
        included = [i for i, token in enumerate(tokens)
                    if token.start() < label["end"] and label["start"] < token.end()]
        if not included or tokens[included[0]].start() != label["start"] or tokens[included[-1]].end() != label["end"]:
            raise SpanAlignmentError(f"Custom span {label['text']!r} in {query!r} does not align with tokenizer")
        if any(tags[i] != "O" for i in included):
            raise ValueError(f"Overlapping training spans in {query!r}")
        identity = label_id(label)
        for offset, i in enumerate(included):
            tags[i] = ("B::" if offset == 0 else "I::") + identity
    return tokens, tags


def make_router():
    return make_pipeline(TfidfVectorizer(analyzer="char", ngram_range=(2, 5), sublinear_tf=True),
                         LogisticRegression(max_iter=2000, class_weight="balanced"))


def fit_models(examples):
    categories = sorted({example["category"] for example in examples})
    if len(categories) < 2:
        raise ValueError("Category routing needs reviewed queries from at least two product categories")
    if min(Counter(example["category"] for example in examples).values()) < 2:
        raise ValueError("Each product category needs at least two distinct reviewed queries")
    router = make_router()
    router.fit([example["query"] for example in examples], [example["category"] for example in examples])
    models, lookups, counts = {}, {}, {}
    for category in categories:
        rows = [example for example in examples if example["category"] == category]
        features, targets = [], []
        lookup = defaultdict(lambda: defaultdict(set))
        skipped = []
        for example in rows:
            for label in example["labels"]:
                lookup[label_id(label)][value_key(label["text"])].add(
                    (label["normalized_value"], label["request_type"]))
            try:
                tokens, tags = labeled_tokens(example)
            except SpanAlignmentError:
                skipped.append(example["source"])
                continue
            features.extend(token_features(tokens, index) for index in range(len(tokens)))
            targets.extend(tags)
        if len(set(targets)) >= 2 and any(tag != "O" for tag in targets):
            vectorizer = DictVectorizer()
            matrix = vectorizer.fit_transform(features)
            classifier = LogisticRegression(max_iter=2000, class_weight="balanced")
            classifier.fit(matrix, targets)
            models[category] = (vectorizer, classifier)
        lookups[category] = {identity: {surface: sorted(values, key=str) for surface, values in surfaces.items()}
                             for identity, surfaces in lookup.items()}
        counts[category] = {"queries": len(rows), "span_labels": sum(len(r["labels"]) for r in rows),
                            "model_ready": category in models, "token_tags": dict(Counter(targets)),
                            "span_model_queries": len(rows) - len(skipped),
                            "span_model_skipped_queries": skipped}
    return router, models, lookups, counts


def classify(router, query, ambiguous_queries=None, threshold=0.55, margin=0.10):
    if query_key(query) in (ambiguous_queries or []):
        return {"category": None, "reason": "same reviewed query occurs in multiple categories",
                "scores": {}}
    probabilities = router.predict_proba([query])[0]
    scores = {str(category): round(float(score), 4)
              for category, score in zip(router.classes_, probabilities)}
    ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
    winner, score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if score < threshold or score - runner_up < margin:
        return {"category": None, "reason": "category confidence or margin too low", "scores": scores}
    return {"category": winner, "reason": "model prediction", "scores": scores}


def decode_tags(tokens, tags, confidences, minimum):
    spans, active = [], None
    for index, (tag, confidence) in enumerate(zip(tags, confidences)):
        if tag == "O" or confidence < minimum:
            active = None
            continue
        prefix, identity = tag.split("::", 1)
        if prefix == "I" and active is not None and active["identity"] == identity:
            active["end"] = tokens[index].end()
            active["confidence"] = min(active["confidence"], confidence)
        else:
            active = {"start": tokens[index].start(), "end": tokens[index].end(),
                      "identity": identity, "confidence": confidence}
            spans.append(active)
    return spans


def exclusion_cue(query, start, end):
    before = query[max(0, start - 20):start].casefold()
    after = query[end:end + 20].casefold()
    surface = query[start:end].casefold()
    return bool(re.search(r"(?:^|\b)(?:non|no|without|not|exclude|excluding)\s+$", before)
                or re.match(r"^\s*(?:-|\s)free\b", after)
                or re.match(r"^(?:non[-\s]+|no\s+|without\s+)", surface)
                or re.search(r"(?:-|\s)free$", surface))


def request_cue(query, start, end):
    if exclusion_cue(query, start, end):
        return "Excluded"
    before = query[max(0, start - 24):start].casefold().strip()
    surface = query[start:end].casefold().strip()
    for marker, request in [(">=", "At least"), ("<=", "At most"),
                            (">", "More than"), ("<", "Less than")]:
        if surface.startswith(marker):
            return request
    for request, before_pattern, surface_pattern in [
        ("At least", r"(?:at least|minimum|min|>=)\s*$", r"^(?:at least\b|minimum\b|min\b|>=)"),
        ("At most", r"(?:at most|maximum|max|<=)\s*$", r"^(?:at most\b|maximum\b|max\b|<=)"),
        ("More than", r"(?:more than|greater than|over|>)\s*$", r"^(?:more than\b|greater than\b|over\b|>)"),
        ("Less than", r"(?:less than|under|<)\s*$", r"^(?:less than\b|under\b|<)"),
        ("Between", r"between\s*$", r"^between\b"),
    ]:
        if re.search(before_pattern, before) or re.match(surface_pattern, surface):
            return request
    return "Wanted"


def extract(model, lookup, query, minimum=0.65, value_aliases=None):
    if model is None:
        return [], [{"reason": "no span model trained for this category"}]
    vectorizer, classifier = model
    tokens = list(TOKEN.finditer(query))
    if not tokens:
        return [], []
    matrix = vectorizer.transform([token_features(tokens, i) for i in range(len(tokens))])
    probabilities = classifier.predict_proba(matrix)
    winners = probabilities.argmax(axis=1)
    tags = [str(classifier.classes_[index]) for index in winners]
    confidence = [float(probabilities[i, index]) for i, index in enumerate(winners)]
    attributes, review = [], []
    for span in decode_tags(tokens, tags, confidence, minimum):
        identity = span["identity"]
        role, _, attribute = identity.partition("::")
        text = query[span["start"]:span["end"]]
        values = lookup.get(identity, {}).get(value_key(text), [])
        entry = {"start": span["start"], "end": span["end"], "text": text,
                 "role": role, "attribute": attribute or None,
                 "confidence": round(span["confidence"], 4)}
        requested = request_cue(query, span["start"], span["end"]) if role == "ATTRIBUTE" else "Wanted"
        if len(values) > 1:
            matching = [value for value in values if value[1] == requested]
            if len(matching) == 1 and len({value[0] for value in values}) == 1:
                values = matching
        if len(values) == 1:
            normalized, request = values[0]
            if role == "ATTRIBUTE" and request != requested:
                entry["reason"] = "request wording conflicts with reviewed request type"
                review.append(entry)
            else:
                entry.update({"normalized_value": normalized or text, "request_type": request,
                              "normalization": "reviewed training example" if normalized else "surface text"})
                attributes.append(entry)
        elif not values and role == "ATTRIBUTE" and (value_aliases or {}).get(attribute, {}).get(value_key(text)):
            canonical = value_aliases[attribute][value_key(text)]
            entry.update({"normalized_value": canonical, "request_type": requested,
                          "normalization": "approved dictionary alias"})
            attributes.append(entry)
        elif role == "PART_NUMBER" and re.search(r"\d", text) and not values:
            entry.update({"normalized_value": text, "request_type": "Wanted",
                          "normalization": "literal part number"})
            attributes.append(entry)
        elif (role == "PACK_QUANTITY" and not values
              and len(re.findall(r"\d+(?:[.,]\d+)?", text)) == 1
              and re.search(r"\b(?:box|pack|case|count|ct|qty|quantity)\b",
                            query[max(0, span["start"] - 15):span["end"] + 15], re.IGNORECASE)):
            entry.update({"normalized_value": re.findall(r"\d+(?:[.,]\d+)?", text)[0].replace(",", ""),
                          "request_type": "Wanted", "normalization": "single quantity in phrase"})
            attributes.append(entry)
        else:
            entry["reason"] = "conflicting reviewed values" if values else "no reviewed normalization for this wording"
            review.append(entry)
    return attributes, review


def evaluate(router, models, lookups, examples, ambiguous_queries, category_threshold, token_threshold,
             value_aliases=None):
    category_total = category_right = 0
    detection = defaultdict(Counter)
    accepted = defaultdict(Counter)
    normalized = defaultdict(Counter)
    per_attribute_detection = defaultdict(Counter)
    per_attribute = defaultdict(Counter)

    def tally(counter, predicted, truth):
        counter["true_positive"] += len(predicted & truth)
        counter["false_positive"] += len(predicted - truth)
        counter["false_negative"] += len(truth - predicted)

    for example in examples:
        route = classify(router, example["query"], ambiguous_queries, category_threshold)
        category_total += 1
        category_right += route["category"] == example["category"]
        category = example["category"]
        if route["category"]:
            chosen = route["category"]
            found, review = extract(models.get(chosen), lookups[chosen], example["query"], token_threshold,
                                    (value_aliases or {}).get(chosen, {}))
        else:
            found, review = [], []
        def basic(item, owner):
            return (item["start"], item["end"], item["role"], item["attribute"], owner)

        def full(item, owner):
            return (*basic(item, owner), item.get("normalized_value") or item["text"], item["request_type"])
        truth_basic = {basic(item, category) for item in example["labels"]}
        detected_basic = {basic(item, route["category"]) for item in found + review if "start" in item}
        accepted_basic = {basic(item, route["category"]) for item in found}
        truth_full = {full(item, category) for item in example["labels"] if item.get("normalized_value") is not None}
        unscorable = {basic(item, category) for item in example["labels"] if item.get("normalized_value") is None}
        accepted_full = {full(item, route["category"]) for item in found if basic(item, route["category"]) not in unscorable}
        tally(detection[category], detected_basic, truth_basic)
        tally(accepted[category], accepted_basic, truth_basic)
        tally(normalized[category], accepted_full, truth_full)
        for span in detected_basic & truth_basic:
            per_attribute_detection[(category, span[3] or span[2])]["true_positive"] += 1
        for span in detected_basic - truth_basic:
            per_attribute_detection[(category, span[3] or span[2])]["false_positive"] += 1
        for span in truth_basic - detected_basic:
            per_attribute_detection[(category, span[3] or span[2])]["false_negative"] += 1
        for span in accepted_full & truth_full:
            per_attribute[(category, span[3] or span[2])]["true_positive"] += 1
        for span in accepted_full - truth_full:
            per_attribute[(category, span[3] or span[2])]["false_positive"] += 1
        for span in truth_full - accepted_full:
            per_attribute[(category, span[3] or span[2])]["false_negative"] += 1

    def metrics(counts):
        tp, fp, fn = (counts[name] for name in ("true_positive", "false_positive", "false_negative"))
        return {**dict(counts), "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None}

    result = {"category_queries": category_total, "category_correct": category_right,
              "category_accuracy": round(category_right / category_total, 4) if category_total else None,
              "span_detection_exact": {}, "extraction_exact_span_role_attribute": {},
              "normalized_value_exact": {}, "per_attribute_detection": {}, "per_attribute": {}}
    for category in sorted({example["category"] for example in examples}):
        result["span_detection_exact"][category] = metrics(detection[category])
        result["extraction_exact_span_role_attribute"][category] = metrics(accepted[category])
        result["normalized_value_exact"][category] = metrics(normalized[category])
    for (category, attribute), counts in sorted(per_attribute.items()):
        result["per_attribute"].setdefault(category, {})[attribute] = metrics(counts)
    for (category, attribute), counts in sorted(per_attribute_detection.items()):
        result["per_attribute_detection"].setdefault(category, {})[attribute] = metrics(counts)
    return result
