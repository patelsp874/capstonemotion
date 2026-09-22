"""Combine the trained model with the catalog rules.

The model decides WHICH attribute a span is; the catalog supplies the normalized value,
the count evidence, the operators and typo repair. Spans the model does not claim fall
back to the catalog path entirely.
"""
import json, sys

from . import brand as brand_module
from . import extract as rules
from . import extract_ner as model
from .train import canon, load_config

CFG = load_config()
LOAD_SECONDS = rules.LOAD_SECONDS + model.LOAD_SECONDS


def model_available():
    return model.available()

# Read off the catalog, not listed here: a label with no column behind it cannot be an
# attribute assertion, whatever the annotations call it. Taken from the artifact's column
# list rather than its learned forms, because a boolean column contributes no form.
ATTRIBUTE_LABELS = set(rules.MODEL["attributes"])
SYNONYMS = rules.MODEL["synonyms"]

BRAND_VOCABULARY = brand_module.load(CFG)
BRAND_ROLE = CFG["brand"]["token_type"]
BRAND_ATTRIBUTE = CFG["brand"]["attribute"]
_brand_enabled = CFG["brand"]["enabled"]


def set_brand_resolution(enabled):
    global _brand_enabled
    _brand_enabled = bool(enabled)


def _status(confidence, repaired=False, uncatalogued=False):
    """A corrected span, or one the catalog cannot vouch for, never reaches accepted."""
    band = ("accepted" if confidence >= CFG["accept_threshold"]
            else "needs_review" if confidence >= CFG["review_threshold"] else "rejected")
    return "needs_review" if band == "accepted" and (repaired or uncatalogued) else band


def _lookup_key(text):
    return rules.key_of(rules.NLP(text))


def _catalog_entry(text, attribute):
    """(key, display value, train rows, was_repaired) for this text under this attribute."""
    key = _lookup_key(text)
    entry = rules._entry_for(key)
    if entry and attribute in entry["attrs"]:
        return key, entry["display"], entry["attrs"][attribute], False
    repair = rules._fuzzy_lookup(key, key.count(" ") + 1)
    if repair:
        repaired = rules.FORMS[repair[0]]
        if attribute in repaired["attrs"]:
            return repair[0], repaired["display"], repaired["attrs"][attribute], True
    return key, None, 0, False


def _reaches_the_catalog(text):
    key = _lookup_key(text)
    return key in rules.FORMS or rules._fuzzy_lookup(key, key.count(" ") + 1) is not None


def _assertion(span, attribute, value, confidence, evidence, status, source, key=None):
    """A quantity carries its magnitude and unit, as the rules path does: downstream
    matching needs both the bare and the unit-bearing reading of '5 mil'."""
    candidate = {"attribute": attribute, "value": value, "confidence": confidence,
                 "evidence": evidence}
    quantity = rules.quantity_of(key) if key else None
    if quantity and quantity[2]:
        candidate["value"] = round(quantity[3], 6)
        candidate["unit"] = quantity[2]
    return {"span": [span.start_char, span.end_char], "text": span.text, "op": "eq",
            "_tokens": (span.start, span.end), "status": status, "source": source,
            "candidates": [candidate]}


def _brand_assertion(span, confidence):
    """None when the span is better handled elsewhere, or is not resolvable at all.

    A word the catalog can still reach is not an unknown brand: 'jeresey' is a misspelled
    knit material, and asserting it verbatim was the largest single error on both years
    of the search log.
    """
    fallback = CFG["brand"]["surface_fallback"] and not _reaches_the_catalog(span.text)
    name, how = brand_module.resolve(BRAND_VOCABULARY, span.text, fallback)
    if name is None:
        return None
    from_vocabulary = how == "vocabulary"
    evidence = ["model identified a brand (confidence %.2f)" % confidence,
                "resolved from the learned brand vocabulary" if from_vocabulary
                else "not in the brand vocabulary; returned as typed"]
    return _assertion(span, BRAND_ATTRIBUTE, name, confidence, evidence,
                      _status(confidence, uncatalogued=not from_vocabulary), "brand")


def _attribute_assertion(span, text, attribute, confidence):
    key, value, count, repaired = _catalog_entry(text, attribute)
    evidence = ["model predicted %s (confidence %.2f)" % (attribute, confidence)]
    if count:
        evidence.append("'%s' under %s in %s train rows" % (key, attribute, format(count, ",")))
        if repaired:
            evidence.insert(1, "fuzzy match: query '%s' read as '%s'" % (text, key))
    else:
        learned = SYNONYMS.get("%s|%s" % (canon(text), attribute))
        if learned:
            value = learned
            evidence.append("search log: shoppers who searched '%s' bought products "
                            "whose %s is '%s'" % (text, attribute, learned))
        else:
            evidence.append("value not in the catalog under %s" % attribute)
    return _assertion(span, rules.DICT.get(attribute, attribute),
                      value if value is not None else span.text, confidence, evidence,
                      _status(confidence, repaired=repaired, uncatalogued=value is None),
                      "model", key=key)


def _skip(span, taken):
    """Operator words, punctuation, and tokens another assertion already owns."""
    if set(range(span.start, span.end)) & taken:
        return True
    if all(t.is_punct for t in span):
        return True
    return all(t.lower_ in rules.OPERATOR_WORDS or rules._is_negator(t) for t in span)


def _model_pass(doc, query, taken):
    assertions, roles = [], []
    for prediction in model.predict(query):
        span = doc.char_span(*prediction["span"], alignment_mode="expand")
        if span is None or _skip(span, taken):
            continue
        confidence = prediction["confidence"]
        attribute = rules.DICT.get(prediction["attribute"], prediction["attribute"])

        if attribute in ATTRIBUTE_LABELS:
            assertions.append(_attribute_assertion(span, prediction["text"], attribute,
                                                   confidence))
        elif _brand_enabled and attribute == BRAND_ROLE:
            brand = _brand_assertion(span, confidence)
            if brand is None:
                continue
            assertions.append(brand)
        else:
            roles.append({"span": [span.start_char, span.end_char], "text": span.text,
                          "role": attribute, "confidence": confidence})
        taken.update(range(span.start, span.end))
    return assertions, roles


def _catalog_pass(doc, rule_assertions, taken):
    """Uncertain catalog spans stay as needs_review rather than being dropped: that is
    how a misspelled token still reaches the caller."""
    found = []
    for assertion in rule_assertions:
        span = doc.char_span(*assertion["span"], alignment_mode="expand")
        if span is None or set(range(span.start, span.end)) & taken:
            continue
        found.append(dict(assertion, source="rules", _tokens=(span.start, span.end)))
        taken.update(range(span.start, span.end))
    return found


def _apply_operators(doc, assertions):
    """The annotations carry no operators, so only the catalog layer can supply them."""
    ordered = []
    for assertion in assertions:
        start, end = assertion["_tokens"]
        key = rules.key_of(doc[start:end])
        ordered.append((start, end, bool(rules.quantity_of(key)), key))
    negated = rules._negation_scope(doc, ordered)
    for assertion in assertions:
        start, end = assertion.pop("_tokens")
        operator = rules._op_for(doc, doc[start:end])
        assertion["op"] = "ne" if operator == "eq" and start in negated else operator


def extract(query):
    doc = rules.NLP(query)
    rules._repair_unit_norms(doc)
    taken = set()

    assertions, roles = _model_pass(doc, query, taken)
    assertions += _catalog_pass(doc, rules.extract(query)["assertions"], taken)
    assertions.sort(key=lambda a: a["span"])

    _apply_operators(doc, assertions)

    roles.sort(key=lambda role: role["span"])
    return {"query": query, "engine": "hybrid" if model.available() else "rules",
            "assertions": assertions, "roles": roles,
            "unmatched_tokens": [t.text for t in doc
                                 if t.i not in taken and not t.is_punct and not t.is_space
                                 and t.lower_ not in rules.OPERATOR_WORDS
                                 and not rules._is_negator(t)]}


if __name__ == "__main__":
    if "--no-brand" in sys.argv:
        sys.argv.remove("--no-brand")
        set_brand_resolution(False)
    if len(sys.argv) < 2:
        sys.exit('usage: python -m app.extractor.extract_hybrid "small non nitrile gloves blue"')
    print(json.dumps(extract(" ".join(sys.argv[1:])), indent=2))
