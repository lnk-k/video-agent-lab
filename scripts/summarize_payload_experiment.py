"""Aggregate existing provider usage; never invokes models or infers human scores."""
import argparse
import json
from pathlib import Path


def summarize(root):
    records = []
    for path in sorted(root.glob('*/result.json')):
        run = json.loads(path.read_text())
        uses = [e['usage'] for e in run['events'] if e.get('usage')]
        usage = {}
        for field in ('prompt_tokens','completion_tokens','total_tokens',
                      'prompt_cache_hit_tokens','prompt_cache_miss_tokens'):
            usage[field] = sum(u[field] for u in uses) if uses and all(isinstance(u.get(field),int) for u in uses) else None
        records.append({k:run[k] for k in ('task','variant','status','error','seconds','rounds','tools','plan')}
                       | {'usage':usage,'source':str(path.resolve()),'human_quality':None})
    return {'scope':'One paired run per development task; not independent or human-rated', 'runs': records}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('x') as f:
        json.dump(summarize(args.directory),f,ensure_ascii=False,indent=2)
