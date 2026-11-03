"""Flask adapter for the catalog-backed hybrid query predictor."""
from flask import Blueprint, current_app, jsonify, request

from .category_backend import RuntimeUnavailable, get_backend

bp = Blueprint("extract", __name__, url_prefix="/api/extract")
MAX_QUERY_CHARS = 512


@bp.get("/health")
def health():
    try:
        return jsonify(get_backend().health())
    except RuntimeUnavailable as exc:
        current_app.logger.warning("extractor unavailable: %s", exc)
        return jsonify(status="degraded", backend="unavailable", model=False, error=str(exc)), 503


@bp.route("", methods=["GET", "POST"])
@bp.route("/", methods=["GET", "POST"])
def extract():
    body = request.get_json(silent=True) if request.method == "POST" else request.args
    if not isinstance(body, dict):
        return jsonify(error="provide a JSON object with a text 'query'"), 400
    if any(name in body for name in ("family", "category")):
        return jsonify(error="family/category overrides are unsupported; the extractor selects the category"), 400
    query = body.get("query", body.get("q"))
    if not isinstance(query, str) or not query.strip():
        return jsonify(error="provide a nonempty text 'query'"), 400
    if len(query) > MAX_QUERY_CHARS:
        return jsonify(error=f"query longer than {MAX_QUERY_CHARS} characters"), 413
    try:
        return jsonify(get_backend().predict(query))
    except RuntimeUnavailable as exc:
        current_app.logger.warning("extractor unavailable: %s", exc)
        return jsonify(error="extraction unavailable", detail=str(exc)), 503
    except Exception:
        current_app.logger.exception("hybrid extraction failed")
        return jsonify(error="extraction failed"), 500
