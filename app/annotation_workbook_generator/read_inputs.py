"""Read Motion catalog and query events without changing either source file.

This helper writes a compact JSON payload for the workbook renderer. It never
suggests annotations: the only query spans it emits are mechanical text tokens.
"""

import argparse
import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter, OrderedDict
from pathlib import Path
from urllib.parse import unquote

from openpyxl import load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE


QUERY_FIELDS = ("query_string_text", "query", "search_query", "query_text")
SKU_FIELDS = ("matched_skus", "matched_sku", "skus", "sku", "item_number",
              "motion_item_number", "result_url")
ITEM_COLUMNS = ("Item Number", "Motion Item Number")
TOKEN = re.compile(r"[^\W_]+(?:[.'-][^\W_]+)*|[^\w\s]|_", re.UNICODE)
URL_SKU = re.compile(r"(?:/sku/|[?&]sku=)([A-Za-z0-9_-]+)", re.IGNORECASE)
COLUMN_SUFFIX = re.compile(r" \[column \d+\]$")
PLURAL_HEADER_WORDS = {
    "applications": "application", "coatings": "coating", "colors": "color",
    "colours": "color", "lengths": "length",
    "materials": "material", "patterns": "pattern", "sizes": "size",
    "types": "type", "widths": "width",
}
HEADER_ACRONYMS = {"ansi", "en", "fda", "id", "iso", "isea", "npt", "od", "pvc", "uv"}
AMBIGUOUS_UNQUALIFIED = {"code", "id", "name", "number", "type"}
NON_ATTRIBUTE_NAMES = {
    "id", "pim id", "item number", "motion item number", "sku", "manufacturer sku",
    "manufacturer part number", "part number", "model number", "upc", "upc no",
    "catalog number", "manufacturer catalog number", "vendor part number",
    "ean", "gtin", "isbn", "brand", "branding", "manufacturer", "product line",
    "series", "type", "product type", "product types", "primary keyword", "category",
    "product category", "product group", "product group code", "pgc",
    "minimum order quantity", "package quantity", "pack quantity",
    "web product description", "description", "additional details", "features",
    "feature", "spec sheet", "data sheet", "safety data sheet",
    "technical data sheet", "price", "list price",
    "stock", "inventory", "created at", "updated at", "last modified",
}
NON_ATTRIBUTE_TOKENS = {"barcode", "cad", "description", "document", "drawing",
                        "ean", "gtin", "harmonization", "image", "pdf", "photo",
                        "sku", "tariff", "upc", "uri", "url", "video"}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def clean_sku(value, width):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit() and len(text) <= width:
        return text.zfill(width)
    return text


def extract_skus(event, field, width):
    if not field:
        return []
    raw = event.get(field)
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        inputs = raw
    elif field in ("matched_skus", "skus") and isinstance(raw, str) and "," in raw:
        inputs = raw.split(",")
    else:
        inputs = [raw]
    found_skus = []
    for item in inputs:
        if field == "result_url" or "/sku/" in str(item).lower():
            found = URL_SKU.search(unquote(str(item)))
            sku = clean_sku(found.group(1), width) if found else None
        else:
            sku = clean_sku(item, width)
        if sku:
            found_skus.append(sku)
    return list(dict.fromkeys(found_skus))


def load_events(path):
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames:
                raise ValueError(f"CSV has no header row: {path}")
            return list(reader)
    if path.suffix.lower() == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in book.worksheets:
                rows = sheet.iter_rows(values_only=True)
                first = next(rows, None)
                if first is None:
                    continue
                headers = [str(value).strip() if value is not None else "" for value in first]
                if not any(name in headers for name in QUERY_FIELDS):
                    continue
                used = [name for name in headers if name]
                if len(used) != len(set(used)):
                    raise ValueError(f"Excel query sheet {sheet.title!r} has duplicate column names")
                return [{name: row[index] for index, name in enumerate(headers) if name}
                        for row in rows if any(value is not None and value != "" for value in row)]
            raise ValueError("Excel query file needs a header row with a query column")
        finally:
            book.close()
    if path.suffix.lower() == ".jsonl":
        with path.open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for name in ("events", "queries", "data", "records"):
            if isinstance(data.get(name), list):
                return data[name]
    raise ValueError("Query JSON must be an array or contain an events/queries/data/records array")


def choose_field(events, supplied, choices, purpose, optional=False):
    if supplied:
        return supplied
    for name in choices:
        if any(isinstance(event, dict) and name in event for event in events[:200]):
            return name
    if optional:
        return None
    raise ValueError(f"Cannot find {purpose}; specify its field explicitly")


def open_catalog(path, sheet_name=None):
    """Return a closeable catalogue, display sheet name, and row iterator."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        if sheet_name and sheet_name != "CSV":
            raise ValueError("A CSV catalogue has one sheet named CSV")
        stream = path.open(newline="", encoding="utf-8-sig")
        return stream, "CSV", csv.reader(stream)
    book = load_workbook(path, read_only=True, data_only=True)
    if sheet_name and sheet_name not in book.sheetnames:
        book.close()
        raise ValueError(f"Sheet {sheet_name!r} not found; available: {book.sheetnames}")
    sheet = book[sheet_name] if sheet_name else book.active
    return book, sheet.title, sheet.iter_rows(values_only=True)


def event_weight(event):
    """Preserve aggregate CSV counts without expanding them into duplicate rows."""
    for field in ("total_events", "add_to_cart_events"):
        value = event.get(field)
        if value not in (None, ""):
            try:
                count = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field} must be a whole-number count: {value!r}") from exc
            if count < 0:
                raise ValueError(f"{field} cannot be negative: {value!r}")
            return count
    return 1


def text_value(value):
    if value is None:
        return ""
    return ILLEGAL_CHARACTERS_RE.sub(" ", str(value)).strip()


def preview_field(fields, *terms):
    for term in terms:
        for name, value in fields.items():
            if name.lower() == term and value:
                return value
    for term in terms:
        for name, value in fields.items():
            if term in name.lower() and value:
                return value
    return ""


def header_words(header):
    """Split a catalog header without using values or a category-specific model."""
    plain = COLUMN_SUFFIX.sub("", unicodedata.normalize("NFKC", header))
    words = re.findall(r"[A-Za-z0-9]+", plain.casefold())
    words = ["color" if word in ("colour", "colours") else
             PLURAL_HEADER_WORDS.get(word, word) for word in words]
    return words


def singular_category_noun(word):
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def attribute_name(header, category):
    """Conservatively unify spelling, plurals, and a product-name prefix.

    Qualifiers such as Liner, Coating, and High Visibility remain in the name.
    The only trailing Type removed is Color Type, an explicit generic alias.
    """
    words = header_words(header)
    category_words = header_words(category)
    singular_category = category_words[:-1] + [singular_category_noun(category_words[-1])] if category_words else []
    if singular_category and words[:len(singular_category)] in (category_words, singular_category) and len(words) > len(singular_category):
        remainder = words[len(singular_category):]
        if len(remainder) != 1 or remainder[0] not in AMBIGUOUS_UNQUALIFIED:
            words = remainder
    elif singular_category and words[:1] in ([category_words[-1]], [singular_category[-1]]) and len(words) > 1:
        remainder = words[1:]
        if len(remainder) != 1 or remainder[0] not in AMBIGUOUS_UNQUALIFIED:
            words = remainder
    if words in (["product", "color"], ["item", "color"], ["color", "type"]):
        words = ["color"]
    if not words:
        return ""
    output = " ".join(word.upper() if word in HEADER_ACRONYMS else word.capitalize()
                      for word in words)
    return output.replace("Men S ", "Men's ").replace("Women S ", "Women's ")


def eligible_attribute_header(header, item_column):
    if not header or header == item_column:
        return False
    words = header_words(header)
    plain = " ".join(words)
    return bool(words) and plain not in NON_ATTRIBUTE_NAMES and not (
        set(words) & NON_ATTRIBUTE_TOKENS) and not (
        "number" in words and set(words) & {"catalog", "item", "manufacturer",
                                          "model", "part", "product", "vendor"})


def attribute_catalog_summary(headers, category, item_column):
    """Set up full-catalog counts; each normalized name is counted once per row."""
    eligible = [(index, header, attribute_name(header, category))
                for index, header in enumerate(headers)
                if eligible_attribute_header(header, item_column)]
    eligible = [(index, header, name) for index, header, name in eligible if name]
    return eligible, Counter(), {}, {}


def count_attribute_row(values, eligible, counts, sources, samples, field_map=None):
    seen_names = set()
    for index, header, name in eligible:
        if index >= len(values):
            continue
        value = text_value(values[index])
        if not value:
            continue
        if field_map is not None:
            rule = field_map[header]
            if rule["decision"] == "ignore":
                continue
            if rule["decision"] == "split":
                overrides = {entry["value"].casefold(): entry["attribute"]
                             for entry in rule["split_rules"]}
                name = overrides.get(value.casefold(), rule.get("attribute", ""))
            else:
                name = rule["attribute"]
            if not name:
                continue
        seen_names.add(name)
        sources.setdefault(name, Counter())[header] += 1
        examples = samples.setdefault(name, [])
        if value not in examples and len(examples) < 3:
            examples.append(value[:100])
    counts.update(seen_names)


def make_attribute_references(counts, sources, samples, approved_labels, category):
    approved = {}
    for label in approved_labels or []:
        approved.setdefault(attribute_name(label, category), label)
    ranked = sorted(counts, key=lambda name: (-counts[name], name.casefold()))
    references = []
    for rank, name in enumerate(ranked, start=1):
        final_name = approved.get(name, name)
        source_headers = "; ".join(
            f"{header} ({count})" for header, count in
            sorted(sources[name].items(), key=lambda pair: (-pair[1], pair[0].casefold())))
        references.append({
            "rank": rank, "attribute": final_name,
            "catalog_rows_with_value": counts[name], "source_headers": source_headers,
            "sample_values": " | ".join(samples.get(name, [])),
            "status": "APPROVED DICTIONARY NAME" if name in approved
                      else "CATALOG SUGGESTION (REVIEW BEFORE TRAINING)",
        })
    seen_dictionary_only = set()
    for label in approved_labels or []:
        key = attribute_name(label, category)
        if key not in counts and key not in seen_dictionary_only:
            references.append({"rank": None, "attribute": label,
                               "catalog_rows_with_value": 0, "source_headers": "",
                               "sample_values": "", "status": "APPROVED DICTIONARY NAME"})
            seen_dictionary_only.add(key)
    return references, references[:30]


def load_attribute_map(path, category, catalog_path, eligible):
    if not path:
        return None, []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (data.get("format_version") != 1 or data.get("category") != category or
            data.get("catalog_sha256") != sha256(catalog_path)):
        raise ValueError("Approved attribute map does not match this category and catalogue")
    entries = data.get("fields", [])
    mapping = {entry["source"]: entry for entry in entries}
    if len(mapping) != len(entries) or set(mapping) != {header for _, header, _ in eligible}:
        raise ValueError("Approved attribute map does not cover the catalogue's attribute columns")
    names = data.get("approved_attributes")
    if not isinstance(names, list) or not names:
        raise ValueError("Approved attribute map has no query attributes")
    return mapping, names


def mapped_attribute_references(counts, sources, samples, names):
    ranked = sorted(names, key=lambda name: (-counts[name], name.casefold()))
    references = []
    for rank, name in enumerate(ranked, 1):
        source_headers = "; ".join(
            f"{header} ({count})" for header, count in
            sorted(sources.get(name, {}).items(), key=lambda pair: (-pair[1], pair[0].casefold())))
        references.append({"rank": rank, "attribute": name,
                           "catalog_rows_with_value": counts[name],
                           "source_headers": source_headers,
                           "sample_values": " | ".join(samples.get(name, [])),
                           "status": "APPROVED CATEGORY ATTRIBUTE"})
    return references, references[:30]


def load_dictionary_labels(path):
    if not path:
        return None
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("attributes"), list):
        items = data["attributes"]
    else:
        raise ValueError("Dictionary must be a list or an object with an attributes list")
    labels = []
    for item in items:
        label = item if isinstance(item, str) else item.get("name", item.get("label", ""))
        if text_value(label):
            labels.append(text_value(label))
    if not labels:
        raise ValueError("Dictionary contains no attribute names")
    return list(dict.fromkeys(labels))


def build(args):
    catalog_path, query_path = Path(args.catalog), Path(args.queries)
    events = load_events(query_path)
    query_field = choose_field(events, args.query_field, QUERY_FIELDS, "query text")
    sku_field = choose_field(events, args.sku_field, SKU_FIELDS, "matched SKU",
                             optional=query_path.suffix.lower() in {".csv", ".xlsx"})
    atc_path = Path(args.atc_pairs) if getattr(args, "atc_pairs", None) else None
    if atc_path and (query_path.suffix.lower() not in {".csv", ".xlsx"} or sku_field):
        raise ValueError("Add-to-cart pairs can accompany only a query-summary CSV or Excel file without SKUs")
    groups = OrderedDict()
    counters = Counter()
    for event in events:
        counters["events"] += 1
        if not isinstance(event, dict):
            counters["non_object_events"] += 1
            continue
        query = event.get(query_field)
        if query_path.suffix.lower() == ".xlsx" and isinstance(query, (int, float)) and not isinstance(query, bool):
            query = str(int(query)) if isinstance(query, float) and query.is_integer() else str(query)
        if not isinstance(query, str) or not query.strip():
            counters["blank_queries"] += 1
            continue
        safe_query = ILLEGAL_CHARACTERS_RE.sub(" ", query)
        if safe_query != query:
            counters["query_control_characters_replaced"] += 1
        query = safe_query
        skus = extract_skus(event, sku_field, args.sku_width)
        weight = event_weight(event)
        if not skus:
            counters["events_without_sku"] += 1
        record = groups.setdefault(query, {"query": query, "events": 0, "skus": Counter(),
                                           "years": set()})
        record["events"] += weight
        if event.get("year"):
            record["years"].add(str(event["year"]).strip())
        for sku in skus:
            record["skus"][sku] += weight
    if args.limit:
        groups = OrderedDict(list(groups.items())[:args.limit])
    if atc_path:
        if atc_path.suffix.lower() != ".csv":
            raise ValueError("Add-to-cart pairs must be a CSV file")
        pairs = load_events(atc_path)
        if pairs and not {"query", "result_url"}.issubset(pairs[0]):
            raise ValueError("Add-to-cart CSV needs query and result_url columns")
        counters["atc_pair_rows"] = len(pairs)
        for pair in pairs:
            query = pair.get("query")
            query = ILLEGAL_CHARACTERS_RE.sub(" ", query) if isinstance(query, str) else query
            record = groups.get(query)
            year = str(pair.get("year") or "").strip()
            if not record or (record["years"] and year not in record["years"]):
                counters["atc_pairs_outside_selected_queries"] += 1
                continue
            skus = extract_skus(pair, "result_url", args.sku_width)
            if not skus:
                counters["atc_pairs_without_sku"] += 1
                continue
            weight = event_weight(pair)
            for sku in skus:
                record["skus"][sku] += weight
            counters["atc_pairs_joined"] += 1
        if pairs and not counters["atc_pairs_joined"]:
            raise ValueError("No add-to-cart pairs matched the selected queries and year; choose the matching atc_pairs.csv")
    wanted = {sku for record in groups.values() for sku in record["skus"]}

    book, sheet_name, rows = open_catalog(catalog_path, args.sheet)
    first = next(rows, None)
    if first is None:
        book.close()
        raise ValueError("The catalogue is empty")
    raw_headers = [text_value(v) for v in first]
    repeated = Counter(h for h in raw_headers if h)
    headers = [f"{h} [column {i + 1}]" if h and repeated[h] > 1 else h
               for i, h in enumerate(raw_headers)]
    item_column = args.item_column or next((x for x in ITEM_COLUMNS if x in headers), None)
    if item_column is None or item_column not in headers:
        raise ValueError(f"Item Number column missing; specify --item-column. Headers: {headers[:20]}")
    item_index = headers.index(item_column)
    matches = {}
    eligible, attribute_counts, attribute_sources, attribute_samples = attribute_catalog_summary(
        headers, args.category, item_column)
    field_map, mapped_names = load_attribute_map(args.attribute_map, args.category, catalog_path, eligible)
    for excel_row, values in enumerate(rows, start=2):
        counters["catalog_rows"] += 1
        count_attribute_row(values, eligible, attribute_counts,
                            attribute_sources, attribute_samples, field_map)
        sku = clean_sku(values[item_index] if item_index < len(values) else None,
                        args.sku_width)
        if not sku or sku not in wanted:
            continue
        fields = {h: text_value(values[i]) for i, h in enumerate(headers)
                  if h and i < len(values) and values[i] is not None and text_value(values[i])}
        product = {"sku": sku, "catalog_row": excel_row, "fields": fields,
                   "description": preview_field(fields, "web product description", "description"),
                   "manufacturer": preview_field(fields, "manufacturer", "branding"),
                   "mpn": preview_field(fields, "manufacturer part number"),
                   "product_type": preview_field(fields, "primary keyword", "product types", "product type")}
        matches.setdefault(sku, []).append(product)
    book.close()

    queries, spans, products, values = [], [], [], []
    for number, record in enumerate(groups.values(), start=1):
        qid = f"Q{number:05d}"
        sku_counts = record["skus"]
        matched = [sku for sku in sku_counts if sku in matches]
        missing = [sku for sku in sku_counts if sku not in matches]
        duplicates = [sku for sku in matched if len(matches[sku]) > 1]
        if duplicates:
            join_status = "DUPLICATE ITEM NUMBER"
        elif matched and missing:
            join_status = "SOME SKUS MISSING"
        elif matched:
            join_status = "MATCHED"
        elif sku_counts:
            join_status = "NO SKU MATCH"
        else:
            join_status = "NO SKU IN JSON"
        descriptions = list(dict.fromkeys(p["description"] for sku in matched
                                          for p in matches[sku] if p["description"]))
        token_rows = [(m.start(), m.end(), m.group()) for m in TOKEN.finditer(record["query"])]
        queries.append({"query_id": qid, "query": record["query"],
                        "event_count": record["events"], "token_count": len(token_rows),
                        "matched_skus": ", ".join(matched), "missing_skus": ", ".join(missing),
                        "join_status": join_status,
                        "product_preview": " | ".join(descriptions[:2])[:500]})
        for index, (start, end, token) in enumerate(token_rows, start=1):
            spans.append({"query_id": qid, "query": record["query"],
                          "token_index": index, "token_text": token,
                          "start_char": start, "end_char": end})
        for sku in sku_counts:
            if sku not in matches:
                products.append({"query_id": qid, "sku": sku, "catalog_row": None,
                                 "match_status": "MISSING", "event_count": sku_counts[sku],
                                 "description": "", "manufacturer": "", "mpn": "",
                                 "product_type": ""})
                continue
            for product in matches[sku]:
                products.append({"query_id": qid, "sku": sku,
                                 "catalog_row": product["catalog_row"],
                                 "match_status": "DUPLICATE" if len(matches[sku]) > 1 else "MATCHED",
                                 "event_count": sku_counts[sku],
                                 "description": product["description"],
                                 "manufacturer": product["manufacturer"],
                                 "mpn": product["mpn"],
                                 "product_type": product["product_type"]})
    seen_catalog_rows = set()
    for sku in sorted(wanted):
        for product in matches.get(sku, []):
            if product["catalog_row"] in seen_catalog_rows:
                continue
            seen_catalog_rows.add(product["catalog_row"])
            for name, value in product["fields"].items():
                if name != item_column:
                    values.append({"sku": sku, "catalog_row": product["catalog_row"],
                                   "catalog_field": name, "catalog_value": value[:3000]})

    labels = load_dictionary_labels(args.dictionary)
    if field_map is not None:
        attribute_references, dropdown_choices = mapped_attribute_references(
            attribute_counts, attribute_sources, attribute_samples, mapped_names)
    else:
        attribute_references, dropdown_choices = make_attribute_references(
            attribute_counts, attribute_sources, attribute_samples, labels, args.category)
    label_rows = [{"attribute": entry["attribute"], "source": entry["status"],
                   "sample_values": entry["sample_values"]}
                  for entry in attribute_references]
    missing_skus = Counter({sku: sum(g["skus"][sku] for g in groups.values())
                            for sku in wanted if sku not in matches})
    return {"meta": {"category": args.category, "catalog_name": catalog_path.name,
                     "catalog_sha256": sha256(catalog_path), "query_name": query_path.name,
                     "query_sha256": sha256(query_path), "sheet": sheet_name,
                     "item_column": item_column, "query_field": query_field,
                     "sku_field": sku_field or "None (query-only source)",
                     "atc_pairs_name": atc_path.name if atc_path else "",
                     "atc_pairs_sha256": sha256(atc_path) if atc_path else "",
                     "sku_width": args.sku_width,
                     "dictionary_name": Path(args.dictionary).name if args.dictionary else "",
                     "attribute_map_name": Path(args.attribute_map).name if args.attribute_map else "",
                     "all_events": len(events), "included_queries": len(queries),
                     "selected_event_count": sum(g["events"] for g in groups.values()),
                     "matched_sku_count": len(wanted) - len(missing_skus),
                     "missing_sku_count": len(missing_skus),
                     "duplicate_sku_count": sum(len(matches[s]) > 1 for s in matches),
                     "eligible_catalog_attribute_headers": len(eligible),
                     "normalized_catalog_attributes": len(attribute_counts),
                     "dropdown_attribute_count": len(dropdown_choices),
                     "counters": dict(counters)},
            "queries": queries, "spans": spans, "products": products,
            "catalog_values": values, "labels": label_rows,
            "attribute_choices": dropdown_choices,
            "missing_skus": [{"sku": sku, "event_count": count}
                             for sku, count in missing_skus.most_common()]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--queries", required=True)
    parser.add_argument("--category", required=True)
    parser.add_argument("--payload", required=True)
    parser.add_argument("--sheet")
    parser.add_argument("--item-column")
    parser.add_argument("--query-field")
    parser.add_argument("--sku-field")
    parser.add_argument("--dictionary")
    parser.add_argument("--attribute-map")
    parser.add_argument("--atc-pairs", help="Optional query-to-SKU add-to-cart CSV")
    parser.add_argument("--sku-width", type=int, default=8)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.sku_width < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--sku-width and --limit must be positive")
    payload = build(args)
    Path(args.payload).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"queries": len(payload["queries"]), "tokens": len(payload["spans"]),
                      "product_rows": len(payload["products"]),
                      "catalog_value_rows": len(payload["catalog_values"]),
                      "missing_skus": payload["meta"]["missing_sku_count"]}))


if __name__ == "__main__":
    main()
