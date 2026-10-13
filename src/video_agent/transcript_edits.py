"""Append-only text corrections. Source timing and historical references are immutable."""
import json
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .db import connect
from .segments import quality_report


class TextChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    segment_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=10000, pattern=r'\S')


class TranscriptRevision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    base_transcript_id: str = Field(min_length=1)
    changes: list[TextChange] = Field(min_length=1, max_length=1000)
    reason: str = Field(min_length=1, max_length=500, pattern=r'\S')


def read_version(db, video_id, version):
    row = db.execute('SELECT * FROM transcripts WHERE video_id=? AND version=?',
                     (video_id, version)).fetchone()
    if not row:
        raise HTTPException(404, '转录版本不存在')
    result = dict(row)
    result['config'] = json.loads(result.pop('config_json'))
    result['segments'] = [dict(s) for s in db.execute(
        'SELECT * FROM segments WHERE transcript_id=? ORDER BY ordinal', (row['id'],))]
    video = db.execute('SELECT metadata_json FROM videos WHERE id=?', (video_id,)).fetchone()
    result['quality'] = quality_report(result['segments'], json.loads(video['metadata_json'])['duration_ms'])
    return result


def transcript_edit_router(settings):
    router = APIRouter()

    @router.get('/videos/{video_id}/transcripts')
    def history(video_id: str):
        with connect(settings) as db:
            video = db.execute('SELECT active_transcript_id FROM videos WHERE id=?', (video_id,)).fetchone()
            if not video:
                raise HTTPException(404, '素材不存在')
            return [{'id': r['id'], 'version': r['version'], 'created_at': r['created_at'],
                     'active': r['id'] == video['active_transcript_id'],
                     'correction': json.loads(r['config_json']).get('correction')}
                    for r in db.execute('SELECT * FROM transcripts WHERE video_id=? ORDER BY version DESC', (video_id,))]

    @router.get('/videos/{video_id}/transcripts/{version}')
    def historical(video_id: str, version: int):
        with connect(settings) as db:
            return read_version(db, video_id, version)

    @router.post('/videos/{video_id}/transcript/revisions', status_code=201)
    def revise(video_id: str, body: TranscriptRevision):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            video = db.execute('SELECT * FROM videos WHERE id=?', (video_id,)).fetchone()
            if not video:
                raise HTTPException(404, '素材不存在')
            if video['active_transcript_id'] != body.base_transcript_id:
                raise HTTPException(409, '转录已更新，请重新读取最新版本再修改')
            if db.execute("SELECT 1 FROM tasks WHERE video_id=? AND status IN ('queued','running')", (video_id,)).fetchone():
                raise HTTPException(409, '素材正在处理，请等待完成后修改')
            base = db.execute('SELECT * FROM transcripts WHERE id=?', (body.base_transcript_id,)).fetchone()
            rows = [dict(r) for r in db.execute('SELECT * FROM segments WHERE transcript_id=? ORDER BY ordinal', (base['id'],))]
            changes = {c.segment_id: c.text.strip() for c in body.changes}
            if len(changes) != len(body.changes) or not set(changes) <= {r['id'] for r in rows}:
                raise HTTPException(422, '片段重复或不属于当前转录')
            audit = [{'segment_id': r['id'], 'before': r['text'], 'after': changes[r['id']]}
                     for r in rows if r['id'] in changes and r['text'] != changes[r['id']]]
            if not audit:
                raise HTTPException(422, '文字未发生变化')
            config = json.loads(base['config_json'])
            config['correction'] = {'kind': 'text_edit', 'base_transcript_id': base['id'],
                                    'reason': body.reason.strip(), 'changes': audit}
            identifier = uuid4().hex
            version = db.execute('SELECT MAX(version)+1 FROM transcripts WHERE video_id=?', (video_id,)).fetchone()[0]
            # Preserve the ASR config key: a normal "transcribe" must not erase reviewed text.
            # Explicit force transcription still creates a new ASR version.
            db.execute('INSERT INTO transcripts(id,video_id,version,config_key,config_json) VALUES (?,?,?,?,?)',
                       (identifier, video_id, version, base['config_key'], json.dumps(config, ensure_ascii=False)))
            db.executemany('INSERT INTO segments(id,transcript_id,ordinal,start_ms,end_ms,text) VALUES (?,?,?,?,?,?)',
                           [(uuid4().hex, identifier, r['ordinal'], r['start_ms'], r['end_ms'],
                             changes.get(r['id'], r['text'])) for r in rows])
            db.execute('UPDATE videos SET active_transcript_id=? WHERE id=?', (identifier, video_id))
            return read_version(db, video_id, version)

    return router
