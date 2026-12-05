// DEATH Clips — Feature Expansion Controller (Phases 1–6)
// Speed Control · Frame Studio · Font Manager · Video Adjustment · Clip Editor · Asset Library · Silence Removal · Render Queue
(() => {
  'use strict';

  const byId = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  let cachedFonts = [];
  let cachedFramePresets = {};
  let cachedStylePresets = [];
  let detectedSilences = [];
  let currentGlobalSpeed = 1.0;

  function activeClip() {
    return (typeof ED !== 'undefined' && ED && ED.clip) ? ED.clip : null;
  }

  function activeSessionId() {
    return (typeof ED !== 'undefined' && ED && ED.sid) ? ED.sid : null;
  }

  // ---------- Video Preview Speed Sync ----------
  function syncVideoPreviewSpeed(speedRate, preservePitch) {
    const vid = byId('ed-video');
    if (!vid) return;
    const spd = Math.max(0.25, Math.min(4.0, Number(speedRate) || 1.0));
    try {
      vid.playbackRate = spd;
      if ('preservesPitch' in vid) vid.preservesPitch = !!preservePitch;
      else if ('webkitPreservesPitch' in vid) vid.webkitPreservesPitch = !!preservePitch;
    } catch { /* ignore */ }
  }

  // ---------- Live Immediate Frame Studio & Video Adjustment Preview ----------
  function syncFrameCategoryVisibility() {
    const ftype = byId('dc-frame-type')?.value || 'branded';
    byId('dc-branded-box')?.classList.toggle('hidden', ftype !== 'branded');
    byId('dc-procedural-box')?.classList.toggle('hidden', ftype === 'branded');
  }

  function updateLiveFramePreview() {
    const stage = byId('ed-stage');
    const vid = byId('ed-video');
    const procEl = byId('ed-proc-frame');
    const brWrap = byId('ed-branded-frame');
    const bfBase = byId('ed-bf-base');
    const bfRaven = byId('ed-bf-raven');
    const bfTitle = byId('ed-bf-title');
    const bfOverlay = byId('ed-bf-overlay');
    if (!stage || !vid) return;

    const fc = collectFrameConfig();
    const va = collectVideoAdjust();
    const c = activeClip();

    // 1. Live Video Adjustment transform (zoom + pan) & Procedural scale/position
    let scaleVal = va.zoom || 1.0;
    let txPct = (va.offset_x || 0) * 25;
    let tyPct = (va.offset_y || 0) * 25;

    if (fc.enabled && fc.frame_type === 'procedural') {
      const stageW = stage.clientWidth || 320;
      const stageH = stage.clientHeight || 568;
      const padRatio = Math.min(0.28, (fc.padding || 0) / 1080);
      const vScale = Math.max(0.45, Math.min(1.5, fc.video_scale || 1.0));
      const boxW = Math.max(40, (1 - padRatio * 2) * vScale * stageW);
      const boxH = Math.max(40, (1 - padRatio * 2) * vScale * stageH);
      const leftPx = Math.max(0, (stageW - boxW) * (fc.pos_x ?? 0.5));
      const topPx = Math.max(0, (stageH - boxH) * (fc.pos_y ?? 0.5));

      stage.style.background = fc.background_mode === 'blur' ? '#141414' : (fc.background_color || '#090909');
      vid.style.position = 'absolute';
      vid.style.left = `${leftPx.toFixed(1)}px`;
      vid.style.top = `${topPx.toFixed(1)}px`;
      vid.style.width = `${boxW.toFixed(1)}px`;
      vid.style.height = `${boxH.toFixed(1)}px`;
      vid.style.borderRadius = `${Math.round((fc.corner_radius || 0) * (stageW / 1080))}px`;
      vid.style.transform = scaleVal !== 1 || txPct || tyPct
        ? `scale(${scaleVal.toFixed(3)}) translate(${txPct.toFixed(1)}%, ${tyPct.toFixed(1)}%)`
        : '';

      if (procEl) {
        const bw = Math.max(1, Math.round((fc.thickness || 0) * (stageW / 1080)));
        const bStyle = fc.border_style === 'double' ? 'double' : 'solid';
        const effBw = fc.border_style === 'hairline' ? 1 : (fc.border_style === 'double' ? Math.max(3, bw * 2) : bw);
        procEl.classList.toggle('hidden', (fc.thickness || 0) <= 0 || (fc.opacity ?? 1) <= 0.01);
        procEl.style.left = `${leftPx.toFixed(1)}px`;
        procEl.style.top = `${topPx.toFixed(1)}px`;
        procEl.style.width = `${boxW.toFixed(1)}px`;
        procEl.style.height = `${boxH.toFixed(1)}px`;
        procEl.style.border = `${effBw}px ${bStyle} ${fc.color || '#E8E3D8'}`;
        procEl.style.borderRadius = `${Math.round((fc.corner_radius || 0) * (stageW / 1080))}px`;
        procEl.style.opacity = String(fc.opacity ?? 0.88);
      }
    } else {
      // Reset procedural video positioning; keep Video Adjustment zoom/pan
      stage.style.background = va.background_mode === 'solid' ? (va.background_color || '#090909') : '';
      vid.style.position = '';
      vid.style.left = '';
      vid.style.top = '';
      vid.style.width = '';
      vid.style.height = '';
      vid.style.borderRadius = '';
      vid.style.transform = scaleVal !== 1 || txPct || tyPct
        ? `scale(${scaleVal.toFixed(3)}) translate(${txPct.toFixed(1)}%, ${tyPct.toFixed(1)}%)`
        : '';
      procEl?.classList.add('hidden');
    }

    // 2. Branded Visual Frame Assets (NIGHTCROW CLIPS RGBA PNG layers) + custom overlay
    const hasBranded = fc.enabled && fc.frame_type === 'branded' && fc.branded_preset_id;
    let rawFc = {};
    try { rawFc = c && typeof c.frame_config === 'string' ? JSON.parse(c.frame_config || '{}') : (c?.frame_config || {}); } catch { rawFc = {}; }
    const customOvId = rawFc.overlay_asset_id || '';

    if (brWrap && B && B.url) {
      brWrap.classList.toggle('hidden', !hasBranded && !customOvId);
      const ovScale = fc.overlay_scale ?? 1.0;
      const ovOp = fc.overlay_opacity ?? 1.0;
      const oxPct = ((fc.overlay_x ?? 0.5) - 0.5) * 40;
      const oyPct = ((fc.overlay_y ?? 0.5) - 0.5) * 40;
      const tf = `translate(${oxPct.toFixed(1)}%, ${oyPct.toFixed(1)}%) scale(${ovScale.toFixed(3)})`;

      if (hasBranded) {
        const bid = encodeURIComponent(fc.branded_preset_id);
        const q = `?t=${encodeURIComponent(B.token)}&v=borderless2`;
        const setLayer = (imgEl, layerName, visible) => {
          if (!imgEl) return;
          imgEl.classList.toggle('hidden', !visible);
          if (visible) {
            const url = `${B.url}/branded-frames/${bid}/${layerName}${q}`;
            if (imgEl.dataset.src !== url) { imgEl.src = url; imgEl.dataset.src = url; }
            imgEl.style.opacity = String(ovOp);
            imgEl.style.transform = tf;
          }
        };
        setLayer(bfBase, 'base', true);
        setLayer(bfRaven, 'raven', !!fc.show_raven);
        setLayer(bfTitle, 'title', !!fc.show_brand_text);
      } else {
        bfBase?.classList.add('hidden');
        bfRaven?.classList.add('hidden');
        bfTitle?.classList.add('hidden');
      }

      if (bfOverlay) {
        bfOverlay.classList.toggle('hidden', !customOvId);
        if (customOvId) {
          const url = `${B.url}/assets/${encodeURIComponent(customOvId)}/file?t=${encodeURIComponent(B.token)}`;
          if (bfOverlay.dataset.src !== url) { bfOverlay.src = url; bfOverlay.dataset.src = url; }
          bfOverlay.style.opacity = String(ovOp);
          bfOverlay.style.transform = tf;
        }
      }
    }
  }

  function refreshSpeedBadge() {
    const c = activeClip();
    const badge = byId('dc-speed-badge');
    const durInfo = byId('dc-speed-dur-info');
    if (!c || !badge) return;
    const isOverride = c.speed_rate != null;
    const eff = isOverride ? Number(c.speed_rate) : Number(currentGlobalSpeed || 1.0);
    badge.textContent = isOverride ? `${eff.toFixed(2)}x (Override Klip)` : `${eff.toFixed(2)}x (Global)`;
    badge.className = isOverride ? 'badge ok' : 'badge';
    const baseDur = Math.max(0.1, Number(c.end_s || 0) - Number(c.start_s || 0));
    const effDur = baseDur / eff;
    if (durInfo) durInfo.textContent = `Durasi dasar ${baseDur.toFixed(1)}s → efektif ${effDur.toFixed(1)}s (${eff.toFixed(2)}x)`;
    syncVideoPreviewSpeed(eff, c.preserve_pitch !== 0);
  }

  // ---------- Load Expansion Data for Active Clip ----------
  async function loadClipExpansionState() {
    const c = activeClip();
    if (!c || typeof api !== 'function') return;

    try {
      const [stRes, fpRes, spRes, fntRes] = await Promise.all([
        api('/settings').catch(() => null),
        Object.keys(cachedFramePresets).length ? null : api('/frame-presets').catch(() => null),
        api('/style-presets').catch(() => null),
        api('/fonts').catch(() => null),
      ]);
      if (stRes && stRes.settings) {
        currentGlobalSpeed = Number(stRes.settings.default_speed || 1.0);
        const gEl = byId('dc-speed-global');
        if (gEl) gEl.value = currentGlobalSpeed;
      }
      if (fpRes && Array.isArray(fpRes.presets)) {
        fpRes.presets.forEach((p) => { cachedFramePresets[p.id] = p; });
      }
      if (spRes && Array.isArray(spRes.presets)) {
        cachedStylePresets = spRes.presets;
        const sel = byId('dc-style-preset-select');
        if (sel) {
          sel.innerHTML = '<option value="">Style preset…</option>' +
            cachedStylePresets.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
        }
      }
      if (fntRes && Array.isArray(fntRes.fonts)) {
        cachedFonts = fntRes.fonts;
        populateFontSelector();
      }
    } catch { /* non-fatal */ }

    // Populate Speed controls
    const effSpeed = c.speed_rate != null ? Number(c.speed_rate) : currentGlobalSpeed;
    if (byId('dc-speed-custom')) byId('dc-speed-custom').value = effSpeed;
    if (byId('dc-pitch-preserve')) byId('dc-pitch-preserve').checked = c.preserve_pitch !== 0;
    if (byId('dc-pitch-shift')) byId('dc-pitch-shift').value = Number(c.pitch_shift_semitones || 0);
    refreshSpeedBadge();

    // Populate Frame Studio
    let fc = {};
    try { fc = typeof c.frame_config === 'string' ? JSON.parse(c.frame_config || '{}') : (c.frame_config || {}); } catch { fc = {}; }
    const fType = fc.frame_type || (fc.branded_preset_id ? 'branded' : (fc.enabled ? 'procedural' : 'branded'));
    if (byId('dc-frame-type')) byId('dc-frame-type').value = fType;
    if (byId('dc-branded-preset')) byId('dc-branded-preset').value = fc.branded_preset_id || 'nightcrow-clips-branded';
    if (byId('dc-bf-show-raven')) byId('dc-bf-show-raven').checked = fc.show_raven !== false;
    if (byId('dc-bf-show-text')) byId('dc-bf-show-text').checked = fc.show_brand_text !== false;
    if (byId('dc-bf-scale')) byId('dc-bf-scale').value = Math.round((fc.overlay_scale ?? 1.0) * 100);
    if (byId('dc-bf-opacity')) byId('dc-bf-opacity').value = Math.round((fc.overlay_opacity ?? 1.0) * 100);
    if (byId('dc-bf-x')) byId('dc-bf-x').value = Math.round((fc.overlay_x ?? 0.5) * 100);
    if (byId('dc-bf-y')) byId('dc-bf-y').value = Math.round((fc.overlay_y ?? 0.5) * 100);

    if (byId('dc-frame-preset')) byId('dc-frame-preset').value = fc.preset_id || 'none';
    if (byId('dc-frame-enabled')) byId('dc-frame-enabled').checked = !!fc.enabled;
    if (byId('dc-frame-thickness')) byId('dc-frame-thickness').value = fc.thickness ?? 4;
    if (byId('dc-frame-color')) byId('dc-frame-color').value = fc.color || '#E8E3D8';
    if (byId('dc-frame-opacity')) byId('dc-frame-opacity').value = Math.round((fc.opacity ?? 0.88) * 100);
    if (byId('dc-frame-radius')) byId('dc-frame-radius').value = fc.corner_radius ?? 12;
    if (byId('dc-frame-padding')) byId('dc-frame-padding').value = fc.padding ?? 48;
    if (byId('dc-frame-style')) byId('dc-frame-style').value = fc.border_style || 'solid';
    if (byId('dc-frame-bg')) byId('dc-frame-bg').value = fc.background_mode || 'solid';
    if (byId('dc-frame-bg-color')) byId('dc-frame-bg-color').value = fc.background_color || '#090909';
    if (byId('dc-frame-scale')) byId('dc-frame-scale').value = Math.round((fc.video_scale ?? 0.90) * 100);
    if (byId('dc-frame-posy')) byId('dc-frame-posy').value = Math.round((fc.pos_y ?? 0.46) * 100);
    syncFrameCategoryVisibility();

    // Populate Video Adjustment
    let va = {};
    try { va = typeof c.video_adjust === 'string' ? JSON.parse(c.video_adjust || '{}') : (c.video_adjust || {}); } catch { va = {}; }
    if (byId('dc-va-aspect')) byId('dc-va-aspect').value = va.aspect_ratio || 'default';
    if (byId('dc-va-fit')) byId('dc-va-fit').value = va.fit_mode || 'auto';
    if (byId('dc-va-cw')) byId('dc-va-cw').value = va.custom_w || 1080;
    if (byId('dc-va-ch')) byId('dc-va-ch').value = va.custom_h || 1350;
    if (byId('dc-va-zoom')) byId('dc-va-zoom').value = Math.round((va.zoom ?? 1.0) * 100);
    if (byId('dc-va-ox')) byId('dc-va-ox').value = Math.round((va.offset_x ?? 0) * 100);
    if (byId('dc-va-oy')) byId('dc-va-oy').value = Math.round((va.offset_y ?? 0) * 100);
    if (byId('dc-va-reframe')) byId('dc-va-reframe').checked = va.auto_reframe !== false;

    // Populate extra Caption controls
    let fo = {};
    try { fo = typeof c.format_options === 'string' ? JSON.parse(c.format_options || '{}') : (c.format_options || {}); } catch { fo = {}; }
    const fx = fo.caption_fx || {};
    if (byId('ed-cap-font') && fx.font_family) byId('ed-cap-font').value = fx.font_family;
    if (byId('ed-cap-display-mode')) byId('ed-cap-display-mode').value = fx.display_mode || 'default';
    if (byId('ed-cap-letter-spacing')) byId('ed-cap-letter-spacing').value = fx.letter_spacing ?? 0;

    loadSessionSequenceList();
    updateLiveFramePreview();
  }

  function populateFontSelector() {
    const sel = byId('ed-cap-font');
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = '<option value="">Default preset</option>' + cachedFonts.map((f) => {
      const star = f.is_favorite ? '★ ' : '';
      const tag = f.missing ? ' (Hilang → Fallback)' : ` [${f.source}]`;
      return `<option value="${esc(f.family)}">${star}${esc(f.family)}${tag}</option>`;
    }).join('');
    if (prev) sel.value = prev;
  }

  function collectFrameConfig() {
    const ftype = byId('dc-frame-type')?.value || 'branded';
    const c = activeClip();
    let prevFc = {};
    try { prevFc = c && typeof c.frame_config === 'string' ? JSON.parse(c.frame_config || '{}') : (c?.frame_config || {}); } catch { prevFc = {}; }
    const out = {
      frame_type: ftype,
      branded_preset_id: byId('dc-branded-preset')?.value || 'nightcrow-clips-branded',
      preset_id: ftype === 'branded'
        ? (byId('dc-branded-preset')?.value || 'nightcrow-clips-branded')
        : (byId('dc-frame-preset')?.value || 'none'),
      enabled: !!byId('dc-frame-enabled')?.checked,
      show_raven: byId('dc-bf-show-raven')?.checked !== false,
      show_brand_text: byId('dc-bf-show-text')?.checked !== false,
      overlay_scale: Math.max(0.5, Math.min(1.25, Number(byId('dc-bf-scale')?.value || 100) / 100)),
      overlay_opacity: Math.max(0, Math.min(1, Number(byId('dc-bf-opacity')?.value || 100) / 100)),
      overlay_x: Math.max(0, Math.min(1, Number(byId('dc-bf-x')?.value || 50) / 100)),
      overlay_y: Math.max(0, Math.min(1, Number(byId('dc-bf-y')?.value || 50) / 100)),
      thickness: Number(byId('dc-frame-thickness')?.value || 0),
      color: byId('dc-frame-color')?.value || '#E8E3D8',
      opacity: Math.max(0, Math.min(1, Number(byId('dc-frame-opacity')?.value || 88) / 100)),
      corner_radius: Number(byId('dc-frame-radius')?.value || 0),
      padding: Number(byId('dc-frame-padding')?.value || 0),
      border_style: byId('dc-frame-style')?.value || 'solid',
      background_mode: byId('dc-frame-bg')?.value || 'solid',
      background_color: byId('dc-frame-bg-color')?.value || '#090909',
      video_scale: Math.max(0.45, Math.min(1.5, Number(byId('dc-frame-scale')?.value || 90) / 100)),
      pos_x: 0.5,
      pos_y: Math.max(0, Math.min(1, Number(byId('dc-frame-posy')?.value || 46) / 100)),
    };
    if (prevFc.overlay_asset_id) out.overlay_asset_id = prevFc.overlay_asset_id;
    return out;
  }

  function collectDraftExpansion() {
    return {
      frame_config: collectFrameConfig(),
      video_adjust: collectVideoAdjust(),
    };
  }

  function collectVideoAdjust() {
    return {
      aspect_ratio: byId('dc-va-aspect')?.value || 'default',
      custom_w: Number(byId('dc-va-cw')?.value || 1080),
      custom_h: Number(byId('dc-va-ch')?.value || 1350),
      fit_mode: byId('dc-va-fit')?.value || 'auto',
      zoom: Math.max(0.5, Math.min(3.0, Number(byId('dc-va-zoom')?.value || 100) / 100)),
      offset_x: Number(byId('dc-va-ox')?.value || 0) / 100,
      offset_y: Number(byId('dc-va-oy')?.value || 0) / 100,
      auto_reframe: !!byId('dc-va-reframe')?.checked,
      background_mode: byId('dc-frame-bg')?.value || 'solid',
      background_color: byId('dc-frame-bg-color')?.value || '#090909',
    };
  }

  // ---------- Phase 1: Speed Events ----------
  document.querySelectorAll('#dc-speed-presets button[data-spd]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const v = Number(btn.dataset.spd);
      if (byId('dc-speed-custom')) byId('dc-speed-custom').value = v;
      syncVideoPreviewSpeed(v, byId('dc-pitch-preserve')?.checked !== false);
    });
  });

  byId('dc-speed-save')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    const speed_rate = Number(byId('dc-speed-custom')?.value || 1.0);
    const preserve_pitch = !!byId('dc-pitch-preserve')?.checked;
    const pitch_shift_semitones = Number(byId('dc-pitch-shift')?.value || 0);
    try {
      const updated = await api(`/clips/${c.id}`, {
        method: 'PATCH',
        body: { speed_rate, preserve_pitch, pitch_shift_semitones },
      });
      Object.assign(c, updated);
      refreshSpeedBadge();
      if (typeof toast === 'function') toast(`Kecepatan klip disimpan (${speed_rate.toFixed(2)}x).`);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-speed-reset')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    try {
      const updated = await api(`/clips/${c.id}`, {
        method: 'PATCH',
        body: { speed_rate: null, preserve_pitch: true, pitch_shift_semitones: 0 },
      });
      Object.assign(c, updated);
      if (byId('dc-speed-custom')) byId('dc-speed-custom').value = currentGlobalSpeed;
      if (byId('dc-pitch-preserve')) byId('dc-pitch-preserve').checked = true;
      if (byId('dc-pitch-shift')) byId('dc-pitch-shift').value = 0;
      refreshSpeedBadge();
      if (typeof toast === 'function') toast(`Klip kembali mengikuti kecepatan global (${currentGlobalSpeed.toFixed(2)}x).`);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-speed-global-save')?.addEventListener('click', async () => {
    const val = Number(byId('dc-speed-global')?.value || 1.0);
    try {
      await api('/settings', { method: 'PUT', body: { default_speed: val } });
      currentGlobalSpeed = val;
      refreshSpeedBadge();
      if (typeof toast === 'function') toast(`Kecepatan global diubah ke ${val.toFixed(2)}x.`);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  // ---------- Phase 2 & 3: Frame Studio, Video Adjustment, Font Manager ----------
  byId('dc-frame-type')?.addEventListener('change', () => {
    syncFrameCategoryVisibility();
    if (byId('dc-frame-type').value === 'branded' && byId('dc-frame-enabled')) {
      byId('dc-frame-enabled').checked = true;
    }
    updateLiveFramePreview();
  });

  byId('dc-branded-preset')?.addEventListener('change', () => {
    if (byId('dc-frame-enabled')) byId('dc-frame-enabled').checked = true;
    updateLiveFramePreview();
  });

  byId('dc-frame-preset')?.addEventListener('change', () => {
    const pid = byId('dc-frame-preset').value;
    const p = cachedFramePresets[pid];
    if (!p) { updateLiveFramePreview(); return; }
    if (byId('dc-frame-enabled')) byId('dc-frame-enabled').checked = !!p.enabled;
    if (byId('dc-frame-thickness')) byId('dc-frame-thickness').value = p.thickness;
    if (byId('dc-frame-color')) byId('dc-frame-color').value = p.color;
    if (byId('dc-frame-opacity')) byId('dc-frame-opacity').value = Math.round(p.opacity * 100);
    if (byId('dc-frame-radius')) byId('dc-frame-radius').value = p.corner_radius;
    if (byId('dc-frame-padding')) byId('dc-frame-padding').value = p.padding;
    if (byId('dc-frame-style')) byId('dc-frame-style').value = p.border_style;
    if (byId('dc-frame-bg')) byId('dc-frame-bg').value = p.background_mode;
    if (byId('dc-frame-bg-color')) byId('dc-frame-bg-color').value = p.background_color;
    if (byId('dc-frame-scale')) byId('dc-frame-scale').value = Math.round(p.video_scale * 100);
    if (byId('dc-frame-posy')) byId('dc-frame-posy').value = Math.round(p.pos_y * 100);
    updateLiveFramePreview();
  });

  // Wire immediate real-time preview on every Frame Studio & Video Adjustment control
  [
    'dc-frame-enabled', 'dc-bf-show-raven', 'dc-bf-show-text',
    'dc-bf-scale', 'dc-bf-opacity', 'dc-bf-x', 'dc-bf-y',
    'dc-frame-thickness', 'dc-frame-color', 'dc-frame-opacity',
    'dc-frame-radius', 'dc-frame-padding', 'dc-frame-style',
    'dc-frame-bg', 'dc-frame-bg-color', 'dc-frame-scale', 'dc-frame-posy',
    'dc-va-aspect', 'dc-va-fit', 'dc-va-cw', 'dc-va-ch',
    'dc-va-zoom', 'dc-va-ox', 'dc-va-oy', 'dc-va-reframe',
  ].forEach((id) => {
    const el = byId(id);
    if (!el) return;
    el.addEventListener('input', updateLiveFramePreview);
    el.addEventListener('change', updateLiveFramePreview);
  });

  byId('dc-frame-save')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    try {
      const updated = await api(`/clips/${c.id}`, {
        method: 'PATCH',
        body: { frame_config: collectFrameConfig(), video_adjust: collectVideoAdjust() },
      });
      Object.assign(c, updated);
      if (typeof toast === 'function') toast('Pengaturan Frame Studio & Video Adjustment disimpan.');
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-frame-save-preset')?.addEventListener('click', async () => {
    const nm = prompt('Nama Style Preset baru:', 'DEATH Custom Style');
    if (!nm || !nm.trim()) return;
    try {
      await api('/style-presets', {
        method: 'POST',
        body: {
          name: nm.trim(),
          description: 'Preset gaya kustom pengguna',
          frame_config: collectFrameConfig(),
          video_adjust: collectVideoAdjust(),
          animation_preset: byId('ed-cap-anim')?.value || 'none',
        },
      });
      if (typeof toast === 'function') toast(`Style preset "${nm.trim()}" disimpan.`);
      loadClipExpansionState();
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-style-preset-apply')?.addEventListener('click', async () => {
    const c = activeClip();
    const pid = byId('dc-style-preset-select')?.value;
    if (!c || !pid) return;
    try {
      const res = await api(`/clips/${c.id}/apply-style-preset`, { method: 'POST', body: { preset_id: pid } });
      if (res && res.clip) Object.assign(c, res.clip);
      loadClipExpansionState();
      if (typeof toast === 'function') toast('Style preset diterapkan tanpa menimpa teks/trim klip.');
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  async function saveExtraCaptionFx() {
    const c = activeClip();
    if (!c) return;
    let fo = {};
    try { fo = typeof c.format_options === 'string' ? JSON.parse(c.format_options || '{}') : (c.format_options || {}); } catch { fo = {}; }
    const fx = { ...(fo.caption_fx || {}) };
    const fam = byId('ed-cap-font')?.value;
    if (fam) fx.font_family = fam; else delete fx.font_family;
    fx.display_mode = byId('ed-cap-display-mode')?.value || 'default';
    fx.letter_spacing = Number(byId('ed-cap-letter-spacing')?.value || 0);
    fx.animation = byId('ed-cap-anim')?.value || fx.animation || 'none';
    try {
      const updated = await api(`/clips/${c.id}`, { method: 'PATCH', body: { caption_fx: fx } });
      Object.assign(c, updated);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  }

  ['ed-cap-font', 'ed-cap-display-mode', 'ed-cap-letter-spacing'].forEach((id) => {
    byId(id)?.addEventListener('change', saveExtraCaptionFx);
  });

  byId('ed-font-fav-btn')?.addEventListener('click', async () => {
    const fam = byId('ed-cap-font')?.value;
    if (!fam) return;
    const cur = cachedFonts.find((f) => f.family === fam);
    try {
      await api('/fonts/favorite', { method: 'POST', body: { family: fam, favorite: !(cur && cur.is_favorite) } });
      const fntRes = await api('/fonts');
      cachedFonts = fntRes.fonts || [];
      populateFontSelector();
      if (typeof toast === 'function') toast(`Font "${fam}" diperbarui.`);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  async function uploadFontFile(file) {
    if (!file) return;
    const res = await fetch(`${B.url}/fonts/import`, {
      method: 'POST',
      headers: {
        'X-Klipku-Token': B.token,
        'X-File-Name': file.name,
        'Content-Type': 'application/octet-stream',
      },
      body: await file.arrayBuffer(),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Impor font gagal');
    if (typeof toast === 'function') toast(`Font "${data.font.family}" berhasil diimpor.`);
    const fntRes = await api('/fonts');
    cachedFonts = fntRes.fonts || [];
    populateFontSelector();
    if (byId('ed-cap-font')) byId('ed-cap-font').value = data.font.family;
    saveExtraCaptionFx();
  }

  byId('ed-font-import-btn')?.addEventListener('click', () => byId('ed-font-import-input')?.click());
  byId('ed-font-import-input')?.addEventListener('change', (ev) => {
    uploadFontFile(ev.target.files?.[0]).catch((e) => toast(e.message, true));
    ev.target.value = '';
  });

  // ---------- Phase 5: Simple Clip Editor & Sequence ----------
  async function loadSessionSequenceList() {
    const sid = activeSessionId();
    const box = byId('dc-seq-list');
    if (!sid || !box) return;
    try {
      const s = await api(`/sessions/${sid}`);
      const clips = (s.clips || []).slice().sort((a, b) => (a.sort_order || a.rank) - (b.sort_order || b.rank));
      const curId = activeClip()?.id;
      box.innerHTML = clips.map((cl, idx) => {
        const isCur = cl.id === curId;
        const spdTxt = cl.speed_rate != null ? `${Number(cl.speed_rate).toFixed(2)}x` : 'global';
        return `<div class="item" style="${isCur ? 'border-color:var(--accent)' : ''}">
          <div class="min0">
            <b>#${idx + 1} · ${esc(cl.hook_title)}</b>
            <div class="hint tnum">${Number(cl.start_s).toFixed(1)}s–${Number(cl.end_s).toFixed(1)}s · speed ${spdTxt} · ${esc(cl.review_status || 'pending')}</div>
          </div>
          <div class="row" style="gap:4px">
            <button type="button" class="ghost xs" data-seq-up="${esc(cl.id)}" ${idx === 0 ? 'disabled' : ''}>↑</button>
            <button type="button" class="ghost xs" data-seq-dn="${esc(cl.id)}" ${idx === clips.length - 1 ? 'disabled' : ''}>↓</button>
            <button type="button" class="ghost xs" data-seq-del="${esc(cl.id)}">Hapus</button>
          </div>
        </div>`;
      }).join('') || '<div class="hint">Belum ada klip.</div>';

      const ids = clips.map((x) => x.id);
      box.querySelectorAll('[data-seq-up]').forEach((b) => b.addEventListener('click', async () => {
        const i = ids.indexOf(b.dataset.seqUp);
        if (i > 0) { [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]]; await api(`/sessions/${sid}/clips/reorder`, { method: 'POST', body: { clip_ids: ids } }); loadSessionSequenceList(); }
      }));
      box.querySelectorAll('[data-seq-dn]').forEach((b) => b.addEventListener('click', async () => {
        const i = ids.indexOf(b.dataset.seqDn);
        if (i >= 0 && i < ids.length - 1) { [ids[i + 1], ids[i]] = [ids[i], ids[i + 1]]; await api(`/sessions/${sid}/clips/reorder`, { method: 'POST', body: { clip_ids: ids } }); loadSessionSequenceList(); }
      }));
      box.querySelectorAll('[data-seq-del]').forEach((b) => b.addEventListener('click', async () => {
        if (!confirm('Hapus klip ini dari sesi?')) return;
        await api(`/clips/${b.dataset.seqDel}`, { method: 'DELETE' });
        loadSessionSequenceList();
        if (typeof toast === 'function') toast('Klip dihapus.');
      }));
    } catch { /* ignore */ }
  }

  byId('dc-clip-split')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    const vid = byId('ed-video');
    const curT = vid ? Number(vid.currentTime || 0) : ((Number(c.start_s) + Number(c.end_s)) / 2);
    const split_s = (curT > Number(c.start_s) + 0.3 && curT < Number(c.end_s) - 0.3)
      ? curT : (Number(c.start_s) + Number(c.end_s)) / 2;
    try {
      await api(`/clips/${c.id}/split`, { method: 'POST', body: { split_s } });
      if (typeof toast === 'function') toast(`Klip dipisah pada ${split_s.toFixed(1)}s.`);
      loadSessionSequenceList();
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-clip-dup')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    try {
      await api(`/clips/${c.id}/duplicate`, { method: 'POST' });
      if (typeof toast === 'function') toast('Klip diduplikat beserta semua pengaturannya.');
      loadSessionSequenceList();
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-clip-queue')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    try {
      const res = await api('/render-queue/batch', { method: 'POST', body: { clip_ids: [c.id] } });
      if (res.count > 0) toast('Klip ditambahkan ke Render Queue.');
      else toast(res.skipped?.[0]?.reason || 'Klip perlu disetujui (approved) terlebih dahulu.', true);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  byId('dc-seq-export')?.addEventListener('click', async () => {
    const sid = activeSessionId();
    if (!sid) return;
    try {
      const s = await api(`/sessions/${sid}`);
      const approved = (s.clips || []).filter((x) => x.review_status === 'approved')
        .sort((a, b) => (a.sort_order || a.rank) - (b.sort_order || b.rank));
      if (!approved.length) { toast('Setujui minimal 1 klip sebelum mengekspor urutan.', true); return; }
      toast(`Mengekspor urutan (${approved.length} klip)…`);
      const res = await api(`/sessions/${sid}/export-sequence`, {
        method: 'POST',
        body: { clip_ids: approved.map((x) => x.id), title: `${s.title || 'DEATH_Clips'}_Sequence` },
      });
      toast(`Urutan selesai diekspor: ${res.output_path}`);
    } catch (e) { if (typeof toast === 'function') toast(e.message, true); }
  });

  // ---------- Phase 6: Reviewable Silence Removal ----------
  byId('dc-sil-detect')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    const noise_db = Number(byId('dc-sil-db')?.value || -35);
    const min_silence_s = Number(byId('dc-sil-min')?.value || 0.6);
    const list = byId('dc-sil-list');
    if (list) list.innerHTML = '<div class="hint">Mendeteksi jeda hening…</div>';
    try {
      const res = await api(`/clips/${c.id}/detect-silence`, {
        method: 'POST',
        body: { noise_db, min_silence_s },
      });
      detectedSilences = res.silences || [];
      const applyBtn = byId('dc-sil-apply');
      if (!detectedSilences.length) {
        if (list) list.innerHTML = '<div class="hint">Tidak ditemukan jeda hening dengan sensitivitas saat ini.</div>';
        applyBtn?.classList.add('hidden');
        return;
      }
      applyBtn?.classList.remove('hidden');
      if (list) {
        list.innerHTML = `<div class="hint">Ditemukan ${detectedSilences.length} jeda (total ${res.total_silence_s}s). Centang yang ingin dihapus:</div>` +
          detectedSilences.map((iv, i) => `
            <label class="item" style="cursor:pointer">
              <input type="checkbox" class="dc-sil-chk" data-idx="${i}" checked>
              <span class="tnum">${iv.rel_start_s.toFixed(2)}s – ${iv.rel_end_s.toFixed(2)}s (${iv.duration_s.toFixed(2)}s)</span>
            </label>`).join('');
      }
    } catch (e) {
      if (list) list.innerHTML = `<div class="hint">${esc(e.message)}</div>`;
    }
  });

  byId('dc-sil-apply')?.addEventListener('click', async () => {
    const c = activeClip();
    if (!c) return;
    const chosen = [];
    document.querySelectorAll('.dc-sil-chk:checked').forEach((el) => {
      const iv = detectedSilences[Number(el.dataset.idx)];
      if (iv) chosen.push({ start_s: iv.start_s, end_s: iv.end_s });
    });
    if (!chosen.length) { toast('Pilih minimal 1 jeda untuk dihapus.', true); return; }
    try {
      const res = await api(`/clips/${c.id}/apply-silence-removal`, {
        method: 'POST',
        body: { remove_intervals: chosen },
      });
      if (res && res.clip) Object.assign(c, res.clip);
      toast(`Penghapusan ${chosen.length} jeda diterapkan ke segmen klip.`);
    } catch (e) { toast(e.message, true); }
  });

  // ---------- Phase 4: Asset Library View ----------
  async function loadAssetLibrary() {
    const spBox = byId('al-style-presets');
    const alBox = byId('al-assets-list');
    if (!spBox || !alBox) return;
    try {
      const cat = byId('al-cat-filter')?.value || 'all';
      const fav = !!byId('al-fav-only')?.checked;
      const [spRes, alRes] = await Promise.all([
        api('/style-presets'),
        api(`/assets?category=${encodeURIComponent(cat)}&favorites=${fav}`),
      ]);
      const presets = spRes.presets || [];
      spBox.innerHTML = presets.map((p) => `
        <div class="item">
          <div class="min0">
            <b>${esc(p.name)}</b> ${p.is_builtin ? '<span class="badge">Bawaan</span>' : ''}
            <div class="hint">${esc(p.description || 'Preset gaya gabungan DEATH Clips')}</div>
          </div>
          <div class="row" style="gap:4px">
            ${activeClip() ? `<button type="button" class="ghost xs" data-apply-sp="${esc(p.id)}">Terapkan ke Klip</button>` : ''}
            ${!p.is_builtin ? `<button type="button" class="ghost xs" data-del-sp="${esc(p.id)}">Hapus</button>` : ''}
          </div>
        </div>`).join('') || '<div class="hint">Belum ada style preset.</div>';

      spBox.querySelectorAll('[data-apply-sp]').forEach((b) => b.addEventListener('click', async () => {
        const c = activeClip();
        if (!c) return;
        await api(`/clips/${c.id}/apply-style-preset`, { method: 'POST', body: { preset_id: b.dataset.applySp } });
        toast('Style preset diterapkan ke klip aktif.');
      }));
      spBox.querySelectorAll('[data-del-sp]').forEach((b) => b.addEventListener('click', async () => {
        await api(`/style-presets/${b.dataset.delSp}`, { method: 'DELETE' });
        loadAssetLibrary();
      }));

      const assets = alRes.assets || [];
      alBox.innerHTML = assets.map((a) => {
        const hasImg = !!a.file_path && !a.missing;
        const p = a.payload || {};
        const statusBadge = p.processing_status === 'processed'
          ? '<span class="badge ok">RGBA Transparan</span>'
          : p.processing_status === 'already_transparent'
          ? '<span class="badge ok">Transparan Asli</span>'
          : p.processing_status === 'manual_review'
          ? '<span class="badge bad">Perlu Review</span>'
          : '';
        const thumbHtml = hasImg
          ? `<div class="chk-preview mt-xs"><img src="${B.url}/assets/${encodeURIComponent(a.id)}/file?t=${encodeURIComponent(B.token)}" alt="${esc(a.name)}"></div>`
          : '';
        return `
        <div class="item" style="flex-direction:column;align-items:stretch;gap:6px">
          <div class="row between wrap">
            <div class="min0">
              <b>${esc(a.name)}</b> <span class="badge">${esc(a.category)}</span> ${statusBadge}
              ${a.missing ? '<span class="badge bad">File hilang</span>' : ''}
            </div>
            <div class="row" style="gap:4px">
              ${hasImg && activeClip() ? `<button type="button" class="ghost xs" data-apply-overlay="${esc(a.id)}">Pakai Overlay</button>` : ''}
              ${p.original_asset_path ? `<button type="button" class="ghost xs" data-reprocess-chroma="${esc(a.id)}" title="Atur ulang chroma key dari file asli">Chroma Key</button>` : ''}
              <button type="button" class="ghost xs" data-fav-asset="${esc(a.id)}" data-fav-val="${a.is_favorite ? '0' : '1'}">${a.is_favorite ? '★' : '☆'}</button>
              ${!a.is_builtin ? `<button type="button" class="ghost xs" data-del-asset="${esc(a.id)}">Hapus</button>` : ''}
            </div>
          </div>
          ${thumbHtml}
        </div>`;
      }).join('') || '<div class="hint">Belum ada aset pada kategori ini.</div>';

      alBox.querySelectorAll('[data-apply-overlay]').forEach((b) => b.addEventListener('click', async () => {
        const c = activeClip();
        if (!c) return;
        let fc = {};
        try { fc = typeof c.frame_config === 'string' ? JSON.parse(c.frame_config || '{}') : (c.frame_config || {}); } catch { fc = {}; }
        fc.overlay_asset_id = b.dataset.applyOverlay;
        fc.overlay_scale = fc.overlay_scale || 0.92;
        fc.overlay_opacity = fc.overlay_opacity || 1.0;
        const updated = await api(`/clips/${c.id}`, { method: 'PATCH', body: { frame_config: fc } });
        Object.assign(c, updated);
        toast('Overlay grafis transparan diterapkan ke klip aktif.');
      }));
      alBox.querySelectorAll('[data-reprocess-chroma]').forEach((b) => b.addEventListener('click', async () => {
        const tolStr = prompt('Toleransi hijau chroma key (0.05 – 0.65, default 0.28):', '0.28');
        if (tolStr === null) return;
        const tol = Math.max(0.05, Math.min(0.65, Number(tolStr) || 0.28));
        try {
          await api(`/assets/${b.dataset.reprocessChroma}/reprocess-chroma`, {
            method: 'POST',
            body: { tolerance: tol, edge_softness: 1.2, spill_suppression: 0.92 },
          });
          toast('Chroma key berhasil diproses ulang ke RGBA transparan.');
          loadAssetLibrary();
        } catch (e) { toast(e.message, true); }
      }));

      alBox.querySelectorAll('[data-fav-asset]').forEach((b) => b.addEventListener('click', async () => {
        await api(`/assets/${b.dataset.favAsset}/favorite`, { method: 'POST', body: { favorite: b.dataset.favVal === '1' } });
        loadAssetLibrary();
      }));
      alBox.querySelectorAll('[data-del-asset]').forEach((b) => b.addEventListener('click', async () => {
        await api(`/assets/${b.dataset.delAsset}`, { method: 'DELETE' });
        loadAssetLibrary();
      }));
    } catch (e) {
      alBox.innerHTML = `<div class="hint">${esc(e.message)}</div>`;
    }
  }

  byId('al-cat-filter')?.addEventListener('change', loadAssetLibrary);
  byId('al-fav-only')?.addEventListener('change', loadAssetLibrary);
  byId('al-upload-graphic-btn')?.addEventListener('click', () => byId('al-upload-graphic-input')?.click());
  byId('al-upload-graphic-input')?.addEventListener('change', async (ev) => {
    const f = ev.target.files?.[0];
    if (!f) return;
    const cat = byId('al-cat-filter')?.value;
    const targetCat = (cat && cat !== 'all') ? cat : 'headline_graphic';
    try {
      const res = await fetch(`${B.url}/assets/upload-graphic`, {
        method: 'POST',
        headers: {
          'X-Klipku-Token': B.token,
          'X-File-Name': f.name,
          'X-Asset-Name': f.name.replace(/\.[^.]+$/, ''),
          'X-Asset-Category': targetCat,
          'Content-Type': 'application/octet-stream',
        },
        body: await f.arrayBuffer(),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Upload grafis gagal');
      const st = data.asset?.payload?.processing_status || 'selesai';
      toast(`Grafis "${data.asset.name}" diimpor (${st}).`);
      loadAssetLibrary();
    } catch (e) { toast(e.message, true); }
    ev.target.value = '';
  });
  byId('al-upload-bg-btn')?.addEventListener('click', () => byId('al-upload-bg-input')?.click());
  byId('al-upload-bg-input')?.addEventListener('change', async (ev) => {
    const f = ev.target.files?.[0];
    if (!f) return;
    try {
      const res = await fetch(`${B.url}/assets/upload`, {
        method: 'POST',
        headers: {
          'X-Klipku-Token': B.token,
          'X-File-Name': f.name,
          'X-Asset-Name': f.name.replace(/\.[^.]+$/, ''),
          'Content-Type': 'application/octet-stream',
        },
        body: await f.arrayBuffer(),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Upload gagal');
      toast(`Gambar latar "${data.asset.name}" disimpan ke Asset Library.`);
      loadAssetLibrary();
    } catch (e) { toast(e.message, true); }
    ev.target.value = '';
  });
  byId('al-upload-font-btn')?.addEventListener('click', () => byId('al-upload-font-input')?.click());
  byId('al-upload-font-input')?.addEventListener('change', (ev) => {
    uploadFontFile(ev.target.files?.[0]).then(() => loadAssetLibrary()).catch((e) => toast(e.message, true));
    ev.target.value = '';
  });

  // ---------- Phase 6: Render Queue View ----------
  async function loadRenderQueue() {
    const box = byId('rq-list');
    if (!box) return;
    try {
      const res = await api('/render-queue');
      const items = res.items || [];
      if (!items.length) {
        box.innerHTML = '<div class="hint">Belum ada item di antrean render. Tambahkan klip yang disetujui dari Editor Studio.</div>';
        return;
      }
      box.innerHTML = items.map((it) => `
        <div class="item">
          <div class="min0">
            <b>${esc(it.payload?.hook_title || it.clip_id || it.id)}</b>
            <span class="badge ${it.status === 'completed' ? 'ok' : it.status === 'failed' ? 'bad' : ''}">${esc(it.status)} · ${Math.round(it.progress || 0)}%</span>
            ${it.error ? `<div class="hint" style="color:var(--bad)">${esc(it.error)}</div>` : ''}
            ${it.output_path ? `<div class="hint tnum">${esc(it.output_path)}</div>` : ''}
          </div>
          <div class="row" style="gap:4px">
            ${it.status === 'failed' ? `<button type="button" class="ghost xs" data-rq-retry="${esc(it.id)}">Coba Ulang</button>` : ''}
            ${it.status !== 'rendering' ? `<button type="button" class="ghost xs" data-rq-del="${esc(it.id)}">Hapus</button>` : ''}
          </div>
        </div>`).join('');

      box.querySelectorAll('[data-rq-retry]').forEach((b) => b.addEventListener('click', async () => {
        await api(`/render-queue/${b.dataset.rqRetry}/retry`, { method: 'POST' });
        toast('Item dijadwalkan ulang di Render Queue.');
        loadRenderQueue();
      }));
      box.querySelectorAll('[data-rq-del]').forEach((b) => b.addEventListener('click', async () => {
        await api(`/render-queue/${b.dataset.rqDel}`, { method: 'DELETE' });
        loadRenderQueue();
      }));
    } catch (e) {
      box.innerHTML = `<div class="hint">${esc(e.message)}</div>`;
    }
  }

  byId('rq-refresh')?.addEventListener('click', loadRenderQueue);

  // Hook into sidebar nav & editor tab switches
  document.querySelectorAll('.nav[data-view="assets"]').forEach((b) => b.addEventListener('click', loadAssetLibrary));
  document.querySelectorAll('.nav[data-view="queue"]').forEach((b) => b.addEventListener('click', loadRenderQueue));
  document.querySelectorAll('#ed-tabs button[data-edtab]').forEach((b) => {
    b.addEventListener('click', () => {
      if (b.dataset.edtab === 'studio' || b.dataset.edtab === 'speed' || b.dataset.edtab === 'caption') {
        loadClipExpansionState();
      }
    });
  });

  window.DEATH_EXPANSION = {
    loadClipExpansionState,
    loadAssetLibrary,
    loadRenderQueue,
    updateLiveFramePreview,
    collectDraftExpansion,
  };
})();
