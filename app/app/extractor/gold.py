"""Load the annotated query set. Schema lives in config.json, never here."""
import openpyxl
from pathlib import Path

from .train import ROOT, derived_path, load_config


def ner_dir(cfg):
    return Path(cfg["ner_path"]) if cfg.get("ner_path") else derived_path(cfg, "ner")


def load_gold(cfg=None):
    """{split: [(query, [(start, end, label)])]}, honouring the workbook's own splits.

    A span's label is the attribute it names. Where it names no attribute the label is
    the span's own role instead, taken straight from the workbook's token_type, so the
    model learns that 'gloves' is a category noun and '92-600s' a part number rather
    than being left to guess them as background. Those roles were the 1,574 spans this
    loader used to discard, and discarding them is why category nouns were reaching the
    catalogue layer and coming back as attribute values.

    Queries carrying an UNKNOWN span are dropped whole: the workbook says unknown spans
    must not be turned into background, and we cannot mask at this granularity.
    Queries with no span at all are kept as negatives -- they teach abstention.
    """
    cfg = cfg or load_config()
    if "gold" not in cfg:
        raise SystemExit("no annotated queries are configured for the %s family"
                         % cfg["family_name"])
    gold = cfg["gold"]
    col = gold["columns"]
    book = openpyxl.load_workbook((ROOT / gold["path"]).resolve(),
                                  read_only=True, data_only=True)
    rows = book[gold["sheet"]].iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    index = {key: header.index(name) for key, name in col.items()}

    queries, order = {}, []
    for row in rows:
        if row[index["query_id"]] is None:
            continue
        qid = row[index["query_id"]]
        if qid not in queries:
            queries[qid] = {"query": str(row[index["query"]]),
                            "split": str(row[index["split"]]), "spans": [], "drop": False}
            order.append(qid)
        record = queries[qid]
        token_type = str(row[index["token_type"]])
        if token_type == gold["unknown_token_type"]:
            record["drop"] = True
        label = str(row[index["label"]])
        if label in (gold["none_label"], "None"):
            # No attribute, but the span still has a role, and the role is the label.
            label = token_type
        elif str(row[index["include"]]) != gold["include_value"]:
            continue
        if label == gold["unknown_token_type"]:
            continue
        start, end = int(row[index["start"]]), int(row[index["end"]])
        if record["query"][start:end] != str(row[index["text"]]):
            record["drop"] = True        # offsets must reproduce the matched text
            continue
        record["spans"].append((start, end, label))
    book.close()

    counts = {}
    for qid in order:
        record = queries[qid]
        if record["drop"] or record["split"] != gold["train_split"]:
            continue
        for _, _, label in record["spans"]:
            counts[label] = counts.get(label, 0) + 1
    keep = {label for label, n in counts.items() if n >= gold["min_label_count"]}

    out = {}
    for qid in order:
        record = queries[qid]
        if record["drop"] or record["split"] not in (gold["train_split"], gold["dev_split"]):
            continue
        spans = sorted((s, e, l) for s, e, l in record["spans"] if l in keep)
        out.setdefault(record["split"], []).append((record["query"], spans))
    return out, sorted(keep)


if __name__ == "__main__":
    import sys
    from .train import cli_family
    data, labels = load_gold(load_config(cli_family(sys.argv[1:])[0][0]))
    print("labels (%d): %s" % (len(labels), ", ".join(labels)))
    for split, items in sorted(data.items()):
        spans = sum(len(s) for _, s in items)
        empty = sum(1 for _, s in items if not s)
        print("%-20s %4d queries | %4d spans | %3d with no attribute span"
              % (split, len(items), spans, empty))
    for query, spans in data["train"][:5]:
        print("   %-34r %s" % (query, [(query[s:e], l) for s, e, l in spans]))
