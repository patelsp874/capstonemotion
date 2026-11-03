import pytest

from app.extractor import extract, family_names, trained_families
from app.extractor.train import load_config


def test_family_settings_lay_over_shared_settings():
    shared, bearings = load_config(), load_config("bearings")
    assert bearings["family_name"] == "bearings"
    assert bearings["data_path"] != shared["data_path"]
    assert bearings["accept_threshold"] == shared["accept_threshold"]
    assert bearings["brand"]["catalog_columns"] == ["Manufacturer"]
    assert bearings["brand"]["attribute"] == shared["brand"]["attribute"]


def test_unknown_family_is_refused():
    with pytest.raises(ValueError):
        load_config("forklifts")


def test_every_configured_family_is_trained():
    assert sorted(trained_families()) == sorted(family_names())


@pytest.mark.parametrize("query, family", [
    ("large nitrile glove 15 gauge", "gloves"),
    ("small non nitrile gloves blue", "gloves"),
    ("deep groove ball bearing 25 mm bore", "bearings"),
    ("bearing without snap ring", "bearings"),
])
def test_query_is_routed_to_its_family(query, family):
    assert extract(query)["family"]["name"] == family


def test_a_bearing_query_asserts_bearing_attributes():
    result = extract("bearing without snap ring")
    attributes = {a["candidates"][0]["attribute"] for a in result["assertions"]}
    assert "Snap Ring Included" in attributes


def test_catalog_brand_resolves_without_a_model():
    result = extract("timken angular contact bearing")
    brands = [a for a in result["assertions"] if a["source"] == "brand"]
    assert [b["candidates"][0]["value"] for b in brands] == ["TIMKEN"]


def test_a_requested_family_skips_routing():
    result = extract("steel", "gloves")
    assert result["family"]["name"] == "gloves"
    assert result["family"]["how"] == "requested" and not result["family"]["mixed"]


def test_a_query_naming_both_products_reads_each_with_its_own_catalog():
    result = extract("black nitrile gloves 6 mil with double sealed ball bearing c3")
    family = result["family"]
    assert family["mixed"] and family["how"] == "most_attributes"
    owners = {a["text"]: a["family"] for a in result["assertions"]}
    assert owners["nitrile"] == "gloves"
    assert owners["double sealed"] == "bearings"
    assert family["attributes"] == {"gloves": 3, "bearings": 3}
    assert family["name"] is None and family["status"] == "undefined"


def test_the_main_product_is_the_one_with_more_attributes():
    result = extract("nitrile latex free gloves size large with a timken bearing")
    assert result["family"]["mixed"]
    assert result["family"]["name"] == "gloves"
    assert result["family"]["also"] == ["bearings"]


def test_operator_words_are_not_evidence_for_a_product():
    result = extract("gloves without latex over 13 gauge")
    assert result["family"]["name"] == "gloves" and not result["family"]["mixed"]


@pytest.mark.parametrize("query, value, unit", [
    ("bearing 25.4 mm bore", 1.0, "in"),
    ("bearing 6.35 mm bore", 0.25, "in"),
])
def test_a_quantity_reaches_the_catalog_through_unit_conversion(query, value, unit):
    [bore] = [a for a in extract(query)["assertions"]
              if a["candidates"][0]["attribute"] == "Bore Diameter"]
    assert bore["candidates"][0]["converted"] == {"value": value, "unit": unit}


def test_api_reports_family_and_refuses_unknown_ones(client):
    resp = client.post("/api/extract", json={"query": "bearing without snap ring"})
    assert resp.status_code == 200
    assert resp.get_json()["family"]["name"] == "bearings"

    resp = client.get("/api/extract?query=gloves&family=forklifts")
    assert resp.status_code == 400
    assert "bearings" in resp.get_json()["families"]


@pytest.mark.parametrize("query, unit, converted", [
    ("bearing 25.4 mm bore", "millimeters", {"value": 1.0, "unit": "inch"}),
    ("bearing 1 inch bore", "inch", None),
    ("bearing max temp 120c", "degrees Celsius", {"value": 248.0, "unit": "degrees Fahrenheit"}),
    ("bearing 5 kgf load", "kilograms-force", {"value": 11.0231, "unit": "pounds-force"}),
    ("bearing 10000 rpm", "revolutions per minute", None),
    ("6 mil nitrile gloves", "millimeters", None),
    ("6 oz cotton glove", "ounces", None),
    ("large nitrile glove 15 gauge", "gauge", None),
])
def test_api_spells_units_out_in_full(client, query, unit, converted):
    body = client.post("/api/extract", json={"query": query}).get_json()
    [top] = [a["candidates"][0] for a in body["assertions"] if "unit" in a["candidates"][0]]
    assert top["unit"] == unit
    assert top.get("converted") == converted


@pytest.mark.parametrize("query, value", [
    ("6 mil nitrile gloves", 0.1524),
    ("5 mil nitrile gloves", 0.127),
])
def test_api_standardizes_mil_to_millimeters(client, query, value):
    body = client.post("/api/extract", json={"query": query}).get_json()
    [top] = [a["candidates"][0] for a in body["assertions"] if "unit" in a["candidates"][0]]
    assert (top["value"], top["unit"]) == (value, "millimeters")


def test_api_health_lists_trained_families(client):
    body = client.get("/api/extract/health").get_json()
    assert sorted(body["families"]) == sorted(family_names())
    assert set(body["models"]) == set(family_names())


def test_temperature_converts_with_its_offset():
    [temp] = [a for a in extract("bearing 257 °F max temperature")["assertions"]
              if "Temperature" in a["candidates"][0]["attribute"]]
    assert temp["candidates"][0]["unit"] == "f"


def test_nearby_words_decide_which_product_owns_a_value():
    result = extract("showa nitrile gloves 12 in plus stainless steel ball bearing 1 in bore")
    owners = {a["text"]: a["family"] for a in result["assertions"]}
    assert owners["steel"] == "bearings" and owners["1 in"] == "bearings"
    assert owners["nitrile"] == "gloves"


def test_a_query_naming_no_product_and_tied_is_undefined():
    family = extract("12 in")["family"]
    assert family["name"] is None and family["status"] == "undefined"


def test_measure_matching_stays_off_for_gloves_until_measured():
    assert not load_config("gloves")["measure_matching"]
    assert load_config("bearings")["measure_matching"]


def test_a_tie_goes_to_the_product_the_query_names():
    family = extract("kevlar gloves double")["family"]
    assert family["name"] == "gloves" and family["status"] == "defined"


@pytest.mark.parametrize("query", ["6205", "12 in"])
def test_the_main_product_is_undefined_when_it_cannot_be_nailed(query):
    family = extract(query)["family"]
    assert family["name"] is None and family["status"] == "undefined"


def test_a_category_no_catalog_covers_is_undefined_but_placed_in_the_taxonomy():
    result = extract("hydraulic hose 1/2 in")
    assert result["family"]["status"] == "undefined"
    assert result["family"]["taxonomy"][-1] == "Hydraulic Hose"


def test_the_main_product_carries_its_taxonomy_path():
    family = extract("bearing without snap ring")["family"]
    assert family["taxonomy"] == ["Bearings", "Ball Bearings"]


def test_a_named_category_brings_its_catalog_in_below_the_share_floor():
    result = extract("SKF deep groove ball bearing 1 in bore double sealed "
                     "with Ansell nitrile gloves")
    assert result["family"]["name"] == "bearings" and result["family"]["mixed"]
    assert {a["family"] for a in result["assertions"]} == {"gloves", "bearings"}


def test_a_sibling_category_is_read_with_its_nearest_catalog():
    [mention] = extract("cut resistant gloves size 9")["taxonomy"]
    assert mention["path"][-1] == "Cut Resistant Gloves"
    assert mention["families"] == {"gloves": "sibling"}


@pytest.mark.parametrize("query, text, value", [
    ("6205-2rs bearing", "2rs", "Double Sealed"),
    ("6205zz", "zz", "Double Shielded"),
    ("bearing 35mm bore 72mm od ZZ", "ZZ", "Double Shielded"),
])
def test_part_number_codes_are_read_as_what_the_catalog_says_they_mean(query, text, value):
    [code] = [a for a in extract(query)["assertions"] if a["text"] == text]
    assert code["source"] == "designation"
    assert code["candidates"][0]["value"] == value


def test_a_word_is_not_read_as_a_part_number_code():
    assert extract("bulk bearings")["assertions"] == []


@pytest.mark.parametrize("query", ["large nitrile gloves", "nitrile gloves size 9",
                                   "nitrile gloves l"])
def test_glove_sizes_normalize_to_motions_size_codes(query):
    [size] = [a for a in extract(query)["assertions"]
              if a["candidates"][0]["attribute"] == "ATTR_GLOVE_SIZE"]
    assert size["candidates"][0]["normalized"] == {"code": "L", "label": "L or Size 9"}


def test_a_partial_allowed_value_offers_each_legal_value():
    [closure] = [a for a in extract("shielded ball bearing")["assertions"]
                 if a["text"] == "shielded"]
    assert closure["status"] != "rejected"
    assert {c["value"] for c in closure["candidates"]} == {"Double Shielded",
                                                           "Single Shielded"}


def test_a_mixed_fraction_is_one_number():
    [od] = [a for a in extract("ball bearing 1-5/8 in od")["assertions"]
            if a["text"] == "1-5/8 in"]
    assert od["candidates"][0]["value"] == 1.625 and od["op"] == "eq"


def test_a_column_name_word_picks_between_competing_attributes():
    [load] = [a for a in extract("angular contact bearing dynamic load rating 20 kN")
              ["assertions"] if a["text"] == "20 kN"]
    assert load["candidates"][0]["attribute"] == "Radial Dynamic Load Capacity"


@pytest.mark.parametrize("query, family, how", [
    ("nitrile gloves", "gloves", "mentioned"),
    ("6 mil", "gloves", "determined"),
    ("6205-2rs", "bearings", "determined"),
    ("25 mm bore 52 mm od", "bearings", "determined"),
    ("10000 rpm", "bearings", "determined"),
])
def test_a_product_triggers_when_named_or_when_an_attribute_is_only_its_own(query, family, how):
    result = extract(query)["family"]
    assert result["name"] == family and result["how"] == how


@pytest.mark.parametrize("query", ["12 in", "6205"])
def test_nothing_triggers_without_a_name_or_an_attribute_only_one_product_has(query):
    result = extract(query)
    assert result["family"]["status"] == "undefined" and result["assertions"] == []


def test_a_claim_in_a_unit_its_product_never_uses_is_dropped():
    [load] = [a for a in extract("ball bearing and gloves 20 kN")["assertions"]
              if a["text"] == "20 kN"]
    assert load["family"] == "bearings"


@pytest.mark.parametrize("query, category", [
    ("belt", ["Mechanical Power Transmission", "Belts and Sheaves"]),
    ("v-belt 3/8 in", ["Mechanical Power Transmission", "Belts and Sheaves", "V-Belts"]),
    ("valve", ["Hydraulics", "Hydraulic Valves"]),
])
def test_the_taxonomy_names_the_category_of_a_product_with_no_catalog(query, category):
    family = extract(query)["family"]
    assert family["status"] == "undefined" and family["taxonomy"] == category


def test_an_ambiguous_category_word_reports_its_alternatives():
    category = extract("belt")["family"]["category"]
    assert not category["confident"] and category["share"] == 0.5
    assert category["alternatives"]


def test_a_category_word_is_not_a_glove_attribute_by_a_typo_or_a_guess():
    assert extract("belt")["assertions"] == []
    assert extract("motor")["family"]["name"] is None


@pytest.mark.parametrize("query", ["bearing small blue gl", "bearing 25 mm bore and small blue"])
def test_a_named_product_is_the_main_product_over_one_found_only_by_attributes(query):
    family = extract(query)["family"]
    assert family["name"] == "bearings" and family["status"] == "defined"


def test_attributes_of_a_product_the_query_does_not_name_are_rejected():
    result = extract("15 mil bearing blue large")
    assert result["family"]["name"] == "bearings" and not result["family"]["mixed"]
    assert result["assertions"]
    assert all(a["status"] == "rejected" for a in result["assertions"]
               if a["family"] == "gloves")


@pytest.mark.parametrize("query, named", [
    ("mounted bearing", "Mounted Bearings"),
    ("cut resistant gloves size 9", "Cut Resistant Gloves"),
])
def test_a_nearby_category_is_reported_as_named_and_read_with_its_catalog(query, named):
    family = extract(query)["family"]
    assert family["taxonomy"][-1] == named and family["read_with"]


@pytest.mark.parametrize("query", ["the", "x", "c"])
def test_an_unbacked_model_guess_does_not_switch_a_product_on(query):
    assert extract(query)["family"]["status"] == "undefined"


@pytest.mark.parametrize("query, op", [("insulated gloves", "eq"),
                                       ("non insulated gloves", "ne")])
def test_naming_a_yes_no_attribute_asserts_its_true_value(query, op):
    [insulated] = [a for a in extract(query)["assertions"] if a["text"] == "insulated"]
    assert insulated["candidates"][0]["attribute"] == "Insulated"
    assert insulated["candidates"][0]["value"] == "Yes" and insulated["op"] == op


def test_the_catalog_overrules_an_attribute_it_never_writes_the_value_under():
    [code] = [a for a in extract("A1 cut gloves")["assertions"] if a["text"] == "A1"]
    assert code["candidates"][0]["attribute"] == "ATTR_CUT"
    assert code["status"] != "accepted"


def test_a_measurement_is_not_overruled_by_its_bare_number():
    [thickness] = [a for a in extract("nitrile gloves 5 mil")["assertions"]
                   if a["text"] == "5 mil"]
    assert thickness["candidates"][0]["attribute"] == "Thickness"
