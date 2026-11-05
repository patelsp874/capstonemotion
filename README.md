# Hybrid attribute extractor

The primary demo uses the original glove DistilBERT model with category-specific catalog rules, normalization, units, fuzzy matching and fallbacks. Ball Bearings uses its existing catalog and designation rules; no bearing NER model is bundled in the starting project.

On a Mac, double-click **Start Hybrid Demo.command**. On Windows, double-click **Start Hybrid Demo.bat**. Both need Python 3.12 or newer from https://www.python.org/downloads/, and the first start asks for the team's read-only key for the model weights. Get it from a teammate.

The launcher creates `.venv`, installs dependencies, downloads the weights, builds the runtime, finds a free port from 8082 and opens http://127.0.0.1:8082/demo. The first start takes several minutes. Later starts take under a minute. If it says "Already running", it just opens the page.

- [Run the demo and hand off the project](docs/hybrid/README.md)
- [Workbook review and category onboarding](docs/hybrid/workflow.md)
- [Architecture and data provenance](docs/hybrid/architecture-and-data.md)
- [Evidence and evaluation limits](docs/hybrid/evidence.md)
- [Open confidence score issues](docs/hybrid/confidence-issues.md)
- [Implementation and review order](docs/hybrid/spec-demo-hybrid.md)

This checkout integrates the `hybrid_2` runtime, reviewed training pipeline and human AI-annotation review queue with the team repository. Generated runtimes, review state, client workbooks and model checkpoints remain local. The glove checkpoint is distributed separately; see the [setup and publishing guide](docs/hybrid/README.md) before running a fresh checkout.

The prepared integration is on `story/67-merging-code`, based on the current team `main`. The original unpublished local snapshot remains on the local-only backup branch `backup/pre-hybrid-merge-20261103`. Push only the integration branch; the backup intentionally retains the old large-file history.
