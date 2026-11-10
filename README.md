# Hybrid attribute extractor

The primary demo uses the original glove DistilBERT model with category-specific catalog rules, normalization, units, fuzzy matching and fallbacks. Ball Bearings uses its existing catalog and designation rules; no bearing NER model is bundled in the starting project.

On a Mac, double-click **Start Hybrid Demo.command**. On Windows, double-click **Start Hybrid Demo.bat**. On Linux, run `python3 app/launch.py`. The model weights are too large for git, so get the weights archive from a teammate and install it as described in [docs/hybrid/README.md](docs/hybrid/README.md#model-weights). To skip the weights and use a model service that runs elsewhere, set `CAPSTONE_MODEL_URL` in `app/.env` as described in [Cloud model instead of weights](docs/hybrid/README.md#cloud-model-instead-of-weights).

The launcher creates `.venv`, installs dependencies, checks the weights, builds the runtime, finds a free port from 8082 and opens http://127.0.0.1:8082/demo. The first start takes several minutes. Later starts take under a minute. If it says "Already running", it just opens the page.

| Computer | Needs |
|---|---|
| Mac | Apple Silicon (M1 or later), macOS 14 or newer, Python 3.12 to 3.14. Intel Macs can't run the current PyTorch. |
| Windows | Python 3.12 to 3.14 (3.13 or older on ARM laptops) and the [Visual C++ Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe). Keep the project in a short folder such as `C:\capstone`, or turn on long paths when installing Python, because training creates long file paths. |
| Linux | Python 3.12 to 3.14 and the `python3-venv` package. |

Get Python from https://www.python.org/downloads/. If a downloaded copy won't open, on a Mac right-click the `.command` file and choose **Open**, and on Windows choose **More info → Run anyway**.

- [Run the demo and hand off the project](docs/hybrid/README.md)
- [Workbook review and category onboarding](docs/hybrid/workflow.md)
- [Architecture and data provenance](docs/hybrid/architecture-and-data.md)
- [Evidence and evaluation limits](docs/hybrid/evidence.md)
- [Open confidence score issues](docs/hybrid/confidence-issues.md)
- [Implementation and review order](docs/hybrid/spec-demo-hybrid.md)

This checkout integrates the `hybrid_2` runtime, reviewed training pipeline and human AI-annotation review queue with the team repository. Generated runtimes, review state, client workbooks and model checkpoints remain local. The glove checkpoint is distributed separately; see the [setup and publishing guide](docs/hybrid/README.md) before running a fresh checkout.

The prepared integration is on `story/67-merging-code`, based on the current team `main`. The original unpublished local snapshot remains on the local-only backup branch `backup/pre-hybrid-merge-20261103`. Push only the integration branch; the backup intentionally retains the old large-file history.
