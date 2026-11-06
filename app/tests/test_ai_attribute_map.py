"""An AI-made attribute map becomes a draft that a human still approves."""
from io import BytesIO
import json

import pytest

from annotation_workbook_generator.attribute_map import read_ai_map
from test_annotation_review import reviewer  # noqa: F401 (shared pytest fixture)
from test_management_workflow import draft, post

CATALOG = (b"Item Number,Web Product Description,Color,Colour,Material,Size\n"
           b"1,Glove,Blue,Blue,Nitrile,L\n2,Glove,Red,Red,Latex,M\n3,Glove,Red,,Vinyl,S\n")


def profile(*sources):
    return {"fields": [{"source": source, "catalog_rows_with_value": 10 - index, "suggested_name": source}
                       for index, source in enumerate(sources)]}


def test_ai_decisions_are_cleaned_up_into_a_valid_draft():
    content = json.dumps({"fields": [
        {"source": "colour", "decision": "Map to attribute", "attribute": "colour"},
        {"source": "Color", "decision": "keep", "attribute": "Colour"},
        {"source": "Material", "attribute": "Material"},
        {"source": "Size", "decision": "split", "split_rules": [{"value": "L", "attribute": "Large"}]},
        {"source": "Brand", "decision": "keep", "attribute": "Brand"},
        {"source": "Notes", "decision": "drop"}]}).encode()
    result = read_ai_map(profile("Color", "Colour", "Material", "Size", "Notes", "Style"), content, "map.json")
    fields = {field["source"]: field for field in result["fields"]}
    assert fields["Color"] == {"source": "Color", "decision": "keep", "attribute": "colour", "split_rules": []}
    assert fields["Colour"]["decision"] == "map" and fields["Colour"]["attribute"] == "colour"
    assert fields["Material"]["decision"] == "keep"
    assert fields["Size"]["split_rules"] == [{"value": "L", "attribute": "Large"}]
    assert fields["Notes"] == {"source": "Notes", "decision": "ignore", "attribute": "", "split_rules": []}
    assert result["unknown"] == ["Brand"] and result["missing"] == ["Style"]


def test_a_csv_map_is_read_too():
    content = ("Source,Decision,Attribute,Split_rules\nColor,keep,Color,\nSize,split,,L=Large; S=Small\n"
               "Notes,ignore,,\nStyle,keep,,\n").encode("utf-8-sig")
    result = read_ai_map(profile("Color", "Size", "Notes", "Style"), content, "map.csv")
    fields = {field["source"]: field for field in result["fields"]}
    assert fields["Size"]["split_rules"] == [{"value": "L", "attribute": "Large"}, {"value": "S", "attribute": "Small"}]
    assert fields["Style"]["attribute"] == "Style" and not result["missing"]


@pytest.mark.parametrize("content, name", [(b"not json", "map.json"), (b"\xff\xfe\x00", "map.json"), (b'{"fields": 3}', "map.json")])
def test_an_unreadable_map_says_what_to_upload(content, name):
    with pytest.raises(ValueError, match="Upload the JSON file"):
        read_ai_map(profile("Color"), content, name)


def test_the_ai_map_round_trip_saves_a_draft_that_approves(reviewer):  # noqa: F811
    category, generation = draft(reviewer, catalog=CATALOG)
    path = f"/categories/{category['id']}"
    request = reviewer.get("/api/workflow" + path + "/ai-map-request")
    assert request.status_code == 200 and "attachment" in request.headers["Content-Disposition"]
    asked = request.json
    assert asked["instructions"] and {field["source"] for field in asked["fields"]} >= {"Color", "Colour", "Material"}
    assert "fill_percent" in asked["instructions"]
    fills = [field["fill_percent"] for field in asked["fields"]]
    assert fills == sorted(fills, reverse=True) and asked["fields"][0]["fill_percent"] == 100.0
    assert next(field for field in asked["fields"] if field["source"] == "Colour")["fill_percent"] == 66.7
    for field in asked["fields"]:
        field.update(decision="map", attribute="Color" if field["source"].startswith("Colo") else field["suggested_name"])
    response = post(reviewer, path + "/ai-map", data={"map": (BytesIO(json.dumps(asked).encode()), "ai.json")})
    assert response.status_code == 200, response.json
    assert response.json["decided"] == len(asked["fields"]) and not response.json["missing"]
    saved = reviewer.get("/api/workflow" + path + "/profile").json
    fields = {field["source"]: field for field in saved["draft"]["fields"]}
    assert saved["draft"]["from_ai_map"] == "ai.json"
    assert sorted(fields[source]["decision"] for source in ("Color", "Colour")) == ["keep", "map"]
    approved = post(reviewer, path + "/approve", json={
        "category": saved["category"], "catalog_sha256": saved["catalog_sha256"], "fields": saved["draft"]["fields"],
        "reviewed_by": "Human Test Reviewer", "confirm_reviewed": True, "generation_id": generation["id"]})
    assert approved.status_code == 200, approved.json
    assert "Color" in approved.json["approval"]["attributes"]


@pytest.mark.parametrize("data, error", [({}, "Choose the AI"), ({"map": (BytesIO(b"x"), "map.txt")}, ".json or .csv"),
                                         ({"map": (BytesIO(b'[{"source": "Nope"}]'), "map.json")}, "None of the AI map")])
def test_bad_ai_map_uploads_are_refused(reviewer, data, error):  # noqa: F811
    category, _ = draft(reviewer, catalog=CATALOG)
    response = post(reviewer, f"/categories/{category['id']}/ai-map", data=data)
    assert response.status_code == 400 and error in response.json["error"]


def test_blank_split_rules_and_unknown_decisions_are_reported():
    import json as _json
    content = _json.dumps([{"source": "Size", "decision": "split", "split_rules": [{"value": "", "attribute": ""}]},
                           {"source": "Color", "decision": "include"}]).encode()
    result = read_ai_map(profile("Size", "Color"), content, "map.json")
    fields = {field["source"]: field for field in result["fields"]}
    assert fields["Size"]["decision"] == "ignore" and fields["Size"]["split_rules"] == []
    assert "Color" not in fields and result["unclear"] == ["Color (include)"] and result["missing"] == []
