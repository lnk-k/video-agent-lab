"""Create two manual plan versions from the known sample; never render."""
import argparse
import json
from copy import deepcopy
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出已存在，请使用新路径保留历史')
    project = 'be027431a3ed4a239c8a91f5265de6d8'
    video = '96befed35ad7486e81cb960770fa5763'
    with httpx.Client(base_url='http://127.0.0.1:8765', timeout=30) as client:
        response = client.get(f'/videos/{video}/chunks')
        response.raise_for_status()
        source = response.json()
        clips = []
        for start in (18360, 109520, 129360):
            chunk = next(c for c in source['chunks'] if c['start_ms'] == start)
            clips.append({k: chunk[k] for k in ('segment_ids','start_ms','end_ms')})
            clips[-1].update(video_id=video, transcript_id=source['transcript_id'])
        plan = {'title':'空间站长期驻留与技术优势（待人工审看）',
                'target_duration_ms':40000, 'max_duration_ms':45000, 'clips':clips[:2]}
        first = client.post(f'/projects/{project}/plans',json=plan)
        first.raise_for_status()
        plan_id = first.json()['plan_id']
        revised = deepcopy(plan)
        revised['clips'] = clips
        second = client.post(f'/plans/{plan_id}/versions',json={'base_version':1,'plan':revised})
        second.raise_for_status()
        invalid = deepcopy(revised)
        invalid['target_duration_ms'] = invalid['max_duration_ms'] = 30000
        rejected = client.post(f'/plans/{plan_id}/versions',json={'base_version':2,'plan':invalid})
        assert rejected.status_code == 422
        conflict = client.post(f'/plans/{plan_id}/versions',json={'base_version':1,'plan':revised})
        assert conflict.status_code == 409
        latest = client.get(f'/plans/{plan_id}')
        latest.raise_for_status()
        assert latest.json()['version'] == 2
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps({'version_1':first.json(),'version_2':second.json(),
            'rejected_over_limit':rejected.json(),'stale_revision':conflict.json()},ensure_ascii=False,indent=2))
        print(json.dumps({'plan_id':plan_id,'version_1_ms':first.json()['saved_validation']['total_duration_ms'],
            'version_2_ms':second.json()['saved_validation']['total_duration_ms'],
            'url':f'http://127.0.0.1:8765/plans/{plan_id}'},ensure_ascii=False))


if __name__ == '__main__':
    main()
