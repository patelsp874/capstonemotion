"""Resolve a detected brand span to a canonical brand name.

Detection is NOT done here -- the trained model does it from context, with no vocabulary,
which is the only part that generalises to brands nobody has seen before (measured: 96%
on familiar names, 50% on novel ones). This module only answers "given that this span is
a brand, what is it called", and it is allowed to be incomplete: an unresolvable brand is
returned as the shopper typed it rather than dropped.

Measured on 33 held-out BRAND spans of the annotation workbook:

    catalog Branding column      0.0%    (13 sub-brands, resolves nothing)
    catalog Product Line         9.1%    and 16 false positives
    search log manufacturers    36.4%
    annotations (train only)    75.8%
    + search log                78.8%
    + derived abbreviations     84.8%
    + surface fallback          97.0%

Fuzzy matching was swept over min-length 5-8 x max-edits 1-2 and recovered nothing at any
setting while adding false positives: the misses are unseen names, not misspellings.
"""
import json, re, sys
from collections import defaultdict

import openpyxl

from .train import ROOT, cli_family, derived_path, load_config, null_set, read_frame

norm = lambda text: re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _annotation_pairs(cfg, split_only=True):
    """Surface form -> canonical name, from the annotated BRAND spans.

    Restricted to the training split: these pairs are baked into a shipped artifact, so
    learning them from held-out queries would leak the split.
    """
    gold, settings = cfg.get("gold"), cfg["brand"]
    if not gold or not (ROOT / gold["path"]).resolve().exists():
        return {}, []
    columns = gold["columns"]
    book = openpyxl.load_workbook((ROOT / gold["path"]).resolve(),
                                  read_only=True, data_only=True)
    rows = book[gold["sheet"]].iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    index = {key: header.index(name) for key, name in columns.items()}
    value_at = header.index(settings["value_column"])
    pairs, raw = {}, []
    for row in rows:
        if row[index["query_id"]] is None:
            continue
        if str(row[index["token_type"]]) != settings["token_type"]:
            continue
        if split_only and str(row[index["split"]]) != gold["train_split"]:
            continue
        canonical = row[value_at]
        if canonical and str(canonical).strip():
            pairs[norm(row[index["text"]])] = str(canonical).strip()
            raw.append((row[index["text"]], str(canonical).strip()))
    book.close()
    return pairs, raw


def _log_manufacturers(cfg):
    """Manufacturer names the shoppers themselves selected as a facet."""
    settings, log_cfg = cfg["brand"], cfg.get("search_log")
    if not log_cfg or "log_facet" not in settings \
            or not (ROOT / log_cfg["path"]).resolve().exists():
        return {}
    records = json.loads((ROOT / log_cfg["path"]).resolve().read_text(encoding="utf-8"))
    keys = (log_cfg["filter_prefix"] + settings["log_facet"] + log_cfg["filter_suffix"],
            settings["log_value_prefix"] + settings["log_facet"])
    names = {}
    for record in records:
        for key in keys:
            value = record.get(key)
            if not value:
                continue
            # The log writes some facets as 'sortkey|value'.
            # 'sortkey|value', and a multi-select ticks several manufacturers at once.
            # Splitting both stops 'Ammex Corporation,Ansell' becoming one "brand".
            for piece in str(value).split(","):
                clean = piece.split("|")[-1].strip()
                if clean:
                    names.setdefault(norm(clean), clean)
    return names


def _catalog_names(cfg):
    settings = cfg["brand"]
    if not settings.get("catalog_vocabulary"):
        return {}
    nulls, values = null_set(cfg), []
    for sheet in cfg["sheets"]:
        df, header = read_frame(cfg, sheet)
        for column in settings.get("catalog_columns", ()):
            if column in header:
                values += [str(v).strip() for v in df[header.index(column)].dropna().unique()]
    excluded = {norm(v) for v in settings.get("exclude_names", ())}
    values = [v for v in values if v and v.lower() not in nulls and norm(v) not in excluded]
    names = {norm(v): v for v in values if len(norm(v)) >= 2}
    for value in values:
        surface = norm(re.sub(r"\s*\([^)]*\)", "", value))
        if len(surface) >= 2:
            names.setdefault(surface, value)
    return names


def _abbreviations(pairs, raw_surfaces=()):
    """Short forms the data states or implies.

    A parenthetical spells one out ('Bob Dale Gloves (BDG)'); an initialism is implied by
    a multi-word canonical name. Both are derived, never listed.
    """
    short = {}
    # Raw surfaces, not the normalised keys: norm() strips parentheses, so scanning the
    # keys could never find a parenthetical.
    for surface, canonical in raw_surfaces:
        for inner in re.findall(r"\(([^)]+)\)", str(surface)):
            if len(norm(inner)) >= 2:
                short.setdefault(norm(inner), canonical)
    owners = defaultdict(set)
    for canonical in set(pairs.values()):
        words = [w for w in norm(canonical).split() if w]
        if len(words) >= 2:
            owners["".join(w[0] for w in words)].add(canonical)
    for initials, canonicals in owners.items():
        if len(canonicals) == 1:          # ambiguous initials teach nothing
            short.setdefault(initials, next(iter(canonicals)))
    return short


def build(cfg=None):
    """{surface form: canonical brand}. Earlier sources win; later ones fill gaps."""
    cfg = cfg or load_config()
    vocabulary = {}
    catalog = _catalog_names(cfg)
    annotations, raw_surfaces = _annotation_pairs(cfg)
    for source in (annotations, _log_manufacturers(cfg)):
        for surface, canonical in source.items():
            vocabulary.setdefault(surface, catalog.get(norm(canonical), canonical))
    for surface, canonical in _abbreviations(dict(vocabulary), raw_surfaces).items():
        vocabulary.setdefault(surface, canonical)
    for surface, canonical in catalog.items():
        vocabulary.setdefault(surface, canonical)
    return vocabulary


def load(cfg=None):
    """The built vocabulary, from disk if present so extraction need not rebuild it."""
    cfg = cfg or load_config()
    path = derived_path(cfg, cfg["brand"]["file"])
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return build(cfg)


def resolve(vocabulary, text, fallback=True):
    """(canonical name, how it was found). Exact lookup only -- fuzzy was measured and
    recovers nothing here. With `fallback`, an unknown brand is returned as typed."""
    key = norm(text)
    if key in vocabulary:
        return vocabulary[key], "vocabulary"
    if fallback and key:
        return str(text).strip(), "as typed"
    return None, None


def main(family=None):
    cfg = load_config(family)
    vocabulary = build(cfg)
    path = derived_path(cfg, cfg["brand"]["file"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(vocabulary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    annotations, _ = _annotation_pairs(cfg)
    log = _log_manufacturers(cfg)
    catalog = _catalog_names(cfg)
    print("family %s" % cfg["family_name"])
    print("brand vocabulary %d surface forms -> %d canonical names"
          % (len(vocabulary), len(set(vocabulary.values()))))
    print("  from annotations (train split)  %d" % len(annotations))
    print("  from the search log             %d" % len(log))
    print("  from the catalog                %d" % len(catalog))
    print("  derived abbreviations           %d"
          % (len(vocabulary) - len({**catalog, **annotations, **log})))
    print("  written to %s" % path)


if __name__ == "__main__":
    for name in cli_family(sys.argv[1:])[0]:
        main(name)
