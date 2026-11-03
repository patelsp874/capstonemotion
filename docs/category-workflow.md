> Historical category-first documentation from the starting snapshot. For the current hybrid_2 implementation, see [the hybrid handoff](hybrid/README.md).

# Add or update a product category

Run the commands below from `app/`, with its runtime dependencies installed. Keep all catalogues, queries, reviewed workbooks and generated outputs outside tracked source (for example `instance/training/`, or a separate trusted data directory). Flask now exposes the complete workflow through `/workbooks`, `/attributes`, and `/training`; the same tools remain available below on the command line. The original standalone HTTP server is not copied.

## Use the management pages

Start with the command in [the demo guide](demo.md), then follow the navigation:

1. **Create workbook** (`/workbooks`): create/select a category, upload or reuse an XLSX/CSV catalogue and JSON/JSONL/CSV/XLSX queries. Optional add-to-cart CSV is supported for query-summary CSV/XLSX without SKU fields. Advanced settings select query/SKU columns, SKU width and a query limit. Generate a **draft** first. Query signoff and span-label fields remain blank, including in approved-name workbooks. Download the workbook and inspect its generation summary.
2. **Review attributes** (`/attributes`): load that category’s source-field profile. Inspect populated-row counts, samples, and overlaps. Choose Keep distinct, Map to attribute, Split by value, or Ignore for every field. Supply canonical names; split rules match trimmed case-insensitive exact values and may have a fallback. Suggestions are never approvals. Choose the query batch to rebuild, enter the human reviewer’s name, and confirm every field decision was reviewed. Approval atomically publishes a new map/dictionary and a rebuilt blank workbook. Download all three. A different catalogue checksum invalidates prior approval. Approval does not sign any query annotation.
3. Complete the downloaded workbook’s Queries and Spans sheets according to its Start Here and Reviewer Guide. Retain every token row and source offset. Explicitly exclude queries that should not train; selected training rows require category_check, annotation_complete and use_for_training YES plus a named human annotator.
4. **Train extractor** (`/training`): inspect each approved dictionary, upload completed workbooks, then select categories and saved reviewed files. The existing four dictionaries are registered from the validated serving runtime; original reviewed client data is not copied. Supply those reviewed workbooks if a replacement model should retain the original four categories. Reusing dictionaries does not generate training examples. Validation reports distinct eligible queries and strict errors before fitting. Confirm the complete intended category coverage; omitted current categories are shown explicitly.
5. Start training. A separate process snapshots inputs, persists job status, trains/evaluates using the existing pipeline, and validates a complete serving candidate. The current model remains usable. Evaluation may be unavailable for very small datasets; partial-token skips are reported. Classifier scores are uncalibrated.
6. Inspect the completed candidate’s coverage and available evaluation. Confirm its exact categories and select **Use this model**. Successful activation is transactional and persists across restarts. Existing and new Flask/Gunicorn workers notice the shared selection; failed training/validation/activation leaves the previous selection usable. Training never activates automatically.

Management writes require same-application requests. Pages are intended for trusted local operators; the current launcher binds to localhost. There is no new account/login system. If serving on a shared network, place operator access control in front of management pages and `/api/workflow`. The extraction API remains authoritative category-first.

Storage defaults to ignored `app/instance/workflow/`, configurable with `CAPSTONE_STORAGE_DIR` or the launcher’s `--storage-dir`. Use one shared, writable local directory for every worker. SQLite serializes record changes; uploads and outputs get unique immutable IDs. Download URLs identify registered files, never arbitrary paths. Each upload is limited to 32 MiB (64 MiB per request); XLSX expansion is bounded at 256 MiB, with 100000 rows and 1000 columns per sheet. Catalogue uploads allow 10 million total scanned cells; query and reviewed-workbook uploads allow 5 million. These totals include unused cells within each sheet’s dimensions; trim unused rows/columns or split oversized inputs. No model weights can be uploaded through the pages. Back up the complete storage directory, including its database, while no management writes/training are running. Job processes survive web worker recycling; an interrupted container job is marked failed when status is next read after its 15-second launch grace. Retry creates a new job and preserves the previous model.

A saved activation takes precedence over `CAPSTONE_RUNTIME_DIR` or `--runtime-dir`. To start from a different configured initial bundle, select a new `CAPSTONE_STORAGE_DIR`/`--storage-dir`; keep the previous storage directory to retain its jobs and selection.

The command-line workflow below remains useful for trusted offline work. CLI-generated models are not selected by the pages unless trained through their registered workflow; the initial configured runtime remains supported.

## 1. Profile and review a catalogue's attribute map

```sh
python -m annotation_workbook_generator profile \
  --catalog /data/catalog.xlsx --category "New Category" \
  --output /data/field-decisions.json
```

This creates suggestions, not approval. Review **every** field in the JSON. `keep` retains a distinct name; `map` combines source fields under one approved name; `split` uses exact values and optional fallback; `ignore` omits a field. Each entry includes evidence and possible overlaps. Preserve the category and catalogue SHA-256. A changed catalogue requires a new review.

After a human has reviewed the decisions, explicitly approve them into a new directory:

```sh
python -m annotation_workbook_generator approve \
  --catalog /data/catalog.xlsx --decisions /data/field-decisions.json \
  --reviewed-by "Reviewer Name" --confirm-reviewed \
  --output-dir /data/approved-v1
```

This validates the full field set and catalogue checksum, and writes `approved_attribute_map.json` plus `approved_attributes.json`. It refuses an existing output directory. Approvals are category-specific. Suggested fields must not be treated as automatically approved.

## 2. Generate a blank human-review workbook

```sh
python -m annotation_workbook_generator.generate_portable_workbook \
  --catalog /data/catalog.xlsx --queries /data/queries.csv \
  --category "New Category" \
  --dictionary /data/approved-v1/approved_attributes.json \
  --attribute-map /data/approved-v1/approved_attribute_map.json \
  --output /data/new-review.xlsx
```

Optional `--atc-pairs` supplies add-to-cart SKU evidence for query-summary exports. JSON/JSONL and Excel query sheets are also supported. See the ported [input guide](../app/annotation_workbook_generator/README.md). It describes the old standalone invocation; in this repository invoke the package with `python -m` as above. Output must be new. Review cells start blank; catalogue evidence never supplies prediction labels.

## 3. Human review and strict loading

Complete Queries and Spans using the workbook's Start Here and Reviewer Guide sheets. A training query needs `category_check=YES`, `annotation_complete=YES`, `use_for_training=YES` and a named human annotator. Resolve every token action. ATTRIBUTE labels must be in that category's approved dictionary. The importer validates offsets, CONTINUE/COVERED links, overlaps, roles, request types, dictionary names, and reviewer identity. AI-only and incomplete rows cannot be silently used as reviewed training data.

Partial-token reviewed spans are retained for routing/normalization, but queries that the token model cannot represent are counted in the manifest's `span_model_skipped_queries`. Two such queries exist in the current model. These are reported rather than forcing incorrect token boundaries.

## 4. Train or evaluate

Create a JSON config outside tracked source. Paths are relative to the config:

```json
{
  "categories": [
    {"name": "Gloves", "dictionary": "gloves/approved_attributes.json", "workbooks": ["gloves/reviewed.xlsx"]},
    {"name": "New Category", "dictionary": "new/approved_attributes.json", "workbooks": ["new/reviewed.xlsx"]}
  ]
}
```

Include **all** categories that the new model should serve. Category routing requires at least two categories and at least two distinct reviewed queries per category; those are technical minimums, not accuracy targets.

```sh
python -m query_pipeline train --config /data/training.json --output /data/models/new-run
python -m query_pipeline predict --model-dir /data/models/new-run --query "sample product query"
python -m query_pipeline evaluate --model-dir /data/models/new-run \
  --config /data/independent-review.json --output /data/evaluation.json
```

Training refuses an existing model output directory, consolidates repeated reviewed queries, rejects conflicting labels, groups query holdouts, and trains final weights on all accepted examples. Evaluation rejects query overlap with `training_examples.jsonl`. Audit/training files remain external and are unnecessary for serving. See the full [pipeline guide](../app/query_pipeline/README.md).

## 5. Activate a reviewed runtime

For a Capstone Project state tree, `scripts/prepare_demo.py` prepares the active model and approved dictionaries automatically. Otherwise create a new external runtime directory with `model/` containing the four serving model files and `dictionaries/` containing the dictionaries used for that model. Add `runtime.json`:

```json
{
  "format_version": 1,
  "model_dir": "model",
  "categories": [
    {"name": "Gloves", "dictionary": "dictionaries/gloves.json", "dictionary_sha256": "ACTUAL_FILE_SHA256"},
    {"name": "New Category", "dictionary": "dictionaries/new.json", "dictionary_sha256": "ACTUAL_FILE_SHA256"}
  ]
}
```

This manual bundle preparation is for initial/offline runtimes. The management pages build and activate validated bundles automatically. Use every trained category exactly once. Hashes must match the actual dictionary and that category’s entry in the model training manifest. New training manifests name the category for each source; preparation recovers that metadata for the current older model from its external audit. Model labels and normalization aliases must use approved names. Relative paths must stay inside the runtime directory. Make files readable by the serving user, mount read-only, and restart with `CAPSTONE_RUNTIME_DIR` or the local launcher's `--runtime-dir` pointing to the new bundle. The Flask route and UI do not need new category-specific code.
