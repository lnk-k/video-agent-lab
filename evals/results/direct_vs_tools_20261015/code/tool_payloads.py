"""Compact model-facing data while retaining full tool events for auditing."""
import json


def serialize_tool_result(name, result):
    return json.dumps(model_payload(name, result), ensure_ascii=False, separators=(',', ':'))


def model_payload(name, result):
    if name == 'search_segments' and isinstance(result, list):
        # Playback URLs are for the UI; IDs and source ranges remain available.
        return [{k: v for k, v in row.items() if k != 'preview_url'} for row in result]
    if name == 'inspect_plan_boundaries' and isinstance(result, dict) and 'validation' in result:
        # Candidate clips are already in the assistant's tool call. Boundary text,
        # IDs and budgets stay intact; avoid repeating the entire source timeline.
        return {**result, 'validation': {
            k: v for k, v in result['validation'].items() if k != 'timeline'
        }}
    return result
