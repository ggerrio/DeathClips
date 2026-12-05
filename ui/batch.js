// Phase 3: Projects, Folder Scan Preview, Batch Queue & Cross-Video Review Controller.
const PRJ = {
  id: null,
  projects: [],
  dashboard: null,
  scanResult: null,
  selectedPaths: new Set(),
  selectedClips: new Set(),
  visibleClipIds: [],
  exportPresets: [],
  captionStyles: [],
  editingPresetId: null,
  pollTimer: null,
  hadActiveBatch: false,
};

const BATCH_STATUS_LABEL = {
  queued: 'Antre',
  processing: 'Diproses',
  completed: 'Selesai',
  completed_with_errors: 'Selesai dengan error',
  failed: 'Gagal',
  cancelled: 'Dibatalkan',
};

const REVIEW_STATUS_LABEL = {
  pending: 'Menunggu review',
  approved: 'Disetujui',
  rejected: 'Ditolak',
};

function fmtBreakdown(c) {
  let meta = null;
  try {
    meta = typeof c.analysis_meta === 'string' ? JSON.parse(c.analysis_meta || '{}') : (c.analysis_meta || {});
  } catch { meta = {}; }
  const sb = meta.score_breakdown || meta.signals || null;
  if (!sb || typeof sb !== 'object') return '';
  const parts = [];
  if (sb.audio != null) parts.push(`Audio ${Math.round(sb.audio)}`);
  if (sb.visual != null) parts.push(`Visual ${Math.round(sb.visual)}`);
  if (sb.transcript != null) parts.push(`Transkrip ${Math.round(sb.transcript)}`);
  if (sb.duration != null) parts.push(`Durasi ${Math.round(sb.duration)}`);
  return parts.join(' · ');
}

function fmtBytes(b) {
  if (!b) return '0 B';
  if (b < 1024 * 1024) return `${Math.max(1, Math.round(b / 1024))} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function setProjectTab(tab) {
  document.querySelectorAll('#prj-tabs .tab-btn').forEach((b) => {
    const on = b.dataset.prjtab === tab;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-prjpane]').forEach((p) => {
    p.classList.toggle('on', p.dataset.prjpane === tab);
  });
  if (tab === 'queue') loadBatches();
  if (tab === 'review') loadCrossVideoReview();
  if (tab === 'presets') loadExportPresets();
  if (tab === 'automation') {
    loadWorkflowTemplates();
    loadProjectAssets();
    loadStorageSummary();
    loadProjectExports();
  }
}
document.querySelectorAll('#prj-tabs .tab-btn').forEach((b) => {
  b.addEventListener('click', () => setProjectTab(b.dataset.prjtab));
});

function renderProjectOptions() {
  const sel = $('prj-select');
  if (!sel) return;
  const q = ($('prj-search')?.value || '').trim().toLowerCase();
  const list = q ? PRJ.projects.filter((p) => p.name.toLowerCase().includes(q)) : PRJ.projects;
  sel.innerHTML = '';
  if (!list.length) {
    sel.append(el('option', { value: '' }, PRJ.projects.length ? '— Tidak cocok —' : '— Belum ada proyek —'));
    return;
  }
  if (!PRJ.id || !list.some((p) => p.id === PRJ.id)) {
    const saved = localStorage.getItem('klipku_last_project_id');
    PRJ.id = (saved && list.some((p) => p.id === saved)) ? saved : list[0].id;
  }
  list.forEach((p) => sel.append(el('option', { value: p.id, selected: p.id === PRJ.id }, `${p.name} (${p.content_profile}${p.status === 'archived' ? ' · arsip' : ''})`)));
}

async function loadProjectsView() {
  clearTimeout(PRJ.pollTimer);
  try {
    const stFilt = $('prj-status-filter')?.value || 'all';
    const sortBy = $('prj-sort')?.value || 'updated';
    const r = await api(`/projects?status=${encodeURIComponent(stFilt)}&sort=${encodeURIComponent(sortBy)}`);
    PRJ.projects = r.projects || [];
    if (!PRJ.projects.length) {
      PRJ.id = null;
      renderProjectOptions();
      $('prj-stats').textContent = 'Buat proyek baru di kanan untuk mulai scan folder & batch processing.';
      if ($('prj-pipeline-bar')) $('prj-pipeline-bar').textContent = '';
      return;
    }
    renderProjectOptions();
    if (PRJ.id) localStorage.setItem('klipku_last_project_id', PRJ.id);
    await loadExportPresets();
    await loadWorkflowTemplates();
    await loadProjectDashboard();
  } catch (e) { toast(e.message, true); }
}

async function loadProjectDashboard() {
  if (!PRJ.id) return;
  try {
    const d = await api(`/projects/${PRJ.id}`);
    PRJ.dashboard = d;
    localStorage.setItem('klipku_last_project_id', PRJ.id);
    if (d.source_folder && !$('prj-folder-path').value) $('prj-folder-path').value = d.source_folder;
    if ($('prj-workflow-tpl')) $('prj-workflow-tpl').value = d.workflow_template_id || '';
    if ($('prj-archive-btn')) {
      $('prj-archive-btn').textContent = d.status === 'archived' ? 'Aktifkan' : 'Arsipkan';
    }
    if ($('prj-default-preset')) {
      $('prj-default-preset').value = d.default_export_preset_id || '';
      if (d.default_export_preset_id && $('rev-export-preset') && !$('rev-export-preset').value) {
        $('rev-export-preset').value = d.default_export_preset_id;
      }
    }
    const st = d.stats || {};
    $('prj-stats').textContent =
      `Video: ${st.imported_videos || 0} · Analisis selesai: ${st.completed_analyses || 0} · ` +
      `Review pending: ${st.pending_reviews || 0} · Disetujui: ${st.approved_clips || 0} · ` +
      `Gagal: ${st.failed_items || 0} · Ekspor selesai: ${st.completed_exports || 0}`;
    loadPipelineSummary();
    const rv = $('rev-video');
    const prevV = rv.value;
    rv.innerHTML = '';
    rv.append(el('option', { value: '' }, 'Semua video'));
    (d.sessions || []).forEach((s) => rv.append(el('option', { value: s.id, selected: s.id === prevV }, s.title || s.source_path)));
    loadBatches();
    loadCrossVideoReview();
  } catch (e) { toast(e.message, true); }
}

$('prj-select').addEventListener('change', () => {
  PRJ.id = $('prj-select').value || null;
  $('prj-folder-path').value = '';
  PRJ.scanResult = null;
  $('scan-controls').classList.add('hidden');
  loadProjectDashboard();
});

$('prj-create').onclick = async () => {
  const name = ($('prj-new-name').value || '').trim();
  if (!name) return toast('Isi nama proyek baru dulu.', true);
  try {
    const p = await api('/projects', {
      method: 'POST',
      body: { name, content_profile: $('prj-new-profile').value || 'general' },
    });
    $('prj-new-name').value = '';
    PRJ.id = p.id;
    toast(`Proyek "${p.name}" dibuat.`);
    await loadProjectsView();
  } catch (e) { toast(e.message, true); }
};

if ($('prj-pick-folder')) {
  $('prj-pick-folder').onclick = async () => {
    if (!K.pickFolder) return;
    const folder = await K.pickFolder();
    if (folder) $('prj-folder-path').value = folder;
  };
}

function renderScanPreview() {
  const res = PRJ.scanResult;
  if (!res) return;
  const q = ($('scan-search').value || '').trim().toLowerCase();
  const filt = $('scan-filter').value || 'all';
  const filtered = (res.items || []).filter((it) => {
    if (q && !it.file_name.toLowerCase().includes(q)) return false;
    if (filt === 'ok') return it.status === 'ok';
    if (filt === 'error') return it.status !== 'ok';
    if (filt === 'dup') return !!it.duplicate;
    return true;
  });
  const selItems = (res.items || []).filter((it) => PRJ.selectedPaths.has(it.path));
  const selBytes = selItems.reduce((a, x) => a + (x.size_bytes || 0), 0);
  $('scan-summary').textContent =
    `Ditemukan: ${res.total_discovered} file (${res.supported_count} didukung, ${res.duplicate_count} duplikat) · ` +
    `Dipilih: ${selItems.length} file (${fmtBytes(selBytes)})`;
  $('prj-import-confirm').disabled = !selItems.length;

  const box = $('scan-list');
  box.innerHTML = '';
  if (!filtered.length) {
    box.append(el('div', { class: 'empty' }, el('p', {}, 'Tidak ada file yang cocok dengan filter.')));
    return;
  }
  for (const it of filtered) {
    const canSelect = it.status === 'ok';
    const cb = el('input', {
      type: 'checkbox',
      checked: PRJ.selectedPaths.has(it.path),
      disabled: !canSelect,
      onchange: () => {
        if (cb.checked) PRJ.selectedPaths.add(it.path);
        else PRJ.selectedPaths.delete(it.path);
        renderScanPreview();
      },
    });
    const stTxt = it.duplicate ? 'Duplikat' : it.status === 'ok' ? 'Siap impor' : `${it.status}: ${it.error || ''}`;
    const stCls = it.duplicate ? 'st cancelled' : it.status === 'ok' ? 'st done' : 'st error';
    const meta = [
      it.duration_s ? fmtDur(it.duration_s) : null,
      it.width && it.height ? `${it.width}×${it.height}` : null,
      fmtBytes(it.size_bytes),
      it.has_audio === false ? 'tanpa audio' : null,
    ].filter(Boolean).join(' · ');
    box.append(el('div', { class: 'item' },
      cb,
      el('div', { class: 'meta' },
        el('div', { class: 't', title: it.path }, it.file_name),
        el('div', { class: 'hint' }, meta)),
      el('span', { class: stCls }, stTxt)));
  }
}

$('prj-scan').onclick = async () => {
  if (!PRJ.id) return toast('Pilih atau buat proyek terlebih dahulu.', true);
  const folder = ($('prj-folder-path').value || '').trim();
  if (!folder) return toast('Pilih atau isi path folder lokal dulu.', true);
  const b = $('prj-scan');
  b.disabled = true; b.textContent = 'Memindai…';
  try {
    const res = await api(`/projects/${PRJ.id}/scan`, {
      method: 'POST',
      body: { folder, recursive: $('prj-recursive').checked, include_unsupported: true },
    });
    PRJ.scanResult = res;
    PRJ.selectedPaths = new Set((res.items || []).filter((x) => x.status === 'ok' && !x.duplicate).map((x) => x.path));
    $('scan-controls').classList.remove('hidden');
    renderScanPreview();
    toast(`Scan selesai: ${res.supported_count} video didukung dari ${res.total_discovered} file.`);
  } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Pindai Folder';
};
$('scan-search').addEventListener('input', renderScanPreview);
$('scan-filter').addEventListener('change', renderScanPreview);
$('scan-all').onclick = () => {
  if (!PRJ.scanResult) return;
  (PRJ.scanResult.items || []).forEach((x) => { if (x.status === 'ok') PRJ.selectedPaths.add(x.path); });
  renderScanPreview();
};
$('scan-none').onclick = () => { PRJ.selectedPaths.clear(); renderScanPreview(); };

$('prj-import-confirm').onclick = async () => {
  if (!PRJ.id || !PRJ.selectedPaths.size) return;
  const b = $('prj-import-confirm');
  b.disabled = true;
  try {
    const r = await api(`/projects/${PRJ.id}/import`, {
      method: 'POST',
      body: { file_paths: Array.from(PRJ.selectedPaths), concurrency: 1 },
    });
    toast(`Batch analisis dimulai (${r.total_items} video).`);
    setProjectTab('queue');
    loadProjectDashboard();
  } catch (e) { toast(e.message, true); }
  b.disabled = false;
};

async function loadBatches() {
  clearTimeout(PRJ.pollTimer);
  if (!PRJ.id) return;
  try {
    const bSt = $('batch-status-filter')?.value || 'all';
    const r = await api(`/batches?project_id=${encodeURIComponent(PRJ.id)}&status=${encodeURIComponent(bSt)}`);
    const box = $('batch-list');
    box.innerHTML = '';
    const batches = r.batches || [];
    if (!batches.length) {
      box.append(el('div', { class: 'empty' }, el('p', {}, 'Belum ada antrean batch yang cocok di proyek ini.')));
      return;
    }
    let hasActive = false;
    for (const b of batches) {
      if (['queued', 'processing'].includes(b.status)) hasActive = true;
      const c = b.counts || {};
      const stLabel = BATCH_STATUS_LABEL[b.status] || b.status;
      const runAction = async (btn, url, okMsg) => {
        btn.disabled = true;
        try {
          await api(url, { method: 'POST' });
          toast(okMsg);
          await loadBatches();
          loadProjectDashboard();
        } catch (e) {
          toast(e.message, true);
          btn.disabled = false;
        }
      };
      const prioSel = el('select', {
        'aria-label': 'Prioritas batch',
        onchange: async (ev) => {
          try {
            await api(`/batches/${b.id}/priority`, { method: 'PATCH', body: { priority: Number(ev.currentTarget.value) } });
            toast('Prioritas batch diperbarui.');
            loadBatches();
          } catch (e) { toast(e.message, true); }
        },
      },
        el('option', { value: '1', selected: Number(b.priority || 0) === 1 }, 'Prioritas: Tinggi'),
        el('option', { value: '0', selected: Number(b.priority || 0) === 0 }, 'Prioritas: Normal'),
        el('option', { value: '-1', selected: Number(b.priority || 0) === -1 }, 'Prioritas: Rendah'));
      const cancelBtn = ['queued', 'processing'].includes(b.status)
        ? el('button', { class: 'danger xs', onclick: (ev) => runAction(ev.currentTarget, `/batches/${b.id}/cancel`, 'Permintaan pembatalan batch dikirim.') }, 'Batalkan')
        : null;
      const retryBtn = (c.failed || c.cancelled)
        ? el('button', { class: 'ghost xs', onclick: (ev) => runAction(ev.currentTarget, `/batches/${b.id}/retry`, 'Item gagal/batal dijadwalkan ulang.') }, 'Coba lagi gagal')
        : null;
      const hdr = el('div', { class: 'row between wrap' },
        el('b', {}, `${b.kind === 'render' ? 'Batch Render' : 'Batch Analisis'} · ${stLabel} · ${b.progress_pct}%`),
        el('div', { class: 'row wrap' }, prioSel, cancelBtn, retryBtn));
      const meter = el('div', { class: 'meter mt-s' }, el('span', { style: `width:${Math.max(0, Math.min(100, Math.round(b.progress_pct || 0)))}%` }));
      const sum = el('div', { class: 'hint mt-s' },
        `Total ${c.total} · Selesai ${c.completed} · Proses ${c.processing} · Antre ${c.queued} · Gagal ${c.failed} · Batal ${c.cancelled}`);
      const itemsEl = el('div', { class: 'list mt-s' }, ...(b.items || []).map((it) => {
        const openBtn = it.output_path && K.showItem
          ? el('button', { class: 'ghost xs', onclick: () => K.showItem(it.output_path) }, 'Buka folder')
          : null;
        const itemRetryBtn = ['failed', 'cancelled'].includes(it.status)
          ? el('button', { class: 'ghost xs', onclick: (ev) => runAction(ev.currentTarget, `/batches/${b.id}/items/${it.id}/retry`, 'Item dijadwalkan ulang.') }, 'Retry')
          : null;
        return el('div', { class: 'item' },
          el('div', { class: 'meta' },
            el('div', { class: 't' }, it.clip_title || it.session_title || it.source_path || it.id),
            el('div', { class: 'hint' }, `${it.stage || it.status} · ${Math.round(it.progress || 0)}%` + (it.error ? ` · ${it.error}` : '') + (it.output_path ? ` · ${it.output_path}` : ''))),
          el('span', { class: `st ${it.status === 'failed' ? 'error' : ['completed', 'review'].includes(it.status) ? 'done' : 'run'}` }, BATCH_STATUS_LABEL[it.status] || it.status),
          openBtn,
          itemRetryBtn);
      }));
      box.append(el('div', { class: 'panel' }, hdr, meter, sum, itemsEl));
    }
    if (PRJ.hadActiveBatch && !hasActive) {
      PRJ.hadActiveBatch = false;
      loadProjectDashboard();
    } else {
      PRJ.hadActiveBatch = hasActive;
    }
    if (hasActive && $('view-projects').classList.contains('on')) {
      PRJ.pollTimer = setTimeout(loadBatches, 1500);
    }
  } catch (e) { toast(e.message, true); }
}
$('batch-refresh').onclick = loadBatches;

function updateBulkSelectionUI() {
  const n = PRJ.selectedClips.size;
  if ($('rev-sel-count')) $('rev-sel-count').textContent = `${n} dipilih`;
  if ($('rev-bulk-approve')) $('rev-bulk-approve').disabled = n === 0;
  if ($('rev-bulk-reject')) $('rev-bulk-reject').disabled = n === 0;
  if ($('rev-bulk-export')) $('rev-bulk-export').disabled = n === 0 || !($('rev-export-preset')?.value);
  if ($('rev-bulk-sub')) $('rev-bulk-sub').disabled = n === 0 || !($('rev-sub-preset')?.value);
}

async function loadCrossVideoReview() {
  if (!PRJ.id) return;
  const q = new URLSearchParams();
  if ($('rev-video').value) q.set('session_id', $('rev-video').value);
  if ($('rev-profile').value) q.set('profile', $('rev-profile').value);
  if ($('rev-status').value) q.set('review_status', $('rev-status').value);
  if ($('rev-search')?.value.trim()) q.set('search', $('rev-search').value.trim());
  if ($('rev-tag')?.value.trim()) q.set('tag', $('rev-tag').value.trim());
  if ($('rev-fav-only')?.checked) q.set('favorite', 'true');
  q.set('sort', $('rev-sort').value || 'score');
  try {
    const r = await api(`/projects/${PRJ.id}/candidates?${q}`);
    const box = $('rev-list');
    box.innerHTML = '';
    const list = r.candidates || [];
    PRJ.visibleClipIds = list.map((c) => c.id);
    // Keep only still-visible selected IDs
    const visSet = new Set(PRJ.visibleClipIds);
    for (const id of Array.from(PRJ.selectedClips)) {
      if (!visSet.has(id)) PRJ.selectedClips.delete(id);
    }
    updateBulkSelectionUI();

    const approvedIds = list.filter((c) => c.review_status === 'approved').map((c) => c.id);
    const chosenApproved = approvedIds.filter((id) => PRJ.selectedClips.has(id));
    const renderTargets = chosenApproved.length ? chosenApproved : approvedIds;
    $('rev-render-approved').disabled = !renderTargets.length;
    $('rev-render-approved').textContent = renderTargets.length
      ? `Batch Render Disetujui (${renderTargets.length})`
      : 'Batch Render Disetujui';
    $('rev-render-approved').onclick = async () => {
      if (!renderTargets.length) return;
      try {
        const body = { clip_ids: renderTargets, concurrency: 1 };
        const epId = $('rev-export-preset')?.value || '';
        if (epId) body.export_preset_id = epId;
        const b = await api(`/projects/${PRJ.id}/batch-render`, { method: 'POST', body });
        toast(`Batch render dimulai (${b.total_items} klip disetujui).`);
        setProjectTab('queue');
      } catch (e) { toast(e.message, true); }
    };

    if (!list.length) {
      box.append(el('div', { class: 'empty' }, el('p', {}, 'Belum ada kandidat yang cocok dengan filter.')));
      return;
    }
    for (const c of list) {
      const setRev = async (st) => {
        try {
          await api(`/clips/${c.id}/review`, { method: 'PATCH', body: { review_status: st } });
          loadProjectDashboard();
        } catch (e) { toast(e.message, true); }
      };
      const toggleFav = async () => {
        try {
          await api(`/clips/${c.id}/meta`, { method: 'PATCH', body: { favorite: !c.favorite } });
          loadCrossVideoReview();
        } catch (e) { toast(e.message, true); }
      };
      let tags = [];
      try { tags = JSON.parse(c.tags || '[]'); } catch { tags = []; }
      const editTags = async () => {
        const raw = window.prompt('Tag kandidat (pisahkan dengan koma, maks 10):', tags.join(', '));
        if (raw === null) return;
        const next = raw.split(',').map((s) => s.trim()).filter(Boolean);
        try {
          await api(`/clips/${c.id}/meta`, { method: 'PATCH', body: { tags: next } });
          toast('Tag kandidat disimpan.');
          loadCrossVideoReview();
        } catch (e) { toast(e.message, true); }
      };
      const cb = el('input', {
        type: 'checkbox',
        checked: PRJ.selectedClips.has(c.id),
        'aria-label': `Pilih kandidat ${c.hook_title}`,
        onchange: () => {
          if (cb.checked) PRJ.selectedClips.add(c.id);
          else PRJ.selectedClips.delete(c.id);
          updateBulkSelectionUI();
        },
      });
      const dur = Math.round(c.end_s - c.start_s);
      const revCls = c.review_status === 'approved' ? 'st done' : c.review_status === 'rejected' ? 'st error' : 'st run';
      const revLabel = REVIEW_STATUS_LABEL[c.review_status] || c.review_status;
      const bd = fmtBreakdown(c);
      box.append(el('div', { class: 'item' },
        cb,
        el('div', { class: 'meta' },
          el('div', { class: 't' }, `${c.favorite ? '★ ' : ''}[${c.score_total}] ${c.hook_title}`),
          el('div', { class: 'hint' }, `${c.source_title || c.source_path} · ${fmtDur(c.start_s)}–${fmtDur(c.end_s)} (${dur} dtk) · ${c.content_profile} · ${c.format}/${c.resolution}`),
          bd ? el('div', { class: 'hint' }, `Sinyal: ${bd}`) : null,
          tags.length ? el('div', { class: 'hint' }, `Tag: ${tags.map((t) => `#${t}`).join(' ')}`) : null,
          c.reason ? el('div', { class: 'hint' }, c.reason) : null),
        el('span', { class: revCls }, revLabel),
        el('div', { class: 'row wrap' },
          el('button', { class: 'ghost xs', title: 'Tandai favorit', onclick: toggleFav }, c.favorite ? '★' : '☆'),
          el('button', { class: 'ghost xs', title: 'Atur tag', onclick: editTags }, '#Tag'),
          el('button', { class: 'ghost xs', onclick: () => openEditor(c.id) }, 'Preview / Edit'),
          c.review_status !== 'approved' ? el('button', { class: 'primary xs', onclick: () => setRev('approved') }, 'Setujui') : null,
          c.review_status !== 'rejected' ? el('button', { class: 'ghost xs', onclick: () => setRev('rejected') }, 'Tolak') : null,
          c.review_status === 'rejected' ? el('button', { class: 'ghost xs', onclick: () => setRev('pending') }, 'Buka lagi') : null)));
    }
  } catch (e) { toast(e.message, true); }
}

['rev-video', 'rev-profile', 'rev-status', 'rev-sort', 'rev-fav-only'].forEach((id) => {
  if ($(id)) $(id).addEventListener('change', loadCrossVideoReview);
});
['rev-search', 'rev-tag'].forEach((id) => {
  if ($(id)) $(id).addEventListener('input', loadCrossVideoReview);
});
if ($('prj-search')) {
  $('prj-search').addEventListener('input', () => {
    renderProjectOptions();
    if ($('prj-select').value && $('prj-select').value !== PRJ.id) {
      PRJ.id = $('prj-select').value;
      loadProjectDashboard();
    }
  });
}
if ($('prj-default-preset')) {
  $('prj-default-preset').addEventListener('change', async () => {
    if (!PRJ.id) return;
    try {
      await api(`/projects/${PRJ.id}`, {
        method: 'PATCH',
        body: { default_export_preset_id: $('prj-default-preset').value || '' },
      });
      toast('Preset ekspor default proyek disimpan.');
    } catch (e) { toast(e.message, true); }
  });
}
if ($('rev-sel-all')) {
  $('rev-sel-all').onclick = () => {
    PRJ.visibleClipIds.forEach((id) => PRJ.selectedClips.add(id));
    loadCrossVideoReview();
  };
}
if ($('rev-sel-none')) {
  $('rev-sel-none').onclick = () => {
    PRJ.selectedClips.clear();
    loadCrossVideoReview();
  };
}
if ($('rev-export-preset')) $('rev-export-preset').addEventListener('change', updateBulkSelectionUI);
if ($('rev-sub-preset')) $('rev-sub-preset').addEventListener('change', updateBulkSelectionUI);

async function runBulkReview(status) {
  const ids = Array.from(PRJ.selectedClips);
  if (!PRJ.id || !ids.length) return;
  const label = status === 'approved' ? 'menyetujui' : 'menolak';
  if (!window.confirm(`Yakin ingin ${label} ${ids.length} kandidat terpilih?`)) return;
  try {
    const r = await api(`/projects/${PRJ.id}/clips/bulk-review`, {
      method: 'POST',
      body: { clip_ids: ids, review_status: status },
    });
    toast(`${r.updated} kandidat diperbarui (${REVIEW_STATUS_LABEL[status] || status}).`);
    PRJ.selectedClips.clear();
    loadProjectDashboard();
  } catch (e) { toast(e.message, true); }
}
if ($('rev-bulk-approve')) $('rev-bulk-approve').onclick = () => runBulkReview('approved');
if ($('rev-bulk-reject')) $('rev-bulk-reject').onclick = () => runBulkReview('rejected');

if ($('rev-bulk-export')) {
  $('rev-bulk-export').onclick = async () => {
    const ids = Array.from(PRJ.selectedClips);
    const epId = $('rev-export-preset').value;
    if (!PRJ.id || !ids.length || !epId) return;
    try {
      const r = await api(`/projects/${PRJ.id}/clips/bulk-apply`, {
        method: 'POST',
        body: { clip_ids: ids, export_preset_id: epId },
      });
      toast(`Preset ekspor diterapkan ke ${r.updated} kandidat terpilih.`);
      loadCrossVideoReview();
    } catch (e) { toast(e.message, true); }
  };
}
if ($('rev-bulk-sub')) {
  $('rev-bulk-sub').onclick = async () => {
    const ids = Array.from(PRJ.selectedClips);
    const stId = $('rev-sub-preset').value;
    if (!PRJ.id || !ids.length || !stId) return;
    try {
      const r = await api(`/projects/${PRJ.id}/clips/bulk-apply`, {
        method: 'POST',
        body: { clip_ids: ids, caption_style_id: stId },
      });
      toast(`Preset subtitle diterapkan ke ${r.updated} kandidat terpilih.`);
      loadCrossVideoReview();
    } catch (e) { toast(e.message, true); }
  };
}

// ---------- Phase 6A: Reusable Export Presets ----------

function updatePresetPreview() {
  if (!$('ep-preview')) return;
  const fmt = $('ep-format').value;
  const res = $('ep-resolution').value;
  const sub = $('ep-sub-on').checked ? 'Subtitle ON' : 'Subtitle OFF';
  const face = $('ep-face-on').checked ? 'Face Tracking ON' : 'Crop Tengah';
  const title = $('ep-title-ov').checked ? ' · Judul Hook 3 dtk' : '';
  $('ep-preview').textContent = `Konfigurasi efektif: ${fmt} · ${res} · ${sub} · ${face}${title}`;
}
['ep-format', 'ep-resolution', 'ep-sub-on', 'ep-face-on', 'ep-title-ov'].forEach((id) => {
  if ($(id)) $(id).addEventListener('change', updatePresetPreview);
});

function resetPresetForm() {
  PRJ.editingPresetId = null;
  if ($('ep-name')) $('ep-name').value = '';
  if ($('ep-format')) $('ep-format').value = 'face916';
  if ($('ep-resolution')) $('ep-resolution').value = '1080p';
  if ($('ep-subtitle-style')) $('ep-subtitle-style').value = '';
  if ($('ep-sub-on')) $('ep-sub-on').checked = true;
  if ($('ep-face-on')) $('ep-face-on').checked = true;
  if ($('ep-title-ov')) $('ep-title-ov').checked = false;
  if ($('ep-save')) $('ep-save').textContent = 'Simpan Preset';
  if ($('ep-cancel-edit')) $('ep-cancel-edit').classList.add('hidden');
  updatePresetPreview();
}
if ($('ep-cancel-edit')) $('ep-cancel-edit').onclick = resetPresetForm;

async function loadExportPresets() {
  try {
    const [epRes, stRes] = await Promise.all([api('/export-presets'), api('/caption-styles')]);
    PRJ.exportPresets = epRes.presets || [];
    PRJ.captionStyles = stRes.styles || [];

    // Sync subtitle style dropdowns
    for (const selId of ['ep-subtitle-style', 'rev-sub-preset']) {
      const sel = $(selId);
      if (!sel) continue;
      const prev = sel.value;
      sel.innerHTML = '';
      sel.append(el('option', { value: '' }, selId === 'ep-subtitle-style' ? 'Default klip' : '— Preset subtitle —'));
      PRJ.captionStyles.forEach((s) => sel.append(el('option', { value: s.id, selected: s.id === prev }, s.name)));
    }
    // Sync export preset dropdowns
    for (const selId of ['rev-export-preset', 'prj-default-preset', 'wf-ep']) {
      const sel = $(selId);
      if (!sel) continue;
      const prev = sel.value;
      sel.innerHTML = '';
      sel.append(el('option', { value: '' }, selId === 'prj-default-preset' ? 'Preset default: —' : '— Preset ekspor —'));
      PRJ.exportPresets.forEach((p) => sel.append(el('option', { value: p.id, selected: p.id === prev }, `${p.name} (${p.format}/${p.resolution})`)));
    }
    updateBulkSelectionUI();
    updatePresetPreview();

    const box = $('ep-list');
    if (!box) return;
    box.innerHTML = '';
    for (const p of PRJ.exportPresets) {
      const dupBtn = el('button', {
        class: 'ghost xs',
        onclick: async () => {
          try {
            await api(`/export-presets/${p.id}/duplicate`, { method: 'POST', body: {} });
            toast(`Preset "${p.name}" diduplikat.`);
            loadExportPresets();
          } catch (e) { toast(e.message, true); }
        },
      }, 'Duplikat');
      const editBtn = !p.builtin ? el('button', {
        class: 'ghost xs',
        onclick: () => {
          PRJ.editingPresetId = p.id;
          $('ep-name').value = p.name;
          $('ep-format').value = p.format;
          $('ep-resolution').value = p.resolution;
          $('ep-subtitle-style').value = p.caption_style_id || '';
          $('ep-sub-on').checked = !!p.subtitle_on;
          $('ep-face-on').checked = !!p.face_tracking;
          $('ep-title-ov').checked = !!p.title_overlay;
          $('ep-save').textContent = 'Perbarui Preset';
          $('ep-cancel-edit').classList.remove('hidden');
          updatePresetPreview();
        },
      }, 'Edit') : null;
      const delBtn = !p.builtin ? el('button', {
        class: 'danger xs',
        onclick: async () => {
          if (!window.confirm(`Hapus preset ekspor "${p.name}"?`)) return;
          try {
            await api(`/export-presets/${p.id}`, { method: 'DELETE' });
            toast(`Preset "${p.name}" dihapus.`);
            if (PRJ.editingPresetId === p.id) resetPresetForm();
            loadExportPresets();
          } catch (e) { toast(e.message, true); }
        },
      }, 'Hapus') : null;
      box.append(el('div', { class: 'item' },
        el('div', { class: 'meta' },
          el('div', { class: 't' }, `${p.name}${p.builtin ? ' (Bawaan)' : ''}`),
          el('div', { class: 'hint' }, `${p.format} · ${p.resolution} · ${p.subtitle_on ? 'Subtitle ON' : 'Subtitle OFF'} · ${p.face_tracking ? 'Face Track' : 'Crop Tengah'}`)),
        el('div', { class: 'row wrap' }, dupBtn, editBtn, delBtn)));
    }
  } catch (e) { toast(e.message, true); }
}

if ($('ep-save')) {
  $('ep-save').onclick = async () => {
    const name = ($('ep-name').value || '').trim();
    if (!name) return toast('Isi nama preset ekspor dulu.', true);
    const body = {
      name,
      format: $('ep-format').value,
      resolution: $('ep-resolution').value,
      caption_style_id: $('ep-subtitle-style').value || null,
      subtitle_on: $('ep-sub-on').checked ? 1 : 0,
      face_tracking: $('ep-face-on').checked ? 1 : 0,
      title_overlay: $('ep-title-ov').checked ? 1 : 0,
    };
    try {
      if (PRJ.editingPresetId) {
        await api(`/export-presets/${PRJ.editingPresetId}`, { method: 'PUT', body });
        toast(`Preset "${name}" diperbarui.`);
      } else {
        await api('/export-presets', { method: 'POST', body });
        toast(`Preset "${name}" disimpan.`);
      }
      resetPresetForm();
      loadExportPresets();
    } catch (e) { toast(e.message, true); }
  };
}

// ---------- Phase 8: Pipeline Funnel, Workflow Templates, Assets, Storage & Project Exports ----------

if ($('prj-status-filter')) $('prj-status-filter').addEventListener('change', loadProjectsView);
if ($('prj-sort')) $('prj-sort').addEventListener('change', loadProjectsView);
if ($('batch-status-filter')) $('batch-status-filter').addEventListener('change', loadBatches);

if ($('prj-archive-btn')) {
  $('prj-archive-btn').onclick = async () => {
    if (!PRJ.id || !PRJ.dashboard) return;
    const nextSt = PRJ.dashboard.status === 'archived' ? 'active' : 'archived';
    try {
      await api(`/projects/${PRJ.id}`, { method: 'PATCH', body: { status: nextSt } });
      toast(nextSt === 'archived' ? 'Proyek diarsipkan.' : 'Proyek diaktifkan kembali.');
      await loadProjectsView();
    } catch (e) { toast(e.message, true); }
  };
}

if ($('prj-workflow-tpl')) {
  $('prj-workflow-tpl').addEventListener('change', async () => {
    if (!PRJ.id) return;
    try {
      await api(`/projects/${PRJ.id}`, {
        method: 'PATCH',
        body: { workflow_template_id: $('prj-workflow-tpl').value || '' },
      });
      toast('Template alur kerja proyek diperbarui.');
      loadProjectDashboard();
    } catch (e) { toast(e.message, true); }
  });
}

async function loadPipelineSummary() {
  const bar = $('prj-pipeline-bar');
  if (!bar || !PRJ.id) return;
  try {
    const p = await api(`/projects/${PRJ.id}/pipeline-summary`);
    const s = p.stages || {};
    const nextMap = {
      import: 'Langkah berikutnya: Pindai & impor folder video',
      wait_analysis: 'Langkah berikutnya: Tunggu analisis selesai',
      review: `Langkah berikutnya: Review ${s.pending_review} kandidat pending`,
      render: 'Langkah berikutnya: Render klip yang sudah disetujui',
      done: 'Alur selesai · siap ekspor atau impor tambahan',
    };
    const missTxt = s.missing_assets ? ` · ⚠ ${s.missing_assets} file sumber hilang` : '';
    const tplTxt = p.workflow_template ? `[Template: ${p.workflow_template}] ` : '';
    bar.textContent =
      `${tplTxt}Alur: Import (${s.imported}) → Analisis (${s.analyzing} aktif) → Review (${s.pending_review} pending / ${s.approved} disetujui) → Render (${s.rendered})${missTxt} · ${nextMap[p.next_action] || ''}`;
  } catch { /* ignore */ }
}

async function loadWorkflowTemplates() {
  try {
    const r = await api('/workflow-templates');
    const list = r.templates || [];
    const sel = $('prj-workflow-tpl');
    if (sel) {
      const prev = PRJ.dashboard?.workflow_template_id || sel.value || '';
      sel.innerHTML = '';
      sel.append(el('option', { value: '' }, 'Template: —'));
      list.forEach((t) => sel.append(el('option', { value: t.id, selected: t.id === prev }, `Template: ${t.name}`)));
    }
    const box = $('wf-list');
    if (!box) return;
    box.innerHTML = '';
    for (const t of list) {
      const dupBtn = el('button', {
        class: 'ghost xs',
        onclick: async () => {
          try {
            await api(`/workflow-templates/${t.id}/duplicate`, { method: 'POST', body: {} });
            toast(`Template "${t.name}" diduplikat.`);
            loadWorkflowTemplates();
          } catch (e) { toast(e.message, true); }
        },
      }, 'Duplikat');
      const delBtn = !t.builtin ? el('button', {
        class: 'danger xs',
        onclick: async () => {
          if (!window.confirm(`Hapus template "${t.name}"?`)) return;
          try {
            await api(`/workflow-templates/${t.id}`, { method: 'DELETE' });
            toast(`Template "${t.name}" dihapus.`);
            loadWorkflowTemplates();
          } catch (e) { toast(e.message, true); }
        },
      }, 'Hapus') : null;
      box.append(el('div', { class: 'item' },
        el('div', { class: 'meta' },
          el('div', { class: 't' }, `${t.name}${t.builtin ? ' (Bawaan)' : ''}`),
          el('div', { class: 'hint' }, `${t.content_profile} · ${t.clip_count} klip · ${t.clip_duration} dtk` + (t.description ? ` · ${t.description}` : ''))),
        el('div', { class: 'row wrap' }, dupBtn, delBtn)));
    }
  } catch (e) { toast(e.message, true); }
}

if ($('wf-save')) {
  $('wf-save').onclick = async () => {
    const name = ($('wf-name')?.value || '').trim();
    if (!name) return toast('Isi nama template baru dulu.', true);
    try {
      await api('/workflow-templates', {
        method: 'POST',
        body: {
          name,
          content_profile: $('wf-profile')?.value || 'general',
          clip_duration: $('wf-dur')?.value || '30-60',
          export_preset_id: $('wf-ep')?.value || null,
        },
      });
      $('wf-name').value = '';
      toast(`Template "${name}" dibuat.`);
      loadWorkflowTemplates();
    } catch (e) { toast(e.message, true); }
  };
}

async function loadProjectAssets() {
  const box = $('asset-list');
  if (!box || !PRJ.id) return;
  try {
    const r = await api(`/projects/${PRJ.id}/assets`);
    box.innerHTML = '';
    const assets = r.assets || [];
    if (!assets.length) {
      box.append(el('div', { class: 'empty' }, el('p', {}, 'Belum ada video sumber di proyek ini.')));
      return;
    }
    for (const a of assets) {
      const relinkBtn = el('button', {
        class: 'ghost xs',
        onclick: async () => {
          let newPath = null;
          if (K.pickVideo) newPath = await K.pickVideo();
          else newPath = window.prompt('Masukkan path file video pengganti:', a.source_path || '');
          if (!newPath) return;
          try {
            const res = await api(`/sessions/${a.session_id}/relink`, { method: 'POST', body: { source_path: newPath } });
            toast(res.warnings?.length ? `Relink selesai (${res.warnings[0]})` : 'File sumber berhasil dihubungkan ulang.');
            loadProjectAssets();
            loadPipelineSummary();
          } catch (e) { toast(e.message, true); }
        },
      }, 'Relink');
      const stCls = a.status === 'ok' ? 'st done' : a.status === 'missing' ? 'st error' : 'st cancelled';
      const stTxt = a.status === 'ok' ? 'Tersedia' : a.status === 'missing' ? 'Hilang' : 'Berubah';
      box.append(el('div', { class: 'item' },
        el('div', { class: 'meta' },
          el('div', { class: 't', title: a.source_path }, a.title),
          el('div', { class: 'hint' }, `${a.source_path} · ${fmtBytes(a.size_bytes)} · ${a.clip_count} klip · ${a.export_count} ekspor`)),
        el('span', { class: stCls }, stTxt),
        relinkBtn));
    }
  } catch (e) { toast(e.message, true); }
}

async function loadStorageSummary() {
  const elSum = $('storage-summary');
  if (!elSum) return;
  try {
    const s = await api('/storage/summary');
    elSum.textContent =
      `Database: ${fmtBytes(s.db_bytes)} · Ekspor (${s.export_count} file): ${fmtBytes(s.export_bytes)} · ` +
      `Temp (${s.temp_file_count} file): ${fmtBytes(s.temp_bytes)}` +
      (s.active_jobs ? ' · (Pembersihan terkunci saat job aktif)' : '');
  } catch { /* ignore */ }
}

if ($('assets-refresh')) $('assets-refresh').onclick = () => { loadProjectAssets(); loadStorageSummary(); };
if ($('storage-cleanup-btn')) {
  $('storage-cleanup-btn').onclick = async () => {
    try {
      const r = await api('/storage/cleanup-temp', { method: 'POST' });
      toast(`Temp dibersihkan: ${r.deleted_count} file (${fmtBytes(r.freed_bytes)} dibebaskan).`);
      loadStorageSummary();
    } catch (e) { toast(e.message, true); }
  };
}

async function loadProjectExports() {
  const box = $('prj-exports-list');
  if (!box || !PRJ.id) return;
  try {
    const r = await api(`/projects/${PRJ.id}/exports`);
    box.innerHTML = '';
    const list = r.exports || [];
    if (!list.length) {
      box.append(el('div', { class: 'empty' }, el('p', {}, 'Belum ada riwayat ekspor di proyek ini.')));
      return;
    }
    for (const ex of list) {
      const openBtn = ex.file_exists && ex.output && K.showItem
        ? el('button', { class: 'ghost xs', onclick: () => K.showItem(ex.output) }, 'Buka folder')
        : null;
      const reexpBtn = ex.review_status === 'approved' ? el('button', {
        class: 'ghost xs',
        onclick: async () => {
          try {
            await api(`/projects/${PRJ.id}/exports/reexport`, { method: 'POST', body: { clip_id: ex.clip_id } });
            toast(`Re-export "${ex.hook_title}" masuk antrean.`);
            setProjectTab('queue');
          } catch (e) { toast(e.message, true); }
        },
      }, 'Re-export') : null;
      box.append(el('div', { class: 'item' },
        el('div', { class: 'meta' },
          el('div', { class: 't' }, `${ex.hook_title} · ${ex.label}`),
          el('div', { class: 'hint' }, `${ex.source_title || ''} · ${ex.format}/${ex.resolution} · ${ex.file_exists ? fmtBytes(ex.size_bytes) : 'file tidak ada'}`)),
        el('span', { class: `st ${ex.status === 'done' ? 'done' : ex.status === 'failed' ? 'error' : 'run'}` }, ex.status),
        openBtn,
        reexpBtn));
    }
  } catch (e) { toast(e.message, true); }
}
if ($('exports-refresh')) $('exports-refresh').onclick = loadProjectExports;
