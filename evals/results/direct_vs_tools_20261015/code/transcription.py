"""Local ASR in a killable subprocess; validated, versioned transcript publication."""
import hashlib
import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from .db import connect


def asr_config(settings):
    return {"engine": "faster-whisper", "engine_version": importlib.metadata.version("faster-whisper"),
            "model": settings.asr_model, "revision": settings.asr_revision, "language": "zh", "device": "cpu", "compute_type": "int8",
            "beam_size": 5, "vad_filter": True, "condition_on_previous_text": False,
            "initial_prompt": "以下是普通话访谈，请使用简体中文。", "segment_schema": 1}


def config_key(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate_segments(segments, duration_ms):
    result, previous_end = [], 0
    for segment in segments:
        start, end, text = segment["start_ms"], segment["end_ms"], segment["text"].strip()
        if type(start) is not int or type(end) is not int:
            raise ValueError("转录时间必须为整数毫秒")
        if not 0 <= start < end <= duration_ms or start < previous_end:
            raise ValueError("转录区间越界、重叠或顺序错误")
        if not text:
            continue
        result.append({"start_ms": start, "end_ms": end, "text": text})
        previous_end = end
    if not result:
        raise ValueError("未识别到有效语音，不能建立检索索引")
    return result


def transcribe(settings, video, task):
    config = json.loads(task["params_json"])
    audio = Path(video["audio_path"] or "")
    if not audio.is_file():
        raise ValueError("预处理音频缺失，请重新进行素材预处理")
    output = audio.parent / f'{task["id"]}.transcript.json'
    try:
        subprocess.run([sys.executable, "-m", "video_agent.transcription", str(audio), str(output),
                        json.dumps(config, ensure_ascii=False), str(settings.data_dir / "models")],
                       capture_output=True, text=True, check=True, timeout=settings.asr_timeout)
        segments = json.loads(output.read_text())
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"语音转录超时（{settings.asr_timeout} 秒），可重试") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"本地转录失败：{exc.stderr[-1500:]}") from exc
    finally:
        output.unlink(missing_ok=True)
    duration = json.loads(video["metadata_json"])["duration_ms"]
    segments = validate_segments(segments, duration)
    with connect(settings) as db:
        version = db.execute("SELECT COALESCE(MAX(version),0)+1 FROM transcripts WHERE video_id=?", (video["id"],)).fetchone()[0]
        transcript_id = uuid4().hex
        db.execute("INSERT INTO transcripts(id,video_id,version,config_key,config_json) VALUES (?,?,?,?,?)",
                   (transcript_id, video["id"], version, config_key(config), task["params_json"]))
        db.executemany("INSERT INTO segments(id,transcript_id,ordinal,start_ms,end_ms,text) VALUES (?,?,?,?,?,?)",
                       [(uuid4().hex, transcript_id, i, s["start_ms"], s["end_ms"], s["text"]) for i, s in enumerate(segments)])
        db.execute("UPDATE videos SET status='ready', active_transcript_id=? WHERE id=?", (transcript_id, video["id"]))
        db.execute("UPDATE tasks SET status='succeeded',stage='complete',progress=100,updated_at=CURRENT_TIMESTAMP WHERE id=?", (task["id"],))


def main():
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model
    audio, output, raw_config, model_dir = sys.argv[1:]
    config = json.loads(raw_config)
    model_path = download_model(config["model"], cache_dir=model_dir, revision=config["revision"])
    model = WhisperModel(model_path, device="cpu", compute_type="int8", cpu_threads=4)
    segments, _ = model.transcribe(audio, language=config["language"], beam_size=config["beam_size"],
        vad_filter=config["vad_filter"], condition_on_previous_text=config["condition_on_previous_text"],
        initial_prompt=config["initial_prompt"])
    result = [{"start_ms": round(s.start * 1000), "end_ms": round(s.end * 1000), "text": s.text.strip()} for s in segments]
    Path(output).write_text(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
