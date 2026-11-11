"""Regression coverage for upstream model policy plus the reviewed hybrid runtime."""
import json
from types import SimpleNamespace

import pytest

from app.extractor import extract_hybrid, extract_ner
from app.extractor.train import use_runtime
from scripts.prepare_hybrid import prepare
from test_hybrid_runtime_core import seed, refresh_inventory, write_json


def policy_runtime(tmp_path, **policy):
    root = seed(tmp_path)
    config = json.loads((root / 'extractor.json').read_text(encoding="utf-8"))
    config['families']['same']['model'] = policy
    write_json(root / 'extractor.json', config)
    refresh_inventory(root)
    return root


def test_deferred_model_steers_catalog_candidates_without_replacing_evidence(tmp_path, monkeypatch):
    root = policy_runtime(tmp_path, defer_to_catalog=True)
    path = root / 'derived/same/model.json'
    artifact = json.loads(path.read_text(encoding="utf-8"))
    artifact['forms']['red']['attrs'] = {'Color': 100, 'Coating': 40}
    artifact['attributes'].append('Coating')
    write_json(path, artifact)
    monkeypatch.setattr(extract_ner, 'predict', lambda query, family: [
        {'span': [0, 3], 'text': 'red', 'attribute': 'Coating', 'confidence': .99}])
    with use_runtime(root / 'extractor.json'):
        result = extract_hybrid.engine('same').extract('red gloves')
    reading = next(a for a in result['assertions'] if a['text'] == 'red')
    assert reading['source'] == 'rules'
    assert reading['candidates'][0]['attribute'] == 'Coating'
    assert any('model reads' in e for e in reading['candidates'][0]['evidence'])
    assert all(a['source'] != 'model' for a in result['assertions'])


def test_deferred_role_does_not_steal_catalog_attribute(tmp_path, monkeypatch):
    root = policy_runtime(tmp_path, defer_to_catalog=True)
    monkeypatch.setattr(extract_ner, 'predict', lambda query, family: [
        {'span': [0, 3], 'text': 'red', 'attribute': 'PART_NUMBER', 'confidence': .99}])
    with use_runtime(root / 'extractor.json'):
        result = extract_hybrid.engine('same').extract('red gloves')
    assert result['roles'] == []
    assert result['assertions'][0]['candidates'][0]['attribute'] == 'Color'


def test_deferred_model_refuses_uncatalogued_values_but_keeps_reviewed_values(tmp_path, monkeypatch):
    root = policy_runtime(tmp_path, defer_to_catalog=True)
    monkeypatch.setattr(extract_ner, 'predict', lambda query, family: [
        {'span': [0, 5], 'text': 'mauve', 'attribute': 'Color', 'confidence': .99}])
    with use_runtime(root / 'extractor.json'):
        result = extract_hybrid.engine('same').extract('mauve gloves')
    assert result['assertions'] == []
    config = json.loads((root / 'extractor.json').read_text(encoding="utf-8"))
    config['families']['same']['reviewed_values_path'] = 'derived/same/reviewed-values.json'
    write_json(root / 'derived/same/reviewed-values.json', {
        'format_version': 1, 'attributes': {'Color': {'mauve': {'values': ['Mauve'], 'sources': []}}}, 'roles': {}})
    # A new config identity avoids mutating an already-loaded immutable runtime.
    write_json(root / 'reviewed-config.json', config)
    with use_runtime(root / 'reviewed-config.json'):
        reviewed = extract_hybrid.engine('same').extract('mauve gloves')
    assert reviewed['assertions'][0]['candidates'][0]['reviewed_normalized_value'] == 'Mauve'


def test_deferred_partial_model_span_retains_exact_review_boundary(tmp_path, monkeypatch):
    root = policy_runtime(tmp_path, defer_to_catalog=True)
    monkeypatch.setattr(extract_ner, 'predict', lambda query, family: [
        {'span': [1, 3], 'text': 'ed', 'attribute': 'Color', 'confidence': .99}])
    with use_runtime(root / 'extractor.json'):
        result = extract_hybrid.engine('same').extract('red gloves')
    partial = next(a for a in result['assertions'] if a['span'] == [1, 3])
    assert partial['text'] == 'ed' and partial['status'] == 'needs_review'
    assert partial['attested'] is False
    assert any('inside a token' in warning for warning in result['warnings'])
    assert any(a['source'] == 'rules' and a['span'] == [0, 3] for a in result['assertions'])


@pytest.mark.parametrize('mentioned', [False, True])
def test_late_family_model_only_runs_after_catalog_or_query_trigger(monkeypatch, mentioned):
    calls = []
    class Engine:
        rules = SimpleNamespace(model={'units': {}})
        def __init__(self, name):
            self.name = name
        def extract(self, query, use_model=True):
            calls.append((self.name, query, use_model))
            assertions = []
            if self.name == 'bearings' and use_model:
                assertions = [{'span': [0, 3], 'text': query[:3], 'status': 'accepted',
                               'candidates': [{'attribute': 'Color', 'confidence': .99}], 'attested': True}]
            return {'query': query, 'engine': 'hybrid' if assertions else 'rules',
                    'assertions': assertions, 'roles': [], 'unmatched_tokens': []}
    engines = {name: Engine(name) for name in ['gloves', 'bearings']}
    monkeypatch.setattr(extract_hybrid, 'engine', lambda name: engines[name])
    monkeypatch.setattr(extract_hybrid, 'trained_families', lambda: list(engines))
    monkeypatch.setattr(extract_hybrid, 'load_config', lambda name=None: {
        'model': {'after_trigger': name == 'bearings'}, 'family': {'determined_min_share': .8}})
    monkeypatch.setattr(extract_hybrid, '_classify', lambda query: {'scores': {'gloves': 0, 'bearings': 1}})
    monkeypatch.setattr(extract_hybrid, '_mentions', lambda *args: [
        {'families': {'bearings': 'same'}, 'span': [0, 8]}] if mentioned else [])
    monkeypatch.setattr(extract_hybrid, '_settle', lambda result, *args: result)
    result = extract_hybrid.extract('bearings query' if mentioned else 'ordinary query')
    bearing_calls = [(query, enabled) for name, query, enabled in calls if name == 'bearings']
    assert bearing_calls == [(result['query'], False)] + ([(result['query'], True)] if mentioned else [])
    assert result['family']['name'] == ('bearings' if mentioned else None)


def preparation_source(tmp_path):
    source = tmp_path / 'source'
    extractor = source / 'app/app/extractor'
    extractor.mkdir(parents=True)
    config = {
        'derived_dir': 'derived/{family}', 'dictionary_path': 'attribute_dictionary.json',
        'dictionary': {'boolean_path': 'boolean_attributes.json'}, 'brand': {'file': 'brands.json'},
        'family': {'profile_path': 'derived/families.json'},
        'families': {name: {'gold': {'path': 'private.xlsx', 'base_model': 'distilbert-base-uncased'}}
                     for name in ['gloves', 'bearings']}}
    write_json(extractor / 'config.json', config)
    for name in config['families']:
        base = extractor / 'derived' / name
        write_json(base / 'model.json', {'attributes': ['Color'], 'forms': {}})
        write_json(base / 'attribute_dictionary.json', {'Color': 'Color'})
        write_json(base / 'boolean_attributes.json', [])
        write_json(base / 'brands.json', {})
        write_json(base / 'value_rules.json', {})
    write_json(extractor / 'derived/families.json', {})
    for name in ['config.json', 'tokenizer.json', 'model.safetensors']:
        path = extractor / 'derived/ner' / name
        path.parent.mkdir(exist_ok=True)
        path.write_text('{}', encoding="utf-8")
    return source


def test_runtime_preparation_keeps_optional_bearing_gold_metadata_without_model(tmp_path):
    source = preparation_source(tmp_path)
    output = tmp_path / 'runtime'
    report = prepare(source, output)
    config = json.loads((output / 'extractor.json').read_text(encoding="utf-8"))
    assert report['models'] == {'Gloves': True, 'Ball Bearings': False}
    assert config['families']['bearings']['ner_path'] is None
    assert config['families']['bearings']['gold']['base_model'] == 'distilbert-base-uncased'
    assert config['families']['bearings']['gold']['path'] is None
    assert (output / 'derived/gloves/ner/model.safetensors').is_file()


def test_runtime_preparation_still_requires_historical_glove_checkpoint(tmp_path):
    source = preparation_source(tmp_path)
    (source / 'app/app/extractor/derived/ner').rename(source / 'app/app/extractor/derived/weights-held-aside')
    with pytest.raises(ValueError, match='historical model is missing for Gloves'):
        prepare(source, tmp_path / 'runtime')
    assert not (tmp_path / 'runtime').exists()


def test_runtime_preparation_rejects_missing_explicit_bearing_checkpoint(tmp_path):
    source = preparation_source(tmp_path)
    path = source / 'app/app/extractor/config.json'
    config = json.loads(path.read_text(encoding="utf-8"))
    config['families']['bearings']['ner_path'] = 'derived/bearings/ner'
    write_json(path, config)
    with pytest.raises(ValueError, match='historical model is missing for Ball Bearings'):
        prepare(source, tmp_path / 'runtime')


@pytest.mark.parametrize("top_k", [1, 3])
def test_steering_never_promotes_weak_catalogue_alternative_to_accepted(tmp_path, monkeypatch, top_k):
    root = policy_runtime(tmp_path, defer_to_catalog=True)
    config_path = root / 'extractor.json'
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config['top_k'] = top_k
    write_json(config_path, config)
    path = root / 'derived/same/model.json'
    artifact = json.loads(path.read_text(encoding="utf-8"))
    artifact['forms']['red']['attrs'] = {'Color': 1000, 'Coating': 10}
    artifact['attributes'].append('Coating')
    write_json(path, artifact)
    monkeypatch.setattr(extract_ner, 'predict', lambda query, family: [
        {'span': [0, 3], 'text': 'red', 'attribute': 'Coating', 'confidence': .99}])
    with use_runtime(config_path):
        result = extract_hybrid.engine('same').extract('red gloves')
    reading = next(a for a in result['assertions'] if a['text'] == 'red')
    assert reading['status'] == 'needs_review'
    if top_k == 1:
        assert reading['candidates'][0]['attribute'] == 'Color'
        assert any('outside the retained' in e for e in reading['candidates'][0]['evidence'])
    else:
        assert reading['candidates'][0]['attribute'] == 'Coating'
        assert reading['candidates'][0]['confidence'] < .1
