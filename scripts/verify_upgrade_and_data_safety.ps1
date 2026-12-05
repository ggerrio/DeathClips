# Phase 5F: Isolated Install / Upgrade / Uninstall User-Data Preservation Verification.
# Uses a completely isolated temp directory; never touches real user %APPDATA%\Klipku or %USERPROFILE%\Videos\Klipku.
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$unpacked = Join-Path $root 'dist\win-unpacked'
if (-not (Test-Path (Join-Path $unpacked 'Klipku.exe'))) {
  throw "dist\win-unpacked\Klipku.exe not found."
}

$iso = Join-Path $env:TEMP ("klipku-upgrade-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$installDir = Join-Path $iso 'InstallDir'
$dataDir    = Join-Path $iso 'UserData'
$outDir     = Join-Path $iso 'UserExports'
$mediaDir   = Join-Path $iso 'UserMedia'

try {
  New-Item -ItemType Directory -Force $dataDir, $outDir, $mediaDir | Out-Null

  # Step 1: Initial install
  Write-Host "1. Installing packaged app into isolated directory: $installDir"
  Copy-Item -Recurse -Force $unpacked $installDir

  # Step 2: Create project, import, analyze, approve, render into UserData / UserExports
  $py = Join-Path $installDir 'resources\engine\python\python.exe'
  $eng = Join-Path $installDir 'resources\engine'
  $env:KLIPKU_ENGINE = $eng
  $env:KLIPKU_DATA = $dataDir
  $env:KLIPKU_OUTPUT = $outDir
  $env:KLIPKU_TOKEN = 'upgrade-test-token'
  $env:TEST_MEDIA_DIR = $mediaDir

  $phase1 = @'
import json, os, subprocess, sys, time
from pathlib import Path
eng = Path(os.environ["KLIPKU_ENGINE"])
sys.path.insert(0, str(eng / "backend"))
import config, db, server
from fastapi.testclient import TestClient

vid = Path(os.environ["TEST_MEDIA_DIR"]) / "keep_source.mp4"
subprocess.run([
    str(config.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=35",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=35",
    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-shortest", str(vid),
], check=True)
orig_size = vid.stat().st_size

headers = {"X-Klipku-Token": os.environ["KLIPKU_TOKEN"]}
with TestClient(server.app) as c:
    p = c.post("/projects", headers=headers, json={"name": "Upgrade Persistence Project", "content_profile": "general"}).json()
    pid = p["id"]
    imp = c.post(f"/projects/{pid}/import", headers=headers, json={"file_paths": [str(vid)], "format": "face916", "resolution": "720p"}).json()
    bid = imp.get("id") or imp.get("batch_id")
    for _ in range(120):
        b = c.get(f"/batches/{bid}", headers=headers).json()
        if b["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
            break
        time.sleep(0.4)
    assert b["status"] == "completed", b
    cands = c.get(f"/projects/{pid}/candidates", headers=headers).json()["candidates"]
    cid = cands[0]["id"]
    assert c.patch(f"/clips/{cid}/review", headers=headers, json={"review_status": "approved"}).status_code == 200
    rb = c.post(f"/projects/{pid}/batch-render", headers=headers, json={"clip_ids": [cid]}).json()
    rbid = rb.get("id") or rb.get("batch_id")
    for _ in range(120):
        r = c.get(f"/batches/{rbid}", headers=headers).json()
        if r["status"] in ("completed", "completed_with_errors", "failed", "cancelled"):
            break
        time.sleep(0.4)
    assert r["status"] == "completed", r
    out_path = db.one("SELECT output_path FROM clips WHERE id=?", (cid,))["output_path"]
    assert Path(out_path).is_file()
    assert vid.stat().st_size == orig_size, "Source media was modified!"
    Path(os.environ["KLIPKU_DATA"], "state.json").write_text(json.dumps({"pid": pid, "cid": cid, "out": out_path}), encoding="utf-8")
print("PRE_UPGRADE_OK")
'@
  $s1 = Join-Path $iso 'step1.py'
  Set-Content -Path $s1 -Value $phase1 -Encoding utf8
  & $py $s1
  if ($LASTEXITCODE -ne 0) { throw "Pre-upgrade step failed" }

  # Step 3: Simulate in-place upgrade (wipe InstallDir and copy fresh build)
  Write-Host "2. Simulating in-place upgrade (replacing InstallDir while keeping UserData & UserExports)..."
  Remove-Item -Recurse -Force $installDir
  Copy-Item -Recurse -Force $unpacked $installDir

  # Step 4: Verify existing DB, project, approved clip, and exported file survive upgrade intact
  $phase2 = @'
import json, os, sys
from pathlib import Path
eng = Path(os.environ["KLIPKU_ENGINE"])
sys.path.insert(0, str(eng / "backend"))
import server
from fastapi.testclient import TestClient

st = json.loads((Path(os.environ["KLIPKU_DATA"]) / "state.json").read_text(encoding="utf-8"))
headers = {"X-Klipku-Token": os.environ["KLIPKU_TOKEN"]}
with TestClient(server.app) as c:
    projs = c.get("/projects", headers=headers).json()["projects"]
    assert any(p["id"] == st["pid"] and p["name"] == "Upgrade Persistence Project" for p in projs)
    cands = c.get(f"/projects/{st['pid']}/candidates", headers=headers).json()["candidates"]
    assert any(x["id"] == st["cid"] and x["review_status"] == "approved" and x["status"] == "done" for x in cands)
    assert Path(st["out"]).is_file(), "Export file lost during upgrade!"
print("POST_UPGRADE_OK")
'@
  $s2 = Join-Path $iso 'step2.py'
  Set-Content -Path $s2 -Value $phase2 -Encoding utf8
  & $py $s2
  if ($LASTEXITCODE -ne 0) { throw "Post-upgrade verification failed" }

  # Step 5: Simulate uninstall (remove InstallDir completely) and verify UserData + UserExports remain intact
  Write-Host "3. Simulating uninstall (removing InstallDir) and verifying user DB & exports remain intact..."
  Remove-Item -Recurse -Force $installDir
  if (-not (Test-Path (Join-Path $dataDir 'klipku.db'))) { throw "klipku.db missing after uninstall!" }
  $exports = Get-ChildItem -Recurse -Filter *.mp4 $outDir
  if (-not $exports) { throw "Rendered MP4 exports missing after uninstall!" }
  Write-Host "UPGRADE_AND_UNINSTALL_SAFETY_OK (DB intact, $($exports.Count) export(s) preserved)"
} finally {
  Remove-Item -Recurse -Force $iso -ErrorAction SilentlyContinue
}
