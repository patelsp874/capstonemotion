#!/usr/bin/env python3
"""Build the same blank review workbook using only Python and openpyxl.

The bundled template contains the detailed human instructions and formatting.
All query, SKU, catalog, attribute, and audit rows are replaced from the input
files; none of the template's example data is retained.
"""

from __future__ import annotations

import argparse
from copy import copy
import json
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .read_inputs import build


HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "portable_template.xlsx"


def replace_grid(sheet, rows, columns, preserve_other_columns=False):
    """Keep the template's header, formats and controls while replacing data."""
    styles = [copy(sheet.cell(2, col)._style) for col in range(1, len(columns) + 1)]
    row_height = sheet.row_dimensions[2].height or 26
    if preserve_other_columns:
        for row in sheet.iter_rows(min_row=2, min_col=1, max_col=len(columns)):
            for cell in row:
                cell.value = None
    elif sheet.max_row > 1:
        sheet.delete_rows(2, sheet.max_row - 1)
    for row_number, record in enumerate(rows, start=2):
        sheet.row_dimensions[row_number].height = row_height
        for col_number, key in enumerate(columns, start=1):
            cell = sheet.cell(row_number, col_number)
            cell.value = record.get(key)
            if isinstance(cell.value, str):
                cell.data_type = "s"  # Query/catalogue strings are literal text, including leading =.
            cell._style = styles[col_number - 1]
    end = len(rows) + 1
    for table in list(sheet.tables.values()):
        if not rows:
            del sheet.tables[table.name]
        else:
            ref = f"A1:{get_column_letter(len(columns))}{end}"
            table.ref = ref
            if table.autoFilter:
                table.autoFilter.ref = ref
    return end


def update_validations(sheet, last_row, choices=True):
    if not sheet.data_validations:
        return
    for validation in list(sheet.data_validations.dataValidation):
        if last_row < 2 or (validation.formula1 == "AnnotationAttributeChoices" and not choices):
            sheet.data_validations.dataValidation.remove(validation)
            continue
        first = min(group.min_col for group in validation.sqref.ranges)
        letter = get_column_letter(first)
        validation.sqref = f"{letter}2:{letter}{last_row}"


def replace_instruction_metadata(book, meta):
    replacements = {
        "__CATEGORY__": meta["category"],
        "__CATALOG__.xlsx": meta["catalog_name"],
        "__QUERIES__.json": meta["query_name"],
        "Sample Catalog": meta["sheet"],
    }
    for name in ("Start Here", "Reviewer Guide"):
        for row in book[name]:
            for cell in row:
                if isinstance(cell.value, str):
                    value = cell.value
                    for old, new in replacements.items():
                        value = value.replace(old, new)
                    cell.value = value
    start = book["Start Here"]
    for row in start:
        if row[1].value == "Files used":
            row[2].value = (
                f"The query source is {meta['query_name']}; the catalog is "
                f"{meta['catalog_name']}, sheet {meta['sheet']}. The field "
                f"{meta['query_field']} supplies query text. "
                + (f"{meta['atc_pairs_name']} supplies add-to-cart query/SKU evidence where available. "
                   if meta['atc_pairs_name'] else f"{meta['sku_field']} supplies matched SKUs when present. ")
                + f"{meta['item_column']} is the catalog join key. Source hashes are on Input Audit."
            )
        elif row[1].value == "Matched product evidence" and meta["atc_pairs_name"]:
            row[2].value = (
                "For this CSV export, matched SKUs come from add-to-cart pairs only. "
                "They do not list every product shown, clicked, or considered. "
                "Many queries have no SKU evidence here. Use the catalogue rows as context "
                "only; annotate words actually present in the query."
            )
        elif row[1].value == "Attribute names" and meta["attribute_map_name"]:
            row[2].value = (
                "For an ATTRIBUTE span, use the approved category attribute names "
                "in the Spans dropdown. Attribute Choices shows the 30 most populated "
                "approved names, the Motion source fields behind them, and sample values. "
                "Label Reference lists every approved name, including any outside the "
                "dropdown. The field map was approved once for this category; each query "
                "label is still a separate human decision."
            )
    if meta["attribute_map_name"]:
        guide = book["Reviewer Guide"]
        for row in guide:
            if row[1].value == "attribute":
                row[2].value = (
                    "Fill only when role is ATTRIBUTE. The dropdown lists up to 30 approved "
                    "category attributes, ranked by catalogue coverage. Label Reference "
                    "lists all approved names. Attribute Choices shows their original "
                    "Motion source headers."
                )
                row[3].value = (
                    "Use one approved name consistently across all queries. The original "
                    "Motion fields remain evidence, not query labels."
                )
            elif row[1].value == "Attribute Choices":
                row[2].value = (
                    "This tab contains the top 30 approved query attribute names in the "
                    "Spans dropdown, ranked by catalogue rows with a mapped value. It "
                    "shows the Motion headers that contributed and sample values."
                )
            elif row[1].value == "Label Reference":
                row[2].value = (
                    "Use the role and action keys. This tab lists all approved query "
                    "attribute names for this category."
                )
    book["Label Reference"]["E10"] = (
        f"Approved dictionary supplied: {meta['dictionary_name']}"
        if meta["dictionary_name"] else
        "Normalized catalogue names are provisional; approve a category dictionary before training."
    )


def replace_audit(sheet, meta, missing):
    facts = [
        ("Product category", meta["category"]),
        ("Catalog file", meta["catalog_name"]),
        ("Catalog SHA-256", meta["catalog_sha256"]),
        ("Catalog sheet", meta["sheet"]),
        ("Item Number column", meta["item_column"]),
        ("Query file", meta["query_name"]),
        ("Query SHA-256", meta["query_sha256"]),
        ("Optional add-to-cart file", meta.get("atc_pairs_name") or "None"),
        ("Add-to-cart SHA-256", meta.get("atc_pairs_sha256") or "None"),
        ("Query text field", meta["query_field"]),
        ("Matched SKU field", meta["sku_field"]),
        ("SKU digit width", meta["sku_width"]),
        ("Query source rows", meta["all_events"]),
        ("Queries in this workbook", meta["included_queries"]),
        ("Search events in this workbook", meta["selected_event_count"]),
        ("Add-to-cart pair rows joined", meta["counters"].get("atc_pairs_joined", 0)),
        ("Add-to-cart pairs outside selected queries", meta["counters"].get("atc_pairs_outside_selected_queries", 0)),
        ("Matched distinct SKUs", meta["matched_sku_count"]),
        ("Missing distinct SKUs", meta["missing_sku_count"]),
        ("Duplicate distinct catalog SKUs", meta["duplicate_sku_count"]),
        ("Eligible catalogue attribute columns", meta["eligible_catalog_attribute_headers"]),
        ("Normalized catalogue attributes", meta["normalized_catalog_attributes"]),
        ("Attribute dropdown choices", meta["dropdown_attribute_count"]),
        ("Approved attribute map", meta["attribute_map_name"] or "None; catalogue names are provisional"),
        ("Source rows with blank query", meta["counters"].get("blank_queries", 0)),
        ("Query rows with invalid Excel characters cleaned", meta["counters"].get("query_control_characters_replaced", 0)),
        ("Query source rows without a SKU", meta["counters"].get("events_without_sku", 0)),
    ]
    if sheet.max_row > 1:
        sheet.delete_rows(2, sheet.max_row - 1)
    for number, (label, value) in enumerate(facts, start=2):
        sheet.cell(number, 1, label)
        sheet.cell(number, 2, value)
    for number, record in enumerate(missing, start=2):
        sheet.cell(number, 4, record["sku"]).number_format = "@"
        sheet.cell(number, 5, record["event_count"])


def create_book(payload, output):
    if not TEMPLATE.is_file():
        raise FileNotFoundError(f"Workbook template is missing: {TEMPLATE}")
    book = load_workbook(TEMPLATE)
    meta = payload["meta"]
    replace_instruction_metadata(book, meta)

    queries = [{
        "query_id": q["query_id"], "query": q["query"], "event_count": q["event_count"],
        "token_count": q["token_count"], "matched_skus": q["matched_skus"],
        "join_status": q["join_status"], "product_preview": q["product_preview"],
        "category_check": None, "use_for_training": None, "annotation_complete": None,
        "annotator": None, "review_notes": None, "missing_skus": q["missing_skus"],
    } for q in payload["queries"]]
    query_columns = ["query_id", "query", "event_count", "token_count", "matched_skus",
                     "join_status", "product_preview", "category_check", "use_for_training",
                     "annotation_complete", "annotator", "review_notes", "missing_skus"]
    end = replace_grid(book["Queries"], queries, query_columns)
    update_validations(book["Queries"], end)

    spans = [{**s, "action": None, "role": None, "attribute": None,
              "normalized_value": None, "request_type": None, "notes": None,
              "annotator": None, "custom_start_char": None, "custom_end_char": None}
             for s in payload["spans"]]
    span_columns = ["query_id", "query", "token_index", "token_text", "action", "role",
                    "attribute", "normalized_value", "request_type", "start_char",
                    "end_char", "notes", "annotator", "custom_start_char", "custom_end_char"]
    end = replace_grid(book["Spans"], spans, span_columns)
    update_validations(book["Spans"], end, bool(payload["attribute_choices"]))

    replace_grid(book["Matched Products"], payload["products"],
                 ["query_id", "sku", "event_count", "match_status", "catalog_row",
                  "description", "manufacturer", "mpn", "product_type"])
    replace_grid(book["Catalog Values"], payload["catalog_values"],
                 ["sku", "catalog_row", "catalog_field", "catalog_value"])
    replace_grid(book["Attribute Choices"], payload["attribute_choices"],
                 ["rank", "attribute", "catalog_rows_with_value", "status",
                  "source_headers", "sample_values"])
    replace_grid(book["Label Reference"], payload["labels"],
                 ["attribute", "source", "sample_values"], preserve_other_columns=True)
    if payload["attribute_choices"]:
        book.defined_names["AnnotationAttributeChoices"].attr_text = (
            f"'Attribute Choices'!$B$2:$B${len(payload['attribute_choices']) + 1}"
        )
    else:
        del book.defined_names["AnnotationAttributeChoices"]
    replace_audit(book["Input Audit"], meta, payload["missing_skus"])

    output = Path(output).resolve()
    if output.exists():
        raise ValueError(f"Refusing to overwrite an existing workbook: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    book.save(output)
    book.close()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("catalog", "queries", "category", "output"):
        parser.add_argument(f"--{flag}", required=True)
    for flag in ("sheet", "item-column", "query-field", "sku-field", "dictionary", "attribute-map"):
        parser.add_argument(f"--{flag}")
    parser.add_argument("--atc-pairs", help="Optional query-to-SKU add-to-cart CSV")
    parser.add_argument("--sku-width", type=int, default=8)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.sku_width < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--sku-width and --limit must be positive")
    payload = build(args)
    output = create_book(payload, args.output)
    print(json.dumps({"output": str(output), "queries": len(payload["queries"]),
                      "tokens": len(payload["spans"]),
                      "matched_products": len(payload["products"]),
                      "missing_skus": payload["meta"]["missing_sku_count"]}))


if __name__ == "__main__":
    main()
