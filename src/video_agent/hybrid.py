"""Hybrid RAG retrieval: BM25 sparse + BGE dense + RRF fusion + optional Cross-Encoder rerank."""
import math
import re
from collections import Counter

import jieba
from opencc import OpenCC

from .rerank import rerank_rows, reranker_config
from .search import MIN_GRAM_RATIO, MIN_GRAMS_FOR_FLOOR, STOP_WORDS, bigrams, candidates
from .semantic import SemanticUnavailable, semantic_search_rows

_NORMALIZE = OpenCC("t2s")
DEFAULT_RRF_K = 60
DEFAULT_CANDIDATE_POOL = 15


def _tokenize_list(text):
    """Return normalized word token list (preserving term frequency for BM25)."""
    return [
        word
        for word in jieba.cut(_NORMALIZE.convert(text.lower()))
        if re.search(r"[\w]", word) and word not in STOP_WORDS
    ]


def _bigram_list(text):
    clean = re.sub(r"[\s，。、,；;：:！!？?…—\-–]", "", _NORMALIZE.convert(text.lower()))
    return [clean[i : i + 2] for i in range(len(clean) - 1)]


def _bm25_scores(docs_tokens, query_tokens, k1=1.5, b=0.75):
    """Compute Okapi BM25 scores over tokenized documents."""
    n = len(docs_tokens)
    if not n or not query_tokens:
        return [0.0] * n
    df = Counter()
    doc_counters = []
    for tokens in docs_tokens:
        c = Counter(tokens)
        doc_counters.append(c)
        for term in c:
            df[term] += 1
    avgdl = sum(len(t) for t in docs_tokens) / n or 1.0
    unique_query = set(query_tokens)
    scores = []
    for tokens, counter in zip(docs_tokens, doc_counters):
        dl = len(tokens)
        total = 0.0
        for term in unique_query:
            tf = counter.get(term, 0)
            if not tf:
                continue
            idf = math.log(1.0 + (n - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            total += idf * (tf * (k1 + 1.0) / denom)
        scores.append(total)
    return scores


def bm25_search_rows(rows, query, limit, k1=1.5, b=0.75, bigram_weight=0.5):
    """Sparse BM25 retrieval combining word-level IDF and bigram fallback for Chinese ASR text."""
    q_words = _tokenize_list(query)
    q_grams = _bigram_list(query)
    if not rows or (not q_words and not q_grams):
        return []
    docs_words = [_tokenize_list(row["text"]) for row in rows]
    docs_grams = [_bigram_list(row["text"]) for row in rows]
    word_scores = _bm25_scores(docs_words, q_words, k1=k1, b=b)
    gram_scores = _bm25_scores(docs_grams, q_grams, k1=k1, b=b)

    q_word_set = set(q_words)
    q_gram_set = set(q_grams)
    gram_floor = MIN_GRAM_RATIO if len(q_gram_set) >= MIN_GRAMS_FOR_FLOOR else 0.0

    matches = []
    for row, w_score, g_score, d_words, d_grams in zip(
        rows, word_scores, gram_scores, docs_words, docs_grams
    ):
        matched_words = sorted(q_word_set & set(d_words))
        matched_grams = sorted(q_gram_set & set(d_grams))
        gram_cov = (len(matched_grams) / len(q_gram_set)) if q_gram_set else 0.0
        effective_g = g_score if gram_cov >= gram_floor else 0.0
        score = w_score + bigram_weight * effective_g
        if score <= 0.0:
            continue
        item = dict(row)
        item["score"] = float(score)
        item["bm25_score"] = float(score)
        item["matched_terms"] = matched_words or matched_grams
        item["preview_url"] = (
            f'/videos/{item["video_id"]}/source#t={item["start_ms"]/1000},{item["end_ms"]/1000}'
        )
        matches.append(item)
    matches.sort(key=lambda x: (-x["score"], x["video_id"], x["start_ms"]))
    return matches[:limit]


def bm25_search(settings, project_id, query, limit, unit="segment"):
    return bm25_search_rows(candidates(settings, project_id, unit), query, limit)


def rrf_fuse(sparse_rows, dense_rows, limit, k=DEFAULT_RRF_K, sparse_weight=1.0, dense_weight=1.0):
    """Reciprocal Rank Fusion over sparse and dense ranked candidate lists."""
    merged = {}
    for rank, row in enumerate(sparse_rows, start=1):
        rid = row["id"]
        entry = merged.setdefault(rid, dict(row))
        entry["rrf_score"] = entry.get("rrf_score", 0.0) + sparse_weight / (k + rank)
        entry["bm25_rank"] = rank
        entry["bm25_score"] = float(row.get("score", 0.0))
        entry.setdefault("retrieval_sources", []).append("bm25")
    for rank, row in enumerate(dense_rows, start=1):
        rid = row["id"]
        entry = merged.setdefault(rid, dict(row))
        entry["rrf_score"] = entry.get("rrf_score", 0.0) + dense_weight / (k + rank)
        entry["semantic_rank"] = rank
        entry["semantic_score"] = float(row.get("score", 0.0))
        if "embedding_truncated" in row:
            entry["embedding_truncated"] = row["embedding_truncated"]
        entry.setdefault("retrieval_sources", []).append("semantic")
    results = []
    for entry in merged.values():
        entry["score"] = float(entry["rrf_score"])
        entry["preview_url"] = (
            f'/videos/{entry["video_id"]}/source#t={entry["start_ms"]/1000},{entry["end_ms"]/1000}'
        )
        results.append(entry)
    results.sort(key=lambda x: (-x["score"], x["video_id"], x["start_ms"]))
    return results[:limit]


def hybrid_search_rows(
    settings,
    project_id,
    rows,
    query,
    limit,
    unit="segment",
    use_rerank=False,
    candidate_pool=DEFAULT_CANDIDATE_POOL,
    rrf_k=DEFAULT_RRF_K,
    sparse_weight=1.0,
    dense_weight=1.0,
):
    """Hybrid retrieval over explicit candidate rows (shared by live API and frozen evals)."""
    if not rows or not re.search(r"\w", query):
        return {
            "results": [],
            "degraded": False,
            "reranked": False,
            "rrf_k": rrf_k,
            "candidate_pool": candidate_pool,
        }
    pool = max(limit, candidate_pool)
    sparse_hits = bm25_search_rows(rows, query, pool)
    degraded = False
    degraded_reason = None
    semantic_meta = {}
    try:
        sem = semantic_search_rows(settings, project_id, rows, query, pool, unit)
        dense_hits = sem["results"]
        semantic_meta = {
            "cache_hit": sem.get("cache_hit"),
            "index_key": sem.get("index_key"),
            "query_truncated": sem.get("query_truncated"),
        }
    except SemanticUnavailable as exc:
        dense_hits = []
        degraded = True
        degraded_reason = str(exc)

    fused_limit = pool if use_rerank else limit
    fused = rrf_fuse(
        sparse_hits,
        dense_hits,
        limit=fused_limit,
        k=rrf_k,
        sparse_weight=sparse_weight,
        dense_weight=dense_weight,
    )

    reranked = False
    rerank_meta = None
    final_results = fused[:limit]
    if use_rerank and fused:
        final_results = rerank_rows(settings, query, fused, limit)
        reranked = True
        rerank_meta = reranker_config()

    response = {
        "results": final_results,
        "degraded": degraded,
        "reranked": reranked,
        "rrf_k": rrf_k,
        "candidate_pool": pool,
        "sparse_candidates": len(sparse_hits),
        "dense_candidates": len(dense_hits),
        **semantic_meta,
    }
    if degraded_reason:
        response["degraded_reason"] = degraded_reason
    if rerank_meta:
        response["rerank_config"] = rerank_meta
    return response


def hybrid_search(settings, project_id, query, limit, unit="segment", use_rerank=False):
    rows = candidates(settings, project_id, unit)
    return hybrid_search_rows(settings, project_id, rows, query, limit, unit, use_rerank=use_rerank)
