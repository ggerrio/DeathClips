# DEATH Clips - siapkan folder engine\ untuk dibundel ke installer.
# Dijalankan di mesin build (Windows x64), BUKAN di laptop user.
# Hasil: engine\python (embeddable + paket terkunci), engine\backend, engine\bin, engine\models, engine\fonts, engine\licenses
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$PY_VER        = '3.11.9'
$FF_VER        = '7.1'
$YUNET_COMMIT  = 'f12e12798e8314f7c074a6656816c048dcc95b7a'
$GFONTS_COMMIT = '3be84ecb1cb6f259e6766badc72d86fcb28f5232'
$GETPIP_COMMIT = '8c427468071b5d15717839ffd76c53a96df8b703'

# Expected SHA-256 digests (fail-closed verification before extraction/install):
# - python-3.11.9-embed-amd64.zip: independently verified via PSF official .sigstore bundle + MD5 on python.org
# - face_detection_yunet_2023mar.onnx: independently verified via OpenCV Zoo Git LFS oid sha256 at $YUNET_COMMIT
# - ffmpeg-7.1-essentials_build.zip: pinned to GyanD/codexffmpeg release tag 7.1 (92,100,272 bytes; tag has no upstream .sha256 asset)
# - get-pip.py & Google Fonts TTFs: pinned to immutable upstream Git commit SHAs above
$EXPECTED_SHA256 = @{
  'python-3.11.9-embed-amd64.zip'    = '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b'
  'get-pip.py'                       = '356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98'
  'ffmpeg-7.1-essentials_build.zip'  = 'fa7d4d7e795db0e2503f49f105f46ed5852386f0cfdd819899be3b65ebde24fc'
  'face_detection_yunet_2023mar.onnx'= '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'
  'Poppins-ExtraBold.ttf'            = 'f2ab17c1a63a0ecc12c2461848fc8a469395e3cd2d641803e889c643d9f958e1'
  'Poppins-SemiBold.ttf'             = 'd3bf1bdaf0550e83da9ac0b1d1d9fe6db086835a83aa28578e609a394b9a0286'
  'Anton-Regular.ttf'                = 'a4ba3a92350ebb031da0cb47630ac49eb265082ca1bc0450442f4a83ab947cab'
  'BebasNeue-Regular.ttf'            = '08e4623805102d819f58601e46e345648846075e363b2ceb23313c2d1c83ec73'
  'ArchivoBlack-Regular.ttf'         = 'dd9a89a019b4849f66ab75455fe7bdf931311042cbb0f0f97acc061539703180'
}

$root   = Split-Path -Parent $PSScriptRoot
$engine = Join-Path $root 'engine'
$dl     = Join-Path $root '.download'

Remove-Item $engine -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $engine, $dl, "$engine\bin", "$engine\models", "$engine\fonts", "$engine\licenses" | Out-Null

function Assert-Sha256($filePath, $expectedHex, $label) {
  if (-not $expectedHex) {
    throw "Missing expected SHA-256 for '$label' (fail-closed)."
  }
  if (-not (Test-Path $filePath)) {
    throw "File not found for SHA-256 verification: $label"
  }
  $actual = (Get-FileHash $filePath -Algorithm SHA256).Hash.ToLower()
  if ($actual -ne $expectedHex.ToLower()) {
    Remove-Item $filePath -Force -ErrorAction SilentlyContinue
    throw "SHA-256 mismatch for '$label': expected $expectedHex, got $actual (corrupted file removed)."
  }
}

function Get-VerifiedFile($url, $out, $key, [switch]$OptionalHash) {
  if (-not (Test-Path $out)) {
    Write-Host "download $key"
    Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing
  }
  if (-not $OptionalHash) {
    Assert-Sha256 $out $EXPECTED_SHA256[$key] $key
  }
}

# 1. Python embeddable (official python.org, PSF-signed + Sigstore SHA-256 verified)
$pyZip = "$dl\python-$PY_VER-embed-amd64.zip"
Get-VerifiedFile "https://www.python.org/ftp/python/$PY_VER/python-$PY_VER-embed-amd64.zip" $pyZip "python-$PY_VER-embed-amd64.zip"
Expand-Archive $pyZip "$engine\python" -Force
$pth = Get-ChildItem "$engine\python\python*._pth" | Select-Object -First 1
@(
  "$($pth.BaseName).zip"
  '.'
  'Lib\site-packages'
  '..\backend'
  'import site'
) | Set-Content $pth.FullName -Encoding ascii
if (-not (Test-Path "$engine\python\$($pth.BaseName).zip")) { throw "zip stdlib tidak ditemukan untuk $($pth.Name)" }

# 2. pip + locked Python packages (exact versions in backend/requirements.lock)
$getPip = "$dl\get-pip.py"
Get-VerifiedFile "https://raw.githubusercontent.com/pypa/get-pip/$GETPIP_COMMIT/public/get-pip.py" $getPip 'get-pip.py'
& "$engine\python\python.exe" $getPip --no-warn-script-location
if ($LASTEXITCODE -ne 0) { throw 'get-pip gagal' }
$reqFile = if (Test-Path "$root\backend\requirements.lock") { "$root\backend\requirements.lock" } else { "$root\backend\requirements.txt" }
& "$engine\python\python.exe" -m pip install --no-warn-script-location --only-binary=:all: -r $reqFile
if ($LASTEXITCODE -ne 0) { throw 'pip install gagal' }
& "$engine\python\python.exe" -m pip uninstall -y pip setuptools wheel
Remove-Item "$engine\python\Scripts" -Recurse -Force -ErrorAction SilentlyContinue

# 3. ffmpeg + ffprobe (gyan.dev essentials v7.1, GPL-3.0, includes libass & libx264)
$ffZip = "$dl\ffmpeg-$FF_VER-essentials_build.zip"
Get-VerifiedFile "https://github.com/GyanD/codexffmpeg/releases/download/$FF_VER/ffmpeg-$FF_VER-essentials_build.zip" $ffZip "ffmpeg-$FF_VER-essentials_build.zip"
Expand-Archive $ffZip "$dl\ffmpeg" -Force
$ffBin = Get-ChildItem "$dl\ffmpeg" -Recurse -Filter ffmpeg.exe | Select-Object -First 1
Copy-Item $ffBin.FullName, (Join-Path $ffBin.DirectoryName 'ffprobe.exe') "$engine\bin\"
$filters = & "$engine\bin\ffmpeg.exe" -hide_banner -filters 2>&1 | Out-String
if ($filters -notmatch ' ass ' -or $filters -notmatch ' vstack ') { throw 'ffmpeg tidak punya filter ass/vstack' }

# 4. YuNet face detection model (OpenCV Zoo, Apache-2.0, commit-pinned & LFS SHA-256 verified)
$yunetDl = "$dl\face_detection_yunet_2023mar.onnx"
Get-VerifiedFile "https://media.githubusercontent.com/media/opencv/opencv_zoo/$YUNET_COMMIT/models/face_detection_yunet/face_detection_yunet_2023mar.onnx" $yunetDl 'face_detection_yunet_2023mar.onnx'
$yunet = "$engine\models\face_detection_yunet_2023mar.onnx"
Copy-Item $yunetDl $yunet -Force
Get-VerifiedFile "https://raw.githubusercontent.com/opencv/opencv_zoo/$YUNET_COMMIT/LICENSE" "$engine\licenses\YUNET-LICENSE.txt" 'YUNET-LICENSE.txt' -OptionalHash

# 5. Caption fonts (Google Fonts, SIL OFL 1.1, commit-pinned & SHA-256 verified + all 4 OFL licenses)
$fonts = @{
  'Poppins-ExtraBold.ttf'    = 'ofl/poppins/Poppins-ExtraBold.ttf'
  'Poppins-SemiBold.ttf'     = 'ofl/poppins/Poppins-SemiBold.ttf'
  'Anton-Regular.ttf'        = 'ofl/anton/Anton-Regular.ttf'
  'BebasNeue-Regular.ttf'    = 'ofl/bebasneue/BebasNeue-Regular.ttf'
  'ArchivoBlack-Regular.ttf' = 'ofl/archivoblack/ArchivoBlack-Regular.ttf'
}
foreach ($f in $fonts.GetEnumerator()) {
  Get-VerifiedFile "https://raw.githubusercontent.com/google/fonts/$GFONTS_COMMIT/$($f.Value)" "$dl\$($f.Key)" $f.Key
  Copy-Item "$dl\$($f.Key)" "$engine\fonts\" -Force
}
$oflLicenses = @{
  'OFL-Poppins.txt'      = 'ofl/poppins/OFL.txt'
  'OFL-Anton.txt'        = 'ofl/anton/OFL.txt'
  'OFL-BebasNeue.txt'    = 'ofl/bebasneue/OFL.txt'
  'OFL-ArchivoBlack.txt' = 'ofl/archivoblack/OFL.txt'
}
foreach ($lic in $oflLicenses.GetEnumerator()) {
  Get-VerifiedFile "https://raw.githubusercontent.com/google/fonts/$GFONTS_COMMIT/$($lic.Value)" "$engine\fonts\$($lic.Key)" $lic.Key -OptionalHash
  Copy-Item "$engine\fonts\$($lic.Key)" "$engine\licenses\$($lic.Key)" -Force
}

# 6. Production backend sync (strictly excludes test_*.py / *_test.py) + license files
$ffLic = Get-ChildItem "$dl\ffmpeg" -Recurse -Filter 'LICENSE*' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($ffLic) { Copy-Item $ffLic.FullName "$engine\licenses\FFMPEG-LICENSE.txt" -Force }
& "$PSScriptRoot\sync-backend.ps1"
if ($LASTEXITCODE -ne 0) { throw 'sync-backend preflight gagal' }

# 7. Quick smoke check with bundled Python
& "$engine\python\python.exe" -c "import fastapi, uvicorn, cv2, numpy, httpx, faster_whisper, ctranslate2; det = cv2.FaceDetectorYN.create(r'$yunet', '', (320, 320)); assert det is not None; print('imports+yunet ok', cv2.__version__, faster_whisper.__version__)"
if ($LASTEXITCODE -ne 0) { throw 'import/yunet test gagal' }
& "$engine\bin\ffprobe.exe" -version | Select-Object -First 1
if ($LASTEXITCODE -ne 0) { throw 'ffprobe test gagal' }

# 8. Reject unexpected executables in engine bundle
$expected = @('python.exe','pythonw.exe','ffmpeg.exe','ffprobe.exe')
$extra = Get-ChildItem $engine -Recurse -Filter *.exe | Where-Object { $expected -notcontains $_.Name }
if ($extra) { throw ("exe tambahan di bundle: " + ($extra.FullName -join ', ')) }

$size = (Get-ChildItem $engine -Recurse | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("engine siap: {0:N0} MB" -f $size)
