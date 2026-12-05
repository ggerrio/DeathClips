# Changelog — DEATH Clips

All notable changes to **DEATH Clips** are documented in this file.

## [2.3.1] — 2026-12-05 (Public GitHub Release Preparation)

### Changed & Polished
- **Complete Brand Consistency:** Replaced legacy `build/icon.svg` with the DEATH Clips Occult Editorial vector mark; updated `.github/workflows/build.yml` (`DEATH-Clips-Setup-*.exe`, expanded CI test matrix), `package-lock.json`, `docs/GPL_SOURCE_OFFER.md`, `Dockerfile`, `compose.yaml`, `THIRD_PARTY_NOTICES.md`, and bundled license filename (`DEATHCLIPS-LICENSE.txt`).
- **Environment Variable Aliases:** Added primary `DEATHCLIPS_*` environment variable support (`DEATHCLIPS_ENGINE`, `DEATHCLIPS_DATA`, `DEATHCLIPS_OUTPUT`, `DEATHCLIPS_FFMPEG`, `DEATHCLIPS_FFPROBE`, `DEATHCLIPS_PYTHON`, `DEATHCLIPS_SHELL_VERSION`) with full backward-compatible fallback to `KLIPKU_*`.
- **Open-Source Governance & Licensing:** Reconciled root `LICENSE` with dual MIT copyright attribution (`Gerrio Irfan Pratama` + upstream `Ray S`); added `SECURITY.md`, `CONTRIBUTING.md`, `.gitattributes`, and `.env.example`.
- **Repository Hygiene:** Removed generated dev preview artifacts and legacy screenshots from Git tracking and fixed relative paths in `assets/metadata/inventory.json`.
- **Public Documentation:** Expanded `README.md` with application screenshots (`docs/screenshots/`), full setup/build/usage documentation, privacy architecture, and troubleshooting.

## [2.3.0] — 2026-12-02

### Added
- **Candidate-First Smart Clipping Mode (DEFAULT) & Selective Transcription:** Local audio/visual candidate analysis runs before Faster-Whisper, transcribing only merged padded candidate windows with local multi-key caching (`91.0%` audio reduction on 75-minute benchmark) while keeping **Full Transcription Mode** explicitly selectable.
- **Borderless NIGHTCROW CLIPS Branded Frame:** Refined RGBA overlay (`1080x1920`, `86.93%` strictly transparent, zero rectangular border/divider lines) preserving approved woodcut Raven illustration and `NIGHTCROW CLIPS` serif typography.

## [2.2.0] — 2026-12-02

### Added
- **DEATH Clips Brand Identity:** Full Occult Editorial visual design system (`Obsidian`, `Smoked`, `Parchment` themes), wordmarks, icons, and desktop metadata.
- **Feature Expansion:** Frame Studio (live preview + branded RGBA frames), Caption & Typography Studio + Font Manager, Speed Control (`0.5x–2.0x`), Video Adjustment, Simple Clip Editor (split/merge/reorder + undo/redo), Asset Library with OpenCV green-screen chroma-key removal & spill suppression, Silence Removal, and Render Queue with safe shutdown handling.
- **Packaged Assets & Release Engineering:** Bundled transparent graphics in `resources/engine/assets`, deterministic SHA-256 engine fetching, and Windows x64 NSIS packaging.

## [2.0.0–2.1.x] — 2026-12-01

### Added
- 100% offline de-clouded local studio architecture (Phases 1–10): local multimodal analysis, multi-video batch projects, SQLite WAL persistence, Faster-Whisper multilingual transcription overhaul, decoupled lower-center subtitles, YuNet temporal face tracking, and Electron security hardening.
