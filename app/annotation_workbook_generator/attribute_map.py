"""Catalogue field review for a category's approved query attribute names.

Suggestions use only column names and catalogue value overlap. They never label
query text or silently approve a field mapping.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from difflib import SequenceMatcher
import re

from .read_inputs import (ITEM_COLUMNS, attribute_name,
                          eligible_attribute_header, open_catalog, sha256, text_value)


def profile_catalog(path, category):
    book, _, rows = open_catalog(path)
    try:
        first = next(rows, None)
        if first is None:
            raise ValueError("The catalogue sheet is empty")
        raw = [text_value(value) for value in first]
        duplicates = Counter(name for name in raw if name)
        headers = [f"{name} [column {index + 1}]" if name and duplicates[name] > 1 else name
                   for index, name in enumerate(raw)]
        item_column = next((name for name in ITEM_COLUMNS if name in headers), None)
        if not item_column:
            raise ValueError("The catalogue needs an Item Number or Motion Item Number column")
        columns = [(index, name, attribute_name(name, category))
                   for index, name in enumerate(headers)
                   if eligible_attribute_header(name, item_column)]
        columns = [(index, name, label) for index, name, label in columns if label]
        counts = Counter()
        samples = defaultdict(list)
        values = defaultdict(Counter)
        total_rows = 0
        for row in rows:
            total_rows += 1
            for index, name, _ in columns:
                value = text_value(row[index]) if index < len(row) else ""
                if not value:
                    continue
                counts[name] += 1
                values[name][value.casefold()] += 1
                if value not in samples[name] and len(samples[name]) < 4:
                    samples[name].append(value[:100])
    finally:
        book.close()

    ranked = sorted(columns, key=lambda column: (-counts[column[1]], column[1].casefold()))
    first_for_name = {}
    fields = []
    for _, source, normalized in ranked:
        decision = "map" if normalized.casefold() in first_for_name else "keep"
        first_for_name.setdefault(normalized.casefold(), source)
        fields.append({"source": source, "catalog_rows_with_value": counts[source],
                       "fill_percent": round(100 * counts[source] / total_rows, 1) if total_rows else 0.0,
                       "sample_values": samples[source], "suggested_name": normalized,
                       "decision": decision, "attribute": normalized,
                       "split_rules": [], "possible_matches": []})

    value_sets = {source: {value for value, _ in counter.most_common(60)
                           if value not in {"yes", "no", "n/a", "na"} and len(value) > 1}
                  for source, counter in values.items()}
    for field in fields:
        source = field["source"]
        candidates = []
        for other in fields:
            if other["source"] == source:
                continue
            left, right = field["suggested_name"].casefold(), other["suggested_name"].casefold()
            name_score = SequenceMatcher(None, left, right).ratio()
            a, b = value_sets.get(source, set()), value_sets.get(other["source"], set())
            overlap = len(a & b) / max(1, min(len(a), len(b))) if a and b else 0
            exact_name = left == right
            if not exact_name and name_score < .58 and (overlap < .55 or len(a & b) < 2):
                continue
            reason = ("Same normalized name" if exact_name else
                      "Similar name and values" if name_score >= .58 and overlap >= .55 else
                      "Similar name" if name_score >= .58 else "Overlapping values")
            candidates.append((int(exact_name), max(name_score, overlap), other["catalog_rows_with_value"],
                               {"source": other["source"], "name": other["suggested_name"],
                                "reason": reason, "shared_value_percent": round(overlap * 100)}))
        candidates.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3]["source"].casefold()))
        field["possible_matches"] = [item[3] for item in candidates[:3]]

    return {"category": category, "catalog_sha256": sha256(path), "catalog_filename": path.name,
            "catalog_rows": total_rows, "item_column": item_column, "fields": fields}


def validate_map(profile, submitted):
    if not isinstance(submitted, dict) or submitted.get("category") != profile["category"]:
        raise ValueError("The attribute map category does not match the saved catalogue")
    if submitted.get("catalog_sha256") != profile["catalog_sha256"]:
        raise ValueError("The catalogue changed. Reload the attribute map before saving")
    entries = submitted.get("fields")
    if not isinstance(entries, list):
        raise ValueError("The attribute map needs a decision for every catalogue field")
    expected = {field["source"] for field in profile["fields"]}
    if len(entries) != len(expected) or {item.get("source") for item in entries if isinstance(item, dict)} != expected:
        raise ValueError("Review every catalogue field exactly once")
    approved, seen_names, kept_names, result = [], {}, set(), []

    def name(value):
        cleaned = str(value or "").strip()
        if not cleaned or len(cleaned) > 80 or not re.search(r"[A-Za-z0-9]", cleaned):
            raise ValueError("Each kept or mapped field needs a short attribute name")
        key = cleaned.casefold()
        if key in seen_names and seen_names[key] != cleaned:
            raise ValueError(f"Use one spelling for {cleaned!r} throughout the map")
        if key not in seen_names:
            seen_names[key] = cleaned
            approved.append(cleaned)
        return cleaned

    for item in entries:
        source = item["source"]
        decision = item.get("decision")
        if decision not in {"keep", "map", "split", "ignore"}:
            raise ValueError(f"{source}: choose Keep distinct, Map, Split, or Ignore")
        record = {"source": source, "decision": decision}
        if decision in {"keep", "map"}:
            record["attribute"] = name(item.get("attribute"))
            if decision == "keep":
                key = record["attribute"].casefold()
                if key in kept_names:
                    raise ValueError(f"{source}: use Map to attribute when joining another field")
                kept_names.add(key)
        elif decision == "split":
            fallback = str(item.get("attribute") or "").strip()
            record["attribute"] = name(fallback) if fallback else ""
            rules = item.get("split_rules")
            if not isinstance(rules, list) or not rules:
                raise ValueError(f"{source}: add at least one exact-value split rule")
            checked, seen_values = [], set()
            for rule in rules:
                if not isinstance(rule, dict):
                    raise ValueError(f"{source}: split rules need a value and an attribute")
                value = str(rule.get("value") or "").strip()
                if not value or value.casefold() in seen_values:
                    raise ValueError(f"{source}: split values must be filled and unique")
                seen_values.add(value.casefold())
                checked.append({"value": value, "attribute": name(rule.get("attribute"))})
            record["split_rules"] = checked
        result.append(record)
    if not approved:
        raise ValueError("Keep at least one approved attribute")
    return {"format_version": 1, "category": profile["category"],
            "catalog_sha256": profile["catalog_sha256"], "fields": result,
            "approved_attributes": sorted(approved, key=str.casefold)}


DECISIONS = {"keep": "keep", "keep distinct": "keep", "distinct": "keep", "map": "map", "map to attribute": "map",
             "merge": "map", "split": "split", "split by value": "split", "ignore": "ignore", "drop": "ignore",
             "skip": "ignore", "omit": "ignore"}
AI_INSTRUCTIONS = (
    "Fill in decision and attribute for every field, then return this file as JSON with the same sources. "
    "Fields are sorted by fill_percent, the share of catalogue rows that have a value. Coverage matters more than the "
    "column name: a well-filled field is usually a real product attribute, and a field filled in under 5% of rows is "
    "usually ignore unless customers clearly search for it. When several fields hold the same attribute, "
    "for example Voltage and Motor Supply Voltage, map them to one name instead of keeping each column. "
    "decision is keep (its own attribute), map (joins other fields under the same attribute name), "
    "split (split_rules send exact catalogue values to different attributes, and attribute is an optional fallback "
    "for other values) or ignore (not a query attribute). Use short customer-facing attribute names and one spelling "
    "per name. A CSV with the columns source, decision, attribute and split_rules (value=Attribute; value=Attribute) also works.")


def ai_map_request(profile):
    return {"instructions": AI_INSTRUCTIONS, "category": profile["category"], "catalog_rows": profile["catalog_rows"],
            "fields": [{"source": field["source"], "catalog_rows_with_value": field["catalog_rows_with_value"],
                        "fill_percent": field["fill_percent"],
                        "sample_values": field["sample_values"], "suggested_name": field["suggested_name"],
                        "possible_matches": [match["source"] for match in field["possible_matches"]],
                        "decision": "", "attribute": "", "split_rules": []} for field in profile["fields"]]}


def ai_map_entries(content, filename):
    import csv
    import io
    import json
    text = content.decode("utf-8-sig")
    if filename.lower().endswith(".csv"):
        rows = [{str(key or "").strip().casefold(): value for key, value in row.items()} for row in csv.DictReader(io.StringIO(text))]
        return [{"source": row.get("source") or row.get("field"), "decision": row.get("decision"),
                 "attribute": row.get("attribute") or row.get("name"), "split_rules": row.get("split_rules")} for row in rows]
    data = json.loads(text)
    entries = data.get("fields") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("The AI map needs a fields list")
    return entries


def split_rules(value):
    if isinstance(value, list):
        rules = [{"value": str(rule.get("value") or "").strip(), "attribute": str(rule.get("attribute") or "").strip()}
                 for rule in value if isinstance(rule, dict)]
        return [rule for rule in rules if rule["value"] and rule["attribute"]]
    rules = []
    for part in str(value or "").split(";"):
        exact, separator, attribute = part.partition("=")
        if separator and exact.strip() and attribute.strip():
            rules.append({"value": exact.strip(), "attribute": attribute.strip()})
    return rules


def read_ai_map(profile, content, filename):
    """Turn an AI-made map into draft decisions; a human still reviews and approves them."""
    try:
        entries = ai_map_entries(content, filename)
    except (UnicodeDecodeError, ValueError) as problem:
        raise ValueError(f"Could not read the AI map ({problem}). Upload the JSON file or a CSV with source, decision and attribute columns")
    fields = {field["source"]: field for field in profile["fields"]}
    folded = {source.casefold(): source for source in fields}
    chosen, unknown, unclear, spelling = {}, [], [], {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("source") or "").strip()
        source = raw if raw in fields else folded.get(raw.casefold())
        if not source:
            if raw:
                unknown.append(raw)
            continue
        attribute = str(entry.get("attribute") or "").strip()
        written = str(entry.get("decision") or "").strip()
        decision = DECISIONS.get(written.casefold()) or ("keep" if attribute else None if written else "ignore")
        if decision is None:
            unclear.append((source, written))
            continue
        rules = split_rules(entry.get("split_rules")) if decision == "split" else []
        if decision == "split" and not rules:
            decision = "keep" if attribute else "ignore"
        if decision in {"keep", "map"} and not attribute:
            attribute = fields[source]["suggested_name"]
        names = ([attribute] if attribute and decision != "ignore" else []) + [rule["attribute"] for rule in rules]
        for name in names:
            spelling.setdefault(name.casefold(), name)
        chosen[source] = {"source": source, "decision": decision, "attribute": attribute if decision != "ignore" else "",
                          "split_rules": rules}
    kept = set()
    for field in sorted(chosen.values(), key=lambda item: -fields[item["source"]]["catalog_rows_with_value"]):
        if field["attribute"]:
            field["attribute"] = spelling[field["attribute"].casefold()]
        for rule in field["split_rules"]:
            rule["attribute"] = spelling[rule["attribute"].casefold()]
        if field["decision"] in {"keep", "map"}:
            key = field["attribute"].casefold()
            field["decision"] = "map" if key in kept else "keep"
            kept.add(key)
    unclear_sources = {source for source, _ in unclear}
    return {"fields": [chosen[source] for source in fields if source in chosen], "unknown": unknown,
            "unclear": [f"{source} ({written})" for source, written in unclear],
            "missing": [source for source in fields if source not in chosen and source not in unclear_sources]}
