import pytest

from video_agent.retrieval_eval import fingerprint, score_query, summarize, validate_dataset


def test_rank_metrics_macro_denominators_and_absent_groups():
    q = {'answerable': True, 'relevant_ids': ['a', 'b']}
    score = score_query(q, ['x', 'a', 'y', 'b'])
    assert score['hit_at_1'] is False
    assert score['hit_at_k'] is True
    assert score['recall_at_k'] == .5
    assert score['reciprocal_rank_at_k'] == .5
    missing = score_query(q, [])
    negative = score_query({'answerable': False}, ['x'])
    result = summarize([score, missing, negative])
    assert result['answerable_count'] == 2
    assert result['no_answer_count'] == 1
    assert result['recall_at_k'] == .25
    assert result['hit_at_k'] == .5
    assert result['no_answer_candidate_rate'] == 1
    assert summarize([negative])['hit_at_k'] is None
    assert summarize([score])['no_answer_candidate_rate'] is None
    with pytest.raises(ValueError):
        score_query(q, ['a', 'a'])


def test_frozen_corpus_and_relevance_labels_reject_stale_or_invalid_data():
    corpus = [{'id': 'a', 'text': '原文'}]
    query = {'id': 'q1', 'query': '问题', 'answerable': True, 'relevant_ids': ['a'],
             'group': 'literal', 'rationale': '依据原文'}
    dataset = {'schema': 1, 'unit': 'chunk', 'corpus_sha256': fingerprint(corpus), 'queries': [query]}
    validate_dataset(dataset, corpus)
    with pytest.raises(ValueError, match='Corpus changed'):
        validate_dataset(dataset, [{'id': 'a', 'text': '更新后原文'}])
    for changes in ({'relevant_ids': ['unknown']}, {'answerable': False}, {'query': ''},
                    {'relevant_ids': ['a', 'a']}):
        with pytest.raises(ValueError):
            validate_dataset({**dataset, 'queries': [{**query, **changes}]}, corpus)
    with pytest.raises(ValueError):
        validate_dataset({**dataset, 'queries': [query, query]}, corpus)
