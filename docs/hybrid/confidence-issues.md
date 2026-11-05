# Confidence score issues

Open problems with extraction and confidence scores. Results are from the real model unless marked rules-only, recorded 2026-11-03 on branch `story/unit-confidence-fixes`.

We decided to fix these with better training data, not more rules. Rules that stood in for missing labels were removed; see [Removed rules](#removed-rules).

## How to close an issue

1. Add the label or annotated examples.
2. Retrain with **Train extractor** or `python -m app.hybrid_training train`. This also fits the confidence model; check that `confidence_model` says `calibrated`.
3. Re-run the query here and record the new result.
4. Judge the change on real, human-checked searches, not only the queries in this file. Many of them were written by hand to test edge cases.

## Priority 1: real searches get the wrong result

These forms appear in `glove_queries_2025.json`.

| Query | Current result | Cause | Fix |
|---|---|---|---|
| 14in chemical gloves | Length, 0.018, rejected | No Length label, so the model says Thickness and the catalog overrules it. The overruled weight is −4.214. | Add Length label and examples |
| 24" rubber gloves | Thickness "24", 0.316, rejected | No Length label; the inch mark is lost | Add Length label and examples |
| glove 12 inches | Length, 0.045, rejected | Same as above | Add Length label and examples |
| disposable gloves | Type, 0.325, rejected | The value is labelled `Disposable`, which is not a catalog attribute | Decide the correct attribute, then re-label |

## Priority 2: wrong answers that get accepted

| Query | Current result | Cause | Fix |
|---|---|---|---|
| size 10 m gloves | Glove Size, 10 meters, 0.729 | The model has no separate reading for size 10 and size M | Annotate sizes written this way |
| glove 1 m | Glove Size, 1 meter, 0.773 | Same as above | Annotate sizes written this way |
| 500 mil gloves | Thickness, 12.7 mm, 0.732 | Thickness has 14 annotated spans and one catalog value, so nothing shows this is impossible | More Thickness examples and catalog values |
| 0.15 mm nitrile | Fillet Radius, 0.922, and Nitrile | Millimeters count as bearings-only when routing | Annotate glove thickness in mm, then re-test routing |
| 30 cm | Series 30 and Internal Clearance "CM", both accepted | No product named, and no Length or Width label | Add labels and examples |
| bearing 3 lb | Series 3, and "lb" as Brand LINK-BELT, both accepted | The bearing model has no weight or load label | Add a load label, or annotate as not an attribute |
| bearing 10 kg | Series 10, and "kg" as Series KG, both accepted | Same as above | Same as above |
| bearing 2 ft | "2" as Row Type Fill Slot, 0.779; the unit is lost | Same as above | Annotate lengths on bearings |
| bearing 6 mil | Series 6, 0.9 | Mil never appears in bearing data | Add negative examples |
| 2 to 3 lb | Row Type Fill Slot, 0.779 | A range falls back to a reading with no unit | Add load label; then re-check the fallback in `_range_readings` |
| 1/4-20 in bore | Bore Diameter 0.25 to 20 inches, 0.962 | A thread size reads as a range | Annotate thread sizes as not a range |
| 1 to 2 in-lb | "lb" as Brand LINK-BELT, accepted | No torque handling | Annotate compound units |

## Priority 3: correct readings with low scores

| Query | Current result | Needs |
|---|---|---|
| 6 oz cotton glove | Material Weight, 0.017, rejected | Weight label and examples |
| glove 30 cm length | Width, 0.057, rejected; should be Length | Length and Width labels and examples |
| 15 gauge glove | Knit Gauge, 0.659, needs_review | Gauge label and examples |
| 0.15 mm thick gloves | Thickness, 0.358, needs_review | Thickness in millimeters |
| 0.15 mm nitrile gloves | Thickness, 0.46, needs_review | Thickness in millimeters |
| between 5 and 6 mil gloves | Thickness, 0.504, needs_review | Thickness ranges |
| size 8-10 gloves | "8-10", 0.328, rejected | Size ranges |
| 13g nylon knit glove | Knit Gauge, "13 grams", 0.645, needs_review | Gauge label and examples; the unit is also wrong |

## Priority 4: queries with an operator

The annotated data has no under/over or negation examples in either family.

| Query | Current result | Fix |
|---|---|---|
| under 8 mil nitrile gloves | "under" also applies to Nitrile, accepted | Annotated request types; check the operator scope code as well |
| not 6-8 gloves | The exclusion is lost, needs_review | Annotated request types; code handles only ranges with units |

## Rules-only mode

Without the model, glove thickness is not read:

| Query | Current result |
|---|---|
| 6 mil gloves | Glove Size 6, 0.368, needs_review |
| 18 mil gloves | Knit Gauge, 0.561, needs_review |
| between 5 and 6 mil gloves | Glove Size, 0.368, needs_review |

This only affects a deployment without model weights. More Thickness catalog rows would help. Otherwise, decide whether rules-only mode needs thickness at all.

## Confidence model

- **Training labels are mostly AI-made.** The glove workbook's annotator is `Codex (AI)`, and how much a person reviewed it hasn't been checked. The model learns right from wrong from these labels.
- **Exact reviewed phrases skip the confidence model.** In a retrained category, a phrase that exactly matches a reviewed value gets a fixed score equal to `accept_threshold`, 0.7, and is accepted (`extract_hybrid.py`). "25 mm bore" went from 0.969 to 0.7 this way in a test retrain. Decide whether these should be scored like every other reading.
- **Held-out queries may not be independent.** Training reserves queries from new model training, but the inherited checkpoint's training queries are unknown, so it may already have seen some of them. A confidence model fitted on those would trust the model too much.
- **There is no true test set.** The glove confidence model trains on its development queries, so its accuracy numbers are partly in-sample.
- **The overruled weight is learned from too little.** −4.214 comes from 10 glove rows, all word values such as "pig" and "goatskin". It also rejects measurements (Priority 1). Adding measurement labels should remove most of those overrules.
- **Some weights look odd.** For gloves, `uncatalogued` is +0.795 and `rows` is −0.067. `repaired`, `illegal` and `converted` are 0.0 because the training rows have no examples that separate them. For bearings, `overruled`, `uncatalogued`, `repaired`, `illegal` and `converted` are all 0.0.
- **A catalog range with one value accepts anything.** `fits_observed_range` can't judge an attribute with a single observed value, such as Thickness.
- **The review queue is less accurate.** Glove needs_review went from 57% to 54% right, because low-scoring typo fixes now wait for a person instead of being rejected.

## Code bugs, not data

| Issue | Current result | Fix |
|---|---|---|
| "deep groove" is dropped | The model reads it at 0.98; it is missing from `assertions` and listed in `unmatched_tokens` | Trace where the pipeline drops it |
| "6205" in SKF 6205-2RS | The model reads it at 0.99; listed in `unmatched_tokens` | Same trace |

## Data to annotate

**Labels to add for gloves:** Length, Width, Material Weight, Knit Gauge. The glove model has 14 labels and none of these.

**Query types with no annotated examples:**

- Gloves: millimeters, centimeters, ounces, gauge
- Both families: under/over and negation

**Thin coverage:** glove Thickness has 13 training spans. It still reaches 0.97 on "6 mil", so a small number of examples can work. The estimate is 30–50 per new label; this hasn't been tested.

**Data that already exists:**

- Bearings: 1,800 real queries, of which 300 are annotated.
- Bearings: `annotation_workbook_ball_bearings_2024.xlsx` has 577 more usable queries, including 60 Overall Width spans, marked `Claude (AI pre-fill)`. These need a human review before training.

**Glove measurements are rare in real searches.** Of 1,026 unique glove searches, a rough pattern count found mil 15, inches 5, mm 1, and none with cm, oz, under/over or ranges with units. Examples for these would have to come from the catalog, reviewed by a person and kept out of accuracy numbers.

## Removed rules

These were in commits `89ccfae` and `ba782ea`. The git tag `rules-before-revert` points at the code with them still in place. Bring one back only if retraining doesn't solve the problem.

| Rule | What it did |
|---|---|
| `quantity_spans`, `splits_a_quantity` | Kept a number and unit together. Also caused "92600 M GLOVES" to lose size M |
| `named_entry`, `_naming_word` | Let a nearby word such as "length" choose the attribute. Also made "size 9 in black" a Length |
| `_writes_this_unit` | Stopped measurements being marked overruled |
| `_measures`, `_measured_rows`, changes to `_entry_for` and `_converted_entry` | Limited which attributes could read a measurement; let rules-only mode read thickness |
| `_bare_range` | Read "8-10" with no unit as a range. Also lost the exclusion in "not 6-8" |
| `code_not_quantity` | Let a part number win over a quantity |
| `_named_nearby`, `determined_min_evidence: 0.2` | Required nearby product evidence when routing |
| `range_max_spread: 10` | Flagged ranges with a very large spread, such as 1/4-20 |
