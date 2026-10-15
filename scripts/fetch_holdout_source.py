"""Download a declared evaluation source atomically; refuse incorrect hashes."""
import hashlib
import json
from pathlib import Path
import httpx


def main():
    source = json.loads(Path('evals/holdout_interview_v1/source.json').read_text())
    target = Path(source['local_path'])
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.exists():
        if hashlib.sha1(target.read_bytes()).hexdigest() != source['expected_sha1']:
            raise SystemExit('现有文件校验不符，未覆盖')
        print('现有文件校验通过'); return
    temporary = target.with_suffix('.download.part')
    try:
        with httpx.Client(timeout=60,follow_redirects=True) as client:
            with client.stream('GET', source['original_url']) as response:
                response.raise_for_status()
                with temporary.open('xb') as output:
                    for chunk in response.iter_bytes():
                        output.write(chunk)
        data = temporary.read_bytes()
        if len(data) != source['expected_bytes'] or hashlib.sha1(data).hexdigest() != source['expected_sha1']:
            raise ValueError('大小或 SHA-1 校验不符')
        temporary.rename(target)
        print('下载与校验通过：',target.resolve())
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        raise SystemExit(f'采集失败：{type(exc).__name__}；未发布未校验文件') from None


if __name__ == '__main__':
    main()
