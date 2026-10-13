"""Same active transcript, same chunks, two retrieval methods; not a benchmark."""
import argparse
import json
import time
from pathlib import Path

from video_agent.config import Settings
from video_agent.search import search
from video_agent.semantic import semantic_search


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project-id', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('输出已存在，请使用新路径以保留历史')
    settings = Settings.from_env()
    queries = ['软件', '通过编程让空间站自动完成任务', '宇航员能不能一直住在上面',
               '比早期建成的空间站晚起步有什么好处', '国际空间站由哪些国家共同维护', '如何制作巧克力蛋糕']
    results = []
    for query in queries:
        start = time.perf_counter()
        keyword = search(settings, args.project_id, query, 3, 'chunk')
        keyword_seconds = time.perf_counter() - start
        start = time.perf_counter()
        semantic = semantic_search(settings, args.project_id, query, 3, 'chunk')
        results.append({'query': query, 'keyword': keyword, 'semantic': semantic,
                        'keyword_seconds': keyword_seconds, 'semantic_seconds': time.perf_counter()-start})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'project_id': args.project_id, 'unit':'chunk',
        'note':'探索性对照；没有人工标注，不计算准确率或宣称普遍优于关键词',
        'queries':results}, ensure_ascii=False, indent=2))
    for result in results:
        print(result['query'])
        for method in ['keyword', 'semantic']:
            hits = result[method] if method == 'keyword' else result[method]['results']
            print(method, [(r['start_ms'],r['end_ms'],round(r['score'],3)) for r in hits])


if __name__ == '__main__':
    main()
