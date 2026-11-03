> Ported from Capstone Project. Run these commands from `attributeextractor/app/`.
> Flask serving and artifact preparation are documented in [the demo guide](../../docs/demo.md).
> Use [the category workflow](../../docs/category-workflow.md) for workbook generation and explicit attribute-map approval.

# Query training and attribute extractor

This is the next step after the annotation workbook generator. It accepts **human-reviewed** workbooks in that generator's format, trains model weights, and extracts from a query in two stages:

1. A query-only classifier predicts the product **category**. If the decision is weak or the same reviewed query belongs to multiple categories, it returns no category.
2. Only after category selection, a separate span model for that category identifies words or phrases such as `Color`, `Bore Diameter`, `BRAND`, `PRODUCT_TYPE`, and `PART_NUMBER`. It uses the category's approved attribute dictionary. A reviewed lookup normalizes known phrasings; uncertain values go to `review_candidates`.

Matched SKUs, catalog descriptions, and workbook evidence are **never prediction inputs**. They help people annotate, but the model sees only the customer's query. This keeps a catalog value from being mistaken for a word in the search.

## Requirements

Python 3.10 or newer, `openpyxl`, `scikit-learn`, and `joblib`. In this Flask repository install the pinned runtime dependencies from `app/requirements.txt`. From `app/`:

```sh
python -m pip install -r requirements.txt
```

Run commands from the folder containing `query_pipeline`.

## Prepare reviewed inputs

Each category needs:

- One or more workbooks made by `annotation_workbook_generator`, with completed human review on **Queries** and **Spans**.
- An approved JSON attribute dictionary for that category. The 30-item dropdown is a suggestion list; its provisional names are not automatic approvals.

The preferred dictionary format allows explicit aliases:

```json
{
  "attributes": [
    {"name": "Color", "aliases": ["Glove Color", "Colors"]},
    {"name": "Material"},
    {"name": "Glove Size", "values": [
      {"canonical": "2XL", "aliases": ["XXL", "2 XL", "2X-Large"]}
    ]}
  ]
}
```

A JSON list of names also works. Optional `values` entries give reviewed value spellings a common output, scoped to their attribute. The older Motion `{"Glove Color": "ATTR_COLOR"}` form is accepted as a **whitelist of names**, but its internal IDs are not used to merge names because some of those mappings are inconsistent. For deliberate merges, use the preferred format and choose one canonical name.

Only a query with `category_check=YES`, `annotation_complete=YES`, `use_for_training=YES`, and a named human annotator enters training. Every token must have a resolved action. Every `ATTRIBUTE` label must be in the approved dictionary. The trainer checks exact query offsets, `CONTINUE` links, `COVERED` tokens, overlaps, roles, and request types. Invalid approved rows stop training with a query and row reference. Blank, incomplete, or `use_for_training=NO` rows are ignored.

The old glove and bearing workbooks supplied with this project are AI-authored (`Codex (AI)` and `AI_SILVER`, with no human reviewer). They cannot be treated as human-approved input. The new generator format is the training contract for this pipeline. Those older files need human review and migration into that format before training here.

## Train weights

For two categories:

```sh
python -m query_pipeline train \
  --workbook 'Gloves=/path/to/reviewed_gloves.xlsx' \
  --dictionary 'Gloves=/path/to/glove_attributes.json' \
  --workbook 'Ball Bearings=/path/to/reviewed_bearings.xlsx' \
  --dictionary 'Ball Bearings=/path/to/bearing_attributes.json' \
  --output /path/to/motion_weights_v1
```

To add many categories, keep a config file and add one entry per new category:

```json
{
  "categories": [
    {
      "name": "Gloves",
      "dictionary": "dictionaries/gloves.json",
      "workbooks": ["reviewed/gloves_2024.xlsx", "reviewed/gloves_2025.xlsx"]
    },
    {
      "name": "Ball Bearings",
      "dictionary": "dictionaries/ball_bearings.json",
      "workbooks": ["reviewed/ball_bearings.xlsx"]
    }
  ]
}
```

Paths in the config file are relative to that file. Run `python -m query_pipeline train --config /path/to/project.json --output /path/to/motion_weights_v2`. The output directory must be new. Adding a category means reviewing its query workbook, approving its dictionary, adding its config entry, and retraining. Category routing needs at least two categories and at least two distinct reviewed queries per category. These are technical minimums, **not** enough for useful accuracy.

The output directory contains:

- `weights.joblib`: category and per-category span model weights.
- `normalization.json`: reviewed query phrase → normalized value and request type, scoped by category and label.
- `dictionary_value_aliases.json`: approved value spellings from the dictionaries, scoped by category and attribute.
- `manifest.json`: category list, training counts, source hashes, thresholds, and known ambiguous queries.
- `evaluation.json`: grouped held-out category accuracy, exact span detection, accepted extraction, and normalized value precision/recall/F1 by category and attribute when a holdout is possible.
- `training_examples.jsonl`: exact accepted training rows for audit.

The final weights train on **all** accepted examples. When possible, evaluation fits a separate model on a grouped subset and tests on untouched query groups; `evaluation.json` describes that held-out fit, not the final weights. With too little data, it reports `unavailable` instead of inventing a score. Scores will still be unstable for sparsely represented attributes.

For a separately reviewed 2025 set, evaluate the final weights against that independent workbook:

```sh
python -m query_pipeline evaluate \
  --model-dir /path/to/motion_weights_v1 \
  --workbook 'Gloves=/path/to/reviewed_gloves_2025.xlsx' \
  --dictionary 'Gloves=/path/to/glove_attributes.json' \
  --output /path/to/heldout_2025_report.json
```

The evaluator rejects queries that appear in the model's training examples and reports category accuracy plus three levels of exact precision/recall/F1: detected spans (including review candidates), accepted spans, and accepted normalized values with request types. It includes attribute-level breakdowns for detection and accepted values. For the original client request, every 2025 query used here must have complete human review; the report does not score unreviewed or AI-only rows.

## Extract from a query

```sh
python -m query_pipeline predict \
  --model-dir /path/to/motion_weights_v1 \
  --query 'red gloves' \
  --query '30 mm ball bearing'
```

For batch use, pass `--input queries.json` (a JSON array of strings or objects with `query`) or a JSONL file. The command prints one JSON result per query. Each result has `category`, `category_scores`, `extractions`, and `review_candidates`. If category identification is uncertain, `category` is null and no attribute extractor runs. An unseen or conflicting normalized value is withheld in `review_candidates`; a high-confidence digit-bearing `PART_NUMBER` can be returned literally, and a `PACK_QUANTITY` phrase with one number can return that number.

The category and token thresholds default to `0.55` and `0.65`; raise them to make the extractor more cautious. These classifier scores are not calibrated probabilities. Check held-out results before choosing production thresholds. Model files use `joblib` serialization; load only files your team created and trusts.

## How the weights learn

The category model uses character patterns in the whole query, allowing variation in spelling. Each category's span model learns from labeled tokens and nearby words, including units and exclusions as context. `LABEL` starts a span; `CONTINUE` extends it; reviewed background tokens teach the model to leave words alone. The model does not invent normalization rules: it reuses values approved in training or the dictionary and sends unfamiliar wording for review. The same word can therefore have a different attribute meaning in different product categories.

Custom span boundaries are validated by the workbook importer. The current span model requires those boundaries to line up with its query tokens; if one cuts through a token, training stops and names the query so the boundary can be resolved. This matters for unusual punctuation and part numbers.

## Check the code

```sh
python -m unittest query_pipeline.test_pipeline -v
```
