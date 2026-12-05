# DEATH Clips

**A local-first desktop video editing and smart clipping application.**

**DEATH Clips** turns long-form local videos into short-form vertical, square, or landscape clips **100% offline** — combining candidate-first Smart Clipping, selective Faster-Whisper transcription, multimodal local scoring, face-tracking reframing, typography & subtitle styling, branded frame overlays, speed control, and an FFmpeg render queue in a single lightweight Electron + Python desktop studio.

> **100% Local & Private:** No cloud AI APIs, no mandatory API keys, no remote URL scrapers, and no silent uploads. Your videos, transcripts, projects, and exports never leave your machine.

---

## Screenshots

### Studio Workspace & Smart Clipping (Obsidian Theme)
![DEATH Clips Studio Workspace](docs/screenshots/deathclips-workspace.png)

### Editor Studio — Live Preview, Subtitles & Borderless Frame Overlay
![DEATH Clips Editor Studio](docs/screenshots/deathclips-editor-nightcrow-frame.png)

---

## What is DEATH Clips?

DEATH Clips is a Windows x64 desktop application designed for creators and editors who want to import long-form recordings (podcasts, interviews, gameplay, commentary), automatically surface the strongest clip candidates locally, review and polish them visually, and export finished videos — without uploading footage to cloud services or wrestling with a heavy NLE timeline.

---

## Main Features

- **Smart Clipping Mode (Default) & Selective Transcription:** Runs fast local audio/visual candidate analysis across long videos first, merges padded candidate windows, and transcribes only the selected windows sequentially with local caching — avoiding slow full-file transcription on 1–2+ hour recordings.
- **Full Transcription Mode (Optional):** Explicitly selectable when you want full-source offline transcription across an entire recording.
- **Offline Multilingual Faster-Whisper:** Local CPU (`int8`) speech-to-text supporting Indonesian (`id`), English (`en`), auto-detect, and mixed-language (`mixed`) workflows with word/segment timestamps, confidence diagnostics, and inline transcript editing.
- **Deterministic Local Multimodal Scoring:** Combines audio energy/speech activity, visual motion/scene change, face presence, and transcript signals across content profiles (`General`, `Podcast / Interview`, `Gaming`).
- **Human-in-the-Loop Review & Batch Projects:** Local folder scanning, multi-video batch queues with per-video failure isolation, cross-video candidate review, star favorites, `#tags`, bulk approval/rejection, reusable export presets, and workflow templates.
- **Editor Studio & Simple Clip Editing:** Non-destructive clip trimming, split/merge/reorder segments, undo/redo history, 5-second peak hook teaser, and independent Hook Caption styling.
- **Caption & Typography Studio:** Lower-center decoupled subtitles (`ASS` burn-in matching live preview), active-word highlight styles, font size/position/alignment controls, safe margins, and custom `.ttf`/`.otf` Font Manager.
- **Frame Studio & Borderless Branded Overlays:** Procedural frames plus transparent RGBA branded frame layers (including the borderless `NIGHTCROW CLIPS` editorial frame preset) with live preview and FFmpeg compositing.
- **Asset Library & Green-Screen Chroma Key:** Upload graphics, automatically detect green-screen backgrounds, remove chroma key with spill suppression into genuine transparent PNGs, and composite overlays onto clips.
- **Video Adjustment & Face-Tracked Reframing:** `Face 9:16` (OpenCV YuNet temporal face tracking + dual-speaker split), `Gaming` (facecam + gameplay), `Blur BG`, `Square 1:1`, `Landscape 16:9`, zoom, pan, and custom aspect controls.
- **Speed Control & Silence Removal:** `0.5x`–`2.0x` playback speed with pitch-preserving audio filters (`atempo`), plus optional silence removal.
- **Render Queue & Cancellation:** Sequential background FFmpeg rendering with live progress, safe cancellation, clean shutdown guards, and SQLite persistence.

---

## System Requirements

- **OS:** Windows 11 x64 or Windows 10 x64 (22H2+)
- **RAM:** 8 GB minimum (16 GB recommended for multi-video batches or Whisper `small`/`medium` models)
- **Disk Space:** ~1.5 GB free for the packaged desktop app and bundled runtime, plus working space for your videos, exports, and optional Whisper models (`tiny` ~75 MB, `base` ~145 MB, `small` ~480 MB)
- **Network:** Not required for normal editing or rendering; only needed if you explicitly download a Whisper model via **Settings → Transkrip Offline**

---

## Installation (Windows x64)

### Option 1: Windows Installer (Recommended)
1. Download `DEATH-Clips-Setup-2.3.1-win-x64.exe` and `SHA256SUMS.txt` from the Releases page.
2. Verify the installer checksum:
   ```powershell
   Get-FileHash .\DEATH-Clips-Setup-2.3.1-win-x64.exe -Algorithm SHA256
   ```
3. Run `DEATH-Clips-Setup-2.3.1-win-x64.exe`. It installs per-user into `%LOCALAPPDATA%\Programs\DEATH Clips` without requiring administrator rights.
4. Launch **DEATH Clips** from the Start Menu or Desktop shortcut. Electron automatically starts the bundled local Python backend on `127.0.0.1` with a random port and per-session authentication token.

> **Unsigned Build Notice:** Local / unsigned builds may trigger a Windows SmartScreen prompt. Always verify `SHA256SUMS.txt` / `release-manifest.json` before clicking **More info → Run anyway**.

---

## Development Setup (From Source)

### Prerequisites
- **Node.js** 20+ (with `npm`)
- **Python** 3.11+ (for running tests and build helper scripts; `engine/` uses its own pinned embeddable Python `3.11.9`)
- **Windows PowerShell 5.1+** (for `scripts/fetch-engine.ps1` and `scripts/sync-backend.ps1`)

### 1. Fetch Verified Local Engine (Python 3.11.9, Locked Wheels, FFmpeg 7.1, YuNet, OFL Fonts)
```powershell
npm run engine:win
```
`scripts/fetch-engine.ps1` downloads and SHA-256-verifies:
- Embeddable **Python 3.11.9** (`win-x64`)
- Exact-pinned Python dependencies from `backend/requirements.lock` (`faster-whisper`, `ctranslate2`, `onnxruntime`, `fastapi`, `uvicorn`, `opencv-python-headless`, `av`, `numpy`, etc.)
- Standalone **FFmpeg 7.1 / FFprobe 7.1** (`GyanD/codexffmpeg`)
- **OpenCV Zoo YuNet** (`face_detection_yunet_2023mar.onnx`)
- **Google Fonts** (`Poppins`, `Anton`, `Bebas Neue`, `Archivo Black` under SIL OFL 1.1)

### 2. Install Node.js & Electron Dependencies
```powershell
npm ci
```

### 3. Sync Backend & Launch Desktop App
```powershell
npm run sync:backend
npm start
```

### 4. Build Windows x64 Installer Locally
```powershell
# Unsigned local build (no Authenticode certificate required)
$env:CSC_IDENTITY_AUTO_DISCOVERY = "false"
npm run dist:unsigned
npm run release:manifest
npm run release:verify
```
Output artifacts are written to `dist/`:
- `dist/DEATH-Clips-Setup-<version>-win-x64.exe`
- `dist/win-unpacked/DEATH Clips.exe`
- `dist/release-manifest.json`
- `dist/SHA256SUMS.txt`

---

## Local Whisper Model Setup

DEATH Clips never silently downloads AI models in the background:

1. Open **Pengaturan (Settings) → Transkrip Offline**.
2. Select a model suited to your RAM and language needs:
   - **`tiny` (~75 MB):** Fastest on low-RAM CPUs (best for quick English tests).
   - **`base` (~145 MB — Default):** Balanced speed and accuracy on CPU (`int8`).
   - **`small` (~480 MB):** Recommended for Indonesian (`id`) and mixed Indonesian/English speech.
3. Click **Download**. Once the `.complete` marker is written, transcription works 100% offline.

---

## How to Use DEATH Clips

### 1. Smart Clipping Workflow (Default)
1. Click **+ Buat klip** (or open **Proyek & Batch** for multi-video folders).
2. Choose your local video file (`MP4`, `MOV`, `MKV`, `WEBM`, `AVI`), output format (`Face 9:16`, `Gaming`, `Blur BG`, `Square`, `Landscape`), and content profile (`General`, `Podcast / Interview`, `Gaming`).
3. Leave **Mode Analisis & Transkrip** on **Smart Clipping (Kandidat Dulu · Default)**.
4. Click **Buat klip →**. DEATH Clips runs local audio/visual analysis first, selects top candidate windows, transcribes only those padded windows via Faster-Whisper, caches segments locally, and re-scores candidates.

### 2. Full Transcription Workflow
- Switch **Mode Analisis & Transkrip** to **Full Transcription** when you want a complete end-to-end transcript of the entire source file before scoring.
- Open any clip in **Editor Studio** to review diagnostic badges, edit individual transcript segments inline, or adjust language/audio preprocessing options.

### 3. Editing & Video Export Workflow
1. Open a candidate in **Editor Studio** to trim, split/merge segments, adjust speed (`0.5x–2.0x`), customize subtitles and hook captions, apply Frame Studio / branded RGBA overlays, or add transparent assets from the **Asset Library**.
2. Click **Simpan & render** for a single clip, or approve multiple candidates and run **Batch Render** via the **Render Queue**.
3. Track live FFmpeg render progress, cancel safely at any time, or inspect past renders in **Exports / History**.

---

## Storage Locations & Environment Overrides

DEATH Clips keeps mutable user data outside its installation folder (retaining the legacy `%APPDATA%\Klipku` default directory so existing users keep their projects and Whisper models across upgrades):

| Data | Default Location (Windows) | Optional Override Env Var |
|---|---|---|
| SQLite Database & Settings | `%APPDATA%\Klipku\klipku.db` | `DEATHCLIPS_DATA` (fallback: `KLIPKU_DATA`) |
| Offline Whisper Models | `%APPDATA%\Klipku\models\` | Stored inside `DEATHCLIPS_DATA\models\` |
| Exported Clips | `%USERPROFILE%\Videos\Klipku\` | `DEATHCLIPS_OUTPUT` (fallback: `KLIPKU_OUTPUT`) or Settings UI |
| Custom FFmpeg / FFprobe | Bundled `resources\engine\bin\` | `DEATHCLIPS_FFMPEG` / `DEATHCLIPS_FFPROBE` |

See `.env.example` for optional local override variables.

---

## Troubleshooting

- **FFmpeg not found or missing `ass` / `vstack` filters:** Open **Pengaturan → Runtime Diagnostics / Self-Test** to inspect the resolved binaries. Set `DEATHCLIPS_FFMPEG` and `DEATHCLIPS_FFPROBE` if using a custom FFmpeg build, or rerun `npm run engine:win`.
- **Slow transcription or high RAM usage:** Keep **Smart Clipping** enabled (default) and use the `tiny` or `base` Whisper model on 8 GB RAM machines.
- **Database backup before upgrading:** Copy `%APPDATA%\Klipku\klipku.db` before upgrading. Uninstalling or upgrading DEATH Clips does not delete your database, Whisper models, or exported videos.
- **Full User Guide:** See [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

---

## Privacy & Local Processing

- Local FastAPI backend listens strictly on `127.0.0.1` with an ephemeral port and random per-session token.
- Electron renderer runs with `sandbox: true`, `contextIsolation: true`, `nodeIntegration: false`, and strict navigation/file-open validation (`electron/security.js`).
- Source videos are read-only and never overwritten.

---

## Known Limitations

- **Windows x64 Primary Target:** Automated build, E2E verification, and NSIS packaging are currently verified on Windows 10/11 x64 (`scripts/fetch-engine.sh` provides macOS scaffolding, not yet E2E-packaged).
- **CPU Inference Speed:** Faster-Whisper runs on CPU (`int8`) for maximum compatibility across consumer laptops without requiring CUDA drivers; larger models (`small`/`medium`) take proportionally longer on older CPUs.
- **Unsigned Local Installer:** Local developer builds are unsigned; signed public binaries require an Authenticode certificate configured via CI (`WIN_CSC_LINK`).
- **GPL-3.0 FFmpeg Binary Distribution:** Source code in this repository is MIT-licensed and does not contain FFmpeg binaries; public binary installer releases bundling GPL-3.0 FFmpeg must comply with `docs/GPL_SOURCE_OFFER.md`.

---

## License & Third-Party Notices

- **License:** [MIT License](LICENSE) (`Copyright (c) 2026 Gerrio Irfan Pratama (DEATH Clips)` and `Copyright (c) 2026 Ray S (Original Klipku codebase)`).
- **Third-Party Licenses:** See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [docs/GPL_SOURCE_OFFER.md](docs/GPL_SOURCE_OFFER.md).

---

## Contributing & Security

- Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening pull requests.
- Report security issues privately as described in [SECURITY.md](SECURITY.md).
