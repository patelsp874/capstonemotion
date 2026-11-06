# Human review feeds the hybrid

Use **Create workbook**, **Review attributes**, **Review AI annotations**, and **Train extractor** beside the demo. Catalogue product facts and optional add-to-cart matches are reviewer evidence only. The model prediction input remains the raw query.

1. On **Create workbook**, create or select a category and upload its catalogue and queries, plus optional ATC pairs. **Continue to attribute matching** saves them and opens **Review attributes** with the catalogue loaded. If the category already has a current approved map, **Create workbook for AI review** skips straight to the download.
2. On **Review attributes**, choose **Download fields for the AI**, ask your AI to fill in a decision and attribute name for every field, and **Upload the AI’s map** (the same JSON, or a CSV with `source`, `decision`, `attribute` and optional `split_rules` as `value=Attribute; value=Attribute`). Its decisions become your draft. **Use the suggested names for undecided fields** does the same without an AI. Check the **Attribute map**, which shows each attribute with the fields that feed it: rename an attribute to change it everywhere, **Remove** a field to ignore it, **Restore** an ignored one, or **Edit** to open its full card under **Every field in detail**. Then approve the map with a human reviewer name. Approval gives the one download you need, **Download workbook for AI review**. The draft workbook made in step 1 is only used for attribute matching and is listed under **Drafts used for attribute matching**. Approval rebuilds a blank workbook with approved attribute names. Download that version and have your chosen AI fill its existing annotation fields. Keep source query text, query IDs, token text and offsets unchanged.
3. Open **Review AI annotations**, expand **Import an AI-filled workbook**, select its category and the exact saved generated workbook, and upload the AI-filled XLSX. If the original was generated outside this app, upload it under **Or upload the original** instead of choosing a saved one. It must be in this app's workbook format with the same queries, and it is saved for later imports. Import validates every query’s source against the generated original. Uploaded training flags, completion flags and annotator names are ignored. All imported queries start pending with zero training eligibility.
4. **Review the AI’s dictionary** opens as soon as the import finishes, and **AI dictionary** reopens it. Enter the human reviewer name. It lists each distinct phrase the AI labelled once, with its label, normalized value, request type and how many queries use it. Approve or reject each phrase. A query is approved as soon as every one of its AI labels is approved, and the decision records your name and that it came from the dictionary. Queries with a rejected or undecided phrase, an unsure or blank word, a suggestion error or no labels stay in the one-by-one queue. **Undo** or rejecting a phrase returns the queries it approved to pending, but never changes a decision saved on a query card. Words the AI missed are not checked in queries approved this way, so spot-check a few.
5. Inspect the remaining queries one at a time. Original AI suggestions stay visible and provisional. Edit the label type, approved attribute, normalized value and request type; remove an incorrect label; select exact text in the raw query to add a missing label or change a span. Catalogue/SKU context and the original AI rows are available in expandable details. Save with **Approve / save corrections**, **No attributes**, **Unsure**, or **Skip**. Saving advances to the next card. Previous/Next and First pending help navigate; unsaved changes must be saved or discarded before navigation. Reloading restores saved decisions.
6. **No attributes** explicitly approves an empty annotation, teaching background words. It clears every label, including role labels. Pending, unsure and skipped queries never enter training. Original AI workbook, parsed AI rows and each human decision revision remain separate in the existing local SQLite/file store. This is an audit trail with human attestation, without authenticated identity.
7. Choose **Prepare approved queries for training**. This creates an immutable workbook snapshot containing only approved and explicitly empty examples as eligible training rows. Select it on **Train extractor**, validate, confirm coverage and train a candidate. The existing pipeline checks duplicate conflicts, tokenizer alignment and query length, refusing partial-wordpiece boundaries and truncation. Catalogue evidence does not become training labels. A decision change invalidates earlier snapshots for new training jobs; prepare a fresh snapshot. A job already started retains its immutable inputs.
8. Inspect the candidate and choose **Use this model** when ready. Training never activates automatically; failed jobs preserve the current model.

The review queue uses the configured `CAPSTONE_STORAGE_DIR` (the launcher uses `app/instance/hybrid-workflow`). No additional database or AI service is required. Approved dictionary aliases are canonicalized. When a dictionary declares allowed values, other normalized values and known source-alias conflicts are rejected. Dictionaries containing only attribute names keep the existing free-form normalization behavior. Review queues tied to older dictionary approvals must be reimported against a newly generated approved workbook.

Older registered workbook uploads have no app decision audit and are excluded from training selection. Reimport them through the queue, selecting their matching saved generation; if no matching generation remains, generate and annotate a fresh workbook. Existing serving models and previously created training jobs are retained. The command-line tools below continue to accept explicitly trusted human-reviewed workbooks; use app-generated approved snapshots for this workflow.

Deliberate limits: no accounts or collaboration, bulk approval beyond the dictionary, automatic AI calls, or new annotation format. Queues load as a batch in memory and are intended for modest local review sets. Multiple tabs use revision checks to reject stale saves. Exact character selections are preserved; workbook overlap/coverage and training tokenizer rules still apply, so use complete words when training requires them. A category needs some positive labels alongside empty examples to fit the existing span model. Confidence is displayed only when supplied in the uploaded workbook; it is not calibrated by the app.

Training one category automatically carries forward unchanged parent catalogs and models. A new category needs a catalog and a freshly confirmed map; it cannot become a model-only replacement for catalog support. Current inherited artifacts retain their catalog rules and allowed values. Approved re-compilation learns values, separators, units/ranges, cues, Boolean fields, brand vocabulary and configured part-number designation relationships through shared code. Legal rules and compatible designation support are retained only in explicitly matching namespaces. A replacement map updates the model namespace, reviewed aliases, dictionaries and compatible legal rules together; removed attributes are not retained as model roles. Explicitly reviewed fields are never reread as implicit brand metadata. No category-specific inference class is required.

Reviewed span/value pairs build **category- and attribute-scoped lookups** from fit queries only. They can support exact normalization or supplement missed spans. They never inflate catalog product counts. Conflicting values or attributes remain review candidates; catalog legal-value restrictions can still require review. Request operators are read from the actual query, so a previously “Wanted” material does not override a later exclusion. Reviewed canonical unit values survive alongside original magnitude and conversion evidence. Runtime-specific unit spellings, bases, Boolean values, negators and comparators are selected with each request/category. A model prediction that ends inside a serving token keeps its exact character boundaries as review evidence rather than expanding into an accepted value.

Query groups are reserved before fitting either model weights or reviewed lookups. Known parent training hashes cannot become reserves, and previous reserve hashes remain locked across category updates. Inherited checkpoints or historical search-log artifacts with unknown query membership keep evaluation unavailable even when the current split is disjoint.

## One page, saved work

**Query testing**, **Create workbook**, **Review attributes**, **Review AI annotations** and **Train extractor** are tabs on one page. `/demo`, `/workbooks`, `/attributes`, `/reviews` and `/training` each open it on that tab, and the back button moves between tabs. Switching tabs does not reload the page, so forms, chosen files, results, scroll position and running requests stay as they were.

Work also survives a reload or a closed browser:

| Work | Where it is kept | How it ends |
|---|---|---|
| Attribute decisions, split rules, reviewer name and rebuild batch | `attribute_draft` in the workflow store, one per category | **Approve** or **Discard saved draft** |
| Unsaved edits on a review card | `review_draft` in the workflow store, one per batch | Saving a decision or **Discard unsaved edits** |
| Selected categories, last search, reviewer names, column names | This browser's local storage | Overwritten by the next value |

Drafts save 0.4 seconds after a change, and again when you switch tabs or leave. A draft never counts as a decision: it cannot train a model or enter an export, and the attribute review confirmation box is never restored, so approving always needs a fresh confirmation. A draft is ignored if the catalogue has changed or another decision has been saved to that batch since.

Not kept after a reload: chosen files, which browsers do not allow, the checked boxes on **Train extractor**, and the validation result.

## Sharing reviews between laptops

Each person reviews their own category on their own laptop, then the team trains one model from all of the reviews. Weights are not merged.

1. On **Review AI annotations**, choose **Export for the team**. Only approved and explicitly empty queries are included. Exporting the same batch again replaces its earlier export.
2. Share the export in one of two ways:
   - **Push:** the app saves it to `app/review_exports/<category>/<batch>/`, which git tracks. Commit and push that folder.
   - **Send:** download the zip and send it. The receiver unzips it inside `app/review_exports/`.
3. One person collects every export, checks them and trains from the `app` folder:

```sh
python -m app.review_exports --parent-runtime instance/hybrid-demo --output instance/training.json
python -m app.hybrid_training validate --config instance/training.json
python -m app.hybrid_training train --config instance/training.json --output instance/hybrid-team-v1
```

4. Share the new runtime folder outside git, because its weights are too large to push. Start it with `start_demo.py --runtime-dir` and the folder's path.

Each export holds `reviewed.xlsx`, `dictionary.json` and `manifest.json`, plus `catalog.*` and `attribute_map.json` when the category has an approved catalogue. The manifest records the category, reviewer names, counts and file checksums. The command refuses a changed or missing file and refuses two exports of one category with different dictionaries or catalogues, so people sharing a category need one approval. Exports contain real search queries, and pushing them overrides the usual practice of keeping raw review inputs out of git.

## Confidence scores after training

Training also fits a new confidence model for each retrained category, on both **Train extractor** and the command line. Categories that were not retrained keep theirs. The model reading comes only from the queries held out of training, and rule readings come from all reviewed queries. The result is under `confidence_model` in the training output and in **Evaluation results** on **Train extractor**.

A category with fewer than 10 held-out queries or 125 examples stays `uncalibrated`, which takes about 50 reviewed queries at the default 20% holdout. Its scores are then raw model evidence, and corrected or uncatalogued values go to review instead of being accepted. Both limits are `min_held_out_queries` and `min_examples` in `config.json`, chosen from a learning curve on the existing gold data: scores stopped moving at about 50 queries, or 125 to 150 examples.

Open problems are in [confidence-issues.md](confidence-issues.md).

## Command-line use

The same approved map can be produced with:

```sh
python -m annotation_workbook_generator profile --catalog catalog.xlsx --category "New Category" --output decisions.json
# A human edits and reviews every decision in decisions.json.
python -m annotation_workbook_generator approve --catalog catalog.xlsx --decisions decisions.json --reviewed-by "Human Reviewer" --confirm-reviewed --output-dir approved-v1
```

New CLI approvals record the same confirmation metadata as the pages. An old file merely named “approved” with no reviewer/confirmation/date is not silently promoted to a fresh human map approval.

A training config can add a category while retaining the complete parent:

```json
{
  "parent_runtime": "../hybrid-demo",
  "epochs": 2,
  "holdout_fraction": 0.2,
  "categories": [{
    "name": "New Category",
    "category_aliases": ["alternate product name"],
    "catalog": "catalog.xlsx",
    "attribute_map": "approved-v1/approved_attribute_map.json",
    "dictionary": "approved-v1/approved_attributes.json",
    "workbooks": ["human-reviewed.xlsx"],
    "catalog_fields": {
      "text_columns": ["Web Product Description"],
      "brand_columns": ["Manufacturer"],
      "part_number_column": "Manufacturer Part Number"
    }
  }]
}
```

Paths resolve relative to this config file. Existing categories can omit catalog/map to reuse their verified support, supplying their reviewed dictionary and workbook instead. Provide `initial_model` for a trusted local DistilBERT checkpoint if appropriate. Without one, the trainer uses the same category's parent model, or transfers an available parent encoder with a new category head; that inherited provenance is explicitly recorded as unknown rather than treated as a fresh independent base.

```sh
python -m app.hybrid_training validate --config training.json
python -m app.hybrid_training export --config training.json --output reviewed-spans.jsonl
python -m app.hybrid_training train --config training.json --output NEW_RUNTIME
```

Outputs must be new. Export preserves strict reviewed spans and roles; training converts them to BIO labels internally with exact tokenizer offsets. No reviewed query is used as a catalog row. Optional shared inference settings and rules remain configuration/artifacts; inspect and approve namespace changes before rebuilding catalog rules.

## Ball Bearings path

The default demo already serves bearing dimensions, units, brands, allowed-value alternatives and code suffix meanings from its catalog. A full bearing NER checkpoint was not present initially. The confirmed bearing workbook has 278 distinct queries and many part-number labels; use the same trainer with its matching dictionary to build a separate bearing model, carrying forward Gloves. The copied local inputs are in `instance/hybrid-reviewed-inputs-20261022/`. Existing external field-map files without confirmation metadata require actual map review before catalog re-compilation; the inherited catalog can be retained unchanged while training reviewed spans.

Uploads are limited to 32 MiB per file and 64 MiB per request, with 256 MiB expanded XLSX content, 100,000 rows and 1,000 columns per sheet. Catalogs have a bounded 15 million total cell budget, accommodating the actual 65,221-by-182 bearing sheet; query/review uploads keep the smaller 5 million budget. Unused dimension cells count too.


## Blank demo review packs

The local `app/instance/hybrid-demo-review/` folder contains `gloves-blank-demo-review.xlsx` (18 queries) and `bearings-blank-demo-review.xlsx` (12 queries), generated against the actual supplied catalogs. These reuse representative engineering scenarios. Both import **zero trusted examples** until a human completes and signs off the annotations. Keep these scenarios for regression review; obtain a separately frozen, independent test set for accuracy evaluation.
