> Historical category-first documentation from the starting snapshot. For the current hybrid_2 implementation, see [the hybrid handoff](hybrid/README.md).

# Category-first query demo

The Flask app serves the existing query testing page at `/demo`. Its JavaScript now reads the Capstone Project predictor's `category`, `category_scores`, `extractions`, and `review_candidates` directly. The visual HTML and CSS are unchanged. Category selection runs before one category-specific span model. No legacy extraction results are blended into the response.

The current trusted model covers Gloves, Ball Bearings, Industrial Hoses, and AC Motors, trained from 1,019 consolidated human-reviewed queries. The approved dictionaries are checked against the training manifest and model labels before serving.

## Start the older category demo

The current app starts with **Start Hybrid Demo.command** on a Mac or **Start Hybrid Demo.bat** on Windows. To run this older category demo instead, activate your environment and run this from the repository's `app/` directory:

```sh
python start_demo.py
```

Open `http://127.0.0.1:8080/demo`. Stop with Control-C. Use `--port 8081` if necessary. The launcher verifies the runtime before opening its listener and binds only to localhost.

The local runtime has already been prepared at `app/instance/category-demo/`, which Git ignores. The original source data is untouched. To prepare it on a different machine with the trusted project folder available, run once:

```sh
python scripts/prepare_demo.py --source "/path/to/Capstone Project"
```

Preparation copies only four serving model files and four approved dictionaries. It adds category provenance to older serving manifests using the original external training audit, without copying training rows; current weights stay unchanged. It refuses to overwrite an existing runtime. For a new model, prepare a new `--output` directory and start with `python start_demo.py --runtime-dir /path/to/new-runtime`. The management pages can train and explicitly activate new models without a restart. Every worker checks the persisted selection and validates a candidate before replacing its cached bundle. The configured runtime remains the initial model until a successful activation.

A saved activation takes precedence over `CAPSTONE_RUNTIME_DIR` or `--runtime-dir`. To start from a different configured initial bundle, select a new `CAPSTONE_STORAGE_DIR`/`--storage-dir`; keep the previous storage directory to retain its jobs and selection.

## Fresh installation

Python 3.12 matches the current model and Docker image. Use an isolated environment:

```sh
cd /path/to/attributeextractor/app
python -m venv .venv
# Mac: source .venv/bin/activate
# Windows: .venv\Scripts\activate
python -m pip install -r requirements-dev.txt
python scripts/prepare_demo.py --source "/path/to/Capstone Project"
python start_demo.py
```

Production/runtime installation uses `requirements.txt`. Development adds only pytest and Ruff. The existing Flask, Gunicorn, SQLAlchemy, and PyMySQL versions are retained. openpyxl, scikit-learn, joblib, NumPy, and SciPy support the imported pipeline and current serialized model. There is no Torch, Transformers, spaCy, pandas, English language model, or RapidFuzz in the serving dependency set. `requirements-legacy.txt` is optional historical offline tooling only.

## API contract

- `GET /healthz`: cheap plain-text `ok`, independent of models and database.
- `GET /api/extract/health`: loaded model, backend name, categories, reviewed-query count. Missing or inconsistent runtime returns 503 with preparation instructions.
- `POST /api/extract` with `{"query":"SKF 6205-2RS deep groove ball bearing"}`: canonical category-first predictor response. `GET /api/extract?query=...` and `q` aliases also work.
- `GET /demo`: the preserved testing page, with shared application navigation.
- `GET /workbooks`, `/attributes`, `/training`: category management pages. See [the category workflow](category-workflow.md).

The old `family`/`assertions` API contract is deliberately replaced. `family` or `category` overrides return 400 because the trained router must select the category. Empty/non-string queries return 400; queries over 512 characters return 413. A missing runtime returns 503, without falling back to the older extractor.

The UI shows accepted normalized values and request types, including exclusions. Unresolved spans display “Awaiting review”, their model score, and a reason under “Why”. An uncertain category displays the competing category scores and runs no span model. Scores are uncalibrated classifier scores.

## Docker, without embedding client artifacts

Build context is `app/`; the existing platform base image locations and `.devops/` remain unchanged. The Dockerfile copies the Flask package, query pipeline, and portable workbook tools. `.dockerignore` excludes `instance/`, historical catalogues, the entire older extractor, legacy tests, virtual environments and caches. The generic 28,826-byte workbook template contains only synthetic examples.

```sh
cd /path/to/attributeextractor
# Build locally only; this does not push or deploy.
docker build -t attributeextractor-demo ./app
docker run --rm -p 127.0.0.1:8080:8080 \
  --mount "type=bind,source=$(pwd)/app/instance/category-demo,target=/app/instance/category-demo,readonly" \
  --mount type=volume,source=attributeextractor-workflow,target=/var/lib/attributeextractor \
  attributeextractor-demo
```

The writable workflow volume is required for management operations; it stores catalogue/query uploads, approvals, workbooks, SQLite job records, trained artifacts and the active selection. Container UID 65532 needs write access. All workers must share this same local filesystem directory; do not use independent per-worker volumes or an object/NFS mount for SQLite. For a read-only root filesystem, also provide writable `/tmp` for Gunicorn. No data is baked into the image. Locally, storage defaults to ignored `app/instance/workflow/`; set `CAPSTONE_STORAGE_DIR` or `start_demo.py --storage-dir /private/data/workflow` to override. Use a persistent directory when model activation must survive container replacement.

The model mount is required: a source-only image intentionally has no client model. `CAPSTONE_RUNTIME_DIR` can point to a different mounted bundle. Preparation sets directories to 0755 and files to 0644 so container UID 65532 can read a read-only mount. Only load trusted team-created `joblib` weights; loading them executes Python serialization.

No Docker engine is installed on the integration machine, so an actual image build was unavailable. The final image's source layout was checked separately with the reduced dependencies and Gunicorn.

## Verification

```sh
python -m pytest -q
python -m unittest query_pipeline.test_pipeline -v
python -m ruff check --no-cache app/category_backend.py app/extract_api.py tests scripts start_demo.py annotation_workbook_generator query_pipeline
python scripts/check_demo.py \
  --manual-queries "/path/to/Capstone Project/test_queries/manual_test_queries_80.md" \
  --source-project "/path/to/Capstone Project"
```

The last command requires the Flask server to be running and compares every full API prediction to the original source predictor. Detailed query outputs stay in ignored `instance/demo-checks.json`.

Historical family/rules tests live in `legacy_tests/`, run explicitly with their optional dependencies. They had seven failures before integration and retain those same seven failures; no xfail masks them. The obsolete HTTP family tests were replaced with canonical API tests. See [the integration review](integration-review.md) for counts, limitations and the exact review list.
