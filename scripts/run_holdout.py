"""Run predeclared tasks once using frozen code; labels never enter model input."""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/'data/holdout_interview_v1'
FROZEN = DATA/'frozen_code'
sys.path.insert(0,str(FROZEN/'src'))
os.environ['PYTHONPATH'] = str(FROZEN/'src')
from video_agent import agent
from video_agent.config import Settings
from video_agent.db import connect


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--run',action='store_true')
    args=parser.parse_args()
    manifest=json.loads((ROOT/'evals/holdout_interview_v1/manifest.json').read_text())
    task_file=ROOT/'evals/holdout_interview_v1/tasks.json'
    assert hashlib.sha256(task_file.read_bytes()).hexdigest()==manifest['tasks_sha256']
    for name, digest in manifest['working_tree_code_sha256'].items():
        assert hashlib.sha256((FROZEN/name).read_bytes()).hexdigest()==digest,name
    assert Path(agent.__file__).resolve().is_relative_to(FROZEN)
    ingest=json.loads((DATA/'ingest_result.json').read_text())
    tasks=json.loads(task_file.read_text())['tasks']
    args.output.mkdir(parents=True,exist_ok=False)
    snapshot=args.output/'snapshot.sqlite3'
    with sqlite3.connect(f"file:{DATA/'evaluation_data/app.sqlite3'}?mode=ro",uri=True) as source:
        with sqlite3.connect(snapshot) as target:source.backup(target)
    protocol={'recorded_at':datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),
              'mode':'frozen tools-only; one attempt per task, no reruns',
              'model':agent.credentials()[2],'task_file_sha256':manifest['tasks_sha256'],
              'code_manifest':manifest,'data_sha256':hashlib.sha256(snapshot.read_bytes()).hexdigest(),
              'limits':{'rounds':agent.MAX_ROUNDS,'tools':agent.MAX_TOOLS,'seconds':agent.RUN_TIMEOUT},
              'labels_in_prompt':False,'confirm_export':False,
              'task_ids':[t['id'] for t in tasks]}
    (args.output/'protocol.json').write_text(json.dumps(protocol,ensure_ascii=False,indent=2))
    if not args.run:return
    for task in tasks:
        directory=args.output/task['id'];directory.mkdir()
        (directory/'models').symlink_to(ROOT/'data/models',target_is_directory=True)
        with sqlite3.connect(snapshot) as source,sqlite3.connect(directory/'app.sqlite3') as target:source.backup(target)
        settings=Settings(directory.resolve());identifier=uuid4().hex
        request={k:task[k] for k in ('instruction','target_duration_ms','max_duration_ms')}
        with connect(settings) as db:
            db.execute("INSERT INTO agent_runs(id,project_id,request_json,model,status) VALUES (?,?,?,?,'running')",
                       (identifier,ingest['project_id'],json.dumps(request,ensure_ascii=False),protocol['model']))
        start=time.monotonic()
        try:agent.run_agent(settings,identifier)
        except Exception as exc:
            error=str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__
            error=error.replace(agent.credentials()[0],'[REDACTED]')[:1000]
            with connect(settings) as db:db.execute("UPDATE agent_runs SET status='failed',error=? WHERE id=?",(error,identifier))
        with connect(settings) as db:
            row=dict(db.execute('SELECT * FROM agent_runs WHERE id=?',(identifier,)).fetchone())
            events=[json.loads(r[0]) for r in db.execute('SELECT event_json FROM agent_events WHERE run_id=? ORDER BY ordinal',(identifier,))]
            result=json.loads(row['result_json'] or 'null');plan=None
            if result and result.get('plan_id'):
                plan=json.loads(db.execute('SELECT content_json FROM edit_plan_versions WHERE plan_id=? AND version=?',(result['plan_id'],result['version'])).fetchone()[0])
            assert db.execute('SELECT COUNT(*) FROM plan_confirmations').fetchone()[0]==0
            assert db.execute('SELECT COUNT(*) FROM exports').fetchone()[0]==0
        record={'task_id':task['id'],'request':request,'model':protocol['model'],'status':row['status'],'error':row['error'],
                'seconds':round(time.monotonic()-start,3),'rounds':sum('round' in e for e in events),
                'tokens':sum((e.get('usage') or {}).get('total_tokens',0) or 0 for e in events),
                'tools':[e['tool'] for e in events if 'tool' in e],'result':result,'plan':plan,'events':events}
        (directory/'result.json').write_text(json.dumps(record,ensure_ascii=False,indent=2))
        print(json.dumps({k:v for k,v in record.items() if k not in ('events','plan','result')},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
