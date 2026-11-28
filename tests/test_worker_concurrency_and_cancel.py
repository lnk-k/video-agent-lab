"""Tests for dual-pool concurrent worker dispatch and queued task cancellation APIs."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from video_agent.db import connect
from video_agent.worker import run_concurrent_cycle
from test_agent import prepared, start
from test_transcription import fixture


def test_media_and_agent_pools_run_concurrently(fixture, monkeypatch):
    client, settings, project, video, transcript, plan = prepared(fixture)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    # 排入 1 个媒体转录任务和 1 个 Agent 任务
    t_resp = client.post(f"/videos/{video}/transcriptions", json={"force": True})
    assert t_resp.status_code == 202
    start(client, project)

    barrier = threading.Barrier(2, timeout=3.0)
    entered = []

    def fake_media_tick(s):
        entered.append("media")
        barrier.wait()
        with connect(s) as db:
            db.execute("UPDATE tasks SET status='succeeded' WHERE status='queued'")
        return True

    def fake_agent_tick(s):
        entered.append("agent")
        barrier.wait()
        with connect(s) as db:
            db.execute("UPDATE agent_runs SET status='succeeded' WHERE status='queued'")
        return True

    with patch("video_agent.worker.tick", side_effect=fake_media_tick), patch(
        "video_agent.worker.tick_agent", side_effect=fake_agent_tick
    ):
        with ThreadPoolExecutor(max_workers=1) as media_pool, ThreadPoolExecutor(max_workers=2) as agent_pool:
            started = time.monotonic()
            worked, media_f, agent_fs = run_concurrent_cycle(settings, media_pool, agent_pool, None, [], 2)
            assert worked is True
            assert media_f is not None and len(agent_fs) == 1
            media_f.result(timeout=5)
            agent_fs[0].result(timeout=5)
            elapsed = time.monotonic() - started
    # 若两池未真正并发，Barrier(2) 会超时抛出 BrokenBarrierError
    assert set(entered) == {"media", "agent"}
    assert elapsed < 3.0


def test_cancel_queued_media_agent_and_export_tasks(fixture, monkeypatch):
    client, settings, project, video, transcript, plan = prepared(fixture)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    # 1. 取消排队中的转录任务
    t_id = client.post(f"/videos/{video}/transcriptions", json={"force": True}).json()["task_id"]
    c1 = client.post(f"/tasks/{t_id}/cancel")
    assert c1.status_code == 200
    assert c1.json()["status"] == "failed"
    assert c1.json()["error"] == "用户已取消"
    # 重复取消非 queued 任务返回 409
    assert client.post(f"/tasks/{t_id}/cancel").status_code == 409
    assert client.post("/tasks/nonexistent/cancel").status_code == 404

    # 2. 取消排队中的 Agent 任务
    run_id = start(client, project)
    c2 = client.post(f"/agent-runs/{run_id}/cancel")
    assert c2.status_code == 200
    assert c2.json()["status"] == "failed"
    assert c2.json()["error"] == "用户已取消"
    assert client.post(f"/agent-runs/{run_id}/cancel").status_code == 409
    assert client.post("/agent-runs/nonexistent/cancel").status_code == 404

    # 3. 取消排队中的导出任务
    created = client.post(f"/projects/{project}/plans", json=plan)
    assert created.status_code == 201
    plan_id = created.json()["plan_id"]
    assert client.post(f"/plans/{plan_id}/versions/1/confirm").status_code == 200
    export_id = client.post(f"/plans/{plan_id}/versions/1/exports").json()["id"]
    c3 = client.post(f"/exports/{export_id}/cancel")
    assert c3.status_code == 200
    assert c3.json()["status"] == "failed"
    assert c3.json()["error"] == "用户已取消"
    assert client.post(f"/exports/{export_id}/cancel").status_code == 409
    assert client.post("/exports/nonexistent/cancel").status_code == 404
