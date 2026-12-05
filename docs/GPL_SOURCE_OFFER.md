# GNU GPL v3.0 Corresponding Source Notice (Bundled FFmpeg)

This notice applies to the standalone `ffmpeg.exe` and `ffprobe.exe` executables bundled inside the DEATH Clips Windows distribution (`resources/engine/bin/`).

---

## 1. Bundled Binary Provenance

- **Executable:** `ffmpeg.exe` and `ffprobe.exe`
- **Upstream Release:** `ffmpeg-7.1-essentials_build.zip` from `GyanD/codexffmpeg` release tag `7.1`:
  - `https://github.com/GyanD/codexffmpeg/releases/tag/7.1`
- **Pinned Archive SHA-256:** `fa7d4d7e795db0e2503f49f105f46ed5852386f0cfdd819899be3b65ebde24fc` (`92,100,272` bytes)
- **License:** GNU General Public License, Version 3.0 (full text shipped in `engine/licenses/FFMPEG-LICENSE.txt`).
- **Build Configuration (observed from `ffmpeg -version`):**
  ```text
  ffmpeg version 7.1-essentials_build-www.gyan.dev Copyright (c) 2000-2024 the FFmpeg developers
  built with gcc 14.2.0 (Rev1, Built by MSYS2 project)
  configuration: --enable-gpl --enable-version3 --enable-static --disable-w32threads --disable-autodetect
  --enable-fontconfig --enable-iconv --enable-gnutls --enable-libxml2 --enable-gmp --enable-bzlib
  --enable-lzma --enable-zlib --enable-libsrt --enable-libssh --enable-libzmq --enable-avisynth
  --enable-sdl2 --enable-libwebp --enable-libx264 --enable-libx265 --enable-libxvid --enable-libaom
  --enable-libopenjpeg --enable-libvpx --enable-mediafoundation --enable-libass --enable-libfreetype
  --enable-libfribidi --enable-libharfbuzz --enable-libvidstab --enable-libvmaf --enable-libzimg
  --enable-amf --enable-cuda-llvm --enable-cuvid --enable-dxva2 --enable-d3d11va --enable-d3d12va
  --enable-ffnvcodec --enable-libvpl --enable-nvdec --enable-nvenc --enable-vaapi --enable-libgme
  --enable-libopenmpt --enable-libopencore-amrwb --enable-libmp3lame --enable-libtheora
  --enable-libvo-amrwbenc --enable-libgsm --enable-libopencore-amrnb --enable-libopus
  --enable-libspeex --enable-libvorbis --enable-librubberband
  ```

---

## 2. Corresponding Source Retrieval & Distribution Requirement (GPL-3.0 §6)

DEATH Clips does **not** modify FFmpeg or any of its statically linked libraries; it redistributes the unmodified upstream `GyanD/codexffmpeg` 7.1 essentials binaries as standalone executables.

### Upstream Source References
1. **FFmpeg 7.1 Source Code:**
   - Official archive: `https://ffmpeg.org/releases/ffmpeg-7.1.tar.xz`
   - Git tag: `https://git.ffmpeg.org/gitweb/ffmpeg.git/shortlog/refs/tags/n7.1`
2. **Build Recipe & Static Library Source Manifest (`GyanD/codexffmpeg`):**
   - `https://github.com/GyanD/codexffmpeg/releases/tag/7.1`
   - `https://www.gyan.dev/ffmpeg/builds/` (documents the MSYS2 / MinGW-w64 toolchain and exact library versions built into `7.1-essentials_build`).

### Important Public-Distribution Requirement (Compliance Note)
Under **GPL-3.0 Section 6(d)**, merely pointing to an upstream third-party URL may not by itself satisfy a distributor's obligation if the distributor hosts binary downloads directly without hosting (or guaranteeing equivalent availability of) the **complete Corresponding Source** for the exact binary version distributed (including FFmpeg 7.1 and the source code of all statically linked GPL/LGPL libraries such as `libx264`, `libx265`, `libxvid`, `libass`, etc., plus build scripts).

**Before any public binary release of `DEATH-Clips-Setup-*.exe`:**
1. Mirror/archive the exact Corresponding Source tarball(s) alongside the GitHub Release (or on the same download server) for at least as long as the binary is offered, **OR**
2. Replace the bundled GPL-3.0 FFmpeg build with an LGPL-only build (and verify LGPL §4 dynamic-linking/relinking requirements), **AND**
3. Have a qualified open-source legal reviewer confirm compliance if distributing commercially or broadly to third parties.

This repository does **not** fabricate source archives or claim legal certification.
