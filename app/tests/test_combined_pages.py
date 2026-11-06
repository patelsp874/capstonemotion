from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest

from app import create_app
from test_annotation_review import decide, get_batch, imported
from test_management_workflow import approve, draft, post

TABS = ["demo", "workbooks", "attributes", "reviews", "training", "files"]


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.tabs = Counter(), {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids[attrs["id"]] += 1
        if "data-tab" in attrs:
            self.tabs[attrs["data-tab"]] = "hidden" in attrs


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app()
    app.config.update(TESTING=True, CAPSTONE_STORAGE_DIR=str(tmp_path / "store"),
                      CAPSTONE_RUNTIME_DIR=str(tmp_path / "missing"))
    return app.test_client()


@pytest.mark.parametrize("tab", TABS)
def test_every_address_serves_the_whole_app_with_its_tab_open(client, tab):
    response = client.get("/" + tab)
    assert response.status_code == 200
    page = Page()
    page.feed(response.text)
    assert page.tabs == {name: name != tab for name in TABS}
    assert [name for name, count in page.ids.items() if count > 1] == []


def test_every_element_the_scripts_use_is_on_the_page(client):
    import re
    page = Page()
    page.feed(client.get("/demo").text)
    static = Path(__file__).parents[1] / "app/static"
    for name in ("workflow.js", "annotation_review.js", "demo.js"):
        used = set(re.findall(r"""\$\(['"]([\w-]+)['"]\)""", (static / name).read_text(encoding="utf-8")))
        assert used <= set(page.ids), (name, used - set(page.ids))


def profile(client, category):
    return client.get(f"/api/workflow/categories/{category['id']}/profile").json


def category_state(client, category):
    return next(item for item in client.get("/api/workflow/state").json["categories"] if item["id"] == category["id"])


def test_attribute_draft_comes_back_until_it_is_approved(client):
    category, generation = draft(client)
    path = f"/categories/{category['id']}/attribute-draft"
    assert "draft" not in profile(client, category)
    assert category_state(client, category)["attribute_draft"] is False
    saved = {"catalog_sha256": profile(client, category)["catalog_sha256"], "reviewed_by": "A Reviewer",
             "fields": [{"source": "Color", "decision": "ignore", "attribute": "", "split_rules": []}]}
    assert post(client, path, json={"draft": saved}).status_code == 200
    assert profile(client, category)["draft"] == saved
    assert category_state(client, category)["attribute_draft"] is True
    approve(client, category, generation)
    assert "draft" not in profile(client, category)
    assert category_state(client, category)["attribute_draft"] is False


def test_attribute_draft_for_another_catalogue_is_not_restored(client):
    category, _ = draft(client)
    post(client, f"/categories/{category['id']}/attribute-draft", json={"draft": {"catalog_sha256": "other", "fields": []}})
    assert "draft" not in profile(client, category)


def test_a_draft_can_be_discarded(client):
    category, _ = draft(client)
    path = f"/categories/{category['id']}/attribute-draft"
    sha = profile(client, category)["catalog_sha256"]
    post(client, path, json={"draft": {"catalog_sha256": sha, "fields": []}})
    assert post(client, path, json={"draft": None}).status_code == 200
    assert "draft" not in profile(client, category)


def test_review_draft_comes_back_and_a_saved_decision_clears_it(client):
    _, _, response = imported(client)
    batch = get_batch(client, response)
    saved = {"query_id": batch["cards"][0]["query_id"], "revision": batch["revision"], "labels": []}
    assert post(client, f"/review-batches/{batch['id']}/draft", json={"draft": saved}).status_code == 200
    restored = client.get(f"/api/workflow/review-batches/{batch['id']}").json
    assert restored["draft"] == saved
    decide(client, restored, 0, "skipped")
    assert client.get(f"/api/workflow/review-batches/{batch['id']}").json["draft"] is None


def test_a_review_draft_never_counts_as_a_decision(client):
    _, _, response = imported(client)
    batch = get_batch(client, response)
    card = batch["cards"][0]
    post(client, f"/review-batches/{batch['id']}/draft", json={"draft": {
        "query_id": card["query_id"], "revision": batch["revision"], "labels": card["ai_labels"]}})
    restored = client.get(f"/api/workflow/review-batches/{batch['id']}").json
    assert restored["counts"]["eligible"] == 0 and restored["cards"][0]["decision"] is None
    assert post(client, f"/review-batches/{batch['id']}/team-export", json={}).status_code == 400


@pytest.mark.parametrize("path", ["/categories/unknown/attribute-draft", "/review-batches/unknown/draft"])
def test_a_draft_needs_a_real_owner(client, path):
    assert post(client, path, json={"draft": {"fields": []}}).status_code == 400


def test_a_draft_must_be_an_object_and_needs_the_workflow_header(client):
    category, _ = draft(client)
    path = f"/categories/{category['id']}/attribute-draft"
    assert post(client, path, json={"draft": "text"}).status_code == 400
    assert client.post("/api/workflow" + path, json={"draft": {}}).status_code in {400, 403}
