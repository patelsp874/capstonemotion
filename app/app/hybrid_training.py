"""Strict human-reviewed workbooks -> immutable DistilBERT/catalog hybrid candidates.

No query evidence sheet is a label. Reserved query groups never fit weights or
reviewed value lookups. Training does not select a serving candidate.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import gc
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import tempfile
import time

from query_pipeline.workbooks import ROLES, human_reviewer, load_dictionary, query_key

from .workflow_store import digest

IDENTITY_SLUG_LENGTH = 24
ROLE_ALIASES = {**{role: role for role in ROLES}, "CATEGORY": "PRODUCT_TYPE", "IDENTIFIER": "PART_NUMBER"}


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def query_digest(query):
    return hashlib.sha256(query_key(query).encode()).hexdigest()


def resolve_inputs(config, root):
    result = deepcopy(config)
    if not isinstance(result.get("categories"), list) or not result["categories"]:
        raise ValueError("Training config needs selected categories and reviewed workbooks")
    seen = set()
    for item in result["categories"]:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip() or name.casefold() in seen:
            raise ValueError("Selected category names must be nonempty and unique")
        seen.add(name.casefold())
        if "category_aliases" in item and (not isinstance(item["category_aliases"], list) or
                any(not isinstance(alias, str) or not alias.strip() for alias in item["category_aliases"])):
            raise ValueError(f"{name}: category_aliases must be a list of nonempty category names")
        if not isinstance(item.get("workbooks"), list) or not item["workbooks"]:
            raise ValueError(f"{name}: select human-reviewed workbooks")
        for field in ("dictionary", "catalog", "attribute_map", "initial_model"):
            if item.get(field):
                item[field] = str((Path(root) / item[field]).expanduser().resolve())
        item["workbooks"] = [str((Path(root) / path).expanduser().resolve()) for path in item["workbooks"]]
        if not item.get("dictionary"):
            raise ValueError(f"{name}: an approved dictionary is required")
    for field in ("parent_runtime", "initial_model"):
        if result.get(field):
            result[field] = str((Path(root) / result[field]).expanduser().resolve())
    result["_config_root"] = str(Path(root).resolve())
    return result


def parent_bundle(config):
    if not config.get("parent_runtime"):
        return None, None
    root = Path(config["parent_runtime"])
    registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    if registry.get("backend") != "hybrid" or registry.get("format_version") != 2:
        raise ValueError("Reviewed hybrid training requires a hybrid parent, not category-first weights")
    from .category_backend import _inside
    for name, checksum in registry.get("files", {}).items():
        if digest(_inside(root, name)) != checksum:
            raise ValueError(f"Parent runtime changed: {name}")
    return registry, json.loads(_inside(root, registry["config_path"]).read_text(encoding="utf-8"))


def reviewed_inputs(config):
    # Reuse the existing duplicate/conflict and dictionary-value safeguards, not
    # its scikit-learn trainer or two-category requirement.
    from query_pipeline.__main__ import load_training_inputs
    workbooks = {item["name"]: [Path(path) for path in item["workbooks"]] for item in config["categories"]}
    dictionaries = {item["name"]: [Path(item["dictionary"])] for item in config["categories"]}
    return load_training_inputs(workbooks, dictionaries)


def approved_map(item):
    from annotation_workbook_generator.attribute_map import profile_catalog, validate_map
    if bool(item.get("catalog")) != bool(item.get("attribute_map")):
        raise ValueError(f"{item['name']}: supply both catalog and explicitly approved attribute map")
    if not item.get("catalog"):
        return None
    mapping = json.loads(Path(item["attribute_map"]).read_text(encoding="utf-8"))
    reviewer = mapping.get("reviewed_by")
    if (mapping.get("confirmed_reviewed") is not True or not isinstance(reviewer, str)
            or not human_reviewer(reviewer) or not mapping.get("reviewed_at")):
        raise ValueError(f"{item['name']}: catalog map needs named human approval, confirmation and review date")
    validated = validate_map(profile_catalog(Path(item["catalog"]), item["name"]), mapping)
    names = set(load_dictionary(item["dictionary"])[0].values())
    if set(validated["approved_attributes"]) != names:
        raise ValueError(f"{item['name']}: approved map attributes differ from the selected dictionary")
    return mapping


def checkpoint_for(item, config, registry, settings):
    parent = next((entry for entry in (registry or {}).get("categories", [])
                   if entry["name"].casefold() == item["name"].casefold()), None)
    if item.get("initial_model") or config.get("initial_model"):
        return Path(item.get("initial_model") or config["initial_model"]), "explicit local initial checkpoint"
    if parent and settings["families"][parent["id"]].get("ner_path"):
        return Path(config["parent_runtime"]) / settings["families"][parent["id"]]["ner_path"], "same-category parent checkpoint"
    for entry in (registry or {}).get("categories", []):
        path = settings["families"][entry["id"]].get("ner_path")
        if path:
            return Path(config["parent_runtime"]) / path, "parent encoder transfer; new category head"
    if os.environ.get("CAPSTONE_MODEL_URL", "").strip():
        raise ValueError(f"{item['name']}: training needs the model weights on this computer, and this app is using "
                         "the cloud model service. Install the weights with app.extractor.install_weights, restart, then train")
    raise ValueError(f"{item['name']}: provide a local --initial-model checkpoint before training")


def split_reviewed(examples, fraction=.2, seed=42, already_fit=(), reserved_keys=()):
    if not 0 <= fraction < 1:
        raise ValueError("Holdout fraction must be at least zero and below one")
    groups = defaultdict(list)
    for row in examples:
        groups[query_digest(row["query"])].append(row)
    keys = sorted(groups)
    random.Random(seed).shuffle(keys)
    remaining = Counter(row["category"] for row in examples)
    already_fit = set(already_fit)
    locked = set(reserved_keys)
    if already_fit & locked:
        raise ValueError("Parent query audit contains overlapping fit and reserved groups")
    reserved = locked & set(keys)
    for key in reserved:
        remaining.subtract(Counter(row["category"] for row in groups[key]))
    target = max(len(reserved), round(len(keys) * fraction))
    for key in keys:
        if key in already_fit or key in reserved:
            continue
        counts = Counter(row["category"] for row in groups[key])
        if len(reserved) < target and all(remaining[name] - count >= 2 for name, count in counts.items()):
            reserved.add(key)
            remaining.subtract(counts)
    return ([row for row in examples if query_digest(row["query"]) not in reserved],
            [row for row in examples if query_digest(row["query"]) in reserved])


def training_summary(config):
    registry, settings = parent_bundle(config)
    loaded, examples, _ = reviewed_inputs(config)
    prior = (registry or {}).get("provenance", {})
    train, reserved = split_reviewed(examples, config.get("holdout_fraction", .2), config.get("seed", 42),
                                    prior.get("training_query_sha256", []), prior.get("reserved_query_sha256", []))
    current = {entry["name"].casefold(): entry for entry in (registry or {}).get("categories", [])}
    selected = {item["name"].casefold() for item in config["categories"]}
    summaries = []
    for item in config["categories"]:
        mapping = approved_map(item)
        if item["name"].casefold() not in current and not mapping:
            raise ValueError(f"{item['name']}: a new category needs a catalog and human-approved field map")
        rows = [row for row in train if row["category"] == item["name"]]
        if not rows:
            raise ValueError(f"{item['name']}: no complete human-approved queries selected")
        checkpoint, source = checkpoint_for(item, config, registry, settings)
        for filename in ("config.json", "tokenizer.json", "model.safetensors"):
            if not (checkpoint / filename).is_file():
                raise ValueError(f"{item['name']}: initial checkpoint is missing {filename}")
        from transformers import AutoTokenizer
        tokenizer = AutoTokenizer.from_pretrained(checkpoint, local_files_only=True)
        attributes = internal_mapping(item, current.get(item["name"].casefold()))
        identities = {training_label(label, attributes) for row in rows for label in row["labels"]}
        if not identities:
            raise ValueError(f"{item['name']}: review at least one attribute or role span")
        tags = {name: index for index, name in enumerate(["O"] + [prefix + label for label in sorted(identities) for prefix in ("B-", "I-")])}
        model_config = json.loads((checkpoint / "config.json").read_text(encoding="utf-8"))
        limit = min(int(config.get("max_query_tokens", 128)), model_config.get("max_position_embeddings", 512))
        encode_reviewed(tokenizer, rows, tags, attributes, limit)
        summaries.append({"name": item["name"], "eligible_queries": sum(row["category"] == item["name"] for row in examples),
                          "fit_queries": len(rows), "reserved_queries": sum(row["category"] == item["name"] for row in reserved),
                          "total_queries": sum(group.source["total_queries"] for group in loaded if group.category == item["name"]),
                          "partial_span_queries": 0, "checkpoint": source,
                          "catalog": "approved map compilation" if mapping else "retained parent catalog"})
    inherited = [entry["name"] for entry in (registry or {}).get("categories", []) if entry["name"].casefold() not in selected]
    coverage_names = {entry["name"].casefold(): entry["name"] for entry in (registry or {}).get("categories", [])}
    for item in config["categories"]:
        coverage_names.setdefault(item["name"].casefold(), item["name"])
    coverage = sorted(coverage_names.values())
    return {"valid": True, "backend": "hybrid", "errors": [], "categories": summaries,
            "reviewed_queries": len(examples), "fit_queries": len(train), "reserved_queries": len(reserved),
            "inherited_categories": inherited, "candidate_categories": coverage,
            "evaluation_note": "Reserved groups do not train. Accuracy is unavailable unless inherited model and search-log training provenance proves independence."}


def internal_mapping(item, parent):
    """Only explicit retained display names/aliases identify old internal IDs."""
    names = set(load_dictionary(item["dictionary"])[0].values())
    existing = (parent or {}).get("attribute_names", {})
    inverse = defaultdict(list)
    for identity, display in existing.items():
        inverse[display.casefold()].append(identity)
    return {name: inverse[name.casefold()][0] if len(inverse[name.casefold()]) == 1 else name for name in names}


def training_label(label, attributes):
    return attributes[label["attribute"]] if label["role"] == "ATTRIBUTE" else label["role"]


def encode_reviewed(tokenizer, examples, tag2id, attributes, max_tokens):
    """Fail closed rather than truncating queries or rounding reviewed boundaries."""
    import torch
    if not tokenizer.is_fast:
        raise ValueError("Strict span training requires a fast tokenizer with character offsets")
    encoded, targets = [], []
    for row in examples:
        batch = tokenizer(row["query"], truncation=False, return_offsets_mapping=True)
        ids, offsets = batch["input_ids"], batch["offset_mapping"]
        if len(ids) > max_tokens:
            raise ValueError(f"{row['source']}: query needs {len(ids)} tokens; limit is {max_tokens}; review or raise the configured limit")
        real = [(i, a, b) for i, (a, b) in enumerate(offsets) if a != b]
        tags = [-100 if a == b else tag2id["O"] for a, b in offsets]
        covered = {char for _, a, b in real for char in range(a, b)}
        if any(not char.isspace() and index not in covered for index, char in enumerate(row["query"])):
            raise ValueError(f"{row['source']}: tokenizer drops query characters; resolve before training")
        for label in row["labels"]:
            overlap = [(i, a, b) for i, a, b in real if a < label["end"] and label["start"] < b]
            if (not overlap or overlap[0][1] != label["start"] or overlap[-1][2] != label["end"]
                    or any(a < label["start"] or b > label["end"] for _, a, b in overlap)):
                raise ValueError(f"{row['source']}: reviewed span {label['text']!r} partially overlaps tokenizer pieces")
            identity = training_label(label, attributes)
            for position, (index, _, _) in enumerate(overlap):
                if tags[index] != tag2id["O"]:
                    raise ValueError(f"{row['source']}: token belongs to overlapping reviewed labels")
                tags[index] = tag2id[("B-" if position == 0 else "I-") + identity]
        encoded.append(ids)
        targets.append(tags)
    width = max(map(len, encoded))
    padded = [ids + [tokenizer.pad_token_id] * (width - len(ids)) for ids in encoded]
    mask = [[1] * len(ids) + [0] * (width - len(ids)) for ids in encoded]
    tags = [row + [-100] * (width - len(row)) for row in targets]
    return tuple(torch.tensor(values, dtype=torch.long) for values in (padded, mask, tags))


def fit_distilbert(checkpoint, destination, examples, attributes, options, retained_names=None, transfer=False):
    import torch
    from torch.utils.data import DataLoader, TensorDataset
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    seed = int(options.get("seed", 42))
    torch.manual_seed(seed)
    tokenizer = AutoTokenizer.from_pretrained(checkpoint, local_files_only=True)
    old = AutoModelForTokenClassification.from_pretrained(checkpoint, local_files_only=True)
    if old.config.model_type != "distilbert":
        raise ValueError("The hybrid trainer requires a local DistilBERT token classifier")
    labels = {training_label(label, attributes) for row in examples for label in row["labels"]}
    if not labels:
        raise ValueError("A category needs at least one reviewed attribute or role span")
    # Keep approved parent labels where an exact retained namespace identifies them;
    # do not guess that Size and Glove Size mean the same attribute.
    retained_names = retained_names or {}
    allowed = set(attributes.values()) | set(retained_names.values()) | set(ROLE_ALIASES.values()) | {"BRAND", "PRODUCT_LINE", "OTHER", "PACK_QUANTITY"}
    old_labels = {int(index): name for index, name in old.config.id2label.items()}
    old_to_new = {"O": "O"}
    for tag in old_labels.values():
        if tag == "O" or "-" not in tag:
            continue
        prefix, name = tag.split("-", 1)
        exact_targets = {value.casefold(): value for value in attributes.values()}
        retained_case = {value.casefold(): target for value, target in retained_names.items()}
        mapped = ROLE_ALIASES.get(name, retained_case.get(name.casefold(), exact_targets.get(name.casefold(), name)))
        if mapped in allowed and (not transfer or mapped in set(ROLE_ALIASES.values()) | {"BRAND", "PRODUCT_LINE", "OTHER", "PACK_QUANTITY"}):
            labels.add(mapped)
            old_to_new[tag] = prefix + "-" + mapped
    tag_names = ["O"] + [prefix + label for label in sorted(labels) for prefix in ("B-", "I-")]
    tag2id = {tag: index for index, tag in enumerate(tag_names)}
    limit = min(int(options.get("max_query_tokens", 128)), old.config.max_position_embeddings)
    tensors = encode_reviewed(tokenizer, examples, tag2id, attributes, limit)
    previous = old.classifier
    head = torch.nn.Linear(previous.in_features, len(tag_names))
    torch.nn.init.normal_(head.weight, std=old.config.initializer_range)
    torch.nn.init.zeros_(head.bias)
    copied = []
    with torch.no_grad():
        for index, tag in old_labels.items():
            target = old_to_new.get(tag)
            if target in tag2id:
                head.weight[tag2id[target]].copy_(previous.weight[index])
                head.bias[tag2id[target]].copy_(previous.bias[index])
                copied.append(target)
    old.classifier = head
    old.num_labels = len(tag_names)
    old.config.num_labels = len(tag_names)
    old.config.id2label = {index: tag for tag, index in tag2id.items()}
    old.config.label2id = tag2id
    epochs, batch_size = int(options.get("epochs", 2)), int(options.get("batch_size", 8))
    learning_rate = float(options.get("learning_rate", 3e-5))
    if not 1 <= epochs <= 100 or not 1 <= batch_size <= 256 or not 0 < learning_rate <= .01:
        raise ValueError("Invalid training epochs, batch size or learning rate")
    loader = DataLoader(TensorDataset(*tensors), batch_size=batch_size, shuffle=True,
                        generator=torch.Generator().manual_seed(seed))
    optimizer = torch.optim.AdamW(old.parameters(), lr=learning_rate)
    old.train()
    losses = []
    for epoch in range(epochs):
        total = 0.0
        for ids, mask, tags in loader:
            optimizer.zero_grad()
            loss = old(input_ids=ids, attention_mask=mask, labels=tags).loss
            if not torch.isfinite(loss):
                raise ValueError("Non-finite DistilBERT training loss")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(old.parameters(), 1.0)
            optimizer.step()
            total += float(loss.detach())
        losses.append(total / len(loader))
        print(f"epoch {epoch + 1}/{epochs}: training loss {losses[-1]:.4f}", flush=True)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    old.save_pretrained(destination)
    tokenizer.save_pretrained(destination)
    write_json(destination / "labels.json", sorted(labels))
    return {"fit_queries": len(examples), "labels": sorted(labels), "copied_head_tags": sorted(copied),
            "epochs": epochs, "training_loss": losses, "max_query_tokens": limit,
            "checkpoint_sha256": digest(Path(checkpoint) / "model.safetensors"),
            "note": "Training loss is optimization evidence, not accuracy."}


def reviewed_values(examples, attributes, nlp):
    from .extractor.train import key_of
    records = {"format_version": 1, "attributes": {}, "roles": {}}
    accum = defaultdict(lambda: {"values": set(), "sources": []})
    for row in examples:
        for label in row["labels"]:
            if not label.get("normalized_value"):
                continue
            identity = attributes[label["attribute"]] if label["role"] == "ATTRIBUTE" else label["role"]
            group = "attributes" if label["role"] == "ATTRIBUTE" else "roles"
            key = key_of(nlp(label["text"]))
            if not key:
                continue
            found = accum[(group, identity, key)]
            found["values"].add(label["normalized_value"])
            found["sources"].append({**row["source"], "request_type": label["request_type"]})
    for (group, identity, key), record in accum.items():
        records[group].setdefault(identity, {})[key] = {"values": sorted(record["values"]), "sources": record["sources"]}
    records["conflicts"] = [{"group": group, "label": identity, "surface": key, "values": record["values"]}
                            for group in ("attributes", "roles") for identity, forms in records[group].items()
                            for key, record in forms.items() if len(record["values"]) > 1]
    return records


def compile_catalog(item, mapping, attributes, cfg, folder, identity):
    """Compile under the same language settings used by category serving."""
    from .extractor.train import use_language
    with use_language(cfg["language"]):
        return _compile_catalog(item, mapping, attributes, cfg, folder, identity)


def _compile_catalog(item, mapping, attributes, cfg, folder, identity):
    """Use approved field decisions and the original catalog statistics machinery."""
    import pandas as pd
    from annotation_workbook_generator.read_inputs import open_catalog, text_value
    from .extractor import train, family
    book, _, rows = open_catalog(Path(item["catalog"]))
    try:
        raw = [text_value(value) for value in next(rows)]
        duplicates = Counter(name for name in raw if name)
        headers = [f"{name} [column {index + 1}]" if name and duplicates[name] > 1 else name for index, name in enumerate(raw)]
        rules_by_source = {field["source"]: field for field in mapping["fields"]}
        field_options = item.get("catalog_fields", {})
        text_columns = field_options.get("text_columns", [header for header in headers if re.search(r"description|features|additional details", header, re.I)])
        brand_columns = field_options.get("brand_columns", [header for header in headers if header.casefold() in {"brand", "branding", "manufacturer", "manufacturer name"}])
        # A field with an explicit decision must never be reread as implicit
        # brand metadata, including when the reviewer chose Ignore.
        brand_columns = [column for column in brand_columns if column not in rules_by_source]
        texts, long, brands = [], [], {}
        source_values = defaultdict(list)
        designation_rows = []
        frequency, count = Counter(), 0
        for row_index, values in enumerate(rows):
            if not any(value is not None and str(value).strip() for value in values):
                continue
            count += 1
            row = {header: text_value(values[index]) if index < len(values) else "" for index, header in enumerate(headers)}
            text = " | ".join(row.get(header, "") for header in text_columns if row.get(header))
            texts.append((row_index, text))
            profile_words = set(family.tokenize(text))
            observed = set()
            for source, decision in rules_by_source.items():
                value = row.get(source, "").strip()
                if not value or value.casefold() in train.null_set(cfg) or decision["decision"] == "ignore":
                    continue
                name = decision.get("attribute", "")
                if decision["decision"] == "split":
                    exact = {rule["value"].strip().casefold(): rule["attribute"] for rule in decision["split_rules"]}
                    name = exact.get(value.casefold(), name)
                if not name:
                    continue
                observed.add((attributes[name], value, source))
                source_values[source].append(value)
                profile_words.update(family.tokenize(value))
            for attribute, value, source in observed:
                long.append({"row": row_index, "raw": value, "attr": attribute, "source": source})
            part_column = field_options.get("part_number_column", cfg.get("designations", {}).get("column", "Manufacturer Part Number"))
            designation_rows.append((row.get(part_column, ""), {(attribute, value) for attribute, value, _ in observed}))
            for column in brand_columns:
                value = row.get(column, "").strip()
                if value and value.casefold() not in train.null_set(cfg):
                    brands[re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()] = value
                    long.append({"row": row_index, "raw": value, "attr": cfg["brand"]["attribute"]})
                    profile_words.update(family.tokenize(value))
            frequency.update(profile_words)
    finally:
        book.close()
    if not long:
        raise ValueError(f"{item['name']}: approved map produced no populated catalog attributes")
    nlp = train.make_nlp()
    proven, applied = train.learn_delimiters(source_values, cfg["separator_min_cells"], cfg["separator_proof_share"],
                                            cfg["separator_apply_share"], cfg["separator_max_words"])
    expanded = []
    for record in long:
        for value in train.split_on(record["raw"], applied.get(record.get("source"), ())):
            if value and value.strip():
                expanded.append({**record, "raw": value.strip()})
    frame = pd.DataFrame(expanded)
    keys = {value: train.key_of(doc) for value, doc in zip(frame["raw"].unique(), nlp.pipe(frame["raw"].unique()))}
    frame["key"] = frame["raw"].map(keys)
    frame = frame[(frame["key"].str.len() > 0) & (frame["key"].str.count(" ") < cfg["max_form_tokens"])].drop_duplicates(["row", "key", "attr"])
    counts = train._new_counts()
    # Small catalogues still need their real single-row values represented. Counts
    # remain actual row counts; the original evidence scoring keeps support low.
    local_cfg = deepcopy(cfg)
    local_cfg["min_count"] = min(cfg["min_count"], max(1, count // 10))
    train._tally_values(counts, frame, local_cfg["min_count"])
    text_frame = pd.DataFrame({0: dict(texts)}).fillna("")
    alignment = train._new_counts()
    train._tally_text_alignment(alignment, nlp, text_frame, [0], frame, cfg["cue_sides"])
    counts["cues"] = alignment["cues"]  # Description evidence teaches cues, not fictitious product rows.
    if cfg.get("designations"):
        tally = counts["designations"]
        vocabulary = defaultdict(set)
        for _, pairs in designation_rows:
            for attribute, value in pairs:
                vocabulary[attribute].add(value)
        eligible = {attribute for attribute, values in vocabulary.items()
                    if len(values) <= cfg["designations"]["max_distinct_values"]
                    and attribute not in cfg["designations"].get("exclude_attributes", [])}
        for part, pairs in designation_rows:
            codes = train.code_segments(part)
            for code in codes:
                tally["code_rows"][code] += 1
            by_attribute = defaultdict(set)
            for attribute, value in pairs:
                if attribute in eligible:
                    by_attribute[attribute].add(value)
            for attribute, values in by_attribute.items():
                tally["filled"][attribute] += 1
                for code in codes:
                    tally["code_filled"][(code, attribute)] += 1
                for value in values:
                    tally["base"][(attribute, value)] += 1
                    for code in codes:
                        tally["joint"][(code, (attribute, value))] += 1
    delimiters = defaultdict(set)
    for source, separators in applied.items():
        decision = rules_by_source[source]
        names = [decision.get("attribute")] + [rule["attribute"] for rule in decision.get("split_rules", [])]
        for name in names:
            if name:
                delimiters[attributes[name]].update(separators)
    model, boolean = train._build_artifact(counts, local_cfg, delimiters, set(attributes.values()) | {cfg["brand"]["attribute"]}, count)
    old_model = json.loads((folder / "model.json").read_text(encoding="utf-8")) if (folder / "model.json").exists() else {}
    retained = set(attributes.values()) | {cfg["brand"]["attribute"]}
    old_dictionary_path = folder / cfg["dictionary_path"]
    old_dictionary = json.loads(old_dictionary_path.read_text(encoding="utf-8")) if old_dictionary_path.exists() else {}
    targets = defaultdict(set)
    for source, decision in rules_by_source.items():
        if decision["decision"] == "ignore":
            continue
        destinations = [decision.get("attribute")] + [rule["attribute"] for rule in decision.get("split_rules", [])]
        for destination in destinations:
            if destination:
                targets[old_dictionary.get(source, source)].add(attributes[destination])
    translation = {attribute: attribute for attribute in retained}
    for attribute, values in targets.items():
        if len(values) == 1:
            translation[attribute] = next(iter(values))
        else:
            translation.pop(attribute, None)  # A split needs fresh support, not an inherited guess.

    learned_designations = train._build_designations(counts, cfg)
    for code, meanings in old_model.get("designations", {}).items():
        if code not in learned_designations:
            kept = [dict(value, attribute=translation[value["attribute"]]) for value in meanings if value["attribute"] in translation]
            if kept:
                learned_designations[code] = kept
    model.update(family=identity, designations=learned_designations,
                 synonyms={key.rpartition("|")[0] + "|" + translation[key.rpartition("|")[2]]: value
                           for key, value in old_model.get("synonyms", {}).items() if key.rpartition("|")[2] in translation},
                 split_on={attribute: sorted(values) for attribute, values in delimiters.items()})
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / "model.json", model)
    write_json(folder / cfg["dictionary_path"], {name: target for name, target in attributes.items()})
    write_json(folder / cfg["dictionary"]["boolean_path"], sorted(boolean))
    write_json(folder / cfg["brand"]["file"], brands)
    old_rules = json.loads((folder / "value_rules.json").read_text(encoding="utf-8")) if (folder / "value_rules.json").exists() else {}
    retained_rules = {"maps": {}, "allowed": {}}
    for group in retained_rules:
        for attribute, value in old_rules.get(group, {}).items():
            if attribute not in translation:
                continue
            target = translation[attribute]
            if target in retained_rules[group] and retained_rules[group][target] != value:
                raise ValueError(f"{item['name']}: inherited legal-value rules conflict after the approved mapping to {target}; review the rules")
            retained_rules[group][target] = value
    write_json(folder / "value_rules.json", retained_rules)
    return {"products": count, "tokens": dict(frequency)}, {"catalog_sha256": digest(Path(item["catalog"])),
            "map_sha256": digest(Path(item["attribute_map"])), "reviewed_by": mapping["reviewed_by"],
            "catalog_rows": count, "attribute_translation": translation, "metadata_columns": {"text_columns": text_columns, "brand_columns": brand_columns}}


def snapshot_config(config, folder):
    """Freeze approved inputs and the complete immutable parent before queuing."""
    folder = Path(folder)
    snapshot = {key: value for key, value in config.items() if key not in {"categories", "parent_runtime", "initial_model"}}
    snapshot["categories"] = []
    if config.get("parent_runtime"):
        shutil.copytree(config["parent_runtime"], folder / "parent-runtime")
        snapshot["parent_runtime"] = "parent-runtime"
    if config.get("initial_model"):
        shutil.copytree(config["initial_model"], folder / "initial-model")
        snapshot["initial_model"] = "initial-model"
    for index, item in enumerate(config["categories"]):
        entry = {key: value for key, value in item.items() if key not in {"dictionary", "workbooks", "catalog", "attribute_map", "initial_model"}}
        for field in ("dictionary", "catalog", "attribute_map"):
            if item.get(field):
                target = folder / f"{index}-{field}{Path(item[field]).suffix}"
                shutil.copyfile(item[field], target)
                entry[field] = target.name
        entry["workbooks"] = []
        for number, source in enumerate(item["workbooks"]):
            target = folder / f"{index}-reviewed-{number}.xlsx"
            shutil.copyfile(source, target)
            entry["workbooks"].append(target.name)
        if item.get("initial_model"):
            target = folder / f"{index}-initial-model"
            shutil.copytree(item["initial_model"], target)
            entry["initial_model"] = target.name
        snapshot["categories"].append(entry)
    snapshot["input_sha256"] = {path.relative_to(folder).as_posix(): digest(path)
                                for path in folder.rglob("*") if path.is_file()}
    write_json(folder / "training.json", snapshot)
    return snapshot


def gold_queries(rows, category):
    return [(row["query"], sorted((label["start"], label["end"], label["attribute"] if label["role"] == "ATTRIBUTE" else label["role"])
                                  for label in row["labels"]))
            for row in rows if row["category"] == category]


def calibrate_categories(config_path, identities, fit, reserved):
    from .extractor import train
    from .extractor.extract_hybrid import engine
    from .extractor.train_calibrator import NotEnoughExamples, learn
    outcomes = {}
    with train.use_runtime(Path(config_path).resolve()):
        for name, identity in identities.items():
            cfg = train.load_config(identity)
            if not cfg.get("calibration", {}).get("path"):
                continue
            held_out = gold_queries(reserved, name)
            every = held_out + gold_queries(fit, name)
            labels = sorted({label for _, spans in every for _, _, label in spans})
            try:
                fitted = learn(engine(identity), cfg, held_out, every, labels)
            except NotEnoughExamples as exc:
                outcomes[name] = {"status": "uncalibrated", "reason": str(exc)}
                continue
            write_json(train.derived_path(cfg, cfg["calibration"]["path"]), fitted)
            outcomes[name] = {"status": "calibrated", "examples": fitted["examples"], "correct": fitted["correct"],
                              "held_out_queries": fitted["held_out_queries"], "all_queries": fitted["all_queries"],
                              "cross_validated": fitted["cross_validated"]}
    return outcomes


def train_candidate(config, output):
    from .extractor import train
    from .hybrid_backend import HybridBackend
    if config.get("input_sha256"):
        snapshot_root = Path(config.get("_config_root", ".")).resolve()
        from .category_backend import _inside
        for relative, checksum in config["input_sha256"].items():
            if digest(_inside(snapshot_root, relative)) != checksum:
                raise ValueError(f"Snapshotted training input changed: {relative}")
    summary = training_summary(config)
    registry, settings = parent_bundle(config)
    loaded, examples, _ = reviewed_inputs(config)
    prior = (registry or {}).get("provenance", {})
    fit, reserved = split_reviewed(examples, config.get("holdout_fraction", .2), config.get("seed", 42),
                                  prior.get("training_query_sha256", []), prior.get("reserved_query_sha256", []))
    output = Path(output).resolve()
    if output.exists() or (output.parent / (output.name + "-training-audit.json")).exists():
        raise ValueError(f"Refusing to overwrite candidate or audit for {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".cand-", dir=output.parent))
    try:
        if registry:
            shutil.copytree(config["parent_runtime"], staging, dirs_exist_ok=True)
            (staging / "runtime.json").unlink()
        else:
            settings = json.loads(train.CONFIG_PATH.read_text(encoding="utf-8"))
            settings["families"] = {}
            settings["derived_dir"] = "derived/{family}"
            settings["family"]["profile_path"] = "derived/families.json"
            settings.pop("taxonomy", None)
            registry = {"categories": [], "provenance": {}}
        parent_registry, parent_settings = deepcopy(registry), deepcopy(settings)
        entries = deepcopy(registry["categories"])
        for retained_entry in entries:
            settings["families"][retained_entry["id"]].setdefault("display_name", retained_entry["name"])
        profiles_path = staging / settings["family"]["profile_path"]
        profiles = json.loads(profiles_path.read_text(encoding="utf-8")) if profiles_path.exists() else {}
        audits, identities = {}, {}
        for item in config["categories"]:
            parent = next((entry for entry in entries if entry["name"].casefold() == item["name"].casefold()), None)
            identity = parent["id"] if parent else re.sub(r"[^a-z0-9]+", "-", item["name"].casefold()).strip("-")[:IDENTITY_SLUG_LENGTH] + "-" + hashlib.sha256(item["name"].encode()).hexdigest()[:8]
            attributes = internal_mapping(item, parent)
            checkpoint, checkpoint_source = checkpoint_for(item, config, parent_registry, parent_settings)
            cfg = train._merged({key: value for key, value in settings.items() if key != "families"}, settings["families"].get(identity, {}))
            if not parent:
                cfg.update(derived_dir="derived/{family}", measure_matching=True, header_cues=True)
                cfg["brand"] = train._merged(cfg["brand"], {"catalog_vocabulary": True, "vocabulary_pass": True})
                settings["families"][identity] = {}
            mapping = approved_map(item)
            catalog_audit = {"catalog": "retained parent artifacts"}
            if mapping:
                profiles[identity], catalog_audit = compile_catalog(item, mapping, attributes, cfg, staging / "derived" / identity, identity)
            entry = parent or {"id": identity, "name": item["name"], "attribute_names": {}}
            approved_spellings = {name.casefold(): name for name in load_dictionary(item["dictionary"])[0].values()}
            permitted = set(attributes.values()) | {cfg["brand"]["attribute"]}
            existing_names = {target: approved_spellings.get(display.casefold(), display)
                              for target, display in entry.get("attribute_names", {}).items()
                              if not mapping or target in permitted}
            entry["attribute_names"] = existing_names
            existing_names.update({target: name for name, target in attributes.items()})
            existing_names.setdefault(cfg["brand"]["attribute"], cfg["brand"]["attribute"])
            dictionary_names = {name.casefold(): name for name in existing_names.values()}
            dictionary_names.update(approved_spellings)
            dictionary_names = set(dictionary_names.values())
            relative = f"dictionaries/{identity}.json"
            # An approved replacement map defines the complete new namespace.
            # Workbook-only updates retain the existing catalog namespace.
            write_json(staging / relative, {"attributes": [{"name": name} for name in sorted(dictionary_names)],
                       "provenance": "approved replacement map and reviewed dictionary" if mapping else "retained parent namespace plus selected reviewed dictionary"})
            entry.update(dictionary=relative, dictionary_sha256=digest(staging / relative))
            if not parent:
                entries.append(entry)
            rows = [row for row in fit if row["category"] == item["name"]]
            model_path = f"derived/{identity}/ner-reviewed"
            translation = catalog_audit.get("attribute_translation") if mapping else None
            retained = {name: (translation or {}).get(name, name) for name in cfg.get("reviewed_attributes", [])
                        if translation is None or name in translation}
            original_parent = next((value for value in parent_registry["categories"] if value["id"] == identity), None)
            if original_parent:
                for internal, display in original_parent["attribute_names"].items():
                    if translation is None or internal in translation:
                        target = internal if translation is None else translation[internal]
                        retained.update({display: target, internal: target})
            audit = fit_distilbert(checkpoint, staging / model_path, rows, attributes, config, retained,
                                  transfer=checkpoint_source == "parent encoder transfer; new category head")
            support_path = f"derived/{identity}/reviewed_values.json"
            with train.use_language(cfg["language"]):
                support = reviewed_values(rows, attributes, train.make_nlp())
            previous_support = cfg.get("reviewed_values_path")
            if previous_support and config.get("parent_runtime"):
                previous_path = Path(config["parent_runtime"]) / previous_support
                if previous_path.is_file():
                    previous = json.loads(previous_path.read_text(encoding="utf-8"))
                    for group in ("attributes", "roles"):
                        for label, forms in previous.get(group, {}).items():
                            if group == "attributes" and translation is not None:
                                if label not in translation:
                                    continue
                                label = translation[label]
                            for surface, record in forms.items():
                                current = support[group].setdefault(label, {}).setdefault(surface, {"values": [], "sources": []})
                                current["values"] = sorted(set(current["values"]) | set(record["values"]))
                                current["sources"] += record.get("sources", [])
                    support["conflicts"] = [{"group": group, "label": label, "surface": surface, "values": record["values"]}
                                            for group in ("attributes", "roles") for label, forms in support[group].items()
                                            for surface, record in forms.items() if len(record["values"]) > 1]
            support["category"] = item["name"]
            write_json(staging / support_path, support)
            family_cfg = settings["families"][identity]
            # A parent calibrator was fitted to different model/catalogue scores.
            # Retain it only for untouched categories carried forward verbatim.
            if cfg.get("calibration"):
                family_cfg["calibration"] = {**train._CONFIG["calibration"], **cfg["calibration"],
                                             "path": train._CONFIG["calibration"]["path"]}
                (staging / "derived" / identity / family_cfg["calibration"]["path"]).unlink(missing_ok=True)
            identities[item["name"]] = identity
            if "category_aliases" in item:
                family_cfg["category_aliases"] = item["category_aliases"]
            family_cfg.update(display_name=item["name"], ner_path=model_path,
                              reviewed_attributes=sorted(set(attributes.values()) | (set(cfg.get("reviewed_attributes", [])) if not mapping else set())),
                              reviewed_values_path=support_path)
            # Keep serving self-contained and independent of original data paths.
            for key in ("data_path", "search_log", "value_rules", "gold"):
                if key == "data_path":
                    family_cfg[key] = None
                elif key in cfg:
                    family_cfg[key] = deepcopy(cfg[key])
                    family_cfg[key]["path"] = None
            family_cfg.setdefault("gold", {})["max_query_tokens"] = audit["max_query_tokens"]
            if not parent:
                family_cfg.update(measure_matching=True, header_cues=True, brand=cfg["brand"])
            audits[item["name"]] = {**audit, "checkpoint_source": checkpoint_source, "catalog": catalog_audit,
                                    "normalization_conflicts": support["conflicts"]}
        write_json(profiles_path, profiles)
        settings["family"]["default"] = next(iter(settings["families"]))
        config_relative = registry.get("config_path", "extractor.json")
        write_json(staging / config_relative, settings)
        inherited_keys = registry.get("provenance", {}).get("training_query_sha256", [])
        trained_keys = sorted(set(inherited_keys) | {query_digest(row["query"]) for row in fit})
        provenance = {"kind": "human-reviewed DistilBERT and catalog hybrid candidate",
                      "parent_runtime_sha256": digest(Path(config["parent_runtime"]) / "runtime.json") if config.get("parent_runtime") else None,
                      "inherited_training_queries_known": False,
                      "training_query_sha256": trained_keys,
                      "reserved_query_sha256": sorted(set(prior.get("reserved_query_sha256", [])) | {query_digest(row["query"]) for row in reserved}),
                      "sources": [{**group.source, "category": group.category} for group in loaded],
                      "model_training_query_audit": "Reviewed fit queries audited; inherited checkpoint/log query membership is unknown.",
                      "candidate_categories": summary["candidate_categories"],
                      "inherited_categories": summary["inherited_categories"],
                      "review_confirmation": config.get("review_confirmation"),
                      "source_input_sha256": [{"category": item["name"],
                                               **{key: digest(Path(item[key])) for key in ("dictionary", "catalog", "attribute_map") if item.get(key)}}
                                              for item in config["categories"]]}
        def publish():
            files = {path.relative_to(staging).as_posix(): digest(path) for path in staging.rglob("*")
                     if path.is_file() and path != staging / "runtime.json"}
            write_json(staging / "runtime.json", {"format_version": 2, "backend": "hybrid", "config_path": config_relative,
                       "categories": entries, "files": files, "reviewed_queries": len(fit), "provenance": provenance})
            # A real model forward pass is part of validation, never an accuracy score.
            candidate = HybridBackend(staging)
            candidate.health()
            for category in audits:
                candidate.predict(next(row["query"] for row in fit if row["category"] == category))
            release_runtime_cache(staging)
        publish()
        confidence = calibrate_categories(staging / config_relative, identities, fit, reserved)
        release_runtime_cache(staging)
        publish()
        rename_directory(staging, output)
        evaluation = {"status": "unavailable", "reason": "Inherited DistilBERT and historical search-log training queries are unknown; reserved groups cannot establish independent accuracy.",
                      "fit_queries": len(fit), "reserved_queries": len(reserved),
                      "reserved_never_fit_in_this_run": True, "confidence_model": confidence,
                      "score_note": "Training loss and evidence scores are not accuracy."}
        audit_path = output.parent / (output.name + "-training-audit.json")
        write_json(audit_path, {"summary": summary, "categories": audits, "evaluation": evaluation,
                   "fit_examples": fit, "reserved_examples": reserved, "sources": provenance["sources"],
                   "runtime_sha256": digest(output / "runtime.json")})
        return {"runtime": str(output), "audit": str(audit_path), "categories": summary["candidate_categories"],
                "reviewed_queries": len(fit), "counts": audits, "evaluation": evaluation}
    except BaseException:
        release_runtime_cache(staging)
        shutil.rmtree(staging, ignore_errors=True)
        raise


def rename_directory(source, target):
    for attempt in range(20):
        try:
            return source.rename(target)
        except PermissionError:
            if attempt == 19:
                raise
            gc.collect()
            time.sleep(.5)


def release_runtime_cache(root):
    """Release validation-only model caches before publishing under its final path."""
    from .extractor import train, extract_hybrid, extract_ner, family, rules, taxonomy
    marker = str(Path(root).resolve())
    for cache in (train._CONFIGS, train._MERGED, extract_hybrid._ENGINES, extract_ner._STATE,
                  family._LOADED, rules._LOADED, taxonomy._LOADED):
        for key in list(cache):
            if marker in str(key):
                del cache[key]
    gc.collect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "train", "export"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--initial-model", type=Path)
        if name != "validate":
            command.add_argument("--output", type=Path, required=True)
        if name == "train":
            command.add_argument("--epochs", type=int, default=None)
    args = parser.parse_args()
    config = resolve_inputs(json.loads(args.config.read_text(encoding="utf-8")), args.config.parent)
    if args.initial_model:
        config["initial_model"] = str(args.initial_model.resolve())
    if getattr(args, "epochs", None) is not None:
        config["epochs"] = args.epochs
    if args.command == "validate":
        result = training_summary(config)
    elif args.command == "export":
        _, rows, _ = reviewed_inputs(config)
        if args.output.exists():
            raise ValueError("Refusing to overwrite an existing reviewed export")
        with args.output.open("x", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        result = {"export": str(args.output), "reviewed_queries": len(rows), "note": "Strict reviewed spans; no model trained."}
    else:
        result = train_candidate(config, args.output)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
