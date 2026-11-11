"""Learn how attribute values are written, from the real dataset. pandas + spaCy."""
import hashlib
import json
import math
import re
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Set
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar

try:
    import pandas as pd
    import spacy
    from spacy.util import compile_infix_regex
except ModuleNotFoundError as exc:
    raise SystemExit(
        "Missing dependency: %s\n"
        "Run this with the project virtualenv, from the project directory:\n"
        "    cd %s\n"
        "    python -m app.extractor.train --family <name>\n"
        "First-time setup:\n"
        "    python -m venv .venv, activate it, then python -m pip install -r requirements.txt\n"
        "    python -m spacy download en_core_web_sm"
        % (exc.name, Path(__file__).resolve().parent.parent)) from None

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
_CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

# Imported lookup objects resolve in the calling request's runtime context.
# Never mutate process globals when selecting another category or candidate.
_LANGUAGE_OVERRIDE = ContextVar("hybrid_language_override", default=None)


def language():
    selected = _LANGUAGE_OVERRIDE.get()
    return selected if selected is not None else _CONFIGS[config_identity()]["language"]


@contextmanager
def use_language(settings):
    token = _LANGUAGE_OVERRIDE.set(settings)
    try:
        yield
    finally:
        _LANGUAGE_OVERRIDE.reset(token)


class RuntimeMapping(Mapping):
    def __init__(self, read):
        self.read = read

    def __getitem__(self, key):
        return self.read()[key]

    def __iter__(self):
        return iter(self.read())

    def __len__(self):
        return len(self.read())


class RuntimeSet(Set):
    def __init__(self, read):
        self.read = read

    def __contains__(self, item):
        return item in self.read()

    def __iter__(self):
        return iter(self.read())

    def __len__(self):
        return len(self.read())


UNIT_ALIAS = RuntimeMapping(lambda: language()["unit_spellings"])
UNIT_BASE = RuntimeMapping(lambda: {alias: (base[0], base[1], base[2] if len(base) > 2 else 0.0)
                                   for alias, base in language()["unit_bases"].items()})
UNIT_NAMES = RuntimeMapping(lambda: language().get("unit_names", {}))
UNIT_STANDARD = RuntimeMapping(lambda: language().get("unit_standard", {}))
BOOL_SET = RuntimeSet(lambda: set(language()["boolean_values"]))


def unit_name(unit, value=None):
    singular, plural = UNIT_NAMES.get(unit, (unit, unit))
    return singular if value == 1 else plural


def standard_quantity(value, unit):
    if unit not in UNIT_STANDARD:
        return value, unit
    standard, factor = UNIT_STANDARD[unit]
    return round(value * factor, 4), standard


def _merged(shared, override):
    out = dict(shared)
    for key, value in override.items():
        out[key] = (_merged(out[key], value)
                    if isinstance(value, dict) and isinstance(out.get(key), dict) else value)
    return out


_RUNTIME_CONFIG = ContextVar("hybrid_runtime_config", default=CONFIG_PATH)
_CONFIGS = {CONFIG_PATH: _CONFIG}


def config_identity():
    """The immutable configuration selected for this request or training job."""
    return _RUNTIME_CONFIG.get()


@contextmanager
def use_runtime(config_path):
    """Select an immutable extractor configuration without changing other requests."""
    path = Path(config_path).expanduser().resolve()
    if path not in _CONFIGS:
        settings = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(settings.get("families"), dict) or not settings["families"]:
            raise ValueError("extractor configuration needs at least one category")
        _CONFIGS[path] = settings
    token = _RUNTIME_CONFIG.set(path)
    try:
        yield
    finally:
        _RUNTIME_CONFIG.reset(token)


def family_names():
    return list(_CONFIGS[config_identity()]["families"])


_MERGED = {}


def load_config(family=None):
    path = config_identity()
    settings = _CONFIGS[path]
    name = family or settings["family"]["default"]
    if name not in settings["families"]:
        raise ValueError("unknown product family %r (configured: %s)"
                         % (name, ", ".join(settings["families"])))
    key = (path, name)
    if key not in _MERGED:
        cfg = _merged({k: v for k, v in settings.items() if k != "families"},
                      settings["families"][name])
        cfg["families"], cfg["family_name"] = settings["families"], name
        cfg["_config_path"] = str(path)
        # Existing preparation modules join ROOT / path. Absolute paths preserve that
        # API while resolving each isolated bundle relative to its own configuration.
        if path != CONFIG_PATH:
            for field in ("derived_dir", "ner_path", "data_path", "reviewed_values_path"):
                if cfg.get(field):
                    cfg[field] = str((path.parent / cfg[field]).resolve())
            for section, fields in {"family": ("profile_path",),
                                    "taxonomy": ("profile_path", "source"),
                                    "gold": ("path", "base_model"),
                                    "search_log": ("path",),
                                    "value_rules": ("path",)}.items():
                if section not in cfg:
                    continue
                cfg[section] = dict(cfg[section])
                for field in fields:
                    value = cfg[section].get(field)
                    # A Hugging Face base model identifier is not a local file path.
                    if value and not (section == "gold" and field == "base_model"):
                        cfg[section][field] = str((path.parent / value).resolve())
        _MERGED[key] = cfg
    return _MERGED[key]


def derived_path(cfg, *parts):
    return ROOT / cfg["derived_dir"].format(family=cfg["family_name"]) / Path(*parts)


def artifact_path(cfg):
    return derived_path(cfg, "model.json")


def cli_family(argv):
    argv = list(argv)
    if "--all" in argv:
        argv.remove("--all")
        return family_names(), argv
    if "--family" in argv:
        index = argv.index("--family")
        if index + 1 >= len(argv):
            raise SystemExit("--family needs a name (configured: %s)"
                             % ", ".join(family_names()))
        name = argv[index + 1]
        del argv[index:index + 2]
        return [load_config(name)["family_name"]], argv
    return [load_config()["family_name"]], argv


def load_dictionary(cfg):
    """Column header -> attribute ID. Identity until an official dictionary is configured.

    When the real dictionary arrives, this is the only function that should change.
    """
    path = derived_path(cfg, cfg["dictionary_path"])
    if not path.exists():
        return {}
    return {str(k): str(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}


def parse_number(text):
    """'9', '9.5', '1/2' -> float, else None."""
    m = re.fullmatch(r"(?:(\d+)-)?(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)", text)
    if m:
        whole = float(m.group(1)) if m.group(1) else 0.0
        denominator = float(m.group(3))
        value = whole + float(m.group(2)) / denominator if denominator else float("nan")
        return value if math.isfinite(value) else None
    try:
        value = float(text)
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def format_number(value):
    """Full-precision decimal. '%g' drops to 6 significant digits, so 1234567 and
    1234568 would collapse onto one key."""
    text = ("%.10f" % value).rstrip("0").rstrip(".")
    return text or "0"


def canon_token(text):
    """Canonical form of one token: numbers to %g, unit spellings to one alias."""
    low = text.lower().strip()
    alias = UNIT_ALIAS.get("".join(low.split()))
    if alias:
        return alias
    num = parse_number(low)
    return format_number(num) if num is not None else low


def to_base(magnitude, unit):
    base = UNIT_BASE[unit]
    return magnitude * base[1] + base[2]


def from_base(magnitude, unit):
    base = UNIT_BASE[unit]
    return (magnitude - base[2]) / base[1]


@spacy.Language.component("canonicalize")
def _canonicalize(doc):
    merged = set()
    with doc.retokenize() as retokenizer:
        for token in doc[:-2]:
            hyphen, fraction = doc[token.i + 1], doc[token.i + 2]
            if token.text.isdigit() and hyphen.text == "-" and not token.whitespace_ \
                    and not hyphen.whitespace_ and re.fullmatch(r"\d+/\d+", fraction.text):
                retokenizer.merge(doc[token.i:token.i + 3])
                merged.update((token.i, hyphen.i, fraction.i))
        for token in doc[:-1]:
            if {token.i, token.i + 1} & merged:
                continue
            joined = (token.text + doc[token.i + 1].text).lower()
            if not token.text.isalnum() and joined in UNIT_ALIAS \
                    and not (token.i and doc[token.i - 1].text + token.text in UNIT_ALIAS):
                retokenizer.merge(doc[token.i:token.i + 2])
    for token in doc:
        token.norm_ = canon_token(token.text)
    return doc


def make_nlp():
    """Tagger + lemmatizer only: parser and NER cost time and buy nothing here."""
    nlp = spacy.load("en_core_web_sm", disable=["parser", "ner"])
    # Split '5mil' into '5' + 'mil'; the default tokenizer keeps it as one token.
    infixes = list(nlp.Defaults.infixes) + [r"(?<=[0-9])(?=[^\W\d_])"]
    nlp.tokenizer.infix_finditer = compile_infix_regex(infixes).finditer
    nlp.add_pipe("canonicalize", last=True)
    return nlp


def key_of(doc_or_span):
    """Space-joined canonical norms, the lookup key for a value or a query span."""
    return " ".join(t.norm_ for t in doc_or_span if not t.is_space and t.norm_.strip())


def quantity_of(key):
    """'15 ga' -> (base magnitude, base unit, unit as written, magnitude as written).

    The base magnitude makes ranges comparable across unit spellings; the written
    magnitude is what a caller should show back to the user.
    """
    parts = key.split()
    if not 1 <= len(parts) <= 2:
        return None
    num = parse_number(parts[0])
    if num is None:
        return None
    if len(parts) == 1:
        return (num, "", "", num)
    if parts[1] not in UNIT_BASE:
        return None
    return (to_base(num, parts[1]), UNIT_BASE[parts[1]][0], parts[1], num)


TEXT_SEPARATOR = " | "   # keeps an n-gram from straddling two text columns


def null_set(cfg):
    return {v.lower().strip() for v in cfg["null_values"]}


def attribute_columns(header, cfg):
    """Column indices that carry learnable attributes."""
    skip = set(cfg["text_columns"]) | set(cfg["ignored_columns"]) | {cfg["id_column"]}
    return [i for i, h in enumerate(header) if h and h not in skip]


def join_text(row):
    return TEXT_SEPARATOR.join(v for v in row if isinstance(v, str) and v.strip())


def is_test_row(row_id, pct):
    return int(hashlib.sha256(str(row_id).encode()).hexdigest()[:8], 16) % 100 < pct


def read_frame(cfg, sheet):
    """Positional columns so duplicate headers survive intact (pandas would mangle them)."""
    raw = pd.read_excel((ROOT / cfg["data_path"]).resolve(), sheet_name=sheet["name"],
                        header=None, dtype=str, skiprows=sheet["header_row"] - 1)
    header = [str(h).strip() if pd.notna(h) else "" for h in raw.iloc[0]]
    df = raw.iloc[1:].reset_index(drop=True)
    df.columns = range(len(header))
    return df, header


def _padded(value, separator):
    """The string a separator is matched against.

    A word separator carries its own spaces, so the value is padded to give the first
    and last token a whitespace boundary too; a punctuation separator matches anywhere.
    """
    return " %s " % value if separator != separator.strip() else str(value)


def separator_candidates(counts, min_cells, max_words):
    """Every string that could be separating list items in these values.

    Two families, both read off the data so that no separator is ever named in code:
    the punctuation characters the values contain, and the short runs of whole words
    that appear inside enough of them to be a phrase rather than a value.
    """
    chars, grams = set(), defaultdict(int)
    for value, count in counts.items():
        for ch in value:
            if not ch.isalnum() and not ch.isspace():
                chars.add(ch)
        tokens = value.split()
        for width in range(1, max_words + 1):
            # A separator needs content on both sides, so never the first or last token.
            for i in range(1, len(tokens) - width):
                run = tokens[i:i + width]
                if all(t.isalpha() for t in run):
                    grams[" %s " % " ".join(run)] += count
    return sorted(chars) + sorted(g for g, n in grams.items() if n >= min_cells)


def split_on(value, separators):
    """Split a cell on every separator learned for its column; empty parts dropped."""
    parts = [str(value)]
    for separator in separators:
        parts = [piece for part in parts
                 for piece in _padded(part, separator).split(separator)]
    return [p.strip() for p in parts if p.strip()]


def _separator_share(counts, separator, require_all):
    """(cells this separator splits, share of them whose parts the column writes alone)."""
    alone = {v.lower() for v in counts if separator not in _padded(v, separator)}
    total = agreeing = 0
    for value, count in counts.items():
        parts = [p.strip() for p in _padded(value, separator).split(separator)]
        if len(parts) < 2 or not all(parts):
            continue
        total += count
        test = all if require_all else any
        if test(p.lower() in alone for p in parts):
            agreeing += count
    return total, (agreeing / total if total else 0.0)


def canon(value):
    """One comparable string, canonicalised the way values were canonicalised at training.

    Numbers collapse to one spelling ('8.0' and '8' both become '8') and unit spellings
    to one alias ('mils' -> 'mil'), so a predicted magnitude can be compared with a
    catalogue cell without falling back to substring matching. A decimal point between
    two digits survives; every other punctuation mark becomes a separator.
    """
    text = re.sub(r"(?<![0-9])\.(?![0-9])", " ", str(value).lower())
    text = re.sub(r"[^a-z0-9./]+", " ", text)
    return " ".join(canon_token(t) for t in text.split()).strip()


def value_set(raw, separators):
    """A cell -> the set of values it actually asserts.

    Splitting a list cell on the separator learned for its column and comparing by set
    membership is what stops 'Cold' being scored as a miss against 'Abrasion, Cold,
    Water' -- and what stops 'Knit' being scored as a hit against 'Knit Wrist', which
    bidirectional substring matching used to allow.
    """
    return {c for c in (canon(p) for p in split_on(raw, separators)) if c}


def learn_delimiters(groups, min_cells, proof_share, apply_share, max_words):
    """(proven, applied) -- how each column writes more than one value in one cell.

    Learned in two stages, because the evidence for *what* separates values is much
    easier to find than the evidence for *where* it is used.

    Stage one is strict and per column: a candidate joins the table's separator
    vocabulary only where nearly every part it produces is something that column also
    writes on its own. 'Abrasion, Cold' passes because both halves are whole values
    elsewhere in that column. A range ('13-15'), a compound name ('Black-Gray') and a
    decimal point all fail, because their halves never stand alone -- and so does a
    relation dressed as a separator: ' Coated ' in 'Nitrile Coated Nylon' reaches only
    0.53 where every real separator in this catalogue clears 0.99.

    Stage two spends that vocabulary: a separator already proven somewhere is accepted
    in another column when at least one part it produces stands alone there. This is
    what reads 'XL or Size 10' as the size XL -- the numeric half is not a value of
    that column, so the strict test alone would never split it -- while a character
    that was never proven anywhere is still never applied.

    The two stages are returned separately because they answer different questions.
    `proven` is what may be split into new vocabulary at training time, where a wrong
    split invents a value the extractor will then assert: 'Assembly, Automotive' under
    Application only clears the loose test, and splitting it taught the extractor to
    read the 'work' in 'leather work gloves' as an Application. `applied` is what may
    be credited when scoring a cell we already hold, where the risk runs the other way
    and refusing to split 'Abrasion, Cold, Water' scores a correct 'Cold' as a miss.
    """
    counted = {group: Counter(values) for group, values in groups.items()}
    vocabulary = set()
    for counts in counted.values():
        for separator in separator_candidates(counts, min_cells, max_words):
            total, share = _separator_share(counts, separator, True)
            if total >= min_cells and share >= proof_share:
                vocabulary.add(separator)

    proven, applied = {}, {}
    for group, counts in counted.items():
        for target, require_all, threshold in ((proven, True, proof_share),
                                               (applied, False, apply_share)):
            kept = []
            for separator in sorted(vocabulary):
                total, share = _separator_share(counts, separator, require_all)
                if total >= min_cells and share >= threshold:
                    kept.append(separator)
            if kept:
                target[group] = kept
    return proven, applied


def _clean_series(series):
    return series.str.replace("\xa0", " ", regex=False).str.strip().str.lstrip("'")


def tidy_values(df, cols, nulls, delimiters=None, cfg=None):
    """Wide attribute columns -> tidy (row, column index, raw value) frame, nulls dropped.

    `delimiters` maps column index -> list-separator characters. Pass the set learned on
    the training rows; when it is omitted it is learned from the frame in hand.
    """
    # pandas 3.0 keeps NaN in stack(); dropping them here avoids carrying ~90% dead
    # rows through the split/explode/normalize chain below.
    long = (df[cols].stack().dropna().rename("raw").reset_index()
            .rename(columns={"level_0": "row", "level_1": "col"}))
    long["raw"] = _clean_series(long["raw"])
    long = long[long["raw"].str.len() > 0]
    long = long[~long["raw"].str.lower().isin(nulls)]
    if delimiters is None:
        cfg = cfg or load_config()
        delimiters, _ = learn_delimiters(
            {c: group.tolist() for c, group in long.groupby("col")["raw"]},
            cfg["separator_min_cells"], cfg["separator_proof_share"],
            cfg["separator_apply_share"], cfg["separator_max_words"])
    long = long.assign(raw=[split_on(raw, delimiters.get(col, ()))
                            for raw, col in zip(long["raw"], long["col"])]).explode("raw")
    long = long[long["raw"].notna() & (long["raw"].str.len() > 0)]
    return long[~long["raw"].str.lower().isin(nulls)]


def load_log_events(cfg):
    """[(query, sku)] from the production search log, for distant supervision."""
    log = cfg.get("search_log")
    if not log:
        return []
    path = (ROOT / log["path"]).resolve()
    if not path.exists():
        return []
    pattern = re.compile(log["sku_pattern"])
    events = []
    for record in json.loads(path.read_text(encoding="utf-8")):
        query = (record.get(log["query_field"]) or "").strip()
        found = pattern.search(record.get(log["result_url_field"]) or "")
        if query and found:
            events.append((query, found.group(1)))
    return events


def log_query_split(query, pct):
    """Held out from synonym learning, by query text so a repeated query cannot straddle."""
    return int(hashlib.sha256(query.lower().encode()).hexdigest()[:8], 16) % 100 < pct


def _query_grams(query, max_words):
    """The canonical unigrams and n-grams of a query, as the extractor would key them."""
    words = [w for w in (canon_token(t) for t in
                         re.sub(r"[^a-z0-9./]+", " ", query.lower()).split()) if w]
    grams = set(words)
    for width in range(2, max_words + 1):
        grams |= {" ".join(words[i:i + width]) for i in range(len(words) - width + 1)}
    return grams


def learn_synonyms(events, products, forms, cfg):
    """{'token|attribute': value} -- what a shopper's word turns out to mean.

    Distant supervision from the production search log. Nobody labelled 'winter', but
    shoppers who typed it added products whose Protection Type is Cold far more often
    than chance, and that is a fact about this catalogue rather than about English. The
    association is scored by pointwise mutual information so that a value which is
    simply common everywhere cannot win on frequency alone.

    Only one value is kept per (token, attribute): the attribute is not in question at
    lookup time, because the model has already chosen it, so the only question left is
    which value of that attribute the word names. Tokens the catalogue already writes
    under that attribute are dropped -- the catalogue path handles those and does it
    with real evidence. Ties are dropped rather than broken arbitrarily.
    """
    settings = cfg["synonyms"]
    joint, token_count, value_count, total = (defaultdict(int), defaultdict(int),
                                              defaultdict(int), 0)
    for query, sku in events:
        product = products.get(sku)
        if product is None or log_query_split(query, settings["holdout_pct"]):
            continue
        grams = _query_grams(query, cfg["max_form_tokens"])
        pairs = {(attr, value) for attr, values in product.items() for value in values}
        for gram in grams:
            token_count[gram] += 1
            for pair in pairs:
                joint[(gram, pair)] += 1
        for pair in pairs:
            value_count[pair] += 1
        total += 1
    if not total:
        return {}, 0

    ranked = defaultdict(list)
    for (gram, (attr, value)), count in joint.items():
        if count < settings["min_count"]:
            continue
        pmi = math.log((count / total)
                       / ((token_count[gram] / total) * (value_count[(attr, value)] / total)))
        if pmi < settings["min_pmi"]:
            continue
        ranked[(gram, attr)].append((pmi, count, value))

    learned = {}
    for (gram, attr), candidates in ranked.items():
        candidates.sort(reverse=True)
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            continue                      # no evidence to prefer either reading
        entry = forms.get(gram)
        if entry and attr in entry["attrs"]:
            continue                      # the catalogue already answers this
        learned["%s|%s" % (gram, attr)] = candidates[0][2]
    return learned, total


def _new_counts():
    return {"forms": defaultdict(lambda: defaultdict(int)),
            "display": defaultdict(lambda: defaultdict(int)),
            "cues": defaultdict(lambda: defaultdict(int)),
            "units": defaultdict(lambda: defaultdict(int)),
            "ranges": {}, "seen_values": defaultdict(set),
            "designations": {"base": defaultdict(int), "filled": defaultdict(int),
                             "code_rows": defaultdict(int),
                             "joint": defaultdict(int), "code_filled": defaultdict(int)}}


def _training_rows(cfg, sheet):
    df, header = read_frame(cfg, sheet)
    id_col = header.index(cfg["id_column"])
    keep = ~df[id_col].isna() & ~df[id_col].map(
        lambda v: is_test_row(v, cfg["test_split_pct"]))
    return df[keep].reset_index(drop=True), header


def _separators(df, attr_cols, nulls, cfg):
    values = {c: _clean_series(df[c].dropna()).tolist() for c in attr_cols}
    values = {c: [v for v in vals if v and v.lower() not in nulls]
              for c, vals in values.items()}
    return learn_delimiters(values, cfg["separator_min_cells"],
                            cfg["separator_proof_share"], cfg["separator_apply_share"],
                            cfg["separator_max_words"])


def _collect_products(products, df, header, attr_cols, applied, dictionary, sku_col):
    """Training products as value sets, keyed by the SKU the search log joins on."""
    for row in df.itertuples(index=False, name=None):
        sku = row[sku_col]
        if not isinstance(sku, str) or not sku.strip():
            continue
        product = products.setdefault(sku.strip(), {})
        for column in attr_cols:
            if isinstance(row[column], str) and row[column].strip():
                values = value_set(row[column], applied.get(column, ()))
                if values:
                    product.setdefault(
                        dictionary.get(header[column], header[column]), set()).update(values)


def _keyed_values(long, nlp, header, dictionary, max_tokens):
    """Canonical IDs are applied here, not at output time: two columns that are one
    attribute must pool their counts, or the merge changes the label without changing
    the ranking it exists to fix."""
    spellings = long["raw"].unique().tolist()
    keys = dict(zip(spellings, (key_of(d) for d in nlp.pipe(spellings, batch_size=2000))))
    long["key"] = long["raw"].map(keys)
    long = long[(long["key"].str.len() > 0) & (long["key"].str.count(" ") < max_tokens)]
    long["attr"] = long["col"].map(lambda c: dictionary.get(header[c], header[c]))
    return long


def _tally_values(counts, long, min_count):
    pair_counts = long.groupby(["key", "attr"]).size()
    for (key, attribute), count in pair_counts.items():
        counts["forms"][key][attribute] += int(count)
        counts["seen_values"][attribute].add(key)
    for (key, raw), count in long.groupby(["key", "raw"]).size().items():
        counts["display"][key][raw] += int(count)
    for (key, attribute), count in pair_counts.items():
        if count < min_count:
            continue
        quantity = quantity_of(key)
        if not quantity:
            continue
        if quantity[2]:
            counts["units"][attribute][quantity[2]] += 1
        bounds = "%s|%s" % (attribute, quantity[1])
        low, high = counts["ranges"].get(bounds, (quantity[0], quantity[0]))
        counts["ranges"][bounds] = (min(low, quantity[0]), max(high, quantity[0]))


def _tally_text_alignment(counts, nlp, df, text_cols, long, cue_sides):
    """Find each row's own values inside that row's own prose."""
    row_values = defaultdict(lambda: defaultdict(set))
    for record in long.itertuples(index=False):
        row_values[record.row][record.key].add(record.attr)
    texts = df[text_cols].apply(join_text, axis=1)
    pairs = [(text, index) for index, text in texts.items()
             if text.strip() and row_values.get(index)]
    for doc, index in nlp.pipe(pairs, as_tuples=True, batch_size=200):
        norms = [t.norm_ for t in doc]
        lemmas = [t.lemma_.lower() for t in doc]
        for key, attributes in row_values[index].items():
            if len(attributes) != 1:
                continue
            attribute, parts = next(iter(attributes)), key.split()
            for position in range(len(norms) - len(parts) + 1):
                if norms[position:position + len(parts)] != parts:
                    continue
                counts["forms"][key][attribute] += 1
                after = position + len(parts)
                if "before" in cue_sides and position and lemmas[position - 1].isalpha():
                    counts["cues"][attribute][lemmas[position - 1]] += 1
                if "after" in cue_sides and after < len(lemmas) and lemmas[after].isalpha():
                    counts["cues"][attribute][lemmas[after]] += 1
                break


def code_segments(part):
    found = set()
    for piece in re.split(r"[\s\-/.,()]+", str(part).upper()):
        series = re.match(r"^\d{3,}(?=[A-Z])", piece)
        if series:
            piece = piece[series.end():]
        if len(piece) >= 2 and re.search(r"[A-Z]", piece):
            found.add(piece.lower())
    return found


def _tally_designations(counts, df, header, attr_cols, dictionary, nulls, cfg):
    settings = cfg.get("designations")
    if not settings or settings["column"] not in header:
        return
    source = header.index(settings["column"])
    excluded = set(settings.get("exclude_attributes", ()))
    columns = [c for c in attr_cols
               if df[c].nunique(dropna=True) <= settings["max_distinct_values"]
               and dictionary.get(header[c], header[c]) not in excluded]
    tally = counts["designations"]
    for row in df.itertuples(index=False, name=None):
        codes = code_segments(row[source]) if isinstance(row[source], str) else set()
        for code in codes:
            tally["code_rows"][code] += 1
        for column in columns:
            value = row[column]
            if not isinstance(value, str) or value.strip().lower() in nulls:
                continue
            attribute = dictionary.get(header[column], header[column])
            pair = (attribute, value.strip())
            tally["base"][pair] += 1
            tally["filled"][attribute] += 1
            for code in codes:
                tally["joint"][(code, pair)] += 1
                tally["code_filled"][(code, attribute)] += 1


def _build_designations(counts, cfg):
    settings = cfg.get("designations")
    if not settings:
        return {}
    tally, out = counts["designations"], defaultdict(list)
    for (code, (attribute, value)), joint in tally["joint"].items():
        of = tally["code_filled"][(code, attribute)]
        if of < settings["min_count"]:
            continue
        if of / tally["code_rows"][code] < settings["min_coverage"]:
            continue
        purity = joint / of
        lift = purity / (tally["base"][(attribute, value)] / tally["filled"][attribute])
        if purity >= settings["min_purity"] and lift >= settings["min_lift"]:
            out[code].append({"attribute": attribute, "value": value, "count": joint,
                              "of": of})
    return {code: sorted(found, key=lambda f: -f["count"] / f["of"])
            for code, found in sorted(out.items())}


def _process_sheet(cfg, sheet, nlp, nulls, dictionary, counts, products, delimiters,
                   attributes):
    df, header = _training_rows(cfg, sheet)
    attr_cols = attribute_columns(header, cfg)
    text_cols = [i for i, h in enumerate(header) if h in set(cfg["text_columns"])]
    attributes.update(dictionary.get(h, h) for h in header if h)

    proven, applied = _separators(df, attr_cols, nulls, cfg)
    for column, separators in applied.items():
        delimiters.setdefault(header[column], sorted(set(separators)))

    sku_column = cfg.get("search_log", {}).get("sku_column")
    if sku_column in header:
        _collect_products(products, df, header, attr_cols, applied, dictionary,
                          header.index(sku_column))
    long = _keyed_values(tidy_values(df, attr_cols, nulls, proven), nlp, header,
                         dictionary, cfg["max_form_tokens"])
    _tally_values(counts, long, cfg["min_count"])
    _tally_text_alignment(counts, nlp, df, text_cols, long, cfg["cue_sides"])
    _tally_designations(counts, df, header, attr_cols, dictionary, nulls, cfg)
    return len(df), {header[c]: sorted(set(v)) for c, v in proven.items()}


def _build_artifact(counts, cfg, delimiters, attributes, train_rows):
    boolean = {a for a, v in counts["seen_values"].items() if v and v <= BOOL_SET}
    min_count = cfg["min_count"]
    model = {"forms": {}, "cues": {}, "train_rows": train_rows, "max_ngram": 1,
             "delimiters": {a: sorted(c) for a, c in sorted(delimiters.items())},
             "split_on": {},
             "attributes": sorted(attributes),
             "units": {a: dict(sorted(u.items())) for a, u in sorted(counts["units"].items())
                       if a not in boolean},
             "ranges": {k: list(v) for k, v in sorted(counts["ranges"].items())
                        if k.split("|")[0] not in boolean}}
    for key, by_attribute in counts["forms"].items():
        kept = {a: c for a, c in by_attribute.items() if c >= min_count and a not in boolean}
        if not kept:
            continue
        display = max(counts["display"][key].items(), key=lambda kv: (kv[1], kv[0]))[0]
        model["forms"][key] = {"attrs": dict(sorted(kept.items())), "display": display}
        model["max_ngram"] = max(model["max_ngram"], len(key.split()))
    for attribute, seen in counts["cues"].items():
        top = sorted(seen.items(),
                     key=lambda kv: (-kv[1], kv[0]))[:cfg["cue_words_per_attribute"]]
        kept = {t: c for t, c in top if c >= min_count}
        if kept and attribute not in boolean:
            model["cues"][attribute] = dict(sorted(kept.items()))
    return model, boolean


def _summarise(model, boolean, proven, synonym_events, elapsed, artifact):
    separators = sorted({repr(c) for v in model["delimiters"].values() for c in v})
    print("family               %s" % model["family"])
    print("train rows           %d" % model["train_rows"])
    print("attributes learned   %d (boolean-only columns skipped: %d)"
          % (len({a for f in model["forms"].values() for a in f["attrs"]}), len(boolean)))
    print("forms                %d  (max n-gram %d)" % (len(model["forms"]), model["max_ngram"]))
    print("list separators      %d columns scored, %d split: %s"
          % (len(model["delimiters"]), len(proven), ", ".join(separators)))
    print("query synonyms       %d learned from %d joined search-log events"
          % (len(model["synonyms"]), synonym_events))
    print("artifact             %s  %.1f KB" % (artifact, artifact.stat().st_size / 1024))
    print("training time        %.2f s" % elapsed)


def main(family=None):
    started = time.perf_counter()
    cfg = load_config(family)
    nlp, nulls, dictionary = make_nlp(), null_set(cfg), load_dictionary(cfg)
    counts, products = _new_counts(), {}
    delimiters, attributes, train_rows, proven = {}, set(), 0, {}

    for sheet in cfg["sheets"]:
        rows, sheet_proven = _process_sheet(cfg, sheet, nlp, nulls, dictionary, counts,
                                            products, delimiters, attributes)
        proven.update(sheet_proven)
        train_rows += rows

    model, boolean = _build_artifact(counts, cfg, delimiters, attributes, train_rows)
    model["family"] = cfg["family_name"]
    model["designations"] = _build_designations(counts, cfg)
    model["split_on"] = {a: sorted(c) for a, c in sorted(proven.items())}
    model["synonyms"], synonym_events = learn_synonyms(
        load_log_events(cfg), products, model["forms"], cfg)

    artifact = artifact_path(cfg)
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(json.dumps(model, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    _summarise(model, boolean, proven, synonym_events, time.perf_counter() - started,
               artifact)


if __name__ == "__main__":
    import sys
    for name in cli_family(sys.argv[1:])[0]:
        main(name)
