import json
import math
import subprocess
from fractions import Fraction


class MediaError(Exception):
    pass


def run(command, timeout):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True).stdout
    except FileNotFoundError as exc:
        raise MediaError(f"未找到工具：{command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"媒体处理超时（{timeout} 秒）") from exc
    except subprocess.CalledProcessError as exc:
        raise MediaError(f"媒体处理失败：{exc.stderr[-1500:]}") from exc


def probe(path, timeout):
    if not path.is_file():
        raise MediaError("源视频文件缺失")
    raw = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], timeout))
    streams = raw.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise MediaError("文件不包含有效视频轨道")
    duration = float(raw.get("format", {}).get("duration", video.get("duration", "0")))
    if not math.isfinite(duration) or duration <= 0:
        raise MediaError("无法确定有效的视频时长")
    rate = video.get("avg_frame_rate", "0/1")
    try:
        fps = float(Fraction(rate))
    except (ValueError, ZeroDivisionError):
        fps = None
    return {"duration_ms": round(duration * 1000), "width": video["width"], "height": video["height"],
            "fps": fps, "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


def extract_audio(source, destination, timeout):
    temporary = destination.with_suffix(".partial.wav")
    try:
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
             "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(temporary)], timeout)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
