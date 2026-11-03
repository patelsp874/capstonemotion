#!/usr/bin/env python3
"""Start the local Flask query testing page with a prepared trusted runtime."""
import argparse
import os
from pathlib import Path

from app import create_app
from app.category_backend import get_backend, RuntimeUnavailable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path)
    parser.add_argument("--storage-dir", type=Path, help="Private writable workflow storage (default: instance/hybrid-workflow)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    args = parser.parse_args()
    app = create_app()
    if args.runtime_dir:
        app.config["CAPSTONE_RUNTIME_DIR"] = str(args.runtime_dir.resolve())
    if args.storage_dir:
        app.config["CAPSTONE_STORAGE_DIR"] = str(args.storage_dir.resolve())
    try:
        with app.app_context():
            health = get_backend().health()
    except RuntimeUnavailable as exc:
        parser.exit(1, f"{exc}\n")
    print("Categories: " + ", ".join(health["categories"]))
    print(f"Management pages: http://127.0.0.1:{args.port}/workbooks")
    print(f"Query demo: http://127.0.0.1:{args.port}/demo")
    app.run(host="127.0.0.1", port=args.port, debug=False)


if __name__ == "__main__":
    main()
