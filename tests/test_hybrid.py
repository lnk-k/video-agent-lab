"""Tests for Hybrid RAG (BM25 + BGE RRF fusion + optional Cross-Encoder rerank)."""
from unittest.mock import patch

import numpy as np

from video_agent.hybrid import bm25_search_rows, hybrid_search_rows, rrf_fuse
from video_agent.rerank import RerankUnavailable, rerank_rows
from video_agent.semantic import SemanticUnavailable
from test_semantic import FakeModel
from test_transcription import complete, fixture


def _row(identifier, text, video_id="v1", start_ms=0):
    return {
        "id": identifier,
        "text": text,
        "video_id": video_id,
        "start_ms": start_ms,
        "end_ms": start_ms + 1000,
    }


class FakeCrossEncoder:
    """Deterministic fake Cross-Encoder for offline unit testing."""

    def predict(self, pairs, batch_size=16, show_progress_bar=False):
        scores = []
        for query, text in pairs:
            if "太阳能" in text and ("电力" in query or "供电" in query):
                scores.append(4.0)
            elif "自动化" in text and "编程" in query:
                scores.append(3.5)
            else:
                scores.append(-2.0)
        return np.array(scores, dtype=float)


def test_bm25_idf_prioritizes_rare_specific_terms():
    rows = [
        _row("a", "空间站 空间站 空间站 介绍"),
        _row("b", "空间站 采用先进软件自动化控制系统"),
        _row("c", "空间站 发射 任务 阶段"),
    ]
    results = bm25_search_rows(rows, "空间站自动化控制", 3)
    assert results and results[0]["id"] == "b"
    assert results[0]["score"] > results[1]["score"]


def test_bm25_traditional_and_long_query_noise_guard():
    rows = [
        _row("a", "國際空間站發售了第一個模塊 中國空間站的建造比國際空間站晚20多年"),
        _row("b", "中国航天科技集团五院 总设计师介绍情况"),
    ]
    hit = bm25_search_rows(rows, "国际空间站建造时间", 3)
    assert hit and hit[0]["id"] == "a"
    # 长查询不能仅靠单个共享二字组拉出无关段
    assert bm25_search_rows([rows[1]], "航天员一次任务准确驻留多少天", 3) == []


def test_rrf_fuse_combines_sparse_and_dense_ranks():
    sparse = [
        {**_row("a", "doc a", start_ms=0), "score": 5.0},
        {**_row("b", "doc b", start_ms=1000), "score": 3.0},
    ]
    dense = [
        {**_row("b", "doc b", start_ms=1000), "score": 0.91},
        {**_row("c", "doc c", start_ms=2000), "score": 0.85},
    ]
    fused = rrf_fuse(sparse, dense, limit=3, k=60)
    # "b" 在两路都命中，RRF 分数应当排第一
    assert [r["id"] for r in fused] == ["b", "a", "c"]
    assert fused[0]["retrieval_sources"] == ["bm25", "semantic"]
    assert fused[0]["bm25_rank"] == 2
    assert fused[0]["semantic_rank"] == 1


def test_hybrid_gracefully_degrades_when_semantic_unavailable(tmp_path):
    from video_agent.config import Settings

    settings = Settings(data_dir=tmp_path)
    rows = [
        _row("a", "空间站采用自动化软件控制"),
        _row("b", "喜剧艺术需要回到本体"),
    ]
    with patch("video_agent.hybrid.semantic_search_rows", side_effect=SemanticUnavailable("no model")):
        resp = hybrid_search_rows(settings, "p1", rows, "自动化软件", 3, unit="chunk")
    assert resp["degraded"] is True
    assert "no model" in resp["degraded_reason"]
    assert [r["id"] for r in resp["results"]] == ["a"]


def test_hybrid_with_cross_encoder_rerank(tmp_path):
    from video_agent.config import Settings

    settings = Settings(data_dir=tmp_path)
    rows = [
        _row("a", "空间站需要很多材料建造"),
        _row("b", "太阳能帆板为空间站提供电力"),
        _row("c", "航天员长期驻留"),
    ]
    with patch("video_agent.semantic.load_model", return_value=FakeModel()), patch(
        "video_agent.semantic.model_config", return_value={"revision": "test"}
    ), patch("video_agent.rerank.load_reranker", return_value=FakeCrossEncoder()):
        resp = hybrid_search_rows(
            settings, "p1", rows, "空间站从哪里获得电力", 2, unit="chunk", use_rerank=True
        )
    assert resp["reranked"] is True
    assert resp["degraded"] is False
    assert resp["results"][0]["id"] == "b"
    assert 0.5 < resp["results"][0]["rerank_score"] <= 1.0


def test_api_search_hybrid_and_rerank_503(fixture):
    client, settings, project, video = fixture
    complete(client, settings, video)

    # BM25 路由可用
    r_bm25 = client.post(
        f"/projects/{project}/search", json={"query": "太阳能", "method": "bm25", "limit": 3}
    )
    assert r_bm25.status_code == 200
    assert r_bm25.json()["score_type"] == "bm25_idf"
    assert r_bm25.json()["results"]

    # Hybrid 在语义模型就绪时走 RRF
    with patch("video_agent.semantic.load_model", return_value=FakeModel()), patch(
        "video_agent.semantic.model_config", return_value={"revision": "test"}
    ):
        r_hybrid = client.post(
            f"/projects/{project}/search",
            json={"query": "从哪里获得电力", "method": "hybrid", "limit": 3},
        )
        assert r_hybrid.status_code == 200
        body = r_hybrid.json()
        assert body["score_type"] == "rrf_fusion"
        assert body["degraded"] is False
        assert body["results"]

        # Hybrid + Rerank 缺模型返回 503
        with patch("video_agent.rerank.load_reranker", side_effect=RerankUnavailable("missing reranker")):
            r_503 = client.post(
                f"/projects/{project}/search",
                json={"query": "从哪里获得电力", "method": "hybrid_rerank", "limit": 3},
            )
            assert r_503.status_code == 503

        # Hybrid + Rerank 有模型返回精排结果
        with patch("video_agent.rerank.load_reranker", return_value=FakeCrossEncoder()):
            r_rerank = client.post(
                f"/projects/{project}/search",
                json={"query": "从哪里获得电力", "method": "hybrid_rerank", "limit": 3},
            )
            assert r_rerank.status_code == 200
            assert r_rerank.json()["score_type"] == "cross_encoder_sigmoid"
            assert r_rerank.json()["reranked"] is True
