import pytest

from app.extractor import extract_ner
from app.extractor.extract_hybrid import engine


def rules_only(family, query):
    return engine(family).extract(query, use_model=False)["assertions"]


def the_range(assertions):
    [found] = [a for a in assertions if "range" in a["candidates"][0]]
    return found


def stub(monkeypatch, text, attribute):
    def predict(query, family=None):
        if family != "gloves" or text not in query:
            return []
        begin = query.index(text)
        return [{"span": [begin, begin + len(text)], "text": text, "attribute": attribute,
                 "confidence": .9, "weakest": .9}]
    monkeypatch.setattr(extract_ner, "predict", predict)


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
def test_a_compound_unit_is_not_read_as_its_first_unit(family, query):
    assert not any(a["candidates"][0].get("unit") == "in" or "range" in a["candidates"][0]
                   or a["candidates"][0].get("unit") == "ft" for a in rules_only(family, query))


def test_a_unit_that_only_continues_as_a_word_is_still_a_range():
    assert the_range(rules_only("bearings", "20-30 mm-wide bore"))["candidates"][0]["unit"] == "mm"


@pytest.mark.parametrize("query", ["20-30000 mm bore", "1/4-20 in bore"])
def test_an_impossible_or_thread_like_range_is_not_accepted(query):
    assert not any(a["status"] == "accepted" and "range" in a["candidates"][0]
                   for a in rules_only("bearings", query))


def test_a_range_too_wide_explains_why_it_needs_review():
    reading = the_range(rules_only("bearings", "1/4-20 in bore"))
    assert reading["status"] == "needs_review"
    assert any("too wide" in line for line in reading["candidates"][0]["evidence"])


@pytest.mark.parametrize("first, second", [
    ("20 mm to 30 mm bore", "20 to 30 mm bore"),
    ("1/2 in to 3/4 in bore", "1/2 to 3/4 in bore"),
])
def test_a_range_reads_the_same_however_it_is_phrased(first, second):
    one, other = (the_range(rules_only("bearings", q))["candidates"][0] for q in (first, second))
    assert one["attribute"] == other["attribute"] == "Bore Diameter"
    assert one["confidence"] == pytest.approx(other["confidence"], abs=.05)


def test_a_measurement_the_model_cannot_name_is_not_overruled(monkeypatch):
    stub(monkeypatch, "12 inches", "Thickness")
    reading = next(a for a in engine("gloves").extract("glove 12 inches", calibrated=False)["assertions"]
                   if a["text"] == "12 inches")
    candidate = reading["candidates"][0]
    assert candidate["attribute"] == "Length" and candidate["_signals"]["overruled"] is False


def test_a_word_the_catalog_moves_is_still_overruled(monkeypatch):
    stub(monkeypatch, "goatskin", "Material")
    reading = next(a for a in engine("gloves").extract("goatskin glove", calibrated=False)["assertions"]
                   if a["text"] == "goatskin")
    assert reading["candidates"][0]["_signals"]["overruled"] is True


@pytest.mark.parametrize("query, text, attribute", [
    ("glove 12 inches", "12 inches", "Length"),
    ("glove 30 cm length", "30 cm", "Length"),
    ("6 oz cotton glove", "6 oz", "Material Weight"),
])
def test_a_real_glove_measurement_is_not_rejected(monkeypatch, query, text, attribute):
    stub(monkeypatch, text, "Thickness")
    reading = next(a for a in engine("gloves").extract(query)["assertions"] if a["text"] == text)
    assert reading["candidates"][0]["attribute"] == attribute and reading["status"] != "rejected"


@pytest.mark.parametrize("query, text, attribute", [
    ("glove 30 cm length", "30 cm", "Length"),
    ("5 kn dynamic load bearing", "5 kn", "Radial Dynamic Load Capacity"),
    ("28 mm flange diameter bearing", "28 mm", "Flange Diameter"),
])
def test_an_attribute_named_next_to_a_measurement_decides_it(query, text, attribute):
    family = "gloves" if "glove" in query else "bearings"
    reading = next(a for a in rules_only(family, query) if a["text"] == text)
    assert reading["candidates"][0]["attribute"] == attribute


def test_the_measurement_after_a_named_one_is_not_captured_by_its_name():
    readings = {a["text"]: a["candidates"][0]["attribute"]
                for a in rules_only("bearings", "bearing 25 mm bore 52 mm od")}
    assert readings["25 mm"] == "Bore Diameter" and readings["52 mm"] != "Bore Diameter"


@pytest.mark.parametrize("family, query, wrong", [
    ("bearings", "bearing 2 ft", "2"),
    ("bearings", "bearing 2 feet", "2"),
    ("bearings", "bearing 3 lb", "lb"),
    ("bearings", "bearing 3 lb", "3"),
    ("bearings", "bearing 10 kg", "kg"),
    ("bearings", "bearing 10 kg", "10"),
    ("bearings", "bearing 6 mil", "6"),
    ("bearings", "bearing 5 psi", "5"),
])
def test_a_unit_attached_to_a_number_is_never_split_off(family, query, wrong):
    assert not any(a["text"] == wrong for a in rules_only(family, query))


def test_the_model_cannot_split_a_quantity_either(monkeypatch):
    stub(monkeypatch, "kg", "BRAND")
    assert not any(a["text"] == "kg" for a in engine("gloves").extract("glove 10 kg")["assertions"])


def test_a_model_label_that_cannot_measure_this_dimension_gives_way(monkeypatch):
    stub(monkeypatch, "1 m", "Glove Size")
    assert not any(a["candidates"][0]["attribute"] == "ATTR_GLOVE_SIZE"
                   for a in engine("gloves").extract("glove 1 m")["assertions"])


@pytest.mark.parametrize("family, query, text, expected", [
    ("gloves", "size m nitrile glove", "m", "ATTR_GLOVE_SIZE"),
    ("bearings", "bearing 25 mm bore", "25 mm", "Bore Diameter"),
])
def test_real_uses_of_those_letters_are_kept(family, query, text, expected):
    reading = next(a for a in rules_only(family, query) if a["text"] == text)
    assert reading["candidates"][0]["attribute"] == expected


def test_a_brand_written_like_a_quantity_is_kept(monkeypatch):
    stub(monkeypatch, "3m", "BRAND")
    reading = next(a for a in engine("gloves").extract("3m nitrile gloves")["assertions"] if a["text"] == "3m")
    assert (reading["candidates"][0]["attribute"], reading["candidates"][0]["value"]) == ("Brand", "3M")


@pytest.mark.parametrize("query, text", [
    ("6 mil gloves", "6 mil"),
    ("18 mil gloves", "18 mil"),
    ("between 5 and 6 mil gloves", "between 5 and 6 mil"),
    ("5-6 mil gloves", "5-6 mil"),
])
def test_glove_thickness_reads_as_thickness_without_the_model(query, text):
    reading = next(a for a in rules_only("gloves", query) if a["text"] == text)
    assert reading["candidates"][0]["attribute"] == "Thickness"


@pytest.mark.parametrize("use_model", [True, False])
def test_a_size_range_both_ends_of_which_are_sizes_is_a_range(monkeypatch, use_model):
    stub(monkeypatch, "8-10", "Glove Size")
    assertions = engine("gloves").extract("size 8-10 gloves", use_model=use_model)["assertions"]
    reading = next(a for a in assertions if a["text"] == "8-10")
    candidate = reading["candidates"][0]
    assert candidate["attribute"] == "ATTR_GLOVE_SIZE" and candidate["range"] == {"low": 8.0, "high": 10.0}
    assert reading["op"] == "between" and reading["status"] != "rejected"


def test_a_part_code_is_not_a_bare_range():
    assert not any("range" in a["candidates"][0] for a in rules_only("bearings", "skf 6205-2rs bearing"))
