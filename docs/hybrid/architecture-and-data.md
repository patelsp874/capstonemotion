# Architecture and data audit

Inspected 2026-10-22. The starting snapshot is `62fb2ac` on the original local `story/67-merging-code` branch. `hybrid_2` is a full independent copy, including ignored local artifacts and `.git`; its work branch is `hybrid2/demo-hybrid`. The recovery tag `hybrid2-start-62fb2ac` preserves the starting implementation. No remote operation is required.

## Original serving and preparation

`app/app/extractor/extract_hybrid.py` combines family-specific catalog engines with DistilBERT. Model spans choose attributes; catalog forms, synonyms, Boolean attributes, brands, allowed values and normalization supply support. Catalog evidence can overrule an impossible model label. Fuzzy repairs, ambiguous allowed values, and unknown values remain review cases. The remaining spans receive catalog fallback. Unit conversions, range/cue evidence, negation and comparisons come from the rules layer. Bearing designation segments supply catalog-supported meanings of product-code suffixes. Catalog vocabulary and taxonomy support category selection and abstention.

The historical preparation modules are `dictionary.py`, `train.py`, `value_rules.py`, `brand.py`, `family.py`, and `taxonomy.py`. Product rows are divided by hashed PIM ID for catalog value learning. Glove search-log synonyms use joined product evidence and a hashed query split; this is distant supervision, not human ground truth. Category vocabulary profiles scan catalog products and are a different source of evidence from query annotations. The legacy NER loader reads workbook split/include fields but does not establish human signoff; the reviewed workbook workflow is the supported path for new trusted training.

The checked-in glove catalog artifact records 7,490 training products, 1,560 forms, 41 search-log synonyms and 11 Boolean attributes. Bearings records 52,109 products, 4,464 forms, 375 designation segments and six Boolean attributes. These are artifact inventories, not extraction accuracy.

The available DistilBERT checkpoint contains 29 BIO tags for glove attributes and roles. Its five files total 266,267,357 bytes, match the neighboring glove weights archive, and **are tracked in the local Git history**. Earlier documentation describing them as untracked is stale. They live at `derived/ner`, whereas the original loader checked `derived/<family>/ner`; neither family was using them before integration. No bearing NER checkpoint is available. The configured original annotation workbook and glove search log are absent from this project copy. Catalogs, rules, taxonomy and derived catalog artifacts are present.

## Newer workflow and its gap

`annotation_workbook_generator` creates blank query/token review fields and separate catalog evidence. Field-map suggestions require explicit human approval. `query_pipeline/workbooks.py` validates named human signoff, complete actions, unchanged query text/offsets, dictionary labels, continuations and overlaps.

The newer serving model instead uses a character-feature scikit-learn category classifier and per-category token classifiers. Its normalizations rely on reviewed phrases and approved value aliases. It does not call the DistilBERT/catalog hybrid, so omitted spans have no catalog, unit or fuzzy fallback. This is the main architectural gap; it is not a measured accuracy comparison.

The integration retains the workbook/review controls, reuses their strict importer, and restores the original hybrid engine as the primary serving path. Immutable runtime directories isolate each candidate's category configuration, models, catalog support and reviewed lookups. Existing category-first artifacts remain recoverable and explicitly loadable.

## Human review and available evaluation data

Luke explicitly confirmed in this chat on **2026-10-22**: “Yes; I personally checked every signed-off query and span” in the four workbooks named `reviewed_Luke_Tedford`. Their label cells match archived AI drafts except for annotator names. The human confirmation resolves trust for the signed-off rows; AI origin alone does not invalidate subsequent human review. Unsigned rows and historical AI-only workbooks remain excluded.

| Category | Eligible signed rows | Distinct normalized queries | Labels with exclusions/comparisons |
|---|---:|---:|---:|
| Gloves | 274 | 262 | 0 |
| Ball Bearings | 278 | 278 | 0 |

All selected request labels are `Wanted`. These data therefore cannot establish exclusion/comparison accuracy. The current category-first final model already trained on every eligible glove/bearing query. Its historical grouped evaluation belongs to a separate fit, not those final weights. The historical DistilBERT has no exact training-query manifest. Nearby legacy workbooks overlap the confirmed glove set but cannot establish that checkpoint's exact training source. No fresh base DistilBERT checkpoint is cached locally.

**An independent, human-reviewed baseline comparison is unavailable.** Engineering examples and candidate-training checks must not be presented as held-out accuracy. Useful next review coverage includes new misspellings, coordinated exclusions, comparisons, overlapping dimensions, full product codes, ambiguous categories and values absent from catalogs. A trustworthy accuracy comparison also needs verifiable training-query provenance for every inherited model and query-derived lookup, or fresh auditable model training.

Source workbook locations/hashes are recorded in `evidence/data-provenance.json`. Raw client workbooks and query text remain outside tracked source. The source-file checksum inventory supports checking that the original project stayed unchanged.
