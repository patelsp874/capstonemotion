# Query attribute extraction endpoint.
#
#   POST /api/extract  {"query": "large nitrile glove 15 gauge"}
#   GET  /api/extract?query=...
#   GET  /api/extract/health : whether the span model is deployed alongside the rules
#
# This service reads a search query and reports the attributes it asserts, each with the
# evidence behind it. It does NOT search for or return products.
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
        _engine["model_available"] = extractor.model_available
    return _engine


def _query_text():
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        return body.get("query") or body.get("q") or ""
    return request.args.get("query") or request.args.get("q") or ""


@bp.get("/health")
def health():
    try:
        return jsonify(status="ok", model=_extractor()["model_available"]())
    except Exception as exc:  # noqa: BLE001 - report degraded rather than 500
        current_app.logger.warning("extractor unavailable: %s", exc)
        return jsonify(status="degraded", error=str(exc)), 503


@bp.route("", methods=["GET", "POST"])
@bp.route("/", methods=["GET", "POST"])
def extract():
    query = str(_query_text()).strip()
    if not query:
        return jsonify(error="provide a 'query'"), 400
    if len(query) > MAX_QUERY_CHARS:
        return jsonify(error="query longer than %d characters" % MAX_QUERY_CHARS), 413
    try:
        return jsonify(_extractor()["extract"](query))
    except Exception as exc:  # noqa: BLE001 - a bad query must not take the service down
        current_app.logger.exception("extraction failed")
        return jsonify(error="extraction failed", detail=str(exc)), 500
