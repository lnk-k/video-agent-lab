"""Join predictions to frozen human references after generation, without model calls."""
import argparse
import hashlib
import json
from pathlib import Path


def merged(intervals):
    out=[]
    for start,end in sorted(intervals):
        if out and start<=out[-1][1]:out[-1]=(out[-1][0],max(end,out[-1][1]))
        else:out.append((start,end))
    return out


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('runs',type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    labels_file=Path('evals/holdout_interview_v1/human_labels_v2.json')
    labels=json.loads(labels_file.read_text())
    results=[]
    for label in labels['items']:
        file=args.runs/label['task_id']/'result.json'
        if not file.exists():raise SystemExit('尚未结束：'+label['task_id'])
        run=json.loads(file.read_text());plan=run.get('plan')
        validation=(run.get('result') or {}).get('validation') or {}
        if label['answerable']:
            outcome='candidate_generated' if plan else ('reported_missing' if run['status']=='needs_material' else 'execution_failed')
        else:
            outcome='correctly_reported_missing' if run['status']=='needs_material' else ('generated_on_human_negative' if plan else 'execution_failed')
        references=merged([(r['start_ms'],r['end_ms']) for r in label['reference_source_ranges_ms']])
        clips=merged([(c['start_ms'],c['end_ms']) for c in plan['clips'] if c['video_id']==labels['video_id']]) if plan else []
        overlap=sum(max(0,min(b,d)-max(a,c)) for a,b in references for c,d in clips)
        reference_duration=sum(b-a for a,b in references)
        results.append({'task_id':label['task_id'],'human_answerable':label['answerable'],'status':run['status'],'outcome':outcome,
                        'rounds':run['rounds'],'tools':len(run['tools']),'tokens':run['tokens'],'seconds':run['seconds'],
                        'program_valid':validation.get('valid'),'duration_ms':validation.get('total_duration_ms'),
                        'reference_overlap_ms':overlap if label['answerable'] else None,
                        'reference_coverage':round(overlap/reference_duration,3) if reference_duration else None,
                        'human_candidate_quality':None,'plan':plan})
    result={'scope':'New-source six-task small held-out evaluation, once per task; not multi-domain reliability estimate',
            'labels_sha256':hashlib.sha256(labels_file.read_bytes()).hexdigest(),
            'overlap_note':'Time overlap is a localization aid, not proof of semantic equivalence, complete sentences or human quality; H01 uses approximate ASR-assisted range',
            'tasks':results,'total_tokens':sum(r['tokens'] for r in results),'total_seconds':round(sum(r['seconds'] for r in results),3)}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('x') as f:json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps([{k:v for k,v in r.items() if k!='plan'} for r in results],ensure_ascii=False,indent=2))


if __name__=='__main__':main()
