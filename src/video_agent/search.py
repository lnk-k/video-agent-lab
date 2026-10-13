"""Chinese keyword baseline. Scores are token coverage, not probabilities."""
import re
from itertools import groupby
import jieba
from opencc import OpenCC

_NORMALIZE = OpenCC("t2s")
from .db import connect
from .segments import build_chunks

STOP_WORDS = set("的 了 呢 吗 是 在 和 与 我 你 请 找 找到 搜索 片段 视频 内容 介绍 关于 什么 如何 为什么 一下 有 哪些 帮 帮我 一段".split())


def terms(text):
    return {word for word in jieba.cut(_NORMALIZE.convert(text.lower())) if re.search(r"[\w]", word) and word not in STOP_WORDS}


def candidates(settings, project_id, unit="segment"):
    with connect(settings) as db:
        rows = db.execute("""SELECT s.*, t.video_id, t.version AS transcript_version, v.original_name
        FROM videos v JOIN transcripts t ON t.id=v.active_transcript_id
        JOIN segments s ON s.transcript_id=t.id WHERE v.project_id=?
        ORDER BY t.id,s.ordinal""", (project_id,)).fetchall()
    if unit == "chunk":
        derived = []
        for transcript_id, members in groupby(rows, key=lambda r: r["transcript_id"]):
            members = list(members)
            for chunk in build_chunks(members):
                chunk.update({"transcript_id": transcript_id, "video_id": members[0]["video_id"],
                              "transcript_version": members[0]["transcript_version"],
                              "original_name": members[0]["original_name"]})
                derived.append(chunk)
        rows = derived
    return [dict(row) for row in rows]


def search(settings, project_id, query, limit, unit="segment"):
    return search_rows(candidates(settings, project_id, unit), query, limit)


def search_rows(rows, query, limit):
    """Shared ranker for live candidates and explicit frozen evaluation snapshots."""
    tokens = terms(query)
    if not tokens:
        return []
    matches = []
    for row in rows:
        matched = tokens & terms(row["text"])
        if not matched:
            continue
        item = dict(row)
        item["score"] = len(matched) / len(tokens)
        item["matched_terms"] = sorted(matched)
        item["preview_url"] = f'/videos/{item["video_id"]}/source#t={item["start_ms"]/1000},{item["end_ms"]/1000}'
        matches.append(item)
    return sorted(matches, key=lambda x: (-x["score"], x["video_id"], x["start_ms"]))[:limit]
