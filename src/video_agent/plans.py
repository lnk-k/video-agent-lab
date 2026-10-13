"""Immutable manual edit plans. Validation does not establish semantic quality."""
import json
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .db import connect


class Clip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_id: str = Field(min_length=1, max_length=64)
    transcript_id: str = Field(min_length=1, max_length=64)
    segment_ids: list[str] = Field(min_length=1, max_length=500)
    start_ms: int = Field(strict=True, ge=0)
    end_ms: int = Field(strict=True, gt=0)


class EditPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200, pattern=r"\S")
    target_duration_ms: int = Field(strict=True, gt=0, le=3600000)
    max_duration_ms: int = Field(strict=True, gt=0, le=3600000)
    clips: list[Clip] = Field(min_length=1, max_length=100)


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(strict=True, ge=1)
    plan: EditPlan


class LockRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    base_version: int = Field(strict=True,ge=1)
    locked_indices: list[StrictInt] = Field(max_length=100)


def get_locks(db, plan_id, version):
    return [r[0] for r in db.execute('SELECT clip_index FROM plan_locks WHERE plan_id=? AND version=? ORDER BY clip_index',(plan_id,version))]


def copy_locks(db, plan_id, version, indices):
    db.executemany('INSERT INTO plan_locks VALUES (?,?,?)',[(plan_id,version,i) for i in indices])


def check_locked(before, after, indices):
    for i in indices:
        if i >= len(after.clips) or before.clips[i] != after.clips[i]:
            raise ValueError(f'第 {i+1} 段已锁定：不可删除、替换、移动或修改源区间及引用')


def edit_base(db, project_id, plan_id, version):
    row = db.execute('''SELECT v.* FROM edit_plan_versions v JOIN edit_plans p ON p.id=v.plan_id
        WHERE p.id=? AND p.project_id=? ORDER BY v.version DESC LIMIT 1''',(plan_id,project_id)).fetchone()
    if row is None:
        raise HTTPException(404,'基准方案不存在或不属于当前项目')
    if row['version'] != version:
        raise HTTPException(409,'基准版本已过期，请读取最新版本再修改')
    return EditPlan.model_validate_json(row['content_json']),get_locks(db,plan_id,version)


def validate_plan(db, project_id, plan):
    errors, warnings, timeline = [], [], []

    def issue(bucket, code, message, clip=None):
        bucket.append({"code": code, "message": message, "clip_index": clip})

    if plan.target_duration_ms > plan.max_duration_ms:
        issue(errors, "target_over_limit", "目标时长不能超过硬上限")
    cursor = 0
    for index, clip in enumerate(plan.clips):
        duration = clip.end_ms - clip.start_ms
        if duration <= 0:
            issue(errors, "invalid_range", "结束时间必须晚于开始时间", index)
        entry = {"clip_index": index, "video_id": clip.video_id,
                 "transcript_id": clip.transcript_id, "segment_ids": clip.segment_ids,
                 "source_start_ms": clip.start_ms, "source_end_ms": clip.end_ms,
                 "timeline_start_ms": cursor, "timeline_end_ms": cursor + max(0, duration)}
        cursor += max(0, duration)
        timeline.append(entry)
        video = db.execute("SELECT * FROM videos WHERE id=? AND project_id=?",
                           (clip.video_id, project_id)).fetchone()
        if video is None:
            issue(errors, "video_not_in_project", "素材不存在或不属于当前项目", index)
            continue
        if not Path(video["source_path"]).is_file():
            issue(errors, "source_missing", "源视频文件缺失", index)
        metadata = json.loads(video["metadata_json"] or '{}')
        if not metadata.get('duration_ms') or not metadata.get('has_audio'):
            issue(errors, "media_not_ready", "素材尚无有效时长或音轨", index)
        elif clip.end_ms > metadata['duration_ms']:
            issue(errors, "outside_video", "裁剪范围超出源视频", index)
        transcript = db.execute("SELECT * FROM transcripts WHERE id=? AND video_id=?",
                                (clip.transcript_id, clip.video_id)).fetchone()
        if transcript is None:
            issue(errors, "transcript_mismatch", "转录不存在或与素材不对应", index)
            continue
        entry.update(transcript_version=transcript['version'], source_sha256=video['sha256'])
        if clip.transcript_id != video['active_transcript_id']:
            issue(warnings, "historical_transcript", "引用历史转录版本，未自动替换为最新版本", index)
        segments = db.execute("SELECT * FROM segments WHERE transcript_id=? ORDER BY ordinal",
                              (clip.transcript_id,)).fetchall()
        by_id = {s['id']: s for s in segments}
        if len(set(clip.segment_ids)) != len(clip.segment_ids) or any(s not in by_id for s in clip.segment_ids):
            issue(errors, "invalid_segment_reference", "片段编号重复或不属于指定转录", index)
            continue
        chosen = [by_id[s] for s in clip.segment_ids]
        expected = [s['id'] for s in segments if chosen[0]['ordinal'] <= s['ordinal'] <= chosen[-1]['ordinal']]
        if expected != clip.segment_ids:
            issue(errors, "noncontiguous_segments", "每个裁片必须按原顺序引用连续片段；跳剪请拆成多个裁片", index)
        if clip.start_ms != chosen[0]['start_ms'] or clip.end_ms != chosen[-1]['end_ms']:
            issue(errors, "boundary_mismatch", "裁剪边界必须与首尾引用片段的边界一致", index)
        entry['text'] = ' '.join(s['text'] for s in chosen)
        if any(b['start_ms'] - a['end_ms'] > 2000 for a, b in zip(chosen, chosen[1:])):
            issue(warnings, "untranscribed_gap", "裁片跨越超过 2 秒的未转录区间，请复核原视频", index)
        for previous_index, previous in enumerate(plan.clips[:index]):
            if (previous.video_id == clip.video_id and
                    max(previous.start_ms, clip.start_ms) < min(previous.end_ms, clip.end_ms)):
                issue(warnings, "source_overlap", f"与第 {previous_index + 1} 个裁片使用重复或重叠的源区间", index)
    if cursor > plan.max_duration_ms:
        issue(errors, "duration_over_limit", "方案总时长超过硬上限")
    if cursor != plan.target_duration_ms:
        issue(warnings, "target_duration_difference", "方案时长与软目标不同")
    return {"valid": not errors, "validator_version": "edit-plan-v1", "errors": errors,
            "warnings": warnings, "total_duration_ms": cursor,
            "target_delta_ms": cursor - plan.target_duration_ms, "timeline": timeline,
            "note": "仅校验方案与现有元数据；不证明句意完整、内容准确或成片帧级时长合格"}


def plan_router(settings):
    router = APIRouter()

    def project_exists(db, project_id):
        if not db.execute('SELECT 1 FROM projects WHERE id=?', (project_id,)).fetchone():
            raise HTTPException(404, '项目不存在')

    def read_version(db, plan_id, version=None):
        owner = db.execute('SELECT project_id FROM edit_plans WHERE id=?', (plan_id,)).fetchone()
        if owner is None:
            raise HTTPException(404, '剪辑方案不存在')
        if version is None:
            row = db.execute('SELECT * FROM edit_plan_versions WHERE plan_id=? ORDER BY version DESC LIMIT 1', (plan_id,)).fetchone()
        else:
            row = db.execute('SELECT * FROM edit_plan_versions WHERE plan_id=? AND version=?', (plan_id, version)).fetchone()
        if row is None:
            raise HTTPException(404, '方案版本不存在')
        plan = EditPlan.model_validate_json(row['content_json'])
        return {"plan_id": plan_id, "project_id": owner['project_id'], "version": row['version'],
                "locked_indices": get_locks(db,plan_id,row['version']),
                "created_at": row['created_at'], "plan": plan.model_dump(),
                "saved_validation": json.loads(row['validation_json']),
                "current_validation": validate_plan(db, owner['project_id'], plan)}

    def save(db, project_id, plan_id, version, plan):
        report = validate_plan(db, project_id, plan)
        if not report['valid']:
            raise HTTPException(422, detail=report)
        db.execute('INSERT INTO edit_plan_versions(plan_id,version,content_json,validation_json) VALUES (?,?,?,?)',
                   (plan_id, version, plan.model_dump_json(), json.dumps(report, ensure_ascii=False)))
        return read_version(db, plan_id, version)

    @router.post('/projects/{project_id}/plans/validate')
    def validate(project_id: str, body: EditPlan):
        with connect(settings) as db:
            project_exists(db, project_id)
            return validate_plan(db, project_id, body)

    @router.post('/projects/{project_id}/plans', status_code=201)
    def create(project_id: str, body: EditPlan):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            project_exists(db, project_id)
            plan_id = uuid4().hex
            db.execute('INSERT INTO edit_plans(id,project_id) VALUES (?,?)', (plan_id, project_id))
            return save(db, project_id, plan_id, 1, body)

    @router.get('/projects/{project_id}/plans')
    def listing(project_id: str):
        with connect(settings) as db:
            project_exists(db, project_id)
            return [dict(r) for r in db.execute('''SELECT p.id AS plan_id, p.created_at, v.version AS latest_version,
                json_extract(v.content_json,'$.title') AS title
                FROM edit_plans p JOIN edit_plan_versions v ON v.plan_id=p.id
                WHERE p.project_id=? AND v.version=(SELECT MAX(v2.version) FROM edit_plan_versions v2 WHERE v2.plan_id=p.id)
                ORDER BY p.created_at,p.id''', (project_id,))]

    @router.get('/plans/{plan_id}')
    def latest(plan_id: str):
        with connect(settings) as db:
            return read_version(db, plan_id)

    @router.get('/plans/{plan_id}/versions/{version}')
    def history(plan_id: str, version: int):
        with connect(settings) as db:
            return read_version(db, plan_id, version)

    @router.post('/plans/{plan_id}/versions', status_code=201)
    def revise(plan_id: str, body: Revision):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            previous = read_version(db, plan_id)
            if body.base_version != previous['version']:
                raise HTTPException(409, '基准版本已过期，请读取最新版本再修改')
            try:
                check_locked(EditPlan.model_validate(previous['plan']),body.plan,previous['locked_indices'])
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from exc
            save(db, previous['project_id'], plan_id, body.base_version + 1, body.plan)
            copy_locks(db,plan_id,body.base_version+1,previous['locked_indices'])
            return read_version(db,plan_id)

    @router.post('/plans/{plan_id}/locks',status_code=201)
    def set_locks(plan_id: str, body: LockRequest):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            previous = read_version(db,plan_id)
            if body.base_version != previous['version']:
                raise HTTPException(409,'基准版本已过期')
            plan = EditPlan.model_validate(previous['plan'])
            if len(set(body.locked_indices)) != len(body.locked_indices) or any(i<0 or i>=len(plan.clips) for i in body.locked_indices):
                raise HTTPException(422,'锁定序号必须唯一且在裁片范围内（从 0 开始）')
            save(db,previous['project_id'],plan_id,body.base_version+1,plan)
            copy_locks(db,plan_id,body.base_version+1,body.locked_indices)
            return read_version(db,plan_id)

    @router.get('/plans/{plan_id}/diff')
    def diff(plan_id: str, from_version: int, to_version: int):
        with connect(settings) as db:
            old,new = read_version(db,plan_id,from_version),read_version(db,plan_id,to_version)
        a,b = old['plan'],new['plan']
        changes = []
        for i in range(max(len(a['clips']),len(b['clips']))):
            before = a['clips'][i] if i<len(a['clips']) else None
            after = b['clips'][i] if i<len(b['clips']) else None
            if before != after:
                changes.append({'clip_index':i,'before':before,'after':after})
        return {'plan_id':plan_id,'from_version':from_version,'to_version':to_version,'clip_changes':changes,
                'metadata_changes':{k:{'before':a[k],'after':b[k]} for k in ('title','target_duration_ms','max_duration_ms') if a[k]!=b[k]},
                'locks':{'before':old['locked_indices'],'after':new['locked_indices']}}

    return router
