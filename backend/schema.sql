-- DEATH Clips Local Video Clipping Studio - local SQLite schema (single user, WAL mode).
-- File DB: %APPDATA%\Klipku\klipku.db

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version    INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
  id                       TEXT PRIMARY KEY,
  name                     TEXT NOT NULL,
  source_folder            TEXT,
  content_profile          TEXT NOT NULL DEFAULT 'general'
    CHECK (content_profile IN ('general','podcast','gaming')),
  status                   TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active','archived','completed')),
  default_export_preset_id TEXT,
  workflow_template_id     TEXT,
  created_at               TEXT NOT NULL,
  updated_at               TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS projects_created_idx ON projects (created_at DESC);

CREATE TABLE sessions (
  id              TEXT PRIMARY KEY,
  project_id      TEXT REFERENCES projects(id) ON DELETE SET NULL,
  source_type     TEXT NOT NULL DEFAULT 'file' CHECK (source_type IN ('url','file')),
  source_url      TEXT,
  source_path     TEXT,
  source_fingerprint TEXT,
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
);
CREATE INDEX sessions_created_idx ON sessions (created_at DESC);
CREATE INDEX sessions_stage_idx ON sessions (stage);
CREATE INDEX sessions_project_idx ON sessions (project_id);

CREATE TABLE transcripts (
  session_id  TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  engine      TEXT NOT NULL,
  words       TEXT NOT NULL CHECK (json_valid(words)),
  segments    TEXT NOT NULL CHECK (json_valid(segments)),
  status      TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok','no_speech','no_audio','error')),
  language    TEXT,
  error       TEXT,
  duration_s  REAL,
  created_at  TEXT NOT NULL
);

CREATE TABLE caption_styles (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL UNIQUE,
  builtin         INTEGER NOT NULL DEFAULT 0 CHECK (builtin IN (0,1)),
  font_family     TEXT NOT NULL,
  font_size       INTEGER NOT NULL CHECK (font_size BETWEEN 20 AND 200),
  color           TEXT NOT NULL,
  highlight_color TEXT NOT NULL,
  outline_color   TEXT NOT NULL DEFAULT '#000000',
  outline_px      INTEGER NOT NULL DEFAULT 4,
  bold            INTEGER NOT NULL DEFAULT 1 CHECK (bold IN (0,1)),
  uppercase       INTEGER NOT NULL DEFAULT 0 CHECK (uppercase IN (0,1)),
  box             INTEGER NOT NULL DEFAULT 0 CHECK (box IN (0,1)),
  words_per_line  INTEGER NOT NULL DEFAULT 0,
  position_y      REAL NOT NULL DEFAULT 0.70 CHECK (position_y BETWEEN 0 AND 1),
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE clips (
  id                TEXT PRIMARY KEY,
  session_id        TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  rank              INTEGER NOT NULL,
  start_s           REAL NOT NULL,
  end_s             REAL NOT NULL,
  score_total       INTEGER NOT NULL CHECK (score_total BETWEEN 0 AND 100),
  score_hook        INTEGER NOT NULL CHECK (score_hook BETWEEN 0 AND 100),
  score_flow        INTEGER NOT NULL CHECK (score_flow BETWEEN 0 AND 100),
  score_value       INTEGER NOT NULL CHECK (score_value BETWEEN 0 AND 100),
  heat_score        INTEGER NOT NULL DEFAULT 0 CHECK (heat_score BETWEEN 0 AND 100),
  reason            TEXT,
  hook_title        TEXT NOT NULL,
  format            TEXT NOT NULL DEFAULT 'face916'
    CHECK (format IN ('face916','blurbg916','square','landscape','gaming916')),
  face_tracking     INTEGER NOT NULL DEFAULT 1 CHECK (face_tracking IN (0,1)),
  subtitle_on       INTEGER NOT NULL DEFAULT 1 CHECK (subtitle_on IN (0,1)),
  title_overlay     INTEGER NOT NULL DEFAULT 0 CHECK (title_overlay IN (0,1)),
  hook_clip_on      INTEGER NOT NULL DEFAULT 0 CHECK (hook_clip_on IN (0,1)),
  peak_s            REAL,
  segments          TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(segments)),
  caption_style_id  TEXT REFERENCES caption_styles(id) ON DELETE SET NULL,
  caption_overrides TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(caption_overrides)),
  gaming_split      REAL NOT NULL DEFAULT 0.40 CHECK (gaming_split BETWEEN 0.25 AND 0.60),
  gaming_crop       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(gaming_crop)),
  format_options    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(format_options)),
  resolution        TEXT NOT NULL DEFAULT '1080p' CHECK (resolution IN ('720p','1080p','2k','4k')),
  review_status     TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending','approved','rejected')),
  favorite          INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0,1)),
  tags              TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tags)),
  notes             TEXT NOT NULL DEFAULT '',
  analysis_meta     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(analysis_meta)),
  status            TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','tracking','rendering','done','failed','cancelled')),
  error             TEXT,
  output_path       TEXT,
  thumb_path        TEXT,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  CHECK (end_s > start_s),
  UNIQUE (session_id, rank)
);
CREATE INDEX clips_session_idx ON clips (session_id, score_total DESC);
CREATE INDEX clips_status_idx ON clips (status);
CREATE INDEX clips_style_idx ON clips (caption_style_id);
CREATE INDEX clips_review_idx ON clips (session_id, review_status);

CREATE TABLE crop_tracks (
  clip_id     TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
  mode        TEXT NOT NULL CHECK (mode IN ('auto','center')),
  path        TEXT NOT NULL CHECK (json_valid(path)),
  shots       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(shots)),
  created_at  TEXT NOT NULL
);

CREATE TABLE settings (
  key         TEXT PRIMARY KEY,
  value       TEXT NOT NULL CHECK (json_valid(value)),
  updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batch_jobs (
  id          TEXT PRIMARY KEY,
  project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('analysis','render')),
  status      TEXT NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued','processing','completed','completed_with_errors','failed','cancelled')),
  priority    INTEGER NOT NULL DEFAULT 0 CHECK (priority BETWEEN -1 AND 1),
  concurrency INTEGER NOT NULL DEFAULT 1 CHECK (concurrency >= 1),
  total_items INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS batch_jobs_project_idx ON batch_jobs (project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS batch_jobs_priority_idx ON batch_jobs (status, priority DESC, created_at ASC);

CREATE TABLE IF NOT EXISTS batch_items (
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
);
CREATE INDEX IF NOT EXISTS batch_items_batch_idx ON batch_items (batch_id, created_at);
CREATE INDEX IF NOT EXISTS batch_items_session_idx ON batch_items (session_id);

CREATE TABLE IF NOT EXISTS export_presets (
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
);
CREATE INDEX IF NOT EXISTS clips_favorite_idx ON clips (session_id, favorite);

CREATE TABLE IF NOT EXISTS workflow_templates (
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
);
