#!/usr/bin/env python3
"""Exercise live Flask endpoints and compare manual queries to the source pipeline."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen


def request(base, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = Request(base.rstrip("/") + path, data=data,
                  headers={"Content-Type": "application/json"} if data else {})
    with urlopen(req, timeout=30) as response:
        raw = response.read().decode()
        return response.status, json.loads(raw) if "json" in response.headers.get("Content-Type", "") else raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--manual-queries", type=Path, required=True)
    parser.add_argument("--source-project", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "instance/demo-checks.json")
    args = parser.parse_args()
    category, cases = None, []
    for line in args.manual_queries.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            category = line[3:].strip()
        match = re.match(r"\d+\. `(.+)`", line)
        if match:
            cases.append((category, match.group(1)))
    if len(cases) != 80:
        parser.error(f"Expected the 80-query manual checklist; found {len(cases)}")
    cases += [(None, "steel 12 in"), (None, "purple zebras"),
              ("Gloves", "non nitrile gloves"), ("Gloves", "gloves without latex or nitrile")]
    endpoint_checks = {}
    for path in ["/healthz", "/api/extract/health", "/demo"]:
        status, body = request(args.base_url, path)
        assert status == 200, (path, status)
        endpoint_checks[path] = status
        if path == "/healthz":
            assert body == "ok"
        elif path.endswith("/health"):
            assert body["backend"] == "category-first" and len(body["categories"]) == 4
        else:
            assert '<form id="search"' in body and '<tbody id="rows">' in body
    predictions = [request(args.base_url, "/api/extract", {"query": query})[1] for _, query in cases]
    state = json.loads((args.source_project / "data/state.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as temporary:
        inputs = Path(temporary) / "queries.json"
        inputs.write_text(json.dumps([query for _, query in cases]), encoding="utf-8")
        result = subprocess.run([sys.executable, "-m", "query_pipeline", "predict", "--model-dir",
                                 str(args.source_project / state["active_model"]), "--input", str(inputs)],
                                cwd=args.source_project / "query_pipeline", capture_output=True, text=True, check=True)
        original = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert len(original) == len(predictions)
    assert predictions == original, "Flask prediction differs from original Capstone Project predictor"
    counts, manual, wrong = Counter(), [], []
    for index, ((expected, query), prediction) in enumerate(zip(cases, predictions)):
        selected = prediction["category"]
        outcome = "correct" if selected == expected else "abstained" if selected is None else "wrong"
        if index < 80:
            counts[outcome] += 1
        if outcome == "wrong":
            wrong.append(query)
        if selected is None:
            assert not prediction["extractions"] and not prediction["review_candidates"]
        manual.append({"expected_category": expected, "outcome": outcome, "source_parity": True,
                       "prediction": prediction})
    assert not wrong, f"Unexpected category decisions: {wrong}"
    report = {"endpoints": endpoint_checks, "source_parity_queries": len(cases),
              "manual_80_category_results": dict(counts), "queries": manual}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "queries"}, indent=2))
    print(f"Detailed results (local only): {args.output}")


if __name__ == "__main__":
    main()
