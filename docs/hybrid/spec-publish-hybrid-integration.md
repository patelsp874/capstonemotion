---
title: Integrate hybrid_2 into a pushable attributeextractor branch
type: chore
created: 2026-11-03
status: done
baseline_commit: 62fb2acb14d86a63aff8cafdbc3f1e09fc4ad41d
context: []
---

<frozen-after-approval reason="User explicitly authorized integration and preparation for their own push">

## Intent

**Problem:** The user's main local checkout lacks the hybrid_2 runtime, training and AI annotation review changes. Its unpublished history includes a 265 MB model file that cannot travel in ordinary GitHub source commits. New team bearing changes have also landed on origin/main.

**Approach:** Integrate the hybrid_2 source snapshot and latest upstream main into the existing checkout and current feature branch. Rebuild only unpublished local history into a clean integration commit, keeping the pre-integration history recoverable under a local backup branch. Retain model bytes and existing ignored application state locally; document separate model installation for source-only clones.

## Boundaries & Constraints

**Always:** Preserve all source work, upstream bearing additions, exact-span and human review safeguards, existing local model bytes, and ignored runtime/workflow folders. Keep source hybrid_2 unchanged. Use the existing dependency environment and app test configuration. Verify the entire outgoing commit range contains no oversized model blob. Base the new commit on latest fetched main so the current remote feature branch can fast-forward normally.

**Ask First:** Published history changes, external model distribution or remote writes beyond the user's request.

**Never:** Push or deploy; delete local model/runtime state; force-push; merge the oversized unpublished parent into the new outgoing history; invent a checkpoint download source; rewrite historical evidence reports.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Clean local source | Existing checkout at 62fb2ac; hybrid_2 at cc79809 | Combined hybrid functionality on current feature branch | Preserve starting commit with backup reference |
| New upstream code | Main now includes bearing changes | Preserve nonconflicting upstream files and reconcile extractor behavior | Test combined paths and retain strict span/review behavior |
| Oversized model | Model introduced in unpublished parent | File stays physically present but untracked/ignored; absent from all outgoing ancestry | Audit blob sizes, not only current file list |
| Local application data | Ignored workflow and runtime directories | Existing data stays unchanged | Never copy source ignored state over target data |
| Fresh source clone | No ignored model/runtime supplied | Synthetic tests pass; setup clearly describes separate model file installation | Preparation fails clearly until required weights are installed |

</frozen-after-approval>

## Code Map

- `app/app/extractor/extract_hybrid.py` — overlaps between strict hybrid inference and recent upstream catalogue/model policy.
- `app/app/extractor/config.json`, `brand.py`, `derived/bearings/brands.json`, `export_gold.py` — upstream bearing settings, aliases and historical export support.
- `app/scripts/prepare_hybrid.py` — local model migration and immutable runtime assembly.
- `app/.gitignore` — exclude legacy model binary while retaining small configuration/tokenizer files.
- `README.md`, `docs/hybrid/README.md`, `Start Hybrid Demo.command` — actual integrated checkout setup and publishing instructions.
- `app/tests` and `app/query_pipeline` — existing synthetic and strict workbook regression coverage.

## Tasks & Acceptance

**Execution:**
- [x] Preserve source/target starting commits and local artifacts; integrate hybrid snapshot without importing oversized ancestry.
- [x] Reconcile recent upstream bearing extraction settings with the hybrid's reviewed normalization and exact-span handling.
- [x] Update ignore rules and handoff docs for external weights and the integrated project location.
- [x] Run target tests, source-only checkout checks, real-model runtime preparation and behavior checks.
- [x] Inspect outgoing history, confirm remote fast-forward ancestry and create one local integration commit.

**Acceptance Criteria:**
- Given hybrid_2 source, when integration completes, then its review queue, human eligibility gates and model training remain available in attributeextractor.
- Given latest upstream bearing additions, when comparing the integrated branch, then new support files, samples and configuration remain present.
- Given a physical local model, when inspecting the integration commit and its outgoing ancestors, then no binary over 100 MiB is reachable outside published upstream history.
- Given existing ignored workflow folders, when comparing their before/after checksums, then all original files are unchanged.
- Given the remote feature branch tip, when checking ancestry, then the new local branch is a normal fast-forward without force.
- Given a source-only checkout without the external checkpoint, when running active synthetic tests, then they pass.

## Design Notes

An ordinary merge commit would retain the bad oversized ancestor. A content integration onto published main preserves code while replacing the unpublished local commits with a source-only commit. The backup reference keeps the original commit and local checkpoint recoverable. Do not push all branches or tags because that backup intentionally retains the historical binary.

## Verification

- Full pytest from app/ with cache disabled for a clean source tree.
- JavaScript syntax, focused lint and diff whitespace checks.
- Inventory hashes for local model and pre-existing ignored state; compare hybrid source files.
- Temporary source-only export, active regression tests, runtime preparation with retained local weights, and frozen real-model engineering checks.
- Inspect all unpublished blobs and confirm published branch tip is ancestor of the outgoing integration commit.

## Review Fixes

Independent review identified inherited upstream catalogue-steering weaknesses: a promoted low-score alternative could keep accepted status, and an attribute outside the retained catalogue alternatives could be assigned model confidence as a catalogue score. The integration now downgrades weak steering to human review and preserves catalogue ranking when the alternative's catalogue score is unavailable. The original upstream policy of deferred model execution and catalogue ownership remains. Two targeted regression cases cover retained and omitted alternatives.

## Verification Results

Target and source-only exports each passed 137 tests with one skipped local demonstration-workbook test. The 34 real-model engineering cases completed with Gloves using DistilBERT plus catalogue and Ball Bearings using catalogue fallback. Original workflow file hashes and checkpoint SHA-256 are unchanged. Review/training implementation files remain identical to hybrid_2. No checkpoint, application instance state or oversized blob is staged. New Python code, JavaScript, launcher syntax and whitespace checks pass. The Git integration is a new source-only commit on published main; a local backup preserves the old unpublished ancestor.

A clean dependency reinstall, container build and remote CI run are outside this local verification. Existing CI dependency declarations now include the hybrid stack, retaining CPU-only PyTorch on Linux. Details are in [integration-verification.json](integration-verification.json).

## Suggested Review Order

- Setup and normal branch push instructions explain external checkpoint distribution.
  [README.md:27](README.md#L27)

- Exclude the retained local checkpoint from source commits.
  [app/.gitignore:47](../../app/.gitignore#L47)

- Reconcile upstream model steering without inheriting unsafe confidence/status promotion.
  [extract_hybrid.py:258](../../app/app/extractor/extract_hybrid.py#L258)

- Prepare optional bearing fallback while requiring declared model artifacts.
  [prepare_hybrid.py:104](../../app/scripts/prepare_hybrid.py#L104)

- Ensure existing CI includes integrated inference and training dependencies.
  [requirements-dev.txt:5](../../app/requirements-dev.txt#L5)

- Exercise upstream policy, exact spans and optional model preparation.
  [test_hybrid_upstream_integration.py:22](../../app/tests/test_hybrid_upstream_integration.py#L22)
