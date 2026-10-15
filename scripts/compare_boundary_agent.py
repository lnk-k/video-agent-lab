"""Paired exploratory experiment; isolated SQLite copies, never confirms/exports."""
import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from video_agent import agent
from video_agent.config import Settings
from video_agent.db import connect
from video_agent.boundaries import inspect_boundaries
from video_agent.plans import EditPlan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--comparison', choices=['boundary','payload','current','direct'], default='boundary')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--tasks', nargs='+', choices=['T01','T09'], default=['T01','T09'])
    parser.add_argument('--run', action='store_true', help='Make paid model calls; otherwise only prepare inputs')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    tasks = json.loads(Path('evals/edit_tasks_v1/tasks.json').read_text())['tasks']
    selected = [t for t in tasks if t['id'] in args.tasks]
    snapshot = args.output/'snapshot.sqlite3'
    with sqlite3.connect('file:data/app.sqlite3?mode=ro', uri=True) as source:
        with sqlite3.connect(snapshot) as dest:
            source.backup(dest)
    full_system, full_tools, full_models = agent.SYSTEM, agent.TOOLS, agent.TOOL_MODELS.copy()
    baseline_system = '\n'.join(line for line in full_system.splitlines()
        if not line.startswith(('提交前使用 inspect_plan_boundaries', '如果补长能使原意完整')))
    manifest = {'comparison': args.comparison, 'tasks': selected, 'model': agent.credentials()[2],
                'direct_system': agent.DIRECT_SYSTEM if args.comparison == 'direct' else None,
                'snapshot_sha256': hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                'systems': {'baseline': baseline_system, 'boundary': full_system},
                'limits': {'rounds': agent.MAX_ROUNDS, 'tools': agent.MAX_TOOLS,
                           'proposals': agent.MAX_PROPOSALS, 'seconds': agent.RUN_TIMEOUT},
                'scope': ('Exploratory paired comparison on already-seen tasks; not an independent test set. '
                          'Direct arm has no tools and must emit one JSON plan from the injected catalog.')}
    (args.output/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    archive = args.output/'code'
    archive.mkdir()
    for source in Path('src/video_agent').glob('*.py'):
        (archive/source.name).write_bytes(source.read_bytes())
    (archive/Path(__file__).name).write_bytes(Path(__file__).read_bytes())
    original_serializer = agent.serialize_tool_result
    if not args.run:
        return
    for i, task in enumerate(selected):
        # Reverse order for the second task; still not a randomized repeated trial.
        if args.comparison == 'current':
            variants = ('current',)
        elif args.comparison == 'payload':
            variants = ('full', 'compact')
        elif args.comparison == 'direct':
            variants = ('tools', 'direct')
        else:
            variants = ('baseline', 'boundary')
        for variant in (variants if i == 0 else variants[::-1]):
            directory = args.output/f"{task['id']}-{variant}"
            directory.mkdir()
            (directory/'models').symlink_to(Path('data/models').resolve(), target_is_directory=True)
            with sqlite3.connect(snapshot) as src, sqlite3.connect(directory/'app.sqlite3') as dst:
                src.backup(dst)
            settings = Settings(directory.resolve())
            agent.SYSTEM = (full_system if args.comparison in ('payload','current','direct')
                            else manifest['systems'][variant])
            use_direct = args.comparison == 'direct' and variant == 'direct'
            agent.serialize_tool_result = (lambda name, result: json.dumps(result, ensure_ascii=False)) if variant == 'full' else original_serializer
            agent.TOOL_MODELS = {k:v for k,v in full_models.items()
                if args.comparison in ('payload','current') or variant == 'boundary' or k != 'inspect_plan_boundaries'}
            agent.TOOLS = [t for t in full_tools if t['function']['name'] in agent.TOOL_MODELS]
            identifier = uuid4().hex
            request = {k:task[k] for k in ('instruction','target_duration_ms','max_duration_ms')}
            with connect(settings) as db:
                project = db.execute('SELECT project_id FROM edit_plans WHERE id=?',
                    ('64931878b0c44791beca591e9299ba19',)).fetchone()[0]
                db.execute("INSERT INTO agent_runs(id,project_id,request_json,model,status) VALUES (?,?,?,?, 'running')",
                    (identifier,project,json.dumps(request,ensure_ascii=False),manifest['model']))
            started = time.monotonic()
            try:
                agent.run_agent(settings,identifier,
                                tools=() if use_direct else None, direct=use_direct)
            except Exception as exc:
                # Completion sanitizes network errors; never dump arbitrary provider text.
                error = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                key = agent.credentials()[0]
                with connect(settings) as db:
                    db.execute("UPDATE agent_runs SET status='failed',error=? WHERE id=?",
                        (error.replace(key,'[REDACTED]')[:1000],identifier))
            with connect(settings) as db:
                row = dict(db.execute('SELECT * FROM agent_runs WHERE id=?',(identifier,)).fetchone())
                events = [json.loads(r[0]) for r in db.execute(
                    'SELECT event_json FROM agent_events WHERE run_id=? ORDER BY ordinal',(identifier,))]
                result = json.loads(row['result_json'] or 'null')
                plan = None
                boundaries = None
                if result and result.get('plan_id'):
                    raw = db.execute('SELECT content_json FROM edit_plan_versions WHERE plan_id=? AND version=?',
                        (result['plan_id'],result['version'])).fetchone()[0]
                    plan = json.loads(raw)
                    boundaries = inspect_boundaries(db,project,EditPlan(**plan))
            record = {'task':task['id'],'variant':variant,'model':manifest['model'],
                'status':row['status'],'error':row['error'],'seconds':round(time.monotonic()-started,3),
                'rounds':sum('round' in e for e in events),
                'tokens':sum((e.get('usage') or {}).get('total_tokens',0) or 0 for e in events),
                'tools':[e['tool'] for e in events if 'tool' in e],
                'plan':plan,'boundary_review':boundaries,'events':events}
            (directory/'result.json').write_text(json.dumps(record,ensure_ascii=False,indent=2))
            print(json.dumps({k:v for k,v in record.items() if k not in ('events','plan','boundary_review')},ensure_ascii=False),flush=True)
    agent.serialize_tool_result = original_serializer
    agent.SYSTEM, agent.TOOLS, agent.TOOL_MODELS = full_system, full_tools, full_models


if __name__ == '__main__':
    main()
