import json
import re
import sys

import openpyxl

from .train import ROOT, cli_family, derived_path, load_config, load_dictionary

FILE = "value_rules.json"


def _rows(book, sheet):
    return [[str(c).strip() if c is not None else "" for c in row]
            for row in book[sheet].iter_rows(values_only=True)
            if row and any(c is not None and str(c).strip() for c in row)]


def build(cfg):
    rules = {"maps": {}, "allowed": {}}
    settings = cfg.get("value_rules")
    if settings:
        dictionary = load_dictionary(cfg)
        book = openpyxl.load_workbook((ROOT / settings["path"]).resolve(),
                                      read_only=True, data_only=True)
        for sheet in settings["sheets"]:
            rows = _rows(book, sheet["name"])
            if sheet["shape"] == "value_map":
                attribute = dictionary.get(sheet["attribute"], sheet["attribute"])
                rules["maps"][attribute] = {code: label for code, label, *_ in rows}
            elif sheet["shape"] == "allowed_values":
                for name, values, *_ in rows[1:]:
                    attribute = dictionary.get(name, name)
                    rules["allowed"][attribute] = [v.strip() for v in values.split(";")
                                                   if v.strip()]
        book.close()
    path = derived_path(cfg, FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rules, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return rules


def load(cfg):
    path = derived_path(cfg, FILE)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"maps": {}, "allowed": {}}


def size_code(text):
    words = re.findall(r"\d+|[a-z]+", str(text).lower())
    code = ""
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        if word.isdigit():
            if not following.startswith("x"):
                return None
            code += "X" * (int(word) - 1)
        elif re.fullmatch(r"x+[lsm]?|[lsm]", word):
            code += word.upper()
        else:
            code += "X" if word == "extra" else word[0].upper()
    return code or None


class Normalizer:
    def __init__(self, rules):
        self.maps = rules["maps"]
        self.allowed = rules["allowed"]
        self.surfaces = {}
        for attribute, codes in self.maps.items():
            table = self.surfaces.setdefault(attribute, {})
            for code, label in codes.items():
                for surface in [code, label] + re.split(r"\s+or\s+", label, flags=re.I):
                    table.setdefault(_key(surface), code)
                    number = re.fullmatch(r"size\s+(\S+)", surface.strip(), flags=re.I)
                    if number:
                        table.setdefault(_key(number.group(1)), code)

    def normalize(self, attribute, value):
        table = self.surfaces.get(attribute)
        if not table:
            return None
        code = table.get(_key(value))
        if code is None:
            initials = size_code(value)
            code = initials if initials in self.maps[attribute] else None
        return (code, self.maps[attribute][code]) if code else None

    def allowed_value(self, attribute, value):
        values = self.allowed.get(attribute)
        if values is None:
            return None
        return next((v for v in values if _key(v) == _key(value)), False)

    def partial(self, words):
        words = set(words)
        found = []
        for attribute, values in self.allowed.items():
            hits = [v for v in values if words < set(_key(v).split())]
            if hits:
                found.append((attribute, hits))
        return found


def _key(text):
    return " ".join(re.findall(r"[a-z0-9.]+", str(text).lower()))


if __name__ == "__main__":
    families, args = cli_family(sys.argv[1:])
    if args[:1] != ["build"]:
        raise SystemExit("usage: python -m app.extractor.value_rules build "
                         "[--family NAME | --all]")
    for name in families:
        rules = build(load_config(name))
        print("%-10s %d mapped attribute(s), %d restricted attribute(s)"
              % (name, len(rules["maps"]), len(rules["allowed"])))
