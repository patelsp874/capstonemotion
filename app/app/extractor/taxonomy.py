import json
import re
import sys
import threading
from collections import defaultdict

import openpyxl
from spacy.lang.en.stop_words import STOP_WORDS

from .family import tokenize
from .train import ROOT, family_names, load_config

SEPARATOR = ">"


def _words(text):
    return [w for w in tokenize(text) if w not in STOP_WORDS]


def build(cfg=None):
    cfg = cfg or load_config()
    settings = cfg["taxonomy"]
    book = openpyxl.load_workbook((ROOT / settings["source"]).resolve(),
                                  read_only=True, data_only=True)
    rows = book.worksheets[0].iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    column = header.index(settings["path_column"])
    paths = sorted({str(row[column]).strip() for row in rows
                    if column < len(row) and row[column] and str(row[column]).strip()})
    book.close()
    out = ROOT / settings["profile_path"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"paths": paths}, indent=1) + "\n", encoding="utf-8")
    return paths


class Taxonomy:
    def __init__(self, paths, settings):
        self.paths = [tuple(p.split(SEPARATOR)) for p in paths]
        self.known = set(self.paths)
        self.confident = settings["head_min_share"]
        by_name, by_head = defaultdict(list), defaultdict(list)
        for path in self.paths:
            words = _words(path[-1])
            if words:
                by_name[tuple(words)].append(path)
                by_head[words[-1]].append(path)
        place = lambda found: self._place(found, settings["descend_min_share"],
                                          settings["max_alternatives"])
        self.names = {words: place(found) for words, found in by_name.items() if len(words) > 1}
        self.heads = {head: place(found) for head, found in by_head.items()}
        self.longest = max((len(w) for w in self.names), default=0)

    @staticmethod
    def _place(paths, descend, limit):
        if len(paths) == 1:
            return paths[0], 1.0, []
        counts = defaultdict(int)
        for path in paths:
            counts[path[:1]] += 1
        best = max(counts, key=lambda prefix: (counts[prefix], prefix))
        while True:
            inside = [p for p in paths if p[:len(best)] == best and len(p) > len(best)]
            children = defaultdict(int)
            for path in inside:
                children[path[:len(best) + 1]] += 1
            held = sum(1 for p in paths if p[:len(best)] == best)
            if not children:
                break
            child = max(children, key=lambda prefix: (children[prefix], prefix))
            if children[child] / held < descend:
                break
            best = child
        held = [p for p in paths if p[:len(best)] == best]
        others = sorted((p for p in paths if p[:len(best)] != best), key=lambda p: (len(p), p))
        return best, len(held) / len(paths), [list(p) for p in others[:limit]]

    def mentions(self, query):
        words = []
        for match in _word_spans(query):
            for word in _words(match[0]):
                words.append((word, match[1], match[2]))
        found, used = [], set()
        for width in range(min(self.longest, len(words)), 0, -1):
            for start in range(len(words) - width + 1):
                if used & set(range(start, start + width)):
                    continue
                placed = self.names.get(tuple(w for w, _, _ in words[start:start + width]))
                if placed:
                    found.append(self._mention(query, words[start:start + width], placed,
                                               "name"))
                    used.update(range(start, start + width))
        for index, (word, _, _) in enumerate(words):
            if index not in used and word in self.heads:
                found.append(self._mention(query, words[index:index + 1], self.heads[word],
                                           "head"))
        return sorted(found, key=lambda m: m["span"])

    def _mention(self, query, words, placed, how):
        path, share, alternatives = placed
        start, end = words[0][1], words[-1][2]
        return {"text": query[start:end], "span": [start, end], "path": list(path),
                "how": how, "share": round(share, 2), "confident": share >= self.confident,
                "alternatives": alternatives}


def _word_spans(query):
    return [(m.group(), m.start(), m.end()) for m in re.finditer(r"\S+", query)]


def common_ancestor(paths):
    out = []
    for parts in zip(*paths):
        if len(set(parts)) != 1:
            break
        out.append(parts[0])
    return out


def relation(mentioned, node):
    mentioned, node = list(mentioned), list(node)
    if mentioned == node:
        return "same"
    if node[:len(mentioned)] == mentioned:
        return "broader"
    if mentioned[:len(node)] == node:
        return "narrower"
    if len(node) > 1 and mentioned[:len(node) - 1] == node[:-1]:
        return "sibling"
    return None


def family_node(family):
    cfg = load_config(family)
    node = cfg.get("taxonomy_node")
    return node.split(SEPARATOR) if node else None


_LOADED = {}
_LOCK = threading.Lock()


def load(cfg=None):
    cfg = cfg or load_config()
    settings = cfg.get("taxonomy")
    if not settings:
        return None
    path = ROOT / settings["profile_path"]
    if path not in _LOADED:
        with _LOCK:
            if path not in _LOADED:
                paths = json.loads(path.read_text(encoding="utf-8"))["paths"] if path.exists() else None
                _LOADED[path] = Taxonomy(paths, settings) if paths else None
    return _LOADED[path]


def check_family_nodes():
    taxonomy = load()
    missing = [(name, family_node(name)) for name in family_names()
               if family_node(name) and tuple(family_node(name)) not in taxonomy.known]
    return missing


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        print("%d categories" % len(build()))
        _LOADED.clear()
        for name, node in check_family_nodes():
            print("WARNING: %s taxonomy_node %r is not in the taxonomy" % (name, SEPARATOR.join(node)))
    elif len(sys.argv) > 1:
        print(json.dumps(load().mentions(" ".join(sys.argv[1:])), indent=2))
    else:
        raise SystemExit("usage: python -m app.extractor.taxonomy build | "
                         "python -m app.extractor.taxonomy \"<query>\"")
