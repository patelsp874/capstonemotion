"""Going back from the second pop-up renames a new category."""
from test_annotation_review import reviewer  # noqa: F401 (shared pytest fixture)
from test_management_workflow import draft, post


def test_a_new_category_can_be_renamed_until_its_catalogue_is_uploaded(reviewer):  # noqa: F811
    first = post(reviewer, "/categories", json={"name": "Hoses"}).json
    post(reviewer, "/categories", json={"name": "Belts"})
    renamed = post(reviewer, f"/categories/{first['id']}/rename", json={"name": "Industrial Hoses"})
    assert renamed.status_code == 200 and renamed.json["name"] == "Industrial Hoses"
    assert post(reviewer, f"/categories/{first['id']}/rename", json={"name": "industrial hoses "}).status_code == 200
    taken = post(reviewer, f"/categories/{first['id']}/rename", json={"name": "belts"})
    assert taken.status_code == 400 and "already exists" in taken.json["error"]
    category, _ = draft(reviewer, name="Gloves Again")
    locked = post(reviewer, f"/categories/{category['id']}/rename", json={"name": "Other"})
    assert locked.status_code == 400 and "before its catalogue" in locked.json["error"]
