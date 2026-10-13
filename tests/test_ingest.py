import subprocess
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from video_agent.api import create_app
from video_agent.config import Settings
from video_agent.db import connect
from video_agent.worker import recover, tick, worker_lock


@pytest.fixture
def setup(tmp_path):
    settings = Settings(tmp_path / "store", max_upload_bytes=1024 * 1024)
    with TestClient(create_app(settings)) as client:
        project = client.post("/projects", json={"name": "验收项目"}).json()["id"]
        yield client, settings, project


@pytest.fixture
def sample(tmp_path):
    path = tmp_path / "sample.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=25:d=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def upload(client, project, content):
    response = client.post(f"/projects/{project}/videos", files={"file": ("../../sample.mp4", content, "video/mp4")})
    assert response.status_code == 202
    return response.json()


def test_real_ingest_and_persistence(setup, sample):
    client, settings, project = setup
    ids = upload(client, project, sample.read_bytes())
    assert client.get(f'/tasks/{ids["task_id"]}').json()["status"] == "queued"
    with worker_lock(settings):
        assert tick(settings)
        assert not tick(settings)
    task = client.get(f'/tasks/{ids["task_id"]}').json()
    assert task["status"] == "succeeded"
    assert task["progress"] == 100
    video = client.get(f'/videos/{ids["video_id"]}').json()
    assert video["status"] == "awaiting_transcription"
    assert video["metadata"]["duration_ms"] == pytest.approx(1000, abs=100)
    assert video["metadata"]["has_audio"]
    assert "source_path" not in video
    audio = settings.data_dir / "media" / ids["video_id"] / "audio.wav"
    with wave.open(str(audio)) as stream:
        assert (stream.getnchannels(), stream.getframerate()) == (1, 16000)
    with TestClient(create_app(settings)) as restarted:
        assert len(restarted.get(f"/projects/{project}/videos").json()) == 1
        assert restarted.get(f'/videos/{ids["video_id"]}/source').content == sample.read_bytes()
    assert client.post(f'/tasks/{ids["task_id"]}/retry').status_code == 409


def test_bad_file_failure_and_retry(setup):
    client, settings, project = setup
    ids = upload(client, project, b"this is not a video")
    tick(settings)
    task = client.get(f'/tasks/{ids["task_id"]}').json()
    assert task["status"] == "failed"
    assert task["stage"] == "probe"
    assert task["error"]
    response = client.post(f'/tasks/{ids["task_id"]}/retry')
    assert response.json()["status"] == "queued"
    assert response.json()["error"] is None


def test_silent_video(setup, sample, tmp_path):
    client, settings, project = setup
    silent = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(sample), "-an", "-c:v", "copy", str(silent)], check=True)
    ids = upload(client, project, silent.read_bytes())
    tick(settings)
    task = client.get(f'/tasks/{ids["task_id"]}').json()
    assert task["status"] == "failed"
    assert "没有音轨" in task["error"]
    assert not client.get(f'/videos/{ids["video_id"]}').json()["metadata"]["has_audio"]


def test_limits_and_unknown_project(setup):
    client, settings, project = setup
    for content, status in [(b"", 400), (b"x" * (settings.max_upload_bytes + 1), 413)]:
        assert client.post(f"/projects/{project}/videos", files={"file": ("x.mp4", content)}).status_code == status
    assert list((settings.data_dir / "media").iterdir()) == []
    assert client.post("/projects/missing/videos", files={"file": ("x", b"x")}).status_code == 404
    assert client.post("/projects", json={"name": "   "}).status_code == 422


def test_recovery_and_exclusive_lock(setup, sample):
    client, settings, project = setup
    ids = upload(client, project, sample.read_bytes())
    with connect(settings) as db:
        db.execute("UPDATE tasks SET status='running', stage='extract_audio' WHERE id=?", (ids["task_id"],))
    with worker_lock(settings):
        with pytest.raises(RuntimeError, match="已有 Worker"):
            with worker_lock(settings):
                pass
        recover(settings)
    task = client.get(f'/tasks/{ids["task_id"]}').json()
    assert task["status"] == "failed"
    assert task["stage"] == "extract_audio"
    assert "中断" in task["error"]
    assert client.post(f'/tasks/{ids["task_id"]}/retry').status_code == 202
    tick(settings)
    assert client.get(f'/tasks/{ids["task_id"]}').json()["status"] == "succeeded"


def test_missing_file(setup, sample):
    client, settings, project = setup
    ids = upload(client, project, sample.read_bytes())
    (settings.data_dir / "media" / ids["video_id"] / "source.media").unlink()
    tick(settings)
    assert "缺失" in client.get(f'/tasks/{ids["task_id"]}').json()["error"]
    assert client.get(f'/videos/{ids["video_id"]}/source').status_code == 404
