"""Evaluate production retrieval against a frozen development corpus and labels."""
import argparse
import hashlib
import json
import platform
import statistics
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from video_agent.config import Settings
from video_agent.retrieval_eval import fingerprint, score_query, summarize, validate_dataset
from video_agent.search import candidates, search, search_rows

ROOT = Path(__file__).resolve().parents[1]


ALLOWED_METHODS = ('keyword', 'bm25', 'semantic', 'hybrid', 'hybrid_rerank')


def run(dataset_path, output, methods, corpus_mode='live'):
    if corpus_mode not in ('live', 'frozen') or not methods or not set(methods) <= set(ALLOWED_METHODS):
        raise ValueError('Invalid corpus mode or methods')
    if output.exists():
        raise ValueError('Output already exists; use a new directory to retain history')
    dataset = json.loads(dataset_path.read_text())
    corpus = json.loads((dataset_path.parent / dataset['corpus_file']).read_text())
    validate_dataset(dataset, corpus)
    settings = Settings.from_env()
    live = candidates(settings, dataset['project_id'], 'chunk') if corpus_mode == 'live' else corpus
    if fingerprint(live) != fingerprint(corpus):
        raise ValueError('Active transcripts/chunks differ from the frozen corpus')
    results, warmups = {}, {}
    for method in methods:
        if method == 'semantic':
            from video_agent.semantic import semantic_search, semantic_search_rows
        elif method in ('bm25', 'hybrid', 'hybrid_rerank'):
            from video_agent.hybrid import bm25_search, bm25_search_rows, hybrid_search, hybrid_search_rows
        def retrieve(query):
            if corpus_mode == 'frozen':
                if method == 'keyword':
                    return {'results': search_rows(corpus, query, 3)}
                if method == 'bm25':
                    return {'results': bm25_search_rows(corpus, query, 3)}
                if method == 'semantic':
                    return semantic_search_rows(settings, 'frozen:'+fingerprint(corpus), corpus, query, 3, 'chunk')
                return hybrid_search_rows(
                    settings, 'frozen:'+fingerprint(corpus), corpus, query, 3, 'chunk',
                    use_rerank=(method == 'hybrid_rerank'))
            if method == 'keyword':
                return {'results': search(settings, dataset['project_id'], query, 3, 'chunk')}
            if method == 'bm25':
                return {'results': bm25_search(settings, dataset['project_id'], query, 3, 'chunk')}
            if method == 'semantic':
                return semantic_search(settings, dataset['project_id'], query, 3, 'chunk')
            return hybrid_search(
                settings, dataset['project_id'], query, 3, 'chunk',
                use_rerank=(method == 'hybrid_rerank'))
        started = time.perf_counter()
        retrieve(dataset['queries'][0]['query'])
        warmups[method] = time.perf_counter() - started
        rows = []
        for q in dataset['queries']:
            started = time.perf_counter()
            response = retrieve(q['query'])
            seconds = time.perf_counter() - started
            ranked = [row['id'] for row in response['results']]
            if not set(ranked) <= {row['id'] for row in corpus}:
                raise ValueError('Retriever returned IDs outside frozen corpus')
            rows.append({'query_id': q['id'], 'query': q['query'], 'group': q['group'],
                         'split': q.get('split', dataset.get('split', 'unspecified')),
                         'seconds': seconds, 'scores': score_query(q, ranked),
                         'response': response})
        results[method] = {
            'summary': summarize([row['scores'] for row in rows]),
            'groups': {group: summarize([r['scores'] for r in rows if r['group'] == group])
                       for group in sorted({r['group'] for r in rows})},
            'splits': {split: summarize([r['scores'] for r in rows if r['split'] == split])
                       for split in sorted({r['split'] for r in rows})},
            'median_warm_seconds': statistics.median(row['seconds'] for row in rows),
            'queries': rows}
    if corpus_mode == 'live' and fingerprint(candidates(settings, dataset['project_id'], 'chunk')) != fingerprint(corpus):
        raise ValueError('Corpus changed during evaluation; result discarded')
    sources = ['src/video_agent/search.py', 'src/video_agent/semantic.py',
               'src/video_agent/hybrid.py', 'src/video_agent/rerank.py',
               'src/video_agent/segments.py', 'src/video_agent/retrieval_eval.py',
               'scripts/evaluate_retrieval.py']
    report = {'schema': 1, 'dataset': dataset, 'dataset_sha256': fingerprint(dataset),
              'created_at': datetime.now(timezone.utc).isoformat(), 'k': 3,
              'corpus_mode': corpus_mode, 'corpus_sha256': fingerprint(corpus),
              'candidate_count': len(corpus), 'reads_active_database': corpus_mode == 'live',
              'environment': {'python': platform.python_version(), 'platform': platform.platform(),
                              'jieba': version('jieba'), 'opencc': version('opencc-python-reimplemented')},
              'source_sha256': {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest()
                                for p in sources},
              'warmup_seconds': warmups, 'methods': results}
    output.mkdir(parents=True)
    (output / 'results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    (output / 'report.md').write_text(markdown(report))
    return report


def markdown(report):
    dataset = report['dataset']
    lines = ['# 检索开发基线报告', '', f"数据集：{dataset['name']}；标签状态：{dataset['label_status']}。",
             '', f"语料模式：{report.get('corpus_mode', 'live')}；候选数：{report.get('candidate_count', '未记录')}。冻结模式只评估快照文本排序，不验证当前素材库、原视频或 ASR。",
             '', '仅评估冻结转录中的候选排序。标签由 AI 根据转录拟定，尚未人工听审；'
             '同一视频上的相关查询不是独立样本，不能用作泛化或科研结论。', '',
             '| 方法 | 有答案/无答案条数 | Hit@1 | Hit@3 | Recall@3 | MRR@3 | 无答案仍返回候选 | 热运行中位 ms |',
             '|---|---:|---:|---:|---:|---:|---:|---:|']
    def fmt(x):
        return 'N/A' if x is None else f'{x:.3f}'
    for method, result in report['methods'].items():
        s = result['summary']
        metrics = [fmt(s[key]) for key in ('hit_at_1','hit_at_k','recall_at_k',
                                          'reciprocal_rank_at_k','no_answer_candidate_rate')]
        lines.append(f"| {method} | {s['answerable_count']}/{s['no_answer_count']} | "
                     + ' | '.join(metrics) + f" | {result['median_warm_seconds']*1000:.2f} |")
    splits = sorted({split for result in report['methods'].values() for split in result.get('splits', {})})
    if len(splits) > 1 or (splits and splits != ['unspecified']):
        lines += ['', '### 按数据划分', '',
                  '| 划分 | 方法 | 有答案/无答案条数 | Hit@1 | Hit@3 | Recall@3 | MRR@3 | 无答案仍返回候选 |',
                  '|---|---|---:|---:|---:|---:|---:|---:|']
        for split in splits:
            for method, result in report['methods'].items():
                s = result.get('splits', {}).get(split)
                if not s:
                    continue
                metrics = [fmt(s[key]) for key in ('hit_at_1','hit_at_k','recall_at_k',
                                                  'reciprocal_rank_at_k','no_answer_candidate_rate')]
                lines.append(f"| {split} | {method} | {s['answerable_count']}/{s['no_answer_count']} | "
                             + ' | '.join(metrics) + ' |')
        lines += ['', f"划分方式：{dataset.get('split_method', '未记录')}",
                  f"划分说明：{dataset.get('split_caveat', '未记录')}"]
    lines += ['', 'Hit@k：至少一个标注相关段进入前 k；Recall@3：每条查询相关段召回比例的宏平均；'
              'MRR@3：前三首个相关段倒数排名的平均。前三无命中记 0。无答案查询单独计分，不混入上述分母。',
              '', '“无答案仍返回候选”是候选返回率，不是 Agent 错误回答率。语义检索目前没有拒答阈值；'
              '关键词和语义分数不可横向解释为置信度。未在本数据上调阈值或融合排序。',
              '', '计时在同一脚本进程内，每种方法先预热一次，查询按数据集顺序串行运行。'
              '不包含 HTTP、模型 API 或人工审看时间，也不是冷启动或压力测试。', '', '## 逐条结果', '',
              '| ID | 查询 | 方法 | Hit@1 | Hit@3 | 前三候选（源秒数） |', '|---|---|---|---:|---:|---|']
    for q in dataset['queries']:
        for method, result in report['methods'].items():
            row = next(r for r in result['queries'] if r['query_id'] == q['id'])
            times = '；'.join(f"{r['start_ms']/1000:.2f}–{r['end_ms']/1000:.2f}"
                              for r in row['response']['results']) or '无候选'
            lines.append(f"| {q['id']} | {q['query']} | {method} | {fmt(row['scores']['hit_at_1'])} | "
                         f"{fmt(row['scores']['hit_at_k'])} | {times} |")
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--corpus-mode', choices=['live', 'frozen'], default='live',
                        help='live checks active database; frozen ranks corpus.json without a database')
    parser.add_argument('--methods', nargs='+', choices=list(ALLOWED_METHODS),
                        default=['keyword', 'semantic'])
    args = parser.parse_args()
    report = run(args.dataset, args.output, list(dict.fromkeys(args.methods)), args.corpus_mode)
    print(json.dumps({name: result['summary'] for name, result in report['methods'].items()},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
