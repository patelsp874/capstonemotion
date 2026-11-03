import pytest

from app.hybrid_evaluation import independence, query_digest, score_examples


def example(category='Gloves'):
    return {'query': 'blue gloves', 'category': category, 'labels': [
        {'start': 0, 'end': 4, 'role': 'ATTRIBUTE', 'attribute': 'Color',
         'normalized_value': 'Blue', 'request_type': 'Wanted'}]}


def result(category='Gloves', review=False, value='Blue', request='Wanted'):
    item = {'start': 0, 'end': 4, 'role': 'ATTRIBUTE', 'attribute': 'Color',
            'normalized_value': value, 'request_type': request, 'category': category}
    return {'category': category, 'extractions': [] if review else [item],
            'review_candidates': [item] if review else []}


def test_wrong_category_cannot_earn_shared_attribute_or_value_credit():
    report = score_examples([example()], lambda _: result('Ball Bearings'))
    assert report['category_selection']['wrong'] == 1
    for measure in report['extraction'].values():
        assert measure['tp'] == 0
    assert report['extraction']['accepted_spans']['fn'] == 1
    assert report['extraction']['accepted_spans']['fp'] == 1


def test_detected_review_accepted_and_normalized_request_are_separate():
    review = score_examples([example()], lambda _: result(review=True))
    assert review['extraction']['detected_spans']['tp'] == 1
    assert review['extraction']['review_needed_spans']['tp'] == 1
    assert review['extraction']['accepted_spans']['tp'] == 0
    excluded = score_examples([example()], lambda _: result(request='Excluded'))
    assert excluded['extraction']['accepted_spans']['tp'] == 1
    assert excluded['extraction']['accepted_normalized_values_and_requests']['tp'] == 0
    assert excluded['by_attribute']['Gloves']['Color']['accepted_spans']['support'] == 1


def test_overlap_blocks_scoring_even_when_inherited_provenance_unknown():
    registry = {'provenance': {'training_query_sha256': [query_digest('BLUE   gloves')]}}
    with pytest.raises(ValueError, match='overlaps'):
        independence(registry, [example()])
    assert independence({}, [example()])
    assert independence({'provenance': {'inherited_training_queries_known': True,
                                       'training_query_sha256': []}}, [example()]) is None


def test_abstention_and_empty_denominators_are_explicit():
    report = score_examples([example()], lambda _: {'category': None, 'review_candidates': [{'reason': 'unclear'}]})
    assert report['category_selection']['abstained'] == 1
    assert report['extraction']['accepted_spans']['precision'] is None
    assert report['review_notices_without_spans'] == 1


def test_legacy_evaluator_also_requires_correct_category(monkeypatch):
    from query_pipeline import models
    monkeypatch.setattr(models, 'classify', lambda *args: {'category': 'Ball Bearings'})
    predicted = result('Ball Bearings')['extractions'][0]
    predicted['text'] = 'blue'
    monkeypatch.setattr(models, 'extract', lambda *args: ([predicted], []))
    report = models.evaluate(None, {'Ball Bearings': None}, {'Ball Bearings': {}},
                             [example()], [], .55, .65)
    assert report['category_correct'] == 0
    assert report['span_detection_exact']['Gloves']['true_positive'] == 0


@pytest.mark.parametrize('name', ['AI', 'Codex (AI)', 'Claude (AI)', 'ChatGPT', 'Luke (AI)'])
def test_explicit_ai_author_is_not_a_human_signoff(name):
    from query_pipeline.workbooks import human_reviewer
    assert not human_reviewer(name)


def test_invalid_numeric_units_do_not_crash_or_emit_nonfinite_json():
    from app.extractor.train import parse_number
    assert parse_number('1/0') is None
    assert parse_number('NaN') is None
    assert parse_number('1e309') is None
    assert parse_number('1-5/8') == 1.625


def test_unreviewed_normalization_is_not_invented_as_a_value_target():
    row = example()
    row['labels'][0]['normalized_value'] = None
    report = score_examples([row], lambda _: result())
    assert report['extraction']['accepted_spans']['tp'] == 1
    assert report['extraction']['accepted_normalized_values_and_requests']['predicted'] == 0
    assert report['spans_without_reviewed_normalized_value'] == 1
