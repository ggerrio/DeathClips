# Third-Party Notices & Open-Source Licenses — DEATH Clips Local Video Clipping Studio

DEATH Clips is licensed under the **MIT License** (see `LICENSE` / `engine/licenses/DEATHCLIPS-LICENSE.txt`), preserving upstream copyright attribution to `Ray S` (original `creative273/klipku` MIT codebase) alongside `Gerrio Irfan Pratama` (DEATH Clips).  
The Windows desktop distribution bundles third-party software, models, and fonts under their respective open-source licenses. Each bundled component retains its own license and copyright notices.

> **Important Note on GPL-3.0 FFmpeg:** DEATH Clips invokes `ffmpeg.exe` and `ffprobe.exe` as standalone external processes (mere aggregation). The bundled FFmpeg binaries are licensed under **GNU GPL v3.0**; see Section 1 below and `docs/GPL_SOURCE_OFFER.md` (`engine/licenses/GPL_SOURCE_OFFER.md`) for full Corresponding Source details.

---

## 1. FFmpeg & FFprobe (GNU GPL v3.0)

- **Component:** `ffmpeg.exe`, `ffprobe.exe`
- **Build Provenance:** `ffmpeg version 7.1-essentials_build-www.gyan.dev` (from `https://github.com/GyanD/codexffmpeg/releases/tag/7.1`)
- **License:** **GNU General Public License v3.0 (GPL-3.0)** (compiled with `--enable-gpl --enable-version3 --enable-static` including `libx264`, `libx265`, `libxvid`, `libass`, `libfreetype`, `libfribidi`, `libharfbuzz`, `libopus`, `libvpx`, `libaom`, `libmp3lame`, `libvorbis`, `libwebp`, `gnutls`, etc.)
- **Full License Text Shipped:** `engine/licenses/FFMPEG-LICENSE.txt`
- **Corresponding Source:** See `docs/GPL_SOURCE_OFFER.md` (bundled as `engine/licenses/GPL_SOURCE_OFFER.md`) for exact source retrieval instructions, upstream FFmpeg 7.1 source references, and the GPL-3.0 §6 corresponding-source notice.

---

## 2. Bundled Fonts (SIL Open Font License 1.1)

All caption fonts bundled in `engine/fonts/` are sourced from Google Fonts (pinned commit `3be84ecb1cb6f259e6766badc72d86fcb28f5232`) under the **SIL Open Font License, Version 1.1**:

| Font Files | Family | License File Shipped |
|---|---|---|
| `Poppins-ExtraBold.ttf`, `Poppins-SemiBold.ttf` | Poppins | `engine/licenses/OFL-Poppins.txt` (also `engine/fonts/OFL-Poppins.txt` and `ui/fonts/OFL-Poppins.txt`) |
| `Anton-Regular.ttf` | Anton | `engine/licenses/OFL-Anton.txt` (also `engine/fonts/OFL-Anton.txt`) |
| `BebasNeue-Regular.ttf` | Bebas Neue | `engine/licenses/OFL-BebasNeue.txt` (also `engine/fonts/OFL-BebasNeue.txt`) |
| `ArchivoBlack-Regular.ttf` | Archivo Black | `engine/licenses/OFL-ArchivoBlack.txt` (also `engine/fonts/OFL-ArchivoBlack.txt`) |

---

## 3. Computer Vision & Face Detection Model

- **OpenCV (`opencv-python-headless 4.10.0.84`):** Apache License 2.0 (license metadata included in `engine/python/Lib/site-packages/opencv_python_headless-4.10.0.84.dist-info/`).
- **YuNet Face Detection Model (`face_detection_yunet_2023mar.onnx`):**
  - **Source:** OpenCV Zoo (`https://github.com/opencv/opencv_zoo`, commit `f12e12798e8314f7c074a6656816c048dcc95b7a`, Git LFS SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`)
  - **License:** Apache License 2.0 (`engine/licenses/YUNET-LICENSE.txt`).

---

## 4. Desktop Shell & Runtime

- **Electron (`33.2.1`), Chromium, Node.js, V8:** MIT / BSD / various open-source licenses. Full texts are bundled automatically in the application directory as `LICENSE.electron.txt` and `LICENSES.chromium.html`.
- **Python (`3.11.9` Windows x64 Embeddable Package):** Python Software Foundation License Version 2 (`PSF-2.0`), shipped in `engine/python/LICENSE.txt`.

---

## 5. Bundled Python Packages (`backend/requirements.lock`)

All Python packages are installed from official PyPI binary wheels (`--only-binary=:all:`). Each package's full license text is preserved inside its `.dist-info` directory under `engine/python/Lib/site-packages/`:

| Package | Version | License | Notes |
|---|---|---|---|
| `faster-whisper` | `1.2.1` | MIT | Local Whisper inference engine (models downloaded separately by user from Hugging Face `Systran/faster-whisper-*`, MIT) |
| `ctranslate2` | `4.9.1` | MIT | Fast CPU inference runtime |
| `onnxruntime` | `1.32.0` | MIT | ONNX execution runtime |
| `fastapi` | `0.115.6` | MIT | Local loopback API framework |
| `starlette` | `0.41.3` | BSD-3-Clause | ASGI toolkit |
| `uvicorn` | `0.34.0` | BSD-3-Clause | ASGI server |
| `pydantic` / `pydantic_core` | `2.14.4` / `2.50.5` | MIT | Data validation |
| `httpx` / `httpcore` | `0.28.1` / `1.0.9` | BSD-3-Clause | Used strictly for explicit user-triggered Whisper model downloads |
| `httpx2` / `httpcore2` | `2.17.0` / `2.17.0` | BSD-3-Clause | Transitive dependency |
| `av` (PyAV) | `18.1.1` | BSD-3-Clause | Pythonic bindings to FFmpeg; binary wheel bundles LGPL-2.1+ FFmpeg shared libraries in `av.libs/` (source available via PyAV / FFmpeg upstream) |
| `numpy` | `2.1.3` | BSD-3-Clause | Numerical arrays |
| `huggingface_hub` / `hf-xet` | `2.5.0` / `1.8.0` | Apache-2.0 | Transitive dependency of `faster-whisper` |
| `tokenizers` | `0.23.3` | Apache-2.0 | Fast tokenizer bindings |
| `certifi` | `2026.11.20` | **MPL-2.0** | Mozilla CA bundle (source available at `https://github.com/certifi/python-certifi`) |
| `tqdm` | `4.70.1` | **MPL-2.0 AND MIT** | Progress utility (source available at `https://github.com/tqdm/tqdm`) |
| `flatbuffers` | `25.12.19` | Apache-2.0 | Serialization library |
| `protobuf` | `7.36.2` | BSD-3-Clause | Protocol buffers |
| `PyYAML` | `6.0.4` | MIT | YAML parser |
| `anyio`, `annotated-types`, `colorama`, `filelock`, `h11`, `truststore`, `typing-inspection` | pinned in `requirements.lock` | MIT / BSD-3-Clause | Standard supporting libraries |
| `click`, `fsspec`, `idna` | pinned in `requirements.lock` | BSD-3-Clause | Standard supporting libraries |
| `packaging` | `26.4` | Apache-2.0 OR BSD-2-Clause | Version utilities |
| `typing_extensions` | `4.16.0` | PSF-2.0 | Typing backports |
