import pytest

from app.extractor.extract_hybrid import engine, spell_units
from app.extractor.train import UNIT_ALIAS


def rules_only(family, query):
    return engine(family).extract(query, use_model=False)["assertions"]


def the_range(assertions):
    [found] = [a for a in assertions if "range" in a["candidates"][0]]
    return found


@pytest.mark.parametrize("query", ["not 20 to 30 mm bore", "no 20-30 mm bore", "not between 20 and 30 mm bore"])
def test_a_negated_range_stays_an_exclusion(query):
    assert the_range(rules_only("bearings", query))["op"] == "ne"


def test_a_range_a_negator_does_not_reach_stays_wanted():
    assert the_range(rules_only("gloves", "no latex nitrile 5-6 mil gloves"))["op"] == "between"


@pytest.mark.parametrize("query, low, high", [
    ("5 1/2 to 6 in bore", 5.5, 6.0),
    ("1 1/4-2 in bore", 1.25, 2.0),
    ("1-1/4 to 2 in bore", 1.25, 2.0),
    ("5 to 6 1/2 in bore", 5.0, 6.5),
])
def test_a_mixed_number_keeps_its_whole_number(query, low, high):
    assert the_range(rules_only("bearings", query))["candidates"][0]["range"] == {"low": low, "high": high}


@pytest.mark.parametrize("family, query, text, kept", [
    ("gloves", "5-6 mil,nitrile gloves", "5-6 mil", "nitrile"),
    ("bearings", "20-30 mm,steel bearing", "20-30 mm", "steel"),
    ("gloves", "10-12 in, black", "10-12 in", "black"),
])
def test_a_range_stops_at_punctuation_and_keeps_what_follows(family, query, text, kept):
    assertions = rules_only(family, query)
    assert the_range(assertions)["text"] == text
    assert any(a["text"] == kept for a in assertions)


@pytest.mark.parametrize("family, query", [("bearings", "1 to 2 in-lb"), ("bearings", "2 ft-lb bearing")])
def test_a_compound_unit_is_not_read_as_a_range(family, query):
    assert not any("range" in a["candidates"][0] for a in rules_only(family, query))


def test_a_unit_that_only_continues_as_a_word_is_still_a_range():
    assert the_range(rules_only("bearings", "20-30 mm-wide bore"))["candidates"][0]["unit"] == "mm"


def test_a_range_end_outside_the_catalog_goes_to_review():
    reading = the_range(rules_only("bearings", "20-30000 mm bore"))
    assert reading["status"] == "needs_review"
    assert any("outside the observed range" in line for line in reading["candidates"][0]["evidence"])



@pytest.mark.parametrize("first, second", [
    ("20 mm to 30 mm bore", "20 to 30 mm bore"),
    ("1/2 in to 3/4 in bore", "1/2 to 3/4 in bore"),
])
def test_a_range_reads_the_same_however_it_is_phrased(first, second):
    one, other = (the_range(rules_only("bearings", q))["candidates"][0] for q in (first, second))
    assert one["attribute"] == other["attribute"] == "Bore Diameter"
    assert one["confidence"] == pytest.approx(other["confidence"], abs=.05)


def test_a_long_number_in_a_range_keeps_every_digit():
    candidate = the_range(rules_only("bearings", "20 mm to 1234567 mm bore"))["candidates"][0]
    assert candidate["value"] == "20 to 1234567"
    assert spell_units({"assertions": [{"family": "bearings", "candidates": [dict(candidate)]}]})[
        "assertions"][0]["candidates"][0]["value"] == "20 to 1234567"


@pytest.mark.parametrize("word, unit", [("feet", "ft"), ("millimeters", "mm"), ("kilonewtons", "kn")])
def test_a_unit_spelled_out_means_the_same_unit(word, unit):
    assert UNIT_ALIAS[word] == unit
