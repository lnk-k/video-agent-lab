"""Offline scoring of ranked chunk IDs; no relevance judging or model calls."""
import hashlib
import json
from statistics import mean


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def validate_dataset(dataset, corpus):
    if dataset.get('schema') != 1 or dataset.get('unit') != 'chunk':
        raise ValueError('Unsupported dataset schema or retrieval unit')
    if dataset.get('corpus_sha256') != fingerprint(corpus):
        raise ValueError('Corpus changed: freeze and review a new dataset version')
    ids = [row['id'] for row in corpus]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError('Corpus must contain unique chunk IDs')
    queries = dataset.get('queries', [])
    seen = set()
    if not queries:
        raise ValueError('Dataset has no queries')
    for q in queries:
        if not q.get('id') or q['id'] in seen or not q.get('query', '').strip():
            raise ValueError('Query IDs must be unique and query text nonempty')
        seen.add(q['id'])
        relevant = q.get('relevant_ids')
        if not isinstance(relevant, list) or len(relevant) != len(set(relevant)):
            raise ValueError('Relevant IDs must be a unique list')
        if not set(relevant) <= set(ids):
            raise ValueError('Relevance label refers to an unknown chunk')
        if type(q.get('answerable')) is not bool or q['answerable'] != bool(relevant):
            raise ValueError('Answerability and relevance labels disagree')
        if not q.get('rationale') or not q.get('group'):
            raise ValueError('Each query needs a group and annotation rationale')


def score_query(query, ranked_ids, k=3):
    if k < 1 or len(ranked_ids) != len(set(ranked_ids)):
        raise ValueError('k must be positive and ranked IDs must be unique')
    ranked_ids = ranked_ids[:k]
    if not query['answerable']:
        return {'hit_at_1': None, 'hit_at_k': None, 'recall_at_k': None,
                'reciprocal_rank_at_k': None, 'returned_on_no_answer': bool(ranked_ids)}
    gold = set(query['relevant_ids'])
    ranks = [i + 1 for i, identifier in enumerate(ranked_ids) if identifier in gold]
    return {'hit_at_1': bool(ranks and ranks[0] == 1), 'hit_at_k': bool(ranks),
            'recall_at_k': len(ranks) / len(gold),
            'reciprocal_rank_at_k': 1 / ranks[0] if ranks else 0,
            'returned_on_no_answer': None}


def summarize(scores):
    positive = [s for s in scores if s['hit_at_k'] is not None]
    negative = [s for s in scores if s['returned_on_no_answer'] is not None]
    result = {'answerable_count': len(positive), 'no_answer_count': len(negative)}
    for key in ('hit_at_1', 'hit_at_k', 'recall_at_k', 'reciprocal_rank_at_k'):
        result[key] = mean(s[key] for s in positive) if positive else None
    result['no_answer_candidate_rate'] = (
        mean(s['returned_on_no_answer'] for s in negative) if negative else None)
    return result
