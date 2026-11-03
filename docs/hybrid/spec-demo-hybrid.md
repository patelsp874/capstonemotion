---
title: Restore catalog-backed hybrid extraction with reviewed workbook training
type: feature
created: 2026-10-22
status: done
baseline_commit: 62fb2ac
context: []
---

<frozen-after-approval reason="intent authorized in the user's implementation request">

## Intent

The newer serving workflow bypasses the existing DistilBERT and catalog evidence. Restore the original hybrid as the demo authority while reusing blank workbook generation, explicit mapping approval, strict human review, background jobs and explicit candidate activation. Prioritize gloves, retain bearing catalog extraction, and support new categories through configuration.

## Boundaries & Constraints

Always work in hybrid_2. Preserve the source, local commit and history. Keep uncertainty and reviewed data provenance, category-scoped normalization, units, fuzzy matches and catalog fallbacks. Only confirmed human labels may train. Split by normalized query before learning and forbid train/evaluation overlap. Report category selection, exact spans, accepted/review-needed extractions and normalized values separately. On 2026-10-22 Luke confirmed every signed-off query/span in the four reviewed workbooks was personally checked; AI origins alone do not invalidate that confirmation.

Never push, merge main, change remote branches, silently approve mappings or count model scores as accuracy. The existing final category model trained on the available reviewed rows; original DistilBERT has no training-query audit. Do not claim independent baseline accuracy without demonstrable holdout provenance.

## I/O & Edge-Case Matrix

| Scenario | Input | Behavior |
|---|---|---|
| Gloves | black nitrile gloves 5 mil | Use glove DistilBERT plus catalog; unknown thickness remains review-needed |
| Bearings | SKF 6205-2RS, 25 mm bore | Use bearing catalog/unit/code evidence; no glove model for bearings; code hyphen is not a range |
| Negation | gloves without latex or nitrile | Preserve exclusions and exact spans |
| Uncertainty | steel 12 in | Preserve ambiguous routing/attribute review |
| Reviewed workbook | Signed complete rows and approved dictionary/map | Fine-tune category DistilBERT and produce scoped value support with provenance |
| Bad review | UNSURE, conflicting values, changed offsets, missing approval | Reject training or preserve conflict for review |
| Missing model | Catalog available, no category NER | Explain catalog fallback; missing/corrupt declared weights fail validation |
| New catalog | Approved field map, dictionary and reviewed workbook | Same inference engine; no category-specific source changes |

</frozen-after-approval>

## Code Map

- app/app/extractor/: historical catalog/model hybrid, configuration and preprocessing.
- app/query_pipeline/workbooks.py: strict workbook import; reuse without the scikit trainer.
- app/annotation_workbook_generator/: blank workbooks and explicit field mapping.
- app/app/category_backend.py, workflow.py, training_worker.py: serving/management integration seams.
- app/app/static/demo.html: current response display; keep useful UI.

## Tasks & Acceptance

- [x] Isolate runtime configuration/caches; configure glove-only NER discovery and repair product-code operator handling.
- [x] Add validated hybrid runtime preparation/loading and preserve current API fields plus original evidence.
- [x] Export strict reviewed data into BIO training; keep all reviewed labels/roles, reject truncation and bad alignment, produce scoped aliases/conflicts and source/query audits.
- [x] Route review jobs through hybrid candidate training/catalog preparation and retain explicit activation.
- [x] Add frozen representative demo cases and leakage-safe evaluation/comparison with honest unavailable reports.
- [x] Verify core contracts, real model serving, reviewed training, management controls and demo UI; document artifact provenance and launch/handoff.

Given a fresh copy, when prepared and launched, the demo must use the actual glove DistilBERT and bearing catalog fallback. Given a workbook with unresolved rows, training must not convert them to trusted background. Given a new approved category, preparation/training must produce catalog-backed support through the same engine. Given independent reviewed test data, evaluation must block overlap and include category in extraction identity. Given unavailable trustworthy holdout provenance, reports must state unavailable rather than training accuracy.

## Design Notes

Use an immutable runtime directory per candidate with a full extractor configuration, per-category catalogs/models/lookups, checksums and provenance. Legacy category bundles remain recoverable and explicitly selectable. Review-derived aliases supplement catalog support without inventing product occurrence counts or erasing legal-value restrictions. Existing historic scores are heuristic/model scores, not calibrated probabilities.

## Verification

Run existing tests and focused hybrid tests in the available local Python environment. Run actual glove model and bearing catalog cases, a small synthetic DistilBERT training smoke test, workbook validation and Flask job activation checks. Record demo observations separately from human-heldout metrics. Check original source status/commit and preserve all existing destination contents.


## Review Resolution

Independent blind, edge-case and acceptance reviewers supplied actionable findings before an account usage limit stopped their final reports. All reproduced findings were implementation patches within the approved intent; see [the review record](review.md). No independent clean-review verdict is claimed.

Validation completed: 117 active tests pass, one optional skip; the historical suite retains the same seven failures as the original. Actual glove weights, a separately trained reviewed glove candidate, bearing catalog extraction, 34 same-query engineering scenarios, blank real-catalog review packs, eight concurrent API calls and browser evidence/JSON controls were checked. No independent accuracy improvement is claimed. The source remains clean at 62fb2ac with all 165 inventoried files unchanged; the completed work is committed only in hybrid_2.

## Suggested Review Order

**Serving and extraction**

- Start at the immutable runtime boundary and canonical response adapter.
  [hybrid_backend.py:25](<../../app/app/hybrid_backend.py#L25>)

- Keep vocabulary and artifacts isolated by request and category.
  [train.py:99](<../../app/app/extractor/train.py#L99>)

- Combine model identity, reviewed normalization and catalog support without hiding ambiguity.
  [extract_hybrid.py:197](<../../app/app/extractor/extract_hybrid.py#L197>)

- Retain exact model boundaries and review evidence when routing is unresolved.
  [extract_hybrid.py:252](<../../app/app/extractor/extract_hybrid.py#L252>)

**Human review, training and evaluation**

- Require complete human signoff before any workbook row becomes a target.
  [workbooks.py:128](<../../app/query_pipeline/workbooks.py#L128>)

- Compile approved catalog decisions with compatible rules and namespace translation.
  [hybrid_training.py:349](<../../app/app/hybrid_training.py#L349>)

- Reserve query groups before fitting models or reviewed value support.
  [hybrid_training.py:553](<../../app/app/hybrid_training.py#L553>)

- Reject known overlap and withhold metrics without inherited training provenance.
  [hybrid_evaluation.py:99](<../../app/app/hybrid_evaluation.py#L99>)

- Validate complete category coverage before explicit model selection.
  [workflow.py:472](<../../app/app/workflow.py#L472>)

**Demo, evidence and checks**

- Use the prepared glove model and bearing catalog in the local launcher.
  [Start Hybrid Demo.command:1](<../../Start Hybrid Demo.command#L1>)

- Inspect behavior observations separately from human-heldout accuracy.
  [evidence.md:1](<evidence.md#L1>)

- Exercise actual tiny training, approved replacement maps and alias retention.
  [test_hybrid_training.py:271](<../../app/tests/test_hybrid_training.py#L271>)

- Check runtime isolation, partial boundaries, reviewed conflicts and role ownership.
  [test_hybrid_runtime_core.py:159](<../../app/tests/test_hybrid_runtime_core.py#L159>)
