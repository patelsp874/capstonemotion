"""Calibration integrates with runtime isolation and mandatory review constraints."""
from copy import deepcopy
import json

import pytest

from app.extractor import extract_hybrid, extract_ner
from app.extractor.calibrate import Calibrator, FEATURES
from app.extractor.train import use_runtime
from app.hybrid_backend import HybridBackend
from scripts.prepare_hybrid import prepare
from test_hybrid_runtime_core import seed, refresh_inventory, write_json
from test_hybrid_upstream_integration import preparation_source


def fitted(bias=8.0, family='same'):
    return {'features': FEATURES, 'family': family, 'mean': [0.0] * len(FEATURES),
            'scale': [1.0] * len(FEATURES), 'weights': [0.0] * len(FEATURES), 'bias': bias}


def calibrated_runtime(root, bias=8):
    seed(root)
    path = root / 'extractor.json'
    config = json.loads(path.read_text(encoding="utf-8"))
    config['calibration'] = {'path': 'calibration.json', 'probability_clip': .001}
    write_json(path, config)
    write_json(root / 'derived/same/calibration.json', fitted(bias))
    refresh_inventory(root)
    return root


def test_legacy_runtime_without_calibration_settings_keeps_working(tmp_path):
    root = seed(tmp_path)
    path = root / 'extractor.json'
    config = json.loads(path.read_text(encoding="utf-8"))
    config.pop('calibration', None)
    write_json(path, config)
    refresh_inventory(root)
    assert HybridBackend(root).predict('red gloves')['extractions']


def test_calibration_is_selected_per_runtime_not_family_name(tmp_path):
    high = HybridBackend(calibrated_runtime(tmp_path / 'high', 8))
    low = HybridBackend(calibrated_runtime(tmp_path / 'low', -8))
    confident = high.predict('red gloves')
    doubtful = low.predict('red gloves')
    assert confident['assertions'][0]['candidates'][0]['confidence'] > .99
    assert doubtful['extractions'] == []
    with use_runtime(low.runtime_dir / 'extractor.json'):
        raw = extract_hybrid.engine('same').extract('red gloves')
    assert raw['assertions'][0]['candidates'][0]['confidence'] < .01
    assert high.predict('red gloves')['assertions'][0]['candidates'][0]['confidence'] > .99


@pytest.mark.parametrize('guard', [{'illegal': True}, {'repaired': True}, {'edits': .1}, {'overruled': True}])
def test_status_comes_from_the_score_whatever_the_signals(guard):
    cfg = {'family_name': 'same', 'accept_threshold': .7, 'review_threshold': .35}
    candidate = {'attribute': 'Color', 'value': 'Red', 'confidence': .9, 'evidence': [],
                 '_signals': {'model': .99, **guard}}
    result = Calibrator(cfg, fitted()).finalize([{'candidates': [candidate], 'status': 'accepted'}])
    assert candidate['confidence'] > .99
    assert result[0]['status'] == 'accepted'
    assert '_signals' not in candidate


def test_a_corrected_typo_reaches_extractions_on_its_score(tmp_path):
    root = calibrated_runtime(tmp_path)
    path = root / 'derived/same/model.json'
    model = json.loads(path.read_text(encoding="utf-8"))
    model['forms']['crimson'] = {'display': 'Crimson', 'attrs': {'Color': 100}}
    write_json(path, model)
    refresh_inventory(root)
    result = HybridBackend(root).predict('red crimsn gloves')
    assert next(a for a in result['assertions'] if a['text'] == 'crimsn')['status'] == 'accepted'
    assert any(item.get('text') == 'crimsn' for item in result['extractions'])
    assert not any(item.get('text') == 'crimsn' for item in result['review_candidates'])


@pytest.mark.parametrize('query, repaired', [('8 mil', None), ('1 mil', None), ('18 mli', '18 mil'), ('1.8 mil', None)])
def test_fuzzy_matching_never_changes_digits(tmp_path, query, repaired):
    root = calibrated_runtime(tmp_path)
    path = root / 'derived/same/model.json'
    model = json.loads(path.read_text(encoding="utf-8"))
    model['forms']['18 mil'] = {'display': '18 mil', 'attrs': {'Thickness': 9}}
    write_json(path, model)
    refresh_inventory(root)
    with use_runtime(root / 'extractor.json'):
        hit = extract_hybrid.engine('same').rules._fuzzy_lookup(query, 2)
    assert (hit[0] if hit else None) == repaired


def test_calibration_does_not_reapprove_conflicting_reviewed_values():
    cfg = {'family_name': 'same', 'accept_threshold': .7, 'review_threshold': .35}
    assertion = {'status': 'needs_review', 'candidates': [
        {'attribute': 'Color', 'value': 'Red', 'confidence': .99, 'evidence': [], 'reviewed_value_options': ['Red', 'Ruby']}]}
    assert Calibrator(cfg, fitted()).finalize([assertion])[0]['status'] == 'needs_review'


@pytest.mark.parametrize("predicted_role", ["Color", "PART_NUMBER"])
def test_high_calibration_retains_exact_partial_prediction_for_review(tmp_path, monkeypatch, predicted_role):
    root = calibrated_runtime(tmp_path)
    path = root / 'derived/same/model.json'
    model = json.loads(path.read_text(encoding="utf-8"))
    model['forms']['coated'] = {'display': 'Coated', 'attrs': {'Color': 100}}
    write_json(path, model)
    refresh_inventory(root)
    calls = []
    def predict(query, family):
        calls.append((query, family))
        return [{'span': [2, 8], 'text': 'coated', 'attribute': predicted_role, 'confidence': .99}]
    monkeypatch.setattr(extract_ner, 'predict', predict)
    result = HybridBackend(root).predict('uncoated gloves')
    partial = next(item for item in result['review_candidates'] if item.get('text') == 'coated')
    assert (partial['start'], partial['end']) == (2, 8)
    assert not any(item['text'] == 'uncoated' for item in result['extractions'])
    assert calls == [('uncoated gloves', 'same')]
    assert '_review_required' not in json.dumps(result)


def test_unit_typo_uses_current_runtime_units_and_retains_edit_signals(tmp_path):
    root = calibrated_runtime(tmp_path)
    config_path = root / 'extractor.json'
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config['language']['unit_spellings'] = {'volts': 'v', 'v': 'v'}
    config['language']['unit_bases']['v'] = ['v', 1]
    write_json(config_path, config)
    with use_runtime(config_path):
        engine = extract_hybrid.engine('same')
        doc = extract_hybrid.rules.NLP('5 voltt')
        edited = engine.rules._repair_unit_norms(doc)
        assert edited and doc[1].norm_ == 'v'


def test_preparation_copies_configured_calibration_and_fingerprints_it(tmp_path):
    source = preparation_source(tmp_path)
    path = source / 'app/app/extractor/config.json'
    config = json.loads(path.read_text(encoding="utf-8"))
    config['calibration'] = {'path': 'calibration.json'}
    write_json(path, config)
    write_json(source / 'app/app/extractor/derived/gloves/calibration.json', fitted(family='gloves'))
    output = tmp_path / 'prepared'
    prepare(source, output)
    registry = json.loads((output / 'runtime.json').read_text(encoding="utf-8"))
    assert 'derived/gloves/calibration.json' in registry['files']
    assert not (output / 'derived/bearings/calibration.json').exists()


def test_disabled_or_foreign_calibration_is_never_selected(tmp_path):
    root = calibrated_runtime(tmp_path)
    config_path = root / 'extractor.json'
    config = json.loads(config_path.read_text(encoding="utf-8"))
    write_json(root / 'derived/same/calibration.json', fitted(family='different'))
    with use_runtime(config_path):
        assert extract_hybrid.engine('same').rules.calibrator.fitted is None
    other = root / 'disabled.json'
    config['calibration']['path'] = None
    write_json(other, config)
    with use_runtime(other):
        assert extract_hybrid.engine('same').rules.calibrator.fitted is None


def test_spelling_handles_unresolved_and_nonnumeric_values_without_mutation():
    prediction = {'assertions': [], 'unresolved_assertions': [{'candidates': [
        {'attribute': 'Length', 'value': 'between sizes', 'unit': 'mm', 'evidence': [],
         'converted': {'value': 2.0, 'unit': 'mm'}}]}]}
    original = deepcopy(prediction)
    result = extract_hybrid.spell_units(prediction)
    assert prediction == original
    assert result['unresolved_assertions'][0]['candidates'][0]['value'] == 'between sizes'


def test_partial_allowed_values_with_low_support_remain_reviewable(tmp_path, monkeypatch):
    root = calibrated_runtime(tmp_path, -8)
    with use_runtime(root / 'extractor.json'):
        engine = extract_hybrid.engine('same')
        monkeypatch.setattr(engine.values, 'partial', lambda tokens: [('Color', ['Scarlet', 'Crimson'])])
        result = engine.extract('shade', use_model=False)
    partial = next(item for item in result['assertions'] if item['source'] == 'value_rules')
    assert partial['status'] == 'needs_review'
    assert len(partial['candidates']) == 2
    assert all(candidate['confidence'] < .01 for candidate in partial['candidates'])


@pytest.mark.parametrize('invalid', [{'mean': []}, {'scale': [0.] * len(FEATURES)},
                                   {'weights': [float('nan')] * len(FEATURES)}, {'bias': float('inf')}])
def test_malformed_calibration_fails_runtime_health(tmp_path, invalid):
    from app.category_backend import RuntimeUnavailable
    root = calibrated_runtime(tmp_path)
    write_json(root / 'derived/same/calibration.json', {**fitted(), **invalid})
    refresh_inventory(root)
    with pytest.raises(RuntimeUnavailable, match='invalid calibration parameters'):
        HybridBackend(root).health()
