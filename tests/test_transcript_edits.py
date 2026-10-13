from copy import deepcopy

from video_agent.db import connect
from video_agent.search import candidates
from video_agent.semantic import cache_key
from test_transcription import fixture
from test_plans import prepared


def test_correction_search_index_history_and_pinned_plan(fixture):
    client, settings, project, video, old, plan = prepared(fixture)
    saved = client.post(f'/projects/{project}/plans', json=plan).json()
    old_candidates = candidates(settings, project, 'chunk')
    body = {'base_transcript_id': old['id'], 'reason': '核对原片姓名',
            'changes': [{'segment_id': old['segments'][0]['id'], 'text': '陈佩斯介绍喜剧。'}]}
    response = client.post(f'/videos/{video}/transcript/revisions', json=body)
    assert response.status_code == 201, response.text
    new = response.json()
    assert new['version'] == 2 and new['id'] != old['id']
    assert [(s['start_ms'], s['end_ms']) for s in new['segments']] == [(s['start_ms'], s['end_ms']) for s in old['segments']]
    assert client.get(f'/videos/{video}/transcripts/1').json() == old
    assert client.get(f'/videos/{video}/transcript').json() == new
    history = client.get(f'/videos/{video}/transcripts').json()
    assert [r['active'] for r in history] == [True, False]
    assert history[0]['correction']['changes'][0]['before'] == old['segments'][0]['text']
    hits = client.post(f'/projects/{project}/search', json={'query': '陈佩斯'}).json()['results']
    assert hits and hits[0]['transcript_id'] == new['id']
    assert not client.post(f'/projects/{project}/search', json={'query': '背景'}).json()['results']
    assert cache_key(project, 'chunk', old_candidates, {}) != cache_key(project, 'chunk', candidates(settings, project, 'chunk'), {})
    current = client.get(f'/plans/{saved["plan_id"]}').json()['current_validation']
    assert current['valid'] and current['timeline'][0]['text'] == saved['current_validation']['timeline'][0]['text']
    assert 'historical_transcript' in {w['code'] for w in current['warnings']}
    assert client.post(f'/videos/{video}/transcriptions', json={}).json()['transcript_id'] == new['id']
    assert client.post(f'/videos/{video}/transcript/revisions', json=body).status_code == 409


def test_correction_rejects_invalid_changes_and_busy_asr(fixture):
    client, settings, project, video, old, _ = prepared(fixture)
    body = {'base_transcript_id': old['id'], 'reason': '核对原片',
            'changes': [{'segment_id': old['segments'][0]['id'], 'text': '修订文字'}]}
    for change in ({'text': '   '}, {'segment_id': 'foreign'}, {'start_ms': 100},
                   {'text': old['segments'][0]['text']}):
        bad = deepcopy(body)
        bad['changes'][0].update(change)
        assert client.post(f'/videos/{video}/transcript/revisions', json=bad).status_code == 422
    assert client.post(f'/videos/{video}/transcript/revisions', json={**body, 'changes': body['changes'] * 2}).status_code == 422
    assert client.post('/videos/missing/transcript/revisions', json=body).status_code == 404
    assert client.get(f'/videos/{video}/transcripts/9').status_code == 404
    assert client.get(f'/videos/{video}/transcript').json()['id'] == old['id']
    client.post(f'/videos/{video}/transcriptions', json={'force': True})
    assert client.post(f'/videos/{video}/transcript/revisions', json=body).status_code == 409
    with connect(settings) as db:
        assert db.execute('SELECT COUNT(*) FROM transcripts').fetchone()[0] == 1
