"""Ingest only with frozen code into isolated data; no model generation or exports."""
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT/'data/holdout_interview_v1'
FROZEN = BASE/'frozen_code/src'
sys.path.insert(0,str(FROZEN))
os.environ['PYTHONPATH'] = str(FROZEN)

from fastapi.testclient import TestClient
from video_agent.api import create_app
from video_agent.config import Settings
from video_agent.db import connect
from video_agent.worker import tick, worker_lock


def main():
    acquisition = json.loads((BASE/'acquisition.json').read_text())
    source = ROOT/acquisition['local_path']
    assert hashlib.sha256(source.read_bytes()).hexdigest() == acquisition['sha256']
    isolated = BASE/'evaluation_data'
    isolated.mkdir(exist_ok=False)
    (isolated/'models').symlink_to(ROOT/'data/models',target_is_directory=True)
    settings = Settings(isolated)
    with TestClient(create_app(settings)) as client, worker_lock(settings):
        r=client.post('/projects',json={'name':'保留素材评测 v1：冯小刚'});r.raise_for_status();project=r.json()['id']
        with source.open('rb') as f:
            r=client.post(f'/projects/{project}/videos',files={'file':(source.name,f,'video/mp4')})
        r.raise_for_status();video=r.json()['video_id']
        print('isolated video',video,flush=True)
        assert tick(settings)
        r=client.post(f'/videos/{video}/transcriptions',json={});r.raise_for_status()
        assert tick(settings)
        r=client.get(f'/videos/{video}/transcript');r.raise_for_status();transcript=r.json()
        # Save raw ASR for later human labelling; do not emit text into the tuning chat.
        (BASE/'raw_transcript.json').write_text(json.dumps(transcript,ensure_ascii=False,indent=2))
        with connect(settings) as db:
            tasks=[dict(row) for row in db.execute('select id,kind,status,error from tasks')]
            assert all(t['status']=='succeeded' for t in tasks),tasks
        record={'project_id':project,'video_id':video,'transcript_id':transcript['id'],
                'transcript_version':transcript['version'],'segment_count':len(transcript['segments']),
                'source_sha256':acquisition['sha256'],'tasks':tasks,
                'text_reviewed':False,'human_labels_complete':False,'generator_runs':0,
                'frozen_src':str(FROZEN),'data_dir':str(isolated)}
        (BASE/'ingest_result.json').write_text(json.dumps(record,ensure_ascii=False,indent=2))
        print(json.dumps(record,ensure_ascii=False),flush=True)


if __name__ == '__main__':
    main()
