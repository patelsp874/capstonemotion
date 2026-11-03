"""Combine the trained model with the catalog rules.

The model decides WHICH attribute a span is; the catalog supplies the normalized value,
the count evidence, the operators and typo repair. Spans the model does not claim fall
back to the catalog path entirely.
"""
import copy
import json
import re
import sys
import threading
from collections import OrderedDict

from spacy.lang.en.stop_words import STOP_WORDS

from . import brand as brand_module
from . import extract_ner as model
from . import family as family_module
from . import rules
from . import taxonomy as taxonomy_module
from . import value_rules
from .calibrate import status, typo
from .train import (artifact_path, canon, cli_family, derived_path, family_names,
                    load_config, use_language, standard_quantity, unit_name, language)

_brand_enabled = load_config()["brand"]["enabled"]


def set_brand_resolution(enabled):
    global _brand_enabled
    _brand_enabled = bool(enabled)


def model_available(family=None):
    if family:
        return model.available(family)
    return any(model.available(name) for name in family_names())


def models_available():
    return {name: model.available(name) for name in family_names()}


def _skip(span, taken):
    """Operator words, punctuation, and tokens another assertion already owns."""
    if set(range(span.start, span.end)) & taken:
        return True
    if all(t.is_punct for t in span):
        return True
    return all(t.lower_ in rules.OPERATOR_WORDS or rules._is_negator(t) for t in span)


class Engine:
    def __init__(self, family):
        self.rules = rules.for_family(family)
        self.cfg = self.rules.cfg
        self.family = self.rules.family
        self.attribute_labels = set(self.rules.model["attributes"]) | set(self.cfg.get("reviewed_attributes", []))
        self.synonyms = self.rules.model["synonyms"]
        self.brand_vocabulary = brand_module.load(self.cfg)
        self.brand_role = self.cfg["brand"]["token_type"]
        self.brand_attribute = self.cfg["brand"]["attribute"]
        self.defer_to_catalog = self.cfg.get("model", {}).get("defer_to_catalog", False)
        self.values = value_rules.Normalizer(value_rules.load(self.cfg))
        reviewed_path = self.cfg.get("reviewed_values_path")
        self.reviewed = json.loads(open(reviewed_path, encoding="utf-8").read()) if reviewed_path else {"attributes": {}, "roles": {}}
        if self.reviewed.get("format_version", 1) != 1:
            raise ValueError("unsupported reviewed normalization format")
        booleans = derived_path(self.cfg, self.cfg["dictionary"]["boolean_path"])
        self.booleans = set(json.loads(booleans.read_text())) if booleans.exists() else set()
        self.designations = self._usable_designations()
        self.brand_width = max((len(s.split()) for s in self.brand_vocabulary), default=0)

    def _usable_designations(self):
        codes = self.rules.model.get("designations") or {}
        if not codes:
            return {}
        try:
            profiles = family_module.load()
        except FileNotFoundError:
            profiles = {}
        other = {w for name, profile in profiles.items() if name != self.family
                 for w in profile["tokens"]}
        brand_words = {w for surface in self.brand_vocabulary for w in surface.split()}
        return {code: found for code, found in codes.items()
                if code not in STOP_WORDS and code not in other and code not in brand_words}

    def _designation_pass(self, doc, query, taken):
        found = []
        for match in re.finditer(r"[^\s\-/.,()]+", query):
            piece, start = match.group().lower(), match.start()
            series = re.match(r"^\d{3,}(?=[a-z])", piece)
            if series:
                piece, start = piece[series.end():], start + series.end()
            meanings = self.designations.get(piece)
            span = doc.char_span(start, match.end(), alignment_mode="expand") \
                if meanings else None
            if span is None or _skip(span, taken):
                continue
            readings = []
            for meaning in meanings:
                purity = meaning["count"] / meaning["of"]
                readings.append({
                    "attribute": meaning["attribute"], "value": meaning["value"],
                    "confidence": round(purity, 3),
                    "evidence": ["part numbers with '%s' are %s %s on %s of %s catalog rows"
                                 % (piece.upper(), meaning["attribute"], meaning["value"],
                                    format(meaning["count"], ","),
                                    format(meaning["of"], ","))],
                    "_signals": {"source": "designation", "share": purity,
                                 "rows": meaning["count"], "form_rows": meaning["of"]}})
            top = readings[0]
            assertion = {"span": [span.start_char, span.end_char], "text": span.text,
                         "op": "eq", "_tokens": (span.start, span.end),
                         "status": status(top["confidence"], self.cfg),
                         "source": "designation", "candidates": [top], "attested": True}
            if len(readings) > 1:
                assertion["implies"] = readings[1:]
            found.append(assertion)
            taken.update(range(span.start, span.end))
        return found

    def _status(self, confidence):
        return status(confidence, self.cfg)

    def _lookup_key(self, text):
        return rules.key_of(rules.NLP(text))

    def _catalog_entry(self, text, attribute):
        """(key, display value, train rows, edits, form rows) for this text under this attribute."""
        key = self._lookup_key(text)
        entry = self.rules._entry_for(key)
        if entry and attribute in entry["attrs"]:
            return (key, entry["display"], entry["attrs"][attribute], 0,
                    sum(entry["attrs"].values()))
        repair = self.rules._fuzzy_lookup(key, key.count(" ") + 1)
        if repair:
            repaired = self.rules.forms[repair[0]]
            if attribute in repaired["attrs"]:
                return (repair[0], repaired["display"], repaired["attrs"][attribute], repair[1],
                        sum(repaired["attrs"].values()))
        return key, None, 0, 0, sum(entry["attrs"].values()) if entry else 0

    def _reaches_the_catalog(self, text):
        key = self._lookup_key(text)
        return (key in self.rules.forms
                or self.rules._fuzzy_lookup(key, key.count(" ") + 1) is not None)

    def _assertion(self, span, attribute, value, confidence, evidence, status, source,
                   key=None, attested=True, signals=None):
        """A quantity carries its magnitude and unit, as the rules path does: downstream
        matching needs both the bare and the unit-bearing reading of '5 mil'."""
        candidate = {"attribute": attribute, "value": value, "confidence": confidence,
                     "evidence": evidence}
        if signals is not None:
            candidate["_signals"] = dict(signals, source=source)
        quantity = rules.quantity_of(key) if key else None
        if quantity and quantity[2]:
            candidate.update(self.rules.quantity_fields(attribute, quantity))
        return {"span": [span.start_char, span.end_char], "text": span.text, "op": "eq",
                "_tokens": (span.start, span.end), "status": status, "source": source,
                "candidates": [candidate], "attested": attested}

    def _brand_assertion(self, span, prediction):
        confidence = prediction["confidence"]
        reviewed = self.reviewed.get("roles", {}).get("BRAND", {}).get(self._lookup_key(span.text))
        if reviewed:
            values = reviewed["values"]
            evidence = ["brand normalization from human-reviewed query annotations"]
            assertion = self._assertion(span, self.brand_attribute, values[0] if len(values) == 1 else span.text,
                                        confidence, evidence, self._status(confidence) if len(values) == 1 else "needs_review",
                                        "reviewed_brand", attested=len(values) == 1)
            if len(values) > 1:
                assertion["candidates"][0]["reviewed_value_options"] = values
                evidence.append("conflicting reviewed brand values")
            return assertion
        fallback = (self.cfg["brand"]["surface_fallback"]
                    and not self._reaches_the_catalog(span.text))
        name, how = brand_module.resolve(self.brand_vocabulary, span.text, fallback)
        if name is None:
            return None
        confidence = prediction["confidence"]
        from_vocabulary = how == "vocabulary"
        _, _, count, _, form_rows = self._catalog_entry(name, self.brand_attribute)
        evidence = ["model identified a brand (confidence %.2f)" % confidence,
                    "resolved from the learned brand vocabulary" if from_vocabulary
                    else "not in the brand vocabulary; returned as typed"]
        signals = {"model": confidence, "weakest": prediction.get("weakest", confidence), "rows": count,
                   "form_rows": form_rows, "share": count / form_rows if form_rows else 0.0,
                   "uncatalogued": not from_vocabulary}
        return self._assertion(span, self.brand_attribute, name, confidence, evidence,
                               self._status(confidence),
                               "brand", attested=from_vocabulary, signals=signals)

    def _catalog_attribute(self, key, span):
        entry = self.rules.named_entry(self.rules.forms.get(key), key, span.doc, span)
        if not entry:
            return None
        known = {a: c for a, c in entry["attrs"].items() if a in self.attribute_labels}
        if not known:
            return None
        attribute = max(known, key=lambda a: (known[a], a))
        return attribute, entry["display"], known[attribute]

    def _writes_this_unit(self, attribute, key):
        quantity = rules.quantity_of(key)
        return bool(quantity and quantity[2]
                    and attribute in self.rules.dimension_owners.get(quantity[1], ()))

    def _attribute_assertion(self, span, text, attribute, prediction, units,
                             require_catalog=False):
        confidence = prediction["confidence"]
        key = self._lookup_key(text)
        approved = self.reviewed.get("attributes", {}).get(attribute, {}).get(key)
        if approved:
            matches = [(name, forms[key]) for name, forms in self.reviewed.get("attributes", {}).items() if key in forms]
            if len(matches) > 1:
                return self._reviewed_assertion(span, key, matches)
            values = approved["values"]
            evidence = ["human-reviewed normalization from %d signed annotation(s); no catalog occurrence count inferred"
                        % len(approved.get("sources", []))]
            if len(values) == 1:
                assertion = self._assertion(span, attribute, values[0], confidence, evidence,
                                            self._status(confidence), "reviewed_model", key=key)
                assertion["candidates"][0]["reviewed_normalized_value"] = values[0]
                return assertion
            evidence.append("conflicting reviewed values: %s" % ", ".join(values))
            assertion = self._assertion(span, attribute, span.text, confidence, evidence,
                                        "needs_review", "reviewed_model", key=key, attested=False)
            assertion["candidates"][0]["reviewed_value_options"] = values
            return assertion
        quantity = rules.quantity_of(key)
        if (quantity and quantity[2] and attribute in self.rules.model["attributes"]
                and attribute not in self.rules.dimension_owners.get(quantity[1], ())):
            return None
        key, value, count, edits, form_rows = self._catalog_entry(text, attribute)
        unit_edits = [units[i] for i in range(span.start, span.end) if i in units]
        repaired = bool(edits)
        signals = dict(typo(edits + sum(unit_edits), text, bool(unit_edits)),
                       model=confidence, weakest=prediction.get("weakest", confidence))
        evidence = ["model predicted %s (confidence %.2f)" % (attribute, confidence)]
        overruled = False
        if count:
            evidence.append("'%s' under %s in %s train rows"
                            % (key, attribute, format(count, ",")))
            if repaired:
                evidence.insert(1, "fuzzy match: query '%s' read as '%s'" % (text, key))
        else:
            learned = self.synonyms.get("%s|%s" % (canon(text), attribute))
            moved = None
            if learned:
                value, signals["synonym"] = learned, True
                evidence.append("search log: shoppers who searched '%s' bought products "
                                "whose %s is '%s'" % (text, attribute, learned))
            elif attribute in self.booleans:
                value, signals["boolean"] = self.cfg["language"]["boolean_true"], True
                evidence.append("%s is a yes/no attribute in the catalog; naming it "
                                "asserts '%s'" % (attribute, value))
            else:
                moved = self._catalog_attribute(key, span)
            if moved:
                evidence.append("'%s' is never %s in the catalog; it is %s in %s train rows"
                                % (key, attribute, moved[0], format(moved[2], ",")))
                attribute, value, count = moved
                overruled = not self._writes_this_unit(attribute, key)
            elif value is None:
                if require_catalog:
                    return None
                evidence.append("value not in the catalog under %s" % attribute)
        signals.update(rows=count, form_rows=form_rows,
                       share=count / form_rows if form_rows else 0.0,
                       overruled=overruled, uncatalogued=value is None)
        return self._assertion(span, self.rules.dict.get(attribute, attribute),
                               value if value is not None else span.text, confidence,
                               evidence, self._status(confidence), "model", key=key,
                               attested=value is not None and not repaired, signals=signals)

    def _steer(self, reading, attribute, prediction):
        confidence = prediction["confidence"]
        candidates = reading["candidates"]
        note = "model reads this as %s (confidence %.2f)" % (attribute, confidence)
        chosen = next((c for c in candidates if c["attribute"] == attribute), None)
        if chosen is None:
            key, value, count, edits, form_rows = self._catalog_entry(reading["text"], attribute)
            if not count or edits:
                return
            # An alternative outside top_k has no retained catalogue score.
            # Preserve the catalogue ranking rather than relabel a model score
            # as catalogue confidence; expose the disagreement for review.
            first = dict(candidates[0], evidence=list(candidates[0]["evidence"]) + [
                note, "model-selected attribute is outside the retained catalogue alternatives"])
            reading["candidates"] = [first] + candidates[1:]
            reading["_review_required"] = True
            if reading["status"] == "accepted":
                reading["status"] = "needs_review"
            return
        chosen["_signals"] = dict(chosen.get("_signals", {}), model=confidence,
                                  weakest=prediction.get("weakest", confidence))
        if chosen is candidates[0]:
            return
        chosen = dict(chosen, evidence=list(chosen["evidence"]) + [note])
        rest = [c for c in candidates if c["attribute"] != attribute]
        reading["candidates"] = ([chosen] + rest)[: self.cfg["top_k"]]
        if min(confidence, chosen["confidence"]) < self.cfg["accept_threshold"]:
            chosen["_confidence_ceiling"] = chosen["confidence"]
            reading["_review_required"] = True
            if reading["status"] == "accepted":
                reading["status"] = "needs_review"

    def _completes_a_known_value(self, cut, span):
        if not NUMBER_PIECE.fullmatch(cut):
            return False
        if self._lookup_key(span.text) in self.rules.forms:
            return True
        wholes = rules.quantity_spans(span.doc)
        quantities = [rules.quantity_of(rules.key_of(span.doc[slice(*wholes[i])]))
                      for i in range(span.start, span.end) if i in wholes]
        return any(q and q[1] in self.rules.dimension_owners for q in quantities)

    def _model_pass(self, doc, query, taken, warnings=None, rule_assertions=(), units=None):
        units = units or {}
        quantities = {i: whole for i, whole in rules.quantity_spans(doc).items()
                      if not set(range(*whole)) & taken}
        assertions, roles, votes = [], [], {}
        warnings = warnings if warnings is not None else []
        for prediction in model.predict(query, self.family):
            span = doc.char_span(*prediction["span"], alignment_mode="expand")
            if span is None or _skip(span, taken):
                continue
            partial = [span.start_char, span.end_char] != prediction["span"]
            cut = (query[span.start_char:prediction["span"][0]]
                   + query[prediction["span"][1]:span.end_char])
            if partial and self._completes_a_known_value(cut, span):
                prediction = dict(prediction, span=[span.start_char, span.end_char], text=span.text)
                partial = False
            confidence = prediction["confidence"]
            if confidence < self.cfg["review_threshold"]:
                continue  # weak model guesses must not suppress the catalog fallback
            attribute = self.rules.dict.get(prediction["attribute"], prediction["attribute"])
            is_brand = _brand_enabled and attribute == self.brand_role
            if rules.splits_a_quantity(span, quantities):
                if is_brand:
                    continue
                whole = quantities.get(span.start, (span.start, span.start))
                if attribute in self.attribute_labels and not partial and span.end <= whole[1]:
                    span = doc[slice(*whole)]
                    if _skip(span, taken):
                        continue
                    prediction = dict(prediction, span=[span.start_char, span.end_char], text=span.text)
                elif attribute not in self.attribute_labels:
                    continue
            code_not_quantity = (attribute in {"PART_NUMBER", "IDENTIFIER"}
                                 and confidence >= self.cfg["accept_threshold"]
                                 and any(i in quantities for i in range(span.start, span.end)))
            # Preserve partial predictions as exact review evidence; they cannot
            # steer a complete catalogue phrase or take ownership of its token.
            if self.defer_to_catalog and not partial and not code_not_quantity:
                covered = [reading for reading in rule_assertions if _overlaps(prediction, reading)
                           and not (is_brand and reading["candidates"][0]["attribute"] == self.brand_attribute)]
                if covered:
                    if len(covered) == 1 and attribute in self.attribute_labels:
                        best = votes.get(id(covered[0]))
                        if best is None or confidence > best[1]["confidence"]:
                            votes[id(covered[0])] = (covered[0], prediction, attribute)
                    continue

            if attribute in self.attribute_labels:
                item = self._attribute_assertion(span, prediction["text"], attribute, prediction, units, self.defer_to_catalog and not partial)
                if item is None:
                    continue
                assertions.append(item)
            elif _brand_enabled and attribute == self.brand_role:
                brand = self._brand_assertion(span, prediction)
                if brand is None:
                    continue
                item = brand
                assertions.append(item)
            elif attribute in {"BRAND", "CATEGORY", "IDENTIFIER", "PRODUCT_TYPE", "PART_NUMBER", "PRODUCT_LINE", "PACK_QUANTITY", "OTHER"}:
                role = {"span": [span.start_char, span.end_char], "text": span.text,
                        "_tokens": (span.start, span.end),
                        "role": attribute, "confidence": confidence, "status": self._status(confidence)}
                identity = {"CATEGORY": "PRODUCT_TYPE", "IDENTIFIER": "PART_NUMBER"}.get(attribute, attribute)
                normalized = self.reviewed.get("roles", {}).get(identity, {}).get(self._lookup_key(span.text))
                if normalized:
                    if len(normalized["values"]) == 1:
                        role["normalized_value"] = normalized["values"][0]
                        role["normalization"] = "human-reviewed role normalization"
                    else:
                        role.update(status="needs_review", reviewed_value_options=normalized["values"])
                item = role
                roles.append(item)
                if code_not_quantity:
                    taken.update(range(span.start, span.end))
                    continue
                if (self.defer_to_catalog or confidence < self.cfg["accept_threshold"]) and not partial:
                    continue
            else:
                warnings.append("Model label %s is outside this category's approved attributes and roles; catalog fallback was retained." % attribute)
                continue
            if partial:
                item.update(span=list(prediction["span"]), text=prediction["text"], status="needs_review")
                item["attested"] = False
                item["_review_required"] = True
                warnings.append("Model span %r falls inside a token; its exact boundary is retained for review." % prediction["text"])
                continue
            taken.update(range(span.start, span.end))
        for reading, prediction, attribute in votes.values():
            self._steer(reading, attribute, prediction)
        return assertions, roles

    def _vocabulary_brand_pass(self, doc, taken):
        found = []
        quantities = rules.quantity_spans(doc)
        for width in range(min(self.brand_width, len(doc)), 0, -1):
            for start in range(len(doc) - width + 1):
                span = doc[start:start + width]
                if _skip(span, taken) or span[0].is_punct or span[-1].is_punct \
                        or rules.splits_a_quantity(span, quantities):
                    continue
                name, how = brand_module.resolve(self.brand_vocabulary, span.text, False)
                if how != "vocabulary":
                    continue
                _, _, count, _, form_rows = self._catalog_entry(name, self.brand_attribute)
                share = count / form_rows if form_rows else 0.0
                evidence = ["'%s' is in the brand vocabulary as %s" % (span.text, name),
                            "%s under %s in %s train rows"
                            % (name, self.brand_attribute, format(count, ","))]
                found.append(self._assertion(span, self.brand_attribute, name, round(share, 3),
                                             evidence, self._status(share), "brand",
                                             signals={"rows": count, "form_rows": form_rows,
                                                      "share": share}))
                taken.update(range(span.start, span.end))
        return found

    def _reviewed_assertion(self, span, key, matches):
        ambiguous = len(matches) != 1 or len(matches[0][1]["values"]) != 1
        candidates = []
        for attribute, record in matches:
            for value in record["values"]:
                candidate = {"attribute": attribute, "value": value,
                                   "reviewed_normalized_value": value,
                                   "confidence": self.cfg["accept_threshold"],
                                   "evidence": ["exact human-reviewed normalization; not a catalog occurrence count"]}
                quantity = rules.quantity_of(key)
                if quantity and quantity[2]:
                    candidate.update(self.rules.quantity_fields(attribute, quantity))
                candidates.append(candidate)
        if ambiguous:
            for candidate in candidates:
                candidate["evidence"].append("multiple reviewed attributes or values require resolution")
        assertion = {"span": [span.start_char, span.end_char], "text": span.text,
                     "_tokens": (span.start, span.end), "op": "eq", "source": "reviewed_value",
                     "status": "needs_review" if ambiguous else "accepted", "attested": True,
                     "candidates": candidates}
        return assertion

    def _reviewed_pass(self, doc, taken):
        """Exact reviewed phrases supplement model recall without claiming catalog counts."""
        forms = self.reviewed.get("attributes", {})
        width = max((len(key.split()) for values in forms.values() for key in values), default=0)
        found = []
        for size in range(min(width, len(doc)), 0, -1):
            for start in range(len(doc) - size + 1):
                span = doc[start:start + size]
                if _skip(span, taken):
                    continue
                key = rules.key_of(span)
                matches = [(attribute, values[key]) for attribute, values in forms.items() if key in values]
                if not matches:
                    continue
                assertion = self._reviewed_assertion(span, key, matches)
                found.append(assertion)
                taken.update(range(span.start, span.end))
        return found

    def _catalog_pass(self, doc, rule_assertions, taken):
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

    def _allowed_pass(self, doc, taken):
        found = []
        for token in doc:
            if token.i in taken or not token.is_alpha or token.is_stop \
                    or token.lower_ in rules.OPERATOR_WORDS:
                continue
            for attribute, values in self.values.partial([token.lower_]):
                counts = {v: self._catalog_entry(v, attribute)[2] for v in values}
                total = sum(counts.values())
                ranked = sorted(values, key=lambda v: (-counts[v], v))
                candidates = [{"attribute": attribute, "value": v,
                               "confidence": round(counts[v] / (total or 1), 3),
                               "evidence": ["'%s' is part of %s, one of Motion's allowed %s "
                                            "values (%s train rows)"
                                            % (token.text, v, attribute,
                                               format(counts[v], ","))],
                               "_signals": {"source": "value_rules", "rows": counts[v],
                                            "form_rows": total,
                                            "share": counts[v] / (total or 1)}}
                              for v in ranked][: self.cfg["top_k"]]
                span = doc[token.i:token.i + 1]
                found.append({"span": [span.start_char, span.end_char], "text": span.text,
                              "op": "eq", "_tokens": (span.start, span.end),
                              "status": "needs_review",
                              "source": "value_rules",
                              "_review_required": True, "attested": False,
                              "candidates": candidates})
                taken.add(token.i)
                break
        return found

    def _apply_value_rules(self, assertions):
        for assertion in assertions:
            for candidate in assertion["candidates"]:
                attribute = candidate["attribute"]
                for written in (candidate["value"], assertion["text"]):
                    normalized = self.values.normalize(attribute, written)
                    if normalized:
                        candidate["normalized"] = {"code": normalized[0],
                                                   "label": normalized[1]}
                        break
                legal = self.values.allowed_value(attribute, candidate["value"])
                if legal:
                    candidate["value"] = legal
                elif legal is False:
                    candidate["evidence"].append(
                        "'%s' is not one of Motion's allowed values for %s"
                        % (candidate["value"], attribute))
                    if "_signals" in candidate:
                        candidate["_signals"]["illegal"] = True
                    if candidate is assertion["candidates"][0]:
                        assertion["_review_required"] = True
                        assertion["status"] = "needs_review"

    def _apply_operators(self, doc, assertions):
        """The annotations carry no operators, so only the catalog layer can supply them."""
        ordered = []
        for assertion in assertions:
            start, end = assertion["_tokens"]
            key = rules.key_of(doc[start:end])
            ordered.append((start, end, bool(rules.quantity_of(key)), key))
        negated = self.rules._negation_scope(doc, sorted(ordered))
        for assertion in assertions:
            start, end = assertion.pop("_tokens")
            operator = rules._op_for(doc, doc[start:end])
            if (assertion.get("source") == "designation" or assertion.get("role") in {"IDENTIFIER", "PART_NUMBER"}) and operator == "between":
                operator = "eq"  # 6205-2RS is a code; explicit exclusions still apply.
            assertion["op"] = "ne" if operator == "eq" and start in negated else operator

    def _range_fields(self, attribute, low, high, unit):
        fields = {"value": "%g to %g" % (low, high), "unit": unit,
                  "range": {"low": low, "high": high}}
        bottom, top = (rules.quantity_of("%g %s" % (n, unit)) for n in (low, high))
        usual = self.rules.usual_unit(attribute, bottom[1])
        if usual and usual != unit:
            ends = [round(rules.from_base(q[0], usual), 4) for q in (bottom, top)]
            fields["converted"] = {"value": "%g to %g" % tuple(ends), "unit": usual,
                                   "range": {"low": ends[0], "high": ends[1]}}
        return fields

    def _range_of(self, doc, match):
        low, high = (rules.parse_number(re.sub(r"\s+", "-", match.group(side)))
                     for side in ("low", "high"))
        if "unit" not in match.groupdict():
            return (low, high, None) if low is not None and high is not None and low < high else None
        written = doc.char_span(*match.span("unit"), alignment_mode="expand")
        options = (rules.UNIT_ALIAS.get(match.group("unit").lower()), written[0].norm_)
        unit = next((u for u in options if u in rules.UNIT_BASE), None)
        first = match.group("first")
        if (low is None or high is None or low >= high or unit is None
                or first and rules.UNIT_ALIAS.get(first.lower()) != unit
                or rules.continues_as_unit(doc, written.end)):
            return None
        return low, high, unit

    def _range_doubts(self, attribute, low, high, unit):
        ends = [rules.quantity_of("%g %s" % (n, unit)) for n in (low, high)]
        doubts = ["%g %s is outside the observed range of %s" % (end[3], unit, attribute)
                  for end in ends if not self.rules.fits_observed_range(attribute, end)]
        if low > 0 and high / low > self.rules.scoring["range_max_spread"]:
            doubts.append("%g to %g spans too wide to be one measured range" % (low, high))
        return doubts

    def _range_readings(self, inside):
        measured = [a for a in inside if "unit" in a["candidates"][0]] or inside
        support, best, owner = {}, {}, {}
        for reading in measured:
            for candidate in reading["candidates"]:
                attribute = candidate["attribute"]
                support[attribute] = support.get(attribute, 0.0) + candidate["confidence"]
                if attribute not in best or candidate["confidence"] > best[attribute]["confidence"]:
                    best[attribute], owner[attribute] = candidate, reading
        ranked = sorted(best, key=lambda attribute: (-support[attribute], attribute))
        return owner[ranked[0]], [best[attribute] for attribute in ranked]

    def _bare_range(self, doc, match, assertions, inside, low, high, taken):
        ends = [self.rules.forms.get(match.group(side)) for side in ("low", "high")]
        if not all(ends) or any("range" in a["candidates"][0] for a in inside):
            return assertions
        shared = {a: min(end["attrs"][a] for end in ends) for a in ends[0]["attrs"]
                  if a in ends[1]["attrs"] and a in self.attribute_labels}
        if not shared:
            return assertions
        span = doc.char_span(*match.span(), alignment_mode="expand")
        model_signals = next((c["_signals"] for a in inside for c in a["candidates"]
                              if c.get("_signals", {}).get("model") is not None), {})
        total = sum(shared.values())
        candidates = [{"attribute": self.rules.dict.get(a, a), "value": "%g to %g" % (low, high),
                       "range": {"low": low, "high": high}, "confidence": round(count / total, 3),
                       "evidence": ["%s and %s are both %s values in the catalog"
                                    % (match.group("low"), match.group("high"), a)],
                       "_signals": dict(model_signals, source="rules", rows=count, form_rows=total,
                                        share=count / total, uncatalogued=False)}
                      for a, count in sorted(shared.items(), key=lambda s: (-s[1], s[0]))]
        anchor = max(inside, key=lambda a: a["span"][1] - a["span"][0])
        anchor.update(span=[span.start_char, span.end_char], text=span.text, op="between",
                      candidates=candidates[: self.cfg["top_k"]], attested=True,
                      status=status(candidates[0]["confidence"], self.cfg))
        taken.update(range(span.start, span.end))
        return [a for a in assertions if a is anchor or not any(a is i for i in inside)]

    def _range_pass(self, doc, query, assertions, taken):
        for pattern in self.cfg["language"].get("range_patterns", []):
            for match in re.finditer(pattern, query, re.IGNORECASE):
                found = self._range_of(doc, match)
                inside = [a for a in assertions if a["span"][0] < match.end()
                          and match.start() < a["span"][1]]
                if not found or not inside or any(a.get("source") == "designation" for a in inside):
                    continue
                low, high, unit = found
                if unit is None:
                    assertions = self._bare_range(doc, match, assertions, inside, low, high, taken)
                    continue
                anchor, candidates = self._range_readings(inside)
                if candidates[0].get("unit", unit) != unit:
                    continue
                doubts = {c["attribute"]: self._range_doubts(c["attribute"], low, high, unit)
                          for c in candidates}
                candidates.sort(key=lambda c: bool(doubts[c["attribute"]]))
                for candidate in candidates:
                    candidate.pop("converted", None)
                    candidate.update(self._range_fields(candidate["attribute"], low, high, unit))
                top = candidates[0]
                if doubts[top["attribute"]]:
                    top["evidence"] = top["evidence"] + doubts[top["attribute"]]
                    anchor["_review_required"] = True
                    anchor["status"] = "needs_review"
                span = doc.char_span(*match.span(), alignment_mode="expand")
                negated = self.rules._negation_scope(doc, [(span.start, span.end, True, "")])
                anchor.update(span=[span.start_char, span.end_char], text=span.text,
                              candidates=candidates[: self.cfg["top_k"]],
                              op="ne" if anchor["op"] == "ne" or span.start in negated else "between")
                taken.update(range(span.start, span.end))
                assertions = [a for a in assertions if a is anchor or not any(a is i for i in inside)]
        return assertions

    def extract(self, query, use_model=True, calibrated=True):
        with use_language(self.cfg["language"]):
            return self._extract(query, use_model, calibrated)

    def _extract(self, query, use_model=True, calibrated=True):
        doc = rules.NLP(query)
        units = self.rules._repair_unit_norms(doc)
        taken = set()

        warning = model.input_warning(query, self.family) if use_model else None
        has_model = use_model and model.available(self.family) and not warning
        designations = self._designation_pass(doc, query, taken)
        warnings = [warning] if warning else []
        rule_assertions = self.rules.extract(query, calibrated=False)["assertions"]
        assertions, roles = self._model_pass(doc, query, taken, warnings, rule_assertions, units) \
            if use_model and not warning else ([], [])
        assertions = designations + assertions
        assertions += self._reviewed_pass(doc, taken)
        if _brand_enabled and (not has_model or self.defer_to_catalog) and self.cfg["brand"]["vocabulary_pass"]:
            assertions += self._vocabulary_brand_pass(doc, taken)
        assertions += self._catalog_pass(doc, rule_assertions, taken)
        assertions += self._allowed_pass(doc, taken)
        assertions.sort(key=lambda a: a["span"])

        self._apply_operators(doc, assertions + roles)
        assertions = self._range_pass(doc, query, assertions, taken)
        self._apply_value_rules(assertions)
        if calibrated:
            self.rules.calibrator.finalize(assertions)
            for role in roles:
                role.pop("_review_required", None)

        if self.defer_to_catalog:
            roles = [role for role in roles if role.get("attested") is False
                     or not any(_overlaps(role, assertion) for assertion in assertions)]
            for role in roles:
                if role.get("attested") is False or role["confidence"] < self.cfg["accept_threshold"]:
                    continue
                span = doc.char_span(*role["span"], alignment_mode="expand")
                taken.update(range(span.start, span.end))
        for role in roles:
            role.pop("_review_required", None)
        roles.sort(key=lambda role: role["span"])
        return {"query": query, "engine": "hybrid" if has_model else "rules",
                "warnings": warnings,
                "assertions": assertions, "roles": roles,
                "unmatched_tokens": [t.text for t in doc
                                     if t.i not in taken and not t.is_punct
                                     and not t.is_space
                                     and t.lower_ not in rules.OPERATOR_WORDS
                                     and not rules._is_negator(t)]}


_ENGINES = OrderedDict()
_LOCK = threading.Lock()


def engine(family=None):
    cfg = load_config(family)
    name = (cfg["_config_path"], cfg["family_name"])
    with _LOCK:
        if name not in _ENGINES:
            with use_language(cfg["language"]):
                _ENGINES[name] = Engine(cfg["family_name"])
        _ENGINES.move_to_end(name)
        result = _ENGINES[name]
        while len(_ENGINES) > 8:
            _ENGINES.popitem(last=False)
        return result


def trained_families():
    return [name for name in family_names() if artifact_path(load_config(name)).exists()]


def _classify(query):
    try:
        decision = family_module.classify(query)
    except FileNotFoundError as exc:
        return {"how": "default", "evidence": [str(exc)], "scores": {}}
    return {k: decision[k]
            for k in ("candidate", "confidence", "scores", "evidence", "in_family")}


def _mentions(query, trained):
    tree = taxonomy_module.load()
    nodes = {name: taxonomy_module.family_node(name) for name in trained}
    found = []
    for mention in tree.mentions(query) if tree else []:
        related = {name: taxonomy_module.relation(mention["path"], node)
                   for name, node in nodes.items() if node and mention["confident"]}
        found.append(dict(mention, families={name: relation for name, relation in related.items() if relation}))
    # Category labels/aliases are configuration, so a new approved catalog can be
    # demonstrated without adding a product noun to inference source code.
    words = [(match, family_module.tokenize(match.group())) for match in re.finditer(family_module.TOKEN.pattern, query, re.I)]
    normalized = [tokens[0] if tokens else "" for _, tokens in words]
    configured = []
    for name in trained:
        cfg = load_config(name)
        labels = [cfg.get("display_name", "")] + cfg.get("category_aliases", [])
        for label in labels:
            parts = family_module.tokenize(label)
            if not parts:
                continue
            for index in range(len(words) - len(parts) + 1):
                if normalized[index:index + len(parts)] != parts:
                    continue
                start, end = words[index][0].start(), words[index + len(parts) - 1][0].end()
                configured.append({"text": query[start:end], "span": [start, end],
                                   "path": nodes[name] or [cfg["display_name"]], "how": "configured category name",
                                   "share": 1.0, "confident": True, "alternatives": [], "families": {name: "same"}})
    found = [mention for mention in found if mention["families"] or not any(
             mention["span"][0] < explicit["span"][1] and explicit["span"][0] < mention["span"][1]
             for explicit in configured)]
    return sorted(found + configured, key=lambda item: item["span"])


def _category(mentions):
    uncovered = [m for m in mentions if not m["families"]]
    if not uncovered:
        return None
    best = max(uncovered, key=lambda m: (m["confident"], m["share"], len(m["path"])))
    return {k: best[k] for k in ("text", "path", "share", "confident", "alternatives")}


def _category_line(category):
    line = "'%s' is %s" % (category["text"], " > ".join(category["path"]))
    if not category["confident"]:
        line += (" (%d%% of the categories it names; also %s)"
                 % (round(category["share"] * 100),
                    ", ".join(a[-1] for a in category["alternatives"])))
    return line


def _settle(result, decision, mentions):
    family = result["family"]
    counts = family.get("attributes") or {family["name"]: len(_usable(result))}
    named = {n for m in mentions for n in m["families"]}
    pool = {n: c for n, c in counts.items() if n in named} or counts
    top = max(pool.values())
    leaders = sorted(n for n, c in pool.items() if c == top)
    uncovered = [m for m in mentions if not m["families"] and m["confident"]]

    named_leaders = [n for n in leaders if n in named]
    if len(leaders) > 1 and top and len(named_leaders) == 1:
        family["name"], leaders = named_leaders[0], named_leaders
        family["also"] = [n for n in counts if counts[n] and n != family["name"]]
        family.setdefault("evidence", []).append(
            "tie on %d attribute%s broken by the taxonomy: only %s is named in the query"
            % (top, "" if top == 1 else "s", family["name"]))

    reason = None
    if len(leaders) > 1 and top:
        reason = "%s tie on %d attribute%s" % (" and ".join(leaders), top,
                                               "" if top == 1 else "s")
    elif not top and not family.get("in_family") and family["name"] not in named:
        reason = "no attribute was found and no word names a product"
    elif uncovered and family["name"] not in named:
        reason = ("the query names %s, which no trained catalog covers"
                  % ", ".join(">".join(m["path"]) for m in uncovered))

    if reason:
        nodes = [taxonomy_module.family_node(n) for n in leaders]
        shared = (taxonomy_module.common_ancestor(nodes)
                  if len(leaders) > 1 and all(nodes) else [])
        category = None if shared else _category(mentions)
        family.update(name=None, status="undefined", candidates=leaders,
                      taxonomy=shared or (category["path"] if category else None),
                      category=category)
        family.setdefault("evidence", []).append("main product undefined: " + reason)
    else:
        node = taxonomy_module.family_node(family["name"])
        narrower = [m for m in mentions
                    if m["families"].get(family["name"]) in ("sibling", "narrower")]
        named_path = max(narrower, key=lambda m: len(m["path"]))["path"] if narrower else None
        family.update(status="defined", taxonomy=named_path or node)
        if named_path:
            family["read_with"] = node
    family.pop("in_family", None)
    result["taxonomy"] = mentions
    return result


def _shares(scores):
    total = sum(scores.values())
    return {n: v / total for n, v in scores.items()} if total else {}


def _units(names):
    return {n: {u for written in engine(n).rules.model["units"].values() for u in written}
            for n in names}


def _in_own_units(assertion, name, units):
    unit = assertion["candidates"][0].get("unit")
    return not unit or unit in units[name] or not any(unit in units[n] for n in units)


def _readable_units(names):
    return {name: written | {standard_quantity(1.0, unit)[1] for unit in written}
            for name, written in _units(names).items()}


def _plausible(readings):
    units = _readable_units(readings)
    return {n: dict(r, assertions=[a for a in r["assertions"] if _in_own_units(a, n, units)])
            for n, r in readings.items()}


def _triggered(query, readings, mentions, shares):
    mentioned = {n for m in mentions for n in m["families"]}
    floor = load_config()["family"]["determined_min_share"]
    found = {}
    units = _readable_units(readings)
    for name, reading in readings.items():
        others = [a for n, r in readings.items() if n != name for a in _usable(r)]
        foreign = set().union(*[units[n] for n in readings if n != name])
        own = [a for a in _usable(reading)
               if a["candidates"][0].get("unit") in units[name] - foreign
               or a.get("attested", True)
               and (not (a["candidates"][0].get("unit") in foreign
                         or any(_overlaps(a, o) for o in others))
                    or _local_shares(query, a["span"], shares).get(name, 0.0) >= floor
                    and (a["candidates"][0].get("unit") not in foreign
                         or _named_nearby(query, a["span"])))]
        if name in mentioned:
            found[name] = "mentioned"
        elif own:
            found[name] = "determined"
    return found


def _overlaps(a, b):
    return a["span"][0] < b["span"][1] and b["span"][0] < a["span"][1]


def _tagged(result, name):
    for assertion in result["assertions"] + result["roles"]:
        assertion["family"] = name
    return result


def _usable(result):
    return [a for a in result["assertions"] if a["status"] != "rejected"]


WORD = re.compile(r"\S+")
NUMBER_PIECE = re.compile(r"[.,/]*\d[\d.,/]*")


def _local_shares(query, span, shares):
    words = list(WORD.finditer(query))
    inside = [i for i, w in enumerate(words) if w.start() < span[1] and span[0] < w.end()]
    if not inside:
        return shares
    reach = load_config()["family"]["local_window"]
    window = words[max(0, inside[0] - reach):inside[-1] + reach + 1]
    try:
        local = _shares(family_module.classify(" ".join(w.group() for w in window))["scores"])
    except FileNotFoundError:
        local = {}
    return local or shares


def _named_nearby(query, span):
    words = list(WORD.finditer(query))
    inside = [i for i, w in enumerate(words) if w.start() < span[1] and span[0] < w.end()]
    reach = load_config()["family"]["local_window"]
    window = words[max(0, inside[0] - reach):inside[-1] + reach + 1] if inside else words
    try:
        scores = family_module.classify(" ".join(w.group() for w in window))["scores"]
    except FileNotFoundError:
        return True
    return max(scores.values(), default=0.0) >= load_config()["family"]["determined_min_evidence"]


def _merge(query, readings, shares, mentioned=()):
    floor = load_config()["family"]["secondary_min_share"]
    pool = []
    units = _readable_units(readings)
    for name, reading in readings.items():
        foreign = set().union(*[units[n] for n in readings if n != name])
        for assertion in reading["assertions"]:
            unit = assertion["candidates"][0].get("unit")
            local = 1.0 if unit and unit in units[name] - foreign else \
                _local_shares(query, assertion["span"], shares).get(name, 0.0)
            if len(mentioned) == 1 and name in mentioned:
                local = 1.0  # An explicit category name must not lose its own overlapping values.
            if local < floor:
                continue
            weight = assertion["candidates"][0]["confidence"] * local
            pool.append((len(mentioned) == 1 and name not in mentioned,
                         assertion["status"] == "rejected", -weight,
                         -shares.get(name, 0.0), assertion["span"], name, assertion))
    pool.sort(key=lambda p: p[:5])
    kept = []
    for *_, name, assertion in pool:
        if not any(_overlaps(assertion, k) for k in kept):
            kept.append(dict(assertion, family=name))
    roles = []
    for name, reading in readings.items():
        for role in reading["roles"]:
            if not any(_overlaps(role, k) for k in kept + roles):
                roles.append(dict(role, family=name))

    owned = kept + roles
    doc = rules.NLP(query)
    unmatched = [t.text for t in doc
                 if not any(o["span"][0] <= t.idx < o["span"][1] for o in owned)
                 and not t.is_punct and not t.is_space
                 and t.lower_ not in rules.OPERATOR_WORDS and not rules._is_negator(t)]
    engines = {reading["engine"] for reading in readings.values()}
    return {"query": query, "engine": "hybrid" if "hybrid" in engines else "rules",
            "assertions": sorted(kept, key=lambda a: a["span"]),
            "warnings": sorted({w for reading in readings.values() for w in reading.get("warnings", [])}),
            "roles": sorted(roles, key=lambda r: r["span"]),
            "unmatched_tokens": unmatched}


def _untriggered(query, readings, decision, mentions):
    doc = rules.NLP(query)
    shared = sorted({a["text"] for r in readings.values() for a in _usable(r)})
    category = _category(mentions)
    if category:
        reason = "no trained catalog for it: " + _category_line(category)
    else:
        reason = ("no product is named and no attribute belongs to only one product"
                  + (" (%s could be several)" % ", ".join(shared) if shared else ""))
    # Unresolved routing withholds acceptance, not the evidence a reviewer needs.
    assertions = [dict(item, family=name, status="needs_review")
                  for name, reading in readings.items() for item in _usable(reading)]
    roles = [dict(item, family=name, status="needs_review")
             for name, reading in readings.items() for item in reading["roles"]]
    return {"query": query, "engine": "hybrid" if any(reading["engine"] == "hybrid" for reading in readings.values()) else "rules",
            "assertions": [], "roles": [],
            "unresolved_assertions": assertions, "unresolved_roles": roles,
            "warnings": sorted({warning for reading in readings.values() for warning in reading.get("warnings", [])}),
            "unmatched_tokens": [t.text for t in doc if not t.is_punct and not t.is_space
                                 and t.lower_ not in rules.OPERATOR_WORDS
                                 and not rules._is_negator(t)],
            "family": dict({k: v for k, v in decision.items() if k != "in_family"},
                           name=None, status="undefined", how="untriggered", mixed=False,
                           candidates=[], category=category,
                           taxonomy=category["path"] if category else None,
                           evidence=list(decision.get("evidence", []))
                           + ["main product undefined: " + reason]),
            "taxonomy": mentions}


def spell_units(result):
    """Spell units in each owning category's language without mutating predictions."""
    result = copy.deepcopy(result)
    for assertion in result.get("assertions", []) + result.get("unresolved_assertions", []):
        owner = assertion.get("family", result.get("family", {}).get("name"))
        settings = load_config(owner)["language"] if owner in family_names() else language()
        with use_language(settings):
            for candidate in assertion["candidates"] + assertion.get("implies", []):
                for fields in (candidate, candidate.get("converted")):
                    if not fields or not fields.get("unit"):
                        continue
                    if fields.get("range"):
                        low, unit = standard_quantity(fields["range"]["low"], fields["unit"])
                        high, _ = standard_quantity(fields["range"]["high"], fields["unit"])
                        fields.update(value="%g to %g" % (low, high), unit=unit_name(unit),
                                      range={"low": low, "high": high})
                        continue
                    value, unit = fields.get("value"), fields["unit"]
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        value, unit = standard_quantity(value, unit)
                    fields.update(value=value, unit=unit_name(unit, value))
                converted = candidate.get("converted")
                if converted and converted.get("unit") == candidate.get("unit"):
                    candidate.pop("converted")
    return result


def extract(query, family=None):
    if family:
        name = load_config(family)["family_name"]
        result = _tagged(engine(name).extract(query), name)
        result["family"] = {"name": name, "how": "requested", "mixed": False,
                            "status": "defined",
                            "taxonomy": taxonomy_module.family_node(name)}
        result["taxonomy"] = _mentions(query, [name])
        return result

    trained = trained_families()
    if not trained:
        raise RuntimeError("no product family is trained; run python -m app.extractor.train")
    decision = _classify(query)
    mentions = _mentions(query, trained)
    late = {name for name in trained if load_config(name).get("model", {}).get("after_trigger", False)}
    raw = {name: engine(name).extract(query, use_model=name not in late) for name in trained}
    readings = _plausible(raw)
    claimed = [a for r in readings.values() for a in _usable(r) if a.get("attested", True)]
    mentions = [m for m in mentions
                if m["families"] or not any(a["span"][0] <= m["span"][0]
                                            and m["span"][1] <= a["span"][1] for a in claimed)]
    triggers = _triggered(query, readings, mentions, _shares(decision["scores"]))
    names = [n for n in trained if n in triggers]
    if not names:
        return _untriggered(query, readings, decision, mentions)
    if late & set(names):
        raw.update({name: engine(name).extract(query) for name in late & set(names)})
        readings = _plausible(raw)
    if len(names) == 1:
        name = names[0]
        result = _tagged(readings[name], name)
        result["family"] = dict(decision, name=name, mixed=False, how=triggers[name])
        return _settle(result, decision, mentions)

    shares = _shares(decision["scores"]) or {n: 1 / len(names) for n in names}
    mentioned = {name for name in names if triggers[name] == "mentioned"}
    result = _merge(query, {n: readings[n] for n in names}, shares, mentioned)
    counts = {n: sum(1 for a in _usable(result) if a["family"] == n) for n in names}
    ranked = sorted(names, key=lambda n: (triggers[n] != "mentioned", -counts[n],
                                          -shares.get(n, 0.0), n))
    name = ranked[0]
    if triggers[name] == "mentioned":
        for assertion in result["assertions"]:
            owner = assertion["family"]
            if triggers[owner] != "mentioned" and assertion["status"] != "rejected":
                assertion["status"] = "rejected"
                assertion["candidates"][0]["evidence"].append(
                    "rejected: the query names %s, not %s" % (name, owner))
        counts = {n: sum(1 for a in _usable(result) if a["family"] == n) for n in names}
    present = [n for n in ranked if counts[n]]
    evidence = list(decision.get("evidence", []))
    evidence.append("read with %s (%s); %s; %s is the main product"
                    % (" and ".join(names),
                       ", ".join("%s %s" % (n, triggers[n]) for n in names),
                       ", ".join("%s named %d attribute%s" % (n, counts[n],
                                                             "" if counts[n] == 1 else "s")
                                 for n in ranked),
                       name))
    result["family"] = dict(decision, name=name, how="most_attributes",
                            mixed=len(present) > 1, attributes=counts,
                            also=[n for n in present if n != name], triggers=triggers,
                            evidence=evidence)
    return _settle(result, decision, mentions)


if __name__ == "__main__":
    if "--no-brand" in sys.argv:
        sys.argv.remove("--no-brand")
        set_brand_resolution(False)
    requested = "--family" in sys.argv
    families, args = cli_family(sys.argv[1:])
    if not args:
        sys.exit('usage: python -m app.extractor.extract_hybrid [--family NAME] '
                 '"small non nitrile gloves blue"')
    print(json.dumps(extract(" ".join(args), families[0] if requested else None),
                     indent=2))
