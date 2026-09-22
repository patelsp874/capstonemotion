"""Decide which product family a query belongs to, before any attribute is asserted.

A word is evidence for a family in proportion to how much of that family it covers and
how little of every other family it covers. Both facts are counted from the catalogs
themselves, so adding a family is a config entry and a rebuild, never a word list.

With a single family configured every attested word is trivially specific to it, so the
decision degrades to whether the query names anything the catalog knows at all. The
discrimination only becomes real once a second catalog is listed in config["families"].
"""
import json
import re
from collections import Counter, defaultdict

import openpyxl

from .train import ROOT, load_config

TOKEN = re.compile(r"[a-z][a-z-]{1,}")
PROFILE_PATH = "derived/families.json"


def tokenize(text):
    """Plurals fold onto the singular so a row cannot be counted twice for one word."""
    return [w[:-1] if w.endswith("s") and not w.endswith("ss") else w
            for w in TOKEN.findall(str(text).lower())]


def _columns(header, cfg, family):
    wanted = set(family.get("text_columns", cfg["text_columns"]))
    return [i for i, h in enumerate(header) if h in wanted]


def _scan(path, cfg, family):
    """Document frequency of every word over the family's products."""
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = book[family.get("sheet", cfg["sheets"][0]["name"])]
    rows = sheet.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    columns = _columns(header, cfg, family)
    attributes = [i for i, h in enumerate(header)
                  if h and i not in columns and h not in set(cfg["ignored_columns"])]
    nulls = set(cfg["null_values"])

    frequency, products = Counter(), 0
    for row in rows:
        if row is None or all(c is None for c in row):
            continue
        products += 1
        words = set()
        for i in columns + attributes:
            value = row[i] if i < len(row) else None
            if value is None or str(value).strip() in nulls:
                continue
            words.update(tokenize(value))
        frequency.update(words)
    book.close()
    return frequency, products


def build(cfg=None):
    cfg = cfg or load_config()
    profiles = {}
    for family in cfg["families"]:
        path = (ROOT / family["path"]).resolve()
        frequency, products = _scan(path, cfg, family)
        floor = cfg["family"]["min_document_frequency"]
        profiles[family["name"]] = {
            "products": products,
            "tokens": {w: c for w, c in frequency.items() if c >= floor}}
    out = ROOT / PROFILE_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(profiles, indent=1, sort_keys=True))
    return profiles


def load(cfg=None):
    cfg = cfg or load_config()
    path = ROOT / PROFILE_PATH
    if not path.exists():
        raise SystemExit("no family profiles; run: python src/family.py build")
    return json.loads(path.read_text())


def _prevalence(profiles):
    return {name: {w: c / profile["products"] for w, c in profile["tokens"].items()}
            for name, profile in profiles.items()}


def classify(query, profiles=None, cfg=None):
    """Winning family, its share of the total evidence, and the words that carried it.

    A word votes for a family in proportion to how much of that word's total catalog
    presence is that family's, and its vote is weighted by how much of the family it
    covers. A word spread evenly across families splits its vote and decides nothing; a
    word covering most of one catalog and none of another decides on its own. The floor
    keeps a rare but perfectly specific word from being silenced by common ones.
    """
    cfg = cfg or load_config()
    profiles = profiles or load(cfg)
    prevalence = _prevalence(profiles)
    words = tokenize(query)

    scores, carried = defaultdict(float), defaultdict(list)
    for word in words:
        spread = sum(table.get(word, 0.0) for table in prevalence.values())
        if not spread:
            continue
        for name, table in prevalence.items():
            share = table.get(word, 0.0)
            if not share:
                continue
            specificity = share / spread
            weight = specificity * (cfg["family"]["word_floor"] + share)
            scores[name] += weight
            carried[name].append((word, share, specificity, weight))

    if not scores:
        return {"family": None, "candidate": None, "confidence": 0.0, "in_family": False,
                "scores": {}, "evidence": ["no word in the query appears in any catalog"]}

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    name, best = ranked[0]
    confidence = best / sum(scores.values())
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    decided = (confidence >= cfg["family"]["min_confidence"]
               and best >= cfg["family"]["min_evidence"]
               and best - runner_up >= cfg["family"]["min_margin"])

    top = sorted(carried[name], key=lambda c: -c[3])[:3]
    evidence = ["'%s' is %.0f%% %s and covers %.0f%% of that catalog"
                % (word, specificity * 100, name, share * 100)
                for word, share, specificity, _ in top]
    if len(ranked) > 1:
        evidence.append("next best family %s scored %.2f against %.2f"
                        % (ranked[1][0], runner_up, best))
    return {"family": name if decided else None, "candidate": name,
            "confidence": round(confidence, 4), "in_family": decided,
            "scores": {k: round(v, 4) for k, v in ranked}, "evidence": evidence}

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        for name, profile in build().items():
            print("%-12s %6d products  %5d words"
                  % (name, profile["products"], len(profile["tokens"])))
    elif len(sys.argv) > 1:
        print(json.dumps(classify(" ".join(sys.argv[1:])), indent=2))
    else:
        raise SystemExit('usage: python src/family.py build | python src/family.py "<query>"')
