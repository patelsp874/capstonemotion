# Historical offline extractor tests

These tests exercise the older catalogue/rules extractor, which is no longer used by Flask.
Install `requirements-legacy.txt` to run them explicitly from `app/`:

```sh
python -m pytest legacy_tests -q
```

The baseline on story/67-merging-code already had seven failures in this suite before
integration; see `docs/integration-review.md`. They remain visible and are not xfailed.
The two obsolete family-based HTTP tests were replaced by canonical API tests in
`tests/test_category_api.py`. All other historical assertions are retained.
