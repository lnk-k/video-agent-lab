from copy import deepcopy
from pathlib import Path

import pytest

from video_agent.db import connect
from test_transcription import fixture, complete


def prepared(fixture):
    client, settings, project, video = fixture
    complete(client, settings, video)
    with connect(settings) as db:
        db.execute("UPDATE videos SET metadata_json=? WHERE id=?", ('{"duration_ms":10000,"has_audio":true}', video))
    transcript = client.get(f'/videos/{video}/transcript').json()
    plan = {'title':'空间站介绍', 'target_duration_ms':7000, 'max_duration_ms':10000,
            'clips':[{'video_id':video, 'transcript_id':transcript['id'],
                      'segment_ids':[s['id'] for s in transcript['segments'][:2]],
                      'start_ms':0, 'end_ms':7000}]}
    return client, settings, project, video, transcript, plan


def test_versions_conflict_and_source_disappears(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    first = client.post(f'/projects/{project}/plans', json=plan)
    assert first.status_code == 201
    first = first.json()
    identifier = first['plan_id']
    assert first['current_validation']['valid']
    assert first['saved_validation']['timeline'][0]['text'] == '我们介绍空间站的背景。 空間站使用太陽能供電。'
    changed = deepcopy(plan)
    changed['clips'].reverse()
    changed['title'] = '第二版'
    second = client.post(f'/plans/{identifier}/versions',json={'base_version':1,'plan':changed})
    assert second.status_code == 201 and second.json()['version'] == 2
    assert client.post(f'/plans/{identifier}/versions',json={'base_version':1,'plan':changed}).status_code == 409
    assert client.get(f'/plans/{identifier}/versions/1').json()['plan'] == plan
    assert client.get(f'/plans/{identifier}').json()['plan'] == changed
    assert client.get(f'/projects/{project}/plans').json()[0]['latest_version'] == 2
    with connect(settings) as db:
        Path(db.execute('SELECT source_path FROM videos WHERE id=?',(video,)).fetchone()[0]).unlink()
    now = client.get(f'/plans/{identifier}').json()
    assert now['saved_validation']['valid'] and not now['current_validation']['valid']
    assert 'source_missing' in {x['code'] for x in now['current_validation']['errors']}


@pytest.mark.parametrize('case,code',[
    ('bounds','boundary_mismatch'), ('range','invalid_range'), ('outside','outside_video'),
    ('segment','invalid_segment_reference'), ('reversed','noncontiguous_segments'),
    ('skip','noncontiguous_segments'), ('transcript','transcript_mismatch'),
    ('duration','duration_over_limit'), ('target','target_over_limit'), ('foreign','video_not_in_project'),
])
def test_invalid_plan_not_persisted(fixture, case, code):
    client, settings, project, video, transcript, plan = prepared(fixture)
    clip = plan['clips'][0]
    if case == 'bounds': clip['start_ms'] = 1
    if case == 'range': clip['end_ms'] = clip['start_ms'] = 7000
    if case == 'outside': clip['end_ms'] = 10001
    if case == 'segment': clip['segment_ids'] = ['unknown']
    if case == 'reversed': clip['segment_ids'].reverse()
    if case == 'skip':
        clip['segment_ids'] = [transcript['segments'][i]['id'] for i in [0,2]]
        clip['end_ms'] = 9500
    if case == 'transcript': clip['transcript_id'] = 'unknown'
    if case == 'duration': plan['max_duration_ms'] = plan['target_duration_ms'] = 6000
    if case == 'target': plan['target_duration_ms'] = 10001
    if case == 'foreign': project = client.post('/projects',json={'name':'其他项目'}).json()['id']
    report = client.post(f'/projects/{project}/plans/validate', json=plan).json()
    assert not report['valid']
    assert code in {e['code'] for e in report['errors']}
    assert client.post(f'/projects/{project}/plans',json=plan).status_code == 422
    assert client.get(f'/projects/{project}/plans').json() == []


def test_pinned_transcript_overlap_and_timeline(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    plan['clips'].append(deepcopy(plan['clips'][0]))
    plan['max_duration_ms'] = 14000
    client.post(f'/videos/{video}/transcriptions',json={'force':True})
    complete(client, settings, video)
    report = client.post(f'/projects/{project}/plans/validate',json=plan).json()
    assert report['valid'] and report['total_duration_ms'] == 14000
    assert report['timeline'][1]['timeline_start_ms'] == 7000
    assert report['timeline'][1]['timeline_end_ms'] == 14000
    assert report['timeline'][0]['transcript_version'] == 1
    assert {'historical_transcript','source_overlap','target_duration_difference'} <= {w['code'] for w in report['warnings']}


@pytest.mark.parametrize('value',[0.5,'0',True])
def test_strict_milliseconds(fixture, value):
    client, settings, project, video, transcript, plan = prepared(fixture)
    plan['clips'][0]['start_ms'] = value
    assert client.post(f'/projects/{project}/plans/validate',json=plan).status_code == 422


def test_gap_warning_and_invalid_revision_rollback(fixture):
    client, settings, project, video, transcript, plan = prepared(fixture)
    with connect(settings) as db:
        db.execute('UPDATE segments SET end_ms=999 WHERE id=?', (transcript['segments'][0]['id'],))
    created = client.post(f'/projects/{project}/plans',json=plan).json()
    assert 'untranscribed_gap' in {w['code'] for w in created['saved_validation']['warnings']}
    broken = deepcopy(plan)
    broken['clips'][0]['end_ms'] = 10001
    identifier = created['plan_id']
    assert client.post(f'/plans/{identifier}/versions',json={'base_version':1,'plan':broken}).status_code == 422
    assert client.get(f'/plans/{identifier}').json()['version'] == 1
    assert client.get(f'/plans/{identifier}/versions/2').status_code == 404
    assert client.post(f'/plans/{identifier}/versions',json={'base_version':1,'plan':plan}).json()['version'] == 2
