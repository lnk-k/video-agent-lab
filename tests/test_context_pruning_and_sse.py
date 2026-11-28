"""Tests for Agent context pruning, read-only tool memoization, and SSE streaming."""
import json
from copy import deepcopy

from video_agent.agent import run_agent
from video_agent.context_pruning import prune_messages, tool_cache_key
from video_agent.db import connect
from test_agent import prepared, start, tool
from test_transcription import fixture


def test_prune_messages_shrinks_older_rounds_but_keeps_recent_and_ids():
    long_text = "这是一段很长的口播访谈转录正文，用于模拟多轮检索返回的大体积上下文内容。" * 6
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "req"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "search_segments"}}]},
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": json.dumps(
                [
                    {
                        "id": "chunk1",
                        "video_id": "v1",
                        "transcript_id": "t1",
                        "segment_ids": ["s1", "s2"],
                        "start_ms": 0,
                        "end_ms": 15000,
                        "text": long_text,
                        "extra_noise": "x" * 200,
                    }
                ],
                ensure_ascii=False,
            ),
        },
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "get_segment_context"}}]},
        {
            "role": "tool",
            "tool_call_id": "c2",
            "content": json.dumps([{"id": "s2", "text": long_text, "start_ms": 5000, "end_ms": 10000}], ensure_ascii=False),
        },
    ]
    original = deepcopy(messages)
    pruned = prune_messages(messages, keep_recent_tool_rounds=1)
    assert messages == original  # 不修改原始审计消息
    # 早期轮次 c1 被压缩但保留全部关键 ID 和时间（按视频分组折叠）
    old_payload = json.loads(pruned[3]["content"])
    assert old_payload["pruned"] is True
    assert old_payload["groups"][0]["vid"] == "v1"
    assert old_payload["groups"][0]["items"][0]["sids"] == ["s1", "s2"]
    assert old_payload["groups"][0]["items"][0]["t"] == [0, 15000]
    assert len(pruned[3]["content"]) < len(messages[3]["content"])
    # 最近一轮 c2 保持完全无损
    assert pruned[5]["content"] == messages[5]["content"]


def test_tool_cache_key_normalizes_segment_ids_and_whitespace():
    k1 = tool_cache_key("get_segments_context", {"segment_ids": ["b", "a", "a"], "radius": 1})
    k2 = tool_cache_key("get_segments_context", {"segment_ids": ["a", "b"], "radius": 1})
    assert k1 == k2
    assert tool_cache_key("search_segments", {"query": "空间站  技术", "method": "hybrid"}) == tool_cache_key(
        "search_segments", {"query": "空间站 技术", "method": "hybrid"}
    )
    assert tool_cache_key("propose_plan", {"title": "t"}) is None


def test_agent_memoizes_repeated_readonly_tool_and_prunes_context(fixture, monkeypatch):
    client, settings, project, video, transcript, plan = prepared(fixture)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    run_id = start(client, project)
    seen_prompts = []
    replies = iter(
        [
            tool("search_segments", {"query": "空间站", "method": "keyword"}),
            # 第二轮故意重复调用完全相同的只读查询，验证命中缓存
            tool("search_segments", {"query": "空间站", "method": "keyword"}),
            tool("propose_plan", plan),
        ]
    )

    def fake_call(messages, model, tools=None):
        seen_prompts.append(deepcopy(messages))
        return next(replies), {"total_tokens": 100}

    with connect(settings) as db:
        db.execute("UPDATE agent_runs SET status='running' WHERE id=?", (run_id,))
    run_agent(settings, run_id, call=fake_call)
    data = client.get(f"/agent-runs/{run_id}").json()
    assert data["status"] == "succeeded"
    tool_events = [e for e in data["events"] if "tool" in e]
    assert len(tool_events) == 3
    assert tool_events[0].get("cache_hit") is None
    assert tool_events[1].get("cache_hit") is True
    assert tool_events[1]["result"]["cached"] is True
    assert len(seen_prompts) == 3


def test_sse_stream_emits_events_and_supports_resume(fixture, monkeypatch):
    client, settings, project, video, transcript, plan = prepared(fixture)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    assert client.get("/agent-runs/nonexistent/stream").status_code == 404

    run_id = start(client, project)
    replies = iter([tool("search_segments", {"query": "空间站", "method": "keyword"}), tool("propose_plan", plan)])
    with connect(settings) as db:
        db.execute("UPDATE agent_runs SET status='running' WHERE id=?", (run_id,))
    run_agent(settings, run_id, call=lambda m, model, tools=None: (next(replies), {"total_tokens": 50}))

    with client.stream("GET", f"/agent-runs/{run_id}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    assert "event: status" in body
    assert "event: model_output" in body
    assert "event: tool" in body
    assert "event: done" in body

    # 断点续传：跳过前 2 条事件，只收到后续事件与 done
    with client.stream("GET", f"/agent-runs/{run_id}/stream?after_ordinal=2") as response:
        resumed = "".join(response.iter_text())
    assert "id: 1\n" not in resumed
    assert "id: 2\n" not in resumed
    assert "event: done" in resumed
