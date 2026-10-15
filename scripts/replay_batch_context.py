"""Replay same-round context requests without new model calls or reordered rounds."""
import json
import sqlite3
from pathlib import Path
from video_agent.context import read_context

root = Path('data/experiments/payload-pair-20261015')
run = json.loads((root/'T01-compact/result.json').read_text())
db = sqlite3.connect(f'file:{root}/snapshot.sqlite3?mode=ro',uri=True)
db.row_factory = sqlite3.Row
project = db.execute('SELECT project_id FROM edit_plans WHERE id=?',
                     ('64931878b0c44791beca591e9299ba19',)).fetchone()[0]
groups = {}
round_id = None
for e in run['events']:
    if 'round' in e:
        round_id = e['round']
    if e.get('tool') == 'get_segment_context' and isinstance(e['result'],list):
        groups.setdefault(round_id,[]).append(e)
rows=[]
for number, events in groups.items():
    batch=[]
    for offset in range(0,len(events),8):
        batch.extend(read_context(db,project,[e['arguments']['segment_id'] for e in events[offset:offset+8]],1))
    expected={r['id']:r for e in events for r in e['result']}
    assert {r['id']:r for r in batch} == expected
    rows.append({'round':number,'single_calls':len(events),'batch_calls':(len(events)+7)//8,
                 'original_rows':sum(len(e['result']) for e in events),'batch_rows':len(batch),
                 'same_unique_source_rows':True})
result={'source':str((root/'T01-compact/result.json').resolve()),'rounds':rows,
        'note':'Only merges executed context calls within each recorded model round; fixed-trace equivalence, not proof of model adoption or task success.'}
out=Path('evals/results/batch_context_replay_20261015.json')
with out.open('x') as f:json.dump(result,f,ensure_ascii=False,indent=2)
print(json.dumps(result,ensure_ascii=False))
