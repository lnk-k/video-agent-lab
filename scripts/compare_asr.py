"""Reproduce ASR gap diagnostics without publishing or replacing transcripts."""
import argparse
import json
import time
from pathlib import Path

from faster_whisper import WhisperModel
from faster_whisper.utils import download_model
from video_agent.segments import quality_report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offset-ms", type=int, default=0)
    parser.add_argument("--no-vad", action="store_true")
    parser.add_argument("--no-skip", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("输出已存在，请选择新路径以保留实验结果")
    import wave
    with wave.open(str(args.audio)) as audio:
        duration_ms = round(audio.getnframes() / audio.getframerate() * 1000)
    revision = "536b0662742c02347bc0e980a01041f333bce120"
    model = WhisperModel(download_model("small", cache_dir="data/models", revision=revision),
                         device="cpu", compute_type="int8", cpu_threads=4)
    options = {"language": "zh", "beam_size": 5, "vad_filter": not args.no_vad,
               "condition_on_previous_text": False, "initial_prompt": "以下是普通话访谈，请使用简体中文。"}
    if args.no_skip:
        options.update(no_speech_threshold=None, log_prob_threshold=None)
    start = time.monotonic()
    segments, _ = model.transcribe(str(args.audio), **options)
    rows = [{"start_ms": round(s.start*1000), "end_ms": round(s.end*1000), "text": s.text,
             "no_speech_prob": s.no_speech_prob, "avg_logprob": s.avg_logprob} for s in segments]
    report = quality_report(rows, duration_ms)
    for row in rows:
        row["start_ms"] += args.offset_ms
        row["end_ms"] += args.offset_ms
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as out:
        json.dump({"model": "small", "revision": revision, "options": options,
                   "offset_ms": args.offset_ms, "quality_local_timeline": report,
                   "elapsed_seconds": time.monotonic()-start, "segments": rows}, out, ensure_ascii=False, indent=2)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
