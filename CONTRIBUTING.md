# Contributing to DEATH Clips

Thank you for your interest in contributing to **DEATH Clips**!

## Project Scope

DEATH Clips is a **local-first desktop video editing and smart clipping application** built with Electron, vanilla HTML/CSS/JS, Python (FastAPI), FFmpeg, Faster-Whisper, and OpenCV/YuNet.

Contributions should preserve:
- **100% local-first privacy** (no silent cloud uploads, no mandatory cloud API keys, no telemetry).
- **Lightweight, focused workflows** without unnecessary bloat.
- **Deterministic packaging & offline upgrade safety** (never break existing user SQLite databases or offline Whisper models).

## Development Setup (Windows x64)

1. Install **Node.js 20+** and **Python 3.11+**.
2. Clone the repository and fetch the verified local runtime engine:
   ```powershell
   npm run engine:win
   npm ci
   ```
3. Run the desktop application in development mode:
   ```powershell
   npm start
   ```

## Running Tests Before Submitting a PR

All pull requests must pass the full syntax, JavaScript, and Python regression suites:

```powershell
# 1. Sync production backend into engine/backend/ (zero test files leaked)
npm run sync:backend

# 2. JavaScript syntax & unit/security tests
node --check electron/main.js
node --check electron/preload.js
node --check electron/security.js
node --check ui/app.js
node --check ui/batch.js
node --check ui/expansion.js
node --check ui/exports.js
node --check ui/editor_history.js
node --test scripts/test_editor_history.js scripts/test_timeline_player.js scripts/test_electron_security.js

# 3. Python regression suite
$env:DEATHCLIPS_ENGINE = "$PWD\engine"
python -m pytest -q scripts/test_phase1_migration.py scripts/test_phase2_analysis.py scripts/test_phase3_batch.py scripts/test_phase4_runtime.py scripts/test_phase6_workflow.py scripts/test_phase7_intelligence_editing.py scripts/test_phase8_automation.py scripts/test_phase9_release.py scripts/test_transcription_subtitle_overhaul.py scripts/test_feature_expansion.py scripts/test_chroma_key.py scripts/test_frame_studio_nightcrow.py scripts/test_smart_clipping_pipeline.py
```

## Licensing & Attribution

By contributing, you agree that your contributions will be licensed under the repository's **MIT License** (`LICENSE`). Do not submit third-party code, fonts, models, or visual assets without verified redistribution rights and complete license attribution in `THIRD_PARTY_NOTICES.md`.
