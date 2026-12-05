// DEATH Clips UI (tanpa framework).
const $ = (id) => document.getElementById(id);
const isWeb = !window.klipku;
const K = window.klipku || {
  backendInfo: async () => {
    const res = await fetch('/web-info');
    if (!res.ok) throw new Error('Mesin web gagal dihubungi.');
    return res.json();
  },
  openExternal: (url) => window.open(url, '_blank', 'noopener,noreferrer'),
  pickVideo: () => pickBrowserFile('.mp4,.mov,.mkv,.webm,.m4v,.avi'),
  pickImage: () => pickBrowserFile('.png,.jpg,.jpeg,.webp'),
  pathForFile: (file) => file,
};

let B = null; // { url, token }
let APP_VERSION = '';
let filePath = null;
let currentProjectId = null;
let submitting = false;
let current = null; // id sesi yang sedang dibuka
let es = null; // EventSource progres
let settingsCache = null;
let ready = { ok: false, missing: [] };

const FORMAT_LABEL = { face916: 'Face 9:16', gaming916: 'Gaming', blurbg916: 'Blur BG', square: 'Square', landscape: 'Landscape' };
const STAGES = ['fetch', 'detect', 'transcribe', 'review', 'render'];
const STAGE_LABEL = { queued: 'Menunggu antrian', fetch: '1. Import Video', detect: '2. Analisis & Cari Kandidat', transcribe: '3. Transkrip Kandidat', review: '4. Skor & Review', render: '5. Render Disetujui', done: 'Selesai', error: 'Gagal', cancelled: 'Dibatalkan' };
const WEIGHT = { fetch: 0.08, detect: 0.30, transcribe: 0.27, review: 0.05, render: 0.30 };
const RUNNING = ['queued', 'fetch', 'detect', 'transcribe', 'render'];

// ---------- util ----------

async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch(B.url + path, {
    method,
    headers: { 'X-Klipku-Token': B.token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
  return data;
}
const media = (path) => `${B.url}${path}${path.includes('?') ? '&' : '?'}t=${B.token}`;

function pickBrowserFile(accept) {
  return new Promise((resolve) => {
    const input = el('input', { type: 'file', accept });
    input.onchange = () => resolve(input.files[0]);
    input.oncancel = () => resolve(null);
    input.click();
  });
}

async function uploadFile(kind, file, options) {
  const headers = { 'X-Klipku-Token': B.token };
  if (options) headers['X-Klipku-Session'] = encodeURIComponent(JSON.stringify(options));
  const res = await fetch(`${B.url}/web-upload/${kind}?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST', headers, body: file,
  });
  const result = await res.json();
  if (!res.ok) throw new Error(result.detail || `HTTP ${res.status}`);
  return result;
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $('toast');
  t.textContent = msg;
  t.className = 'toast' + (bad ? ' bad' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add('hidden'), bad ? 7000 : 3500);
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}

// grup tombol pilih-satu (format, durasi, dsb.)
function choice(id, onChange) {
  const box = $(id);
  const set = (v) => box.querySelectorAll('button').forEach((x) => {
    const on = x.dataset.v === v;
    x.classList.toggle('on', on);
    if (x.getAttribute('role') === 'radio' || box.getAttribute('role') === 'radiogroup') x.setAttribute('aria-checked', String(on));
  });
  box.addEventListener('click', (ev) => {
    const b = ev.target.closest('button');
    if (!b || !box.contains(b)) return;
    set(b.dataset.v);
    onChange && onChange(b.dataset.v);
  });
  return { get: () => (box.querySelector('button.on') || {}).dataset?.v, set };
}

function fmtDur(s) {
  if (!s && s !== 0) return '';
  s = Math.round(s);
  return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
function fmtElapsed(sec) {
  sec = Math.max(0, Math.round(sec));
  const m = Math.floor(sec / 60);
  return m ? `${m} mnt ${sec % 60} dtk` : `${sec} dtk`;
}
function overallPct(stage, pct) {
  if (stage === 'done') return 100;
  const i = STAGES.indexOf(stage);
  if (i < 0) return 0;
  const before = STAGES.slice(0, i).reduce((a, s) => a + WEIGHT[s], 0);
  return Math.min(100, (before + WEIGHT[stage] * (pct || 0) / 100) * 100);
}

// ---------- navigasi ----------

function show(view) {
  document.querySelectorAll('.view').forEach((v) => v.classList.toggle('on', v.id === `view-${view}`));
  const navKey = view === 'session' || view === 'editor' ? 'history' : view;
  document.querySelectorAll('.nav').forEach((n) => {
    const on = n.dataset.view === navKey;
    n.classList.toggle('on', on);
    if (on) n.setAttribute('aria-current', 'page'); else n.removeAttribute('aria-current');
  });
  if (view !== 'session' && view !== 'editor' && es) { es.close(); es = null; }
  if (view !== 'editor') { const v = $('ed-video'); if (v) v.pause(); }
  if (view === 'projects' && typeof loadProjectsView === 'function') loadProjectsView();
  if (view === 'history') loadHistory();
  if (view === 'settings') loadSettings();
  if (view === 'create') refreshRunNote();
  document.querySelector('main').scrollTop = 0;
}
document.querySelectorAll('.nav').forEach((n) => n.addEventListener('click', () => show(n.dataset.view)));

// ---------- 1. sumber lokal ----------

function setFile(p) {
  filePath = p;
  const name = p ? (isWeb ? p.name : p.split(/[\\/]/).pop()) : '';
  $('drop').classList.toggle('has-file', !!p);
  $('file-chip').classList.toggle('hidden', !p);
  $('source-alt').classList.toggle('hidden', !!p);
  $('file-name').textContent = name;
  $('file-name').title = isWeb ? name : p || '';
  updateMoreSummary();
  updateRunButton();
}
$('pick').onclick = async () => { const p = await K.pickVideo(); if (p) setFile(p); };
if ($('pick-folder')) {
  $('pick-folder').onclick = async () => {
    if (!K.pickFolder) return;
    const folder = await K.pickFolder();
    if (!folder) return;
    const name = folder.split(/[\\/]/).filter(Boolean).pop() || 'Proyek Lokal';
    try {
      const proj = await api('/projects', {
        method: 'POST',
        body: { name, source_folder: folder, content_profile: profileChoice.get() || 'general' },
      });
      currentProjectId = proj.id;
      toast(`Proyek lokal "${proj.name}" dibuat. Pilih file video untuk mulai analisis.`);
    } catch (e) { toast(e.message, true); }
  };
}
$('clear-file').onclick = () => { setFile(null); };
const drop = $('drop');
['dragenter', 'dragover'].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add('over'); }));
['dragleave', 'drop'].forEach((e) => drop.addEventListener(e, () => drop.classList.remove('over')));
drop.addEventListener('drop', (ev) => {
  ev.preventDefault();
  const f = ev.dataTransfer.files[0];
  if (!f) return;
  if (!/\.(mp4|mov|mkv|webm|m4v|avi)$/i.test(f.name)) return toast('Format file belum didukung. Pakai MP4, MOV, MKV, WEBM, atau AVI.', true);
  setFile(K.pathForFile(f));
});
['dragover', 'drop'].forEach((e) => window.addEventListener(e, (ev) => ev.preventDefault()));

// ---------- 2. format ----------

const FORMAT_SIZES = {
  vertical: [[720, 1280], [1080, 1920], [1440, 2560], [2160, 3840]],
  square: [[720, 720], [1080, 1080], [1440, 1440], [2160, 2160]],
  landscape: [[1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]],
};

function updateResolutionLabels(format) {
  const sizes = FORMAT_SIZES[format] || FORMAT_SIZES.vertical;
  Array.from($('res').options).forEach((option, i) => {
    const label = { '2k': '2K', '4k': '4K' }[option.value] || option.value;
    option.textContent = `${label} · ${sizes[i].join('×')}`;
  });
}

const fmtChoice = choice('format', (v) => {
  $('split-box').classList.toggle('hidden', v !== 'gaming916');
  updateResolutionLabels(v);
});
updateResolutionLabels(fmtChoice.get());
$('split').addEventListener('input', () => { $('split-val').textContent = `${$('split').value}%`; });

// ---------- 3. caption (preset dipilih di sini, dirender oleh renderPresets) ----------

let createStyleId = null;
$('subs').addEventListener('change', () => {
  $('create-presets').classList.toggle('dim', !$('subs').checked);
});

// ---------- opsi lainnya ----------

const profileChoice = choice('content-profile', updateMoreSummary);
const durChoice = choice('duration', updateMoreSummary);
function updateMoreSummary() {
  const d = durChoice.get() || '30-60';
  const label = d.includes('-') ? `${d.replace('-', '–')} dtk` : `${d} dtk`;
  const prof = profileChoice.get() || 'general';
  const n = Math.max(1, Math.min(10, parseInt($('count').value, 10) || 5));
  const lang = $('lang').value;
  const langTxt = lang === 'id' ? ' · Indonesia' : lang === 'en' ? ' · Inggris' : '';
  $('more-sum').textContent = `Profil ${prof} · Durasi ${label} · ${n} klip · ${$('res').selectedOptions[0].textContent}${langTxt}`;
}
['count', 'res', 'lang'].forEach((id) => $(id).addEventListener('input', updateMoreSummary));

// ---------- kesiapan + tombol utama ----------

function updateRunButton() {
  const hasSource = !!filePath;
  $('run').disabled = submitting || !hasSource || !ready.ok;
  $('run').title = !hasSource ? 'Pilih file video lokal dulu' : !ready.ok ? 'Unduh model transkrip offline dulu di Pengaturan' : '';
}

async function refreshRunNote() {
  try {
    const st = await api('/settings');
    settingsCache = st;
    const wModel = st.settings.whisper_model || 'base';
    const wInfo = st.settings.whisper && st.settings.whisper[wModel];
    const hasWhisper = Boolean(wInfo && wInfo.installed);
    ready = { ok: true, missing: hasWhisper ? [] : [`model transkrip offline (${wModel})`] };
    const box = $('ready');
    box.innerHTML = '';
    if (!hasWhisper) {
      box.append(el('span', { class: 'warn' }, `Analisis audio & visual lokal siap (model Whisper ${wModel} belum diunduh — transkrip opsional).`),
        el('button', { class: 'ghost sm', onclick: () => show('settings') }, 'Unduh Whisper'));
    } else {
      box.append(el('span', {}, `Mode 100% Lokal · Faster-Whisper (${wModel}) + Audio/Visual · hasil ke ${st.settings.output_dir_effective}`));
    }
  } catch { /* backend belum siap */ }
  updateRunButton();
}

$('run').onclick = async () => {
  if (submitting) return;
  if (!filePath) return toast('Pilih file video lokal dulu.', true);
  submitting = true;
  $('run').disabled = true;
  try {
    const options = {
      file_path: isWeb ? null : filePath,
      project_id: currentProjectId,
      content_profile: profileChoice.get() || 'general',
      clip_count: Math.max(1, Math.min(10, parseInt($('count').value, 10) || 5)),
      clip_duration: durChoice.get(),
      format: fmtChoice.get(),
      resolution: $('res').value,
      language: $('lang').value || null,
      subtitle_on: $('subs').checked,
      gaming_split: Number($('split').value) / 100,
      caption_style_id: createStyleId,
      title_overlay: $('title-ov').checked,
      hook_clip_on: $('hook-clip').checked,
      analysis_mode: $('analysis-mode')?.value || 'smart',
    };
    if (isWeb) toast('Mengunggah video…');
    const s = isWeb
      ? await uploadFile('video', filePath, options)
      : await api('/sessions', { method: 'POST', body: options });
    setFile(null);
    openSession(s.id);
    pollActive();
  } catch (e) {
    toast(e.message, true);
  } finally {
    submitting = false;
    updateRunButton();
  }
};

// ---------- sesi: progres + galeri ----------

const RUN = { start: null, stage: null, pct: 0, detail: '', timer: null };

async function openSession(id) {
  current = id;
  Object.assign(RUN, { start: null, stage: null, pct: 0, detail: '' });
  show('session');
  $('gallery').innerHTML = '';
  $('s-log').textContent = '';
  await renderSession();
  if (es) es.close();
  es = new EventSource(media(`/sessions/${id}/events`));
  es.onmessage = (m) => onEvent(JSON.parse(m.data));
  clearInterval(RUN.timer);
  RUN.timer = setInterval(tickTime, 1000);
}

let renderTimer = null;
function scheduleRender() {
  clearTimeout(renderTimer);
  renderTimer = setTimeout(renderSession, 250);
}

function onEvent(e) {
  if (e.kind === 'log') {
    const pre = $('s-log');
    pre.textContent += e.text + '\n';
    pre.scrollTop = pre.scrollHeight;
    return;
  }
  if (e.kind === 'stage') {
    if (RUNNING.includes(e.stage) && (!RUN.start || ['done', 'error', 'cancelled'].includes(RUN.stage))) RUN.start = e.ts;
    RUN.stage = e.stage;
    if (!RUNNING.includes(e.stage)) RUN.end = e.ts;
    else RUN.end = null;
    RUN.pct = 0;
    RUN.detail = '';
    drawProgress();
    scheduleRender();
    return;
  }
  if (e.kind === 'progress') {
    if (!RUN.start) RUN.start = e.ts;
    RUN.stage = e.stage;
    RUN.pct = e.pct;
    RUN.detail = e.detail || '';
    drawProgress();
    return;
  }
  scheduleRender();
}

function tickTime() {
  if (!RUN.start) { $('p-time').textContent = ''; return; }
  const end = RUN.end || Date.now() / 1000;
  $('p-time').textContent = `${RUNNING.includes(RUN.stage) ? 'Berjalan' : 'Waktu'} ${fmtElapsed(end - RUN.start)}`;
}

function drawProgress(session) {
  const stage = RUN.stage || (session && session.stage) || 'queued';
  const running = RUNNING.includes(stage);
  const box = $('progress');
  box.classList.toggle('done', stage === 'done');
  box.classList.toggle('error', stage === 'error');
  box.classList.toggle('cancelled', stage === 'cancelled');
  box.classList.toggle('compact', stage === 'done');
  const total = stage === 'done' ? 100 : overallPct(stage, RUN.pct);
  $('p-pct').textContent = running || stage === 'done' ? `${Math.floor(total)}%` : STAGE_LABEL[stage];
  $('bar-fill').style.width = `${total}%`;
  if (ACTIVE_ID && ACTIVE_ID === current && running) {
    $('aj-pct').textContent = `${Math.floor(total)}%`;
    $('aj-bar').style.width = `${total}%`;
  }
  let label = STAGE_LABEL[stage] || stage;
  if (running && STAGES.includes(stage)) label = `${label} · ${Math.floor(RUN.pct || 0)}%`;
  if (stage === 'review' && session) {
    const approved = session.clips.filter((c) => c.review_status === 'approved').length;
    label = `${session.clips.length} kandidat siap ditinjau · ${approved} disetujui`;
  }
  if (stage === 'done' && session) {
    const ok = session.clips.filter((c) => c.status === 'done').length;
    label = ok ? `${ok} klip selesai` : 'Analisis selesai (0 kandidat)';
  }
  if (!running && stage !== 'done' && stage !== 'review') $('p-pct').textContent = '';
  $('p-stage').textContent = label;
  $('p-detail').textContent = running ? RUN.detail : (stage === 'review' ? 'Setujui (Approve) kandidat yang diinginkan lalu klik Render klip disetujui.' : '');
  const pMetrics = $('p-metrics');
  if (pMetrics) {
    let mTxt = '';
    if (session && session.analysis_meta) {
      let am = {};
      try { am = typeof session.analysis_meta === 'string' ? JSON.parse(session.analysis_meta) : session.analysis_meta; } catch { am = {}; }
      const sel = am.selective_transcription;
      if (am.analysis_mode === 'smart' && sel) {
        const srcMin = ((sel.source_duration_s || session.duration_s || 0) / 60).toFixed(1);
        const selMin = ((sel.selected_duration_s || 0) / 60).toFixed(1);
        mTxt = `Smart Clipping · Kandidat: ${am.candidate_count ?? 0} · Jendela transkrip: ${sel.window_count ?? 0} (${selMin} mnt dari ${srcMin} mnt sumber · cache ${sel.cache_hits ?? 0})`;
      } else if (am.analysis_mode === 'full') {
        mTxt = `Transkrip Penuh · Sumber ${((session.duration_s || 0) / 60).toFixed(1)} mnt · Kandidat: ${am.candidate_count ?? 0}`;
      }
    }
    pMetrics.textContent = mTxt;
  }
  const idx = STAGES.indexOf(stage);
  $('steps').querySelectorAll('li').forEach((li, i) => {
    li.classList.toggle('on', i === idx);
    li.classList.toggle('done', idx > i || stage === 'done');
  });
  $('s-cancel').classList.toggle('hidden', !running);
  $('s-retry').classList.toggle('hidden', !['error', 'cancelled'].includes(stage));
  tickTime();
}

async function renderSession() {
  if (!current) return;
  let s;
  try { s = await api(`/sessions/${current}`); } catch (e) { return toast(e.message, true); }
  if (!RUN.stage || !RUNNING.includes(RUN.stage)) RUN.stage = s.stage;
  $('s-title').textContent = s.title || s.source_url || 'Sesi';
  $('s-title').title = s.title || s.source_url || '';
  $('s-meta').textContent = [s.width && `${s.width}×${s.height}`, s.duration_s && fmtDur(s.duration_s),
    s.created_at && s.created_at.replace('T', ' ').slice(0, 16)].filter(Boolean).join(' · ');
  const running = RUNNING.includes(s.stage);
  const approvedCount = s.clips.filter((c) => c.review_status === 'approved').length;
  $('s-render').disabled = running || !approvedCount;
  $('s-render').textContent = approvedCount ? `Render disetujui (${approvedCount})` : 'Render klip disetujui';
  $('s-folder').dataset.path = s.result_dir;
  drawProgress(s);
  const err = $('s-error');
  const failed = s.clips.filter((c) => c.status === 'failed').length;
  const msg = s.stage === 'error' ? s.error : (s.stage === 'done' && failed ? `${failed} klip gagal dirender. Buka kartunya untuk detail, lalu render ulang.` : '');
  err.classList.toggle('hidden', !msg);
  err.textContent = msg || '';

  const g = $('gallery');
  const playing = [...g.querySelectorAll('video')].some((v) => !v.paused);
  if (playing && !running) return; // jangan ganggu video yang sedang diputar
  g.innerHTML = '';
  if (!s.clips.length) {
    if (!running) g.append(el('div', { class: 'empty' }, el('p', {}, s.stage === 'error' ? 'Belum ada klip karena proses berhenti sebelum AI memilih momen.' : 'Belum ada klip.')));
    return;
  }
  for (const c of s.clips) g.append(clipCard(c, running));
}

function clipSegs(c) {
  try {
    const arr = Array.isArray(c.segments) ? c.segments : JSON.parse(c.segments || '[]');
    return Array.isArray(arr) ? arr.filter((x) => x && Number(x.e) > Number(x.s)) : [];
  } catch { return []; }
}

function clipCard(c, running) {
  const shape = c.format === 'square' ? ' square' : c.format === 'landscape' ? ' landscape' : '';
  const ver = encodeURIComponent(c.updated_at);
  let inner;
  let analysisMeta = {};
  try { analysisMeta = JSON.parse(c.analysis_meta || '{}'); } catch { analysisMeta = {}; }
  const sigs = analysisMeta.signal_scores || {};
  const sigSummary = Object.entries(sigs).slice(0, 4).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(' · ');
  const reviewState = c.review_status || 'pending';
  const reviewLabel = reviewState === 'approved' ? '✓ Disetujui' : reviewState === 'rejected' ? '✕ Ditolak' : 'Menunggu review';
  const reviewCls = reviewState === 'approved' ? 'ok' : reviewState === 'rejected' ? 'bad' : 'hint';
  const setReview = async (nextState) => {
    try {
      await api(`/clips/${c.id}/review`, { method: 'PATCH', body: { review_status: nextState } });
      renderSession();
    } catch (e) { toast(e.message, true); }
  };

  if (c.status === 'done') {
    inner = el('video', { src: `${media(`/clips/${c.id}/video`)}&v=${ver}`, controls: true, preload: 'metadata',
      poster: c.thumb_path ? `${media(`/clips/${c.id}/thumb`)}&v=${ver}` : null });
  } else {
    const txt = c.status === 'failed' ? 'Render gagal' : c.status === 'rendering' ? 'Sedang render…'
      : c.status === 'tracking' ? 'Mencari wajah…' : c.status === 'cancelled' ? 'Dibatalkan'
      : reviewState === 'approved' ? 'Disetujui · siap render' : reviewState === 'rejected' ? 'Ditolak' : 'Kandidat · klik Preview/Edit';
    inner = el('div', { class: 'ph' }, el('span', { class: c.status === 'failed' ? 'state-err' : '' }, txt),
      c.status === 'failed' && c.error ? el('span', { class: 'sub' }, c.error.slice(0, 140)) : null);
  }
  const segs = clipSegs(c);
  const dur = segs.length ? segs.reduce((a, x) => a + (Number(x.e) - Number(x.s)), 0) : (c.end_s - c.start_s);
  const metaTxt = segs.length
    ? `${Math.round(dur)} dtk · ${segs.length} potongan · ${FORMAT_LABEL[c.format]}`
    : `${Math.round(dur)} dtk · ${FORMAT_LABEL[c.format]} · mulai ${fmtDur(c.start_s)}`;
  const note = trackNote(c);
  return el('article', { class: `clip ${c.status} review-${reviewState}` },
    el('div', { class: `media${shape}` }, inner,
      el('span', { class: 'rank' }, `#${c.rank}`),
      el('span', { class: 'score', title: `Hook ${c.score_hook} · Flow ${c.score_flow} · Value ${c.score_value}` }, String(c.score_total))),
    el('div', { class: 'title', title: c.reason || '' }, c.hook_title),
    el('div', { class: 'meta' }, metaTxt, ' · ', el('span', { class: reviewCls }, reviewLabel)),
    c.reason ? el('div', { class: 'sub' }, c.reason) : null,
    sigSummary ? el('div', { class: 'sub' }, sigSummary) : null,
    note ? el('div', { class: 'sub' }, note) : null,
    el('div', { class: 'actions' },
      el('button', { class: 'primary sm', disabled: running, onclick: () => openEditor(c.id) }, 'Preview / Edit'),
      reviewState !== 'approved' ? el('button', { class: 'ghost sm', disabled: running, onclick: () => setReview('approved') }, 'Setujui') : null,
      reviewState !== 'rejected' ? el('button', { class: 'ghost sm', disabled: running, onclick: () => setReview('rejected') }, 'Tolak') : null,
      c.output_path && isWeb ? el('a', { class: 'ghost sm', href: media(`/clips/${c.id}/video`), download: c.output_path.split('/').pop() }, 'Unduh MP4') : null,
      c.output_path && !isWeb ? el('button', { class: 'ghost sm', onclick: () => K.showItem(c.output_path) }, 'Tampilkan file') : null,
      c.status === 'failed' && reviewState === 'approved' ? el('button', { class: 'ghost sm', disabled: running, onclick: () => rerenderClip(c) }, 'Render ulang') : null));
}

async function rerenderClip(c) {
  try {
    await api(`/clips/${c.id}/render`, { method: 'POST' });
    toast(`Klip #${c.rank} masuk antrian render.`);
    scheduleRender();
  } catch (e) { toast(e.message, true); }
}

function trackNote(c) {
  const tags = [];
  const segs = clipSegs(c);
  if (segs.length) tags.push(`✂️ Kompilasi ${segs.length} potongan`);
  if (c.hook_clip_on) tags.push('⚡ Hook 5 dtk');
  if (c.format === 'gaming916') {
    try {
      const gc = JSON.parse(c.gaming_crop || '{}');
      if (gc.mode === 'manual') {
        tags.push('Crop manual');
        return tags.join(' · ');
      }
    } catch { /* abaikan */ }
  }
  const t = c.tracking;
  if (t && c.face_tracking) {
    if (c.format === 'gaming916') tags.push(t.facecam ? 'Facecam ketemu' : 'Facecam tengah');
    else if (['face916', 'square'].includes(c.format)) {
      if (t.face_shots < t.shots) tags.push(`${t.shots - t.face_shots} shot tanpa wajah`);
      if (c.format === 'face916' && t.dual_shots) tags.push(`${t.dual_shots} shot 2 orang`);
    }
  }
  return tags.join(' · ');
}

$('back').onclick = () => show('history');
$('s-folder').onclick = () => K.openPath($('s-folder').dataset.path);
$('s-cancel').onclick = async () => { await api(`/sessions/${current}/cancel`, { method: 'POST' }); toast('Membatalkan…'); };
$('s-retry').onclick = async () => {
  try { await api(`/sessions/${current}/retry`, { method: 'POST' }); RUN.start = null; scheduleRender(); pollActive(); } catch (e) { toast(e.message, true); }
};
$('s-render').onclick = async () => {
  try { await api(`/sessions/${current}/render-approved`, { method: 'POST' }); RUN.start = null; scheduleRender(); pollActive(); } catch (e) { toast(e.message, true); }
};

// ---------- indikator proses di sidebar ----------

let activeTimer = null;
let ACTIVE_ID = null;
async function pollActive() {
  clearTimeout(activeTimer);
  let a = null;
  try { a = (await api('/active')).session; } catch { /* abaikan */ }
  const box = $('active-job');
  box.classList.toggle('hidden', !a);
  ACTIVE_ID = a ? a.id : null;
  if (a) {
    // sesi yang sedang dibuka: pakai angka dari stream supaya sama dengan panel progres
    const pct = a.id === current && RUN.stage ? Math.floor(overallPct(RUN.stage, RUN.pct)) : Math.floor(overallPct(a.stage, a.pct));
    $('aj-pct').textContent = `${pct}%`;
    $('aj-bar').style.width = `${pct}%`;
    $('aj-title').textContent = a.title || a.source_url || 'Video';
    box.onclick = () => openSession(a.id);
    activeTimer = setTimeout(pollActive, 1000);
  }
}

// ---------- history ----------

function statusChip(s) {
  if (RUNNING.includes(s.stage)) return el('span', { class: 'st run' }, 'Sedang diproses');
  if (s.stage === 'review') return el('span', { class: 'st run' }, 'Siap direview');
  if (s.stage === 'done') return el('span', { class: 'st done' }, `Selesai · ${s.done_count} klip`);
  if (s.stage === 'error') return el('span', { class: 'st error', title: s.error || '' }, 'Gagal');
  if (s.stage === 'cancelled') return el('span', { class: 'st cancelled' }, 'Dibatalkan');
  return el('span', { class: 'st' }, s.stage);
}

async function loadHistory() {
  const box = $('history-list');
  box.innerHTML = '';
  let data;
  try { data = await api('/sessions'); } catch (e) { return toast(e.message, true); }
  if (!data.sessions.length) {
    box.append(el('div', { class: 'empty' }, el('p', {}, 'Belum ada sesi. Klip yang kamu buat akan tersimpan di sini.'),
      el('button', { class: 'primary', onclick: () => show('create') }, 'Buat klip pertama')));
    return;
  }
  for (const s of data.sessions) {
    const img = s.cover_clip ? el('img', { src: media(`/clips/${s.cover_clip}/thumb`), alt: '' }) : el('div', { class: 'noimg' });
    const del = el('button', {
      class: 'ghost sm', 'aria-label': 'Hapus sesi',
      onclick: async (ev) => {
        ev.stopPropagation();
        if (!confirm('Hapus sesi ini dari History? File klip yang sudah jadi tetap ada di folder hasil.')) return;
        await api(`/sessions/${s.id}`, { method: 'DELETE' });
        loadHistory();
      },
    }, 'Hapus');
    const when = new Date(s.created_at).toLocaleString('id-ID', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    box.append(el('div', { class: 'item', role: 'button', tabindex: '0', onclick: () => openSession(s.id),
      onkeydown: (ev) => { if (ev.key === 'Enter') openSession(s.id); } },
      img,
      el('div', { class: 'meta' },
        el('div', { class: 't' }, s.title || s.source_url || s.source_path || 'Tanpa judul'),
        el('div', { class: 'hint' }, [when, s.duration_s ? `video ${fmtDur(s.duration_s)}` : null].filter(Boolean).join(' · '))),
      statusChip(s),
      del));
  }
}

// ---------- pengaturan ----------

async function loadSettings() {
  let st;
  try { st = await api('/settings'); } catch (e) { return toast(e.message, true); }
  settingsCache = st;
  fillTranscribe(st.settings);
  fillWatermark(st.settings);
  if ($('st-profile')) $('st-profile').value = st.settings.content_profile || 'general';
  if (st.settings.theme) applyTheme(st.settings.theme, false);
  if (APP_VERSION && $('app-ver-status')) {
    $('app-ver-status').textContent = `Versi ${APP_VERSION} (Mode Lokal)`;
  }
  $('outdir').textContent = st.settings.output_dir_effective;
  loadRuntimeStatus();
}

async function loadRuntimeStatus() {
  const box = $('runtime-status-box');
  if (!box) return;
  try {
    const rt = await api('/runtime/status');
    box.innerHTML = '';
    const ff = rt.ffmpeg || {};
    const wh = rt.whisper || {};
    const yn = rt.yunet || {};
    const rows = [
      {
        title: 'FFmpeg & FFprobe',
        ok: !!ff.available,
        detail: ff.available
          ? `${ff.source || 'lokal'} · ass=${ff.has_ass} · vstack=${ff.has_vstack}`
          : (ff.error || 'FFmpeg tidak ditemukan. Atur DEATHCLIPS_FFMPEG atau pasang ulang engine.'),
      },
      {
        title: 'Faster-Whisper (Transkrip Offline)',
        ok: !!wh.available,
        detail: wh.available
          ? `v${wh.version} (CPU int8) · model terpasang: ${(wh.installed_models || []).join(', ') || 'belum ada'} · saran: ${wh.recommended_model || 'base'}`
          : (wh.error || 'Faster-Whisper tidak tersedia di lingkungan Python ini.'),
      },
      {
        title: 'OpenCV & YuNet (Deteksi Wajah)',
        ok: !!yn.available,
        detail: yn.available
          ? `OpenCV ${yn.cv2_version} · YuNet siap`
          : `${yn.error || 'Tidak tersedia'} (fallback aman ke crop tengah)`,
      },
    ];
    for (const r of rows) {
      box.append(el('div', { class: 'item' },
        el('div', { class: 'meta' },
          el('div', { class: 't' }, r.title),
          el('div', { class: 'hint' }, r.detail)),
        el('span', { class: `st ${r.ok ? 'done' : 'cancelled'}` }, r.ok ? 'Siap' : 'Terbatas')));
    }
  } catch (e) {
    box.innerHTML = '';
    box.append(el('div', { class: 'hint' }, `Gagal memuat status runtime: ${e.message}`));
  }
}

if ($('st-profile')) {
  $('st-profile').addEventListener('change', async () => {
    await api('/settings', { method: 'PUT', body: { content_profile: $('st-profile').value } });
    profileChoice.set($('st-profile').value);
    updateMoreSummary();
    toast('Profil konten default disimpan.');
  });
}
$('pick-out').onclick = async () => {
  const p = await K.pickFolder();
  if (!p) return;
  try { await api('/settings', { method: 'PUT', body: { output_dir: p } }); loadSettings(); toast('Folder hasil diganti.'); } catch (e) { toast(e.message, true); }
};

$('selftest').onclick = async () => {
  const b = $('selftest');
  b.disabled = true; b.textContent = 'Menguji…';
  const t = $('selftest-out');
  t.innerHTML = '';
  try {
    const r = await api('/selftest', { method: 'POST' });
    for (const x of r.results) t.append(el('tr', {}, el('td', { class: x.ok ? 'ok' : 'bad' }, x.ok ? '✓' : '✗'), el('td', {}, x.test, el('div', { class: 'hint' }, x.detail))));
    t.append(el('tr', {}, el('td', { class: r.ok ? 'ok' : 'bad' }, r.ok ? '✓' : '✗'), el('td', {}, r.ok ? 'Semua lulus' : 'Ada yang gagal')));
  } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Jalankan tes';
};

// ---------- preset caption & font ----------

let STYLES = [];
let FONTS = [];
const FONT_FILE = {
  'Poppins ExtraBold': 'Poppins-ExtraBold.ttf', 'Poppins SemiBold': 'Poppins-SemiBold.ttf',
  Anton: 'Anton-Regular.ttf', 'Bebas Neue': 'BebasNeue-Regular.ttf', 'Archivo Black': 'ArchivoBlack-Regular.ttf',
};
const loadedFonts = new Set();
function ensureFont(family) {
  if (loadedFonts.has(family) || !FONT_FILE[family]) return;
  loadedFonts.add(family);
  const f = new FontFace(family, `url(${media('/fonts/' + FONT_FILE[family])})`);
  f.load().then((ff) => { document.fonts.add(ff); drawOverlay(); }).catch(() => loadedFonts.delete(family));
}

async function loadStyles() {
  try {
    const r = await api('/caption-styles');
    STYLES = r.styles;
    FONTS = r.fonts;
    STYLES.forEach((x) => ensureFont(x.font_family));
    ensureFont('Poppins ExtraBold');
    if (!createStyleId || !STYLES.some((x) => x.id === createStyleId)) createStyleId = r.default;
    renderCreatePresets();
  } catch { /* belum siap */ }
}

// ---------- Caption Editor ----------

const ED = {
  clip: null, words: [], overrides: {}, styleId: null, session: null, raf: 0,
  source: { width: 1920, height: 1080, duration_s: 0 }, facecam: null, heatmap: [],
  gamingCrop: { mode: 'auto', facecam: null, gameplay: null },
  start_s: 0, end_s: 30, segments: [], curSeg: 0, timeline: [], peak: null, wordsVersion: 0, wordsTimer: null,
};

function groupWords(ws, maxWords) {
  const groups = [];
  let cur = [];
  ws.forEach((w, i) => {
    cur.push(w);
    const nxt = ws[i + 1];
    if (cur.length >= maxWords || /[.,?!…;:]$/.test(w.t) || (nxt && nxt.s - w.e > 0.5) || !nxt) {
      groups.push(cur);
      cur = [];
    }
  });
  return groups;
}

function edStyle() { return STYLES.find((x) => x.id === ED.styleId) || STYLES[0]; }
function edActiveWords() {
  return ED.words
    .map((w) => ({ ...w, t: (ED.overrides[w.i] ?? w.orig).trim() }))
    .filter((w) => w.t);
}

// ---------- Gaming Manual Crop ----------

function gcSourceAR() {
  const v = $('ed-video');
  const w = (v && v.videoWidth) || ED.source.width || 1920;
  const h = (v && v.videoHeight) || ED.source.height || 1080;
  return w / Math.max(1, h);
}
function gcSplit() { return Math.max(0.25, Math.min(0.60, Number($('ed-split').value || 40) / 100)); }
function gcNormRatio(which) {
  const split = gcSplit();
  const outAR = 9 / 16;
  const targetPixelRatio = which === 'facecam' ? (outAR / split) : (outAR / (1 - split));
  return targetPixelRatio / gcSourceAR();
}
function gcFitBox(box, which) {
  const nr = gcNormRatio(which);
  let [x, y, w, h] = box;
  const cx = x + w / 2;
  const cy = y + h / 2;
  h = Math.max(0.08, Math.min(1, h));
  w = h * nr;
  if (w > 1) { w = 1; h = w / nr; }
  if (w < 0.08) { w = 0.08; h = Math.min(1, w / nr); w = h * nr; }
  x = Math.max(0, Math.min(1 - w, cx - w / 2));
  y = Math.max(0, Math.min(1 - h, cy - h / 2));
  return [x, y, w, h];
}
function gcDefaultBoxes() {
  const nrFc = gcNormRatio('facecam');
  const nrGp = gcNormRatio('gameplay');
  let fc;
  if (ED.facecam && ED.facecam.rect && ED.facecam.rect.length === 4) {
    const [x0, y0, x1, y1] = ED.facecam.rect;
    fc = gcFitBox([x0, y0, Math.max(0.12, x1 - x0), Math.max(0.12, y1 - y0)], 'facecam');
  } else if (ED.facecam && typeof ED.facecam.cx === 'number') {
    const h = Math.max(0.22, Math.min(0.45, (ED.facecam.h || 0.12) * 2.5));
    const w = Math.min(0.9, h * nrFc);
    fc = gcFitBox([ED.facecam.cx - w / 2, ED.facecam.cy - h * 0.45, w, h], 'facecam');
  } else {
    const h = 0.30;
    const w = Math.min(0.5, h * nrFc);
    fc = gcFitBox([0.03, 0.04, w, h], 'facecam');
  }
  const gpH = Math.min(1, 1 / Math.max(nrGp, 1));
  const gpW = gpH * nrGp;
  const gp = gcFitBox([(1 - gpW) / 2, (1 - gpH) / 2, gpW, gpH], 'gameplay');
  return { facecam: fc, gameplay: gp };
}
function gcEnsureBoxes() {
  const defs = gcDefaultBoxes();
  if (!Array.isArray(ED.gamingCrop.facecam) || ED.gamingCrop.facecam.length !== 4) ED.gamingCrop.facecam = defs.facecam;
  else ED.gamingCrop.facecam = gcFitBox(ED.gamingCrop.facecam, 'facecam');
  if (!Array.isArray(ED.gamingCrop.gameplay) || ED.gamingCrop.gameplay.length !== 4) ED.gamingCrop.gameplay = defs.gameplay;
  else ED.gamingCrop.gameplay = gcFitBox(ED.gamingCrop.gameplay, 'gameplay');
}
function gcIsManual() { return ED.format === 'gaming916' && ED.gamingCrop.mode === 'manual'; }

function gcRenderBoxes() {
  if (!gcIsManual()) return;
  gcEnsureBoxes();
  $('gc-board').style.aspectRatio = String(gcSourceAR());
  for (const [key, id] of [['facecam', 'gc-box-fc'], ['gameplay', 'gc-box-gp']]) {
    const [x, y, w, h] = ED.gamingCrop[key];
    const b = $(id);
    b.style.left = `${x * 100}%`;
    b.style.top = `${y * 100}%`;
    b.style.width = `${w * 100}%`;
    b.style.height = `${h * 100}%`;
  }
}

let layoutRequest = 0;
let layoutTimer;
let currentLayout;

function refreshLayout() {
  closeRenderedFrame();
  const revision = ++layoutRequest;
  clearTimeout(layoutTimer);
  currentLayout = null;
  if (!ED.clip || gcIsManual()) return;
  const cid = ED.clip.id;
  const body = {
    format: ED.format, face_tracking: $('ed-face').checked, gaming_split: gcSplit(), gaming_crop: ED.gamingCrop,
    start_s: ED.start_s, end_s: ED.end_s, segments: ED.segments,
    hook_clip_on: $('ed-hook-clip').checked, peak_s: ED.peak, format_options: ED.formatOptions,
  };
  $('ed-stage-hint').textContent = 'Memuat framing…';
  layoutTimer = setTimeout(async () => {
    try {
      const layout = await api(`/clips/${cid}/layout`, { method: 'POST', body });
      if (revision !== layoutRequest) return;
      currentLayout = layout;
      const fStatus = $('ed-face-status');
      if (fStatus) {
        fStatus.classList.remove('ok', 'bad');
        const ts = layout.tracking_status || (layout.provisional ? 'not_analyzed' : 'disabled');
        if (ts === 'active') {
          fStatus.textContent = `Face tracking aktif (${layout.shots.length} segmen crop · ${layout.detected_frames}/${layout.samples} frame wajah)`;
          fStatus.classList.add('ok');
        } else if (ts === 'no_face') {
          fStatus.textContent = `Tidak ada wajah terdeteksi (${layout.samples} frame dianalisis) — fallback crop tengah.`;
        } else if (ts === 'not_analyzed') {
          fStatus.textContent = 'Face tracking belum dianalisis. Klik "Analisis wajah" untuk preview tracking langsung.';
        } else if (ts === 'unavailable' || ts === 'error') {
          fStatus.textContent = `Face tracking tidak tersedia: ${layout.degraded_reason || 'YuNet tidak siap'}`;
          fStatus.classList.add('bad');
        } else {
          fStatus.textContent = 'Face tracking nonaktif (crop tengah / manual).';
        }
      }
      $('ed-stage-hint').textContent = layout.provisional
        ? 'Framing sementara. Klik "Analisis wajah" atau Render untuk melacak wajah pada potongan ini.'
        : 'Preview mengikuti susunan panel dan area crop ekspor.';
      drawOverlay();
    } catch (err) {
      if (revision === layoutRequest) $('ed-stage-hint').textContent = `Framing belum tersedia. ${err.message}`;
    }
  }, 80);
}

function currentShot() {
  if (!currentLayout) return null;
  const t = edRel();
  return currentLayout.shots.find((s) => s.e > t) || currentLayout.shots.at(-1);
}

function drawLayoutFrame(canvas, video) {
  const layout = currentLayout;
  const shot = currentShot();
  if (!shot || video.readyState < 2) return;
  const stage = $('ed-stage');
  const w = Math.max(2, Math.round(stage.clientWidth * devicePixelRatio));
  const h = Math.max(2, Math.round(stage.clientHeight * devicePixelRatio));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const ctx = canvas.getContext('2d');
  const vw = video.videoWidth, vh = video.videoHeight;
  ctx.fillStyle = shot.color || 'black';
  ctx.fillRect(0, 0, w, h);
  if (shot.boxes) {
    const sx = vw / layout.source_width, sy = vh / layout.source_height;
    const top = shot.boxes.length === 1 ? h : Math.round(h * (shot.top || layout.height / 2) / layout.height);
    shot.boxes.forEach((box, i) => {
      if (!box) {
        drawVideoFit(ctx, video, w, i ? h - top : top, i ? top : 0);
        return;
      }
      const [bw, bh, x, y] = box;
      ctx.drawImage(video, x * sx, y * sy, bw * sx, bh * sy, 0, i ? top : 0, w, i ? h - top : top);
    });
    return;
  }
  if (shot.kind === 'blur') {
    const fill = Math.max(w / vw, h / vh);
    ctx.save();
    ctx.filter = `blur(${Math.max(1, shot.blur * w / layout.width)}px) brightness(${1 - shot.dim})`;
    ctx.drawImage(video, (w - vw * fill) / 2, (h - vh * fill) / 2, vw * fill, vh * fill);
    ctx.restore();
  }
  const fit = Math.min(w / vw, h / vh);
  ctx.drawImage(video, (w - vw * fit) / 2, (h - vh * fit) * (shot.y ?? 0.5), vw * fit, vh * fit);
}

function drawVideoFit(ctx, video, w, h, y) {
  const vw = video.videoWidth, vh = video.videoHeight;
  const fit = Math.min(w / vw, h / vh);
  ctx.drawImage(video, (w - vw * fit) / 2, y + (h - vh * fit) / 2, vw * fit, vh * fit);
}

function gcDrawCanvases() {
  const manual = gcIsManual();
  const prev = $('ed-gaming-preview');
  prev.classList.toggle('hidden', !manual && !currentLayout);
  if (!manual) {
    if (currentLayout) drawLayoutFrame(prev, $('ed-video'));
    return;
  }
  gcEnsureBoxes();
  const v = $('ed-video');
  const hasVideo = v && v.readyState >= 2 && v.videoWidth > 0 && v.videoHeight > 0;

  // 1. Papan crop (video sumber penuh)
  const board = $('gc-board');
  const c1 = $('gc-canvas');
  const bw = Math.max(2, Math.round(board.clientWidth * (window.devicePixelRatio || 1)));
  const bh = Math.max(2, Math.round(board.clientHeight * (window.devicePixelRatio || 1)));
  if (c1.width !== bw || c1.height !== bh) { c1.width = bw; c1.height = bh; }
  const ctx1 = c1.getContext('2d');
  ctx1.clearRect(0, 0, bw, bh);
  if (hasVideo) {
    ctx1.drawImage(v, 0, 0, bw, bh);
    // sedikit redupkan keseluruhan supaya kotak crop makin jelas terbaca
    ctx1.fillStyle = 'rgba(5, 8, 15, 0.34)';
    ctx1.fillRect(0, 0, bw, bh);
    // tampilkan area crop dengan kecerahan penuh
    for (const key of ['gameplay', 'facecam']) {
      const [x, y, w, h] = ED.gamingCrop[key];
      ctx1.drawImage(v, x * v.videoWidth, y * v.videoHeight, w * v.videoWidth, h * v.videoHeight,
        x * bw, y * bh, w * bw, h * bh);
    }
  }

  // 2. Preview 9:16 langsung (atas Facecam, bawah Gameplay)
  const stage = $('ed-stage');
  const pw = Math.max(2, Math.round(stage.clientWidth * (window.devicePixelRatio || 1)));
  const ph = Math.max(2, Math.round(stage.clientHeight * (window.devicePixelRatio || 1)));
  if (prev.width !== pw || prev.height !== ph) { prev.width = pw; prev.height = ph; }
  const ctx2 = prev.getContext('2d');
  ctx2.fillStyle = '#06090f';
  ctx2.fillRect(0, 0, pw, ph);
  if (hasVideo) {
    const faceH = Math.round(ph * gcSplit());
    const gameplayH = ph - faceH;
    const faceY = ED.gamingCrop.swap ? gameplayH : 0;
    const gameplayY = ED.gamingCrop.swap ? 0 : faceH;
    for (const [key, y, h] of [['facecam', faceY, faceH], ['gameplay', gameplayY, gameplayH]]) {
      if (key === 'gameplay' && ED.gamingCrop.gameplay_fit) {
        drawVideoFit(ctx2, v, pw, h, y);
        continue;
      }
      const [x, sy, sw, sh] = ED.gamingCrop[key];
      ctx2.drawImage(v, x * v.videoWidth, sy * v.videoHeight, sw * v.videoWidth, sh * v.videoHeight, 0, y, pw, h);
    }
  }
}

function gcSetupInteractions() {
  const board = $('gc-board');
  let drag = null;
  board.addEventListener('pointerdown', (ev) => {
    const boxEl = ev.target.closest('.crop-box');
    if (!boxEl) return;
    ev.preventDefault();
    const which = boxEl.dataset.box;
    const handle = ev.target.dataset.h || 'move';
    board.querySelectorAll('.crop-box').forEach((b) => b.classList.toggle('active', b === boxEl));
    const rect = board.getBoundingClientRect();
    drag = {
      which, handle, rect,
      startX: ev.clientX, startY: ev.clientY,
      orig: [...ED.gamingCrop[which]],
      nr: gcNormRatio(which),
    };
    boxEl.setPointerCapture(ev.pointerId);
  });
  board.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    const { which, handle, rect, startX, startY, orig, nr } = drag;
    const [ox, oy, ow, oh] = orig;
    const dx = (ev.clientX - startX) / Math.max(1, rect.width);
    const dy = (ev.clientY - startY) / Math.max(1, rect.height);
    if (handle === 'move') {
      const nx = Math.max(0, Math.min(1 - ow, ox + dx));
      const ny = Math.max(0, Math.min(1 - oh, oy + dy));
      ED.gamingCrop[which] = [nx, ny, ow, oh];
    } else {
      const ax = handle.includes('w') ? ox + ow : ox;
      const ay = handle.includes('n') ? oy + oh : oy;
      const maxW = handle.includes('w') ? ax : 1 - ax;
      const maxH = handle.includes('n') ? ay : 1 - ay;
      const px = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      const py = Math.max(0, Math.min(1, (ev.clientY - rect.top) / Math.max(1, rect.height)));
      const candW = handle.includes('w') ? ax - px : px - ax;
      const candH = handle.includes('n') ? ay - py : py - ay;
      let nh = Math.max(candH, candW / nr);
      const minH = Math.max(0.08, 0.08 / nr);
      const capH = Math.min(maxH, maxW / nr);
      nh = Math.max(Math.min(minH, capH), Math.min(capH, nh));
      const nw = nh * nr;
      const nx = handle.includes('w') ? ax - nw : ax;
      const ny = handle.includes('n') ? ay - nh : ay;
      ED.gamingCrop[which] = [Math.max(0, nx), Math.max(0, ny), nw, nh];
    }
    gcRenderBoxes();
    gcDrawCanvases();
  });
  const endDrag = () => { drag = null; };
  board.addEventListener('pointerup', endDrag);
  board.addEventListener('pointercancel', endDrag);

  document.querySelectorAll('[data-fc-corner]').forEach((btn) => {
    btn.addEventListener('click', () => {
      gcEnsureBoxes();
      const [, , w, h] = ED.gamingCrop.facecam;
      const m = 0.02;
      const c = btn.dataset.fcCorner;
      const x = c.includes('r') ? Math.max(0, 1 - w - m) : m;
      const y = c.includes('b') ? Math.max(0, 1 - h - m) : m;
      ED.gamingCrop.facecam = [x, y, w, h];
      gcRenderBoxes();
      gcDrawCanvases();
    });
  });
  $('gc-reset').onclick = () => {
    const defs = gcDefaultBoxes();
    ED.gamingCrop.facecam = defs.facecam;
    ED.gamingCrop.gameplay = defs.gameplay;
    gcRenderBoxes();
    gcDrawCanvases();
  };
  $('gc-apply-all').onclick = async () => {
    if (!ED.clip) return;
    gcEnsureBoxes();
    const b = $('gc-apply-all');
    b.disabled = true;
    try {
      const r = await api(`/sessions/${ED.clip.session_id}/gaming-crop`, {
        method: 'PUT',
        body: { gaming_crop: ED.gamingCrop, gaming_split: gcSplit(), set_format: true },
      });
      toast(`Crop Gaming diterapkan ke semua ${r.updated} klip di sesi ini.`);
    } catch (e) { toast(e.message, true); }
    b.disabled = false;
  };
}
gcSetupInteractions();

function fmtDurDec(s) {
  if (!Number.isFinite(s)) return '0:00.0';
  s = Math.max(0, s);
  const whole = Math.floor(s);
  const tenths = Math.floor((s - whole) * 10 + 1e-6);
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const sec = String(whole % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}.${tenths}` : `${m}:${sec}.${tenths}`;
}

function edIsCompiled() { return Array.isArray(ED.segments) && ED.segments.length > 0; }
function edSourceDur() {
  const v = $('ed-video');
  const vd = v && Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
  return Math.max(vd, Number(ED.source.duration_s) || 0, ED.end_s || 0, 10);
}
function edTotalDur() {
  const last = ED.timeline.at(-1);
  return last ? last.offset + (last.e - last.s) : 0;
}
function edMapRelToSrc(relT) {
  const idx = ED.timeline.findIndex((sg, i) => i + 1 === ED.timeline.length || relT < ED.timeline[i + 1].offset);
  if (idx < 0) return null;
  const sg = ED.timeline[idx];
  return {srcT: Math.max(sg.s, Math.min(sg.e, sg.s + (relT - sg.offset))), segIdx: idx};
}
function edRel() {
  const sg = ED.timeline[ED.curSeg];
  return sg ? sg.offset + Math.max(0, Math.min(sg.e - sg.s, $('ed-video').currentTime - sg.s)) : 0;
}
function edSegmentIndex(idx) {
  return idx + ED.timeline.length - ED.segments.length;
}
function edSyncPeakBounds() {
  const peak = $('ed-peak');
  peak.min = 0;
  peak.max = edSourceDur();
  peak.step = 'any';
  peak.value = ED.peak ?? (ED.start_s + (ED.end_s - ED.start_s) * 0.65);
}

function edRefreshWords(segmentIndex = null, sourceTime = null) {
  clearTimeout(ED.wordsTimer);
  const version = ++ED.wordsVersion;
  const video = $('ed-video');
  video.pause();
  ED.timeline = [];
  ED.words = [];
  renderWords();
  edRenderDurUi();
  drawOverlay();
  ED.wordsTimer = setTimeout(async () => {
    try {
      const q = new URLSearchParams({
        start_s: ED.start_s, end_s: ED.end_s, segments: JSON.stringify(ED.segments),
        hook_clip_on: $('ed-hook-clip').checked,
      });
      if (ED.peak != null) q.set('peak_s', ED.peak);
      const r = await api(`/clips/${ED.clip.id}/words?${q}`);
      if (version !== ED.wordsVersion) return;
      ED.timeline = r.timeline;
      ED.words = r.words;
      ED.curSeg = segmentIndex == null ? 0 : edSegmentIndex(segmentIndex);
      const sg = ED.timeline[ED.curSeg] || ED.timeline[0];
      video.currentTime = sourceTime != null && sourceTime >= sg.s && sourceTime < sg.e ? sourceTime : sg.s;
      edRenderDurUi();
      renderWords();
      drawOverlay();
    } catch (e) { if (version === ED.wordsVersion) toast(e.message, true); }
  }, 150);
}

function edRenderDurUi() {
  if (!ED.clip) return;
  const compiled = edIsCompiled();
  $('ed-trim-box').classList.toggle('hidden', compiled);
  $('ed-segs-box').classList.toggle('hidden', !compiled);
  const tot = edTotalDur();
  const srcD = edSourceDur();
  if (!compiled) {
    $('ed-dur-badge').textContent = `${tot.toFixed(1)} dtk · sumber ${fmtDur(srcD)}`;
    $('ed-start-val').textContent = fmtDurDec(ED.start_s);
    $('ed-end-val').textContent = fmtDurDec(ED.end_s);
  } else {
    $('ed-dur-badge').textContent = `${ED.segments.length} potongan · total ${tot.toFixed(1)} dtk`;
    const box = $('ed-segs-list');
    box.innerHTML = '';
    ED.segments.forEach((sg, idx) => {
      const d = Math.max(0.5, sg.e - sg.s);
      const adjust = (edge, delta) => {
        const lim = edSourceDur();
        if (edge === 's') {
          const ns = Math.max(0, Math.min(sg.e - 0.8, sg.s + delta));
          sg.s = Math.round(ns * 100) / 100;
        } else {
          const ne = Math.min(lim, Math.max(sg.s + 0.8, sg.e + delta));
          sg.e = Math.round(ne * 100) / 100;
        }
        edOnRangeUpdated(idx, edge === 's' ? sg.s : Math.max(sg.s, sg.e - 1.5));
      };
      box.append(el('div', { class: `seg-item${edSegmentIndex(idx) === ED.curSeg ? ' now' : ''}`, 'data-seg': String(idx) },
        el('span', { class: 'seg-idx tnum' }, `#${idx + 1}`),
        el('div', { class: 'seg-meta' },
          el('span', { class: 'seg-time tnum' }, `${fmtDurDec(sg.s)} – ${fmtDurDec(sg.e)} (${d.toFixed(1)} dtk)`),
          sg.note ? el('span', { class: 'seg-note', title: sg.note }, sg.note) : null),
        el('div', { class: 'seg-acts' },
          el('button', { type: 'button', class: 'ghost xs', title: 'Putar potongan ini', onclick: () => {
            if (!ED.timeline.length) return;
            ED.curSeg = edSegmentIndex(idx);
            const v = $('ed-video');
            v.currentTime = sg.s;
            v.play().catch(() => {});
            edRenderDurUi();
          } }, '▶'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Mundurkan awal 2 detik', onclick: () => adjust('s', -2) }, 'Awal −2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Majukan awal 2 detik', onclick: () => adjust('s', 2) }, '+2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Pendekkan akhir 2 detik', onclick: () => adjust('e', -2) }, 'Akhir −2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Perpanjang akhir 2 detik', onclick: () => adjust('e', 2) }, '+2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Hapus potongan ini', disabled: ED.segments.length <= 1, onclick: () => {
            if (ED.segments.length <= 1) return;
            ED.segments.splice(idx, 1);
            edOnRangeUpdated(Math.min(idx, ED.segments.length - 1));
          } }, '×'))));
    });
  }
  $('ed-seek').max = tot.toFixed(2);
  edSyncPeakBounds();
  edHookUi();
  if (typeof tlRender === 'function') tlRender(!TL.drag);
}

function edOnRangeUpdated(segmentIndex = null, sourceTime = null) {
  if (edIsCompiled()) {
    ED.start_s = Math.min(...ED.segments.map((x) => x.s));
    ED.end_s = Math.max(...ED.segments.map((x) => x.e));
  }
  refreshLayout();
  edRefreshWords(segmentIndex, sourceTime);
}

// ---------- v2.1: Visual Timeline Edit Video (Mini CapCut) ----------

const TL = {
  zoom: 1,
  winStart: 0,
  winEnd: 60,
  selSeg: 0,
  drag: null,
};

function tlCalcWindow() {
  const srcD = edSourceDur();
  let cMin = ED.start_s;
  let cMax = ED.end_s;
  if (edIsCompiled()) {
    cMin = Math.min(...ED.segments.map((x) => x.s));
    cMax = Math.max(...ED.segments.map((x) => x.e));
  }
  if ($('ed-hook-clip').checked && ED.peak != null) {
    cMin = Math.min(cMin, ED.peak);
    cMax = Math.max(cMax, Math.min(srcD, ED.peak + 5));
  }
  const span = Math.max(10, cMax - cMin);
  const pad = Math.max(15, Math.min(90, span * 0.45));
  const ws = Math.max(0, cMin - pad);
  const we = Math.min(srcD, Math.max(ws + 10, cMax + pad));
  return { ws, we };
}

function tlTimeToPct(t) {
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  return Math.max(0, Math.min(100, ((t - TL.winStart) / span) * 100));
}

function tlClientXToTime(clientX) {
  const track = $('tl-track');
  const rect = track.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
  return TL.winStart + ratio * (TL.winEnd - TL.winStart);
}

function tlSeekToSource(srcT) {
  const lim = edSourceDur();
  const t = Math.max(0, Math.min(lim, srcT));
  const v = $('ed-video');
  const tlIdx = ED.timeline.findIndex((sg) => t >= sg.s - 0.02 && t <= sg.e + 0.02);
  if (tlIdx >= 0) {
    ED.curSeg = tlIdx;
    if (edIsCompiled()) {
      const base = ED.timeline.length - ED.segments.length;
      if (tlIdx >= base) TL.selSeg = tlIdx - base;
    }
  }
  if (Number.isFinite(t)) v.currentTime = t;
  tlUpdatePlayhead();
  drawOverlay();
}

function tlDrawHeatmap() {
  const cvs = $('tl-heat');
  if (!cvs) return;
  const lane = $('tl-video-lane');
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(2, Math.round(lane.clientWidth * dpr));
  const h = Math.max(2, Math.round(lane.clientHeight * dpr));
  if (cvs.width !== w || cvs.height !== h) { cvs.width = w; cvs.height = h; }
  const ctx = cvs.getContext('2d');
  ctx.clearRect(0, 0, w, h);
  const hm = ED.heatmap;
  if (!Array.isArray(hm) || !hm.length) return;
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  const pts = [];
  for (const pt of hm) {
    const s = Number(pt.s ?? pt.start_time ?? 0);
    const e = Number(pt.e ?? pt.end_time ?? s);
    const val = Math.max(0, Math.min(1, Number(pt.v ?? pt.value ?? 0)));
    if (e < TL.winStart || s > TL.winEnd) continue;
    const mid = (s + e) * 0.5;
    const x = ((mid - TL.winStart) / span) * w;
    const y = h - val * (h * 0.78) - 2 * dpr;
    pts.push([x, y]);
  }
  if (pts.length < 2) return;
  ctx.beginPath();
  ctx.moveTo(pts[0][0], h);
  for (const [x, y] of pts) ctx.lineTo(x, y);
  ctx.lineTo(pts[pts.length - 1][0], h);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, 'rgba(245, 179, 1, 0.34)');
  grad.addColorStop(1, 'rgba(245, 179, 1, 0.03)');
  ctx.fillStyle = grad;
  ctx.fill();
  ctx.beginPath();
  pts.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
  ctx.strokeStyle = 'rgba(245, 179, 1, 0.52)';
  ctx.lineWidth = 1.5 * dpr;
  ctx.stroke();
}

function tlRenderRuler() {
  const ruler = $('tl-ruler');
  if (!ruler) return;
  ruler.innerHTML = '';
  const span = Math.max(1, TL.winEnd - TL.winStart);
  const pxW = Math.max(300, $('tl-track').clientWidth || 600);
  const targetSteps = Math.max(4, Math.floor(pxW / 86));
  const raw = span / targetSteps;
  const nice = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
  const step = nice.find((n) => n >= raw) || Math.ceil(raw / 60) * 60;
  const minor = step >= 10 ? step / 2 : (step >= 2 ? 1 : 0.5);
  const first = Math.ceil(TL.winStart / minor) * minor;
  for (let t = first; t <= TL.winEnd + 0.001; t += minor) {
    const isMajor = Math.abs((t / step) - Math.round(t / step)) < 0.02;
    const pct = ((t - TL.winStart) / span) * 100;
    if (pct < 0 || pct > 99.5) continue;
    ruler.append(el('span', {
      class: isMajor ? 'tl-tick tnum' : 'tl-tick minor',
      style: `left:${pct.toFixed(3)}%`,
    }, isMajor ? fmtDur(t) : ''));
  }
}

function tlRenderCaps() {
  const lane = $('tl-cap-lane');
  if (!lane) return;
  lane.innerHTML = '';
  const active = edActiveWords();
  if (!active.length) return;
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  // Kelompokkan kata per frasa agar mudah dibaca di zoom 1x maupun 2x/4x
  const phrases = [];
  let cur = null;
  for (const w of active) {
    const ws = Number(w.src_s);
    const we = ws + Math.max(0.15, Number(w.e) - Number(w.s));
    if (!cur || cur.words.length >= 7 || (ws - cur.e > 1.25) || (we - cur.s > 6.5) || ws < cur.s) {
      cur = { s: ws, e: we, words: [w.t], seg: w.seg };
      phrases.push(cur);
    } else {
      cur.e = Math.max(cur.e, we);
      cur.words.push(w.t);
    }
  }
  for (const ph of phrases) {
    if (ph.e < TL.winStart || ph.s > TL.winEnd) continue;
    const left = Math.max(0, ((ph.s - TL.winStart) / span) * 100);
    const right = Math.min(100, ((ph.e - TL.winStart) / span) * 100);
    const width = Math.max(1.2, right - left);
    const txt = ph.words.join(' ');
    const chip = el('div', {
      class: 'tl-cap-chip',
      style: `left:${left.toFixed(3)}%;width:${width.toFixed(3)}%`,
      title: `${fmtDurDec(ph.s)} · ${txt}`,
      onclick: (ev) => {
        ev.stopPropagation();
        if (ph.seg != null) ED.curSeg = ph.seg;
        tlSeekToSource(ph.s);
      },
    }, txt);
    lane.append(chip);
  }
}

function tlRenderHook() {
  const hook = $('tl-hook');
  if (!hook) return;
  const on = $('ed-hook-clip').checked && ED.peak != null;
  hook.classList.toggle('hidden', !on);
  if (!on) return;
  const srcD = edSourceDur();
  const s = Math.max(0, Math.min(srcD, Number(ED.peak)));
  const e = Math.min(srcD, s + 5);
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  const left = ((s - TL.winStart) / span) * 100;
  const width = Math.max(2.2, ((e - s) / span) * 100);
  hook.style.left = `${Math.max(0, Math.min(97, left)).toFixed(3)}%`;
  hook.style.width = `${Math.min(100 - Math.max(0, left), width).toFixed(3)}%`;
  hook.title = `Hook 5 detik: ${fmtDurDec(s)} – ${fmtDurDec(e)} (geser untuk pindah)`;
}

function tlRenderSegs() {
  const box = $('tl-segs');
  if (!box) return;
  box.innerHTML = '';
  const compiled = edIsCompiled();
  const list = compiled
    ? ED.segments.map((sg, i) => ({ s: sg.s, e: sg.e, idx: i, label: `#${i + 1} · ${(sg.e - sg.s).toFixed(1)}d` }))
    : [{ s: ED.start_s, e: ED.end_s, idx: -1, label: `Klip · ${Math.max(0, ED.end_s - ED.start_s).toFixed(1)} dtk` }];
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  for (const item of list) {
    const left = ((item.s - TL.winStart) / span) * 100;
    const width = ((item.e - item.s) / span) * 100;
    const isActive = compiled ? item.idx === TL.selSeg : true;
    const segEl = el('div', {
      class: `tl-seg${isActive ? ' active' : ''}`,
      'data-idx': String(item.idx),
      style: `left:${left.toFixed(3)}%;width:${Math.max(1.2, width).toFixed(3)}%`,
      title: `${fmtDurDec(item.s)} – ${fmtDurDec(item.e)} (${(item.e - item.s).toFixed(1)} dtk)`,
    },
    el('span', { class: 'tl-h l', 'data-edge': 'l', title: 'Tarik tepi kiri untuk potong/perpanjang awal' }),
    el('span', { class: 'tl-seg-lbl tnum' }, item.label),
    el('span', { class: 'tl-h r', 'data-edge': 'r', title: 'Tarik tepi kanan untuk potong/perpanjang akhir' }));
    box.append(segEl);
  }
  const delBtn = $('tl-del-seg');
  const rstBtn = $('tl-reset-segs');
  if (delBtn) delBtn.classList.toggle('hidden', !compiled || ED.segments.length <= 1);
  if (rstBtn) rstBtn.classList.toggle('hidden', !compiled);
}

function tlUpdatePlayhead() {
  const ph = $('tl-playhead');
  if (!ph || !ED.clip) return;
  const v = $('ed-video');
  const fallback = (ED.timeline[ED.curSeg] && ED.timeline[ED.curSeg].s) ?? ED.start_s;
  const srcT = (v.readyState >= 1 && Number.isFinite(v.currentTime)) ? v.currentTime : fallback;
  const pct = tlTimeToPct(srcT);
  ph.style.left = `${pct.toFixed(3)}%`;
  const tc = $('tl-timecode');
  if (tc) {
    const rel = edRel();
    const tot = edTotalDur();
    tc.textContent = `${fmtDurDec(rel)} / ${fmtDurDec(tot)} · Sumber ${fmtDurDec(srcT)}`;
  }
}

function tlRender(recalcWindow = false) {
  if (!ED.clip || !$('ed-timeline')) return;
  if (recalcWindow || TL.winEnd <= TL.winStart) {
    const { ws, we } = tlCalcWindow();
    TL.winStart = ws;
    TL.winEnd = we;
  }
  const track = $('tl-track');
  track.style.width = `${TL.zoom * 100}%`;
  tlRenderRuler();
  tlRenderSegs();
  tlRenderHook();
  tlRenderCaps();
  tlDrawHeatmap();
  tlUpdatePlayhead();
}

function tlSplitAtPlayhead() {
  if (!ED.clip) return;
  const v = $('ed-video');
  const srcT = Math.round((Number(v.currentTime) || 0) * 100) / 100;
  if (!edIsCompiled()) {
    if (srcT < ED.start_s + 0.8 || srcT > ED.end_s - 0.8) {
      return toast('Pindahkan garis merah (playhead) ke dalam klip (min. 0.8 dtk dari tepi) untuk memotong.', true);
    }
    ED.segments = [
      { s: ED.start_s, e: srcT, note: 'Bagian 1' },
      { s: srcT, e: ED.end_s, note: 'Bagian 2' },
    ];
    TL.selSeg = 1;
    edOnRangeUpdated(1, srcT);
    toast('Klip dipotong menjadi 2 segmen! Klik segmen lalu "Hapus segmen" untuk membuang bagian yang tidak perlu.');
    return;
  }
  if (ED.segments.length >= 30) return toast('Maksimal 30 potongan segmen.', true);
  const idx = ED.segments.findIndex((sg) => srcT >= sg.s + 0.8 && srcT <= sg.e - 0.8);
  if (idx < 0) {
    return toast('Pindahkan garis merah (playhead) ke dalam salah satu segmen (min. 0.8 dtk dari tepi) untuk memotong.', true);
  }
  const orig = ED.segments[idx];
  const leftSeg = { s: orig.s, e: srcT, note: orig.note || `Bagian ${idx + 1}` };
  const rightSeg = { s: srcT, e: orig.e, note: `Bagian ${idx + 2}` };
  ED.segments.splice(idx, 1, leftSeg, rightSeg);
  TL.selSeg = idx + 1;
  edOnRangeUpdated(idx + 1, srcT);
  toast(`Segmen #${idx + 1} dipotong di ${fmtDurDec(srcT)}.`);
}

function tlDeleteSelectedSeg() {
  if (!ED.clip || !edIsCompiled() || ED.segments.length <= 1) return;
  const idx = Math.max(0, Math.min(ED.segments.length - 1, TL.selSeg));
  const remDur = ED.segments.reduce((acc, sg, i) => (i === idx ? acc : acc + (sg.e - sg.s)), 0);
  if (remDur < 1.5) return toast('Total durasi potongan minimal 1.5 detik.', true);
  ED.segments.splice(idx, 1);
  TL.selSeg = Math.min(idx, ED.segments.length - 1);
  edOnRangeUpdated(TL.selSeg);
  toast(`Segmen #${idx + 1} dihapus.`);
}

function tlResetSegments() {
  if (!ED.clip || !edIsCompiled()) return;
  const lim = edSourceDur();
  let s = Math.min(...ED.segments.map((x) => x.s));
  let e = Math.max(...ED.segments.map((x) => x.e));
  if (e - s < 3.0) {
    e = Math.min(lim, s + 3.0);
    if (e - s < 3.0) s = Math.max(0, e - 3.0);
  }
  ED.segments = [];
  ED.start_s = Math.round(s * 100) / 100;
  ED.end_s = Math.round(e * 100) / 100;
  TL.selSeg = 0;
  edOnRangeUpdated(null, ED.start_s);
  toast('Semua potongan digabung kembali menjadi 1 klip utuh.');
}

function tlSetupInteractions() {
  const track = $('tl-track');
  if (!track) return;

  $('tl-play').onclick = () => $('ed-play').click();
  $('tl-split').onclick = tlSplitAtPlayhead;
  $('tl-del-seg').onclick = tlDeleteSelectedSeg;
  $('tl-reset-segs').onclick = tlResetSegments;

  document.querySelectorAll('#tl-zoom button').forEach((btn) => {
    btn.addEventListener('click', () => {
      TL.zoom = Number(btn.dataset.z) || 1;
      document.querySelectorAll('#tl-zoom button').forEach((b) => b.classList.toggle('on', b === btn));
      tlRender(false);
    });
  });

  track.addEventListener('pointerdown', (ev) => {
    if (!ED.clip) return;
    const handle = ev.target.closest('.tl-h');
    const hookEl = ev.target.closest('#tl-hook');
    const segEl = ev.target.closest('.tl-seg');
    const capEl = ev.target.closest('.tl-cap-chip');
    if (capEl) return; // ditangani onclick chip caption

    ev.preventDefault();
    const v = $('ed-video');
    v.pause();

    if (handle && segEl) {
      const idx = Number(segEl.dataset.idx);
      const edge = handle.dataset.edge;
      if (idx >= 0) TL.selSeg = idx;
      handle.classList.add('dragging');
      TL.drag = { type: edge === 'l' ? 'trim-l' : 'trim-r', idx, handleEl: handle, segEl, moved: false };
      track.setPointerCapture(ev.pointerId);
      return;
    }

    if (hookEl) {
      const startT = tlClientXToTime(ev.clientX);
      TL.drag = { type: 'hook', startT, origPeak: Number(ED.peak ?? ED.start_s), moved: false };
      track.setPointerCapture(ev.pointerId);
      return;
    }

    if (segEl) {
      const idx = Number(segEl.dataset.idx);
      if (idx >= 0 && idx !== TL.selSeg) {
        TL.selSeg = idx;
        tlRenderSegs();
      }
    }

    // Scrub playhead di ruler / area video / segmen
    TL.drag = { type: 'scrub', moved: false };
    track.setPointerCapture(ev.pointerId);
    tlSeekToSource(tlClientXToTime(ev.clientX));
  });

  track.addEventListener('pointermove', (ev) => {
    if (!TL.drag || !ED.clip) return;
    const d = TL.drag;
    d.moved = true;
    const srcD = edSourceDur();
    const t = tlClientXToTime(ev.clientX);

    if (d.type === 'scrub') {
      tlSeekToSource(t);
      return;
    }

    if (d.type === 'hook') {
      const dt = t - d.startT;
      const np = Math.round(Math.max(0, Math.min(Math.max(0, srcD - 1), d.origPeak + dt)) * 100) / 100;
      ED.peak = np;
      $('ed-peak').value = np;
      $('ed-peak-val').textContent = fmtDur(np);
      tlRenderHook();
      $('ed-video').currentTime = np;
      tlUpdatePlayhead();
      return;
    }

    const r = Math.round(t * 100) / 100;
    if (d.idx < 0) {
      // Single clip trim
      if (d.type === 'trim-l') {
        ED.start_s = Math.max(0, Math.min(ED.end_s - 3.0, r));
        $('ed-video').currentTime = ED.start_s;
      } else {
        ED.end_s = Math.min(srcD, Math.max(ED.start_s + 3.0, r));
        $('ed-video').currentTime = ED.end_s;
      }
      $('ed-start-val').textContent = fmtDurDec(ED.start_s);
      $('ed-end-val').textContent = fmtDurDec(ED.end_s);
      $('ed-dur-badge').textContent = `${(ED.end_s - ED.start_s).toFixed(1)} dtk · sumber ${fmtDur(srcD)}`;
    } else {
      // Multi-segment trim
      const sg = ED.segments[d.idx];
      if (!sg) return;
      const prev = ED.segments[d.idx - 1];
      const next = ED.segments[d.idx + 1];
      const minBound = prev ? prev.e : 0;
      const maxBound = next ? next.s : srcD;
      if (d.type === 'trim-l') {
        sg.s = Math.max(minBound, Math.min(sg.e - 0.8, r));
        $('ed-video').currentTime = sg.s;
      } else {
        sg.e = Math.min(maxBound, Math.max(sg.s + 0.8, r));
        $('ed-video').currentTime = sg.e;
      }
      const tot = ED.segments.reduce((acc, x) => acc + (x.e - x.s), 0);
      $('ed-dur-badge').textContent = `${ED.segments.length} potongan · total ${tot.toFixed(1)} dtk`;
    }
    tlRenderSegs();
    tlUpdatePlayhead();
  });

  const finishDrag = () => {
    if (!TL.drag) return;
    const d = TL.drag;
    TL.drag = null;
    if (d.handleEl) d.handleEl.classList.remove('dragging');
    if (!d.moved) return;
    if (d.type === 'trim-l' || d.type === 'trim-r') {
      const edgeT = d.idx < 0
        ? (d.type === 'trim-l' ? ED.start_s : Math.max(ED.start_s, ED.end_s - 1.5))
        : (d.type === 'trim-l' ? ED.segments[d.idx].s : Math.max(ED.segments[d.idx].s, ED.segments[d.idx].e - 1.5));
      edOnRangeUpdated(d.idx >= 0 ? d.idx : null, edgeT);
      tlRender(true);
    } else if (d.type === 'hook') {
      refreshLayout();
      edRefreshWords();
      tlRender(true);
    }
  };
  track.addEventListener('pointerup', finishDrag);
  track.addEventListener('pointercancel', finishDrag);

  // Shortcut keyboard di Editor: Spasi Putar/Jeda, ←/→ ±1 dtk, Shift+←/→ ±5 dtk, Ctrl+S Simpan
  window.addEventListener('keydown', (ev) => {
    if (!$('view-editor').classList.contains('on') || !ED.clip) return;
    const ae = document.activeElement;
    const isTextInput = ae && (['INPUT', 'TEXTAREA', 'SELECT'].includes(ae.tagName) || ae.isContentEditable);
    const isInteractive = isTextInput || (ae && ae.tagName === 'BUTTON');
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
      ev.preventDefault();
      if ($('ed-save') && !$('ed-save').disabled) $('ed-save').click();
      return;
    }
    if ((ev.ctrlKey || ev.metaKey) && !isTextInput && ev.key.toLowerCase() === 'z') {
      ev.preventDefault();
      if (ev.shiftKey) edRedo();
      else edUndo();
      return;
    }
    if ((ev.ctrlKey || ev.metaKey) && !isTextInput && ev.key.toLowerCase() === 'y') {
      ev.preventDefault();
      edRedo();
      return;
    }
    if (ev.code === 'Space' && !isInteractive) {
      ev.preventDefault();
      $('ed-play').click();
    } else if ((ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') && !isTextInput) {
      ev.preventDefault();
      const step = ev.shiftKey ? 5 : 1;
      const delta = ev.key === 'ArrowRight' ? step : -step;
      tlSeekToSource(($('ed-video').currentTime || 0) + delta);
    }
  });
}
tlSetupInteractions();

document.querySelectorAll('[data-trim]').forEach((btn) => {
  btn.addEventListener('click', () => {
    if (!ED.clip || edIsCompiled()) return;
    const edge = btn.dataset.trim;
    const delta = Number(btn.dataset.delta);
    const lim = edSourceDur();
    if (edge === 'start') {
      const ns = Math.max(0, Math.min(ED.end_s - 3, ED.start_s + delta));
      if (Math.abs(ns - ED.start_s) < 0.05) return toast(delta > 0 ? 'Durasi minimal 3 detik.' : 'Sudah di awal video.', true);
      ED.start_s = Math.round(ns * 100) / 100;
      $('ed-video').currentTime = ED.start_s;
    } else {
      const ne = Math.min(lim, Math.max(ED.start_s + 3, ED.end_s + delta));
      if (Math.abs(ne - ED.end_s) < 0.05) return toast(delta < 0 ? 'Durasi minimal 3 detik.' : 'Sudah di akhir video.', true);
      ED.end_s = Math.round(ne * 100) / 100;
      $('ed-video').currentTime = Math.max(ED.start_s, ED.end_s - 2.0);
    }
    edOnRangeUpdated(null, $('ed-video').currentTime);
  });
});

$('ed-set-start').onclick = () => {
  if (!ED.clip || edIsCompiled()) return;
  const ct = $('ed-video').currentTime;
  const ns = Math.max(0, Math.min(ED.end_s - 3, ct));
  ED.start_s = Math.round(ns * 100) / 100;
  edOnRangeUpdated(null, ct);
  toast(`Awal klip diatur ke ${fmtDurDec(ED.start_s)}.`);
};
$('ed-set-end').onclick = () => {
  if (!ED.clip || edIsCompiled()) return;
  const ct = $('ed-video').currentTime;
  const lim = edSourceDur();
  const ne = Math.min(lim, Math.max(ED.start_s + 3, ct));
  ED.end_s = Math.round(ne * 100) / 100;
  edOnRangeUpdated(null, ct);
  toast(`Akhir klip diatur ke ${fmtDurDec(ED.end_s)}.`);
};
$('ed-seg-add').onclick = () => {
  if (!ED.clip || !edIsCompiled()) return;
  const lim = edSourceDur();
  const s = Math.max(0, Math.min(lim - 1.5, $('ed-video').currentTime || 0));
  const e = Math.min(lim, s + 5.0);
  if (ED.segments.length >= 30) return toast('Maksimal 30 potongan.', true);
  const added = { s: Math.round(s * 100) / 100, e: Math.round(e * 100) / 100, note: 'Potongan tambahan' };
  ED.segments.push(added);
  ED.segments.sort((a, b) => a.s - b.s);
  edOnRangeUpdated(ED.segments.indexOf(added));
  toast('Potongan 5 detik ditambahkan.');
};

async function openEditor(cid) {
  clearTimeout(ED.wordsTimer);
  const version = ++ED.wordsVersion;
  let r;
  try { r = await api(`/clips/${cid}/words`); } catch (e) { return toast(e.message, true); }
  if (version !== ED.wordsVersion) return;
  ED.timeline = r.timeline;
  ED.peak = r.clip.peak_s;
  ED.clip = r.clip;
  ED.formatOptions = JSON.parse(r.clip.format_options || '{}');
  const rawFx = ED.formatOptions && typeof ED.formatOptions === 'object' ? ED.formatOptions.caption_fx : null;
  const rawHs = ED.formatOptions && typeof ED.formatOptions === 'object' ? ED.formatOptions.hook_style : null;
  if (ED.formatOptions && typeof ED.formatOptions === 'object') {
    delete ED.formatOptions.caption_fx;
    delete ED.formatOptions.hook_style;
  }
  ED.captionFx = {
    shadow_px: rawFx && rawFx.shadow_px != null ? Number(rawFx.shadow_px) : 2,
    animation: (rawFx && rawFx.animation) || 'none',
    alignment: (rawFx && rawFx.alignment) || 'center',
    highlight_mode: (rawFx && rawFx.highlight_mode) || 'word',
    position_y: rawFx && rawFx.position_y != null ? Number(rawFx.position_y) : null,
    font_size: rawFx && rawFx.font_size != null ? Number(rawFx.font_size) : null,
    bold: rawFx && rawFx.bold != null ? !!rawFx.bold : null,
    max_width_pct: rawFx && rawFx.max_width_pct != null ? Number(rawFx.max_width_pct) : 0.88,
    safe_margin_pct: rawFx && rawFx.safe_margin_pct != null ? Number(rawFx.safe_margin_pct) : 0.06,
    bg_opacity: rawFx && rawFx.bg_opacity != null ? Number(rawFx.bg_opacity) : 0.85,
  };
  const defHookY = r.clip.format === 'gaming916' ? 0.06 : 0.10;
  ED.hookStyle = {
    font_family: (rawHs && rawHs.font_family) || 'Poppins ExtraBold',
    font_size: rawHs && rawHs.font_size != null ? Number(rawHs.font_size) : 76,
    position_y: rawHs && rawHs.position_y != null ? Number(rawHs.position_y) : defHookY,
    alignment: (rawHs && rawHs.alignment) || 'center',
    color: (rawHs && rawHs.color) || '#111111',
    bg_color: (rawHs && rawHs.bg_color) || '#FFFFFF',
    box: rawHs && rawHs.box != null ? !!rawHs.box : true,
    bold: rawHs && rawHs.bold != null ? !!rawHs.bold : false,
    shadow_px: rawHs && rawHs.shadow_px != null ? Number(rawHs.shadow_px) : 0,
    duration_s: rawHs && rawHs.duration_s != null ? Number(rawHs.duration_s) : 3.0,
  };
  if ($('ed-cap-anim')) $('ed-cap-anim').value = ED.captionFx.animation;
  if ($('ed-cap-himode')) $('ed-cap-himode').value = ED.captionFx.highlight_mode;
  if ($('ed-cap-align')) $('ed-cap-align').value = ED.captionFx.alignment;
  if ($('ed-cap-shadow')) $('ed-cap-shadow').value = String(ED.captionFx.shadow_px);
  const initSubSize = ED.captionFx.font_size ?? (r.style && r.style.font_size) ?? 92;
  const initSubY = Math.round(((ED.captionFx.position_y ?? (r.style && r.style.position_y) ?? 0.75)) * 100);
  if ($('ed-sub-size')) $('ed-sub-size').value = String(initSubSize);
  if ($('ed-sub-size-range')) $('ed-sub-size-range').value = String(Math.max(24, Math.min(160, initSubSize)));
  if ($('ed-sub-pos-y')) $('ed-sub-pos-y').value = String(initSubY);
  if ($('ed-sub-pos-y-range')) $('ed-sub-pos-y-range').value = String(Math.max(10, Math.min(90, initSubY)));
  if ($('ed-cap-max-width')) $('ed-cap-max-width').value = String(Math.round((ED.captionFx.max_width_pct ?? 0.88) * 100));
  if ($('ed-cap-bg-opacity')) $('ed-cap-bg-opacity').value = String(Math.round((ED.captionFx.bg_opacity ?? 0.85) * 100));
  if ($('ed-cap-bold')) $('ed-cap-bold').checked = ED.captionFx.bold != null ? !!ED.captionFx.bold : !!(r.style && r.style.bold);
  if ($('ed-hook-font')) {
    const hf = $('ed-hook-font');
    hf.innerHTML = '';
    const fontList = FONTS.length ? FONTS : ['Poppins ExtraBold', 'Poppins SemiBold', 'Anton', 'Bebas Neue', 'Archivo Black'];
    fontList.forEach((n) => hf.append(el('option', { value: n, selected: n === ED.hookStyle.font_family }, n)));
  }
  if ($('ed-hook-size')) $('ed-hook-size').value = String(ED.hookStyle.font_size);
  if ($('ed-hook-pos-y')) $('ed-hook-pos-y').value = String(Math.round(ED.hookStyle.position_y * 100));
  if ($('ed-hook-align')) $('ed-hook-align').value = ED.hookStyle.alignment;
  if ($('ed-hook-color')) $('ed-hook-color').value = ED.hookStyle.color.toLowerCase();
  if ($('ed-hook-bg')) $('ed-hook-bg').value = ED.hookStyle.bg_color.toLowerCase();
  if ($('ed-hook-box')) $('ed-hook-box').checked = !!ED.hookStyle.box;
  if ($('ed-hook-bold')) $('ed-hook-bold').checked = !!ED.hookStyle.bold;
  if ($('ed-hook-shadow')) $('ed-hook-shadow').value = String(ED.hookStyle.shadow_px ?? 0);
  if ($('ed-hook-dur')) $('ed-hook-dur').value = String(ED.hookStyle.duration_s);
  ED.words = r.words;
  ED.transcript = r.transcript || null;
  ED.overrides = JSON.parse(r.clip.caption_overrides || '{}');
  ED.styleId = r.clip.caption_style_id || (r.style && r.style.id);
  ED.source = r.source || { width: 1920, height: 1080, duration_s: r.clip.end_s };
  ED.facecam = r.facecam || null;
  ED.heatmap = Array.isArray(r.heatmap) ? r.heatmap : [];
  ED.start_s = Number(r.clip.start_s);
  ED.end_s = Number(r.clip.end_s);
  ED.segments = clipSegs(r.clip).map((x) => ({ s: Number(x.s), e: Number(x.e), note: x.note || '' }));
  ED.curSeg = 0;
  TL.zoom = 1;
  TL.selSeg = 0;
  document.querySelectorAll('#tl-zoom button').forEach((b) => b.classList.toggle('on', b.dataset.z === '1'));
  let gc = {};
  try { gc = JSON.parse(r.clip.gaming_crop || '{}'); } catch { gc = {}; }
  ED.gamingCrop = {
    ...gc,
    mode: gc.mode === 'manual' ? 'manual' : 'auto',
    facecam: Array.isArray(gc.facecam) ? gc.facecam : null,
    gameplay: Array.isArray(gc.gameplay) ? gc.gameplay : null,
  };
  ED.titles = [];
  if (!STYLES.length) await loadStyles();
  show('editor');
  const c = ED.clip;
  $('ed-head').textContent = `Edit klip #${c.rank}`;
  initExports(c);
  ED.format = c.format;
  edFmt.set(c.format);
  edGmode.set(ED.gamingCrop.mode);
  if (typeof EditorHistory === 'function') {
    if (!ED.history) ED.history = new EditorHistory(50);
    setTimeout(() => {
      if (ED.clip && ED.clip.id === c.id) {
        ED.history.reset(edCaptureHistoryState());
        edRefreshHistoryUI();
        edUpdateEffectiveSummary();
      }
    }, 50);
  }
  $('ed-face').checked = !!c.face_tracking;
  $('ed-split').value = Math.round((c.gaming_split || 0.4) * 100);
  $('ed-hook-clip').checked = !!c.hook_clip_on;
  edRenderDurUi();
  edFormatUi();
  $('ed-title').value = c.hook_title;
  $('ed-title-ov').checked = !!c.title_overlay;
  $('ed-subs').checked = !!c.subtitle_on;
  edStageShape();
  const v = $('ed-video');
  v.src = media(`/sessions/${c.session_id}/source`);
  v.onloadedmetadata = () => {
    if (Number.isFinite(v.duration) && v.duration > 0 && !ED.source.duration_s) ED.source.duration_s = v.duration;
    if (ED.timeline.length) v.currentTime = ED.timeline[0].s;
    edRenderDurUi();
    gcRenderBoxes();
    tlRender(true);
    drawOverlay();
  };
  v.onloadeddata = () => { gcRenderBoxes(); drawOverlay(); };
  v.onerror = () => toast('Video sumber tidak bisa diputar (mungkin sudah dihapus). Caption tetap bisa diedit.', true);
  renderPresets();
  renderTranscriptUi();
  renderWords();
  fillCustomForm(edStyle());
  tlRender(true);
  if (window.DEATH_EXPANSION && typeof window.DEATH_EXPANSION.loadClipExpansionState === 'function') {
    window.DEATH_EXPANSION.loadClipExpansionState();
  }
  drawOverlay();
  if (ED.transcript && ED.transcript.running) pollEditorTranscript();
}

const edFmt = choice('ed-format', (v) => { ED.format = v; edFormatUi(); });
const edGmode = choice('ed-gmode', (v) => {
  ED.gamingCrop.mode = v === 'manual' ? 'manual' : 'auto';
  if (ED.gamingCrop.mode === 'manual') gcEnsureBoxes();
  edFormatUi();
});
function edStageShape() {
  const f = ED.format;
  $('ed-stage').className = 'stage' + (f === 'square' ? ' square' : f === 'landscape' ? ' landscape' : f === 'blurbg916' ? ' blur' : '');
}
function edHookUi() {
  const c = ED.clip;
  if (!c) return;
  const on = $('ed-hook-clip').checked;
  $('ed-peak-box').classList.toggle('hidden', !on);
  if (!on) return;
  $('ed-peak-val').textContent = fmtDur(Number($('ed-peak').value));
  $('ed-peak-info').textContent = ED.timeline.map(sg => `${fmtDurDec(sg.s)}–${fmtDurDec(sg.e)}`).join(' → ');

}
const FRAMING_FIELDS = ['mode', 'x', 'y', 'zoom', 'background', 'color', 'blur', 'dim'];

function framingSettings() {
  const background = ED.formatOptions?.[ED.format]?.background;
  return {
    mode: 'auto', x: 0.5, y: 0.5, zoom: 1, blur: 24, dim: 0.08, color: '#000000',
    ...(ED.formatOptions?.[ED.format] || {}),
    background: background === 'black' ? 'solid' : background || (ED.format === 'blurbg916' ? 'blur' : 'solid'),
  };
}

function showShotFraming() {
  const shot = currentShot();
  const options = framingSettings();
  const panel = $('ed-shot-framing');
  const visible = ED.format === 'face916' && options.mode === 'auto' && shot?.e > shot?.s;
  panel.classList.toggle('hidden', !visible);
  if (!visible) { delete panel.dataset.range; return; }
  const range = `${shot.s}-${shot.e}`;
  if (panel.dataset.range === range) return;
  panel.dataset.range = range;
  const saved = options.shots?.find((item) => item.s === shot.s && item.e === shot.e);
  $('ed-shot-range').textContent = `Shot ${fmtDur(shot.s)}–${fmtDur(shot.e)}`;
  for (const key of ['x', 'y', 'zoom']) $(`ed-shot-${key}`).value = saved?.[key] ?? (key === 'zoom' ? 1 : 0.5);
}

function setShotFraming(reset) {
  const shot = currentShot();
  if (!shot || shot.e <= shot.s) return;
  const options = framingSettings();
  const shots = (options.shots || []).filter((item) => item.s !== shot.s || item.e !== shot.e);
  if (!reset && shots.length >= 150) return toast('Maksimal 150 override shot.', true);
  if (!reset) shots.push({ s: shot.s, e: shot.e, x: Number($('ed-shot-x').value),
    y: Number($('ed-shot-y').value), zoom: Number($('ed-shot-zoom').value) });
  ED.formatOptions.face916 = { ...options, shots };
  delete $('ed-shot-framing').dataset.range;
  refreshLayout();
}
$('ed-shot-apply').onclick = () => setShotFraming(false);
$('ed-shot-reset').onclick = () => setShotFraming(true);

function showFraming() {
  const blurPreset = ED.format === 'blurbg916';
  const options = framingSettings();
  const fit = blurPreset || options.mode === 'fit' || (ED.format === 'landscape' && options.mode === 'auto');
  const fill = !blurPreset && options.mode === 'fill';
  const visible = { mode: !blurPreset, x: fill, y: fill || fit, zoom: fill,
    background: fit, color: fit && options.background === 'solid', blur: fit && options.background === 'blur', dim: fit && options.background === 'blur' };
  $('ed-framing').classList.toggle('hidden', ED.format === 'gaming916');
  for (const key of FRAMING_FIELDS) {
    $(`ed-framing-${key}`).value = options[key];
    $(`ed-framing-${key}-label`).classList.toggle('hidden', !visible[key]);
  }
}

for (const key of FRAMING_FIELDS) {
  $(`ed-framing-${key}`).addEventListener('input', (event) => {
    if (!ED.clip) return;
    const input = event.target;
    const value = input.type === 'range' ? Number(input.value) : input.value;
    ED.formatOptions[ED.format] = { ...framingSettings(), [key]: value };
    if (input.tagName === 'SELECT') showFraming();
    refreshLayout();
  });
}

function edFormatUi() {
  const f = ED.format;
  const isGaming = f === 'gaming916';
  const manual = gcIsManual();
  $('ed-split-box').classList.toggle('hidden', !isGaming);
  $('ed-gmode-box').classList.toggle('hidden', !isGaming);
  $('ed-gaming-layout').classList.toggle('hidden', !isGaming);
  $('ed-gameplay-fit').checked = !!ED.gamingCrop.gameplay_fit;
  $('ed-gaming-swap').checked = !!ED.gamingCrop.swap;
  $('ed-no-facecam').checked = ED.gamingCrop.no_facecam === 'fit';
  $('ed-no-facecam').disabled = manual;
  $('ed-crop-box').classList.toggle('hidden', !manual);
  $('ed-split-val').textContent = `${$('ed-split').value}%`;
  $('ed-face').disabled = !['face916', 'square', 'gaming916'].includes(f) || manual;
  $('ed-stage-hint').textContent = manual
    ? 'Preview langsung sesuai area Facecam (atas) dan Gameplay (bawah) yang kamu pilih.'
    : 'Preview memakai video sumber dengan crop tengah. Posisi wajah dan layout 2 orang terlihat di hasil render.';
  edStageShape();
  showFraming();
  refreshLayout();
  edHookUi();
  if (manual) gcRenderBoxes();
  drawOverlay();
}
$('ed-split').addEventListener('input', edFormatUi);
$('ed-face').addEventListener('change', edFormatUi);
for (const [id, key] of [['ed-gameplay-fit', 'gameplay_fit'], ['ed-gaming-swap', 'swap'], ['ed-no-facecam', 'no_facecam']]) {
  $(id).addEventListener('change', () => {
    ED.gamingCrop[key] = $(id).checked ? (key === 'no_facecam' ? 'fit' : true) : false;
    edFormatUi();
  });
}
$('ed-hook-clip').addEventListener('change', () => { refreshLayout(); edRefreshWords(); });
$('ed-peak').addEventListener('input', () => {
  ED.peak = Number($('ed-peak').value);
  refreshLayout();
  edRefreshWords();
});

function drawOverlay() {
  if (!ED.clip || !$('view-editor').classList.contains('on')) return;
  gcDrawCanvases();
  showShotFraming();
  const st = edStyle();
  if (!st) return;
  const t = edRel();
  const dur = edTotalDur();
  const stage = $('ed-stage');
  const H = stage.clientHeight;
  const land = ED.format === 'landscape';
  const fx = ED.captionFx || { shadow_px: 2, animation: 'none', alignment: 'center', highlight_mode: 'word' };
  const effSize = fx.font_size != null ? Number(fx.font_size) : st.font_size;
  const effBold = fx.bold != null ? !!fx.bold : !!st.bold;
  const px = effSize * (land ? 0.75 * H / 1080 : H / 1920);
  const cap = $('ed-ov-cap');
  cap.innerHTML = '';
  // Subtitle positioning is strictly independent of face tracking / facecam / dual-shot layout.
  const y = Math.max(0.08, Math.min(0.92, fx.position_y != null ? Number(fx.position_y) : (st.position_y ?? 0.75)));
  cap.style.top = `${y * 100}%`;
  const alignKey = fx.alignment || 'center';
  const hiMode = fx.highlight_mode || 'word';
  const animMode = fx.animation || 'none';
  const shadowPx = Math.max(0, Math.min(10, Number(fx.shadow_px ?? 2)));
  const maxW = Math.max(50, Math.min(96, Math.round((fx.max_width_pct ?? 0.88) * 100)));
  const sidePad = Math.max(4, Math.round((100 - maxW) / 2));
  const bgOp = Math.max(0, Math.min(1, Number(fx.bg_opacity ?? 0.85)));
  cap.style.textAlign = alignKey;
  cap.style.paddingLeft = `${sidePad}%`;
  cap.style.paddingRight = `${sidePad}%`;
  if ($('ed-subs').checked) {
    const activeWords = edActiveWords().filter(w => w.seg === ED.curSeg);
    const groups = groupWords(activeWords, Math.max(1, st.words_per_line || 3));
    let rendered = false;
    const renderStyledLine = (group, activeIdx, isSample = false) => {
      const line = el('span');
      group.forEach((w, k) => {
        const txt = st.uppercase ? w.t.toUpperCase() : w.t;
        const isHi = hiMode === 'phrase' ? true : (hiMode === 'word' ? k === activeIdx : false);
        const wordSpan = el('span', { style: `color:${isHi ? st.highlight_color : st.color}` }, txt);
        if (animMode === 'pop' && isHi) {
          wordSpan.style.display = 'inline-block';
          wordSpan.style.transform = 'scale(1.08)';
        }
        line.append(wordSpan, k < group.length - 1 ? ' ' : '');
      });
      const scaleFactor = land ? 0.75 * H / 1080 : H / 1920;
      Object.assign(line.style, {
        fontFamily: `"${st.font_family}"`, fontSize: `${px}px`, fontWeight: effBold ? '700' : '400',
        color: st.color,
        opacity: isSample ? '0.78' : (animMode === 'fade' ? '0.95' : '1'),
      });
      const o = Math.max(0, st.outline_px * scaleFactor);
      if (st.box) {
        const hex = (st.outline_color || '#000000').replace('#', '');
        const r = parseInt(hex.slice(0, 2), 16) || 0;
        const g = parseInt(hex.slice(2, 4), 16) || 0;
        const b = parseInt(hex.slice(4, 6), 16) || 0;
        Object.assign(line.style, { background: `rgba(${r},${g},${b},${bgOp})`, padding: `${o * 0.6}px ${o}px`, boxDecorationBreak: 'clone' });
      } else if (o > 0) {
        line.style.webkitTextStroke = `${o * 2}px ${st.outline_color}`;
        line.style.paintOrder = 'stroke fill';
      }
      if (shadowPx > 0) {
        const sh = Math.max(1, Math.round(shadowPx * scaleFactor * 2));
        line.style.textShadow = `${sh}px ${sh}px ${Math.max(1, sh)}px rgba(0,0,0,0.85)`;
      }
      cap.append(line);
    };
    for (let gi = 0; gi < groups.length; gi++) {
      const g = groups[gi];
      const nxt = gi + 1 < groups.length ? groups[gi + 1][0].s : (ED.timeline[ED.curSeg + 1]?.offset ?? dur);
      const hold = Math.min(nxt, g[g.length - 1].e + 0.4);
      if (t < g[0].s || t >= hold) continue;
      let active = 0;
      for (let k = 0; k < g.length; k++) if (t >= g[k].s) active = k;
      renderStyledLine(g, active, false);
      rendered = true;
      break;
    }
    if (!rendered && ED.words.length === 0) {
      const sampleWords = [{ t: 'Contoh' }, { t: 'subtitle' }, { t: 'aktif' }].slice(0, Math.max(1, Math.min(3, st.words_per_line || 3)));
      renderStyledLine(sampleWords, Math.min(1, sampleWords.length - 1), true);
    }
  }
  const ti = $('ed-ov-title');
  const hs = ED.hookStyle || {
    font_family: 'Poppins ExtraBold', font_size: 76, position_y: ED.format === 'gaming916' ? 0.06 : 0.10,
    alignment: 'center', color: '#111111', bg_color: '#FFFFFF', box: true, duration_s: 3.0,
  };
  const showTitle = $('ed-title-ov').checked && t < (hs.duration_s || 3.0) && $('ed-title').value.trim();
  ti.classList.toggle('hidden', !showTitle);
  if (showTitle) {
    ti.innerHTML = '';
    const hAlign = hs.alignment || 'center';
    ti.style.top = `${Math.max(5, Math.min(95, (hs.position_y ?? 0.10) * 100))}%`;
    ti.style.textAlign = hAlign;
    ti.style.paddingLeft = hAlign === 'left' ? '8%' : '4%';
    ti.style.paddingRight = hAlign === 'right' ? '8%' : '4%';
    const sp = el('span', {}, $('ed-title').value.trim());
    const scaleFactor = land ? 0.75 * H / 1080 : H / 1920;
    Object.assign(sp.style, {
      fontFamily: `"${hs.font_family || 'Poppins ExtraBold'}"`,
      fontSize: `${(hs.font_size || 76) * scaleFactor}px`,
      fontWeight: hs.bold ? '700' : '400',
      color: hs.color || '#111111',
      background: hs.box ? (hs.bg_color || '#FFFFFF') : 'transparent',
      padding: hs.box ? `${Math.max(2, 10 * scaleFactor)}px ${Math.max(4, 18 * scaleFactor)}px` : '0',
    });
    if (!hs.box) {
      sp.style.webkitTextStroke = `${Math.max(1, 4 * scaleFactor)}px ${hs.bg_color || '#000000'}`;
      sp.style.paintOrder = 'stroke fill';
    }
    if ((hs.shadow_px || 0) > 0) {
      const hsh = Math.max(1, Math.round(hs.shadow_px * scaleFactor * 2));
      sp.style.textShadow = `${hsh}px ${hsh}px ${Math.max(1, hsh)}px rgba(0,0,0,0.85)`;
    }
    ti.append(sp);
  }
  $('ed-seek').value = t.toFixed(2);
  $('ed-time').textContent = `${fmtDur(t)} / ${fmtDur(dur)}`;
  tlUpdatePlayhead();
  document.querySelectorAll('#ed-words input').forEach((inp) => {
    inp.classList.toggle('now', t >= Number(inp.dataset.s) && t < Number(inp.dataset.e));
  });
  if (edIsCompiled()) {
    document.querySelectorAll('#ed-segs-list .seg-item').forEach((row, i) => {
      row.classList.toggle('now', edSegmentIndex(i) === ED.curSeg);
    });
  }
}

function edLoop() {
  const v = $('ed-video');
  const sg = ED.timeline[ED.curSeg];
  if (sg && !v.seeking && v.currentTime >= sg.e) edAdvance();
  drawOverlay();
  if (!v.paused) ED.raf = requestAnimationFrame(edLoop);
}

function edAdvance() {
  const v = $('ed-video');
  const next = ED.curSeg + 1;
  const finished = next >= ED.timeline.length;
  if (finished) v.pause();
  ED.curSeg = finished ? 0 : next;
  v.currentTime = ED.timeline[ED.curSeg].s;
  if (!finished && v.paused) v.play().catch(() => {});
}

$('ed-video').addEventListener('ended', () => {
  if (ED.timeline.length && $('ed-video').ended) edAdvance();
});
$('ed-play').onclick = () => {
  const v = $('ed-video');
  const sg = ED.timeline[ED.curSeg];
  if (!sg) return;
  if (v.paused) {
    if (v.currentTime < sg.s || v.currentTime >= sg.e) v.currentTime = sg.s;
    v.play().catch(() => {});
  } else v.pause();
};
$('ed-video').addEventListener('play', () => {
  $('ed-play').textContent = 'Jeda';
  if ($('tl-play')) $('tl-play').textContent = '⏸ Jeda';
  ED.raf = requestAnimationFrame(edLoop);
});
$('ed-video').addEventListener('pause', () => {
  $('ed-play').textContent = 'Putar';
  if ($('tl-play')) $('tl-play').textContent = '▶ Putar';
  cancelAnimationFrame(ED.raf);
  drawOverlay();
});
$('ed-video').addEventListener('seeked', drawOverlay);
$('ed-seek').addEventListener('input', () => {
  const m = edMapRelToSrc(Number($('ed-seek').value));
  if (!m) return;
  ED.curSeg = m.segIdx;
  $('ed-video').currentTime = m.srcT;
});
['ed-title', 'ed-title-ov', 'ed-subs'].forEach((id) => $(id).addEventListener('input', drawOverlay));
window.addEventListener('resize', () => { gcRenderBoxes(); tlRender(false); drawOverlay(); });

let edTrTimer = null;

function renderTranscriptUi() {
  const tr = ED.transcript || { status: 'not_started', word_count: 0, segment_count: 0, segments: [] };
  const stEl = $('ed-tr-status');
  const btnRun = $('ed-retranscribe');
  const btnCancel = $('ed-cancel-transcribe');
  const segCnt = $('ed-tr-seg-cnt');
  const segBox = $('ed-tr-segs');
  if (stEl) {
    let text = 'Status transkrip: belum dijalankan.';
    stEl.classList.remove('ok', 'bad');
    if (tr.running || tr.status === 'running') {
      text = `Transkrip berjalan (${Math.round(tr.pct || 0)}%) — ${tr.detail || 'memproses audio…'}`;
    } else if (tr.status === 'ok') {
      text = `Transkrip selesai (${tr.word_count || ED.words.length} kata · ${tr.segment_count || (tr.segments || []).length} segmen${tr.language ? ` · bahasa: ${tr.language}` : ''})`;
      stEl.classList.add('ok');
    } else if (tr.status === 'no_speech') {
      text = 'Transkrip selesai: tidak ada ucapan terdeteksi di audio.';
    } else if (tr.status === 'no_audio') {
      text = 'Video tidak memiliki track audio (subtitle tidak tersedia).';
    } else if (tr.status === 'cancelled') {
      text = 'Transkrip dibatalkan oleh pengguna.';
    } else if (tr.status === 'error') {
      text = `Transkrip gagal: ${tr.error || 'model offline belum tersedia. Buka Pengaturan -> Transkrip Offline.'}`;
      stEl.classList.add('bad');
    }
    stEl.textContent = text;
  }
  if (btnRun) btnRun.disabled = !!(tr.running || tr.status === 'running');
  if (btnCancel) btnCancel.classList.toggle('hidden', !(tr.running || tr.status === 'running'));
  const segs = Array.isArray(tr.segments) ? tr.segments : [];
  const onlyReview = !!($('ed-tr-only-review') && $('ed-tr-only-review').checked);
  const filteredSegs = onlyReview ? segs.filter((sg) => sg.quality && sg.quality !== 'ok') : segs;
  if (segCnt) segCnt.textContent = String(segs.length);
  if (segBox) {
    segBox.innerHTML = '';
    if (!filteredSegs.length) {
      segBox.append(el('div', { class: 'hint' }, onlyReview ? 'Semua segmen terlihat baik (tidak ada yang perlu dicek).' : 'Belum ada segmen transkrip bertimestamp.'));
    } else {
      const qLabels = {
        ok: { text: 'OK', cls: 'ok' },
        needs_review: { text: 'Perlu dicek', cls: 'warn' },
        possible_hallucination: { text: 'Halusinasi?', cls: 'bad' },
        uncertain: { text: 'Tidak pasti', cls: 'bad' },
      };
      for (let i = 0; i < filteredSegs.length; i++) {
        const sg = filteredSegs[i];
        const segId = sg.id || `seg-${i + 1}`;
        const q = qLabels[sg.quality || 'ok'] || qLabels.ok;
        const srcTag = sg.source === 'edited' ? ' · Diedit' : (sg.source === 'retranscribed' ? ' · Ulang' : '');
        const inp = el('input', {
          value: sg.text || '',
          class: 'grow',
          style: 'font-size:12px;padding:3px 6px',
          'aria-label': `Edit segmen ${segId}`,
        });
        const saveBtn = el('button', {
          type: 'button',
          class: 'ghost xs',
          onclick: async () => {
            if (!ED.clip) return;
            try {
              await api(`/sessions/${ED.clip.session_id}/transcript/segments/${encodeURIComponent(segId)}`, {
                method: 'PATCH',
                body: { text: inp.value },
              });
              const fresh = await api(`/clips/${ED.clip.id}/words`);
              ED.words = fresh.words || [];
              ED.transcript = fresh.transcript || ED.transcript;
              renderTranscriptUi();
              renderWords();
              drawOverlay();
              toast('Segmen transkrip disimpan (terjaga saat transkrip ulang).');
            } catch (e) { toast(e.message, true); }
          },
        }, 'Simpan');
        const retryBtn = el('button', {
          type: 'button',
          class: 'ghost xs',
          title: 'Transkrip ulang hanya segmen ini',
          onclick: async () => {
            if (!ED.clip) return;
            try {
              const st = await api(`/sessions/${ED.clip.session_id}/transcribe`, {
                method: 'POST',
                body: {
                  language: $('ed-tr-lang')?.value || 'mixed',
                  audio_preprocess: $('ed-tr-audio')?.value || 'original',
                  segment_id: segId,
                },
              });
              ED.transcript = { ...(ED.transcript || {}), ...st, status: 'running', running: true };
              renderTranscriptUi();
              pollEditorTranscript();
            } catch (e) { toast(e.message, true); }
          },
        }, 'Ulang');
        const playBtn = el('button', {
          type: 'button',
          class: 'ghost xs tnum',
          title: 'Putar segmen audio ini',
          onclick: () => {
            const v = $('ed-video');
            if (!v) return;
            v.currentTime = Number(sg.s || 0);
            v.play().catch(() => {});
          },
        }, `${fmtDur(sg.s)}–${fmtDur(sg.e)}`);
        const badge = el('span', {
          class: `hint ${q.cls}`,
          style: 'white-space:nowrap',
          title: (sg.quality_reasons || []).join('; ') || 'Tidak ada anomali terdeteksi',
        }, `${q.text}${srcTag}`);
        segBox.append(el('div', {
          class: 'row',
          style: 'gap:6px;padding:4px 6px;border-radius:6px;background:rgba(255,255,255,0.03)',
        }, playBtn, badge, inp, saveBtn, retryBtn));
      }
    }
  }
}

async function pollEditorTranscript() {
  clearTimeout(edTrTimer);
  if (!ED.clip) return;
  const sid = ED.clip.session_id;
  const cid = ED.clip.id;
  try {
    const tr = await api(`/sessions/${sid}/transcript`);
    if (!ED.clip || ED.clip.id !== cid) return;
    ED.transcript = tr;
    renderTranscriptUi();
    if (tr.running || tr.status === 'running') {
      edTrTimer = setTimeout(pollEditorTranscript, 1200);
    } else {
      const fresh = await api(`/clips/${cid}/words`);
      if (!ED.clip || ED.clip.id !== cid) return;
      ED.words = fresh.words || [];
      ED.transcript = fresh.transcript || tr;
      renderTranscriptUi();
      renderWords();
      drawOverlay();
      if (tr.status === 'ok') toast(`Transkrip selesai (${tr.word_count} kata).`);
      else if (tr.status === 'error') toast(tr.error || 'Transkrip gagal.', true);
    }
  } catch (e) {
    toast(e.message, true);
  }
}

if ($('ed-tr-only-review')) {
  $('ed-tr-only-review').addEventListener('change', renderTranscriptUi);
}
if ($('ed-retranscribe')) {
  $('ed-retranscribe').onclick = async () => {
    if (!ED.clip) return;
    try {
      const st = await api(`/sessions/${ED.clip.session_id}/transcribe`, {
        method: 'POST',
        body: {
          language: $('ed-tr-lang')?.value || 'mixed',
          audio_preprocess: $('ed-tr-audio')?.value || 'original',
          preserve_edits: true,
        },
      });
      ED.transcript = { ...(ED.transcript || {}), ...st, status: 'running', running: true };
      renderTranscriptUi();
      pollEditorTranscript();
    } catch (e) {
      toast(e.message, true);
    }
  };
}
if ($('ed-cancel-transcribe')) {
  $('ed-cancel-transcribe').onclick = async () => {
    if (!ED.clip) return;
    try {
      await api(`/sessions/${ED.clip.session_id}/transcribe/cancel`, { method: 'POST' });
      toast('Membatalkan transkrip…');
    } catch (e) {
      toast(e.message, true);
    }
  };
}

function renderWords() {
  const box = $('ed-words');
  box.innerHTML = '';
  if (!ED.words.length) {
    const tr = ED.transcript || {};
    const msg = tr.status === 'error'
      ? `Belum ada kata caption karena transkrip gagal (${tr.error || 'model Whisper belum diunduh'}). Unduh model di Pengaturan → Transkrip Offline, lalu klik "Transkrip offline".`
      : 'Belum ada kata caption untuk rentang klip ini. Klik "Transkrip offline" di atas (pastikan model Whisper sudah diunduh di Pengaturan).';
    box.append(el('p', { class: 'hint' }, msg));
    tlRenderCaps();
    return;
  }
  for (const w of ED.words) {
    const val = ED.overrides[w.i] ?? w.orig;
    const inp = el('input', { value: val, placeholder: w.orig, 'data-i': w.i, 'data-s': w.s, 'data-e': w.e, 'aria-label': `Kata ${w.orig}`, title: `Asli: ${w.orig}` });
    const fit = () => { inp.style.width = `calc(${Math.max(3, (inp.value || w.orig).length + 1)}ch + 14px)`; };
    const mark = () => {
      const v = inp.value;
      inp.classList.toggle('edited', v.trim() !== '' && v !== w.orig);
      inp.classList.toggle('deleted', v.trim() === '');
    };
    inp.addEventListener('focus', () => {
      if (w.seg != null) ED.curSeg = w.seg;
      $('ed-video').currentTime = w.src_s;
    });
    inp.addEventListener('input', () => {
      if (inp.value === w.orig) delete ED.overrides[w.i];
      else ED.overrides[w.i] = inp.value;
      fit(); mark();
      for (const copy of box.querySelectorAll(`input[data-i="${w.i}"]`)) {
        copy.value = inp.value;
        copy.style.width = inp.style.width;
        copy.classList.toggle('edited', inp.classList.contains('edited'));
        copy.classList.toggle('deleted', inp.classList.contains('deleted'));
      }
      tlRenderCaps();
      drawOverlay();
    });
    fit(); mark();
    box.append(inp);
  }
  tlRenderCaps();
}
$('ed-reset').onclick = () => { ED.overrides = {}; renderWords(); drawOverlay(); };

function presetButton(st, on, onPick) {
  const sample = el('span', {}, st.uppercase ? 'KATA ' : 'Kata ', el('span', { style: `color:${st.highlight_color}` }, st.uppercase ? 'AKTIF' : 'aktif'));
  Object.assign(sample.style, { fontFamily: `"${st.font_family}"`, fontSize: '17px', color: st.color });
  if (st.box) Object.assign(sample.style, { background: st.outline_color, padding: '2px 6px' });
  else { sample.style.webkitTextStroke = `3px ${st.outline_color}`; sample.style.paintOrder = 'stroke fill'; }
  return el('button', { class: on ? 'on' : '', role: 'radio', 'aria-checked': String(on), onclick: onPick },
    sample, el('span', { class: 'nm' }, st.name));
}

function renderCreatePresets() {
  const box = $('create-presets');
  box.innerHTML = '';
  for (const st of STYLES.filter((x) => x.id !== '__draft')) {
    box.append(presetButton(st, st.id === createStyleId, () => { createStyleId = st.id; renderCreatePresets(); }));
  }
}

function renderPresets() {
  const box = $('ed-presets');
  box.innerHTML = '';
  for (const st of STYLES.filter((x) => x.id !== '__draft')) {
    const b = presetButton(st, st.id === ED.styleId, () => {
      ED.styleId = st.id;
      renderPresets();
      fillCustomForm(st);
      drawOverlay();
      edUpdateEffectiveSummary();
      edPushHistory('Ubah gaya caption');
    });
    if (!st.builtin) {
      b.append(el('span', {
        class: 'del', title: 'Hapus preset', role: 'button',
        onclick: async (ev) => {
          ev.stopPropagation();
          if (!confirm(`Hapus preset "${st.name}"?`)) return;
          try { await api(`/caption-styles/${st.id}`, { method: 'DELETE' }); await loadStyles(); if (ED.styleId === st.id) ED.styleId = STYLES[0].id; renderPresets(); drawOverlay(); } catch (e) { toast(e.message, true); }
        },
      }, '×'));
    }
    box.append(b);
  }
}

function fillCustomForm(st) {
  if (!st) return;
  const f = $('cs-font');
  f.innerHTML = '';
  FONTS.forEach((n) => f.append(el('option', { value: n, selected: n === st.font_family }, n)));
  $('cs-size').value = st.font_size;
  $('cs-color').value = st.color.toLowerCase();
  $('cs-hi').value = st.highlight_color.toLowerCase();
  $('cs-outline').value = st.outline_color.toLowerCase();
  $('cs-opx').value = st.outline_px;
  $('cs-wpl').value = st.words_per_line;
  $('cs-pos').value = Math.round(st.position_y * 100);
  $('cs-upper').checked = !!st.uppercase;
  $('cs-box').checked = !!st.box;
  $('cs-name').value = '';
}

function customFromForm() {
  return {
    font_family: $('cs-font').value, font_size: Number($('cs-size').value),
    color: $('cs-color').value.toUpperCase(), highlight_color: $('cs-hi').value.toUpperCase(),
    outline_color: $('cs-outline').value.toUpperCase(), outline_px: Number($('cs-opx').value),
    words_per_line: Number($('cs-wpl').value), position_y: Number($('cs-pos').value) / 100,
    uppercase: $('cs-upper').checked ? 1 : 0, box: $('cs-box').checked ? 1 : 0, bold: 0,
  };
}
// edit form = preview langsung + otomatis tersimpan saat Simpan / Cek frame / Render
function applyDraftStyleFromForm() {
  const tmp = { ...edStyle(), ...customFromForm(), id: '__draft', name: 'draft' };
  ensureFont(tmp.font_family);
  STYLES = STYLES.filter((x) => x.id !== '__draft').concat(tmp);
  ED.prevStyle = ED.styleId === '__draft' ? ED.prevStyle : ED.styleId;
  ED.styleId = '__draft';
  drawOverlay();
  edUpdateEffectiveSummary();
}
['cs-font', 'cs-size', 'cs-color', 'cs-hi', 'cs-outline', 'cs-opx', 'cs-wpl', 'cs-pos', 'cs-upper', 'cs-box'].forEach((id) => {
  $(id).addEventListener('input', applyDraftStyleFromForm);
  $(id).addEventListener('change', applyDraftStyleFromForm);
});

async function ensureSavedCaptionStyle() {
  if (ED.styleId !== '__draft') return true;
  const typedName = ($('cs-name')?.value || '').trim();
  const autoName = typedName || `Custom #${ED.clip ? ED.clip.rank : 1} (${new Date().toTimeString().slice(0, 8)})`;
  try {
    const st = await api('/caption-styles', { method: 'POST', body: { name: autoName, ...customFromForm() } });
    await loadStyles();
    ED.styleId = st.id;
    renderPresets();
    fillCustomForm(st);
    drawOverlay();
    edUpdateEffectiveSummary();
    return true;
  } catch (e) {
    toast(e.message, true);
    return false;
  }
}

$('cs-save').onclick = async () => {
  const name = $('cs-name').value.trim();
  if (!name) return toast('Isi nama preset dulu.', true);
  try {
    const st = await api('/caption-styles', { method: 'POST', body: { name, ...customFromForm() } });
    await loadStyles();
    ED.styleId = st.id;
    renderPresets();
    drawOverlay();
    edUpdateEffectiveSummary();
    toast(`Preset "${name}" disimpan.`);
  } catch (e) { toast(e.message, true); }
};

let frameRevision = 0;

function closeRenderedFrame() {
  frameRevision++;
  const img = $('ed-frame');
  if (img.getAttribute('src')) URL.revokeObjectURL(img.src);
  img.removeAttribute('src');
  $('ed-frame-result').classList.add('hidden');
  $('ed-close-frame').classList.add('hidden');
}
$('ed-close-frame').onclick = closeRenderedFrame;
$('ed-show-safe-area').addEventListener('change', (event) => {
  $('ed-safe-area').classList.toggle('hidden', !event.target.checked);
});
$('view-editor').addEventListener('input', closeRenderedFrame);

$('ed-check-frame').onclick = async () => {
  if (!ED.clip) return;
  if (!(await ensureSavedCaptionStyle())) return;
  closeRenderedFrame();
  const revision = frameRevision;
  const button = $('ed-check-frame');
  const draft = edPayload();
  button.disabled = true;
  try {
    const draft = {
      ...edPayload(),
      ...(window.DEATH_EXPANSION && typeof window.DEATH_EXPANSION.collectDraftExpansion === 'function'
        ? window.DEATH_EXPANSION.collectDraftExpansion()
        : {}),
    };
    const result = await fetch(B.url + `/clips/${ED.clip.id}/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Klipku-Token': B.token },
      body: JSON.stringify({ ...draft, timestamp: edRel() }),
    });
    if (!result.ok) throw new Error((await result.json()).detail);
    const image = await result.blob();
    if (revision !== frameRevision) return;
    $('ed-frame').src = URL.createObjectURL(image);
    $('ed-frame-msg').textContent = result.headers.get('X-Klipku-Provisional') === 'true'
      ? 'Framing sementara. Analisis wajah belum tersedia untuk potongan ini.'
      : 'Frame FFmpeg dengan caption dan watermark.';
    $('ed-frame-result').classList.remove('hidden');
    $('ed-close-frame').classList.remove('hidden');
  } catch (err) {
    if (revision === frameRevision) toast(err.message, true);
  } finally {
    button.disabled = false;
  }
};

function edCaptureHistoryState() {
  return {
    hook_title: $('ed-title') ? $('ed-title').value : '',
    title_overlay: $('ed-title-ov') ? $('ed-title-ov').checked : false,
    subtitle_on: $('ed-subs') ? $('ed-subs').checked : true,
    caption_style_id: ED.styleId,
    caption_fx: { ...(ED.captionFx || { shadow_px: 2, animation: 'none', alignment: 'center', highlight_mode: 'word' }) },
    format: ED.format,
    face_tracking: $('ed-face') ? $('ed-face').checked : true,
    start_s: ED.start_s,
    end_s: ED.end_s,
  };
}

function edApplyHistoryState(snap) {
  if (!snap || !ED.clip) return;
  if ($('ed-title')) $('ed-title').value = snap.hook_title;
  if ($('ed-title-ov')) $('ed-title-ov').checked = !!snap.title_overlay;
  if ($('ed-subs')) $('ed-subs').checked = !!snap.subtitle_on;
  if ($('ed-face')) $('ed-face').checked = !!snap.face_tracking;
  ED.styleId = snap.caption_style_id;
  ED.captionFx = { ...(snap.caption_fx || {}) };
  if ($('ed-cap-anim')) $('ed-cap-anim').value = ED.captionFx.animation || 'none';
  if ($('ed-cap-himode')) $('ed-cap-himode').value = ED.captionFx.highlight_mode || 'word';
  if ($('ed-cap-align')) $('ed-cap-align').value = ED.captionFx.alignment || 'center';
  if ($('ed-cap-shadow')) $('ed-cap-shadow').value = String(ED.captionFx.shadow_px ?? 2);
  ED.format = snap.format;
  edFmt.set(snap.format);
  ED.start_s = Number(snap.start_s);
  ED.end_s = Number(snap.end_s);
  edOnRangeUpdated(null, $('ed-video')?.currentTime || ED.start_s);
  edRefreshHistoryUI();
  edUpdateEffectiveSummary();
}

function edPushHistory(label) {
  if (!ED.history || !ED.clip) return;
  ED.history.push(label, edCaptureHistoryState());
  edRefreshHistoryUI();
  edUpdateEffectiveSummary();
}

function edRefreshHistoryUI() {
  if (!ED.history) return;
  if ($('ed-undo')) {
    $('ed-undo').disabled = !ED.history.canUndo();
    $('ed-undo').title = ED.history.canUndo() ? `Undo: ${ED.history.undoLabel()} (Ctrl+Z)` : 'Undo (Ctrl+Z)';
  }
  if ($('ed-redo')) {
    $('ed-redo').disabled = !ED.history.canRedo();
    $('ed-redo').title = ED.history.canRedo() ? `Redo: ${ED.history.redoLabel()} (Ctrl+Y)` : 'Redo (Ctrl+Y)';
  }
  if ($('ed-dirty-badge')) {
    $('ed-dirty-badge').classList.toggle('hidden', !ED.history.isDirty());
  }
}

function edUndo() {
  if (!ED.history || !ED.history.canUndo()) return;
  const res = ED.history.undo();
  if (res) {
    edApplyHistoryState(res.snapshot);
    toast(`Undo: ${res.label}`);
  }
}

function edRedo() {
  if (!ED.history || !ED.history.canRedo()) return;
  const res = ED.history.redo();
  if (res) {
    edApplyHistoryState(res.snapshot);
    toast(`Redo: ${res.label}`);
  }
}

function edUpdateEffectiveSummary() {
  const box = $('ed-effective-summary');
  if (!box || !ED.clip) return;
  const fx = ED.captionFx || {};
  const dur = Math.max(0, (ED.end_s || 0) - (ED.start_s || 0)).toFixed(1);
  const fmode = (ED.formatOptions && ED.formatOptions[ED.format] && ED.formatOptions[ED.format].mode) || 'auto';
  const rev = ED.clip.review_status || 'pending';
  box.textContent =
    `Konfigurasi efektif: ${ED.format} · ${ED.clip.resolution || '1080p'} · ${dur} dtk · ` +
    `Framing: ${fmode} · Caption: ${$('ed-subs')?.checked ? `${fx.animation || 'none'}/${fx.highlight_mode || 'word'}/${fx.alignment || 'center'}` : 'OFF'} · Review: ${rev}`;
}

if ($('ed-undo')) $('ed-undo').onclick = edUndo;
if ($('ed-redo')) $('ed-redo').onclick = edRedo;
const syncCapFx = (pushHist) => {
  const rawShadow = Number($('ed-cap-shadow')?.value ?? 2);
  const rawSize = Number($('ed-sub-size')?.value);
  const rawPosY = Number($('ed-sub-pos-y')?.value);
  const rawMaxW = Number($('ed-cap-max-width')?.value ?? 88);
  const rawBgOp = Number($('ed-cap-bg-opacity')?.value ?? 85);
  ED.captionFx = {
    shadow_px: Number.isFinite(rawShadow) ? Math.max(0, Math.min(10, Math.round(rawShadow))) : 2,
    animation: $('ed-cap-anim')?.value || 'none',
    alignment: $('ed-cap-align')?.value || 'center',
    highlight_mode: $('ed-cap-himode')?.value || 'word',
    font_size: Number.isFinite(rawSize) && rawSize >= 20 ? Math.max(20, Math.min(200, Math.round(rawSize))) : null,
    position_y: Number.isFinite(rawPosY) && rawPosY >= 8 ? Math.max(0.08, Math.min(0.92, rawPosY / 100)) : 0.75,
    bold: $('ed-cap-bold') ? $('ed-cap-bold').checked : null,
    max_width_pct: Number.isFinite(rawMaxW) ? Math.max(0.50, Math.min(0.96, rawMaxW / 100)) : 0.88,
    safe_margin_pct: 0.06,
    bg_opacity: Number.isFinite(rawBgOp) ? Math.max(0, Math.min(1, rawBgOp / 100)) : 0.85,
  };
  drawOverlay();
  edUpdateEffectiveSummary();
  if (pushHist) edPushHistory('Ubah efek caption');
};
['ed-cap-anim', 'ed-cap-himode', 'ed-cap-align', 'ed-cap-shadow', 'ed-cap-max-width', 'ed-cap-bg-opacity', 'ed-cap-bold'].forEach((id) => {
  const elm = $(id);
  if (!elm) return;
  elm.addEventListener('input', () => syncCapFx(false));
  elm.addEventListener('change', () => syncCapFx(true));
});
if ($('ed-sub-size-range') && $('ed-sub-size')) {
  $('ed-sub-size-range').addEventListener('input', () => { $('ed-sub-size').value = $('ed-sub-size-range').value; syncCapFx(false); });
  $('ed-sub-size-range').addEventListener('change', () => { $('ed-sub-size').value = $('ed-sub-size-range').value; syncCapFx(true); });
  $('ed-sub-size').addEventListener('input', () => { $('ed-sub-size-range').value = $('ed-sub-size').value; syncCapFx(false); });
  $('ed-sub-size').addEventListener('change', () => { $('ed-sub-size-range').value = $('ed-sub-size').value; syncCapFx(true); });
}
if ($('ed-sub-pos-y-range') && $('ed-sub-pos-y')) {
  $('ed-sub-pos-y-range').addEventListener('input', () => { $('ed-sub-pos-y').value = $('ed-sub-pos-y-range').value; syncCapFx(false); });
  $('ed-sub-pos-y-range').addEventListener('change', () => { $('ed-sub-pos-y').value = $('ed-sub-pos-y-range').value; syncCapFx(true); });
  $('ed-sub-pos-y').addEventListener('input', () => { $('ed-sub-pos-y-range').value = $('ed-sub-pos-y').value; syncCapFx(false); });
  $('ed-sub-pos-y').addEventListener('change', () => { $('ed-sub-pos-y-range').value = $('ed-sub-pos-y').value; syncCapFx(true); });
}
if ($('ed-sub-pos-reset')) {
  $('ed-sub-pos-reset').onclick = () => {
    if ($('ed-sub-pos-y')) $('ed-sub-pos-y').value = '75';
    if ($('ed-sub-pos-y-range')) $('ed-sub-pos-y-range').value = '75';
    if ($('ed-cap-align')) $('ed-cap-align').value = 'center';
    syncCapFx(true);
    toast('Posisi subtitle dikembalikan ke tengah-bawah (75%).');
  };
}
['ed-hook-font', 'ed-hook-size', 'ed-hook-pos-y', 'ed-hook-align', 'ed-hook-color', 'ed-hook-bg', 'ed-hook-box', 'ed-hook-bold', 'ed-hook-shadow', 'ed-hook-dur'].forEach((id) => {
  const elm = $(id);
  if (!elm) return;
  const syncHook = (pushHist) => {
    const rawSize = Number($('ed-hook-size')?.value ?? 76);
    const rawPosY = Number($('ed-hook-pos-y')?.value ?? 10);
    const rawDur = Number($('ed-hook-dur')?.value ?? 3);
    const rawHShadow = Number($('ed-hook-shadow')?.value ?? 0);
    ED.hookStyle = {
      font_family: $('ed-hook-font')?.value || 'Poppins ExtraBold',
      font_size: Number.isFinite(rawSize) ? Math.max(24, Math.min(160, Math.round(rawSize))) : 76,
      position_y: Number.isFinite(rawPosY) ? Math.max(0.05, Math.min(0.95, rawPosY / 100)) : 0.10,
      alignment: $('ed-hook-align')?.value || 'center',
      color: ($('ed-hook-color')?.value || '#111111').toUpperCase(),
      bg_color: ($('ed-hook-bg')?.value || '#FFFFFF').toUpperCase(),
      box: $('ed-hook-box') ? $('ed-hook-box').checked : true,
      bold: $('ed-hook-bold') ? $('ed-hook-bold').checked : false,
      shadow_px: Number.isFinite(rawHShadow) ? Math.max(0, Math.min(10, Math.round(rawHShadow))) : 0,
      duration_s: Number.isFinite(rawDur) ? Math.max(1.0, Math.min(15.0, rawDur)) : 3.0,
    };
    ensureFont(ED.hookStyle.font_family);
    drawOverlay();
    edUpdateEffectiveSummary();
    if (pushHist) edPushHistory('Ubah gaya hook');
  };
  elm.addEventListener('input', () => syncHook(false));
  elm.addEventListener('change', () => syncHook(true));
});
if ($('ed-analyze-face')) {
  $('ed-analyze-face').onclick = async () => {
    if (!ED.clip) return;
    const btn = $('ed-analyze-face');
    btn.disabled = true;
    if ($('ed-face-status')) $('ed-face-status').textContent = 'Menganalisis wajah dengan YuNet…';
    try {
      const r = await api(`/clips/${ED.clip.id}/analyze-tracking`, { method: 'POST' });
      if (r.tracking_status === 'active') {
        toast(`Face tracking aktif (${r.detected_frames}/${r.samples} frame wajah).`);
      } else if (r.tracking_status === 'no_face') {
        toast('Tidak ada wajah terdeteksi pada klip ini (fallback crop tengah).');
      } else {
        toast(r.degraded_reason || 'Model YuNet tidak tersedia.', true);
      }
      refreshLayout();
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
    }
  };
}
['ed-title', 'ed-title-ov', 'ed-subs', 'ed-face'].forEach((id) => {
  if ($(id)) $(id).addEventListener('change', () => edPushHistory(`Ubah ${id}`));
});

function edPayload() {
  if (gcIsManual()) gcEnsureBoxes();
  return {
    hook_title: $('ed-title').value, title_overlay: $('ed-title-ov').checked, subtitle_on: $('ed-subs').checked,
    caption_style_id: ED.styleId, caption_overrides: ED.overrides,
    caption_fx: ED.captionFx || { shadow_px: 2, animation: 'none', alignment: 'center', highlight_mode: 'word' },
    hook_style: ED.hookStyle || { font_family: 'Poppins ExtraBold', font_size: 76, position_y: 0.10, alignment: 'center', color: '#111111', bg_color: '#FFFFFF', box: true, duration_s: 3.0 },
    format: ED.format, face_tracking: $('ed-face').checked, gaming_split: gcSplit(), gaming_crop: ED.gamingCrop,
    hook_clip_on: $('ed-hook-clip').checked, peak_s: ED.peak, format_options: ED.formatOptions,
    start_s: ED.start_s, end_s: ED.end_s,
    segments: edIsCompiled() ? ED.segments : [],
  };
}

async function edSave(render) {
  if (!(await ensureSavedCaptionStyle())) return;
  const payload = edPayload();
  if (render) payload.review_status = 'approved';
  try {
    await api(`/clips/${ED.clip.id}`, { method: 'PATCH', body: payload });
    if (ED.history) {
      ED.history.markSaved();
      edRefreshHistoryUI();
    }
    if (render) {
      await api(`/clips/${ED.clip.id}/render`, { method: 'POST' });
      toast(`Klip #${ED.clip.rank} masuk antrian render.`);
      pollActive();
      openSession(ED.clip.session_id);
    } else if (render === false) toast('Tersimpan.');
    return true;
  } catch (e) { toast(e.message, true); }
}
$('ed-save').onclick = () => edSave(false);
$('ed-render').onclick = () => edSave(true);
$('ed-back').onclick = () => openSession(ED.clip.session_id);

// ---------- Pengaturan: transkrip offline ----------

let modelTimer = null;
function fillTranscribe(st) {
  const sel = $('tr-model');
  sel.innerHTML = '';
  Object.entries(st.whisper).forEach(([k, m]) => sel.append(el('option', { value: k, selected: k === st.whisper_model }, m.label)));
  renderModels(st.whisper);
}

function renderModels(ws) {
  const box = $('tr-models');
  box.innerHTML = '';
  let busy = false;
  for (const [k, m] of Object.entries(ws)) {
    let right;
    if (m.installed) {
      right = el('span', { class: 'row' }, el('span', { class: 'ok' }, 'terpasang'),
        el('button', { class: 'ghost sm', onclick: async () => {
          if (!confirm(`Hapus model ${m.label}?`)) return;
          renderModels(await api(`/models/whisper/${k}`, { method: 'DELETE' }));
          refreshRunNote();
        } }, 'Hapus'));
    } else if (m.downloading) {
      busy = true;
      const bar = el('span', { class: 'meter' }, el('span', { style: `width:${m.pct}%` }));
      right = el('span', { class: 'row' }, bar, el('span', { class: 'hint' }, `${m.pct}%`));
    } else {
      right = el('span', { class: 'row' }, m.error ? el('span', { class: 'bad hint' }, m.error) : null,
        el('button', { class: 'ghost sm', onclick: async () => {
          renderModels(await api(`/models/whisper/${k}/download`, { method: 'POST' }));
        } }, 'Unduh'));
    }
    box.append(el('div', { class: 'model' }, el('span', { class: 'nm' }, m.label), right));
  }
  clearTimeout(modelTimer);
  if (busy) modelTimer = setTimeout(async () => { renderModels(await api('/models/whisper')); refreshRunNote(); }, 1500);
}

$('tr-model').addEventListener('change', async () => {
  await api('/settings', { method: 'PUT', body: { whisper_model: $('tr-model').value } });
  toast('Model offline dipilih.');
  refreshRunNote();
});

// ---------- Pengaturan: watermark ----------

function fillWatermark(st) {
  const w = st.watermark || {};
  $('wm-mode').value = w.mode || 'off';
  $('wm-pos').value = w.position || 'tr';
  $('wm-text').value = w.text || '';
  $('wm-op').value = Math.round((w.opacity ?? 0.85) * 100);
  $('wm-size').value = Math.round((w.size ?? 0.18) * 100);
  const img = $('wm-preview');
  img.classList.toggle('hidden', !st.watermark_image);
  if (st.watermark_image) img.src = media('/settings/watermark-image') + `&v=${Date.now()}`;
  wmUi();
}
function wmUi() {
  const mode = $('wm-mode').value;
  document.querySelectorAll('.wm-text').forEach((e) => e.classList.toggle('hidden', mode !== 'text'));
  document.querySelectorAll('.wm-img').forEach((e) => e.classList.toggle('hidden', mode !== 'image'));
  $('wm-op-val').textContent = `${$('wm-op').value}%`;
  $('wm-size-val').textContent = `${$('wm-size').value}% lebar video`;
}
['wm-mode', 'wm-op', 'wm-size'].forEach((id) => $(id).addEventListener('input', wmUi));
$('wm-pick').onclick = async () => {
  const p = await K.pickImage();
  if (!p) return;
  try {
    if (isWeb) await uploadFile('logo', p);
    else await api('/settings/watermark-image', { method: 'PUT', body: { path: p } });
    const img = $('wm-preview');
    img.src = media('/settings/watermark-image') + `&v=${Date.now()}`;
    img.classList.remove('hidden');
    toast('Logo disimpan.');
  } catch (e) { toast(e.message, true); }
};
$('wm-save').onclick = async () => {
  const mode = $('wm-mode').value;
  if (mode === 'text' && !$('wm-text').value.trim()) return toast('Isi teks watermark dulu.', true);
  if (mode === 'image' && $('wm-preview').classList.contains('hidden')) return toast('Pilih gambar logo dulu.', true);
  try {
    await api('/settings', { method: 'PUT', body: { watermark: {
      mode, text: $('wm-text').value.trim(), position: $('wm-pos').value,
      opacity: Number($('wm-op').value) / 100, size: Number($('wm-size').value) / 100,
    } } });
    toast(mode === 'off' ? 'Watermark dimatikan.' : 'Watermark disimpan.');
  } catch (e) { toast(e.message, true); }
};

// ---------- 3 Tema DEATH Clips (Obsidian Editorial · Smoked Obsidian · Bone Parchment) & Tab Studio ----------

function applyTheme(theme, persist = false) {
  const valid = ['dark', 'glass', 'light'].includes(theme) ? theme : 'dark';
  document.documentElement.dataset.theme = valid;
  try { localStorage.setItem('klipku_theme', valid); } catch { /* abaikan */ }
  document.querySelectorAll('#theme-switcher button, #theme-cards button').forEach((b) => {
    const on = b.dataset.theme === valid;
    b.classList.toggle('on', on);
    if (b.getAttribute('role') === 'radio') b.setAttribute('aria-checked', String(on));
  });
  if (persist && B) {
    api('/settings', { method: 'PUT', body: { theme: valid } }).catch(() => {});
  }
}

(() => {
  let saved = 'dark';
  try { saved = localStorage.getItem('klipku_theme') || 'dark'; } catch { saved = 'dark'; }
  applyTheme(saved, false);
})();

document.querySelectorAll('#theme-switcher button, #theme-cards button').forEach((btn) => {
  btn.addEventListener('click', () => {
    const t = btn.dataset.theme;
    applyTheme(t, true);
    const lbl = { dark: 'Obsidian Editorial', glass: 'Smoked Obsidian', light: 'Bone Parchment' }[t] || t;
    toast(`Tema diganti ke ${lbl}.`);
  });
});

function setEditorTab(tab) {
  document.querySelectorAll('#ed-tabs .tab-btn').forEach((b) => {
    const on = b.dataset.edtab === tab;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-edpane]').forEach((p) => {
    p.classList.toggle('on', p.dataset.edpane === tab);
  });
  if (tab === 'framing' && ED.clip) {
    gcRenderBoxes();
    drawOverlay();
  }
}
document.querySelectorAll('#ed-tabs .tab-btn').forEach((b) => {
  b.addEventListener('click', () => setEditorTab(b.dataset.edtab));
});

function setSettingsTab(tab) {
  document.querySelectorAll('#st-tabs .tab-btn').forEach((b) => {
    const on = b.dataset.sttab === tab;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-stpane]').forEach((p) => {
    p.classList.toggle('on', p.dataset.stpane === tab);
  });
}
document.querySelectorAll('#st-tabs .tab-btn').forEach((b) => {
  b.addEventListener('click', () => setSettingsTab(b.dataset.sttab));
});

// ---------- start ----------

async function init() {
  if (isWeb) {
    document.querySelectorAll('.desktop-only').forEach((node) => node.classList.add('hidden'));
  }
  try { B = await K.backendInfo(); } catch (e) { toast(e.message, true); return; }
  if (!B) { toast('Mesin app gagal start. Tutup lalu buka lagi aplikasi.', true); return; }
  for (let i = 0; i < 60; i++) {
    try {
      const h = await api('/health');
      APP_VERSION = h.app;
      $('ver').textContent = `v${h.app}`;
      await refreshRunNote();
      if (settingsCache && settingsCache.settings && settingsCache.settings.content_profile) {
        profileChoice.set(settingsCache.settings.content_profile);
      }
      loadStyles();
      updateMoreSummary();
      pollActive();
      return;
    } catch { await new Promise((r) => setTimeout(r, 500)); }
  }
  toast('Mesin app tidak merespons. Buka Pengaturan > Mesin Lokal > Tes mesin.', true);
}
init();
