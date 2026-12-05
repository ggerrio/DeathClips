# Security Policy — DEATH Clips

## Supported Versions

| Version | Supported |
|---|---|
| `2.3.x` | Yes |
| `< 2.3.0` | Upgrade to latest `2.3.x` |

## Local-First Security Model

DEATH Clips is designed as a **100% offline, local-first desktop application**:

- **Zero Cloud AI / Telemetry:** Video files, transcripts, databases, and renders stay strictly on your local machine. The only optional outbound network action is explicit user-triggered Whisper model downloads via Settings.
- **Loopback-Only Backend:** The local FastAPI engine binds exclusively to `127.0.0.1` on an ephemeral random port with a per-session 24-byte random authentication token.
- **Hardened Electron Renderer:** Runs with `sandbox: true`, `contextIsolation: true`, `nodeIntegration: false`, strict navigation allowlists (`electron/security.js`), and path-traversal guards on file-open IPC handlers.
- **Deterministic Build Inputs:** Bundled runtime artifacts (`scripts/fetch-engine.ps1`) verify SHA-256 checksums and fail closed on mismatch. Release packages ship `SHA256SUMS.txt` and `release-manifest.json`.

## Reporting a Vulnerability

If you discover a security vulnerability in DEATH Clips:

1. **Do not** open a public GitHub Issue containing exploit details or sensitive data.
2. Report it privately using GitHub Security Advisories on `https://github.com/ggerrio/DeathClips/security/advisories/new` (or contact the maintainer directly via GitHub).
3. Include steps to reproduce, affected version, and OS details. We will acknowledge reports promptly and coordinate a fix before public disclosure.
