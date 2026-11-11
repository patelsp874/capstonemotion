"""Main's unit formatting and calibration stay scoped to the serving runtime."""
import json

import pytest

from app.hybrid_backend import HybridBackend
from app.category_backend import RuntimeUnavailable
from app.extractor import extract_hybrid
from app.extractor.train import standard_quantity, unit_name, use_runtime
from test_hybrid_runtime_core import seed, refresh_inventory, write_json


def test_unit_names_and_standards_follow_selected_runtime(tmp_path):
    one, two = seed(tmp_path / 'one'), seed(tmp_path / 'two')
    first = json.loads((one / 'extractor.json').read_text(encoding="utf-8"))
    second = json.loads((two / 'extractor.json').read_text(encoding="utf-8"))
    second['language']['unit_standard'] = {'mil': ['cm', .00254]}
    second['language']['unit_names']['cm'] = ['custom centimeter', 'custom centimeters']
    write_json(two / 'extractor.json', second)
    with use_runtime(one / 'extractor.json'):
        assert standard_quantity(5, 'mil') == (.127, 'mm')
        assert unit_name('mm') == 'millimeters'
    with use_runtime(two / 'extractor.json'):
        assert standard_quantity(5, 'mil') == (.0127, 'cm')
        assert unit_name('cm') == 'custom centimeters'
    with use_runtime(one / 'extractor.json'):
        assert unit_name('mm') == 'millimeters'
    assert first['language']['unit_names']['mm'] == ['millimeter', 'millimeters']


@pytest.mark.parametrize("custom_language", [False, True])
def test_backend_formats_units_without_changing_raw_span_or_query(tmp_path, monkeypatch, custom_language):
    root = seed(tmp_path)
    if custom_language:
        config = json.loads((root / 'extractor.json').read_text(encoding="utf-8"))
        config['families']['same']['language'] = {'unit_names': {'mm': ['custom millimeter', 'custom millimeters']}}
        write_json(root / 'extractor.json', config)
        refresh_inventory(root)
    expected_unit = 'custom millimeters' if custom_language else 'millimeters'
    query = '5 mil Same'
    original = {'query': query, 'family': {'name': 'same', 'scores': {'same': 1}},
                'assertions': [{'span': [0, 5], 'text': '5 mil', 'op': 'eq', 'status': 'accepted',
                                'source': 'rules', 'candidates': [{'attribute': 'Color', 'value': 5,
                                'unit': 'mil', 'confidence': .99, 'evidence': []}]}],
                'roles': [], 'unmatched_tokens': []}
    monkeypatch.setattr(extract_hybrid, 'extract', lambda text: original)
    result = HybridBackend(root).predict(query)
    candidate = result['assertions'][0]['candidates'][0]
    assert candidate['value'] == .127 and candidate['unit'] == expected_unit
    assert result['extractions'][0]['normalized_value'] == '0.127 ' + expected_unit
    assert result['extractions'][0]['start'] == 0 and result['extractions'][0]['end'] == 5
    assert result['query'] == query and result['assertions'][0]['text'] == '5 mil'
    assert original['assertions'][0]['candidates'][0]['unit'] == 'mil'


def test_spelled_temperature_and_unresolved_units_preserve_input():
    original = {'assertions': [{'candidates': [{'value': 120, 'unit': 'c',
                 'converted': {'value': 248, 'unit': 'f'}}]}],
                'unresolved_assertions': [{'candidates': [{'value': 5, 'unit': 'kgf'}]}]}
    result = extract_hybrid.spell_units(original)
    assert result['assertions'][0]['candidates'][0]['unit'] == 'degrees Celsius'
    assert result['assertions'][0]['candidates'][0]['converted']['unit'] == 'degrees Fahrenheit'
    assert result['unresolved_assertions'][0]['candidates'][0]['unit'] == 'kilograms-force'
    assert original['assertions'][0]['candidates'][0]['unit'] == 'c'


@pytest.mark.parametrize('escape', [False, True])
def test_calibration_must_be_inside_verified_inventory(tmp_path, escape):
    root = seed(tmp_path / 'runtime')
    path = root / 'extractor.json'
    config = json.loads(path.read_text(encoding="utf-8"))
    if escape:
        config['families']['same']['calibration'] = {'path': '../../../outside.json'}
        write_json(path, config)
    refresh_inventory(root)
    if not escape:
        # Create it after inventory generation: an existing but unverified artifact must fail.
        write_json(root / 'derived/same/calibration.json', {})
    with pytest.raises(RuntimeUnavailable, match='calibration artifact|verified inventory'):
        HybridBackend(root).health()


@pytest.mark.parametrize('value, unit, expected_value, expected_unit, converted', [
    (25.4, 'mm', 25.4, 'millimeters', {'value': 1., 'unit': 'in'}),
    (1., 'in', 1., 'inch', None),
    (120., 'c', 120., 'degrees Celsius', {'value': 248., 'unit': 'f'}),
    (5., 'kgf', 5., 'kilograms-force', {'value': 11.0231, 'unit': 'lbf'}),
    (10000., 'rpm', 10000., 'revolutions per minute', None),
    (6., 'mil', .1524, 'millimeters', None),
    (6., 'oz', 6., 'ounces', None),
    (15., 'ga', 15., 'gauge', None),
])
def test_main_quantity_formats_remain_available(value, unit, expected_value, expected_unit, converted):
    candidate = {'value': value, 'unit': unit}
    if converted:
        candidate['converted'] = converted
    result = extract_hybrid.spell_units({'assertions': [{'candidates': [candidate]}]})
    output = result['assertions'][0]['candidates'][0]
    assert output['value'] == expected_value and output['unit'] == expected_unit
    if converted:
        assert output['converted']['value'] == converted['value']
        assert output['converted']['unit'] != converted['unit']
