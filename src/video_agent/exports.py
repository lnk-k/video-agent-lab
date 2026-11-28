"""Version-confirmed local export queue, processed by the single worker."""
import hashlib
import json
import shutil
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .db import connect
from .media import probe, run
from .plans import EditPlan, validate_plan


def load_plan(db, plan_id, version):
    row = db.execute('''SELECT v.*,p.project_id FROM edit_plan_versions v
        JOIN edit_plans p ON p.id=v.plan_id WHERE plan_id=? AND version=?''', (plan_id,version)).fetchone()
    if row is None:
        raise HTTPException(404, '方案版本不存在')
    plan = EditPlan.model_validate_json(row['content_json'])
    report = validate_plan(db, row['project_id'], plan)
    if not report['valid']:
        raise HTTPException(422, report)
    return plan, json.loads(row['validation_json'])


def export_router(settings):
    router = APIRouter()

    @router.post('/plans/{plan_id}/versions/{version}/confirm')
    def confirm(plan_id: str, version: int):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            load_plan(db, plan_id, version)
            db.execute('INSERT OR IGNORE INTO plan_confirmations(plan_id,version) VALUES (?,?)', (plan_id,version))
            return dict(db.execute('SELECT * FROM plan_confirmations WHERE plan_id=? AND version=?', (plan_id,version)).fetchone())

    @router.post('/plans/{plan_id}/versions/{version}/exports', status_code=202)
    def enqueue(plan_id: str, version: int):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            load_plan(db, plan_id, version)
            if not db.execute('SELECT 1 FROM plan_confirmations WHERE plan_id=? AND version=?', (plan_id,version)).fetchone():
                raise HTTPException(409, '请先审看并确认此具体版本')
            db.execute('INSERT OR IGNORE INTO exports(id,plan_id,version) VALUES (?,?,?)', (uuid4().hex,plan_id,version))
            return dict(db.execute('SELECT * FROM exports WHERE plan_id=? AND version=?', (plan_id,version)).fetchone())

    @router.get('/exports/{export_id}')
    def status(export_id: str):
        with connect(settings) as db:
            row = db.execute('SELECT * FROM exports WHERE id=?', (export_id,)).fetchone()
        if row is None:
            raise HTTPException(404, '导出任务不存在')
        item = dict(row)
        item['result'] = json.loads(item.pop('result_json') or 'null')
        if item['status'] == 'succeeded':
            item['video_url'] = f'/exports/{export_id}/video'
            item['subtitle_url'] = f'/exports/{export_id}/subtitles'
        return item

    @router.post('/exports/{export_id}/retry', status_code=202)
    def retry(export_id: str):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM exports WHERE id=?', (export_id,)).fetchone()
            if row is None:
                raise HTTPException(404, '导出任务不存在')
            if row['status'] != 'failed':
                raise HTTPException(409, '只有失败的导出可以重试')
            db.execute("UPDATE exports SET status='queued',error=NULL,result_json=NULL WHERE id=?", (export_id,))
        return status(export_id)

    @router.post('/exports/{export_id}/cancel')
    def cancel(export_id: str):
        with connect(settings) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status FROM exports WHERE id=?', (export_id,)).fetchone()
            if row is None:
                raise HTTPException(404, '导出任务不存在')
            if row['status'] != 'queued':
                raise HTTPException(409, '仅支持取消排队中的导出任务')
            db.execute("UPDATE exports SET status='failed',error='用户已取消' WHERE id=?", (export_id,))
        return status(export_id)

    def download(export_id, filename, media_type):
        if status(export_id)['status'] != 'succeeded':
            raise HTTPException(409, '导出尚未成功')
        path = settings.data_dir / 'exports' / export_id / filename
        if not path.is_file():
            raise HTTPException(404, '产出文件缺失')
        return FileResponse(path, media_type=media_type, filename=filename)

    @router.get('/exports/{export_id}/video')
    def video(export_id: str):
        return download(export_id, 'video.mp4', 'video/mp4')

    @router.get('/exports/{export_id}/subtitles')
    def subtitles(export_id: str):
        return download(export_id, 'subtitles.srt', 'application/x-subrip')

    return router


def srt_time(ms):
    seconds, milliseconds = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}'


def render(settings, task):
    with connect(settings) as db:
        plan, saved = load_plan(db, task['plan_id'], task['version'])
        sources, subtitles = {}, []
        for clip, snapshot in zip(plan.clips, saved['timeline']):
            row = db.execute('SELECT source_path,sha256 FROM videos WHERE id=?', (clip.video_id,)).fetchone()
            sources[clip.video_id] = (Path(row['source_path']), snapshot['source_sha256'])
            subtitles.append([dict(db.execute('SELECT * FROM segments WHERE id=?', (sid,)).fetchone()) for sid in clip.segment_ids])
    for source, expected in sources.values():
        with source.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != expected:
            raise ValueError('源视频内容已变更，拒绝使用旧方案导出')
        if not probe(source, settings.media_timeout)['has_audio']:
            raise ValueError('源视频音轨缺失')
    root = settings.data_dir / 'exports'
    root.mkdir(exist_ok=True)
    temporary = root / (task['id'] + '.partial')
    destination = root / task['id']
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir()
    try:
        elapsed, cues, paths = 0, [], []
        for index, clip in enumerate(plan.clips):
            path = temporary / f'clip{index:03}.mp4'
            duration = clip.end_ms - clip.start_ms
            run(['ffmpeg','-nostdin','-v','error','-y','-ss',str(clip.start_ms/1000),
                 '-i',str(sources[clip.video_id][0]),'-t',str(duration/1000),
                 '-map','0:v:0','-map','0:a:0','-vf',
                 'scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25',
                 '-af','aresample=48000,apad','-c:v','libx264','-preset','veryfast','-pix_fmt','yuv420p',
                 '-c:a','aac','-ar','48000','-ac','2',str(path)],settings.media_timeout)
            actual = probe(path, settings.media_timeout)['duration_ms']
            if abs(actual-duration) > 80:
                raise ValueError('单段成片时长偏差超过 80ms')
            for segment in subtitles[index]:
                start = elapsed + segment['start_ms'] - clip.start_ms
                end = elapsed + min(segment['end_ms']-clip.start_ms, actual)
                if start >= end:
                    raise ValueError('字幕区间在成片中无有效长度')
                cues.append((start,end,' '.join(segment['text'].split())))
            elapsed += actual
            paths.append(path)
        listing = temporary / 'concat.txt'
        listing.write_text(''.join(f"file '{p.name}'\n" for p in paths))
        output = temporary / 'video.mp4'
        run(['ffmpeg','-nostdin','-v','error','-y','-f','concat','-safe','1','-i',str(listing),
             '-c:v','libx264','-preset','veryfast','-pix_fmt','yuv420p','-c:a','aac',
             '-movflags','+faststart',str(output)],settings.media_timeout)
        info = probe(output, settings.media_timeout)
        if not info['has_audio'] or info['duration_ms'] > plan.max_duration_ms:
            raise ValueError('成片缺少音轨或超过硬时长上限')
        if abs(info['duration_ms']-elapsed) > 80:
            raise ValueError('拼接成片时长偏差超过 80ms')
        if cues[-1][1] > info['duration_ms']:
            raise ValueError('字幕超出成片时长')
        run(['ffmpeg','-nostdin','-v','error','-xerror','-i',str(output),'-f','null','-'],settings.media_timeout)
        (temporary/'subtitles.srt').write_text('\n\n'.join(
            f'{i}\n{srt_time(start)} --> {srt_time(end)}\n{text}' for i,(start,end,text) in enumerate(cues,1))+'\n',encoding='utf-8')
        for path in paths:
            path.unlink()
        listing.unlink()
        # A crash after rename but before DB commit is recoverable by retry.
        if destination.exists():
            shutil.rmtree(destination)
        temporary.rename(destination)
        return {'metadata':info,'subtitle_count':len(cues),'planned_duration_ms':saved['total_duration_ms'],
                'rendered_clips_duration_ms':elapsed,'profile':'640x360-25fps-aac48k-v1'}
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def tick_export(settings):
    with connect(settings) as db:
        db.execute('BEGIN IMMEDIATE')
        task = db.execute("SELECT * FROM exports WHERE status='queued' ORDER BY created_at,rowid LIMIT 1").fetchone()
        if task is None:
            return False
        db.execute("UPDATE exports SET status='running' WHERE id=?", (task['id'],))
    try:
        result = render(settings, task)
        with connect(settings) as db:
            db.execute("UPDATE exports SET status='succeeded',result_json=? WHERE id=?", (json.dumps(result),task['id']))
    except Exception as exc:
        with connect(settings) as db:
            db.execute("UPDATE exports SET status='failed',error=? WHERE id=?", (str(exc)[:2000],task['id']))
    return True
