import pytest

from app.extractor import extract_hybrid, extract_ner
from app.extractor.extract_hybrid import engine, spell_units
from app.extractor.train import quantity_of


def predicts(monkeypatch, text, attribute="Thickness", start=None):
    def predict(query, family=None):
        if family != "gloves" or text not in query:
            return []
        begin = query.index(text) if start is None else start
        return [{"span": [begin, begin + len(text)], "text": text, "attribute": attribute,
                 "confidence": .9, "weakest": .9}]
    monkeypatch.setattr(extract_ner, "predict", predict)


def only(result, attribute="Thickness"):
    [found] = [a for a in result["assertions"] if a["candidates"][0]["attribute"] == attribute]
    return found


@pytest.mark.parametrize("query, text", [
    ("between 5 and 6 mil gloves", "5 and 6 mil"),
    ("5 to 6 mil gloves", "5 to 6 mil"),
    ("5-6 mil gloves", "5-6 mil"),
    ("from 5 to 6 mil gloves", "5 to 6 mil"),
])
def test_a_range_parses_to_numbers_and_both_ends_standardize(monkeypatch, query, text):
    predicts(monkeypatch, text)
    reading = only(engine("gloves").extract(query))
    assert reading["op"] == "between" and reading["candidates"][0]["range"] == {"low": 5.0, "high": 6.0}
    spelled = only(spell_units({"assertions": [reading]}))["candidates"][0]
    assert spelled["range"] == {"low": .127, "high": .1524}
    assert (spelled["value"], spelled["unit"]) == ("0.127 to 0.1524", "millimeters")


def test_the_rules_path_keeps_both_ends_and_converts_them():
    reading = only(engine("bearings").extract("between 20 and 30 mm bore", use_model=False), "Bore Diameter")
    candidate = reading["candidates"][0]
    assert reading["text"] == "between 20 and 30 mm" and reading["op"] == "between"
    assert candidate["range"] == {"low": 20.0, "high": 30.0}
    assert candidate["converted"]["range"] == {"low": .7874, "high": 1.1811}


@pytest.mark.parametrize("query", ["10-1/2 in gloves", "20 to 10 mm gloves", "5 to 6 widgets gloves"])
def test_what_is_not_an_ascending_measured_range_stays_as_read(monkeypatch, query):
    monkeypatch.setattr(extract_ner, "predict", lambda *args: [])
    result = engine("gloves").extract(query)
    assert not any("range" in a["candidates"][0] for a in result["assertions"])


def test_mil_and_millimeters_are_one_dimension():
    assert quantity_of("6 mil")[1:] == ("mm", "mil", 6.0)
    assert quantity_of("6 mil")[0] == pytest.approx(.1524)


def test_a_millimeter_thickness_reaches_gloves_and_keeps_its_whole_number(monkeypatch):
    predicts(monkeypatch, ".15 mm")
    result = spell_units(extract_hybrid.extract("0.15 mm nitrile gloves"))
    reading = only(result)
    assert reading["family"] == "gloves" and reading["text"] == "0.15 mm"
    candidate = reading["candidates"][0]
    assert (candidate["value"], candidate["unit"]) == (.15, "millimeters") and "converted" not in candidate


def test_a_mil_thickness_does_not_drift_to_a_length_attribute(monkeypatch):
    predicts(monkeypatch, "6 mil")
    candidate = only(spell_units(extract_hybrid.extract("6 mil nitrile gloves")))["candidates"][0]
    assert (candidate["value"], candidate["unit"]) == (.1524, "millimeters")
