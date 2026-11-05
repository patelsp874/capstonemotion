import pytest

from app.extractor import extract_hybrid


def reading(unit, status="accepted", attested=True):
    return {"assertions": [{"span": [0, 5], "text": "12 in", "status": status, "attested": attested,
                            "candidates": [{"attribute": "Size", "value": 12.0, "unit": unit}]}]}


@pytest.fixture
def written(monkeypatch):
    monkeypatch.setattr(extract_hybrid, "_units",
                        lambda names: {"a": {"in", "cm"}, "b": {"in", "kn"}})


def test_a_lone_measurement_both_products_write_triggers_neither(written, monkeypatch):
    monkeypatch.setattr(extract_hybrid, "_local_shares", lambda *args: {"a": .5, "b": .5})
    readings = {"a": reading("in", status="rejected"), "b": reading("in")}
    assert extract_hybrid._triggered("12 in", readings, [], {}) == {}


def test_a_shared_unit_triggers_the_product_its_neighbours_point_to(written, monkeypatch):
    monkeypatch.setattr(extract_hybrid, "_local_shares", lambda *args: {"a": .1, "b": .9})
    readings = {"a": reading("in", status="rejected"), "b": reading("in")}
    assert extract_hybrid._triggered("12 in bore", readings, [], {}) == {"b": "determined"}


def test_a_unit_only_one_product_writes_still_triggers_it(written):
    readings = {"a": reading("cm"), "b": {"assertions": []}}
    assert extract_hybrid._triggered("30 cm", readings, [], {}) == {"a": "determined"}
