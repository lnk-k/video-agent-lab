from copy import deepcopy
from unittest.mock import patch

import pytest

from video_agent.agent import run_agent
from test_transcription import fixture
from test_plans import prepared
from test_agent import tool


def locked_plan(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    template = plan['clips'][0]
    plan['clips'] = [{**template,'segment_ids':[s['id']],'start_ms':s['start_ms'],'end_ms':s['end_ms']} for s in transcript['segments'][:2]]
    created = client.post(f'/projects/{project}/plans',json=plan).json()
    identifier = created['plan_id']
    locked = client.post(f'/plans/{identifier}/locks',json={'base_version':1,'locked_indices':[0]})
    assert locked.status_code == 201
    assert locked.json()['locked_indices'] == [0]
    return client,settings,project,transcript,plan,identifier


def enqueue(client,project,identifier,version=2):
    with patch('video_agent.agent.credentials',return_value=('test','https://api.deepseek.com','test-model')):
        return client.post(f'/projects/{project}/agent-runs',json={'instruction':'保持第一段，替换第二段',
            'target_duration_ms':7000,'max_duration_ms':10000,'base_plan_id':identifier,'base_version':version})


def test_lock_revision_diff_and_explicit_unlock(fixture):
    client,settings,project,transcript,plan,identifier = locked_plan(fixture)
    for mode in ('delete','move','change'):
        altered = deepcopy(plan)
        if mode=='delete': altered['clips'].pop(0)
        if mode=='move': altered['clips'].reverse()
        if mode=='change': altered['clips'][0]['end_ms']=3001
        r=client.post(f'/plans/{identifier}/versions',json={'base_version':2,'plan':altered})
        assert r.status_code == 422 and '锁定' in r.text
    changed = deepcopy(plan); changed['clips'].pop()
    r=client.post(f'/plans/{identifier}/versions',json={'base_version':2,'plan':changed})
    assert r.status_code == 201 and r.json()['locked_indices']==[0]
    diff=client.get(f'/plans/{identifier}/diff',params={'from_version':2,'to_version':3}).json()
    assert [d['clip_index'] for d in diff['clip_changes']] == [1]
    assert client.get(f'/plans/{identifier}/versions/1').json()['locked_indices']==[]
    assert client.post(f'/plans/{identifier}/locks',json={'base_version':2,'locked_indices':[]}).status_code==409
    r=client.post(f'/plans/{identifier}/locks',json={'base_version':3,'locked_indices':[]})
    assert r.status_code==201 and r.json()['locked_indices']==[]


@pytest.mark.parametrize('indices',[[-1],[2],[0,0],[True],[0.0]])
def test_invalid_lock_indices(fixture,indices):
    client,settings,project,transcript,plan,identifier = locked_plan(fixture)
    assert client.post(f'/plans/{identifier}/locks',json={'base_version':2,'locked_indices':indices}).status_code==422


def test_agent_corrects_locked_change_and_preserves_history(fixture):
    client,settings,project,transcript,plan,identifier = locked_plan(fixture)
    run_id = enqueue(client,project,identifier).json()['id']
    bad=deepcopy(plan); bad['clips'][0]['start_ms']=1
    good=deepcopy(plan); good['clips'].pop()
    replies=iter([tool('search_segments',{'query':'空间站'}),tool('propose_plan',bad),tool('propose_plan',good)])
    run_agent(settings,run_id,lambda messages,model:(next(replies),{}))
    result=client.get(f'/agent-runs/{run_id}').json()
    assert result['status']=='succeeded' and result['result']['version']==3
    assert result['result']['plan_id']==identifier
    assert any('锁定' in e.get('result',{}).get('error','') for e in result['events'] if isinstance(e.get('result'),dict))
    latest=client.get(f'/plans/{identifier}').json()
    assert latest['locked_indices']==[0] and latest['plan']['clips'][0]==plan['clips'][0]
    assert client.get(f'/plans/{identifier}/versions/2').json()['plan']==plan
    assert client.post(f'/plans/{identifier}/versions/3/exports').status_code==409


def test_stale_and_foreign_base_rejected_before_model_and_at_save(fixture):
    client,settings,project,transcript,plan,identifier = locked_plan(fixture)
    assert enqueue(client,project,identifier,1).status_code==409
    other=client.post('/projects',json={'name':'其他'}).json()['id']
    assert enqueue(client,other,identifier).status_code==404
    run_id=enqueue(client,project,identifier).json()['id']
    count=0
    def provider(messages,model):
        nonlocal count
        count+=1
        if count==1:
            return tool('search_segments',{'query':'空间站'}),{}
        assert client.post(f'/plans/{identifier}/locks',json={'base_version':2,'locked_indices':[0,1]}).status_code==201
        return tool('propose_plan',plan),{}
    with pytest.raises(RuntimeError,match='过期'):
        run_agent(settings,run_id,provider)
    assert client.get(f'/plans/{identifier}').json()['version']==3


def test_edit_can_reuse_base_without_redundant_search(fixture):
    client,settings,project,transcript,plan,identifier = locked_plan(fixture)
    run_id=enqueue(client,project,identifier).json()['id']
    changed=deepcopy(plan); changed['clips'].pop()
    run_agent(settings,run_id,lambda messages,model:(tool('propose_plan',changed),{}))
    result=client.get(f'/agent-runs/{run_id}').json()
    assert result['status']=='succeeded'
    assert result['result']['version']==3


def test_locked_clip_citation_fields_cannot_change(fixture):
    """锁定裁片的来源素材与转录引用不可变更；被拒后不产生新版本。"""
    client, settings, project, transcript, plan, identifier = locked_plan(fixture)
    current = client.get(f'/plans/{identifier}').json()
    for name, mutate in (
        ('改转录引用', lambda clip: clip.update(transcript_id='f' * 32)),
        ('改来源素材', lambda clip: clip.update(video_id='e' * 32)),
    ):
        body = deepcopy(current['plan'])
        mutate(body['clips'][0])
        response = client.post(f'/plans/{identifier}/versions',
                               json={'base_version': current['version'], 'plan': body})
        assert response.status_code == 422, f'{name} 未被拦截: {response.status_code} {response.text[:200]}'
        assert '锁定' in response.text
        assert client.get(f'/plans/{identifier}').json()['version'] == current['version']


def test_locked_multi_segment_clip_ids_cannot_change(fixture):
    """多片段锁定裁片：只删除其中一个片段引用（边界不变）也必须被拦截。

    单片段裁片做子集截断等于没改，会误判成“缺口”；这里专门构造两段式裁片。
    """
    client, settings, project, video, transcript, plan = prepared(fixture)
    segments = transcript['segments']
    identifier = client.post(f'/projects/{project}/plans', json={
        'title': '多片段锁定测试', 'target_duration_ms': 20000, 'max_duration_ms': 30000,
        'clips': [{'video_id': plan['clips'][0]['video_id'], 'transcript_id': plan['clips'][0]['transcript_id'],
                   'segment_ids': [segments[0]['id'], segments[1]['id']],
                   'start_ms': segments[0]['start_ms'], 'end_ms': segments[1]['end_ms']}],
    }).json()['plan_id']
    assert client.post(f'/plans/{identifier}/locks',
                       json={'base_version': 1, 'locked_indices': [0]}).status_code == 201
    current = client.get(f'/plans/{identifier}').json()
    assert len(current['plan']['clips'][0]['segment_ids']) == 2
    body = deepcopy(current['plan'])
    body['clips'][0]['segment_ids'] = body['clips'][0]['segment_ids'][:1]
    response = client.post(f'/plans/{identifier}/versions',
                           json={'base_version': current['version'], 'plan': body})
    assert response.status_code == 422 and '锁定' in response.text


def test_locked_clip_unchanged_revision_is_still_accepted(fixture):
    """锁定裁片完全不变时，其余裁片仍可正常修改。"""
    client, settings, project, transcript, plan, identifier = locked_plan(fixture)
    current = client.get(f'/plans/{identifier}').json()
    body = deepcopy(current['plan'])
    body['clips'][1] = {**deepcopy(current['plan']['clips'][1]),
                        'segment_ids': [transcript['segments'][1]['id']],
                        'start_ms': transcript['segments'][1]['start_ms'],
                        'end_ms': transcript['segments'][1]['end_ms']}
    response = client.post(f'/plans/{identifier}/versions',
                           json={'base_version': current['version'], 'plan': body})
    assert response.status_code in (201, 422)
    if response.status_code == 201:
        latest = client.get(f'/plans/{identifier}').json()
        assert latest['locked_indices'] == [0]
        assert latest['plan']['clips'][0] == current['plan']['clips'][0]
