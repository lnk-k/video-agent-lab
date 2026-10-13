from unittest.mock import patch

from video_agent.db import connect
from video_agent.exports import tick_export
from video_agent.worker import tick, recover
from test_ingest import setup, sample, upload


def ready(setup, sample):
    client, settings, project = setup
    video = upload(client,project,sample.read_bytes())['video_id']
    tick(settings)
    with connect(settings) as db:
        db.execute("INSERT INTO transcripts(id,video_id,version,config_key,config_json) VALUES ('t',?,1,'test','{}')",(video,))
        db.execute("INSERT INTO segments VALUES ('s','t',0,0,1000,'真实生成的视频测试字幕')")
        db.execute("UPDATE videos SET active_transcript_id='t',status='ready' WHERE id=?",(video,))
    clip = {'video_id':video,'transcript_id':'t','segment_ids':['s'],'start_ms':0,'end_ms':1000}
    plan = {'title':'测试确认导出','target_duration_ms':2000,'max_duration_ms':2500,'clips':[clip,clip]}
    created = client.post(f'/projects/{project}/plans',json=plan)
    assert created.status_code == 201, created.text
    return client,settings,created.json()['plan_id'],plan,video


def test_real_render_confirmation_idempotence_and_subtitles(setup,sample):
    client,settings,plan_id,plan,video = ready(setup,sample)
    base = f'/plans/{plan_id}/versions/1'
    assert client.post(base+'/exports').status_code == 409
    assert client.post(base+'/confirm').status_code == 200
    first = client.post(base+'/exports').json()
    assert client.post(base+'/exports').json()['id'] == first['id']
    assert client.get(f"/exports/{first['id']}/video").status_code == 409
    assert tick_export(settings)
    result = client.get(f"/exports/{first['id']}").json()
    assert result['status'] == 'succeeded', result
    assert result['result']['metadata']['has_audio']
    assert result['result']['metadata']['duration_ms'] <= 2500
    assert result['result']['subtitle_count'] == 2
    assert client.get(result['video_url']).content[4:8] == b'ftyp'
    srt = client.get(result['subtitle_url']).text
    assert '00:00:00,000 --> 00:00:01,000' in srt
    assert '00:00:01,000 --> 00:00:02,000' in srt
    assert client.post(f"/exports/{first['id']}/retry").status_code == 409
    assert client.post(f'/plans/{plan_id}/versions',json={'base_version':1,'plan':plan}).status_code == 201
    assert client.post(f'/plans/{plan_id}/versions/2/exports').status_code == 409
    assert client.post(base+'/exports').json()['id'] == first['id']


def test_changed_source_and_recovery(setup,sample):
    client,settings,plan_id,plan,video = ready(setup,sample)
    base = f'/plans/{plan_id}/versions/1'
    client.post(base+'/confirm')
    export = client.post(base+'/exports').json()['id']
    with connect(settings) as db:
        db.execute("UPDATE exports SET status='running' WHERE id=?",(export,))
    recover(settings)
    assert client.get(f'/exports/{export}').json()['status'] == 'failed'
    assert client.post(f'/exports/{export}/retry').status_code == 202
    path = settings.data_dir/'media'/video/'source.media'
    path.write_bytes(path.read_bytes()+b'changed')
    tick_export(settings)
    result = client.get(f'/exports/{export}').json()
    assert result['status'] == 'failed' and '内容已变更' in result['error']
    assert client.get(f'/exports/{export}/video').status_code == 409


def test_rendered_hard_limit_is_enforced(setup,sample):
    from video_agent.media import probe
    client,settings,plan_id,plan,video = ready(setup,sample)
    base = f'/plans/{plan_id}/versions/1'
    client.post(base+'/confirm')
    export = client.post(base+'/exports').json()['id']
    def inflated(path, timeout):
        result = probe(path,timeout)
        if path.name == 'video.mp4':
            result['duration_ms'] = 2501
        return result
    with patch('video_agent.exports.probe',side_effect=inflated):
        tick_export(settings)
    result = client.get(f'/exports/{export}').json()
    assert result['status'] == 'failed' and '硬时长上限' in result['error']
    assert not (settings.data_dir/'exports'/export).exists()
