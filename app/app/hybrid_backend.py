"""Validated, immutable serving bundles for the catalog-backed DistilBERT hybrid."""
from __future__ import annotations

from collections import OrderedDict
import copy
import json
from pathlib import Path
from threading import Lock

from .category_backend import RuntimeUnavailable, _inside
from .workflow_store import digest as file_digest

SCORE_NOTE = "Model and catalog scores are evidence scores; calibration does not establish held-out accuracy."
REQUESTS = {"eq": "Wanted", "ne": "Excluded", "ge": "At least", "le": "At most",
            "gt": "More than", "lt": "Less than", "between": "Between"}
ROLE_NAMES = {"CATEGORY": "PRODUCT_TYPE", "IDENTIFIER": "PART_NUMBER"}
MAX_CACHED_ANSWERS = 512
CLOUD_DOWN = "cloud model service did not answer"


class HybridBackend:
    def __init__(self, runtime_dir):
        self.runtime_dir = Path(runtime_dir).expanduser().resolve()
        self._lock = Lock()
        self._registry = None
        self._config_path = None
        self._models = {}
        self._answers = OrderedDict()
        self._answers_lock = Lock()

    def _load(self):
        from query_pipeline.workbooks import load_dictionary
        from .extractor import extract_hybrid, extract_ner
        from .extractor.train import load_config, use_runtime

        root = self.runtime_dir
        registry = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        if registry.get("format_version") != 2 or registry.get("backend") != "hybrid":
            raise ValueError("unsupported hybrid runtime registry")
        files = registry.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError("hybrid runtime needs a complete file checksum inventory")
        for relative, digest in files.items():
            path = _inside(root, relative)
            if not isinstance(digest, str) or file_digest(path) != digest:
                raise ValueError(f"runtime checksum mismatch: {relative}")
        config_path = _inside(root, registry.get("config_path"))
        if config_path.relative_to(root).as_posix() not in files:
            raise ValueError("extractor configuration is missing from the checksum inventory")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        entries = registry.get("categories")
        if not isinstance(entries, list) or not entries:
            raise ValueError("hybrid runtime needs configured categories")
        ids, names = set(), set()
        attributes = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("invalid category registry entry")
            identity, name = entry.get("id"), entry.get("name")
            if (not isinstance(identity, str) or not identity.strip() or identity in ids
                    or not isinstance(name, str) or not name.strip() or name in names):
                raise ValueError("category IDs and names must be nonempty and unique")
            ids.add(identity)
            names.add(name)
            dictionary = _inside(root, entry.get("dictionary"))
            relative = dictionary.relative_to(root).as_posix()
            if files.get(relative) != entry.get("dictionary_sha256"):
                raise ValueError(f"dictionary checksum/provenance missing for {name}")
            attributes[identity] = set(load_dictionary(dictionary)[0].values())
            display = entry.get("attribute_names", {})
            if not isinstance(display, dict) or not all(
                    isinstance(key, str) and value in attributes[identity]
                    for key, value in display.items()):
                raise ValueError(f"invalid internal attribute mapping for {name}")
        if set(config.get("families", {})) != ids:
            raise ValueError("extractor categories differ from the runtime registry")

        def required(path):
            path = Path(path).resolve()
            if not path.is_relative_to(root) or path.relative_to(root).as_posix() not in files:
                raise ValueError(f"serving artifact is outside the verified inventory: {path}")
            return path

        with use_runtime(config_path):
            for entry in entries:
                identity = entry["id"]
                cfg = load_config(identity)
                from .extractor.gold import ner_dir
                from .extractor.train import artifact_path, derived_path
                required(artifact_path(cfg))
                for relative in (cfg["dictionary_path"], cfg["dictionary"]["boolean_path"],
                                 cfg["brand"]["file"], "value_rules.json"):
                    required(derived_path(cfg, relative))
                calibration = cfg.get("calibration", {}).get("path")
                if calibration:
                    calibration_path = derived_path(cfg, calibration).resolve()
                    if not calibration_path.is_relative_to(root):
                        raise ValueError("calibration artifact must stay inside the runtime")
                    if calibration_path.exists():
                        required(calibration_path)
                required(cfg["family"]["profile_path"])
                if cfg.get("taxonomy"):
                    required(cfg["taxonomy"]["profile_path"])
                if cfg.get("reviewed_values_path"):
                    required(cfg["reviewed_values_path"])
                # Raw inputs are never used implicitly by serving. If a training
                # candidate keeps their paths, they must still remain in its bundle.
                for value in (cfg.get("data_path"), cfg.get("gold", {}).get("path"),
                              cfg.get("search_log", {}).get("path"),
                              cfg.get("value_rules", {}).get("path"),
                              cfg.get("taxonomy", {}).get("source")):
                    if value:
                        path = Path(value).resolve()
                        if not path.is_relative_to(root):
                            raise ValueError("runtime input paths must stay inside the bundle")
                if cfg.get("ner_path"):
                    directory = ner_dir(cfg).resolve()
                    if not directory.is_relative_to(root):
                        raise ValueError("model directory must stay inside the runtime")
                    for name in extract_ner.MODEL_FILES:
                        required(directory / name)
                    if not extract_ner.available(identity):
                        raise ValueError(f"declared DistilBERT for {entry['name']} cannot load its dependencies or files")
                    extract_ner._load(identity)  # Corrupt declared weights must fail health.
                    self._models[identity] = True
                else:
                    self._models[identity] = False
                engine = extract_hybrid.engine(identity)
                if set(engine.attribute_labels) - set(entry.get("attribute_names", {})) - attributes[identity]:
                    raise ValueError(f"catalog attributes lack approved display mappings for {entry['name']}")
        self._config_path, self._registry = config_path, registry

    def bundle(self):
        with self._lock:
            if self._registry is None:
                try:
                    self._load()
                except Exception as exc:
                    self._registry = None
                    raise RuntimeUnavailable(
                        f"Hybrid runtime unavailable: {exc}. Prepare a trusted bundle with "
                        "scripts/prepare_hybrid.py and set CAPSTONE_RUNTIME_DIR to its directory."
                    ) from exc
            return self._registry

    def health(self):
        registry = self.bundle()
        from .extractor import extract_ner
        from .extractor.train import use_runtime

        with use_runtime(self._config_path):
            cloud = {identity for identity, local in self._models.items()
                     if not local and extract_ner.available(identity)}
        service = extract_ner.remote_status()
        result = {"status": "ok", "backend": "hybrid", "model": bool(cloud) or any(self._models.values()),
                  "categories": [item["name"] for item in registry["categories"]],
                  "category_models": {item["name"]: self._models[item["id"]] or item["id"] in cloud
                                      for item in registry["categories"]},
                  "category_modes": {item["name"]: "DistilBERT + catalog" if self._models[item["id"]]
                                     else "cloud DistilBERT + catalog" if item["id"] in cloud
                                     else "catalog fallback" for item in registry["categories"]},
                  "reviewed_queries": registry.get("reviewed_queries"),
                  "provenance": registry.get("provenance", {}), "score_note": SCORE_NOTE}
        if service:
            service["training"] = ("Training needs the model weights on this computer. Categories served by "
                                   "the cloud model cannot be retrained until their weights are installed.")
            result["model_service"] = service
        return result

    def predict(self, query):
        # A runtime is immutable, so the same query always gets the same answer. An answer
        # made while the cloud model was unreachable is not kept, so a later try can recover.
        with self._answers_lock:
            if query in self._answers:
                self._answers.move_to_end(query)
                return copy.deepcopy(self._answers[query])
        result = self._predict(query)
        if not any(CLOUD_DOWN in (item.get("reason") or "") for item in result["review_candidates"]):
            with self._answers_lock:
                self._answers[query] = copy.deepcopy(result)
                while len(self._answers) > MAX_CACHED_ANSWERS:
                    self._answers.popitem(last=False)
        return result

    def _predict(self, query):
        registry = self.bundle()
        from .extractor import extract_hybrid
        from .extractor.train import load_config, use_runtime

        by_id = {item["id"]: item for item in registry["categories"]}
        with use_runtime(self._config_path):
            original = extract_hybrid.spell_units(extract_hybrid.extract(query))
            family = original["family"].get("name")
            category = by_id[family]["name"] if family in by_id else None
            scores = original["family"].get("scores", {})
            total = sum(scores.values()) or 1
            result = dict(original, backend="hybrid", category=category,
                          category_scores={by_id[key]["name"]: round(value / total, 4)
                                           for key, value in scores.items() if key in by_id},
                          category_reason="; ".join(original["family"].get("evidence", []))
                          or original["family"].get("how", "catalog evidence"),
                          score_note=SCORE_NOTE, extractions=[], review_candidates=[])
            for assertion in original["assertions"] + original.get("unresolved_assertions", []):
                if assertion["status"] == "rejected" or not assertion.get("candidates"):
                    continue
                owner = assertion.get("family", family)
                if owner not in by_id:
                    continue
                entry = by_id[owner]
                cfg = load_config(owner)
                candidate = assertion["candidates"][0]
                attribute = candidate["attribute"]
                is_brand = attribute == cfg["brand"]["attribute"]
                value = candidate.get("reviewed_normalized_value", candidate.get("normalized", {}).get("code", candidate.get("value")))
                unit = candidate.get("unit")
                if unit and value is not None and "reviewed_normalized_value" not in candidate:
                    value = f"{value:g} {unit}" if isinstance(value, (int, float)) else f"{value} {unit}"
                item = {"start": assertion["span"][0], "end": assertion["span"][1],
                        "text": assertion["text"], "role": "BRAND" if is_brand else "ATTRIBUTE",
                        "attribute": None if is_brand else entry.get("attribute_names", {}).get(attribute, attribute),
                        "internal_attribute": attribute, "category": entry["name"],
                        "confidence": candidate["confidence"], "score_type": "calibrated evidence score"
                        if extract_hybrid.engine(owner).rules.calibrator.fitted else "uncalibrated evidence score",
                        "request_type": REQUESTS.get(assertion["op"], "Wanted"),
                        "status": assertion["status"], "source": assertion.get("source", "rules"),
                        "evidence": candidate.get("evidence", []), "unit": unit,
                        "converted": candidate.get("converted"), "range": candidate.get("range"),
                        "normalization": "human-reviewed normalization" if "reviewed_normalized_value" in candidate else
                        "Motion value rule" if candidate.get("normalized") else "catalog-backed hybrid"}
                item["alternatives"] = [{
                    "attribute": entry.get("attribute_names", {}).get(option["attribute"], option["attribute"]),
                    "suggested_value": str(option.get("value", "")),
                    "confidence": option.get("confidence"), "evidence": option.get("evidence", [])
                } for option in assertion["candidates"][1:]]
                if assertion["status"] == "accepted" and category is not None:
                    item["normalized_value"] = str(value) if value is not None else None
                    result["extractions"].append(item)
                else:
                    item.update(normalized_value=None, suggested_value=str(value) if value is not None else None,
                                reason="category is unresolved" if category is None else
                                "; ".join(candidate.get("evidence", [])) or "hybrid decision requires review")
                    result["review_candidates"].append(item)
            for role in original["roles"] + original.get("unresolved_roles", []):
                owner = role.get("family", family)
                role_category = by_id[owner]["name"] if owner in by_id else None
                accepted = category is not None and role_category is not None and role.get("status", "accepted") == "accepted"
                item = {"start": role["span"][0], "end": role["span"][1], "text": role["text"],
                        "role": ROLE_NAMES.get(role["role"], role["role"]), "attribute": None,
                        "normalized_value": role.get("normalized_value", role["text"]) if accepted else None,
                        "request_type": REQUESTS.get(role.get("op", "eq"), "Wanted"), "confidence": role["confidence"],
                        "source": "model", "normalization": role.get("normalization", "literal model role"), "category": role_category,
                        "status": "accepted" if accepted else "needs_review"}
                if not accepted:
                    item["reason"] = "category or model role requires review"
                result["extractions" if accepted else "review_candidates"].append(item)
            for warning in original.get("warnings", []):
                result["review_candidates"].append({"reason": warning, "status": "needs_review"})
            for key in ("extractions", "review_candidates"):
                result[key].sort(key=lambda item: (item.get("start", -1), item.get("end", -1)))
            return result
