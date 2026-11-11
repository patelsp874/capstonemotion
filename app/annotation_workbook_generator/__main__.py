"""Profile catalogue fields, then explicitly approve human-reviewed decisions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
import shutil
import time

from .attribute_map import profile_catalog, validate_map


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    profile = commands.add_parser("profile", help="Create suggestions; no field is approved")
    profile.add_argument("--catalog", type=Path, required=True)
    profile.add_argument("--category", required=True)
    profile.add_argument("--output", type=Path, required=True)
    approve = commands.add_parser("approve", help="Validate manually reviewed field decisions")
    approve.add_argument("--catalog", type=Path, required=True)
    approve.add_argument("--decisions", type=Path, required=True)
    approve.add_argument("--reviewed-by", required=True)
    approve.add_argument("--output-dir", type=Path, required=True)
    approve.add_argument("--confirm-reviewed", action="store_true", help="Every field decision was reviewed by the named human")
    args = parser.parse_args()
    if args.command == "profile":
        result = profile_catalog(args.catalog, args.category)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        print(args.output)
        return
    from query_pipeline.workbooks import human_reviewer
    if not args.confirm_reviewed or not human_reviewer(args.reviewed_by):
        parser.error("Approval requires --reviewed-by and --confirm-reviewed")
    if args.output_dir.exists():
        parser.error("Output directory already exists; preserve earlier approvals and choose a new directory")
    decisions = json.loads(args.decisions.read_text(encoding="utf-8"))
    profile_data = profile_catalog(args.catalog, decisions["category"])
    mapping = validate_map(profile_data, decisions)
    mapping.update(reviewed_by=args.reviewed_by.strip(), confirmed_reviewed=True, reviewed_at=time.time())
    dictionary = {"attributes": [{"name": name} for name in mapping["approved_attributes"]]}
    args.output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".attribute-review-", dir=args.output_dir.parent))
    try:
        for name, value in [("approved_attribute_map.json", mapping), ("approved_attributes.json", dictionary)]:
            (staging / name).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        staging.rename(args.output_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    print(args.output_dir)


if __name__ == "__main__":
    main()
