"""AI workbooks remain provisional until auditable app review decisions exist."""
from io import BytesIO
import json

from openpyxl import load_workbook
import pytest

from app import create_app
from app.annotation_review import serialize_labels
from app.workflow_store import Store, storage_root
from query_pipeline.workbooks import load_reviewed_workbook
from test_management_workflow import approve, draft, post, reviewed_bytes


@pytest.fixture()
def reviewer(tmp_path, monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    app = create_app()
    app.config.update(TESTING=True, CAPSTONE_STORAGE_DIR=str(tmp_path / 'store'),
                      CAPSTONE_RUNTIME_DIR=str(tmp_path / 'missing'))
    return app.test_client()


def imported(client, defect=None, transform=None):
    category, generation = draft(client)
    approved, _ = approve(client, category, generation)
    content = reviewed_bytes(client, approved['generation'], defect)
    if transform:
        book = load_workbook(BytesIO(content))
        transform(book)
        result = BytesIO()
        book.save(result)
        book.close()
        content = result.getvalue()
    result = post(client, f"/categories/{category['id']}/reviewed", data={
        'generation_id': approved['generation']['id'], 'workbooks': (BytesIO(content), 'ai.xlsx')})
    return category, approved, result


def get_batch(client, response):
    assert response.status_code == 201, response.json
    return client.get('/api/workflow/review-batches/' + response.json['batches'][0]['id']).json


def decide(client, batch, n, status, labels=None, **extra):
    return post(client, f"/review-batches/{batch['id']}/queries/{batch['cards'][n]['query_id']}", json={
        'revision': batch['revision'], 'status': status,
        'labels': labels if labels is not None else (batch['cards'][n]['ai_labels'] if status == 'approved' else []),
        'reviewed_by': 'Human Test Reviewer', **extra})


@pytest.mark.parametrize('defect', [None, 'signoff', 'incomplete', 'action'])
def test_ai_signoffs_never_create_eligible_training_data(reviewer, defect):
    category, _, response = imported(reviewer, defect)
    batch = get_batch(reviewer, response)
    assert batch['counts'] == dict(pending=4, approved=0, empty=0, unsure=0, skipped=0, total=4, eligible=0)
    assert all(card['decision'] is None for card in batch['cards'])
    assert reviewer.get('/api/workflow/state').json['categories'][0]['reviewed'] == []
    assert post(reviewer, f"/review-batches/{batch['id']}/export", json={}).status_code == 400
    report = post(reviewer, '/validate', json={'selections':[{'category_id':category['id'], 'workbook_ids':[batch['original_file_id']]}]})
    assert report.json['valid'] is False
    if defect == 'action':
        assert batch['cards'][0]['suggestion_error']


def test_source_text_and_offsets_validated_even_without_training_flags(reviewer):
    def change(book):
        sheet = book['Queries']
        columns = {c.value:c.column for c in sheet[1]}
        sheet.cell(2,columns['query']).value = 'changed source'
        sheet.cell(2,columns['use_for_training']).value = 'NO'
    _, _, response = imported(reviewer, transform=change)
    assert response.status_code == 400 and 'source query changed' in response.json['error']
    storage = Store(storage_root(reviewer.application))
    with storage.transaction(write=False) as connection:
        assert not storage.all(connection,'review_batch')
        assert not [f for f in storage.all(connection,'file') if f['kind'] == 'ai_suggestions']


def test_approve_correct_empty_and_unresolved_roundtrip_with_audit(reviewer):
    category, _, response = imported(reviewer)
    batch = get_batch(reviewer,response)
    original = json.loads(json.dumps(batch['cards'][0]['ai_labels']))
    correction = [{**original[0], 'request_type':'Excluded'}]
    batch = decide(reviewer,batch,0,'approved',correction).json
    batch = decide(reviewer,batch,1,'empty').json
    batch = decide(reviewer,batch,2,'unsure').json
    assert batch['counts']['pending'] == 1
    batch = decide(reviewer,batch,2,'skipped').json
    assert batch['cards'][0]['ai_labels'] == original
    assert batch['cards'][0]['decision']['labels'][0]['request_type'] == 'Excluded'
    assert [d['status'] for d in batch['cards'][2]['history']] == ['unsure','skipped']
    response = post(reviewer, f"/review-batches/{batch['id']}/export", json={})
    assert response.status_code == 201, response.json
    workbook = response.json['workbook']
    storage = Store(storage_root(reviewer.application))
    with storage.transaction(write=False) as connection:
        file = storage.get(connection,'file',workbook['id'])
        cat = storage.get(connection,'category',category['id'])
        dictionary = storage.path(storage.get(connection,'file',cat['approval']['dictionary_id']))
        loaded = load_reviewed_workbook(storage.path(file),dictionary,category['name'])
    assert len(loaded.examples) == 2
    assert loaded.examples[0]['labels'][0]['start'] == original[0]['start']
    assert loaded.examples[0]['labels'][0]['end'] == original[0]['end']
    assert loaded.examples[1]['labels'] == []
    # A second app sees the same source and decisions after reload.
    other = create_app()
    other.config.update(reviewer.application.config)
    restored = other.test_client().get('/api/workflow/review-batches/' + batch['id']).json
    assert restored['cards'] == batch['cards']
    # Revoking a decision invalidates every earlier snapshot at training selection.
    updated = decide(reviewer,restored,0,'skipped').json
    assert updated['counts']['eligible'] == 1
    report = post(reviewer,'/validate',json={'selections':[{'category_id':category['id'],'workbook_ids':[workbook['id']]}]})
    assert report.json['valid'] is False and 'fresh training workbook' in report.json['errors'][0]


def test_decisions_reject_invalid_metadata_spans_and_stale_saves(reviewer):
    _, _, response = imported(reviewer)
    batch = get_batch(reviewer,response)
    label = batch['cards'][0]['ai_labels'][0]
    for changed in [{'attribute':'Invented'}, {'start':-1}, {'end':999}, {'role':'INVENTED'},
                    {'request_type':'Definitely'}, {'start':True}, {'normalized_value':{'bad':'type'}}]:
        result = decide(reviewer,batch,0,'approved',[{**label,**changed}])
        assert result.status_code == 400, result.json
    for status in [[], {}, 7]:
        assert decide(reviewer,batch,0,status).status_code == 400
    assert decide(reviewer,batch,0,'approved',[label,label]).status_code == 400
    assert decide(reviewer,batch,0,'approved',[]).status_code == 400
    assert decide(reviewer,batch,0,'empty',[label]).status_code == 400
    assert decide(reviewer,batch,0,'approved',reviewed_by='AI').status_code == 400
    saved = decide(reviewer,batch,0,'approved')
    assert saved.status_code == 200
    assert decide(reviewer,batch,1,'empty').status_code == 400
    assert len(saved.json['cards'][0]['history']) == 1


def test_dictionary_values_and_exact_unicode_spans(tmp_path):
    dictionary = tmp_path / 'dictionary.json'
    dictionary.write_text(json.dumps({'attributes':[{'name':'Color','aliases':['colour'],'values':[{'canonical':'Blue','aliases':['azure']},{'canonical':'Red'}]}]}), encoding="utf-8")
    label = {'start':2,'end':6,'role':'ATTRIBUTE','attribute':'colour','normalized_value':'azure','request_type':'Wanted'}
    rows, labels = serialize_labels('😀 blue gloves',[label],dictionary)
    assert labels[0]['text'] == 'blue' and labels[0]['attribute'] == 'Color' and labels[0]['normalized_value'] == 'Blue'
    assert rows[1]['custom_start_char'] == 2
    for value in ['MadeUp','',None]:
        with pytest.raises(ValueError,match='approved dictionary value'):
            serialize_labels('😀 blue gloves',[{**label,'normalized_value':value}],dictionary)
    with pytest.raises(ValueError,match='conflicts with dictionary value'):
        serialize_labels('😀 blue gloves',[{**label,'normalized_value':'Red'}],dictionary)
    _, partial = serialize_labels('blue gloves',[{**label,'start':0,'end':2}],dictionary)
    assert partial[0]['text'] == 'bl'  # exact character boundaries retained for training preflight


def test_stale_dictionary_blocks_review_and_export(reviewer):
    category, approved, response = imported(reviewer)
    batch = get_batch(reviewer,response)
    batch = decide(reviewer,batch,0,'approved').json
    # Reapproving creates a new immutable dictionary approval, even for identical fields.
    approve(reviewer,category,approved['generation'])
    assert decide(reviewer,batch,1,'empty').status_code == 400
    assert post(reviewer,f"/review-batches/{batch['id']}/export",json={}).status_code == 400


def test_legacy_workbooks_do_not_bypass_queue(reviewer):
    category, _, response = imported(reviewer)
    batch = get_batch(reviewer,response)
    storage = Store(storage_root(reviewer.application))
    with storage.transaction() as connection:
        cat = storage.get(connection,'category',category['id'])
        cat['reviewed'].append({'id':batch['original_file_id'],'eligible_queries':4,'total_queries':4})
        storage.put(connection,'category',cat)
    report = post(reviewer,'/validate',json={'selections':[{'category_id':category['id'],'workbook_ids':[batch['original_file_id']]}]})
    assert report.json['valid'] is False and 'no app review audit' in report.json['errors'][0]


@pytest.mark.parametrize('value, message', [('Purple', 'approved dictionary value'), ('Red', 'conflicts with dictionary value')])
def test_import_rejects_invalid_values_even_on_nontraining_rows(reviewer, value, message):
    category, generation = draft(reviewer)
    approved, _ = approve(reviewer, category, generation)
    storage = Store(storage_root(reviewer.application))
    with storage.transaction() as connection:
        cat = storage.get(connection, 'category', category['id'])
        dictionary = storage.json_file(connection, {'attributes': [{
            'name': 'Color', 'values': [{'canonical': color} for color in ['Blue', 'Red', 'Green', 'Yellow']]
        }]}, 'restricted.json', 'dictionary', category['id'])
        cat['approval']['dictionary_id'] = dictionary['id']
        storage.put(connection, 'category', cat)
    book = load_workbook(BytesIO(reviewed_bytes(reviewer, approved['generation'])))
    spans = book['Spans']
    columns = {cell.value: cell.column for cell in spans[1]}
    spans.cell(2, columns['normalized_value']).value = value
    queries = book['Queries']
    columns = {cell.value: cell.column for cell in queries[1]}
    for row in range(2, queries.max_row + 1):
        queries.cell(row, columns['use_for_training']).value = 'NO'
    content = BytesIO()
    book.save(content)
    book.close()
    response = post(reviewer, f"/categories/{category['id']}/reviewed", data={
        'generation_id': approved['generation']['id'], 'workbooks': (BytesIO(content.getvalue()), 'bad-values.xlsx')})
    assert response.status_code == 400 and message in response.json['error']
    assert reviewer.get('/api/workflow/review-batches').json['batches'] == []
