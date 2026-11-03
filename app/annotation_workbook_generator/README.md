> Ported Python workbook tools for the Flask repository. Run from `attributeextractor/app/`.
> Install `requirements.txt`; this repository uses `start_demo.py` for query testing.
> The standalone Query Lab HTTP server, Mac `start.command`, and optional Node renderer are not ported.
> Follow [the category workflow](../../docs/category-workflow.md) for current approval and generation commands.

# Human annotation workbook generator

This tool creates a new Excel workbook from a Motion product catalog (`.xlsx`
or `.csv`) and a JSON/JSONL or CSV query source. It joins each available SKU to the catalog's `Item
Number` or `Motion Item Number`, then copies product facts into separate evidence
sheets. It **does not propose or fill any annotation**. Query text is split into
exact, numbered review tokens by a deterministic expression. All yellow review
fields start empty.

## Run

The shared app runs `generate_portable_workbook.py`. It needs Python 3.10 or
newer with `openpyxl`, installed automatically by `start.command` on first
launch. It uses the included `portable_template.xlsx` for the detailed
instructions and review formatting. Node.js and Codex are not needed.

```sh
python -m annotation_workbook_generator.generate_portable_workbook \
  --catalog "/path/to/Industrial Hose.xlsx" \
  --queries "/path/to/industrial_hose/2025/queries.csv" \
  --atc-pairs "/path/to/industrial_hose/2025/atc_pairs.csv" \
  --category "Industrial hose" \
  --output "/path/to/hose_annotation_workbook.xlsx"
```

The output path must be a new or intentionally replaceable workbook. The script
only reads the catalog and query file; it never changes them. It is also
compatible with the supplied Industrial V-Belts and General Purpose Gloves
catalogs. Item Numbers are kept as eight-character text by default, including
leading zeros.

Optional arguments:

| Option | Use |
| --- | --- |
| `--sheet "Sheet1"` | Choose a catalog worksheet; default is the active sheet. |
| `--item-column "Motion Item Number"` | Set the catalog join column if automatic detection fails. |
| `--query-field "query_string_text"` | Set the JSON query-text key. |
| `--sku-field "result_url"` | Set the JSON matched-SKU key. |
| `--sku-width 8` | Width for numeric Motion item numbers. |
| `--dictionary approved_attributes.json` | Supply approved attribute names for Label Reference. |
| `--attribute-map approved_attribute_map.json` | Use a reviewed per-category source-field map; the dropdown then contains only approved category attribute names. |
| `--limit 25` | Build a first-25-query preview; omit for the complete source. |
| `--atc-pairs /path/to/atc_pairs.csv` | Optional query/SKU evidence for a query-summary CSV; matched by exact query and year. |

The older `generate_annotation_workbook.mjs` renderer is kept for development
inside Codex. It accepts `--preview-dir`; the portable Python renderer does
not create preview PNGs.

The query input may be a JSON array, a `.jsonl` file, or an object with an
`events`, `queries`, `data`, or `records` array. Each event needs a query and at
least one SKU for catalog evidence. A SKU may appear directly as `matched_sku`,
`matched_skus`, `sku`, `skus`, `item_number`, or `motion_item_number`, or inside
`result_url` as `/products/sku/01234567`. Plural SKU fields may hold an array.
The script can still include a query when its SKU is absent from the catalog.

It also accepts Motion's `queries.csv` summary or an Excel `.xlsx` query sheet with the same headers. For curated sets, prefer the supplied CSV: reopening a CSV in Excel can alter non-ASCII characters in query text. `total_events` becomes
the workbook's event count, and no SKU is assumed. Optionally provide the
matching `atc_pairs.csv`: its `result_url` supplies a SKU for queries that had
an add-to-cart event. This is **partial SKU evidence**, not a list of every
product viewed or matched for the query. Rows without such an event remain in
the workbook. Use files from the same scope and year. The `all_years` CSV
contains one row per year/query, which the generator combines by exact query
text and sums counts across years.

An optional dictionary is a JSON list of attribute names or an object with an
`attributes` list. Each list item may be a string or an object with `name` or
`label`. When a dictionary name matches a normalized catalogue group, the
approved spelling is used. Catalogue-derived names without a dictionary match
are marked **provisional**. The script does not create query annotations.

## Attribute dropdown

The `Spans.attribute` column has a dropdown with up to **30** attribute names.
The script scans the **entire** supplied catalogue, even when `--limit` is used
for a small query preview. It counts how many catalogue rows have a nonblank
value for each normalized attribute. If two merged source columns are populated
on one row, that row counts once. It sorts by this count, with name as the tie
breaker, and puts the first 30 names in the dropdown.

Normalization is deterministic and works across categories: it ignores case,
spacing, common plural forms, `colour` versus `color`, duplicate-column
suffixes, and a leading product noun when the rest of the name still identifies
an attribute. `Color`, `Colors`, `Glove Color`, and `Glove Color Type` therefore
become `Color` for a gloves catalogue. Meaningful qualifiers stay distinct:
`Liner Color` is not merged into `Color`, and `Material Type` is not merged into
`Material`. The script excludes identifiers, descriptions, documents, brand,
product type, and package quantity fields because they have separate roles or
are not useful attribute names.

When `--attribute-map` is supplied, the approved map controls how each original
catalogue header contributes to a query attribute. `keep` and `map` use the
specified canonical attribute, `split` can route exact catalogue values to
different canonical attributes with an optional fallback, and `ignore` removes
the field from dropdown ranking. The map must match the category and exact
catalogue hash. The dropdown then shows up to 30 **approved** names ranked by
catalogue coverage; Label Reference lists every approved name. The local Query
Lab page provides the human review interface that creates this map.

**Attribute Choices** shows the ranked names, counts, original source headers,
sample values, and whether each name came from an approved dictionary or only
from the catalogue. **Label Reference** lists all normalized catalogue groups
and dictionary names. The dropdown is a convenience list, not an automatic
label or an approval decision. Reviewers can type an approved attribute name
that falls outside the top 30; the exporter still needs to validate it against
the category dictionary.

## Reviewer workflow

The workbook opens with **Start Here**, which explains the annotation rules and
training contract. **Reviewer Guide** is the practical manual: a numbered
workflow, instructions for every source and editable field, examples, and a
completion checklist. Its rows can be filtered by section. The data sheets are:

1. **Queries:** one row per exact query string. A person decides whether the
   category matches, whether the query may train the model, and whether its
   annotation is complete. These cells are blank.
2. **Spans:** one row per mechanically separated token, with exact character
   offsets. A person assigns actions, roles, attributes, normalized values,
   request types, and notes. These cells are blank. `Wanted` means the customer
   asks for a value; `Excluded` means the customer rules it out. The remaining
   choices describe explicit numerical limits such as `At least 15 gauge`.
3. **Matched Products:** one row per query-SKU-catalog-row match, including
   description, manufacturer, and part number when present.
4. **Catalog Values:** all populated fields for matched catalog rows, filterable
   by SKU. These are product evidence, not query labels.
5. **Attribute Choices:** the 30 most populated normalized catalogue attributes
   and the source columns behind each dropdown choice.
6. **Label Reference:** all normalized catalogue names, approved dictionary
   names when supplied, and definitions of roles and actions.
7. **Input Audit:** source hashes, counts, join fields, missing SKUs, and
   duplicate Item Numbers.

On **Spans**, give every token one action:

- `LABEL` starts a phrase to extract. Fill its role; for an `ATTRIBUTE`, also
  fill the approved attribute name. Put the normalized value and request type
  on this row when applicable. For `Bob Dale Gloves`, `Bob` could start a
  multiword brand.
- `CONTINUE` adds the next token to that same phrase. Leave its other label
  fields blank. `Dale` follows `Bob` this way. Use this for ordinary multiword
  phrases.
- `BACKGROUND` means a human reviewed the token and found no extraction label,
  such as filler wording or punctuation. It is an affirmative decision, not a
  placeholder for uncertainty.
- `COVERED` is only for a token already fully included within another row's
  manually adjusted span. A `LABEL` row may use `custom_start_char` and
  `custom_end_char` when mechanical token boundaries are wrong. It is not the
  normal way to join words; use `CONTINUE` for that.
- `UNSURE` means the token's meaning, boundary, or value needs resolution.
  Explain the issue in notes and do not mark the query complete for training.

The workbook repeats this action key with examples on **Label Reference**. The
team must check any custom offsets against the unchanged query text before
training.

For each query, use this order:

1. On **Queries**, read the exact query and matched product evidence. Set
   `category_check`. Wrong-category or unclear queries should receive
   `use_for_training=NO` and an explanation in `review_notes`.
2. For an in-category query, filter **Spans** to its `query_id`. Read the entire
   query, then choose an action for every token in order. On each `LABEL` row,
   enter its role, approved attribute name if the role is `ATTRIBUTE`, reviewed
   normalized value, and request type. Use `Wanted` for an ordinary request;
   use `Excluded` or a comparison only when the wording says so.
3. Leave role, attribute, value, and request type blank on `CONTINUE`,
   `BACKGROUND`, and `COVERED` rows. Put a question in `notes` on any `UNSURE`
   row and keep that query incomplete until it is resolved.
4. Return to **Queries**. Mark `annotation_complete=YES` only when every token
   and span is resolved; mark `use_for_training=YES` only when the reviewed
   in-category query is suitable. Add your name or initials in `annotator`.

The **Reviewer Guide** explains every column in more detail, including how to
handle missing catalog matches, multiword brands, negation, quantities, part
numbers, units, manual offsets, and queries with no extractable spans.

No training data is exported by this script. The companion `query_pipeline`
reads human-approved, complete query rows, reconstructs exact spans, validates
roles, labels, offsets, continuation rows, and overlaps, and trains category
and category-specific extraction weights. Matched product attributes remain
review evidence and never silently become query labels.
