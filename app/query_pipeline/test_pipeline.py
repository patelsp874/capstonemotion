import json
from argparse import Namespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .__main__ import ambiguous_keys, consolidate, evaluate_external, load_bundle, predict_one, split_holdout, train
from .models import classify, exclusion_cue, extract, fit_models, request_cue
from .workbooks import TOKEN, TrainingSet, load_dictionary, load_reviewed_workbook, parse_dictionary, validate_spans


def row(query, index, action, role=None, attribute=None, value=None, request=None):
    token = list(TOKEN.finditer(query))[index - 1]
    return (index + 1, {"query_id": "Q00001", "query": query, "token_index": index,
                        "token_text": token.group(), "action": action, "role": role,
                        "attribute": attribute, "normalized_value": value, "request_type": request,
                        "start_char": token.start(), "end_char": token.end(),
                        "custom_start_char": None, "custom_end_char": None})


class WorkbookValidationTests(unittest.TestCase):
    def test_reconstructs_human_multiword_and_negative_spans(self):
        query = "Bob Dale Gloves non nitrile"
        rows = [row(query, 1, "LABEL", "BRAND", value="Bob Dale Gloves", request="Wanted"),
                row(query, 2, "CONTINUE"), row(query, 3, "CONTINUE"),
                row(query, 4, "LABEL", "ATTRIBUTE", "Material", "Nitrile", "Excluded"),
                row(query, 5, "CONTINUE")]
        labels = validate_spans(Path("sample.xlsx"), "Q00001", query, rows, {"material": "Material"})
        self.assertEqual([(item["text"], item["role"], item["request_type"]) for item in labels],
                         [("Bob Dale Gloves", "BRAND", "Wanted"), ("non nitrile", "ATTRIBUTE", "Excluded")])

    def test_rejects_unreviewed_and_invalid_spans(self):
        query = "red gloves"
        rows = [row(query, 1, "LABEL", "ATTRIBUTE", "Color", "Red", "Wanted"),
                row(query, 2, "UNSURE")]
        with self.assertRaisesRegex(ValueError, "unresolved action"):
            validate_spans(Path("sample.xlsx"), "Q00001", query, rows, {"color": "Color"})
        rows[1] = row(query, 2, "CONTINUE")
        rows[0][1]["attribute"] = "Made Up"
        with self.assertRaisesRegex(ValueError, "approved dictionary"):
            validate_spans(Path("sample.xlsx"), "Q00001", query, rows, {"color": "Color"})

    def test_custom_boundary_and_covered_token(self):
        query = "non nitrile"
        first = row(query, 1, "LABEL", "ATTRIBUTE", "Material", "Nitrile", "Excluded")
        first[1]["custom_start_char"] = 0
        first[1]["custom_end_char"] = len(query)
        labels = validate_spans(Path("sample.xlsx"), "Q00001", query,
                                [first, row(query, 2, "COVERED")], {"material": "Material"})
        self.assertEqual(labels[0]["text"], query)

    def test_source_query_preserves_trailing_space(self):
        query = "chemical hose "
        rows = [row(query, 1, "LABEL", "ATTRIBUTE", "Hose Type", "Chemical", "Wanted"),
                row(query, 2, "LABEL", "PRODUCT_TYPE", value="Hose", request="Wanted")]
        labels = validate_spans(Path("sample.xlsx"), "Q00001", query, rows,
                                {"hose type": "Hose Type"})
        self.assertEqual([label["text"] for label in labels], ["chemical", "hose"])

    def test_custom_boundary_can_select_part_of_token(self):
        query = "1 1/2in.x50ft"
        diameter = row(query, 1, "LABEL", "ATTRIBUTE", "Nominal Hose Inner Diameter",
                       "1.5 in", "Wanted")
        diameter[1]["custom_start_char"] = 0
        diameter[1]["custom_end_char"] = 7
        length = row(query, 4, "LABEL", "ATTRIBUTE", "Length", "50 ft", "Wanted")
        length[1]["custom_start_char"] = 9
        length[1]["custom_end_char"] = len(query)
        labels = validate_spans(Path("sample.xlsx"), "Q00001", query,
                                [diameter, row(query, 2, "COVERED"),
                                 row(query, 3, "COVERED"), length],
                                {"nominal hose inner diameter": "Nominal Hose Inner Diameter",
                                 "length": "Length"})
        self.assertEqual([label["text"] for label in labels], ["1 1/2in", "50ft"])

    def test_custom_spans_can_split_one_token_between_attributes(self):
        query = "17mm idx35mm od"
        bore = row(query, 1, "LABEL", "ATTRIBUTE", "Bore Diameter", "17 mm", "Wanted")
        bore[1]["custom_start_char"] = 0
        bore[1]["custom_end_char"] = 7
        outside = row(query, 2, "LABEL", "ATTRIBUTE", "Outside Diameter", "35 mm", "Wanted")
        outside[1]["custom_start_char"] = 8
        outside[1]["custom_end_char"] = 15
        labels = validate_spans(Path("sample.xlsx"), "Q00001", query,
                                [bore, outside, row(query, 3, "COVERED")],
                                {"bore diameter": "Bore Diameter",
                                 "outside diameter": "Outside Diameter"})
        self.assertEqual([label["text"] for label in labels], ["17mm id", "35mm od"])

    def test_structured_dictionary_aliases_are_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "attributes.json"
            path.write_text(json.dumps({"attributes": [{"name": "Color", "aliases": ["Glove Color"]},
                                                        {"name": "Glove Size", "values": [
                                                            {"canonical": "2XL", "aliases": ["XXL", "2 XL"]}]}]}), encoding="utf-8")
            self.assertEqual(parse_dictionary(path)["glove color"], "Color")
            self.assertNotIn("Liner Color", parse_dictionary(path))
            self.assertEqual(load_dictionary(path)[1]["Glove Size"]["xxl"], "2XL")

    def test_existing_demo_is_not_training_data(self):
        path = Path("outputs/annotation_workbook_generator/gloves_review_filled_example.xlsx")
        if not path.exists():
            self.skipTest("local demonstration workbook is not present")
        with tempfile.TemporaryDirectory() as directory:
            dictionary = Path(directory) / "dictionary.json"
            dictionary.write_text(json.dumps(["Material", "Color", "Glove Size"]), encoding="utf-8")
            dataset = load_reviewed_workbook(path, dictionary, "Gloves")
            self.assertEqual(dataset.examples, [])


def example(category, query, text, attribute):
    start = query.index(text)
    return {"category": category, "query": query,
            "labels": [{"start": start, "end": start + len(text), "text": text,
                        "role": "ATTRIBUTE", "attribute": attribute,
                        "normalized_value": text.title(), "request_type": "Wanted"}],
            "source": {"workbook": "test.xlsx"}}


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.examples = [
            example("Gloves", "red gloves", "red", "Color"),
            example("Gloves", "blue gloves", "blue", "Color"),
            example("Gloves", "black work gloves", "black", "Color"),
            example("Ball Bearings", "30 mm ball bearing", "30", "Bore Diameter"),
            example("Ball Bearings", "40 mm ball bearing", "40", "Bore Diameter"),
            example("Ball Bearings", "50 mm sealed bearings", "50", "Bore Diameter")]

    def test_category_first_then_matching_dictionary(self):
        router, models, lookups, counts = fit_models(self.examples)
        route = classify(router, "red gloves", threshold=0.5, margin=0.0)
        self.assertEqual(route["category"], "Gloves")
        found, review = extract(models["Gloves"], lookups["Gloves"], "red gloves", minimum=0.5)
        self.assertEqual([(item["attribute"], item["normalized_value"]) for item in found],
                         [("Color", "Red")])
        bundle = ({"ambiguous_queries": [], "category_threshold": 0.5, "token_threshold": 0.5},
                  {"router": router, "models": models}, lookups, {})
        prediction = predict_one(bundle, "red gloves")
        self.assertEqual(prediction["category"], "Gloves")
        self.assertEqual(prediction["extractions"][0]["attribute"], "Color")

    def test_unknown_category_abstains_with_high_threshold(self):
        router, _, _, _ = fit_models(self.examples)
        self.assertIsNone(classify(router, "gauge", threshold=0.99)["category"])

    def test_explicit_exclusion_near_attribute(self):
        query = "non nitrile gloves"
        self.assertTrue(exclusion_cue(query, 4, 11))
        self.assertTrue(exclusion_cue(query, 0, 11))
        self.assertTrue(exclusion_cue("nitrile free gloves", 0, 7))
        self.assertFalse(exclusion_cue("nitrile gloves", 0, 7))
        self.assertEqual(request_cue("at least 15 mil gloves", 9, 15), "At least")
        self.assertEqual(request_cue(">=15 mil gloves", 0, 4), "At least")

    def test_excluded_lookup_needs_matching_query_wording(self):
        _, models, lookups, _ = fit_models(self.examples)
        lookups["Gloves"]["ATTRIBUTE::Color"]["red"] = [("Red", "Excluded")]
        found, review = extract(models["Gloves"], lookups["Gloves"], "red gloves", minimum=0.5)
        self.assertEqual(found, [])
        self.assertEqual(review[0]["reason"], "request wording conflicts with reviewed request type")

    def test_conflicting_category_query_abstains(self):
        data = self.examples + [example("Ball Bearings", "red gloves", "red", "Bore Diameter")]
        router, _, _, _ = fit_models(data)
        self.assertIsNone(classify(router, "red gloves", ambiguous_keys(data), threshold=0.1, margin=0)["category"])

    def test_grouped_holdout_and_duplicate_validation(self):
        train, heldout = split_holdout(self.examples, seed=42, fraction=0.33)
        self.assertFalse({row["query"] for row in train} & {row["query"] for row in heldout})
        self.assertEqual(len(consolidate(self.examples + [self.examples[0]])), len(self.examples))
        altered = dict(self.examples[0])
        altered["labels"] = []
        with self.assertRaisesRegex(ValueError, "Conflicting reviewed labels"):
            consolidate(self.examples + [altered])

    def test_duplicate_spacing_and_case_keep_matching_reviewed_labels(self):
        def reviewed(query, qid, value="Chemical"):
            return {"category": "Gloves", "query": query,
                    "labels": [{"start": 0, "end": 8, "role": "ATTRIBUTE",
                                "attribute": "Protection Type", "normalized_value": value,
                                "request_type": "Wanted"},
                               {"start": query.index("gloves" if query.islower() else "GLOVES"),
                                "end": len(query), "role": "PRODUCT_TYPE", "attribute": None,
                                "normalized_value": "Gloves", "request_type": "Wanted"}],
                    "source": {"workbook": "gloves.xlsx", "query_id": qid}}
        versions = [reviewed("CHEMICAL GLOVES", "Q00045"),
                    reviewed("chemical gloves", "Q00086"),
                    reviewed("chemical  gloves", "Q00194")]
        self.assertEqual(len(consolidate(versions)), 1)
        conflicting = reviewed("chemical  gloves", "Q00195", "Acid")
        with self.assertRaisesRegex(ValueError, "Q00045.*Q00195"):
            consolidate([versions[0], conflicting])

    def test_partial_token_reviewed_spans_do_not_stop_training(self):
        partial = {"category": "Ball Bearings", "query": "17mm idx35mm od",
                   "labels": [{"start": 0, "end": 7, "text": "17mm id", "role": "ATTRIBUTE",
                               "attribute": "Bore Diameter", "normalized_value": "17 mm",
                               "request_type": "Wanted"},
                              {"start": 8, "end": 15, "text": "35mm od", "role": "ATTRIBUTE",
                               "attribute": "Outside Diameter", "normalized_value": "35 mm",
                               "request_type": "Wanted"}],
                   "source": {"workbook": "bearings.xlsx", "query_id": "Q00117"}}
        _, models, lookups, counts = fit_models(self.examples + [partial])
        self.assertIn("Ball Bearings", models)
        self.assertEqual(counts["Ball Bearings"]["span_model_skipped_queries"], [partial["source"]])
        self.assertIn("17mm id", lookups["Ball Bearings"]["ATTRIBUTE::Bore Diameter"])
        self.assertIn("35mm od", lookups["Ball Bearings"]["ATTRIBUTE::Outside Diameter"])

    def test_training_writes_loadable_weights_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "weights"
            args = Namespace(config=None, workbook=["Gloves=gloves.xlsx", "Ball Bearings=bearings.xlsx"],
                             dictionary=["Gloves=gloves.json", "Ball Bearings=bearings.json"],
                             output=str(output), seed=42, holdout_fraction=0.25,
                             category_threshold=0.5, token_threshold=0.5)
            def load(path, dictionary, category):
                return TrainingSet(category, [x for x in self.examples if x["category"] == category],
                                   {"workbook": str(path), "sha256": "test", "dictionary": str(dictionary)})
            with patch("query_pipeline.__main__.load_reviewed_workbook", side_effect=load), \
                 patch("query_pipeline.__main__.load_dictionary", return_value=({}, {})):
                train(args)
            self.assertTrue((output / "weights.joblib").is_file())
            self.assertTrue((output / "evaluation.json").is_file())
            result = predict_one(load_bundle(output), "red gloves")
            self.assertEqual(result["category"], "Gloves")
            self.assertEqual(result["extractions"][0]["normalized_value"], "Red")
            heldout = [example("Gloves", "green gloves", "green", "Color"),
                       example("Ball Bearings", "60 mm ball bearing", "60", "Bore Diameter")]
            report_path = Path(directory) / "external.json"
            eval_args = Namespace(config=None, workbook=args.workbook, dictionary=args.dictionary,
                                  model_dir=str(output), output=str(report_path))
            def load_eval(path, dictionary, category):
                return TrainingSet(category, [x for x in heldout if x["category"] == category],
                                   {"workbook": str(path), "sha256": "test", "dictionary": str(dictionary)})
            with patch("query_pipeline.__main__.load_reviewed_workbook", side_effect=load_eval):
                evaluate_external(eval_args)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "external_held_out")
            self.assertIn("span_detection_exact", report)
            self.assertIn("normalized_value_exact", report)


if __name__ == "__main__":
    unittest.main()
