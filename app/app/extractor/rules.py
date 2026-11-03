"""Extract attribute assertions from a free-text query. spaCy PhraseMatcher over the artifact."""
import bisect
import json
import math
import re
import sys
import threading

from .calibrate import Calibrator, status, typo as typo_signals
from .train import (UNIT_ALIAS, UNIT_BASE, _canonicalize, artifact_path, cli_family,
                   from_base, key_of, load_config, load_dictionary, make_nlp,
                   parse_number, quantity_of, unit_name, language, use_language, RuntimeSet)

try:
    from rapidfuzz import process
    from rapidfuzz.distance import OSA
except ModuleNotFoundError as exc:
    raise SystemExit("Missing dependency: %s\nRun: ./.venv/bin/pip install -r requirements.txt"
                     % exc.name) from None
from spacy.matcher import PhraseMatcher
from spacy.util import filter_spans

NLP = make_nlp()

# Matched against lemmas as well as surface forms, so "doesn't" ("n't" -> "not") and
# "excludes" ("exclude") are covered without listing every inflection.
# The words that mark an operator rather than a value. Vocabulary lives in config so it
# can be extended without touching the logic that uses it; the inversion table below is
# logic, not vocabulary, and stays here.
NEGATORS = RuntimeSet(lambda: set(language()["negators"]))
OPERATOR_WORDS = RuntimeSet(lambda: set(language()["negators"]) | set(language()["operator_words"]))
INVERTED = {"gt": "le", "lt": "ge", "ge": "lt", "le": "gt"}

def _is_negator(token):
    return token.lower_ in NEGATORS or token.lemma_.lower() in NEGATORS


# Words a negation can reach across: "doesn't HAVE nitrile", "no nitrile OR latex".
# A content word cannot be crossed, or the negation would run past its phrase.
FILLER_POS = {"VERB", "AUX", "ADP", "CCONJ", "DET", "PART", "PRON", "SCONJ"}
DIGITS = re.compile(r"\d+")


def _is_filler(token):
    return (token.is_space or token.text in {"-", ",", "/", "&"} or token.is_stop
            or token.pos_ in FILLER_POS or token.lower_ in OPERATOR_WORDS)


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
    for pattern, op in language()["comparators"]:
        found = re.search(pattern, window)
        if not found:
            continue
        # Only a negator directly in front of the comparator inverts it. 'no more than'
        # is lte; in 'without latex over 15 gauge' the negator governs the latex, and
        # inverting there hands the shopper the complement of what they asked for.
        preceding = window[:found.start()].split()
        return INVERTED[op] if preceding and preceding[-1] in NEGATORS else op
    return "eq"


def continues_as_unit(doc, end):
    return (end + 1 < len(doc) and doc[end].text in {"-", "/"}
            and doc[end + 1].norm_ in UNIT_BASE)


def quantity_spans(doc):
    spans = {}
    for token in doc[1:]:
        number = doc[token.i - 1]
        if parse_number(number.norm_) is None or token.norm_ not in UNIT_BASE:
            continue
        end = token.i + 1
        if continues_as_unit(doc, end):
            end += 2
        spans.update((i, (number.i, end)) for i in range(number.i, end))
    return spans


def splits_a_quantity(span, spans):
    return any(i in spans and not (span.start <= spans[i][0] and spans[i][1] <= span.end)
               for i in range(span.start, span.end))


class Rules:
    def __init__(self, family=None):
        self.cfg = load_config(family)
        self.family = self.cfg["family_name"]
        artifact = artifact_path(self.cfg)
        if not artifact.exists():
            raise FileNotFoundError(
                "No model artifact for %s at %s\nTrain one first:\n"
                "    python -m app.extractor.train --family %s"
                % (self.family, artifact, self.family))
        self.dict = load_dictionary(self.cfg)
        self.model = json.loads(artifact.read_text())
        self.forms = self._rekeyed(self.model["forms"])
        self.cues = self.model["cues"]
        self.header_words = {}
        names = [(h, a) for h, a in self.dict.items()] + \
                [(a, a) for a in self.model["attributes"]]
        for header, attribute in names:
            words = {t.lemma_.lower() for t in NLP(header.replace("_", " "))
                     if t.is_alpha and not t.is_stop and t.lower_ != "attr"}
            self.header_words.setdefault(attribute, set()).update(words)
        self.ranges = self.model["ranges"]
        self.scoring = self.cfg["scoring"]
        self.product_words = {t.lemma_.lower() for name in [self.family, self.cfg.get("display_name", "")]
                              + self.cfg.get("category_aliases", []) for t in NLP(name)}
        self.calibrator = Calibrator.load(self.cfg)

        self.matcher = PhraseMatcher(NLP.vocab, attr="NORM")
        self.matcher.add("FORM", [_canonicalize(NLP.make_doc(k)) for k in self.forms])
        # Fuzzy pools bucketed by token count: a typo preserves word count far more often
        # than it preserves spelling, so this keeps each candidate set small and relevant.
        self.pool_by_width = {}
        for key in self.forms:
            self.pool_by_width.setdefault(key.count(" ") + 1, []).append(key)
        self.unit_owners, self.dimension_owners = {}, {}
        for attribute, units in self.model["units"].items():
            for unit in units:
                self.unit_owners.setdefault(unit, set()).add(attribute)
                if unit in UNIT_BASE:
                    self.dimension_owners.setdefault(UNIT_BASE[unit][0], set()).add(attribute)
        self.measures = {}
        for key in self.forms:
            quantity = quantity_of(key)
            if quantity and quantity[2]:
                self.measures.setdefault(quantity[1], []).append((quantity[0], key, quantity[2]))
        for listed in self.measures.values():
            listed.sort()

    @staticmethod
    def _rekeyed(forms):
        out = {}
        for key, entry in forms.items():
            new = key_of(_canonicalize(NLP.make_doc(key)))
            if new not in out:
                out[new] = {"attrs": dict(entry["attrs"]), "display": entry["display"]}
                continue
            for attribute, count in entry["attrs"].items():
                out[new]["attrs"][attribute] = out[new]["attrs"].get(attribute, 0) + count
        return out

    def _cue_lemmas(self, doc, span, everywhere):
        window = self.cfg.get("cue_window")
        if window is None:
            return everywhere
        sides = self.cfg["cue_sides"]
        near = []
        if "before" in sides:
            near += doc[max(0, span.start - window):span.start]
        if "after" in sides:
            near += doc[span.end:span.end + window]
        return {t.lemma_.lower() for t in near}

    def _total(self, key):
        return sum(self.forms[key]["attrs"].values()) if key in self.forms else 0

    def _continues_phrase(self, joined, *parts):
        """Do these adjacent spans read as one learned value?

        Measured against the weaker constituent: 'foam nitrile' (265 rows) genuinely
        competes with 'foam' (260), while 'nitrile glove' (5) does not compete with
        'glove' (404) and must not drag the glove into the negation.
        """
        weakest = min((self._total(p) for p in parts if self._total(p)), default=0)
        return self._total(joined) >= max(1, weakest * self.cfg["phrase_min_share"])

    def _negation_scope(self, doc, ordered):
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
                if not (coordinated or self._continues_phrase(joined, previous_key, key)):
                    break
                negated.add(start)
                cursor, previous_key = end, key
        return negated

    def _support(self, total):
        """Confidence ceiling: how much evidence stands behind a form at all."""
        saturation = math.log10(self.scoring["evidence_saturates_at"])
        reached = min(1.0, math.log10(1 + total) / saturation)
        return min(self.scoring["confidence_ceiling"],
                   self.scoring["confidence_floor"] + self.scoring["confidence_span"] * reached)


    def _same_measurement(self, quantity):
        if not self.cfg["measure_matching"]:
            return []
        listed = self.measures.get(quantity[1], [])
        slack = abs(quantity[0]) * self.scoring["measurement_tolerance"]
        low = bisect.bisect_left(listed, (quantity[0] - slack,))
        high = bisect.bisect_right(listed, (quantity[0] + slack, "\uffff"))
        return [key for _, key, unit in listed[low:high] if unit != quantity[2]]

    def fits_observed_range(self, attribute, quantity):
        bounds = self.ranges.get("%s|%s" % (attribute, quantity[1]))
        return not bounds or bounds[0] == bounds[1] or bounds[0] <= quantity[0] <= bounds[1]

    def _measures(self, attribute, quantity):
        return (attribute in self.dimension_owners.get(quantity[1], ())
                and self.fits_observed_range(attribute, quantity))

    def _measured_rows(self, attribute, quantity):
        return sum(n for u, n in self.model["units"][attribute].items()
                   if UNIT_BASE[u][0] == quantity[1])

    def _naming_word(self, doc, span):
        after = doc[span.end:span.end + 1]
        before = doc[max(0, span.start - 1):span.start]
        after_another_quantity = span.start >= 2 and doc[span.start - 2].norm_ in UNIT_BASE
        return ({t.lemma_.lower() for t in after},
                set() if after_another_quantity else {t.lemma_.lower() for t in before})

    def named_entry(self, entry, key, doc, span):
        quantity = quantity_of(key)
        if not (quantity and quantity[2]):
            return entry
        owners = [a for a in self.dimension_owners.get(quantity[1], ()) if self._measures(a, quantity)]
        for near in self._naming_word(doc, span):
            named = {a: self.header_words.get(a, set()) & near - self.product_words for a in owners}
            named = [a for a, words in named.items() if words]
            if not named:
                continue
            claimed = {a: entry["attrs"][a] for a in named if entry and a in entry["attrs"]}
            if claimed:
                return dict(entry, attrs=claimed)
            return {"attrs": {a: self._measured_rows(a, quantity) for a in named},
                    "display": entry["display"] if entry else None, "converted": True}
        return entry

    def _entry_for(self, key):
        """Form entry, merging the bare-number reading: cells write '15', prose writes '15 Gauge'."""
        entry = self.forms.get(key)
        quantity = quantity_of(key)
        bare = key.split(" ")[0] if quantity and " " in key else None
        if bare and bare in self.forms:
            merged = {attr: count for attr, count in self.forms[bare]["attrs"].items()
                      if self._measures(attr, quantity)}
            for attr, count in (entry or {"attrs": {}})["attrs"].items():
                merged[attr] = merged.get(attr, 0) + count
            if merged:
                entry = {"attrs": merged, "display": (entry or self.forms[bare])["display"]}
        same = self._same_measurement(quantity) if quantity and quantity[2] else []
        if not same:
            return entry
        merged, via = dict((entry or {"attrs": {}})["attrs"]), {}
        for other in same:
            for attr, count in self.forms[other]["attrs"].items():
                if attr not in merged:
                    via[attr] = other
                merged[attr] = merged.get(attr, 0) + count
        return {"attrs": merged, "display": (entry or self.forms[same[0]])["display"],
                "via": via}

    def _typo_line(self, typo, key):
        """An edit count is stated only for a true lexicon typo; a repaired unit also differs
        by the alias rewrite, which would make the number misleading."""
        edits = OSA.distance(typo.lower(), key)
        counted = " (%d edit%s)" % (edits, "" if edits == 1 else "s")
        return "fuzzy match: query '%s' read as '%s'%s" % (
            typo, key, counted if edits <= self.cfg["fuzzy_max_edits"] else "")

    def _cue_weight(self, attribute, lemmas):
        cue = next((c for c in self.cues.get(attribute, ()) if c in lemmas), None)
        if not cue:
            return 1.0, None
        return self.scoring["cue_word_boost"], "cue word '%s' in query" % cue

    def _unit_weight(self, attribute, quantity):
        if not (quantity and quantity[2]):
            return 1.0, None
        owners = self.unit_owners.get(quantity[2], set())
        if attribute in owners:
            sole = len(owners) == 1
            boost = (self.scoring["sole_unit_owner_boost"] if sole
                     else self.scoring["shared_unit_owner_boost"])
            return boost, "%s used %sby %s" % (unit_name(quantity[2]), "only " if sole else "",
                                               attribute)
        if not self.cfg["measure_matching"]:
            return 1.0, None
        measured = self.dimension_owners.get(quantity[1], set())
        if attribute in measured:
            return (self.scoring["shared_unit_owner_boost"],
                    "%s convert to %s, a unit %s uses" % (unit_name(quantity[2]),
                                                          unit_name(quantity[1]), attribute))
        if measured:
            return (self.scoring["unit_mismatch_penalty"],
                    "%s never writes a unit measured in %s" % (attribute,
                                                               unit_name(quantity[1])))
        return 1.0, None

    def usual_unit(self, attribute, base):
        written = {u: n for u, n in self.model["units"].get(attribute, {}).items()
                   if UNIT_BASE.get(u, (None,))[0] == base}
        return max(written, key=lambda u: (written[u], u)) if written else None

    def quantity_fields(self, attribute, quantity):
        fields = {"value": round(quantity[3], 6), "unit": quantity[2]}
        usual = self.usual_unit(attribute, quantity[1])
        if usual and usual != quantity[2]:
            fields["converted"] = {"value": round(from_base(quantity[0], usual), 4),
                                   "unit": usual}
        return fields

    def _range_weight(self, attribute, quantity):
        bounds = self.ranges.get("%s|%s" % (attribute, quantity[1])) if quantity else None
        if not bounds:
            return 1.0, None
        low, high = bounds
        inside = low <= quantity[0] <= high
        boost = self.scoring["in_range_boost"] if inside else self.scoring["out_of_range_penalty"]
        return boost, "%g is %s observed range %g-%g" % (
            quantity[0], "within" if inside else "outside", low, high)

    def _weigh(self, attribute, count, total, quantity, lemmas, key, typo):
        evidence = ["'%s' under %s in %s train rows" % (key, attribute, format(count, ","))]
        if typo:
            evidence.insert(0, self._typo_line(typo, key))
        weight = count / total
        for boost, line in (self._cue_weight(attribute, lemmas),
                            self._unit_weight(attribute, quantity),
                            self._range_weight(attribute, quantity)):
            weight *= boost
            if line:
                evidence.append(line)
        return weight, evidence

    def _candidate(self, attribute, confidence, entry, quantity, evidence, signals):
        candidate = {"attribute": self.dict.get(attribute, attribute), "value": entry["display"],
                     "confidence": confidence, "evidence": evidence, "_signals": signals}
        if quantity and quantity[2]:
            candidate.update(self.quantity_fields(attribute, quantity))
        return candidate

    def _header_weights(self, attributes, near):
        if not (self.cfg["header_cues"] and near):
            return {}
        named = {a: self.header_words.get(a, set()) & near for a in attributes}
        shared = set.intersection(*[self.header_words.get(a, set()) for a in attributes])
        out = {}
        for attribute, words in named.items():
            words = sorted(words - shared)
            if words:
                out[attribute] = (self.scoring["cue_word_boost"] ** len(words),
                                  "%s in the query and in the name %s"
                                  % (", ".join("'%s'" % w for w in words), attribute))
        return out

    def _header_lemmas(self, doc, span):
        reach = self.cfg["header_cue_window"]
        return {t.lemma_.lower() for t in doc[max(0, span.start - reach):span.start]} | \
               {t.lemma_.lower() for t in doc[span.end:span.end + reach]}

    def _score(self, key, entry, lemmas, slip, typo=None, near=None):
        """Rank the attributes that claim this form, with evidence for each."""
        total = sum(entry["attrs"].values())
        quantity = quantity_of(key)
        scored = [(*self._weigh(attribute, count, total, quantity, lemmas, key, typo), attribute)
                  for attribute, count in entry["attrs"].items()]
        if len(scored) > 1:
            headers = self._header_weights([a for _, _, a in scored], near)
            for index, (weight, evidence, attribute) in enumerate(scored):
                if attribute in headers:
                    evidence.append(headers[attribute][1])
                    scored[index] = (weight * headers[attribute][0], evidence, attribute)
        count_line = 1 if typo else 0
        for _, evidence, attribute in scored:
            via = entry.get("via", {}).get(attribute)
            if via:
                evidence[count_line] = (
                    "'%s' under %s in %s train rows, the same measurement as '%s'"
                    % (via, attribute, format(self.forms[via]["attrs"][attribute], ","), key))
            elif entry.get("converted"):
                evidence[count_line] = (
                    "'%s' is not written in the catalog; read by its converted magnitude "
                    "%g %s" % (key, quantity[0], quantity[1]))
        mass = sum(weight for weight, _, _ in scored) or 1.0
        ranked = sorted(scored, key=lambda s: (-s[0], s[2]))
        return [self._candidate(attribute, round(weight / mass, 3), entry, quantity, evidence,
                                dict(slip, source="rules", share=weight / mass,
                                     rows=entry["attrs"][attribute], form_rows=total,
                                     converted=bool(entry.get("converted"))))
                for weight, evidence, attribute in ranked][: self.cfg["top_k"]]

    def _edit_budget(self, text):
        """Allowed edits, scaled by length: one typo in 'beige' is a bigger share than in
        'polyurethane', so a flat similarity ratio under-corrects exactly the short words."""
        n = len(text.replace(" ", ""))
        if n < self.cfg["fuzzy_min_length"]:
            return 0
        allowed = self.scoring["edit_budget_beyond"]
        for limit, edits in self.scoring["edit_budget_bands"]:
            if n <= limit:
                allowed = edits
                break
        return min(self.cfg["fuzzy_max_edits"], allowed)

    def _repair_unit_norms(self, doc):
        """'15 guage' -> norms '15 ga', in place, before matching.

        Misspelled units sit outside the learned lexicon, so the lexicon fuzzy pass can
        never reach them; repairing the norm lets PhraseMatcher find the form natively.
        """
        repaired = {}
        for token in doc[1:]:
            previous = doc[token.i - 1]
            if parse_number(previous.norm_) is None or token.norm_ in UNIT_ALIAS \
                    or not token.is_alpha:
                continue
            if len(token.norm_) < 3 or token.norm_ in self.forms:
                continue
            hit = process.extractOne(token.norm_, [unit for unit in UNIT_ALIAS if len(unit) >= 3], scorer=OSA.distance,
                                     score_cutoff=1)
            if hit:
                token.norm_ = UNIT_ALIAS[hit[0]]
                repaired[token.i] = hit[1]
        return repaired

    def _fuzzy_lookup(self, text, width):
        """Nearest learned form within the edit budget, or None.

        Ties on edit distance are broken by how well attested the form is. 'balck' is one
        edit from both 'black' (a colour on thousands of rows) and 'back' (a coverage value
        on four); without the tie-break the winner is whichever the pool happens to list
        first, which is not a fact about the data.
        """
        if not self.cfg["fuzzy_numbers"] and any(
                parse_number(part) is not None for part in text.split()):
            return None
        budget = self._edit_budget(text)
        pool = self.pool_by_width.get(width)
        if not budget or not pool:
            return None
        digits = DIGITS.findall(text)
        hits = [hit for hit in process.extract(text, pool, scorer=OSA.distance,
                                               score_cutoff=budget, limit=None)
                if DIGITS.findall(hit[0]) == digits]
        if not hits:
            return None
        key, distance, _ = min(hits, key=lambda h: (h[1], -self._total(h[0]), h[0]))
        return (key, distance)

    def _fuzzy_spans(self, doc, covered):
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
        max_width = max(self.pool_by_width)
        for run in runs:
            i = 0
            while i < len(run):
                hit = None
                for width in range(min(max_width, len(run) - i), 0, -1):
                    if attempts >= self.cfg["fuzzy_max_attempts"]:
                        break
                    indices = run[i:i + width]
                    if all(doc[j].is_punct for j in indices):
                        break
                    if width == 1 and doc[indices[0]].is_stop:
                        break
                    text = " ".join(doc[j].norm_ for j in indices)
                    attempts += 1
                    result = self._fuzzy_lookup(text, width)
                    if not result:
                        continue
                    hit, distance = result
                    span = doc[indices[0]:indices[-1] + 1]
                    entry = self._entry_for(hit)
                    if entry:
                        found.append((span, hit, entry, typo_signals(distance, text),
                                      span.text if distance else None))
                        i += width
                        break
                    hit = None
                if hit is None:
                    i += 1
        return found

    def _converted_entry(self, quantity):
        attrs = {}
        owners = self.unit_owners.get(quantity[2], ())
        for attribute in self.dimension_owners.get(quantity[1], ()):
            bounds = self.ranges.get("%s|%s" % (attribute, quantity[1]))
            only_writer = (attribute in owners and len(owners) == 1
                           and self.fits_observed_range(attribute, quantity))
            within = self.cfg["measure_matching"] and bounds and bounds[0] <= quantity[0] <= bounds[1]
            if only_writer or within:
                attrs[attribute] = self._measured_rows(attribute, quantity)
        return {"attrs": attrs, "display": None, "converted": True} if attrs else None

    def _converted_spans(self, doc, covered, quantities):
        found = []
        for token in doc[1:]:
            number = doc[token.i - 1]
            if parse_number(number.norm_) is None or {number.i, token.i} & covered:
                continue
            if quantities.get(token.i, (0, token.i + 1))[1] != token.i + 1:
                continue
            key = "%s %s" % (number.norm_, token.norm_)
            quantity = quantity_of(key)
            span = doc[number.i:token.i + 1]
            entry = ((self._entry_for(key) or self._converted_entry(quantity)
                      or self.named_entry(None, key, doc, span))
                     if quantity and quantity[2] else None)
            if entry:
                found.append((span, key, entry, typo_signals(0, key), None))
                covered.update((number.i, token.i))
        return found

    def _candidate_spans(self, doc):
        """PhraseMatcher hits, then lemma lookup, then fuzzy -- longest non-overlapping wins."""
        repaired = self._repair_unit_norms(doc)
        quantities = quantity_spans(doc)
        spans = []
        for _, start, end in self.matcher(doc):
            span = doc[start:end]
            if span.text.lower() in OPERATOR_WORDS or splits_a_quantity(span, quantities):
                continue
            key = key_of(span)
            entry = self._entry_for(key)
            if entry is None:
                continue
            # A phrase must be at least as well attested as its strongest single token,
            # or a rare phrase buries a common value.
            quantity = quantity_of(key)
            if len(span) > 1 and not (quantity and quantity[2]):
                parts = [self.forms.get(t.norm_) for t in span]
                strongest = max((sum(p["attrs"].values()) for p in parts if p), default=0)
                if sum(entry["attrs"].values()) < strongest * self.cfg["phrase_min_share"]:
                    continue
            edits = [repaired[i] for i in range(span.start, span.end) if i in repaired]
            typo = span.text if edits else None
            spans.append((span, key, entry, typo_signals(sum(edits), span.text, bool(edits)),
                          typo))

        covered = {i for span, _, _, _, _ in spans for i in range(span.start, span.end)}
        for token in doc:
            if token.i in covered or token.i in quantities or token.is_punct or token.is_space:
                continue
            if token.lower_ in OPERATOR_WORDS:
                continue
            lemma = token.lemma_.lower()
            entry = self._entry_for(lemma) if lemma != token.norm_ else None
            if entry is not None:
                spans.append((doc[token.i:token.i + 1], lemma, entry, typo_signals(0, lemma),
                              None))
                covered.add(token.i)

        spans.extend(self._converted_spans(doc, covered, quantities))
        spans.extend(self._fuzzy_spans(doc, covered | set(quantities)))
        keep = set(id(s) for s in filter_spans([s[0] for s in spans]))
        return [s for s in spans if id(s[0]) in keep]

    def extract(self, query, calibrated=True):
        with use_language(self.cfg["language"]):
            return self._extract(query, calibrated)

    def _extract(self, query, calibrated=True):
        doc = NLP(query)
        lemmas = {t.lemma_.lower() for t in doc}
        found = sorted(self._candidate_spans(doc), key=lambda s: s[0].start)
        negated = self._negation_scope(
            doc, [(s[0].start, s[0].end, bool(quantity_of(s[1])), s[1]) for s in found])

        assertions, consumed = [], set()
        for span, key, entry, slip, typo in found:
            entry = self.named_entry(entry, key, doc, span)
            candidates = self._score(key, entry, self._cue_lemmas(doc, span, lemmas),
                                     slip, typo, self._header_lemmas(doc, span))
            # Scope only upgrades a plain eq; it must not override a comparator, or
            # 'no more than 15 gauge' would become neq instead of lte.
            op = _op_for(doc, span)
            if op == "eq" and span.start in negated:
                op = "ne"
            assertions.append({"span": [span.start_char, span.end_char], "text": span.text,
                               "op": op, "status": status(candidates[0]["confidence"], self.cfg),
                               "candidates": candidates, "attested": not typo})
            consumed.update(range(span.start, span.end))
        assertions.sort(key=lambda a: a["span"])
        if calibrated:
            self.calibrator.finalize(assertions)
        return {"query": query, "assertions": assertions,
                "unmatched_tokens": [t.text for t in doc
                                     if t.i not in consumed and not t.is_punct and not t.is_space
                                     and t.lower_ not in OPERATOR_WORDS
                                     and not _is_negator(t)]}


_LOADED = {}
_LOCK = threading.Lock()


def for_family(family=None):
    cfg = load_config(family)
    name = (cfg["_config_path"], str(artifact_path(cfg).resolve()))
    if name not in _LOADED:
        with _LOCK:
            if name not in _LOADED:
                with use_language(cfg["language"]):
                    _LOADED[name] = Rules(cfg["family_name"])
    return _LOADED[name]


def extract(query, family=None):
    return for_family(family).extract(query)


if __name__ == "__main__":
    families, args = cli_family(sys.argv[1:])
    if not args:
        sys.exit('usage: python -m app.extractor.rules [--family NAME] "large nitrile glove 15 gauge"')
    print(json.dumps(extract(" ".join(args), families[0]), indent=2))
