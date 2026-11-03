"""Strict reader for human-reviewed annotation workbooks."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from openpyxl import load_workbook

TOKEN = re.compile(r"[^\W_]+(?:[.'-][^\W_]+)*|[^\w\s]|_", re.UNICODE)
ROLES = {"ATTRIBUTE", "BRAND", "PRODUCT_LINE", "PRODUCT_TYPE", "PART_NUMBER", "PACK_QUANTITY", "OTHER"}
REQUESTS = {"Wanted", "Excluded", "At least", "At most", "More than", "Less than", "Between"}
ACTIONS = {"LABEL", "CONTINUE", "BACKGROUND", "COVERED", "UNSURE"}


def clean(value):
    return "" if value is None else str(value).strip()


def human_reviewer(value):
    """Reject explicit AI/bot attribution; a name is still a human attestation, not identity proof."""
    name = clean(value)
    if not name or re.search(r"[\x00-\x1f]", name):
        return False
    return not ("codex" in name.casefold() or re.search(
        r"^ai(?:$|[\W_])|\b(?:ai|bot|chatgpt|openai|gemini)\b|^claude(?:$|\s*\(ai\))", name, re.I))


def query_key(query):
    return " ".join(TOKEN.findall(query.casefold()))


def value_key(value):
    return " ".join(TOKEN.findall(value.casefold()))


def load_dictionary(path):
    """Return approved attribute aliases and optional approved value aliases."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    items = data.get("attributes") if isinstance(data, dict) and isinstance(data.get("attributes"), list) else data
    aliases, value_aliases = {}, {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str):
                name, names = item, []
            elif isinstance(item, dict):
                name, names = item.get("name", item.get("label")), item.get("aliases", [])
            else:
                raise ValueError(f"Invalid dictionary entry in {path}: {item!r}")
            if not isinstance(name, str) or not name.strip() or not isinstance(names, list):
                raise ValueError(f"Invalid dictionary entry in {path}: {item!r}")
            for alias in [name, *names]:
                key = clean(alias).casefold()
                if not key or (key in aliases and aliases[key] != name):
                    raise ValueError(f"Conflicting dictionary alias {alias!r} in {path}")
                aliases[key] = name
            if isinstance(item, dict):
                values = item.get("values", [])
                if not isinstance(values, list):
                    raise ValueError(f"{name}: values must be a list")
                per_attribute = value_aliases.setdefault(name, {})
                for entry in values:
                    if not isinstance(entry, dict) or not isinstance(entry.get("canonical"), str) or not isinstance(entry.get("aliases", []), list):
                        raise ValueError(f"{name}: invalid value entry {entry!r}")
                    canonical = entry["canonical"].strip()
                    if not canonical:
                        raise ValueError(f"{name}: empty canonical value")
                    for value_alias in [canonical, *entry.get("aliases", [])]:
                        key = value_key(clean(value_alias))
                        if not key or (key in per_attribute and per_attribute[key] != canonical):
                            raise ValueError(f"{name}: conflicting value alias {value_alias!r}")
                        per_attribute[key] = canonical
    elif isinstance(data, dict):
        # Legacy Motion dictionaries map catalogue header -> internal ID. Their
        # IDs are not necessarily consistent enough to infer canonical names.
        for name in data:
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"Invalid dictionary name in {path}")
            aliases[name.casefold()] = name
    else:
        raise ValueError("Dictionary must be a list, an attributes list, or a name-to-ID object")
    if not aliases:
        raise ValueError(f"Empty dictionary: {path}")
    return aliases, value_aliases


def parse_dictionary(path):
    """Return alias -> canonical attribute name for workbook validation."""
    return load_dictionary(path)[0]


def sheet_records(sheet, required):
    rows = sheet.iter_rows(values_only=True)
    header = next(rows, None)
    if header is None:
        raise ValueError(f"{sheet.title}: empty sheet")
    names = [clean(value) for value in header]
    missing = set(required) - set(names)
    if missing:
        raise ValueError(f"{sheet.title}: missing columns {sorted(missing)}")
    for number, row in enumerate(rows, 2):
        if not any(value is not None and clean(value) for value in row):
            continue
        yield number, dict(zip(names, row))


def workbook_category(book):
    if "Input Audit" not in book:
        raise ValueError("Missing Input Audit sheet; expected the new generator format")
    for row in book["Input Audit"].iter_rows(values_only=True):
        if clean(row[0]) == "Product category":
            category = clean(row[1] if len(row) > 1 else None)
            if category:
                return category
    raise ValueError("Input Audit: Product category is missing")


@dataclass
class TrainingSet:
    category: str
    examples: list[dict]
    source: dict


def load_reviewed_workbook(path, dictionary_path, expected_category=None):
    path = Path(path)
    dictionary = parse_dictionary(dictionary_path)
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        category = workbook_category(book)
        if expected_category and category.casefold() != expected_category.casefold():
            raise ValueError(f"{path}: category is {category!r}, expected {expected_category!r}")
        if expected_category:
            category = expected_category
        if "Queries" not in book or "Spans" not in book:
            raise ValueError(f"{path}: missing Queries or Spans sheet")
        query_fields = ("query_id", "query", "category_check", "use_for_training", "annotation_complete", "annotator")
        span_fields = ("query_id", "query", "token_index", "token_text", "action", "role", "attribute",
                       "normalized_value", "request_type", "start_char", "end_char", "custom_start_char", "custom_end_char")
        queries = {}
        for number, record in sheet_records(book["Queries"], query_fields):
            qid, query = clean(record["query_id"]), record["query"]
            if not qid or qid in queries or not isinstance(query, str) or not query.strip():
                raise ValueError(f"{path}: Queries row {number}: invalid or duplicate query")
            queries[qid] = record
        spans = defaultdict(list)
        for number, record in sheet_records(book["Spans"], span_fields):
            qid = clean(record["query_id"])
            if qid not in queries:
                raise ValueError(f"{path}: Spans row {number}: unknown query_id {qid!r}")
            spans[qid].append((number, record))
        examples = []
        for qid, record in queries.items():
            use = clean(record["use_for_training"]).upper()
            if use != "YES":
                continue
            if clean(record["category_check"]).upper() != "YES" or clean(record["annotation_complete"]).upper() != "YES":
                raise ValueError(f"{path}: {qid}: training YES requires category_check and annotation_complete YES")
            reviewer = clean(record["annotator"])
            if not human_reviewer(reviewer):
                raise ValueError(f"{path}: {qid}: a human annotator must sign the training row")
            query = record["query"]
            ordered = sorted(spans[qid], key=lambda item: integer(item[1]["token_index"],
                                                                 f"{path}: Spans row {item[0]}"))
            labels = validate_spans(path, qid, query, ordered, dictionary)
            examples.append({"query": query, "category": category, "labels": labels,
                             "source": {"workbook": path.name, "query_id": qid, "annotator": reviewer}})
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        dictionary_digest = hashlib.sha256(Path(dictionary_path).read_bytes()).hexdigest()
        return TrainingSet(category, examples, {"workbook": str(path), "sha256": digest,
                                                "dictionary": str(dictionary_path), "dictionary_sha256": dictionary_digest,
                                                "accepted_queries": len(examples),
                                                "total_queries": len(queries)})
    finally:
        book.close()


def integer(value, context):
    if isinstance(value, bool) or value is None or not isinstance(value, (int, float)) or int(value) != value:
        raise ValueError(f"{context}: expected an integer, got {value!r}")
    return int(value)


def validate_spans(path, qid, query, rows, dictionary):
    context = f"{path}: {qid}"
    expected = [(index, match.group(), match.start(), match.end())
                for index, match in enumerate(TOKEN.finditer(query), 1)]
    if len(rows) != len(expected):
        raise ValueError(f"{context}: expected {len(expected)} token rows, found {len(rows)}")
    labels, actions = [], []
    for (excel_row, row), (index, token, start, end) in zip(rows, expected):
        prefix = f"{context}: Spans row {excel_row}"
        observed = (integer(row["token_index"], prefix), clean(row["token_text"]),
                    integer(row["start_char"], prefix), integer(row["end_char"], prefix))
        if row["query"] != query or observed != (index, token, start, end):
            raise ValueError(f"{prefix}: source token, query, or offsets changed")
        action = clean(row["action"]).upper()
        if action not in ACTIONS or action == "UNSURE":
            raise ValueError(f"{prefix}: unresolved action {action!r}")
        actions.append(action)
        metadata = [clean(row[name]) for name in ("role", "attribute", "normalized_value", "request_type")]
        custom = [row["custom_start_char"], row["custom_end_char"]]
        if action == "LABEL":
            role, attribute, normalized, request = metadata
            if role not in ROLES or request not in REQUESTS:
                raise ValueError(f"{prefix}: LABEL needs a valid role and request_type")
            if role == "ATTRIBUTE":
                if attribute.casefold() not in dictionary:
                    raise ValueError(f"{prefix}: attribute {attribute!r} is not in the approved dictionary")
                attribute = dictionary[attribute.casefold()]
            elif attribute:
                raise ValueError(f"{prefix}: only ATTRIBUTE labels may have an attribute name")
            if any(value is not None and clean(value) for value in custom):
                if not all(value is not None and clean(value) for value in custom):
                    raise ValueError(f"{prefix}: both custom offsets are required")
                span_start, span_end = integer(custom[0], prefix), integer(custom[1], prefix)
                if not 0 <= span_start < span_end <= len(query) or not (
                        span_start < end and start < span_end):
                    raise ValueError(f"{prefix}: custom offsets must overlap the LABEL token")
            else:
                span_start, span_end = start, end
            labels.append({"start": span_start, "end": span_end, "role": role,
                           "attribute": attribute or None, "normalized_value": normalized or None,
                           "request_type": request})
        else:
            if any(metadata) or any(value is not None and clean(value) for value in custom):
                raise ValueError(f"{prefix}: {action} must not carry label fields or custom offsets")
            if action == "CONTINUE":
                if index == 1 or actions[-2] not in {"LABEL", "CONTINUE"}:
                    raise ValueError(f"{prefix}: CONTINUE needs an immediately preceding LABEL or CONTINUE")
                labels[-1]["end"] = max(labels[-1]["end"], end)
    for (excel_row, row), action in zip(rows, actions):
        start, end = int(row["start_char"]), int(row["end_char"])
        covering = [label for label in labels if label["start"] <= start and end <= label["end"]]
        if action == "COVERED" and len(covering) != 1:
            raise ValueError(f"{context}: Spans row {excel_row}: COVERED token must be in exactly one label span")
        if action == "BACKGROUND" and any(label["start"] < end and start < label["end"] for label in labels):
            raise ValueError(f"{context}: Spans row {excel_row}: BACKGROUND overlaps a label span; use COVERED")
    for left, right in zip(sorted(labels, key=lambda item: item["start"]),
                           sorted(labels, key=lambda item: item["start"])[1:]):
        if left["end"] > right["start"]:
            raise ValueError(f"{context}: overlapping LABEL spans")
    for label in labels:
        label["text"] = query[label["start"]:label["end"]]
    return labels
