# Verify packaged Windows desktop build independently of the repository directory.
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$unpacked = Join-Path $root 'dist\win-unpacked'
if (-not (Test-Path (Join-Path $unpacked 'Klipku.exe'))) {
  throw "dist\win-unpacked\Klipku.exe not found. Run 'npm run dist' first."
}

$cleanRoot = Join-Path $env:TEMP ("klipku-pkg-verify-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$appDir = Join-Path $cleanRoot 'app'
$dataDir = Join-Path $cleanRoot 'data'
$outDir = Join-Path $cleanRoot 'out'
$mediaDir = Join-Path $cleanRoot 'media'

try {
  Write-Host "1. Copying dist\win-unpacked to clean external location: $appDir"
  Copy-Item -Recurse -Force $unpacked $appDir
  New-Item -ItemType Directory -Force $dataDir, $outDir, $mediaDir | Out-Null

  $exe = Join-Path $appDir 'Klipku.exe'
  $eng = Join-Path $appDir 'resources\engine'
  $py  = Join-Path $eng 'python\python.exe'
  $ff  = Join-Path $eng 'bin\ffmpeg.exe'
  $yn  = Join-Path $eng 'models\face_detection_yunet_2023mar.onnx'
  $srv = Join-Path $eng 'backend\server.py'

  foreach ($p in @($exe, $py, $ff, $yn, $srv)) {
    if (-not (Test-Path $p)) { throw "Missing packaged file: $p" }
  }
  Write-Host "   All required packaged binaries & assets present."

  Write-Host "2. Launching real packaged Klipku.exe from clean directory (isolated KLIPKU_DATA / KLIPKU_OUTPUT)..."
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $exe
  $psi.WorkingDirectory = $appDir
  $psi.UseShellExecute = $false
  $psi.EnvironmentVariables['KLIPKU_DATA'] = $dataDir
  $psi.EnvironmentVariables['KLIPKU_OUTPUT'] = $outDir
  $proc = [System.Diagnostics.Process]::Start($psi)

  # Wait up to 20s for klipku.db to be created in KLIPKU_DATA (proves Electron started bundled backend & passed /health)
  $dbFile = Join-Path $dataDir 'klipku.db'
  $ready = $false
  for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    if ($proc.HasExited) {
      throw "Packaged Klipku.exe exited prematurely with code $($proc.ExitCode)"
    }
    if (Test-Path $dbFile) {
      $ready = $true
      break
    }
  }
  if (-not $ready) {
    throw "Packaged Klipku.exe did not initialize klipku.db within 20s"
  }
  Write-Host "   Packaged Klipku.exe started bundled backend and initialized DB at $dbFile"

  # Verify no DB or mutable files were written inside appDir
  if (Test-Path (Join-Path $appDir 'klipku.db')) {
    throw "Mutable klipku.db was written inside installation directory!"
  }

  # Verify bundled python child process is running from appDir
  $pyProcs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object { $_.ExecutablePath -eq $py }
  if (-not $pyProcs) {
    throw "Expected bundled python.exe child process from $py not found!"
  }
  Write-Host "   Verified active bundled python.exe PID(s): $(($pyProcs.ProcessId) -join ', ')"

  # Close main window gracefully and wait for exit
  Write-Host "3. Closing packaged Klipku.exe cleanly and checking for orphaned child processes..."
  $null = $proc.CloseMainWindow()
  if (-not $proc.WaitForExit(10000)) {
    $proc.Kill()
    $proc.WaitForExit(5000) | Out-Null
  }
  Start-Sleep -Seconds 1
  $orphanPy = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object { $_.ExecutablePath -eq $py }
  $orphanFf = Get-CimInstance Win32_Process -Filter "Name = 'ffmpeg.exe'" | Where-Object { $_.ExecutablePath -eq $ff }
  if ($orphanPy -or $orphanFf) {
    throw "Orphaned child process survived shutdown! python=$($orphanPy.ProcessId) ffmpeg=$($orphanFf.ProcessId)"
  }
  Write-Host "   Clean shutdown verified: 0 orphaned python.exe / ffmpeg.exe processes."

  # 4. Full E2E workflow + restart persistence against the packaged engine outside the repo
  Write-Host "4. Running full E2E workflow (project -> import -> analyze -> review gate -> approve -> render -> restart persistence) from packaged engine..."
  $e2eCode = @'
import os, subprocess, sys, time
from pathlib import Path

eng = Path(os.environ["KLIPKU_ENGINE"])
sys.path.insert(0, str(eng / "backend"))
import config, db, proc, server
from fastapi.testclient import TestClient

media = Path(os.environ["VERIFY_MEDIA"])
vid = media / "pkg_clip_test.mp4"
subprocess.run([
    str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=35",
    "-f", "lavfi", "-i", "sine=frequency=520:duration=35",
    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-shortest", str(vid),
], check=True)

headers = {"X-Klipku-Token": os.environ["KLIPKU_TOKEN"]}
with TestClient(server.app) as client:
    pr = client.post("/projects", headers=headers, json={"name": "Clean Pkg Project", "content_profile": "general"})
    assert pr.status_code == 200, pr.text
    pid = pr.json()["id"]

    imp = client.post(f"/projects/{pid}/import", headers=headers, json={"file_paths": [str(vid)], "format": "face916", "resolution": "720p"})
    assert imp.status_code == 200, imp.text
    bid = imp.json().get("id") or (imp.json().get("batch") or {}).get("id") or imp.json().get("batch_id")
    for _ in range(120):
        b = client.get(f"/batches/{bid}", headers=headers).json()
        if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
            break
        time.sleep(0.4)
    assert b["status"] == "completed", b

    cands = client.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"]
    assert len(cands) >= 1
    cid = cands[0]["id"]

    # Review gate must reject unapproved
    assert client.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": [cid]}).status_code == 409
    assert client.patch(f"/clips/{cid}/review", headers=headers, json={"review_status": "approved"}).status_code == 200

    br = client.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": [cid]})
    assert br.status_code == 200, br.text
    rbid = br.json().get("id") or (br.json().get("batch") or {}).get("id") or br.json().get("batch_id")
    for _ in range(120):
        rb = client.get(f"/batches/{rbid}", headers=headers).json()
        if rb["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
            break
        time.sleep(0.4)
    assert rb["status"] == "completed", rb
    out_path = Path(db.one("SELECT output_path FROM clips WHERE id=?", (cid,))["output_path"])
    assert out_path.is_file() and out_path.stat().st_size > 1000
    info = proc.probe(out_path)
    assert (info["width"], info["height"]) == (720, 1280)

# Restart verification: new TestClient lifespan reads persisted project & clip
with TestClient(server.app) as client2:
    pj = client2.get("/projects", headers=headers).json()
    projs = pj.get("projects", pj) if isinstance(pj, dict) else pj
    assert any(p["id"] == pid for p in projs), "Project did not persist across restart"
    cands2 = client2.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"]
    assert any(c["id"] == cid and c["review_status"] == "approved" and c["status"] == "done" for c in cands2)

print("PACKAGED_E2E_OK", pid, cid, str(out_path))
'@
  $e2eScript = Join-Path $cleanRoot 'run_pkg_e2e.py'
  Set-Content -Path $e2eScript -Value $e2eCode -Encoding utf8

  $env:KLIPKU_ENGINE = $eng
  $env:KLIPKU_DATA = $dataDir
  $env:KLIPKU_OUTPUT = $outDir
  $env:KLIPKU_TOKEN = 'pkg-verify-token'
  $env:VERIFY_MEDIA = $mediaDir
  Push-Location $cleanRoot
  try {
    & $py $e2eScript
    if ($LASTEXITCODE -ne 0) { throw "Packaged E2E script failed with exit code $LASTEXITCODE" }
  } finally {
    Pop-Location
  }

  Write-Host "ALL PACKAGED VERIFICATION CHECKS PASSED!"
} finally {
  Remove-Item -Recurse -Force $cleanRoot -ErrorAction SilentlyContinue
}
