"""SQLite access layer. One connection per thread, WAL mode, foreign keys ON, versioned migrations."""
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from config import DATA, DB_PATH, SCHEMA

_local = threading.local()
_conns_lock = threading.Lock()
_all_conns: set[sqlite3.Connection] = set()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id() -> str:
    return str(uuid.uuid4())


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        DATA.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        _local.conn = c
        with _conns_lock:
            _all_conns.add(c)
    return c


def close_conn():
    """Close the current thread's SQLite connection (useful in tests/shutdown)."""
    c = getattr(_local, "conn", None)
    if c is not None:
        with _conns_lock:
            _all_conns.discard(c)
        try:
            c.close()
        finally:
            _local.conn = None


def close_all_conns():
    """Best-effort close of all tracked SQLite connections on process shutdown."""
    with _conns_lock:
        conns = list(_all_conns)
        _all_conns.clear()
    for c in conns:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
    _local.conn = None


def init():
    c = conn()
    exists = c.execute("SELECT 1 FROM sqlite_master WHERE name='sessions'").fetchone()
    if not exists:
        c.executescript(SCHEMA.read_text(encoding="utf-8"))
    c.executescript(SCHEMA.with_name("export_schema.sql").read_text(encoding="utf-8"))
    _migrate(c)
    # Sessions interrupted when app closed: mark error instead of leaving stuck
    c.execute(
        "UPDATE sessions SET stage='error', error='App ditutup saat proses berjalan', updated_at=? "
        "WHERE stage IN ('queued','fetch','transcribe','detect','render')",
        (now(),),
    )
    c.execute("UPDATE clips SET status='failed', error='App ditutup saat render' WHERE status IN ('tracking','rendering')")
    # Reconcile interrupted batch items & batch jobs safely (never discard completed items)
    c.execute(
        "UPDATE batch_items SET status='failed', error='App ditutup saat proses batch berjalan (siap dicoba lagi)', updated_at=? "
        "WHERE status IN ('queued','probing','transcribing','analyzing','rendering')",
        (now(),),
    )
    interrupted_batches = c.execute(
        "SELECT id FROM batch_jobs WHERE status IN ('queued','processing')"
    ).fetchall()
    for row_b in interrupted_batches:
        bid = row_b["id"]
        done_n = c.execute(
            "SELECT COUNT(*) FROM batch_items WHERE batch_id=? AND status IN ('completed','review')",
            (bid,),
        ).fetchone()[0]
        new_st = "completed_with_errors" if done_n > 0 else "failed"
        c.execute("UPDATE batch_jobs SET status=?, updated_at=? WHERE id=?", (new_st, now(), bid))
    c.commit()


def _ensure_migrations_table(c):
    c.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
             version    INTEGER PRIMARY KEY,
             name       TEXT NOT NULL,
             applied_at TEXT NOT NULL
           )"""
    )


def _applied_versions(c) -> set[int]:
    return {r[0] for r in c.execute("SELECT version FROM schema_migrations")}


def _record_migration(c, version: int, name: str):
    c.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
        (version, name, now()),
    )


def _migrate_v1_legacy_columns(c):
    """Ensure legacy Klipku v1/v2 columns exist before Phase 1 migrations."""
    scols = {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
    if "opts" not in scols:
        c.execute("ALTER TABLE sessions ADD COLUMN opts TEXT NOT NULL DEFAULT '{}'")
    if "heatmap" not in scols:
        c.execute("ALTER TABLE sessions ADD COLUMN heatmap TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(heatmap))")
    cols = {r[1] for r in c.execute("PRAGMA table_info(clips)")}
    if "format_options" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN format_options TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(format_options))")
    if "title_overlay" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN title_overlay INTEGER NOT NULL DEFAULT 0 CHECK (title_overlay IN (0,1))")
    if "gaming_crop" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN gaming_crop TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(gaming_crop))")
    if "hook_clip_on" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN hook_clip_on INTEGER NOT NULL DEFAULT 0 CHECK (hook_clip_on IN (0,1))")
    if "peak_s" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN peak_s REAL")
    if "heat_score" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN heat_score INTEGER NOT NULL DEFAULT 0 CHECK (heat_score BETWEEN 0 AND 100)")
    if "segments" not in cols:
        c.execute("ALTER TABLE clips ADD COLUMN segments TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(segments))")


def _migrate_v2_phase1_studio_foundation(c):
    """Phase 1 schema additions: projects, content_profile, review_status, analysis_meta, transcript metadata."""
    c.execute(
        """CREATE TABLE IF NOT EXISTS projects (
             id              TEXT PRIMARY KEY,
             name            TEXT NOT NULL,
             source_folder   TEXT,
             content_profile TEXT NOT NULL DEFAULT 'general'
               CHECK (content_profile IN ('general','podcast','gaming')),
             status          TEXT NOT NULL DEFAULT 'active'
               CHECK (status IN ('active','archived','completed')),
             created_at      TEXT NOT NULL,
             updated_at      TEXT NOT NULL
           )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS projects_created_idx ON projects (created_at DESC)")

    scols = {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
    if "project_id" not in scols:
        c.execute("ALTER TABLE sessions ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE SET NULL")
    if "content_profile" not in scols:
        c.execute(
            "ALTER TABLE sessions ADD COLUMN content_profile TEXT NOT NULL DEFAULT 'general' "
            "CHECK (content_profile IN ('general','podcast','gaming'))"
        )
    if "analysis_meta" not in scols:
        c.execute("ALTER TABLE sessions ADD COLUMN analysis_meta TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(analysis_meta))")
    c.execute("CREATE INDEX IF NOT EXISTS sessions_project_idx ON sessions (project_id)")

    tcols = {r[1] for r in c.execute("PRAGMA table_info(transcripts)")}
    if "status" not in tcols:
        c.execute(
            "ALTER TABLE transcripts ADD COLUMN status TEXT NOT NULL DEFAULT 'ok' "
            "CHECK (status IN ('ok','no_speech','no_audio','error'))"
        )
    if "language" not in tcols:
        c.execute("ALTER TABLE transcripts ADD COLUMN language TEXT")
    if "error" not in tcols:
        c.execute("ALTER TABLE transcripts ADD COLUMN error TEXT")
    if "duration_s" not in tcols:
        c.execute("ALTER TABLE transcripts ADD COLUMN duration_s REAL")

    ccols = {r[1] for r in c.execute("PRAGMA table_info(clips)")}
    if "review_status" not in ccols:
        c.execute(
            "ALTER TABLE clips ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending' "
            "CHECK (review_status IN ('pending','approved','rejected'))"
        )
    if "analysis_meta" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN analysis_meta TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(analysis_meta))")
    c.execute("CREATE INDEX IF NOT EXISTS clips_review_idx ON clips (session_id, review_status)")


def _migrate_sessions_constraints(c):
    """Expand sessions CHECK constraints (clip_duration + 'review' stage) while preserving all rows."""
    row_ = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone()
    if not row_ or not row_[0]:
        return
    ddl = row_[0]
    if "'90'" in ddl and "'review'" in ddl:
        return
    c.commit()
    c.execute("PRAGMA foreign_keys = OFF")
    try:
        c.execute("BEGIN")
        c.execute(
            """CREATE TABLE sessions_new (
              id              TEXT PRIMARY KEY,
              project_id      TEXT REFERENCES projects(id) ON DELETE SET NULL,
              source_type     TEXT NOT NULL DEFAULT 'file' CHECK (source_type IN ('url','file')),
              source_url      TEXT,
              source_path     TEXT,
              title           TEXT,
              duration_s      REAL,
              width           INTEGER,
              height          INTEGER,
              fps             REAL,
              audio_track     INTEGER NOT NULL DEFAULT 0,
              language        TEXT,
              provider        TEXT NOT NULL DEFAULT 'local',
              model           TEXT NOT NULL DEFAULT 'none',
              transcribe_mode TEXT NOT NULL DEFAULT 'offline' CHECK (transcribe_mode IN ('offline','online')),
              content_profile TEXT NOT NULL DEFAULT 'general'
                CHECK (content_profile IN ('general','podcast','gaming')),
              clip_count      INTEGER NOT NULL DEFAULT 5 CHECK (clip_count BETWEEN 1 AND 10),
              clip_duration   TEXT NOT NULL DEFAULT '30-60' CHECK (clip_duration IN ('30','60','90','30-60','60-90')),
              stage           TEXT NOT NULL DEFAULT 'queued'
                CHECK (stage IN ('queued','fetch','transcribe','detect','review','render','done','error','cancelled')),
              error           TEXT,
              output_dir      TEXT NOT NULL,
              opts            TEXT NOT NULL DEFAULT '{}',
              heatmap         TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(heatmap)),
              analysis_meta   TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(analysis_meta)),
              created_at      TEXT NOT NULL,
              updated_at      TEXT NOT NULL,
              CHECK ((source_type = 'url' AND source_url IS NOT NULL) OR (source_type = 'file' AND source_path IS NOT NULL))
            )"""
        )
        old_cols = [r[1] for r in c.execute("PRAGMA table_info(sessions)")]
        col_list = ", ".join(old_cols)
        c.execute(f"INSERT INTO sessions_new ({col_list}) SELECT {col_list} FROM sessions")
        c.execute("DROP TABLE sessions")
        c.execute("ALTER TABLE sessions_new RENAME TO sessions")
        c.execute("CREATE INDEX IF NOT EXISTS sessions_created_idx ON sessions (created_at DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS sessions_stage_idx ON sessions (stage)")
        c.execute("CREATE INDEX IF NOT EXISTS sessions_project_idx ON sessions (project_id)")
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.execute("PRAGMA foreign_keys = ON")


def _migrate_v4_phase3_batch(c):
    """Phase 3 schema additions: sessions.source_fingerprint, batch_jobs, batch_items."""
    scols = {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
    if "source_fingerprint" not in scols:
        c.execute("ALTER TABLE sessions ADD COLUMN source_fingerprint TEXT")
    c.execute("CREATE INDEX IF NOT EXISTS sessions_project_fp_idx ON sessions (project_id, source_fingerprint)")

    c.execute(
        """CREATE TABLE IF NOT EXISTS batch_jobs (
             id          TEXT PRIMARY KEY,
             project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
             kind        TEXT NOT NULL CHECK (kind IN ('analysis','render')),
             status      TEXT NOT NULL DEFAULT 'queued'
               CHECK (status IN ('queued','processing','completed','completed_with_errors','failed','cancelled')),
             concurrency INTEGER NOT NULL DEFAULT 1 CHECK (concurrency >= 1),
             total_items INTEGER NOT NULL DEFAULT 0,
             created_at  TEXT NOT NULL,
             updated_at  TEXT NOT NULL
           )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS batch_jobs_project_idx ON batch_jobs (project_id, created_at DESC)")

    c.execute(
        """CREATE TABLE IF NOT EXISTS batch_items (
             id            TEXT PRIMARY KEY,
             batch_id      TEXT NOT NULL REFERENCES batch_jobs(id) ON DELETE CASCADE,
             session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
             clip_id       TEXT REFERENCES clips(id) ON DELETE CASCADE,
             source_path   TEXT,
             status        TEXT NOT NULL DEFAULT 'queued'
               CHECK (status IN ('queued','probing','transcribing','analyzing','review','rendering','completed','failed','cancelled','skipped')),
             stage         TEXT,
             progress      REAL NOT NULL DEFAULT 0.0,
             attempts      INTEGER NOT NULL DEFAULT 0,
             error         TEXT,
             error_history TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(error_history)),
             output_path   TEXT,
             started_at    TEXT,
             finished_at   TEXT,
             created_at    TEXT NOT NULL,
             updated_at    TEXT NOT NULL
           )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS batch_items_batch_idx ON batch_items (batch_id, created_at)")
    c.execute("CREATE INDEX IF NOT EXISTS batch_items_session_idx ON batch_items (session_id)")


def _migrate_v5_phase6_presets_and_org(c):
    """Phase 6 schema additions: export_presets, clips favorite/tags/notes, projects.default_export_preset_id."""
    c.execute(
        """CREATE TABLE IF NOT EXISTS export_presets (
             id               TEXT PRIMARY KEY,
             name             TEXT NOT NULL UNIQUE,
             builtin          INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0,1)),
             format           TEXT NOT NULL DEFAULT 'face916'
               CHECK (format IN ('face916','blurbg916','square','landscape','gaming916')),
             resolution       TEXT NOT NULL DEFAULT '1080p' CHECK (resolution IN ('720p','1080p','2k','4k')),
             face_tracking    INTEGER NOT NULL DEFAULT 1 CHECK (face_tracking IN (0,1)),
             subtitle_on      INTEGER NOT NULL DEFAULT 1 CHECK (subtitle_on IN (0,1)),
             caption_style_id TEXT REFERENCES caption_styles(id) ON DELETE SET NULL,
             title_overlay    INTEGER NOT NULL DEFAULT 0 CHECK (title_overlay IN (0,1)),
             hook_clip_on     INTEGER NOT NULL DEFAULT 0 CHECK (hook_clip_on IN (0,1)),
             gaming_split     REAL NOT NULL DEFAULT 0.40 CHECK (gaming_split BETWEEN 0.25 AND 0.60),
             created_at       TEXT NOT NULL,
             updated_at       TEXT NOT NULL
           )"""
    )
    ccols = {r[1] for r in c.execute("PRAGMA table_info(clips)")}
    if "favorite" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0,1))")
    if "tags" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN tags TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tags))")
    if "notes" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
    c.execute("CREATE INDEX IF NOT EXISTS clips_favorite_idx ON clips (session_id, favorite)")

    pcols = {r[1] for r in c.execute("PRAGMA table_info(projects)")}
    if "default_export_preset_id" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN default_export_preset_id TEXT")


def _migrate_v6_phase8_workflow_automation(c):
    """Phase 8 schema additions: workflow_templates, projects.workflow_template_id, batch_jobs.priority, export_revisions metadata."""
    c.execute(
        """CREATE TABLE IF NOT EXISTS workflow_templates (
             id               TEXT PRIMARY KEY,
             name             TEXT NOT NULL UNIQUE,
             builtin          INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0,1)),
             description      TEXT NOT NULL DEFAULT '',
             content_profile  TEXT NOT NULL DEFAULT 'general'
               CHECK (content_profile IN ('general','podcast','gaming')),
             clip_count       INTEGER NOT NULL DEFAULT 5 CHECK (clip_count BETWEEN 1 AND 10),
             clip_duration    TEXT NOT NULL DEFAULT '30-60' CHECK (clip_duration IN ('30','60','90','30-60','60-90')),
             export_preset_id TEXT REFERENCES export_presets(id) ON DELETE SET NULL,
             caption_style_id TEXT REFERENCES caption_styles(id) ON DELETE SET NULL,
             caption_fx       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(caption_fx)),
             created_at       TEXT NOT NULL,
             updated_at       TEXT NOT NULL
           )"""
    )
    pcols = {r[1] for r in c.execute("PRAGMA table_info(projects)")}
    if "workflow_template_id" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN workflow_template_id TEXT")

    bcols = {r[1] for r in c.execute("PRAGMA table_info(batch_jobs)")}
    if "priority" not in bcols:
        c.execute("ALTER TABLE batch_jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 0 CHECK (priority BETWEEN -1 AND 1)")
    c.execute("CREATE INDEX IF NOT EXISTS batch_jobs_priority_idx ON batch_jobs (status, priority DESC, created_at ASC)")

    ercols = {r[1] for r in c.execute("PRAGMA table_info(export_revisions)")}
    if ercols:
        if "created_at" not in ercols:
            c.execute("ALTER TABLE export_revisions ADD COLUMN created_at TEXT")
        if "label" not in ercols:
            c.execute("ALTER TABLE export_revisions ADD COLUMN label TEXT")


def _migrate_v7_deathclips_feature_expansion(c):
    """DEATH Clips feature expansion: speed control, frame studio, video adjustment, assets, presets, fonts, render queue."""
    pcols = {r[1] for r in c.execute("PRAGMA table_info(projects)")}
    if "default_speed" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN default_speed REAL NOT NULL DEFAULT 1.0")
    if "default_frame_config" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN default_frame_config TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(default_frame_config))")
    if "default_style_preset_id" not in pcols:
        c.execute("ALTER TABLE projects ADD COLUMN default_style_preset_id TEXT")

    ccols = {r[1] for r in c.execute("PRAGMA table_info(clips)")}
    if "speed_rate" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN speed_rate REAL")
    if "preserve_pitch" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN preserve_pitch INTEGER NOT NULL DEFAULT 1 CHECK (preserve_pitch IN (0,1))")
    if "pitch_shift_semitones" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN pitch_shift_semitones REAL NOT NULL DEFAULT 0.0")
    if "frame_config" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN frame_config TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(frame_config))")
    if "video_adjust" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN video_adjust TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(video_adjust))")
    if "sort_order" not in ccols:
        c.execute("ALTER TABLE clips ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")

    c.execute(
        """CREATE TABLE IF NOT EXISTS assets (
             id           TEXT PRIMARY KEY,
             name         TEXT NOT NULL,
             category     TEXT NOT NULL,
             payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
             file_path    TEXT,
             is_builtin   INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0,1)),
             is_favorite  INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0,1)),
             created_at   TEXT NOT NULL,
             updated_at   TEXT NOT NULL
           )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS assets_category_idx ON assets (category, is_favorite DESC, created_at DESC)")

    c.execute(
        """CREATE TABLE IF NOT EXISTS style_presets (
             id               TEXT PRIMARY KEY,
             name             TEXT NOT NULL,
             description      TEXT NOT NULL DEFAULT '',
             frame_config     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(frame_config)),
             caption_style_id TEXT,
             caption_fx       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(caption_fx)),
             video_adjust     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(video_adjust)),
             animation_preset TEXT NOT NULL DEFAULT 'none',
             is_builtin       INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0,1)),
             is_favorite      INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0,1)),
             created_at       TEXT NOT NULL,
             updated_at       TEXT NOT NULL
           )"""
    )

    c.execute(
        """CREATE TABLE IF NOT EXISTS font_favorites (
             family      TEXT PRIMARY KEY,
             file_path   TEXT,
             is_imported INTEGER NOT NULL DEFAULT 0 CHECK (is_imported IN (0,1)),
             created_at  TEXT NOT NULL
           )"""
    )

    c.execute(
        """CREATE TABLE IF NOT EXISTS render_queue (
             id           TEXT PRIMARY KEY,
             session_id   TEXT,
             clip_id      TEXT,
             kind         TEXT NOT NULL DEFAULT 'clip',
             status       TEXT NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending','rendering','completed','failed','cancelled')),
             progress     REAL NOT NULL DEFAULT 0.0,
             output_path  TEXT,
             error        TEXT,
             payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
             created_at   TEXT NOT NULL,
             updated_at   TEXT NOT NULL
           )"""
    )
    c.execute("CREATE INDEX IF NOT EXISTS render_queue_status_idx ON render_queue (status, created_at DESC)")


MIGRATIONS = [
    (1, "legacy_columns", _migrate_v1_legacy_columns),
    (2, "phase1_studio_foundation", _migrate_v2_phase1_studio_foundation),
    (3, "sessions_constraints_review_stage", _migrate_sessions_constraints),
    (4, "phase3_batch_processing", _migrate_v4_phase3_batch),
    (5, "phase6_presets_and_organization", _migrate_v5_phase6_presets_and_org),
    (6, "phase8_workflow_automation", _migrate_v6_phase8_workflow_automation),
    (7, "deathclips_feature_expansion", _migrate_v7_deathclips_feature_expansion),
]


def _migrate(c):
    """Run versioned, repeatable migrations safely on both fresh and legacy DBs."""
    _ensure_migrations_table(c)
    applied = _applied_versions(c)
    for version, name, fn in MIGRATIONS:
        if version not in applied:
            fn(c)
            _record_migration(c, version, name)
            c.commit()


def row(r):
    return dict(r) if r is not None else None


def one(sql, args=()):
    return row(conn().execute(sql, args).fetchone())


def all_(sql, args=()):
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def exec_(sql, args=()):
    c = conn()
    c.execute(sql, args)
    c.commit()


def update(table: str, id_: str, fields: dict, key: str = "id", *, transaction=None):
    if not fields:
        return
    fields = {**fields}
    if table in ("projects", "sessions", "clips", "caption_styles", "batch_jobs", "batch_items", "assets", "style_presets", "render_queue"):
        fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    execute = exec_ if transaction is None else transaction.execute
    execute(f"UPDATE {table} SET {cols} WHERE {key}=?", (*fields.values(), id_))


# ---------- settings (key-value JSON) ----------

DEFAULT_SETTINGS = {
    "output_dir": None,  # None = Videos\Klipku
    "clip_count": 5,
    "clip_duration": "30-60",
    "resolution": "1080p",
    "caption_style_id": "builtin-tegas-kuning",
    "whisper_model": "base",
    "content_profile": "general",
    "watermark": {"mode": "off", "text": "", "position": "tr", "opacity": 0.85, "size": 0.18, "margin_pct": 0.03},
    "default_speed": 1.0,
    "preserve_pitch": True,
    "theme": "dark",
    "welcome_seen": True,
}


def get_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    for r in all_("SELECT key, value FROM settings"):
        out[r["key"]] = json.loads(r["value"])
    # Coerce deprecated whisper model values (e.g. 'turbo') to safe default
    if out.get("whisper_model") not in ("tiny", "base", "small"):
        out["whisper_model"] = "base"
    if out.get("content_profile") not in ("general", "podcast", "gaming"):
        out["content_profile"] = "general"
    return out


def set_setting(key: str, value):
    exec_(
        "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value), now()),
    )
