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
