import argparse, json, re, time
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl

from . import extract_hybrid
from .train import (_collect_products, _separators, attribute_columns, canon,
                    load_config, load_dictionary, log_query_split, null_set, read_frame)


def load_products(cfg, catalog):
    cfg = dict(cfg, data_path=str(Path(catalog).resolve()))
    dictionary, nulls = load_dictionary(cfg), null_set(cfg)
    products = {}
    for sheet in cfg["sheets"]:
        df, header = read_frame(cfg, sheet)
        attr_cols = attribute_columns(header, cfg)
        _, applied = _separators(df, attr_cols, nulls, cfg)
        _collect_products(products, df, header, attr_cols, applied, dictionary,
                          header.index(cfg["search_log"]["sku_column"]))
    return products


def load_events(cfg, path):
    log = cfg["search_log"]
    pattern = re.compile(log["sku_pattern"])
    events = []
    for record in json.loads(Path(path).read_text(encoding="utf-8")):
        query = (record.get(log["query_field"]) or "").strip()
        found = pattern.search(record.get(log["result_url_field"]) or "")
        if query:
            events.append((query, found.group(1) if found else None))
    return events


def load_gold_queries(cfg, path):
    if not path:
        return set()
    gold = cfg["gold"]
    book = openpyxl.load_workbook(Path(path).resolve(), read_only=True, data_only=True)
    rows = book[gold["sheet"]].iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    column = header.index(gold["columns"]["query"])
    queries = {str(row[column]).strip().lower() for row in rows if row[column] is not None}
    book.close()
    return queries


def surfaces(candidate):
    found = {canon(candidate["value"])}
    if candidate.get("unit"):
        found.add(canon("%s %s" % (candidate["value"], candidate["unit"])))
    converted = candidate.get("converted")
    if converted:
        found.add(canon("%s %s" % (converted["value"], converted["unit"])))
    normalized = candidate.get("normalized")
    if normalized:
        found.update({canon(normalized["code"]), canon(normalized["label"])})
    return {s for s in found if s}


def judge(assertion, product, family):
    candidate = assertion["candidates"][0]
    attribute = candidate["attribute"]
    if assertion.get("family") != family:
        return "other_family"
    if product is None:
        return "sku_not_in_catalog"
    values = product.get(attribute)
    if not values:
        return "product_has_no_value"
    hit = bool(surfaces(candidate) & values)
    if assertion["op"] == "ne":
        hit = not hit
    return "match" if hit else "mismatch"


def scored(assertion, product, family):
    candidate = assertion["candidates"][0]
    return {"text": assertion["text"], "op": assertion["op"], "status": assertion["status"],
            "source": assertion["source"], "family": assertion.get("family"),
            "attribute": candidate["attribute"], "value": candidate["value"],
            "confidence": candidate["confidence"],
            "product_values": sorted(product.get(candidate["attribute"], ()))
            if product else None,
            "verdict": judge(assertion, product, family)}


def ratio(hits, total):
    return round(hits / total, 4) if total else None


def summarise(rows):
    by_attribute = defaultdict(Counter)
    overall = Counter()
    for row in rows:
        for item in row["assertions"]:
            key = (item["verdict"], item["status"])
            by_attribute[item["attribute"]][key] += 1
            overall[key] += 1

    def block(counts):
        out = {"assertions": sum(counts.values())}
        for scope, statuses in (("all", ("accepted", "needs_review")),
                                ("accepted", ("accepted",))):
            match = sum(counts[("match", s)] for s in statuses)
            miss = sum(counts[("mismatch", s)] for s in statuses)
            out[scope] = {"match": match, "mismatch": miss,
                          "precision": ratio(match, match + miss)}
        out["rejected"] = sum(n for (_, s), n in counts.items() if s == "rejected")
        verdicts, statuses = Counter(), Counter()
        for (verdict, status), n in counts.items():
            verdicts[verdict] += n
            statuses[status] += n
        out["verdicts"], out["statuses"] = dict(verdicts), dict(statuses)
        return out

    events = len(rows)
    with_any = sum(1 for r in rows
                   if any(a["status"] != "rejected" for a in r["assertions"]))
    return {"events": events,
            "events_with_an_assertion": with_any,
            "coverage": ratio(with_any, events),
            "family_decisions": dict(Counter(r["family"] for r in rows)),
            "unmatched_token_rate": ratio(sum(len(r["unmatched_tokens"]) for r in rows),
                                          sum(r["token_count"] for r in rows)),
            "overall": block(overall),
            "by_attribute": {a: block(c) for a, c in sorted(
                by_attribute.items(), key=lambda kv: -sum(kv[1].values()))}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--family")
    parser.add_argument("--gold")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    cfg = load_config(args.family)
    family = cfg["family_name"]
    started = time.perf_counter()
    products = load_products(cfg, args.catalog)
    events = load_events(cfg, args.log)
    gold_queries = load_gold_queries(cfg, args.gold)
    holdout = cfg["synonyms"]["holdout_pct"]
    print("catalog products %d | log events %d | distinct queries %d"
          % (len(products), len(events), len({q.lower() for q, _ in events})))

    cache, rows = {}, []
    for query, sku in events:
        key = query.lower()
        if key not in cache:
            cache[key] = extract_hybrid.extract(query)
            if len(cache) % 100 == 0:
                print("  extracted %d distinct queries" % len(cache))
        result = cache[key]
        product = products.get(sku) if sku else None
        rows.append({
            "query": query, "sku": sku, "family": result["family"].get("name"),
            "in_gold": key in gold_queries,
            "synonym_holdout": log_query_split(query, holdout),
            "token_count": len(query.split()),
            "unmatched_tokens": result["unmatched_tokens"],
            "assertions": [scored(a, product, family) for a in result["assertions"]]})

    unseen = [r for r in rows if not r["in_gold"] and r["synonym_holdout"]]
    report = {"family": family, "log": str(Path(args.log).resolve()),
              "catalog": str(Path(args.catalog).resolve()),
              "seconds": round(time.perf_counter() - started, 1),
              "all_events": summarise(rows),
              "unseen_events": summarise(unseen) if unseen else None}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "score.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "events.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")

    for scope in ("all_events", "unseen_events"):
        summary = report[scope]
        if not summary:
            continue
        o = summary["overall"]
        print("\n%s: %d events, coverage %s, precision %s (accepted only %s)"
              % (scope, summary["events"], summary["coverage"],
                 o["all"]["precision"], o["accepted"]["precision"]))
        print("  %-34s %6s %6s %6s %9s %9s" % ("attribute", "n", "match", "miss",
                                               "precision", "accepted"))
        for attribute, b in summary["by_attribute"].items():
            print("  %-34s %6d %6d %6d %9s %9s"
                  % (attribute[:34], b["assertions"], b["all"]["match"],
                     b["all"]["mismatch"], b["all"]["precision"],
                     b["accepted"]["precision"]))
    print("\nwrote %s" % out.resolve())


if __name__ == "__main__":
    main()
