"""Provisional AI suggestions and explicit, auditable human review decisions."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import time

from openpyxl import load_workbook

from query_pipeline.workbooks import (ACTIONS, REQUESTS, ROLES, TOKEN, clean, human_reviewer, integer,
                                      load_dictionary, sheet_records, validate_spans, value_key,
                                      workbook_category, load_reviewed_workbook)
from .workflow_store import identifier, public_file

QUERY_FIELDS = ('query_id', 'query')
ORIGINAL_QUERY_FIELDS = QUERY_FIELDS + ('category_check', 'use_for_training', 'annotation_complete', 'annotator', 'review_notes')
SPAN_FIELDS = ('query_id', 'query', 'token_index', 'token_text', 'action', 'role', 'attribute',
               'normalized_value', 'request_type', 'start_char', 'end_char', 'custom_start_char', 'custom_end_char')
SOURCE_FIELDS = ('query_id', 'query', 'token_index', 'token_text', 'start_char', 'end_char')
LABEL_FIELDS = ('role', 'attribute', 'normalized_value', 'request_type', 'custom_start_char', 'custom_end_char')
STATUSES = {'approved', 'empty', 'unsure', 'skipped'}
PHRASE_STATUSES = {'approved', 'rejected', 'pending'}
PHRASE_FIELDS = ('role', 'attribute', 'normalized_value', 'request_type')


def dictionary_info(path):
    aliases, values = load_dictionary(path)
    return aliases, values, sorted(set(aliases.values())), {
        name: sorted(set(entries.values())) for name, entries in values.items() if entries}


def normalize_metadata(label, aliases, values):
    result = dict(label)
    for field in ('role', 'attribute', 'normalized_value', 'request_type'):
        if result.get(field) is not None and not isinstance(result[field], str):
            raise ValueError(f'{field} must be text')
    role = result.get('role')
    if role not in ROLES or result.get('request_type') not in REQUESTS:
        raise ValueError('Every label needs a valid role and request type')
    attribute = clean(result.get('attribute'))
    if role == 'ATTRIBUTE':
        if attribute.casefold() not in aliases:
            raise ValueError(f'Attribute {attribute!r} is not in the approved dictionary')
        attribute = aliases[attribute.casefold()]
    elif attribute:
        raise ValueError('Only ATTRIBUTE labels may have an attribute name')
    normalized = clean(result.get('normalized_value'))
    allowed = values.get(attribute, {})
    if allowed:
        if not normalized or value_key(normalized) not in allowed:
            raise ValueError(f'{attribute}: normalized value must be an approved dictionary value')
        normalized = allowed[value_key(normalized)]
    result.update(attribute=attribute or None, normalized_value=normalized or None)
    return result


def serialize_labels(query, labels, dictionary_path):
    """Translate character selections to the existing strict workbook representation."""
    if not isinstance(labels, list):
        raise ValueError('Labels must be a list')
    aliases, values = load_dictionary(dictionary_path)
    rows = [{'query': query, 'token_index': index, 'token_text': match.group(),
             'start_char': match.start(), 'end_char': match.end(), 'action': 'BACKGROUND',
             **{field: None for field in LABEL_FIELDS}}
            for index, match in enumerate(TOKEN.finditer(query), 1)]
    checked = []
    for label in labels:
        if not isinstance(label, dict):
            raise ValueError('Every label must be an object')
        start = integer(label.get('start'), 'Span start')
        end = integer(label.get('end'), 'Span end')
        if not 0 <= start < end <= len(query):
            raise ValueError('Span offsets must select text inside the raw query')
        normalized = normalize_metadata(label, aliases, values)
        normalized.update(start=start, end=end)
        checked.append(normalized)
    for label in sorted(checked, key=lambda item: item['start']):
        overlap = [row for row in rows if row['start_char'] < label['end'] and label['start'] < row['end_char']]
        if not overlap:
            raise ValueError('Each span must contain query text, not only spaces')
        for index, row in enumerate(overlap):
            if row['action'] != 'BACKGROUND':
                raise ValueError('Overlapping labels or multiple labels within one word are unsupported')
            if index == 0:
                row.update(action='LABEL', **{field: label.get(field) for field in ('role', 'attribute', 'normalized_value', 'request_type')},
                           custom_start_char=label['start'], custom_end_char=label['end'])
            else:
                row['action'] = 'COVERED'
    validated = validate_spans('Human review', 'query', query, list(enumerate(rows, 2)), aliases)
    validate_source_values(validated, values)
    return rows, validated


def validate_source_values(labels, values):
    """Apply the same source-alias conflict rule as training preflight."""
    for label in labels:
        approved = values.get(label.get('attribute'), {}).get(value_key(label['text']))
        if approved and label.get('normalized_value') and approved != label['normalized_value']:
            raise ValueError(f"{label['attribute']}: normalized value conflicts with dictionary value {approved!r} for this text")


def read_book(path, query_fields=QUERY_FIELDS):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        category = workbook_category(book)
        if 'Queries' not in book or 'Spans' not in book:
            raise ValueError('Workbook needs Queries and Spans sheets')
        queries = {}
        for _, row in sheet_records(book['Queries'], query_fields):
            qid = clean(row['query_id'])
            if not qid or qid in queries or not isinstance(row['query'], str) or not row['query'].strip():
                raise ValueError('Queries: invalid or duplicate query')
            queries[qid] = row
        spans = defaultdict(list)
        for number, row in sheet_records(book['Spans'], SPAN_FIELDS):
            qid = clean(row['query_id'])
            if qid not in queries:
                raise ValueError('Spans: unknown query_id')
            spans[qid].append((number, row))
        products = defaultdict(list)
        if 'Matched Products' in book:
            for _, row in sheet_records(book['Matched Products'], ('query_id',)):
                products[clean(row['query_id'])].append(row)
        catalog_values = defaultdict(list)
        if 'Catalog Values' in book:
            for _, row in sheet_records(book['Catalog Values'], ('matched_sku', 'catalog_field', 'catalog_value')):
                catalog_values[clean(row['matched_sku'])].append(row)
        return category, queries, spans, products, catalog_values
    finally:
        book.close()


def import_batch(storage, connection, category, approval, generation, file):
    dictionary = storage.get(connection, 'file', approval['dictionary_id'])
    dictionary_path = storage.path(dictionary)
    source = storage.get(connection, 'file', generation['file_id'])
    source_category, source_queries, source_spans, products, catalog_values = read_book(storage.path(source), ORIGINAL_QUERY_FIELDS)
    imported_category, queries, spans, _, _ = read_book(storage.path(file))
    if imported_category.casefold() != category['name'].casefold() or source_category.casefold() != category['name'].casefold():
        raise ValueError('Workbook category does not match the selected category')
    if set(queries) != set(source_queries):
        raise ValueError('The AI workbook has different query IDs from the original workbook')
    aliases, values = load_dictionary(dictionary_path)
    cards = []
    for qid, source_query in source_queries.items():
        query = source_query['query']
        if queries[qid]['query'] != query:
            raise ValueError(f'{qid}: source query changed from the generated workbook')
        ordered = sorted(spans[qid], key=lambda item: integer(item[1]['token_index'], qid))
        expected = sorted(source_spans[qid], key=lambda item: integer(item[1]['token_index'], qid))
        if len(ordered) != len(expected):
            raise ValueError(f'{qid}: source token rows changed from the generated workbook')
        for (_, row), (_, original) in zip(ordered, expected):
            if any(row[field] != original[field] for field in SOURCE_FIELDS):
                raise ValueError(f'{qid}: source token, query, or offsets changed from the generated workbook')
            action = clean(row['action']).upper()
            if action and action not in ACTIONS:
                raise ValueError(f'{qid}: invalid span action {action!r}')
            # Reject malformed metadata even when the AI marked another row unresolved.
            attribute = clean(row['attribute'])
            if attribute and attribute.casefold() not in aliases:
                raise ValueError(f'{qid}: attribute {attribute!r} is not in the approved dictionary')
            if clean(row['role']) and clean(row['role']) not in ROLES:
                raise ValueError(f'{qid}: invalid label role')
            if clean(row['request_type']) and clean(row['request_type']) not in REQUESTS:
                raise ValueError(f'{qid}: invalid request type')
            if attribute and values.get(aliases[attribute.casefold()]):
                allowed = values[aliases[attribute.casefold()]]
                if value_key(clean(row['normalized_value'])) not in allowed:
                    raise ValueError(f'{qid}: normalized value must be an approved dictionary value')
            custom = [row['custom_start_char'], row['custom_end_char']]
            if any(value is not None and clean(value) for value in custom):
                a, b = integer(custom[0], qid), integer(custom[1], qid)
                if not 0 <= a < b <= len(query) or not (a < row['end_char'] and row['start_char'] < b):
                    raise ValueError(f'{qid}: invalid custom offsets')
        unresolved = any(clean(row['action']).upper() in {'', 'UNSURE'} for _, row in ordered)
        suggestion_error = None
        try:
            labels = validate_spans(file['name'], qid, query, ordered, aliases)
        except ValueError as exc:
            if not unresolved:
                raise
            suggestion_error = str(exc)
            # Preserve the full original rows separately; salvage valid completed suggestions.
            resolved = deepcopy(ordered)
            for _, row in resolved:
                if clean(row['action']).upper() in {'', 'UNSURE'}:
                    row.update(action='BACKGROUND', **{field: None for field in LABEL_FIELDS})
            labels = validate_spans(file['name'], qid, query, resolved, aliases)
        # Keep original suggestions verbatim; validate a canonical copy for eligibility rules.
        canonical = [normalize_metadata(label, aliases, values) for label in labels]
        validate_source_values(canonical, values)
        for label in labels:
            anchor = next((row for _, row in ordered if clean(row['action']).upper() == 'LABEL'
                           and row['start_char'] < label['end'] and label['start'] < row['end_char']), {})
            label['confidence'] = anchor.get('confidence', anchor.get('score'))
            label['evidence'] = anchor.get('evidence', anchor.get('notes'))
        cards.append({'query_id': qid, 'query': query, 'ai_labels': labels,
                      'ai_rows': [row for _, row in ordered], 'suggestion_error': suggestion_error,
                      'evidence': {'product_preview': source_query.get('product_preview'),
                                   'matched_skus': source_query.get('matched_skus'),
                                   'products': products[qid],
                                   'catalog_values': [value for sku in sorted({clean(product.get('matched_sku')) for product in products[qid]})
                                                      for value in catalog_values[sku]],
                                   'ai_notes': queries[qid].get('review_notes'),
                                   'confidence': queries[qid].get('confidence')},
                      'decision': None, 'history': []})
    batch = {'id': identifier(), 'category_id': category['id'], 'category_name': category['name'],
             'generation_id': generation['id'], 'original_file_id': file['id'],
             'source_file_id': source['id'], 'approval_id': approval['id'],
             'dictionary_sha256': dictionary['sha256'], 'revision': 0,
             'created_at': time.time(), 'cards': cards, 'exports': []}
    storage.put(connection, 'review_batch', batch)
    return batch


def summary(batch):
    counts = Counter(card['decision']['status'] if card['decision'] else 'pending' for card in batch['cards'])
    counts = {status: counts[status] for status in ['pending', 'approved', 'empty', 'unsure', 'skipped']}
    counts.update(total=len(batch['cards']), eligible=counts['approved'] + counts['empty'])
    return {key: batch[key] for key in ('id', 'category_id', 'category_name', 'revision', 'created_at')} | {'counts': counts}


def assert_current(storage, connection, batch, approval):
    dictionary = storage.get(connection, 'file', approval['dictionary_id'])
    if batch['approval_id'] != approval['id'] or batch['dictionary_sha256'] != dictionary['sha256']:
        raise ValueError('Review batch dictionary approval is stale; import the workbook against the current approved generation')
    return storage.path(dictionary)


def batch_public(storage, connection, batch, approval=None):
    category = storage.get(connection, 'category', batch['category_id'])
    current = approval or category.get('approval')
    if not current:
        raise ValueError('Approve an attribute dictionary first')
    dictionary = storage.path(storage.get(connection, 'file', current['dictionary_id']))
    aliases, values, attributes, allowed = dictionary_info(dictionary)
    phrases = phrase_list(batch, aliases, values) if batch['approval_id'] == current['id'] else []
    return {**batch, **summary(batch), 'attributes': attributes, 'allowed_values': allowed, 'phrases': phrases,
            'roles': sorted(ROLES), 'requests': sorted(REQUESTS),
            'stale': batch['approval_id'] != current['id'],
            'original_workbook': public_file(storage.get(connection, 'file', batch['original_file_id']))}


def checked_reviewer(batch, payload):
    revision = payload.get('revision')
    if isinstance(revision, bool) or not isinstance(revision, int) or revision != batch['revision']:
        raise ValueError('Review changed in another tab; reload before saving')
    reviewer = payload.get('reviewed_by')
    if not isinstance(reviewer, str) or not 2 <= len(reviewer.strip()) <= 100 or not human_reviewer(reviewer):
        raise ValueError('Enter the named human reviewer making this decision')
    return reviewer.strip()


def card_phrases(card, aliases, values):
    phrases = []
    for label in card['ai_labels']:
        canonical = normalize_metadata(label, aliases, values)
        text = card['query'][label['start']:label['end']]
        key = [value_key(text)] + [canonical.get(field) for field in PHRASE_FIELDS]
        phrases.append({'id': hashlib.sha256(json.dumps(key).encode('utf-8')).hexdigest()[:16], 'text': text,
                        **{field: canonical.get(field) for field in PHRASE_FIELDS},
                        'label': {**{field: canonical.get(field) for field in PHRASE_FIELDS},
                                  'start': label['start'], 'end': label['end']}})
    return phrases


def dictionary_ready(card):
    return bool(card['ai_labels']) and not card['suggestion_error'] and not any(
        clean(row.get('action')).upper() in {'', 'UNSURE'} for row in card['ai_rows'])


def phrase_list(batch, aliases, values):
    decisions = batch.get('phrases', {})
    entries = {}
    for card in batch['cards']:
        for phrase in {phrase['id']: phrase for phrase in card_phrases(card, aliases, values)}.values():
            entry = entries.setdefault(phrase['id'], {key: phrase[key] for key in ('id', 'text', *PHRASE_FIELDS)}
                                       | {'queries': 0, 'examples': [], 'status': decisions.get(phrase['id'], {}).get('status', 'pending')})
            entry['queries'] += 1
            if len(entry['examples']) < 3:
                entry['examples'].append(card['query'])
    return sorted(entries.values(), key=lambda entry: (-entry['queries'], entry['text'].casefold()))


def save_phrases(storage, connection, batch, approval, payload):
    dictionary = assert_current(storage, connection, batch, approval)
    reviewer = checked_reviewer(batch, payload)
    aliases, values = load_dictionary(dictionary)
    known = {entry['id'] for entry in phrase_list(batch, aliases, values)}
    changes = payload.get('phrases')
    if not isinstance(changes, list) or not changes:
        raise ValueError('Choose at least one dictionary entry')
    now = time.time()
    decisions = batch.setdefault('phrases', {})
    for change in changes:
        if not isinstance(change, dict) or change.get('id') not in known or change.get('status') not in PHRASE_STATUSES:
            raise ValueError('Unknown dictionary entry or decision')
        if change['status'] == 'pending':
            decisions.pop(change['id'], None)
        else:
            decisions[change['id']] = {'status': change['status'], 'reviewed_by': reviewer, 'reviewed_at': now}
    revision = batch['revision'] + 1
    applied = {'approved': 0, 'reverted': 0}
    for card in batch['cards']:
        phrases = card_phrases(card, aliases, values)
        covered = dictionary_ready(card) and all(decisions.get(phrase['id'], {}).get('status') == 'approved' for phrase in phrases)
        decision = card['decision']
        if decision is None and covered:
            try:
                _, validated = serialize_labels(card['query'], [phrase['label'] for phrase in phrases], dictionary)
            except ValueError:
                continue
            card['decision'] = {'status': 'approved', 'labels': validated, 'reviewed_by': reviewer, 'reviewed_at': now,
                                'revision': revision, 'source': 'dictionary'}
            card['history'].append(deepcopy(card['decision']))
            applied['approved'] += 1
        elif decision and decision.get('source') == 'dictionary' and not covered:
            card['decision'] = None
            card['history'].append({'status': 'pending', 'labels': [], 'reviewed_by': reviewer, 'reviewed_at': now,
                                    'revision': revision, 'source': 'dictionary'})
            applied['reverted'] += 1
    batch['revision'] = revision
    storage.put(connection, 'review_batch', batch)
    return applied


def save_decision(storage, connection, batch, approval, qid, payload):
    dictionary = assert_current(storage, connection, batch, approval)
    reviewer = checked_reviewer(batch, payload)
    status = payload.get('status')
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError('Choose approved, empty, unsure or skipped')
    card = next((item for item in batch['cards'] if item['query_id'] == qid), None)
    if card is None:
        raise ValueError('Unknown review query')
    labels = payload.get('labels', [])
    if not isinstance(labels, list):
        raise ValueError('Labels must be a list')
    if status == 'approved' and not labels:
        raise ValueError('Use the explicit no attributes action to approve an empty query')
    if status == 'empty' and labels:
        raise ValueError('No attributes requires an empty label list')
    _, validated = serialize_labels(card['query'], labels, dictionary)
    decision = {'status': status, 'labels': validated, 'reviewed_by': reviewer,
                'reviewed_at': time.time(), 'revision': batch['revision'] + 1}
    card['decision'] = decision
    card['history'].append(deepcopy(decision))
    batch['revision'] += 1
    storage.put(connection, 'review_batch', batch)
    return batch


def export_batch(storage, connection, batch, category, approval):
    dictionary = assert_current(storage, connection, batch, approval)
    if not summary(batch)['counts']['eligible']:
        raise ValueError('Approve at least one query before creating training data')
    source = storage.get(connection, 'file', batch['source_file_id'])
    book = load_workbook(storage.path(source))
    try:
        queries, spans = book['Queries'], book['Spans']
        query_columns = {cell.value: cell.column for cell in queries[1]}
        span_columns = {cell.value: cell.column for cell in spans[1]}
        cards = {card['query_id']: card for card in batch['cards']}
        serialized = {}
        for row in range(2, queries.max_row + 1):
            qid = clean(queries.cell(row, query_columns['query_id']).value)
            card = cards[qid]
            decision = card['decision']
            eligible = bool(decision and decision['status'] in {'approved', 'empty'})
            fields = {'use_for_training': 'YES' if eligible else 'NO',
                      'category_check': 'YES' if eligible else None,
                      'annotation_complete': 'YES' if eligible else None,
                      'annotator': decision['reviewed_by'] if eligible else None,
                      'review_notes': f"Human review batch {batch['id']}; revision {batch['revision']}"}
            for name, value in fields.items():
                cell = queries.cell(row, query_columns[name], value)
                cell.data_type = 's'
            serialized[qid] = serialize_labels(card['query'], decision['labels'] if eligible else [], dictionary)[0]
        for row in range(2, spans.max_row + 1):
            qid = clean(spans.cell(row, span_columns['query_id']).value)
            token = int(spans.cell(row, span_columns['token_index']).value)
            data = serialized[qid][token - 1]
            for name in ('action', *LABEL_FIELDS):
                cell = spans.cell(row, span_columns[name])
                cell.value = data[name]
                if isinstance(data[name], str):
                    cell.data_type = 's'
        key, path = storage.new_path(connection, '.xlsx')
        book.save(path)
    finally:
        book.close()
    checked = load_reviewed_workbook(path, dictionary, category['name'])
    file = storage.register(connection, key, path, f"{category['name']}-human-reviewed-r{batch['revision']}.xlsx", 'reviewed', category['id'])
    record = {'id': file['id'], 'name': file['name'], 'eligible_queries': len(checked.examples),
              'total_queries': checked.source['total_queries'], 'dictionary_sha256': batch['dictionary_sha256'],
              'approval_id': approval['id'], 'review_batch_id': batch['id'], 'review_revision': batch['revision'],
              'created_at': time.time()}
    category['reviewed'].append(record)
    batch['exports'].append(deepcopy(record))
    storage.put(connection, 'category', category)
    storage.put(connection, 'review_batch', batch)
    return {**record, **public_file(file)}


def validate_training_export(storage, connection, record, approval):
    if not record.get('review_batch_id'):
        raise ValueError('Legacy workbook has no app review audit; import it into the review queue first')
    batch = storage.get(connection, 'review_batch', record['review_batch_id'])
    assert_current(storage, connection, batch, approval)
    if record.get('review_revision') != batch['revision']:
        raise ValueError('Review decisions changed; create and select a fresh training workbook from the review queue')
