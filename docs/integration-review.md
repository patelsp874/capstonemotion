> Historical category-first documentation from the starting snapshot. For the current hybrid_2 implementation, see [the hybrid handoff](hybrid/README.md).

# Integration review: story/67-merging-code

Changes are uncommitted and unstaged. The current category-first predictor is the serving authority; the old HTTP server is not copied. `.devops/` is untouched. The original untracked NER directory and `example_payloads.json` are preserved byte-for-byte and remain untracked.

## What changed

- Pure category-first prediction, strict reviewed-workbook loading, training, and evaluation live in `app/query_pipeline/`.
- Portable workbook generation and explicit attribute-map approval live in `app/annotation_workbook_generator/`; the template contains synthetic sample rows only.
- Flask loads one validated bundle per app, chooses a category before extracting attributes, and refuses dictionary/model mismatches. Missing artifacts degrade extraction to 503 while `/healthz` and `/demo` remain available.
- The demo visual HTML and CSS are identical to HEAD. JavaScript reads the canonical API response, shows category uncertainty and review candidates, and preserves highlighting, the table, “Why”, JSON tabs, and copy behavior.
- Minimal artifact preparation, startup, end-to-end checking, and category onboarding are documented. Raw input data and trained weights stay outside tracked source.
- Default tests cover the active runtime without legacy NLP packages. The historical offline tests were moved to `app/legacy_tests/`; their assertions are retained except the two obsolete family-based HTTP tests, now replaced by canonical API coverage.

## Exact serving artifacts and packaging decision

No client artifact needs to be committed when using the external runtime mount. The working local bundle is in ignored `app/instance/category-demo/`. For a self-contained artifact commit, the following **nine** files would be required; such a commit/staging is not authorized and has not occurred. Paths are relative to that ignored directory:

| File | Bytes | Role |
| --- | ---: | --- |
| `model/weights.joblib` | 4,881,924 | Current router and four span models |
| `model/manifest.json` | 11,449 | Categories, thresholds, category-qualified source hashes |
| `model/normalization.json` | 116,127 | Reviewed normalized phrases |
| `model/dictionary_value_aliases.json` | 13,272 | Approved value aliases |
| `dictionaries/01.json` | 5,677 | AC Motors approved attributes |
| `dictionaries/02.json` | 7,075 | Ball Bearings approved attributes |
| `dictionaries/03.json` | 4,162 | Gloves approved attributes |
| `dictionaries/04.json` | 5,377 | Industrial Hoses approved attributes |
| `runtime.json` | 792 | Category-to-dictionary registry and hashes |
| **Required total** | **5,045,855** | **About 4.81 MiB** |

The serving manifest adds category provenance recovered from the source model’s external training audit; its weights and predictor outputs are unchanged. New training manifests write that provenance directly. No training query text is copied for this step.

The model/dictionary payload alone is 5,045,063 bytes. `artifact-inventory.json` is an optional 2,110-byte local audit file with exact original paths and SHA-256 hashes. It is not needed for serving and should remain local. A prepared snapshot including that inventory is 5,047,965 bytes.

Optional original model audit files are `evaluation.json` (24,700 bytes) and `training_examples.jsonl` (711,106 bytes). Neither is needed for the demo; the latter contains client queries. Reviewed workbooks, approved source-field maps, raw Motion catalogues, query exports, generated client workbooks, source state, archives and ZIPs are not copied into the runtime or proposed source changes. Keep them in the original data project or an approved external store. Full training/evaluation audit remains in that project.

The original `app/app/extractor/derived/ner/` is 266,267,357 bytes across five files and is not used or included in Docker. `example_payloads.json` is 15,507 bytes of old example output; it is not training data and is not used by the new backend. Do not stage either as part of this integration.

## Verification results

- Before editing: existing Flask/legacy suite **72 passed, 7 failed**. The seven failures are listed below.
- Reduced, freshly installed dependency environment: active suite **54 passed, 1 skipped** (the original pipeline's optional local demonstration-workbook test). No large legacy NLP dependencies are installed there.
- Original Capstone Project pipeline suite: **17 tests run, 1 skipped, OK**. The ported pipeline tests also run in the active suite.
- A separate actual training run loaded all four approved dictionaries and reviewed workbooks, consolidated **1,019** queries, trained four category models, and generated a grouped held-out evaluation. It did not replace the current demo model.
- All **84** full API responses matched the untouched source predictor exactly: 80 manual checklist queries plus four uncertainty/negation checks. For the 80: **79 correct category selections, 1 abstention, 0 wrong categories**. Detailed local results: `app/instance/demo-checks.json`.
- Live Flask: `/healthz`, `/api/extract/health`, `/api/extract`, and `/demo` returned 200 for configured serving.
- Gunicorn with only Docker-copied source modules, reduced dependencies, and an external runtime: required endpoints and representative queries for all four categories returned 200.
- Synthetic tests check category-swapped dictionary rejection, safe literal Excel queries, human reviewer names, category spelling, legacy manifest provenance recovery without copying audit rows, blank generation, approval freshness, strict reviewed loading, category/dictionary mismatches, malformed requests, per-app loading, missing artifacts, preparation without raw data, overwrite refusal, and non-root mount permissions.
- Targeted Ruff checks passed. Reduced dependency environment passed `pip check`.
- Browser checks: four categories, normalized values, bearing part number, hose dimension review candidate, glove exclusion conflict, uncertain category, both JSON tabs, and copy behavior.
- No Docker engine is available here, so an actual image build/run could not be performed. The source layout and Gunicorn closure were exercised as described above; a platform registry pull/build remains unverified.

The temporary clean environment used about 268 MiB including pytest/Ruff, compared with about 1.2 GiB for the existing all-purpose environment on this Mac. This is a local measurement, not an estimate of Linux image size. Runtime installs exclude test tools and historical NLP packages.

## Current model limitations

The integration preserves the current trained model's decisions rather than adding contradictory fallback rules. The 80-query set's abstention is `gloves for handling hot glass up to 500 F` (top score 0.5254, below the 0.55 category threshold). Span recall is incomplete: some dimensions and unseen normalizations require review; some values are omitted. `non nitrile gloves` flags a request-wording conflict for review. `gloves without latex or nitrile` can miss both material exclusions. Hose `15018540` and motor `SS184TC2M6` part numbers can be omitted. SKF `6205-2RS` is accepted literally. Two partial-token training queries are reported as skipped for span fitting while retained for routing/normalization.

Classifier scores are uncalibrated. Additional reviewed coverage is needed to improve recall and negation; no annotations or approved dictionary values were invented for this demo.

## Pre-existing legacy failures, unchanged

Run explicitly with the existing Capstone Code environment: `python -m pytest legacy_tests -q`. Result after integration: **61 passed, the same 7 failed**. These tests are for the retired serving engine, remain visible, and are not marked xfail:

1. Mixed gloves/bearings attribute count expects three glove attributes but receives four.
2. `6 mil` fails the old single-family trigger expectation.
3. `25 mm bore 52 mm od` reports old routing method `most_attributes` rather than `determined`.
4. `insulated gloves` does not return the old expected insulated assertion.
5. `non insulated gloves` has the same missing assertion.
6. `A1 cut gloves` is accepted instead of the old expected review status.
7. `nitrile gloves 5 mil` lacks the old expected Thickness span.

## Exact source files to review before committing

The list below covers every changed or new source/document file introduced by this integration. Sizes are current file bytes, not diff sizes. Git will show the legacy tests as deletions plus new paths until the reviewer stages and Git detects renames. The original NER directory and example JSON are intentionally excluded from this review list.

| File | Bytes |
| --- | ---: |
| `README.md` | 588 |
| `app/.dockerignore` | 477 |
| `app/Dockerfile` | 4,226 |
| `app/annotation_workbook_generator/README.md` | 11,210 |
| `app/annotation_workbook_generator/__init__.py` | 85 |
| `app/annotation_workbook_generator/__main__.py` | 2,672 |
| `app/annotation_workbook_generator/attribute_map.py` | 7,829 |
| `app/annotation_workbook_generator/generate_portable_workbook.py` | 12,954 |
| `app/annotation_workbook_generator/portable_template.xlsx` | 28,826 |
| `app/annotation_workbook_generator/read_inputs.py` | 28,184 |
| `app/app/__init__.py` | 2,854 |
| `app/app/category_backend.py` | 6,217 |
| `app/app/extract_api.py` | 1,745 |
| `app/app/static/demo.html` | 20,295 |
| `app/conftest.py` | 1,819 |
| `app/legacy_tests/README.md` | 576 |
| `app/legacy_tests/test_families.py` | 11,726 |
| `app/legacy_tests/test_score_log.py` | 1,357 |
| `app/pytest.ini` | 42 |
| `app/query_pipeline/README.md` | 8,629 |
| `app/query_pipeline/__init__.py` | 64 |
| `app/query_pipeline/__main__.py` | 15,795 |
| `app/query_pipeline/models.py` | 15,490 |
| `app/query_pipeline/test_pipeline.py` | 14,919 |
| `app/query_pipeline/workbooks.py` | 12,819 |
| `app/requirements-legacy.txt` | 400 |
| `app/requirements.txt` | 226 |
| `app/scripts/check_demo.py` | 4,413 |
| `app/scripts/prepare_demo.py` | 5,570 |
| `app/start_demo.py` | 993 |
| `app/tests/test_category_api.py` | 8,261 |
| `app/tests/test_demo_packaging.py` | 4,095 |
| `app/tests/test_families.py` | moved to `app/legacy_tests/test_families.py` |
| `app/tests/test_score_log.py` | moved to `app/legacy_tests/test_score_log.py` |
| `app/tests/test_workbook_workflow.py` | 3,822 |
| `app/venv.requirement.txt` | 99 |
| `docs/category-workflow.md` | 5,858 |
| `docs/demo.md` | 6,190 |
| `docs/index.md` | 5,515 |
| `docs/integration-review.md` | this review and inventory |
