"""Synthetic reviews/checkpoints test workflow mechanics, never model accuracy."""
from copy import deepcopy
import json
from pathlib import Path

from openpyxl import Workbook
import pytest

from app.hybrid_training import (approved_map, encode_reviewed, fit_distilbert, gold_queries, internal_mapping,
                                 query_digest, reviewed_values, snapshot_config, split_reviewed,
                                 train_candidate, training_summary, write_json)
from query_pipeline.workbooks import TOKEN


@pytest.fixture()
def tiny_checkpoint(tmp_path):
    import torch
    from tokenizers import Tokenizer
    from tokenizers.models import WordPiece
    from tokenizers.pre_tokenizers import BertPreTokenizer
    from tokenizers.processors import TemplateProcessing
    from transformers import DistilBertConfig, DistilBertForTokenClassification, PreTrainedTokenizerFast
    torch.set_num_threads(1)
    words = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", "blue", "red", "green", "yellow", "widgets", "without", "gloves", "size", "xl", "##s", "foo", "bar"]
    tokenizer = Tokenizer(WordPiece({word: index for index, word in enumerate(words)}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = BertPreTokenizer()
    tokenizer.post_processor = TemplateProcessing(single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 2), ("[SEP]", 3)])
    fast = PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="[UNK]", pad_token="[PAD]", cls_token="[CLS]", sep_token="[SEP]", mask_token="[MASK]")
    config = DistilBertConfig(vocab_size=len(words), max_position_embeddings=64, n_layers=1, n_heads=2, dim=16, hidden_dim=32,
                             id2label={0: "O", 1: "B-Color", 2: "I-Color"}, label2id={"O": 0, "B-Color": 1, "I-Color": 2})
    root = tmp_path / "tiny-distilbert"
    DistilBertForTokenClassification(config).save_pretrained(root)
    fast.save_pretrained(root)
    return root


def review_book(path, category="Widgets"):
    book = Workbook()
    book.remove(book.active)
    queries = book.create_sheet("Queries")
    queries.append(["query_id", "query", "category_check", "use_for_training", "annotation_complete", "annotator"])
    spans = book.create_sheet("Spans")
    headers = ["query_id", "query", "token_index", "token_text", "action", "role", "attribute", "normalized_value", "request_type", "start_char", "end_char", "custom_start_char", "custom_end_char"]
    spans.append(headers)
    for number, color in enumerate(["blue", "red", "green", "yellow"], 1):
        query, qid = f"{color} widgets", str(number)
        queries.append([qid, query, "YES", "YES", "YES", "Synthetic Test Reviewer"])
        for index, match in enumerate(TOKEN.finditer(query), 1):
            values = {"query_id": qid, "query": query, "token_index": index, "token_text": match.group(),
                      "action": "LABEL" if index == 1 else "BACKGROUND", "start_char": match.start(), "end_char": match.end()}
            if index == 1:
                values.update(role="ATTRIBUTE", attribute="Color", normalized_value=color.title(), request_type="Wanted")
            spans.append([values.get(header) for header in headers])
    book.create_sheet("Input Audit").append(["Product category", category])
    book.save(path)
    book.close()


def new_category(tmp_path, tiny_checkpoint):
    from annotation_workbook_generator.attribute_map import profile_catalog, validate_map
    catalog = tmp_path / "catalog.csv"
    catalog.write_text("Item Number,Web Product Description,Color,Colour\n1,widgets,Blue,Blue\n2,widgets,Red,Red\n3,widgets,Green,Green\n4,widgets,Yellow,Yellow\n", encoding="utf-8")
    profile = profile_catalog(catalog, "Widgets")
    for field in profile["fields"]:
        field.update(decision="keep" if field["source"] == "Color" else "map", attribute="Color")
    mapping = validate_map(profile, profile)
    mapping.update(reviewed_by="Synthetic Test Reviewer", confirmed_reviewed=True, reviewed_at=1)
    write_json(tmp_path / "map.json", mapping)
    write_json(tmp_path / "dictionary.json", ["Color"])
    review_book(tmp_path / "reviewed.xlsx")
    return {"initial_model": str(tiny_checkpoint), "epochs": 1, "batch_size": 4, "holdout_fraction": .25,
            "review_confirmation": {"reviewed_by": "Synthetic Test Reviewer", "confirmed_on": "2026-10-22"},
            "categories": [{"name": "Widgets", "catalog": str(catalog), "attribute_map": str(tmp_path / "map.json"),
                            "dictionary": str(tmp_path / "dictionary.json"), "workbooks": [str(tmp_path / "reviewed.xlsx")]}]}


def example(query="blue widgets", text="blue", role="ATTRIBUTE", attribute="Color", normalized="Blue", request="Wanted"):
    return {"query": query, "category": "Widgets", "source": {"workbook": "synthetic", "query_id": "1", "annotator": "Synthetic Test Reviewer"},
            "labels": [{"start": query.index(text), "end": query.index(text) + len(text), "text": text,
                        "role": role, "attribute": attribute, "normalized_value": normalized, "request_type": request}]}


def test_strict_alignment_and_length_reject_instead_of_truncating(tiny_checkpoint):
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(tiny_checkpoint, local_files_only=True)
    tags = {"O": 0, "B-Color": 1, "I-Color": 2}
    ids, mask, labels = encode_reviewed(tokenizer, [example()], tags, {"Color": "Color"}, 64)
    assert ids.shape == mask.shape == labels.shape
    assert labels.tolist() == [[-100, 1, 0, -100]]
    with pytest.raises(ValueError, match="partially overlaps"):
        encode_reviewed(tokenizer, [example(text="blu")], tags, {"Color": "Color"}, 64)
    with pytest.raises(ValueError, match="needs.*tokens"):
        encode_reviewed(tokenizer, [example(query="blue widgets widgets widgets")], tags, {"Color": "Color"}, 4)


def test_no_minimum_label_cutoff_and_roles_survive_actual_warm_start(tmp_path, tiny_checkpoint):
    rows = [example(), example(query="red widgets", text="widgets", role="PRODUCT_TYPE", attribute=None, normalized="Widget")]
    result = fit_distilbert(tiny_checkpoint, tmp_path / "trained", rows, {"Color": "Color"}, {"epochs": 1, "batch_size": 2})
    assert set(result["labels"]) == {"Color", "PRODUCT_TYPE"}
    assert "B-Color" in result["copied_head_tags"] and "O" in result["copied_head_tags"]
    assert "B-PRODUCT_TYPE" in json.loads((tmp_path / "trained/config.json").read_text(encoding="utf-8"))["id2label"].values()


def test_reserved_groups_and_conflicting_normalizations_are_separate():
    from app.extractor.train import make_nlp
    rows = [example(query=f"{color} widgets", text=color, normalized=color.title()) for color in ["blue", "red", "green", "yellow"]]
    fit, reserved = split_reviewed(rows + [deepcopy(rows[0])], .5, 42)
    assert {query_digest(row["query"]) for row in fit}.isdisjoint(query_digest(row["query"]) for row in reserved)
    conflict = deepcopy(rows[0])
    conflict["labels"][0].update(normalized_value="Azure", request_type="Excluded")
    support = reviewed_values([rows[0], conflict], {"Color": "Color"}, make_nlp())
    assert support["attributes"]["Color"]["blue"]["values"] == ["Azure", "Blue"]
    assert support["conflicts"] and "request_type" not in support["attributes"]["Color"]["blue"]


def test_reviewed_labels_become_confidence_training_spans():
    rows = [example(), example(query="red widgets", text="widgets", role="PRODUCT_TYPE", attribute=None), {**example(), "category": "Other"}]
    assert gold_queries(rows, "Widgets") == [("blue widgets", [(0, 4, "Color")]), ("red widgets", [(4, 11, "PRODUCT_TYPE")])]


def test_no_invented_size_mapping_and_unapproved_map_rejected(tmp_path, tiny_checkpoint):
    config = new_category(tmp_path, tiny_checkpoint)
    write_json(tmp_path / "dictionary.json", ["Size"])
    assert internal_mapping(config["categories"][0], {"attribute_names": {"ATTR_GLOVE_SIZE": "Glove Size"}}) == {"Size": "Size"}
    mapping = json.loads((tmp_path / "map.json").read_text(encoding="utf-8"))
    mapping.pop("confirmed_reviewed")
    write_json(tmp_path / "map.json", mapping)
    with pytest.raises(ValueError, match="human approval"):
        approved_map(config["categories"][0])


def test_actual_tiny_candidate_compiles_catalog_and_reserves_groups(tmp_path, tiny_checkpoint):
    from app.hybrid_backend import HybridBackend
    config = new_category(tmp_path, tiny_checkpoint)
    config["categories"][0]["category_aliases"] = ["gizmos"]
    preflight = training_summary(config)
    assert preflight["candidate_categories"] == ["Widgets"]
    assert (preflight["fit_queries"], preflight["reserved_queries"]) == (3, 1)
    result = train_candidate(config, tmp_path / "candidate")
    assert result["evaluation"]["status"] == "unavailable"
    backend = HybridBackend(tmp_path / "candidate")
    assert backend.predict("gizmos")["category"] == "Widgets"
    assert backend.health()["category_models"] == {"Widgets": True}
    assert backend.predict("widgets")["category"] == "Widgets"
    assert backend.predict("blue widgets")["category"] == "Widgets"
    registry = json.loads((tmp_path / "candidate/runtime.json").read_text(encoding="utf-8"))
    category = registry["categories"][0]["id"]
    serving = json.loads((tmp_path / "candidate/extractor.json").read_text(encoding="utf-8"))
    assert serving["families"][category]["calibration"]["path"] == "calibration.json"
    assert not (tmp_path / f"candidate/derived/{category}/calibration.json").exists()
    assert result["evaluation"]["confidence_model"]["Widgets"]["status"] == "uncalibrated"
    assert "held-out queries" in result["evaluation"]["confidence_model"]["Widgets"]["reason"]
    model = json.loads((tmp_path / f"candidate/derived/{category}/model.json").read_text(encoding="utf-8"))
    assert model["forms"]["blue"]["attrs"]["Color"] == 1
    assert registry["provenance"]["review_confirmation"]["confirmed_on"] == "2026-10-22"
    assert set(registry["provenance"]["training_query_sha256"]).isdisjoint(registry["provenance"]["reserved_query_sha256"])
    support = json.loads((tmp_path / f"candidate/derived/{category}/reviewed_values.json").read_text(encoding="utf-8"))
    audit = json.loads(Path(result["audit"]).read_text(encoding="utf-8"))
    assert {row["labels"][0]["text"] for row in audit["reserved_examples"]}.isdisjoint(support["attributes"]["Color"])
    with pytest.raises(ValueError, match="overwrite"):
        train_candidate(config, tmp_path / "candidate")


def test_parent_categories_and_files_survive_adding_category(tmp_path, tiny_checkpoint):
    from test_hybrid_runtime_core import seed
    from app.hybrid_backend import HybridBackend
    from app.workflow_store import digest
    config = new_category(tmp_path, tiny_checkpoint)
    parent = seed(tmp_path / "parent")
    from app.extractor.calibrate import FEATURES
    from test_hybrid_runtime_core import refresh_inventory
    calibration_path = parent / "derived/same/calibration.json"
    write_json(calibration_path, {"features": FEATURES, "mean": [0.] * len(FEATURES),
                                 "scale": [1.] * len(FEATURES), "weights": [0.] * len(FEATURES), "bias": 10.})
    refresh_inventory(parent)
    calibration_digest = digest(calibration_path)
    config["parent_runtime"] = str(parent)
    preflight = training_summary(config)
    assert preflight["inherited_categories"] == ["Same"]
    assert preflight["candidate_categories"] == ["Same", "Widgets"]
    expected = digest(parent / "derived/same/model.json")
    result = train_candidate(config, tmp_path / "with-parent")
    assert result["categories"] == ["Same", "Widgets"]
    assert digest(tmp_path / "with-parent/derived/same/model.json") == expected
    assert digest(tmp_path / "with-parent/derived/same/calibration.json") == calibration_digest
    assert HybridBackend(tmp_path / "with-parent").predict("red Same")["extractions"][0]["normalized_value"] == "Red"
    (tmp_path / "snapshot").mkdir()
    snapshot = snapshot_config(config, tmp_path / "snapshot")
    assert snapshot["parent_runtime"] == "parent-runtime"
    assert digest(tmp_path / "snapshot/parent-runtime/derived/same/model.json") == expected


def test_training_fits_a_confidence_model_into_the_candidate(tmp_path, tiny_checkpoint, monkeypatch):
    from app.extractor.calibrate import Calibrator
    from app.extractor.extract_hybrid import engine
    from app.extractor.train import load_config, use_runtime
    from app.hybrid_backend import HybridBackend
    rows = [({"model": .9, "share": .9, "rows": 5}, 1.), ({"model": .2, "share": .1, "rows": 1}, 0.)] * 100
    monkeypatch.setattr("app.extractor.train_calibrator.collect_examples",
                        lambda *args: (rows, [f"query {index}" for index in range(len(rows))]))
    monkeypatch.setattr("app.hybrid_training.gold_queries", lambda *args: [("blue widgets", [])] * 12)
    config = new_category(tmp_path, tiny_checkpoint)
    result = train_candidate(config, tmp_path / "candidate")
    outcome = result["evaluation"]["confidence_model"]["Widgets"]
    assert outcome["status"] == "calibrated" and outcome["examples"] == 200
    assert outcome["held_out_queries"] == 12 and outcome["all_queries"] == 24
    registry = json.loads((tmp_path / "candidate/runtime.json").read_text(encoding="utf-8"))
    category = registry["categories"][0]["id"]
    assert f"derived/{category}/calibration.json" in registry["files"]
    assert HybridBackend(tmp_path / "candidate").health()["categories"] == ["Widgets"]
    with use_runtime(tmp_path / "candidate/extractor.json"):
        assert Calibrator.load(load_config(category)).fitted["examples"] == 200
        assert engine(category).rules.calibrator.fitted["examples"] == 200


def test_retraining_a_category_drops_its_parent_confidence_model(tmp_path, tiny_checkpoint):
    from test_hybrid_runtime_core import refresh_inventory, seed
    from app.extractor.calibrate import FEATURES
    from app.hybrid_backend import HybridBackend
    config = new_category(tmp_path, tiny_checkpoint)
    parent = seed(tmp_path / "parent-calibrated")
    write_json(parent / "derived/same/calibration.json", {"features": FEATURES, "mean": [0.] * len(FEATURES),
               "scale": [1.] * len(FEATURES), "weights": [0.] * len(FEATURES), "bias": 10.})
    refresh_inventory(parent)
    item = config["categories"][0]
    item.pop("catalog")
    item.pop("attribute_map")
    item["name"] = "Same"
    review_book(Path(item["workbooks"][0]), "Same")
    config["parent_runtime"] = str(parent)
    result = train_candidate(config, tmp_path / "retrained")
    assert not (tmp_path / "retrained/derived/same/calibration.json").exists()
    assert result["evaluation"]["confidence_model"]["Same"]["status"] == "uncalibrated"
    assert HybridBackend(tmp_path / "retrained").health()["categories"] == ["Same"]


def test_case_only_reviewed_dictionary_union_has_one_approved_spelling(tmp_path, tiny_checkpoint):
    from test_hybrid_runtime_core import seed
    from app.hybrid_backend import HybridBackend
    config = new_category(tmp_path, tiny_checkpoint)
    parent = seed(tmp_path / "parent-case")
    item = config["categories"][0]
    item.pop("catalog")
    item.pop("attribute_map")
    item["name"] = "Same"
    review_book(Path(item["workbooks"][0]), "Same")
    write_json(Path(item["dictionary"]), ["COLOR"])
    config["parent_runtime"] = str(parent)
    assert internal_mapping(item, {"attribute_names": {"Color": "Color"}}) == {"COLOR": "Color"}
    train_candidate(config, tmp_path / "case-candidate")
    health = HybridBackend(tmp_path / "case-candidate").health()
    assert health["categories"] == ["Same"]
    registry = json.loads((tmp_path / "case-candidate/runtime.json").read_text(encoding="utf-8"))
    assert registry["categories"][0]["attribute_names"]["Color"] == "COLOR"


def test_reviewed_unit_normalization_preserves_canonical_and_query_operator(tmp_path, monkeypatch):
    from test_hybrid_runtime_core import seed
    from app.extractor import extract_ner
    from app.hybrid_backend import HybridBackend
    from app.workflow_store import digest
    root = seed(tmp_path / "units")
    config = json.loads((root / "extractor.json").read_text(encoding="utf-8"))
    config["families"]["same"].update(display_name="Same", reviewed_attributes=["Thickness"],
                                          reviewed_values_path="derived/same/reviewed_values.json")
    support = {"format_version": 1, "attributes": {"Thickness": {"5 mil": {"values": ["0.127 mm"], "sources": [{"annotator": "Synthetic Test Reviewer"}]}}}, "roles": {}}
    write_json(root / "extractor.json", config)
    write_json(root / "derived/same/reviewed_values.json", support)
    write_json(root / "dictionaries/same.json", ["Color", "Thickness"])
    registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    registry["categories"][0]["attribute_names"]["Thickness"] = "Thickness"
    for path in [root / "extractor.json", root / "dictionaries/same.json", root / "derived/same/reviewed_values.json"]:
        registry["files"][path.relative_to(root).as_posix()] = digest(path)
    registry["categories"][0]["dictionary_sha256"] = digest(root / "dictionaries/same.json")
    write_json(root / "runtime.json", registry)
    monkeypatch.setattr(extract_ner, "predict", lambda query, *args: [{"span": [query.index("5 mil"), query.index("5 mil") + 5],
                                                                          "text": "5 mil", "attribute": "Thickness", "confidence": .99}])
    result = HybridBackend(root).predict("Same without 5 mil")
    value = next(item for item in result["extractions"] if item["attribute"] == "Thickness")
    assert value["normalized_value"] == "0.127 mm" and value["unit"] == "millimeters"
    assert value["request_type"] == "Excluded"


def test_parent_known_fit_queries_cannot_be_reserved_and_reserve_stays_locked():
    rows = [example(query=f"{color} widgets", text=color, normalized=color.title())
            for color in ["blue", "red", "green", "yellow"]]
    known_fit = {query_digest(rows[0]["query"])}
    old_reserve = {query_digest(rows[1]["query"])}
    fit, reserved = split_reviewed(rows, .75, 99, known_fit, old_reserve)
    fit_keys = {query_digest(row["query"]) for row in fit}
    reserved_keys = {query_digest(row["query"]) for row in reserved}
    assert known_fit <= fit_keys and old_reserve <= reserved_keys
    assert not fit_keys & reserved_keys
    with pytest.raises(ValueError, match="overlapping"):
        split_reviewed(rows, .2, 42, known_fit, known_fit)


def test_approved_source_mapping_preserves_relevant_legal_rules_and_codes(tmp_path):
    from app.extractor.train import load_config
    from app.hybrid_training import compile_catalog
    catalog = tmp_path / "sizes.csv"
    catalog.write_text("Item Number,Glove Size\n1,XL\n", encoding="utf-8")
    item = {"name": "Widgets", "catalog": str(catalog), "attribute_map": str(tmp_path / "approved.json")}
    mapping = {"reviewed_by": "Synthetic Reviewer", "fields": [{"source": "Glove Size", "decision": "map", "attribute": "Size"}]}
    write_json(tmp_path / "approved.json", mapping)
    folder = tmp_path / "derived"
    write_json(folder / "attribute_dictionary.json", {"Glove Size": "ATTR_GLOVE_SIZE"})
    write_json(folder / "value_rules.json", {"maps": {"ATTR_GLOVE_SIZE": {"XL": "Extra Large"}}, "allowed": {}})
    write_json(folder / "model.json", {"designations": {"xl": [{"attribute": "ATTR_GLOVE_SIZE", "value": "XL", "count": 20, "of": 20}]},
                                      "synonyms": {"xl|ATTR_GLOVE_SIZE": "XL"}})
    compile_catalog(item, mapping, {"Size": "Size"}, load_config("gloves"), folder, "widgets")
    assert json.loads((folder / "value_rules.json").read_text(encoding="utf-8"))["maps"] == {"Size": {"XL": "Extra Large"}}
    model = json.loads((folder / "model.json").read_text(encoding="utf-8"))
    assert model["designations"]["xl"][0]["attribute"] == "Size"
    assert model["synonyms"] == {"xl|Size": "XL"}


def test_brand_role_does_not_become_brand_attribute_during_casefold_transfer(tmp_path, tiny_checkpoint):
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    model = AutoModelForTokenClassification.from_pretrained(tiny_checkpoint, local_files_only=True)
    model.config.id2label = {0: 'O', 1: 'B-BRAND', 2: 'I-BRAND'}
    model.config.label2id = {tag: index for index, tag in model.config.id2label.items()}
    checkpoint = tmp_path / 'brand-checkpoint'
    model.save_pretrained(checkpoint)
    AutoTokenizer.from_pretrained(tiny_checkpoint, local_files_only=True).save_pretrained(checkpoint)
    row = example(role='BRAND', attribute=None, normalized='Blue')
    report = fit_distilbert(checkpoint, tmp_path / 'brand-trained', [row], {'Brand': 'Brand'},
                           {'epochs': 1, 'batch_size': 1}, {'Brand': 'Brand'})
    assert 'B-BRAND' in report['copied_head_tags']
    assert 'Brand' not in report['labels']


def test_replacement_map_translates_head_and_reviewed_support_and_drops_removed_names(tmp_path, tiny_checkpoint):
    from openpyxl import load_workbook
    from test_hybrid_runtime_core import seed, refresh_inventory
    config = new_category(tmp_path, tiny_checkpoint)
    item = config['categories'][0]
    item['name'] = 'Same'
    mapping = json.loads(Path(item['attribute_map']).read_text(encoding="utf-8"))
    mapping['category'] = 'Same'
    mapping['approved_attributes'] = ['Finish']
    for field in mapping['fields']:
        field['attribute'] = 'Finish'
    write_json(Path(item['attribute_map']), mapping)
    write_json(Path(item['dictionary']), ['Finish'])
    review_book(Path(item['workbooks'][0]), 'Same')
    book = load_workbook(item['workbooks'][0])
    for row in book['Spans'].iter_rows(min_row=2):
        if row[6].value == 'Color':
            row[6].value = 'Finish'
    book.save(item['workbooks'][0])
    book.close()
    parent = seed(tmp_path / 'parent-remap')
    settings = json.loads((parent / 'extractor.json').read_text(encoding="utf-8"))
    settings['families']['same'].update(reviewed_attributes=['Color', 'Ghost'],
                                      reviewed_values_path='derived/same/reviewed_values.json')
    write_json(parent / 'extractor.json', settings)
    write_json(parent / 'derived/same/reviewed_values.json', {
        'attributes': {'Color': {'red': {'values': ['Crimson'], 'sources': []}},
                       'Ghost': {'foo': {'values': ['Obsolete'], 'sources': []}}}, 'roles': {}})
    write_json(parent / 'dictionaries/same.json', ['Color', 'Ghost'])
    registry = json.loads((parent / 'runtime.json').read_text(encoding="utf-8"))
    registry['categories'][0]['attribute_names']['Ghost'] = 'Ghost'
    write_json(parent / 'runtime.json', registry)
    refresh_inventory(parent)
    config['parent_runtime'] = str(parent)
    result = train_candidate(config, tmp_path / 'remapped')
    registry = json.loads((tmp_path / 'remapped/runtime.json').read_text(encoding="utf-8"))
    entry = registry['categories'][0]
    assert entry['attribute_names'] == {'Finish': 'Finish', 'Brand': 'Brand'}
    support = json.loads((tmp_path / 'remapped/derived/same/reviewed_values.json').read_text(encoding="utf-8"))
    assert set(support['attributes']) == {'Finish'}
    assert 'Crimson' in support['attributes']['Finish']['red']['values']
    audit = json.loads(Path(result['audit']).read_text(encoding="utf-8"))
    report = audit['categories']['Same']
    assert 'B-Finish' in report['copied_head_tags']
    assert 'Color' not in report['labels'] and 'Ghost' not in report['labels']


def test_explicit_ignored_field_is_not_reinterpreted_as_brand_metadata(tmp_path):
    from app.extractor.train import load_config
    from app.hybrid_training import compile_catalog
    catalog = tmp_path / 'brand.csv'
    catalog.write_text('Item Number,Color,Manufacturer Name\n1,Red,Acme\n', encoding="utf-8")
    mapping = {'reviewed_by': 'Synthetic Reviewer', 'fields': [
        {'source': 'Color', 'decision': 'keep', 'attribute': 'Color'},
        {'source': 'Manufacturer Name', 'decision': 'ignore'}]}
    write_json(tmp_path / 'map.json', mapping)
    item = {'name': 'Widgets', 'catalog': str(catalog), 'attribute_map': str(tmp_path / 'map.json')}
    compile_catalog(item, mapping, {'Color': 'Color'}, load_config('gloves'), tmp_path / 'compiled', 'widgets')
    assert json.loads((tmp_path / 'compiled/brands.json').read_text(encoding="utf-8")) == {}
    artifact = json.loads((tmp_path / 'compiled/model.json').read_text(encoding="utf-8"))
    assert 'acme' not in artifact['forms']
