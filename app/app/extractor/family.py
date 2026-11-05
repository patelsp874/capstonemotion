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
import threading
from collections import Counter, defaultdict

import openpyxl
from spacy.lang.en.stop_words import STOP_WORDS

from .train import ROOT, family_names, load_config

TOKEN = re.compile(r"[a-z][a-z-]{1,}")


def tokenize(text):
    """Plurals fold onto the singular so a row cannot be counted twice for one word."""
    return [w[:-1] if w.endswith("s") and not w.endswith("ss") else w
            for w in TOKEN.findall(str(text).lower())]


def _scan(cfg):
    """Document frequency of every word over the family's products."""
    book = openpyxl.load_workbook((ROOT / cfg["data_path"]).resolve(),
                                  read_only=True, data_only=True)
    skip = set(cfg["ignored_columns"]) | {cfg["id_column"]}
    nulls = set(cfg["null_values"])
    frequency, products = Counter(), 0
    for sheet in cfg["sheets"]:
        rows = book[sheet["name"]].iter_rows(values_only=True,
                                             min_row=sheet["header_row"])
        header = [str(h).strip() if h is not None else "" for h in next(rows)]
        columns = [i for i, h in enumerate(header) if h and h not in skip]
        for row in rows:
            if row is None or all(c is None for c in row):
                continue
            products += 1
            words = set()
            for i in columns:
                value = row[i] if i < len(row) else None
                if value is None or str(value).strip() in nulls:
                    continue
                words.update(tokenize(value))
            frequency.update(words)
    book.close()
    return frequency, products


def _profile_path(cfg):
    return ROOT / cfg["family"]["profile_path"]


def build(cfg=None):
    cfg = cfg or load_config()
    profiles = {}
    for name in family_names():
        frequency, products = _scan(load_config(name))
        floor = cfg["family"]["min_document_frequency"]
        profiles[name] = {"products": products,
                          "tokens": {w: c for w, c in frequency.items() if c >= floor}}
    out = _profile_path(cfg)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(profiles, indent=1, sort_keys=True), encoding="utf-8")
    return profiles


_LOADED = {}
_LOCK = threading.Lock()


def load(cfg=None):
    cfg = cfg or load_config()
    path = _profile_path(cfg)
    if path not in _LOADED:
        if not path.exists():
            raise FileNotFoundError(
                "no family profiles; run: python -m app.extractor.family build")
        with _LOCK:
            _LOADED.setdefault(path, json.loads(path.read_text(encoding="utf-8")))
    return _LOADED[path]


def _not_evidence(cfg):
    language = cfg["language"]
    return set(tokenize(" ".join(language["negators"] + language["operator_words"]
                                 + list(language["unit_spellings"]) + sorted(STOP_WORDS))))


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
    ignored = _not_evidence(cfg)
    words = [w for w in tokenize(query) if w not in ignored]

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
        raise SystemExit('usage: python -m app.extractor.family build | '
                         'python -m app.extractor.family "<query>"')
