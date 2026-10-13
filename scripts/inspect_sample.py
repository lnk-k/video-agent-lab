"""Inspect the existing development sample through the running API."""
import json
from pathlib import Path
import httpx


def main():
    record = Path(__file__).resolve().parents[1] / 'data/first_ingest_result.json'
    if not record.exists():
        raise SystemExit('请先通过 API 导入样例；该脚本用于已有开发样例。')
    sample = json.loads(record.read_text())
    with httpx.Client(base_url='http://127.0.0.1:8765', timeout=20) as client:
        response = client.get(f'/videos/{sample["video_id"]}/transcript')
        response.raise_for_status()
        transcript = response.json()
        print(f'转录版本：{transcript["version"]}；片段数：{len(transcript["segments"])}')
        for query in ('空间站', '太阳能', '恐龙'):
            response = client.post(f'/projects/{sample["project_id"]}/search', json={'query': query, 'limit': 3})
            response.raise_for_status()
            print(json.dumps({'query': query, **response.json()}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
