# Evidence and remaining uncertainty

The active suite passed **117 tests**, with one optional local-workbook test skipped. It includes actual tiny DistilBERT fitting, strict review import, exact boundaries, no truncation, grouped/locked reserves, normalization conflicts, catalog preparation, immutable runtime checks, failed jobs, explicit activation and worker reload. Code and page-script checks passed. Final regressions cover approved rename/removal across heads and lookups, ignored metadata fields, runtime-specific language, exact partial-word review boundaries, model/lookup conflicts, role ownership and bounded model caches. A real two-epoch glove candidate trained and loaded successfully from the human-confirmed inputs; its 210 fit queries and 52 reserved groups are audited separately.

The historical raw-engine suite still has the same **seven failures** as the original project (61 pass). These exercise the historical config, which does not select the prepared serving runtime. They concern mixed-category counts, bare thickness routing, a routing-method label, insulated assertions, an A1 status and missing thickness. They remain visible. Runtime behavior uses the explicitly prepared model and is checked separately below.

## Same-query behavior observations

[34 frozen engineering cases](demo-cases.json) include spelling errors, overlapping attributes, units, exclusions, product codes, ambiguous values, missing catalog attributes and Unicode. They are deliberately constructed scenarios, **not human-held-out ground truth**.

Original outputs were captured from the untouched original project at `62fb2ac`, both with its actual model-discovery behavior and with only the glove model path restored in memory. Final outputs use the same strings. Files: [original local](evidence/original-local.json), [original with model path restored](evidence/original-restored-model.json), [integrated final](evidence/integrated-release.json). The release report also fingerprints the serving source.

| Query | Observed default hybrid behavior |
|---|---|
| `black nitrile gloves 5 mil` | Color and material accepted; uncatalogued thickness stays a review suggestion. |
| `insulated gloves` / `non insulated gloves` | Boolean value found, with the exclusion preserved for the latter. |
| `gloves without latex or nitrile` | Both material exclusions retained. |
| `nitrle gloves size large` | Typo repairs to Nitrile for review; known size normalizes. |
| `A1 cut gloves` | Catalog-backed cut interpretation retained for review rather than trusting an impossible size label. |
| `SKF 6205-2RS deep groove ball bearing` | Brand and catalog-supported suffix meaning found; the hyphen is not a numeric range. |
| `bearing 25 mm bore 52 mm od` | Separate dimensions with unit and conversion evidence. |
| `shielded ball bearing` | Ambiguous single/double shielded alternatives remain review-needed. |
| Mixed gloves/bearings or bare `6205` | Category uncertainty is preserved; canonical accepted output is withheld when unresolved. |

These observations show implementation behavior, not a measured performance improvement. Exact full bearing part numbers have less coverage while no bearing NER is selected; suffix designation support is not a substitute for full part-number span detection. Some unknown/typo phrases remain unmatched, and the Unicode case includes a spurious review candidate. Those limits remain visible in the case outputs.

## Accuracy availability

[The guarded evaluation report](evidence/evaluation-availability.json) leaves category selection, exact span/attribute extraction, accepted extractions, review-needed extractions and normalized-value metrics **null/unavailable**. [Data provenance and attribute coverage](evidence/data-provenance.json) records why:

- Luke confirmed the signed-off labels as personally reviewed on 2026-10-22. Gloves has 274 eligible rows/262 distinct queries; bearings has 278. Unreviewed and historical AI-only rows remain excluded.
- Every eligible glove and bearing query already entered the newer category-first final model. Those workbooks are not independent tests of it.
- The original glove DistilBERT and inherited query-derived catalog support lack exact historical query membership. Nearby older workbooks do not establish the actual checkpoint's training set.
- All confirmed glove/bearing request labels are `Wanted`; exclusions and comparison operators have no human-reviewed evaluation coverage in those sets. Several attributes have very few reviewed examples.

The new evaluator rejects known training-query overlap even if other provenance is unknown. It includes selected category and span owner in extraction identity, preventing wrong-category spans from earning credit through a shared attribute name. Detection, acceptance, review spans, and normalized value plus request type are separate, with category/attribute breakdowns when scoring is justified. Unknown normalized values are not invented as evaluation targets. The retained older evaluator's wrong-category credit issue was corrected too.

For future independent reviewed workbooks, from `app/`:

```sh
python -m app.hybrid_evaluation --runtime-dir /path/to/runtime --baseline-dir /path/to/baseline-runtime --config test-inputs.json --output NEW_REPORT.json
```

The input config lists categories, dictionaries and reviewed workbooks as in training, but this command never fits them. The workbook's training-eligibility flag is a signoff contract, not an instruction to fit evaluation data. Both runtimes must carry complete inherited training membership, including model and query-derived lookup provenance, with disjoint test query groups; otherwise the report remains unavailable. Current inherited candidates deliberately do not assert that completeness.

Obtain a separate, fully reviewed test workbook covering category ambiguity, misspellings, exclusions, comparisons, units, overlapping dimensions, product codes and catalog-missing values. Also recover complete historical training-query provenance or start from auditable base artifacts. Freeze that test set, keep it out of model/lookup preparation, and compare both versions on exactly those same queries. Training loss, model scores, engineering cases and the historical separate-fit evaluation cannot replace that evidence.
