"""Evaluate reviewed queries only when every compared runtime proves independence."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from query_pipeline.workbooks import query_key


def query_digest(query):
    return hashlib.sha256(query_key(query).encode()).hexdigest()


def prf(truth, predicted):
    tp = len(truth & predicted)
    fp, fn = len(predicted - truth), len(truth - predicted)
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return dict(tp=tp, fp=fp, fn=fn, support=len(truth), predicted=len(predicted),
                precision=precision, recall=recall, f1=f1)


def score_examples(examples, predict):
    """Metric mechanics for inputs whose review and independence were checked upstream."""
    truth, detected, accepted, review, values, gold_values = (set() for _ in range(6))
    correct = abstained = 0
    selections = defaultdict(lambda: dict(queries=0, correct=0, abstained=0, wrong=0))
    notices = 0
    unscorable_values = set()
    for index, example in enumerate(examples):
        category = example['category']
        result = predict(example['query'])
        selection = result.get('category')
        group = selections[category]
        group['queries'] += 1
        if selection == category:
            correct += 1
            group['correct'] += 1
        elif selection is None:
            abstained += 1
            group['abstained'] += 1
        else:
            group['wrong'] += 1
        for label in example['labels']:
            identity = (index, category, category, label['start'], label['end'], label['role'], label.get('attribute'))
            truth.add(identity)
            if label.get('normalized_value') is not None:
                gold_values.add(identity + (label['normalized_value'], label['request_type']))
            else:
                unscorable_values.add(identity)
        for field, target in [('extractions', accepted), ('review_candidates', review)]:
            for item in result.get(field, []):
                if item.get('start') is None or item.get('end') is None:
                    notices += field == 'review_candidates'
                    continue
                # Both selected category and span owner belong in the identity.
                # Wrong routing must never earn extraction credit via a shared name.
                identity = (index, selection, item.get('category', selection), item['start'], item['end'], item['role'], item.get('attribute'))
                target.add(identity)
                detected.add(identity)
                if field == 'extractions' and item.get('normalized_value') is not None and identity not in unscorable_values:
                    values.add(identity + (item['normalized_value'], item.get('request_type', 'Wanted')))
    total = len(examples)
    def metrics(gold, found, kept=None):
        if kept is not None:
            gold, found = {x for x in gold if kept(x)}, {x for x in found if kept(x)}
        return prf(gold, found)
    def extraction(kept=None):
        return {'detected_spans': metrics(truth, detected, kept),
                'accepted_spans': metrics(truth, accepted, kept),
                'review_needed_spans': metrics(truth, review, kept),
                'accepted_normalized_values_and_requests': metrics(gold_values, values, kept)}
    categories = sorted(selections)
    by_category = {}
    for category in categories:
        selected = selections[category]
        selected['accuracy'] = selected['correct'] / selected['queries']
        by_category[category] = {'category_selection': selected,
                                 'extraction': extraction(lambda x, name=category: examples[x[0]]['category'] == name)}
    attributes = defaultdict(dict)
    for category in categories:
        labels = {(x[5], x[6]) for x in truth | detected if examples[x[0]]['category'] == category}
        for role, attribute in sorted(labels, key=lambda x: (x[0], x[1] or '')):
            def kept(x, name=category, r=role, a=attribute):
                return examples[x[0]]['category'] == name and x[5:7] == (r, a)
            attributes[category][attribute if role == 'ATTRIBUTE' else 'ROLE::' + role] = extraction(kept)
    return {'status': 'held_out', 'queries': total,
            'category_selection': {'queries': total, 'correct': correct, 'abstained': abstained,
                                   'wrong': total - correct - abstained, 'accuracy': correct / total if total else None},
            'extraction': extraction(), 'by_category': by_category, 'by_attribute': dict(attributes),
            'review_notices_without_spans': notices, 'spans_without_reviewed_normalized_value': len(unscorable_values),
            'note': 'Exact spans include category, role and attribute. Normalized values also require the exact request type. Null metrics have no denominator; scores are not accuracy.'}


def independence(registry, examples):
    provenance = registry.get('provenance', {})
    known = provenance.get('training_query_sha256')
    if known is not None and (not isinstance(known, list) or any(
            not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key)
            for key in known)):
        raise ValueError('Invalid training-query provenance inventory')
    overlap = set(known or []) & {query_digest(row['query']) for row in examples}
    if overlap:
        raise ValueError(f'Evaluation overlaps {len(overlap)} known training query group(s); provide untouched reviewed queries')
    if provenance.get('inherited_training_queries_known') is not True or known is None:
        return 'Complete inherited model and query-derived lookup training membership is unavailable.'
    return None


def evaluate_runtimes(examples, runtimes):
    """Compare every runtime on exactly the same untouched, reviewed queries."""
    from .category_backend import backend_for_runtime
    if not examples:
        raise ValueError('Evaluation needs complete human-reviewed examples')
    backends, reasons = {}, {}
    for label, directory in runtimes.items():
        root = Path(directory).resolve()
        registry = json.loads((root / 'runtime.json').read_text(encoding="utf-8"))
        reason = independence(registry, examples)
        backend = backend_for_runtime(root)
        backend.health()
        backends[label] = backend
        if reason:
            reasons[label] = reason
    summary = {'query_groups': len({query_digest(row['query']) for row in examples}),
               'reviewed_examples': len(examples),
               'by_category': {category: sum(row['category'] == category for row in examples)
                               for category in sorted({row['category'] for row in examples})},
               'query_set_sha256': hashlib.sha256(json.dumps(sorted(
                   (row['category'], query_digest(row['query'])) for row in examples)).encode()).hexdigest()}
    if reasons:
        return {'status': 'unavailable', 'reason': 'Independent accuracy cannot be established for every supplied runtime.',
                'runtime_reasons': reasons, 'data': summary, 'category_selection': None,
                'exact_span_attribute_extraction': None, 'accepted_extraction': None,
                'review_needed_extraction': None, 'normalized_values': None,
                'needed': 'Provide complete training-query provenance, including inherited models and query-derived lookups, and a separate complete human-reviewed test workbook. Do not reuse training workbooks as a test.'}
    return {'status': 'held_out', 'data': summary,
            'runtimes': {name: score_examples(examples, backend.predict) for name, backend in backends.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-dir', type=Path, required=True)
    parser.add_argument('--baseline-dir', type=Path)
    parser.add_argument('--config', type=Path, required=True, help='Category/dictionary/reviewed-workbook JSON; inputs are evaluated, never fitted')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from .hybrid_training import resolve_inputs, reviewed_inputs
    config = resolve_inputs(json.loads(args.config.read_text(encoding="utf-8")), args.config.parent)
    _, examples, _ = reviewed_inputs(config)
    runtimes = {'integrated': args.runtime_dir}
    if args.baseline_dir:
        runtimes['baseline'] = args.baseline_dir
    report = evaluate_runtimes(examples, runtimes)
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(report, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({'status': report['status'], 'report': str(args.output)}, indent=2))


if __name__ == '__main__':
    main()
