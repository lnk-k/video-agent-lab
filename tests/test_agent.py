import json
import subprocess
import threading
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from video_agent.agent import run_agent, tick_agent, MAX_ROUNDS
from video_agent.db import connect
from test_transcription import fixture
from test_plans import prepared


def tool(name,args):
    return {'role':'assistant','content':None,'tool_calls':[{
        'id':'call_'+name,'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}


def start(client,project):
    with patch('video_agent.agent.credentials',return_value=('test-secret','https://api.deepseek.com','test-model')):
        response = client.post(f'/projects/{project}/agent-runs',json={
            'instruction':'介绍空间站背景与能源','target_duration_ms':7000,'max_duration_ms':10000})
    assert response.status_code == 202, response.text
    return response.json()['id']


def test_search_repair_save_unconfirmed(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    broken = deepcopy(plan)
    broken['clips'][0]['start_ms'] = 1
    replies = iter([tool('search_segments',{'query':'空间站'}), tool('propose_plan',broken),tool('propose_plan',plan)])
    run_agent(settings,identifier,lambda messages,model:(next(replies),{'total_tokens':10}))
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] == 'succeeded'
    assert len(result['events']) == 6
    assert not result['events'][3]['result']['valid']
    with connect(settings) as db:
        assert db.execute('SELECT COUNT(*) FROM plan_confirmations').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM exports').fetchone()[0] == 0


def test_unseen_references_and_duration_cannot_be_changed(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    changed = deepcopy(plan)
    changed['max_duration_ms'] = 20000
    replies = iter([tool('propose_plan',plan),tool('search_segments',{'query':'空间站'}),
                    tool('propose_plan',changed),tool('report_missing',{'reason':'无法满足要求'})])
    run_agent(settings,identifier,lambda messages,model:(next(replies),{}))
    result = client.get(f'/agent-runs/{identifier}').json()
    assert '必须先调用 search_segments' in result['events'][1]['result']['error']
    assert '不得修改' in result['events'][5]['result']['error']
    assert result['status'] == 'needs_material'
    assert client.get(f'/projects/{project}/plans').json() == []


def test_unknown_tool_is_not_executed_and_loop_bounded(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    with pytest.raises(RuntimeError,match='轮次上限'):
        run_agent(settings,identifier,lambda messages,model:(tool('shell',{'cmd':'do not execute'}),{}))
    result = client.get(f'/agent-runs/{identifier}').json()
    assert len(result['events']) == MAX_ROUNDS*2
    assert all('不允许' in e['result']['error'] for e in result['events'][1::2])


def test_context_isolation(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    other = client.post('/projects',json={'name':'其他'}).json()['id']
    identifier = start(client,other)
    replies = iter([tool('get_segment_context',{'segment_id':transcript['segments'][0]['id']}),
                    tool('search_segments',{'query':'空间站'}),tool('report_missing',{'reason':'没有素材'})])
    run_agent(settings,identifier,lambda messages,model:(next(replies),{}))
    result = client.get(f'/agent-runs/{identifier}').json()
    assert '不属于' in result['events'][1]['result']['error']
    assert result['events'][3]['result'] == []


def test_multiple_reads_and_mixed_write_rejected(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    reads = tool('search_segments',{'query':'空间站'})
    reads['tool_calls'] += tool('get_video_metadata',{'video_id':video})['tool_calls']
    mixed = tool('propose_plan',plan)
    mixed['tool_calls'] += tool('report_missing',{'reason':'不应执行'})['tool_calls']
    replies = iter([reads,mixed,tool('propose_plan',plan)])
    seen_messages = []
    def provider(messages,model):
        seen_messages.append(deepcopy(messages))
        return next(replies),{}
    run_agent(settings,identifier,provider)
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] == 'succeeded'
    assert [m['role'] for m in seen_messages[1][-3:]] == ['assistant','tool','tool']
    assert any('protocol_error' in e for e in result['events'])
    assert len(client.get(f'/projects/{project}/plans').json()) == 1


def test_missing_key_and_worker_timeout(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    with patch('video_agent.agent.credentials',side_effect=ValueError('缺少 API Key')):
        assert client.post(f'/projects/{project}/agent-runs',json={
            'instruction':'x','target_duration_ms':1000,'max_duration_ms':2000}).status_code == 503
    identifier = start(client,project)
    with patch('video_agent.agent.subprocess.run',side_effect=subprocess.TimeoutExpired('agent',180)):
        assert tick_agent(settings)
    assert client.get(f'/agent-runs/{identifier}').json()['status'] == 'failed'


def test_real_child_process_and_http_protocol(fixture,monkeypatch):
    """Real HTTP + worker subprocess against a local scripted provider, not DeepSeek."""
    client,settings,project,video,transcript,plan = prepared(fixture)
    requests = []
    replies = iter([tool('search_segments',{'query':'空间站'}),tool('propose_plan',plan)])
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(payload)
            data = json.dumps({'choices':[{'finish_reason':'tool_calls','message':next(replies)}],
                               'usage':{'total_tokens':20}}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
            self.wfile.write(data)
        def log_message(self,*args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    monkeypatch.setenv('DEEPSEEK_API_KEY','test-key-not-real')
    monkeypatch.setenv('DEEPSEEK_BASE_URL',f'http://127.0.0.1:{server.server_port}')
    try:
        identifier = start(client,project)
        assert tick_agent(settings)
        result = client.get(f'/agent-runs/{identifier}').json()
        assert result['status'] == 'succeeded', result
        assert len(requests) == 2
        assert requests[0]['thinking'] == {'type':'disabled'}
        assert requests[1]['messages'][-1]['role'] == 'tool'
        assert 'test-key-not-real' not in json.dumps(result)
        (settings.data_dir.parent/'agent_http_protocol_result.json').write_text(json.dumps({
            'provider':'本地脚本化测试服务；不是 DeepSeek', 'http_requests':len(requests),
            'run':result},ensure_ascii=False,indent=2))
    finally:
        server.shutdown(); server.server_close(); thread.join()


def test_boundary_inspection_can_supply_next_segment_without_saving(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    extended = deepcopy(plan)
    extended['clips'][0]['segment_ids'].append(transcript['segments'][2]['id'])
    extended['clips'][0]['end_ms'] = 9500
    replies = iter([tool('search_segments',{'query':'空间站'}),
                    tool('inspect_plan_boundaries',plan),tool('propose_plan',extended)])
    calls = 0
    def provider(messages, model):
        nonlocal calls
        calls += 1
        if calls == 3:
            result = json.loads(messages[-1]['content'])
            assert result['boundaries'][0]['after']['id'] == transcript['segments'][2]['id']
            assert 'timeline' not in result['validation']
            assert client.get(f'/projects/{project}/plans').json() == []
        return next(replies), {}
    run_agent(settings,identifier,provider)
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] == 'succeeded'
    assert result['result']['validation']['total_duration_ms'] == 9500
    inspection = next(e for e in result['events'] if e.get('tool') == 'inspect_plan_boundaries')
    assert inspection['result']['validation']['timeline']
    with connect(settings) as db:
        assert db.execute('SELECT COUNT(*) FROM plan_confirmations').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM exports').fetchone()[0] == 0


def test_batch_context_can_supply_new_citation(fixture):
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    extended = deepcopy(plan)
    extended['clips'][0]['segment_ids'].append(transcript['segments'][2]['id'])
    extended['clips'][0]['end_ms'] = 9500
    replies = iter([tool('search_segments',{'query':'空间站'}),
                    tool('get_segments_context',{'segment_ids':plan['clips'][0]['segment_ids'],'radius':2}),
                    tool('propose_plan',extended)])
    run_agent(settings,identifier,lambda messages,model:(next(replies),{}))
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] == 'succeeded'
    context = next(e['result'] for e in result['events'] if e.get('tool') == 'get_segments_context')
    assert len({r['id'] for r in context}) == len(context)
    assert transcript['segments'][2]['id'] in {r['id'] for r in context}
    assert result['result']['requires_confirmation'] is True


def reply_json(payload):
    return {'role':'assistant','content':json.dumps(payload,ensure_ascii=False),'tool_calls':None}


def test_direct_mode_saves_plan_without_tools(fixture):
    """无工具基线：模型单次返回 JSON 方案，走同一套校验与留痕，且不产生工具事件。"""
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    segments = transcript['segments'][:2]
    payload = {'title':'空间站介绍','target_duration_ms':7000,'max_duration_ms':10000,
               'clips':[{'video_id':video,'transcript_id':transcript['id'],
                         'segment_ids':[s['id'] for s in segments],
                         'start_ms':segments[0]['start_ms'],'end_ms':segments[1]['end_ms']}]}
    calls = []
    def fake(messages,model):
        calls.append(messages)
        return reply_json(payload), {'total_tokens':11}
    run_agent(settings,identifier,fake,direct=True)
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] == 'succeeded'
    assert result['result']['requires_confirmation'] is True
    assert result['result']['validation']['valid'] is True
    assert not [e for e in result['events'] if 'tool' in e], '直接模式不应产生工具事件'
    injected = [m['content'] for m in calls[0] if m['role'] == 'user']
    assert any('素材（video_id' in c for c in injected), '应注入素材目录'
    assert any(transcript['id'] in c for c in injected), '目录必须包含 transcript_id'


def test_direct_mode_rejects_plan_beyond_hard_limit(fixture):
    """直接模式也必须遵守硬上限：裁片跨到素材末尾导致总时长超限时必须报错，不保存方案。"""
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    segments = transcript['segments']
    clip_a = {'video_id':video,'transcript_id':transcript['id'],'segment_ids':[s['id'] for s in segments[:2]],
              'start_ms':segments[0]['start_ms'],'end_ms':segments[1]['end_ms']}
    clip_b = {'video_id':video,'transcript_id':transcript['id'],'segment_ids':[segments[2]['id']],
              'start_ms':segments[2]['start_ms'],'end_ms':segments[2]['end_ms']}
    # 同一裁片重复一次，使名义总时长 14000 毫秒超过 10000 毫秒硬上限
    payload = {'title':'超限','target_duration_ms':7000,'max_duration_ms':10000,
               'clips':[clip_a, clip_b, deepcopy(clip_a)]}
    def fake(messages,model):
        return reply_json(payload), {'total_tokens':9}
    with pytest.raises(RuntimeError):
        run_agent(settings,identifier,fake,direct=True)
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] != 'succeeded'
    attempts = [e for e in result['events'] if 'direct_attempt' in e]
    assert attempts and 'error' in attempts[-1]['result']
    errors = json.dumps(attempts[-1]['result'], ensure_ascii=False)
    assert 'duration' in errors or '超过' in errors


def test_direct_mode_reports_missing(fixture):
    """直接模式允许报告缺项，但记录为未经人工核验。"""
    client,settings,project,video,transcript,plan = prepared(fixture)
    identifier = start(client,project)
    def fake(messages,model):
        return reply_json({'missing':'素材中没有该内容'}), {'total_tokens':7}
    run_agent(settings,identifier,fake,direct=True)
    result = client.get(f'/agent-runs/{identifier}').json()
    assert result['status'] == 'needs_material'
    assert '尚未经人工核验' in result['result']['note']
