"""Read-only context for reviewing candidate cuts; no semantic pass/fail claim."""
from .plans import validate_plan


def inspect_boundaries(db, project_id, plan):
    report = validate_plan(db, project_id, plan)
    result = {'validation': report, 'boundaries': [],
              'duration_budget': {
                  'total_duration_ms': report['total_duration_ms'],
                  'target_duration_ms': plan.target_duration_ms,
                  'max_duration_ms': plan.max_duration_ms,
                  'remaining_hard_budget_ms': plan.max_duration_ms-report['total_duration_ms'],
                  'target_is_soft': True,
                  'note': '软目标差值不是必须补足的缺口；仅在内容需要时补充，新增时长不得超过剩余硬预算。'},
              'note': '相邻原文仅供核对；ASR 边界不等于句子边界。补长须同时检查硬上限和锁定，不能自动认定语义完整。'}
    if not report['valid']:
        return result
    for index, clip in enumerate(plan.clips):
        rows = [dict(r) for r in db.execute(
            'SELECT id,ordinal,start_ms,end_ms,text FROM segments WHERE transcript_id=? ORDER BY ordinal',
            (clip.transcript_id,))]
        positions = {r['id']: i for i, r in enumerate(rows)}
        first, last = positions[clip.segment_ids[0]], positions[clip.segment_ids[-1]]
        before = rows[first-1] if first else None
        after = rows[last+1] if last+1 < len(rows) else None
        extension = after['end_ms']-clip.end_ms if after else None
        result['boundaries'].append({
            'clip_index': index, 'video_id': clip.video_id, 'transcript_id': clip.transcript_id,
            'before': before, 'first': rows[first], 'last': rows[last], 'after': after,
            'total_if_extend_to_next_end_ms': report['total_duration_ms']+extension if after else None,
            'extension_within_max': report['total_duration_ms']+extension <= plan.max_duration_ms if after else None,
        })
    return result
