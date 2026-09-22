"""Extract attribute assertions from a free-text query. spaCy PhraseMatcher over the artifact."""
import json, math, re, sys, time

from .train import (ARTIFACT, UNIT_ALIAS, _canonicalize, key_of, load_config,
                   load_dictionary, make_nlp, quantity_of)

try:
    from rapidfuzz import process
    from rapidfuzz.distance import OSA
except ModuleNotFoundError as exc:
    raise SystemExit("Missing dependency: %s\nRun: ./.venv/bin/pip install -r requirements.txt"
                     % exc.name) from None
from spacy.matcher import PhraseMatcher
from spacy.util import filter_spans

if not ARTIFACT.exists():
    raise SystemExit("No model artifact at %s\nTrain one first:\n"
                     "    ./.venv/bin/python src/train.py" % ARTIFACT)

_T0 = time.perf_counter()
CFG = load_config()
DICT = load_dictionary(CFG)
MODEL = json.loads(ARTIFACT.read_text())
FORMS, CUES, UNIT_MAP, RANGES = MODEL["forms"], MODEL["cues"], MODEL["units"], MODEL["ranges"]
NLP = make_nlp()

MATCHER = PhraseMatcher(NLP.vocab, attr="NORM")
MATCHER.add("FORM", [_canonicalize(NLP.tokenizer(k)) for k in FORMS])
# Fuzzy pools bucketed by token count: a typo preserves word count far more often
# than it preserves spelling, so this keeps each candidate set small and relevant.
POOL_BY_WIDTH = {}
for _key in FORMS:
    POOL_BY_WIDTH.setdefault(_key.count(" ") + 1, []).append(_key)
UNIT_SURFACES = sorted(UNIT_ALIAS)
# Only repair toward units long enough that a single edit is real evidence; 'ea', 'ct'
# and bare size letters are ordinary tokens in this domain, not misspelled units.
REPAIRABLE_UNITS = [u for u in UNIT_SURFACES if len(u) >= 3]
UNIT_OWNERS = {}
for _attr, _units in UNIT_MAP.items():
    for _unit in _units:
        UNIT_OWNERS.setdefault(_unit, set()).add(_attr)
LOAD_SECONDS = time.perf_counter() - _T0

# Matched against lemmas as well as surface forms, so "doesn't" ("n't" -> "not") and
# "excludes" ("exclude") are covered without listing every inflection.
# The words that mark an operator rather than a value. Vocabulary lives in config so it
# can be extended without touching the logic that uses it; the inversion table below is
# logic, not vocabulary, and stays here.
LANGUAGE = CFG["language"]
NEGATORS = set(LANGUAGE["negators"])
OPERATOR_WORDS = NEGATORS | set(LANGUAGE["operator_words"])
COMPARATORS = [(pattern, op) for pattern, op in LANGUAGE["comparators"]]
INVERTED = {"gt": "le", "lt": "ge", "ge": "lt", "le": "gt"}

def _is_negator(token):
    return token.lower_ in NEGATORS or token.lemma_.lower() in NEGATORS


# Words a negation can reach across: "doesn't HAVE nitrile", "no nitrile OR latex".
# A content word cannot be crossed, or the negation would run past its phrase.
FILLER_POS = {"VERB", "AUX", "ADP", "CCONJ", "DET", "PART", "PRON", "SCONJ"}


def _is_filler(token):
    return (token.is_space or token.text in {"-", ",", "/", "&"} or token.is_stop
            or token.pos_ in FILLER_POS or token.lower_ in OPERATOR_WORDS)


def _total(key):
    return sum(FORMS[key]["attrs"].values()) if key in FORMS else 0


def _continues_phrase(joined, *parts):
    """Do these adjacent spans read as one learned value?

    Measured against the weaker constituent: 'foam nitrile' (265 rows) genuinely
    competes with 'foam' (260), while 'nitrile glove' (5) does not compete with
    'glove' (404) and must not drag the glove into the negation.
    """
    weakest = min((_total(p) for p in parts if _total(p)), default=0)
    return _total(joined) >= max(1, weakest * CFG["phrase_min_share"])


def _negation_scope(doc, ordered):
    """Span starts that a negator governs.

    A negator governs ONE value. It extends past the first span only with evidence:
    the spans continue a known multi-word form ('no foam nitrile'), or they are
    coordinated with it ('no nitrile or latex'). Without that it must stop, or
    'non nitrile gloves blue' would negate the gloves and the colour too.
    """
    negated = set()
    for token in doc:
        if not _is_negator(token):
            continue
        cursor, phrase_start, previous_key = token.i + 1, None, None
        for start, end, is_quantity, key in ordered:
            if start < cursor:
                continue
            gap = [t for t in doc[cursor:start] if not t.is_space and t.text != "-"]
            if any(not _is_filler(t) for t in gap):
                break               # a content word ends the scope
            if phrase_start is None:
                negated.add(start)
                phrase_start, cursor, previous_key = start, end, key
                continue
            if is_quantity:
                break               # 'no nitrile 15 gauge' does not negate the spec
            coordinated = any(t.lower_ in {"or", "and", "nor"} or t.text in {",", "/"}
                              for t in gap)
            joined = " ".join(t.norm_ for t in doc[phrase_start:end] if not t.is_space)
            if not (coordinated or _continues_phrase(joined, previous_key, key)):
                break
            negated.add(start)
            cursor, previous_key = end, key
    return negated


SCORING = CFG["scoring"]


def _support(total):
    """Confidence ceiling: how much evidence stands behind a form at all."""
    saturation = math.log10(SCORING["evidence_saturates_at"])
    reached = min(1.0, math.log10(1 + total) / saturation)
    return min(SCORING["confidence_ceiling"],
               SCORING["confidence_floor"] + SCORING["confidence_span"] * reached)


def _op_for(doc, span):
    """Comparator / negation / range operator governing this span."""
    # Punctuation is filtered out: 'non-latex' must still read as a negation.
    before = [t for t in doc[max(0, span.start - 4):span.start]
              if not t.is_space and not t.is_punct]
    if span.start and doc[span.start - 1].text == "-" and span.start > 1 \
            and doc[span.start - 2].like_num:
        return "between"
    if span.end < len(doc) - 1 and doc[span.end].text == "-" and doc[span.end + 1].like_num:
        return "between"
    if before and _is_negator(before[-1]):
        return "ne"
    if [t.lower_ for t in before[-2:]] == ["free", "of"]:
        return "ne"
    after = doc[span.end:span.end + 2]
    if after and (after[0].lower_ == "free"
                  or (after[0].text == "-" and len(after) > 1 and after[1].lower_ == "free")):
        return "ne"
    window = " ".join(t.lower_ for t in before[-3:])
    for pattern, op in COMPARATORS:
        found = re.search(pattern, window)
        if not found:
            continue
        # Only a negator directly in front of the comparator inverts it. 'no more than'
        # is lte; in 'without latex over 15 gauge' the negator governs the latex, and
        # inverting there hands the shopper the complement of what they asked for.
        preceding = window[:found.start()].split()
        return INVERTED[op] if preceding and preceding[-1] in NEGATORS else op
    return "eq"


def _entry_for(key):
    """Form entry, merging the bare-number reading: cells write '15', prose writes '15 Gauge'."""
    entry = FORMS.get(key)
    bare = key.split(" ")[0] if quantity_of(key) and " " in key else None
    if bare and bare in FORMS:
        merged = dict(FORMS[bare]["attrs"])
        for attr, count in (entry or {"attrs": {}})["attrs"].items():
            merged[attr] = merged.get(attr, 0) + count
        return {"attrs": merged, "display": (entry or FORMS[bare])["display"]}
    return entry


def _typo_line(typo, key):
    """An edit count is stated only for a true lexicon typo; a repaired unit also differs
    by the alias rewrite, which would make the number misleading."""
    edits = OSA.distance(typo.lower(), key)
    counted = " (%d edit%s)" % (edits, "" if edits == 1 else "s")
    return "fuzzy match: query '%s' read as '%s'%s" % (
        typo, key, counted if edits <= CFG["fuzzy_max_edits"] else "")


def _cue_weight(attribute, lemmas):
    cue = next((c for c in CUES.get(attribute, ()) if c in lemmas), None)
    if not cue:
        return 1.0, None
    return SCORING["cue_word_boost"], "cue word '%s' in query" % cue


def _unit_weight(attribute, quantity):
    if not (quantity and quantity[2]):
        return 1.0, None
    owners = UNIT_OWNERS.get(quantity[2], set())
    if attribute not in owners:
        return 1.0, None
    sole = len(owners) == 1
    boost = SCORING["sole_unit_owner_boost"] if sole else SCORING["shared_unit_owner_boost"]
    return boost, "unit '%s' used %sby %s" % (quantity[2], "only " if sole else "", attribute)


def _range_weight(attribute, quantity):
    bounds = RANGES.get("%s|%s" % (attribute, quantity[1])) if quantity else None
    if not bounds:
        return 1.0, None
    low, high = bounds
    inside = low <= quantity[0] <= high
    boost = SCORING["in_range_boost"] if inside else SCORING["out_of_range_penalty"]
    return boost, "%g is %s observed range %g-%g" % (
        quantity[0], "within" if inside else "outside", low, high)


def _weigh(attribute, count, total, quantity, lemmas, key, typo):
    evidence = ["'%s' under %s in %s train rows" % (key, attribute, format(count, ","))]
    if typo:
        evidence.insert(0, _typo_line(typo, key))
    weight = count / total
    for boost, line in (_cue_weight(attribute, lemmas),
                        _unit_weight(attribute, quantity),
                        _range_weight(attribute, quantity)):
        weight *= boost
        if line:
            evidence.append(line)
    return weight, evidence


def _candidate(attribute, confidence, entry, quantity, evidence):
    candidate = {"attribute": DICT.get(attribute, attribute), "value": entry["display"],
                 "confidence": confidence, "evidence": evidence}
    if quantity and quantity[2]:
        candidate["value"] = round(quantity[3], 6)
        candidate["unit"] = quantity[2]
    return candidate


def _score(key, entry, lemmas, penalty=1.0, typo=None):
    """Rank the attributes that claim this form, with evidence for each."""
    total = sum(entry["attrs"].values())
    quantity = quantity_of(key)
    scored = [(*_weigh(attribute, count, total, quantity, lemmas, key, typo), attribute)
              for attribute, count in entry["attrs"].items()]
    mass = sum(weight for weight, _, _ in scored) or 1.0
    ceiling = _support(total) * penalty
    ranked = sorted(scored, key=lambda s: (-s[0], s[2]))
    return [_candidate(attribute, round(weight / mass * ceiling, 2), entry, quantity, evidence)
            for weight, evidence, attribute in ranked][: CFG["top_k"]]


def _edit_budget(text):
    """Allowed edits, scaled by length: one typo in 'beige' is a bigger share than in
    'polyurethane', so a flat similarity ratio under-corrects exactly the short words."""
    n = len(text.replace(" ", ""))
    if n < CFG["fuzzy_min_length"]:
        return 0
    allowed = SCORING["edit_budget_beyond"]
    for limit, edits in SCORING["edit_budget_bands"]:
        if n <= limit:
            allowed = edits
            break
    return min(CFG["fuzzy_max_edits"], allowed)


def _repair_unit_norms(doc):
    """'15 guage' -> norms '15 ga', in place, before matching.

    Misspelled units sit outside the learned lexicon, so the lexicon fuzzy pass can
    never reach them; repairing the norm lets PhraseMatcher find the form natively.
    """
    repaired = set()
    for token in doc[1:]:
        previous = doc[token.i - 1]
        if not previous.like_num or token.norm_ in UNIT_ALIAS or not token.is_alpha:
            continue
        if len(token.norm_) < 3 or token.norm_ in FORMS:
            continue
        hit = process.extractOne(token.norm_, REPAIRABLE_UNITS, scorer=OSA.distance,
                                 score_cutoff=1)
        if hit:
            token.norm_ = UNIT_ALIAS[hit[0]]
            repaired.add(token.i)
    return repaired


def _fuzzy_lookup(text, width):
    """Nearest learned form within the edit budget, or None.

    Ties on edit distance are broken by how well attested the form is. 'balck' is one
    edit from both 'black' (a colour on thousands of rows) and 'back' (a coverage value
    on four); without the tie-break the winner is whichever the pool happens to list
    first, which is not a fact about the data.
    """
    budget = _edit_budget(text)
    pool = POOL_BY_WIDTH.get(width)
    if not budget or not pool:
        return None
    hits = process.extract(text, pool, scorer=OSA.distance, score_cutoff=budget,
                           limit=None)
    if not hits:
        return None
    key, distance, _ = min(hits, key=lambda h: (h[1], -_total(h[0]), h[0]))
    return (key, distance)


def _fuzzy_spans(doc, covered):
    """Fuzzy pass over runs of unmatched tokens, widest n-gram first."""
    usable = [t.i for t in doc if t.i not in covered and not t.is_space
              and t.lower_ not in OPERATOR_WORDS]
    runs, current = [], []
    for i in usable:
        if current and i == current[-1] + 1:
            current.append(i)
        else:
            current = [i]
            runs.append(current)

    found, attempts = [], 0
    max_width = max(POOL_BY_WIDTH)
    for run in runs:
        i = 0
        while i < len(run):
            hit = None
            for width in range(min(max_width, len(run) - i), 0, -1):
                if attempts >= CFG["fuzzy_max_attempts"]:
                    break
                indices = run[i:i + width]
                if all(doc[j].is_punct for j in indices):
                    break
                if width == 1 and doc[indices[0]].is_stop:
                    break
                text = " ".join(doc[j].norm_ for j in indices)
                attempts += 1
                result = _fuzzy_lookup(text, width)
                if not result:
                    continue
                hit, distance = result
                span = doc[indices[0]:indices[-1] + 1]
                entry = _entry_for(hit)
                if entry:
                    found.append((span, hit, entry, max(SCORING["fuzzy_penalty_floor"],
                                      1.0 - SCORING["fuzzy_penalty_per_edit"] * distance),
                                  span.text if distance else None))
                    i += width
                    break
                hit = None
            if hit is None:
                i += 1
    return found


def _candidate_spans(doc):
    """PhraseMatcher hits, then lemma lookup, then fuzzy -- longest non-overlapping wins."""
    repaired = _repair_unit_norms(doc)
    spans = []
    for _, start, end in MATCHER(doc):
        span = doc[start:end]
        if span.text.lower() in OPERATOR_WORDS:
            continue
        key = key_of(span)
        entry = _entry_for(key)
        if entry is None:
            continue
        # A phrase must be at least as well attested as its strongest single token,
        # or a rare phrase buries a common value.
        if len(span) > 1:
            parts = [FORMS.get(t.norm_) for t in span]
            strongest = max((sum(p["attrs"].values()) for p in parts if p), default=0)
            if sum(entry["attrs"].values()) < strongest * CFG["phrase_min_share"]:
                continue
        typo = span.text if repaired & set(range(span.start, span.end)) else None
        spans.append((span, key, entry,
                      SCORING["repaired_unit_penalty"] if typo else 1.0, typo))

    covered = {i for span, _, _, _, _ in spans for i in range(span.start, span.end)}
    for token in doc:
        if token.i in covered or token.is_punct or token.is_space:
            continue
        if token.lower_ in OPERATOR_WORDS:
            continue
        lemma = token.lemma_.lower()
        entry = _entry_for(lemma) if lemma != token.norm_ else None
        if entry is not None:
            spans.append((doc[token.i:token.i + 1], lemma, entry, 1.0, None))
            covered.add(token.i)

    spans.extend(_fuzzy_spans(doc, covered))
    keep = set(id(s) for s in filter_spans([s[0] for s in spans]))
    return [s for s in spans if id(s[0]) in keep]


def extract(query):
    doc = NLP(query)
    lemmas = {t.lemma_.lower() for t in doc}
    found = sorted(_candidate_spans(doc), key=lambda s: s[0].start)
    negated = _negation_scope(
        doc, [(s[0].start, s[0].end, bool(quantity_of(s[1])), s[1]) for s in found])

    assertions, consumed = [], set()
    for span, key, entry, penalty, typo in found:
        candidates = _score(key, entry, lemmas, penalty, typo)
        top = candidates[0]["confidence"]
        status = ("accepted" if top >= CFG["accept_threshold"]
                  else "needs_review" if top >= CFG["review_threshold"] else "rejected")
        if typo and status == "accepted":
            # A corrected span is never asserted outright, however confident the score.
            # The multiplicative penalty alone is not enough: merging two columns into
            # one canonical attribute pools their counts, which lifts the confidence
            # ceiling and was quietly promoting repaired spans to accepted.
            status = "needs_review"
        # Scope only upgrades a plain eq; it must not override a comparator, or
        # 'no more than 15 gauge' would become neq instead of lte.
        op = _op_for(doc, span)
        if op == "eq" and span.start in negated:
            op = "ne"
        assertions.append({"span": [span.start_char, span.end_char], "text": span.text,
                           "op": op, "status": status, "candidates": candidates})
        consumed.update(range(span.start, span.end))
    assertions.sort(key=lambda a: a["span"])
    return {"query": query, "assertions": assertions,
            "unmatched_tokens": [t.text for t in doc
                                 if t.i not in consumed and not t.is_punct and not t.is_space
                                 and t.lower_ not in OPERATOR_WORDS
                                 and not _is_negator(t)]}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('usage: python src/extract.py "large nitrile glove 15 gauge"')
    print(json.dumps(extract(" ".join(sys.argv[1:])), indent=2))
