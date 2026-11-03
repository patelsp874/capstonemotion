from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import shutil
import tempfile

import joblib

from .models import SpanAlignmentError, classify, evaluate, extract, fit_models, labeled_tokens, make_router
from .workbooks import TOKEN, load_dictionary, load_reviewed_workbook, query_key, value_key


def mappings(values, option):
    result = defaultdict(list)
    for value in values:
        category, sep, path = value.partition("=")
        if not sep or not category.strip() or not path.strip():
            raise ValueError(f"{option} must be CATEGORY=PATH: {value!r}")
        result[category.strip()].append(Path(path))
    return result


def training_inputs(args):
    if args.config:
        if args.workbook or args.dictionary:
            raise ValueError("Use --config or individual --workbook/--dictionary options, not both")
        config_path = Path(args.config)
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or not isinstance(config.get("categories"), list):
            raise ValueError("Config needs a categories list")
        workbooks, dictionaries = defaultdict(list), defaultdict(list)
        for item in config["categories"]:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ValueError("Each category needs a name")
            name = item["name"].strip()
            paths = item.get("workbooks", [])
            dictionary = item.get("dictionary")
            if not name or name in workbooks or not isinstance(paths, list) or not paths or not dictionary:
                raise ValueError(f"Category {name!r} needs a dictionary and one or more workbooks")
            workbooks[name] = [(config_path.parent / path).resolve() for path in paths]
            dictionaries[name] = [(config_path.parent / dictionary).resolve()]
        return workbooks, dictionaries
    if not args.workbook or not args.dictionary:
        raise ValueError("Provide --config, or matching --workbook and --dictionary options")
    return mappings(args.workbook, "--workbook"), mappings(args.dictionary, "--dictionary")


def reviewed_label_signature(example):
    """Compare duplicate labels by token position, independent of query spacing."""
    tokens = list(TOKEN.finditer(example["query"]))
    signature = set()
    for label in example["labels"]:
        covered = [(index, token) for index, token in enumerate(tokens)
                   if token.start() < label["end"] and label["start"] < token.end()]
        if not covered:
            raise ValueError(f"Reviewed label does not cover a query token: {example['source']}")
        first_index, first = covered[0]
        last_index, last = covered[-1]
        signature.add((first_index, max(0, label["start"] - first.start()),
                       last_index, min(label["end"] - last.start(), last.end() - last.start()),
                       label["role"], label["attribute"], label["normalized_value"],
                       label["request_type"]))
    return signature


def consolidate(examples):
    seen, sources = {}, defaultdict(set)
    for example in examples:
        key = (example["category"], query_key(example["query"]))
        labels = reviewed_label_signature(example)
        if key in seen:
            previous = seen[key]
            old = reviewed_label_signature(previous)
            if labels != old:
                left, right = previous["source"], example["source"]
                raise ValueError(f"Conflicting reviewed labels for {example['query']!r} in "
                                 f"{example['category']}: {left['workbook']} {left.get('query_id', '')} "
                                 f"and {right['workbook']} {right.get('query_id', '')}")
            sources[key].add(example["source"]["workbook"])
            continue
        seen[key] = example
        sources[key].add(example["source"]["workbook"])
    return list(seen.values())


def ambiguous_keys(examples):
    categories = defaultdict(set)
    for example in examples:
        categories[query_key(example["query"])].add(example["category"])
    return sorted(key for key, values in categories.items() if len(values) > 1)


def split_holdout(examples, seed=42, fraction=0.2):
    groups = defaultdict(list)
    for example in examples:
        groups[query_key(example["query"])].append(example)
    keys = list(groups)
    random.Random(seed).shuffle(keys)
    all_counts = Counter(example["category"] for example in examples)
    dev, train_counts = set(), all_counts.copy()
    target = max(1, round(len(keys) * fraction))
    for key in keys:
        counts = Counter(example["category"] for example in groups[key])
        if len(dev) >= target:
            break
        if all(train_counts[category] - amount >= 2 for category, amount in counts.items()):
            dev.add(key)
            train_counts.subtract(counts)
    if not dev:
        return examples, []
    train = [example for example in examples if query_key(example["query"]) not in dev]
    heldout = [example for example in examples if query_key(example["query"]) in dev]
    if len({example["category"] for example in train}) < 2:
        return examples, []
    return train, heldout


def dump_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def load_training(args):
    return load_training_inputs(*training_inputs(args))


def load_training_inputs(workbooks, dictionaries):
    """Strict shared loading and conflict checks for CLI and management preflight."""
    if set(workbooks) != set(dictionaries) or any(len(paths) != 1 for paths in dictionaries.values()):
        raise ValueError("Supply exactly one --dictionary CATEGORY=PATH for each workbook category")
    loaded = [load_reviewed_workbook(path, dictionaries[category][0], category)
              for category, paths in workbooks.items() for path in paths]
    examples = consolidate([example for group in loaded for example in group.examples])
    if not examples:
        raise ValueError("No human-approved, complete queries were selected for training")
    value_aliases = {category: load_dictionary(paths[0])[1]
                     for category, paths in dictionaries.items()}
    for example in examples:
        for label in example["labels"]:
            if label["role"] != "ATTRIBUTE":
                continue
            approved = value_aliases[example["category"]].get(label["attribute"], {}).get(value_key(label["text"]))
            if approved and label["normalized_value"] and approved != label["normalized_value"]:
                raise ValueError(f"{example['category']}: {example['query']!r}: reviewed value "
                                 f"{label['normalized_value']!r} conflicts with dictionary value {approved!r}")
    return loaded, examples, value_aliases


def training_summary(loaded, examples):
    """Cheap preflight shared by Flask and the trainer, without fitting weights."""
    categories = sorted({group.category for group in loaded})
    if len(categories) < 2:
        raise ValueError("Category routing needs reviewed queries from at least two product categories")
    analyzer = make_router()[0].build_analyzer()
    if not any(analyzer(example["query"]) for example in examples):
        raise ValueError("Routing needs queries with at least one two-character text feature; single-character-only data cannot train")
    report = []
    for category in categories:
        rows = [example for example in examples if example["category"] == category]
        if len(rows) < 2:
            raise ValueError(f"{category}: needs at least two distinct human-reviewed queries; found {len(rows)}")
        targets, skipped = Counter(), 0
        for example in rows:
            try:
                _, tags = labeled_tokens(example)
                targets.update(tags)
            except SpanAlignmentError:
                skipped += 1
        if len(targets) < 2 or not any(tag != "O" for tag in targets):
            raise ValueError(f"{category}: no trainable span model; review token-aligned labels with at least two token tags")
        report.append({"name": category, "eligible_queries": len(rows),
                       "total_queries": sum(group.source.get("total_queries", len(group.examples)) for group in loaded if group.category == category),
                       "partial_span_queries": skipped, "token_tags": dict(targets)})
    return {"valid": True, "errors": [], "categories": report, "reviewed_queries": len(examples)}


def train(args):
    loaded, examples, value_aliases = load_training(args)
    training_summary(loaded, examples)
    train_rows, heldout = split_holdout(examples, args.seed, args.holdout_fraction)
    if heldout:
        eval_router, eval_models, eval_maps, _ = fit_models(train_rows)
        evaluation = evaluate(eval_router, eval_models, eval_maps, heldout,
                              ambiguous_keys(train_rows), args.category_threshold,
                              args.token_threshold, value_aliases)
        evaluation.update({"status": "held_out", "train_queries": len(train_rows),
                           "heldout_queries": len(heldout),
                           "note": "Grouped query holdout. Scores describe the evaluation fit, not the final weights."})
    else:
        evaluation = {"status": "unavailable", "reason": "Not enough distinct reviewed queries to hold out a group while retaining training coverage."}
    router, models, lookups, counts = fit_models(examples)
    destination = Path(args.output)
    if destination.exists():
        raise ValueError(f"Output directory already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".motion-weights-", dir=destination.parent))
    try:
        joblib.dump({"router": router, "models": models}, staging / "weights.joblib")
        dump_json(staging / "normalization.json", lookups)
        dump_json(staging / "dictionary_value_aliases.json", value_aliases)
        dump_json(staging / "evaluation.json", evaluation)
        manifest = {"format_version": 1, "input": "query text only", "categories": sorted(counts),
                    "counts": counts, "reviewed_queries": len(examples),
                    "ambiguous_queries": ambiguous_keys(examples),
                    "category_threshold": args.category_threshold, "token_threshold": args.token_threshold,
                    "sources": [{**group.source, "category": group.category} for group in loaded],
                    "model_note": "Probabilities are model scores, not calibrated guarantees. Unknown categories and values can be withheld."}
        dump_json(staging / "manifest.json", manifest)
        with (staging / "training_examples.jsonl").open("w", encoding="utf-8") as stream:
            for example in examples:
                stream.write(json.dumps(example, ensure_ascii=False) + "\n")
        staging.rename(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    print(json.dumps({"output": str(destination), "reviewed_queries": len(examples),
                      "categories": sorted(counts), "evaluation": evaluation["status"]}, indent=2))


def predict_one(bundle, query, category_threshold=None, token_threshold=None):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Prediction query must be nonempty text")
    manifest, weights, lookups, aliases = bundle
    route = classify(weights["router"], query, manifest["ambiguous_queries"],
                     category_threshold or manifest["category_threshold"])
    result = {"query": query, "category": route["category"], "category_scores": route["scores"],
              "category_reason": route["reason"], "extractions": [], "review_candidates": []}
    if route["category"] is None:
        return result
    category = route["category"]
    result["extractions"], result["review_candidates"] = extract(
        weights["models"].get(category), lookups.get(category, {}), query,
        token_threshold or manifest["token_threshold"], aliases.get(category, {}))
    return result


def load_bundle(path):
    path = Path(path)
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format_version") != 1:
        raise ValueError("Unsupported model format")
    # joblib uses pickle; load only weights created by this project and trusted by the user.
    weights = joblib.load(path / "weights.joblib")
    lookups = json.loads((path / "normalization.json").read_text(encoding="utf-8"))
    aliases = json.loads((path / "dictionary_value_aliases.json").read_text(encoding="utf-8"))
    return manifest, weights, lookups, aliases


def predict(args):
    bundle = load_bundle(args.model_dir)
    queries = list(args.query or [])
    if args.input:
        source = Path(args.input)
        if source.suffix.lower() == ".jsonl":
            payload = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
        else:
            payload = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("Batch input must be a JSON array or JSONL of queries")
        for item in payload:
            queries.append(item if isinstance(item, str) else item.get("query") if isinstance(item, dict) else None)
    if not queries:
        raise ValueError("Provide --query or --input")
    for query in queries:
        print(json.dumps(predict_one(bundle, query, args.category_threshold, args.token_threshold),
                         ensure_ascii=False))


def evaluate_external(args):
    workbooks, dictionaries = training_inputs(args)
    if set(workbooks) != set(dictionaries) or any(len(paths) != 1 for paths in dictionaries.values()):
        raise ValueError("Supply exactly one dictionary for each evaluation category")
    bundle = load_bundle(args.model_dir)
    manifest, weights, lookups, aliases = bundle
    groups = [load_reviewed_workbook(path, dictionaries[category][0], category)
              for category, paths in workbooks.items() for path in paths]
    examples = consolidate([example for group in groups for example in group.examples])
    if not examples:
        raise ValueError("No human-approved evaluation queries")
    trained = {query_key(json.loads(line)["query"])
               for line in (Path(args.model_dir) / "training_examples.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip()}
    overlap = trained & {query_key(example["query"]) for example in examples}
    if overlap:
        raise ValueError(f"Evaluation has {len(overlap)} queries already in training; use an independent held-out set")
    unknown = set(example["category"] for example in examples) - set(manifest["categories"])
    if unknown:
        raise ValueError(f"Model has no weights for categories {sorted(unknown)}")
    report = evaluate(weights["router"], weights["models"], lookups, examples,
                      manifest["ambiguous_queries"], manifest["category_threshold"],
                      manifest["token_threshold"], aliases)
    report.update({"status": "external_held_out", "sources": [group.source for group in groups]})
    if args.output:
        dump_json(Path(args.output), report)
    print(json.dumps(report, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Train category and attribute weights from completed review workbooks")
    sub = parser.add_subparsers(dest="command", required=True)
    training = sub.add_parser("train", help="validate reviewed workbooks and create weights")
    training.add_argument("--config", help="JSON list of categories, dictionaries, and reviewed workbooks")
    training.add_argument("--workbook", action="append", metavar="CATEGORY=PATH")
    training.add_argument("--dictionary", action="append", metavar="CATEGORY=PATH")
    training.add_argument("--output", required=True)
    training.add_argument("--seed", type=int, default=42)
    training.add_argument("--holdout-fraction", type=float, default=0.2)
    training.add_argument("--category-threshold", type=float, default=0.55)
    training.add_argument("--token-threshold", type=float, default=0.65)
    prediction = sub.add_parser("predict", help="route a query then extract its attributes")
    prediction.add_argument("--model-dir", required=True)
    prediction.add_argument("--query", action="append")
    prediction.add_argument("--input", help="JSON array or JSONL of query strings or objects with query")
    prediction.add_argument("--category-threshold", type=float)
    prediction.add_argument("--token-threshold", type=float)
    evaluation = sub.add_parser("evaluate", help="score an independent reviewed workbook, such as 2025 held-out queries")
    evaluation.add_argument("--model-dir", required=True)
    evaluation.add_argument("--config")
    evaluation.add_argument("--workbook", action="append", metavar="CATEGORY=PATH")
    evaluation.add_argument("--dictionary", action="append", metavar="CATEGORY=PATH")
    evaluation.add_argument("--output", help="save JSON report")
    args = parser.parse_args()
    if args.command == "train":
        if not 0 < args.holdout_fraction < 1 or not 0 < args.category_threshold <= 1 or not 0 < args.token_threshold <= 1:
            parser.error("Fractions and confidence thresholds must be between 0 and 1")
        train(args)
    elif args.command == "predict":
        predict(args)
    else:
        evaluate_external(args)


if __name__ == "__main__":
    main()
