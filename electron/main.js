// DEATH Clips - proses utama Electron.
// Menjalankan backend Python lokal di 127.0.0.1 dengan port acak + token acak per sesi.
const { app, BrowserWindow, ipcMain, shell, dialog } = require('electron');
const { spawn, execFileSync } = require('child_process');
const crypto = require('crypto');
const http = require('http');
const net = require('net');
const path = require('path');
const fs = require('fs');
const {
  isSafeExternalUrl,
  isAllowedAppNavigation,
  validateOpenPath,
} = require('./security');

const SHELL_VERSION = require('../package.json').version || '2.3.1';
const UI_DIR = path.resolve(path.join(__dirname, '..', 'ui'));

let backend = null;
let backendInfo = null;
let lastLog = [];
let mainWin = null;

function engineDir() {
  // Saat terpasang: <install>/resources/engine. Saat dev: <repo>/engine.
  return app.isPackaged
    ? path.join(process.resourcesPath, 'engine')
    : path.join(__dirname, '..', 'engine');
}

function pythonBin() {
  // Windows: engine/python/python.exe. macOS: engine/python/bin/python3 (python-build-standalone).
  const eng = engineDir();
  const candidates = [
    path.join(eng, 'python', 'python.exe'),
    path.join(eng, 'python', 'bin', 'python3'),
    path.join(eng, 'python', 'bin', 'python'),
  ];
  const found = candidates.find((p) => fs.existsSync(p));
  if (found) return found;
  if (!app.isPackaged) {
    const customPy = process.env.DEATHCLIPS_PYTHON || process.env.KLIPKU_PYTHON;
    if (customPy && fs.existsSync(customPy)) {
      return customPy;
    }
    const devCandidates = [
      path.join(__dirname, '..', '.venv', 'Scripts', 'python.exe'),
      path.join(__dirname, '..', '.venv', 'bin', 'python3'),
    ];
    const devFound = devCandidates.find((p) => fs.existsSync(p));
    if (devFound) return devFound;
    return process.platform === 'win32' ? 'python' : 'python3';
  }
  return candidates[0];
}

function serverScript() {
  const engServer = path.join(engineDir(), 'backend', 'server.py');
  if (fs.existsSync(engServer) || app.isPackaged) return engServer;
  return path.join(__dirname, '..', 'backend', 'server.py');
}

function waitForBackendReady(url, token, proc, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    let settled = false;
    const done = (err) => {
      if (settled) return;
      settled = true;
      proc.removeListener('exit', onExit);
      if (err) reject(err);
      else resolve();
    };
    const onExit = (code) => {
      done(new Error(`Backend berhenti sebelum siap (kode keluar ${code}).`));
    };
    proc.once('exit', onExit);

    const poll = () => {
      if (settled) return;
      if (Date.now() > deadline) {
        done(new Error(`Backend tidak merespons /health dalam ${Math.round(timeoutMs / 1000)} detik.`));
        return;
      }
      const req = http.get(
        `${url}/health`,
        { headers: { 'X-Klipku-Token': token }, timeout: 1500 },
        (res) => {
          res.resume();
          if (res.statusCode === 200) {
            done(null);
          } else {
            setTimeout(poll, 250);
          }
        },
      );
      req.on('error', () => setTimeout(poll, 250));
      req.on('timeout', () => {
        req.destroy();
        setTimeout(poll, 250);
      });
    };
    poll();
  });
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function log(line) {
  lastLog.push(line);
  if (lastLog.length > 200) lastLog = lastLog.slice(-200);
}

async function startBackend() {
  stopBackend();
  const eng = engineDir();
  const py = pythonBin();
  const server = serverScript();
  if (app.isPackaged && !fs.existsSync(py)) throw new Error(`Python tidak ditemukan: ${py}`);
  if (!fs.existsSync(server)) throw new Error(`Server backend tidak ditemukan: ${server}`);

  const port = await freePort();
  const token = crypto.randomBytes(24).toString('hex');
  const customData = process.env.DEATHCLIPS_DATA || process.env.KLIPKU_DATA;
  const dataDir = customData
    ? path.resolve(customData)
    : path.join(app.getPath('appData'), 'Klipku');
  const customOut = process.env.DEATHCLIPS_OUTPUT || process.env.KLIPKU_OUTPUT;
  const outDir = customOut
    ? path.resolve(customOut)
    : path.join(app.getPath('videos'), 'Klipku');
  fs.mkdirSync(dataDir, { recursive: true });

  const proc = spawn(py, [server, '--port', String(port)], {
    cwd: path.dirname(server),
    windowsHide: true,
    env: {
      ...process.env,
      KLIPKU_TOKEN: token,
      KLIPKU_ENGINE: eng,
      KLIPKU_DATA: dataDir,
      KLIPKU_OUTPUT: outDir,
      KLIPKU_SHELL_VERSION: SHELL_VERSION,
      PYTHONUTF8: '1',
      PYTHONDONTWRITEBYTECODE: '1',
    },
  });
  backend = proc;
  proc.stdout.on('data', (d) => log(d.toString()));
  proc.stderr.on('data', (d) => log(d.toString()));
  proc.on('exit', (code) => {
    log(`[backend keluar, kode ${code}]\n`);
  });

  const url = `http://127.0.0.1:${port}`;
  await waitForBackendReady(url, token, proc, 25000);
  backendInfo = { url, token };
  return backendInfo;
}

function stopBackend() {
  if (!backend) return;
  const p = backend;
  backend = null;
  if (p.exitCode !== null || p.killed) return;
  try {
    p.kill('SIGTERM');
  } catch { /* ignore */ }
  if (process.platform === 'win32' && p.pid) {
    try {
      execFileSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore',
        timeout: 4000,
      });
    } catch { /* process may have already exited */ }
  }
}

function createWindow() {
  const uiFile = path.join(UI_DIR, 'index.html');
  const iconFile = path.join(UI_DIR, 'assets', 'icon-64.png');
  const win = new BrowserWindow({
    width: 1100,
    height: 760,
    title: 'DEATH Clips',
    backgroundColor: '#090909',
    icon: iconFile,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
    },
  });
  mainWin = win;
  win.setMenuBarVisibility(false);

  // Deny all popup / child windows; route approved http(s) links to OS browser only.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternalUrl(url)) {
      shell.openExternal(url).catch(() => {});
    }
    return { action: 'deny' };
  });

  // Prevent renderer navigation outside local UI files.
  win.webContents.on('will-navigate', (event, url) => {
    if (isAllowedAppNavigation(url, UI_DIR)) return;
    event.preventDefault();
    if (isSafeExternalUrl(url)) {
      shell.openExternal(url).catch(() => {});
    }
  });

  win.loadFile(uiFile);
}

ipcMain.handle('backend:info', () => backendInfo);
ipcMain.handle('backend:log', () => lastLog.join(''));
ipcMain.handle('shell:openPath', (_e, p) => {
  const verdict = validateOpenPath(p);
  if (!verdict.ok) return verdict.reason;
  return shell.openPath(verdict.resolved);
});
ipcMain.handle('shell:showItem', (_e, p) => {
  const verdict = validateOpenPath(p);
  if (!verdict.ok) return false;
  shell.showItemInFolder(verdict.resolved);
  return true;
});
ipcMain.handle('shell:openExternal', (_e, url) => {
  if (!isSafeExternalUrl(url)) return false;
  return shell.openExternal(url.trim());
});
ipcMain.handle('dialog:pickVideo', async () => {
  const r = await dialog.showOpenDialog({
    properties: ['openFile'],
    filters: [{ name: 'Video', extensions: ['mp4', 'mov', 'mkv', 'avi', 'webm', 'm4v', 'mpeg', 'mpg', 'wmv', 'flv'] }],
  });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('dialog:pickImage', async () => {
  const r = await dialog.showOpenDialog({
    properties: ['openFile'],
    filters: [{ name: 'Gambar', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
  });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('app:relaunch', () => { stopBackend(); app.relaunch(); app.exit(0); });
ipcMain.handle('dialog:pickFolder', async () => {
  const r = await dialog.showOpenDialog({ properties: ['openDirectory', 'createDirectory'] });
  return r.canceled ? null : r.filePaths[0];
});

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWin) {
      if (mainWin.isMinimized()) mainWin.restore();
      mainWin.focus();
    }
  });
  app.whenReady().then(async () => {
    let started = false;
    let startErr = null;
    try {
      await startBackend();
      started = true;
    } catch (err) {
      startErr = err;
      log(`[gagal start backend] ${err.message}\n`);
    }
    if (!started) {
      const tail = lastLog.slice(-12).join('').trim();
      dialog.showErrorBox(
        'DEATH Clips gagal memulai backend lokal',
        `${startErr ? startErr.message : 'Backend tidak siap.'}\n\nLog terakhir:\n${tail || '(tidak ada log)'}`,
      );
      stopBackend();
      app.quit();
      return;
    }
    createWindow();
  });
  app.on('window-all-closed', () => {
    stopBackend();
    app.quit();
  });
  app.on('before-quit', stopBackend);
}
