> Historical category-first documentation from the starting snapshot. For the current hybrid_2 implementation, see [the hybrid handoff](hybrid/README.md).

# Flask management workflow handoff

Implemented in the working repository on `story/67-merging-code`. All integration and management changes remain uncommitted and unstaged. `.devops/`, the original Capstone Project, the untracked NER directory and `example_payloads.json` were not edited. The pre-existing integration inventory remains in [integration-review.md](integration-review.md).

## What changed

- Shared navigation connects `/demo`, `/workbooks`, `/attributes` and `/training`. The original demo’s embedded CSS, query JavaScript, highlighting, table, uncertainty presentation and JSON controls are unchanged. Only navigation markup and its separate stylesheet were added.
- Workbook creation supports category creation/selection, uploaded or saved catalogue/query inputs, optional add-to-cart CSV, input column options, draft/approved-name versions, generation summaries and downloads. Both workbook kinds have blank human-review/signoff and span-label cells.
- Attribute review shows catalogue field coverage, samples and suggested overlaps. Every field requires an explicit Keep distinct, Map, Split or Ignore decision. Splits use exact trimmed case-insensitive values with optional fallback. A named human reviewer and full-review confirmation are required. Approval validates the current category/catalogue checksum and exact field set, then atomically publishes versioned map/dictionary files and a rebuilt blank review workbook for the selected query batch.
- Training exposes the current approved dictionaries, registers human-reviewed XLSX files, validates selected categories/workbooks and reports distinct eligible-query counts. The existing loader checks signoff, completeness, original token offsets, continuation/coverage rules, overlaps, roles, request types and approved attributes. Shared preflight additionally checks duplicate conflicts, dictionary value aliases, router coverage and span-model readiness. No generator or trainer was duplicated.
- Background processes train from immutable input snapshots. Persistent jobs show queued/running/completed/failed states, selected categories, reviewed counts, token-span skips and available grouped held-out evaluation. The worker validates its candidate runtime and exercises prediction before completion. An inherited process lease covers startup, preventing status polling from canceling a live child. Interrupted jobs become failed and can be retried as new jobs.
- Training never changes the serving selection. Explicit **Use this model** requires confirmation of its exact category coverage and fresh candidate validation. SQLite commits the shared selection atomically. Existing and new Flask/Gunicorn workers load it before replacing their own validated cache. Failed training or activation leaves the previous selection usable. Category-first prediction remains authoritative.
- Workflow records live in SQLite; uploaded inputs, approved versions, generated/reviewed workbooks, training snapshots/audits, model weights and selection live under private configured storage. Downloads resolve registered IDs and verify file hashes. Paths must resolve within that root. Failed transactions clean up unpublished files. Reads remain available during foreground writes; management writes are serialized.

## Start and use

```sh
cd "/Users/luketedford/Documents/Capstone Code/attributeextractor/app"
"/Users/luketedford/Documents/Capstone Code/.venv/bin/python" start_demo.py
```

Open `http://127.0.0.1:8080/workbooks`. Default initial model is the existing four-category bundle in `instance/category-demo/`. Default writable management storage is ignored `instance/workflow/`; select another directory using `--storage-dir /private/data/workflow` or `CAPSTONE_STORAGE_DIR`. Every Gunicorn worker must use the same persistent local directory.

A saved activation takes precedence over `CAPSTONE_RUNTIME_DIR` or `--runtime-dir`. To start from a different configured initial bundle, select a new `CAPSTONE_STORAGE_DIR`/`--storage-dir`; keep the previous storage directory to retain its jobs and selection.

Follow **Create workbook → Review attributes → complete the downloaded workbook in Excel → Train extractor → validate → confirm full category coverage → train → inspect evaluation → Use this model**. To retain the existing four categories in a replacement, supply their original human-reviewed workbooks along with the new categories. Only approved dictionaries are imported from the serving runtime; client review data is not copied or synthesized.

See [category-workflow.md](category-workflow.md) for the complete UI/CLI workflow and [demo.md](demo.md) for Docker mounts. Docker needs a writable persistent workflow volume at `/var/lib/attributeextractor` accessible to UID 65532, alongside the existing read-only initial model mount. No serving dependency was added.

## Verification

- Baseline active suite: **54 passed, 1 skipped**. Final active Flask/pipeline suite: **74 passed, 1 skipped**. The skipped test is the existing optional local demonstration workbook.
- Standalone pipeline suite: **17 run, 1 skipped, OK**. Targeted Ruff checks passed. No legacy extraction engine or tests were changed by this workflow work.
- New tests cover blank draft/rebuilt cells, all four query formats and both catalogue formats, add-to-cart evidence, saved-input reuse, map/split/fallback/ignore decisions, named explicit review, stale catalogue approvals, invalid human signoffs, incomplete rows, changed offsets, unapproved attributes, unresolved actions, duplicate conflicts, insufficient model features, sparse oversized XLSX inputs, safe download lookup, cross-category reuse rejection, mutation origin/header checks, orphan cleanup, concurrent reads, failed launch/training, interrupted jobs and failed activation.
- The complete synthetic lifecycle passed: category creation, draft generation, explicit synthetic map approval, blank workbook rebuild and downloads, completed synthetic review registration, eligible-count validation, background training, candidate validation, explicit activation and resulting category/Color predictions. These synthetic approvals were never applied to real client data.
- Browser checks used the updated working Flask app: all four navigation links, input upload/reuse, draft creation/download, unselected suggestions, named map approval/rebuild, dictionary/map/workbook downloads, invalid XLSX error, no-selection validation error, eligible counts, queued/completed job states, held-out evaluation, explicit activation, demo highlighting/table, both JSON tabs and Copy JSON.
- Live Flask and two-worker Gunicorn returned 200 for `/healthz`, `/api/extract/health`, `/api/extract`, `/demo` and all three new pages. Both warm Gunicorn worker PIDs were observed serving the persisted synthetic activation. New app instances and restarted workers use the same selection. The default four-category runtime and selection were not replaced by these tests; test management state lived separately under `/private/tmp/capstone-management/browser-storage/`.
- Protected NER, example payload and `.devops/` hashes match the pre-edit snapshot. The branch is unchanged and the Git index is empty.

## Practical limits

The pages are for trusted local operators and do not add login/accounts. The launcher binds to localhost. A shared-network installation needs operator access control in front of management routes. Storage uses a single-machine shared local filesystem and POSIX process locks; independent worker volumes, SQLite over NFS/object storage and multi-host scheduling are unsupported. Training is one job at a time, can be CPU/memory intensive, and has no cancellation/automatic retry UI. A killed container marks an interrupted job failed on the next status read after its launch grace. Keep/back up the full storage directory.

Uploads are capped at 32 MiB per file and 64 MiB per request. XLSX is capped at 256 MiB expanded data, 100000 rows and 1000 columns per sheet. Catalogue uploads allow 10 million total scanned cells, while query/reviewed uploads retain a 5 million total cell budget. Unused cells within each sheet’s dimensions count toward the budget. The larger catalogue budget accommodates the Industrial V-Belts catalogue (94,586 product rows and 83 columns). Trim unused rows/columns or split larger datasets. Historical generated/reviewed files are retained; there is no deletion/retention UI.

Tiny synthetic data demonstrates correctness of the workflow, not model quality. Held-out evaluation can be unavailable for small data; classifier scores remain uncalibrated. Existing four-category recall/negation limitations documented in the integration review remain. No Docker engine is installed here, so actual image build/run remains unverified; the Docker source closure and local two-worker Gunicorn were exercised.

## Exact management files to review before committing

These are the files changed or introduced for this request, relative to the repository root. Review the earlier integration files listed in [integration-review.md](integration-review.md) as well before deciding what to stage. Do not stage raw data, weights, the NER directory or the old example payload as part of this work.

- `README.md`
- `app/Dockerfile`
- `app/app/__init__.py`
- `app/app/category_backend.py`
- `app/app/static/demo.html`
- `app/app/static/navigation.css`
- `app/app/static/workflow.css`
- `app/app/static/workflow.js`
- `app/app/templates/workflow.html`
- `app/app/training_worker.py`
- `app/app/workflow.py`
- `app/app/workflow_store.py`
- `app/query_pipeline/__main__.py`
- `app/query_pipeline/models.py`
- `app/start_demo.py`
- `app/tests/test_management_workflow.py`
- `docs/category-workflow.md`
- `docs/demo.md`
- `docs/index.md`
- `docs/management-review.md`
