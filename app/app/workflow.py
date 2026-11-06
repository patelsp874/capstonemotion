"""Flask management pages around the portable catalogue and reviewed-data tools."""
from __future__ import annotations

from argparse import Namespace
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlsplit

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from .category_backend import RuntimeUnavailable, backend_for_runtime, get_backend
from .workflow_store import Store, identifier, inside, public_file, storage_root, try_lock

bp = Blueprint("workflow", __name__)
PREFIX = "/api/workflow"
WORKER_STARTUP_SECONDS = 120


@bp.get("/demo")
@bp.get("/workbooks")
@bp.get("/attributes")
@bp.get("/training")
@bp.get("/reviews")
def page():
    return render_template("app.html", page=request.path.strip("/"))


@bp.before_request
def protect_mutations():
    if request.path.startswith(PREFIX) and request.method == "POST":
        if request.headers.get("X-Workflow-Request") != "1":
            return jsonify(error="Use the management page to submit this change"), 403
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            return jsonify(error="Management changes must come from this application"), 403


@bp.errorhandler(ValueError)
def invalid(exc):
    return jsonify(error=str(exc)), 400


@bp.errorhandler(RequestEntityTooLarge)
def oversized(exc):
    return jsonify(error="Upload request exceeds 64 MiB; each file must be at most 32 MiB"), 413


@bp.errorhandler(Exception)
def failure(exc):
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        return jsonify(error=exc.description), exc.code
    if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower():
        return jsonify(error="Another management operation is still saving. Retry after it finishes."), 409
    current_app.logger.exception("Workflow operation failed")
    return jsonify(error="Operation failed. Check file format and writable storage; see the server log for details."), 500


def detached_process_options(windows=os.name == "nt"):
    if windows:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def store():
    result = Store(storage_root(current_app))
    seed_categories(result)
    return result


def seed_categories(storage):
    """Expose only dictionaries already validated against the trusted serving model."""
    with storage.transaction(write=False) as connection:
        if connection.execute("SELECT 1 FROM records WHERE kind='bootstrap'").fetchone():
            return
    try:
        backend = get_backend()
        backend.health()
    except RuntimeUnavailable:
        return
    registry = json.loads((backend.runtime_dir / "runtime.json").read_text(encoding="utf-8"))
    with storage.transaction() as connection:
        if connection.execute("SELECT 1 FROM records WHERE kind='bootstrap'").fetchone():
            return
        existing = {item["name"].casefold() for item in storage.all(connection, "category")}
        from query_pipeline.workbooks import load_dictionary
        for entry in registry["categories"]:
            if entry["name"].casefold() in existing:
                continue
            category_id = identifier()
            source = inside(backend.runtime_dir, entry["dictionary"])
            key, target = storage.new_path(connection, ".json")
            shutil.copyfile(source, target)
            dictionary = storage.register(connection, key, target, f"{entry['name']}-approved.json", "dictionary", category_id)
            approval = {"id": identifier(), "origin": entry.get("mapping_provenance", "validated serving runtime"), "catalog_sha256": None,
                        "reviewed_by": None, "human_map_approved": False, "dictionary_id": dictionary["id"],
                        "map_id": None, "attributes": sorted(set(load_dictionary(target)[0].values())),
                        "created_at": time.time()}
            storage.put(connection, "category", {"id": category_id, "name": entry["name"],
                        "catalog_id": None, "approval": approval, "generated": [], "reviewed": []})
        storage.put(connection, "bootstrap", {"id": "done"})


def fresh_approval(storage, connection, category, required=True):
    approval = category.get("approval")
    fresh = bool(approval)
    if fresh and category.get("catalog_id"):
        catalog = storage.get(connection, "file", category["catalog_id"])
        storage.path(catalog)
        fresh = catalog["sha256"] == approval.get("catalog_sha256")
    if not fresh:
        if required:
            raise ValueError(f"{category['name']}: approve the current catalogue's attribute map first; prior approval is stale or missing")
        return None
    storage.path(storage.get(connection, "file", approval["dictionary_id"]))
    if approval.get("map_id"):
        storage.path(storage.get(connection, "file", approval["map_id"]))
    return approval


def category_public(storage, connection, category):
    files = {item["id"]: item for item in storage.all(connection, "file") if item.get("category_id") == category["id"]}
    approval = category.get("approval")
    review_batches_by_id = {batch['id']: batch for batch in storage.all(connection, 'review_batch')}
    def reviewed_public(item):
        batch = review_batches_by_id.get(item.get('review_batch_id'))
        stale = (not batch or item.get('review_revision') != batch['revision']
                 or not approval or item.get('approval_id') != approval['id'])
        return {**item, **public_file(files[item['id']]), 'stale': bool(stale)}
    if approval:
        try:
            fresh = bool(fresh_approval(storage, connection, category, False))
        except ValueError:
            fresh = False
        approval = {**approval, "fresh": fresh,
                    "dictionary": public_file(files[approval["dictionary_id"]]),
                    "map": public_file(files[approval["map_id"]]) if approval.get("map_id") else None}
    return {**category, "attribute_draft": storage.find(connection, "attribute_draft", category["id"]) is not None,
            "catalog": public_file(files[category["catalog_id"]]) if category.get("catalog_id") else None,
            "approval": approval, "inputs": [public_file(file) for file in files.values()
                if file["kind"] in {"catalog", "queries", "atc"}],
            "generated": [{**item, "workbook": public_file(files[item["file_id"]])} for item in category["generated"]],
            "reviewed": [reviewed_public(item) for item in category["reviewed"]]}


def reconcile_jobs(storage):
    with storage.transaction(write=False) as connection:
        jobs = storage.all(connection, "job")
    for job in jobs:
        if job["status"] not in {"queued", "running"}:
            continue
        if time.time() - job["created_at"] < (WORKER_STARTUP_SECONDS if job["status"] == "queued" else 15):
            continue
        lock = inside(storage.root, f"jobs/{job['id']}/worker.lock")
        with lock.open("ab") as stream:
            if not try_lock(stream):
                continue
            with storage.transaction() as connection:
                current = storage.get(connection, "job", job["id"])
                if current["status"] not in {"queued", "running"}:
                    continue
                current.update(status="failed", error="Training process was interrupted. Validate the inputs and start a new job.",
                               finished_at=time.time())
                storage.put(connection, "job", current)


@bp.get(PREFIX + "/state")
def state():
    storage = store()
    reconcile_jobs(storage)
    with storage.transaction(write=False) as connection:
        categories = [category_public(storage, connection, item) for item in storage.all(connection, "category")]
        jobs = storage.all(connection, "job")
        selected = storage.all(connection, "selection")
    try:
        active_categories = get_backend().health()["categories"]
    except RuntimeUnavailable:
        active_categories = []
    return jsonify(categories=categories, jobs=jobs, active_categories=active_categories,
                   active_job_id=selected[0].get("job_id") if selected else None,
                   score_note="Classifier scores are not calibrated probabilities.")


def body():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Provide a JSON object")
    return payload


@bp.post(PREFIX + "/categories")
def create_category():
    name = body().get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or re.search(r"[\x00-\x1f]", name):
        raise ValueError("Enter a category name of 1–80 characters")
    name = name.strip()
    storage = store()
    with storage.transaction() as connection:
        if any(item["name"].casefold() == name.casefold() for item in storage.all(connection, "category")):
            raise ValueError("That category already exists; select it from the list")
        category = {"id": identifier(), "name": name, "catalog_id": None,
                    "approval": None, "generated": [], "reviewed": []}
        storage.put(connection, "category", category)
    return jsonify(category), 201


def input_file(storage, connection, category, kind, extensions, required=False):
    upload = request.files.get(kind)
    saved = request.form.get(kind + "_id")
    if upload and saved:
        raise ValueError(f"{kind}: choose an upload or a saved file, not both")
    if upload:
        return storage.upload(connection, upload, kind, category["id"], extensions)
    if not saved and kind == "catalog":
        saved = category.get("catalog_id")
    if saved:
        record = storage.get(connection, "file", saved)
        if record["category_id"] != category["id"] or record["kind"] != kind:
            raise ValueError(f"Select a {kind} file belonging to this category")
        storage.path(record)
        return record
    if required:
        raise ValueError(f"Choose a {kind} file")
    return None


def options():
    result = {"query_field": request.form.get("query_field") or None,
              "sku_field": request.form.get("sku_field") or None,
              "sheet": None, "item_column": None}
    try:
        result["sku_width"] = int(request.form.get("sku_width") or 8)
        result["limit"] = int(request.form["limit"]) if request.form.get("limit") else None
    except (ValueError, TypeError) as exc:
        raise ValueError("SKU width and query limit must be whole numbers") from exc
    if not 1 <= result["sku_width"] <= 32 or (result["limit"] is not None and not 1 <= result["limit"] <= 100000):
        raise ValueError("Use SKU width 1–32 and query limit 1–100000")
    return result


def generate(storage, connection, category, catalog, queries, atc, settings, approval=None):
    from annotation_workbook_generator.generate_portable_workbook import create_book
    from annotation_workbook_generator.read_inputs import build
    args = Namespace(catalog=str(storage.path(catalog)), queries=str(storage.path(queries)),
                     category=category["name"], atc_pairs=str(storage.path(atc)) if atc else None,
                     dictionary=str(storage.path(storage.get(connection, "file", approval["dictionary_id"]))) if approval else None,
                     attribute_map=str(storage.path(storage.get(connection, "file", approval["map_id"])))
                     if approval and approval.get("map_id") else None, **settings)
    payload = build(args)
    payload["meta"].update(catalog_name=catalog["name"], query_name=queries["name"],
                           atc_pairs_name=atc["name"] if atc else None,
                           dictionary_name="approved_attributes.json" if approval else None,
                           attribute_map_name="approved_attribute_map.json" if approval and approval.get("map_id") else None)
    if not payload["queries"]:
        raise ValueError("No usable queries found; check the query text field and input format")
    key, output = storage.new_path(connection, ".xlsx")
    kind = "approved" if approval else "draft"
    create_book(payload, output)
    file = storage.register(connection, key, output, f"{category['name']}-{kind}-review.xlsx", "workbook", category["id"])
    record = {"id": identifier(), "file_id": file["id"], "kind": kind, "summary": payload["meta"],
              "catalog_id": catalog["id"], "queries_id": queries["id"], "atc_id": atc["id"] if atc else None,
              "options": settings, "approval_id": approval["id"] if approval else None, "created_at": time.time()}
    category["generated"].append(record)
    return {**record, "workbook": public_file(file)}


@bp.post(PREFIX + "/categories/<category_id>/generate")
def generate_workbook(category_id):
    storage = store()
    with storage.transaction() as connection:
        category = storage.get(connection, "category", category_id)
        catalog = input_file(storage, connection, category, "catalog", {".csv", ".xlsx"}, True)
        queries = input_file(storage, connection, category, "queries", {".json", ".jsonl", ".csv", ".xlsx"}, True)
        atc = input_file(storage, connection, category, "atc", {".csv"})
        # Profile before publishing a new catalogue to keep invalid inputs out of the category record.
        from annotation_workbook_generator.attribute_map import profile_catalog
        profile_catalog(storage.path(catalog), category["name"])
        category["catalog_id"] = catalog["id"]
        approval = fresh_approval(storage, connection, category) if request.form.get("use_approved") == "true" else None
        if approval and not approval.get("map_id"):
            raise ValueError("Review the source fields for this catalogue before using approved names")
        generated = generate(storage, connection, category, catalog, queries, atc, options(), approval)
        storage.put(connection, "category", category)
    return jsonify(generated), 201


@bp.get(PREFIX + "/categories/<category_id>/profile")
def profile(category_id):
    storage = store()
    with storage.transaction(write=False) as connection:
        category = storage.get(connection, "category", category_id)
        result = category_profile(storage, connection, category)
        approval = fresh_approval(storage, connection, category, False)
        if approval and approval.get("map_id"):
            mapping = json.loads(storage.path(storage.get(connection, "file", approval["map_id"])).read_text(encoding="utf-8"))
            result["approved_fields"] = mapping["fields"]
        draft = storage.find(connection, "attribute_draft", category_id)
        if draft and draft["draft"].get("catalog_sha256") == result["catalog_sha256"]:
            result["draft"] = draft["draft"]
        return jsonify(**result, category_id=category_id, approved=bool(approval), approval=approval)


def category_profile(storage, connection, category):
    if not category.get("catalog_id"):
        raise ValueError("Create a draft workbook with a catalogue for this category first")
    from annotation_workbook_generator.attribute_map import profile_catalog
    catalog = storage.get(connection, "file", category["catalog_id"])
    result = profile_catalog(storage.path(catalog), category["name"])
    result["catalog_filename"] = catalog["name"]
    return result


@bp.get(PREFIX + "/categories/<category_id>/ai-map-request")
def ai_map_request_file(category_id):
    from annotation_workbook_generator.attribute_map import ai_map_request
    storage = store()
    with storage.transaction(write=False) as connection:
        category = storage.get(connection, "category", category_id)
        content = json.dumps(ai_map_request(category_profile(storage, connection, category)), indent=2, ensure_ascii=False)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", category["name"]).strip("-") or "category"
    return current_app.response_class(content + "\n", mimetype="application/json", headers={
        "Content-Disposition": "attachment; filename=%s-fields-for-ai.json" % slug})


@bp.post(PREFIX + "/categories/<category_id>/ai-map")
def import_ai_map(category_id):
    from annotation_workbook_generator.attribute_map import read_ai_map
    upload = request.files.get("map")
    if not upload or not upload.filename:
        raise ValueError("Choose the AI's map file")
    if not upload.filename.lower().endswith((".json", ".csv")):
        raise ValueError("The AI map must be a .json or .csv file")
    content = upload.stream.read(8 * 1024 * 1024 + 1)
    if len(content) > 8 * 1024 * 1024:
        raise ValueError("The AI map must be smaller than 8 MiB")
    storage = store()
    with storage.transaction() as connection:
        category = storage.get(connection, "category", category_id)
        profile = category_profile(storage, connection, category)
        result = read_ai_map(profile, content, upload.filename)
        if not result["fields"]:
            raise ValueError("None of the AI map's sources match this catalogue's fields")
        previous = storage.find(connection, "attribute_draft", category_id)
        previous = previous["draft"] if previous else {}
        storage.put(connection, "attribute_draft", {"id": category_id, "draft": {
            "catalog_sha256": profile["catalog_sha256"], "fields": result["fields"],
            "reviewed_by": previous.get("reviewed_by", ""), "generation_id": previous.get("generation_id", ""),
            "saved_at": time.time(), "from_ai_map": upload.filename}})
    return jsonify(decided=len(result["fields"]), unknown=result["unknown"], missing=result["missing"])


def save_draft(kind, owner_kind, owner_id):
    draft = body().get("draft")
    if draft is not None and not isinstance(draft, dict):
        raise ValueError("A draft must be an object or null")
    storage = store()
    with storage.transaction() as connection:
        storage.get(connection, owner_kind, owner_id)
        if draft is None:
            storage.delete(connection, kind, owner_id)
        else:
            storage.put(connection, kind, {"id": owner_id, "draft": draft})
    return jsonify(status="saved")


@bp.post(PREFIX + "/categories/<category_id>/attribute-draft")
def save_attribute_draft(category_id):
    return save_draft("attribute_draft", "category", category_id)


@bp.post(PREFIX + "/review-batches/<batch_id>/draft")
def save_review_draft(batch_id):
    return save_draft("review_draft", "review_batch", batch_id)


@bp.post(PREFIX + "/categories/<category_id>/approve")
def approve(category_id):
    payload = body()
    reviewer = payload.get("reviewed_by")
    from query_pipeline.workbooks import human_reviewer
    if not isinstance(reviewer, str) or not 2 <= len(reviewer.strip()) <= 100 or not human_reviewer(reviewer):
        raise ValueError("Enter the named human reviewer who reviewed the field decisions")
    if payload.get("confirm_reviewed") is not True:
        raise ValueError("Explicitly confirm that every field decision was reviewed")
    storage = store()
    with storage.transaction() as connection:
        category = storage.get(connection, "category", category_id)
        if not category.get("catalog_id"):
            raise ValueError("Create a draft with a catalogue first")
        catalog = storage.get(connection, "file", category["catalog_id"])
        from annotation_workbook_generator.attribute_map import profile_catalog, validate_map
        current = profile_catalog(storage.path(catalog), category["name"])
        mapping = validate_map(current, payload)
        batches = [item for item in category["generated"] if item["id"] == payload.get("generation_id")]
        if len(batches) != 1 or batches[0]["catalog_id"] != catalog["id"]:
            raise ValueError("Select a query batch generated with the current catalogue")
        batch = batches[0]
        mapping.update(reviewed_by=reviewer.strip(), reviewed_at=time.time(), confirmed_reviewed=True)
        map_file = storage.json_file(connection, mapping, "approved_attribute_map.json", "map", category_id)
        dictionary = storage.json_file(connection, {"attributes": [{"name": name} for name in mapping["approved_attributes"]]},
                                       "approved_attributes.json", "dictionary", category_id)
        approval = {"id": identifier(), "origin": "human field review", "reviewed_by": reviewer.strip(),
                    "catalog_sha256": current["catalog_sha256"], "map_id": map_file["id"],
                    "dictionary_id": dictionary["id"], "attributes": mapping["approved_attributes"], "created_at": time.time()}
        generated = generate(storage, connection, category, catalog, storage.get(connection, "file", batch["queries_id"]),
                             storage.get(connection, "file", batch["atc_id"]) if batch.get("atc_id") else None,
                             batch["options"], approval)
        category["approval"] = approval
        storage.put(connection, "category", category)
        storage.delete(connection, "attribute_draft", category_id)
    return jsonify(approval={**approval, "fresh": True, "map": public_file(map_file), "dictionary": public_file(dictionary)},
                   generation=generated)


@bp.post(PREFIX + "/categories/<category_id>/reviewed")
def register_reviewed(category_id):
    """All returned workbooks are suggestions, irrespective of spreadsheet signoff."""
    from .annotation_review import import_batch, summary
    storage = store()
    with storage.transaction() as connection:
        category = storage.get(connection, "category", category_id)
        approval = fresh_approval(storage, connection, category)
        original = request.files.get("original")
        uploads = request.files.getlist("workbooks")
        if not uploads:
            raise ValueError("Upload at least one AI-filled XLSX workbook")
        if original and original.filename:
            file = storage.upload(connection, original, "workbook", category_id, {".xlsx"})
            generation = {"id": identifier(), "file_id": file["id"], "kind": "uploaded", "summary": {}, "catalog_id": None,
                          "queries_id": None, "atc_id": None, "options": {}, "approval_id": approval["id"], "created_at": time.time()}
        else:
            generations = [item for item in category["generated"] if item["id"] == request.form.get("generation_id")]
            if len(generations) != 1:
                raise ValueError("Select the saved original workbook, or upload the original if it was made outside this app")
            generation = generations[0]
            if generation.get("approval_id") != approval["id"]:
                raise ValueError("Select a workbook generated with the current approved attribute dictionary")
        batches = []
        for upload in uploads:
            file = storage.upload(connection, upload, "ai_suggestions", category_id, {".xlsx"})
            batches.append(summary(import_batch(storage, connection, category, approval, generation, file)))
        if generation["kind"] == "uploaded":
            generation["summary"] = {"included_queries": batches[0]["counts"]["total"]}
            category["generated"].append(generation)
            storage.put(connection, "category", category)
    return jsonify(batches=batches), 201


@bp.get(PREFIX + "/review-batches")
def review_batches():
    from .annotation_review import summary
    storage = store()
    with storage.transaction(write=False) as connection:
        return jsonify(batches=[summary(batch) for batch in storage.all(connection, "review_batch")])


@bp.get(PREFIX + "/review-batches/<batch_id>")
def review_batch(batch_id):
    from .annotation_review import batch_public
    storage = store()
    with storage.transaction(write=False) as connection:
        batch = batch_public(storage, connection, storage.get(connection, "review_batch", batch_id))
        draft = storage.find(connection, "review_draft", batch_id)
        return jsonify({**batch, "draft": draft["draft"] if draft else None})


@bp.post(PREFIX + "/review-batches/<batch_id>/queries/<query_id>")
def review_query(batch_id, query_id):
    from .annotation_review import batch_public, save_decision
    payload = body()
    storage = store()
    with storage.transaction() as connection:
        batch = storage.get(connection, "review_batch", batch_id)
        category = storage.get(connection, "category", batch["category_id"])
        approval = fresh_approval(storage, connection, category)
        save_decision(storage, connection, batch, approval, query_id, payload)
        storage.delete(connection, "review_draft", batch_id)
        return jsonify(batch_public(storage, connection, batch, approval))


@bp.post(PREFIX + "/review-batches/<batch_id>/phrases")
def review_phrases(batch_id):
    from .annotation_review import batch_public, save_phrases
    payload = body()
    storage = store()
    with storage.transaction() as connection:
        batch = storage.get(connection, "review_batch", batch_id)
        category = storage.get(connection, "category", batch["category_id"])
        approval = fresh_approval(storage, connection, category)
        applied = save_phrases(storage, connection, batch, approval, payload)
        storage.delete(connection, "review_draft", batch_id)
        return jsonify(batch=batch_public(storage, connection, batch, approval), applied=applied)


@bp.post(PREFIX + "/review-batches/<batch_id>/export")
def export_review_batch(batch_id):
    from .annotation_review import batch_public, export_batch
    storage = store()
    with storage.transaction() as connection:
        batch = storage.get(connection, "review_batch", batch_id)
        category = storage.get(connection, "category", batch["category_id"])
        approval = fresh_approval(storage, connection, category)
        workbook = export_batch(storage, connection, batch, category, approval)
        return jsonify(workbook=workbook, batch=batch_public(storage, connection, batch, approval)), 201


@bp.post(PREFIX + "/review-batches/<batch_id>/team-export")
def team_export_review_batch(batch_id):
    from .annotation_review import batch_public, export_batch
    from .review_exports import export_for_team, export_root
    storage = store()
    with storage.transaction() as connection:
        batch = storage.get(connection, "review_batch", batch_id)
        category = storage.get(connection, "category", batch["category_id"])
        approval = fresh_approval(storage, connection, category)
        workbook = export_batch(storage, connection, batch, category, approval)
        exported = export_for_team(storage, connection, batch, category, approval, workbook, export_root(current_app))
        return jsonify(batch=batch_public(storage, connection, batch, approval), **exported), 201


def training_config(storage, connection, payload):
    selections = payload.get("selections")
    if not isinstance(selections, list) or not selections:
        raise ValueError("Select categories and their human-reviewed workbooks")
    config, seen = {"categories": []}, set()
    for item in selections:
        if not isinstance(item, dict) or not isinstance(item.get("category_id"), str) or item["category_id"] in seen:
            raise ValueError("Select each category exactly once")
        seen.add(item["category_id"])
        category = storage.get(connection, "category", item["category_id"])
        approval = fresh_approval(storage, connection, category)
        ids = item.get("workbook_ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(key, str) for key in ids) or len(set(ids)) != len(ids):
            raise ValueError(f"{category['name']}: select one or more distinct reviewed workbooks")
        available = {record["id"]: record for record in category["reviewed"]}
        paths = []
        for key in ids:
            if key not in available:
                raise ValueError(f"{category['name']}: choose a registered reviewed workbook")
            from .annotation_review import validate_training_export
            validate_training_export(storage, connection, available[key], approval)
            file = storage.get(connection, "file", key)
            paths.append(str(storage.path(file)))
        dictionary = storage.get(connection, "file", approval["dictionary_id"])
        entry = {"name": category["name"], "dictionary": str(storage.path(dictionary)), "workbooks": paths}
        if category.get("catalog_id") and approval.get("map_id"):
            entry["catalog"] = str(storage.path(storage.get(connection, "file", category["catalog_id"])))
            entry["attribute_map"] = str(storage.path(storage.get(connection, "file", approval["map_id"])))
        config["categories"].append(entry)
    backend = get_backend()
    try:
        health = backend.health()
    except RuntimeUnavailable:
        health = {}
    if health:
        if health.get("backend") != "hybrid":
            raise ValueError("Start from the prepared hybrid runtime before training hybrid candidates")
        config["parent_runtime"] = str(backend.runtime_dir)
    initial = current_app.config.get("CAPSTONE_HYBRID_INITIAL_MODEL") or os.environ.get("CAPSTONE_HYBRID_INITIAL_MODEL")
    if initial:
        config["initial_model"] = str(Path(initial).expanduser().resolve())
    config.update(epochs=current_app.config.get("CAPSTONE_HYBRID_EPOCHS", 2),
                  batch_size=current_app.config.get("CAPSTONE_HYBRID_BATCH_SIZE", 8),
                  max_query_tokens=current_app.config.get("CAPSTONE_HYBRID_MAX_TOKENS", 128),
                  holdout_fraction=.2, seed=42)
    return config


def preflight(config):
    from .hybrid_training import training_summary
    return training_summary(config)


@bp.post(PREFIX + "/validate")
def validate_training():
    storage = store()
    try:
        with storage.transaction() as connection:
            config = training_config(storage, connection, body())
            report = preflight(config)
        return jsonify(report)
    except ValueError as exc:
        return jsonify(valid=False, errors=[str(exc)], categories=[], reviewed_queries=0)


@bp.post(PREFIX + "/jobs")
def create_job():
    payload = body()
    if payload.get("confirm_coverage") is not True:
        raise ValueError("Confirm the candidate coverage, including retained parent categories")
    storage = store()
    reconcile_jobs(storage)
    with storage.transaction() as connection:
        if any(job["status"] in {"queued", "running"} for job in storage.all(connection, "job")):
            raise ValueError("A training job is already running; wait for it to finish")
        config = training_config(storage, connection, payload)
        report = preflight(config)
        key = identifier()
        folder = inside(storage.root, f"jobs/{key}")
        folder.mkdir(parents=True, mode=0o700)
        storage.track(connection, folder)
        from .hybrid_training import snapshot_config
        snapshot_config(config, folder)
        job = {"id": key, "status": "queued", "backend": "hybrid",
               "categories": report["candidate_categories"],
               "inherited_categories": report["inherited_categories"],
               "preflight": report, "reviewed_queries": report["reviewed_queries"], "created_at": time.time()}
        storage.put(connection, "job", job)
    try:
        with (folder / "training.log").open("xb") as log:
            subprocess.Popen([sys.executable, "-m", "app.training_worker", str(storage.root), key],
                             cwd=Path(__file__).resolve().parents[1], stdout=log, stderr=log,
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"},
                             **detached_process_options())
    except Exception:
        with storage.transaction() as connection:
            job.update(status="failed", error="Could not start the training process. Check server storage permissions.", finished_at=time.time())
            storage.put(connection, "job", job)
        current_app.logger.exception("Training process launch failed")
    return jsonify(job), 202


@bp.get(PREFIX + "/jobs/<job_id>")
def job_status(job_id):
    storage = store()
    reconcile_jobs(storage)
    with storage.transaction(write=False) as connection:
        return jsonify(storage.get(connection, "job", job_id))


@bp.post(PREFIX + "/jobs/<job_id>/activate")
def activate(job_id):
    payload = body()
    storage = store()
    with storage.transaction() as connection:
        job = storage.get(connection, "job", job_id)
        if job["status"] != "completed":
            raise ValueError("Only a successfully trained and validated model can be activated")
        confirmation = payload.get("confirm_categories")
        if (not isinstance(confirmation, list) or not all(isinstance(name, str) for name in confirmation)
                or sorted(confirmation) != sorted(job["categories"])):
            raise ValueError("Explicitly confirm every category in this model's complete coverage")
        candidate = backend_for_runtime(inside(storage.root, job["runtime"]))
        try:
            health = candidate.health()
        except RuntimeUnavailable as exc:
            raise ValueError(f"Candidate validation failed; previous model remains selected. {exc}") from exc
        if set(health["categories"]) != set(job["categories"]):
            raise ValueError("Candidate category coverage changed; previous model remains selected")
        storage.put(connection, "selection", {"id": "active", "runtime": job["runtime"], "job_id": job_id, "activated_at": time.time()})
    return jsonify(status="activated", job_id=job_id, categories=health["categories"])


@bp.get(PREFIX + "/downloads/<file_id>")
def download(file_id):
    storage = store()
    with storage.transaction(write=False) as connection:
        record = storage.get(connection, "file", file_id)
        path = storage.path(record)
    response = send_file(path, as_attachment=True, download_name=record["name"], max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
