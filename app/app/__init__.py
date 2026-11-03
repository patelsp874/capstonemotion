# attributeextractor — Flask application package.
#
# This is YOUR code (the platform owns .devops/). The package layout:
#   app/__init__.py — the application factory (create_app) + health routes
#   app/db.py       — the SQLAlchemy 2.x engine built from DATABASE_URL (+ degrade logic)
#   app/items.py    — the sample CRUD blueprint (/api/items)
#   app/extract_api.py — query attribute extraction (/api/extract)
#   app/category_backend.py — category-first model and approved dictionary loading
#
#   GET /healthz : 200 "ok" — liveness/readiness; the platform chart's probes hit THIS
#                  path, so it is cheap and DB-independent (stays green with no DATABASE_URL).
#   GET /health  : JSON alias of /healthz (convenience).
#   GET /api/health : DB-aware — reports whether DATABASE_URL is configured/reachable.
#   /api/items   : sample CRUD (see app/items.py); returns 503 until DATABASE_URL is set.
#   /api/extract : POST {"query": "..."} -> category, extractions, and review candidates.
from flask import Flask, jsonify

from .db import db_status, ensure_schema
from .extract_api import bp as extract_bp
from .items import bp as items_bp
from .workflow import bp as workflow_bp

__version__ = "0.0.0"


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024

    @app.get("/")
    def root():
        # So a student's first visit to the app's own URL isn't a 404. API-only
        # backend: no UI lives here (a fullstack layout's frontend owns "/" instead).
        return jsonify(
            service="attributeextractor",
            status="running",
            hints=["/healthz", "/api/health", "/api/items", "/api/extract"],
        )


    @app.get("/demo")
    def demo():
        # Client demo page: a search bar over /api/extract (see app/static/demo.html).
        return app.send_static_file("demo.html")

    
    @app.get("/healthz")
    def healthz():
        # Liveness/readiness probe — always 200 while the process is up, and INDEPENDENT
        # of the database (the platform probes call this). Plain text, like the contract.
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    @app.get("/api/health")
    def api_health():
        # DB-aware health — reports configured/reachable without leaking the connection.
        return jsonify(status="ok", db=db_status())

    app.register_blueprint(items_bp)
    app.register_blueprint(extract_bp)
    app.register_blueprint(workflow_bp)

    # Idempotent schema bootstrap so a fresh app works out of the box once DATABASE_URL is
    # set. No-op when unset. For real schema changes use migrations (see migrations/README).
    try:
        ensure_schema()
    except Exception as exc:  # noqa: BLE001 - boot must not crash on a transient DB hiccup
        app.logger.warning("schema bootstrap skipped: %s", exc)

    return app
