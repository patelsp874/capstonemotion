"""Synthetic workbook lifecycle checks without client data."""
from argparse import Namespace
import json

from openpyxl import Workbook, load_workbook
import pytest

from annotation_workbook_generator.attribute_map import profile_catalog, validate_map
from annotation_workbook_generator.generate_portable_workbook import create_book
from annotation_workbook_generator.read_inputs import build
from query_pipeline.workbooks import load_reviewed_workbook


@pytest.fixture()
def catalog(tmp_path):
    path = tmp_path / "catalog.xlsx"
    book = Workbook()
    book.active.append(["Item Number", "Web Product Description", "Color", "Material"])
    book.active.append(["00000001", "Synthetic sample", "Blue", "Cotton"])
    book.save(path)
    book.close()
    return path


def test_profile_map_and_blank_workbook_require_human_review(catalog, tmp_path):
    profile = profile_catalog(catalog, "Gloves")
    mapping = validate_map(profile, profile)
    assert set(mapping["approved_attributes"]) == {"Color", "Material"}
    map_path, dictionary = tmp_path / "map.json", tmp_path / "dictionary.json"
    map_path.write_text(json.dumps(mapping), encoding="utf-8")
    dictionary.write_text(json.dumps(mapping["approved_attributes"]), encoding="utf-8")
    queries = tmp_path / "queries.csv"
    queries.write_text('query_string_text,total_events\nblue gloves,2\n=15 mm ball bearing,1\n', encoding="utf-8")
    args = Namespace(catalog=str(catalog), queries=str(queries), category="Gloves",
                     sheet=None, item_column=None, query_field=None, sku_field=None,
                     dictionary=str(dictionary), attribute_map=str(map_path), atc_pairs=None,
                     sku_width=8, limit=None)
    output = create_book(build(args), tmp_path / "review.xlsx")
    assert load_reviewed_workbook(output, dictionary, "Gloves").examples == []
    book = load_workbook(output)
    sheet = book["Queries"]
    columns = {cell.value: cell.column for cell in sheet[1]}
    for field in ["category_check", "use_for_training", "annotation_complete"]:
        sheet.cell(2, columns[field], "YES")
    sheet.cell(2, columns["annotator"], "Aisha Reviewer")
    assert sheet.cell(3, columns["query"]).value == "=15 mm ball bearing"
    assert sheet.cell(3, columns["query"]).data_type == "s"
    spans = book["Spans"]
    cols = {cell.value: cell.column for cell in spans[1]}
    for row in range(2, spans.max_row + 1):
        if spans.cell(row, cols["query_id"]).value != "Q00001":
            continue
        text = spans.cell(row, cols["token_text"]).value
        values = {"action": "LABEL", "role": "ATTRIBUTE" if text == "blue" else "PRODUCT_TYPE",
                  "attribute": "Color" if text == "blue" else None,
                  "normalized_value": "Blue" if text == "blue" else "Gloves",
                  "request_type": "Wanted", "annotator": "Test Reviewer"}
        for field, value in values.items():
            spans.cell(row, cols[field]).value = value
    book.save(output)
    book.close()
    loaded = load_reviewed_workbook(output, dictionary, "Gloves")
    assert len(loaded.examples) == 1
    assert loaded.examples[0]["labels"][0]["normalized_value"] == "Blue"
    assert loaded.examples[0]["category"] == "Gloves"
    assert load_reviewed_workbook(output, dictionary, "gloves").examples[0]["category"] == "gloves"
    with pytest.raises(ValueError, match="expected"):
        load_reviewed_workbook(output, dictionary, "Ball Bearings")


def test_attribute_approval_rejects_stale_or_incomplete_decisions(catalog):
    profile = profile_catalog(catalog, "Gloves")
    with pytest.raises(ValueError, match="catalogue changed"):
        validate_map(profile, {**profile, "catalog_sha256": "stale"})
    with pytest.raises(ValueError, match="every catalogue field"):
        validate_map(profile, {**profile, "fields": profile["fields"][:-1]})
