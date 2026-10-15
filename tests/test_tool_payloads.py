from copy import deepcopy

from video_agent.tool_payloads import model_payload


def test_compaction_keeps_boundary_evidence_and_errors_without_mutation():
    raw = {'validation': {'valid': False, 'errors': [{'code': 'duration_over_limit'}],
                         'warnings': [], 'total_duration_ms': 28480, 'timeline': [{'text': 'duplicate'}]},
           'boundaries': [{'after': {'id': 'next', 'text': '通过软件去开展', 'end_ms': 134240},
                           'extension_within_max': False}], 'note': '人工复核'}
    original = deepcopy(raw)
    payload = model_payload('inspect_plan_boundaries', raw)
    assert payload['boundaries'] == original['boundaries']
    assert payload['validation']['errors'] == original['validation']['errors']
    assert payload['validation']['total_duration_ms'] == 28480
    assert raw == original


def test_search_compaction_keeps_references_and_truncation_warning():
    row = {'id': 'chunk', 'segment_ids': ['s1'], 'text': '原文', 'start_ms': 0, 'end_ms': 1000,
           'embedding_truncated': True, 'preview_url': '/play', 'video_id': 'video'}
    result = model_payload('search_segments', [row])
    assert result == [{k: v for k, v in row.items() if k != 'preview_url'}]
    assert row['preview_url'] == '/play'
    assert model_payload('search_segments', {'error': 'failed'}) == {'error': 'failed'}
