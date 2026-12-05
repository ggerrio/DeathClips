# DEATH Clips - deterministic production backend synchronization & preflight hygiene check.
# Copies production backend/*.py and backend/*.sql into engine/backend/,
# excluding test modules (test_*.py, *_test.py), fixtures, and temporary logs.
# Fails closed if any prohibited dev/test artifact remains in engine/backend/.
param(
  [switch]$VerifyOnly
)
$ErrorActionPreference = 'Stop'

$root   = Split-Path -Parent $PSScriptRoot
$srcDir = Join-Path $root 'backend'
$dstDir = Join-Path $root 'engine\backend'

function Test-ExcludedBackendFile($name) {
  return (
    $name -like 'test_*.py' -or
    $name -like '*_test.py' -or
    $name -like '*_fixture*' -or
    $name -like '*.log' -or
    $name -like '*.tmp' -or
    $name -eq 'conftest.py'
  )
}

if (-not (Test-Path $srcDir)) {
  throw "Source backend directory not found: $srcDir"
}

if (-not $VerifyOnly) {
  New-Item -ItemType Directory -Force $dstDir | Out-Null
  # Remove any stale/deleted or excluded files from engine/backend/
  Get-ChildItem $dstDir -File -ErrorAction SilentlyContinue | ForEach-Object {
    $srcCandidate = Join-Path $srcDir $_.Name
    if ((Test-ExcludedBackendFile $_.Name) -or -not (Test-Path $srcCandidate)) {
      Remove-Item $_.FullName -Force
    }
  }
  # Copy only production .py and .sql modules
  Get-ChildItem $srcDir -File | Where-Object {
    ($_.Extension -eq '.py' -or $_.Extension -eq '.sql') -and -not (Test-ExcludedBackendFile $_.Name)
  } | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $dstDir $_.Name) -Force
  }
  # Also sync consolidated license docs if present
  $licDir = Join-Path $root 'engine\licenses'
  if (Test-Path $licDir) {
    if (Test-Path (Join-Path $root 'LICENSE')) {
      Copy-Item (Join-Path $root 'LICENSE') (Join-Path $licDir 'DEATHCLIPS-LICENSE.txt') -Force
      $legacyLic = Join-Path $licDir 'KLIPKU-LICENSE.txt'
      if (Test-Path $legacyLic) { Remove-Item $legacyLic -Force }
    }
    if (Test-Path (Join-Path $root 'THIRD_PARTY_NOTICES.md')) {
      Copy-Item (Join-Path $root 'THIRD_PARTY_NOTICES.md') (Join-Path $licDir 'THIRD_PARTY_NOTICES.md') -Force
    }
    if (Test-Path (Join-Path $root 'docs\GPL_SOURCE_OFFER.md')) {
      Copy-Item (Join-Path $root 'docs\GPL_SOURCE_OFFER.md') (Join-Path $licDir 'GPL_SOURCE_OFFER.md') -Force
    }
  }
}

# Preflight verification (runs in both sync and -VerifyOnly modes)
if (-not (Test-Path $dstDir)) {
  throw "Production engine/backend directory is missing: $dstDir"
}

$badFiles = Get-ChildItem $dstDir -File | Where-Object { Test-ExcludedBackendFile $_.Name }
if ($badFiles) {
  $names = ($badFiles | ForEach-Object { $_.Name }) -join ', '
  throw "Preflight failed: prohibited dev/test files found in engine/backend/: $names"
}

$expectedProd = Get-ChildItem $srcDir -File | Where-Object {
  ($_.Extension -eq '.py' -or $_.Extension -eq '.sql') -and -not (Test-ExcludedBackendFile $_.Name)
}
foreach ($f in $expectedProd) {
  $dstFile = Join-Path $dstDir $f.Name
  if (-not (Test-Path $dstFile)) {
    throw "Preflight failed: missing production file in engine/backend/: $($f.Name)"
  }
  $hSrc = (Get-FileHash $f.FullName -Algorithm SHA256).Hash
  $hDst = (Get-FileHash $dstFile -Algorithm SHA256).Hash
  if ($hSrc -ne $hDst) {
    throw "Preflight failed: stale production file in engine/backend/: $($f.Name)"
  }
}

Write-Host ("backend sync & preflight OK ({0} production files verified, 0 test artifacts)" -f $expectedProd.Count)
