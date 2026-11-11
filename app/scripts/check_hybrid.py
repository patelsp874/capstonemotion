#!/usr/bin/env python3
"""Run the frozen engineering demo cases, or inspect a single hybrid query offline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-dir', type=Path, default=APP_ROOT / 'instance/hybrid-demo')
    parser.add_argument('--cases', type=Path, default=APP_ROOT.parent / 'docs/hybrid/demo-cases.json')
    parser.add_argument('--query', action='append')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    from app.hybrid_backend import HybridBackend
    backend = HybridBackend(args.runtime_dir)
    health = backend.health()
    if args.query:
        for query in args.query:
            print(json.dumps(backend.predict(query), ensure_ascii=False))
        return
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    results = [{'id': case['id'], 'result': backend.predict(case['query'])} for case in cases]
    report = {'kind': 'engineering behavior checks; not held-out accuracy',
              'cases_sha256': hashlib.sha256(args.cases.read_bytes()).hexdigest(),
              'runtime_sha256': hashlib.sha256((args.runtime_dir / 'runtime.json').read_bytes()).hexdigest(),
              'serving_source_sha256': {path.relative_to(APP_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                                        for path in sorted((APP_ROOT / 'app/extractor').glob('*.py'))
                                        if path.is_file()},
              'adapter_sha256': hashlib.sha256((APP_ROOT / 'app/hybrid_backend.py').read_bytes()).hexdigest(),
              'health': health, 'results': results}
    if args.output:
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(json.dumps(report, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({'cases': len(results), 'backend': health['backend'],
                      'category_modes': health['category_modes'],
                      'output': str(args.output) if args.output else None,
                      'note': report['kind']}, indent=2))


if __name__ == '__main__':
    main()
