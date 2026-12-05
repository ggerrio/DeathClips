'use strict';

const fs = require('fs');
const path = require('path');

/**
 * Conservative allowlist of user-facing file extensions that shell.openPath may open.
 * Directories are validated separately and explicitly permitted.
 * All executable, script, shortcut, registry, and archive-runner formats are rejected.
 */
const ALLOWED_OPEN_EXTS = new Set([
  // Video
  '.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.mpeg', '.mpg', '.wmv', '.flv',
  // Audio
  '.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg',
  // Subtitles & captions
  '.srt', '.ass', '.ssa', '.vtt',
  // Images
  '.png', '.jpg', '.jpeg', '.webp', '.bmp',
  // Plain documentation / logs
  '.txt', '.md', '.json', '.log', '.csv',
]);

const FORBIDDEN_OPEN_EXTS = new Set([
  '.exe', '.dll', '.com', '.bat', '.cmd', '.ps1', '.psm1', '.psd1',
  '.vbs', '.vbe', '.js', '.jse', '.mjs', '.cjs', '.hta', '.jar',
  '.py', '.pyw', '.wsf', '.wsh', '.reg', '.lnk', '.url', '.msi',
  '.msp', '.scr', '.cpl', '.chm', '.msc', '.pif', '.inf', '.scf',
  '.appref-ms', '.sh', '.command', '.dmg', '.pkg',
]);

/**
 * Allow only http:// and https:// URLs for external browser opening.
 * Rejects javascript:, file:, data:, vbscript:, custom protocols, and malformed URLs.
 */
function isSafeExternalUrl(rawUrl) {
  if (typeof rawUrl !== 'string') return false;
  const trimmed = rawUrl.trim();
  if (!trimmed || trimmed.length > 2048) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

/**
 * Allow in-window navigation ONLY to local HTML files inside the app's ui/ directory.
 */
function isAllowedAppNavigation(rawUrl, uiRootDir) {
  if (typeof rawUrl !== 'string' || !uiRootDir) return false;
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== 'file:') return false;
    let filePath = decodeURIComponent(parsed.pathname);
    // On Windows, file:///D:/path has a leading slash before drive letter.
    if (process.platform === 'win32' && /^\/[A-Za-z]:/.test(filePath)) {
      filePath = filePath.slice(1);
    }
    const resolvedTarget = path.resolve(filePath);
    const resolvedRoot = path.resolve(uiRootDir);
    const rel = path.relative(resolvedRoot, resolvedTarget);
    if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) return false;
    return true;
  } catch {
    return false;
  }
}

function hasPathTraversalSegment(rawPath) {
  if (typeof rawPath !== 'string') return true;
  // Reject null bytes and explicit parent-directory traversal segments.
  if (rawPath.includes('\0')) return true;
  const parts = rawPath.split(/[\\/]+/);
  return parts.includes('..');
}

function isWithinRoots(resolvedPath, allowedRoots) {
  if (!Array.isArray(allowedRoots) || allowedRoots.length === 0) return true;
  const targetNorm = path.resolve(resolvedPath);
  const targetCmp = process.platform === 'win32' ? targetNorm.toLowerCase() : targetNorm;
  return allowedRoots.some((root) => {
    if (!root || typeof root !== 'string') return false;
    const rootNorm = path.resolve(root);
    const rootCmp = process.platform === 'win32' ? rootNorm.toLowerCase() : rootNorm;
    if (targetCmp === rootCmp) return true;
    const rel = path.relative(rootCmp, targetCmp);
    return Boolean(rel) && !rel.startsWith('..') && !path.isAbsolute(rel);
  });
}

/**
 * Validate a target path before passing to shell.openPath.
 *
 * Rules:
 * 1. Must be a non-empty string with no null bytes or '..' traversal segments.
 * 2. Must exist on disk.
 * 3. Resolves symbolic links / reparse points via fs.realpathSync and validates the REAL target.
 * 4. Rejects symlinks whose real target is outside allowedRoots (when allowedRoots is provided)
 *    or whose real target has a non-allowlisted extension.
 * 5. Directories are permitted (if real target is a directory and within allowedRoots if specified).
 * 6. Files must have an extension in ALLOWED_OPEN_EXTS and never in FORBIDDEN_OPEN_EXTS.
 *
 * @param {string} rawPath
 * @param {{ allowedRoots?: string[] }} [options]
 * @returns {{ ok: boolean, resolved?: string, isDirectory?: boolean, reason?: string }}
 */
function validateOpenPath(rawPath, options = {}) {
  if (typeof rawPath !== 'string' || !rawPath.trim()) {
    return { ok: false, reason: 'Path tidak valid.' };
  }
  const trimmed = rawPath.trim();
  if (hasPathTraversalSegment(trimmed)) {
    return { ok: false, reason: 'Path traversal tidak diizinkan.' };
  }

  const resolved = path.resolve(trimmed);
  let lstat;
  try {
    lstat = fs.lstatSync(resolved);
  } catch {
    return { ok: false, reason: 'File atau folder tidak ditemukan.' };
  }

  let realTarget;
  try {
    realTarget = fs.realpathSync(resolved);
  } catch {
    return { ok: false, reason: 'Target path tidak dapat diverifikasi.' };
  }

  let stat;
  try {
    stat = fs.statSync(realTarget);
  } catch {
    return { ok: false, reason: 'File atau folder tidak dapat diakses.' };
  }

  const allowedRoots = options.allowedRoots;
  if (allowedRoots && allowedRoots.length > 0 && !isWithinRoots(realTarget, allowedRoots)) {
    return { ok: false, reason: 'Lokasi path berada di luar direktori yang diizinkan.' };
  }

  if (stat.isDirectory()) {
    return { ok: true, resolved: realTarget, isDirectory: true };
  }

  if (!stat.isFile()) {
    return { ok: false, reason: 'Tipe objek filesystem tidak didukung.' };
  }

  // Check both original and realpath extensions to block symlink-extension spoofing (e.g. clip.mp4 -> evil.exe)
  const origExt = path.extname(resolved).toLowerCase();
  const realExt = path.extname(realTarget).toLowerCase();

  if (FORBIDDEN_OPEN_EXTS.has(origExt) || FORBIDDEN_OPEN_EXTS.has(realExt)) {
    return { ok: false, reason: 'Tipe file eksekutabel atau skrip tidak diizinkan dibuka.' };
  }

  if (!ALLOWED_OPEN_EXTS.has(realExt)) {
    return { ok: false, reason: `Ekstensi file "${realExt || '(tanpa ekstensi)'}" tidak termasuk dalam daftar yang diizinkan.` };
  }

  if (lstat.isSymbolicLink() && !ALLOWED_OPEN_EXTS.has(origExt)) {
    return { ok: false, reason: 'Symlink menuju tipe file yang tidak diizinkan ditolak.' };
  }

  return { ok: true, resolved: realTarget, isDirectory: false };
}

module.exports = {
  ALLOWED_OPEN_EXTS,
  FORBIDDEN_OPEN_EXTS,
  isSafeExternalUrl,
  isAllowedAppNavigation,
  hasPathTraversalSegment,
  validateOpenPath,
};
