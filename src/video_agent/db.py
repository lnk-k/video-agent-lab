import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS videos (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 original_name TEXT NOT NULL, sha256 TEXT NOT NULL, source_path TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', metadata_json TEXT, audio_path TEXT,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, video_id TEXT NOT NULL REFERENCES videos(id),
 kind TEXT NOT NULL DEFAULT 'prepare_media', status TEXT NOT NULL DEFAULT 'queued',
 stage TEXT NOT NULL DEFAULT 'queued', progress INTEGER NOT NULL DEFAULT 0,
 error TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transcripts (
 id TEXT PRIMARY KEY, video_id TEXT NOT NULL REFERENCES videos(id), version INTEGER NOT NULL,
 config_key TEXT NOT NULL, config_json TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(video_id,version)
);
CREATE TABLE IF NOT EXISTS segments (
 id TEXT PRIMARY KEY, transcript_id TEXT NOT NULL REFERENCES transcripts(id), ordinal INTEGER NOT NULL,
 start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, text TEXT NOT NULL,
 CHECK(start_ms >= 0 AND end_ms > start_ms), UNIQUE(transcript_id,ordinal)
);
CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(status, created_at);
CREATE INDEX IF NOT EXISTS videos_project ON videos(project_id);
CREATE TABLE IF NOT EXISTS edit_plans (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS edit_plan_versions (
 plan_id TEXT NOT NULL REFERENCES edit_plans(id), version INTEGER NOT NULL,
 content_json TEXT NOT NULL, validation_json TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(plan_id,version)
);
CREATE TABLE IF NOT EXISTS plan_confirmations (
 plan_id TEXT NOT NULL, version INTEGER NOT NULL, confirmed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(plan_id,version), FOREIGN KEY(plan_id,version) REFERENCES edit_plan_versions(plan_id,version)
);
CREATE TABLE IF NOT EXISTS exports (
 id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, version INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', error TEXT, result_json TEXT,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(plan_id,version), FOREIGN KEY(plan_id,version) REFERENCES plan_confirmations(plan_id,version)
);
CREATE TABLE IF NOT EXISTS agent_runs (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 request_json TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
 result_json TEXT, error TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS agent_events (
 run_id TEXT NOT NULL REFERENCES agent_runs(id), ordinal INTEGER NOT NULL,
 event_json TEXT NOT NULL, PRIMARY KEY(run_id,ordinal)
);
CREATE TABLE IF NOT EXISTS plan_locks (
 plan_id TEXT NOT NULL, version INTEGER NOT NULL, clip_index INTEGER NOT NULL,
 PRIMARY KEY(plan_id,version,clip_index),
 FOREIGN KEY(plan_id,version) REFERENCES edit_plan_versions(plan_id,version)
);
"""


@contextmanager
def connect(settings):
    db = sqlite3.connect(settings.data_dir / "app.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "media").mkdir(exist_ok=True)
    with connect(settings) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)

        db.execute("BEGIN IMMEDIATE")
        # Additive migration preserves existing uploaded videos and tasks.
        for table, column, definition in [("videos", "active_transcript_id", "TEXT"), ("tasks", "params_json", "TEXT NOT NULL DEFAULT '{}'" )]:
            columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
