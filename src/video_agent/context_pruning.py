"""Context engineering for bounded agent loops: read-only tool memoization, cross-turn dedup & pruning."""
import json

READONLY_CACHEABLE_TOOLS = frozenset(
    {"search_segments", "get_segment_context", "get_segments_context", "get_video_metadata"}
)


def tool_cache_key(name, args_dict):
    """Canonical cache key for read-only tools; returns None if not cacheable."""
    if name not in READONLY_CACHEABLE_TOOLS or not isinstance(args_dict, dict):
        return None
    normalized = dict(args_dict)
    if name == "get_segments_context" and isinstance(normalized.get("segment_ids"), list):
        normalized["segment_ids"] = sorted(set(normalized["segment_ids"]))
    if name == "search_segments" and isinstance(normalized.get("query"), str):
        normalized["query"] = " ".join(normalized["query"].split())
    return (name, json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def cached_tool_stub(name, cached_result):
    """Compact stub returned to the model when a read-only tool call repeats within one run."""
    ids = []
    if isinstance(cached_result, list):
        for item in cached_result:
            if not isinstance(item, dict):
                continue
            if "segment_ids" in item and isinstance(item["segment_ids"], list):
                ids.extend(item["segment_ids"])
            elif "id" in item:
                ids.append(item["id"])
    return {
        "cached": True,
        "tool": name,
        "count": len(cached_result) if isinstance(cached_result, list) else 1,
        "segment_ids": list(dict.fromkeys(ids))[:24],
        "note": "相同参数的只读查询已在前序轮次返回，请直接复用已获取的 segment_ids 与原文，勿重复调用。",
    }


def _clip_text(value, max_chars):
    if not isinstance(value, str) or len(value) <= max_chars:
        return value
    return value[:max_chars] + "…"


def _compact_list_result(data, seen_ids, max_text_chars):
    """Compress an older list-shaped tool output (search chunks or context segments) with cross-turn dedup."""
    grouped = {}
    deduped_count = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        rid = item.get("id")
        if rid and rid in seen_ids:
            deduped_count += 1
            continue
        if rid:
            seen_ids.add(rid)
        group_key = (item.get("video_id", ""), item.get("transcript_id", ""))
        row = {}
        if "segment_ids" in item:
            row["sids"] = item["segment_ids"]
        elif rid:
            row["id"] = rid
        if "start_ms" in item and "end_ms" in item:
            row["t"] = [item["start_ms"], item["end_ms"]]
        if "text" in item:
            row["txt"] = _clip_text(item["text"], max_text_chars)
        grouped.setdefault(group_key, []).append(row)

    groups = []
    for (vid, tid), items in grouped.items():
        g = {"items": items}
        if vid:
            g["vid"] = vid
        if tid:
            g["tid"] = tid
        groups.append(g)
    payload = {"pruned": True, "groups": groups}
    if deduped_count:
        payload["deduped"] = deduped_count
    return payload


def _compact_tool_json(raw_content, seen_ids, max_text_chars=18):
    """Shrink an older tool message while preserving all IDs, timestamps, and validation errors."""
    if not isinstance(raw_content, str) or len(raw_content) <= 180:
        return raw_content
    try:
        data = json.loads(raw_content)
    except (ValueError, TypeError):
        return _clip_text(raw_content, 180)

    if isinstance(data, list):
        compact = _compact_list_result(data, seen_ids, max_text_chars)
        encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
        return encoded if len(encoded) < len(raw_content) else raw_content

    if isinstance(data, dict):
        if data.get("cached"):
            return raw_content
        if "boundaries" in data and "validation" in data:
            boundaries = []
            for b in data.get("boundaries") or []:
                entry = {"i": b.get("clip_index"), "vid": b.get("video_id")}
                for side in ("before", "first", "last", "after"):
                    node = b.get(side)
                    if isinstance(node, dict):
                        entry[side] = {
                            "id": node.get("id"),
                            "t": [node.get("start_ms"), node.get("end_ms")],
                            "txt": _clip_text(node.get("text"), max_text_chars),
                        }
                entry["ok_ext"] = b.get("extension_within_max")
                boundaries.append(entry)
            compact = {
                "pruned": True,
                "valid": data["validation"].get("valid"),
                "ms": data["validation"].get("total_duration_ms"),
                "errors": data["validation"].get("errors"),
                "boundaries": boundaries,
            }
            encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
            return encoded if len(encoded) < len(raw_content) else raw_content
        if "errors" in data and "timeline" in data:
            compact = {
                "pruned": True,
                "valid": data.get("valid"),
                "total_duration_ms": data.get("total_duration_ms"),
                "errors": data.get("errors"),
                "warnings": data.get("warnings"),
            }
            encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
            return encoded if len(encoded) < len(raw_content) else raw_content
    return raw_content


def prune_messages(messages, keep_recent_tool_rounds=1, max_text_chars=18):
    """Return a non-mutating pruned copy of messages for LLM completion calls.

    Keeps system/user prompts and the most recent `keep_recent_tool_rounds` tool-call rounds intact,
    while compressing older tool outputs into deduplicated, video-grouped ID/timestamp skeletons.
    """
    tool_round_ids = []
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            ids = {t.get("id") for t in msg["tool_calls"] if isinstance(t, dict) and t.get("id")}
            if ids:
                tool_round_ids.append(ids)

    if keep_recent_tool_rounds <= 0:
        fresh_ids = set()
    else:
        fresh_ids = set().union(*tool_round_ids[-keep_recent_tool_rounds:]) if tool_round_ids else set()

    # Collect IDs already present verbatim in the recent (unpruned) tool rounds so older rounds
    # can safely omit duplicate chunks/segments.
    seen_ids = set()
    for msg in messages:
        if msg.get("role") == "tool" and msg.get("tool_call_id") in fresh_ids:
            try:
                parsed = json.loads(msg.get("content", ""))
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict) and item.get("id"):
                        seen_ids.add(item["id"])

    pruned = []
    for msg in messages:
        if msg.get("role") == "tool" and msg.get("tool_call_id") not in fresh_ids:
            new_msg = dict(msg)
            new_msg["content"] = _compact_tool_json(
                msg.get("content", ""), seen_ids=seen_ids, max_text_chars=max_text_chars
            )
            pruned.append(new_msg)
        else:
            pruned.append(msg)
    return pruned
