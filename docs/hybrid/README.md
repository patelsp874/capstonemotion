# Run and hand off attributeextractor

Double-click **Start Hybrid Demo.command** in the project root and open [the local demo](http://127.0.0.1:8082/demo). Stop the server with Control-C in its terminal. The launcher uses a project `.venv` when present, otherwise the already-installed Capstone Code environment on this Mac. It does not install packages or change that environment.

The default is `app/instance/hybrid-demo`: the historical glove DistilBERT plus the original catalogs, rules and normalization. Bearings uses catalog fallback. The UI preserves query highlighting, the results table, “Why,” full JSON and copy behavior. Review suggestions and alternatives are visible; scores are evidence scores rather than probabilities.

## Setup on another machine

Use Python 3.12 to 3.14. A source checkout deliberately excludes the large glove checkpoint. Obtain the trusted `model.safetensors` from your team, matching [model-artifact.json](model-artifact.json). Copy it to `app/app/extractor/derived/ner/model.safetensors`; the matching small tokenizer/configuration files are tracked. Do this before preparing or starting the default runtime. On this Mac the existing checkpoint is retained in that location.

The hybrid requirements retain CPU-only PyTorch on Linux and the native wheel on macOS. The existing CI installs `requirements-dev.txt`, which now includes the hybrid stack so the new inference and training tests have their dependencies.

On a Mac, double-click **Start Hybrid Demo.command**. On Windows, double-click **Start Hybrid Demo.bat**. The launcher runs `app/launch.py`, which sets up what is missing and starts the app.

### Model weights

The weights are too large for git, so they stay on each computer and are passed between teammates as zip archives. The launcher stops with the install command if the glove weights are missing, and warns if the bearing weights are missing.

To install an archive you were given, run this from `app/`, once for each family:

```sh
python -m app.extractor.install_weights ARCHIVE --family gloves
python -m app.extractor.install_weights ARCHIVE --family bearings
```

On Windows, use `..\.venv\Scripts\python.exe` in place of `python`, and on a Mac `../.venv/bin/python`, after the first start has created `.venv`.

To share your weights, zip the `ner` folder in `app/app/extractor/derived/<family>/`. After installing new weights, the next start rebuilds the runtime.

The `cross-platform` GitHub job runs the tests and launchers on Windows and Mac. It has no weights, so it skips `legacy_tests`.

### Cloud model instead of weights

A computer without weights can use a model service that runs somewhere else. Copy `app/.env.example` to `app/.env`, set `CAPSTONE_MODEL_URL` to the service address, and start the app as usual. The launcher reads `app/.env` and skips the weights check.

- A category uses the weights on this computer when they are installed, and the cloud model only when they are not.
- `CAPSTONE_MODEL_TOKEN` is sent as `Authorization: Bearer` when the service asks for a token. `HF_TOKEN` is sent only to a Hugging Face Space address (`*.hf.space`).
- The first query after the service has been asleep waits up to two minutes for it to wake. If it does not answer, the app uses the catalog only, marks the query for review, and shows "cloud model not reachable" on the Try a query page. It tries the service again a minute later.
- Training a model in the app still needs the weights on that computer.

The team's service runs on the private Hugging Face Space `debugbeagle/attributeextractor-model`, so use `CAPSTONE_MODEL_URL=https://debugbeagle-attributeextractor-model.hf.space` and put your own Hugging Face token in `HF_TOKEN`. Your account needs read access to that Space. The service code is in `deploy/model-space/`. See [the dev environment report](dev-environment-research.md#7-cloud-model-service) for where it can run.

To install an archive you were given instead, run this from `app/`, once for each family:

```sh
python -m app.extractor.install_weights ARCHIVE --family gloves
python -m app.extractor.install_weights ARCHIVE --family bearings
```

To do the same steps by hand, run these from this project root:

```sh
python -m venv .venv
# Mac: source .venv/bin/activate
# Windows: .venv\Scripts\activate
python -m pip install -r app/requirements-hybrid.txt
cd app
python scripts/prepare_hybrid.py --output instance/hybrid-demo
python start_demo.py --runtime-dir instance/hybrid-demo --storage-dir instance/hybrid-workflow --port 8082
```

After you pull code that changes the extractor, the launcher rebuilds `app/instance/hybrid-demo` by itself. Your reviews are in `app/instance/hybrid-workflow`, so keep that folder.

Preparation refuses an existing output directory. Preserve previous runtimes and choose a new directory when rebuilding. It copies local catalog artifacts and the actual glove weights; it does not download a model or create annotations. Missing declared weights fail validation. A category explicitly configured without NER uses catalog fallback.

The glove checkpoint is ignored in the legacy model directory and omitted from the outgoing commit history. Its file size and SHA-256 are recorded in [model-artifact.json](model-artifact.json); verify them before copying a team artifact. Per-category model folders, generated weights and raw review inputs also remain ignored. A full local backup must include both the external checkpoint and `app/instance/` to preserve runtimes, trained candidates, workbooks and the workflow database. None of those generated artifacts are included by a source-only push.

## Publishing this integration

The integration commit is based on fetched `origin/main` and includes the hybrid runtime, training and AI annotation review features. Recent team bearing configuration, vocabulary, data/export support and demo samples are retained. The current branch remains `story/67-merging-code` and can update its remote branch with a normal fast-forward. The earlier unpublished oversized model commit is preserved only on local backup branch `backup/pre-hybrid-merge-20261103`; do not publish that backup with `--all` or `--mirror`.

When ready, from the repository root:

```sh
git push -u origin story/67-merging-code
```

No push or deployment was performed during integration. Push source code separately from the checkpoint and workflow storage. Historical evidence reports describe their original snapshot and are not results for this integration.

## Saved reviewed candidate

The source `hybrid_2` working copy contains a separately trained candidate at `app/instance/hybrid-reviewed-gloves-v2`. It is not copied into this checkout by source integration. That historical candidate used 210 human-confirmed glove queries, reserves 52 groups, retains the bearing catalog and updates scoped reviewed normalization. The workbook had 274 eligible rows, consolidated to 262 distinct queries. The corresponding `hybrid-reviewed-gloves-v2-training-audit.json` records source checksums, exact fit/reserved examples, labels, copied model-head tags and training parameters. Raw queries in that audit remain ignored.

If you separately transfer this candidate, it is **not automatically selected** and has no independently established accuracy improvement. Its initial checkpoint and inherited search-log support lack exact historical query provenance. The default demo therefore retains the original fine-tuned model with the integration fixes.

After separately transferring that candidate folder, inspect it on another port from `app/`:

```sh
python start_demo.py --runtime-dir instance/hybrid-reviewed-gloves-v2 --storage-dir instance/candidate-review-v2 --port 8083
```

A separate storage directory prevents an earlier saved UI activation from taking precedence over this selection. CLI candidates can be inspected with an explicit runtime directory; models trained through the management pages appear there with a separate **Use this model** action.

## Useful checks

From `app/` with the hybrid environment:

```sh
python scripts/check_hybrid.py
python scripts/check_hybrid.py --query "gloves without latex or nitrile"
python -m pytest -q
```

The checker runs 34 frozen engineering cases, not an accuracy benchmark. See [evidence](evidence.md) for observations and limits. The active test configuration is in `app/pytest.ini`; invoking pytest from the repository root without explicit test paths also collects historical raw-engine tests. Seven of those fail identically in the original snapshot and remain visible, rather than being hidden or marked expected-failure. The primary runtime's real-model checks cover the relevant glove cases separately.

## Interfaces and packaging

`POST /api/extract` and `GET /api/extract?query=...` keep the current `category`, `extractions` and `review_candidates` fields. The hybrid also returns original `family`, `assertions`, taxonomy, unit conversions and source evidence. Review values remain suggestions; unresolved categories cannot produce accepted canonical extractions. Category/family overrides remain unsupported in this API. Health reports each category's model mode. When routing is unresolved, the original `assertions`/`roles` fields keep their empty-output contract; `unresolved_assertions`/`unresolved_roles` preserve the evidence consumed by canonical `review_candidates`. Declared legacy bundles remain selectable; missing bundles direct setup to the hybrid preparation workflow.

The default serving directory changed from `category-demo` to `hybrid-demo`; management storage changed from `workflow` to `hybrid-workflow`. The previous local `category-demo` and `workflow` folders are preserved, and the new review queue starts in its separate storage directory. Explicit old category-first bundles remain loadable for recovery. The historical raw extractor CLI still uses its historical config rather than the selected runtime; use `scripts/check_hybrid.py --query` for current offline serving. The old NER training CLI is disabled because its workbook loader cannot verify human signoff; use the reviewed trainer instead.

Docker now installs `requirements-hybrid.txt`, includes extractor source and expects a mounted hybrid runtime. Raw catalogs, generated models and workflow storage are not baked into the image. No Docker engine was available for an actual image build; local Flask, source checks and the tests are verified. Deployment, network access controls and external artifact distribution remain operator tasks. No push, remote update or deployment was performed.
