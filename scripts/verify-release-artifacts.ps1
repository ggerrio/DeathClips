# DEATH Clips - verify built Windows x64 release artifacts, checksums, engine hygiene, licenses, and signing gate.
param(
  [switch]$RequireSigning
)
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $root 'dist'
$requireSign = $RequireSigning.IsPresent -or ($env:DEATHCLIPS_REQUIRE_SIGNING -eq '1') -or ($env:KLIPKU_REQUIRE_SIGNING -eq '1')

$manifestPath = Join-Path $dist 'release-manifest.json'
$sumsPath     = Join-Path $dist 'SHA256SUMS.txt'

if (-not (Test-Path $manifestPath)) { throw "Missing release-manifest.json in dist/" }
if (-not (Test-Path $sumsPath))     { throw "Missing SHA256SUMS.txt in dist/" }

$manifestRaw = Get-Content $manifestPath -Raw
if ($manifestRaw -match '[A-Za-z]:\\') {
  throw "Manifest sanitization failed: absolute Windows drive path detected."
}

$manifest = $manifestRaw | ConvertFrom-Json
$pkg = Get-Content (Join-Path $root 'package.json') -Raw | ConvertFrom-Json
if ($manifest.version -ne $pkg.version) {
  throw "Version mismatch: manifest=$($manifest.version) vs package.json=$($pkg.version)"
}

# 1. Verify every artifact SHA-256 and size
foreach ($art in $manifest.artifacts) {
  $target = if ($art.relative_path -eq 'THIRD_PARTY_NOTICES.md') {
    Join-Path $root $art.relative_path
  } else {
    Join-Path $dist $art.relative_path
  }
  if (-not (Test-Path $target)) { throw "Artifact missing: $($art.relative_path)" }
  $actualSize = (Get-Item $target).Length
  if ($actualSize -ne $art.size_bytes) {
    throw "Size mismatch for $($art.relative_path): expected $($art.size_bytes), got $actualSize"
  }
  $actualSha = (Get-FileHash $target -Algorithm SHA256).Hash.ToLower()
  if ($actualSha -ne $art.sha256.ToLower()) {
    throw "SHA-256 mismatch for $($art.relative_path): expected $($art.sha256), got $actualSha"
  }
}

# 2. Verify unpacked bundle contains ZERO test modules and ALL required license files
$unpackedBackend = Join-Path $dist 'win-unpacked\resources\engine\backend'
if (Test-Path $unpackedBackend) {
  $leaked = Get-ChildItem $unpackedBackend -File | Where-Object { $_.Name -like 'test_*.py' -or $_.Name -like '*_test.py' }
  if ($leaked) {
    throw ("Prohibited test files found in packaged bundle: " + (($leaked | ForEach-Object { $_.Name }) -join ', '))
  }
}

$unpackedLic = Join-Path $dist 'win-unpacked\resources\engine\licenses'
$requiredLicenses = @(
  'DEATHCLIPS-LICENSE.txt',
  'FFMPEG-LICENSE.txt',
  'GPL_SOURCE_OFFER.md',
  'THIRD_PARTY_NOTICES.md',
  'YUNET-LICENSE.txt',
  'OFL-Poppins.txt',
  'OFL-Anton.txt',
  'OFL-BebasNeue.txt',
  'OFL-ArchivoBlack.txt'
)
foreach ($lic in $requiredLicenses) {
  if (-not (Test-Path (Join-Path $unpackedLic $lic))) {
    throw "Missing required license file in packaged bundle: $lic"
  }
}

# 2b. Verify bundled DEATH Clips / NIGHTCROW CLIPS transparent assets exist & no preview test videos leaked
$unpackedAssets = Join-Path $dist 'win-unpacked\resources\engine\assets'
$requiredAssets = @(
  'metadata\inventory.json',
  'processed\transparent\nightcrow_clips_frame_full.png',
  'processed\transparent\nightcrow_clips_frame_base.png',
  'processed\transparent\nightcrow_clips_raven_layer.png',
  'processed\transparent\nightcrow_clips_title_layer.png',
  'processed\transparent\raven_headline_916_green_screen_transparent.png'
)
foreach ($relAsset in $requiredAssets) {
  if (-not (Test-Path (Join-Path $unpackedAssets $relAsset))) {
    throw "Missing required transparent asset in packaged bundle: $relAsset"
  }
}
if (Test-Path (Join-Path $unpackedAssets 'previews')) {
  throw "Development preview/test media directory leaked into packaged bundle: engine/assets/previews"
}

# 3. Verify Authenticode signing gate
$installer = Join-Path $dist ("DEATH-Clips-Setup-{0}-win-x64.exe" -f $pkg.version)
$appExe    = Join-Path $dist 'win-unpacked\DEATH Clips.exe'

foreach ($bin in @($appExe, $installer)) {
  if (Test-Path $bin) {
    $sig = Get-AuthenticodeSignature -FilePath $bin
    Write-Host ("Authenticode [{0}]: {1}" -f (Split-Path $bin -Leaf), $sig.Status)
    if ($requireSign -and $sig.Status -ne 'Valid') {
      throw "Signing gate FAILED: $(Split-Path $bin -Leaf) is not validly signed (Status=$($sig.Status))."
    }
  }
}

Write-Host ("Release verification OK (version={0}, artifacts={1}, require_signing={2}, signed={3})" -f $manifest.version, $manifest.artifacts.Count, $requireSign, $manifest.signing.signed)
