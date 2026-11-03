import pytest

from app.extractor import extract_hybrid, extract_ner


@pytest.fixture
def no_model(monkeypatch):
    monkeypatch.setattr(extract_ner, "predict", lambda *args: [])


def thickness(monkeypatch, text):
    def predict(query, family=None):
        if family != "gloves" or text not in query:
            return []
        begin = query.index(text)
        return [{"span": [begin, begin + len(text)], "text": text, "attribute": "Thickness",
                 "confidence": .9, "weakest": .9}]
    monkeypatch.setattr(extract_ner, "predict", predict)


def test_millimeters_reach_glove_thickness_without_the_word_gloves(monkeypatch):
    thickness(monkeypatch, "0.15 mm")
    result = extract_hybrid.extract("0.15 mm nitrile")
    assert result["family"]["name"] == "gloves"
    reading = next(a for a in result["assertions"] if a["text"] == "0.15 mm")
    assert reading["family"] == "gloves" and reading["candidates"][0]["attribute"] == "Thickness"


def test_a_lone_measurement_only_gloves_write_routes_to_gloves(no_model):
    assert extract_hybrid.extract("30 cm")["family"]["name"] == "gloves"


@pytest.mark.parametrize("query", ["12 in", "12 in long"])
def test_a_shared_measurement_without_real_evidence_stays_undecided(no_model, query):
    assert extract_hybrid.extract(query)["family"]["name"] is None


@pytest.mark.parametrize("query, family", [("12 in bore", "bearings"), ("25 mm bore", "bearings")])
def test_a_word_that_truly_names_a_product_still_routes_a_shared_measurement(no_model, query, family):
    assert extract_hybrid.extract(query)["family"]["name"] == family
