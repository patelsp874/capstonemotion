import pytest

from app.extractor.score_log import judge, surfaces


def assertion(attribute, value, op="eq", family="gloves", **fields):
    return {"op": op, "family": family,
            "candidates": [dict({"attribute": attribute, "value": value}, **fields)]}


def test_a_value_matches_the_carted_products_canonical_value():
    assert judge(assertion("ATTR_COLOR", "Black"), {"ATTR_COLOR": {"black"}},
                 "gloves") == "match"


def test_a_normalized_code_counts_as_the_value():
    candidate = {"value": "large", "normalized": {"code": "L", "label": "L or Size 9"}}
    assert "l" in surfaces(candidate)


def test_a_quantity_matches_with_its_unit():
    assert judge(assertion("Thickness", 5.0, unit="mil"), {"Thickness": {"5 mil"}},
                 "gloves") == "match"


def test_a_negated_value_matches_when_the_product_lacks_it():
    assert judge(assertion("Material", "Latex", op="ne"), {"Material": {"nitrile"}},
                 "gloves") == "match"


@pytest.mark.parametrize("product, family, verdict", [
    (None, "gloves", "sku_not_in_catalog"),
    ({"Material": {"nitrile"}}, "gloves", "product_has_no_value"),
    ({"ATTR_COLOR": {"black"}}, "bearings", "other_family"),
])
def test_unscorable_assertions_say_why(product, family, verdict):
    assert judge(assertion("ATTR_COLOR", "Black"), product, family) == verdict
