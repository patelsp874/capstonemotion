import sys
from collections import Counter

import openpyxl

from .train import ROOT, cli_family, is_test_row, load_config


def _rows(book, sheet, columns):
    rows = book[sheet].iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    index = {key: header.index(name) for key, name in columns.items()}
    for row in rows:
        yield {key: row[i] for key, i in index.items()}


def _text(value):
    return str(value).strip() if value is not None else ""


def _eligible(source, book):
    gates = source["query_gates"]
    columns = {"query_id": source["query_columns"]["query_id"],
               "query": source["query_columns"]["query"], **gates}
    out = {}
    for row in _rows(book, source["queries_sheet"], columns):
        if row["query_id"] is None:
            continue
        if all(_text(row[gate]) == want for gate, want in source["query_gate_values"].items()):
            out[_text(row["query_id"])] = str(row["query"])
    return out


def _spans(source, book, queries):
    actions = source["actions"]
    tokens = {}
    for row in _rows(book, source["spans_sheet"], source["span_columns"]):
        qid = _text(row["query_id"])
        if qid in queries:
            tokens.setdefault(qid, []).append(row)

    spans, problems = {}, Counter()
    for qid, rows in tokens.items():
        rows.sort(key=lambda r: int(r["token_index"]))
        found, current = [], None
        for row in rows:
            action = _text(row["action"])
            if action == actions["label"]:
                start, end = int(row["start"]), int(row["end"])
                if row["custom_start"] is not None and row["custom_end"] is not None:
                    start, end = int(row["custom_start"]), int(row["custom_end"])
                current = {"start": start, "end": end, "role": _text(row["role"]),
                           "attribute": _text(row["attribute"]),
                           "normalized_value": _text(row["normalized_value"]),
                           "unsure": False}
                found.append(current)
            elif action == actions["continue"]:
                if current is None:
                    problems["continue without label"] += 1
                    found.append({"unsure": True})
                    continue
                current["end"] = max(current["end"], int(row["end"]))
            elif action == actions["covered"]:
                if current is None or int(row["end"]) > current["end"]:
                    problems["covered outside its span"] += 1
                    found.append({"unsure": True})
            elif action == actions["unsure"] or not action:
                problems["unsure or blank token"] += 1
                found.append({"unsure": True})
                current = None
            else:
                current = None
        spans[qid] = found
    return spans, problems


def export(cfg):
    gold = cfg["gold"]
    source = gold["source"]
    book = openpyxl.load_workbook((ROOT / source["path"]).resolve(),
                                  read_only=True, data_only=True)
    queries = _eligible(source, book)
    spans, problems = _spans(source, book, queries)
    book.close()

    columns = gold["columns"]
    header = [columns[key] for key in
              ("query_id", "query", "text", "start", "end", "label", "token_type",
               "include", "split")] + [cfg["brand"]["value_column"]]
    out = openpyxl.Workbook()
    sheet = out.active
    sheet.title = gold["sheet"]
    sheet.append(header)
    splits, labels = Counter(), Counter()
    for qid, query in queries.items():
        split = gold["dev_split"] if is_test_row(query.lower(), source["dev_pct"]) \
            else gold["train_split"]
        splits[split] += 1
        for span in spans.get(qid, []):
            if span["unsure"]:
                sheet.append([qid, query, "", 0, 0, gold["none_label"],
                              gold["unknown_token_type"], "", split, ""])
                continue
            attribute_role = span["role"] == source["attribute_role"]
            label = span["attribute"] if attribute_role else gold["none_label"]
            token_type = span["role"] or source["fallback_role"]
            labels[span["attribute"] if attribute_role else token_type] += 1
            sheet.append([qid, query, query[span["start"]:span["end"]], span["start"],
                          span["end"], label, token_type,
                          gold["include_value"] if attribute_role else "",
                          split, span["normalized_value"]])
    path = (ROOT / gold["path"]).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(path)
    return path, len(queries), splits, labels, problems


def main(family=None):
    cfg = load_config(family)
    if "source" not in cfg.get("gold", {}):
        raise SystemExit("the %s family has no annotation source to export"
                         % cfg["family_name"])
    path, total, splits, labels, problems = export(cfg)
    print("family %s | eligible queries %d | %s"
          % (cfg["family_name"], total,
             ", ".join("%s %d" % kv for kv in sorted(splits.items()))))
    for label, count in labels.most_common():
        print("   %-28s %4d" % (label, count))
    for problem, count in problems.items():
        print("   rejected: %s x%d" % (problem, count))
    print("wrote %s" % path)


if __name__ == "__main__":
    for name in cli_family(sys.argv[1:])[0]:
        main(name)
