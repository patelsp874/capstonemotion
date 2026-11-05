"""Management acceptance tests use explicitly synthetic reviews and trained weights."""
from io import BytesIO
import shutil
from types import SimpleNamespace
import time

from openpyxl import Workbook, load_workbook
import pytest

from app import create_app
from app.training_worker import run_job
from app.workflow_store import Store, storage_root
from test_hybrid_training import tiny_checkpoint  # noqa: F401 (shared synthetic fixture)

HEADERS = {"X-Workflow-Request": "1"}


@pytest.fixture()
def managed(tmp_path, monkeypatch, tiny_checkpoint):  # noqa: F811 (shared pytest fixture)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CAPSTONE_STORAGE_DIR", raising=False)
    app = create_app()
    app.config.update(TESTING=True, CAPSTONE_STORAGE_DIR=str(tmp_path / "storage"),
                      CAPSTONE_RUNTIME_DIR=str(tmp_path / "missing-runtime"),
                      CAPSTONE_HYBRID_INITIAL_MODEL=str(tiny_checkpoint), CAPSTONE_HYBRID_EPOCHS=1)
    return app.test_client()


def post(client, path, **kwargs):
    return client.post("/api/workflow" + path, headers=HEADERS, **kwargs)


def draft(client, name="Synthetic Gloves", noun="gloves", catalog=None):
    category = post(client, "/categories", json={"name": name}).json
    catalog = catalog or b"Item Number,Web Product Description,Color\n00000001,Synthetic,Blue\n00000002,Synthetic,Red\n"
    queries = "query,total_events\n" + "\n".join(f"{color} synthetic {noun},1" for color in ["blue", "red", "green", "yellow"])
    response = post(client, f"/categories/{category['id']}/generate", data={
        "catalog": (BytesIO(catalog), "catalog.csv"), "queries": (BytesIO(queries.encode()), "queries.csv")})
    assert response.status_code == 201, response.json
    return category, response.json


def approve(client, category, generation):
    path = f"/categories/{category['id']}"
    profile = client.get("/api/workflow" + path + "/profile").json
    for field in profile["fields"]:
        field.update(decision="keep", attribute=field["suggested_name"])
    profile.update(reviewed_by="Synthetic Test Reviewer", confirm_reviewed=True, generation_id=generation["id"])
    response = post(client, path + "/approve", json=profile)
    assert response.status_code == 200, response.json
    return response.json, profile


def reviewed_bytes(client, generation, defect=None):
    response = client.get(generation["workbook"]["download_url"])
    assert response.status_code == 200
    book = load_workbook(BytesIO(response.data))
    queries, spans = book["Queries"], book["Spans"]
    cols = {cell.value: cell.column for cell in queries[1]}
    for row in range(2, queries.max_row + 1):
        for name in ["category_check", "annotation_complete", "use_for_training"]:
            queries.cell(row, cols[name], "YES")
        queries.cell(row, cols["annotator"], "Synthetic Test Reviewer")
    span_cols = {cell.value: cell.column for cell in spans[1]}
    for row in range(2, spans.max_row + 1):
        token = spans.cell(row, span_cols["token_text"]).value
        if token in {"blue", "red", "green", "yellow"}:
            for name, value in {"action": "LABEL", "role": "ATTRIBUTE", "attribute": "Color",
                                "normalized_value": token.title(), "request_type": "Wanted"}.items():
                spans.cell(row, span_cols[name], value)
        else:
            spans.cell(row, span_cols["action"], "BACKGROUND")
    if defect == "signoff":
        queries.cell(2, cols["annotator"]).value = "AI"
    elif defect == "incomplete":
        queries.cell(2, cols["annotation_complete"]).value = None
    elif defect == "offset":
        spans.cell(2, span_cols["start_char"]).value = 99
    elif defect == "attribute":
        spans.cell(2, span_cols["attribute"]).value = "Unapproved"
    elif defect == "action":
        spans.cell(2, span_cols["action"]).value = "UNSURE"
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def prepared(client, name, noun):
    category, generation = draft(client, name, noun)
    approved, _ = approve(client, category, generation)
    response = post(client, f"/categories/{category['id']}/reviewed", data={
        "generation_id": approved["generation"]["id"],
        "workbooks": (BytesIO(reviewed_bytes(client, approved["generation"])), "synthetic-reviewed.xlsx")})
    assert response.status_code == 201, response.json
    batch = client.get("/api/workflow/review-batches/" + response.json["batches"][0]["id"]).json
    for card in list(batch["cards"]):
        response = post(client, f"/review-batches/{batch['id']}/queries/{card['query_id']}", json={
            "revision": batch["revision"], "status": "approved", "labels": card["ai_labels"],
            "reviewed_by": "Synthetic Test Reviewer"})
        assert response.status_code == 200, response.json
        batch = response.json
    response = post(client, f"/review-batches/{batch['id']}/export", json={})
    assert response.status_code == 201, response.json
    return {"category_id": category["id"], "workbook_ids": [response.json["workbook"]["id"]]}


def test_draft_approval_rebuild_and_safe_downloads(managed):
    category, generated = draft(managed)
    assert generated["kind"] == "draft" and generated["summary"]["included_queries"] == 4
    assert generated["summary"]["catalog_name"] == "catalog.csv"
    assert generated["summary"]["query_name"] == "queries.csv"
    book = load_workbook(BytesIO(managed.get(generated["workbook"]["download_url"]).data))
    for name in ["Queries", "Spans"]:
        columns = {cell.value: cell.column for cell in book[name][1]}
        fields = ["category_check", "use_for_training", "annotation_complete", "annotator"] if name == "Queries" else ["action", "role", "attribute", "normalized_value", "request_type", "annotator"]
        assert all(book[name].cell(row, columns[field]).value is None for row in range(2, book[name].max_row + 1) for field in fields)
    book.close()
    approved, _ = approve(managed, category, generated)
    assert approved["generation"]["kind"] == "approved"
    for record in [approved["generation"]["workbook"], approved["approval"]["map"], approved["approval"]["dictionary"]]:
        response = managed.get(record["download_url"])
        assert response.status_code == 200 and "attachment" in response.headers["Content-Disposition"]
    assert managed.get("/api/workflow/downloads/../../etc/passwd").status_code == 404
    assert managed.get("/api/workflow/downloads/unknown").status_code == 400
    reused = post(managed, f"/categories/{category['id']}/generate", data={"queries_id": generated["queries_id"], "use_approved": "true"})
    assert reused.status_code == 201 and reused.json["kind"] == "approved"


def test_approval_requires_human_confirmation_and_rejects_stale_catalogue(managed):
    category, generated = draft(managed)
    _, payload = approve(managed, category, generated)
    path = f"/categories/{category['id']}/approve"
    assert post(managed, path, json={**payload, "confirm_reviewed": False}).status_code == 400
    assert post(managed, path, json={**payload, "reviewed_by": "AI"}).status_code == 400
    assert post(managed, path, json={**payload, "fields": []}).status_code == 400
    changed = post(managed, f"/categories/{category['id']}/generate", data={
        "catalog": (BytesIO(b"Item Number,Color\n00000001,Purple\n"), "catalog.csv"), "queries_id": generated["queries_id"]})
    assert changed.status_code == 201
    rejected = post(managed, path, json=payload)
    assert rejected.status_code == 400 and "catalogue changed" in rejected.json["error"]
    state = managed.get("/api/workflow/state").json
    assert state["categories"][0]["approval"]["fresh"] is False
    assert post(managed, f"/categories/{category['id']}/reviewed", data={
        "workbooks": (BytesIO(b"x"), "reviewed.xlsx")}).status_code == 400


@pytest.mark.parametrize("defect, message", [("offset", "offsets changed"), ("attribute", "approved dictionary")])
def test_invalid_reviewed_uploads_fail_before_training(managed, defect, message):
    category, generated = draft(managed)
    approved, _ = approve(managed, category, generated)
    response = post(managed, f"/categories/{category['id']}/reviewed", data={
        "generation_id": approved["generation"]["id"],
        "workbooks": (BytesIO(reviewed_bytes(managed, approved["generation"], defect)), "reviewed.xlsx")})
    assert response.status_code == 400 and message in response.json["error"]
    assert managed.get("/api/workflow/state").json["categories"][0]["reviewed"] == []
    storage = Store(storage_root(managed.application))
    with storage.transaction(write=False) as connection:
        assert {path.relative_to(storage.root).as_posix() for path in (storage.root / "files").iterdir()} == {record["path"] for record in storage.all(connection, "file")}


def test_blank_draft_is_zero_eligible_and_bad_selection_is_actionable(managed):
    category, generated = draft(managed)
    approved, _ = approve(managed, category, generated)
    response = post(managed, f"/categories/{category['id']}/reviewed", data={
        "generation_id": approved["generation"]["id"],
        "workbooks": (BytesIO(managed.get(approved["generation"]["workbook"]["download_url"]).data), "blank.xlsx")})
    assert response.status_code == 201, response.json
    assert response.json["batches"][0]["counts"]["eligible"] == 0
    selected = [{"category_id": category["id"], "workbook_ids": [response.json["batches"][0]["id"]]}]
    report = post(managed, "/validate", json={"selections": selected})
    assert not report.json["valid"] and "registered reviewed workbook" in report.json["errors"][0]
    assert post(managed, "/jobs", json={"selections": selected}).status_code == 400


def test_upload_validation_and_cross_category_reuse(managed):
    first, generated = draft(managed)
    second = post(managed, "/categories", json={"name": "Other Synthetic"}).json
    assert post(managed, "/categories", json={"name": "synthetic gloves"}).status_code == 400
    for name, data in [("bad.exe", b"bad"), ("bad.xlsx", b"bad"), ("empty.csv", b"")]:
        response = post(managed, f"/categories/{first['id']}/generate", data={"catalog": (BytesIO(data), name), "queries_id": generated["queries_id"]})
        assert response.status_code == 400
    assert post(managed, f"/categories/{second['id']}/generate", data={"catalog_id": generated["catalog_id"], "queries_id": generated["queries_id"]}).status_code == 400
    assert managed.post("/api/workflow/categories", json={"name": "blocked"}).status_code == 403
    assert managed.post("/api/workflow/categories", headers={**HEADERS, "Origin": "https://evil.example"}, json={"name": "blocked"}).status_code == 403


def test_synthetic_end_to_end_background_train_activation_and_worker_reload(managed):
    selections = [prepared(managed, "Synthetic Gloves", "gloves"), prepared(managed, "Synthetic Bearings", "bearings")]
    report = post(managed, "/validate", json={"selections": selections})
    assert report.json["valid"] and report.json["reviewed_queries"] == 8
    assert all(row["eligible_queries"] == 4 for row in report.json["categories"])
    response = post(managed, "/jobs", json={"selections": selections, "confirm_coverage": True})
    assert response.status_code == 202
    job = response.json
    assert managed.get("/healthz").status_code == 200
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = managed.get(f"/api/workflow/jobs/{job['id']}").json
        if job["status"] in {"completed", "failed"}:
            break
        time.sleep(.1)
    assert job["status"] == "completed", job
    assert job["evaluation"]["status"] == "unavailable"
    assert job["evaluation"]["reserved_never_fit_in_this_run"] is True
    assert managed.get("/api/extract/health").status_code == 503  # completion never auto-activates
    assert post(managed, f"/jobs/{job['id']}/activate", json={}).status_code == 400
    response = post(managed, f"/jobs/{job['id']}/activate", json={"confirm_categories": job["categories"]})
    assert response.status_code == 200
    result = managed.post("/api/extract", json={"query": "blue synthetic gloves"})
    assert result.status_code == 200 and result.json["category"] == "Synthetic Gloves"
    assert any(item["attribute"] == "Color" for item in result.json["extractions"] + result.json["review_candidates"])
    # A new app instance (as with another Gunicorn worker/restart) reads the same committed selection.
    other = create_app()
    other.config.update(CAPSTONE_STORAGE_DIR=managed.application.config["CAPSTONE_STORAGE_DIR"],
                        CAPSTONE_RUNTIME_DIR=managed.application.config["CAPSTONE_RUNTIME_DIR"])
    assert set(other.test_client().get("/api/extract/health").json["categories"]) == set(job["categories"])
    # Failed validation of a different candidate leaves the valid persisted selection intact.
    storage = Store(storage_root(managed.application))
    with storage.transaction() as connection:
        candidate = storage.get(connection, "job", job["id"])
        invalid = {**candidate, "id": "bad-candidate", "runtime": "jobs/bad-candidate/runtime"}
        shutil.copytree(storage.root / candidate["runtime"], storage.root / invalid["runtime"])
        import json
        registry = json.loads((storage.root / invalid["runtime"] / "runtime.json").read_text(encoding="utf-8"))
        (storage.root / invalid["runtime"] / registry["categories"][0]["dictionary"]).write_text('["Tampered"]', encoding="utf-8")
        storage.put(connection, "job", invalid)
    assert post(managed, "/jobs/bad-candidate/activate", json={"confirm_categories": job["categories"]}).status_code == 400
    assert managed.post("/api/extract", json={"query": "blue synthetic gloves"}).status_code == 200
    assert other.test_client().get("/api/extract/health").status_code == 200
    assert managed.get("/api/workflow/state").json["active_job_id"] == job["id"]



def test_failed_and_interrupted_training_does_not_activate(managed, monkeypatch):
    selections = [prepared(managed, "Synthetic Gloves", "gloves"), prepared(managed, "Synthetic Bearings", "bearings")]
    monkeypatch.setattr("app.workflow.subprocess.Popen", lambda *args, **kwargs: None)
    job = post(managed, "/jobs", json={"selections": selections, "confirm_coverage": True}).json
    monkeypatch.setattr("app.hybrid_training.train_candidate", lambda *args: (_ for _ in ()).throw(ValueError("synthetic fitting failure")))
    with pytest.raises(ValueError, match="synthetic fitting failure"):
        run_job(storage_root(managed.application), job["id"])
    failed = managed.get(f"/api/workflow/jobs/{job['id']}").json
    assert failed["status"] == "failed" and "synthetic fitting failure" in failed["error"]
    assert post(managed, f"/jobs/{job['id']}/activate", json={"confirm_categories": job["categories"]}).status_code == 400
    assert managed.get("/api/workflow/state").json["active_job_id"] is None
    interrupted = post(managed, "/jobs", json={"selections": selections, "confirm_coverage": True}).json
    storage = Store(storage_root(managed.application))
    with storage.transaction() as connection:
        interrupted["created_at"] -= 30
        interrupted["status"] = "running"
        storage.put(connection, "job", interrupted)
    assert managed.get(f"/api/workflow/jobs/{interrupted['id']}").json["status"] == "failed"


def test_failed_process_launch_is_persisted(managed, monkeypatch):
    selections = [prepared(managed, "Synthetic Gloves", "gloves"), prepared(managed, "Synthetic Bearings", "bearings")]
    monkeypatch.setattr("app.workflow.subprocess.Popen", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("cannot spawn")))
    job = post(managed, "/jobs", json={"selections": selections, "confirm_coverage": True}).json
    assert job["status"] == "failed"
    assert managed.get("/api/workflow/state").json["jobs"][0]["status"] == "failed"


def test_split_mapping_ignore_and_fallback_are_explicit(managed):
    category, generated = draft(managed, catalog=b"Item Number,Color,Colour,Dimension,Obsolete\n00000001,Blue,Blue,XL,old\n")
    path = f"/categories/{category['id']}"
    profile = managed.get("/api/workflow" + path + "/profile").json
    decisions = {"Color": {"decision": "keep", "attribute": "Color"},
                 "Colour": {"decision": "map", "attribute": "Color"},
                 "Dimension": {"decision": "split", "attribute": "Dimension", "split_rules": [{"value": "XL", "attribute": "Size"}]},
                 "Obsolete": {"decision": "ignore"}}
    for field in profile["fields"]:
        field.update(decisions[field["source"]])
    profile.update(reviewed_by="Synthetic Reviewer", confirm_reviewed=True, generation_id=generated["id"])
    response = post(managed, path + "/approve", json=profile)
    assert response.status_code == 200, response.json
    assert response.json["approval"]["attributes"] == ["Color", "Dimension", "Size"]
    assert managed.get(response.json["approval"]["map"]["download_url"]).json["fields"]


def test_xlsx_sparse_dimensions_and_no_router_features_are_rejected(managed):
    category, generated = draft(managed)
    book = Workbook()
    book.active.append(["query"])
    book.active.append(["blue synthetic gloves"])
    book.active.cell(1048576, 16384, "tail")
    data = BytesIO()
    book.save(data)
    book.close()
    response = post(managed, f"/categories/{category['id']}/generate", data={
        "queries": (BytesIO(data.getvalue()), "sparse.xlsx")})
    assert response.status_code == 400 and "dimensions" in response.json["error"]
    from query_pipeline.__main__ import training_summary
    rows = []
    for name, values in [("A", ["a", "b"]), ("B", ["c", "d"])]:
        for index, query in enumerate(values):
            rows.append({"query": query, "category": name, "source": {}, "labels": [] if index else [
                {"start": 0, "end": 1, "text": query, "role": "ATTRIBUTE", "attribute": "Color"}]})
    loaded = [SimpleNamespace(category=name, examples=[row for row in rows if row["category"] == name], source={"total_queries": 2}) for name in ["A", "B"]]
    with pytest.raises(ValueError, match="two-character"):
        training_summary(loaded, rows)


@pytest.mark.parametrize("rows, columns", [(94587, 83), (65221, 182)])
def test_large_catalogue_dimensions_have_a_separate_bounded_budget(tmp_path, rows, columns):
    from app.workflow_store import check_xlsx

    # Match the real V-belt catalogue's dimensions without client data or a
    # large fixture. Validation inspects its XML instead of scanning the grid.
    book = Workbook()
    book.active.append(["Item Number", "Color"])
    book.active.append(["00000001", "Blue"])
    book.active.cell(rows, columns, "synthetic final cell")
    path = tmp_path / "large-catalogue.xlsx"
    book.save(path)
    book.close()
    check_xlsx(path, "catalog")
    with pytest.raises(ValueError, match="5,000,000"):
        check_xlsx(path, "queries")
    with pytest.raises(ValueError, match="5,000,000"):
        check_xlsx(path, "reviewed")


def test_catalogue_budget_still_rejects_sparse_extremes_and_large_totals(tmp_path):
    from app.workflow_store import check_xlsx

    book = Workbook()
    book.active.cell(1048576, 16384, "out of bounds")
    path = tmp_path / "sparse-catalogue.xlsx"
    book.save(path)
    book.close()
    with pytest.raises(ValueError, match="dimensions"):
        check_xlsx(path, "catalog")

    book = Workbook()
    book.active.cell(70000, 120, "one")
    book.create_sheet("Second").cell(70000, 120, "two")
    path = tmp_path / "too-many-catalogue-cells.xlsx"
    book.save(path)
    book.close()
    with pytest.raises(ValueError, match="15,000,000 total cells"):
        check_xlsx(path, "catalog")


def test_upload_applies_the_catalogue_budget(tmp_path):
    from werkzeug.datastructures import FileStorage
    from app.workflow_store import check_xlsx

    book = Workbook()
    book.active.cell(94587, 83, "synthetic final cell")
    data = BytesIO()
    book.save(data)
    book.close()
    storage = Store(tmp_path / "upload-storage")
    with storage.transaction() as connection:
        record = storage.upload(connection, FileStorage(stream=BytesIO(data.getvalue()), filename="catalog.xlsx"),
                                "catalog", "synthetic-category", {".xlsx"})
        check_xlsx(storage.path(record), "catalog")
    with pytest.raises(ValueError, match="5,000,000"):
        with storage.transaction() as connection:
            storage.upload(connection, FileStorage(stream=BytesIO(data.getvalue()), filename="queries.xlsx"),
                           "queries", "synthetic-category", {".xlsx"})


@pytest.mark.parametrize("extension", [".json", ".jsonl", ".csv", ".xlsx"])
def test_supported_query_formats_and_xlsx_catalogue(managed, extension):
    import json
    category = post(managed, "/categories", json={"name": "Synthetic Inputs"}).json
    catalog_book = Workbook()
    catalog_book.active.append(["Item Number", "Color"])
    catalog_book.active.append(["00000001", "Blue"])
    catalog_data = BytesIO()
    catalog_book.save(catalog_data)
    catalog_book.close()
    event = {"query": "blue synthetic gloves", "sku": "00000001"}
    if extension in {".json", ".jsonl"}:
        contents = (json.dumps([event]) if extension == ".json" else json.dumps(event) + "\n").encode()
    elif extension == ".csv":
        contents = b"query,sku\nblue synthetic gloves,00000001\n"
    else:
        query_book = Workbook()
        query_book.active.append(["query", "sku"])
        query_book.active.append([event["query"], event["sku"]])
        output = BytesIO()
        query_book.save(output)
        query_book.close()
        contents = output.getvalue()
    response = post(managed, f"/categories/{category['id']}/generate", data={
        "catalog": (BytesIO(catalog_data.getvalue()), "catalog.xlsx"),
        "queries": (BytesIO(contents), "queries" + extension)})
    assert response.status_code == 201, response.json
    assert response.json["summary"]["included_queries"] == 1
    assert response.json["summary"]["matched_sku_count"] == 1


def test_optional_add_to_cart_pairs_and_concurrent_status_reads(managed):
    category, generation = draft(managed)
    response = post(managed, f"/categories/{category['id']}/generate", data={
        "queries_id": generation["queries_id"],
        "atc": (BytesIO(b"query,result_url\nblue synthetic gloves,https://example.test/sku/00000001\n"), "atc.csv")})
    assert response.status_code == 201, response.json
    assert response.json["summary"]["counters"]["atc_pairs_joined"] == 1
    # A foreground writer must not take away status/extraction reads in other workers.
    storage = Store(storage_root(managed.application))
    with storage.transaction() as connection:
        storage.get(connection, "category", category["id"])
        assert managed.get("/api/workflow/state").status_code == 200
        assert managed.get("/healthz").status_code == 200


def test_missing_span_model_and_conflicting_duplicates_fail_preflight(managed):
    from query_pipeline.__main__ import training_summary
    examples = [{"query": query, "category": category, "labels": [], "source": {}}
                for category in ["A", "B"] for query in [category + " one", category + " two"]]
    loaded = [SimpleNamespace(category=category, examples=[row for row in examples if row["category"] == category], source={"total_queries": 2}) for category in ["A", "B"]]
    with pytest.raises(ValueError, match="no trainable span model"):
        training_summary(loaded, examples)
    from query_pipeline.__main__ import consolidate
    left = {"query": "blue glove", "category": "A", "source": {"workbook": "one.xlsx"}, "labels": [
        {"start": 0, "end": 4, "role": "ATTRIBUTE", "attribute": "Color", "normalized_value": "Blue", "request_type": "Wanted"}]}
    right = {**left, "source": {"workbook": "two.xlsx"}, "labels": [{**left["labels"][0], "attribute": "Material"}]}
    with pytest.raises(ValueError, match="Conflicting reviewed labels"):
        consolidate([left, right])
