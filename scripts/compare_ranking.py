"""Compare keyword ranking variants on a frozen corpus. Experiments only; production code untouched."""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from video_agent.retrieval_eval import fingerprint, score_query, summarize, validate_dataset  # noqa: E402
from video_agent.search import STOP_WORDS, _NORMALIZE, terms  # noqa: E402


def strip_stop(text):
    return re.sub(r'[\s，。、,；;：:！!？?…—\-–]', '', _NORMALIZE.convert(text.lower()))


def char_ngrams(text, n):
    clean = strip_stop(text)
    return {clean[i:i + n] for i in range(len(clean) - n + 1)}


def tokens(text):
    return terms(text)


def score_token_row(row_text, query_text, tokens_of):
    qt = tokens_of(query_text)
    if not qt:
        return 0.0, []
    matched = qt & tokens_of(row_text)
    return len(matched) / len(qt), sorted(matched)


def score_ngram_row(row_text, query_text, n):
    qg = char_ngrams(query_text, n)
    rg = char_ngrams(row_text, n)
    if not qg:
        return 0.0, []
    matched = qg & rg
    return len(matched) / len(qg), sorted(matched)


def rank(rows, query, variant):
    per_video_cap = None
    min_gram_ratio = 0.0
    base_variant = variant
    if variant.endswith('_cap2'):
        base_variant = variant[:-5]
        per_video_cap = 2
    if '_g' in base_variant:
        base_variant, ratio = base_variant.split('_g')
        min_gram_ratio = float(ratio) / 100
    scored = []
    for row in rows:
        if base_variant == 'baseline':
            score, matched = score_token_row(row['text'], query, tokens)
        elif base_variant.startswith('ngram'):
            score, matched = score_ngram_row(row['text'], query, int(base_variant[5:]))
        elif base_variant.startswith('mix'):
            n = int(base_variant[3:])
            word_score, _ = score_token_row(row['text'], query, tokens)
            gram_score, matched = score_ngram_row(row['text'], query, n)
            if gram_score < min_gram_ratio:
                gram_score = 0.0
            score = max(word_score, gram_score)
        else:
            raise ValueError(f'未知变体: {variant}')
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda pair: (-pair[0], pair[1]['video_id'], pair[1]['start_ms']))
    if per_video_cap is None:
        return [row for _, row in scored[:3]]
    picked, used = [], {}
    for _, row in scored:
        if used.get(row['video_id'], 0) >= per_video_cap:
            continue
        picked.append(row)
        used[row['video_id']] = used.get(row['video_id'], 0) + 1
        if len(picked) == 3:
            break
    return picked


def evaluate(dataset_path, variants):
    dataset = json.loads(Path(dataset_path).read_text())
    corpus = json.loads((Path(dataset_path).parent / dataset['corpus_file']).read_text())
    validate_dataset(dataset, corpus)
    out = {}
    for variant in variants:
        rows = []
        for q in dataset['queries']:
            ranked = [r['id'] for r in rank(corpus, q['query'], variant)]
            rows.append({'query_id': q['id'], 'split': q.get('split', 'unspecified'),
                         'group': q['group'], 'ranked': ranked,
                         'scores': score_query(q, ranked)})
        out[variant] = {
            'overall': summarize([r['scores'] for r in rows]),
            'splits': {s: summarize([r['scores'] for r in rows if r['split'] == s])
                       for s in sorted({r['split'] for r in rows})},
            'rows': rows,
        }
    return dataset, corpus, out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--variants', nargs='+',
                        default=['baseline', 'ngram2', 'ngram3', 'mix2', 'mix3'])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    dataset, corpus, results = evaluate(args.dataset, args.variants)
    print(f"数据集 {dataset['name']}｜候选 {len(corpus)}｜查询 {len(dataset['queries'])}"
          f"｜语料哈希 {fingerprint(corpus)[:12]}")
    header = f"{'变体':8s} {'Hit@1':>7s} {'Hit@3':>7s} {'Recall@3':>9s} {'MRR@3':>7s} {'无答案候选':>10s}"
    print(header)
    for variant, result in results.items():
        s = result['overall']
        print(f"{variant:8s} {s['hit_at_1']:7.3f} {s['hit_at_k']:7.3f} "
              f"{s['recall_at_k']:9.3f} {s['reciprocal_rank_at_k']:7.3f} "
              f"{s['no_answer_candidate_rate']:10.3f}")
    print()
    for variant, result in results.items():
        parts = []
        for split, s in result['splits'].items():
            parts.append(f"{split}: Hit@1 {s['hit_at_1']:.3f} / Hit@3 {s['hit_at_k']:.3f} / "
                         f"Recall@3 {s['recall_at_k']:.3f} (n={s['answerable_count']})")
        print(f"  {variant:8s} " + ' | '.join(parts))
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / 'variant_comparison.json').write_text(
            json.dumps({'dataset': dataset['name'], 'corpus_sha256': fingerprint(corpus),
                        'results': results}, ensure_ascii=False, indent=2))
        print('\n已保存:', args.output / 'variant_comparison.json')


if __name__ == '__main__':
    main()
