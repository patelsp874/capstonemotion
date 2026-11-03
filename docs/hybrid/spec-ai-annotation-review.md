---
title: Human review of AI workbook suggestions
type: feature
created: 2026-10-27
status: done
baseline_commit: 70788c0
context: []
---

<frozen-after-approval reason="User authorized inspection followed by implementation">

## Intent

**Problem:** Workbook uploads currently become trusted through editable spreadsheet signoff fields. AI-filled worksheets must instead become provisional suggestions requiring a human decision on every query.

**Approach:** Insert a persisted flashcard review queue between upload and training. Preserve original AI workbook, source query text, parsed suggestions and human decisions separately. Materialize only approved decisions through the existing workbook validator and trainer.

## Boundaries & Constraints

**Always:** Use existing approved dictionary, exact character spans, workbook validation and SQLite artifact storage. All uploads are provisional regardless of signoff flags. Require named human decisions, explicit empty approval, auditable revisions, transactional writes, current dictionary revalidation and training snapshots. Keep catalogue/SKU evidence reviewer-only. Preserve existing unrelated UI and training behavior.

**Ask First:** Destructive loss of existing user artifacts.

**Never:** Add accounts, collaboration, a database, AI API dependencies, automatic training activation, or new prediction evidence inputs.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| AI import | Saved generated workbook plus AI-filled copy | Pending query cards; zero training eligibility | Atomic rejection for changed source text/offsets, unknown labels, malformed source |
| Human approval | Named reviewer and valid labels | Approved decision and retained original suggestion | Reject invalid role/value/span/overlap |
| Empty | Explicit no-attributes decision | Eligible query with zero labels | Ordinary approve with zero labels requires explicit empty action |
| Unresolved | Pending, unsure or skipped | Excluded from training | No spreadsheet flag can override |
| Revision | Approved query becomes skipped/edited | New version and immutable audit history | Reject stale concurrent saves |
| Dictionary change | Old review batch | Revalidate against current approval on save/export/train | Reject stale dictionaries or incompatible labels |

</frozen-after-approval>

## Code Map

- `app/app/workflow.py` — existing management routes, workbook upload, approved dictionary and training selection.
- `app/app/workflow_store.py` — immutable files and transactional JSON records in existing SQLite database.
- `app/query_pipeline/workbooks.py` — strict source token, custom span and workbook training parser.
- `app/app/hybrid_training.py` — training preflight and query-only model path.
- `app/app/templates/workflow.html`, `app/app/static/workflow.js`, `app/app/static/workflow.css` — existing pages and UI conventions.
- `app/tests/test_management_workflow.py` — synthetic workflow fixtures.

## Tasks & Acceptance

**Execution:**
- [x] `app/app/annotation_review.py` — import, decision validation, audit, snapshot helpers and queue API using existing store.
- [x] `app/app/workflow.py` — provisional upload, review page route and training eligibility enforcement.
- [x] `app/app/templates/workflow.html`, `app/app/static/workflow.js`, `app/app/static/workflow.css`, `app/app/static/annotation_review.js` — focused queue with saved batches, progress, raw query, AI labels, evidence, span text selection, controlled attribute/value editors, approve/correct/remove/add/empty/unsure/skip, previous/next and visible dirty/saving/saved state.
- [x] `app/tests/test_annotation_review.py`, `app/tests/test_management_workflow.py` — targeted validation, audit, roundtrip and eligibility regressions; adapt prior upload tests to explicit human review.
- [x] `docs/hybrid/workflow.md` — usage, local persistence, legacy import migration and deliberate limits.

**Acceptance Criteria:**
- Given any imported AI flags, when upload completes, then no AI query is training eligible.
- Given exact source spans, when a human corrects or approves, then original suggestion and decision history remain available after restart.
- Given mixed decisions, when training inputs are prepared, then approved and reviewed-empty queries alone enter the existing pipeline.
- Given a restricted attribute dictionary, when a reviewer supplies an invented attribute or invalid value, then the server rejects the decision.
- Given a visible card, when navigating or saving, then unsaved work is protected and the save state and queue progress remain clear.

## Design Notes

Source workbooks remain immutable. Queue state lives as JSON records, with revisions guarding multiple browser tabs. Snapshot exports are immutable; selecting old exported files must never silently bypass later review revocations. Legacy uploaded workbooks should be quarantined from training unless reviewed through the queue. Empty examples need positive examples in the category to train the existing span model.

## Verification

**Commands:**
- Focused pytest for annotation review, workbook and management workflow; broader hybrid tests as justified.
- JavaScript syntax validation.

**Manual checks:**
- Start local app with synthetic inputs; import completed workbook, inspect card, correct label, approve, mark empty/unsure/skip, navigate, reload and validate training snapshot. Verify original AI evidence survives.

## Review Findings Resolved

Independent reviews identified missing loading guards, a dictionary source/value conflict, malformed status payload handling and keyboard selection events. These were fixed with shared busy controls, early value validation, typed status checks and keyboard/touch selection handling. Original AI annotations remain immutable and stale exports are rejected.

## Verification Results

The full regression suite passed (126 tests, one existing skipped test). Ruff, JavaScript syntax checks and whitespace checks passed. Manual browser checks used separate synthetic local storage: AI workbook upload starts at zero eligibility; correction, exact text selection/add/remove, empty/unsure/skip, navigation, reload persistence and approved-only export all worked. Synthetic training/activation is covered by the existing end-to-end tests adapted to app review.

## Suggested Review Order

**Import and trust boundary**

- All spreadsheet uploads enter a provisional queue.
  [workflow.py:344](../../app/app/workflow.py#L344)
- Match original source text and offsets; validate approved labels and values.
  [annotation_review.py:130](../../app/app/annotation_review.py#L130)

**Human decisions and training**

- Save typed, versioned decisions independently from original AI suggestions.
  [annotation_review.py:241](../../app/app/annotation_review.py#L241)
- Export human-approved snapshots and reject revoked or legacy training inputs.
  [annotation_review.py:272](../../app/app/annotation_review.py#L272)

**Review experience and verification**

- Focused cards preserve drafts during navigation and display provisional evidence.
  [annotation_review.js:90](../../app/app/static/annotation_review.js#L90)
- Synthetic regression checks cover import, audit, values, source offsets and eligibility.
  [test_annotation_review.py:1](../../app/tests/test_annotation_review.py#L1)
- User instructions and practical limitations.
  [workflow.md:1](workflow.md#L1)
