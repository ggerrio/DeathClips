# DEATH Clips Local Video Clipping Studio — User & Operations Guide

DEATH Clips is a **100% local desktop video clipping studio** for Windows. All media analysis, deterministic candidate scoring, review, and FFmpeg rendering run locally on your machine — **no cloud AI, no API keys, no local LLM, and no silent media uploads**.

---

## 1. Offline vs. One-Time Download Features

| Feature | Works Immediately Offline? | Notes |
|---|---|---|
| Project creation & recursive local folder scanning | **Yes** | Uses bundled `ffprobe` |
| Audio energy, silence & visual motion/scene analysis | **Yes** | Uses bundled `ffmpeg` + OpenCV |
| Deterministic multimodal candidate scoring & review | **Yes** | Profiles: `general`, `podcast`, `gaming` |
| Face tracking & Gaming facecam detection (YuNet) | **Yes** | Bundled `face_detection_yunet_2023mar.onnx`; falls back to center crop if unavailable |
| Editor Studio, timeline, captions & 5-format FFmpeg rendering | **Yes** | Uses bundled `ffmpeg` + caption fonts |
| Offline Speech Transcription (Faster-Whisper) | **After one-time model download** | Downloaded explicitly in **Settings → Transkrip Offline**; 100% offline thereafter |

---

## 2. System Requirements, Installation & First Run (Windows 10/11 x64)

- **Supported OS:** Windows 11 x64 or Windows 10 x64 (22H2+).
- **Hardware:** 8 GB RAM minimum (16 GB recommended for multi-video batches or Whisper `small`), ~1.5 GB free disk space for the app + runtime plus space for local media/exports.

### Option A: Packaged Windows Build
1. Run `DEATH-Clips-Setup-2.3.1-win-x64.exe` (or launch `DEATH Clips.exe` from the unpacked directory). Installs per-user to `%LOCALAPPDATA%\Programs\DEATH Clips` without requiring administrator rights.
2. **SmartScreen Note (Unsigned RC Builds):** If you are running an unsigned local/release-candidate build, verify the installer's SHA-256 against `SHA256SUMS.txt` / `release-manifest.json`, then click **More info → Run anyway** if Windows SmartScreen prompts.
3. No terminal or manual FastAPI startup is required — Electron automatically starts the bundled local Python backend on `127.0.0.1` with a random port and per-session token, waits until `/health` is ready, and opens the studio window.
4. **Upgrades, Backup & Uninstall:** Before upgrading, back up `%APPDATA%\Klipku\klipku.db`. Upgrading or uninstalling DEATH Clips **does not delete** your projects, database, Whisper models, or exported videos. To roll back, restore your `klipku.db` backup and reinstall the prior installer.

### Option B: Developer Run from Source
```powershell
# 1. Build the local bundled engine (Python 3.11.9 + wheels + FFmpeg + YuNet + fonts)
npm run engine:win

# 2. Install Electron dependencies
npm ci

# 3. Launch desktop app
npm start
```

---

## 3. Data, Model & Export Storage Locations

DEATH Clips never writes mutable user data into its installation directory (preserving legacy `%APPDATA%\Klipku` paths for seamless upgrade compatibility):

- **App Data & SQLite Database:** `%APPDATA%\Klipku\klipku.db` (override with `DEATHCLIPS_DATA` or legacy `KLIPKU_DATA`)
- **Whisper Offline Models:** `%APPDATA%\Klipku\models\whisper-<tiny|base|small>\`
- **Default Export Folder:** `%USERPROFILE%\Videos\Klipku\` (override with `DEATHCLIPS_OUTPUT`, legacy `KLIPKU_OUTPUT`, or in Settings)
- **Source Videos:** Stay in your original folders and are never modified or overwritten.

---

## 4. Local Whisper Model Setup

1. Open **Settings → Transkrip Offline**.
2. Choose a model based on your available RAM:
   - **`tiny` (~75 MB, ≥1 GB free RAM):** Fastest; recommended on low-RAM laptops.
   - **`base` (~145 MB, ≥2 GB free RAM — Default):** Balanced speed and accuracy on CPU (`int8`).
   - **`small` (~480 MB, ≥4 GB free RAM):** Higher accuracy, slower on CPU.
3. Click **Download**. Once complete (`.complete` marker written), disconnect from the internet if desired — transcription runs 100% offline.
4. DEATH Clips never silently downloads models without your action.

---

## 5. FFmpeg Configuration

- In packaged builds, DEATH Clips automatically uses `resources/engine/bin/ffmpeg.exe` and `ffprobe.exe`.
- To use a custom FFmpeg build (must include `ass` and `vstack` filters), set:
  ```powershell
  $env:DEATHCLIPS_FFMPEG = "C:\path\to\ffmpeg.exe"
  $env:DEATHCLIPS_FFPROBE = "C:\path\to\ffprobe.exe"
  ```
- You can inspect resolved binaries, versions, Whisper readiness, and YuNet status at any time via `GET /runtime/status` or **Settings → Self-Test**.

---

## 6. Batch Workflow: Template → Scan → Analyze → Review → Render

1. **Create / Select Project & Workflow Template:** Open the **Projects & Batch** drawer, sort or filter active/archived projects, and create a project using a reusable **Workflow Template** (`General`, `Podcast`, `Gaming`, `Interview`, or custom templates). Applying a template sets default profile, clip duration, target count, and export preset — while always requiring manual human review before rendering.
2. **Scan Local Folder:** Click **Pick Folder** (or enter a folder path) and click **Scan**. Review discovered files, durations, resolutions, and duplicate badges before importing.
3. **Import, Analyze & Pipeline Funnel:** Select desired videos and click **Import & Analyze**. Batches run sequentially (`1` worker by default) with per-video failure isolation, priority controls (`Tinggi` / `Normal` / `Rendah`), status filters, and a live **Pipeline Funnel** (`Video · Analisis · Review · Disetujui · Gagal · Ekspor`) shown at the top of the project drawer.
4. **Review Candidates:** Open **Cross-Video Review**, inspect scores and multimodal signal breakdowns, star ★ favorites or add `#tags`, multi-select candidates for bulk approval/rejection or bulk export/subtitle preset application, and click **Open in Editor** to fine-tune trims, framing, or captions.
5. **Advanced Editing & Undo/Redo:** In **Editor Studio**, adjust boundaries on the timeline, configure ASS Caption FX (`Statis` / `Pop` / `Fade`, per-word or per-phrase highlight, alignment, drop shadow), review the live **Konfigurasi efektif** summary, and use keyboard shortcuts (`Space` play/pause, `←/→` ±1s, `Shift+←/→` ±5s, `Ctrl+Z` Undo, `Ctrl+Y` Redo, `Ctrl+S` Save).
6. **Reusable Export Presets & Batch Render:** Save reusable format/resolution/subtitle configurations under **4. Preset Ekspor**, set a project default preset, and click **Batch Render Disetujui** (or render individually in Editor Studio). Duplicate active render batches are prevented automatically (`HTTP 409`).
   - **Human Review Gate:** Unapproved (`pending` or `rejected`) candidates are strictly blocked (`HTTP 409`) across all render and export endpoints and will never auto-render.
   - Outputs are written to collision-safe project paths (`<output>/<project>/<session>_clip<id>_<format>_r<rev>.mp4`).
7. **Templates, Assets, Storage & Export History (Tab 5):** Open **5. Template, Aset & Ekspor** in the project drawer to:
   - Create, edit, apply, or delete custom **Workflow Templates** (built-in templates are protected).
   - Inspect **Source Assets** (`Tersedia` / `Hilang`) and **Relink** moved or renamed source videos without losing edits or candidate history.
   - Check **Storage Summary** and run **Safe Temp Cleanup** (cleans only stale `.work/` folders and `.part.mp4` files older than 5 minutes; never deletes source videos or completed exports, and is blocked while batch jobs are running).
   - Browse **Export History & Revisions**, verify output files on disk, and **Re-export** any approved clip into a new non-destructive revision (`r2`, `r3`, …).
   - **Archive / Restore** completed projects from the project header without deleting any database records or files.

---

## 7. Crash Recovery & Troubleshooting

- **Interrupted Batches After Crash/Power Loss:** On next startup, DEATH Clips automatically marks any previously running/queued sessions or batch items as `failed` with an explicit recovery message while preserving all completed items. Click **Retry** on the batch or individual item to resume.
- **YuNet Face Tracking Unavailable:** If OpenCV or `face_detection_yunet_2023mar.onnx` is missing or invalid, DEATH Clips logs a degradation notice and falls back safely to center-crop framing so clipping and rendering still succeed.
- **Low-Memory Warning During Whisper:** Close heavy apps or switch to the `tiny` model in Settings.
- **Backend Startup Error:** If Electron shows a startup error dialog, inspect the displayed backend log tail or verify `engine/python/python.exe` and `engine/bin/ffmpeg.exe` exist.

---

## 8. Licensing & Known Limitations

- **DEATH Clips Source Code:** MIT License (`LICENSE`).
- **Third-Party Notices:** See `THIRD_PARTY_NOTICES.md` (also bundled in `resources/engine/licenses/THIRD_PARTY_NOTICES.md`) for Electron, Python 3.11.9, OpenCV/YuNet (Apache-2.0), Google Fonts (SIL OFL 1.1), and Python package licenses.
- **Bundled FFmpeg (`GPL-3.0`):** See `docs/GPL_SOURCE_OFFER.md` (`resources/engine/licenses/GPL_SOURCE_OFFER.md`) for Corresponding Source details.
- **Known Limitations:** Offline Whisper transcription requires a one-time user-triggered model download; single-clip re-export (`POST /projects/{pid}/exports/reexport`) runs synchronously; safe temp cleanup is blocked while batch jobs are active and preserves files modified within the last 5 minutes.
