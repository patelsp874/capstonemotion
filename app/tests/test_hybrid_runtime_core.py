"""Runtime boundaries that protect the hybrid's catalog evidence and review status."""
import hashlib
import json

import pytest

from app.category_backend import RuntimeUnavailable, backend_for_runtime
from app.hybrid_backend import HybridBackend


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def seed(root, value="Red"):
    from app.extractor.train import CONFIG_PATH
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    settings = dict(config["families"]["gloves"])
    settings.update(data_path=None, ner_path=None)
    settings.pop("gold", None)
    settings.pop("search_log", None)
    settings.pop("value_rules", None)
    config["families"] = {"same": settings}
    config["family"].update(default="same", profile_path="derived/families.json")
    config.pop("taxonomy")
    config["brand"]["enabled"] = False
    files = {"extractor.json": config,
             "derived/families.json": {"same": {"products": 100, "tokens": {"glove": 100}}},
             "derived/same/model.json": {"forms": {"red": {"display": value, "attrs": {"Color": 100}}},
                                       "cues": {}, "attributes": ["Color"], "units": {}, "ranges": {},
                                       "synonyms": {}, "designations": {}, "max_ngram": 1},
             "derived/same/attribute_dictionary.json": {}, "derived/same/boolean_attributes.json": [],
             "derived/same/brands.json": {}, "derived/same/value_rules.json": {"maps": {}, "allowed": {}},
             "dictionaries/same.json": ["Color"]}
    for relative, data in files.items():
        write_json(root / relative, data)
    inventory = {relative: hashlib.sha256((root / relative).read_bytes()).hexdigest() for relative in files}
    registry = {"format_version": 2, "backend": "hybrid", "config_path": "extractor.json", "files": inventory,
                "categories": [{"id": "same", "name": "Same", "dictionary": "dictionaries/same.json",
                                "dictionary_sha256": inventory["dictionaries/same.json"],
                                "attribute_names": {"Color": "Color"}}]}
    write_json(root / "runtime.json", registry)
    return root


def test_same_family_is_isolated_by_runtime_and_context_is_restored(tmp_path):
    from app.extractor.train import CONFIG_PATH, config_identity, load_config, use_runtime
    one = backend_for_runtime(seed(tmp_path / "one", "Crimson"))
    two = backend_for_runtime(seed(tmp_path / "two", "Ruby"))
    assert isinstance(one, HybridBackend)
    assert one.predict("red gloves")["extractions"][0]["normalized_value"] == "Crimson"
    assert two.predict("red gloves")["extractions"][0]["normalized_value"] == "Ruby"
    assert one.predict("red gloves")["extractions"][0]["normalized_value"] == "Crimson"
    assert config_identity() == CONFIG_PATH
    with pytest.raises(RuntimeError), use_runtime(tmp_path / "one/extractor.json"):
        assert load_config()["family_name"] == "same"
        raise RuntimeError("context rollback")
    assert config_identity() == CONFIG_PATH


def test_inventory_tampering_and_path_escape_fail_health(tmp_path):
    root = seed(tmp_path / "seed")
    (root / "derived/same/model.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeUnavailable, match="checksum mismatch"):
        HybridBackend(root).health()
    root = seed(tmp_path / "other")
    registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    registry["files"]["../outside"] = "bad"
    write_json(root / "runtime.json", registry)
    with pytest.raises(RuntimeUnavailable, match="inside"):
        HybridBackend(root).health()


def test_low_model_score_does_not_steal_catalog_tokens(tmp_path, monkeypatch):
    from app.extractor import extract_ner
    monkeypatch.setattr(extract_ner, "predict", lambda *args, **kwargs: [
        {"span": [0, 3], "text": "red", "attribute": "OTHER", "confidence": .01}])
    result = HybridBackend(seed(tmp_path)).predict("red gloves")
    assert any(item["attribute"] == "Color" and item["text"] == "red" for item in result["extractions"])


def test_product_code_hyphen_is_not_range_but_explicit_negation_survives():
    from app.extractor.extract_hybrid import extract
    for query, operator in [("SKF 6205-2RS ball bearings", "eq"), ("ball bearings without 2RS", "ne")]:
        result = extract(query, "bearings")
        code = next(item for item in result["assertions"] if item.get("source") == "designation"
                    and item["text"] == "2RS")
        assert code["op"] == operator


def test_declared_corrupt_model_does_not_report_healthy(tmp_path, monkeypatch):
    from app.extractor import extract_ner
    root = seed(tmp_path)
    config = json.loads((root / "extractor.json").read_text(encoding="utf-8"))
    config["families"]["same"]["ner_path"] = "derived/same/ner"
    write_json(root / "extractor.json", config)
    registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    for name in ("config.json", "tokenizer.json", "model.safetensors"):
        path = root / "derived/same/ner" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("corrupt", encoding="utf-8")
        registry["files"][path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    registry["files"]["extractor.json"] = hashlib.sha256((root / "extractor.json").read_bytes()).hexdigest()
    write_json(root / "runtime.json", registry)
    monkeypatch.setattr(extract_ner, "available", lambda family: True)
    def fail(family):
        raise ValueError("corrupt model")
    monkeypatch.setattr(extract_ner, "_load", fail)
    with pytest.raises(RuntimeUnavailable, match="corrupt model"):
        HybridBackend(root).health()


def test_overlong_model_input_returns_catalog_fallback_with_review(tmp_path, monkeypatch):
    from app.extractor import extract_ner
    class Tokenizer:
        model_max_length = 64
        def __call__(self, *args, **kwargs):
            return {"input_ids": list(range(90))}
    monkeypatch.setattr(extract_ner, "available", lambda family: True)
    monkeypatch.setattr(extract_ner, "_load", lambda family: {"tokenizer": Tokenizer(), "max_tokens": 64})
    result = HybridBackend(seed(tmp_path)).predict("red gloves " + "and " * 70)
    assert result["engine"] == "rules"
    assert any(item["attribute"] == "Color" for item in result["extractions"])
    assert any("exceeding" in item.get("reason", "") for item in result["review_candidates"])


def test_explicit_null_model_path_disables_undeclared_weights(tmp_path):
    from app.extractor import extract_ner
    from app.extractor.train import use_runtime
    root = seed(tmp_path)
    model_dir = root / "derived/same/ner"
    model_dir.mkdir()
    for name in ("config.json", "tokenizer.json", "model.safetensors"):
        (model_dir / name).write_text("unregistered", encoding="utf-8")
    with use_runtime(root / "extractor.json"):
        assert extract_ner.available("same") is False
    assert HybridBackend(root).health()["category_models"] == {"Same": False}


def test_part_number_role_preserves_explicit_exclusion(tmp_path, monkeypatch):
    from app.extractor import extract_ner
    monkeypatch.setattr(extract_ner, 'predict', lambda query, family: [
        {'span': [8, 11], 'text': 'foo', 'attribute': 'IDENTIFIER', 'confidence': .99}])
    response = HybridBackend(seed(tmp_path)).predict('without foo red gloves')
    code = next(item for item in response['extractions'] if item['role'] == 'PART_NUMBER')
    assert code['request_type'] == 'Excluded'


def refresh_inventory(root):
    registry = json.loads((root / 'runtime.json').read_text(encoding="utf-8"))
    registry['files'] = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in root.rglob('*') if path.is_file() and path.name != 'runtime.json'}
    for entry in registry['categories']:
        entry['dictionary_sha256'] = registry['files'][entry['dictionary']]
    write_json(root / 'runtime.json', registry)


def test_runtime_language_units_and_negation_do_not_leak(tmp_path):
    from app.extractor import rules
    from app.extractor.train import canon_token, quantity_of, use_runtime
    one, two = seed(tmp_path / 'custom'), seed(tmp_path / 'ordinary')
    config = json.loads((one / 'extractor.json').read_text(encoding="utf-8"))
    config['language']['unit_spellings'].update(volt='v', volts='v', v='v')
    config['language']['unit_bases']['v'] = ['voltage', 1]
    config['language']['negators'].append('lacking')
    write_json(one / 'extractor.json', config)
    refresh_inventory(one)
    with use_runtime(one / 'extractor.json'):
        assert canon_token('volt') == 'v'
        assert quantity_of('240 v') == (240, 'voltage', 'v', 240)
        doc = rules.NLP('lacking red')
        assert rules._op_for(doc, doc[1:2]) == 'ne'
    with use_runtime(two / 'extractor.json'):
        assert canon_token('volt') == 'volt'
        assert quantity_of('240 v') is None
        doc = rules.NLP('lacking red')
        assert rules._op_for(doc, doc[1:2]) == 'eq'
    assert HybridBackend(one).predict('lacking red gloves')['extractions'][0]['request_type'] == 'Excluded'
    assert HybridBackend(two).predict('lacking red gloves')['extractions'][0]['request_type'] == 'Wanted'


@pytest.mark.parametrize("attribute", ["Color", "BRAND"])
def test_partial_word_model_prediction_keeps_exact_boundary_for_review(tmp_path, monkeypatch, attribute):
    from app.extractor import extract_hybrid, extract_ner
    monkeypatch.setattr(extract_hybrid, '_brand_enabled', False)
    root = seed(tmp_path)
    path = root / 'derived/same/model.json'
    artifact = json.loads(path.read_text(encoding="utf-8"))
    artifact['forms']['coated'] = {'display': 'Coated', 'attrs': {'Color': 100}}
    write_json(path, artifact)
    refresh_inventory(root)
    monkeypatch.setattr(extract_ner, 'predict', lambda *args: [
        {'span': [2, 8], 'text': 'coated', 'attribute': attribute, 'confidence': .99}])
    result = HybridBackend(root).predict('uncoated gloves')
    partial = next(item for item in result['review_candidates'] if item.get('text') == 'coated')
    assert (partial['start'], partial['end']) == (2, 8)
    assert not any(item['text'] == 'uncoated' and item.get('attribute') == 'Color' for item in result['extractions'])
    assert any('inside a token' in item.get('reason', '') for item in result['review_candidates'])


def test_conflicting_reviewed_attribute_identity_stays_review_even_with_model(tmp_path, monkeypatch):
    from app.extractor import extract_ner
    root = seed(tmp_path)
    config = json.loads((root / 'extractor.json').read_text(encoding="utf-8"))
    config['families']['same'].update(reviewed_attributes=['Color', 'Coating'],
                                    reviewed_values_path='derived/same/reviewed_values.json')
    write_json(root / 'extractor.json', config)
    write_json(root / 'derived/same/reviewed_values.json', {
        'format_version': 1, 'attributes': {
            'Color': {'red': {'values': ['Red'], 'sources': []}},
            'Coating': {'red': {'values': ['Red coating'], 'sources': []}}}, 'roles': {}})
    registry = json.loads((root / 'runtime.json').read_text(encoding="utf-8"))
    registry['categories'][0]['attribute_names']['Coating'] = 'Coating'
    write_json(root / 'runtime.json', registry)
    write_json(root / 'dictionaries/same.json', ['Color', 'Coating'])
    refresh_inventory(root)
    monkeypatch.setattr(extract_ner, 'predict', lambda *args: [
        {'span': [0, 3], 'text': 'red', 'attribute': 'Color', 'confidence': .99}])
    result = HybridBackend(root).predict('red gloves')
    assert not any(item['text'] == 'red' for item in result['extractions'])
    candidate = next(item for item in result['review_candidates'] if item.get('text') == 'red')
    assert candidate['alternatives'][0]['attribute'] == 'Coating'


def test_foreign_role_owner_is_not_relabelled_as_selected_category(tmp_path, monkeypatch):
    from app.extractor import extract_hybrid
    root = seed(tmp_path)
    backend = HybridBackend(root)
    backend.health()
    monkeypatch.setattr(extract_hybrid, 'extract', lambda query: {
        'query': query, 'family': {'name': 'same', 'scores': {'same': 1}},
        'assertions': [], 'roles': [{'span': [0, 3], 'text': 'foo', 'role': 'PART_NUMBER',
                                    'confidence': .99, 'family': 'foreign'}]})
    result = backend.predict('foo gloves')
    assert result['extractions'] == []
    assert result['review_candidates'][0]['category'] is None


def test_model_weight_cache_is_bounded(tmp_path, monkeypatch):
    from app.extractor import extract_ner
    from app.extractor.train import use_runtime
    monkeypatch.setattr(extract_ner, '_STATE', __import__('collections').OrderedDict())
    monkeypatch.setattr(extract_ner, '_read', lambda cfg: {'name': cfg['_config_path']})
    for index in range(extract_ner.MAX_CACHED_MODELS + 2):
        root = seed(tmp_path / str(index))
        with use_runtime(root / 'extractor.json'):
            assert extract_ner._load('same')['name'] == str(root / 'extractor.json')
    assert len(extract_ner._STATE) == extract_ner.MAX_CACHED_MODELS
