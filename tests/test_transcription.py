import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from video_agent.api import create_app
from video_agent.config import Settings
from video_agent.db import connect
from video_agent.transcription import validate_segments
from video_agent.worker import tick


@pytest.fixture
def fixture(tmp_path):
    settings = Settings(tmp_path / 'store')
    with TestClient(create_app(settings)) as client:
        project = client.post('/projects', json={'name': '科研'}).json()['id']
        ids = client.post(f'/projects/{project}/videos', files={'file': ('test.mp4', b'fixture')}).json()
        audio = tmp_path / 'audio.wav'
        audio.write_bytes(b'fixture')
        with connect(settings) as db:
            db.execute("UPDATE tasks SET status='succeeded'")
            db.execute("UPDATE videos SET audio_path=?,metadata_json=?,status='awaiting_transcription'", (str(audio),json.dumps({'duration_ms': 10000})))
        yield client, settings, project, ids['video_id']


def fake_asr(command, **kwargs):
    Path(command[4]).write_text(json.dumps([
        {'start_ms': 0, 'end_ms': 3000, 'text': '我们介绍空间站的背景。'},
        {'start_ms': 3000, 'end_ms': 7000, 'text': '空間站使用太陽能供電。'},
        {'start_ms': 7000, 'end_ms': 9500, 'text': '最后说明实验结果。'}]))


def complete(client, settings, video):
    response = client.post(f'/videos/{video}/transcriptions',json={})
    assert response.status_code == 202
    with patch('video_agent.transcription.subprocess.run', side_effect=fake_asr):
        tick(settings)
    return response.json()['task_id']


def test_transcribe_cache_search_context_isolation(fixture):
    client, settings, project, video = fixture
    queued = client.post(f'/videos/{video}/transcriptions',json={}).json()
    duplicate = client.post(f'/videos/{video}/transcriptions',json={}).json()
    assert queued['task_id'] == duplicate['task_id']
    complete(client,settings,video)
    transcript = client.get(f'/videos/{video}/transcript').json()
    assert transcript['version'] == 1
    assert len(transcript['segments']) == 3
    assert client.post(f'/videos/{video}/transcriptions',json={}).json()['cached']
    results = client.post(f'/projects/{project}/search',json={'query':'太阳能'}).json()['results']
    assert len(results) == 1
    assert results[0]['start_ms'] == 3000
    context = client.get(f'/segments/{results[0]["id"]}/context').json()
    assert len(context['segments']) == 3
    chunks = client.get(f'/videos/{video}/chunks').json()
    assert len(chunks['chunks']) == 1
    assert chunks['chunks'][0]['segment_ids'] == [s['id'] for s in transcript['segments']]
    grouped = client.post(f'/projects/{project}/search',json={'query':'太阳能','unit':'chunk'}).json()
    assert grouped['results'][0]['id'] == chunks['chunks'][0]['id']
    assert grouped['results'][0]['end_ms'] == 9500
    other = client.post('/projects',json={'name':'隔离项目'}).json()['id']
    assert not client.post(f'/projects/{other}/search',json={'query':'太阳能'}).json()['results']
    assert not client.post(f'/projects/{project}/search',json={'query':'恐龙'}).json()['results']
    assert not client.post(f'/projects/{project}/search',json={'query':'！！！'}).json()['results']


def test_failed_revision_preserves_old_transcript(fixture):
    client, settings, project, video = fixture
    complete(client,settings,video)
    first = client.get(f'/videos/{video}/transcript').json()
    task = client.post(f'/videos/{video}/transcriptions',json={'force':True}).json()['task_id']
    with patch('video_agent.transcription.subprocess.run', side_effect=subprocess.TimeoutExpired('asr', 1)):
        tick(settings)
    assert client.get(f'/tasks/{task}').json()['status'] == 'failed'
    assert client.get(f'/videos/{video}/transcript').json()['id'] == first['id']
    assert client.post(f'/projects/{project}/search',json={'query':'太阳能'}).json()['results']
    assert client.post(f'/tasks/{task}/retry').status_code == 202
    with patch('video_agent.transcription.subprocess.run', side_effect=fake_asr):
        tick(settings)
    second = client.get(f'/videos/{video}/transcript').json()
    assert second['version'] == 2 and second['id'] != first['id']
    assert len(client.post(f'/projects/{project}/search',json={'query':'太阳能'}).json()['results']) == 1


@pytest.mark.parametrize('segments',[
    [], [{'start_ms':-1,'end_ms':20,'text':'x'}],
    [{'start_ms':0,'end_ms':10001,'text':'x'}],
    [{'start_ms':0,'end_ms':100,'text':'x'}, {'start_ms':50,'end_ms':150,'text':'y'}],
    [{'start_ms':0.0,'end_ms':20,'text':'x'}],
    [{'start_ms':0,'end_ms':20,'text':'   '}],
])
def test_reject_invalid_segments(segments):
    with pytest.raises(ValueError):
        validate_segments(segments,10000)


def test_asr_audio_decoder_compatibility(tmp_path):
    """Exercise actual faster-whisper/PyAV boundary without downloading a model."""
    import wave
    from faster_whisper.audio import decode_audio
    audio = tmp_path / 'silence.wav'
    with wave.open(str(audio), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b'\x00\x00' * 1600)
    waveform = decode_audio(str(audio), sampling_rate=16000)
    assert waveform.shape == (1600,)
    assert not waveform.any()
