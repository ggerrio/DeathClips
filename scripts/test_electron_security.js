'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const {
  isSafeExternalUrl,
  isAllowedAppNavigation,
  validateOpenPath,
} = require('../electron/security');

test('isSafeExternalUrl accepts only http/https and rejects dangerous protocols', () => {
  assert.equal(isSafeExternalUrl('https://github.com/example/klipku'), true);
  assert.equal(isSafeExternalUrl('http://example.com/docs'), true);

  for (const bad of [
    'javascript:alert(1)',
    'file:///C:/Windows/System32/calc.exe',
    'data:text/html,<script>alert(1)</script>',
    'vbscript:msgbox(1)',
    'ftp://example.com/file',
    'ms-msdt:/id',
    '',
    '   ',
    null,
    123,
  ]) {
    assert.equal(isSafeExternalUrl(bad), false, `expected reject for ${String(bad)}`);
  }
});

test('isAllowedAppNavigation allows only local ui/ files and blocks remote or escaped paths', () => {
  const uiDir = path.resolve(__dirname, '..', 'ui');
  const indexUrl = pathToFileURL(path.join(uiDir, 'index.html')).href;
  const escapedUrl = pathToFileURL(path.resolve(__dirname, '..', 'package.json')).href;

  assert.equal(isAllowedAppNavigation(indexUrl, uiDir), true);
  assert.equal(isAllowedAppNavigation(escapedUrl, uiDir), false);
  assert.equal(isAllowedAppNavigation('https://example.com', uiDir), false);
  assert.equal(isAllowedAppNavigation('javascript:void(0)', uiDir), false);
});

test('validateOpenPath allows directories and allowlisted media/subtitle/text files', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'klipku-sec-'));
  try {
    const subDir = path.join(tmp, 'exports');
    fs.mkdirSync(subDir);
    assert.equal(validateOpenPath(subDir).ok, true);
    assert.equal(validateOpenPath(subDir).isDirectory, true);

    for (const name of ['clip.mp4', 'subs.ass', 'subs.srt', 'thumb.png', 'notes.txt', 'run.log']) {
      const f = path.join(subDir, name);
      fs.writeFileSync(f, 'ok');
      const v = validateOpenPath(f, { allowedRoots: [tmp] });
      assert.equal(v.ok, true, `expected allow for ${name}: ${v.reason}`);
      assert.equal(v.isDirectory, false);
    }
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('validateOpenPath rejects executable/script formats, path traversal, and outside-root paths', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'klipku-sec-rej-'));
  try {
    const blockedNames = [
      'evil.exe', 'lib.dll', 'run.com', 'a.bat', 'b.cmd', 'c.ps1',
      'd.vbs', 'e.js', 'f.hta', 'g.jar', 'h.py', 'i.wsf', 'j.reg',
      'k.lnk', 'l.msi', 'm.scr', 'unknown.bin',
    ];
    for (const name of blockedNames) {
      const f = path.join(tmp, name);
      fs.writeFileSync(f, 'payload');
      const v = validateOpenPath(f);
      assert.equal(v.ok, false, `expected reject for ${name}`);
    }

    // Path traversal rejection (raw string preserving '..' before normalization)
    const okFile = path.join(tmp, 'clip.mp4');
    fs.writeFileSync(okFile, 'ok');
    const traversal = `${tmp}${path.sep}sub${path.sep}..${path.sep}clip.mp4`;
    assert.equal(validateOpenPath(traversal).ok, false);
    assert.equal(validateOpenPath(`${okFile}\0.mp4`).ok, false);

    // Allowed-root enforcement
    const outsideDir = fs.mkdtempSync(path.join(os.tmpdir(), 'klipku-sec-out-'));
    try {
      const outsideFile = path.join(outsideDir, 'clip.mp4');
      fs.writeFileSync(outsideFile, 'ok');
      assert.equal(validateOpenPath(outsideFile, { allowedRoots: [tmp] }).ok, false);
    } finally {
      fs.rmSync(outsideDir, { recursive: true, force: true });
    }

    // Symlink spoofing test (fake.mp4 -> payload.exe), skipped cleanly if OS denies symlink creation
    const exeFile = path.join(tmp, 'payload.exe');
    fs.writeFileSync(exeFile, 'MZ');
    const symPath = path.join(tmp, 'spoofed.mp4');
    let symlinkCreated = false;
    try {
      fs.symlinkSync(exeFile, symPath);
      symlinkCreated = true;
    } catch {
      symlinkCreated = false;
    }
    if (symlinkCreated) {
      const v = validateOpenPath(symPath);
      assert.equal(v.ok, false, 'symlink pointing to .exe must be rejected');
    }
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
