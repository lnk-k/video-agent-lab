"""独立单 Worker（I/O 与 CPU 双池并发）；文件锁用于防止两个进程误恢复彼此的任务。"""
import argparse
import fcntl
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .config import Settings
from .db import connect, initialize
from .media import extract_audio, probe
from .transcription import transcribe
from .exports import tick_export
from .agent import tick_agent

logger = logging.getLogger(__name__)


@contextmanager
def worker_lock(settings):
    with (settings.data_dir / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("已有 Worker 正在运行") from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def recover(settings):
    # 只在持有独占 Worker 锁时调用；不在 API 启动时恢复。
    with connect(settings) as db:
        db.execute("UPDATE videos SET status='failed' WHERE id IN (SELECT video_id FROM tasks WHERE status='running')")
        db.execute("UPDATE tasks SET status='failed', error='Worker 中断，请重试', updated_at=CURRENT_TIMESTAMP WHERE status='running'")
        db.execute("UPDATE exports SET status='failed',error='Worker 中断，请重试' WHERE status='running'")
        db.execute("UPDATE agent_runs SET status='failed',error='Worker 中断；可重新提交运行' WHERE status='running'")


def tick(settings):
    with connect(settings) as db:
        db.execute("BEGIN IMMEDIATE")
        task = db.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY created_at, rowid LIMIT 1").fetchone()
        if task is None:
            return False
        db.execute("UPDATE tasks SET status='running', stage='probe', progress=10, updated_at=CURRENT_TIMESTAMP WHERE id=?", (task["id"],))
        db.execute("UPDATE videos SET status='processing' WHERE id=?", (task["video_id"],))
        video = db.execute("SELECT * FROM videos WHERE id=?", (task["video_id"],)).fetchone()
    try:
        if task["kind"] == "transcribe":
            with connect(settings) as db:
                db.execute("UPDATE tasks SET stage='transcribe',progress=15 WHERE id=?", (task["id"],))
            transcribe(settings, video, task)
            return True
        source = Path(video["source_path"])
        metadata = probe(source, settings.media_timeout)
        with connect(settings) as db:
            db.execute("UPDATE videos SET metadata_json=? WHERE id=?", (json.dumps(metadata), video["id"]))
            db.execute("UPDATE tasks SET stage='extract_audio', progress=50, updated_at=CURRENT_TIMESTAMP WHERE id=?", (task["id"],))
        if not metadata["has_audio"]:
            raise ValueError("视频没有音轨，无法进行语音转录")
        audio = source.parent / "audio.wav"
        extract_audio(source, audio, settings.media_timeout)
        with connect(settings) as db:
            db.execute("UPDATE videos SET status='awaiting_transcription', audio_path=? WHERE id=?", (str(audio), video["id"]))
            db.execute("UPDATE tasks SET status='succeeded', stage='complete', progress=100, updated_at=CURRENT_TIMESTAMP WHERE id=?", (task["id"],))
    except Exception as exc:
        logger.exception("素材预处理失败 task=%s", task["id"])
        with connect(settings) as db:
            db.execute("UPDATE videos SET status='failed' WHERE id=?", (video["id"],))
            db.execute("UPDATE tasks SET status='failed', error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (str(exc)[:2000], task["id"]))
    return True


def run_concurrent_cycle(settings, media_pool, agent_pool, media_future, agent_futures, max_agent_concurrency=2):
    """Non-blocking dispatch cycle: media/export (CPU) and agent (I/O) run concurrently."""
    worked = False
    if media_future is not None and media_future.done():
        try:
            media_future.result()
        except Exception:
            logger.exception("媒体/导出池执行异常")
        media_future = None
    if media_future is None:
        with connect(settings) as db:
            has_media = db.execute("SELECT 1 FROM tasks WHERE status='queued' LIMIT 1").fetchone() is not None
            has_export = db.execute("SELECT 1 FROM exports WHERE status='queued' LIMIT 1").fetchone() is not None
        if has_media:
            media_future = media_pool.submit(tick, settings)
            worked = True
        elif has_export:
            media_future = media_pool.submit(tick_export, settings)
            worked = True

    alive_agents = []
    for fut in agent_futures:
        if fut.done():
            try:
                fut.result()
            except Exception:
                logger.exception("Agent 池执行异常")
        else:
            alive_agents.append(fut)
    agent_futures = alive_agents

    slots = max(0, max_agent_concurrency - len(agent_futures))
    if slots > 0:
        with connect(settings) as db:
            queued_agents = db.execute(
                "SELECT COUNT(*) FROM agent_runs WHERE status='queued'"
            ).fetchone()[0]
        for _ in range(min(slots, queued_agents)):
            agent_futures.append(agent_pool.submit(tick_agent, settings))
            worked = True
    return worked, media_future, agent_futures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="处理队列中的一个任务后退出")
    parser.add_argument("--agent-concurrency", type=int, default=2, help="Agent I/O 并发数（默认 2）")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_env()
    initialize(settings)
    with worker_lock(settings):
        recover(settings)
        if args.once:
            worked = tick(settings)
            if not worked:
                worked = tick_export(settings)
            if not worked:
                tick_agent(settings)
            return
        agent_workers = max(1, args.agent_concurrency)
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="media") as media_pool, \
             ThreadPoolExecutor(max_workers=agent_workers, thread_name_prefix="agent") as agent_pool:
            media_future = None
            agent_futures = []
            while True:
                worked, media_future, agent_futures = run_concurrent_cycle(
                    settings, media_pool, agent_pool, media_future, agent_futures, agent_workers
                )
                if not worked:
                    time.sleep(0.5)


if __name__ == "__main__":
    main()
