"""Derive a canonical attribute dictionary from the catalog itself.

Two columns are the same attribute when, on products where BOTH are filled, they say
the same thing. That is the discriminator: `Thumb Style` and `Thumb Type` agree on 99%
of the 1,051 products carrying both, so they are one attribute written twice; `Material`
and `Back Material` agree on 7% of 1,965, so they describe different parts of the glove
and must stay apart.

Value-set overlap alone is not enough -- `En 388 Abrasion` and `En 388 Cut` share 83% of
their vocabulary because both are 1-5 scales, yet they agree on 11% of co-filled rows and
are plainly different ratings.

Clusters use complete linkage: every pair inside a cluster must clear the threshold.
Single linkage would chain Color -> Glove Color -> Liner Color, merging the glove's colour
with its liner's.
"""
import collections, itertools, json
from collections import Counter

from .train import (BOOL_SET, attribute_columns, canon_token, cli_family, derived_path,
                   is_test_row, learn_delimiters, load_config, null_set, read_frame,
                   split_on)


def column_values(cfg):
    """{column index: {row: set of canonical values}} with learned separators applied."""
    nulls = null_set(cfg)
    df, header = read_frame(cfg, cfg["sheets"][0])
    columns = attribute_columns(header, cfg)
    # Held-out rows are excluded, exactly as training excludes them. The merge decisions
    # are baked into the artifact, so learning them from test rows would leak the split
    # in a way test_4 cannot see -- it compares values, and a dictionary carries only
    # column groupings.
    id_column = header.index(cfg["id_column"])
    raw, listed = collections.defaultdict(dict), collections.defaultdict(list)
    for index, row in enumerate(df.itertuples(index=False, name=None)):
        identifier = row[id_column]
        if not isinstance(identifier, str) or not identifier.strip() \
                or is_test_row(identifier, cfg["test_split_pct"]):
            continue
        for column in columns:
            value = row[column]
            if isinstance(value, str) and value.strip() and value.strip().lower() not in nulls:
                raw[column][index] = value.strip()
                listed[column].append(value.strip())
    _, applied = learn_delimiters(listed, cfg["separator_min_cells"],
                                  cfg["separator_proof_share"], cfg["separator_apply_share"],
                                  cfg["separator_max_words"])
    cells = {}
    for column, rows in raw.items():
        separators = applied.get(column, ())
        cells[column] = {
            index: {" ".join(canon_token(t) for t in part.strip().lower().split())
                    for part in split_on(value, separators) if part and part.strip()}
            for index, value in rows.items()}
    return cells, header


def agreement(cells, a, b):
    """(chance-corrected agreement, number of co-filled rows).

    Raw "do the values intersect" has a high floor when both columns draw on a small
    vocabulary: two independent 1-5 rating scales agree by luck a third of the time.
    That is how `En 388 Cut Resistance Level` and `En 388 Puncture Resistance Level`
    merged at 0.63 -- the exact confusion this function exists to prevent, in a catalog
    where cut and puncture are different protections.

    So agreement is corrected against what the two columns would score if they were
    independent, Cohen-style: (observed - expected) / (1 - expected).
    """
    shared = set(cells[a]) & set(cells[b])
    if not shared:
        return 0.0, 0
    observed = sum(1 for row in shared if cells[a][row] & cells[b][row]) / len(shared)

    left, right = Counter(), Counter()
    for row in shared:
        for value in cells[a][row]:
            left[value] += 1 / len(cells[a][row])
        for value in cells[b][row]:
            right[value] += 1 / len(cells[b][row])
    total = len(shared)
    expected = sum((left[v] / total) * (right[v] / total) for v in set(left) & set(right))
    if expected >= 1.0:
        return 0.0, len(shared)
    return (observed - expected) / (1 - expected), len(shared)


def cluster(columns, scores, threshold, weight):
    """Anchor each family on its dominant column, then absorb what agrees with all of it.

    Plain greedy agglomeration merges the tightest pair first, which is wrong here: the
    colour family's tightest pair is Liner Color/Glove Color (0.95, because a liner is
    usually the colour of the glove), and merging those first locks out Color itself --
    4,165 rows and the fifth most-searched attribute -- because Color/Liner Color is only
    0.57. Anchoring on the best-populated column instead lets Color claim its family and
    leaves the liner's colour where it belongs, on its own.
    """
    def linked(a, b):
        return scores.get((a, b), scores.get((b, a), (0.0, 0)))[0]

    remaining = sorted(columns, key=lambda c: -weight(c))
    groups = []
    while remaining:
        anchor = remaining.pop(0)
        group = [anchor]
        # Nearest to the anchor first, so a close relative is not shut out by a
        # borderline one that happened to be considered earlier.
        for candidate in sorted(remaining, key=lambda c: -linked(anchor, c)):
            if all(linked(candidate, member) >= threshold for member in group):
                group.append(candidate)
        for member in group[1:]:
            remaining.remove(member)
        groups.append(group)
    return groups


def build(cfg):
    settings = cfg["dictionary"]
    cells, header = column_values(cfg)
    vocabulary = {c: {v for s in cells[c].values() for v in s} for c in cells}
    eligible = [c for c in cells
                if len(vocabulary[c]) >= settings["min_distinct_values"]
                and not vocabulary[c] <= BOOL_SET
                and len(cells[c]) >= settings["min_filled_rows"]]

    scores = {}
    for a, b in itertools.combinations(eligible, 2):
        share, rows = agreement(cells, a, b)
        if rows >= settings["min_shared_rows"]:
            scores[(a, b)] = (share, rows)

    groups = cluster(eligible, scores, settings["merge_threshold"],
                     lambda c: len(cells[c]))
    mapping, report = {}, []
    for group in groups:
        if len(group) < 2:
            continue
        # The anchor names the family: it is the best-populated column, which is the
        # label a person would recognise.
        lead = group[0]
        attribute_id = "ATTR_" + "".join(
            ch.upper() if ch.isalnum() else "_" for ch in header[lead]).strip("_")
        while "__" in attribute_id:
            attribute_id = attribute_id.replace("__", "_")
        evidence = []
        for a, b in itertools.combinations(sorted(group), 2):
            share, rows = scores.get((a, b), scores.get((b, a), (0.0, 0)))
            evidence.append({"columns": [header[a], header[b]],
                             "agreement": round(share, 3), "co_filled_rows": rows})
        for column in group:
            existing = mapping.get(header[column])
            if existing is not None and existing != attribute_id:
                raise SystemExit(
                    "duplicate header %r was clustered into both %s and %s; the "
                    "dictionary cannot represent that" % (header[column], existing, attribute_id))
            mapping[header[column]] = attribute_id
        report.append({"attribute_id": attribute_id,
                       "columns": sorted(header[c] for c in group),
                       "evidence": sorted(evidence, key=lambda e: -e["agreement"])})
    return mapping, report, scores, header, settings, cells


def boolean_attributes(mapping, cells, header):
    seen = collections.defaultdict(set)
    for column, rows in cells.items():
        seen[mapping.get(header[column], header[column])].update(
            v for values in rows.values() for v in values)
    return sorted(a for a, values in seen.items() if values and values <= BOOL_SET)


def main(family=None):
    cfg = load_config(family)
    print("family %s" % cfg["family_name"])
    mapping, report, scores, header, settings, cells = build(cfg)
    # The catalog's own brand column and the brand attribute are one thing; without this
    # a resolved brand can never match a catalog brand value.
    for column in cfg["brand"].get("catalog_columns", ()):
        existing = mapping.get(column)
        if existing and any(v == existing for k, v in mapping.items() if k != column):
            raise SystemExit(
                "%r is clustered with other columns as %s; overriding it to %s would "
                "split that family" % (column, existing, cfg["brand"]["attribute"]))
        mapping[column] = cfg["brand"]["attribute"]
    out = derived_path(cfg, cfg["dictionary_path"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(mapping, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    derived_path(cfg, settings["report_path"]).write_text(
        json.dumps({"threshold": settings["merge_threshold"], "clusters": report},
                   indent=2) + "\n", encoding="utf-8")
    booleans = boolean_attributes(mapping, cells, header)
    derived_path(cfg, settings["boolean_path"]).write_text(
        json.dumps(booleans, indent=2) + "\n", encoding="utf-8")
    print("%d yes/no attributes: %s" % (len(booleans), ", ".join(booleans)))
    print("%d columns merged into %d canonical attributes (threshold %.2f)"
          % (len(mapping), len(report), settings["merge_threshold"]))
    for cluster_report in sorted(report, key=lambda r: -len(r["columns"])):
        weakest = min(e["agreement"] for e in cluster_report["evidence"])
        print("\n  %s" % cluster_report["attribute_id"])
        for column in cluster_report["columns"]:
            print("     %s" % column)
        print("     weakest pair agreement %.2f" % weakest)

    print("\n  rejected pairs just below the threshold (kept separate):")
    near = sorted(((s, r, a, b) for (a, b), (s, r) in scores.items()
                   if settings["merge_threshold"] - 0.25 <= s < settings["merge_threshold"]),
                  reverse=True)[:8]
    for share, rows, a, b in near:
        print("     %-30s %-30s %.2f  n=%d" % (header[a][:30], header[b][:30], share, rows))


if __name__ == "__main__":
    import sys
    for name in cli_family(sys.argv[1:])[0]:
        main(name)
