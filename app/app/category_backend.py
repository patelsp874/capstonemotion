"""Trusted, approved category-first model serving, isolated to each Flask app."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from threading import Lock

from flask import current_app


class RuntimeUnavailable(RuntimeError):
    """The explicitly prepared serving bundle is absent or inconsistent."""


_services_lock = Lock()
_extension_key = "category_first_backend"


def _inside(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("runtime paths must be relative to the runtime directory")
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("runtime paths must stay inside the runtime directory")
    return path


class CategoryBackend:
    def __init__(self, runtime_dir):
        self.runtime_dir = Path(runtime_dir).expanduser().resolve()
        self._lock = Lock()
        self._bundle = None

    def _load(self):
        from query_pipeline.__main__ import load_bundle
        from query_pipeline.workbooks import load_dictionary

        root = self.runtime_dir
        registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        if not isinstance(registry, dict) or registry.get("format_version") != 1:
            raise ValueError("unsupported runtime registry format")
        entries = registry.get("categories")
        if not isinstance(entries, list) or not entries:
            raise ValueError("runtime registry needs approved categories")
        dictionaries = {}
        hashes = {}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise ValueError("each runtime category needs a name and dictionary")
            name = entry["name"]
            if not name.strip() or name in dictionaries:
                raise ValueError("runtime category names must be nonempty and unique")
            path = _inside(root, entry.get("dictionary"))
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if entry.get("dictionary_sha256", digest) != digest:
                raise ValueError(f"approved dictionary checksum differs for {name}")
            dictionaries[name] = set(load_dictionary(path)[0].values())
            hashes[name] = digest

        model_dir = _inside(root, registry.get("model_dir"))
        manifest_path = model_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        categories = manifest.get("categories", [])
        if (not isinstance(categories, list) or not all(isinstance(name, str) for name in categories)
                or len(categories) != len(set(categories)) or set(categories) != set(dictionaries)):
            raise ValueError("trained model categories differ from the approved runtime registry")
        source_hashes = {name: set() for name in categories}
        for source in manifest.get("sources", []):
            if not isinstance(source, dict) or source.get("category") not in source_hashes:
                raise ValueError("training manifest needs category-qualified dictionary provenance; prepare it again")
            source_hashes[source["category"]].add(source.get("dictionary_sha256"))
        for name, digest in hashes.items():
            if source_hashes[name] != {digest}:
                raise ValueError(f"approved dictionary for {name} differs from the model training dictionary")

        bundle = load_bundle(model_dir)
        _, weights, lookups, aliases = bundle
        if set(weights["router"].classes_) != set(categories) or set(weights["models"]) != set(categories):
            raise ValueError("trained router and span models do not cover the approved categories")
        if set(lookups) != set(categories) or set(aliases) - set(categories):
            raise ValueError("normalization categories differ from the approved categories")
        for name in categories:
            model = weights["models"][name]
            if model is None:
                raise ValueError(f"no attribute model is trained for {name}")
            labels = set(lookups[name])
            for tag in model[1].classes_:
                if str(tag) != "O":
                    labels.add(str(tag).split("::", 1)[1])
            for identity in labels:
                if identity.startswith("ATTRIBUTE::") and identity.partition("::")[2] not in dictionaries[name]:
                    raise ValueError(f"{name}: model attribute is outside the approved dictionary: {identity}")
            if set(aliases.get(name, {})) - dictionaries[name]:
                raise ValueError(f"{name}: normalization aliases include unapproved attributes")
        self._bundle = bundle

    def bundle(self):
        with self._lock:
            if self._bundle is None:
                try:
                    self._load()
                except Exception as exc:
                    raise RuntimeUnavailable(
                        f"Category-first runtime unavailable: {exc}. Prepare a trusted bundle with "
                        "scripts/prepare_demo.py and set CAPSTONE_RUNTIME_DIR to its directory."
                    ) from exc
            return self._bundle

    def health(self):
        manifest = self.bundle()[0]
        return {"status": "ok", "backend": "category-first", "model": True,
                "categories": manifest["categories"],
                "reviewed_queries": manifest.get("reviewed_queries"),
                "score_note": "Model scores are not calibrated probabilities."}

    def predict(self, query):
        bundle = self.bundle()
        from query_pipeline.__main__ import predict_one

        return predict_one(bundle, query)


def backend_for_runtime(runtime_dir):
    """Select the backend declared by an immutable bundle; old bundles stay usable."""
    root = Path(runtime_dir).expanduser().resolve()
    try:
        registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        registry = {}
    # Legacy serving is selected only by an actual legacy registry. Missing or
    # malformed default bundles must point operators to hybrid preparation.
    if (isinstance(registry, dict) and registry.get("format_version") == 1
            and registry.get("backend", "category-first") == "category-first"):
        return CategoryBackend(root)
    from .hybrid_backend import HybridBackend
    return HybridBackend(root)


def get_backend():
    app = current_app._get_current_object()
    from .workflow_store import selected_runtime, storage_root

    with _services_lock:
        fallback = (app.config.get("CAPSTONE_RUNTIME_DIR") or os.environ.get("CAPSTONE_RUNTIME_DIR")
                    or Path(app.instance_path) / "hybrid-demo")
        if _extension_key not in app.extensions:
            app.extensions[_extension_key] = backend_for_runtime(fallback)
        previous = app.extensions[_extension_key]
        try:
            selected = selected_runtime(storage_root(app))
            if selected and selected != previous.runtime_dir:
                candidate = backend_for_runtime(selected)
                candidate.health()  # Validate completely before replacing this worker's cache.
                app.extensions[_extension_key] = candidate
        except Exception as exc:
            app.logger.error("Model selection could not load; retaining previous backend: %s", exc)
        return app.extensions[_extension_key]
