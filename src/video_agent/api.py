import hashlib
import json
import shutil
from pathlib import Path
from contextlib import asynccontextmanager
from uuid import uuid4
from typing import Literal

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings
from .db import connect, initialize
from .transcription import asr_config, config_key
from .search import search
from .segments import build_chunks, quality_report
from .semantic import semantic_search, SemanticUnavailable
from .hybrid import bm25_search, hybrid_search
from .rerank import RerankUnavailable
from .plans import plan_router
from .exports import export_router
from .agent import agent_router
from .transcript_edits import transcript_edit_router


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=500, pattern=r"\S")
    limit: int = Field(default=5, ge=1, le=20)
    unit: Literal["segment", "chunk"] = "segment"
    method: Literal["keyword", "bm25", "semantic", "hybrid", "hybrid_rerank"] = "keyword"


class TranscribeInput(BaseModel):
    force: bool = False


def create_app(settings=None):
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        initialize(settings)
        yield

    app = FastAPI(title="视频粗剪 Agent · 素材预处理", lifespan=lifespan)
    app.include_router(plan_router(settings))
    app.include_router(export_router(settings))
    app.include_router(agent_router(settings))
    app.include_router(transcript_edit_router(settings))
    ui_dir = Path(__file__).parent / 'ui'
    app.mount('/ui',StaticFiles(directory=ui_dir),name='ui')

    @app.get('/',include_in_schema=False)
    def workspace():
        return FileResponse(ui_dir/'index.html',headers={'Cache-Control':'no-cache'})

    @app.get('/projects/{project_id}/activity')
    def activity(project_id: str):
        get_row('projects',project_id)
        with connect(settings) as db:
            media = [dict(r) for r in db.execute('''SELECT t.id,t.status,t.error,t.kind,t.created_at,v.original_name AS label
                FROM tasks t JOIN videos v ON v.id=t.video_id WHERE v.project_id=? ORDER BY t.created_at DESC,t.rowid DESC LIMIT 30''',(project_id,))]
            agents = [dict(r) for r in db.execute('''SELECT id,status,error,created_at FROM agent_runs
                WHERE project_id=? ORDER BY created_at DESC,rowid DESC LIMIT 30''',(project_id,))]
            exports = [dict(r) for r in db.execute('''SELECT e.id,e.status,e.error,e.created_at,e.plan_id,e.version
                FROM exports e JOIN edit_plans p ON p.id=e.plan_id WHERE p.project_id=? ORDER BY e.created_at DESC,e.rowid DESC LIMIT 30''',(project_id,))]
        return {'media':media,'agents':agents,'exports':exports}

    def get_row(table, identifier):
        # table 仅来自路由内部固定常量。
        with connect(settings) as db:
            row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise HTTPException(404, "记录不存在")
        return dict(row)

    def public_video(row):
        item = dict(row)
        item.pop("source_path", None)
        item.pop("audio_path", None)
        metadata = item.pop("metadata_json")
        item["metadata"] = json.loads(metadata) if metadata else None
        item["preview_url"] = f'/videos/{item["id"]}/source'
        return item

    @app.get("/health")
    def health():
        with connect(settings) as db:
            db.execute("SELECT 1")
        binaries = {name: bool(shutil.which(name)) for name in ("ffmpeg", "ffprobe")}
        return {"status": "ok" if all(binaries.values()) else "degraded", "tools": binaries}

    @app.post("/projects", status_code=201)
    def create_project(body: ProjectInput):
        identifier = uuid4().hex
        with connect(settings) as db:
            db.execute("INSERT INTO projects(id,name) VALUES (?,?)", (identifier, body.name))
        return get_row("projects", identifier)

    @app.get("/projects")
    def projects():
        with connect(settings) as db:
            return [dict(row) for row in db.execute("SELECT * FROM projects ORDER BY created_at")]

    @app.post("/projects/{project_id}/videos", status_code=202)
    def upload(project_id: str, file: UploadFile):
        get_row("projects", project_id)
        video_id, task_id = uuid4().hex, uuid4().hex
        directory = settings.data_dir / "media" / video_id
        directory.mkdir()
        temporary = directory / "upload.part"
        source = directory / "source.media"
        digest, size = hashlib.sha256(), 0
        try:
            with temporary.open("wb") as target:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > settings.max_upload_bytes:
                        raise HTTPException(413, "视频超过上传大小限制")
                    digest.update(chunk)
                    target.write(chunk)
            if size == 0:
                raise HTTPException(400, "上传文件为空")
            temporary.replace(source)
            with connect(settings) as db:
                db.execute("INSERT INTO videos(id,project_id,original_name,sha256,source_path) VALUES (?,?,?,?,?)",
                           (video_id, project_id, (file.filename or "video")[:255], digest.hexdigest(), str(source)))
                db.execute("INSERT INTO tasks(id,video_id) VALUES (?,?)", (task_id, video_id))
        except Exception:
            shutil.rmtree(directory)
            raise
        finally:
            file.file.close()
        return {"video_id": video_id, "task_id": task_id}

    @app.get("/projects/{project_id}/videos")
    def videos(project_id: str):
        get_row("projects", project_id)
        with connect(settings) as db:
            return [public_video(row) for row in db.execute("SELECT * FROM videos WHERE project_id=? ORDER BY created_at", (project_id,))]

    @app.get("/videos/{video_id}")
    def video(video_id: str):
        return public_video(get_row("videos", video_id))

    @app.get("/videos/{video_id}/source")
    def source(video_id: str):
        from pathlib import Path
        row = get_row("videos", video_id)
        if not Path(row["source_path"]).is_file():
            raise HTTPException(404, "源文件缺失")
        return FileResponse(row["source_path"], filename=row["original_name"], content_disposition_type="inline")

    @app.post("/videos/{video_id}/transcriptions", status_code=202)
    def request_transcription(video_id: str, body: TranscribeInput = TranscribeInput()):
        video = get_row("videos", video_id)
        if not video["audio_path"] or not video["metadata_json"]:
            raise HTTPException(409, "先完成音频预处理")
        config = asr_config(settings)
        key = config_key(config)
        with connect(settings) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id,kind FROM tasks WHERE video_id=? AND status IN ('queued','running')", (video_id,)).fetchone()
            if existing:
                if existing["kind"] != "transcribe":
                    raise HTTPException(409, "素材仍在预处理中")
                return {"task_id": existing["id"], "reused": True, "cached": False}
            active = db.execute("SELECT * FROM transcripts WHERE id=(SELECT active_transcript_id FROM videos WHERE id=?)", (video_id,)).fetchone()
            if active and active["config_key"] == key and not body.force:
                return {"transcript_id": active["id"], "cached": True, "reused": True}
            task_id = uuid4().hex
            db.execute("INSERT INTO tasks(id,video_id,kind,params_json) VALUES (?,?,'transcribe',?)", (task_id, video_id, json.dumps(config, ensure_ascii=False)))
            db.execute("UPDATE videos SET status='queued' WHERE id=?", (video_id,))
        return {"task_id": task_id, "cached": False, "reused": False}

    @app.get("/videos/{video_id}/transcript")
    def transcript(video_id: str):
        video = get_row("videos", video_id)
        if not video["active_transcript_id"]:
            raise HTTPException(409, "转录尚未完成")
        with connect(settings) as db:
            result = dict(db.execute("SELECT * FROM transcripts WHERE id=?", (video["active_transcript_id"],)).fetchone())
            result["config"] = json.loads(result.pop("config_json"))
            result["segments"] = [dict(row) for row in db.execute("SELECT * FROM segments WHERE transcript_id=? ORDER BY ordinal", (result["id"],))]
        result["quality"] = quality_report(result["segments"], json.loads(video["metadata_json"])["duration_ms"])
        return result

    @app.get("/videos/{video_id}/chunks")
    def chunks(video_id: str):
        result = transcript(video_id)
        return {"video_id": video_id, "transcript_id": result["id"],
                "transcript_version": result["version"], "chunks": build_chunks(result["segments"]),
                "quality": result["quality"]}

    @app.post("/projects/{project_id}/search")
    def search_project(project_id: str, body: SearchInput):
        get_row("projects", project_id)
        if body.method == "semantic":
            try:
                result = semantic_search(settings, project_id, body.query, body.limit, body.unit)
            except SemanticUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            return {**result, "method": "semantic", "unit": body.unit, "score_type": "cosine_similarity",
                    "message": "相似度仅用于候选排序，不是正确率；无答案问题也可能返回片段，请核对原视频"}
        if body.method == "bm25":
            results = bm25_search(settings, project_id, body.query, body.limit, body.unit)
            return {"method": "bm25", "unit": body.unit, "score_type": "bm25_idf", "results": results,
                    "message": "BM25 按词频与逆文档频率排序，不代表语义相关性" if results else "没有找到 BM25 匹配；不等于素材中一定没有答案"}
        if body.method in ("hybrid", "hybrid_rerank"):
            use_rerank = body.method == "hybrid_rerank"
            try:
                result = hybrid_search(settings, project_id, body.query, body.limit, body.unit, use_rerank=use_rerank)
            except RerankUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            score_type = "cross_encoder_sigmoid" if use_rerank else "rrf_fusion"
            msg = ("混合检索（BM25+语义 RRF" + (" + Cross-Encoder 重排" if use_rerank else "") + "）；"
                   + ("语义模型不可用，已降级为 BM25。" if result.get("degraded") else "候选排序仅供参考，请核对原视频。"))
            return {**result, "method": body.method, "unit": body.unit, "score_type": score_type, "message": msg}
        results = search(settings, project_id, body.query, body.limit, body.unit)
        return {"method": "keyword", "unit": body.unit, "score_type": "query_term_coverage", "results": results,
                "message": "关键词匹配不代表语义相关性" if results else "没有找到关键词匹配；不等于素材中一定没有答案"}

    @app.get("/segments/{segment_id}/context")
    def context(segment_id: str):
        segment = get_row("segments", segment_id)
        with connect(settings) as db:
            transcript = db.execute("SELECT video_id,version FROM transcripts WHERE id=?", (segment["transcript_id"],)).fetchone()
            rows = db.execute("SELECT * FROM segments WHERE transcript_id=? AND ordinal BETWEEN ? AND ? ORDER BY ordinal",
                              (segment["transcript_id"], segment["ordinal"]-1, segment["ordinal"]+1)).fetchall()
        return {"video_id": transcript["video_id"], "transcript_version": transcript["version"], "segments": [dict(row) for row in rows]}

    @app.get("/tasks/{task_id}")
    def task(task_id: str):
        return get_row("tasks", task_id)

    @app.post("/tasks/{task_id}/retry", status_code=202)
    def retry(task_id: str):
        with connect(settings) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "任务不存在")
            if db.execute("SELECT 1 FROM tasks WHERE video_id=? AND status IN ('queued','running')", (row["video_id"],)).fetchone():
                raise HTTPException(409, "素材已有待处理任务")
            if row["status"] != "failed":
                raise HTTPException(409, "只有失败任务可以重试")
            db.execute("UPDATE tasks SET status='queued', stage='queued', progress=0, error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=?", (task_id,))
            db.execute("UPDATE videos SET status='queued' WHERE id=?", (row["video_id"],))
        return get_row("tasks", task_id)

    @app.post("/tasks/{task_id}/cancel")
    def cancel_task(task_id: str):
        with connect(settings) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "任务不存在")
            if row["status"] != "queued":
                raise HTTPException(409, "仅支持取消排队中的任务")
            db.execute("UPDATE tasks SET status='failed', error='用户已取消', updated_at=CURRENT_TIMESTAMP WHERE id=?", (task_id,))
            video = db.execute("SELECT audio_path, active_transcript_id FROM videos WHERE id=?", (row["video_id"],)).fetchone()
            fallback_status = "ready" if video["active_transcript_id"] else ("awaiting_transcription" if video["audio_path"] else "failed")
            db.execute("UPDATE videos SET status=? WHERE id=?", (fallback_status, row["video_id"]))
        return get_row("tasks", task_id)

    return app


app = create_app()
