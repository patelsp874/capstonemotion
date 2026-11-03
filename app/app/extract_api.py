# Query attribute extraction endpoint.
#
#   POST /api/extract  {"query": "large nitrile glove 15 gauge"}
#
#
# The extractor is imported on first use, not at boot: it loads spaCy and the catalog
# artifact, which would otherwise slow every container start and make /healthz depend on
# model files. A deployment without the fine-tuned weights still answers here, using the
# catalog rules alone (see extractor/extract_ner.py).
from flask import Blueprint, current_app, jsonify, request

bp = Blueprint("extract", __name__, url_prefix="/api/extract")

MAX_QUERY_CHARS = 512
_engine = {}


def _extractor():
    if not _engine:
        from . import extractor
        _engine["extract"] = extractor.extract
        _engine["spell_units"] = extractor.spell_units
        _engine["model_available"] = extractor.model_available
        _engine["models_available"] = extractor.models_available
        _engine["trained_families"] = extractor.trained_families
        _engine["family_names"] = extractor.family_names
    return _engine


def _param(*names):
    body = (request.get_json(silent=True) or {}) if request.method == "POST" else request.args
    return next((body.get(name) for name in names if body.get(name)), "")


@bp.get("/health")
def health():
    try:
        engine = _extractor()
        return jsonify(status="ok", model=engine["model_available"](),
                       models=engine["models_available"](),
                       families=engine["trained_families"]())
    except Exception as exc:  # noqa: BLE001 - report degraded rather than 500
        current_app.logger.warning("extractor unavailable: %s", exc)
        return jsonify(status="degraded", error=str(exc)), 503


@bp.route("", methods=["GET", "POST"])
@bp.route("/", methods=["GET", "POST"])
def extract():
    query = str(_param("query", "q")).strip()
    family = str(_param("family")).strip() or None
    if not query:
        return jsonify(error="provide a 'query'"), 400
    if len(query) > MAX_QUERY_CHARS:
        return jsonify(error="query longer than %d characters" % MAX_QUERY_CHARS), 413
    try:
        engine = _extractor()
        if family and family not in engine["trained_families"]():
            known = family in engine["family_names"]()
            return jsonify(error=("family %r is configured but not trained" if known
                                  else "unknown family %r") % family,
                           families=engine["trained_families"]()), 400
        return jsonify(engine["spell_units"](engine["extract"](query, family)))
    except Exception as exc:  # noqa: BLE001 - a bad query must not take the service down
        current_app.logger.exception("extraction failed")
        return jsonify(error="extraction failed", detail=str(exc)), 500
