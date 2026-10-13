"""Derived retrieval units; raw ASR intervals remain unchanged and addressable."""
import hashlib

CHUNK_VERSION = "asr-groups-v1"


def quality_report(segments, duration_ms, gap_threshold_ms=5000):
    """Report uncovered time, not an assertion that speech is missing."""
    cursor, covered, gaps = 0, 0, []
    for segment in segments:
        start, end = segment["start_ms"], segment["end_ms"]
        if start - cursor >= gap_threshold_ms:
            gaps.append({"start_ms": cursor, "end_ms": start, "duration_ms": start-cursor})
        covered += max(0, end - max(cursor, start))
        cursor = max(cursor, end)
    if duration_ms - cursor >= gap_threshold_ms:
        gaps.append({"start_ms": cursor, "end_ms": duration_ms, "duration_ms": duration_ms-cursor})
    return {"segment_count": len(segments), "covered_ms": covered,
            "coverage_ratio": covered / duration_ms if duration_ms else 0,
            "uncovered_intervals": gaps, "needs_review": bool(gaps),
            "note": "未覆盖区间可能是静音、非语音或漏识别；覆盖率不等于识别准确率。"}


def build_chunks(segments, target_ms=15000, max_ms=40000, max_gap_ms=2000):
    """Group complete ASR intervals. Never invent intra-interval timestamps."""
    if not 0 < target_ms <= max_ms or max_gap_ms < 0:
        raise ValueError("无效的切分参数")
    chunks, group = [], []

    def flush():
        if not group:
            return
        ids = [s["id"] for s in group]
        identity = f"{CHUNK_VERSION}:{target_ms}:{max_ms}:{max_gap_ms}:" + ":".join(ids)
        duration = group[-1]["end_ms"] - group[0]["start_ms"]
        chunks.append({"id": "chunk_" + hashlib.sha256(identity.encode()).hexdigest()[:24],
                       "segment_ids": ids, "start_ms": group[0]["start_ms"],
                       "end_ms": group[-1]["end_ms"], "text": " ".join(s["text"] for s in group),
                       "chunk_version": CHUNK_VERSION, "oversized": duration > max_ms})
        group.clear()

    for segment in segments:
        if group and (segment["start_ms"] - group[-1]["end_ms"] > max_gap_ms
                      or segment["end_ms"] - group[0]["start_ms"] > max_ms):
            flush()
        group.append(segment)
        if group[-1]["end_ms"] - group[0]["start_ms"] >= target_ms:
            flush()
    flush()
    return chunks
