(() => {
  const CSRF = window.__VPX109_CSRF__;
  let appState = null;
  let tables = [];
  let selectedSet = new Set();
  let activeFilter = 'all';
  let sortKey = 'name';
  let sortAsc = true;
  let pollTimer = null;
  let lastHtmlPath = '';
  let currentTab = 'migrate';
  let settingsDirty = false;
  let settingsSyncPromise = null;
  let appUpdateStatus = null;
  let updateModalBusy = false;
  let updateCheckSeq = 0;
  let lastUpdateCheckSilent = true;
  let dofStatus = null;
  let dofEditingKey = false;
  let dofBusy = false;
  let dofLastSilent = true;
  let vpxMediaStatus = null;
  let vpxMediaEditingKey = false;
  let vpxMediaBusy = false;
  let vpxMediaLastSilent = true;
  const SECTION1_PATH_KEYS = new Set([
    'dest_tables',
    'vpx109_exe',
    'source_popper_db',
    'source_popper_media',
    'central_rom_dir',
    'downloads_dir',
    'import_archive_dir',
    'dof_config_dir',
    'report',
  ]);

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtBytes(n) {
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = Number(n || 0);
    for (const u of units) {
      if (v < 1024 || u === 'TB') return u === 'B' ? `${Math.round(v)} B` : `${v.toFixed(1)} ${u}`;
      v /= 1024;
    }
    return `${n} B`;
  }

  async function api(url, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (opts.method && opts.method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      headers['X-CSRF-Token'] = CSRF;
    }
    const res = await fetch(url, Object.assign({}, opts, { headers }));
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  function showBanner(text, kind = 'info', extraHtml = '') {
    const el = document.getElementById('banner');
    el.className = `banner visible banner-${kind}`;
    el.innerHTML = `<span>${esc(text)}</span><span>${extraHtml}</span>`;
  }

  function hideBanner() {
    document.getElementById('banner').className = 'banner';
  }

  function getSettingPath(key) {
    const idMap = {
      dest_tables: 'path-dest_tables',
      vpx109_exe: 'path-vpx109_exe',
      source_popper_db: 'set-source_popper_db',
      popper_db: 'set-source_popper_db',
      source_popper_media: 'set-source_popper_media',
      popper_media: 'set-source_popper_media',
      central_rom_dir: 'path-central_rom_dir',
      downloads_dir: 'path-downloads_dir',
      import_archive_dir: 'path-import_archive_dir',
      dof_config_dir: 'path-dof_config_dir',
      report: 'path-report',
    };
    const mappedId = idMap[key];
    if (mappedId) {
      const el = document.getElementById(mappedId);
      if (el) return el.value.trim();
    }
    const dynEl = document.getElementById('path-' + key);
    if (dynEl) return dynEl.value.trim();
    const p = (appState && appState.paths) || {};
    return String(p[key] || '').trim();
  }

  function getEffectiveCentralRomDir() {
    return getSettingPath('central_rom_dir') || getSettingPath('source_roms');
  }

  function getEffectiveDownloadsDir() {
    return getSettingPath('downloads_dir') || String((appState && appState.default_downloads_dir) || '').trim();
  }

  function getEffectiveImportArchiveDir() {
    const explicit = getSettingPath('import_archive_dir');
    if (explicit) return explicit;
    const dl = getEffectiveDownloadsDir();
    if (!dl) return '';
    const sep = (dl.includes('\\') && !dl.includes('/')) ? '\\' : '/';
    return dl.replace(/[\\/]+$/, '') + sep + '_imported_archive';
  }

  function normalizeImportedFilesAction(raw) {
    const v = String(raw || '').trim().toLowerCase();
    return (v === 'archive' || v === 'delete' || v === 'keep') ? v : 'keep';
  }

  function getCabinetProfile() {
    const el = document.getElementById('set-cabinet_profile');
    if (el) return normalizeProfileJS(el.value);
    return normalizeProfileJS(appState && appState.options && appState.options.cabinet_profile);
  }

  function getPacKey() {
    const el = document.getElementById('opt-pac_key');
    return el ? el.value.trim() : '';
  }

  function updatePathStatusBadges(meta, paths) {
    if (meta) {
      for (const key of Object.keys(meta)) {
        if (key === 'vpx109_exe') continue;
        const m = meta[key];
        const el = document.getElementById('status-' + key);
        if (!el || !m) continue;
        const val = (paths && paths[key]) || '';
        const dotCls = m.exists ? 'dot-ok' : (val ? 'dot-miss' : '');
        const statusText = m.exists ? (m.summary || 'found') : (val ? 'not found' : 'not set');
        el.innerHTML = `<span class="dot ${dotCls}"></span>${esc(statusText)}`;
      }
    }
    const exeStatusEl = document.getElementById('status-vpx109_exe');
    if (exeStatusEl) {
      const configuredExe = String((paths && paths.vpx109_exe) || '').trim();
      const exeMeta = meta && meta.vpx109_exe;
      const detectedExe = String((appState && appState.vpx109_exe) || '').trim();
      const exeSource = String((appState && appState.vpx109_exe_source) || '').trim();
      if (configuredExe) {
        const exists = exeMeta
          ? Boolean(exeMeta.exists)
          : Boolean(detectedExe && detectedExe.toLowerCase() === configuredExe.toLowerCase());
        const dotCls = exists ? 'dot-ok' : (exeMeta ? 'dot-miss' : '');
        const statusText = exists ? ((exeMeta && exeMeta.summary) || 'found') : (exeMeta ? 'not found' : 'configured');
        exeStatusEl.innerHTML = `<span class="dot ${dotCls}"></span>${esc(statusText)}`;
        exeStatusEl.title = configuredExe;
      } else if (detectedExe) {
        const base = detectedExe.split(/[\\/]/).pop() || detectedExe;
        exeStatusEl.innerHTML = `<span class="dot dot-ok"></span>${esc('auto-detected: ' + base)}`;
        exeStatusEl.title = exeSource ? `${detectedExe} (${exeSource})` : detectedExe;
      } else {
        exeStatusEl.innerHTML = '<span class="dot dot-miss"></span>not found';
        exeStatusEl.title = 'VPX 10.9 executable not found automatically; set its path above.';
      }
    }
  }

  function applyPathsToSettingsUI(paths, meta) {
    const p = paths || {};
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.value = v || '';
    };
    setVal('path-dest_tables', p.dest_tables);
    setVal('path-vpx109_exe', p.vpx109_exe);
    setVal('set-source_popper_db', p.source_popper_db);
    setVal('set-source_popper_media', p.source_popper_media);
    setVal('path-central_rom_dir', p.central_rom_dir);
    setVal('path-downloads_dir', p.downloads_dir);
    setVal('path-import_archive_dir', p.import_archive_dir);
    setVal('path-dof_config_dir', p.dof_config_dir);
    setVal('path-report', p.report);
    const dlInp = document.getElementById('path-downloads_dir');
    if (dlInp) {
      dlInp.placeholder = (appState && appState.default_downloads_dir) || 'Downloads folder';
    }
    if (typeof updateInstallImportedActionHint === 'function') {
      updateInstallImportedActionHint();
    }
    renderPathFields(meta || (appState && appState.path_meta) || {}, p, true);
    updatePathStatusBadges(meta || (appState && appState.path_meta) || {}, p);
  }

  function renderPathFields(meta, paths) {
    const gridEl = document.getElementById('paths-grid');
    if (!gridEl) return;
    gridEl.innerHTML = '';
    const mMap = meta || {};
    const pMap = paths || {};
    for (const key of Object.keys(mMap)) {
      if (SECTION1_PATH_KEYS.has(key)) continue;
      const m = mMap[key];
      const dotCls = m.exists ? 'dot-ok' : (pMap[key] ? 'dot-miss' : '');
      const statusText = m.exists ? (m.summary || 'found') : (pMap[key] ? 'not found' : 'not set');
      const htmlField = `
        <div class="field">
          <label>
            <span>${esc(m.label)}</span>
            <span class="status-dot" id="status-${esc(key)}"><span class="dot ${dotCls}"></span>${esc(statusText)}</span>
          </label>
          <div class="input-row">
            <input id="path-${esc(key)}" type="text" value="${esc(pMap[key] || '')}" data-path-key="${esc(key)}">
            <button type="button" class="btn-sm browse-btn" data-browse="${esc(key)}" data-kind="${esc(m.kind)}">Browse&hellip;</button>
          </div>
        </div>`;
      gridEl.insertAdjacentHTML('beforeend', htmlField);
    }
    document.querySelectorAll('.browse-btn').forEach(btn => {
      btn.style.display = 'inline-block';
    });
    updatePathStatusBadges(mMap, pMap);
  }

  async function refreshPathStatuses() {
    try {
      const paths = collectPaths();
      const checked = await api('/api/check-paths', {
        method: 'POST',
        body: JSON.stringify({ paths }),
      });
      if (appState) {
        appState.path_meta = checked.path_meta || appState.path_meta;
        if ('vpx109_exe' in checked) appState.vpx109_exe = checked.vpx109_exe || '';
        if ('vpx109_exe_source' in checked) appState.vpx109_exe_source = checked.vpx109_exe_source || '';
      }
      updatePathStatusBadges(checked.path_meta || {}, paths);
    } catch (_e) {}
  }

  function collectPaths() {
    const out = {
      dest_tables: getSettingPath('dest_tables'),
      vpx109_exe: getSettingPath('vpx109_exe'),
      source_popper_db: getSettingPath('source_popper_db'),
      source_popper_media: getSettingPath('source_popper_media'),
      central_rom_dir: getSettingPath('central_rom_dir'),
      downloads_dir: getSettingPath('downloads_dir'),
      import_archive_dir: getSettingPath('import_archive_dir'),
      dof_config_dir: getSettingPath('dof_config_dir'),
      report: getSettingPath('report'),
    };
    document.querySelectorAll('#paths-grid input[data-path-key]').forEach(inp => {
      out[inp.dataset.pathKey] = inp.value.trim();
    });
    return out;
  }

  function refreshTabSummaries() {
    const srcTables = getSettingPath('source_tables');
    const destTables = getSettingPath('dest_tables');
    const popDb = getSettingPath('source_popper_db');
    const dlDir = getEffectiveDownloadsDir();

    const setCode = (id, val, emptyTxt) => {
      const el = document.getElementById(id);
      if (el) el.textContent = val || emptyTxt || 'not set';
    };
    setCode('mig-sum-src', srcTables, 'not set');
    setCode('mig-sum-dest', destTables, 'not set');
    setCode('mig-sum-popdb', popDb, 'none');
    setCode('inst-sum-dest', destTables, 'not set');
    setCode('inst-sum-downloads', dlDir, 'not set');

    const mTarget = document.getElementById('m109-target-summary');
    if (mTarget) {
      const popNote = popDb ? ` &middot; Popper DB: <code>${esc(popDb)}</code>` : '';
      mTarget.innerHTML = `Target: <code>${esc(destTables || 'not configured (set in Settings)')}</code>${popNote}`;
    }

    const migDefEl = document.getElementById('mig-defaults-summary-text');
    if (migDefEl) {
      const prof = getCabinetProfile();
      const profLbl = prof === 'desktop' ? '1-Screen Desktop' : '3-Screen Cabinet';
      const pupOff = Boolean((document.getElementById('opt-pup_off_fallback') || {}).checked);
      const pupOffLbl = prof === 'desktop' ? 'Skipped (Desktop)' : (pupOff ? 'On' : 'Off');
      const dmdBg = ((document.getElementById('opt-default_dmd_bg') || {}).value || '').trim();
      const noDmdBg = ((document.getElementById('opt-default_nodmd_bg') || {}).value || '').trim();
      const nd = (typeof m109LastData !== 'undefined' && m109LastData && m109LastData.nixie_defaults) || (appState && appState.nixie_defaults) || {};
      const hasDmdDef = Boolean(dmdBg || nd.has_dmd_default);
      const hasNoDmdDef = Boolean(noDmdBg || nd.has_nodmd_default);
      const defParts = [];
      if (hasDmdDef) defParts.push('With-DMD');
      if (hasNoDmdDef) defParts.push('No-DMD');
      const defLbl = defParts.length ? defParts.join(' + ') : 'None';
      const dmdOrig = ((document.getElementById('opt-dmd_origin') || {}).value || '').trim() || 'Auto';
      const titleSortMap = { preserve: 'Preserve', library: 'Library', strict: 'Strict A\u2013Z' };
      const titleLbl = titleSortMap[getTitleSortStyle()] || 'Preserve';
      const hasPac = Boolean((appState && appState.has_pac_key) || getPacKey());
      const pacLbl = hasPac ? `Ready${appState && appState.pac_key_source ? ` (${appState.pac_key_source})` : ''}` : 'Not set';
      const hlMedia = Boolean((document.getElementById('opt-hardlink_media') || {}).checked);
      migDefEl.innerHTML =
        `<strong>Profile:</strong> ${esc(profLbl)} &middot; ` +
        `<strong>PuP-Off Fallback:</strong> ${esc(pupOffLbl)} &middot; ` +
        `<strong>Defaults:</strong> ${esc(defLbl)} &middot; ` +
        `<strong>DMD Origin:</strong> <code>${esc(dmdOrig)}</code> &middot; ` +
        `<strong>Sort Order:</strong> ${esc(titleLbl)} &middot; ` +
        `<strong>PAC Key:</strong> ${esc(pacLbl)}` +
        (hlMedia ? ' &middot; <strong>Hardlink media</strong>' : '');
    }
    if (typeof syncInstallPopperToggle === 'function') {
      syncInstallPopperToggle();
    }
  }

  function markSettingsDirty(dirty = true) {
    settingsDirty = Boolean(dirty);
    const stEl = document.getElementById('settings-save-status');
    const tabBadge = document.getElementById('tab-settings-badge');
    const cfgExists = Boolean(appState && appState.config_exists);
    if (stEl) {
      if (settingsDirty) {
        stEl.className = 'badge b-warn';
        stEl.textContent = 'Unsaved changes';
      } else if (cfgExists) {
        stEl.className = 'badge b-ok';
        stEl.textContent = 'Saved';
      } else {
        stEl.className = 'badge b-empty';
        stEl.textContent = 'Not saved yet';
      }
    }
    if (tabBadge) {
      if (settingsDirty) {
        tabBadge.style.display = 'inline-block';
        tabBadge.className = 'tab-lock-hint is-unsaved';
        tabBadge.textContent = 'unsaved';
      } else if (appState && !cfgExists) {
        tabBadge.style.display = 'inline-block';
        tabBadge.className = 'tab-lock-hint';
        tabBadge.textContent = 'setup';
      } else {
        tabBadge.style.display = 'none';
      }
    }
    refreshTabSummaries();
  }

  function renderMediaHardlinkIssue(stateData) {
    const el = document.getElementById('settings-hardlink-media-issue');
    if (!el) return;
    const issue = (stateData && 'media_hardlink_issue' in stateData)
      ? stateData.media_hardlink_issue
      : (appState && appState.media_hardlink_issue);
    if (issue) {
      el.textContent = String(issue);
      el.style.display = '';
    } else {
      el.textContent = '';
      el.style.display = 'none';
    }
  }

  function syncSettingsToServer(opts) {
    const force = Boolean(opts && opts.force);
    const pacKey = getPacKey();
    if (!force && !settingsDirty && !pacKey) {
      return settingsSyncPromise || Promise.resolve(appState);
    }
    const payload = {
      paths: collectPaths(),
      options: collectOptions(),
    };
    if (pacKey) payload.pac_key = pacKey;
    const p = api('/api/settings/update', {
      method: 'POST',
      body: JSON.stringify(payload),
    }).then((res) => {
      if (res && typeof res === 'object') {
        appState = Object.assign(appState || {}, res);
        if (pacKey) {
          const pkEl = document.getElementById('opt-pac_key');
          if (pkEl) pkEl.value = '';
          renderPacKeyBadge(res.has_pac_key !== undefined ? res.has_pac_key : true, res.pac_key_source || 'session');
        }
        if ('nixie_defaults' in res) {
          renderSettingsDefaultsStatus(res);
        }
        if ('vpx109_exe' in res || 'path_meta' in res) {
          updatePathStatusBadges(appState.path_meta || {}, appState.paths || collectPaths());
        }
        renderMediaHardlinkIssue(res);
        refreshTabSummaries();
      }
      return res;
    }).catch(() => null).finally(() => {
      if (settingsSyncPromise === p) settingsSyncPromise = null;
    });
    settingsSyncPromise = p;
    return p;
  }

  function normalizeFulldmdModeJS(raw, genNix) {
    const v = String(raw == null ? '' : raw).trim().toLowerCase();
    if (!v) return genNix ? 'nix' : 'pup-video';
    if (v === 'none' || v === 'off' || v === 'false' || v === '0') return 'none';
    if (v === 'nix' || v === 'static' || v === 'png') return 'nix';
    if (v === 'pup-video' || v === 'pup_video' || v === 'pup' || v === 'video' || v === 'animated') return 'pup-video';
    return genNix ? 'nix' : 'pup-video';
  }

  function normalizeProfileJS(raw) {
    const v = String(raw || '').trim().toLowerCase();
    return (v === 'desktop' || v === '1-screen' || v === '1screen' || v === 'dt') ? 'desktop' : '3-screen';
  }

  function collectOptions() {
    const modeRadio = document.querySelector('input[name="mode"]:checked');
    const cabinetProfile = getCabinetProfile();
    const fulldmdRadio = document.querySelector('input[name="fulldmd_mode"]:checked');
    const fulldmdMode = fulldmdRadio ? fulldmdRadio.value : 'pup-video';
    const selParked = (document.getElementById('opt-parked_b2s') || {}).value || 'auto';
    const parked = (selParked === 'auto' || selParked === 'none')
      ? selParked
      : ((document.getElementById('opt-parked_b2s_custom') || {}).value.trim() || '.BG,.directb2s.bak');
    return {
      mode: modeRadio ? modeRadio.value : 'copy',
      cabinet_profile: cabinetProfile,
      fulldmd_mode: fulldmdMode,
      copy_media: Boolean((document.getElementById('opt-copy_media') || {}).checked),
      update_media: Boolean((document.getElementById('opt-update_media') || {}).checked),
      skip_menu_media: Boolean((document.getElementById('opt-skip_menu_media') || {}).checked),
      recursive: Boolean((document.getElementById('opt-recursive') || {}).checked),
      include_tests: Boolean((document.getElementById('opt-include_tests') || {}).checked),
      split_parents: Boolean((document.getElementById('opt-split_parents') || {}).checked),
      empty_vpreg: Boolean((document.getElementById('opt-empty_vpreg') || {}).checked),
      migrate_dmd_positions: Boolean((document.getElementById('opt-migrate_dmd_positions') || {}).checked),
      force_dmd_ini: Boolean((document.getElementById('opt-force_dmd_ini') || {}).checked),
      pup_off_fallback: Boolean((document.getElementById('opt-pup_off_fallback') || {}).checked),
      save_vni_key: Boolean((document.getElementById('opt-save_vni_key') || {}).checked),
      remove_pac: Boolean((document.getElementById('opt-remove_pac') || {}).checked ?? true),
      hardlink_media: Boolean((document.getElementById('opt-hardlink_media') || {}).checked),
      default_dmd_bg: ((document.getElementById('opt-default_dmd_bg') || {}).value || '').trim(),
      default_nodmd_bg: ((document.getElementById('opt-default_nodmd_bg') || {}).value || '').trim(),
      default_dmd_rect: (appState && appState.options && appState.options.default_dmd_rect) || '',
      nixie_layout_folder: (appState && appState.options && appState.options.nixie_layout_folder) || '',
      generate_nix: fulldmdMode === 'nix',
      dmd_origin: ((document.getElementById('opt-dmd_origin') || {}).value || '').trim(),
      parked_b2s: parked,
      title_sort_style: getTitleSortStyle(),
      library_sort_tables: getTitleSortStyle() === 'library',
      html_report: Boolean((document.getElementById('opt-html_report') || {}).checked ?? true),
      vps_sync_fields: getSettingsVpsSyncFields(),
      vps_fill_blank_only: Boolean((document.getElementById('opt-vps_fill_blank_only') || {}).checked),
      imported_files_action: normalizeImportedFilesAction((document.getElementById('opt-imported_files_action') || {}).value),
      update_include_prereleases: Boolean((document.getElementById('opt-update_include_prereleases') || {}).checked),
      check_updates_on_startup: Boolean((document.getElementById('opt-check_updates_on_startup') || {}).checked),
      save_dof_api_key: Boolean((document.getElementById('opt-save_dof_api_key') || {}).checked),
      dof_sync_secondary: Boolean((document.getElementById('opt-dof_sync_secondary') || {}).checked ?? true),
      check_dof_updates_on_startup: Boolean((document.getElementById('opt-check_dof_updates_on_startup') || {}).checked ?? true),
      save_vpxmedia_api_key: Boolean((document.getElementById('opt-save_vpxmedia_api_key') || {}).checked),
      vpxmedia_mirror_popper: Boolean((document.getElementById('opt-vpxmedia_mirror_popper') || {}).checked ?? true),
      vpxmedia_convert_for_popper: Boolean((document.getElementById('opt-vpxmedia_convert_for_popper') || {}).checked ?? true),
    };
  }

  function applyOptionsToUI(opts) {
    const o = opts || {};
    const mode = o.mode || 'copy';
    document.querySelectorAll('input[name="mode"]').forEach(r => {
      r.checked = r.value === mode;
      r.closest('.mode-card')?.classList.toggle('active', r.checked);
    });
    const prof = normalizeProfileJS(o.cabinet_profile);
    const profSel = document.getElementById('set-cabinet_profile');
    if (profSel) profSel.value = prof;
    const fulldmdMode = normalizeFulldmdModeJS(o.fulldmd_mode, Boolean(o.generate_nix));
    document.querySelectorAll('input[name="fulldmd_mode"]').forEach(r => {
      r.checked = r.value === fulldmdMode;
      const card = r.closest('.mode-card');
      if (card) card.classList.toggle('active', r.checked);
    });
    for (const k of ['copy_media', 'update_media', 'skip_menu_media', 'recursive', 'include_tests', 'split_parents', 'empty_vpreg', 'migrate_dmd_positions', 'force_dmd_ini', 'pup_off_fallback', 'save_vni_key', 'remove_pac', 'hardlink_media', 'html_report', 'update_include_prereleases', 'check_updates_on_startup', 'save_dof_api_key', 'dof_sync_secondary', 'check_dof_updates_on_startup', 'save_vpxmedia_api_key', 'vpxmedia_mirror_popper', 'vpxmedia_convert_for_popper']) {
      const el = document.getElementById('opt-' + k);
      if (el) {
        if (k === 'update_include_prereleases' && !(k in o) && ('update_stable_only' in o)) {
          el.checked = !Boolean(o.update_stable_only);
        } else {
          el.checked = (k in o) ? Boolean(o[k]) : el.defaultChecked;
        }
      }
    }
    const defDmd = document.getElementById('opt-default_dmd_bg');
    const defNo = document.getElementById('opt-default_nodmd_bg');
    if (defDmd) defDmd.value = String(o.default_dmd_bg || '');
    if (defNo) defNo.value = String(o.default_nodmd_bg || '');
    if (typeof refreshDefaultBgPreviews === 'function') refreshDefaultBgPreviews();
    const dmdOrigEl = document.getElementById('opt-dmd_origin');
    if (dmdOrigEl) dmdOrigEl.value = String(o.dmd_origin || '');
    const parked = String(o.parked_b2s || 'auto');
    const sel = document.getElementById('opt-parked_b2s');
    const custom = document.getElementById('opt-parked_b2s_custom');
    if (sel && custom) {
      if (parked === 'auto' || parked === 'none') {
        sel.value = parked;
        custom.style.display = 'none';
      } else {
        sel.value = '.BG,.directb2s.bak';
        custom.value = parked;
        custom.style.display = 'inline-block';
      }
    }
    const advEl = document.getElementById('adv-scan-opts');
    if (advEl && (o.recursive || o.include_tests || o.split_parents === false || o.empty_vpreg || o.html_report === false || parked !== 'auto')) {
      advEl.open = true;
    }
    const effSort = (o.title_sort_style && o.title_sort_style !== 'preserve')
      ? o.title_sort_style
      : (o.library_sort_tables ? 'library' : 'preserve');
    syncTitleSortStyle(effSort);
    const syncFields = ('vps_sync_fields' in o) ? normalizeVpsSyncFields(o.vps_sync_fields) : [...VPS_META_DEFAULT_KEYS];
    const fillBlank = ('vps_fill_blank_only' in o) ? Boolean(o.vps_fill_blank_only) : false;
    setSettingsVpsSyncFields(syncFields, fillBlank);
    const impAct = normalizeImportedFilesAction(o.imported_files_action);
    const impActEl = document.getElementById('opt-imported_files_action');
    if (impActEl) impActEl.value = impAct;
    if (typeof instState !== 'undefined' && !instState.imported_action_override) {
      const instImpEl = document.getElementById('inst-imported-action');
      if (instImpEl) instImpEl.value = impAct;
      if (typeof updateInstallImportedActionHint === 'function') {
        updateInstallImportedActionHint();
      }
    }
    syncDependentScanOptions();
    renderMediaHardlinkIssue(appState);
    refreshTabSummaries();
  }

  let fsCtx = { targetKey: '', kind: 'dir', current: '', parent: '', selectedPath: '' };

  function getTargetInput(targetKey) {
    if (targetKey === 'scan_root' || targetKey === 'scan-root-input') return document.getElementById('scan-root-input');
    if (targetKey === 'config_path' || targetKey === 'cfg-path') return document.getElementById('cfg-path');
    if (targetKey === 'source_popper_db' || targetKey === 'set-source_popper_db') return document.getElementById('set-source_popper_db');
    if (targetKey === 'source_popper_media' || targetKey === 'set-source_popper_media') return document.getElementById('set-source_popper_media');
    return document.getElementById('path-' + targetKey) || document.getElementById(targetKey);
  }

  async function loadFsDir(pathStr) {
    try {
      const data = await api('/api/fs-list', {
        method: 'POST',
        body: JSON.stringify({ path: pathStr, kind: fsCtx.kind }),
      });
      fsCtx.current = data.current || '';
      fsCtx.parent = data.parent || '';
      fsCtx.selectedPath = fsCtx.kind === 'dir' ? fsCtx.current : '';
      document.getElementById('fs-path-input').value = fsCtx.current;
      document.getElementById('fs-note').textContent = data.note || (fsCtx.kind === 'file' ? 'Click a file to select it (or double-click to confirm).' : '');
      document.getElementById('btn-fs-up').disabled = !fsCtx.parent && !fsCtx.current;

      const rootsEl = document.getElementById('fs-roots');
      const extraRoots = [];
      const addQuick = (lbl, val) => {
        const v = (val || '').trim();
        if (v && !extraRoots.some(x => x.path === v) && !(data.roots || []).some(x => x.path === v)) {
          extraRoots.push({ label: lbl, path: v });
        }
      };
      addQuick('Scan Root', (document.getElementById('scan-root-input') || {}).value);
      addQuick('VPX 10.9', getSettingPath('dest_tables'));
      addQuick('VPX Root', getSettingPath('source_vpx'));
      addQuick('VPinMAME', getSettingPath('source_vpinmame'));
      const allRoots = [...extraRoots, ...(data.roots || [])];
      rootsEl.innerHTML = allRoots.map(r =>
        `<button type="button" class="btn-sm" data-root="${esc(r.path)}">${esc(r.label)}</button>`
      ).join('');
      rootsEl.querySelectorAll('button').forEach(b => b.onclick = () => loadFsDir(b.dataset.root));

      const listEl = document.getElementById('fs-list');
      const entries = data.entries || [];
      if (!entries.length) {
        listEl.innerHTML = '<div class="fs-item muted">(empty folder)</div>';
      } else {
        listEl.innerHTML = entries.map(e => {
          const icon = e.is_dir ? '&#x1F4C1;' : '&#x1F4C4;';
          const sz = e.size ? `<span class="muted" style="font-size:11px;">${esc(e.size)}</span>` : '';
          return `<div class="fs-item" data-path="${esc(e.path)}" data-dir="${e.is_dir ? '1' : '0'}"><span>${icon} ${esc(e.name)}</span>${sz}</div>`;
        }).join('');
        listEl.querySelectorAll('.fs-item').forEach(row => {
          row.onclick = () => {
            const isDir = row.dataset.dir === '1';
            if (isDir) {
              loadFsDir(row.dataset.path);
            } else {
              listEl.querySelectorAll('.fs-item').forEach(x => x.classList.remove('selected'));
              row.classList.add('selected');
              fsCtx.selectedPath = row.dataset.path;
              document.getElementById('fs-path-input').value = row.dataset.path;
            }
          };
          row.ondblclick = () => {
            if (row.dataset.dir !== '1') {
              fsCtx.selectedPath = row.dataset.path;
              commitFsSelection();
            }
          };
        });
      }
    } catch (err) {
      document.getElementById('fs-note').textContent = err.message;
    }
  }

  function resolveInitialBrowsePath(targetKey) {
    const readVal = (k) => {
      const el = getTargetInput(k);
      return el ? el.value.trim() : '';
    };
    const direct = readVal(targetKey);
    if (direct) return direct;
    const vpmKeys = ['source_roms', 'source_nvram', 'source_cfg', 'source_altsound', 'source_altcolor', 'source_samples', 'source_vpmalias', 'central_rom_dir', 'path-central_rom_dir'];
    const vpxKeys = ['source_tables', 'source_music', 'source_user', 'source_scripts', 'source_pov', 'source_vpinmame'];
    const popperKeys = ['source_popper_db', 'set-source_popper_db', 'source_popper_media', 'set-source_popper_media', 'source_pupvideos'];
    let fallbacks = ['scan_root', 'source_vpx', 'dest_tables'];
    if (vpmKeys.includes(targetKey)) {
      fallbacks = ['source_roms', 'source_vpinmame', 'source_vpx', 'scan_root'];
    } else if (vpxKeys.includes(targetKey)) {
      fallbacks = ['source_vpx', 'scan_root'];
    } else if (popperKeys.includes(targetKey)) {
      fallbacks = ['source_popper_db', 'source_pupvideos', 'source_popper_media', 'scan_root', 'source_vpx'];
    } else if (targetKey === 'install_add_file' || targetKey === 'install_base_vpx') {
      fallbacks = ['path-downloads_dir', 'path-dest_tables', 'scan_root', 'source_vpx'];
    } else if (targetKey.includes('default_')) {
      fallbacks = ['path-dest_tables', 'source_popper_media', 'scan_root', 'source_vpx'];
    } else if (targetKey === 'path-downloads_dir') {
      const defDl = String((appState && appState.default_downloads_dir) || '').trim();
      if (defDl) return defDl;
      fallbacks = ['path-dest_tables', 'scan_root'];
    } else if (targetKey === 'path-import_archive_dir' || targetKey === 'import_archive_dir') {
      const effDl = getEffectiveDownloadsDir();
      if (effDl) return effDl;
      fallbacks = ['path-downloads_dir', 'path-dest_tables', 'scan_root'];
    } else if (targetKey === 'path-vpx109_exe' || targetKey === 'vpx109_exe') {
      fallbacks = ['path-dest_tables', 'scan_root', 'source_vpx'];
    } else if (targetKey === 'path-dof_config_dir' || targetKey === 'dof_config_dir') {
      fallbacks = ['path-dest_tables', 'scan_root', 'source_vpx'];
    }
    for (const k of fallbacks) {
      const v = readVal(k);
      if (v) return v;
    }
    return '';
  }

  function openFsBrowser(targetKey, kind) {
    const initial = resolveInitialBrowsePath(targetKey);
    fsCtx = { targetKey, kind, current: initial, parent: '', selectedPath: initial };
    let title = kind === 'file' ? 'Select File on Cabinet' : 'Select Folder on Cabinet';
    let selLabel = kind === 'file' ? 'Select File' : 'Select This Folder';
    if (targetKey === 'install_add_file') {
      title = 'Add Local File or Archive to Install';
      selLabel = 'Add Selected File';
    } else if (targetKey === 'install_base_vpx') {
      title = 'Select Base .vpx File for VPU Patch';
      selLabel = 'Select Base .vpx';
    }
    document.getElementById('fs-title').textContent = title;
    document.getElementById('btn-fs-select').textContent = selLabel;
    document.getElementById('fs-modal').classList.add('open');
    loadFsDir(initial);
  }

  function commitFsSelection() {
    const typed = document.getElementById('fs-path-input').value.trim();
    if (fsCtx.kind === 'file' && (!typed || (typed === fsCtx.current && !fsCtx.selectedPath))) {
      document.getElementById('fs-note').textContent = 'Please click a file from the list (or double-click it) before clicking Select File.';
      return;
    }
    const chosen = (fsCtx.kind === 'file'
      ? ((typed && typed !== fsCtx.current) ? typed : fsCtx.selectedPath)
      : (typed || fsCtx.selectedPath || fsCtx.current));
    if (fsCtx.targetKey === 'install_add_file') {
      document.getElementById('fs-modal').classList.remove('open');
      if (chosen && typeof addInstallFiles === 'function') {
        addInstallFiles([chosen]);
      }
      return;
    }
    if (fsCtx.targetKey === 'install_base_vpx') {
      document.getElementById('fs-modal').classList.remove('open');
      if (chosen && typeof setInstallBaseVpx === 'function') {
        setInstallBaseVpx(chosen);
      }
      return;
    }
    const inputEl = getTargetInput(fsCtx.targetKey);
    if (chosen && inputEl) {
      inputEl.value = chosen;
      inputEl.dispatchEvent(new Event('change', { bubbles: true }));
      if (inputEl.closest && inputEl.closest('#tab-settings') && fsCtx.targetKey !== 'cfg-path' && fsCtx.targetKey !== 'config_path' && fsCtx.targetKey !== 'scan-root-input' && fsCtx.targetKey !== 'scan_root') {
        refreshPathStatuses();
      }
    }
    document.getElementById('fs-modal').classList.remove('open');
  }

  let scanLocked = false;

  function syncDependentScanOptions() {
    const copyMediaEl = document.getElementById('opt-copy_media');
    const copyMedia = copyMediaEl ? copyMediaEl.checked : true;
    const skipMenu = document.getElementById('opt-skip_menu_media');
    const lblSkip = document.getElementById('lbl-skip_menu_media');
    if (skipMenu) skipMenu.disabled = scanLocked || !copyMedia;
    if (lblSkip) lblSkip.classList.toggle('disabled', scanLocked || !copyMedia);
    const updMedia = document.getElementById('opt-update_media');
    const lblUpd = document.getElementById('lbl-update_media');
    if (updMedia) updMedia.disabled = scanLocked;
    if (lblUpd) lblUpd.classList.toggle('disabled', scanLocked);

    const prof = getCabinetProfile();
    const isDesktop = prof === 'desktop';
    const dtNote = document.getElementById('desktop-display-note');
    const fdControls = document.getElementById('fulldmd-3screen-controls');
    if (dtNote) dtNote.style.display = isDesktop ? 'block' : 'none';
    if (fdControls) fdControls.style.display = isDesktop ? 'none' : '';

    document.querySelectorAll('input[name="fulldmd_mode"]').forEach(r => {
      r.disabled = scanLocked || isDesktop;
      const card = r.closest('.mode-card');
      if (card) card.classList.toggle('active', r.checked);
    });

    const chkForce = document.getElementById('opt-force_dmd_ini');
    const lblForce = document.getElementById('lbl-force_dmd_ini');
    if (chkForce) chkForce.disabled = scanLocked;
    if (lblForce) lblForce.classList.toggle('disabled', scanLocked);

    document.querySelectorAll('#scan-panel .opt-card').forEach(card => {
      const inp = card.querySelector('input');
      if (inp) card.classList.toggle('disabled', inp.disabled);
    });
  }

  function setScanLocked(locked) {
    scanLocked = Boolean(locked);
    const scanPanel = document.getElementById('scan-panel');
    if (scanPanel) {
      scanPanel.classList.toggle('is-locked', scanLocked);
      scanPanel.querySelectorAll('.lockable input, .lockable select, .lockable button').forEach(el => {
        if (!el.hasAttribute('data-goto-settings')) el.disabled = scanLocked;
      });
    }
    const scanBadge = document.getElementById('scan-locked-badge');
    const unlockBtn = document.getElementById('btn-unlock-scan');
    if (scanBadge) scanBadge.style.display = scanLocked ? 'inline-block' : 'none';
    if (unlockBtn) unlockBtn.style.display = scanLocked ? 'inline-block' : 'none';
    const loadBtn = document.getElementById('btn-load-cfg');
    if (loadBtn) loadBtn.disabled = scanLocked;
    syncDependentScanOptions();
  }

  function setBusy(busy) {
    if (busy) {
      document.querySelectorAll('#scan-panel input, #scan-panel select, #scan-panel button').forEach(el => {
        if (el.id !== 'btn-cancel' && !el.hasAttribute('data-goto-settings')) el.disabled = true;
      });
      for (const id of ['btn-load-cfg', 'btn-execute', 'btn-export']) {
        const el = document.getElementById(id);
        if (el) el.disabled = true;
      }
      document.querySelectorAll('input[name="mode"], input[name="fulldmd_mode"]').forEach(r => r.disabled = true);
    } else {
      document.querySelectorAll('#scan-panel button').forEach(el => el.disabled = false);
      setScanLocked(tables.length > 0);
      const modeRaw = (appState && appState.scan_summary && appState.scan_summary.mode_label || 'copy').toLowerCase();
      const hlBlocked = modeRaw === 'hardlink' && Boolean(appState && appState.scan_summary && appState.scan_summary.hardlink_issue);
      for (const id of ['btn-execute', 'btn-export']) {
        const el = document.getElementById(id);
        if (el) el.disabled = (id === 'btn-execute' && (selectedSet.size === 0 || hlBlocked));
      }
      document.querySelectorAll('input[name="mode"]').forEach(r => r.disabled = false);
    }
    const cancelBtn = document.getElementById('btn-cancel');
    if (cancelBtn) cancelBtn.style.display = busy ? 'inline-block' : 'none';
  }

  function syncFooterDock() {
    const dock = document.getElementById('footer-dock');
    const prog = document.getElementById('progress-wrap');
    const bar = document.getElementById('exec-bar');
    if (!dock) return;
    const show = prog.classList.contains('visible') || (bar && bar.style.display !== 'none');
    dock.classList.toggle('visible', show);
  }

  function updateProgressUI(job) {
    const wrap = document.getElementById('progress-wrap');
    const mWrap = document.getElementById('m109-progress-wrap');
    const mBtn = document.getElementById('btn-m109-scan');
    const mRescanBtn = document.getElementById('btn-m109-rescan');
    const mRescanToggle = document.getElementById('btn-m109-rescan-toggle');
    const mFullBtn = document.getElementById('btn-m109-full-rescan');
    const mCancel = document.getElementById('btn-m109-cancel');
    const msWrap = document.getElementById('msync-progress-wrap');
    const msScanBtn = document.getElementById('btn-msync-scan');
    const msCancel = document.getElementById('btn-msync-cancel');
    if (!job || job.status === 'idle') {
      wrap.classList.remove('visible');
      if (mWrap) mWrap.classList.remove('visible');
      if (mBtn) { mBtn.disabled = false; mBtn.textContent = 'Scan 10.9 Tables'; }
      if (mRescanBtn) { mRescanBtn.disabled = false; mRescanBtn.textContent = 'Rescan'; }
      if (mRescanToggle) mRescanToggle.disabled = false;
      if (mFullBtn) { mFullBtn.disabled = false; mFullBtn.innerHTML = 'Full Rescan <span class="muted">(ignore cache)</span>'; }
      if (mCancel) mCancel.style.display = 'none';
      if (msWrap) msWrap.classList.remove('visible');
      if (msScanBtn) { msScanBtn.disabled = false; msScanBtn.textContent = 'Scan Media'; }
      if (msCancel) { msCancel.style.display = 'none'; msCancel.disabled = false; }
      setBusy(false);
      syncFooterDock();
      return;
    }
    const running = job.status === 'running';
    const total = Number(job.total || 0);
    const cur = Number(job.current || 0);
    const pct = total > 0 ? Math.min(100, Math.round((cur / total) * 100)) : (running ? 15 : 100);
    if (job.kind === 'manage109_scan' && mWrap) {
      wrap.classList.remove('visible');
      if (msWrap) msWrap.classList.remove('visible');
      if (msScanBtn) { msScanBtn.disabled = false; msScanBtn.textContent = 'Scan Media'; }
      if (msCancel) { msCancel.style.display = 'none'; msCancel.disabled = false; }
      mWrap.classList.add('visible');
      document.getElementById('m109-progress-fill').style.width = pct + '%';
      document.getElementById('m109-progress-msg').textContent = job.message || '';
      document.getElementById('m109-progress-count').textContent = total > 0 ? `${cur} / ${total} (${pct}%)` : '';
      document.getElementById('m109-progress-item').textContent = job.current_item || '';
      if (mBtn) {
        mBtn.disabled = running;
        mBtn.textContent = running ? 'Scanning...' : 'Scan 10.9 Tables';
      }
      if (mRescanBtn) {
        mRescanBtn.disabled = running;
        mRescanBtn.textContent = running ? 'Scanning...' : 'Rescan';
      }
      if (mRescanToggle) mRescanToggle.disabled = running;
      if (mFullBtn) {
        mFullBtn.disabled = running;
        mFullBtn.innerHTML = running ? 'Full Rescan... <span class="muted">(ignore cache)</span>' : 'Full Rescan <span class="muted">(ignore cache)</span>';
      }
      if (mCancel) mCancel.style.display = running ? 'inline-block' : 'none';
      setBusy(running);
      syncFooterDock();
      return;
    }
    if (job.kind === 'media_sync_scan' && msWrap) {
      wrap.classList.remove('visible');
      if (mWrap) mWrap.classList.remove('visible');
      if (mBtn) { mBtn.disabled = false; mBtn.textContent = 'Scan 10.9 Tables'; }
      if (mRescanBtn) { mRescanBtn.disabled = false; mRescanBtn.textContent = 'Rescan'; }
      if (mRescanToggle) mRescanToggle.disabled = false;
      if (mFullBtn) { mFullBtn.disabled = false; mFullBtn.innerHTML = 'Full Rescan <span class="muted">(ignore cache)</span>'; }
      if (mCancel) mCancel.style.display = 'none';
      msWrap.classList.add('visible');
      const msFill = document.getElementById('msync-progress-fill');
      const msMsg = document.getElementById('msync-progress-msg');
      const msCount = document.getElementById('msync-progress-count');
      const msItem = document.getElementById('msync-progress-item');
      if (msFill) msFill.style.width = pct + '%';
      if (msMsg) msMsg.textContent = job.message || 'Scanning Popper & VPX 10.9 media...';
      if (msCount) msCount.textContent = total > 0 ? `${cur} / ${total} (${pct}%)` : '';
      if (msItem) msItem.textContent = job.current_item || '';
      if (msScanBtn) {
        msScanBtn.disabled = running;
        msScanBtn.textContent = running ? 'Scanning...' : 'Scan Media';
      }
      if (msCancel) {
        msCancel.style.display = running ? 'inline-block' : 'none';
        if (running) msCancel.disabled = false;
      }
      setBusy(running);
      syncFooterDock();
      return;
    }
    if (mWrap) mWrap.classList.remove('visible');
    if (mBtn) { mBtn.disabled = running; mBtn.textContent = 'Scan 10.9 Tables'; }
    if (mRescanBtn) { mRescanBtn.disabled = running; mRescanBtn.textContent = 'Rescan'; }
    if (mRescanToggle) mRescanToggle.disabled = running;
    if (mFullBtn) { mFullBtn.disabled = running; mFullBtn.innerHTML = 'Full Rescan <span class="muted">(ignore cache)</span>'; }
    if (mCancel) mCancel.style.display = 'none';
    if (msWrap) msWrap.classList.remove('visible');
    if (msScanBtn) { msScanBtn.disabled = running; msScanBtn.textContent = 'Scan Media'; }
    if (msCancel) { msCancel.style.display = 'none'; msCancel.disabled = false; }
    wrap.classList.add('visible');
    setBusy(running);
    document.getElementById('progress-fill').style.width = pct + '%';
    document.getElementById('progress-msg').textContent = job.message || '';
    document.getElementById('progress-count').textContent = total > 0 ? `${cur} / ${total} (${pct}%)` : '';
    document.getElementById('progress-item').textContent = job.current_item || '';
    syncFooterDock();
  }

  function renderVpx109IniCheck(chk) {
    const box = document.getElementById('vpx109-ini-box');
    const badge = document.getElementById('vpx109-ini-badge');
    const pathEl = document.getElementById('vpx109-ini-path');
    const statusEl = document.getElementById('vpx109-ini-status');
    const listEl = document.getElementById('vpx109-ini-fixes');
    const btnApply = document.getElementById('btn-apply-vpx109-ini');
    if (!box) return;
    if (!chk) {
      box.style.display = 'none';
      return;
    }
    box.style.display = 'block';
    pathEl.value = chk.ini_path || '';
    if (!chk.exists) {
      badge.className = 'badge b-shared';
      badge.textContent = chk.off_cabinet ? 'Not verified (backup / off-cabinet)' : 'Not found';
      box.open = true;
      if (chk.off_cabinet) {
        statusEl.innerHTML = '<strong>Warning:</strong> Scanning a backup drive or running off-cabinet &mdash; cannot verify your cabinet&#39;s <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code>. Install and launch VPX 10.9 once on your cabinet and run the migrator there (or enter a copied <code>VPinballX.ini</code> path above and click <strong>Re-check</strong>).';
      } else {
        statusEl.innerHTML = '<strong>Recommended:</strong> <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> was not found. Install and launch VPX 10.9 once before migrating so it creates <code>VPinballX.ini</code> with your cabinet monitors, then click <strong>Re-check</strong> (or enter a custom <code>-PrefPath</code> path above).';
      }
      listEl.innerHTML = '';
      btnApply.disabled = true;
      return;
    }
    if (chk.error) {
      badge.className = 'badge b-err';
      badge.textContent = 'Read error';
      statusEl.textContent = chk.error;
      listEl.innerHTML = '';
      btnApply.disabled = true;
      return;
    }
    const pendingT1 = Number(chk.pending_tier1 || 0);
    const b2sproWarn = String(chk.b2spro_version_warning || '').trim();
    if (pendingT1 > 0) {
      badge.className = 'badge b-shared';
      badge.textContent = `${pendingT1} recommended fix(es)`;
      box.open = true;
    } else if (b2sproWarn) {
      badge.className = 'badge b-warn';
      badge.textContent = 'B2S Pro Plugin update recommended';
      box.open = true;
    } else {
      badge.className = 'badge b-split';
      badge.textContent = 'Recommended settings OK';
    }
    const backupWarn = chk.off_cabinet
      ? ' <span style="color:var(--warn);"><strong>Note:</strong> Scanning a backup drive &mdash; confirm this <code>VPinballX.ini</code> belongs to your cabinet before applying fixes.</span>'
      : '';
    const b2sproWarnHtml = b2sproWarn
      ? `<div class="insp-alert" style="margin-top:8px;"><strong>B2S Pro Plugin Update Recommended:</strong> ${esc(b2sproWarn)} <a href="https://github.com/KWildman69/B2S-Pro-Plugin/releases" target="_blank" rel="noopener" style="color:var(--accent);">Download B2S Pro Plugin 1.9.2+ &#8599;</a></div>`
      : '';
    statusEl.innerHTML = 'Applying fixes always saves a timestamped backup (<code>VPinballX.ini.bak-YYYYMMDD-HHMMSS</code>) next to the file first and leaves all other settings untouched.' + backupWarn + b2sproWarnHtml;
    const fixes = chk.fixes || [];
    listEl.innerHTML = fixes.map(fx => {
      const isOk = !fx.needs_fix;
      const checked = fx.needs_fix && fx.tier === 1 ? 'checked' : '';
      const disabled = isOk ? 'disabled' : '';
      const tierBadge = isOk
        ? `<span class="badge b-split" style="margin-left:6px;">OK</span>`
        : (fx.tier === 1
          ? `<span class="badge b-shared" style="margin-left:6px;">Recommended</span>`
          : `<span class="badge b-empty" style="margin-left:6px;">Optional</span>`);
      const diffs = Object.entries(fx.updates || {}).map(([k, v]) => {
        const cur = (fx.current && fx.current[k]) || '(unset)';
        if (cur.toLowerCase() === String(v).toLowerCase()) {
          return `<code>${esc(k)} = ${esc(v)}</code>`;
        }
        return `<code>${esc(k)}: ${esc(cur)} &rarr; ${esc(v)}</code>`;
      }).join(' &middot; ');
      return `
        <label class="chk-row ${isOk ? 'done' : ''}" style="align-items:flex-start;">
          <input type="checkbox" class="vpx109-fix-chk" data-fix-id="${esc(fx.id)}" ${checked} ${disabled}>
          <span>
            <strong>${esc(fx.title)}</strong>${tierBadge}
            <div class="muted" style="font-size:12px; margin-top:2px;">[${esc(fx.section)}] ${diffs}</div>
            <div class="muted" style="font-size:11px; margin-top:2px;">${esc(fx.reason)}</div>
          </span>
        </label>
      `;
    }).join('');
    function syncApplyBtn() {
      const anyChecked = Array.from(listEl.querySelectorAll('.vpx109-fix-chk:checked:not(:disabled)')).length > 0;
      btnApply.disabled = !anyChecked;
    }
    listEl.querySelectorAll('.vpx109-fix-chk').forEach(el => el.addEventListener('change', syncApplyBtn));
    syncApplyBtn();
  }

  function renderChecklist(items) {
    const box = document.getElementById('checklist-box');
    const list = document.getElementById('chk-list');
    if (!items || !items.length) { box.style.display = 'none'; return; }
    box.style.display = 'block';
    list.innerHTML = items.map(it => {
      const jump = it.jump
        ? ` <button type="button" class="jump-btn" data-jump="${esc(it.jump)}">Show tables &rarr;</button>`
        : '';
      return `<label class="chk-row"><input type="checkbox" data-chk="${esc(it.id)}"><span>${it.html}${jump}</span></label>`;
    }).join('');
    const storeKey = 'vpx109_ui_checklist';
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(storeKey) || '{}'); } catch (_e) {}
    const boxes = Array.from(list.querySelectorAll('input[data-chk]'));
    const prog = document.getElementById('chk-progress');
    function syncChk() {
      let done = 0;
      for (const b of boxes) {
        b.closest('.chk-row').classList.toggle('done', b.checked);
        saved[b.dataset.chk] = b.checked;
        if (b.checked) done++;
      }
      prog.textContent = `(${done}/${boxes.length} completed)`;
      try { localStorage.setItem(storeKey, JSON.stringify(saved)); } catch (_e) {}
    }
    for (const b of boxes) {
      if (saved[b.dataset.chk]) b.checked = true;
      b.addEventListener('change', syncChk);
    }
    syncChk();
    list.querySelectorAll('.jump-btn').forEach(btn => btn.addEventListener('click', ev => {
      ev.preventDefault();
      ev.stopPropagation();
      setFilter(btn.dataset.jump);
      document.getElementById('table-toolbar').scrollIntoView({ behavior: 'smooth' });
    }));
  }

  function renderResults(summary, tbls, checklist, preserveSelection = false) {
    tables = tbls || [];
    const sec = document.getElementById('results-section');
    const bar = document.getElementById('exec-bar');
    if (!tables.length && !summary) {
      sec.style.display = 'none';
      bar.style.display = 'none';
      syncFooterDock();
      setScanLocked(false);
      return;
    }
    sec.style.display = 'block';
    bar.style.display = 'flex';
    syncFooterDock();
    setScanLocked(true);

    if (!preserveSelection) {
      const anyMigrated = tables.some(t => t.migrated);
      selectedSet = new Set(tables.filter(t => t.selected && !t.migrated).map(t => t.stem));
      if (!anyMigrated && selectedSet.size === 0 && tables.length > 0) {
        tables.filter(t => !t.migrated).forEach(t => selectedSet.add(t.stem));
      }
    } else {
      for (const t of tables) {
        if (t.migrated) selectedSet.delete(t.stem);
      }
    }

    if (summary && summary.mode_label) {
      document.querySelectorAll('input[name="mode"]').forEach(r => {
        r.checked = r.value === summary.mode_label;
        r.closest('.mode-card').classList.toggle('active', r.checked);
      });
    }
    const hlIssue = summary && summary.hardlink_issue;
    const hlBadge = document.getElementById('hl-preview-badge');
    const hlDesc = document.getElementById('hl-mode-desc');
    if (hlBadge) hlBadge.style.display = hlIssue ? 'inline-block' : 'none';
    if (hlDesc) {
      hlDesc.textContent = hlIssue
        ? hlIssue
        : 'Near-zero extra space on same NTFS drive; mutable saves still copied.';
    }

    if (summary && summary.report_paths && summary.report_paths.html_path) {
      lastHtmlPath = summary.report_paths.html_path;
      document.getElementById('btn-open-html').style.display = 'inline-block';
    }
    if (summary && summary.report_paths && summary.report_paths.csv_path) {
      document.getElementById('btn-dl-csv').style.display = 'inline-block';
    }

    if (checklist !== null) renderChecklist(checklist || []);
    renderVpx109IniCheck(summary && summary.vpx109_ini_check ? summary.vpx109_ini_check : null);
    renderResumeBanner(null);
    renderTransitionPanel(summary);
    renderSummaryAndPills(summary);
    renderTableRows();
    updateSelectionSummary();
  }

  let transitionAutoOpened = false;
  let lastResumeHint = null;

  function renderResumeBanner(hint) {
    lastResumeHint = hint || null;
    const el = document.getElementById('resume-banner');
    const txt = document.getElementById('resume-banner-text');
    const btn = document.getElementById('btn-resume-transition');
    if (!el || !txt) return;
    if (!hint || tables.length > 0) {
      el.style.display = 'none';
      return;
    }
    const hasLastOpts = Boolean(hint.last_options && Object.keys(hint.last_options).length > 0);
    const bits = [];
    if (hint.in_popper_109_count > 0) bits.push(`${hint.in_popper_109_count} table(s) in ${esc(hint.emu109_name)}`);
    if (hint.played_109_count > 0) bits.push(`${hint.played_109_count} played in 10.9`);
    if (hint.verified_count > 0) bits.push(`${hint.verified_count} verified`);
    if (hint.retired_count > 0) bits.push(`${hint.retired_count} staged in _retired_to_109`);
    if (!bits.length && hasLastOpts) bits.push('previous VPX 10.9 scan/migration found');
    const optsNote = hasLastOpts ? ' <span class="muted">(restores your last scan options)</span>' : '';
    txt.innerHTML = `<strong>10.8 &rarr; 10.9 transition in progress:</strong> ${bits.join(' &middot; ')}${optsNote}`;
    if (btn) {
      btn.title = hasLastOpts ? 'Restores your last-used Step 2 scan options and scans the cabinet' : '';
    }
    el.style.display = 'flex';
  }

  function renderTransitionPanel(summary) {
    const box = document.getElementById('transition-box');
    const badge = document.getElementById('transition-badge');
    const sumEl = document.getElementById('transition-summary');
    const btnPop = document.getElementById('btn-popper-add');
    const btnVerPlayed = document.getElementById('btn-verify-played');
    const btnRet = document.getElementById('btn-retire-verified');
    const retWrap = document.getElementById('retired-wrap');
    const retPathEl = document.getElementById('retired-staging-path');
    const retListEl = document.getElementById('retired-list');
    if (!box) return;
    const tr = summary && summary.transition ? summary.transition : null;
    const anyMigrated = tables.some(t => t.migrated || t.partial_new > 0);
    const notInPop109 = tables.filter(t => (t.migrated || t.partial_new > 0) && !t.in_popper_109).length;
    const playedUnverified = tables.filter(t => t.plays_109 > 0 && t.verify_status !== 'verified');
    const retiredCnt = tr ? Number(tr.retired_count || 0) : 0;
    if (!tr || (!anyMigrated && !tr.has_popper_db && retiredCnt === 0)) {
      box.style.display = 'none';
      return;
    }
    box.style.display = 'block';
    if (!transitionAutoOpened && (anyMigrated || retiredCnt > 0)) {
      box.open = true;
      transitionAutoOpened = true;
    }
    const parts = [];
    if (tr.emu109_id != null) {
      parts.push(`Popper 10.9: <strong>${esc(tr.emu109_name)}</strong> (ID ${tr.emu109_id}, ${tr.in_popper_109_count} table(s))`);
    } else if (tr.has_popper_db) {
      parts.push(`Popper 10.9 emulator not created yet`);
    } else {
      parts.push(`No Popper DB configured (file-only retirement available)`);
    }
    parts.push(`<strong>${tr.verified_count}</strong> verified`);
    if (tr.needs_fix_count > 0) parts.push(`<strong>${tr.needs_fix_count}</strong> needs fix`);
    if (tr.played_109_count > 0) parts.push(`<strong>${tr.played_109_count}</strong> played in 10.9`);
    if (retiredCnt > 0) parts.push(`<strong>${retiredCnt}</strong> staged in <code>_retired_to_109</code>`);
    sumEl.innerHTML = parts.join(' &middot; ');

    if (tr.verified_count > 0) {
      badge.className = 'badge b-split';
      badge.textContent = `${tr.verified_count} verified ready to retire`;
    } else if (tr.in_popper_109_count > 0) {
      badge.className = 'badge b-popper';
      badge.textContent = `${tr.in_popper_109_count} in Popper 10.9`;
    } else if (retiredCnt > 0) {
      badge.className = 'badge b-shared';
      badge.textContent = `${retiredCnt} staged`;
    } else {
      badge.className = 'badge b-empty';
      badge.textContent = anyMigrated ? 'Ready to add to Popper 10.9' : 'Optional workflow';
    }

    if (btnPop) {
      btnPop.disabled = !tr.has_popper_db || !anyMigrated;
      if (tr.has_popper_db && anyMigrated && notInPop109 === 0 && tr.emu109_id != null) {
        btnPop.className = 'btn-sm';
        btnPop.textContent = 'Popper 10.9 Up to Date ✓';
      } else {
        btnPop.className = 'btn-primary btn-sm';
        btnPop.textContent = notInPop109 > 0
          ? `Add Migrated to Popper 10.9 (${notInPop109})…`
          : 'Add Migrated to Popper 10.9…';
      }
      btnPop.title = !tr.has_popper_db
        ? 'Configure PUPDatabase.db in Step 1 first'
        : (!anyMigrated ? 'Migrate at least one table first' : '');
    }
    if (btnVerPlayed) {
      if (playedUnverified.length > 0) {
        btnVerPlayed.style.display = 'inline-block';
        btnVerPlayed.textContent = `Mark Played as Verified (${playedUnverified.length})`;
      } else {
        btnVerPlayed.style.display = 'none';
      }
    }
    if (btnRet) {
      const vCnt = Number(tr.verified_count || 0);
      btnRet.disabled = Boolean(summary && summary.media_only) || vCnt === 0;
      btnRet.textContent = `Retire Verified from 10.8 (${vCnt})…`;
      btnRet.className = (!btnRet.disabled && vCnt > 0) ? 'btn-ok btn-sm' : 'btn-sm';
      btnRet.title = (summary && summary.media_only)
        ? 'Run a full cabinet scan (not Sync Media Only) to retire 10.8 tables'
        : (vCnt === 0 ? 'Click Mark Verified on at least one migrated table below first' : '');
    }
    const emuInp = document.getElementById('popper-emu-name');
    if (emuInp && tr.emu109_name && !emuInp.dataset.touched) {
      emuInp.value = tr.emu109_name;
    }

    const batches = tr.retired_batches || [];
    if (batches.length > 0) {
      retWrap.style.display = 'block';
      retPathEl.textContent = tr.staging_root || '_retired_to_109';
      const rowsHtml = [];
      for (const b of batches) {
        for (const t of (b.tables || [])) {
          const dbTag = t.has_popper_row ? ' &middot; includes 10.8 Popper row' : '';
          rowsHtml.push(`
            <div class="retired-row">
              <span><strong>${esc(t.stem)}</strong> <span class="muted">(batch <code>${esc(b.batch)}</code> &middot; ${t.file_count} item(s), ${esc(t.size)}${dbTag})</span></span>
              <button type="button" class="btn-sm btn-restore-retired" data-batch="${esc(b.batch)}" data-stem="${esc(t.stem)}">Restore to 10.8</button>
            </div>
          `);
        }
      }
      retListEl.innerHTML = rowsHtml.join('');
      retListEl.querySelectorAll('.btn-restore-retired').forEach(btn => {
        btn.addEventListener('click', () => restoreRetiredTable(btn.dataset.batch, btn.dataset.stem));
      });
    } else {
      retWrap.style.display = 'none';
      retListEl.innerHTML = '';
    }
  }

  function renderSummaryAndPills(summary) {
    const countTag = (tag) => tables.filter(t => t.tags.includes(tag)).length;
    const migratedCnt = countTag('migrated');
    const pendingCnt = countTag('pending');
    const notPop109Cnt = countTag('not-in-popper-109');
    const played109Cnt = countTag('played-109');
    const verifiedCnt = countTag('verified');
    const needsFixCnt = countTag('needs-fix');
    const actionCnt = countTag('action-needed');
    const infoCnt = countTag('info-notes');
    const cfgCnt = countTag('config-override');
    const missRomCnt = countTag('missing-rom');
    const missB2sCnt = countTag('missing-b2s');
    const pacCnt = countTag('pac');
    const longPathCnt = countTag('long-path');
    const spaCnt = countTag('vpinspa');
    const dynCnt = countTag('dyn-music');
    const splitCnt = countTag('split-vpreg');
    const errCnt = countTag('errors');
    const modeLbl = (summary && summary.mode_label || 'copy').toUpperCase();

    const migratedCard = migratedCnt > 0
      ? `<div class="card card-ok" title="Already up to date in VPX 10.9 — no files need to be copied or updated"><div class="num">${migratedCnt}</div><div class="lbl">Already Migrated</div></div>`
      : '';
    document.getElementById('summary-cards').innerHTML = `
      <div class="card"><div class="num">${tables.length}</div><div class="lbl">Tables Scanned</div></div>
      ${migratedCard}
      <div class="card card-ok"><div class="num" id="card-selected">${selectedSet.size}</div><div class="lbl">Selected</div></div>
      <div class="card"><div class="num" id="card-footprint">0 B</div><div class="lbl">Selected Footprint</div></div>
      <div class="card"><div class="num" id="card-est-new">0 B</div><div class="lbl">Est. New Space (${esc(modeLbl)})</div></div>
      <div class="card card-act"><div class="num">${actionCnt}</div><div class="lbl">Action Needed</div></div>
      <div class="card"><div class="num">${infoCnt}</div><div class="lbl">Info Notes</div></div>
      <div class="card"><div class="num">${cfgCnt}</div><div class="lbl">Config Overrides</div></div>
      <div class="card"><div class="num">${missRomCnt}</div><div class="lbl">Missing ROM</div></div>
      <div class="card"><div class="num">${errCnt}</div><div class="lbl">Errors</div></div>
    `;

    const pills = [
      ['all', `All (${tables.length})`],
    ];
    if (migratedCnt > 0) {
      pills.push(['pending', `Pending (${pendingCnt})`]);
      pills.push(['migrated', `Already Migrated (${migratedCnt})`]);
    }
    if (notPop109Cnt > 0) pills.push(['not-in-popper-109', `Not in Popper 10.9 (${notPop109Cnt})`]);
    if (played109Cnt > 0) pills.push(['played-109', `Played in 10.9 (${played109Cnt})`]);
    if (verifiedCnt > 0) pills.push(['verified', `Verified (${verifiedCnt})`]);
    if (needsFixCnt > 0) pills.push(['needs-fix', `Needs Fix (${needsFixCnt})`]);
    pills.push(
      ['selected', `Selected`],
      ['action-needed', `Action Needed (${actionCnt})`],
      ['info-notes', `Info Notes (${infoCnt})`],
      ['config-override', `Config Overrides (${cfgCnt})`],
      ['missing-rom', `Missing ROM (${missRomCnt})`],
      ['missing-b2s', `Missing Backglass (${missB2sCnt})`],
      ['pac', `.pac (${pacCnt})`],
    );
    if (longPathCnt > 0) pills.push(['long-path', `Long Path 260+ (${longPathCnt})`]);
    if (spaCnt > 0) pills.push(['vpinspa', `VPinSPA (${spaCnt})`]);
    pills.push(
      ['dyn-music', `Dynamic Music (${dynCnt})`],
      ['split-vpreg', `Split VPReg (${splitCnt})`],
      ['errors', `Errors (${errCnt})`],
    );
    const pillsEl = document.getElementById('filter-pills');
    pillsEl.innerHTML = pills.map(([k, lbl]) =>
      `<button type="button" class="pill ${activeFilter === k ? 'active' : ''}" data-filter="${esc(k)}">${esc(lbl)}</button>`
    ).join('');
    pillsEl.querySelectorAll('.pill').forEach(p => p.addEventListener('click', () => setFilter(p.dataset.filter)));
  }

  function setFilter(f) {
    activeFilter = f;
    document.querySelectorAll('#filter-pills .pill').forEach(p => {
      p.classList.toggle('active', p.dataset.filter === f);
    });
    applyTableFilter();
  }

  function renderTableRows() {
    const sorted = [...tables].sort((a, b) => {
      if (sortKey === 'size') {
        const diff = (a.size_bytes || 0) - (b.size_bytes || 0);
        return sortAsc ? diff : -diff;
      }
      const cmp = a.stem.toLowerCase().localeCompare(b.stem.toLowerCase());
      return sortAsc ? cmp : -cmp;
    });
    const tbody = document.getElementById('rows');
    tbody.innerHTML = sorted.map(t => {
      let romHtml = t.rom ? `<code>${esc(t.rom)}</code>` : `<span class="muted">(none)</span>`;
      if (t.rom_source === 'non-ROM (Original/EM)') {
        romHtml += `<div class="sub">non-ROM (Original/EM)</div>`;
      } else if (t.base_rom && t.base_rom.toLowerCase() !== t.rom.toLowerCase()) {
        romHtml += ` &rarr; <code>${esc(t.base_rom)}</code>`;
      }
      if (t.parent_roms.length) {
        romHtml += `<div class="sub">parents: ${t.parent_roms.map(p => `<code>${esc(p)}</code>`).join(', ')}</div>`;
      }
      if (t.alternate_roms.length) {
        romHtml += `<div class="sub">alternates: ${t.alternate_roms.map(a => `<code>${esc(a)}</code>`).join(', ')}</div>`;
      }

      const actCards = [];
      if (t.error) actCards.push(`<div class="msg msg-err"><span class="tag tag-err">ERROR</span><span>${esc(t.error)}</span></div>`);
      t.actions.forEach(m => actCards.push(`<div class="msg msg-act"><span class="tag tag-act">ACTION</span><span>${esc(m)}</span></div>`));
      const infoCards = t.infos.map(m => `<div class="msg msg-info"><span class="tag tag-info">INFO</span><span>${esc(m)}</span></div>`);
      const missCards = t.missing.map(m => `<div class="msg msg-miss"><span class="tag tag-miss">MISSING</span><span>${esc(m)}</span></div>`);

      const ec = t.exec_counts || {};
      const doneTotal = (ec.copied || 0) + (ec.moved || 0) + (ec.hardlinked || 0) + (ec.created || 0) + (ec.removed || 0);
      let execBadge = '';
      if (ec.failed) execBadge = ` <span class="badge b-shared" style="color:#ff8078;">failed ${ec.failed}</span>`;
      else if (doneTotal > 0) execBadge = ` <span class="badge b-split">migrated (${doneTotal})</span>`;
      else if (t.migrated) execBadge = ` <span class="badge b-split">already migrated</span>`;
      else if (t.partial_new > 0) execBadge = ` <span class="badge b-shared">in 10.9 (+${t.partial_new} new)</span>`;

      if (t.in_popper_109) {
        execBadge += ` <span class="badge b-popper" title="Present in PinUP Popper VPX 10.9 emulator">Popper 10.9</span>`;
      }
      if (t.plays_109 > 0) {
        const addedNote = t.date_added_109 ? ` (added ${t.date_added_109})` : '';
        const lpTitle = t.last_played_109 ? `Last played in 10.9: ${t.last_played_109}${addedNote}` : `Played in VPX 10.9${addedNote}`;
        execBadge += ` <span class="badge b-split" title="${esc(lpTitle)}">Played 10.9 (${t.plays_109}&times;)</span>`;
      }

      const showVerify = Boolean(t.migrated || t.partial_new > 0 || t.verify_status);
      const verLabel = t.verify_status === 'verified' ? '&check; Verified' : '&#x2610; Mark Verified';
      const fixLabel = t.verify_status === 'needs_fix' ? '&#x26A0; Needs Fix' : 'Flag Needs Fix';
      const verifyHtml = showVerify ? `
        <div class="verify-bar">
          <span class="verify-lbl">10.9 Review:</span>
          <button type="button" class="verify-btn ${t.verify_status === 'verified' ? 'is-verified' : ''}" data-vstem="${esc(t.stem)}" data-vstatus="verified" title="Mark verified in VPX 10.9 so it can be retired from 10.8 (saved in migration_state.json)">${verLabel}</button>
          <button type="button" class="verify-btn ${t.verify_status === 'needs_fix' ? 'is-needs-fix' : ''}" data-vstem="${esc(t.stem)}" data-vstatus="needs_fix" title="Flag this table as needing adjustments in VPX 10.9">${fixLabel}</button>
          <input type="text" class="verify-note" data-nstem="${esc(t.stem)}" value="${esc(t.verify_note || '')}" placeholder="Review note...">
        </div>` : '';

      const xferItems = t.transfers.map(tr => {
        const note = tr.note ? ` (${esc(tr.note)})` : '';
        const sz = tr.size ? ` <span class="muted">(${esc(tr.size)})</span>` : '';
        const st = tr.status ? ` [${esc(tr.status)}]` : '';
        const isPartial = t.partial_new > 0;
        const newTag = (isPartial && !tr.exists)
          ? (tr.action === 'REMOVE'
              ? '<span class="badge b-shared" style="font-size:10px;padding:1px 5px;margin-right:4px;color:#ff8078;">CLEANUP</span>'
              : '<span class="badge b-split" style="font-size:10px;padding:1px 5px;margin-right:4px;">NEW</span>')
          : '';
        const existsTag = (isPartial && tr.exists)
          ? ' <span class="muted">[already in 10.9]</span>'
          : '';
        const liStyle = (isPartial && tr.exists) ? ' style="opacity:.55;"' : '';
        return `<li${liStyle}>${newTag}<span class="act act-${esc(tr.action.toLowerCase())}">${esc(tr.action)}</span> <code>${esc(tr.rel)}</code>${note}${sz}${st}${existsTag}</li>`;
      }).join('');

      const xferSummary = t.partial_new > 0
        ? `${t.partial_new} new / ${t.transfer_count} items`
        : `${t.transfer_count} items`;
      const sizeExtra = (t.mode_label !== 'copy' || Number(t.new_disk_bytes || 0) < Number(t.size_bytes || 0))
        ? `<div class="sub">new: ${esc(t.new_disk)}</div>`
        : '';
      const searchBlob = [t.stem, t.rom, t.base_rom, ...t.parent_roms, ...t.alternate_roms, t.pup_pack].join(' ').toLowerCase();

      const isMig = Boolean(t.migrated);
      const isSel = !isMig && selectedSet.has(t.stem);
      const rowCls = isMig ? 'row-migrated' : (isSel ? '' : 'row-unchecked');
      const chkTitle = isMig ? 'Already migrated (click Edit / Rescan to re-run)' : '';

      return `
        <tr class="${rowCls}" data-stem="${esc(t.stem)}" data-migrated="${isMig ? '1' : '0'}" data-tags="${esc(t.tags.join(' '))}" data-search="${esc(searchBlob)}">
          <td class="chk-col"><input type="checkbox" class="row-chk" data-stem="${esc(t.stem)}" ${isSel ? 'checked' : ''} ${isMig ? 'disabled' : ''} title="${esc(chkTitle)}"></td>
          <td>
            <strong>${esc(t.stem)}</strong>${execBadge}
            ${verifyHtml}
            <details><summary>${xferSummary}</summary><ul class="xfer-list">${xferItems}</ul></details>
          </td>
          <td class="size-col"><strong>${esc(t.size)}</strong>${sizeExtra}</td>
          <td>${romHtml}</td>
          <td>${t.pup_pack ? `<code>${esc(t.pup_pack)}</code>` : '<span class="muted">-</span>'}</td>
          <td><span class="badge b-${esc(t.vpreg)}">${esc(t.vpreg)}</span></td>
          <td class="msg-col">${actCards.join('') || '<span class="muted">-</span>'}</td>
          <td class="msg-col">${infoCards.join('') || '<span class="muted">-</span>'}</td>
          <td class="msg-col">${missCards.join('') || '<span class="muted">-</span>'}</td>
        </tr>`;
    }).join('');

    tbody.querySelectorAll('.row-chk').forEach(chk => {
      chk.addEventListener('change', () => {
        if (chk.checked) selectedSet.add(chk.dataset.stem);
        else selectedSet.delete(chk.dataset.stem);
        chk.closest('tr').classList.toggle('row-unchecked', !chk.checked);
        updateSelectionSummary();
        if (activeFilter === 'selected') applyTableFilter();
      });
    });
    tbody.querySelectorAll('.verify-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        const stem = btn.dataset.vstem;
        const target = btn.dataset.vstatus;
        const cur = tables.find(x => x.stem === stem);
        const nextStatus = (cur && cur.verify_status === target) ? '' : target;
        const noteEl = tbody.querySelector(`.verify-note[data-nstem="${CSS.escape(stem)}"]`);
        await saveTableStatus(stem, nextStatus, noteEl ? noteEl.value : (cur ? cur.verify_note : ''));
      });
    });
    tbody.querySelectorAll('.verify-note').forEach(inp => {
      const commit = async () => {
        const stem = inp.dataset.nstem;
        const cur = tables.find(x => x.stem === stem);
        if (!cur || inp.value.trim() === (cur.verify_note || '')) return;
        await saveTableStatus(stem, cur.verify_status || '', inp.value);
      };
      inp.addEventListener('blur', commit);
      inp.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); inp.blur(); }
      });
    });
    applyTableFilter();
  }

  async function saveTableStatus(stem, status, note) {
    try {
      const res = await api('/api/table-status', {
        method: 'POST',
        body: JSON.stringify({ stem, status, note }),
      });
      appState.scan_summary = res.scan_summary;
      renderResults(res.scan_summary, res.tables, null, true);
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  async function loadPopperPreview() {
    const det = document.getElementById('popper-preview-details');
    const btnGo = document.getElementById('btn-popper-go');
    det.innerHTML = 'Loading preview&hellip;';
    btnGo.disabled = true;
    try {
      const emuName = document.getElementById('popper-emu-name').value.trim() || 'Visual Pinball X 10.9';
      const copyPl = document.getElementById('popper-copy-playlists').checked;
      const clearKd = document.getElementById('popper-clear-keep-displays').checked;
      const res = await api('/api/popper-add-109', {
        method: 'POST',
        body: JSON.stringify({ dry_run: true, emu_name: emuName, copy_playlists: copyPl, clear_keep_displays: clearKd }),
      });
      const runningWarn = (res.popper_running && res.popper_running.length)
        ? `<div style="color:var(--err); font-weight:600;">PinUP Popper is currently running (${esc(res.popper_running.join(', '))}). Close Popper before updating the database.</div>`
        : '';
      const emuLine = res.will_create_emulator
        ? `Will create new emulator <strong>${esc(res.emu_name)}</strong> (sharing existing 10.8 <code>POPMedia</code>)`
        : `Will reuse existing emulator <strong>${esc(res.emu_name)}</strong> (ID ${res.emu109_id})`;
      const plLine = res.will_create_playlist ? ' + create VPX 10.9 SQL playlist' : '';
      const dispLine = clearKd
        ? 'VPX 10.9 drives its own displays (KeepDisplays cleared on 10.9 only)'
        : 'Popper keeps driving KeepDisplays overlays';
      const sample = (res.sample_add && res.sample_add.length)
        ? `<div class="muted" style="font-size:12px; margin-top:6px;">Tables to add: ${res.sample_add.map(s => `<code>${esc(s)}</code>`).join(', ')}${res.to_add_count > res.sample_add.length ? ` &hellip; (+${res.to_add_count - res.sample_add.length} more)` : ''}</div>`
        : '';
      const warnsHtml = (res.warnings && res.warnings.length)
        ? res.warnings.map(w => `<div class="msg msg-info" style="margin-top:8px;"><span class="tag tag-info">NOTE</span><span>${esc(w)}</span></div>`).join('')
        : '';
      det.innerHTML = `
        ${runningWarn}
        <div><strong>Emulator:</strong> ${emuLine}</div>
        <div><strong>Migrated tables to add:</strong> <strong>${res.to_add_count}</strong> (${res.already_count} already in Popper 10.9, ${res.not_migrated_count} not yet migrated)</div>
        <div><strong>Playlists:</strong> ${copyPl ? `${res.playlists_to_copy} manual playlist membership(s) to clone${plLine}` : 'Skipped'}</div>
        <div><strong>Displays:</strong> ${dispLine}</div>
        <div class="muted" style="font-size:12px;">A timestamped SQLite backup (<code>PUPDatabase.db.bak-...</code>) is written before any changes.</div>
        ${warnsHtml}
        ${sample}
      `;
      btnGo.disabled = (res.to_add_count === 0 && !res.will_create_emulator && !res.needs_keep_displays_clear) || (res.popper_running && res.popper_running.length > 0);
    } catch (err) {
      det.innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
    }
  }

  async function loadRetirePreview() {
    const det = document.getElementById('retire-preview-details');
    const btnGo = document.getElementById('btn-retire-go');
    det.innerHTML = 'Loading preview&hellip;';
    btnGo.disabled = true;
    try {
      const retPop = document.getElementById('retire-popper-db').checked;
      const retPup = document.getElementById('retire-pupvideos').checked;
      const mergeSt = document.getElementById('retire-merge-stats').checked;
      const res = await api('/api/retire-plan', {
        method: 'POST',
        body: JSON.stringify({ retire_popper_db: retPop, retire_pupvideos: retPup, merge_stats: mergeSt }),
      });
      const runningWarn = (retPop && res.popper_running && res.popper_running.length)
        ? `<div style="color:var(--err); font-weight:600;">PinUP Popper is currently running (${esc(res.popper_running.join(', '))}). Close Popper before retiring DB rows.</div>`
        : '';
      const elig = res.eligible || [];
      const inelig = res.ineligible || [];
      const eligHtml = elig.length
        ? `
          <div class="modal-asset-bar">
            <span class="muted" style="font-size:12px;">Click a table to expand every asset that will be moved to staging:</span>
            <button id="btn-retire-toggle-all" type="button" class="btn-sm">Expand All</button>
          </div>
          <div class="modal-asset-list">
            ${elig.map(it => {
              const db = (retPop && it.has_popper_108) ? ' <span class="badge b-popper">remove 10.8 Popper row</span>' : '';
              const noteBadge = it.note ? ` <span class="badge b-ok">${esc(it.note)}</span>` : '';
              const items = (it.items && it.items.length)
                ? it.items
                : (it.files || []).map(fn => ({ name: fn, rel: fn, kind: 'file', size: '' }));
              const filesLi = items.map(f => {
                const meta = [f.kind, f.size].filter(Boolean).join(', ');
                const metaHtml = meta ? ` <span class="muted">(${esc(meta)})</span>` : '';
                return `<li><span class="act act-move">MOVE</span> <code>${esc(f.rel || f.name)}</code>${metaHtml}</li>`;
              }).join('');
              const sh = (it.kept_shared && it.kept_shared.length)
                ? `<div class="muted" style="font-size:11.5px; margin-top:4px;">Kept shared in 10.8: ${it.kept_shared.map(x => `<code>${esc(x)}</code>`).join(', ')}</div>`
                : '';
              return `<details class="modal-asset-item"><summary><strong>${esc(it.stem)}</strong> &mdash; ${it.file_count} item(s), ${esc(it.size)}${noteBadge}${db}</summary><ul class="xfer-list">${filesLi}</ul>${sh}</details>`;
            }).join('')}
          </div>
        `
        : '<div class="muted">No eligible tables ready to retire.</div>';
      const ineligHtml = inelig.length
        ? `<div style="margin-top:8px; color:var(--warn);"><strong>Skipped (${inelig.length}):</strong><ul class="xfer-list">${inelig.map(it => `<li><strong>${esc(it.stem)}</strong>: ${esc(it.reason)}</li>`).join('')}</ul></div>`
        : '';
      det.innerHTML = `
        ${runningWarn}
        <div><strong>Staging folder:</strong> <code>${esc(res.staging_root)}</code></div>
        <div><strong>Eligible to retire:</strong> <strong>${elig.length}</strong> table(s) (${esc(res.total_fmt)} moved out of 10.8)</div>
        ${eligHtml}
        ${ineligHtml}
      `;
      const btnRetToggle = document.getElementById('btn-retire-toggle-all');
      if (btnRetToggle) {
        btnRetToggle.addEventListener('click', () => {
          const items = Array.from(det.querySelectorAll('.modal-asset-item'));
          const allOpen = items.length > 0 && items.every(d => d.open);
          items.forEach(d => { d.open = !allOpen; });
          btnRetToggle.textContent = allOpen ? 'Expand All' : 'Collapse All';
        });
      }
      btnGo.disabled = elig.length === 0 || (retPop && res.popper_running && res.popper_running.length > 0);
    } catch (err) {
      det.innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
    }
  }

  async function restoreRetiredTable(batch, stem) {
    hideBanner();
    try {
      const res = await api('/api/retire-restore', {
        method: 'POST',
        body: JSON.stringify({ batch, stem }),
      });
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      renderTransitionPanel(appState.scan_summary);
      const r = res.restored || {};
      showBanner(`Restored ${r.stem || stem} to 10.8 (${r.restored_files || 0} file(s)/folder(s), ${r.restored_db_rows || 0} Popper DB row(s)). Click Edit / Rescan to refresh the 10.8 table list.`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  function applyTableFilter() {
    const needle = (document.getElementById('q').value || '').trim().toLowerCase();
    const rows = Array.from(document.querySelectorAll('#rows tr'));
    let visibleEligible = 0;
    let visibleChecked = 0;
    for (const row of rows) {
      const tags = (row.dataset.tags || '').split(' ').filter(Boolean);
      const isMig = row.dataset.migrated === '1';
      const isSel = !isMig && selectedSet.has(row.dataset.stem);
      let matchTag = true;
      if (activeFilter === 'selected') matchTag = isSel;
      else if (activeFilter !== 'all') matchTag = tags.includes(activeFilter);
      const matchText = !needle || (row.dataset.search || '').includes(needle);
      const ok = matchTag && matchText;
      row.classList.toggle('hidden', !ok);
      if (ok && !isMig) {
        visibleEligible++;
        if (isSel) visibleChecked++;
      }
    }
    const master = document.getElementById('chk-master');
    master.disabled = visibleEligible === 0;
    master.checked = visibleEligible > 0 && visibleChecked === visibleEligible;
    master.indeterminate = visibleChecked > 0 && visibleChecked < visibleEligible;
  }

  function updateSelectionSummary() {
    let foot = 0;
    let newEst = 0;
    for (const t of tables) {
      if (selectedSet.has(t.stem)) {
        foot += Number(t.size_bytes || 0);
        newEst += Number(t.new_disk_bytes || 0);
      }
    }
    const selEl = document.getElementById('card-selected');
    const footEl = document.getElementById('card-footprint');
    const newEl = document.getElementById('card-est-new');
    if (selEl) selEl.textContent = selectedSet.size;
    if (footEl) footEl.textContent = fmtBytes(foot);
    if (newEl) newEl.textContent = fmtBytes(newEst);
    const modeRaw = (appState && appState.scan_summary && appState.scan_summary.mode_label || 'copy').toLowerCase();
    const modeLbl = modeRaw.toUpperCase();
    const hlBlocked = modeRaw === 'hardlink' && Boolean(appState && appState.scan_summary && appState.scan_summary.hardlink_issue);
    const hlWarnHtml = hlBlocked
      ? ` &middot; <span style="color:var(--warn);">Preview only (Windows same-drive NTFS required to execute)</span>`
      : '';
    const ds = appState && appState.scan_summary && appState.scan_summary.disk_space;
    let spaceHtml = '';
    if (ds && ds.available) {
      const reqNow = (modeRaw === 'copy' || ds.same_drive === true) ? newEst : foot;
      if (reqNow > Number(ds.free_bytes || 0)) {
        const shortBy = reqNow - Number(ds.free_bytes || 0);
        spaceHtml = ` &middot; <strong style="color:var(--err);">&#9888; Free on dest: ${esc(ds.free_fmt)} (short by ${fmtBytes(shortBy)})</strong>`;
      } else {
        spaceHtml = ` &middot; Free on dest: <strong>${esc(ds.free_fmt)}</strong>`;
      }
    }
    document.getElementById('exec-summary').innerHTML =
      `<strong>${selectedSet.size}</strong> of ${tables.length} tables selected &middot; ` +
      `Footprint: <strong>${fmtBytes(foot)}</strong> &middot; ` +
      `Est. new space (${esc(modeLbl)}): <strong>${fmtBytes(newEst)}</strong>${spaceHtml}${hlWarnHtml}`;
    const btnExec = document.getElementById('btn-execute');
    if (btnExec && (!appState || !appState.job || appState.job.status !== 'running')) {
      btnExec.disabled = selectedSet.size === 0 || hlBlocked;
    }
  }

  async function pollJob() {
    try {
      const data = await api('/api/job');
      appState.job = data.job;
      updateProgressUI(data.job);
      if (data.job.status === 'running') {
        pollTimer = setTimeout(pollJob, 400);
        return;
      }
      pollTimer = null;
      if (data.job.kind === 'media_sync_scan') {
        const msWrap = document.getElementById('msync-progress-wrap');
        const msScanBtn = document.getElementById('btn-msync-scan');
        const msCancel = document.getElementById('btn-msync-cancel');
        if (msWrap) msWrap.classList.remove('visible');
        if (msScanBtn) { msScanBtn.disabled = false; msScanBtn.textContent = 'Scan Media'; }
        if (msCancel) { msCancel.style.display = 'none'; msCancel.disabled = false; }
        if (data.job.status === 'done' && data.job.result) {
          renderMediaSyncPreview(data.job.result.plan || data.job.result);
        } else if (data.job.status === 'cancelled') {
          const sumEl = document.getElementById('msync-summary');
          const tbody = document.getElementById('msync-tbody');
          const cancelMsg = data.job.message || 'Media sync scan cancelled.';
          if (sumEl) sumEl.innerHTML = `<span class="muted">${esc(cancelMsg)}</span>`;
          if (tbody && !msyncCtx.plan) {
            tbody.innerHTML = `<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">${esc(cancelMsg)}</td></tr>`;
          }
          updateMediaSyncApplyButton();
        } else if (data.job.status === 'error') {
          const sumEl = document.getElementById('msync-summary');
          const tbody = document.getElementById('msync-tbody');
          const errMsg = data.job.error || data.job.message || 'Media sync scan failed.';
          if (sumEl) sumEl.innerHTML = `<span style="color:var(--err);">${esc(errMsg)}</span>`;
          if (tbody) tbody.innerHTML = `<tr><td colspan="5" style="color:var(--err); padding:14px;">${esc(errMsg)}</td></tr>`;
          updateMediaSyncApplyButton();
        }
        return;
      }
      if (data.job.status === 'done') {
        if (data.job.kind === 'manage109_scan' && data.job.result) {
          renderM109Table(data.job.result);
          showBanner(data.job.message, 'ok');
          return;
        }
        appState.scan_summary = data.scan_summary;
        renderResults(data.scan_summary, data.tables, data.checklist);
        if (data.job.kind === 'execute' && data.job.result) {
          const r = data.job.result;
          const kind = r.failed ? 'err' : 'ok';
          showBanner(data.job.message, kind);
        } else {
          showBanner(data.job.message, 'ok');
        }
      } else if (data.job.status === 'error') {
        showBanner(data.job.error || data.job.message, 'err');
      } else if (data.job.status === 'cancelled') {
        showBanner(data.job.message, 'info');
      }
    } catch (err) {
      pollTimer = null;
      setBusy(false);
      showBanner('Lost connection to local server: ' + err.message, 'err');
    }
  }

  async function triggerScan(mediaOnly) {
    hideBanner();
    try {
      const pacKeyVal = getPacKey();
      const reqBody = {
        paths: collectPaths(),
        options: collectOptions(),
        media_only: mediaOnly,
      };
      if (pacKeyVal) {
        reqBody.pac_key = pacKeyVal;
      }
      await api('/api/scan', {
        method: 'POST',
        body: JSON.stringify(reqBody),
      });
      if (pacKeyVal) {
        const pacKeyEl = document.getElementById('opt-pac_key');
        if (pacKeyEl) pacKeyEl.value = '';
        renderPacKeyBadge(true, 'session');
      }
      if (pollTimer) clearTimeout(pollTimer);
      pollJob();
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  function openConfirmModal() {
    const stems = Array.from(selectedSet);
    if (!stems.length) return;
    let foot = 0, newEst = 0, totalItems = 0;
    const selTables = [];
    for (const t of tables) {
      if (selectedSet.has(t.stem)) {
        foot += Number(t.size_bytes || 0);
        newEst += Number(t.new_disk_bytes || 0);
        const activeXfers = (t.partial_new > 0)
          ? (t.transfers || []).filter(tr => !tr.exists)
          : (t.transfers || []);
        totalItems += activeXfers.length;
        selTables.push({ table: t, xfers: activeXfers });
      }
    }
    const opts = collectOptions();
    const dest = collectPaths().dest_tables;
    const toggleBar = selTables.length > 1
      ? `<div class="modal-asset-bar"><span class="muted" style="font-size:12px;">Click a table to inspect planned files:</span><button id="btn-confirm-toggle-all" type="button" class="btn-sm">Expand All</button></div>`
      : '';
    const perTableHtml = selTables.map(({ table: t, xfers }) => {
      const openAttr = selTables.length === 1 ? ' open' : '';
      const liHtml = xfers.map(tr => {
        const act = String(tr.action || '').toUpperCase();
        const note = tr.note ? ` (${esc(tr.note)})` : '';
        const sz = tr.size ? ` <span class="muted">(${esc(tr.size)})</span>` : '';
        return `<li><span class="act act-${esc(act.toLowerCase())}">${esc(act)}</span> <code>${esc(tr.rel)}</code>${note}${sz}</li>`;
      }).join('');
      return `<details class="modal-asset-item"${openAttr}><summary><strong>${esc(t.stem)}</strong> &mdash; ${xfers.length} item(s), ${esc(t.size)}</summary><ul class="xfer-list">${liHtml}</ul></details>`;
    }).join('');
    const ds = appState && appState.scan_summary && appState.scan_summary.disk_space;
    const modeLow = String(opts.mode || 'copy').toLowerCase();
    const reqBytes = (ds && ds.available)
      ? ((modeLow === 'copy' || ds.same_drive === true) ? newEst : foot)
      : newEst;
    const diskShort = Boolean(ds && ds.available && reqBytes > Number(ds.free_bytes || 0));
    const diskLineHtml = (ds && ds.available)
      ? `<div><strong>Destination free space (${esc(ds.drive_label || ds.probe_path || 'dest')}):</strong> ${esc(ds.free_fmt)} (est. needed: ${fmtBytes(reqBytes)})</div>`
      : '';
    const diskWarnHtml = diskShort
      ? `<div style="margin-top:6px; padding:8px 10px; border-radius:6px; background:rgba(248,81,73,.12); border:1px solid rgba(248,81,73,.45); color:var(--err);"><strong>Not enough free disk space on destination:</strong> need ${fmtBytes(reqBytes)}, only ${esc(ds.free_fmt)} free (short by ${fmtBytes(reqBytes - Number(ds.free_bytes || 0))}). Free up space, uncheck some tables, or switch to Hardlink/Move on the same drive.</div>`
      : '';
    const det = document.getElementById('confirm-details');
    det.innerHTML = `
      <div><strong>Tables to migrate:</strong> ${stems.length} of ${tables.length}</div>
      <div><strong>Transfer mode:</strong> <code>${esc(opts.mode.toUpperCase())}</code></div>
      <div><strong>Destination folder:</strong> <code>${esc(dest)}</code></div>
      <div><strong>Total footprint:</strong> ${fmtBytes(foot)} (est. new space on same drive: ${fmtBytes(newEst)})</div>
      ${diskLineHtml}
      ${diskWarnHtml}
      <details class="modal-asset-group" id="confirm-assets-wrap">
        <summary>Show planned assets (${totalItems} item(s) across ${selTables.length} table(s))</summary>
        ${toggleBar}
        <div class="modal-asset-list">${perTableHtml}</div>
      </details>
    `;
    const btnConfirmGo = document.getElementById('btn-confirm-go');
    if (btnConfirmGo) btnConfirmGo.disabled = diskShort;
    const btnCfgToggle = document.getElementById('btn-confirm-toggle-all');
    if (btnCfgToggle) {
      btnCfgToggle.addEventListener('click', () => {
        const items = Array.from(det.querySelectorAll('.modal-asset-item'));
        const allOpen = items.length > 0 && items.every(d => d.open);
        items.forEach(d => { d.open = !allOpen; });
        btnCfgToggle.textContent = allOpen ? 'Expand All' : 'Collapse All';
      });
    }
    document.getElementById('confirm-modal').classList.add('open');
  }

  function renderPacKeyBadge(hasKey, src) {
    const b = document.getElementById('pac-key-badge');
    const row = document.getElementById('pac-key-input-row');
    const hint = document.getElementById('pac-key-hint');
    if (b) {
      if (hasKey) {
        b.textContent = `Key ready (${src || 'session'})`;
        b.style.display = 'inline-block';
      } else {
        b.style.display = 'none';
      }
    }
    if (row) {
      row.style.display = hasKey ? 'none' : '';
    }
    if (hint) {
      hint.innerHTML = hasKey
        ? 'Encrypted Pin2DMD <code>.pac</code> colorizations will automatically be converted to native <code>.pal</code> + <code>.vni</code>.'
        : 'When supplied, converts encrypted Pin2DMD <code>.pac</code> files to VPX 10.9-compatible <code>.pal</code> + <code>.vni</code>. Stays in session memory only unless <strong>Save <code>vni.key</code> to VPX 10.9 root</strong> is checked.';
    }
    if (appState) {
      appState.has_pac_key = Boolean(hasKey);
      appState.pac_key_source = src || '';
    }
    refreshTabSummaries();
  }

  async function loadState() {
    const st = await api('/api/state');
    appState = st;
    const cfgEl = document.getElementById('cfg-path');
    if (cfgEl) cfgEl.value = st.config_path || 'migrate_vpx109.ini';
    const srEl = document.getElementById('scan-root-input');
    if (srEl) srEl.value = st.scan_root || '';
    applyPathsToSettingsUI(st.paths || {}, st.path_meta || {});
    applyOptionsToUI(st.options || {});
    renderPacKeyBadge(st.has_pac_key, st.pac_key_source);
    if (typeof renderSettingsDefaultsStatus === 'function') {
      renderSettingsDefaultsStatus(st);
    }
    renderMediaHardlinkIssue(st);
    const det108 = document.getElementById('settings-108-details');
    if (det108) {
      det108.open = Boolean(!st.has_109_tables || !st.config_exists);
    }
    updateProgressUI(st.job);
    if (st.tables && st.tables.length) {
      renderResults(st.scan_summary, st.tables, st.checklist);
    }
    renderResumeBanner(st.resume_hint || null);
    if (st.job && st.job.status === 'running') {
      pollJob();
    }
    if (typeof updateInstallTabGate === 'function') updateInstallTabGate();
    markSettingsDirty(false);

    const startTab = st.default_tab || 'settings';
    switchTab(startTab);
    if (startTab === 'settings' && !st.config_exists) {
      showBanner('Welcome! Review your auto-detected cabinet paths and defaults below, then click Save Settings (migrate_vpx109.ini).', 'info');
    }
    if (st.paths && st.paths.dest_tables && startTab !== 'manage' && typeof tryLoadM109Cached === 'function') {
      tryLoadM109Cached({ silent: true });
    }
  }

  async function init() {
    await loadState();
    const fallbackAuto = Boolean(collectOptions().check_updates_on_startup);
    loadUpdateStatus({ silent: true }).then((st) => {
      const opts = (appState && appState.options) || {};
      const shouldAuto = ('check_updates_on_startup' in opts)
        ? Boolean(opts.check_updates_on_startup)
        : (st && 'check_updates_on_startup' in st ? Boolean(st.check_updates_on_startup) : fallbackAuto);
      if (shouldAuto) {
        checkForAppUpdates({ force: false, silent: true }).catch(() => {});
      }
    }).catch(() => {});
    const fallbackDofAuto = Boolean(collectOptions().check_dof_updates_on_startup);
    loadDofStatus({ silent: true }).then((st) => {
      const opts = (appState && appState.options) || {};
      const shouldAuto = ('check_dof_updates_on_startup' in opts)
        ? Boolean(opts.check_dof_updates_on_startup)
        : (st && 'check_dof_updates_on_startup' in st ? Boolean(st.check_dof_updates_on_startup) : fallbackDofAuto);
      if (shouldAuto && st && (st.has_dof_api_key || st.found)) {
        checkDofUpdates({ auto: true, silent: true }).catch(() => {});
      }
    }).catch(() => {});
    loadVpxMediaStatus({ silent: true }).catch(() => {});
  }

  async function unlockForRescan() {
    hideBanner();
    try {
      await api('/api/reset-scan', { method: 'POST', body: '{}' });
      tables = [];
      selectedSet.clear();
      appState.scan_summary = null;
      document.getElementById('results-section').style.display = 'none';
      document.getElementById('exec-bar').style.display = 'none';
      document.getElementById('progress-wrap').classList.remove('visible');
      syncFooterDock();
      document.getElementById('btn-open-html').style.display = 'none';
      document.getElementById('btn-dl-csv').style.display = 'none';
      setScanLocked(false);
      showBanner('Scan options unlocked. Adjust scan options, then click Scan Cabinet.', 'info');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  // Wire UI events
  document.getElementById('opt-copy_media')?.addEventListener('change', syncDependentScanOptions);
  document.getElementById('opt-migrate_dmd_positions')?.addEventListener('change', syncDependentScanOptions);
  document.querySelectorAll('input[name="fulldmd_mode"]').forEach(r => r.addEventListener('change', syncDependentScanOptions));
  document.getElementById('set-cabinet_profile')?.addEventListener('change', () => {
    syncDependentScanOptions();
    markSettingsDirty(true);
  });
  document.getElementById('opt-pup_off_fallback')?.addEventListener('change', () => {
    markSettingsDirty(true);
  });
  document.getElementById('btn-unlock-scan')?.addEventListener('click', unlockForRescan);
  document.getElementById('btn-recheck-vpx109-ini')?.addEventListener('click', async () => {
    hideBanner();
    try {
      const iniPath = document.getElementById('vpx109-ini-path').value.trim();
      const activeProfile = getCabinetProfile();
      const res = await api('/api/check-vpx109-ini', {
        method: 'POST',
        body: JSON.stringify({ ini_path: iniPath, cabinet_profile: activeProfile }),
      });
      if (appState.scan_summary) appState.scan_summary.vpx109_ini_check = res.vpx109_ini_check;
      renderVpx109IniCheck(res.vpx109_ini_check);
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-apply-vpx109-ini')?.addEventListener('click', async () => {
    hideBanner();
    const checkedIds = Array.from(
      document.querySelectorAll('#vpx109-ini-fixes .vpx109-fix-chk:checked:not(:disabled)')
    ).map(el => el.dataset.fixId);
    if (!checkedIds.length) return;
    try {
      const iniPath = document.getElementById('vpx109-ini-path').value.trim();
      const res = await api('/api/fix-vpx109-ini', {
        method: 'POST',
        body: JSON.stringify({ ini_path: iniPath, fix_ids: checkedIds }),
      });
      if (appState.scan_summary) appState.scan_summary.vpx109_ini_check = res.vpx109_ini_check;
      renderVpx109IniCheck(res.vpx109_ini_check);
      showBanner(res.message || 'Updated VPinballX.ini.', 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.querySelectorAll('input[name="mode"]').forEach(r => r.addEventListener('change', async () => {
    document.querySelectorAll('#mode-grid .mode-card').forEach(c => c.classList.toggle('active', c.querySelector('input').checked));
    if (!tables.length) return;
    try {
      const res = await api('/api/set-mode', {
        method: 'POST',
        body: JSON.stringify({ mode: r.value }),
      });
      appState.scan_summary = res.scan_summary;
      appState.options.mode = res.mode;
      renderResults(res.scan_summary, res.tables, null, true);
      if (res.downgraded) {
        showBanner('One or more tables failed to scan, so Move was downgraded to Copy for safety.', 'info');
      } else {
        hideBanner();
      }
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }));
  document.getElementById('opt-parked_b2s')?.addEventListener('change', (ev) => {
    const custom = document.getElementById('opt-parked_b2s_custom');
    if (custom) custom.style.display = (ev.target.value === 'auto' || ev.target.value === 'none') ? 'none' : 'inline-block';
  });

  // Settings tab dirty tracking & path status refresh
  const settingsTabEl = document.getElementById('tab-settings');
  if (settingsTabEl) {
    settingsTabEl.addEventListener('input', (ev) => {
      const t = ev.target;
      if (!t || t.id === 'cfg-path' || t.id === 'scan-root-input') return;
      if (t.id === 'opt-pac_key') {
        refreshTabSummaries();
        return;
      }
      if (t.id === 'opt-dof_api_key' || t.id === 'opt-vpxmedia_api_key') {
        return;
      }
      markSettingsDirty(true);
      if (t.id === 'path-import_archive_dir' || t.id === 'path-downloads_dir') {
        updateInstallImportedActionHint();
      }
    });
    settingsTabEl.addEventListener('change', (ev) => {
      const t = ev.target;
      if (!t || t.id === 'cfg-path' || t.id === 'scan-root-input') return;
      if (t.id === 'opt-pac_key') {
        refreshTabSummaries();
        return;
      }
      if (t.id === 'opt-dof_api_key' || t.id === 'opt-vpxmedia_api_key') {
        return;
      }
      markSettingsDirty(true);
      if (t.id === 'path-import_archive_dir' || t.id === 'path-downloads_dir') {
        updateInstallImportedActionHint();
      }
      if (t.id === 'path-dof_config_dir' || t.id === 'opt-dof_sync_secondary') {
        syncSettingsToServer({ force: true }).then(() => loadDofStatus({ silent: true })).catch(() => {});
      }
      if (t.id === 'opt-vpxmedia_mirror_popper' || t.id === 'opt-vpxmedia_convert_for_popper' || t.id === 'set-source_popper_media') {
        syncSettingsToServer({ force: true }).then(() => loadVpxMediaStatus({ silent: true })).catch(() => {});
      }
      if (t.closest('#settings-shared-paths-panel') || t.closest('#settings-108-details')) {
        refreshPathStatuses();
      }
    });
  }
  document.getElementById('opt-imported_files_action')?.addEventListener('change', (ev) => {
    markSettingsDirty(true);
    if (!instState.imported_action_override) {
      const instSel = document.getElementById('inst-imported-action');
      if (instSel) instSel.value = normalizeImportedFilesAction(ev.currentTarget.value);
      updateInstallImportedActionHint();
    }
  });

  async function runSettingsDiscover(scanRootVal, successMsg) {
    hideBanner();
    try {
      const res = await api('/api/discover', {
        method: 'POST',
        body: JSON.stringify({
          scan_root: scanRootVal || '',
          current_dest: getSettingPath('dest_tables'),
        }),
      });
      appState.paths = Object.assign(appState.paths || {}, res.paths || {});
      if (res.restored_options && res.options) {
        appState.options = Object.assign(appState.options || {}, res.options);
        applyOptionsToUI(appState.options);
      }
      if ('resume_hint' in res) {
        renderResumeBanner(res.resume_hint || null);
      }
      if ('nixie_defaults' in res) {
        appState.nixie_defaults = res.nixie_defaults;
        if (typeof renderSettingsDefaultsStatus === 'function') renderSettingsDefaultsStatus(res);
      }
      if ('vpx109_exe' in res) appState.vpx109_exe = res.vpx109_exe || '';
      if ('vpx109_exe_source' in res) appState.vpx109_exe_source = res.vpx109_exe_source || '';
      applyPathsToSettingsUI(appState.paths, res.path_meta || {});
      if ('has_pac_key' in res) {
        renderPacKeyBadge(res.has_pac_key, res.pac_key_source);
      }
      renderMediaHardlinkIssue(res);
      markSettingsDirty(true);
      loadDofStatus({ silent: true }).catch(() => {});
      loadVpxMediaStatus({ silent: true }).catch(() => {});
      showBanner(successMsg || 'Auto-detection complete. Review paths below and click Save Settings.', 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  document.getElementById('btn-redetect')?.addEventListener('click', () => {
    runSettingsDiscover('', 'Auto-detection complete. Review detected paths below and click Save Settings.');
  });
  document.getElementById('btn-scan-root')?.addEventListener('click', () => {
    const sr = (document.getElementById('scan-root-input')?.value || '').trim();
    runSettingsDiscover(sr, 'Folder auto-detection complete. Review detected paths below and click Save Settings.');
  });
  document.getElementById('btn-load-cfg')?.addEventListener('click', async () => {
    hideBanner();
    try {
      const cfgPath = (document.getElementById('cfg-path')?.value || '').trim() || 'migrate_vpx109.ini';
      const res = await api('/api/config/load', {
        method: 'POST',
        body: JSON.stringify({ config_path: cfgPath }),
      });
      appState = Object.assign(appState || {}, res);
      if (document.getElementById('cfg-path') && res.config_path) {
        document.getElementById('cfg-path').value = res.config_path;
      }
      applyPathsToSettingsUI(res.paths || {}, res.path_meta || {});
      applyOptionsToUI(res.options || {});
      renderPacKeyBadge(res.has_pac_key, res.pac_key_source);
      if (typeof renderSettingsDefaultsStatus === 'function') renderSettingsDefaultsStatus(res);
      renderMediaHardlinkIssue(res);
      const det108 = document.getElementById('settings-108-details');
      if (det108 && 'has_109_tables' in res) {
        det108.open = Boolean(!res.has_109_tables || !res.config_exists);
      }
      markSettingsDirty(false);
      loadDofStatus({ silent: true }).catch(() => {});
      loadVpxMediaStatus({ silent: true }).catch(() => {});
      showBanner('Loaded settings from ' + (res.config_path || cfgPath), 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-save-cfg')?.addEventListener('click', async () => {
    hideBanner();
    try {
      const cfgPath = (document.getElementById('cfg-path')?.value || '').trim() || 'migrate_vpx109.ini';
      const pathsPayload = collectPaths();
      const optsPayload = collectOptions();
      const res = await api('/api/config/save', {
        method: 'POST',
        body: JSON.stringify({ config_path: cfgPath, paths: pathsPayload, options: optsPayload }),
      });
      if (res && res.state) {
        appState = Object.assign(appState || {}, res.state);
      } else {
        appState = Object.assign(appState || {}, {
          config_path: res.saved || cfgPath,
          config_exists: true,
          config_loaded: true,
          paths: pathsPayload,
          options: optsPayload,
        });
      }
      if (res && 'vpx109_exe' in res) appState.vpx109_exe = res.vpx109_exe || '';
      if (res && 'vpx109_exe_source' in res) appState.vpx109_exe_source = res.vpx109_exe_source || '';
      if (getPacKey()) {
        await syncSettingsToServer({ force: true });
      }
      updatePathStatusBadges(appState.path_meta || {}, appState.paths || pathsPayload);
      renderMediaHardlinkIssue(appState);
      markSettingsDirty(false);
      loadDofStatus({ silent: true }).catch(() => {});
      loadVpxMediaStatus({ silent: true }).catch(() => {});
      showBanner('Saved settings to ' + (res.saved || cfgPath), 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-scan').addEventListener('click', () => triggerScan(false));
  document.getElementById('btn-scan-media').addEventListener('click', () => triggerScan(true));
  document.getElementById('btn-cancel').addEventListener('click', async () => {
    await api('/api/cancel', { method: 'POST', body: '{}' }).catch(() => {});
  });
  document.getElementById('q').addEventListener('input', applyTableFilter);
  document.querySelectorAll('th.sortable').forEach(th => th.addEventListener('click', () => {
    const k = th.dataset.sort;
    if (sortKey === k) sortAsc = !sortAsc;
    else { sortKey = k; sortAsc = k === 'name'; }
    renderTableRows();
  }));
  document.getElementById('chk-master').addEventListener('change', (ev) => {
    const checked = ev.target.checked;
    document.querySelectorAll('#rows tr:not(.hidden)').forEach(r => {
      if (r.dataset.migrated === '1') return;
      const stem = r.dataset.stem;
      if (checked) selectedSet.add(stem); else selectedSet.delete(stem);
      r.classList.toggle('row-unchecked', !checked);
      r.querySelector('.row-chk').checked = checked;
    });
    updateSelectionSummary();
  });
  document.getElementById('btn-sel-visible').addEventListener('click', () => {
    document.querySelectorAll('#rows tr:not(.hidden)').forEach(r => {
      if (r.dataset.migrated === '1') return;
      selectedSet.add(r.dataset.stem);
      r.classList.remove('row-unchecked');
      r.querySelector('.row-chk').checked = true;
    });
    updateSelectionSummary();
    applyTableFilter();
  });
  document.getElementById('btn-desel-visible').addEventListener('click', () => {
    document.querySelectorAll('#rows tr:not(.hidden)').forEach(r => {
      if (r.dataset.migrated === '1') return;
      selectedSet.delete(r.dataset.stem);
      r.classList.add('row-unchecked');
      r.querySelector('.row-chk').checked = false;
    });
    updateSelectionSummary();
    applyTableFilter();
  });
  document.getElementById('btn-sel-clean').addEventListener('click', () => {
    selectedSet.clear();
    for (const t of tables) {
      if (!t.migrated && !t.tags.includes('action-needed') && !t.tags.includes('missing-rom') && !t.tags.includes('errors')) {
        selectedSet.add(t.stem);
      }
    }
    renderTableRows();
    updateSelectionSummary();
  });
  document.getElementById('btn-export').addEventListener('click', async () => {
    hideBanner();
    try {
      const stemsArg = selectedSet.size > 0 ? Array.from(selectedSet) : null;
      const res = await api('/api/export', {
        method: 'POST',
        body: JSON.stringify({ stems: stemsArg }),
      });
      if (res.html_path) {
        lastHtmlPath = res.html_path;
        document.getElementById('btn-open-html').style.display = 'inline-block';
      }
      if (res.csv_path) {
        document.getElementById('btn-dl-csv').style.display = 'inline-block';
      }
      showBanner(`Exported CSV (${res.csv_path}) and HTML (${res.html_path || 'disabled'}).`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-open-html').addEventListener('click', () => {
    window.open('/api/report/html', '_blank', 'noopener');
  });
  document.getElementById('btn-dl-csv').addEventListener('click', () => {
    window.location.href = '/api/report/csv';
  });
  document.getElementById('btn-fs-up').addEventListener('click', () => loadFsDir(fsCtx.parent || ''));
  document.getElementById('btn-fs-go').addEventListener('click', () => loadFsDir(document.getElementById('fs-path-input').value.trim()));
  document.getElementById('fs-path-input').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); loadFsDir(ev.target.value.trim()); }
  });
  document.getElementById('btn-fs-cancel').addEventListener('click', () => {
    document.getElementById('fs-modal').classList.remove('open');
  });
  document.getElementById('btn-fs-select').addEventListener('click', commitFsSelection);
  document.getElementById('btn-execute').addEventListener('click', openConfirmModal);
  document.getElementById('btn-resume-transition').addEventListener('click', () => {
    if (lastResumeHint && lastResumeHint.last_options && Object.keys(lastResumeHint.last_options).length > 0) {
      applyOptionsToUI(Object.assign({}, collectOptions(), lastResumeHint.last_options));
    }
    triggerScan(false);
  });
  document.getElementById('btn-transition-refresh').addEventListener('click', async () => {
    hideBanner();
    try {
      const res = await api('/api/refresh-transition', { method: 'POST', body: '{}' });
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      if (res.scan_summary && res.tables && res.tables.length) renderResults(res.scan_summary, res.tables, null, true);
      if (m109Tables.length > 0) runM109Scan().catch(() => {});
      showBanner('Refreshed Popper 10.9 play counts and verification state.', 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-verify-played').addEventListener('click', async () => {
    hideBanner();
    const targets = tables.filter(t => t.plays_109 > 0 && t.verify_status !== 'verified');
    if (!targets.length) return;
    try {
      let lastRes = null;
      for (const t of targets) {
        lastRes = await api('/api/table-status', {
          method: 'POST',
          body: JSON.stringify({ stem: t.stem, status: 'verified', note: t.verify_note || '' }),
        });
      }
      if (lastRes) {
        appState.scan_summary = lastRes.scan_summary;
        renderResults(lastRes.scan_summary, lastRes.tables, null, true);
      }
      showBanner(`Marked ${targets.length} played 10.9 table(s) as Verified.`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('popper-emu-name').addEventListener('input', (ev) => { ev.target.dataset.touched = '1'; });
  document.getElementById('btn-popper-add').addEventListener('click', () => {
    document.getElementById('popper-modal').classList.add('open');
    loadPopperPreview();
  });
  document.getElementById('btn-popper-refresh').addEventListener('click', loadPopperPreview);
  document.getElementById('popper-copy-playlists').addEventListener('change', loadPopperPreview);
  document.getElementById('popper-clear-keep-displays').addEventListener('change', loadPopperPreview);
  document.getElementById('btn-popper-cancel').addEventListener('click', () => {
    document.getElementById('popper-modal').classList.remove('open');
  });

  function renderPopperScriptStatus(res) {
    const statusEl = document.getElementById('popper-script-status');
    const applyBtn = document.getElementById('btn-popper-script-apply');
    const copyBtn = document.getElementById('btn-popper-script-copy');
    const textEl = document.getElementById('popper-script-text');
    if (textEl) textEl.value = res.script || '';
    if (copyBtn) copyBtn.disabled = !res.script;

    const emuLabel = res.emu_name || 'Visual Pinball X 10.9';
    const emuSuffix = res.emu_id != null ? ` (ID ${res.emu_id})` : '';
    let msg = '';
    let color = 'var(--muted)';
    if (!res.has_db) {
      msg = 'PUPDatabase.db is not configured — copy the launch script below into PinUP Popper Setup manually, or set PUPDatabase.db in Settings.';
    } else if (res.emu_missing) {
      msg = `VPX 10.9 emulator not found in PUPDatabase.db yet — run "Add to Popper 10.9" first, or copy the launch script below manually.`;
      color = 'var(--warn)';
    } else if (res.updated) {
      msg = `Updated LaunchScript for "${emuLabel}"${emuSuffix} in PUPDatabase.db.${res.backup_path ? ` Backup: ${res.backup_path}` : ''}`;
      color = 'var(--ok)';
    } else if (res.already_up_to_date) {
      msg = `LaunchScript for "${emuLabel}"${emuSuffix} in PUPDatabase.db is already up to date.`;
      color = 'var(--ok)';
    } else {
      msg = `Ready to update LaunchScript for "${emuLabel}"${emuSuffix} in PUPDatabase.db (backs up DB first).`;
    }
    if (res.note) {
      msg = msg ? `${msg} (${res.note})` : String(res.note);
    }
    if (statusEl) {
      statusEl.textContent = msg;
      statusEl.style.color = color;
    }
    if (applyBtn) {
      const canApply = Boolean(res.has_db && !res.emu_missing && !res.already_up_to_date);
      applyBtn.style.display = canApply ? '' : 'none';
      applyBtn.disabled = !canApply;
    }
  }

  async function openPopperLaunchScriptModal() {
    hideBanner();
    const modal = document.getElementById('popper-script-modal');
    const statusEl = document.getElementById('popper-script-status');
    const textEl = document.getElementById('popper-script-text');
    const applyBtn = document.getElementById('btn-popper-script-apply');
    const copyBtn = document.getElementById('btn-popper-script-copy');
    if (!modal) return;
    if (statusEl) {
      statusEl.textContent = 'Loading Popper 10.9 launch script…';
      statusEl.style.color = 'var(--muted)';
    }
    if (textEl) textEl.value = '';
    if (copyBtn) copyBtn.disabled = true;
    if (applyBtn) {
      applyBtn.style.display = 'none';
      applyBtn.disabled = true;
    }
    modal.classList.add('open');
    try {
      const res = await api('/api/popper/launch-script', {
        method: 'POST',
        body: JSON.stringify({ dry_run: true }),
      });
      renderPopperScriptStatus(res);
    } catch (err) {
      if (statusEl) {
        statusEl.textContent = err.message;
        statusEl.style.color = 'var(--err)';
      }
      showBanner(err.message, 'err');
    }
  }

  async function openPopperRepairModal() {
    const modal = document.getElementById('popper-repair-modal');
    const statusEl = document.getElementById('popper-repair-status');
    const listEl = document.getElementById('popper-repair-list');
    const applyBtn = document.getElementById('btn-popper-repair-apply');
    if (!modal || !statusEl || !listEl) return;
    statusEl.textContent = 'Scanning PUPDatabase.db for mismatched 10.9 GameNames…';
    listEl.innerHTML = '';
    if (applyBtn) {
      applyBtn.disabled = true;
      applyBtn.textContent = 'Apply Repair';
    }
    modal.classList.add('open');
    try {
      const res = await api('/api/popper/repair-gamenames', {
        method: 'POST',
        body: JSON.stringify({ dry_run: true }),
      });
      if (!res.has_db) {
        statusEl.innerHTML = `<span class="warn">${esc(res.note || 'PUPDatabase.db is not configured.')}</span>`;
        return;
      }
      if (!res.has_emu109) {
        statusEl.innerHTML = `<span class="muted">No VPX 10.9 emulator found in PUPDatabase.db yet.</span>`;
        return;
      }
      const items = Array.isArray(res.items) ? res.items : [];
      const running = Array.isArray(res.popper_running) ? res.popper_running : [];
      if (!items.length) {
        statusEl.innerHTML = `<span class="ok">All VPX 10.9 rows in <strong>${esc(res.emu_name || 'Visual Pinball X 10.9')}</strong> already match their <code>.vpx</code> filenames and have valid defaults.</span>`;
        return;
      }
      const parts = [];
      if (res.mismatch_count > 0) parts.push(`<strong>${res.mismatch_count}</strong> GameName mismatch(es)`);
      if (res.missing_stats_count > 0) parts.push(`<strong>${res.missing_stats_count}</strong> missing GamesStats row(s)`);
      if (res.null_mediasearch_count > 0) parts.push(`<strong>${res.null_mediasearch_count}</strong> NULL MediaSearch field(s)`);
      let statusHtml = `Found ${parts.join(' · ')} in <strong>${esc(res.emu_name || 'Visual Pinball X 10.9')}</strong>.`;
      if (running.length) {
        statusHtml += `<div class="warn" style="margin-top:4px;">Close PinUP Popper (${esc(running.join(', '))}) before applying.</div>`;
      }
      statusEl.innerHTML = statusHtml;
      listEl.innerHTML = items.map((it) => {
        const badges = [];
        if (it.gamename_mismatch) badges.push('<span class="badge b-warn">GameName mismatch</span>');
        if (it.missing_stats) badges.push('<span class="badge b-empty">Missing GamesStats</span>');
        if (it.null_mediasearch) badges.push('<span class="badge b-empty">NULL MediaSearch</span>');
        const mediaBits = [];
        if (it.media_rename_count > 0) mediaBits.push(`${it.media_rename_count} POPMedia rename`);
        if (it.media_hardlink_count > 0) mediaBits.push(`${it.media_hardlink_count} POPMedia hardlink (10.8 shared)`);
        if (it.media_keep_existing_count > 0) mediaBits.push(`${it.media_keep_existing_count} existing target file(s) preserved`);
        return `<div style="padding:8px 10px; border:1px solid var(--border); border-radius:6px; margin-bottom:6px; font-size:12.5px;">
          <div style="display:flex; justify-content:space-between; gap:8px; align-items:center; flex-wrap:wrap;">
            <strong>${esc(it.game_display || it.new_game_name)}</strong>
            <span>${badges.join(' ')}</span>
          </div>
          ${it.gamename_mismatch ? `<div class="muted" style="margin-top:4px; font-family:ui-monospace,Consolas,monospace; font-size:11.5px; word-break:break-word;">
            <div>Old: ${esc(it.old_game_name || '(blank)')}</div>
            <div>New: <strong>${esc(it.new_game_name)}</strong></div>
          </div>` : ''}
          ${mediaBits.length ? `<div class="muted" style="margin-top:3px; font-size:11.5px;">Media: ${esc(mediaBits.join(' · '))}</div>` : ''}
        </div>`;
      }).join('');
      if (applyBtn) {
        applyBtn.disabled = running.length > 0;
        applyBtn.textContent = `Apply Repair (${items.length})`;
      }
    } catch (err) {
      statusEl.innerHTML = `<span class="err">${esc(err.message)}</span>`;
    }
  }

  document.getElementById('btn-popper-repair-close')?.addEventListener('click', () => {
    document.getElementById('popper-repair-modal')?.classList.remove('open');
  });
  document.getElementById('popper-repair-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'popper-repair-modal') {
      ev.target.classList.remove('open');
    }
  });
  document.getElementById('btn-popper-repair-apply')?.addEventListener('click', async () => {
    hideBanner();
    const applyBtn = document.getElementById('btn-popper-repair-apply');
    if (applyBtn) applyBtn.disabled = true;
    try {
      const res = await api('/api/popper/repair-gamenames', {
        method: 'POST',
        body: JSON.stringify({ dry_run: false }),
      });
      document.getElementById('popper-repair-modal')?.classList.remove('open');
      const bits = [];
      if (res.repaired_gamenames > 0) bits.push(`${res.repaired_gamenames} GameName(s) aligned`);
      if (res.media_renamed > 0) bits.push(`${res.media_renamed} POPMedia renamed`);
      if (res.media_hardlinked > 0) bits.push(`${res.media_hardlinked} POPMedia hardlinked`);
      if (res.media_copied > 0) bits.push(`${res.media_copied} POPMedia copied`);
      if (res.media_kept_existing > 0) bits.push(`${res.media_kept_existing} existing media kept`);
      if (res.created_stats > 0) bits.push(`${res.created_stats} GamesStats added`);
      if (res.fixed_mediasearch > 0) bits.push(`${res.fixed_mediasearch} MediaSearch normalized`);
      showBanner(
        `Popper 10.9 repair complete: ${bits.join(', ') || 'no changes needed'}${res.backup_path ? ` (backup: ${res.backup_path})` : ''}.`,
        'ok'
      );
      if (m109Tables.length > 0) runM109Scan().catch(() => {});
    } catch (err) {
      showBanner(err.message, 'err');
      if (applyBtn) applyBtn.disabled = false;
    }
  });

  document.getElementById('btn-popper-launch-script')?.addEventListener('click', openPopperLaunchScriptModal);
  document.getElementById('btn-popper-script-close')?.addEventListener('click', () => {
    document.getElementById('popper-script-modal')?.classList.remove('open');
  });
  document.getElementById('popper-script-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'popper-script-modal') {
      ev.target.classList.remove('open');
    }
  });
  document.getElementById('btn-popper-script-copy')?.addEventListener('click', async () => {
    const textEl = document.getElementById('popper-script-text');
    const txt = (textEl && textEl.value) || '';
    if (!txt) return;
    let copied = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(txt);
        copied = true;
      }
    } catch (_e) {}
    if (!copied && textEl) {
      try {
        textEl.focus();
        textEl.select();
        copied = document.execCommand('copy');
      } catch (_e) {}
    }
    if (copied) {
      showBanner('Copied PinUP Popper 10.9 launch script to clipboard.', 'ok');
    } else {
      showBanner('Could not copy automatically — select the script text and press Ctrl+C / Cmd+C.', 'warn');
    }
  });
  document.getElementById('btn-popper-script-apply')?.addEventListener('click', async () => {
    hideBanner();
    const applyBtn = document.getElementById('btn-popper-script-apply');
    if (applyBtn) applyBtn.disabled = true;
    try {
      const res = await api('/api/popper/launch-script', {
        method: 'POST',
        body: JSON.stringify({ dry_run: false }),
      });
      renderPopperScriptStatus(res);
      showBanner(
        res.already_up_to_date
          ? `Popper launch script for "${res.emu_name || 'Visual Pinball X 10.9'}" is already up to date.`
          : `Updated Popper launch script for "${res.emu_name || 'Visual Pinball X 10.9'}"${res.backup_path ? ` (backup: ${res.backup_path})` : ''}.`,
        'ok'
      );
    } catch (err) {
      showBanner(err.message, 'err');
      if (applyBtn) applyBtn.disabled = false;
    }
  });
  document.getElementById('btn-popper-go').addEventListener('click', async () => {
    hideBanner();
    const btnGo = document.getElementById('btn-popper-go');
    btnGo.disabled = true;
    try {
      const emuName = document.getElementById('popper-emu-name').value.trim() || 'Visual Pinball X 10.9';
      const copyPl = document.getElementById('popper-copy-playlists').checked;
      const clearKd = document.getElementById('popper-clear-keep-displays').checked;
      const res = await api('/api/popper-add-109', {
        method: 'POST',
        body: JSON.stringify({ dry_run: false, emu_name: emuName, copy_playlists: copyPl, clear_keep_displays: clearKd }),
      });
      document.getElementById('popper-modal').classList.remove('open');
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      if (res.scan_summary && res.tables && res.tables.length) renderResults(res.scan_summary, res.tables, null, true);
      if (m109Tables.length > 0) runM109Scan().catch(() => {});
      showBanner(`Popper 10.9 (${res.emu_name}, ID ${res.emu109_id}): added ${res.added_count} table(s), copied ${res.playlists_copied} playlist membership(s). Backup: ${res.backup_path || 'saved'}`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
      btnGo.disabled = false;
    }
  });
  document.getElementById('btn-retire-verified').addEventListener('click', () => {
    document.getElementById('retire-modal').classList.add('open');
    loadRetirePreview();
  });
  document.getElementById('btn-retire-refresh').addEventListener('click', loadRetirePreview);
  document.getElementById('retire-popper-db').addEventListener('change', loadRetirePreview);
  document.getElementById('retire-pupvideos').addEventListener('change', loadRetirePreview);
  document.getElementById('retire-merge-stats').addEventListener('change', loadRetirePreview);
  document.getElementById('btn-retire-cancel').addEventListener('click', () => {
    document.getElementById('retire-modal').classList.remove('open');
  });
  document.getElementById('btn-retire-go').addEventListener('click', async () => {
    hideBanner();
    const btnGo = document.getElementById('btn-retire-go');
    btnGo.disabled = true;
    try {
      const retPop = document.getElementById('retire-popper-db').checked;
      const retPup = document.getElementById('retire-pupvideos').checked;
      const mergeSt = document.getElementById('retire-merge-stats').checked;
      const res = await api('/api/retire-execute', {
        method: 'POST',
        body: JSON.stringify({ retire_popper_db: retPop, retire_pupvideos: retPup, merge_stats: mergeSt }),
      });
      document.getElementById('retire-modal').classList.remove('open');
      if (res.scan_summary) appState.scan_summary = res.scan_summary;
      if (res.tables) renderResults(res.scan_summary, res.tables, res.checklist || null, true);
      showBanner(`Retired ${res.retired_count} table(s) (${res.moved_paths_count} item(s) staged to ${res.batch_dir}, ${res.popper_removed_count} 10.8 Popper row(s) removed).`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
      btnGo.disabled = false;
    }
  });
  document.getElementById('btn-confirm-cancel').addEventListener('click', () => {
    document.getElementById('confirm-modal').classList.remove('open');
  });
  document.getElementById('btn-confirm-go').addEventListener('click', async () => {
    document.getElementById('confirm-modal').classList.remove('open');
    hideBanner();
    try {
      await api('/api/execute', {
        method: 'POST',
        body: JSON.stringify({ stems: Array.from(selectedSet) }),
      });
      if (pollTimer) clearTimeout(pollTimer);
      pollJob();
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  const INFO_TOPICS = {
    cabinet_profile: {
      title: 'Setup Profile: 3-Screen Cabinet vs 1-Screen Desktop',
      body: `
        <p>Chooses which display automation steps run during migration and <code>VPinballX.ini</code> health checks:</p>
        <ul>
          <li><strong>3-Screen Cabinet (FullDMD)</strong> — Tested on Visual Pinball X 10.9.0 RC4. Migrates per-table <code>DmdDevice.ini</code> cutouts, generates FullDMD backgrounds (Animated Video PuP-Pack or Static <code>.nix</code>), embeds reversible 3-screen <code>.directb2s</code> ScoreView overlays, patches PuP-Packs for ScoreView, and checks 3-screen <code>VPinballX.ini</code> priorities &amp; DOF.</li>
          <li><strong>1-Screen Desktop</strong> — Single-monitor desktop play. Migrates all per-table files (<code>.vpx</code>, ROMs, AltColor/<code>.pac</code>, NVRAM, FlexDMD, Music, POV, <code>VPReg.stg</code>, and optional media/<code>.info</code>) while skipping 3-screen FullDMD generation, 3-screen B2S overlays, PuP ScoreView patching, and multi-monitor DMD positioning.</li>
        </ul>
        <div class="info-tip"><strong>Note:</strong> Dedicated 2-screen cabinet support (floating DMD / Backglass grill positioning) is planned for a subsequent release.</div>
      `,
    },
    fulldmd_mode: {
      title: 'FullDMD Background Modes (3rd Screen)',
      body: `
        <p>Controls how Popper's FullDMD / <code>Menu</code> media is shown behind your DMD inside VPX 10.9's <strong>ScoreView</strong> window:</p>
        <ul>
          <li><strong>Animated Video (FullDMD PuP-Pack)</strong> — <em>Recommended (matches 10.8):</em> Generates a tiny Screen 5 PuP-Pack (<code>bg.mp4</code> + <code>displays.pup</code>) using your exact <code>DmdDevice.ini</code> cutout so looping <code>.mp4</code> backgrounds play natively inside VPX 10.9 without Popper's <code>KeepDisplays</code>. Automatically falls back to static <code>.nix</code> on non-ROM tables or static PNGs, and skips tables with active 3-screen B2S speaker panels.</li>
          <li><strong>Static PNG (<code>.nix</code>)</strong> — Extracts a single still frame from your FullDMD video via FFmpeg and renders it behind your DMD via VPX 10.9's Nixie plugin. Zero video decode cost and works on both ROM and non-ROM tables.</li>
          <li><strong>Off (Plain DMD)</strong> — Does not generate FullDMD backgrounds (lowest disk/GPU use). You can still have Popper drive a background behind a 4:1 DMD cutout if desired.</li>
        </ul>
        <div class="info-tip"><strong>Tip:</strong> You can switch modes later — just pick a new mode, check <em>Update existing 10.9 .ini / FullDMD files</em>, and re-scan.</div>
      `,
    },
    migrate_dmd_positions: {
      title: 'Per-Table .ini Files & 3-Screen B2S Overlays',
      body: `
        <p>VPX 10.9 uses per-table <code>.ini</code> files inside each <code>Tables\\&lt;TableName&gt;\\</code> folder instead of Freezy's global <code>DmdDevice.ini</code>. When enabled, the migrator seeds from any legacy 10.8 <code>&lt;TableName&gt;.ini</code> and merges only the display/plugin sections needed:</p>
        <ul>
          <li><strong><code>&lt;TableName&gt;.ini</code></strong>:
            <ul>
              <li><code>[ScoreView]</code> — per-table DMD geometry (<code>ScoreViewWndX/Y/Width/Height</code>), <code>Priority.B2S = 40</code> (3-screen B2S), <code>Priority.PUP = 40</code> (PuP ScoreView / animated FullDMD), or <code>ScoreViewOutput = 0</code> (disabled virtualdmd).</li>
              <li><code>[Plugin.B2S]</code> — per-ROM overrides from <code>B2STableSettings.xml</code> (<code>HideGrill</code>, <code>HideB2SDMD</code>, <code>HideDMD</code>, LED/animation settings).</li>
              <li><code>[Plugin.PinMAME]</code> — <code>Cheat = 1</code> when enabled in the VPinMAME registry.</li>
            </ul>
          </li>
          <li><strong>3-Screen B2S Overlays</strong> — For active full-frame 3-screen <code>.directb2s</code> tables (e.g. <em>24</em>, <em>Big Bang Bar</em>), embeds VPX 10.9's <code>&lt;Displays&gt;&lt;DMD Target="ScoreView"&gt;</code> into the migrated 10.9 copy and writes a reversible <code>.b2s-overlay.json</code> sidecar (never touches 10.8).</li>
        </ul>
        <div class="info-tip"><strong>Note:</strong> VPX 10.9's global <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> is separate and is never created by this option (use the <em>VPinballX.ini Health Check</em> in Step 3 for global settings).</div>
      `,
    },
    force_dmd_ini: {
      title: 'Update Existing 10.9 .ini / FullDMD Files',
      body: `
        <p>Controls whether already-migrated tables in your <strong>10.9</strong> destination folder have their display files refreshed on a re-run.</p>
        <ul>
          <li><strong>First-time migration:</strong> Leave this <strong>unchecked</strong> — all <code>.ini</code>, <code>.nix</code>, B2S overlay, and FullDMD files are created automatically on new tables.</li>
          <li><strong>Re-running on migrated tables:</strong> Normally, existing 10.9 <code>.ini</code> and FullDMD files are skipped to protect manual edits. Checking this box tells the migrator to:
            <ul>
              <li>Re-merge <code>[ScoreView]</code>, <code>[Plugin.B2S]</code>, and <code>[Plugin.PinMAME]</code> into existing 10.9 <code>&lt;TableName&gt;.ini</code> files (<strong>preserving</strong> your other 10.9 settings like POV, lighting, physics, and audio).</li>
              <li>Refresh <code>.nix</code> layouts, 3-screen B2S <code>&lt;DMD&gt;</code> overlays, and FullDMD PuP-Pack files.</li>
              <li>Cleanly remove migrator-generated FullDMD PuP-Packs if you switched FullDMD mode from <em>Animated Video</em> to <em>Static PNG</em> or <em>Off</em>.</li>
            </ul>
          </li>
        </ul>
        <div class="info-tip"><strong>Safety:</strong> This never modifies your legacy 10.8 install — only files inside your 10.9 destination folder.</div>
      `,
    },
    dmd_origin: {
      title: 'DMD Monitor Origin (X, Y)',
      body: `
        <p>Freezy's <code>DmdDevice.ini</code> stores DMD positions in Windows virtual-desktop coordinates (e.g. <code>left = 6520</code> across a 3-screen cab), while VPX 10.9's <code>ScoreViewWndX/Y</code> is relative to your 3rd monitor's top-left corner.</p>
        <ul>
          <li><strong>Leave blank (Auto):</strong> On Windows (or when <code>PinUpPlayer.ini</code> / <code>VPinballX.ini</code> is present), the migrator automatically detects your FullDMD monitor's origin and resolution.</li>
          <li><strong>When to enter manually:</strong> Only if scanning an offline backup without <code>PinUpPlayer.ini</code> and the report warns that a DMD monitor origin could not be inferred (enter e.g. <code>6400,0</code>).</li>
        </ul>
      `,
    },
    media_info: {
      title: 'Popper Media & .info Files',
      body: `
        <p>Controls how Popper artwork and table metadata are copied into each 10.9 table's <code>medias/</code> folder and <code>&lt;TableName&gt;.info</code> file (used by VPX 10.9's built-in Mini Frontend):</p>
        <ul>
          <li><strong>Include Popper media:</strong> Copies Playfield, Backglass, Wheel, Topper, DMD, and FullDMD/Menu videos into <code>medias/(Type) &lt;Table&gt;.ext</code>.</li>
          <li><strong>Replace updated <code>medias/</code> files:</strong> On re-runs, overwrites already-copied media files when Popper's copy is newer or has a different file size.</li>
          <li><strong>Skip Popper <code>Menu</code> folder:</strong> Skips copying Popper's <code>Menu</code> media into <code>medias/</code> if you don't want browsing videos in VPX's Mini Frontend.</li>
          <li><strong>Sync Media &amp; .info button:</strong> Fast targeted refresh that updates <code>medias/</code> and <code>&lt;TableName&gt;.info</code> (metadata &amp; play stats) on already-migrated 10.9 folders without scanning your entire 10.8 install.</li>
        </ul>
      `,
    },
    advanced_opts: {
      title: 'Advanced Table & Asset Options',
      body: `
        <ul>
          <li><strong>Scan subfolders (<code>--recursive</code>):</strong> Searches nested folders under your 10.8 <code>Tables</code> directory (leave off if your 10.8 tables sit flat in <code>Tables\\</code>).</li>
          <li><strong>Include <code>IgnoreFileScan</code> tables:</strong> By default, tables listed in Popper's <code>IgnoreFileScan</code> exclusion list (e.g. test/WIP tables) are skipped. Check this to include them.</li>
          <li><strong>Include split-set parent ROM zips:</strong> Recommended ON. Ensures PinMAME clone ROMs (e.g. <code>afm_113b</code>) also get their parent zip (<code>afm_113</code>) so they boot self-contained in 10.9.</li>
          <li><strong>Create empty <code>VPReg.stg</code>:</strong> By default, the migrator extracts only each table's high-score/save keys from 10.8's shared <code>User\\VPReg.stg</code>. Check this only if you want fresh blank high scores.</li>
          <li><strong>Parked backglasses:</strong> Tables with PuP-Packs often have their <code>.directb2s</code> renamed (e.g. <code>.BG</code>, <code>.directb2s.bak</code>). <em>Auto-detect XML</em> sniffs matching files and restores them as <code>.directb2s</code> in 10.9 (VPX 10.9 priorities let PuP win by default while still allowing ALTMODE backglass fallback).</li>
        </ul>
      `,
    },
    transfer_mode: {
      title: 'Transfer Modes: Copy vs Hardlink vs Move',
      body: `
        <ul>
          <li><strong>Copy (Safest):</strong> Copies everything into your 10.9 folder. Your 10.8 install is 100% untouched. Best if you have plenty of disk space and want a staged transition.</li>
          <li><strong>Hardlink (Save Space):</strong> Creates NTFS hardlinks on the <em>same Windows NTFS drive</em> for large immutable files (<code>.vpx</code>, ROMs, PuP videos, media) using near-zero extra space, while still copying mutable files (<code>nvram</code>, <code>cfg</code>, <code>.ini</code>, <code>VPReg.stg</code>, <code>.info</code>, and 3-screen <code>.directb2s</code> files receiving overlays).</li>
          <li><strong>Move Tables:</strong> Moves files used by a single table out of 10.8 into 10.9. Any file shared by 2+ tables (shared ROMs, PuP-Packs, music, scripts) is always <strong>copied</strong> and left in 10.8 for safety.</li>
        </ul>
        <div class="info-tip"><strong>Tip:</strong> You can switch between Copy, Hardlink, and Move here anytime — disk estimates update instantly without rescanning.</div>
      `,
    },
    vpx109_ini: {
      title: 'VPX 10.9 Global VPinballX.ini Health Check',
      body: `
        <p>Inspects your cabinet's global <code>%APPDATA%\\VPinballX\\10.9\\VPinballX.ini</code> (created the first time you launch VPX 10.9) and offers safe, one-click fixes with a timestamped <code>.bak-*</code> backup:</p>
        <ul>
          <li><strong>Windowed ScoreView:</strong> Keeps ScoreView in Windowed mode so per-table <code>ScoreViewWndX/Y/Width/Height</code> cutouts and FullDMD backgrounds size properly.</li>
          <li><strong>Global Renderer Priorities:</strong> Sets ScoreView (<code>Nixie=30, B2S=20, PUP=10, Frontend=0</code>), Backglass (<code>PUP=30, B2S=20, Nixie=10, Frontend=0</code>), and Topper (<code>PUP=20, Nixie=10, Frontend=0</code>) so static Frontend images never cover live backglasses/PuP-Packs.</li>
          <li><strong><code>[Plugin.AlphaDMD] Enable = 1</code>:</strong> Converts pre-1991 alphanumeric segment displays into virtual DMDs automatically (zero overhead on regular DMD tables).</li>
          <li><strong>DOFPath &amp; Frontend Folder:</strong> Points VPX 10.9 at your global <code>DirectOutput</code> folder and migrated 10.9 <code>Tables</code> folder.</li>
        </ul>
      `,
    },
    popper_transition: {
      title: 'Popper 10.9 & Staged Retirement Workflow',
      body: `
        <p>Lets you migrate, test, and retire tables in stages across sessions without breaking 10.8:</p>
        <ul>
          <li><strong>Add Migrated to Popper 10.9:</strong> Creates/updates a <code>Visual Pinball X 10.9</code> emulator in <code>PUPDatabase.db</code> sharing your existing 10.8 <code>POPMedia</code>, clears <code>KeepDisplays</code> on 10.9 (leaving 10.8 untouched), clones manual playlists &amp; <code>GamesExtra</code>, and adds a 10.9 SQL playlist. Always checks Popper is closed and backs up <code>PUPDatabase.db</code> first.</li>
          <li><strong>Mark Verified / Needs Fix:</strong> Track tested tables and short notes across sessions (stored in <code>migration_state.json</code>; editable even over <code>--lan</code> while Popper is running).</li>
          <li><strong>Retire Verified from 10.8:</strong> Moves unique 10.8 files for verified tables into a reversible staging folder (<code>_retired_to_109/&lt;timestamp&gt;/</code>), merges 10.8 play stats &amp; <code>HighScores</code> into 10.9, and removes the old 10.8 Popper rows. Never deletes <code>POPMedia</code>, <code>VPReg.stg</code>, or assets still shared by remaining 10.8 tables — and supports <strong>1-click Restore</strong>.</li>
        </ul>
      `,
    },
    manage109_overview: {
      title: 'Manage VPX 10.9 Tables (Post-Migration & New Tables)',
      body: `
        <p>Scans your <strong>VPX 10.9 Tables</strong> folder directly with zero dependency on legacy 10.8 tables:</p>
        <ul>
          <li><strong>After retiring 10.8 tables:</strong> Freely switch between <em>Animated Video</em>, <em>Static PNG (.nix)</em>, and <em>Off</em> at any time — existing DMD cutouts are preserved from <code>displays.pup</code> / <code>.nix</code> / <code>.b2s-overlay.json</code> and FullDMD videos are kept in <code>medias/</code> so you can always switch back.</li>
          <li><strong>Brand-new 10.9 tables:</strong> Drop a new table into <code>10.9\\Tables\\&lt;NewTable&gt;\\</code>, scan here, and apply the same 3-screen B2S <code>&lt;DMD&gt;</code> overlay, PuP-Pack ScoreView patching, FullDMD setup, Popper media/<code>.info</code> sync, or Popper 10.9 registration in one place.</li>
          <li><strong>Updated <code>.directb2s</code> downloads:</strong> Any 3-screen backglass whose saved overlay was overwritten is flagged <em>Needs Re-apply</em> and restored in one click.</li>
        </ul>
      `,
    },
    manage109_columns: {
      title: 'Per-Table ScoreView Modes & Buttons Explained',
      body: `
        <p><strong>ScoreView / FullDMD modes:</strong></p>
        <ul>
          <li><strong>Animated Video:</strong> Loops a FullDMD <code>.mp4</code> behind your DMD via a lightweight per-table PuP-Pack (<code>Priority.PUP = 40</code>).</li>
          <li><strong>Static PNG (.nix):</strong> Draws a static bezel image behind your DMD via VPX 10.9's Nixie plugin (<code>Priority.Nixie = 40</code>, zero video decode overhead).</li>
          <li><strong>Off (Plain DMD):</strong> No generated FullDMD background — VPX 10.9 renders the DMD by itself.</li>
          <li><strong>Real PuP-Pack:</strong> Table has its own community PuP-Pack driving ScoreView (videos, topper, or popups).</li>
          <li><strong>3-Screen B2S:</strong> Table's <code>.directb2s</code> file includes a 3rd-screen speaker/artwork panel (<em>Native</em> = built-in scores or non-DMD artwork; <em>Active</em> = migrator embedded a <code>&lt;DMD&gt;</code> overlay; <em>Needs Overlay</em> = speaker panel ready for a <code>&lt;DMD&gt;</code> overlay).</li>
        </ul>
        <p><strong>Per-row buttons:</strong></p>
        <ul>
          <li><strong>i</strong> + <strong>Fix&hellip;</strong> (shown right next to any <em>Needs Attention</em> warning): Click <strong>i</strong> to see the exact file and <code>.ini</code> changes planned for that table; click <strong>Fix&hellip;</strong> to preview and apply them without changing its current mode. The <strong>Fix Checked / Visible&hellip;</strong> button in the <em>Needs Attention</em> view runs these exact same per-table fixes in one batch.</li>
          <li><strong>DMD Pos&hellip;</strong>: Adjust the DMD rectangle coordinates on ScoreView (or inside a 3-screen <code>.directb2s</code>).</li>
          <li><strong>Apply / Remove (B2S Overlay):</strong> Embeds or cleanly strips the reversible <code>&lt;DMD Target="ScoreView"&gt;</code> overlay from the table's 10.9 <code>.directb2s</code>.</li>
        </ul>
      `,
    },
    pac_key: {
      title: 'Encrypted .pac Colorization Key (vni.key)',
      body: `
        <p>VPX 10.9's native VNI plugin reads unencrypted <code>.pal</code> + <code>.vni</code> pairs, not encrypted Pin2DMD <code>.pac</code> files. Supply your own 32-character hexadecimal key using any of the methods below (checked in order):</p>
        <ul>
          <li><strong>Web UI / CLI / Environment:</strong> Paste into the key box (session memory only), pass <code>--pac-key &lt;32-hex&gt;</code>, or set the <code>VNI_KEY</code> environment variable.</li>
          <li><strong><code>vni.key</code> file</strong> (place in the migrator folder next to <code>migrate_vpx109.py</code> / <code>.bat</code>, inside <code>VPinMAME\\</code>, or in your <code>10.9</code> root folder):
            <ul>
              <li>Plain text containing your 32-char hex key on one line (e.g. <code>0123456789abcdef0123456789abcdef</code>)</li>
              <li>Or key-value text: <code>vni.key = 0123456789abcdef0123456789abcdef</code></li>
              <li>Or a raw 16-byte binary <code>vni.key</code> file</li>
            </ul>
          </li>
          <li><strong><code>pac2vni.ini</code> file</strong> (place in the migrator folder or <code>VPinMAME\\</code>):
            <pre style="margin:4px 0; padding:6px 8px; background:var(--card2); border-radius:4px; font-size:12px;">[pac2vni]
vni.key = 0123456789abcdef0123456789abcdef</pre>
          </li>
          <li><strong><code>VPinMAME\\DmdDevice.ini</code>:</strong> Auto-reads <code>vni.key = &lt;32-hex&gt;</code> (or <code>key = &lt;32-hex&gt;</code> under <code>[vni]</code> / <code>[pin2dmd]</code>).</li>
          <li><strong><code>migrate_vpx109.ini</code>:</strong> Optional <code>pac_key = &lt;32-hex&gt;</code> under <code>[options]</code> or <code>vni.key = &lt;32-hex&gt;</code> under <code>[pac]</code> (never written automatically by Save Config).</li>
        </ul>
        <div class="info-tip"><strong>Privacy &amp; Safety:</strong> Your key is never bundled, logged, or written to reports or <code>migration_state.json</code>. Conversion runs via the standalone GPL-3.0 helper <code>tools/pac_convert.py</code> into 10.9's <code>vni/&lt;rom&gt;/</code> folder without modifying your 10.8 <code>altcolor/</code> files.</div>
      `,
    },
    pup_off_fallback: {
      title: 'Dual-State ScoreView: PuP ON & PuP OFF Fallback',
      body: `
        <p>Lets you launch any PuP-Pack or Animated FullDMD table either normally (<strong>PuP ON</strong>) or with PuP disabled via <code>-TableIni</code> with <code>[Plugin.PUP] Enable = 0</code> (<strong>PuP OFF</strong>, e.g. Popper <code>[ALTMODE] = backglass</code> using <code>scripts/vpx109_altmode_launch.bat</code>).</p>
        <p><strong>How VPX 10.9 picks which background to show:</strong> Each ScoreView renderer (PuP, B2S, Nixie) has a numeric priority (z-order) in <code>VPinballX.ini</code> and per-table <code>&lt;Table&gt;.ini</code> files &mdash; the <strong>highest active number wins</strong>. When PuP is turned off at launch, VPX automatically drops to the next highest configured renderer:</p>
        <ul>
          <li><strong>1. PuP Primary (<code>Priority.PUP = 40</code>):</strong> Wins whenever PuP is enabled.</li>
          <li><strong>2. 3-Screen B2S Overlay (<code>Priority.B2S = 35</code>):</strong> If a 3-screen <code>.directb2s</code> exists, embeds <code>&lt;DMD Target="ScoreView"&gt;</code> and gives B2S priority <code>35</code> (above global Nixie <code>30</code> when PuP is off).</li>
          <li><strong>3. Static PNG <code>.nix</code> (<code>Priority.Nixie = 35</code>):</strong> If no 3-screen B2S exists and the table has Popper artwork, keeps <code>&lt;Table&gt;.nix</code> at priority <code>35</code>.</li>
          <li><strong>4. Global Default (global <code>Priority.Nixie = 30</code>):</strong> If neither exists, VPX 10.9 falls through to your centralized <code>LayoutFolder</code> (<code>default-dmd.nix</code>) automatically with zero per-table files.</li>
        </ul>
      `,
    },
    default_backgrounds: {
      title: 'Centralized Default ScoreView Backgrounds ([Plugin.Nixie] LayoutFolder)',
      body: `
        <p>Verified in <strong>Visual Pinball X 10.9.0 RC4</strong>: stores your shared default ScoreView images once in <code>&lt;10.9 Root&gt;\\NixieLayouts</code> instead of copying images into every table folder.</p>
        <ul>
          <li><strong>Default With-DMD (<code>default-dmd.nix</code> in <code>LayoutFolder</code>):</strong> Applied centrally via <code>[Plugin.Nixie] LayoutFolder</code> to every DMD table without 3-screen B2S, PuP, or table-specific media. Only activates when a live DMD is running, so VPX's Table Browser keeps showing each table's own ScoreView artwork.</li>
          <li><strong>Default Without-DMD (EM / No-DMD tables):</strong> Keeps one shared <code>default_nodmd.png</code> inside <code>NixieLayouts</code> and places a tiny ~150-byte <code>&lt;Table&gt;.nix</code> pointer only on EM / non-DMD tables (avoiding a global Picture-only <code>.nix</code> that would otherwise cover per-table artwork in VPX's Table Browser).</li>
          <li><strong>Built-in LCD / CRT / segment layouts preserved:</strong> Automatically copies VPX 10.9's non-DMD layouts from <code>plugins/nixie/layouts/</code> into <code>LayoutFolder</code> so LCD, CRT, and segment tables keep working unchanged.</li>
          <li><strong>One-place updates:</strong> Swapping a default image or adjusting the cutout via <strong>Position Default DMD&hellip;</strong> updates every default table immediately.</li>
        </ul>
      `,
    },
  };

  function openInfoModal(topicKey) {
    const topic = INFO_TOPICS[topicKey];
    if (!topic) return;
    document.getElementById('info-modal-title').textContent = topic.title;
    document.getElementById('info-modal-body').innerHTML = topic.body;
    document.getElementById('info-modal').classList.add('open');
  }

  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest && ev.target.closest('.info-btn');
    if (btn && btn.dataset.info) {
      ev.preventDefault();
      ev.stopPropagation();
      openInfoModal(btn.dataset.info);
      return;
    }
    if (ev.target && ev.target.id === 'info-modal') {
      document.getElementById('info-modal').classList.remove('open');
    }
  });
  document.getElementById('btn-info-close').addEventListener('click', () => {
    document.getElementById('info-modal').classList.remove('open');
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      document.getElementById('info-modal')?.classList.remove('open');
      document.getElementById('manage-preview-modal')?.classList.remove('open');
      document.getElementById('m109-bulk-switch-modal')?.classList.remove('open');
      document.getElementById('vps-match-modal')?.classList.remove('open');
      document.getElementById('install-preview-modal')?.classList.remove('open');
      document.getElementById('media-sync-modal')?.classList.remove('open');
      document.getElementById('table-rename-modal')?.classList.remove('open');
      document.getElementById('table-meta-modal')?.classList.remove('open');
      document.getElementById('delete109-modal')?.classList.remove('open');
      document.getElementById('trash109-modal')?.classList.remove('open');
      document.getElementById('info-editor-modal')?.classList.remove('open');
      document.getElementById('popper-script-modal')?.classList.remove('open');
      document.getElementById('fs-modal')?.classList.remove('open');
      if (!updateModalBusy) {
        document.getElementById('update-modal')?.classList.remove('open');
      }
      if (document.getElementById('dof-confirm-modal')?.classList.contains('open')) {
        closeDofConfirmModal();
      }
      if (document.getElementById('vpxmedia-picker-modal')?.classList.contains('open')) {
        closeVpxMediaPickerModal();
      }
      if (document.getElementById('vpxmedia-bulk-modal')?.classList.contains('open')) {
        closeVpxMediaBulkModal();
      }
      const dmdModal = document.getElementById('m109-dmd-pos-modal');
      if (dmdModal && dmdModal.classList.contains('open')) {
        if (typeof clearDmdPosMedia === 'function') clearDmdPosMedia();
        dmdModal.classList.remove('open');
      }
    }
  });

  // ---- Top-level Tabs (Migrate vs Manage 10.9) & Manage 10.9 Option B Split Pane ----
  let m109Tables = [];
  let m109HasScanned = false;

  function updateInstallTabGate() {
    const btn = document.getElementById('tab-btn-install');
    const hint = document.getElementById('tab-install-lock-hint');
    if (!btn) return;
    btn.classList.toggle('is-locked', !m109HasScanned);
    btn.setAttribute('aria-disabled', m109HasScanned ? 'false' : 'true');
    btn.title = m109HasScanned
      ? 'Install new VPX tables or upgrade existing tables from VPS-DB'
      : 'Scan your VPX 10.9 Tables folder on the Manage 10.9 tab first';
    if (hint) hint.style.display = m109HasScanned ? 'none' : '';
  }
  let m109LastCounts = {};
  let m109LastData = null;
  let m109Selected = new Set();
  let m109ActiveStem = '';
  let m109InspDmdTarget = '';
  let m109Filter = 'all';
  let m109PendingAction = null;
  let m109DmdPresets = null;
  let m109DmdPosCtx = null; // { tbl, target, isGlobalDefault?: bool }

  function renderThumbInto(elId, kind, rawPath) {
    const box = document.getElementById(elId);
    if (!box) return;
    const p = (rawPath || '').trim();
    const nd = (m109LastData && m109LastData.nixie_defaults) || (appState && appState.nixie_defaults) || null;
    const staged = nd
      ? (kind === 'dmd' ? nd.dmd_image_path : nd.nodmd_image_path)
      : '';
    if (!p && !staged) {
      box.innerHTML = '<span class="muted">No image</span>';
      return;
    }
    const url = `/api/manage109/preview-default?kind=${encodeURIComponent(kind)}&path=${encodeURIComponent(p)}&_t=${Date.now()}`;
    const img = document.createElement('img');
    img.alt = kind === 'dmd' ? 'Default With-DMD preview' : 'Default Without-DMD preview';
    img.onerror = () => { box.innerHTML = '<span class="muted">No preview</span>'; };
    img.src = url;
    box.innerHTML = '';
    box.appendChild(img);
  }

  function parseDefaultDmdRectOption() {
    const raw = String((appState && appState.options && appState.options.default_dmd_rect) || '').trim();
    if (!raw) return null;
    const parts = raw.split(',').map((s) => parseInt(s.trim(), 10));
    if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return null;
    if (parts[2] <= 0 || parts[3] <= 0) return null;
    return parts;
  }

  function refreshDefaultDmdRectHints() {
    const dmdVal = ((document.getElementById('opt-default_dmd_bg') || {}).value || '').trim();
    const nd = (m109LastData && m109LastData.nixie_defaults) || (appState && appState.nixie_defaults) || {};
    const hasImg = Boolean(dmdVal || nd.has_dmd_default);
    const optRect = parseDefaultDmdRectOption();
    const rect = optRect || ((nd.dmd_rect && nd.dmd_rect.length === 4) ? nd.dmd_rect : null);
    let txt = '';
    if (hasImg) {
      txt = rect
        ? `DMD cutout: X=${rect[0]}, Y=${rect[1]}, ${rect[2]}×${rect[3]} — click Position Default DMD… to adjust`
        : 'DMD cutout: Auto default — click Position Default DMD… to drag, resize, or Auto-Detect';
    }
    const el = document.getElementById('default-dmd-rect-hint');
    if (el) el.textContent = txt;
  }

  function refreshDefaultBgPreviews() {
    const dmdVal = ((document.getElementById('opt-default_dmd_bg') || {}).value || '').trim();
    const nodmdVal = ((document.getElementById('opt-default_nodmd_bg') || {}).value || '').trim();
    renderThumbInto('prev-settings-dmd', 'dmd', dmdVal);
    renderThumbInto('prev-settings-nodmd', 'nodmd', nodmdVal);
    const nd = (m109LastData && m109LastData.nixie_defaults) || (appState && appState.nixie_defaults) || {};
    const hasStagedDmd = Boolean(nd.has_dmd_default);
    const canPos = Boolean(dmdVal || hasStagedDmd);
    const btn = document.getElementById('btn-settings-pos-default-dmd');
    if (btn) btn.disabled = !canPos;
    refreshDefaultDmdRectHints();
  }

  ['opt-default_dmd_bg', 'opt-default_nodmd_bg'].forEach((id) => {
    document.getElementById(id)?.addEventListener('change', () => {
      refreshDefaultBgPreviews();
      refreshTabSummaries();
    });
    document.getElementById(id)?.addEventListener('input', () => {
      refreshDefaultBgPreviews();
      refreshTabSummaries();
    });
  });

  document.querySelectorAll('[data-clear-input]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const inp = document.getElementById(btn.dataset.clearInput);
      if (!inp) return;
      inp.value = '';
      inp.dispatchEvent(new Event('change', { bubbles: true }));
    });
  });

  function getTitleSortStyle() {
    const el = document.getElementById('opt-title_sort_style');
    return (el && el.value) || (appState && appState.options && appState.options.title_sort_style) || 'preserve';
  }

  function syncTitleSortStyle(val) {
    const v = String(val || 'preserve');
    const el = document.getElementById('opt-title_sort_style');
    if (el && el.value !== v) el.value = v;
    if (appState && appState.options) {
      appState.options.title_sort_style = v;
      appState.options.library_sort_tables = (v === 'library');
    }
  }

  document.getElementById('opt-title_sort_style')?.addEventListener('change', (ev) => {
    syncTitleSortStyle(ev.target.value);
    refreshTabSummaries();
    markSettingsDirty(true);
  });

  function switchTab(tabName) {
    const validTabs = ['migrate', 'manage', 'install', 'settings'];
    let mode = validTabs.includes(tabName) ? tabName : 'settings';
    if (currentTab === 'settings' && mode !== 'settings' && settingsDirty) {
      syncSettingsToServer();
    }
    if (mode === 'install' && !m109HasScanned) {
      showBanner('Scan your VPX 10.9 Tables folder on the Manage 10.9 tab first before using Install / VPS.', 'info');
      mode = 'manage';
    }
    currentTab = mode;
    const migEl = document.getElementById('tab-migrate');
    const manEl = document.getElementById('tab-manage');
    const instEl = document.getElementById('tab-install');
    const setEl = document.getElementById('tab-settings');
    if (migEl) migEl.style.display = mode === 'migrate' ? '' : 'none';
    if (manEl) manEl.style.display = mode === 'manage' ? '' : 'none';
    if (instEl) instEl.style.display = mode === 'install' ? '' : 'none';
    if (setEl) setEl.style.display = mode === 'settings' ? '' : 'none';

    if (mode === 'migrate' || mode === 'manage') {
      const iniBox = document.getElementById('vpx109-ini-box');
      const targetSlot = document.getElementById(mode === 'manage' ? 'm109-ini-slot' : 'migrate-ini-slot');
      if (iniBox && targetSlot && iniBox.parentElement !== targetSlot) {
        targetSlot.appendChild(iniBox);
      }
    }
    document.querySelectorAll('.tab-btn').forEach((b) => {
      const active = b.dataset.tab === mode;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    refreshTabSummaries();
    if (mode === 'manage') {
      if (typeof refreshVpsStatusDisplay === 'function') refreshVpsStatusDisplay();
      if (typeof tryLoadM109Cached === 'function') tryLoadM109Cached();
    } else if (mode === 'install') {
      if (typeof syncInstallPopperToggle === 'function') syncInstallPopperToggle();
      if (typeof loadInstallSessionStatus === 'function') loadInstallSessionStatus();
      if (typeof refreshVpsStatusDisplay === 'function') {
        refreshVpsStatusDisplay().then(() => {
          if (vpsCacheLoaded && instState.vps_results.length === 0) {
            searchInstallVpsCatalog();
          }
        }).catch(() => {});
      }
    }
  }

  document.querySelectorAll('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  document.addEventListener('click', (ev) => {
    const gotoBtn = ev.target && ev.target.closest ? ev.target.closest('[data-goto-settings]') : null;
    if (gotoBtn) {
      ev.preventDefault();
      switchTab('settings');
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }
  });

  // Single unified handler for all Browse buttons (Migrate Steps 1 & 2, Manage 10.9, and dynamic path rows)
  document.addEventListener('click', (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest('.browse-btn') : null;
    if (!btn) return;
    ev.preventDefault();
    const targetKey = btn.dataset.browse || btn.dataset.browseInput || 'scan_root';
    const kind = btn.dataset.kind || 'dir';
    openFsBrowser(targetKey, kind);
  });

  function m109ModeBadge(mode) {
    const map = {
      'pup-video': ['Animated Video', 'b-ok'],
      'nix': ['Static PNG (.nix)', 'b-split'],
      'nix-nodmd': ['Picture Only (.nix)', 'b-split'],
      'plain-dmd': ['Plain DMD (Opt-Out)', 'b-empty'],
      'blank-nodmd': ['ScoreView Off', 'b-empty'],
      'global-default-dmd': ['Global Default (DMD)', 'b-global'],
      'global-default-nodmd': ['Global Default (No-DMD)', 'b-global'],
      'b2s-overlay': ['3-Screen B2S', 'b-ok'],
      'b2s-native': ['3-Screen B2S Native', 'b-empty'],
      'b2s-needs-overlay': ['B2S Needs Overlay', 'b-warn'],
      'pup-real': ['Real PuP-Pack', 'b-popper'],
      'plain': ['Plain DMD', 'b-empty'],
    };
    const [lbl, cls] = map[mode] || [mode, 'b-empty'];
    return `<span class="badge ${cls}">${esc(lbl)}</span>`;
  }

  function m109PupOffBadge(t) {
    if (!t.pup_off_supported) {
      return '<span class="muted" style="font-size:11.5px;">Same</span>';
    }
    const map = {
      'b2s-overlay': ['3-Screen B2S', 'b-ok'],
      'b2s-native': ['B2S Native', 'b-ok'],
      'b2s-needs-overlay': ['B2S Needs Overlay', 'b-warn'],
      'nix': ['Static .nix', 'b-split'],
      'global-default': ['Global Default', 'b-global'],
      'plain': ['Plain DMD', 'b-empty'],
    };
    const [lbl, cls] = map[t.pup_off_mode] || ['Plain DMD', 'b-empty'];
    return `<span class="badge ${cls}">${esc(lbl)}</span>`;
  }

  function m109IsB2sTable(t) {
    return ['b2s-overlay', 'b2s-native', 'b2s-needs-overlay'].includes(t.scoreview_mode)
      || ['active', 'native', 'needs_reapply', 'eligible'].includes(t.b2s_overlay_state);
  }

  function m109IsPathOnlyWarn(t) {
    return Boolean(t.attention_reason && t.attention_reason.includes('260-char path limit'));
  }

  function m109IsPacOnlyWarn(t) {
    return Boolean(t.attention_reason && t.attention_reason.includes('.pac colorization'));
  }

  function m109ModeLabel(mode) {
    if (mode === 'b2s-overlay') return '3-Screen B2S + DMD Overlay';
    if (mode === 'b2s-native') return '3-Screen B2S Native (No DMD Overlay)';
    if (mode === 'pup-video') return 'Animated Video';
    if (mode === 'nix') return 'Static PNG (.nix)';
    if (mode === 'global-default') return 'Global Default (LayoutFolder)';
    if (mode === 'plain-dmd') return 'Plain DMD (Skip Default)';
    if (mode === 'blank-nodmd') return 'Blank ScoreView (No-DMD)';
    if (mode === 'none') return 'Off (Plain DMD)';
    return mode;
  }

  function m109CurrentEditableMode(t) {
    if (t.scoreview_mode === 'b2s-overlay' || t.scoreview_mode === 'b2s-needs-overlay') return 'b2s-overlay';
    if (t.scoreview_mode === 'b2s-native') return 'b2s-native';
    if (t.scoreview_mode === 'pup-video') return 'pup-video';
    if (t.scoreview_mode === 'nix' || t.scoreview_mode === 'nix-nodmd') return 'nix';
    if (t.scoreview_mode === 'global-default-dmd' || t.scoreview_mode === 'global-default-nodmd') return 'global-default';
    if (t.scoreview_mode === 'plain-dmd') return 'plain-dmd';
    if (t.scoreview_mode === 'blank-nodmd') return 'blank-nodmd';
    if (t.scoreview_mode === 'plain') {
      const svOut = (t.ini_priorities && t.ini_priorities.ScoreView && t.ini_priorities.ScoreView.scoreviewoutput) || '';
      if (!t.has_dmd && svOut === '0') return 'blank-nodmd';
      return 'none';
    }
    return null;
  }

  function m109CurrentFallbackValue(t) {
    if (!t.pup_off_supported) return 'none';
    if (['b2s-overlay', 'b2s-native', 'b2s-needs-overlay'].includes(t.pup_off_mode)) return 'b2s';
    if (t.pup_off_mode === 'nix') return 'nix';
    if (t.pup_off_mode === 'global-default') return 'global-default';
    return 'none';
  }

  function m109DisplayName(t) {
    return String((t && (t.folder_name || t.stem)) || '');
  }

  function m109VpxFileLabel(t) {
    if (!t) return '';
    return String(t.vpx_name || (t.stem ? `${t.stem}.vpx` : ''));
  }

  function m109IsVpsGameOnly(t) {
    const vs = t && t.vps_status;
    return Boolean(vs && vs.linked && !vs.matched_file);
  }

  function m109FilteredTables() {
    const q = ((document.getElementById('m109-q') || {}).value || '').trim().toLowerCase();
    return m109Tables.filter((t) => {
      if (m109Filter === 'attention' && !t.needs_attention) return false;
      else if (m109Filter === 'pup' && !['pup-real', 'pup-video'].includes(t.scoreview_mode)) return false;
      else if (m109Filter === 'b2s' && !m109IsB2sTable(t)) return false;
      else if (m109Filter === 'fulldmd' && !['pup-video', 'nix', 'nix-nodmd'].includes(t.scoreview_mode)) return false;
      else if (m109Filter === 'global-default' && !['global-default-dmd', 'global-default-nodmd'].includes(t.scoreview_mode)) return false;
      else if (m109Filter === 'no-dmd' && t.has_dmd) return false;
      else if (m109Filter === 'pac' && !t.has_pac_only) return false;
      else if (m109Filter === 'rom-alias' && !(t.rom_variant_offer && !t.rom_alias_target)) return false;
      else if (m109Filter === 'vps-update' && !(t.vps_status && t.vps_status.matched_update_available)) return false;
      else if (m109Filter === 'vps-alt' && !(t.vps_status && t.vps_status.alt_newer_available)) return false;
      else if (m109Filter === 'vps-game-only' && !m109IsVpsGameOnly(t)) return false;
      else if (m109Filter === 'vps-unlinked' && (t.vps_status && t.vps_status.linked)) return false;

      if (
        q &&
        !m109DisplayName(t).toLowerCase().includes(q) &&
        !t.stem.toLowerCase().includes(q) &&
        !m109VpxFileLabel(t).toLowerCase().includes(q) &&
        !(t.rom || '').toLowerCase().includes(q)
      ) return false;
      return true;
    }).sort((a, b) => m109DisplayName(a).localeCompare(m109DisplayName(b), undefined, { sensitivity: 'base' }));
  }

  function m109TargetTables() {
    const vis = m109FilteredTables();
    if (m109Selected.size > 0) {
      return vis.filter((t) => m109Selected.has(t.stem));
    }
    return vis;
  }

  function updateM109SelectionSummary() {
    const vis = m109FilteredTables();
    const targets = m109TargetTables();
    const checkedInVis = vis.filter((t) => m109Selected.has(t.stem)).length;
    const masterBar = document.querySelector('#tab-manage .m109-master-bar');
    if (masterBar) masterBar.classList.toggle('has-selection', checkedInVis > 0);
    const el = document.getElementById('m109-sel-summary');
    if (el) {
      if (checkedInVis > 0) {
        el.textContent = `${checkedInVis} selected`;
      } else if (vis.length === m109Tables.length) {
        el.textContent = `${vis.length} table${vis.length === 1 ? '' : 's'}`;
      } else {
        el.textContent = `${vis.length} of ${m109Tables.length} tables`;
      }
    }
    const deselBtn = document.getElementById('btn-m109-desel-vis');
    if (deselBtn) deselBtn.disabled = m109Selected.size === 0;
    const master = document.getElementById('m109-chk-master');
    if (master) {
      master.checked = vis.length > 0 && checkedInVis === vis.length;
      master.indeterminate = checkedInVis > 0 && checkedInVis < vis.length;
    }
    // Update live selection-scoped action buttons & menu counts
    const fixable = targets.filter((t) => t.needs_attention && !m109IsPathOnlyWarn(t) && !m109IsPacOnlyWarn(t)).length;
    const b2sNeed = targets.filter((t) => t.b2s_overlay_state === 'eligible' || t.b2s_overlay_state === 'needs_reapply').length;
    const b2sRemovable = targets.filter((t) => t.b2s_overlay_state === 'active').length;
    const b2sProSyncCnt = targets.filter((t) => t.b2s_needs_pro_ini_sync).length;
    const notPop = m109Tables.filter((t) => t.in_popper_109 === false).length;
    const popFixCnt = Number(m109LastData?.popper_gamename_repair_count || 0);
    const popBadgeTotal = notPop + popFixCnt;
    const pacCnt = targets.filter((t) => t.has_pac_only).length;
    const setTxt = (id, s) => { const x = document.getElementById(id); if (x) x.textContent = s; };
    setTxt('m109-bulk-cnt-attn', fixable > 0 ? `(${fixable})` : '');
    setTxt('m109-bulk-cnt-b2s', b2sNeed > 0 ? `(${b2sNeed})` : '');
    setTxt('m109-bulk-cnt-b2s-rm', b2sRemovable > 0 ? `(${b2sRemovable})` : '');
    setTxt('m109-bulk-cnt-b2spro', b2sProSyncCnt > 0 ? `(${b2sProSyncCnt})` : '');
    setTxt('m109-bulk-cnt-pop', notPop > 0 ? `(${notPop} new)` : '');
    setTxt('m109-bulk-cnt-pop-fix', popFixCnt > 0 ? `(${popFixCnt} fix)` : '');
    setTxt('m109-popper-badge', popBadgeTotal > 0 ? `(${popBadgeTotal}) ` : '');
    setTxt('m109-bulk-cnt-pac', pacCnt > 0 ? `(${pacCnt})` : '');
    const fixBtn = document.getElementById('btn-m109-act-fix');
    if (fixBtn) {
      fixBtn.disabled = fixable === 0;
      fixBtn.classList.toggle('btn-warn-subtle', fixable > 0);
      fixBtn.title = fixable > 0
        ? `Apply recommended Display / INI / ROM alias repairs to ${fixable} targeted table(s)`
        : 'No fixable Display / INI / ROM alias issues in targeted tables';
    }
    const delBtn = document.getElementById('btn-m109-act-delete');
    if (delBtn) {
      delBtn.disabled = checkedInVis === 0;
      delBtn.textContent = checkedInVis > 0 ? `Delete (${checkedInVis})` : 'Delete';
      delBtn.title = checkedInVis > 0
        ? `Delete ${checkedInVis} checked 10.9 table(s)`
        : 'Check one or more tables to delete';
    }
    const b2sReapplyBtn = document.getElementById('btn-m109-b2s-reapply');
    if (b2sReapplyBtn) b2sReapplyBtn.disabled = b2sNeed === 0;
    const b2sRemoveBtn = document.getElementById('btn-m109-b2s-remove');
    if (b2sRemoveBtn) b2sRemoveBtn.disabled = b2sRemovable === 0;
    const pacBtn = document.getElementById('btn-m109-convert-pac');
    if (pacBtn) pacBtn.disabled = pacCnt === 0;
    const popToggle = document.getElementById('btn-m109-popper-toggle');
    if (popToggle) popToggle.classList.toggle('has-new', popBadgeTotal > 0);
  }

  function renderM109FilterPills() {
    const pillsWrap = document.getElementById('m109-filter-pills');
    if (!pillsWrap) return;
    const attnCnt = m109Tables.filter((t) => t.needs_attention).length;
    const pupCnt = m109Tables.filter((t) => ['pup-real', 'pup-video'].includes(t.scoreview_mode)).length;
    const b2sCnt = m109Tables.filter(m109IsB2sTable).length;
    const fdCnt = m109Tables.filter((t) => ['pup-video', 'nix', 'nix-nodmd'].includes(t.scoreview_mode)).length;
    const gdCnt = m109Tables.filter((t) => ['global-default-dmd', 'global-default-nodmd'].includes(t.scoreview_mode)).length;
    const noDmdCnt = m109Tables.filter((t) => !t.has_dmd).length;
    const pacCnt = m109Tables.filter((t) => t.has_pac_only).length;
    const aliasCnt = m109Tables.filter((t) => t.rom_variant_offer && !t.rom_alias_target).length;
    const vpsUpdCnt = m109Tables.filter((t) => t.vps_status && t.vps_status.matched_update_available).length;
    const vpsAltCnt = m109Tables.filter((t) => t.vps_status && t.vps_status.alt_newer_available).length;
    const vpsGameOnlyCnt = m109Tables.filter(m109IsVpsGameOnly).length;
    const vpsUnlinkedCnt = m109Tables.filter((t) => !t.vps_status || !t.vps_status.linked).length;
    const pills = [
      ['all', `All (${m109Tables.length})`],
      ['attention', `Attention (${attnCnt})`],
      ['vps-update', `Updates (${vpsUpdCnt})`],
      ['vps-alt', `Newer Alt (${vpsAltCnt})`],
      ['vps-game-only', `VPS Game Only (${vpsGameOnlyCnt})`],
      ['vps-unlinked', `VPS Unlinked (${vpsUnlinkedCnt})`],
      ['pup', `PuP (${pupCnt})`],
      ['b2s', `B2S (${b2sCnt})`],
      ['fulldmd', `FullDMD (${fdCnt})`],
      ['global-default', `Global Default (${gdCnt})`],
      ['no-dmd', `No-DMD (${noDmdCnt})`],
    ];
    if (aliasCnt > 0) pills.push(['rom-alias', `ROM Alias (${aliasCnt})`]);
    if (pacCnt > 0) pills.push(['pac', `.pac (${pacCnt})`]);
    pillsWrap.innerHTML = pills.map(([id, label]) =>
      `<button type="button" class="pill ${m109Filter === id ? 'active' : ''}" data-m109-filter="${esc(id)}">${esc(label)}</button>`
    ).join('');
    pillsWrap.querySelectorAll('.pill').forEach((p) => {
      p.addEventListener('click', () => {
        m109Filter = p.dataset.m109Filter;
        renderM109Rows();
        pillsWrap.querySelectorAll('.pill').forEach((x) => x.classList.toggle('active', x.dataset.m109Filter === m109Filter));
      });
    });
  }

  function openM109FixInfoModal(tbl) {
    if (!tbl) return;
    const isPathOnly = m109IsPathOnlyWarn(tbl);
    document.getElementById('info-modal-title').textContent =
      (isPathOnly ? 'Attention Details — ' : 'Planned Fix — ') + tbl.stem;
    const details = (tbl.fix_details && tbl.fix_details.length)
      ? tbl.fix_details
      : (tbl.attention_reason ? [tbl.attention_reason] : []);
    const detailItems = details.map((d) => `<li>${esc(d)}</li>`).join('');
    const extraNotes = (tbl.notes || []).filter((n) => !details.some((d) => d.includes(n)));
    const notesHtml = extraNotes.length
      ? `<p style="margin-top:10px;"><strong>Additional context:</strong></p><ul>${extraNotes.map((n) => `<li>${esc(n)}</li>`).join('')}</ul>`
      : '';
    document.getElementById('info-modal-body').innerHTML = `
      <p><strong>Why flagged:</strong> ${esc(tbl.attention_reason || 'Needs attention')}</p>
      <p><strong>${isPathOnly ? 'Recommended action:' : 'What clicking Fix will do:'}</strong></p>
      <ul>${detailItems}</ul>
      ${notesHtml}
    `;
    document.getElementById('info-modal').classList.add('open');
  }

  function buildM109FixPayload(tablesList) {
    const stems = [];
    const overrides = {};
    const dmdOverrides = {};
    const defaultMode = 'pup-video';
    const hasGlobalNoDmd = Boolean(m109LastData && m109LastData.nixie_defaults && m109LastData.nixie_defaults.has_nodmd_default);
    tablesList.forEach((tbl) => {
      stems.push(tbl.stem);
      const curEdit = m109CurrentEditableMode(tbl);
      if (
        (tbl.b2s_duplicate_bg_dmd && tbl.scoreview_mode === 'plain') ||
        (tbl.b2s_has_backglass_scores && (tbl.scoreview_mode === 'plain' || tbl.scoreview_mode === 'global-default-dmd'))
      ) {
        if (tbl.bg_media_kind === 'image' || tbl.bg_media_kind === 'video') {
          overrides[tbl.stem] = 'nix';
        } else if (hasGlobalNoDmd) {
          overrides[tbl.stem] = 'global-default';
        } else {
          overrides[tbl.stem] = 'blank-nodmd';
        }
        dmdOverrides[tbl.stem] = 'hide';
      } else if (tbl.uses_vpmu && tbl.needs_attention) {
        overrides[tbl.stem] = 'nix';
      } else if (curEdit !== null) {
        overrides[tbl.stem] = curEdit;
      } else if (tbl.scoreview_mode === 'pup-real' && tbl.bg_media_kind === 'image') {
        overrides[tbl.stem] = 'nix';
      } else if (tbl.scoreview_mode === 'pup-real') {
        overrides[tbl.stem] = 'pup-video';
      }
    });
    const payload = {
      fulldmd_mode: defaultMode,
      stems,
      pup_off_fallback: Boolean((document.getElementById('opt-pup_off_fallback') || {}).checked),
    };
    if (Object.keys(overrides).length > 0) payload.overrides = overrides;
    if (Object.keys(dmdOverrides).length > 0) payload.dmd_overrides = dmdOverrides;
    return payload;
  }

  function renderSettingsDefaultsStatus(data) {
    const nd = data && data.nixie_defaults;
    const stEl = document.getElementById('settings-nlf-status');
    const pathEl = document.getElementById('settings-nlf-path');
    if (pathEl && nd && nd.layout_folder) pathEl.textContent = nd.layout_folder;
    if (stEl) {
      if (nd && (nd.has_dmd_default || nd.has_nodmd_default)) {
        const parts = [];
        if (nd.has_dmd_default) parts.push('With-DMD');
        if (nd.has_nodmd_default) parts.push('No-DMD');
        if (nd.ini_matches) {
          stEl.className = 'badge b-ok';
          stEl.textContent = `Active (${parts.join(' + ')}) · Linked in VPinballX.ini`;
        } else {
          stEl.className = 'badge b-warn';
          stEl.textContent = `Staged (${parts.join(' + ')}) · Link LayoutFolder in VPinballX.ini`;
        }
      } else {
        stEl.className = 'badge b-empty';
        stEl.textContent = 'Not configured';
      }
    }
    refreshDefaultBgPreviews();
  }

  function renderM109Table(data) {
    m109HasScanned = true;
    updateInstallTabGate();
    m109LastData = data;
    if (data && ('vpx109_exe' in data || 'vpx109_exe_source' in data)) {
      appState = appState || {};
      if ('vpx109_exe' in data) appState.vpx109_exe = data.vpx109_exe || '';
      if ('vpx109_exe_source' in data) appState.vpx109_exe_source = data.vpx109_exe_source || '';
      updatePathStatusBadges(appState.path_meta || {}, collectPaths());
    }
    m109Tables = data.tables || [];
    m109DmdPresets = data.dmd_presets || null;
    m109LastCounts = data.counts || {};
    const valid = new Set(m109Tables.map((t) => t.stem));
    m109Selected = new Set(Array.from(m109Selected).filter((s) => valid.has(s)));
    if (!m109ActiveStem || !valid.has(m109ActiveStem)) {
      m109ActiveStem = m109Tables.length ? m109Tables[0].stem : '';
    }
    const pathsPanel = document.getElementById('m109-paths-panel');
    if (pathsPanel) pathsPanel.style.display = m109Tables.length ? 'none' : '';
    document.getElementById('m109-results').style.display = '';
    renderSettingsDefaultsStatus(data);
    renderPacKeyBadge(data.has_pac_key, data.pac_key_source);
    renderM109FilterPills();
    renderM109Rows();
    if (data.vpx109_ini_check) {
      renderVpx109IniCheck(data.vpx109_ini_check);
    }
  }

  function getScoreViewDisplaySize() {
    const dc = (m109LastData && m109LastData.default_cutout) || [1920, 1080];
    return [Math.max(1, Number(dc[0]) || 1920), Math.max(1, Number(dc[1]) || 1080)];
  }

  function getTargetDisplaySize(targetKey, cw, ch) {
    // VPX 10.9 B2SRenderer::RenderScoreView stretches <DMDImage> (cw x ch) across the full ScoreView window.
    if (targetKey === 'b2s') {
      return getScoreViewDisplaySize();
    }
    return [cw, ch];
  }

  function displayAspectToCanvasAspect(displayRatio, targetKey, cw, ch) {
    if (!displayRatio || displayRatio <= 0) return 0;
    const [dispW, dispH] = getTargetDisplaySize(targetKey, cw, ch);
    return displayRatio * (cw / Math.max(1, ch)) / (dispW / Math.max(1, dispH));
  }

  function formatDisplayRatioNote(targetKey, cw, ch) {
    const [dispW, dispH] = getTargetDisplaySize(targetKey, cw, ch);
    if (targetKey === 'b2s' && (Math.abs((cw / ch) - (dispW / dispH)) > 0.03)) {
      return ` → stretched to ${dispW}×${dispH} ScoreView`;
    }
    return '';
  }

  async function playTableInVpx109(stem, pupOff, triggerBtn) {
    if (!stem) return;
    const isPupOff = Boolean(pupOff);
    if (triggerBtn) triggerBtn.disabled = true;
    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/play', {
        method: 'POST',
        body: JSON.stringify({ stem, pup_off: isPupOff }),
      });
      if (res && res.exe_path) {
        appState = appState || {};
        appState.vpx109_exe = res.exe_path;
        if (res.exe_source) appState.vpx109_exe_source = res.exe_source;
        const playBtn = document.getElementById('insp-btn-play');
        if (playBtn && m109ActiveStem) {
          playBtn.title = `Launch "${m109ActiveStem}" in VPX 10.9 (${res.exe_path})`;
        }
        updatePathStatusBadges(appState.path_meta || {}, collectPaths());
      }
      const exePath = (res && res.exe_path) || (appState && appState.vpx109_exe) || 'VPinballX_BGFX64.exe';
      const exeBasename = exePath.split(/[\\/]/).pop() || exePath;
      showBanner(`Launched "${stem}" in VPX 10.9${isPupOff ? ' (PuP Off)' : ''} via ${exeBasename}.`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  function renderM109Inspector(tbl) {
    const panel = document.getElementById('m109-inspector');
    if (!panel) return;
    if (!tbl) {
      panel.innerHTML = '<div class="muted" style="padding:28px 16px; text-align:center;">Select any table on the left to inspect its PuP ON / PuP OFF ScoreView settings and DMD position.</div>';
      return;
    }

    const typeBadge = tbl.is_native_pupdmd
      ? '<span class="badge b-popper">Native PuPDMD</span>'
      : (!tbl.has_dmd
        ? '<span class="badge b-empty">EM / No-DMD</span>'
        : (tbl.uses_vpinmame ? '<span class="badge b-split">PinMAME</span>' : '<span class="badge b-empty">Original DMD</span>'));
    const colorBadge = tbl.has_colorization
      ? `<span class="badge b-ok">Colorized (${esc((tbl.colorization_kind || 'altcolor').toUpperCase())})</span>`
      : '';
    const b2sProBadge = tbl.b2s_is_pro
      ? '<span class="badge b-popper" title="B2S Pro backglass (.B2SPro — DMD positions saved in .B2SPro.displays.xml)">B2SPro</span>'
      : '';
    const vpmuBadge = tbl.uses_vpmu
      ? '<span class="badge b-popper" title="VPMU plugin table (full-screen LCD on ScoreView via ctrl://VPMU)">VPMU</span>'
      : '';
    const popBadge = tbl.in_popper_109 === true
      ? '<span class="badge b-popper">In Popper 10.9</span>'
      : (tbl.in_popper_109 === false ? '<span class="badge b-warn">Not in Popper 10.9</span>' : '');
    const infoBadge = `<button type="button" class="badge ${tbl.has_info ? 'b-ok' : 'b-warn'} insp-badge-btn" id="insp-btn-info-badge" title="View all-sources Table Metadata (.vpx, .info, Popper, VPS)">${tbl.has_info ? '.info' : 'no .info'}</button>`;
    const headMetaPill = '<button type="button" class="badge b-empty insp-badge-btn" id="insp-btn-head-metadata" title="View all-sources Table Metadata (.vpx, .info, Popper, VPS)">Metadata&hellip;</button>';

    // Repairs alert
    let alertHtml = '';
    if (tbl.needs_attention) {
      const details = (tbl.fix_details && tbl.fix_details.length) ? tbl.fix_details : [tbl.attention_reason];
      const isPathOnly = m109IsPathOnlyWarn(tbl);
      const isPacOnly = m109IsPacOnlyWarn(tbl);
      const btnHtml = isPathOnly
        ? ''
        : (isPacOnly
          ? `<button type="button" class="btn-primary btn-sm" id="insp-btn-pac">Fix: Convert .pac&hellip;</button>`
          : `<button type="button" class="btn-primary btn-sm" id="insp-btn-fix">Preview &amp; Fix&hellip;</button>`);
      alertHtml = `
        <div class="insp-alert">
          <div style="font-weight:600; color:var(--warn);">Recommended Repair: ${esc(tbl.attention_reason)}</div>
          <ul>${details.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>
          ${btnHtml}
        </div>
      `;
    }

    // PuP ON + PuP OFF configuration card
    const curEdit = m109CurrentEditableMode(tbl);
    const curFb = m109CurrentFallbackValue(tbl);
    const hasGlobalDmd = Boolean(m109LastData && m109LastData.nixie_defaults && m109LastData.nixie_defaults.has_dmd_default);
    const hasGlobalNoDmd = Boolean(m109LastData && m109LastData.nixie_defaults && m109LastData.nixie_defaults.has_nodmd_default);
    const canVideo = Boolean(tbl.has_dmd && tbl.rom && tbl.bg_media_kind === 'video');
    const canNix = Boolean(tbl.bg_media_kind === 'video' || tbl.bg_media_kind === 'image');

    let pupOnHtml = '';
    if (curEdit !== null) {
      const hasB2s3 = Boolean(tbl.b2s_has_3rd_dmd);
      const canB2sOv = Boolean(tbl.b2s_can_overlay);
      const b2sOptions = hasB2s3
        ? `<option value="b2s-overlay" ${curEdit === 'b2s-overlay' ? 'selected' : ''} ${canB2sOv ? '' : 'disabled'}>3-Screen B2S + DMD Overlay${canB2sOv ? '' : ' — panel too narrow for overlay'}</option>
           <option value="b2s-native" ${curEdit === 'b2s-native' ? 'selected' : ''}>3-Screen B2S Native (No DMD Overlay)</option>`
        : '';
      const globalOptLabel = tbl.has_dmd
        ? (hasGlobalDmd ? 'Use Global Default (LayoutFolder — With-DMD)' : 'Use Global Default (configure in Settings)')
        : (hasGlobalNoDmd ? 'Use Global Default (LayoutFolder — No-DMD)' : 'Use Global Default (configure in Settings)');
      const optOutOption = tbl.has_dmd
        ? `<option value="plain-dmd" ${curEdit === 'plain-dmd' ? 'selected' : ''}>Plain DMD (Skip Global Default)</option>`
        : `<option value="blank-nodmd" ${curEdit === 'blank-nodmd' ? 'selected' : ''}>Blank ScoreView (Opt Out of Default)</option>`;
      const editDefBtn = (tbl.scoreview_mode === 'global-default-dmd' || tbl.scoreview_mode === 'global-default-nodmd')
        ? '<button type="button" class="btn-sm" id="insp-btn-edit-global">Edit Global Default&hellip;</button>'
        : '';
      pupOnHtml = `
        <div class="insp-field">
          <label for="insp-mode-sel"><span><strong>PuP ON (Primary)</strong></span>${editDefBtn}</label>
          <select id="insp-mode-sel">
            ${b2sOptions}
            <option value="pup-video" ${curEdit === 'pup-video' ? 'selected' : ''} ${canVideo ? '' : 'disabled'}>Animated Video (PuP-Pack)${canVideo ? '' : ' — needs ROM + video'}</option>
            <option value="nix" ${curEdit === 'nix' ? 'selected' : ''} ${canNix ? '' : 'disabled'}>Static PNG (.nix) — Table Media${canNix ? '' : ' — no table media'}</option>
            <option value="global-default" ${curEdit === 'global-default' ? 'selected' : ''}>${esc(globalOptLabel)}</option>
            ${optOutOption}
            <option value="none" ${curEdit === 'none' ? 'selected' : ''}>Off (Plain DMD)</option>
          </select>
        </div>
      `;
    } else {
      pupOnHtml = `
        <div class="insp-field">
          <label><span><strong>PuP ON (Primary)</strong></span>${m109ModeBadge(tbl.scoreview_mode)}</label>
          <div class="muted" style="font-size:11.5px;">Managed automatically by this table's real PuP-Pack.</div>
        </div>
      `;
    }

    const showFb = Boolean(tbl.pup_off_supported || curEdit === 'pup-video');
    let pupOffHtml = '';
    if (showFb) {
      const canFbB2s = Boolean(tbl.b2s_fallback_capable);
      const canFbNix = Boolean(canNix);
      pupOffHtml = `
        <div class="insp-field" id="insp-fb-wrap">
          <label for="insp-fb-sel"><span><strong>PuP OFF Fallback</strong> (Backglass / PuP-Off mode) <button type="button" class="info-btn" data-info="pup_off_fallback" title="How PuP-Off fallback priorities work in VPX 10.9" aria-label="How PuP-Off fallback priorities work in VPX 10.9">i</button></span>${m109PupOffBadge(tbl)}</label>
          <select id="insp-fb-sel">
            <option value="auto" ${curFb === 'auto' ? 'selected' : ''}>Auto Cascade (B2S &rarr; Table .nix &rarr; Global Default)</option>
            <option value="b2s" ${curFb === 'b2s' ? 'selected' : ''} ${canFbB2s ? '' : 'disabled'}>3-Screen B2S Overlay${canFbB2s ? '' : ' — no 3-screen B2S'}</option>
            <option value="nix" ${curFb === 'nix' ? 'selected' : ''} ${canFbNix ? '' : 'disabled'}>Static PNG (.nix) — Table Media${canFbNix ? '' : ' — no table media'}</option>
            <option value="global-default" ${curFb === 'global-default' ? 'selected' : ''}>Global Default (LayoutFolder)</option>
            <option value="none" ${curFb === 'none' ? 'selected' : ''}>Off (Plain DMD)</option>
          </select>
        </div>
      `;
    }

    const isSelfContainedB2s = Boolean(tbl.b2s_self_contained && !tbl.has_colorization && !tbl.b2s_can_overlay);
    const canToggleDmd = !tbl.is_native_pupdmd && !isSelfContainedB2s;
    const dmdVisChecked = Boolean(tbl.dmd_visible);
    const dmdVisSub = tbl.is_native_pupdmd
      ? 'Native PuPDMD is drawn by the table script.'
      : (isSelfContainedB2s
        ? 'Self-contained 3-screen B2S scores are built into the .directb2s.'
        : (dmdVisChecked
          ? 'Uncheck to hide the DMD while keeping your ScoreView artwork.'
          : 'DMD is hidden on ScoreView — check to display the DMD.'));
    const dmdToggleHtml = `
      <div class="insp-field" style="margin-top:4px;">
        <label class="toggle" style="font-size:12px; gap:7px; align-items:center; justify-content:flex-start;">
          <input type="checkbox" id="insp-show-dmd" ${dmdVisChecked ? 'checked' : ''} ${canToggleDmd ? '' : 'disabled'}>
          <span><strong>Show DMD on ScoreView</strong></span>
        </label>
        <div class="muted" id="insp-show-dmd-hint" style="font-size:11px; margin-left:22px;">${esc(dmdVisSub)}</div>
      </div>
    `;

    const canSaveConfig = (curEdit !== null) || showFb || canToggleDmd;
    const svConfigCard = `
      <div class="insp-card">
        <div class="insp-card-title">
          <span>ScoreView Configuration</span>
          ${tbl.bg_media_kind ? `<span class="badge b-empty" style="text-transform:none;">Table Media: ${esc(tbl.bg_media_kind)}</span>` : '<span class="muted" style="font-weight:400; text-transform:none;">No table media</span>'}
        </div>
        ${pupOnHtml}
        ${pupOffHtml}
        ${dmdToggleHtml}
        ${canSaveConfig ? `<div class="row" style="justify-content:flex-end; margin-top:2px;"><button type="button" class="btn-primary btn-sm" id="insp-btn-apply-sv">Preview &amp; Apply Changes&hellip;</button></div>` : ''}
      </div>
    `;

    // Inline ScoreView / DMD Position Preview Card (shown for EVERY table, editable or read-only)
    const tgtKeys = Object.keys(tbl.dmd_targets || {});
    let dmdCardHtml = '';
    if (tgtKeys.length > 0) {
      if (!m109InspDmdTarget || !tbl.dmd_targets[m109InspDmdTarget]) {
        m109InspDmdTarget = tgtKeys[0];
      }
      const tInfo = tbl.dmd_targets[m109InspDmdTarget];
      const cw = Math.max(1, Number(tInfo.canvas[0]) || 1920);
      const ch = Math.max(1, Number(tInfo.canvas[1]) || 1080);
      const [rx, ry, rw, rh] = tInfo.rect;
      const pctL = Math.min(100, (rx / cw) * 100).toFixed(2);
      const pctT = Math.min(100, (ry / ch) * 100).toFixed(2);
      const pctW = Math.min(100, (rw / cw) * 100).toFixed(2);
      const pctH = Math.min(100, (rh / ch) * 100).toFixed(2);
      const tabsHtml = tgtKeys.map((k) =>
        `<button type="button" class="pill ${k === m109InspDmdTarget ? 'active' : ''}" data-insp-dmd-tgt="${esc(k)}">${esc(dmdPosTargetLabel(k))}</button>`
      ).join('');
      const prevUrl = tInfo.preview_kind
        ? `/api/manage109/dmd-preview?stem=${encodeURIComponent(tbl.stem)}&target=${encodeURIComponent(m109InspDmdTarget)}&frame=1&_t=${Date.now()}`
        : '';
      const [dispW, dispH] = getTargetDisplaySize(m109InspDmdTarget, cw, ch);
      const maxBoxW = Math.max(120, Math.round(240 * dispW / dispH));
      const padPct = ((dispH / dispW) * 100).toFixed(4);
      const stretchNote = formatDisplayRatioNote(m109InspDmdTarget, cw, ch);
      dmdCardHtml = `
        <div class="insp-card">
          <div class="insp-card-title">
            <span>ScoreView &amp; DMD Preview</span>
            <button type="button" class="btn-primary btn-sm" id="insp-btn-expand-dmd">Visual Editor &amp; Auto-Detect&hellip;</button>
          </div>
          <div class="insp-dmd-wrap" style="max-width:${maxBoxW}px;">
            <div class="insp-dmd-box" style="padding-top:${padPct}%;">
              ${prevUrl ? `<img src="${esc(prevUrl)}" class="dmd-pos-bg" alt="" onerror="this.style.display='none'">` : ''}
              <div class="insp-dmd-rect" style="left:${pctL}%;top:${pctT}%;width:${pctW}%;height:${pctH}%;">${rw}&times;${rh}</div>
            </div>
          </div>
          <div class="row" style="gap:5px; flex-wrap:wrap; justify-content:center;">${tabsHtml}</div>
          <div class="muted" style="font-size:11.5px;">
            Canvas ${cw}&times;${ch}${esc(stretchNote)} &middot; Rect <code>[${rx}, ${ry}, ${rw}, ${rh}]</code>${tInfo.is_pup_fallback ? ' &middot; <strong>PuP-Off fallback</strong>' : ''}
          </div>
        </div>
      `;
    } else if (tbl.scoreview_preview) {
      const pv = tbl.scoreview_preview;
      const cw = Math.max(1, Number((pv.canvas && pv.canvas[0]) || 1920));
      const ch = Math.max(1, Number((pv.canvas && pv.canvas[1]) || 1080));
      const [dispW, dispH] = getTargetDisplaySize(pv.kind, cw, ch);
      const maxBoxW = Math.max(120, Math.round(240 * dispW / dispH));
      const padPct = ((dispH / dispW) * 100).toFixed(4);
      const stretchNote = formatDisplayRatioNote(pv.kind, cw, ch);
      let prevUrl = '';
      if (pv.has_media) {
        if (pv.kind === 'global-dmd') {
          prevUrl = `/api/manage109/preview-default?kind=dmd&_t=${Date.now()}`;
        } else if (pv.kind === 'global-nodmd') {
          prevUrl = `/api/manage109/preview-default?kind=nodmd&_t=${Date.now()}`;
        } else if (pv.kind === 'b2s' || pv.kind === 'nix' || pv.kind === 'pup') {
          prevUrl = `/api/manage109/dmd-preview?stem=${encodeURIComponent(tbl.stem)}&target=${encodeURIComponent(pv.kind)}&frame=1&_t=${Date.now()}`;
        }
      }
      let overlayHtml = '';
      let rectMeta = '';
      if (Array.isArray(pv.rect) && pv.rect.length === 4) {
        const [rx, ry, rw, rh] = pv.rect;
        const pctL = Math.min(100, (rx / cw) * 100).toFixed(2);
        const pctT = Math.min(100, (ry / ch) * 100).toFixed(2);
        const pctW = Math.min(100, (rw / cw) * 100).toFixed(2);
        const pctH = Math.min(100, (rh / ch) * 100).toFixed(2);
        overlayHtml = `<div class="insp-dmd-rect" style="left:${pctL}%;top:${pctT}%;width:${pctW}%;height:${pctH}%;">${rw}&times;${rh}</div>`;
        rectMeta = ` &middot; Rect <code>[${rx}, ${ry}, ${rw}, ${rh}]</code>`;
      } else if (!prevUrl) {
        const emptyLbl = pv.kind === 'blank' ? 'ScoreView Off (Blank)' : (pv.label || 'No Background Image');
        overlayHtml = `<div style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:12px;">${esc(emptyLbl)}</div>`;
      }
      const headRightHtml = pv.edit_global
        ? `<button type="button" class="btn-sm" id="insp-btn-prev-edit-global">Edit Global Default&hellip;</button>`
        : `<span class="badge b-empty" style="text-transform:none;">Read-only</span>`;
      dmdCardHtml = `
        <div class="insp-card">
          <div class="insp-card-title">
            <span>ScoreView Preview &mdash; ${esc(pv.label || '')}</span>
            ${headRightHtml}
          </div>
          <div class="insp-dmd-wrap" style="max-width:${maxBoxW}px;">
            <div class="insp-dmd-box" style="padding-top:${padPct}%;">
              ${prevUrl ? `<img src="${esc(prevUrl)}" class="dmd-pos-bg" alt="" onerror="this.style.display='none'">` : ''}
              ${overlayHtml}
            </div>
          </div>
          <div class="muted" style="font-size:11.5px;">
            Canvas ${cw}&times;${ch}${esc(stretchNote)}${rectMeta}${pv.note ? `<br>${esc(pv.note)}` : ''}
          </div>
        </div>
      `;
    }

    // Priority readout & quick actions footer
    const prioBits = [];
    const svP = (tbl.ini_priorities && tbl.ini_priorities.ScoreView) || {};
    const bgP = (tbl.ini_priorities && tbl.ini_priorities.Backglass) || {};
    Object.entries(svP).forEach(([k, v]) => prioBits.push(`SV.${k}=${v}`));
    Object.entries(bgP).forEach(([k, v]) => prioBits.push(`BG.${k}=${v}`));
    const prioText = prioBits.length ? prioBits.join(' · ') : 'Inherits global VPinballX.ini priorities';

    let quickBtns = `<button type="button" class="btn-sm" id="insp-btn-metadata">Metadata&hellip;</button> <button type="button" class="btn-sm" id="insp-btn-rename-folder">Rename Folder&hellip;</button> <button type="button" class="btn-sm" id="insp-btn-sync-media">Sync Media&hellip;</button> <button type="button" class="btn-sm" id="insp-btn-vpxmedia">VPinPlay Media&hellip;</button>`;
    if (tbl.b2s_overlay_state === 'active') {
      quickBtns += ` <button type="button" class="btn-sm" id="insp-btn-b2s-rm">Remove B2S Overlay&hellip;</button>`;
    } else if (tbl.b2s_overlay_state === 'eligible' || tbl.b2s_overlay_state === 'needs_reapply') {
      quickBtns += ` <button type="button" class="btn-sm" id="insp-btn-b2s-add">Apply B2S Overlay&hellip;</button>`;
    }
    if (tbl.b2s_needs_pro_ini_sync) {
      quickBtns += ` <button type="button" class="btn-sm" id="insp-btn-sync-b2spro">Sync &rarr; [Plugin.B2SPro]&hellip;</button>`;
    }
    if (tbl.has_pac_only) {
      quickBtns += ` <button type="button" class="btn-sm" id="insp-btn-pac-foot">Convert .pac&hellip;</button>`;
    }
    quickBtns += ` <button type="button" class="btn-sm btn-danger" id="insp-btn-delete-table">Delete Table&hellip;</button>`;

    const notesHtml = (tbl.notes && tbl.notes.length)
      ? `<div class="muted" style="font-size:11.5px; line-height:1.4;">${tbl.notes.map((n) => `&bull; ${esc(n)}`).join('<br>')}</div>`
      : '';

    // ROM Alias (pinmame/alias.txt) card
    let romAliasCardHtml = '';
    if (tbl.rom || tbl.rom_alias_lhs || tbl.rom_alias_target || tbl.rom_variant_offer) {
      const offer = tbl.rom_variant_offer || null;
      const lhsDefault = tbl.rom_alias_lhs || tbl.rom || '';
      const rhsDefault = tbl.rom_alias_target || (offer ? (offer.existing_rom || '') : '');
      const cands = Array.isArray(tbl.rom_variant_candidates) ? tbl.rom_variant_candidates : [];
      const candOptsHtml = cands.map((c) => `<option value="${esc(c)}"></option>`).join('');
      let aliasStatusHtml = '';
      if (tbl.rom_alias_target) {
        aliasStatusHtml = `<div class="row" style="gap:6px; align-items:center;"><span class="badge b-ok">Alias: ${esc(lhsDefault)} &rarr; ${esc(tbl.rom_alias_target)}</span></div>`;
      } else if (offer && offer.existing_rom && offer.script_rom) {
        const offerTitle = offer.has_colorization
          ? `Color ROM ${offer.existing_rom} detected`
          : `Variant ROM ${offer.existing_rom} detected (missing ${offer.script_rom}.zip)`;
        aliasStatusHtml = `
          <div class="insp-rom-alias-offer">
            <div><strong style="color:var(--accent);">${esc(offerTitle)}</strong></div>
            <button type="button" class="btn-primary btn-sm" id="insp-btn-quick-rom-alias">Alias ${esc(offer.script_rom)} &rarr; ${esc(offer.existing_rom)}</button>
          </div>
        `;
      } else {
        aliasStatusHtml = '<div class="muted" style="font-size:11.5px;">No ROM alias set in <code>pinmame/alias.txt</code>.</div>';
      }
      romAliasCardHtml = `
        <div class="insp-card">
          <div class="insp-card-title">
            <span>ROM Alias (<code>pinmame/alias.txt</code>)</span>
            <button type="button" class="btn-sm" id="insp-btn-edit-rom-alias">Edit ROM Alias</button>
          </div>
          ${aliasStatusHtml}
          <div id="insp-rom-alias-editor" class="insp-rom-alias-editor" style="display:none;">
            <div class="grid-2" style="gap:6px;">
              <div class="field">
                <label style="font-size:11px;" for="insp-rom-alias-lhs"><span>Script ROM</span></label>
                <input id="insp-rom-alias-lhs" type="text" value="${esc(lhsDefault)}" placeholder="e.g. acd_170h" autocomplete="off" spellcheck="false">
              </div>
              <div class="field">
                <label style="font-size:11px;" for="insp-rom-alias-rhs"><span>Alias Target ROM</span></label>
                <input id="insp-rom-alias-rhs" type="text" list="insp-rom-alias-list" value="${esc(rhsDefault)}" placeholder="e.g. acd_170hc" autocomplete="off" spellcheck="false">
                <datalist id="insp-rom-alias-list">${candOptsHtml}</datalist>
              </div>
            </div>
            <div class="row" style="justify-content:flex-end; gap:6px;">
              ${tbl.rom_alias_target ? '<button type="button" class="btn-sm btn-danger" id="insp-btn-rom-alias-clear">Clear Alias</button>' : ''}
              <button type="button" class="btn-ok btn-sm" id="insp-btn-rom-alias-save">Save Alias</button>
            </div>
          </div>
        </div>
      `;
    }

    // VPS Release Tracking Card (collapsible; collapsed to a 1-line summary by default)
    const vs = tbl.vps_status || {};
    const vpsUrl = vs.vps_id ? vpsGameUrl(vs.vps_id) : '';
    let vpsStatusBadge = '<span class="badge b-empty">VPS Unlinked</span>';
    let vpsSummaryMeta = 'Not linked';
    if (vs.linked) {
      const sumInstVer = vs.installed_version ? formatVerBadge(vs.installed_version) : '';
      if (vs.matched_update_available) {
        vpsStatusBadge = '<span class="badge b-warn">Update</span>';
        const mu0 = vs.matched_update || vs.matched_file || {};
        const muVer0 = mu0.version ? formatVerBadge(mu0.version) : 'newer';
        vpsSummaryMeta = sumInstVer ? `${sumInstVer} \u2192 ${muVer0}` : `\u2192 ${muVer0}`;
      } else if (vs.alt_newer_available) {
        vpsStatusBadge = '<span class="badge b-popper">Newer Alt</span>';
        const altCnt = vs.alt_newer_count || (Array.isArray(vs.alt_newer_releases) ? vs.alt_newer_releases.length : 0);
        vpsSummaryMeta = [sumInstVer, altCnt ? `+${altCnt} alt` : ''].filter(Boolean).join(' \u00b7 ') || 'Linked';
      } else if (vs.matched_file) {
        vpsStatusBadge = '<span class="badge b-ok">Up-to-Date</span>';
        vpsSummaryMeta = sumInstVer || 'Matched';
      } else {
        vpsStatusBadge = '<span class="badge b-empty">VPS Game Only</span>';
        vpsSummaryMeta = sumInstVer || vs.game_name || 'Linked';
      }
    }
    const vpsSummaryLink = vpsUrl
      ? `<a href="${esc(vpsUrl)}" target="_blank" rel="noopener" class="vps-ext-link insp-vps-sum-link" title="Open table on Virtual Pinball Spreadsheet">VPS &#8599;</a>`
      : '';
    let vpsBodyHtml = '';
    if (vs.linked) {
      const mfrYr = [vs.manufacturer || '', vs.year || ''].filter(Boolean).join(' ');
      const mf = vs.matched_file || null;
      const instVerTxt = vs.installed_version ? formatVerBadge(vs.installed_version) : 'Unknown version';
      const relMs = vs.release_date ?? vs.installed_updated_at;
      const relDateStr = relMs ? formatEpochDate(relMs) : '';
      const relDateTxt = relDateStr ? ` &middot; Release: ${esc(relDateStr)}` : '';
      const instAtStr = vs.installed_at ? formatEpochDate(vs.installed_at) : '';
      const instAtTxt = instAtStr ? ` &middot; Installed Date: ${esc(instAtStr)}` : '';
      const manualTag = vs.manual_version ? ' <span class="badge b-empty">manual</span>' : '';
      const matchedAuthors = mf && Array.isArray(mf.authors) && mf.authors.length ? mf.authors.join(', ') : '';
      const matchedRelLine = mf
        ? `Matched release: <strong>${esc(matchedAuthors || 'Unknown author')}</strong>${mf.version ? ` (${esc(formatVerBadge(mf.version))})` : ''}${mf.is_vpu_patch ? ' <span class="badge b-popper">VPU Patch</span>' : ''}`
        : 'Linked to game only (installed release not matched to a VPS file)';
      let updAlertHtml = '';
      if (vs.matched_update_available) {
        const mu = vs.matched_update || vs.matched_file || {};
        const muVer = mu.version ? formatVerBadge(mu.version) : 'newer';
        const muAuthors = Array.isArray(mu.authors) && mu.authors.length ? mu.authors.join(', ') : matchedAuthors;
        const muDate = formatEpochDate(mu.release_date ?? mu.updated_at);
        const muUrl = (Array.isArray(mu.urls) && mu.urls.length) ? mu.urls[0] : '';
        updAlertHtml = `
          <div class="insp-vps-alert-warn">
            <div><strong style="color:var(--warn);">Update Available: ${esc(muVer)}</strong>${muAuthors ? ` by ${esc(muAuthors)}` : ''}${muDate ? ` (${esc(muDate)})` : ''}</div>
            <div class="row" style="gap:6px; flex-wrap:wrap;">
              <button type="button" class="btn-primary btn-sm" id="insp-btn-vps-upgrade">Upgrade to ${esc(muVer)}&hellip;</button>
              <button type="button" class="btn-sm" id="insp-btn-vps-mark-current">Mark Up-to-Date</button>
              ${muUrl ? `<a href="${esc(muUrl)}" target="_blank" rel="noopener" class="muted" style="font-size:11.5px; margin-left:4px;">Download Page &#8599;</a>` : ''}
            </div>
          </div>
        `;
      }
      let altInfoHtml = '';
      if (vs.alt_newer_available && Array.isArray(vs.alt_newer_releases) && vs.alt_newer_releases.length) {
        const altRows = vs.alt_newer_releases.slice(0, 4).map((rel) => {
          const rAuth = Array.isArray(rel.authors) && rel.authors.length ? rel.authors.join(', ') : 'Unknown author';
          const rVer = rel.version ? formatVerBadge(rel.version) : '';
          const rDate = formatEpochDate(rel.release_date ?? rel.updated_at);
          const rPatch = rel.is_vpu_patch ? ' <span class="badge b-popper">VPU Patch</span>' : '';
          return `
            <div class="insp-vps-alt-row">
              <div>
                <strong>${esc(rAuth)}</strong>${rVer ? ` &middot; ${esc(rVer)}` : ''}${rDate ? ` <span class="muted">(${esc(rDate)})</span>` : ''}${rPatch}
              </div>
              <button type="button" class="btn-sm btn-insp-alt-upgrade" data-vps-fid="${esc(rel.file_id || '')}">Install / Upgrade&hellip;</button>
            </div>
          `;
        }).join('');
        let altBaselineNote = '';
        if (!mf && vs.alt_baseline_at) {
          const baseDateStr = formatEpochDate(vs.alt_baseline_at);
          if (baseDateStr) {
            const srcLbl = vs.alt_baseline_source === 'installed_at'
              ? 'installed date'
              : (vs.alt_baseline_source === 'vpx_mtime' ? '.vpx file date' : 'recorded release date');
            altBaselineNote = ` <span class="muted" style="font-size:11.5px; font-weight:400;">(newer than ${esc(srcLbl)} ${esc(baseDateStr)})</span>`;
          }
        }
        altInfoHtml = `
          <div class="insp-vps-info-alt">
            <div><strong style="color:var(--accent);">Newer Alternative VPX Release(s) (${vs.alt_newer_count || vs.alt_newer_releases.length})</strong>${altBaselineNote}</div>
            ${altRows}
          </div>
        `;
      }
      const vpsIdLinkHtml = vpsUrl
        ? `<a href="${esc(vpsUrl)}" target="_blank" rel="noopener" class="vps-ext-link" title="Open table on Virtual Pinball Spreadsheet"><code>${esc(vs.vps_id || '')}</code> &#8599;</a>`
        : `<code>${esc(vs.vps_id || '')}</code>`;
      vpsBodyHtml = `
        <div class="row" style="justify-content:space-between; align-items:baseline; gap:6px; font-size:12.5px;">
          <div><strong>${esc(vs.game_name || tbl.stem)}</strong>${mfrYr ? ` <span class="muted">(${esc(mfrYr)})</span>` : ''}</div>
          ${vpsIdLinkHtml}
        </div>
        <div class="muted" style="font-size:11.5px;">${matchedRelLine}</div>
        <div class="row" style="justify-content:space-between; align-items:center; gap:6px; font-size:12px;">
          <div>Installed: <strong>${esc(instVerTxt)}</strong>${manualTag}<span class="muted">${relDateTxt}${instAtTxt}</span></div>
          <button type="button" class="btn-sm" id="insp-btn-vps-edit-ver" title="Manually update the installed version or dates">Edit Version</button>
        </div>
        <div id="insp-vps-ver-editor" class="insp-vps-ver-edit" style="display:none;">
          <div class="grid-2" style="gap:6px;">
            <div class="field">
              <label style="font-size:11px;"><span>Installed Version</span></label>
              <input id="insp-vps-ver-input" type="text" value="${esc(vs.installed_version || '')}" placeholder="e.g. 1.4.2">
            </div>
            <div class="field">
              <label style="font-size:11px;"><span>Release Date (YYYY-MM-DD)</span></label>
              <input id="insp-vps-date-input" type="text" value="${esc(relDateStr)}" placeholder="YYYY-MM-DD">
            </div>
          </div>
          <div class="field">
            <label style="font-size:11px;"><span>Installed Date (YYYY-MM-DD, opt)</span></label>
            <input id="insp-vps-install-date-input" type="text" value="${esc(instAtStr)}" placeholder="YYYY-MM-DD">
          </div>
          <div class="row" style="justify-content:flex-end; gap:6px;">
            <button type="button" class="btn-sm" id="insp-btn-vps-ver-cancel">Cancel</button>
            <button type="button" class="btn-ok btn-sm" id="insp-btn-vps-ver-save">Save Version</button>
          </div>
        </div>
        ${updAlertHtml}
        ${altInfoHtml}
      `;
    } else {
      vpsBodyHtml = '<div class="muted" style="font-size:12px;">Not linked to a VPS-DB entry yet. Match this table to track author updates &amp; newer VPX rebuilds.</div>';
    }
    const vpsCardHtml = `
      <details class="insp-card insp-vps-details">
        <summary class="insp-vps-summary" title="Click to expand VPS release tracking &amp; upgrade actions">
          <span class="insp-vps-sum-left">
            <span class="insp-vps-caret">&#9656;</span>
            <span class="insp-vps-sum-label">VPS</span>
            ${vpsStatusBadge}
            <span class="insp-vps-sum-meta">${esc(vpsSummaryMeta)}</span>
          </span>
          ${vpsSummaryLink}
        </summary>
        <div class="insp-vps-body">
          ${vpsBodyHtml}
          <div class="row" style="gap:6px; flex-wrap:wrap; justify-content:flex-end;">
            <button type="button" class="btn-sm" id="insp-btn-vps-match">Link / Match VPS&hellip;</button>
            <button type="button" class="btn-primary btn-sm" id="insp-btn-upgrade-table">Upgrade Table&hellip;</button>
          </div>
        </div>
      </details>
    `;

    const playTitle = (appState && appState.vpx109_exe)
      ? `Launch "${tbl.stem}" in VPX 10.9 (${appState.vpx109_exe})`
      : `Launch "${tbl.stem}" in VPX 10.9 (configure VPinballX_BGFX64.exe in Settings if not auto-detected)`;
    const pupOffPlayBtn = tbl.pup_off_supported
      ? '<button type="button" class="btn-sm" id="insp-btn-play-pupoff" title="Launch in VPX 10.9 with PuP disabled (-TableIni [Plugin.PUP] Enable=0) to test PuP-Off fallback">PuP Off</button>'
      : '';

    const inspDispName = m109DisplayName(tbl);
    const inspVpxFile = m109VpxFileLabel(tbl);
    const inspVpxSub = inspVpxFile
      ? `<div class="m109-vpx-sub" title="${esc(inspVpxFile)}">${esc(inspVpxFile)}</div>`
      : '';

    panel.innerHTML = `
      <div class="insp-head">
        <div class="insp-head-row">
          <div style="min-width:0;">
            <div class="insp-title">${esc(inspDispName)}</div>
            ${inspVpxSub}
          </div>
          <div class="insp-play-actions">
            <button type="button" class="btn-sm" id="insp-btn-head-rename" title="Manually rename this table's 10.9 folder, media, .info, and Popper paths">Rename</button>
            <button type="button" class="btn-sm" id="insp-btn-head-edit-info" title="Edit .info metadata and Popper DB fields">Edit .info</button>
            <button type="button" class="btn-ok btn-sm" id="insp-btn-play" title="${esc(playTitle)}">&#9654; Play</button>
            ${pupOffPlayBtn}
          </div>
        </div>
        <div class="insp-meta">
          <code>${esc(tbl.rom || 'no ROM')}</code>
          ${typeBadge}
          ${vpmuBadge}
          ${b2sProBadge}
          ${colorBadge}
          ${infoBadge}
          ${headMetaPill}
          ${popBadge}
          <span class="muted">${tbl.media_count} media</span>
        </div>
      </div>
      ${alertHtml}
      ${romAliasCardHtml}
      ${vpsCardHtml}
      ${svConfigCard}
      ${dmdCardHtml}
      ${notesHtml}
      <div class="insp-foot">
        <code class="muted" style="font-size:11px;">${esc(prioText)}</code>
        <div class="row" style="gap:5px; flex-wrap:wrap;">${quickBtns}</div>
      </div>
    `;

    // Wire Inspector buttons
    panel.querySelector('#insp-btn-play')?.addEventListener('click', (ev) => {
      playTableInVpx109(tbl.stem, false, ev.currentTarget);
    });
    panel.querySelector('#insp-btn-play-pupoff')?.addEventListener('click', (ev) => {
      playTableInVpx109(tbl.stem, true, ev.currentTarget);
    });
    panel.querySelector('#insp-btn-fix')?.addEventListener('click', () => {
      const payload = buildM109FixPayload([tbl]);
      openM109Preview(`Fix "${tbl.stem}"`, tbl.attention_reason || 'Recommended repair', '/api/manage109/display', payload, false);
    });
    const runPac = () => {
      const pk = getPacKey();
      const rmPac = Boolean((document.getElementById('opt-remove_pac') || {}).checked ?? true);
      const saveKey = Boolean((document.getElementById('opt-save_vni_key') || {}).checked);
      openM109Preview(`Convert .pac ("${tbl.stem}")`, 'Decrypts .pac to native .pal + .vni in 10.9 vni/.', '/api/manage109/convert-pac', { pac_key: pk, stems: [tbl.stem], remove_pac: rmPac, save_vni_key: saveKey }, false);
    };
    panel.querySelector('#insp-btn-pac')?.addEventListener('click', runPac);
    panel.querySelector('#insp-btn-pac-foot')?.addEventListener('click', runPac);
    const openGlobalDefaultEditor = () => {
      if (tbl.scoreview_mode === 'global-default-dmd') {
        openGlobalDefaultDmdModal(!getSettingPath('dest_tables'));
      } else {
        switchTab('settings');
        document.getElementById('settings-defaults-box')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    };
    panel.querySelector('#insp-btn-edit-global')?.addEventListener('click', openGlobalDefaultEditor);
    panel.querySelector('#insp-btn-prev-edit-global')?.addEventListener('click', openGlobalDefaultEditor);
    panel.querySelector('#insp-show-dmd')?.addEventListener('change', (ev) => {
      const showDmd = Boolean(ev.target.checked);
      const hintEl = panel.querySelector('#insp-show-dmd-hint');
      if (hintEl) {
        hintEl.textContent = showDmd
          ? 'DMD will be shown on ScoreView when you click Preview & Apply Changes.'
          : 'DMD will be hidden on ScoreView (keeping artwork) when you click Preview & Apply Changes.';
      }
      const modeSel = panel.querySelector('#insp-mode-sel');
      if (modeSel) {
        if (showDmd && modeSel.value === 'b2s-native' && modeSel.querySelector('option[value="b2s-overlay"]:not(:disabled)')) {
          modeSel.value = 'b2s-overlay';
        } else if (!showDmd && modeSel.value === 'b2s-overlay' && modeSel.querySelector('option[value="b2s-native"]')) {
          modeSel.value = 'b2s-native';
        } else if (showDmd && modeSel.value === 'blank-nodmd') {
          modeSel.value = hasGlobalDmd ? 'global-default' : (modeSel.querySelector('option[value="plain-dmd"]') ? 'plain-dmd' : 'none');
        } else if (!showDmd && modeSel.value === 'pup-video') {
          modeSel.value = canNix ? 'nix' : (hasGlobalNoDmd ? 'global-default' : 'none');
        }
      }
    });
    panel.querySelector('#insp-mode-sel')?.addEventListener('change', (ev) => {
      const dmdChk = panel.querySelector('#insp-show-dmd');
      if (!dmdChk || dmdChk.disabled) return;
      const val = ev.target.value;
      if (val === 'b2s-overlay') dmdChk.checked = true;
      else if (val === 'b2s-native' && !tbl.b2s_self_contained) dmdChk.checked = false;
    });
    panel.querySelector('#insp-btn-apply-sv')?.addEventListener('click', () => {
      const modeSel = panel.querySelector('#insp-mode-sel');
      const fbSel = panel.querySelector('#insp-fb-sel');
      const dmdChk = panel.querySelector('#insp-show-dmd');
      let chosenMode = modeSel ? modeSel.value : (tbl.scoreview_mode === 'pup-real' ? 'pup-video' : 'none');
      const chosenFb = fbSel ? fbSel.value : 'auto';
      let dmdOv = null;
      if (dmdChk && !dmdChk.disabled) {
        const showDmd = Boolean(dmdChk.checked);
        if (chosenMode === 'b2s-overlay') {
          dmdOv = 'show';
        } else if (chosenMode === 'b2s-native') {
          dmdOv = 'hide';
        } else {
          if (showDmd && chosenMode === 'blank-nodmd') {
            chosenMode = hasGlobalDmd ? 'global-default' : 'plain-dmd';
          } else if (!showDmd && chosenMode === 'plain-dmd') {
            chosenMode = hasGlobalNoDmd ? 'global-default' : 'blank-nodmd';
          } else if (!showDmd && chosenMode === 'pup-video' && curEdit !== null) {
            chosenMode = canNix ? 'nix' : (hasGlobalNoDmd ? 'global-default' : 'blank-nodmd');
          }
          if (showDmd !== Boolean(tbl.dmd_visible) || showDmd !== Boolean(tbl.has_dmd)) {
            dmdOv = showDmd ? 'show' : 'hide';
          }
        }
      }
      const payload = {
        fulldmd_mode: chosenMode,
        stems: [tbl.stem],
        overrides: { [tbl.stem]: chosenMode },
        pup_off_fallback: chosenFb !== 'none',
        fallback_overrides: { [tbl.stem]: chosenFb },
      };
      if (dmdOv) {
        payload.dmd_overrides = { [tbl.stem]: dmdOv };
      }
      const dmdNote = dmdOv ? ` · DMD: ${dmdOv === 'show' ? 'Shown' : 'Hidden'}` : '';
      openM109Preview(
        `Update ScoreView — "${tbl.stem}"`,
        `PuP ON: ${m109ModeLabel(chosenMode)}${fbSel ? ` · PuP OFF: ${chosenFb}` : ''}${dmdNote}`,
        '/api/manage109/display',
        payload,
        false
      );
    });
    panel.querySelectorAll('[data-insp-dmd-tgt]').forEach((b) => {
      b.addEventListener('click', () => {
        m109InspDmdTarget = b.dataset.inspDmdTgt;
        renderM109Inspector(tbl);
      });
    });
    panel.querySelector('#insp-btn-expand-dmd')?.addEventListener('click', () => {
      openDmdPosModal(tbl, m109InspDmdTarget);
    });
    panel.querySelector('#insp-btn-metadata')?.addEventListener('click', () => {
      openTableMetadataModal(tbl);
    });
    panel.querySelector('#insp-btn-info-badge')?.addEventListener('click', () => {
      openTableMetadataModal(tbl);
    });
    panel.querySelector('#insp-btn-head-metadata')?.addEventListener('click', () => {
      openTableMetadataModal(tbl);
    });
    panel.querySelector('#insp-btn-head-rename')?.addEventListener('click', () => {
      openTableRenameModal('single', { tbl });
    });
    panel.querySelector('#insp-btn-head-edit-info')?.addEventListener('click', () => {
      openInfoEditorModal(tbl);
    });
    panel.querySelector('#insp-btn-rename-folder')?.addEventListener('click', () => {
      openTableRenameModal('single', { tbl });
    });
    panel.querySelector('#insp-btn-sync-media')?.addEventListener('click', () => {
      openMediaSyncModal([tbl.stem]);
    });
    panel.querySelector('#insp-btn-vpxmedia')?.addEventListener('click', () => {
      openVpxMediaPickerModal(tbl);
    });
    panel.querySelector('#insp-btn-delete-table')?.addEventListener('click', () => {
      openDelete109Modal([tbl.folder_name || tbl.stem]);
    });
    panel.querySelector('.insp-vps-sum-link')?.addEventListener('click', (ev) => {
      ev.stopPropagation();
    });
    panel.querySelector('#insp-btn-vps-edit-ver')?.addEventListener('click', () => {
      const ed = panel.querySelector('#insp-vps-ver-editor');
      if (!ed) return;
      const openNow = ed.style.display === 'none';
      ed.style.display = openNow ? 'flex' : 'none';
      if (openNow) panel.querySelector('#insp-vps-ver-input')?.focus();
    });
    panel.querySelector('#insp-btn-vps-ver-cancel')?.addEventListener('click', () => {
      const ed = panel.querySelector('#insp-vps-ver-editor');
      if (ed) ed.style.display = 'none';
    });
    panel.querySelector('#insp-btn-vps-ver-save')?.addEventListener('click', async () => {
      const vs2 = tbl.vps_status || {};
      const mf2 = vs2.matched_file || vs2.matched_update || null;
      const newVer = (panel.querySelector('#insp-vps-ver-input')?.value || '').trim();
      const origRelMs = vs2.release_date ?? vs2.installed_updated_at ?? null;
      const origRelStr = formatEpochDate(origRelMs);
      const newRelStr = (panel.querySelector('#insp-vps-date-input')?.value || '').trim();
      let newRelMs = newRelStr ? parseDateToEpochMs(newRelStr) : null;
      if (newRelStr && newRelMs === null) {
        showBanner('Enter Release Date as YYYY-MM-DD (or leave blank).', 'err');
        return;
      }
      const relUnchanged = newRelStr === origRelStr;
      if (relUnchanged && origRelMs != null) {
        newRelMs = origRelMs;
      }
      const origInstStr = formatEpochDate(vs2.installed_at);
      const newInstStr = (panel.querySelector('#insp-vps-install-date-input')?.value || '').trim();
      let newInstMs = newInstStr ? parseDateToEpochMs(newInstStr) : null;
      if (newInstStr && newInstMs === null) {
        showBanner('Enter Installed Date as YYYY-MM-DD (or leave blank).', 'err');
        return;
      }
      if (newInstStr === origInstStr && vs2.installed_at != null) {
        newInstMs = vs2.installed_at;
      }
      const matchesLiveVer = Boolean(
        mf2 && newVer && mf2.version && normVerJS(newVer) === normVerJS(mf2.version)
      );
      let isManual = true;
      if (matchesLiveVer && (relUnchanged || !newRelStr)) {
        const mfRel = mf2.release_date ?? mf2.updated_at;
        newRelMs = mfRel != null ? mfRel : newRelMs;
        isManual = false;
      }
      const saveBtn = panel.querySelector('#insp-btn-vps-ver-save');
      if (saveBtn) saveBtn.disabled = true;
      try {
        const res = await api('/api/manage109/vps-link', {
          method: 'POST',
          body: JSON.stringify({
            stem: tbl.stem,
            vps_id: vs2.vps_id || '',
            vps_file_id: vs2.vps_file_id || '',
            version: newVer,
            release_date: newRelMs,
            updated_at: newRelMs,
            installed_at: newInstMs,
            manual_version: isManual,
            title_sort_style: getTitleSortStyle(),
            update_popper: false,
          }),
        });
        applyVpsLinkResponseToTable(tbl.stem, res);
        showBanner(`Updated installed version for "${tbl.stem}" to ${newVer ? formatVerBadge(newVer) : '(cleared)'}.`, 'ok');
      } catch (err) {
        showBanner(err.message, 'err');
        if (saveBtn) saveBtn.disabled = false;
      }
    });
    panel.querySelector('#insp-btn-vps-match')?.addEventListener('click', () => {
      openVpsMatchModal(tbl);
    });
    panel.querySelector('#insp-btn-upgrade-table')?.addEventListener('click', () => {
      const vs2 = tbl.vps_status || {};
      startUpgradeFromManage109(tbl, vs2.vps_id || '', vs2.vps_file_id || '');
    });
    panel.querySelector('#insp-btn-vps-upgrade')?.addEventListener('click', () => {
      const vs2 = tbl.vps_status || {};
      const fid = (vs2.matched_update && vs2.matched_update.file_id) || vs2.vps_file_id || '';
      startUpgradeFromManage109(tbl, vs2.vps_id || '', fid);
    });
    panel.querySelector('#insp-btn-vps-mark-current')?.addEventListener('click', async () => {
      const vs2 = tbl.vps_status || {};
      const mu = vs2.matched_update || vs2.matched_file || {};
      const muRel = mu.release_date ?? mu.updated_at ?? null;
      try {
        const res = await api('/api/manage109/vps-link', {
          method: 'POST',
          body: JSON.stringify({
            stem: tbl.stem,
            vps_id: vs2.vps_id || '',
            vps_file_id: vs2.vps_file_id || '',
            version: mu.version || '',
            release_date: muRel,
            updated_at: muRel,
            installed_at: vs2.installed_at ?? null,
            manual_version: false,
            title_sort_style: getTitleSortStyle(),
            update_popper: false,
          }),
        });
        applyVpsLinkResponseToTable(tbl.stem, res);
        showBanner(`Marked "${tbl.stem}" as up-to-date (${formatVerBadge(mu.version || 'latest')}).`, 'ok');
      } catch (err) {
        showBanner(err.message, 'err');
      }
    });
    panel.querySelectorAll('.btn-insp-alt-upgrade').forEach((b) => {
      b.addEventListener('click', () => {
        const vs2 = tbl.vps_status || {};
        startUpgradeFromManage109(tbl, vs2.vps_id || '', b.dataset.vpsFid || '');
      });
    });
    panel.querySelector('#insp-btn-b2s-rm')?.addEventListener('click', () => {
      const rmDesc = tbl.b2s_is_pro
        ? 'Removes the migrator ScoreView DMD entry from .B2SPro.displays.xml (never modifies the .B2SPro file).'
        : 'Strips migrator-embedded <DMD> block and restores original bytes.';
      openM109Preview(`Remove 3-Screen B2S Overlay ("${tbl.stem}")`, rmDesc, '/api/manage109/b2s-overlays', { action: 'remove', stems: [tbl.stem] }, true);
    });
    panel.querySelector('#insp-btn-b2s-add')?.addEventListener('click', () => {
      const addDesc = tbl.b2s_is_pro
        ? 'Writes ScoreView DMD position into .B2SPro.displays.xml (without modifying .directb2s) and activates 3-Screen B2S ScoreView.'
        : 'Embeds <DMD Target="ScoreView"> in 10.9 .directb2s and activates 3-Screen B2S ScoreView.';
      openM109Preview(`Apply 3-Screen B2S Overlay ("${tbl.stem}")`, addDesc, '/api/manage109/display', buildM109FixPayload([tbl]), false);
    });
    panel.querySelector('#insp-btn-sync-b2spro')?.addEventListener('click', () => {
      openM109Preview(
        `Sync [Plugin.B2S] -> [Plugin.B2SPro] ("${tbl.stem}")`,
        'Mirrors per-table [Plugin.B2S] overrides into [Plugin.B2SPro] (keeps [Plugin.B2S] intact).',
        '/api/manage109/sync-b2spro-inis',
        { stems: [tbl.stem] },
        true
      );
    });

    const submitM109RomAlias = async (scriptRom, targetRom, triggerBtn) => {
      if (triggerBtn) triggerBtn.disabled = true;
      try {
        const res = await api('/api/manage109/rom-alias', {
          method: 'POST',
          body: JSON.stringify({
            stem: tbl.stem,
            script_rom: scriptRom,
            target_rom: targetRom,
          }),
        });
        m109ActiveStem = tbl.stem;
        if (res.scan) {
          renderM109Table(res.scan);
        } else if (res.table) {
          const idx = m109Tables.findIndex((t) => t.stem === tbl.stem);
          if (idx >= 0) m109Tables[idx] = res.table;
          renderM109Rows();
        }
        const effTarget = (res.target_rom !== undefined ? res.target_rom : targetRom) || '';
        const effScript = (res.script_rom || scriptRom || tbl.rom || '').trim();
        if (effTarget) {
          const extras = [];
          if (res.copied_rom_zip) extras.push(`copied ${res.copied_rom_zip} from Central ROMs`);
          if (Array.isArray(res.synced_assets) && res.synced_assets.length) {
            extras.push(`mirrored ${res.synced_assets.join(', ')} for VPX 10.9 plugins`);
          }
          const extraNote = extras.length ? ` (${extras.join('; ')})` : '';
          showBanner(`Saved ROM alias for "${tbl.stem}": ${effScript} -> ${effTarget}${extraNote}.`, 'ok');
        } else {
          showBanner(`Cleared ROM alias for "${tbl.stem}".`, 'ok');
        }
      } catch (err) {
        showBanner(err.message, 'err');
        if (triggerBtn) triggerBtn.disabled = false;
      }
    };
    panel.querySelector('#insp-btn-quick-rom-alias')?.addEventListener('click', (ev) => {
      const offer = tbl.rom_variant_offer;
      if (!offer) return;
      submitM109RomAlias(offer.script_rom || tbl.rom_alias_lhs || tbl.rom || '', offer.existing_rom || '', ev.currentTarget);
    });
    panel.querySelector('#insp-btn-edit-rom-alias')?.addEventListener('click', () => {
      const ed = panel.querySelector('#insp-rom-alias-editor');
      if (!ed) return;
      const openNow = ed.style.display === 'none';
      ed.style.display = openNow ? 'flex' : 'none';
      if (openNow) panel.querySelector('#insp-rom-alias-rhs')?.focus();
    });
    panel.querySelector('#insp-btn-rom-alias-save')?.addEventListener('click', (ev) => {
      const lhs = (panel.querySelector('#insp-rom-alias-lhs')?.value || '').trim();
      const rhs = (panel.querySelector('#insp-rom-alias-rhs')?.value || '').trim();
      if (!lhs) {
        showBanner('Enter a Script ROM name.', 'err');
        return;
      }
      submitM109RomAlias(lhs, rhs, ev.currentTarget);
    });
    panel.querySelector('#insp-btn-rom-alias-clear')?.addEventListener('click', (ev) => {
      const lhs = (panel.querySelector('#insp-rom-alias-lhs')?.value || tbl.rom_alias_lhs || tbl.rom || '').trim();
      submitM109RomAlias(lhs, '', ev.currentTarget);
    });
    panel.querySelectorAll('#insp-rom-alias-lhs, #insp-rom-alias-rhs').forEach((inp) => {
      inp.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          panel.querySelector('#insp-btn-rom-alias-save')?.click();
        }
      });
    });
  }

  function renderM109Rows() {
    const vis = m109FilteredTables();
    const tbody = document.getElementById('m109-rows');
    if (!vis.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="muted" style="text-align:center; padding:18px;">No matching 10.9 tables.</td></tr>';
      updateM109SelectionSummary();
      renderM109Inspector(null);
      return;
    }
    if (!vis.some((t) => t.stem === m109ActiveStem)) {
      m109ActiveStem = vis[0].stem;
    }
    tbody.innerHTML = vis.map((t) => {
      const checked = m109Selected.has(t.stem) ? 'checked' : '';
      const activeCls = t.stem === m109ActiveStem ? 'is-active' : '';
      const subBits = [];
      if (t.rom) {
        subBits.push(
          t.rom_alias_target
            ? `<code>${esc(t.rom)} &rarr; ${esc(t.rom_alias_target)}</code>`
            : `<code>${esc(t.rom)}</code>`
        );
      } else if (!t.has_dmd) {
        subBits.push('<span>EM / No-DMD</span>');
      }
      if (t.rom_variant_offer && !t.rom_alias_target) {
        const offerTip = t.rom_variant_offer.reason || `Alias ${t.rom_variant_offer.script_rom} -> ${t.rom_variant_offer.existing_rom}`;
        subBits.push(`<span class="badge b-warn" title="${esc(offerTip)}">ROM Alias</span>`);
      }
      if (t.has_pac_only) subBits.push('<span class="badge b-warn">.pac</span>');
      if (t.uses_vpmu) subBits.push('<span class="badge b-popper" title="VPMU plugin table (full-screen LCD on ScoreView via ctrl://VPMU)">VPMU</span>');
      if (t.b2s_is_pro) subBits.push('<span class="badge b-popper" title="B2S Pro backglass (.B2SPro)">B2SPro</span>');
      if ((t.long_path_count || 0) > 0) subBits.push('<span class="badge b-warn">260+ path</span>');
      if (t.vps_status && t.vps_status.matched_update_available) {
        const uVer = (t.vps_status.matched_update && t.vps_status.matched_update.version)
          || (t.vps_status.matched_file && t.vps_status.matched_file.version) || '';
        const uTxt = uVer ? `Update ${formatVerBadge(uVer)}` : 'Update';
        subBits.push(`<span class="badge b-warn">${esc(uTxt)}</span>`);
      }
      if (t.vps_status && t.vps_status.alt_newer_available) {
        let altTip = 'Newer alternative VPX release(s) available on VPS';
        if (!t.vps_status.matched_file && t.vps_status.alt_baseline_at) {
          const bd = formatEpochDate(t.vps_status.alt_baseline_at);
          const bl = t.vps_status.alt_baseline_source === 'installed_at'
            ? 'installed date'
            : (t.vps_status.alt_baseline_source === 'vpx_mtime' ? '.vpx file date' : 'release date');
          if (bd) altTip = `Newer VPX release(s) on VPS since ${bl} (${bd})`;
        }
        subBits.push(`<span class="badge b-popper" title="${esc(altTip)}">Newer alt</span>`);
      }
      if (m109IsVpsGameOnly(t)) {
        subBits.push('<span class="badge b-empty" title="Matched to VPS game only (no specific table release linked)">VPS Game Only</span>');
      }
      if (t.needs_attention) subBits.push(`<span style="color:var(--warn);">&#9888; ${esc(t.attention_reason)}</span>`);
      const dispName = m109DisplayName(t);
      const vpxFile = m109VpxFileLabel(t);
      const vpxSubHtml = vpxFile
        ? `<div class="m109-vpx-sub" title="${esc(vpxFile)}">${esc(vpxFile)}</div>`
        : '';
      return `<tr class="${activeCls}" data-stem="${esc(t.stem)}">
        <td class="chk-col"><input type="checkbox" class="m109-row-chk" data-stem="${esc(t.stem)}" ${checked}></td>
        <td>
          <div><strong>${esc(dispName)}</strong></div>
          ${vpxSubHtml}
          ${subBits.length ? `<div class="sub" style="margin-top:2px;">${subBits.join(' &middot; ')}</div>` : ''}
        </td>
        <td>${m109ModeBadge(t.scoreview_mode)}</td>
        <td>${m109PupOffBadge(t)}</td>
      </tr>`;
    }).join('');

    tbody.querySelectorAll('tr[data-stem]').forEach((row) => {
      row.addEventListener('click', (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest('input.m109-row-chk')) return;
        m109ActiveStem = row.dataset.stem;
        tbody.querySelectorAll('tr[data-stem]').forEach((r) => r.classList.toggle('is-active', r.dataset.stem === m109ActiveStem));
        const tbl = m109Tables.find((x) => x.stem === m109ActiveStem);
        renderM109Inspector(tbl || null);
      });
    });
    tbody.querySelectorAll('.m109-row-chk').forEach((chk) => {
      chk.addEventListener('change', () => {
        if (chk.checked) m109Selected.add(chk.dataset.stem);
        else m109Selected.delete(chk.dataset.stem);
        updateM109SelectionSummary();
      });
    });
    updateM109SelectionSummary();
    const activeTbl = vis.find((t) => t.stem === m109ActiveStem) || vis[0];
    renderM109Inspector(activeTbl);
  }

  // Keyboard Up/Down navigation through the left master list
  document.addEventListener('keydown', (ev) => {
    if (document.getElementById('tab-manage')?.style.display === 'none') return;
    if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
    if (document.querySelector('.modal-backdrop.open')) return;
    const tag = (document.activeElement && document.activeElement.tagName) || '';
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(tag)) return;
    const vis = m109FilteredTables();
    if (!vis.length) return;
    const idx = vis.findIndex((t) => t.stem === m109ActiveStem);
    const nextIdx = ev.key === 'ArrowDown' ? Math.min(vis.length - 1, idx + 1) : Math.max(0, idx - 1);
    if (nextIdx !== idx) {
      ev.preventDefault();
      m109ActiveStem = vis[nextIdx].stem;
      renderM109Rows();
      document.querySelector(`#m109-rows tr[data-stem="${CSS.escape(m109ActiveStem)}"]`)?.scrollIntoView({ block: 'nearest' });
    }
  });

  let m109AutoCacheDest = '';

  async function tryLoadM109Cached(opts) {
    const silent = Boolean(opts && opts.silent);
    if (m109Tables.length > 0) return;
    const dest = getSettingPath('dest_tables');
    if (!dest || m109AutoCacheDest === dest) return;
    m109AutoCacheDest = dest;
    try {
      const res = await api('/api/manage109/scan', {
        method: 'POST',
        body: JSON.stringify({
          dest_tables: dest,
          popper_media: getSettingPath('source_popper_media'),
          popper_db: getSettingPath('source_popper_db'),
          dmd_origin: ((document.getElementById('opt-dmd_origin') || {}).value || '').trim(),
          cabinet_profile: getCabinetProfile(),
          cached_only: true,
        }),
      });
      if (res && res.loaded && Array.isArray(res.tables) && res.tables.length > 0 && m109Tables.length === 0) {
        renderM109Table(res);
        if (!silent) {
          showBanner(`Loaded ${res.counts.total} cached table(s) from previous scan — click Rescan to check for disk changes.`, 'info');
        }
      }
    } catch (_err) {
      // Ignore quietly when dest folder doesn't exist yet or has no cache
    }
  }

  async function runM109Scan(opts) {
    const forceFull = Boolean(opts && opts.forceFull);
    hideBanner();
    const btn = document.getElementById('btn-m109-scan');
    const rescanBtn = document.getElementById('btn-m109-rescan');
    const rescanToggle = document.getElementById('btn-m109-rescan-toggle');
    const fullBtn = document.getElementById('btn-m109-full-rescan');
    if (btn) { btn.disabled = true; btn.textContent = forceFull ? 'Full Rescanning...' : 'Scanning...'; }
    if (rescanBtn) { rescanBtn.disabled = true; if (!forceFull) rescanBtn.textContent = 'Scanning...'; }
    if (rescanToggle) rescanToggle.disabled = true;
    if (fullBtn) { fullBtn.disabled = true; if (forceFull) fullBtn.innerHTML = 'Full Rescanning... <span class="muted">(ignore cache)</span>'; }
    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/scan', {
        method: 'POST',
        body: JSON.stringify({
          dest_tables: getSettingPath('dest_tables'),
          popper_media: getSettingPath('source_popper_media'),
          popper_db: getSettingPath('source_popper_db'),
          dmd_origin: ((document.getElementById('opt-dmd_origin') || {}).value || '').trim(),
          cabinet_profile: getCabinetProfile(),
          force_full: forceFull,
          async: true,
        }),
      });
      if (res.job) {
        if (appState) appState.job = res.job;
        updateProgressUI(res.job);
        if (pollTimer) clearTimeout(pollTimer);
        pollJob();
      } else {
        renderM109Table(res);
        const st = res.scan_stats || {};
        const msg = forceFull
          ? `Full rescan complete: ${res.counts.total} table(s) in ${res.dest_tables}.`
          : (st.cached > 0
            ? `Scanned ${res.counts.total} table(s) (${st.scanned || 0} updated, ${st.cached} cached).`
            : `Scanned ${res.counts.total} table(s) in ${res.dest_tables}.`);
        showBanner(msg, 'ok');
        if (btn) { btn.disabled = false; btn.textContent = 'Scan 10.9 Tables'; }
        if (rescanBtn) { rescanBtn.disabled = false; rescanBtn.textContent = 'Rescan'; }
        if (rescanToggle) rescanToggle.disabled = false;
        if (fullBtn) { fullBtn.disabled = false; fullBtn.innerHTML = 'Full Rescan <span class="muted">(ignore cache)</span>'; }
      }
    } catch (err) {
      showBanner(err.message, 'err');
      if (btn) { btn.disabled = false; btn.textContent = 'Scan 10.9 Tables'; }
      if (rescanBtn) { rescanBtn.disabled = false; rescanBtn.textContent = 'Rescan'; }
      if (rescanToggle) rescanToggle.disabled = false;
      if (fullBtn) { fullBtn.disabled = false; fullBtn.innerHTML = 'Full Rescan <span class="muted">(ignore cache)</span>'; }
    }
  }

  function renderM109PlanPreviewHtml(tablesList, emptyMsg) {
    if (!tablesList || !tablesList.length) {
      return `<div class="muted">${esc(emptyMsg || 'All selected tables are already up to date — no changes needed.')}</div>`;
    }
    const totalOps = tablesList.reduce((acc, t) => acc + (t.items ? t.items.length : 0), 0);
    const itemsHtml = tablesList.map((t) => {
      const ops = (t.items || []).map((it) =>
        `<li><span class="act act-${esc(it.action.toLowerCase())}">${esc(it.action)}</span> <code>${esc(it.name)}</code> <span class="muted">&mdash; ${esc(it.note)}</span></li>`
      ).join('');
      const warns = (t.warnings || []).map((w) => `<li style="color:var(--warn);">WARN: ${esc(w)}</li>`).join('');
      return `<details class="modal-asset-item"><summary><strong>${esc(t.stem)}</strong> <span class="muted">(${(t.items || []).length} action(s))</span></summary><ul class="xfer-list">${ops}${warns}</ul></details>`;
    }).join('');
    return `<div><strong>${tablesList.length}</strong> table(s) &middot; <strong>${totalOps}</strong> file action(s) planned:</div><div class="modal-asset-list">${itemsHtml}</div>`;
  }

  async function openM109Preview(title, sub, endpoint, payload, isB2s) {
    hideBanner();
    m109PendingAction = { endpoint, payload, isB2s };
    document.getElementById('m109-modal-title').textContent = title;
    document.getElementById('m109-modal-sub').textContent = sub;
    document.getElementById('m109-modal-details').innerHTML = '<div class="muted">Computing dry-run preview&hellip;</div>';
    const goBtn = document.getElementById('btn-m109-modal-go');
    goBtn.disabled = true;
    document.getElementById('manage-preview-modal').classList.add('open');
    try {
      const res = await api(endpoint, { method: 'POST', body: JSON.stringify({ ...payload, dry_run: true }) });
      if (isB2s) {
        const det = (res.result && res.result.details) || [];
        const cnt = (res.result && res.result.counts) || {};
        const actionable = (cnt.applied || 0) + (cnt.removed || 0);
        const isIniSync = endpoint === '/api/manage109/sync-b2spro-inis';
        const emptyMsg = isIniSync
          ? 'No [Plugin.B2S] overrides need mirroring into [Plugin.B2SPro] on the selected tables.'
          : 'No 3-screen B2S overlays to change on the selected tables.';
        const lines = det.length
          ? `<ul class="xfer-list">${det.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>`
          : `<div class="muted">${emptyMsg}</div>`;
        const summaryHtml = isIniSync
          ? `<div>To sync: <strong>${cnt.applied || 0}</strong> &middot; Skipped: ${cnt.skipped || 0} &middot; Errors: ${cnt.errors || 0}</div>`
          : `<div>Applied/Planned: <strong>${cnt.applied || 0}</strong> &middot; Removed: <strong>${cnt.removed || 0}</strong> &middot; Already present: ${cnt.already_present || 0} &middot; Skipped: ${cnt.skipped || 0}</div>`;
        document.getElementById('m109-modal-details').innerHTML = summaryHtml + lines;
        goBtn.disabled = actionable === 0;
      } else {
        const tbls = (res.result && res.result.tables) || [];
        document.getElementById('m109-modal-details').innerHTML = renderM109PlanPreviewHtml(tbls);
        const totalOps = tbls.reduce((acc, t) => acc + (t.items ? t.items.length : 0), 0);
        goBtn.disabled = totalOps === 0;
      }
    } catch (err) {
      document.getElementById('m109-modal-details').innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
    }
  }

  document.getElementById('btn-m109-scan')?.addEventListener('click', () => runM109Scan());
  document.getElementById('btn-m109-rescan')?.addEventListener('click', () => {
    closeAllM109Menus();
    runM109Scan();
  });
  document.getElementById('btn-m109-full-rescan')?.addEventListener('click', () => {
    closeAllM109Menus();
    runM109Scan({ forceFull: true });
  });
  document.getElementById('btn-m109-cancel')?.addEventListener('click', async () => {
    try { await api('/api/cancel', { method: 'POST', body: '{}' }); } catch (_e) {}
  });
  document.getElementById('m109-q')?.addEventListener('input', renderM109Rows);
  document.getElementById('m109-chk-master')?.addEventListener('change', (ev) => {
    const vis = m109FilteredTables();
    vis.forEach((t) => { if (ev.target.checked) m109Selected.add(t.stem); else m109Selected.delete(t.stem); });
    renderM109Rows();
  });
  document.getElementById('btn-m109-sel-vis')?.addEventListener('click', () => {
    m109FilteredTables().forEach((t) => m109Selected.add(t.stem));
    renderM109Rows();
  });
  document.getElementById('btn-m109-desel-vis')?.addEventListener('click', () => {
    m109Selected.clear();
    renderM109Rows();
  });

  // Save Global Defaults ([Plugin.Nixie] LayoutFolder)
  document.getElementById('btn-settings-save-defaults')?.addEventListener('click', async () => {
    hideBanner();
    const btn = document.getElementById('btn-settings-save-defaults');
    btn.disabled = true;
    try {
      if (settingsDirty) await syncSettingsToServer();
      const defDmd = (document.getElementById('opt-default_dmd_bg').value || '').trim();
      const defNo = (document.getElementById('opt-default_nodmd_bg').value || '').trim();
      const pupOff = Boolean((document.getElementById('opt-pup_off_fallback') || {}).checked);
      const savedRect = parseDefaultDmdRectOption();
      const payload = {
        default_dmd_bg: defDmd,
        default_nodmd_bg: defNo,
        pup_off_fallback: pupOff,
        update_vpx109_ini: true,
        dry_run: false,
      };
      if (savedRect) payload.dmd_rect = savedRect;
      const res = await api('/api/manage109/global-defaults', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res.options && appState) appState.options = Object.assign(appState.options || {}, res.options);
      if (res.scan) {
        renderM109Table(res.scan);
      } else {
        m109LastData = Object.assign(m109LastData || {}, { nixie_defaults: res.nixie_defaults });
        if (appState) appState.nixie_defaults = res.nixie_defaults;
        renderSettingsDefaultsStatus(m109LastData);
      }
      refreshDefaultDmdRectHints();
      refreshTabSummaries();
      const iniNote = res.ini_updated ? ` Updated [Plugin.Nixie] LayoutFolder in VPinballX.ini (backup: ${res.ini_backup}).` : '';
      const warnNote = (res.warnings && res.warnings.length) ? ` Note: ${res.warnings[0]}` : '';
      showBanner(`Saved Global Default ScoreView backgrounds in ${res.layout_folder}.${iniNote}${warnNote}`, (res.warnings && res.warnings.length) ? 'info' : 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    } finally {
      btn.disabled = false;
    }
  });

  function openGlobalDefaultDmdModal(deferSave) {
    const nd = (m109LastData && m109LastData.nixie_defaults) || (appState && appState.nixie_defaults) || {};
    const defCut = (m109LastData && m109LastData.default_cutout) || [1920, 1080, 72, 588, 1776, 444];
    const cw = (nd.canvas_size && nd.canvas_size[0]) || defCut[0] || 1920;
    const ch = (nd.canvas_size && nd.canvas_size[1]) || defCut[1] || 1080;
    const optRect = parseDefaultDmdRectOption();
    const stagedRect = (nd.dmd_rect && nd.dmd_rect.length === 4) ? nd.dmd_rect : null;
    const rect = optRect || stagedRect || [defCut[2], defCut[3], defCut[4], defCut[5]];
    const hasExplicitRect = Boolean(optRect || stagedRect);
    const pseudoTbl = {
      stem: 'Global Default (default-dmd.nix)',
      dmd_targets: {
        nix: {
          canvas: [cw, ch],
          rect: [rect[0], rect[1], rect[2], rect[3]],
          preview_kind: 'image',
          preview_label: 'default_dmd',
          is_pup_fallback: false,
        },
      },
    };
    m109DmdPosCtx = {
      tbl: pseudoTbl,
      target: 'nix',
      isGlobalDefault: true,
      deferSave: Boolean(deferSave),
      hasExplicitRect,
    };
    document.getElementById('dmd-pos-title').textContent = 'Position Global Default DMD (default-dmd.nix)';
    document.getElementById('dmd-pos-sub').textContent = deferSave
      ? 'Drag, resize, or Auto-Detect the DMD cutout for your Default With-DMD background. Saved into your settings and written to default-dmd.nix when you migrate or save defaults.'
      : 'Drag, resize, or Auto-Detect the DMD cutout for your centralized Default With-DMD background. Writes default-dmd.nix into NixieLayouts immediately.';
    const applyBtn = document.getElementById('btn-dmd-pos-apply');
    applyBtn.textContent = deferSave ? 'Use This Position' : 'Apply Position';
    applyBtn.disabled = false;
    document.getElementById('m109-dmd-pos-modal').classList.add('open');
    renderDmdPosTarget('nix');
  }
  document.getElementById('btn-settings-pos-default-dmd')?.addEventListener('click', () => {
    openGlobalDefaultDmdModal(!getSettingPath('dest_tables'));
  });

  // Unified Manage 10.9 dropdown menus & Bulk/Selection action dispatcher
  const m109Dropdowns = [
    { toggleId: 'btn-m109-rescan-toggle', menuId: 'm109-rescan-menu' },
    { toggleId: 'btn-m109-popper-toggle', menuId: 'm109-popper-menu' },
    { toggleId: 'btn-m109-bulk-toggle', menuId: 'm109-bulk-menu' },
  ];
  function closeAllM109Menus(exceptMenuId) {
    m109Dropdowns.forEach(({ toggleId, menuId }) => {
      if (exceptMenuId && menuId === exceptMenuId) return;
      document.getElementById(menuId)?.classList.remove('open');
      document.getElementById(toggleId)?.setAttribute('aria-expanded', 'false');
    });
  }
  m109Dropdowns.forEach(({ toggleId, menuId }) => {
    const toggleBtn = document.getElementById(toggleId);
    const menuEl = document.getElementById(menuId);
    if (!toggleBtn || !menuEl) return;
    toggleBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const willOpen = !menuEl.classList.contains('open');
      closeAllM109Menus();
      if (willOpen) {
        if (menuId === 'm109-bulk-menu' || menuId === 'm109-popper-menu') {
          updateM109SelectionSummary();
        }
        menuEl.classList.add('open');
        toggleBtn.setAttribute('aria-expanded', 'true');
      }
    });
  });
  document.addEventListener('click', (ev) => {
    if (!ev.target.closest('.m109-menu-wrap')) {
      closeAllM109Menus();
    }
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') closeAllM109Menus();
  });

  document.querySelectorAll('#tab-manage [data-bulk]').forEach((item) => {
    item.addEventListener('click', () => {
      closeAllM109Menus();
      const act = item.dataset.bulk;
      const targets = m109TargetTables();
      if (act === 'fix-attention') {
        const fixTables = targets.filter((t) => t.needs_attention && !m109IsPathOnlyWarn(t) && !m109IsPacOnlyWarn(t));
        if (!fixTables.length) { showBanner('No Display / INI / Alias fixes needed on selected tables.', 'info'); return; }
        openM109Preview(`Fix ${fixTables.length} Attention Table(s)`, 'Applies recommended VPX 10.9 repairs without changing FullDMD modes.', '/api/manage109/display', buildM109FixPayload(fixTables), false);
      } else if (act === 'switch-fulldmd') {
        const sub = document.getElementById('m109-bulk-switch-sub');
        const cb = document.getElementById('m109-bulk-pup-off');
        if (sub) sub.textContent = `Applies to ${targets.length} targeted table(s). 3-Screen B2S and real PuP-Pack primaries stay intact while gaining optional PuP-Off fallback.`;
        if (cb) cb.checked = Boolean((document.getElementById('opt-pup_off_fallback') || {}).checked);
        document.getElementById('m109-bulk-switch-modal').classList.add('open');
      } else if (act === 'reset-global-default') {
        const stems = targets.filter((t) => m109CurrentEditableMode(t) !== null).map((t) => t.stem);
        if (!stems.length) { showBanner('No eligible tables selected to reset to Global Default.', 'info'); return; }
        const ov = Object.fromEntries(stems.map((s) => [s, 'global-default']));
        openM109Preview(`Reset ${stems.length} Table(s) to Global Default`, 'Removes migrator per-table .nix / synthetic FullDMD packs so tables inherit centralized [Plugin.Nixie] LayoutFolder.', '/api/manage109/display', { fulldmd_mode: 'global-default', stems, overrides: ov }, false);
      } else if (act === 'b2s-reapply') {
        const stems = targets.filter((t) => t.b2s_overlay_state === 'eligible' || t.b2s_overlay_state === 'needs_reapply').map((t) => t.stem);
        if (!stems.length) { showBanner('No 3-screen B2S tables need an overlay applied.', 'info'); return; }
        openM109Preview(`Apply 3-Screen B2S Overlays (${stems.length})`, 'Embeds <DMD Target="ScoreView"> into eligible/updated 3-screen .directb2s files.', '/api/manage109/b2s-overlays', { action: 'reapply', stems }, true);
      } else if (act === 'b2s-remove') {
        const stems = targets.filter((t) => t.b2s_overlay_state === 'active').map((t) => t.stem);
        if (!stems.length) { showBanner('No removable migrator B2S overlays on selected tables.', 'info'); return; }
        openM109Preview(`Remove 3-Screen B2S Overlays (${stems.length})`, 'Strips migrator-embedded <DMD> blocks and restores exact original bytes.', '/api/manage109/b2s-overlays', { action: 'remove', stems }, true);
      } else if (act === 'sync-b2spro-inis') {
        const needStems = targets.filter((t) => t.b2s_needs_pro_ini_sync).map((t) => t.stem);
        const stems = needStems.length ? needStems : targets.map((t) => t.stem);
        if (!stems.length) { showBanner('No tables targeted for [Plugin.B2SPro] INI sync.', 'info'); return; }
        openM109Preview(`Mirror [Plugin.B2S] -> [Plugin.B2SPro] INIs (${stems.length})`, 'Mirrors per-table [Plugin.B2S] overrides into [Plugin.B2SPro] in <Table>.ini (keeps [Plugin.B2S] intact).', '/api/manage109/sync-b2spro-inis', { stems }, true);
      } else if (act === 'media-sync-2way') {
        const stems = targets.map((t) => t.stem);
        if (!stems.length) { showBanner('No tables targeted for media sync.', 'info'); return; }
        openMediaSyncModal(stems);
      } else if (act === 'sync-media') {
        const stems = targets.map((t) => t.stem);
        if (!stems.length) return;
        openM109Preview('Sync Popper Media & .info Files', `Target: ${stems.length} 10.9 table(s).`, '/api/manage109/sync-media', { stems, update_media: true, skip_menu_media: false, title_sort_style: getTitleSortStyle(), hardlink_media: Boolean(collectOptions().hardlink_media) }, false);
      } else if (act === 'vpxmedia-bulk-fill') {
        const stems = targets.map((t) => t.folder_name || t.stem);
        if (!stems.length) { showBanner('No tables targeted for VPinPlay Media bulk fill.', 'info'); return; }
        openVpxMediaBulkModal(stems);
      } else if (act === 'bulk-rename-tables') {
        const stems = targets.map((t) => t.folder_name || t.stem);
        if (!stems.length) { showBanner('No tables targeted for rename.', 'info'); return; }
        openTableRenameModal('bulk', {
          stems,
          style: collectOptions().library_sort_tables ? 'library' : 'strict',
        });
      } else if (act === 'popper-add') {
        document.getElementById('popper-modal').classList.add('open');
        loadPopperPreview();
      } else if (act === 'popper-repair-gamenames') {
        openPopperRepairModal();
      } else if (act === 'popper-launch-script') {
        openPopperLaunchScriptModal();
      } else if (act === 'convert-pac') {
        const stems = targets.filter((t) => t.has_pac_only).map((t) => t.stem);
        if (!stems.length) { showBanner('No encrypted .pac files found on selected tables.', 'info'); return; }
        const pk = getPacKey();
        const rmPac = Boolean((document.getElementById('opt-remove_pac') || {}).checked ?? true);
        const saveKey = Boolean((document.getElementById('opt-save_vni_key') || {}).checked);
        openM109Preview(`Convert Encrypted .pac (${stems.length})`, 'Decrypts .pac files in vni/ into native .pal + .vni via tools/pac_convert.py.', '/api/manage109/convert-pac', { pac_key: pk, stems, remove_pac: rmPac, save_vni_key: saveKey }, false);
      } else if (act === 'dof-sync') {
        promptDofConfigSync();
      } else if (act === 'delete-tables') {
        const checked = m109FilteredTables().filter((t) => m109Selected.has(t.stem));
        if (!checked.length) { showBanner('Check one or more tables to delete.', 'info'); return; }
        openDelete109Modal(checked.map((t) => t.folder_name || t.stem));
      } else if (act === 'deleted-trash') {
        openTrash109Modal();
      }
    });
  });

  document.getElementById('btn-m109-bulk-switch-cancel')?.addEventListener('click', () => {
    document.getElementById('m109-bulk-switch-modal').classList.remove('open');
  });
  document.getElementById('btn-m109-bulk-switch-go')?.addEventListener('click', () => {
    const mode = document.getElementById('m109-fulldmd-mode').value;
    const pupOff = document.getElementById('m109-bulk-pup-off').checked;
    const stems = m109TargetTables().map((t) => t.stem);
    document.getElementById('m109-bulk-switch-modal').classList.remove('open');
    if (!stems.length) return;
    openM109Preview(
      `Switch ${stems.length} Table(s) → ${m109ModeLabel(mode)}`,
      `PuP-Off fallback: ${pupOff ? 'Enabled (B2S → Static .nix → Global Default)' : 'Disabled'}. Existing DMD cutouts are preserved.`,
      '/api/manage109/display',
      { fulldmd_mode: mode, stems, pup_off_fallback: pupOff },
      false
    );
  });
  function dmdPosTargetLabel(key) {
    if (key === 'nix') return 'Nixie (.nix)';
    if (key === 'b2s') return '3-Screen B2S (.directb2s)';
    if (key === 'pup') return 'PuP (displays.pup)';
    return key;
  }

  let m109DmdDetectState = null;

  function clearDmdAutoDetect() {
    m109DmdDetectState = null;
    const nextBtn = document.getElementById('btn-dmd-autodetect-next');
    const stEl = document.getElementById('dmd-autodetect-status');
    if (nextBtn) nextBtn.style.display = 'none';
    if (stEl) {
      stEl.style.display = 'none';
      stEl.className = 'dmd-autodetect-status';
      stEl.textContent = '';
    }
  }

  function detectDmdCutoutsFromRgba(rgba, sw, sh, fullW, fullH, opts) {
    const lockedRatio = (opts && Number(opts.aspectRatio) > 0) ? Number(opts.aspectRatio) : 0;
    const dispW = (opts && opts.displaySize && Number(opts.displaySize[0]) > 0) ? Number(opts.displaySize[0]) : fullW;
    const dispH = (opts && opts.displaySize && Number(opts.displaySize[1]) > 0) ? Number(opts.displaySize[1]) : fullH;
    const n = sw * sh;
    const candidates = [];
    const scaleAR = (dispH / sh) / (dispW / sw);
    const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

    // 1. Alpha-transparent interior cutout check (exact when PNG/B2S has transparent DMD window)
    let transCount = 0;
    const transMask = new Uint8Array(n);
    for (let y = 2; y < sh - 2; y++) {
      for (let x = 2; x < sw - 2; x++) {
        const idx = y * sw + x;
        if (rgba[idx * 4 + 3] < 128) {
          transMask[idx] = 1;
          transCount++;
        }
      }
    }
    if (transCount >= n * 0.03) {
      const visited = new Uint8Array(n);
      const queue = new Int32Array(n);
      let bestAlpha = null;
      for (let y = 2; y < sh - 2; y++) {
        for (let x = 2; x < sw - 2; x++) {
          const start = y * sw + x;
          if (!transMask[start] || visited[start]) continue;
          let head = 0, tail = 0;
          queue[tail++] = start;
          visited[start] = 1;
          let minX = x, maxX = x, minY = y, maxY = y, area = 0;
          while (head < tail) {
            const cur = queue[head++];
            const cx = cur % sw;
            const cy = (cur - cx) / sw;
            area++;
            if (cx < minX) minX = cx;
            if (cx > maxX) maxX = cx;
            if (cy < minY) minY = cy;
            if (cy > maxY) maxY = cy;
            const nb = [cur - 1, cur + 1, cur - sw, cur + sw];
            for (let k = 0; k < 4; k++) {
              const ni = nb[k];
              if (ni >= 0 && ni < n && transMask[ni] && !visited[ni]) {
                visited[ni] = 1;
                queue[tail++] = ni;
              }
            }
          }
          const bw = maxX - minX + 1;
          const bh = maxY - minY + 1;
          const fill = area / (bw * bh);
          const ar = (bw * (fullW / sw)) / Math.max(1, bh * (fullH / sh));
          if (area >= n * 0.03 && fill >= 0.80 && ar >= 1.6 && ar <= 9.5 && bw < sw * 0.98) {
            if (!bestAlpha || area > bestAlpha.area) {
              bestAlpha = { x1: minX, y1: minY, x2: maxX + 1, y2: maxY + 1, area, fill };
            }
          }
        }
      }
      if (bestAlpha) {
        candidates.push({
          x1: bestAlpha.x1, y1: bestAlpha.y1, x2: bestAlpha.x2, y2: bestAlpha.y2,
          score: 14.0 + bestAlpha.fill,
          method: 'Transparent Cutout',
          confidence: 'high',
        });
      }
    }

    // 2. Luminance, edge gradients, and summed-area tables (integral images)
    const L = new Float32Array(n);
    const H = new Float32Array(n);
    const V = new Float32Array(n);
    const G = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const a = rgba[i * 4 + 3] / 255;
      L[i] = (0.299 * rgba[i * 4] + 0.587 * rgba[i * 4 + 1] + 0.114 * rgba[i * 4 + 2]) * a;
    }
    for (let y = 1; y < sh - 1; y++) {
      const row = y * sw;
      for (let x = 1; x < sw - 1; x++) {
        const idx = row + x;
        const gx = Math.abs(L[idx + 1] - L[idx - 1]);
        const gy = Math.abs(L[idx + sw] - L[idx - sw]);
        V[idx] = gx;
        H[idx] = gy;
        G[idx] = gx + gy;
      }
    }

    const stride = sw + 1;
    const satL = new Float64Array((sh + 1) * stride);
    const satL2 = new Float64Array((sh + 1) * stride);
    const satG = new Float64Array((sh + 1) * stride);
    const satDark = new Float64Array((sh + 1) * stride);
    const satH = new Float64Array((sh + 1) * stride);
    const satV = new Float64Array((sh + 1) * stride);

    for (let y = 0; y < sh; y++) {
      let rL = 0, rL2 = 0, rG = 0, rD = 0, rH = 0, rV = 0;
      const rowOff = y * sw;
      const prevOff = y * stride;
      const curOff = (y + 1) * stride;
      for (let x = 0; x < sw; x++) {
        const vL = L[rowOff + x];
        rL += vL;
        rL2 += vL * vL;
        rG += G[rowOff + x];
        rD += vL < 34 ? 1 : 0;
        rH += H[rowOff + x];
        rV += V[rowOff + x];
        const cx = x + 1;
        satL[curOff + cx] = satL[prevOff + cx] + rL;
        satL2[curOff + cx] = satL2[prevOff + cx] + rL2;
        satG[curOff + cx] = satG[prevOff + cx] + rG;
        satDark[curOff + cx] = satDark[prevOff + cx] + rD;
        satH[curOff + cx] = satH[prevOff + cx] + rH;
        satV[curOff + cx] = satV[prevOff + cx] + rV;
      }
    }

    const boxSum = (sat, x1, y1, x2, y2) => {
      const xa = Math.max(0, Math.min(sw, x1));
      const ya = Math.max(0, Math.min(sh, y1));
      const xb = Math.max(xa, Math.min(sw, x2));
      const yb = Math.max(ya, Math.min(sh, y2));
      return sat[yb * stride + xb] - sat[ya * stride + xb] - sat[yb * stride + xa] + sat[ya * stride + xa];
    };
    const boxMean = (sat, x1, y1, x2, y2) => {
      const xa = Math.max(0, Math.min(sw, x1));
      const ya = Math.max(0, Math.min(sh, y1));
      const xb = Math.max(xa, Math.min(sw, x2));
      const yb = Math.max(ya, Math.min(sh, y2));
      const area = Math.max(1, (xb - xa) * (yb - ya));
      return boxSum(sat, xa, ya, xb, yb) / area;
    };

    const fitLockedRatio = (x1, y1, x2, y2) => {
      if (!(lockedRatio > 0)) return { x1, y1, x2, y2 };
      const rw = x2 - x1;
      const rh = y2 - y1;
      const curAr = (rw * (fullW / sw)) / Math.max(1, rh * (fullH / sh));
      if (curAr > lockedRatio) {
        const nw = Math.round((rh * lockedRatio) / scaleAR);
        const cx = (x1 + x2) / 2;
        x1 = Math.max(0, Math.round(cx - nw / 2));
        x2 = Math.min(sw, x1 + nw);
      } else {
        const nh = Math.round((rw / lockedRatio) * scaleAR);
        const cy = (y1 + y2) / 2;
        y1 = Math.max(0, Math.round(cy - nh / 2));
        y2 = Math.min(sh, y1 + nh);
      }
      return { x1, y1, x2, y2 };
    };

    const aspectPrior = (ar) => {
      if (lockedRatio > 0) return -Math.abs(ar - lockedRatio) * 1.4;
      const d4 = Math.abs(ar - 4.0);
      const d3 = Math.abs(ar - 3.0);
      const d8 = Math.abs(ar - 8.0);
      const bestDist = Math.min(d4, d3 + 0.3, d8 + 0.65);
      return clamp(0.70 - bestDist * 0.35, -0.9, 0.70);
    };

    // Detector A: Dark / Tinted-Glass Flat Cavity
    const scoreCavity = (x1, y1, x2, y2) => {
      const w = x2 - x1;
      const h = y2 - y1;
      if (w < sw * 0.25 || h < sh * 0.08) return -99;
      const ix1 = x1 + 2, iy1 = y1 + 2, ix2 = x2 - 2, iy2 = y2 - 2;
      if (ix2 <= ix1 + 4 || iy2 <= iy1 + 4) return -99;
      const meanL = boxMean(satL, ix1, iy1, ix2, iy2);
      if (meanL > 105) return -99;
      const meanL2 = boxMean(satL2, ix1, iy1, ix2, iy2);
      const stdL = Math.sqrt(Math.max(0, meanL2 - meanL * meanL));
      if (stdL > 42) return -99;
      const meanG = boxMean(satG, ix1, iy1, ix2, iy2);
      if (meanG > 36) return -99;
      const darkFrac = boxMean(satDark, ix1, iy1, ix2, iy2);

      const ring = 4;
      const outTop = y1 >= 2 ? boxMean(satL, x1, Math.max(0, y1 - ring), x2, y1) : meanL;
      const outBot = y2 <= sh - 2 ? boxMean(satL, x1, y2, x2, Math.min(sh, y2 + ring)) : meanL;
      const outLeft = x1 >= 2 ? boxMean(satL, Math.max(0, x1 - ring), y1, x1, y2) : meanL;
      const outRight = x2 <= sw - 2 ? boxMean(satL, x2, y1, Math.min(sw, x2 + ring), y2) : meanL;

      const cTop = outTop - meanL;
      const cBot = outBot - meanL;
      const cLeft = outLeft - meanL;
      const cRight = outRight - meanL;
      const framedSides = [cTop, cBot, cLeft, cRight].filter((c) => c > 12).length;
      const avgContrast = (cTop + cBot + cLeft + cRight) / 4;
      const minContrast = Math.min(cTop, cBot, cLeft, cRight);

      const eTop = boxMean(satH, x1, y1 - 1, x2, y1 + 2);
      const eBot = boxMean(satH, x1, y2 - 2, x2, y2 + 1);
      const eLeft = boxMean(satV, x1 - 1, y1, x1 + 2, y2);
      const eRight = boxMean(satV, x2 - 2, y1, x2 + 1, y2);
      const edgeSides = [eTop, eBot, eLeft, eRight].filter((e) => e > 14).length;
      const avgEdge = (eTop + eBot + eLeft + eRight) / 4;

      if (framedSides < 2 && edgeSides < 2) return -99;

      const ar = (w * (fullW / sw)) / Math.max(1, h * (fullH / sh));
      const centerX = (x1 + x2) / 2;
      const centerY = (y1 + y2) / 2;
      const symBonus = 0.40 * (1 - Math.abs(centerX - sw / 2) / (sw / 2));
      const lowerDmdBonus = centerY >= sh * 0.45 ? 0.35 : 0.0;

      let edgePenalty = 0;
      if (x1 <= 0) edgePenalty += 0.6;
      if (x2 >= sw) edgePenalty += 0.6;
      if (y1 <= 0) edgePenalty += 0.5;
      if (y2 >= sh) edgePenalty += 0.5;

      const interiorScore =
        clamp(1 - meanL / 95, 0, 1) * 1.45 +
        clamp(1 - stdL / 42, 0, 1) * 1.15 +
        clamp(1 - meanG / 35, 0, 1) * 0.85 +
        darkFrac * 0.75;

      const frameScore =
        clamp(avgContrast / 55, 0, 1.4) +
        clamp(minContrast / 30, -0.3, 0.9) +
        framedSides * 0.28 +
        clamp(avgEdge / 45, 0, 1.3) +
        edgeSides * 0.22;

      const sizeScore = clamp((w / sw) * 1.15 + (h / sh) * 0.45, 0, 1.35);

      return interiorScore + frameScore + sizeScore + aspectPrior(ar) + symBonus + lowerDmdBonus - edgePenalty;
    };

    const ratios = lockedRatio > 0 ? [lockedRatio] : [4.0, 3.6, 4.4, 3.0, 2.4, 5.2, 7.6];
    const coarse = [];
    for (const ar of ratios) {
      const minW = Math.round(sw * 0.30);
      const maxW = Math.round(sw * 0.97);
      const stepW = Math.max(5, Math.round(sw * 0.025));
      for (let w = minW; w <= maxW; w += stepW) {
        const h = Math.round((w / ar) * scaleAR);
        if (h < Math.round(sh * 0.09) || h > Math.round(sh * 0.65)) continue;
        const stepX = Math.max(3, Math.round(sw * 0.014));
        const stepY = Math.max(3, Math.round(sh * 0.018));
        for (let y = 1; y <= sh - h - 1; y += stepY) {
          for (let x = 1; x <= sw - w - 1; x += stepX) {
            const s = scoreCavity(x, y, x + w, y + h);
            if (s > 3.2) coarse.push({ x1: x, y1: y, x2: x + w, y2: y + h, score: s });
          }
        }
      }
    }
    coarse.sort((a, b) => b.score - a.score);

    const iou = (a, b) => {
      const ix1 = Math.max(a.x1, b.x1);
      const iy1 = Math.max(a.y1, b.y1);
      const ix2 = Math.min(a.x2, b.x2);
      const iy2 = Math.min(a.y2, b.y2);
      if (ix2 <= ix1 || iy2 <= iy1) return 0;
      const inter = (ix2 - ix1) * (iy2 - iy1);
      const u = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter;
      return inter / Math.max(1, u);
    };

    const seeds = [];
    for (const c of coarse) {
      if (seeds.every((s) => iou(c, s) < 0.40)) {
        seeds.push(c);
        if (seeds.length >= 6) break;
      }
    }

    const refineCavity = (seed) => {
      let { x1, y1, x2, y2 } = seed;
      const cx1 = Math.round(x1 + (x2 - x1) * 0.2);
      const cx2 = Math.round(x2 - (x2 - x1) * 0.2);
      const cy1 = Math.round(y1 + (y2 - y1) * 0.2);
      const cy2 = Math.round(y2 - (y2 - y1) * 0.2);
      const coreL = boxMean(satL, cx1, cy1, cx2, cy2);
      const coreL2 = boxMean(satL2, cx1, cy1, cx2, cy2);
      const coreStd = Math.sqrt(Math.max(0, coreL2 - coreL * coreL));
      const lumThresh = Math.min(95, coreL + Math.max(18, coreStd * 2.4 + 12));

      const rowIsInside = (y, xa, xb) => {
        if (y < 1 || y >= sh - 1) return false;
        let ok = 0;
        const tot = Math.max(1, xb - xa);
        const off = y * sw;
        for (let x = xa; x < xb; x++) if (L[off + x] <= lumThresh) ok++;
        return ok / tot >= 0.72;
      };
      const colIsInside = (x, ya, yb) => {
        if (x < 1 || x >= sw - 1) return false;
        let ok = 0;
        const tot = Math.max(1, yb - ya);
        for (let y = ya; y < yb; y++) if (L[y * sw + x] <= lumThresh) ok++;
        return ok / tot >= 0.72;
      };

      const maxExpandX = Math.round(sw * 0.16);
      const maxExpandY = Math.round(sh * 0.16);
      const padX = Math.max(2, Math.round((x2 - x1) * 0.06));
      const padY = Math.max(2, Math.round((y2 - y1) * 0.08));

      for (let pass = 0; pass < 2; pass++) {
        while (y1 < y2 - 10 && !rowIsInside(y1, x1 + padX, x2 - padX)) y1++;
        while (y2 > y1 + 10 && !rowIsInside(y2 - 1, x1 + padX, x2 - padX)) y2--;
        while (x1 < x2 - 20 && !colIsInside(x1, y1 + padY, y2 - padY)) x1++;
        while (x2 > x1 + 20 && !colIsInside(x2 - 1, y1 + padY, y2 - padY)) x2--;

        let steps = 0;
        while (y1 > 1 && steps < maxExpandY && rowIsInside(y1 - 1, x1 + padX, x2 - padX)) { y1--; steps++; }
        steps = 0;
        while (y2 < sh - 1 && steps < maxExpandY && rowIsInside(y2, x1 + padX, x2 - padX)) { y2++; steps++; }
        steps = 0;
        while (x1 > 1 && steps < maxExpandX && colIsInside(x1 - 1, y1 + padY, y2 - padY)) { x1--; steps++; }
        steps = 0;
        while (x2 < sw - 1 && steps < maxExpandX && colIsInside(x2, y1 + padY, y2 - padY)) { x2++; steps++; }
      }

      ({ x1, y1, x2, y2 } = fitLockedRatio(x1, y1, x2, y2));
      const finalScore = scoreCavity(x1, y1, x2, y2);
      const meanL = boxMean(satL, x1 + 1, y1 + 1, x2 - 1, y2 - 1);
      const sc = Math.max(finalScore, seed.score - 0.3);
      return {
        x1, y1, x2, y2,
        score: sc,
        method: meanL < 36 ? 'Dark Bezel Cutout' : 'Tinted Window Cutout',
        confidence: sc >= 10.5 ? 'high' : sc >= 8.5 ? 'medium' : 'low',
      };
    };

    for (const s of seeds) {
      const ref = refineCavity(s);
      const rw = ref.x2 - ref.x1;
      const rh = ref.y2 - ref.y1;
      const ar = (rw * (fullW / sw)) / Math.max(1, rh * (fullH / sh));
      if (rw >= sw * 0.25 && rh >= sh * 0.08 && ar >= 1.5 && ar <= 9.8) {
        candidates.push(ref);
      }
    }

    // Detector B: Framed Bezel + Dark Inner Perimeter/Corners (handles logos inside black DMD frames)
    const rowEdge = new Float32Array(sh);
    const mx1 = Math.round(sw * 0.10), mx2 = Math.round(sw * 0.90);
    for (let y = 2; y < sh - 2; y++) {
      let sum = 0;
      const off = y * sw;
      for (let x = mx1; x < mx2; x++) sum += H[off + x];
      rowEdge[y] = sum / Math.max(1, mx2 - mx1);
    }

    const topPeaks = [];
    const botPeaks = [];
    for (let y = 3; y < sh - 3; y++) {
      if (rowEdge[y] < 16) continue;
      const aboveL = boxMean(satL, mx1, Math.max(0, y - 3), mx2, y);
      const belowL = boxMean(satL, mx1, y + 1, mx2, Math.min(sh, y + 4));
      const belowDark = boxMean(satDark, mx1, y + 1, mx2, Math.min(sh, y + 5));
      const aboveDark = boxMean(satDark, mx1, Math.max(0, y - 4), mx2, y);
      if (aboveL - belowL > 22 && belowDark >= 0.55) {
        topPeaks.push({ y, strength: rowEdge[y] + (aboveL - belowL) * 0.5 });
      }
      if (belowL - aboveL > 22 && aboveDark >= 0.55) {
        botPeaks.push({ y, strength: rowEdge[y] + (belowL - aboveL) * 0.5 });
      }
    }
    const dedupPeaks = (arr, limit) => {
      arr.sort((a, b) => b.strength - a.strength);
      const out = [];
      for (const p of arr) {
        if (out.every((q) => Math.abs(p.y - q.y) >= 5)) {
          out.push(p);
          if (out.length >= limit) break;
        }
      }
      return out;
    };
    const tLines = dedupPeaks(topPeaks, 8);
    const bLines = dedupPeaks(botPeaks, 8);

    for (const tp of tLines) {
      for (const bp of bLines) {
        const y1 = tp.y + 1;
        const y2 = bp.y;
        const h = y2 - y1;
        if (h < Math.round(sh * 0.14) || h > Math.round(sh * 0.60)) continue;
        let bestLeft = -1, bestLeftScore = 0;
        let bestRight = -1, bestRightScore = 0;
        const yPad = Math.max(2, Math.round(h * 0.10));
        for (let x = 2; x < Math.round(sw * 0.35); x++) {
          const outL = boxMean(satL, Math.max(0, x - 3), y1 + yPad, x, y2 - yPad);
          const inL = boxMean(satL, x + 1, y1 + yPad, Math.min(sw, x + 5), y2 - yPad);
          const inDark = boxMean(satDark, x + 1, y1 + yPad, Math.min(sw, x + 5), y2 - yPad);
          const edgeV = boxMean(satV, x - 1, y1 + yPad, x + 2, y2 - yPad);
          if (outL - inL > 20 && inDark >= 0.65 && edgeV > 14) {
            const sc = edgeV + (outL - inL) * 0.7;
            if (sc > bestLeftScore) { bestLeftScore = sc; bestLeft = x + 1; }
          }
        }
        for (let x = sw - 3; x > Math.round(sw * 0.65); x--) {
          const outL = boxMean(satL, x + 1, y1 + yPad, Math.min(sw, x + 4), y2 - yPad);
          const inL = boxMean(satL, Math.max(0, x - 4), y1 + yPad, x, y2 - yPad);
          const inDark = boxMean(satDark, Math.max(0, x - 4), y1 + yPad, x, y2 - yPad);
          const edgeV = boxMean(satV, x - 1, y1 + yPad, x + 2, y2 - yPad);
          if (outL - inL > 20 && inDark >= 0.65 && edgeV > 14) {
            const sc = edgeV + (outL - inL) * 0.7;
            if (sc > bestRightScore) { bestRightScore = sc; bestRight = x; }
          }
        }
        if (bestLeft < 0 || bestRight <= bestLeft + sw * 0.35) continue;
        const x1 = bestLeft, x2 = bestRight;
        const w = x2 - x1;
        const ar = (w * (fullW / sw)) / Math.max(1, h * (fullH / sh));
        if (ar < 2.0 || ar > 8.8) continue;

        const strip = Math.max(3, Math.round(Math.min(w, h) * 0.07));
        const dTop = boxMean(satDark, x1 + strip, y1 + 1, x2 - strip, y1 + strip + 1);
        const dBot = boxMean(satDark, x1 + strip, y2 - strip - 1, x2 - strip, y2 - 1);
        const dLeft = boxMean(satDark, x1 + 1, y1 + strip, x1 + strip + 1, y2 - strip);
        const dRight = boxMean(satDark, x2 - strip - 1, y1 + strip, x2 - 1, y2 - strip);
        const minStripDark = Math.min(dTop, dBot, dLeft, dRight);
        const avgStripDark = (dTop + dBot + dLeft + dRight) / 4;
        if (minStripDark < 0.62 || avgStripDark < 0.78) continue;

        const glowThresh = 42;
        const isDarkRow = (ry) => boxMean(satL, x1 + strip, ry, x2 - strip, ry + 1) < glowThresh;
        const isDarkCol = (cx) => boxMean(satL, cx, y1 + strip, cx + 1, y2 - strip) < glowThresh;
        let fy1 = y1, fy2 = y2, fx1 = x1, fx2 = x2;
        for (let k = 0; k < 4 && fy1 < fy2 - 10 && !isDarkRow(fy1); k++) fy1++;
        for (let k = 0; k < 4 && fy2 > fy1 + 10 && !isDarkRow(fy2 - 1); k++) fy2--;
        for (let k = 0; k < 4 && fx1 < fx2 - 20 && !isDarkCol(fx1); k++) fx1++;
        for (let k = 0; k < 4 && fx2 > fx1 + 20 && !isDarkCol(fx2 - 1); k++) fx2--;

        ({ x1: fx1, y1: fy1, x2: fx2, y2: fy2 } = fitLockedRatio(fx1, fy1, fx2, fy2));
        const far = ((fx2 - fx1) * (fullW / sw)) / Math.max(1, (fy2 - fy1) * (fullH / sh));
        const centerX = (fx1 + fx2) / 2;
        const centerY = (fy1 + fy2) / 2;
        const symBonus = 0.45 * (1 - Math.abs(centerX - sw / 2) / (sw / 2));
        const lowerBonus = centerY >= sh * 0.45 ? 0.40 : 0.0;
        const borderScore =
          clamp((tp.strength + bp.strength) / 140, 0, 2.2) +
          clamp((bestLeftScore + bestRightScore) / 140, 0, 2.2) +
          avgStripDark * 2.8 +
          minStripDark * 1.4 +
          clamp(((fx2 - fx1) / sw) * 1.4, 0, 1.4) +
          aspectPrior(far) + symBonus + lowerBonus + 1.2;

        candidates.push({
          x1: fx1, y1: fy1, x2: fx2, y2: fy2,
          score: borderScore,
          method: 'Framed Bezel Cutout',
          confidence: borderScore >= 10.5 ? 'high' : borderScore >= 8.5 ? 'medium' : 'low',
        });
      }
    }

    candidates.sort((a, b) => b.score - a.score);
    const isContainedSliver = (small, big) => {
      const ix1 = Math.max(small.x1, big.x1);
      const iy1 = Math.max(small.y1, big.y1);
      const ix2 = Math.min(small.x2, big.x2);
      const iy2 = Math.min(small.y2, big.y2);
      if (ix2 <= ix1 || iy2 <= iy1) return false;
      const inter = (ix2 - ix1) * (iy2 - iy1);
      const smallArea = Math.max(1, (small.x2 - small.x1) * (small.y2 - small.y1));
      const bigArea = Math.max(1, (big.x2 - big.x1) * (big.y2 - big.y1));
      return (inter / smallArea) >= 0.78 && smallArea < bigArea * 0.55;
    };

    const final = [];
    for (const c of candidates) {
      if (c.score < 7.5) continue;
      if (final.some((f) => iou(c, f._box) >= 0.45 || isContainedSliver(c, f._box))) continue;
      let fx, fy, fw, fh, dispRatioOut;
      if (lockedRatio > 0 && (dispW !== fullW || dispH !== fullH)) {
        // Snap in ScoreView display space (exact integer display ratio), then map back into B2S pixel space
        const dsx = dispW / sw;
        const dsy = dispH / sh;
        let dx0 = Math.max(0, Math.round(c.x1 * dsx));
        let dy0 = Math.max(0, Math.round(c.y1 * dsy));
        let dw0 = Math.max(16, Math.min(dispW - dx0, Math.round((c.x2 - c.x1) * dsx)));
        let dh0 = Math.max(8, Math.min(dispH - dy0, Math.round((c.y2 - c.y1) * dsy)));
        [dx0, dy0, dw0, dh0] = snapRectToExactAspect(dx0, dy0, dw0, dh0, lockedRatio, dispW, dispH);
        fx = Math.max(0, Math.round((dx0 / dispW) * fullW));
        fy = Math.max(0, Math.round((dy0 / dispH) * fullH));
        fw = Math.max(16, Math.min(fullW - fx, Math.round((dw0 / dispW) * fullW)));
        fh = Math.max(8, Math.min(fullH - fy, Math.round((dh0 / dispH) * fullH)));
        dispRatioOut = Number(((fw / fullW * dispW) / Math.max(1, fh / fullH * dispH)).toFixed(2));
      } else {
        const sx = fullW / sw;
        const sy = fullH / sh;
        fx = Math.max(0, Math.round(c.x1 * sx));
        fy = Math.max(0, Math.round(c.y1 * sy));
        fw = Math.max(16, Math.min(fullW - fx, Math.round((c.x2 - c.x1) * sx)));
        fh = Math.max(8, Math.min(fullH - fy, Math.round((c.y2 - c.y1) * sy)));
        if (lockedRatio > 0) {
          [fx, fy, fw, fh] = snapRectToExactAspect(fx, fy, fw, fh, lockedRatio, fullW, fullH);
        }
        dispRatioOut = Number(((fw / fullW * dispW) / Math.max(1, fh / fullH * dispH)).toFixed(2));
      }
      final.push({
        rect: [fx, fy, fw, fh],
        score: Number(c.score.toFixed(2)),
        confidence: c.confidence,
        method: c.method,
        ratio: dispRatioOut,
        _box: c,
      });
      if (final.length >= 3) break;
    }
    return final.map((item) => ({
      rect: item.rect,
      score: item.score,
      confidence: item.confidence,
      method: item.method,
      ratio: item.ratio,
    }));
  }

  function snapRectToExactAspect(x, y, w, h, ratio, cw, ch, minW = 16, minH = 8) {
    if (!ratio || ratio <= 0) {
      const rw = Math.max(minW, Math.min(cw, Math.round(w)));
      const rh = Math.max(minH, Math.min(ch, Math.round(h)));
      const rx = Math.max(0, Math.min(cw - rw, Math.round(x)));
      const ry = Math.max(0, Math.min(ch - rh, Math.round(y)));
      return [rx, ry, rw, rh];
    }
    const cx = x + w / 2;
    const cy = y + h / 2;
    const maxH = Math.max(minH, Math.min(ch, Math.floor(cw / ratio)));
    const targetH = Math.round(((w / ratio) + h) / 2);
    const rh = Math.max(minH, Math.min(maxH, targetH));
    const rw = Math.round(rh * ratio);
    const rx = Math.max(0, Math.min(cw - rw, Math.round(cx - rw / 2)));
    const ry = Math.max(0, Math.min(ch - rh, Math.round(cy - rh / 2)));
    return [rx, ry, rw, rh];
  }

  function applyDmdAutoDetectMatch(idx) {
    if (!m109DmdDetectState || !m109DmdDetectState.list.length) return;
    const list = m109DmdDetectState.list;
    const safeIdx = ((idx % list.length) + list.length) % list.length;
    m109DmdDetectState.idx = safeIdx;
    const match = list[safeIdx];
    document.getElementById('dmd-pos-x').value = match.rect[0];
    document.getElementById('dmd-pos-y').value = match.rect[1];
    document.getElementById('dmd-pos-w').value = match.rect[2];
    document.getElementById('dmd-pos-h').value = match.rect[3];
    updateDmdPosPreview(false, false);

    const nextBtn = document.getElementById('btn-dmd-autodetect-next');
    const stEl = document.getElementById('dmd-autodetect-status');
    if (nextBtn) {
      if (list.length > 1) {
        nextBtn.style.display = 'inline-block';
        nextBtn.textContent = `Next (${safeIdx + 1}/${list.length})`;
      } else {
        nextBtn.style.display = 'none';
      }
    }
    if (stEl) {
      const idxTag = list.length > 1 ? `Match ${safeIdx + 1}/${list.length} · ` : '';
      stEl.textContent = `${idxTag}${match.method} · ${match.ratio}:1 (${match.confidence} confidence)`;
      stEl.className = `dmd-autodetect-status ${match.confidence === 'high' ? 'is-ok' : 'is-warn'}`;
      stEl.style.display = 'inline-block';
    }
  }

  function runDmdAutoDetect() {
    if (!m109DmdPosCtx) return;
    const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
    if (!info) return;
    const img = document.getElementById('dmd-pos-bg-img');
    const vid = document.getElementById('dmd-pos-bg-vid');
    const stEl = document.getElementById('dmd-autodetect-status');
    const nextBtn = document.getElementById('btn-dmd-autodetect-next');

    let mediaEl = null;
    if (img && img.style.display !== 'none' && img.complete && img.naturalWidth > 0) {
      mediaEl = img;
    } else if (vid && vid.style.display !== 'none' && vid.readyState >= 2 && vid.videoWidth > 0) {
      mediaEl = vid;
    }
    if (!mediaEl) {
      if (nextBtn) nextBtn.style.display = 'none';
      if (stEl) {
        stEl.textContent = 'No preview image/video frame loaded to analyze.';
        stEl.className = 'dmd-autodetect-status is-warn';
        stEl.style.display = 'inline-block';
      }
      return;
    }

    const cw = Math.max(1, Number(info.canvas[0]) || 1920);
    const ch = Math.max(1, Number(info.canvas[1]) || 1080);
    const [dispW, dispH] = getTargetDisplaySize(m109DmdPosCtx.target, cw, ch);
    const sw = 320;
    const sh = Math.max(60, Math.round(sw * dispH / dispW));
    const canvas = document.createElement('canvas');
    canvas.width = sw;
    canvas.height = sh;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    if (!ctx) return;
    try {
      ctx.drawImage(mediaEl, 0, 0, sw, sh);
      const rgba = ctx.getImageData(0, 0, sw, sh).data;
      const aspectRaw = (document.getElementById('dmd-pos-aspect') || {}).value || '4';
      const aspectRatio = aspectRaw === 'free' ? 0 : Number(aspectRaw);
      const list = detectDmdCutoutsFromRgba(rgba, sw, sh, cw, ch, { aspectRatio, displaySize: [dispW, dispH] });
      if (!list.length) {
        m109DmdDetectState = null;
        if (nextBtn) nextBtn.style.display = 'none';
        if (stEl) {
          stEl.textContent = 'No clear DMD cutout found — drag the box or pick a preset.';
          stEl.className = 'dmd-autodetect-status is-warn';
          stEl.style.display = 'inline-block';
        }
        return;
      }
      m109DmdDetectState = { list, idx: 0 };
      applyDmdAutoDetectMatch(0);
    } catch (_e) {
      if (nextBtn) nextBtn.style.display = 'none';
      if (stEl) {
        stEl.textContent = 'Unable to read preview pixels in this browser.';
        stEl.className = 'dmd-autodetect-status is-warn';
        stEl.style.display = 'inline-block';
      }
    }
  }

  function clearDmdPosMedia() {
    clearDmdAutoDetect();
    const img = document.getElementById('dmd-pos-bg-img');
    const vid = document.getElementById('dmd-pos-bg-vid');
    const vBtn = document.getElementById('btn-dmd-vid-toggle');
    const adBtn = document.getElementById('btn-dmd-autodetect');
    if (img) {
      img.style.display = 'none';
      img.removeAttribute('src');
    }
    if (vid) {
      try { vid.pause(); } catch (_e) {}
      vid.style.display = 'none';
      vid.removeAttribute('src');
      try { vid.load(); } catch (_e) {}
    }
    if (vBtn) vBtn.style.display = 'none';
    if (adBtn) adBtn.disabled = true;
  }

  function loadDmdPosMedia(tbl, targetKey, info) {
    clearDmdPosMedia();
    const img = document.getElementById('dmd-pos-bg-img');
    const vid = document.getElementById('dmd-pos-bg-vid');
    const vBtn = document.getElementById('btn-dmd-vid-toggle');
    const adBtn = document.getElementById('btn-dmd-autodetect');
    const pKind = info.preview_kind || '';
    if (!pKind) return;
    const isGlobalDef = Boolean(m109DmdPosCtx && m109DmdPosCtx.isGlobalDefault);
    const defPath = ((document.getElementById('opt-default_dmd_bg') || {}).value || '').trim();
    const baseUrl = isGlobalDef
      ? `/api/manage109/preview-default?kind=dmd&path=${encodeURIComponent(defPath)}&_t=${Date.now()}`
      : `/api/manage109/dmd-preview?stem=${encodeURIComponent(tbl.stem)}&target=${encodeURIComponent(targetKey)}&_t=${Date.now()}`;
    if (pKind === 'video' && vid) {
      vid.onerror = () => {
        // Fallback to server-extracted PNG frame if browser cannot decode the video codec
        vid.style.display = 'none';
        if (vBtn) vBtn.style.display = 'none';
        if (img) {
          img.onerror = () => { img.style.display = 'none'; if (adBtn) adBtn.disabled = true; };
          img.onload = () => { img.style.display = 'block'; if (adBtn) adBtn.disabled = false; };
          img.src = baseUrl + '&frame=1';
        }
      };
      vid.onloadeddata = () => {
        vid.style.display = 'block';
        if (adBtn) adBtn.disabled = false;
        if (vBtn) {
          vBtn.style.display = 'inline-block';
          vBtn.textContent = vid.paused ? 'Play' : 'Pause';
        }
      };
      vid.src = baseUrl;
      vid.play().catch(() => {
        if (vBtn) {
          vBtn.style.display = 'inline-block';
          vBtn.textContent = 'Play';
        }
      });
    } else if (img) {
      img.onerror = () => { img.style.display = 'none'; if (adBtn) adBtn.disabled = true; };
      img.onload = () => {
        img.style.display = 'block';
        if (adBtn) adBtn.disabled = false;
        if (isGlobalDef && m109DmdPosCtx && img.naturalWidth > 0 && img.naturalHeight > 0) {
          const oldW = Math.max(1, Number(info.canvas[0]) || 1920);
          const oldH = Math.max(1, Number(info.canvas[1]) || 1080);
          if (oldW !== img.naturalWidth || oldH !== img.naturalHeight) {
            info.canvas = [img.naturalWidth, img.naturalHeight];
            if (!m109DmdPosCtx.hasExplicitRect) {
              const sx = img.naturalWidth / oldW;
              const sy = img.naturalHeight / oldH;
              info.rect = [
                Math.round(info.rect[0] * sx),
                Math.round(info.rect[1] * sy),
                Math.max(1, Math.round(info.rect[2] * sx)),
                Math.max(1, Math.round(info.rect[3] * sy)),
              ];
            }
            renderDmdPosTarget(targetKey, true);
          }
        }
      };
      img.src = baseUrl;
    }
  }

  function syncCurrentDmdDraft() {
    if (!m109DmdPosCtx || m109DmdPosCtx.isGlobalDefault) return;
    const tgt = m109DmdPosCtx.target;
    const info = (m109DmdPosCtx.tbl.dmd_targets || {})[tgt];
    if (!info) return;
    const x = Math.max(0, parseInt(document.getElementById('dmd-pos-x').value, 10) || 0);
    const y = Math.max(0, parseInt(document.getElementById('dmd-pos-y').value, 10) || 0);
    const w = Math.max(1, parseInt(document.getElementById('dmd-pos-w').value, 10) || 1);
    const h = Math.max(1, parseInt(document.getElementById('dmd-pos-h').value, 10) || 1);
    const aspect = (document.getElementById('dmd-pos-aspect') || {}).value || '4';
    if (!m109DmdPosCtx.drafts) m109DmdPosCtx.drafts = {};
    if (!m109DmdPosCtx.dirty) m109DmdPosCtx.dirty = {};
    m109DmdPosCtx.drafts[tgt] = { x, y, w, h, aspect };
    const orig = info.rect || [0, 0, 0, 0];
    const isDirty = (x !== orig[0] || y !== orig[1] || w !== orig[2] || h !== orig[3]);
    m109DmdPosCtx.dirty[tgt] = isDirty;
    const tabsWrap = document.getElementById('dmd-pos-target-tabs');
    if (tabsWrap) {
      tabsWrap.querySelectorAll('[data-dmd-tgt]').forEach((b) => {
        const k = b.dataset.dmdTgt;
        const lbl = dmdPosTargetLabel(k);
        b.textContent = m109DmdPosCtx.dirty[k] ? `${lbl} •` : lbl;
      });
    }
    const applyBtn = document.getElementById('btn-dmd-pos-apply');
    if (applyBtn && !applyBtn.disabled) {
      const dirtyCount = Object.values(m109DmdPosCtx.dirty).filter(Boolean).length;
      applyBtn.textContent = dirtyCount > 1 ? `Apply All (${dirtyCount})` : 'Apply Position';
    }
  }

  function updateDmdPosPreview(showSnapV, showSnapH) {
    if (!m109DmdPosCtx) return;
    const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
    if (!info) return;
    const cw = Math.max(1, Number(info.canvas[0]) || 1920);
    const ch = Math.max(1, Number(info.canvas[1]) || 1080);
    const x = Math.max(0, parseInt(document.getElementById('dmd-pos-x').value, 10) || 0);
    const y = Math.max(0, parseInt(document.getElementById('dmd-pos-y').value, 10) || 0);
    const w = Math.max(1, parseInt(document.getElementById('dmd-pos-w').value, 10) || 1);
    const h = Math.max(1, parseInt(document.getElementById('dmd-pos-h').value, 10) || 1);
    const box = document.getElementById('dmd-pos-preview-box');
    const rectEl = document.getElementById('dmd-pos-preview-rect');
    const lblEl = document.getElementById('dmd-pos-rect-lbl');
    const metaEl = document.getElementById('dmd-pos-preview-meta');
    const gV = document.getElementById('dmd-pos-guide-v');
    const gH = document.getElementById('dmd-pos-guide-h');
    const [dispW, dispH] = getTargetDisplaySize(m109DmdPosCtx.target, cw, ch);
    const maxW = Math.min(520, Math.max(260, (box.parentElement ? box.parentElement.clientWidth - 28 : 520)));
    const maxH = 310;
    let boxW = maxW;
    let boxH = Math.round(boxW * dispH / dispW);
    if (boxH > maxH) {
      boxH = maxH;
      boxW = Math.max(120, Math.round(boxH * dispW / dispH));
    }
    boxH = Math.max(70, boxH);
    box.style.width = boxW + 'px';
    box.style.height = boxH + 'px';
    rectEl.style.left = Math.min(100, (x / cw) * 100).toFixed(2) + '%';
    rectEl.style.top = Math.min(100, (y / ch) * 100).toFixed(2) + '%';
    rectEl.style.width = Math.min(100, (w / cw) * 100).toFixed(2) + '%';
    rectEl.style.height = Math.min(100, (h / ch) * 100).toFixed(2) + '%';
    if (lblEl) lblEl.textContent = `${w}×${h}`;
    if (gV) gV.classList.toggle('is-active', Boolean(showSnapV));
    if (gH) gH.classList.toggle('is-active', Boolean(showSnapH));
    const stretchNote = formatDisplayRatioNote(m109DmdPosCtx.target, cw, ch);
    const spaceLbl = m109DmdPosCtx.target === 'b2s' ? `<DMDImage> pixels${stretchNote}` : 'ScoreView canvas';
    const mediaTag = info.preview_label ? ` · Media: ${info.preview_label}` : '';
    metaEl.textContent = `Canvas: ${cw}×${ch} (${spaceLbl}) · DMD: X=${x}, Y=${y}, W=${w}, H=${h}${mediaTag}`;
    syncCurrentDmdDraft();
  }

  function renderDmdPosTarget(targetKey, skipMediaLoad) {
    if (!m109DmdPosCtx) return;
    const tbl = m109DmdPosCtx.tbl;
    const targets = tbl.dmd_targets || {};
    if (!targets[targetKey]) return;
    m109DmdPosCtx.target = targetKey;
    const info = targets[targetKey];
    const cw = Math.max(1, Number(info.canvas[0]) || 1920);
    const ch = Math.max(1, Number(info.canvas[1]) || 1080);

    const tabsWrap = document.getElementById('dmd-pos-target-tabs');
    const keys = Object.keys(targets);
    const dirtyMap = m109DmdPosCtx.dirty || {};
    tabsWrap.innerHTML = keys.map((k) => {
      const lbl = dirtyMap[k] ? `${dmdPosTargetLabel(k)} •` : dmdPosTargetLabel(k);
      return `<button type="button" class="pill ${k === targetKey ? 'active' : ''}" data-dmd-tgt="${esc(k)}">${esc(lbl)}</button>`;
    }).join('');
    tabsWrap.querySelectorAll('[data-dmd-tgt]').forEach((b) => {
      b.addEventListener('click', () => {
        if (b.dataset.dmdTgt === m109DmdPosCtx.target) return;
        syncCurrentDmdDraft();
        renderDmdPosTarget(b.dataset.dmdTgt);
      });
    });

    const draft = (m109DmdPosCtx.drafts || {})[targetKey];
    document.getElementById('dmd-pos-x').value = draft ? draft.x : info.rect[0];
    document.getElementById('dmd-pos-y').value = draft ? draft.y : info.rect[1];
    document.getElementById('dmd-pos-w').value = draft ? draft.w : info.rect[2];
    document.getElementById('dmd-pos-h').value = draft ? draft.h : info.rect[3];
    document.getElementById('dmd-pos-aspect').value = (draft && draft.aspect) ? draft.aspect : '4';

    const presetsWrap = document.getElementById('dmd-pos-presets-wrap');
    const p = m109DmdPresets || {};
    const groups = [];
    const scaleNorm = (norm) => [
      Math.round(norm[0] * cw),
      Math.round(norm[1] * ch),
      Math.max(1, Math.round(norm[2] * cw)),
      Math.max(1, Math.round(norm[3] * ch)),
    ];

    const wantScope = targetKey === 'b2s' ? 'b2s' : 'scoreview';
    const customList = (p.custom || []).filter((pr) => (pr.scope || 'scoreview') === wantScope);
    if (customList.length) {
      groups.push({
        title: 'Your Saved Presets',
        isCustom: true,
        items: customList.map((pr) => ({
          id: pr.id,
          label: pr.label,
          rect: (pr.canvas && pr.canvas[0] === cw && pr.canvas[1] === ch) ? pr.rect : scaleNorm(pr.norm),
        })),
      });
    }

    if (targetKey === 'b2s') {
      const detB2s = (p.detected_b2s || []).map((pr) => ({ label: pr.label, rect: scaleNorm(pr.norm) }));
      const detSv = (p.detected_scoreview || []).slice(0, 3).map((pr) => ({ label: `${pr.label} (scaled)`, rect: scaleNorm(pr.norm) }));
      if (detB2s.length || detSv.length) {
        groups.push({ title: 'Detected from Your Cabinet', items: detB2s.concat(detSv) });
      }
      groups.push({
        title: 'Common 3-Screen B2S Presets',
        items: (p.builtin_b2s || []).map((pr) => ({ label: pr.label, rect: scaleNorm(pr.norm) })),
      });
    } else {
      const detSv = (p.detected_scoreview || []).map((pr) => ({
        label: pr.label,
        rect: (p.canvas && p.canvas[0] === cw && p.canvas[1] === ch) ? pr.rect : scaleNorm(pr.norm),
      }));
      if (detSv.length) {
        groups.push({ title: 'Detected from Your Cabinet', items: detSv });
      }
      const builtinSv = (p.builtin_scoreview && p.builtin_scoreview.length) ? p.builtin_scoreview : [
        { label: 'Bottom 4:1 Default', norm: [72 / 1920, 588 / 1080, 1776 / 1920, 444 / 1080] },
        { label: 'Centered 4:1', norm: [0.06, 0.30, 0.88, 0.40] },
        { label: 'Upper 4:1', norm: [0.06, 0.08, 0.88, 0.40] },
        { label: 'Full-Width Bottom 4:1', norm: [0.02, 0.56, 0.96, 0.42] },
      ];
      groups.push({
        title: 'Common ScoreView Presets',
        items: builtinSv.map((pr) => ({
          label: pr.label,
          rect: (pr.rect && p.canvas && p.canvas[0] === cw && p.canvas[1] === ch) ? pr.rect : scaleNorm(pr.norm),
        })),
      });
    }

    presetsWrap.innerHTML = groups.map((g, gi) => `
      <div class="dmd-pos-preset-group">
        <div class="dmd-pos-preset-title">${esc(g.title)}</div>
        <div class="dmd-pos-presets">
          ${g.items.map((it, ii) => {
            const delBtn = g.isCustom && it.id
              ? `<button type="button" class="dmd-preset-del" data-del-preset="${esc(it.id)}" title="Delete saved preset" aria-label="Delete saved preset">&times;</button>`
              : '';
            return `<span class="dmd-preset-chip"><button type="button" class="dmd-pos-preset-btn" data-pg="${gi}" data-pi="${ii}" title="X=${it.rect[0]}, Y=${it.rect[1]}, W=${it.rect[2]}, H=${it.rect[3]}">${esc(it.label)} <span class="muted">(${it.rect[2]}×${it.rect[3]})</span></button>${delBtn}</span>`;
          }).join('')}
        </div>
      </div>
    `).join('');
    presetsWrap.querySelectorAll('.dmd-pos-preset-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const it = groups[Number(btn.dataset.pg)].items[Number(btn.dataset.pi)];
        document.getElementById('dmd-pos-x').value = it.rect[0];
        document.getElementById('dmd-pos-y').value = it.rect[1];
        document.getElementById('dmd-pos-w').value = it.rect[2];
        document.getElementById('dmd-pos-h').value = it.rect[3];
        updateDmdPosPreview(false, false);
      });
    });
    presetsWrap.querySelectorAll('.dmd-preset-del').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const pid = btn.dataset.delPreset;
        if (!pid) return;
        try {
          const res = await api('/api/manage109/dmd-presets', {
            method: 'POST',
            body: JSON.stringify({ action: 'delete', id: pid }),
          });
          if (res.dmd_presets) {
            m109DmdPresets = res.dmd_presets;
            renderDmdPosTarget(m109DmdPosCtx.target);
          }
        } catch (err) {
          showBanner(err.message, 'err');
        }
      });
    });

    const noteEl = document.getElementById('dmd-pos-note');
    if (m109DmdPosCtx.isGlobalDefault) {
      noteEl.innerHTML = m109DmdPosCtx.deferSave
        ? '<strong>Global Default (<code>default-dmd.nix</code>):</strong> Saves this cutout into your migration options and writes <code>default-dmd.nix</code> into <code>[Plugin.Nixie] LayoutFolder</code> when you run Migration.'
        : '<strong>Global Default (<code>default-dmd.nix</code>):</strong> Writes <code>default-dmd.nix</code> into <code>[Plugin.Nixie] LayoutFolder</code> so all Global Default DMD tables use this cutout automatically.';
    } else if (targetKey === 'b2s' && info.is_pup_fallback) {
      noteEl.innerHTML = '<strong>PuP + B2S table:</strong> Updates <code>&lt;Displays&gt;&lt;DMD Target="ScoreView"&gt;</code> in this table&#39;s 10.9 <code>.directb2s</code> (plus a reversible <code>.b2s-overlay.json</code> sidecar) for B2S mode without changing PuP priority or <code>displays.pup</code>.';
    } else if (targetKey === 'b2s') {
      noteEl.innerHTML = 'Embeds <code>&lt;Displays&gt;&lt;DMD Target="ScoreView"&gt;</code> in <code>.directb2s</code> and updates <code>.b2s-overlay.json</code> so future <code>.directb2s</code> downloads can re-apply this exact position.';
    } else if (targetKey === 'nix' && info.is_pup_fallback) {
      noteEl.innerHTML = '<strong>PuP + Nixie fallback:</strong> Updates <code>&lt;Table&gt;.nix</code> for non-PuP / 2-screen B2S fallback without changing your PuP-Pack settings.';
    } else if (targetKey === 'nix') {
      noteEl.innerHTML = 'Updates <code>&lt;Table&gt;.nix</code> and enables Static PNG ScoreView in <code>&lt;Table&gt;.ini</code>.';
    } else {
      noteEl.innerHTML = 'Updates <code>displays.pup</code> inside this table&#39;s 10.9 <code>pupvideos/</code> folder.';
    }
    updateDmdPosPreview(false, false);
    if (!skipMediaLoad) loadDmdPosMedia(tbl, targetKey, info);
  }

  function openDmdPosModal(tbl, preferredTarget) {
    const keys = Object.keys(tbl.dmd_targets || {});
    if (!keys.length) return;
    const initialKey = (preferredTarget && tbl.dmd_targets[preferredTarget]) ? preferredTarget : keys[0];
    m109DmdPosCtx = { tbl, target: initialKey, isGlobalDefault: false, drafts: {}, dirty: {} };
    document.getElementById('dmd-pos-title').textContent = `DMD Position — ${tbl.stem}`;
    document.getElementById('dmd-pos-sub').textContent =
      keys.length > 1
        ? 'Drag or resize the DMD box over the preview media, or pick a preset below. Edits across tabs are kept until you click Apply.'
        : `Drag or resize the DMD box over the preview media, or pick a preset for ${dmdPosTargetLabel(initialKey)}.`;
    const applyBtn = document.getElementById('btn-dmd-pos-apply');
    applyBtn.textContent = 'Apply Position';
    applyBtn.disabled = false;
    document.getElementById('m109-dmd-pos-modal').classList.add('open');
    renderDmdPosTarget(initialKey);
  }

  // Interactive pointer drag & 8-handle resize over the live preview box
  (function initDmdPosDrag() {
    const rectEl = document.getElementById('dmd-pos-preview-rect');
    const boxEl = document.getElementById('dmd-pos-preview-box');
    if (!rectEl || !boxEl) return;
    let drag = null;

    rectEl.addEventListener('pointerdown', (ev) => {
      if (!m109DmdPosCtx) return;
      const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
      if (!info) return;
      const mode = (ev.target && ev.target.dataset && ev.target.dataset.drag) || 'move';
      const boxRect = boxEl.getBoundingClientRect();
      if (!boxRect.width || !boxRect.height) return;
      ev.preventDefault();
      try { rectEl.setPointerCapture(ev.pointerId); } catch (_e) {}
      drag = {
        mode,
        pointerId: ev.pointerId,
        startX: ev.clientX,
        startY: ev.clientY,
        boxW: boxRect.width,
        boxH: boxRect.height,
        cw: Math.max(1, Number(info.canvas[0]) || 1920),
        ch: Math.max(1, Number(info.canvas[1]) || 1080),
        x0: Math.max(0, parseInt(document.getElementById('dmd-pos-x').value, 10) || 0),
        y0: Math.max(0, parseInt(document.getElementById('dmd-pos-y').value, 10) || 0),
        w0: Math.max(1, parseInt(document.getElementById('dmd-pos-w').value, 10) || 1),
        h0: Math.max(1, parseInt(document.getElementById('dmd-pos-h').value, 10) || 1),
      };
    });

    rectEl.addEventListener('pointermove', (ev) => {
      if (!drag) return;
      const dx = Math.round(((ev.clientX - drag.startX) / drag.boxW) * drag.cw);
      const dy = Math.round(((ev.clientY - drag.startY) / drag.boxH) * drag.ch);
      const minW = Math.max(16, Math.round(drag.cw * 0.05));
      const minH = Math.max(8, Math.round(drag.ch * 0.04));
      const aspectRaw = (document.getElementById('dmd-pos-aspect') || {}).value || '4';
      const dispLockAspect = aspectRaw === 'free' ? 0 : Number(aspectRaw);
      const lockAspect = dispLockAspect > 0
        ? displayAspectToCanvasAspect(dispLockAspect, m109DmdPosCtx.target, drag.cw, drag.ch)
        : 0;
      let nx = drag.x0, ny = drag.y0, nw = drag.w0, nh = drag.h0;
      let snapV = false, snapH = false;

      if (drag.mode === 'move') {
        nx = Math.max(0, Math.min(drag.cw - nw, drag.x0 + dx));
        ny = Math.max(0, Math.min(drag.ch - nh, drag.y0 + dy));
        if (!ev.shiftKey) {
          const cx = Math.round((drag.cw - nw) / 2);
          const cy = Math.round((drag.ch - nh) / 2);
          if (Math.abs(nx - cx) <= Math.max(6, Math.round(drag.cw * 0.015))) { nx = cx; snapV = true; }
          if (Math.abs(ny - cy) <= Math.max(6, Math.round(drag.ch * 0.015))) { ny = cy; snapH = true; }
        }
      } else {
        const m = drag.mode;
        if (m.includes('e')) nw = Math.max(minW, Math.min(drag.cw - drag.x0, drag.w0 + dx));
        if (m.includes('s')) nh = Math.max(minH, Math.min(drag.ch - drag.y0, drag.h0 + dy));
        if (m.includes('w')) {
          const right = drag.x0 + drag.w0;
          nx = Math.max(0, Math.min(right - minW, drag.x0 + dx));
          nw = right - nx;
        }
        if (m.includes('n')) {
          const bottom = drag.y0 + drag.h0;
          ny = Math.max(0, Math.min(bottom - minH, drag.y0 + dy));
          nh = bottom - ny;
        }
        if (lockAspect > 0) {
          const maxH = Math.max(minH, Math.min(drag.ch, Math.floor(drag.cw / lockAspect)));
          if (m === 'n' || m === 's') {
            nh = Math.max(minH, Math.min(maxH, nh));
            nw = Math.round(nh * lockAspect);
            nx = Math.max(0, Math.min(drag.cw - nw, Math.round(drag.x0 + (drag.w0 - nw) / 2)));
            if (m === 'n') ny = Math.max(0, (drag.y0 + drag.h0) - nh);
          } else {
            nh = Math.max(minH, Math.min(maxH, Math.round(nw / lockAspect)));
            nw = Math.round(nh * lockAspect);
            if (m.includes('w')) nx = Math.max(0, (drag.x0 + drag.w0) - nw);
            if (m.includes('n')) {
              ny = Math.max(0, (drag.y0 + drag.h0) - nh);
            } else if (ny + nh > drag.ch) {
              nh = Math.max(minH, drag.ch - ny);
              nw = Math.round(nh * lockAspect);
              if (m.includes('w')) nx = Math.max(0, (drag.x0 + drag.w0) - nw);
            }
          }
        }
      }

      document.getElementById('dmd-pos-x').value = nx;
      document.getElementById('dmd-pos-y').value = ny;
      document.getElementById('dmd-pos-w').value = nw;
      document.getElementById('dmd-pos-h').value = nh;
      updateDmdPosPreview(snapV, snapH);
    });

    const endDrag = () => {
      if (!drag) return;
      try { rectEl.releasePointerCapture(drag.pointerId); } catch (_e) {}
      drag = null;
      updateDmdPosPreview(false, false);
    };
    rectEl.addEventListener('pointerup', endDrag);
    rectEl.addEventListener('pointercancel', endDrag);
  })();

  document.getElementById('dmd-pos-aspect').addEventListener('change', () => {
    if (!m109DmdPosCtx) return;
    const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
    if (!info) return;
    const aspectRaw = document.getElementById('dmd-pos-aspect').value;
    if (aspectRaw === 'free') return;
    const dispRatio = Number(aspectRaw);
    const cw = Math.max(1, Number(info.canvas[0]) || 1920);
    const ch = Math.max(1, Number(info.canvas[1]) || 1080);
    const ratio = displayAspectToCanvasAspect(dispRatio, m109DmdPosCtx.target, cw, ch);
    const x = Math.max(0, parseInt(document.getElementById('dmd-pos-x').value, 10) || 0);
    const y = Math.max(0, parseInt(document.getElementById('dmd-pos-y').value, 10) || 0);
    const w = Math.max(1, parseInt(document.getElementById('dmd-pos-w').value, 10) || 1);
    const h = Math.max(1, parseInt(document.getElementById('dmd-pos-h').value, 10) || 1);
    const [nx, ny, nw, nh] = snapRectToExactAspect(x, y, w, h, ratio, cw, ch);
    document.getElementById('dmd-pos-x').value = nx;
    document.getElementById('dmd-pos-y').value = ny;
    document.getElementById('dmd-pos-w').value = nw;
    document.getElementById('dmd-pos-h').value = nh;
    updateDmdPosPreview(false, false);
  });
  document.querySelectorAll('.dmd-quick-pos').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!m109DmdPosCtx) return;
      const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
      if (!info) return;
      const cw = Math.max(1, Number(info.canvas[0]) || 1920);
      const ch = Math.max(1, Number(info.canvas[1]) || 1080);
      const w = Math.max(1, parseInt(document.getElementById('dmd-pos-w').value, 10) || 1);
      const h = Math.max(1, parseInt(document.getElementById('dmd-pos-h').value, 10) || 1);
      const kind = btn.dataset.qpos;
      const padY = Math.round(ch * 0.045);
      if (kind === 'center-h') {
        document.getElementById('dmd-pos-x').value = Math.max(0, Math.round((cw - w) / 2));
      } else if (kind === 'center-v') {
        document.getElementById('dmd-pos-y').value = Math.max(0, Math.round((ch - h) / 2));
      } else if (kind === 'top') {
        document.getElementById('dmd-pos-y').value = Math.max(0, Math.min(ch - h, padY));
      } else if (kind === 'upper') {
        document.getElementById('dmd-pos-y').value = Math.max(0, Math.min(ch - h, Math.round((ch - h) * 0.25)));
      } else if (kind === 'lower') {
        document.getElementById('dmd-pos-y').value = Math.max(0, Math.min(ch - h, Math.round((ch - h) * 0.75)));
      } else if (kind === 'bottom') {
        document.getElementById('dmd-pos-y').value = Math.max(0, ch - h - padY);
      }
      updateDmdPosPreview(false, false);
    });
  });
  document.querySelectorAll('.dmd-quick-size').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (!m109DmdPosCtx) return;
      const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
      if (!info) return;
      const cw = Math.max(1, Number(info.canvas[0]) || 1920);
      const ch = Math.max(1, Number(info.canvas[1]) || 1080);
      const curX = Math.max(0, parseInt(document.getElementById('dmd-pos-x').value, 10) || 0);
      const curY = Math.max(0, parseInt(document.getElementById('dmd-pos-y').value, 10) || 0);
      const curW = Math.max(1, parseInt(document.getElementById('dmd-pos-w').value, 10) || 1);
      const curH = Math.max(1, parseInt(document.getElementById('dmd-pos-h').value, 10) || 1);
      const frac = Number(btn.dataset.qsize) || 0.86;
      const aspectRaw = (document.getElementById('dmd-pos-aspect') || {}).value || '4';
      const dispRatio = aspectRaw === 'free' ? 4 : Number(aspectRaw);
      const ratio = displayAspectToCanvasAspect(dispRatio, m109DmdPosCtx.target, cw, ch);
      const maxH = Math.max(8, Math.min(ch, Math.floor(cw / ratio)));
      const nh = Math.max(8, Math.min(maxH, Math.round((cw * frac) / ratio)));
      const nw = Math.min(cw, Math.round(nh * ratio));
      // Preserve current center point when resizing
      const cx = curX + curW / 2;
      const cy = curY + curH / 2;
      const nx = Math.max(0, Math.min(cw - nw, Math.round(cx - nw / 2)));
      const ny = Math.max(0, Math.min(ch - nh, Math.round(cy - nh / 2)));
      document.getElementById('dmd-pos-x').value = nx;
      document.getElementById('dmd-pos-y').value = ny;
      document.getElementById('dmd-pos-w').value = nw;
      document.getElementById('dmd-pos-h').value = nh;
      updateDmdPosPreview(false, false);
    });
  });
  document.getElementById('btn-dmd-save-preset').addEventListener('click', async () => {
    if (!m109DmdPosCtx) return;
    const nameEl = document.getElementById('dmd-pos-preset-name');
    const lbl = (nameEl && nameEl.value || '').trim();
    if (!lbl) {
      showBanner('Enter a name before saving a custom DMD preset.', 'warn');
      if (nameEl) nameEl.focus();
      return;
    }
    const info = (m109DmdPosCtx.tbl.dmd_targets || {})[m109DmdPosCtx.target];
    if (!info) return;
    const x = parseInt(document.getElementById('dmd-pos-x').value, 10) || 0;
    const y = parseInt(document.getElementById('dmd-pos-y').value, 10) || 0;
    const w = parseInt(document.getElementById('dmd-pos-w').value, 10) || 0;
    const h = parseInt(document.getElementById('dmd-pos-h').value, 10) || 0;
    try {
      const res = await api('/api/manage109/dmd-presets', {
        method: 'POST',
        body: JSON.stringify({
          action: 'save',
          label: lbl,
          scope: m109DmdPosCtx.target === 'b2s' ? 'b2s' : 'scoreview',
          canvas: [Number(info.canvas[0]) || 1920, Number(info.canvas[1]) || 1080],
          rect: [x, y, w, h],
        }),
      });
      if (nameEl) nameEl.value = '';
      if (res.dmd_presets) {
        m109DmdPresets = res.dmd_presets;
        // Preserve current x/y/w/h inputs while refreshing preset chips
        renderDmdPosTarget(m109DmdPosCtx.target);
        document.getElementById('dmd-pos-x').value = x;
        document.getElementById('dmd-pos-y').value = y;
        document.getElementById('dmd-pos-w').value = w;
        document.getElementById('dmd-pos-h').value = h;
        updateDmdPosPreview(false, false);
      }
      showBanner(`Saved custom DMD preset "${lbl}".`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-dmd-autodetect').addEventListener('click', runDmdAutoDetect);
  document.getElementById('btn-dmd-autodetect-next').addEventListener('click', () => {
    if (m109DmdDetectState && m109DmdDetectState.list.length > 1) {
      applyDmdAutoDetectMatch(m109DmdDetectState.idx + 1);
    }
  });
  document.getElementById('chk-dmd-dots').addEventListener('change', (ev) => {
    document.getElementById('dmd-pos-preview-rect').classList.toggle('is-dots', ev.target.checked);
  });
  document.getElementById('btn-dmd-vid-toggle').addEventListener('click', () => {
    const vid = document.getElementById('dmd-pos-bg-vid');
    const btn = document.getElementById('btn-dmd-vid-toggle');
    if (!vid || !btn) return;
    if (vid.paused) {
      vid.play().catch(() => {});
      btn.textContent = 'Pause';
    } else {
      vid.pause();
      btn.textContent = 'Play';
    }
  });

  ['dmd-pos-x', 'dmd-pos-y', 'dmd-pos-w', 'dmd-pos-h'].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', () => updateDmdPosPreview(false, false));
  });
  document.getElementById('btn-dmd-pos-cancel').addEventListener('click', () => {
    clearDmdPosMedia();
    document.getElementById('m109-dmd-pos-modal').classList.remove('open');
  });
  document.getElementById('btn-dmd-pos-apply').addEventListener('click', async () => {
    if (!m109DmdPosCtx) return;
    const applyBtn = document.getElementById('btn-dmd-pos-apply');
    const origLabel = applyBtn.textContent;
    applyBtn.disabled = true;
    applyBtn.textContent = 'Saving…';
    try {
      const rx = parseInt(document.getElementById('dmd-pos-x').value, 10) || 0;
      const ry = parseInt(document.getElementById('dmd-pos-y').value, 10) || 0;
      const rw = parseInt(document.getElementById('dmd-pos-w').value, 10) || 0;
      const rh = parseInt(document.getElementById('dmd-pos-h').value, 10) || 0;
      if (m109DmdPosCtx.isGlobalDefault && m109DmdPosCtx.deferSave) {
        if (!appState) appState = { options: {} };
        if (!appState.options) appState.options = {};
        appState.options.default_dmd_rect = `${rx},${ry},${rw},${rh}`;
        clearDmdPosMedia();
        document.getElementById('m109-dmd-pos-modal').classList.remove('open');
        refreshDefaultDmdRectHints();
        markSettingsDirty(true);
        showBanner(`Default With-DMD cutout set to X=${rx}, Y=${ry}, ${rw}×${rh}. Click Save Global Defaults or Save Settings to store it.`, 'ok');
        return;
      }
      if (m109DmdPosCtx.isGlobalDefault) {
        if (settingsDirty) await syncSettingsToServer();
        const defDmd = ((document.getElementById('opt-default_dmd_bg') || {}).value || '').trim();
        const defNo = ((document.getElementById('opt-default_nodmd_bg') || {}).value || '').trim();
        const res = await api('/api/manage109/global-defaults', {
          method: 'POST',
          body: JSON.stringify({
            default_dmd_bg: defDmd,
            default_nodmd_bg: defNo,
            dmd_rect: [rx, ry, rw, rh],
            keep_existing_dmd_image: !defDmd,
            keep_existing_nodmd_image: !defNo && Boolean(((m109LastData && m109LastData.nixie_defaults) || (appState && appState.nixie_defaults) || {}).has_nodmd_default),
            update_vpx109_ini: true,
            dry_run: false,
          }),
        });
        clearDmdPosMedia();
        document.getElementById('m109-dmd-pos-modal').classList.remove('open');
        if (res.options && appState) appState.options = Object.assign(appState.options || {}, res.options);
        if (res.scan) renderM109Table(res.scan);
        else {
          m109LastData = Object.assign(m109LastData || {}, { nixie_defaults: res.nixie_defaults });
          if (appState) appState.nixie_defaults = res.nixie_defaults;
          renderSettingsDefaultsStatus(m109LastData);
        }
        refreshDefaultDmdRectHints();
        refreshTabSummaries();
        showBanner(`Updated Global Default DMD cutout in default-dmd.nix (${rx},${ry} ${rw}×${rh}).`, 'ok');
        return;
      }
      syncCurrentDmdDraft();
      const dirtyKeys = Object.keys(m109DmdPosCtx.dirty || {}).filter((k) => m109DmdPosCtx.dirty[k]);
      const targetsToSave = dirtyKeys.length ? dirtyKeys : [m109DmdPosCtx.target];
      let lastRes = null;
      const savedLabels = [];
      for (const tgtKey of targetsToSave) {
        const d = (m109DmdPosCtx.drafts || {})[tgtKey] || { x: rx, y: ry, w: rw, h: rh };
        const payload = {
          stem: m109DmdPosCtx.tbl.stem,
          target: tgtKey,
          x: d.x,
          y: d.y,
          w: d.w,
          h: d.h,
          dry_run: false,
        };
        lastRes = await api('/api/manage109/dmd-position', { method: 'POST', body: JSON.stringify(payload) });
        savedLabels.push(`${dmdPosTargetLabel(tgtKey)} (${d.x},${d.y} ${d.w}×${d.h})`);
      }
      clearDmdPosMedia();
      document.getElementById('m109-dmd-pos-modal').classList.remove('open');
      if (lastRes && lastRes.scan) renderM109Table(lastRes.scan);
      showBanner(`Updated ${savedLabels.join(' & ')} for "${m109DmdPosCtx.tbl.stem}".`, 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
      const stEl = document.getElementById('dmd-autodetect-status');
      if (stEl) {
        stEl.textContent = `Save failed: ${err.message}`;
        stEl.className = 'dmd-autodetect-status is-warn';
        stEl.style.display = 'inline-block';
      }
      applyBtn.disabled = false;
      applyBtn.textContent = origLabel;
    } finally {
      if (!document.getElementById('m109-dmd-pos-modal').classList.contains('open')) {
        applyBtn.textContent = origLabel;
      }
    }
  });

  document.getElementById('btn-m109-modal-cancel').addEventListener('click', () => {
    document.getElementById('manage-preview-modal').classList.remove('open');
  });
  document.getElementById('btn-m109-modal-go').addEventListener('click', async () => {
    if (!m109PendingAction) return;
    const goBtn = document.getElementById('btn-m109-modal-go');
    goBtn.disabled = true;
    try {
      const { endpoint, payload, isB2s } = m109PendingAction;
      const res = await api(endpoint, { method: 'POST', body: JSON.stringify({ ...payload, dry_run: false }) });
      document.getElementById('manage-preview-modal').classList.remove('open');
      if (res.scan) renderM109Table(res.scan);
      const cnt = (res.result && res.result.counts) || {};
      if (isB2s) {
        if (endpoint === '/api/manage109/sync-b2spro-inis') {
          showBanner(`Synced [Plugin.B2S] -> [Plugin.B2SPro] INIs (applied: ${cnt.applied || 0}, skipped: ${cnt.skipped || 0}, errors: ${cnt.errors || 0}).`, (cnt.errors || 0) ? 'warn' : 'ok');
        } else {
          showBanner(`B2S overlays complete (applied: ${cnt.applied || 0}, removed: ${cnt.removed || 0}, errors: ${cnt.errors || 0}).`, (cnt.errors || 0) ? 'warn' : 'ok');
        }
      } else {
        showBanner(
          `Updated 10.9 tables (copied: ${cnt.copied || 0}, created: ${cnt.created || 0}, updated: ${cnt.updated || 0}, extracted: ${cnt.extracted || 0}, removed: ${cnt.removed || 0}, failed: ${cnt.failed || 0}).`,
          (cnt.failed || 0) ? 'warn' : 'ok'
        );
      }
    } catch (err) {
      showBanner(err.message, 'err');
      goBtn.disabled = false;
    }
  });

  // ---- v1.3.0: VPS-DB Tracking, Guided Installer / Upgrader, and Two-Way Media Sync ----

  function formatEpochDate(val) {
    if (val == null || val === '') return '';
    const num = Number(val);
    if (!Number.isFinite(num) || num <= 0) return '';
    const ms = num < 1e12 ? num * 1000 : num;
    const d = new Date(ms);
    if (Number.isNaN(d.getTime())) return '';
    return d.toISOString().slice(0, 10);
  }

  function formatEpochDateTime(val) {
    if (val == null || val === '') return '';
    const num = Number(val);
    if (!Number.isFinite(num) || num <= 0) return '';
    const ms = num < 1e12 ? num * 1000 : num;
    const d = new Date(ms);
    if (Number.isNaN(d.getTime())) return '';
    return d.toISOString().slice(0, 16).replace('T', ' ');
  }

  function parseDateToEpochMs(str) {
    const s = String(str || '').trim();
    if (!s) return null;
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (!m) return null;
    const ms = Date.UTC(parseInt(m[1], 10), parseInt(m[2], 10) - 1, parseInt(m[3], 10));
    return Number.isFinite(ms) ? ms : null;
  }

  function cleanVerPrefixJS(v) {
    return String(v || '').trim().replace(/^(?:ver(?:sion)?|v)\s*\.?\s*(?=\d)/i, '').trim();
  }

  function formatVerBadge(v) {
    const s = cleanVerPrefixJS(v);
    if (!s) return '';
    return /^[0-9]/.test(s) ? `v${s}` : s;
  }

  function normVerJS(v) {
    return cleanVerPrefixJS(v).replace(/\s+/g, ' ').toLowerCase();
  }

  function isPopperConfigured() {
    if (m109LastData && typeof m109LastData.has_popper_db === 'boolean') {
      if (m109LastData.has_popper_db) return true;
    }
    return Boolean(getSettingPath('source_popper_db'));
  }

  function vpsGameUrl(vpsId) {
    const id = String(vpsId || '').trim();
    return id ? `https://virtualpinballspreadsheet.github.io/?game=${encodeURIComponent(id)}` : '';
  }

  let vpsCacheLoaded = false;

  function updateVpsCacheStatusUI(info) {
    const data = info || {};
    const count = Number(data.games ?? data.games_count ?? data.game_count ?? 0);
    const ts = formatEpochDate(data.last_updated || data.fetched_at);
    const cached = Boolean(data.loaded || data.cached || count > 0);
    vpsCacheLoaded = cached;
    const text = cached
      ? `VPS-DB: ${count.toLocaleString()} games${ts ? ` · ${ts}` : ''}`
      : 'VPS-DB: not cached (click Refresh VPS-DB)';
    const mEl = document.getElementById('m109-vps-cache-status');
    const iEl = document.getElementById('inst-vps-cache-status');
    if (mEl) mEl.textContent = text;
    if (iEl) iEl.textContent = text;
  }

  async function refreshVpsStatusDisplay() {
    try {
      const res = await api('/api/vps/status');
      updateVpsCacheStatusUI(res.status || res);
    } catch (_e) {}
  }

  async function refreshVpsCatalog(triggerBtn) {
    hideBanner();
    const btns = [
      document.getElementById('btn-m109-vps-refresh'),
      document.getElementById('btn-inst-vps-refresh'),
    ].filter(Boolean);
    const origLabels = btns.map((b) => b.textContent);
    btns.forEach((b) => { b.disabled = true; b.textContent = 'Refreshing…'; });
    try {
      const res = await api('/api/vps/refresh', {
        method: 'POST',
        body: JSON.stringify({ force: true }),
      });
      const st = res.status || res;
      updateVpsCacheStatusUI(st);
      const cnt = Number(st.games ?? st.games_count ?? st.game_count ?? 0);
      showBanner(`VPS-DB catalog refreshed (${cnt.toLocaleString()} games).`, 'ok');
      if (m109Tables.length > 0) {
        runM109Scan().catch(() => {});
      }
      if (document.getElementById('tab-install')?.style.display !== 'none') {
        searchInstallVpsCatalog().catch(() => {});
      }
    } catch (err) {
      showBanner(`VPS-DB refresh failed: ${err.message}`, 'err');
    } finally {
      btns.forEach((b, idx) => {
        b.disabled = false;
        b.textContent = origLabels[idx] || 'Refresh VPS-DB';
      });
    }
  }

  document.getElementById('btn-m109-vps-refresh')?.addEventListener('click', () => refreshVpsCatalog());
  document.getElementById('btn-inst-vps-refresh')?.addEventListener('click', () => refreshVpsCatalog());

  // ---- Rich VPS Match / Link Modal ----
  const VPS_META_ALL_KEYS = ['title', 'authors', 'manufacturer', 'year', 'ipdb', 'type', 'theme', 'designer', 'players', 'features'];
  const VPS_META_DEFAULT_KEYS = ['authors', 'manufacturer', 'year', 'ipdb', 'type', 'theme', 'designer', 'players'];

  function normalizeVpsSyncFields(raw) {
    if (Array.isArray(raw)) {
      const allowed = new Set(raw.map((x) => String(x || '').trim()).filter(Boolean));
      return VPS_META_ALL_KEYS.filter((k) => allowed.has(k));
    }
    if (typeof raw === 'string') {
      const allowed = new Set(raw.split(',').map((x) => x.trim()).filter(Boolean));
      return VPS_META_ALL_KEYS.filter((k) => allowed.has(k));
    }
    return [...VPS_META_DEFAULT_KEYS];
  }

  function formatVpsMetaSummaryText(count, blankOnly) {
    const total = VPS_META_ALL_KEYS.length;
    return blankOnly ? `${count} of ${total} \u00b7 blank only` : `${count} of ${total} fields`;
  }

  function readVpsSyncFieldsFromSelector(sel) {
    const nodes = Array.from(document.querySelectorAll(sel));
    if (!nodes.length) return [...VPS_META_DEFAULT_KEYS];
    const checked = new Set();
    nodes.forEach((el) => {
      if (el.checked && el.dataset.vpsField) checked.add(el.dataset.vpsField);
    });
    return VPS_META_ALL_KEYS.filter((k) => checked.has(k));
  }

  function applyVpsSyncFieldsToDom(chkSelector, blankId, summaryId, fields, fillBlankOnly) {
    const fieldSet = new Set(normalizeVpsSyncFields(fields));
    document.querySelectorAll(chkSelector).forEach((el) => {
      el.checked = fieldSet.has(el.dataset.vpsField || '');
    });
    const blankEl = document.getElementById(blankId);
    if (blankEl) blankEl.checked = Boolean(fillBlankOnly);
    const sumEl = document.getElementById(summaryId);
    if (sumEl) {
      const count = VPS_META_ALL_KEYS.filter((k) => fieldSet.has(k)).length;
      sumEl.textContent = formatVpsMetaSummaryText(count, Boolean(fillBlankOnly));
    }
  }

  function getSettingsVpsSyncFields() {
    return readVpsSyncFieldsFromSelector('.set-vps-meta-chk');
  }

  function setSettingsVpsSyncFields(fields, fillBlankOnly) {
    applyVpsSyncFieldsToDom('.set-vps-meta-chk', 'opt-vps_fill_blank_only', 'settings-vps-meta-summary', fields, fillBlankOnly);
  }

  function getVpsModalSyncFields() {
    return readVpsSyncFieldsFromSelector('.vps-meta-chk');
  }

  function updateVpsMatchMetaSummary() {
    const count = getVpsModalSyncFields().length;
    const blankOnly = Boolean(document.getElementById('vps-match-fill-blank-only')?.checked);
    const sumEl = document.getElementById('vps-match-meta-summary');
    if (sumEl) sumEl.textContent = formatVpsMetaSummaryText(count, blankOnly);
  }

  function setVpsModalSyncFields(fields, fillBlankOnly) {
    applyVpsSyncFieldsToDom('.vps-meta-chk', 'vps-match-fill-blank-only', 'vps-match-meta-summary', fields, fillBlankOnly);
  }

  function updateVpsMatchMetaPreviews() {
    const game = vpsMatchCtx.selectedGame || null;
    const files = (game && Array.isArray(game.table_files)) ? game.table_files : [];
    const fid = vpsMatchCtx.selectedFileId || '';
    const chosen = fid ? (files.find((f) => (f.file_id || f.id) === fid) || null) : null;
    const joinList = (v) => (
      Array.isArray(v)
        ? v.filter((x) => x != null && String(x).trim() !== '').map((x) => String(x).trim()).join(', ')
        : (v != null ? String(v).trim() : '')
    );
    const vals = game ? {
      title: game.name != null ? String(game.name).trim() : '',
      authors: chosen ? joinList(chosen.authors) : '',
      manufacturer: game.manufacturer != null ? String(game.manufacturer).trim() : '',
      year: (game.year != null && String(game.year).trim() !== '') ? String(game.year).trim() : '',
      ipdb: (game.ipdb_id != null && String(game.ipdb_id).trim() !== '') ? String(game.ipdb_id).trim() : '',
      type: game.type != null ? String(game.type).trim() : '',
      theme: joinList(game.theme),
      designer: joinList(game.designers),
      players: (game.players != null && String(game.players).trim() !== '') ? String(game.players).trim() : '',
      features: chosen ? joinList(chosen.features) : '',
    } : {};
    document.querySelectorAll('#vps-match-meta-details [data-vps-field-preview]').forEach((el) => {
      const k = el.dataset.vpsFieldPreview || '';
      const txt = vals[k] || '';
      el.textContent = txt || '\u2014';
      el.title = txt;
      el.classList.toggle('has-val', Boolean(txt));
    });
  }

  let vpsMatchCtx = {
    stem: '',
    tbl: null,
    selectedGameId: '',
    selectedGame: null,
    selectedFileId: '',
  };

  function applyVpsLinkResponseToTable(stem, res) {
    if (res && res.scan) {
      renderM109Table(res.scan);
      return;
    }
    const tbl = m109Tables.find((x) => x.stem.toLowerCase() === String(stem || '').toLowerCase());
    if (tbl && res && res.vps_status) {
      tbl.vps_status = res.vps_status;
      tbl.has_info = true;
    }
    renderM109FilterPills();
    renderM109Rows();
  }

  function metaToStrList(val) {
    if (Array.isArray(val)) {
      return val.map((x) => (x == null ? '' : String(x).trim())).filter(Boolean);
    }
    if (typeof val === 'string') {
      return val.split(',').map((x) => x.trim()).filter(Boolean);
    }
    return [];
  }

  function metaPickVal(...vals) {
    for (const v of vals) {
      if (v == null) continue;
      if (Array.isArray(v)) {
        if (metaToStrList(v).length) return v;
        continue;
      }
      if (typeof v === 'string') {
        if (v.trim() !== '') return v.trim();
        continue;
      }
      return v;
    }
    return null;
  }

  function isSafeHttpUrl(url) {
    return /^https?:\/\/\S+$/i.test(String(url || '').trim());
  }

  function fmtMetaDate(val) {
    if (val == null || val === '') return '';
    if (typeof val === 'number' || /^\d+$/.test(String(val).trim())) {
      return formatEpochDate(Number(val));
    }
    const s = String(val).trim();
    if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(0, 10);
    return s;
  }

  function fmtMetaDateTime(val) {
    if (val == null || val === '') return '';
    if (typeof val === 'number' || /^\d+$/.test(String(val).trim())) {
      return formatEpochDateTime(Number(val));
    }
    const s = String(val).trim();
    if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(s)) return s.slice(0, 16).replace('T', ' ');
    return s;
  }

  function fmtMetaDurationSecs(val) {
    if (val == null || val === '') return '';
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return '';
    const s = Math.round(n);
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ${s % 60}s`;
    const h = Math.floor(m / 60);
    return `${h}h ${m % 60}m`;
  }

  function renderMetaPillsHtml(items, isCode) {
    const list = metaToStrList(items);
    if (!list.length) return '';
    const cls = isCode ? 'meta-pill meta-pill-code' : 'meta-pill';
    return `<div class="meta-pills">${list.map((it) => `<span class="${cls}">${esc(it)}</span>`).join('')}</div>`;
  }

  function renderMetaKvRowsHtml(rows) {
    const htmlRows = [];
    for (const row of rows) {
      const [label, rawVal, opts] = row;
      const o = opts || {};
      let valHtml = '';
      if (o.pills) {
        valHtml = renderMetaPillsHtml(rawVal, Boolean(o.pillCode));
      } else if (o.isHtml) {
        valHtml = rawVal ? String(rawVal) : '';
      } else if (rawVal != null && String(rawVal).trim() !== '') {
        const str = String(rawVal).trim();
        valHtml = o.code ? `<code>${esc(str)}</code>` : esc(str);
      }
      if (!valHtml) continue;
      htmlRows.push(`<div class="meta-kv-row"><div class="meta-k">${esc(label)}</div><div class="meta-v">${valHtml}</div></div>`);
    }
    return {
      count: htmlRows.length,
      html: htmlRows.length ? `<div class="meta-kv">${htmlRows.join('')}</div>` : '',
    };
  }

  function renderMetaVpsLinkHtml(vpsId) {
    const id = String(vpsId || '').trim();
    if (!id) return '';
    return `<a href="${esc(vpsGameUrl(id))}" target="_blank" rel="noopener" class="vps-ext-link" title="Open on Virtual Pinball Spreadsheet"><code>${esc(id)}</code> &#8599;</a>`;
  }

  function renderMetaExternalUrlHtml(url, linkText) {
    const u = String(url || '').trim();
    if (!u) return '';
    if (isSafeHttpUrl(u)) {
      return `<a href="${esc(u)}" target="_blank" rel="noopener" class="vps-ext-link">${esc(linkText || u)} &#8599;</a>`;
    }
    return esc(u);
  }

  function renderAllSourcesMetadataHtml(data, opts) {
    const compact = Boolean(opts && opts.compact);
    const d = data || {};
    const vi = d.vpx_info || {};
    const im = d.info_meta || {};
    const infoDoc = (d.info_doc && typeof d.info_doc === 'object') ? d.info_doc : null;
    const infoSec = (infoDoc && infoDoc.Info && typeof infoDoc.Info === 'object') ? infoDoc.Info : {};
    const vpxSec = (infoDoc && infoDoc.VPX && typeof infoDoc.VPX === 'object') ? infoDoc.VPX : {};
    const userSec = (infoDoc && infoDoc.User && typeof infoDoc.User === 'object') ? infoDoc.User : {};
    const vs = d.vps_status || {};
    const vg = d.vps_game || null;
    const pi = d.popper_info || null;

    const readInfo = (pascalKey, lowerKey, altPascalKey) => metaPickVal(
      infoSec[pascalKey],
      altPascalKey ? infoSec[altPascalKey] : undefined,
      im[lowerKey],
      im[pascalKey]
    );

    const folderName = metaPickVal(d.folder_name, d.stem) || '';
    const vpxName = metaPickVal(d.vpx_filename, d.vpx_name) || (d.stem ? `${d.stem}.vpx` : '');
    const vpxSz = d.vpx_size ? fmtBytes(d.vpx_size) : '';
    const vpxDate = formatEpochDate(d.vpx_mtime);
    const vpxMetaParen = [vpxSz, vpxDate].filter(Boolean).join(', ');
    const romVal = metaPickVal(d.rom);
    const romAliasLhs = metaPickVal(d.rom_alias_lhs, romVal);
    const romAliasTarget = metaPickVal(d.rom_alias_target);
    const hasB2sPro = Boolean(d.has_b2spro || d.b2s_is_pro);
    const hasB2s = Boolean(d.has_b2s || d.b2s_filename || hasB2sPro);
    const b2sLabel = hasB2sPro ? '.B2SPro' : (hasB2s ? '.directb2s' : '');
    const colorLabel = d.has_colorization ? String(d.colorization_kind || 'AltColor').toUpperCase() : '';
    const pupLabel = d.has_pup ? 'PuP-Pack' : (d.scoreview_mode ? String(d.scoreview_mode) : '');
    const curVpsId = metaPickVal(readInfo('VPSId', 'vps_id'), vs.vps_id, vg && vg.id) || '';

    const chip = (lbl, valHtml, titleAttr) => (
      `<span class="meta-summary-chip"${titleAttr ? ` title="${esc(titleAttr)}"` : ''}><span class="meta-summary-chip-lbl">${esc(lbl)}:</span><span class="meta-summary-chip-val">${valHtml}</span></span>`
    );

    const summaryChips = [
      chip('Folder', `<code>${esc(folderName || '—')}</code>`, d.table_dir || ''),
      chip(
        '.vpx',
        `<code>${esc(vpxName || '—')}</code>${vpxMetaParen ? ` <span class="muted">(${esc(vpxMetaParen)})</span>` : ''}`
      ),
      chip(
        'ROM',
        romAliasTarget
          ? `<code>${esc(romAliasLhs || '')} &rarr; ${esc(romAliasTarget)}</code>`
          : (romVal ? `<code>${esc(romVal)}</code>` : '<span class="muted">None</span>')
      ),
      chip(
        'Backglass',
        b2sLabel ? `<code>${esc(b2sLabel)}</code>` : '<span class="muted">None</span>',
        d.b2s_filename || ''
      ),
      chip(
        'Colorization',
        colorLabel ? `<code>${esc(colorLabel)}</code>` : '<span class="muted">None</span>'
      ),
      chip(
        'PuP',
        pupLabel ? `<code>${esc(pupLabel)}</code>` : '<span class="muted">None</span>'
      ),
      ...(d.uses_vpmu ? [chip('Plugin', '<code>VPMU</code>', 'VPMU plugin table (full-screen LCD on ScoreView via ctrl://VPMU)')] : []),
      chip(
        'VPS',
        curVpsId ? renderMetaVpsLinkHtml(curVpsId) : '<span class="muted">Unlinked</span>'
      ),
    ];
    if (!compact && d.media_count != null) {
      summaryChips.push(chip('Media', `<span>${esc(String(d.media_count))}</span>`));
    }

    // 1. .vpx Embedded (TableInfo + Script)
    const vpxRows = renderMetaKvRowsHtml([
      ['Title', vi.TableName],
      ['Author', vi.AuthorName],
      ['Version', vi.TableVersion],
      ['Release Date', vi.ReleaseDate],
      ['Website', renderMetaExternalUrlHtml(vi.AuthorWebSite), { isHtml: true }],
      ['Email', vi.AuthorEmail],
      ['Script Hints', d.script_versions, { pills: true, pillCode: true }],
    ]);
    const longVpxFields = [
      ['TableBlurb', vi.TableBlurb],
      ['TableRules', vi.TableRules],
      ['TableDescription', vi.TableDescription],
    ].filter(([, txt]) => txt != null && String(txt).trim() !== '');
    const longVpxHtml = longVpxFields.map(([lbl, txt]) => (
      `<details class="meta-long-details"><summary>${esc(lbl)}</summary><div class="meta-long-body">${esc(String(txt).trim())}</div></details>`
    )).join('');
    const vpxTotalCount = vpxRows.count + longVpxFields.length;
    const vpxBadge = vpxTotalCount > 0
      ? `<span class="badge b-ok">${vpxTotalCount} field${vpxTotalCount === 1 ? '' : 's'}</span>`
      : '<span class="badge b-empty">Empty</span>';
    const vpxCardHtml = `
      <div class="meta-src-card">
        <div class="meta-src-head">
          <div>
            <div class="meta-src-title">.vpx Embedded (TableInfo)</div>
            ${vpxName ? `<div class="meta-src-sub"><code>${esc(vpxName)}</code></div>` : ''}
          </div>
          ${vpxBadge}
        </div>
        ${vpxRows.html || (!longVpxHtml ? '<div class="meta-empty">No embedded TableInfo or script version hints found.</div>' : '')}
        ${longVpxHtml}
      </div>
    `;

    // 2. VPX 10.9 .info File
    const infoYear = readInfo('Year', 'year');
    const infoPlayers = readInfo('Players', 'players');
    const infoVpsId = readInfo('VPSId', 'vps_id');
    const infoTags = metaPickVal(userSec.Tags, infoSec.Tags, im.tags);
    const infoRows = renderMetaKvRowsHtml([
      ['Title', readInfo('Title', 'title')],
      ['Manufacturer', readInfo('Manufacturer', 'manufacturer')],
      ['Year', (infoYear != null && String(infoYear).trim() !== '' && Number(infoYear) !== 0) ? infoYear : null],
      ['Authors', metaToStrList(readInfo('Authors', 'authors')).join(', ')],
      ['Version', readInfo('Version', 'version')],
      ['ROM', readInfo('ROM', 'rom'), { code: true }],
      ['Type', readInfo('Type', 'type')],
      ['Theme', metaToStrList(readInfo('Theme', 'theme')).join(', ')],
      ['Designer', metaToStrList(readInfo('Designer', 'designer', 'Designers')).join(', ')],
      ['Players', (infoPlayers != null && String(infoPlayers).trim() !== '' && Number(infoPlayers) !== 0) ? infoPlayers : null],
      ['IPDB', readInfo('IPDBId', 'ipdb_id', 'IPDB')],
      ['VPS ID', infoVpsId ? renderMetaVpsLinkHtml(infoVpsId) : '', { isHtml: true }],
      ['Release Date', fmtMetaDate(readInfo('VPSReleaseDate', 'release_date', 'ReleaseDate'))],
      ['Installed Date', fmtMetaDate(readInfo('VPSInstalledAt', 'installed_at', 'DateAdded'))],
      ['Base File', readInfo('BaseFile', 'base_file'), { code: true }],
      ['Tags', infoTags, { pills: true }],
    ]);

    let infoSubHtml = '';
    if (!compact) {
      const vpxSubRows = renderMetaKvRowsHtml([
        ['Version', metaPickVal(vpxSec.Version, vpxSec.VPXVersion)],
        ['SaveDate', fmtMetaDateTime(vpxSec.SaveDate)],
      ]);
      const userSubRows = renderMetaKvRowsHtml([
        ['StartCount', (userSec.StartCount != null && userSec.StartCount !== '') ? String(userSec.StartCount) : null],
        ['LastRun', fmtMetaDateTime(userSec.LastRun)],
        ['RunTime', fmtMetaDurationSecs(userSec.RunTime)],
      ]);
      if (vpxSubRows.html) {
        infoSubHtml += `<div class="meta-sub-section"><div class="meta-sub-title">.info [VPX]</div>${vpxSubRows.html}</div>`;
      }
      if (userSubRows.html) {
        infoSubHtml += `<div class="meta-sub-section"><div class="meta-sub-title">.info [User]</div>${userSubRows.html}</div>`;
      }
    }
    const infoHasContent = Boolean(infoRows.html || infoSubHtml);
    const infoExists = d.info_exists !== undefined ? Boolean(d.info_exists) : Boolean(d.has_info || infoHasContent);
    const infoBadge = infoHasContent
      ? `<span class="badge b-ok">${infoRows.count} field${infoRows.count === 1 ? '' : 's'}</span>`
      : `<span class="badge b-empty">${infoExists ? 'Empty' : 'Not found'}</span>`;
    const infoCardHtml = `
      <div class="meta-src-card">
        <div class="meta-src-head">
          <div>
            <div class="meta-src-title">VPX 10.9 .info File</div>
            ${d.info_filename ? `<div class="meta-src-sub"><code>${esc(d.info_filename)}</code></div>` : ''}
          </div>
          ${infoBadge}
        </div>
        ${infoRows.html || (!infoSubHtml ? `<div class="meta-empty">${infoExists ? 'No populated fields in .info.' : 'No .info file found for this table.'}</div>` : '')}
        ${infoSubHtml}
      </div>
    `;

    // 3. PinUP Popper DB
    let popBadge = '<span class="badge b-empty">Checking&hellip;</span>';
    let popRows = { count: 0, html: '' };
    let popEmptyMsg = 'Loading PinUP Popper DB info&hellip;';
    if (pi) {
      if (pi.found) {
        popBadge = '<span class="badge b-ok">Found</span>';
        const popVer = metaPickVal(pi.version, pi.game_ver, pi.GameVer);
        const popAuthor = metaPickVal(pi.author, pi.Author, metaToStrList(pi.authors).join(', '));
        const popVps = metaPickVal(pi.vps_id, pi.web_game_id, pi.WEBGameID);
        const popYear = metaPickVal(pi.year, pi.Year);
        const popPlayers = metaPickVal(pi.players, pi.Players);
        const popRowsList = [
          ['Display', metaPickVal(pi.display, pi.Display)],
          ['GameName', metaPickVal(pi.game_name, pi.GameName), { code: true }],
          ['File Ver', popVer],
          ['Author', popAuthor],
          ['Manufacturer', metaPickVal(pi.manufacturer, pi.Manufacturer)],
          ['Year', (popYear != null && String(popYear).trim() !== '' && Number(popYear) !== 0) ? popYear : null],
          ['ROM', metaPickVal(pi.rom, pi.ROM), { code: true }],
          ['Type', metaPickVal(pi.game_type, pi.GameType)],
          ['Theme', metaToStrList(metaPickVal(pi.theme, pi.Theme)).join(', ')],
          ['Designer', metaToStrList(metaPickVal(pi.designer, pi.Designer)).join(', ')],
          ['Players', (popPlayers != null && String(popPlayers).trim() !== '' && Number(popPlayers) !== 0) ? popPlayers : null],
          ['IPDB', metaPickVal(pi.ipdb, pi.IPDB)],
          ['WEBGameID', popVps ? renderMetaVpsLinkHtml(popVps) : '', { isHtml: true }],
          ['File Date', fmtMetaDate(pi.date_file_updated)],
          ['Tags', metaPickVal(pi.tags, pi.Tags), { pills: true }],
        ];
        if (!compact) {
          popRowsList.push(
            ['Plays', (pi.start_count != null && pi.start_count !== '') ? String(pi.start_count) : null],
            ['Last Run', fmtMetaDateTime(pi.last_run)],
            ['Run Time', fmtMetaDurationSecs(pi.run_time)],
            ['AltRunMode', pi.alt_run_mode],
            ['AltExe', pi.alt_exe, { code: true }],
            ['KeepDisplays', pi.keep_displays]
          );
        }
        popRows = renderMetaKvRowsHtml(popRowsList);
        popEmptyMsg = 'Matched in Popper DB, but no fields populated.';
      } else if (pi.configured) {
        popBadge = '<span class="badge b-empty">Not in 10.9 DB</span>';
        popEmptyMsg = 'Not found in PinUP Popper 10.9 database.';
      } else {
        popBadge = '<span class="badge b-empty">Not configured</span>';
        popEmptyMsg = 'PinUP Popper database is not configured in Settings.';
      }
    }
    const popCardHtml = `
      <div class="meta-src-card">
        <div class="meta-src-head">
          <div>
            <div class="meta-src-title">PinUP Popper DB</div>
          </div>
          ${popBadge}
        </div>
        ${popRows.html || `<div class="meta-empty">${esc(popEmptyMsg)}</div>`}
      </div>
    `;

    // 4. VPS-DB (Linked) — shown in full mode only (skip in compact mode to avoid redundancy with VPS catalog below)
    let vpsCardHtml = '';
    if (!compact) {
      let vpsBadge = '<span class="badge b-empty">Unlinked</span>';
      if (vs.matched_update_available) {
        vpsBadge = '<span class="badge b-warn">Update Available</span>';
      } else if (vs.alt_newer_available) {
        vpsBadge = '<span class="badge b-popper">Newer Alt</span>';
      } else if (vs.linked && vs.matched_file) {
        vpsBadge = '<span class="badge b-ok">Up-to-Date</span>';
      } else if (vs.linked) {
        vpsBadge = '<span class="badge b-empty">Game Only</span>';
      }

      let vpsContentHtml = '<div class="meta-empty">Not linked to a VPS-DB entry yet. Click &ldquo;Link / Match VPS&hellip;&rdquo; below to match this table.</div>';
      if (vg || vs.linked) {
        const gObj = vg || {};
        const vpsGameId = metaPickVal(gObj.id, vs.vps_id);
        const gYear = metaPickVal(gObj.year, vs.year);
        const gPlayers = metaPickVal(gObj.players);
        const gameKv = renderMetaKvRowsHtml([
          ['Game Name', metaPickVal(gObj.name, vs.game_name)],
          ['Manufacturer', metaPickVal(gObj.manufacturer, vs.manufacturer)],
          ['Year', (gYear != null && String(gYear).trim() !== '' && Number(gYear) !== 0) ? gYear : null],
          ['VPS ID', vpsGameId ? renderMetaVpsLinkHtml(vpsGameId) : '', { isHtml: true }],
          ['Type', gObj.type],
          ['Theme', metaToStrList(gObj.theme).join(', ')],
          ['Designers', metaToStrList(gObj.designers).join(', ')],
          ['Players', (gPlayers != null && String(gPlayers).trim() !== '' && Number(gPlayers) !== 0) ? gPlayers : null],
          ['IPDB', gObj.ipdb_id],
          ['ROMs', gObj.roms, { pills: true, pillCode: true }],
        ]);

        const mf = (gObj.matched_file && typeof gObj.matched_file === 'object') ? gObj.matched_file : (vs.matched_file || null);
        let relHtml = '';
        if (mf || vs.installed_version) {
          const mfUrl = mf ? metaPickVal(mf.url, Array.isArray(mf.urls) ? mf.urls[0] : '') : '';
          const relKv = renderMetaKvRowsHtml([
            ['Authors', mf ? metaToStrList(mf.authors).join(', ') : ''],
            ['Version', metaPickVal(mf && mf.version, vs.installed_version)],
            ['Release Date', fmtMetaDate(metaPickVal(mf && mf.release_date, mf && mf.updated_at, vs.release_date, vs.installed_updated_at))],
            ['Features', mf ? mf.features : null, { pills: true }],
            ['Comment', mf ? mf.comment : ''],
            ['Release Link', mfUrl ? renderMetaExternalUrlHtml(mfUrl, 'Open Release Page') : '', { isHtml: true }],
          ]);
          if (relKv.html) {
            relHtml = `<div class="meta-sub-section"><div class="meta-sub-title">Matched Release</div>${relKv.html}</div>`;
          }
        }
        vpsContentHtml = (gameKv.html || '') + relHtml;
        if (!vpsContentHtml) {
          vpsContentHtml = '<div class="meta-empty">Linked VPS ID recorded, but catalog details are unavailable (refresh VPS-DB cache).</div>';
        }
      }

      vpsCardHtml = `
        <div class="meta-src-card">
          <div class="meta-src-head">
            <div>
              <div class="meta-src-title">VPS-DB (Linked)</div>
            </div>
            ${vpsBadge}
          </div>
          ${vpsContentHtml}
        </div>
      `;
    }

    const rawJsonHtml = (!compact && infoDoc)
      ? `<details class="meta-long-details meta-raw-json"><summary>Raw .info JSON</summary><pre><code>${esc(JSON.stringify(infoDoc, null, 2))}</code></pre></details>`
      : '';

    return `
      <div class="meta-root${compact ? ' meta-compact' : ''}">
        <div class="meta-summary-strip">${summaryChips.join('')}</div>
        <div class="meta-src-grid">
          ${vpxCardHtml}
          ${infoCardHtml}
          ${popCardHtml}
          ${vpsCardHtml}
        </div>
        ${rawJsonHtml}
      </div>
    `;
  }

  let tableMetaCtx = {
    stem: '',
    tbl: null,
    reqSeq: 0,
  };

  async function fetchAndRenderTableMetadata(tbl) {
    if (!tbl) return;
    const bodyEl = document.getElementById('table-meta-body');
    const refreshBtn = document.getElementById('btn-table-meta-refresh');
    const seq = ++tableMetaCtx.reqSeq;
    if (refreshBtn) refreshBtn.disabled = true;
    try {
      const res = await api('/api/manage109/table-metadata', {
        method: 'POST',
        body: JSON.stringify({ stem: tbl.stem }),
      });
      if (seq !== tableMetaCtx.reqSeq) return;
      const merged = Object.assign({}, tbl, res || {});
      if (bodyEl) {
        bodyEl.innerHTML = renderAllSourcesMetadataHtml(merged, { compact: false });
      }
    } catch (err) {
      if (seq !== tableMetaCtx.reqSeq) return;
      const loadingEl = document.getElementById('table-meta-loading');
      if (loadingEl) {
        loadingEl.style.color = 'var(--err)';
        loadingEl.textContent = `Failed to load full metadata: ${err.message}`;
      }
    } finally {
      if (seq === tableMetaCtx.reqSeq && refreshBtn) {
        refreshBtn.disabled = false;
      }
    }
  }

  function openTableMetadataModal(tbl) {
    if (!tbl) return;
    tableMetaCtx.stem = tbl.stem;
    tableMetaCtx.tbl = tbl;
    const modal = document.getElementById('table-meta-modal');
    const titleEl = document.getElementById('table-meta-title');
    const subEl = document.getElementById('table-meta-sub');
    const bodyEl = document.getElementById('table-meta-body');
    if (titleEl) titleEl.textContent = `Table Metadata \u2014 ${tbl.stem}`;
    if (subEl) subEl.textContent = 'All metadata sources: .vpx embedded TableInfo, .info JSON, PinUP Popper DB, and VPS-DB.';
    if (bodyEl) {
      bodyEl.innerHTML = `
        <div id="table-meta-loading" class="muted" style="font-size:12px; margin-bottom:8px;">Loading full metadata from .vpx, .info, Popper DB, and VPS-DB&hellip;</div>
        ${renderAllSourcesMetadataHtml(tbl, { compact: false })}
      `;
    }
    modal?.classList.add('open');
    fetchAndRenderTableMetadata(tbl);
  }

  document.getElementById('btn-table-meta-close')?.addEventListener('click', () => {
    document.getElementById('table-meta-modal')?.classList.remove('open');
  });
  document.getElementById('table-meta-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'table-meta-modal') {
      ev.target.classList.remove('open');
    }
  });
  document.getElementById('btn-table-meta-refresh')?.addEventListener('click', () => {
    if (!tableMetaCtx.tbl) return;
    const latest = m109Tables.find((t) => t.stem === tableMetaCtx.stem) || tableMetaCtx.tbl;
    tableMetaCtx.tbl = latest;
    const bodyEl = document.getElementById('table-meta-body');
    if (bodyEl) {
      let loadingEl = document.getElementById('table-meta-loading');
      if (!loadingEl) {
        loadingEl = document.createElement('div');
        loadingEl.id = 'table-meta-loading';
        loadingEl.className = 'muted';
        loadingEl.style.cssText = 'font-size:12px; margin-bottom:8px;';
        bodyEl.prepend(loadingEl);
      }
      loadingEl.style.color = '';
      loadingEl.textContent = 'Refreshing metadata\u2026';
    }
    fetchAndRenderTableMetadata(latest);
  });
  document.getElementById('btn-table-meta-vps')?.addEventListener('click', () => {
    const tbl = m109Tables.find((t) => t.stem === tableMetaCtx.stem) || tableMetaCtx.tbl;
    document.getElementById('table-meta-modal')?.classList.remove('open');
    if (tbl) openVpsMatchModal(tbl);
  });
  document.getElementById('btn-table-meta-edit-info')?.addEventListener('click', () => {
    const tbl = m109Tables.find((t) => t.stem === tableMetaCtx.stem) || tableMetaCtx.tbl;
    document.getElementById('table-meta-modal')?.classList.remove('open');
    if (tbl) openInfoEditorModal(tbl);
  });

  function renderVpsMatchContextCard(tbl, details) {
    const box = document.getElementById('vps-match-context');
    if (!box) return;
    const d = Object.assign({}, tbl || {}, details || {});
    box.innerHTML = renderAllSourcesMetadataHtml(d, { compact: true });
  }

  function confBadgeHtml(conf) {
    if (conf === 'exact') return '<span class="badge b-ok">exact</span>';
    if (conf === 'high') return '<span class="badge b-popper">high</span>';
    if (conf === 'suggested') return '<span class="badge b-warn">suggested</span>';
    return '';
  }

  function renderVpsMatchCandidates(candidates, activeId) {
    const wrap = document.getElementById('vps-match-candidates');
    if (!wrap) return;
    const list = Array.isArray(candidates) ? candidates : [];
    if (!list.length) {
      wrap.innerHTML = '<div class="muted" style="padding:8px; font-size:12px;">No matching VPS games found. Try searching by title, ROM, or VPSId above.</div>';
      return;
    }
    wrap.innerHTML = list.map((g) => {
      const gid = g.vps_id || g.id || '';
      const active = gid === activeId ? 'active' : '';
      const mfrYr = [g.manufacturer || '', g.year || ''].filter(Boolean).join(' ');
      const roms = Array.isArray(g.roms) && g.roms.length ? `<code>${esc(g.roms.slice(0, 3).join(', '))}</code>` : '';
      const cnt = g.vpx_count != null ? `${g.vpx_count} VPX` : '';
      const bestAuths = Array.isArray(g.best_file_matched_authors) ? g.best_file_matched_authors.filter(Boolean) : [];
      const authorBadge = bestAuths.length
        ? `<span class="badge b-ok" title="Author match found in releases">&#9733; ${esc(bestAuths.slice(0, 2).join(', '))}</span>`
        : '';
      const reasons = Array.isArray(g.match_reasons) && g.match_reasons.length
        ? `<span class="muted" style="font-size:11px;">(${esc(g.match_reasons.join(', '))})</span>`
        : '';
      return `
        <button type="button" class="vps-cand-item ${active}" data-vps-cand-id="${esc(gid)}" data-best-fid="${esc(g.best_file_id || '')}">
          <div>
            <strong>${esc(g.name || gid)}</strong>
            ${mfrYr ? `<span class="muted"> (${esc(mfrYr)})</span>` : ''}
            ${roms ? ` &middot; ${roms}` : ''}
            ${reasons}
          </div>
          <div class="row" style="gap:6px;">
            ${authorBadge}
            ${confBadgeHtml(g.confidence)}
            ${cnt ? `<span class="badge b-empty">${esc(cnt)}</span>` : ''}
          </div>
        </button>
      `;
    }).join('');

    wrap.querySelectorAll('.vps-cand-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        const gid = btn.dataset.vpsCandId || '';
        const bfid = btn.dataset.bestFid || '';
        wrap.querySelectorAll('.vps-cand-item').forEach((x) => x.classList.toggle('active', x === btn));
        selectVpsMatchGame(gid, bfid || undefined);
      });
    });
  }

  function parseNumericVerTupleJS(v) {
    const clean = cleanVerPrefixJS(v || '');
    if (!clean) return null;
    const m = clean.match(/^(\d+(?:\.\d+)*)/);
    if (!m) return null;
    const parts = m[1].split('.').map((p) => Number.parseInt(p, 10));
    if (parts.some((n) => Number.isNaN(n))) return null;
    if (parts.length === 1 && parts[0] >= 1900) return null;
    return parts;
  }

  function cmpVerTupleJS(a, b) {
    const ta = parseNumericVerTupleJS(a);
    const tb = parseNumericVerTupleJS(b);
    if (!ta || !tb) return null;
    const n = Math.max(ta.length, tb.length);
    for (let i = 0; i < n; i += 1) {
      const va = i < ta.length ? ta[i] : 0;
      const vb = i < tb.length ? tb[i] : 0;
      if (va !== vb) return va < vb ? -1 : 1;
    }
    return 0;
  }

  function isOlderThanVpsReleaseJS(installedVer, vpsVer) {
    const c = cmpVerTupleJS(installedVer, vpsVer);
    return c !== null && c < 0;
  }

  function applySelectedReleaseToVpsMatchInputs(forceOverwrite) {
    const verInp = document.getElementById('vps-match-ver');
    const relDateInp = document.getElementById('vps-match-release-date');
    const files = (vpsMatchCtx.selectedGame && vpsMatchCtx.selectedGame.table_files) || [];
    const chosen = files.find((f) => (f.file_id || f.id) === vpsMatchCtx.selectedFileId) || null;
    if (chosen) {
      const relMs = chosen.release_date ?? chosen.updated_at ?? null;
      const relStr = formatEpochDate(relMs);
      vpsMatchCtx.selectedReleaseDateMs = relMs;
      vpsMatchCtx.selectedReleaseDateStr = relStr;
      if (forceOverwrite) {
        const curVer = verInp ? verInp.value.trim() : '';
        const chosenVer = cleanVerPrefixJS(chosen.version || '');
        if (curVer && chosenVer && isOlderThanVpsReleaseJS(curVer, chosenVer)) {
          // Installed version is older than the latest VPS release: keep installed version
          // and do NOT stamp the latest VPS release's date onto this older table.
          if (relDateInp && relDateInp.value.trim() === relStr) {
            relDateInp.value = '';
          }
        } else {
          if (verInp) verInp.value = chosenVer;
          if (relDateInp) relDateInp.value = relStr;
        }
      }
    } else {
      vpsMatchCtx.selectedReleaseDateMs = null;
      vpsMatchCtx.selectedReleaseDateStr = '';
      // "Game only": do NOT wipe #vps-match-ver or #vps-match-release-date if already filled.
    }
  }

  async function selectVpsMatchGame(vpsId, preferredFileId, opts) {
    const preserveExistingInputs = Boolean(opts && opts.preserveExistingInputs);
    const wrap = document.getElementById('vps-match-releases-wrap');
    const listEl = document.getElementById('vps-match-releases');
    const titleEl = document.getElementById('vps-match-selected-game-title');
    const idEl = document.getElementById('vps-match-selected-game-id');
    const saveBtn = document.getElementById('btn-vps-match-save');
    if (!vpsId || !wrap || !listEl) return;

    vpsMatchCtx.selectedGameId = vpsId;
    vpsMatchCtx.selectedGame = null;
    updateVpsMatchMetaPreviews();
    wrap.style.display = 'block';
    listEl.innerHTML = '<div class="muted" style="padding:8px;">Loading releases&hellip;</div>';
    if (saveBtn) saveBtn.disabled = false;

    try {
      const stemQ = vpsMatchCtx.stem ? `&stem=${encodeURIComponent(vpsMatchCtx.stem)}` : '';
      const res = await api(`/api/vps/game?id=${encodeURIComponent(vpsId)}${stemQ}`);
      const game = res.game || res;
      vpsMatchCtx.selectedGame = game;
      if (titleEl) {
        const mfrYr = [game.manufacturer || '', game.year || ''].filter(Boolean).join(' ');
        titleEl.textContent = `${game.name || vpsId}${mfrYr ? ` (${mfrYr})` : ''}`;
      }
      if (idEl) {
        const effId = game.id || vpsId;
        idEl.innerHTML = effId
          ? `VPS: <a href="${esc(vpsGameUrl(effId))}" target="_blank" rel="noopener" class="vps-ext-link"><code>${esc(effId)}</code> &#8599;</a>`
          : '';
      }

      const allFiles = Array.isArray(game.table_files) ? game.table_files : [];
      const vpxFiles = allFiles.filter((f) => String(f.table_format || 'VPX').toLowerCase() === 'vpx');
      const rawFiles = vpxFiles.length ? vpxFiles : allFiles;
      const files = rawFiles.map((f, idx) => ({ f, idx })).sort((a, b) => {
        const fa = a.f;
        const fb = b.f;
        const aBest = fa.is_best_match ? 1 : 0;
        const bBest = fb.is_best_match ? 1 : 0;
        if (aBest !== bBest) return bBest - aBest;

        const aScore = Number(fa.match_score || 0);
        const bScore = Number(fb.match_score || 0);
        const aMatched = (aScore >= 20 || (Array.isArray(fa.matched_authors) && fa.matched_authors.length > 0)) ? 1 : 0;
        const bMatched = (bScore >= 20 || (Array.isArray(fb.matched_authors) && fb.matched_authors.length > 0)) ? 1 : 0;
        if (aMatched !== bMatched) return bMatched - aMatched;
        if (aMatched && bMatched && aScore !== bScore) return bScore - aScore;

        return a.idx - b.idx;
      }).map((x) => x.f);

      const curVs = (vpsMatchCtx.tbl && vpsMatchCtx.tbl.vps_status) || {};
      let initFid = '';
      if (typeof preferredFileId === 'string' && preferredFileId) {
        initFid = preferredFileId;
      } else if (curVs.vps_id && curVs.vps_id === vpsId) {
        if (curVs.vps_file_id) {
          initFid = curVs.vps_file_id;
        } else if (res.best_file_id && preferredFileId === undefined && !preserveExistingInputs) {
          initFid = res.best_file_id;
        } else {
          initFid = '';
        }
      } else {
        initFid = res.best_file_id || (files[0] ? (files[0].file_id || files[0].id || '') : '');
      }
      vpsMatchCtx.selectedFileId = initFid;

      const rowsHtml = files.map((f) => {
        const fid = f.file_id || f.id || '';
        const checked = fid === initFid ? 'checked' : '';
        const matchedAuthors = Array.isArray(f.matched_authors) ? f.matched_authors.filter(Boolean) : [];
        const matchedLower = matchedAuthors.map((a) => String(a).toLowerCase()).filter(Boolean);
        const authorsHtml = Array.isArray(f.authors) && f.authors.length
          ? f.authors.map((a) => {
              const aLow = String(a).toLowerCase();
              const isHit = matchedLower.some((m) => aLow === m || aLow.includes(m));
              return isHit ? `<span class="vps-author-hit">${esc(a)}</span>` : esc(a);
            }).join(', ')
          : 'Unknown author';
        const reasons = Array.isArray(f.match_reasons) ? f.match_reasons : [];
        const isBest = Boolean(f.is_best_match);
        const hasAuthorMatch = matchedAuthors.length > 0;
        const rowCls = isBest
          ? 'vps-rel-row vps-rel-best'
          : (hasAuthorMatch ? 'vps-rel-row vps-rel-author' : 'vps-rel-row');
        const bestTag = isBest ? '<span class="badge b-ok vps-best-badge">&#9733; Best Match</span>' : '';
        const authorMatchTag = hasAuthorMatch
          ? `<span class="badge b-popper" title="Matched table author metadata">Author: ${esc(matchedAuthors.slice(0, 2).join(', '))}</span>`
          : '';
        const verMatchTag = (reasons.includes('version') || reasons.includes('version-stem'))
          ? '<span class="badge b-ok">Version match</span>'
          : '';
        const editionTag = reasons.includes('edition')
          ? '<span class="badge b-empty">Edition</span>'
          : '';
        const ver = f.version ? formatVerBadge(f.version) : 'no version';
        const dt = formatEpochDate(f.release_date ?? f.updated_at) || '—';
        const feats = Array.isArray(f.features) && f.features.length ? f.features.map((ft) => `<span class="badge b-empty">${esc(ft)}</span>`).join(' ') : '';
        const patchTag = f.is_vpu_patch ? '<span class="badge b-popper">VPU Patch</span>' : '';
        const vrTag = f.is_vr_only ? '<span class="badge b-empty">VR</span>' : '';
        const brokenTag = f.broken ? '<span class="badge b-warn">Broken</span>' : '';
        const comment = f.comment ? `<div class="muted" style="font-size:11px; margin-top:2px;">${esc(f.comment)}</div>` : '';
        return `
          <label class="${rowCls}">
            <input type="radio" name="vps-match-file" value="${esc(fid)}" ${checked}>
            <div style="flex:1; min-width:0;">
              <div class="row" style="gap:6px; flex-wrap:wrap;">
                <strong>${authorsHtml}</strong>
                <span>${esc(ver)}</span>
                <span class="muted">(${esc(dt)})</span>
                ${bestTag}${authorMatchTag}${verMatchTag}${editionTag}${patchTag}${vrTag}${brokenTag}${feats}
              </div>
              ${comment}
            </div>
          </label>
        `;
      }).join('');

      const gameOnlyChecked = !initFid ? 'checked' : '';
      listEl.innerHTML = rowsHtml + `
        <label class="vps-rel-row">
          <input type="radio" name="vps-match-file" value="" ${gameOnlyChecked}>
          <div>
            <strong>Game only &mdash; my installed version is not listed on VPS</strong>
            <div class="muted" style="font-size:11px;">Links <code>VPSId</code> to this game without binding a specific release file (edit version &amp; dates below if desired).</div>
          </div>
        </label>
      `;

      if (listEl.querySelector('.vps-rel-best')) {
        listEl.scrollTop = 0;
      }

      listEl.querySelectorAll('input[name="vps-match-file"]').forEach((r) => {
        r.addEventListener('change', () => {
          vpsMatchCtx.selectedFileId = r.value;
          applySelectedReleaseToVpsMatchInputs(true);
          updateVpsMatchMetaPreviews();
        });
      });
      applySelectedReleaseToVpsMatchInputs(!preserveExistingInputs);
      updateVpsMatchMetaPreviews();
    } catch (err) {
      listEl.innerHTML = `<div style="color:var(--err); padding:8px;">${esc(err.message)}</div>`;
    }
  }

  async function openVpsMatchModal(tbl) {
    if (!tbl) return;
    vpsMatchCtx = {
      stem: tbl.stem,
      tbl,
      selectedGameId: '',
      selectedGame: null,
      selectedFileId: '',
      selectedReleaseDateMs: null,
      selectedReleaseDateStr: '',
    };
    const modal = document.getElementById('vps-match-modal');
    document.getElementById('vps-match-title').textContent = `Link / Match VPS — ${tbl.stem}`;
    document.getElementById('vps-match-sub').textContent = 'Match this 10.9 table to a VPS-DB game and author release to enable update tracking.';
    const vs = tbl.vps_status || {};
    const verInp = document.getElementById('vps-match-ver');
    const relDateInp = document.getElementById('vps-match-release-date');
    const instDateInp = document.getElementById('vps-match-install-date');
    const popChk = document.getElementById('vps-match-popper-chk');
    if (verInp) verInp.value = cleanVerPrefixJS(vs.installed_version || '');
    const origRelMs = vs.release_date ?? vs.installed_updated_at ?? null;
    const origRelStr = formatEpochDate(origRelMs);
    if (relDateInp) relDateInp.value = origRelStr;
    const origInstMs = vs.installed_at ?? null;
    const origInstStr = formatEpochDate(origInstMs);
    if (instDateInp) instDateInp.value = origInstStr;
    vpsMatchCtx.origReleaseDateStr = origRelStr;
    vpsMatchCtx.origReleaseDateMs = origRelMs;
    vpsMatchCtx.origInstalledAtStr = origInstStr;
    vpsMatchCtx.origInstalledAt = origInstMs;
    vpsMatchCtx.instDateUserEdited = false;
    applyVpsMatchInstallDateSeed(tbl, null, { onlyIfEmpty: true });
    if (popChk) {
      const hasPop = isPopperConfigured();
      popChk.disabled = !hasPop;
      popChk.checked = hasPop;
      const lbl = popChk.closest('label');
      if (lbl) {
        lbl.style.opacity = hasPop ? '' : '0.52';
        lbl.style.cursor = hasPop ? '' : 'not-allowed';
        lbl.title = hasPop
          ? 'Also update WEBGameID / GAMEVER in PUPDatabase.db'
          : 'Configure PinUP Popper Database in Settings to enable PinUP Popper updates';
      }
    }

    const infoObj = (tbl.info_doc && tbl.info_doc.Info) || {};
    const qSeed = infoObj.Title || (tbl.info_meta && (tbl.info_meta.title || tbl.info_meta.Title)) || (tbl.vpx_info && tbl.vpx_info.TableName) || tbl.stem.replace(/\s*\([^)]*\)\s*$/, '');
    const qEl = document.getElementById('vps-match-q');
    if (qEl) qEl.value = qSeed;
    const metaDet = document.getElementById('vps-match-meta-details');
    if (metaDet) metaDet.open = false;
    const metaStatus = document.getElementById('vps-meta-save-status');
    if (metaStatus) metaStatus.textContent = '';
    const savedOpts = (appState && appState.options) || {};
    const initFields = ('vps_sync_fields' in savedOpts)
      ? normalizeVpsSyncFields(savedOpts.vps_sync_fields)
      : [...VPS_META_DEFAULT_KEYS];
    const initBlank = ('vps_fill_blank_only' in savedOpts)
      ? Boolean(savedOpts.vps_fill_blank_only)
      : false;
    setVpsModalSyncFields(initFields, initBlank);
    updateVpsMatchMetaPreviews();
    document.getElementById('vps-match-releases-wrap').style.display = 'none';
    document.getElementById('btn-vps-match-save').disabled = !vs.vps_id;
    document.getElementById('vps-match-candidates').innerHTML = '<div class="muted" style="padding:8px;">Finding suggested VPS matches&hellip;</div>';
    renderVpsMatchContextCard(tbl, null);
    modal.classList.add('open');

    try {
      const res = await api('/api/manage109/vps-suggest', {
        method: 'POST',
        body: JSON.stringify({ stem: tbl.stem }),
      });
      const details = res.table || res.details || res;
      vpsMatchCtx.details = details || null;
      if (details) {
        renderVpsMatchContextCard(tbl, details);
        applyVpsMatchInstallDateSeed(tbl, details, { onlyIfEmpty: true });
        if (verInp && !verInp.value.trim()) {
          const vi0 = details.vpx_info || {};
          const im0 = details.info_meta || {};
          const pi0 = (details.popper_info && details.popper_info.found) ? details.popper_info : {};
          const seedVer = cleanVerPrefixJS(vi0.TableVersion || im0.version || pi0.version || pi0.game_ver || '');
          if (seedVer) verInp.value = seedVer;
        }
      }
      const cands = res.suggestions || res.candidates || [];
      const initGid = vs.vps_id || (cands[0] ? (cands[0].vps_id || cands[0].id || '') : '');
      const initFid = vs.vps_id
        ? (vs.vps_file_id || '')
        : (cands[0] && cands[0].best_file_id ? cands[0].best_file_id : undefined);
      renderVpsMatchCandidates(cands, initGid);
      if (initGid) {
        const keepSaved = Boolean(vs.vps_id && vs.vps_id === initGid && (vs.manual_version || vs.installed_version));
        await selectVpsMatchGame(initGid, initFid, { preserveExistingInputs: keepSaved });
      }
    } catch (err) {
      document.getElementById('vps-match-candidates').innerHTML = `<div style="color:var(--err); padding:8px;">${esc(err.message)}</div>`;
    }
  }

  async function searchVpsMatchManual() {
    const q = (document.getElementById('vps-match-q')?.value || '').trim();
    const wrap = document.getElementById('vps-match-candidates');
    if (!wrap) return;
    wrap.innerHTML = '<div class="muted" style="padding:8px;">Searching VPS-DB&hellip;</div>';
    try {
      const res = await api(`/api/vps/search?q=${encodeURIComponent(q)}&format=`);
      const list = Array.isArray(res) ? res : (res.results || res.games || []);
      renderVpsMatchCandidates(list, vpsMatchCtx.selectedGameId);
    } catch (err) {
      wrap.innerHTML = `<div style="color:var(--err); padding:8px;">${esc(err.message)}</div>`;
    }
  }

  document.getElementById('btn-vps-match-search')?.addEventListener('click', searchVpsMatchManual);
  document.getElementById('vps-match-q')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); searchVpsMatchManual(); }
  });
  function normalizeDateYmd(raw) {
    if (raw == null || raw === '') return '';
    if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
      return formatEpochDate(raw) || '';
    }
    const s = String(raw).trim();
    if (!s) return '';
    if (/^\d+$/.test(s)) {
      return formatEpochDate(Number(s)) || '';
    }
    const mIso = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (mIso) return `${mIso[1]}-${mIso[2]}-${mIso[3]}`;
    const ms = Date.parse(s);
    if (!Number.isNaN(ms) && ms > 0) {
      return formatEpochDate(ms) || '';
    }
    return '';
  }

  function applyVpsMatchInstallDateSeed(tbl, details, opts) {
    const onlyIfEmpty = Boolean(opts && opts.onlyIfEmpty);
    const instDateInp = document.getElementById('vps-match-install-date');
    const hintEl = document.getElementById('vps-match-install-date-hint');
    const chipsEl = document.getElementById('vps-match-install-date-chips');
    if (!instDateInp) return;

    const det = details || {};
    const vs = (det.vps_status || (tbl && tbl.vps_status) || {});
    const pi = (det.popper_info && det.popper_info.found) ? det.popper_info : {};
    const savedStr = normalizeDateYmd(vs.installed_at);
    const vpxStr = normalizeDateYmd(det.vpx_mtime ?? (tbl && tbl.vpx_mtime));
    const popUpdStr = normalizeDateYmd(pi.date_file_updated);
    const popAddStr = normalizeDateYmd(pi.date_added);
    const todayStr = formatEpochDate(Date.now());

    // Priority: 1) Saved .info InstalledAt, 2) .vpx file mtime, 3) Popper DateFileUpdated, 4) Popper DateAdded
    let bestStr = '';
    let bestSource = '';
    if (savedStr) {
      bestStr = savedStr;
      bestSource = 'Saved in .info';
    } else if (vpxStr) {
      bestStr = vpxStr;
      bestSource = 'Auto-filled from .vpx file date';
    } else if (popUpdStr) {
      bestStr = popUpdStr;
      bestSource = 'Auto-filled from Popper FileUpdated';
    } else if (popAddStr) {
      bestStr = popAddStr;
      bestSource = 'Auto-filled from Popper DateAdded';
    }

    if (!vpsMatchCtx.instDateUserEdited) {
      if (!onlyIfEmpty || !instDateInp.value.trim()) {
        if (bestStr) instDateInp.value = bestStr;
        if (hintEl) hintEl.textContent = bestSource || '';
      } else if (hintEl && !hintEl.textContent && bestSource && instDateInp.value.trim() === bestStr) {
        hintEl.textContent = bestSource;
      }
    }

    if (chipsEl) {
      const chipDefs = [];
      const addChip = (label, ymd, sourceLabel) => {
        if (!ymd) return;
        if (chipDefs.some((c) => c.label === label)) return;
        chipDefs.push({ label, ymd, sourceLabel });
      };
      if (vpxStr) addChip(`.vpx (${vpxStr})`, vpxStr, 'From .vpx file date');
      if (popUpdStr && popUpdStr !== vpxStr) addChip(`Popper FileUpdated (${popUpdStr})`, popUpdStr, 'From Popper FileUpdated');
      if (popAddStr && popAddStr !== vpxStr && popAddStr !== popUpdStr) addChip(`Popper DateAdded (${popAddStr})`, popAddStr, 'From Popper DateAdded');
      if (todayStr && todayStr !== vpxStr) addChip(`Today (${todayStr})`, todayStr, 'Set to today');

      chipsEl.innerHTML = '';
      chipDefs.forEach((c) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'inst-rom-alias-chip';
        btn.textContent = c.label;
        btn.addEventListener('click', () => {
          instDateInp.value = c.ymd;
          vpsMatchCtx.instDateUserEdited = true;
          if (hintEl) hintEl.textContent = c.sourceLabel;
        });
        chipsEl.appendChild(btn);
      });
    }
  }

  document.getElementById('vps-match-install-date')?.addEventListener('input', () => {
    vpsMatchCtx.instDateUserEdited = true;
    const hintEl = document.getElementById('vps-match-install-date-hint');
    if (hintEl) hintEl.textContent = 'Custom date';
  });

  document.getElementById('vps-match-ver')?.addEventListener('input', () => {
    const verVal = (document.getElementById('vps-match-ver')?.value || '').trim();
    const relDateInp = document.getElementById('vps-match-release-date');
    const files = (vpsMatchCtx.selectedGame && vpsMatchCtx.selectedGame.table_files) || [];
    const chosen = files.find((f) => (f.file_id || f.id) === vpsMatchCtx.selectedFileId) || null;
    if (
      relDateInp &&
      chosen &&
      vpsMatchCtx.selectedReleaseDateStr &&
      relDateInp.value.trim() === vpsMatchCtx.selectedReleaseDateStr &&
      isOlderThanVpsReleaseJS(verVal, chosen.version || '')
    ) {
      relDateInp.value = '';
    }
  });

  document.getElementById('btn-vps-match-fill-vpx')?.addEventListener('click', () => {
    const det = vpsMatchCtx.details || vpsMatchCtx.tbl || {};
    const vi = det.vpx_info || {};
    const im = det.info_meta || {};
    const infoSec = (det.info_doc && det.info_doc.Info) || {};
    const pi = (det.popper_info && det.popper_info.found) ? det.popper_info : {};
    const verInp = document.getElementById('vps-match-ver');
    const relDateInp = document.getElementById('vps-match-release-date');
    const instDateInp = document.getElementById('vps-match-install-date');
    const hintEl = document.getElementById('vps-match-install-date-hint');
    const vpxVer = cleanVerPrefixJS(vi.TableVersion || infoSec.Version || im.version || im.Version || pi.version || pi.game_ver || '');
    if (verInp) verInp.value = vpxVer;
    const files = (vpsMatchCtx.selectedGame && vpsMatchCtx.selectedGame.table_files) || [];
    const chosen = files.find((f) => (f.file_id || f.id) === vpsMatchCtx.selectedFileId) || null;
    if (
      relDateInp &&
      chosen &&
      vpsMatchCtx.selectedReleaseDateStr &&
      relDateInp.value.trim() === vpsMatchCtx.selectedReleaseDateStr &&
      isOlderThanVpsReleaseJS(vpxVer, chosen.version || '')
    ) {
      relDateInp.value = '';
    }
    const vpxYmd = normalizeDateYmd(det.vpx_mtime ?? (vpsMatchCtx.tbl && vpsMatchCtx.tbl.vpx_mtime));
    if (instDateInp && vpxYmd) {
      instDateInp.value = vpxYmd;
      vpsMatchCtx.instDateUserEdited = true;
      if (hintEl) hintEl.textContent = 'From .vpx file date';
    }
    verInp?.focus();
  });
  document.getElementById('settings-vps-meta-details')?.addEventListener('change', () => {
    const syncFields = getSettingsVpsSyncFields();
    const blankOnly = Boolean(document.getElementById('opt-vps_fill_blank_only')?.checked);
    const sumEl = document.getElementById('settings-vps-meta-summary');
    if (sumEl) sumEl.textContent = formatVpsMetaSummaryText(syncFields.length, blankOnly);
    appState = appState || {};
    appState.options = Object.assign(appState.options || {}, {
      vps_sync_fields: syncFields,
      vps_fill_blank_only: blankOnly,
    });
  });
  document.getElementById('vps-match-meta-details')?.addEventListener('change', () => {
    updateVpsMatchMetaSummary();
    const metaStatus = document.getElementById('vps-meta-save-status');
    if (metaStatus) metaStatus.textContent = '';
  });
  document.getElementById('btn-vps-meta-all')?.addEventListener('click', () => {
    const blankOnly = Boolean(document.getElementById('vps-match-fill-blank-only')?.checked);
    setVpsModalSyncFields(VPS_META_ALL_KEYS, blankOnly);
    const metaStatus = document.getElementById('vps-meta-save-status');
    if (metaStatus) metaStatus.textContent = '';
  });
  document.getElementById('btn-vps-meta-none')?.addEventListener('click', () => {
    const blankOnly = Boolean(document.getElementById('vps-match-fill-blank-only')?.checked);
    setVpsModalSyncFields([], blankOnly);
    const metaStatus = document.getElementById('vps-meta-save-status');
    if (metaStatus) metaStatus.textContent = '';
  });
  document.getElementById('btn-vps-meta-save-default')?.addEventListener('click', async () => {
    const btn = document.getElementById('btn-vps-meta-save-default');
    const statusEl = document.getElementById('vps-meta-save-status');
    const syncFields = getVpsModalSyncFields();
    const fillBlankOnly = Boolean(document.getElementById('vps-match-fill-blank-only')?.checked);
    if (btn) btn.disabled = true;
    try {
      setSettingsVpsSyncFields(syncFields, fillBlankOnly);
      appState = appState || {};
      appState.options = Object.assign(appState.options || {}, {
        vps_sync_fields: syncFields,
        vps_fill_blank_only: fillBlankOnly,
      });
      const pathsPayload = collectPaths();
      const optsPayload = collectOptions();
      const updRes = await api('/api/settings/update', {
        method: 'POST',
        body: JSON.stringify({ paths: pathsPayload, options: optsPayload }),
      });
      if (updRes && typeof updRes === 'object') {
        appState = Object.assign(appState, updRes);
      }
      appState.options = Object.assign(appState.options || {}, {
        vps_sync_fields: syncFields,
        vps_fill_blank_only: fillBlankOnly,
      });
      if (appState.config_exists) {
        const cfgPath = (document.getElementById('cfg-path')?.value || '').trim() || appState.config_path || 'migrate_vpx109.ini';
        const cfgRes = await api('/api/config/save', {
          method: 'POST',
          body: JSON.stringify({ config_path: cfgPath, paths: pathsPayload, options: optsPayload }),
        });
        if (cfgRes && cfgRes.state) {
          appState = Object.assign(appState, cfgRes.state);
        }
        markSettingsDirty(false);
      }
      if (statusEl) {
        statusEl.style.color = 'var(--ok)';
        statusEl.textContent = 'Saved as default';
      }
      showBanner('Saved VPS metadata import defaults.', 'ok');
    } catch (err) {
      if (statusEl) {
        statusEl.style.color = 'var(--err)';
        statusEl.textContent = err.message;
      }
      showBanner(err.message, 'err');
    } finally {
      if (btn) btn.disabled = false;
    }
  });
  document.getElementById('btn-vps-match-cancel')?.addEventListener('click', () => {
    document.getElementById('vps-match-modal').classList.remove('open');
  });
  document.getElementById('btn-vps-match-unlink')?.addEventListener('click', async () => {
    if (!vpsMatchCtx.stem) return;
    try {
      const res = await api('/api/manage109/vps-link', {
        method: 'POST',
        body: JSON.stringify({
          stem: vpsMatchCtx.stem,
          vps_id: '',
          vps_file_id: '',
          version: '',
          release_date: null,
          updated_at: null,
          installed_at: null,
          manual_version: false,
          update_popper: false,
        }),
      });
      document.getElementById('vps-match-modal').classList.remove('open');
      applyVpsLinkResponseToTable(vpsMatchCtx.stem, res);
      showBanner(`Unlinked VPS entry for "${vpsMatchCtx.stem}".`, 'info');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-vps-match-save')?.addEventListener('click', async () => {
    if (!vpsMatchCtx.stem || !vpsMatchCtx.selectedGameId) return;
    const btn = document.getElementById('btn-vps-match-save');
    btn.disabled = true;
    try {
      const ver = (document.getElementById('vps-match-ver')?.value || '').trim();
      const relDateStr = (document.getElementById('vps-match-release-date')?.value || '').trim();
      const instDateStr = (document.getElementById('vps-match-install-date')?.value || '').trim();
      let relDateMs = relDateStr ? parseDateToEpochMs(relDateStr) : null;
      if (relDateStr && relDateMs === null) {
        showBanner('Enter VPS Release Date as YYYY-MM-DD (or leave blank).', 'err');
        btn.disabled = false;
        return;
      }
      let instDateMs = instDateStr ? parseDateToEpochMs(instDateStr) : null;
      if (instDateStr && instDateMs === null) {
        showBanner('Enter Installed Date as YYYY-MM-DD (or leave blank).', 'err');
        btn.disabled = false;
        return;
      }
      const popChkEl = document.getElementById('vps-match-popper-chk');
      const updatePopper = Boolean(popChkEl && !popChkEl.disabled && popChkEl.checked);
      const fid = vpsMatchCtx.selectedFileId || '';
      const files = (vpsMatchCtx.selectedGame && vpsMatchCtx.selectedGame.table_files) || [];
      const chosen = files.find((f) => (f.file_id || f.id) === fid) || null;
      if (relDateStr && relDateStr === vpsMatchCtx.selectedReleaseDateStr && vpsMatchCtx.selectedReleaseDateMs != null) {
        if (chosen && isOlderThanVpsReleaseJS(ver, chosen.version || '')) {
          relDateMs = null;
        } else {
          relDateMs = vpsMatchCtx.selectedReleaseDateMs;
        }
      } else if (relDateStr === (vpsMatchCtx.origReleaseDateStr || '') && vpsMatchCtx.origReleaseDateMs != null) {
        relDateMs = vpsMatchCtx.origReleaseDateMs;
      }
      if (instDateStr === (vpsMatchCtx.origInstalledAtStr || '') && vpsMatchCtx.origInstalledAt != null) {
        instDateMs = vpsMatchCtx.origInstalledAt;
      }
      const isManual = !fid || !chosen || normVerJS(ver) !== normVerJS(chosen.version || '');
      const payload = {
        stem: vpsMatchCtx.stem,
        vps_id: vpsMatchCtx.selectedGameId,
        vps_file_id: fid,
        version: ver,
        release_date: relDateMs,
        updated_at: relDateMs,
        installed_at: instDateMs,
        manual_version: isManual,
        title_sort_style: getTitleSortStyle(),
        update_popper: updatePopper,
        sync_fields: getVpsModalSyncFields(),
        fill_blank_only: Boolean(document.getElementById('vps-match-fill-blank-only')?.checked),
      };
      const res = await api('/api/manage109/vps-link', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      document.getElementById('vps-match-modal').classList.remove('open');
      applyVpsLinkResponseToTable(vpsMatchCtx.stem, res);
      if (res.popper && res.popper.error) {
        showBanner(`Saved VPS link for "${vpsMatchCtx.stem}", but PinUP Popper DB was not updated: ${res.popper.error}`, 'warn');
      } else {
        showBanner(`Saved VPS link for "${vpsMatchCtx.stem}".`, 'ok');
      }
    } catch (err) {
      showBanner(err.message, 'err');
    } finally {
      btn.disabled = false;
    }
  });

  // ---- Install / VPS Tab ----
  const INSTALL_KIND_OPTIONS = [
    ['vpx', 'VPX Table (.vpx)'],
    ['vpu_patch', 'VPU Patch (.dif)'],
    ['directb2s', 'Backglass (.directb2s)'],
    ['b2spro', 'Backglass (B2SPro)'],
    ['b2spro_displays', 'B2SPro DMD Position'],
    ['rom', 'ROM (.zip)'],
    ['pup_pack', 'PuP-Pack'],
    ['altcolor', 'AltColor'],
    ['altsound', 'AltSound'],
    ['media', 'Media'],
    ['ini', 'Table .ini'],
    ['nix', 'Nixie .nix'],
    ['nix_asset', 'Nixie Asset'],
    ['script', 'Script (.vbs)'],
    ['pov', 'POV (.pov)'],
    ['doc', 'Doc'],
    ['other', 'Other'],
  ];
  const INSTALL_MEDIA_SLOTS = [
    ['', '— slot —'],
    ['playfield', 'Playfield'],
    ['backglass', 'Backglass'],
    ['wheel', 'Wheel'],
    ['scoreview', 'ScoreView / FullDMD'],
    ['dmd', 'DMD'],
    ['topper', 'Topper'],
    ['loading', 'Loading'],
    ['audio', 'Audio'],
    ['audiolaunch', 'AudioLaunch'],
    ['gamehelp', 'GameHelp'],
    ['gameinfo', 'GameInfo'],
  ];
  const COMP_TABS = [
    ['b2s', 'B2S'],
    ['roms', 'ROMs'],
    ['pup_packs', 'PuP-Packs'],
    ['alt_color', 'AltColor'],
    ['alt_sound', 'AltSound'],
    ['wheel_art', 'Wheel'],
    ['pov', 'POV'],
  ];

  let instState = {
    mode: 'new',
    existing_folder: '',
    vps_results: [],
    vps_game: null,
    selected_file_id: '',
    selected_release: null,
    comp_tab: 'b2s',
    items: [],
    watching: false,
    watchTimer: null,
    base_vpx_override: '',
    vpu_patch_info: null,
    rom_plan: null,
    rom_variant_offer: null,
    script_rom: '',
    rom_alias_target: '',
    rom_variant_candidates: [],
    preserve_rom_touched: false,
    last_completed: null,
    playlists: [],
    selected_playlists: new Set(),
    folder_touched: false,
    folder_collision: null,
    explicit_new_install: false,
    last_plan: null,
    imported_action_override: false,
    import_archive_dir: '',
  };
  let instFolderCheckTimer = null;

  function getInstallImportedAction() {
    const sel = document.getElementById('inst-imported-action');
    if (sel) return normalizeImportedFilesAction(sel.value);
    return normalizeImportedFilesAction(collectOptions().imported_files_action);
  }

  function updateInstallImportedActionHint() {
    const hintEl = document.getElementById('inst-imported-action-hint');
    if (!hintEl) return;
    const act = getInstallImportedAction();
    if (act === 'archive') {
      const archDir = getEffectiveImportArchiveDir() || instState.import_archive_dir || '<Downloads>/_imported_archive';
      hintEl.textContent = '\u2192 ' + archDir;
    } else if (act === 'delete') {
      hintEl.textContent = 'Deletes staged source file(s)/archive(s) after install succeeds';
    } else {
      hintEl.textContent = '';
    }
  }

  function syncInstallPopperToggle() {
    const popChk = document.getElementById('inst-update-popper');
    if (!popChk) return;
    const hasPop = Boolean(getSettingPath('source_popper_db')) || isPopperConfigured();
    const wasDisabled = popChk.disabled;
    popChk.disabled = !hasPop;
    if (!hasPop) {
      popChk.checked = false;
    } else if (wasDisabled) {
      popChk.checked = true;
    }
    const lbl = popChk.closest('label');
    if (lbl) {
      lbl.style.opacity = hasPop ? '' : '0.52';
      lbl.style.cursor = hasPop ? '' : 'not-allowed';
      lbl.title = hasPop
        ? 'Update PUPDatabase.db (PinUP Popper 10.9)'
        : 'Configure PinUP Popper Database in Settings to enable PinUP Popper updates';
    }
  }

  function renderInstall7ZipBadge(szInfo) {
    const b = document.getElementById('inst-7zip-badge');
    if (!b) return;
    const avail = Boolean(szInfo === true || (szInfo && (szInfo.available || szInfo.found || szInfo.path || szInfo.kind === '7z')));
    if (avail) {
      b.className = 'badge b-ok';
      b.textContent = '7-Zip: Ready (.zip/.7z/.rar)';
    } else if (szInfo === false || (szInfo && szInfo.available === false)) {
      b.className = 'badge b-warn';
      b.textContent = '7-Zip: Not found (.zip only)';
    } else {
      b.className = 'badge b-empty';
      b.textContent = '7-Zip: checking…';
    }
  }

  function suggestedFolderNameForVpsGame(g) {
    if (!g) return '';
    const mfrYr = [g.manufacturer || '', g.year || ''].filter(Boolean).join(' ');
    const rawSuggested = mfrYr ? `${g.name || ''} (${mfrYr})` : (g.name || '');
    const libSort = Boolean(collectOptions().library_sort_tables);
    return libSort ? jsFormatLibrary(rawSuggested) : rawSuggested;
  }

  async function switchInstallToUpgradeFolder(folderName) {
    const clean = String(folderName || '').trim();
    if (!clean) return;
    if (instFolderCheckTimer) {
      clearTimeout(instFolderCheckTimer);
      instFolderCheckTimer = null;
    }
    instState.mode = 'upgrade';
    instState.existing_folder = clean;
    instState.explicit_new_install = false;
    instState.folder_touched = true;
    instState.folder_collision = null;
    const fnEl = document.getElementById('inst-folder-name');
    if (fnEl) fnEl.value = clean;
    renderInstallCollisionBanner();
    renderInstallModeHeader();
    renderInstallVpsDetail();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'upgrade',
          existing_folder: clean,
          folder_name: clean,
        }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  }

  async function switchInstallToNewCopy() {
    if (instFolderCheckTimer) {
      clearTimeout(instFolderCheckTimer);
      instFolderCheckTimer = null;
    }
    instState.mode = 'new';
    instState.existing_folder = '';
    instState.explicit_new_install = true;
    instState.folder_touched = false;
    instState.folder_collision = null;
    const suggested = suggestedFolderNameForVpsGame(instState.vps_game);
    const fnEl = document.getElementById('inst-folder-name');
    if (fnEl && suggested) fnEl.value = suggested;
    renderInstallCollisionBanner();
    renderInstallModeHeader();
    renderInstallVpsDetail();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'new',
          existing_folder: '',
          folder_name: (fnEl && fnEl.value ? fnEl.value.trim() : suggested),
        }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  }

  function renderInstallCollisionBanner() {
    const el = document.getElementById('inst-collision-banner');
    if (!el) return;
    const c = instState.folder_collision;
    if (!c || instState.mode === 'upgrade') {
      const g = instState.vps_game;
      const matchedTables = (g && instState.mode !== 'upgrade' && !instState.explicit_new_install)
        ? getGameInstalledTablesIn109(g)
        : [];
      if (matchedTables.length > 1) {
        const upgBtns = matchedTables.map((t) => {
          const fld = t.folder_name || t.stem;
          return `<button type="button" class="btn-primary btn-sm btn-inst-pick-upgrade" data-folder="${esc(fld)}">Upgrade &ldquo;${esc(fld)}&rdquo; in Place</button>`;
        }).join(' ');
        el.style.display = 'flex';
        el.innerHTML = `
          <div class="inst-collision-title">&#9888; ${matchedTables.length} copies of this VPS game are already installed</div>
          <div class="inst-collision-detail">Choose which existing table folder to upgrade in place (preserves ROMs, NVRAM, .pov &amp; .ini), or install side-by-side as a new table:</div>
          <div class="inst-collision-actions">
            ${upgBtns}
            <button id="btn-inst-force-new-copy" type="button" class="btn-sm">Install Side-by-Side as New Table</button>
          </div>
        `;
        el.querySelectorAll('.btn-inst-pick-upgrade').forEach((b) => {
          b.addEventListener('click', () => switchInstallToUpgradeFolder(b.dataset.folder || ''));
        });
        el.querySelector('#btn-inst-force-new-copy')?.addEventListener('click', () => {
          switchInstallToNewCopy();
        });
        return;
      }
      el.style.display = 'none';
      el.innerHTML = '';
      return;
    }
    const existingFolder = c.existing_folder || '';
    const existingVpx = c.existing_vpx || existingFolder;
    const variantFolder = c.suggested_variant_folder || '';
    el.style.display = 'flex';
    el.innerHTML = `
      <div class="inst-collision-title">&#9888; Folder &ldquo;${esc(existingFolder)}&rdquo; already exists</div>
      <div class="inst-collision-detail">Installing into this folder would overwrite your existing table (${esc(existingVpx)}). Choose whether to install side-by-side as a separate variant or upgrade in place:</div>
      <div class="inst-collision-actions">
        <button id="btn-inst-use-variant" type="button" class="btn-primary btn-sm">Install Side-by-Side as &ldquo;${esc(variantFolder)}&rdquo;</button>
        <button id="btn-inst-switch-upgrade" type="button" class="btn-sm">Upgrade &ldquo;${esc(existingFolder)}&rdquo; in Place</button>
      </div>
    `;
    el.querySelector('#btn-inst-use-variant')?.addEventListener('click', async () => {
      if (instFolderCheckTimer) {
        clearTimeout(instFolderCheckTimer);
        instFolderCheckTimer = null;
      }
      instState.explicit_new_install = true;
      instState.folder_touched = true;
      const fnEl = document.getElementById('inst-folder-name');
      if (fnEl) fnEl.value = variantFolder;
      instState.folder_collision = null;
      renderInstallCollisionBanner();
      try {
        const res = await api('/api/install/session/update', {
          method: 'POST',
          body: JSON.stringify({
            mode: 'new',
            existing_folder: '',
            folder_name: variantFolder,
          }),
        });
        applyInstallSessionData(res);
      } catch (err) {
        showBanner(err.message, 'err');
      }
    });
    el.querySelector('#btn-inst-switch-upgrade')?.addEventListener('click', () => {
      switchInstallToUpgradeFolder(existingFolder);
    });
  }

  async function checkInstallFolderCollision() {
    if (instState.mode === 'upgrade') return;
    const val = (document.getElementById('inst-folder-name')?.value || '').trim();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({
          folder_name: val,
          library_sort_tables: Boolean(collectOptions().library_sort_tables),
        }),
      });
      const currentVal = (document.getElementById('inst-folder-name')?.value || '').trim();
      if (currentVal === val && instState.mode !== 'upgrade') {
        applyInstallSessionData(res);
      }
    } catch (_e) {}
  }

  function renderInstallModeHeader() {
    const el = document.getElementById('inst-mode-header');
    const fnEl = document.getElementById('inst-folder-name');
    const newCopyBtn = document.getElementById('btn-inst-mode-new-copy');
    const clearBtn = document.getElementById('btn-inst-clear');
    const isCompleted = Boolean(instState.last_completed);
    const isUpg = Boolean(instState.mode === 'upgrade' && instState.existing_folder);
    if (fnEl) {
      fnEl.readOnly = isUpg && !isCompleted;
      fnEl.title = (isUpg && !isCompleted)
        ? 'Locked to existing table folder while upgrading — click "Install as New Copy" to install into a new folder'
        : '';
    }
    if (newCopyBtn) {
      newCopyBtn.style.display = (isUpg && !isCompleted) ? '' : 'none';
    }
    if (clearBtn) {
      clearBtn.textContent = isCompleted ? 'Done' : 'Clear / Cancel Session';
      clearBtn.classList.toggle('btn-ok', isCompleted);
      clearBtn.title = isCompleted
        ? 'Finish and clear completed session'
        : 'Clear staged files and cancel the current session';
    }
    if (!el) return;
    if (isCompleted) {
      const done = instState.last_completed || {};
      const doneFolder = done.folder_name || instState.existing_folder || '';
      const lbl = done.is_upgrade ? 'Upgraded' : 'Installed';
      el.innerHTML = `<span class="badge b-ok">${lbl}${doneFolder ? `: ${esc(doneFolder)}` : ''}</span>`;
    } else if (isUpg) {
      el.innerHTML = `<span class="badge b-warn">Upgrading: ${esc(instState.existing_folder)}</span><span class="muted" style="font-size:12px;">Existing ROMs, NVRAM, .pov &amp; .ini are preserved.</span>`;
    } else if (instState.vps_game) {
      el.innerHTML = `<span class="badge b-popper">New Table Install</span><span class="muted" style="font-size:12px;">${esc(instState.vps_game.name || '')}</span>`;
    } else {
      el.innerHTML = `<span class="badge b-popper">New Table Install</span><span class="muted" style="font-size:12px;">Stage a VPS release or local files below.</span>`;
    }
  }

  function renderInstallWatcherUI() {
    const dot = document.getElementById('inst-watch-dot');
    const lbl = document.getElementById('inst-watch-label');
    const btn = document.getElementById('btn-inst-watch-toggle');
    if (dot) dot.classList.toggle('is-live', instState.watching);
    if (lbl) lbl.textContent = instState.watching ? 'Watching Downloads… (Click to Stop)' : 'Start Watching Downloads';
    if (btn) btn.classList.toggle('btn-ok', instState.watching);
  }

  function setInstallWatchPolling(active) {
    instState.watching = Boolean(active);
    renderInstallWatcherUI();
    if (instState.watchTimer) {
      clearInterval(instState.watchTimer);
      instState.watchTimer = null;
    }
    if (instState.watching) {
      instState.watchTimer = setInterval(() => {
        loadInstallSessionStatus().catch(() => {});
      }, 2000);
    }
  }

  function renderInstallCompleteCard(r) {
    const card = document.getElementById('inst-complete-card');
    if (!card) return;
    if (!r) {
      card.style.display = 'none';
      card.innerHTML = '';
      return;
    }
    const isUpg = Boolean(r.is_upgrade);
    const title = isUpg ? 'Upgrade Complete' : 'Install Complete';
    const copiedCnt = Array.isArray(r.copied_files) ? r.copied_files.length : 0;
    const archivedList = Array.isArray(r.archived_files) ? r.archived_files : [];
    const popInfo = r.popper || r.popper_result || null;
    let popTxt = 'Not configured / skipped';
    if (r.popper_pending) {
      popTxt = 'Deferred (PinUP Popper was running)';
    } else if (popInfo && popInfo.error) {
      popTxt = `Not updated (${popInfo.error})`;
    } else if (popInfo && (popInfo.action || popInfo.updated || popInfo.inserted || popInfo.game_id)) {
      popTxt = `Updated (${popInfo.action || 'saved'})`;
    }
    const warns = Array.isArray(r.warnings) ? r.warnings.filter(Boolean) : [];
    const archHtml = archivedList.length
      ? `<div class="muted" style="font-size:12px;"><strong>Archived previous .vpx:</strong> ${archivedList.map((p) => `<code>${esc(p)}</code>`).join(', ')}</div>`
      : '';
    const cleanedImports = Array.isArray(r.cleaned_imports) ? r.cleaned_imports : [];
    const okCleanups = cleanedImports.filter((c) => c && c.ok !== false);
    const failCleanups = cleanedImports.filter((c) => c && c.ok === false);
    const archOk = okCleanups.filter((c) => String(c.action || '').toUpperCase() === 'ARCHIVE_IMPORT');
    const delOk = okCleanups.filter((c) => String(c.action || '').toUpperCase() === 'DELETE_IMPORT');
    const cleanupParts = [];
    if (archOk.length) {
      const firstDest = String(archOk[0].dest || '');
      const destDir = firstDest ? firstDest.replace(/[\\/][^\\/]+$/, '') : (r.import_archive_dir || getEffectiveImportArchiveDir());
      cleanupParts.push(
        destDir
          ? `Archived ${archOk.length} imported file(s) to <code>${esc(destDir)}</code>`
          : `Archived ${archOk.length} imported file(s)`
      );
    }
    if (delOk.length) {
      cleanupParts.push(`Deleted ${delOk.length} imported file(s)`);
    }
    const cleanedHtml = cleanupParts.length
      ? `<div class="muted" style="font-size:12px;"><strong>Imported files cleanup:</strong> ${cleanupParts.join('; ')}</div>`
      : '';
    const cleanedFailHtml = failCleanups.length
      ? `<div class="insp-alert" style="margin:0;"><strong>Imported files cleanup errors (${failCleanups.length}):</strong><ul>${failCleanups.map((c) => `<li><code>${esc(c.source || '')}</code>: ${esc(c.error || 'Cleanup failed')}</li>`).join('')}</ul></div>`
      : '';
    const warnHtml = warns.length
      ? `<div class="insp-alert" style="margin:0;"><strong>Warnings:</strong><ul>${warns.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>`
      : '';

    card.style.display = 'flex';
    card.innerHTML = `
      <div class="inst-complete-head">
        <span>&#10003; ${esc(title)}</span>
        <span class="badge b-ok">${copiedCnt} file(s) written</span>
      </div>
      <div class="inst-complete-grid">
        <div><strong>Folder:</strong> <code>${esc(r.folder_name || '')}</code></div>
        <div><strong>VPX File:</strong> <code>${esc(r.vpx_filename || '')}</code></div>
        <div><strong>ROM:</strong> <code>${esc(r.rom || 'none')}</code></div>
        <div><strong>Popper DB:</strong> ${esc(popTxt)}</div>
      </div>
      ${archHtml}
      ${cleanedHtml}
      ${cleanedFailHtml}
      ${warnHtml}
      <div class="row" style="justify-content:flex-end; gap:8px; flex-wrap:wrap;">
        <button type="button" class="btn-ok btn-sm" id="btn-inst-done-play" title="${esc((appState && appState.vpx109_exe) ? `Launch in VPX 10.9 (${appState.vpx109_exe})` : 'Launch in VPX 10.9 (configure VPinballX_BGFX64.exe in Settings if not auto-detected)')}">&#9654; Play in VPX 10.9</button>
        <button type="button" class="btn-sm" id="btn-inst-start-another">Start Another Install</button>
        <button type="button" class="btn-primary btn-sm" id="btn-inst-view-m109">View in Manage 10.9</button>
      </div>
    `;
    card.querySelector('#btn-inst-done-play')?.addEventListener('click', (ev) => {
      const playStem = String(r.folder_name || '').trim() || String(r.vpx_filename || '').replace(/\.vpx$/i, '').trim();
      playTableInVpx109(playStem, false, ev.currentTarget);
    });
    card.querySelector('#btn-inst-start-another')?.addEventListener('click', () => {
      resetInstallWorkspace(true);
    });
    card.querySelector('#btn-inst-view-m109')?.addEventListener('click', () => {
      const targetFolder = String(r.folder_name || '').toLowerCase();
      const targetStem = String(r.vpx_filename || '').replace(/\.vpx$/i, '').toLowerCase();
      switchTab('manage');
      const match = m109Tables.find((t) =>
        (targetStem && t.stem.toLowerCase() === targetStem) ||
        (targetFolder && (t.folder_name || t.stem).toLowerCase() === targetFolder)
      );
      if (match) {
        m109ActiveStem = match.stem;
        m109Filter = 'all';
        const qEl = document.getElementById('m109-q');
        if (qEl) qEl.value = '';
        renderM109FilterPills();
        renderM109Rows();
        document.querySelector(`#m109-rows tr[data-stem="${CSS.escape(m109ActiveStem)}"]`)?.scrollIntoView({ block: 'nearest' });
      }
    });
  }

  async function resetInstallWorkspace(clearServer) {
    if (instFolderCheckTimer) {
      clearTimeout(instFolderCheckTimer);
      instFolderCheckTimer = null;
    }
    setInstallWatchPolling(false);
    instState.mode = 'new';
    instState.existing_folder = '';
    instState.vps_game = null;
    instState.selected_file_id = '';
    instState.selected_release = null;
    instState.items = [];
    instState.base_vpx_override = '';
    instState.vpu_patch_info = null;
    instState.rom_plan = null;
    instState.rom_variant_offer = null;
    instState.script_rom = '';
    instState.rom_alias_target = '';
    instState.rom_variant_candidates = [];
    instState.preserve_rom_touched = false;
    instState.last_completed = null;
    instState.folder_touched = false;
    instState.folder_collision = null;
    instState.explicit_new_install = false;
    instState.last_plan = null;
    instState.imported_action_override = false;
    const fnEl = document.getElementById('inst-folder-name');
    if (fnEl) fnEl.value = '';
    const presChk = document.getElementById('inst-preserve-rom');
    if (presChk) presChk.checked = true;
    const aliasInp = document.getElementById('inst-rom-alias-target');
    if (aliasInp) aliasInp.value = '';
    const impSel = document.getElementById('inst-imported-action');
    if (impSel) impSel.value = normalizeImportedFilesAction(collectOptions().imported_files_action);
    updateInstallImportedActionHint();
    renderInstallCompleteCard(null);
    renderInstallModeHeader();
    renderInstallVpsDetail();
    renderInstallVpsResults();
    renderInstallVpuBanner();
    renderInstallStagedTable();
    renderInstallCollisionBanner();
    renderInstallRomAndPlaylists();
    if (clearServer) {
      try {
        await api('/api/install/session/clear', { method: 'POST', body: '{}' });
      } catch (_e) {}
    }
  }

  function applyInstallSessionData(data) {
    if (!data || typeof data !== 'object') return;
    const s = data.session || data;
    if (s.downloads_dir && appState && !appState.default_downloads_dir) {
      appState.default_downloads_dir = s.downloads_dir;
    }
    if (s.downloads_dir) {
      refreshTabSummaries();
    }
    if (s.import_archive_dir !== undefined) {
      instState.import_archive_dir = s.import_archive_dir || '';
    }
    if (s.imported_files_action !== undefined) {
      const impSel = document.getElementById('inst-imported-action');
      if (impSel) impSel.value = normalizeImportedFilesAction(s.imported_files_action);
    }
    updateInstallImportedActionHint();
    if ('has_7zip' in s || 'sevenzip' in s || 'extractor' in s) {
      renderInstall7ZipBadge('has_7zip' in s ? s.has_7zip : (s.sevenzip ?? s.extractor));
    }
    if (s.vps_status) updateVpsCacheStatusUI(s.vps_status);
    if ('watching' in s) {
      if (Boolean(s.watching) !== instState.watching) {
        setInstallWatchPolling(Boolean(s.watching));
      } else {
        renderInstallWatcherUI();
      }
    }
    const isCompleted = Boolean(data.completed || s.completed);
    const completedRes = data.last_completed || s.last_completed || null;
    if (isCompleted && completedRes) {
      instState.last_completed = completedRes;
      instState.items = [];
      instState.last_plan = null;
      instState.rom_variant_offer = null;
      instState.script_rom = '';
      instState.rom_alias_target = '';
      instState.rom_variant_candidates = [];
      instState.vpu_patch_info = null;
      instState.folder_collision = null;
      renderInstallCompleteCard(completedRes);
      renderInstallModeHeader();
      renderInstallVpuBanner();
      renderInstallStagedTable();
      renderInstallCollisionBanner();
      renderInstallRomAndPlaylists();
      return;
    }
    if (s.existing_folder !== undefined) {
      instState.existing_folder = s.existing_folder || '';
      instState.mode = instState.existing_folder ? 'upgrade' : (s.mode || 'new');
    } else if (s.mode !== undefined) {
      instState.mode = s.mode || 'new';
    }
    if ('folder_collision' in s) {
      instState.folder_collision = s.folder_collision || null;
    }
    if ((s.folder_name || s.suggested_folder_name) && !instState.folder_touched) {
      const fnInp = document.getElementById('inst-folder-name');
      if (fnInp) fnInp.value = s.folder_name || s.suggested_folder_name || '';
    }
    if (Array.isArray(s.items || s.staged_items)) {
      instState.items = s.items || s.staged_items;
      if (instState.items.length > 0 && instState.last_completed) {
        instState.last_completed = null;
        renderInstallCompleteCard(null);
      }
    }
    if (s.vpu_patch_info !== undefined) instState.vpu_patch_info = s.vpu_patch_info;
    if (s.rom_plan !== undefined) instState.rom_plan = s.rom_plan;
    if (s.rom_variant_offer !== undefined) instState.rom_variant_offer = s.rom_variant_offer;
    if (s.script_rom !== undefined) instState.script_rom = s.script_rom || '';
    if (s.rom_alias_target !== undefined) instState.rom_alias_target = s.rom_alias_target || '';
    if (Array.isArray(s.rom_variant_candidates)) instState.rom_variant_candidates = s.rom_variant_candidates;
    if (s.base_vpx_override !== undefined) instState.base_vpx_override = s.base_vpx_override || '';
    if (Array.isArray(s.available_playlists || s.popper_playlists)) {
      instState.playlists = s.available_playlists || s.popper_playlists;
    }
    if (Array.isArray(s.selected_playlists || s.playlist_ids)) {
      instState.selected_playlists = new Set((s.selected_playlists || s.playlist_ids).map((x) => Number(x)));
    }
    renderInstallModeHeader();
    renderInstallVpuBanner();
    renderInstallStagedTable();
    renderInstallCollisionBanner();
    renderInstallRomAndPlaylists();
  }

  async function loadInstallSessionStatus() {
    try {
      const res = await api('/api/install/session/status');
      applyInstallSessionData(res);
    } catch (_e) {}
  }

  function getGameInstalledTablesIn109(g) {
    if (!m109Tables.length) return [];
    const gid = (g.id || g.vps_id || '').trim().toLowerCase();
    if (!gid) return [];
    const matches = [];
    for (const t of m109Tables) {
      const vs = t.vps_status || {};
      if (String(vs.vps_id || '').trim().toLowerCase() === gid) {
        matches.push(t);
      }
    }
    return matches;
  }

  function isGameInstalledIn109(g) {
    return getGameInstalledTablesIn109(g).length > 0;
  }

  function renderInstallVpsResults() {
    const wrap = document.getElementById('inst-vps-results');
    if (!wrap) return;
    const list = instState.vps_results || [];
    if (!list.length) {
      wrap.innerHTML = '<div class="muted" style="padding:14px; text-align:center;">No VPS games matched your search.</div>';
      return;
    }
    const selGid = instState.vps_game ? (instState.vps_game.id || '') : '';
    wrap.innerHTML = list.map((g) => {
      const gid = g.id || g.vps_id || '';
      const active = gid === selGid ? 'active' : '';
      const mfrYr = [g.manufacturer || '', g.year || ''].filter(Boolean).join(' ');
      const romTxt = Array.isArray(g.roms) && g.roms.length ? g.roms.slice(0, 2).join(', ') : '';
      const relDate = formatEpochDate(g.latest_release_at);
      const matchedTables = getGameInstalledTablesIn109(g);
      const instCnt = matchedTables.length;
      const instBadge = instCnt > 1
        ? `<span class="badge b-ok" title="${instCnt} tables linked to this VPS game in 10.9">Installed (${instCnt})</span>`
        : (instCnt === 1 ? '<span class="badge b-ok">Installed</span>' : '');
      let updBadge = '';
      if (instCnt > 0) {
        const updTbl = matchedTables.find((t) => t.vps_status && t.vps_status.matched_update_available);
        if (updTbl) {
          const vs = updTbl.vps_status || {};
          const mu = vs.matched_update || vs.matched_file || {};
          const newVer = mu.version ? formatVerBadge(mu.version) : '';
          const curVer = vs.installed_version ? formatVerBadge(vs.installed_version) : '';
          const tip = curVer && newVer
            ? `Newer version available on VPS (${curVer} -> ${newVer})`
            : 'Newer version of your installed release is available on VPS';
          updBadge = `<span class="badge b-warn" title="${esc(tip)}">${esc(newVer ? `Update ${newVer}` : 'Update')}</span>`;
        } else {
          const altTbl = matchedTables.find((t) => t.vps_status && t.vps_status.alt_newer_available);
          if (altTbl) {
            const vs = altTbl.vps_status || {};
            const altCnt = vs.alt_newer_count || (Array.isArray(vs.alt_newer_releases) ? vs.alt_newer_releases.length : 0);
            const tip = altCnt > 0
              ? `${altCnt} newer VPX release${altCnt === 1 ? '' : 's'} available on VPS`
              : 'Newer alternative VPX release available on VPS';
            updBadge = `<span class="badge b-popper" title="${esc(tip)}">Newer Alt</span>`;
          }
        }
      }
      const vpxCnt = g.vpx_count != null ? `<span class="badge b-empty">${g.vpx_count} VPX</span>` : '';
      return `
        <button type="button" class="inst-game-row ${active}" data-inst-gid="${esc(gid)}">
          <div style="min-width:0;">
            <div><strong>${esc(g.name || gid)}</strong>${mfrYr ? ` <span class="muted">(${esc(mfrYr)})</span>` : ''}</div>
            ${romTxt ? `<div class="sub">ROM: <code>${esc(romTxt)}</code></div>` : ''}
          </div>
          <div class="row" style="gap:6px; flex:0 0 auto;">
            ${relDate ? `<span class="muted" style="font-size:11.5px;">${esc(relDate)}</span>` : ''}
            ${instBadge}${updBadge}${vpxCnt}
          </div>
        </button>
      `;
    }).join('');
    wrap.querySelectorAll('.inst-game-row').forEach((btn) => {
      btn.addEventListener('click', () => loadInstallVpsGame(btn.dataset.instGid || ''));
    });
  }

  async function searchInstallVpsCatalog() {
    const q = (document.getElementById('inst-vps-q')?.value || '').trim();
    const fmt = (document.getElementById('inst-vps-fmt')?.value || '').trim();
    const sortVal = (document.getElementById('inst-vps-sort')?.value || 'relevance').trim();
    const wrap = document.getElementById('inst-vps-results');
    if (wrap) wrap.innerHTML = '<div class="muted" style="padding:14px; text-align:center;">Searching VPS-DB&hellip;</div>';
    try {
      const res = await api(`/api/vps/search?q=${encodeURIComponent(q)}&format=${encodeURIComponent(fmt)}&sort=${encodeURIComponent(sortVal)}`);
      instState.vps_results = Array.isArray(res) ? res : (res.results || res.games || []);
      renderInstallVpsResults();
    } catch (err) {
      if (wrap) wrap.innerHTML = `<div style="color:var(--err); padding:12px;">${esc(err.message)}</div>`;
    }
  }

  function renderInstallVpuBanner() {
    const box = document.getElementById('inst-vpu-banner');
    const stBox = document.getElementById('inst-vpu-status-box');
    const rel = instState.selected_release;
    const hasDif = instState.items.some((it) => it.enabled !== false && it.kind === 'vpu_patch');
    const hasStagedVpx = instState.items.some((it) => it.enabled !== false && it.kind === 'vpx');
    const pInfo = instState.vpu_patch_info;
    const showVpu = Boolean((rel && rel.is_vpu_patch) || hasDif || pInfo);

    if (box) {
      if (!showVpu) {
        box.style.display = 'none';
      } else {
        box.style.display = 'block';
        const ps = (rel && rel.parent_summary) || null;
        let parentLine = '';
        if (ps) {
          const pAuth = Array.isArray(ps.authors) && ps.authors.length ? ` by ${ps.authors.join(', ')}` : '';
          const pVer = ps.version ? ` ${formatVerBadge(ps.version)}` : '';
          parentLine = `<div><strong>Required Base Table:</strong> ${esc(ps.game_name || '')}${esc(pVer)}${esc(pAuth)}${ps.game_id ? ` <button type="button" class="btn-sm" id="btn-inst-open-parent" data-gid="${esc(ps.game_id)}" data-fid="${esc(ps.file_id || '')}">View Base Table</button>` : ''}</div>`;
        } else {
          parentLine = '<div><strong>VPU Patch Mode:</strong> A <code>.dif</code> patch requires an unmodified base <code>.vpx</code> file.</div>';
        }
        let localLine = '';
        if (pInfo && pInfo.base_vpx) {
          const fitBadge = pInfo.size_fits
            ? '<span class="badge b-ok">Base .vpx size matches</span>'
            : '<span class="badge b-warn">Size mismatch</span>';
          localLine = `<div style="margin-top:4px;">Local base: <code>${esc(pInfo.base_vpx)}</code> (${esc(pInfo.base_source || 'local')}) ${fitBadge}</div>`;
        } else if (hasStagedVpx || instState.base_vpx_override) {
          localLine = `<div style="margin-top:4px;"><span class="badge b-ok">Base .vpx available locally</span> ${instState.base_vpx_override ? `<code>${esc(instState.base_vpx_override)}</code>` : ''}</div>`;
        } else if (instState.mode === 'upgrade' && instState.existing_folder) {
          localLine = '<div style="margin-top:4px;"><span class="badge b-popper">Checks existing table / _previous_versions on preview</span> &mdash; or browse/stage base <code>.vpx</code> if needed.</div>';
        } else {
          localLine = '<div style="margin-top:4px;"><span class="badge b-warn">Base .vpx needed</span> Download the base table first or browse for a local base <code>.vpx</code>.</div>';
        }
        box.innerHTML = `
          ${parentLine}
          ${localLine}
          <div class="row" style="margin-top:6px;">
            <button type="button" class="btn-sm" id="btn-inst-browse-base">Browse Base .vpx&hellip;</button>
          </div>
        `;
        box.querySelector('#btn-inst-open-parent')?.addEventListener('click', (ev) => {
          const gid = ev.currentTarget.dataset.gid || '';
          const fid = ev.currentTarget.dataset.fid || '';
          if (gid) loadInstallVpsGame(gid, fid);
        });
        box.querySelector('#btn-inst-browse-base')?.addEventListener('click', () => {
          openFsBrowser('install_base_vpx', 'file');
        });
      }
    }

    if (stBox) {
      if (pInfo) {
        stBox.style.display = 'block';
        stBox.innerHTML = `
          <div class="row" style="justify-content:space-between;">
            <strong style="font-size:12px;">VPU Patch Status (${esc(pInfo.dif_name || '')})</strong>
            ${pInfo.base_vpx ? (pInfo.size_fits ? '<span class="badge b-ok">Ready to Patch</span>' : '<span class="badge b-warn">Size Check Warning</span>') : '<span class="badge b-warn">Base .vpx Missing</span>'}
          </div>
          <div class="muted" style="font-size:11.5px; margin-top:3px;">
            ${pInfo.base_vpx ? `Base: ${esc(pInfo.base_vpx)}` : 'No base .vpx resolved yet.'}
          </div>
        `;
      } else {
        stBox.style.display = 'none';
      }
    }
  }

  function renderInstallVpsDetail() {
    const box = document.getElementById('inst-vps-detail');
    if (!box) return;
    const g = instState.vps_game;
    if (!g) {
      box.style.display = 'flex';
      box.innerHTML = '<div class="muted" style="padding:18px 10px; text-align:center; line-height:1.5;">Select a game from the VPS-DB Catalog above to inspect its releases and companion resources, or click <strong>+ Install from Local Files</strong> to stage local files directly.</div>';
      return;
    }
    box.style.display = 'flex';
    const mfrYr = [g.manufacturer || '', g.year || ''].filter(Boolean).join(' ');
    const vpsLink = g.id ? `<a href="${esc(vpsGameUrl(g.id))}" target="_blank" rel="noopener" class="vps-ext-link" title="Open table on Virtual Pinball Spreadsheet">VPS (<code>${esc(g.id)}</code>) &#8599;</a>` : '';
    const ipdbLink = g.ipdb_url ? `<a href="${esc(g.ipdb_url)}" target="_blank" rel="noopener" class="muted" style="font-size:11.5px;">IPDB #${esc(g.ipdb_id || '')} &#8599;</a>` : '';
    const matchedTables = getGameInstalledTablesIn109(g);
    const installedByFileId = new Map();
    const altNewerFileIds = new Set();
    const altBaselines = [];
    for (const t of matchedTables) {
      const vs = t.vps_status || {};
      if (vs.vps_file_id) {
        const fk = String(vs.vps_file_id).trim().toLowerCase();
        if (!installedByFileId.has(fk)) installedByFileId.set(fk, []);
        installedByFileId.get(fk).push(t);
      }
      if (vs.alt_newer_available && Array.isArray(vs.alt_newer_releases)) {
        for (const r of vs.alt_newer_releases) {
          const rfid = String((r && (r.file_id || r.id)) || '').trim().toLowerCase();
          if (rfid) altNewerFileIds.add(rfid);
        }
      }
      if (vs.alt_baseline_at) {
        altBaselines.push(Number(vs.alt_baseline_at));
      }
    }
    let installedSummaryHtml = '';
    if (matchedTables.length) {
      const activeUpgLc = (instState.mode === 'upgrade' && instState.existing_folder)
        ? instState.existing_folder.trim().toLowerCase()
        : '';
      const sumBits = matchedTables.map((t) => {
        const vs = t.vps_status || {};
        const fld = t.folder_name || t.stem;
        const name = m109DisplayName(t);
        const curVer = vs.installed_version ? formatVerBadge(vs.installed_version) : '';
        let stTag = '<span class="badge b-ok">Up-to-Date</span>';
        if (vs.matched_update_available) {
          const mu = vs.matched_update || vs.matched_file || {};
          const muVer = mu.version ? formatVerBadge(mu.version) : '';
          stTag = `<span class="badge b-warn">${esc(muVer ? `Update -> ${muVer}` : 'Update Available')}</span>`;
        } else if (vs.alt_newer_available) {
          stTag = '<span class="badge b-popper">Newer Alt</span>';
        } else if (!vs.matched_file) {
          stTag = '<span class="badge b-empty">Game Only</span>';
        }
        const isCurrentTarget = activeUpgLc && fld.trim().toLowerCase() === activeUpgLc;
        const upgBtn = isCurrentTarget
          ? ' <span class="badge b-warn">Upgrade Target</span>'
          : ` <button type="button" class="btn-sm btn-inst-target-upgrade" data-folder="${esc(fld)}" style="padding:1px 7px; font-size:11px;">Upgrade This</button>`;
        return `<span><strong>${esc(name)}</strong>${curVer ? ` <span class="muted">(${esc(curVer)})</span>` : ''} ${stTag}${upgBtn}</span>`;
      }).join(' &middot; ');
      installedSummaryHtml = `<div class="muted" style="font-size:12px; background:var(--card2); border:1px solid var(--border); border-radius:6px; padding:6px 9px; display:flex; flex-wrap:wrap; align-items:center; gap:6px;"><span>Installed in 10.9:</span> ${sumBits}</div>`;
    }
    const rels = Array.isArray(g.table_files) ? g.table_files : [];
    const relHtml = rels.length ? rels.map((f) => {
      const fid = f.file_id || f.id || '';
      const fidLc = String(fid).trim().toLowerCase();
      const isSel = fid === instState.selected_file_id;
      const instMatches = fidLc ? (installedByFileId.get(fidLc) || []) : [];
      const authors = Array.isArray(f.authors) && f.authors.length ? f.authors.join(', ') : 'Unknown author';
      const ver = f.version ? formatVerBadge(f.version) : 'no version';
      const relMs = f.release_date ?? f.updated_at ?? null;
      const dt = formatEpochDate(relMs) || '—';
      let instRelTag = '';
      if (instMatches.length) {
        const updMatch = instMatches.find((t) => t.vps_status && t.vps_status.matched_update_available);
        if (updMatch) {
          const curVer = (updMatch.vps_status && updMatch.vps_status.installed_version)
            ? formatVerBadge(updMatch.vps_status.installed_version)
            : '';
          const curTag = curVer
            ? `<span class="badge b-empty">Installed ${esc(curVer)}</span> `
            : '<span class="badge b-empty">Installed</span> ';
          const updTip = curVer
            ? `VPS release (${ver}) is newer than your installed ${curVer}`
            : 'VPS release is newer than your installed copy';
          instRelTag = `${curTag}<span class="badge b-warn" title="${esc(updTip)}">Update Available</span>`;
        } else {
          instRelTag = '<span class="badge b-ok">Installed</span>';
        }
      } else if (matchedTables.length && String(f.table_format || 'VPX').toLowerCase() === 'vpx' && !f.broken) {
        const relDay = (relMs && relMs >= 86400000) ? Math.floor(relMs / 86400000) : null;
        const newerThanBase = altNewerFileIds.has(fidLc) || (
          relDay !== null && altBaselines.some((b) => b >= 86400000 && relDay > Math.floor(b / 86400000))
        );
        if (newerThanBase) {
          instRelTag = '<span class="badge b-popper" title="Newer than your installed build">Newer Alt</span>';
        }
      }
      const patchTag = f.is_vpu_patch ? '<span class="badge b-popper">VPU Patch</span>' : '';
      const fmtTag = f.table_format ? `<span class="badge b-empty">${esc(f.table_format)}</span>` : '';
      const feats = Array.isArray(f.features) && f.features.length ? f.features.map((ft) => `<span class="badge b-empty">${esc(ft)}</span>`).join(' ') : '';
      const urls = Array.isArray(f.urls) ? f.urls : [];
      const linksHtml = urls.map((u, idx) =>
        `<a href="${esc(u)}" target="_blank" rel="noopener" class="btn-sm" style="text-decoration:none; display:inline-block; background:var(--card2); border:1px solid var(--border); color:var(--accent); border-radius:6px;">Download${urls.length > 1 ? ` #${idx + 1}` : ''} &#8599;</a>`
      ).join(' ');
      return `
        <div class="inst-rel-card" style="${isSel ? 'border-color:var(--accent);' : ''}">
          <div class="inst-rel-main">
            <div>
              <strong>${esc(authors)}</strong> &middot; <strong>${esc(ver)}</strong> <span class="muted">(${esc(dt)})</span>
              ${instRelTag} ${fmtTag} ${patchTag} ${feats}
            </div>
            ${f.comment ? `<div class="muted" style="font-size:11.5px;">${esc(f.comment)}</div>` : ''}
          </div>
          <div class="inst-rel-actions">
            ${linksHtml}
            <button type="button" class="btn-sm ${isSel ? 'btn-ok' : 'btn-primary'} btn-inst-stage-rel" data-fid="${esc(fid)}">${isSel ? 'Staged ✓' : 'Select &amp; Stage'}</button>
          </div>
        </div>
      `;
    }).join('') : '<div class="muted" style="font-size:12px;">No table files listed for this entry.</div>';

    const tabBtns = COMP_TABS.map(([k, lbl]) => {
      const cnt = Array.isArray(g[k]) ? g[k].length : 0;
      const active = instState.comp_tab === k ? 'active' : '';
      return `<button type="button" class="pill ${active}" data-comp-tab="${esc(k)}">${esc(lbl)} (${cnt})</button>`;
    }).join('');
    const compItems = Array.isArray(g[instState.comp_tab]) ? g[instState.comp_tab] : [];
    const compHtml = compItems.length ? compItems.map((it) => {
      const auth = Array.isArray(it.authors) && it.authors.length ? it.authors.join(', ') : '';
      const ver = it.version || 'Asset';
      const dt = formatEpochDate(it.release_date ?? it.updated_at);
      const urls = Array.isArray(it.urls) ? it.urls : [];
      const lnk = urls.map((u, idx) =>
        `<a href="${esc(u)}" target="_blank" rel="noopener" style="color:var(--accent); font-size:12px;">Download${urls.length > 1 ? ` #${idx + 1}` : ''} &#8599;</a>`
      ).join(' &middot; ');
      return `
        <div class="insp-vps-alt-row">
          <div>
            <strong>${esc(ver)}</strong>${auth ? ` <span class="muted">by ${esc(auth)}</span>` : ''}${dt ? ` <span class="muted">(${esc(dt)})</span>` : ''}
            ${it.comment ? `<div class="muted" style="font-size:11px;">${esc(it.comment)}</div>` : ''}
          </div>
          <div>${lnk || '<span class="muted" style="font-size:11px;">No URL</span>'}</div>
        </div>
      `;
    }).join('') : '<div class="muted" style="font-size:12px; padding:4px;">None listed in VPS-DB.</div>';

    box.innerHTML = `
      <div class="row" style="justify-content:space-between; align-items:flex-start; gap:10px; flex-wrap:nowrap;">
        <div style="flex:1 1 auto; min-width:0; overflow-wrap:anywhere;">
          <strong style="font-size:14px;">${esc(g.name || g.id)}</strong>
          ${mfrYr ? `<span class="muted"> (${esc(mfrYr)})</span>` : ''}
          ${ipdbLink ? ` &middot; ${ipdbLink}` : ''}
        </div>
        <div style="flex:0 0 auto; white-space:nowrap;">${vpsLink}</div>
      </div>
      ${installedSummaryHtml}
      <div style="font-weight:600; font-size:12px; color:var(--muted); text-transform:uppercase;">Table Releases</div>
      <div style="display:flex; flex-direction:column; gap:6px; max-height:220px; overflow-y:auto;">${relHtml}</div>
      <div style="font-weight:600; font-size:12px; color:var(--muted); text-transform:uppercase; margin-top:4px;">Companion Resources</div>
      <div class="inst-comp-tabs">${tabBtns}</div>
      <div class="inst-comp-list">${compHtml}</div>
    `;

    box.querySelectorAll('.btn-inst-stage-rel').forEach((b) => {
      b.addEventListener('click', () => selectInstallRelease(b.dataset.fid || ''));
    });
    box.querySelectorAll('.btn-inst-target-upgrade').forEach((b) => {
      b.addEventListener('click', () => switchInstallToUpgradeFolder(b.dataset.folder || ''));
    });
    box.querySelectorAll('[data-comp-tab]').forEach((b) => {
      b.addEventListener('click', () => {
        instState.comp_tab = b.dataset.compTab;
        renderInstallVpsDetail();
      });
    });
  }

  async function selectInstallRelease(fileId) {
    const g = instState.vps_game;
    if (!g) return;
    const rels = Array.isArray(g.table_files) ? g.table_files : [];
    const rel = rels.find((f) => (f.file_id || f.id) === fileId) || null;
    instState.selected_file_id = fileId || '';
    instState.selected_release = rel;
    instState.last_completed = null;
    renderInstallCompleteCard(null);

    // If this VPS game is already installed in 10.9 (even under a custom folder name like
    // "Star Wars LE" instead of "Star Wars (Stern 2017)"), default to upgrading the matching
    // installed folder in place unless the user explicitly chose "Install as New Copy Instead".
    const matchedTables = getGameInstalledTablesIn109(g);
    if (
      instState.mode !== 'upgrade' &&
      !instState.existing_folder &&
      !instState.explicit_new_install &&
      matchedTables.length > 0
    ) {
      const fidLc = String(fileId || '').trim().toLowerCase();
      const exactFileMatches = fidLc
        ? matchedTables.filter((t) => String((t.vps_status && t.vps_status.vps_file_id) || '').trim().toLowerCase() === fidLc)
        : [];
      const autoTarget = exactFileMatches.length === 1
        ? exactFileMatches[0]
        : (matchedTables.length === 1 ? matchedTables[0] : null);
      if (autoTarget) {
        const targetFolder = autoTarget.folder_name || autoTarget.stem;
        instState.mode = 'upgrade';
        instState.existing_folder = targetFolder;
        instState.folder_touched = false;
        instState.folder_collision = null;
        const fnEl = document.getElementById('inst-folder-name');
        if (fnEl) fnEl.value = targetFolder;
      }
    }

    if (instState.mode !== 'upgrade' && !instState.folder_touched) {
      const suggested = suggestedFolderNameForVpsGame(g);
      const fnEl = document.getElementById('inst-folder-name');
      if (fnEl && suggested) fnEl.value = suggested;
    }

    renderInstallVpsDetail();
    renderInstallModeHeader();
    renderInstallVpuBanner();
    renderInstallCollisionBanner();

    const romList = Array.isArray(g.roms) ? g.roms : [];
    const firstRom = romList[0] ? (romList[0].version || romList[0]) : '';
    const relMs = rel ? (rel.release_date ?? rel.updated_at ?? null) : null;
    const vpsMeta = {
      vps_id: g.id || '',
      vps_file_id: fileId || '',
      title: g.name || '',
      manufacturer: g.manufacturer || '',
      year: g.year ?? null,
      ipdb_id: g.ipdb_id || '',
      rom: typeof firstRom === 'string' ? firstRom : '',
      authors: rel ? (rel.authors || []) : [],
      version: rel ? (rel.version || '') : '',
      release_date: relMs,
      updated_at: relMs,
    };
    try {
      const res = await api('/api/install/session/start', {
        method: 'POST',
        body: JSON.stringify({
          mode: instState.mode,
          folder_name: (document.getElementById('inst-folder-name')?.value || '').trim(),
          existing_folder: instState.existing_folder || '',
          vps_meta: vpsMeta,
          selected_release: rel,
          dest_tables: getSettingPath('dest_tables'),
          popper_db: getSettingPath('source_popper_db'),
          popper_media: getSettingPath('source_popper_media'),
          central_rom_dir: getEffectiveCentralRomDir(),
          library_sort_tables: Boolean(collectOptions().library_sort_tables),
          title_sort_style: getTitleSortStyle(),
          imported_files_action: getInstallImportedAction(),
          import_archive_dir: getSettingPath('import_archive_dir'),
        }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  }

  async function loadInstallVpsGame(gameId, preferredFileId, opts = {}) {
    if (!gameId) return;
    const prevGid = String((instState.vps_game && instState.vps_game.id) || '').trim().toLowerCase();
    const nextGid = String(gameId || '').trim().toLowerCase();
    if (!opts.preserveUpgradeTarget && prevGid && prevGid !== nextGid) {
      instState.explicit_new_install = false;
      if (instState.mode === 'upgrade' && instState.existing_folder) {
        const curTbl = m109Tables.find((t) =>
          (t.folder_name || t.stem).toLowerCase() === instState.existing_folder.toLowerCase()
        );
        const curVpsId = String((curTbl && curTbl.vps_status && curTbl.vps_status.vps_id) || '').trim().toLowerCase();
        if (!curVpsId || curVpsId !== nextGid) {
          instState.mode = 'new';
          instState.existing_folder = '';
          instState.folder_touched = false;
          instState.folder_collision = null;
        }
      }
    }
    const box = document.getElementById('inst-vps-detail');
    if (box) {
      box.style.display = 'flex';
      box.innerHTML = '<div class="muted" style="padding:10px;">Loading VPS game details&hellip;</div>';
    }
    try {
      const res = await api(`/api/vps/game?id=${encodeURIComponent(gameId)}`);
      instState.vps_game = res.game || res;
      if (preferredFileId) {
        await selectInstallRelease(preferredFileId);
      } else {
        instState.selected_file_id = '';
        instState.selected_release = null;
        renderInstallVpsDetail();
        renderInstallModeHeader();
        renderInstallVpuBanner();
        renderInstallCollisionBanner();
      }
      renderInstallVpsResults();
    } catch (err) {
      if (box) box.innerHTML = `<div style="color:var(--err); padding:8px;">${esc(err.message)}</div>`;
    }
  }

  async function startUpgradeFromManage109(tbl, vpsId, fileId) {
    if (instFolderCheckTimer) {
      clearTimeout(instFolderCheckTimer);
      instFolderCheckTimer = null;
    }
    const folder = tbl.folder_name || tbl.stem;
    instState.mode = 'upgrade';
    instState.existing_folder = folder;
    instState.explicit_new_install = false;
    instState.folder_touched = false;
    instState.folder_collision = null;
    instState.last_completed = null;
    instState.rom_variant_offer = null;
    instState.script_rom = '';
    instState.rom_alias_target = '';
    instState.rom_variant_candidates = [];
    instState.preserve_rom_touched = false;
    instState.imported_action_override = false;
    renderInstallCompleteCard(null);
    renderInstallCollisionBanner();
    const aliasInp = document.getElementById('inst-rom-alias-target');
    if (aliasInp) aliasInp.value = '';
    const fnEl = document.getElementById('inst-folder-name');
    if (fnEl) fnEl.value = folder;
    const impSel = document.getElementById('inst-imported-action');
    if (impSel) impSel.value = normalizeImportedFilesAction(collectOptions().imported_files_action);
    updateInstallImportedActionHint();
    syncInstallPopperToggle();
    switchTab('install');
    const scrollTarget = document.getElementById('inst-workspace-pane') || document.getElementById('inst-select-pane');
    if (scrollTarget) {
      requestAnimationFrame(() => scrollTarget.scrollIntoView({ behavior: 'smooth', block: 'start' }));
    }
    try {
      const res = await api('/api/install/session/start', {
        method: 'POST',
        body: JSON.stringify({
          mode: 'upgrade',
          existing_folder: folder,
          folder_name: folder,
          vps_id: vpsId || '',
          vps_file_id: fileId || '',
          dest_tables: getSettingPath('dest_tables'),
          popper_db: getSettingPath('source_popper_db'),
          popper_media: getSettingPath('source_popper_media'),
          central_rom_dir: getEffectiveCentralRomDir(),
          library_sort_tables: Boolean(collectOptions().library_sort_tables),
          title_sort_style: getTitleSortStyle(),
          imported_files_action: getInstallImportedAction(),
          import_archive_dir: getSettingPath('import_archive_dir'),
        }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
    if (vpsId) {
      await loadInstallVpsGame(vpsId, fileId || '', { preserveUpgradeTarget: true });
    } else {
      renderInstallModeHeader();
    }
  }

  function syncInstallPreviewButton() {
    const btn = document.getElementById('btn-inst-preview');
    if (!btn) return;
    const enCnt = (instState.items || []).filter((it) => it.enabled !== false).length;
    btn.disabled = enCnt === 0;
    if (enCnt === 0) {
      btn.title = instState.last_completed
        ? 'Install / upgrade complete. Stage new files or select another table to run another install.'
        : 'Stage at least one file (via Watch Downloads or + Add Local Files / Archives) to preview an install or upgrade.';
    } else {
      btn.title = '';
    }
  }

  const INSTALL_SINGLE_SLOT_GROUPS = [
    { key: 'backglass', label: 'Backglass', kinds: new Set(['directb2s', 'b2s', 'b2spro']) },
    { key: 'vpx', label: 'VPX Table', kinds: new Set(['vpx']) },
    { key: 'nix', label: 'Nixie .nix', kinds: new Set(['nix']) },
    { key: 'ini', label: 'Table .ini', kinds: new Set(['ini']) },
    { key: 'pov', label: 'POV', kinds: new Set(['pov']) },
  ];

  function groupInstallSingleSlotItems(items) {
    return INSTALL_SINGLE_SLOT_GROUPS.map((grp) => ({
      key: grp.key,
      label: grp.label,
      items: (items || []).filter((it) => grp.kinds.has(String(it.kind || '').toLowerCase())),
    }));
  }

  function formatInstallVariantPillLabel(it) {
    const subpath = (it.archive_subpath || '').trim();
    const name = it.display_name || '';
    const full = subpath ? `${subpath}/${name}` : name;
    if (full.length > 48 && /\.directb2s$/i.test(full)) {
      return full.slice(0, -'.directb2s'.length);
    }
    return full;
  }

  function renderInstallVariantPicker() {
    const box = document.getElementById('inst-variant-picker');
    if (!box) return;
    const multiGroups = groupInstallSingleSlotItems(instState.items || []).filter(
      (g) => g.items.length > 1
    );
    if (!multiGroups.length) {
      box.style.display = 'none';
      box.innerHTML = '';
      return;
    }
    box.style.display = '';
    box.innerHTML = multiGroups.map((grp) => {
      const checkedItems = grp.items.filter((it) => it.enabled !== false);
      const checkedCnt = checkedItems.length;
      const distinctNames = new Set(grp.items.map((it) => String(it.display_name || '').toLowerCase())).size === grp.items.length;
      const canKeepAll = grp.key === 'backglass' && distinctNames;
      const allKeepOrig = canKeepAll && checkedCnt === grp.items.length && checkedItems.every((it) => Boolean(it.keep_original_name));
      const allCheckedKeepOrig = canKeepAll && checkedCnt > 1 && checkedItems.every((it) => Boolean(it.keep_original_name));
      let statusBadge = '';
      if (allKeepOrig) {
        statusBadge = ' <span class="badge b-ok">All kept (original filenames)</span>';
      } else if (allCheckedKeepOrig) {
        statusBadge = ` <span class="badge b-ok">${checkedCnt} kept (original filenames)</span>`;
      } else if (checkedCnt > 1) {
        statusBadge = ` <span class="badge b-warn">${checkedCnt} selected &mdash; pick one or keep all with original names</span>`;
      } else if (checkedCnt === 0) {
        statusBadge = ' <span class="badge b-empty">None selected</span>';
      }
      const pills = grp.items.map((it) => {
        const isAct = !allKeepOrig && it.enabled !== false;
        const fullName = it.archive_subpath ? `${it.archive_subpath}/${it.display_name || ''}` : (it.display_name || '');
        const pillText = formatInstallVariantPillLabel(it);
        return `<button type="button" class="inst-rom-alias-chip ${isAct ? 'active' : ''}" data-var-group="${esc(grp.key)}" data-var-id="${esc(it.id || '')}" title="${esc(fullName)}">${esc(pillText)}</button>`;
      }).join('');
      const keepAllBtn = canKeepAll
        ? `<button type="button" class="inst-rom-alias-chip ${allKeepOrig ? 'active' : ''}" data-var-keep-all="${esc(grp.key)}" title="Install all ${grp.items.length} backglasses with their original filenames (for tables that switch backglasses via F12 Table Options)">Keep all (original names)</button>`
        : '';
      return `
        <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; margin-bottom:6px;">
          <div class="inst-rom-alias-lbl">Choose ${esc(grp.label)} variant (${grp.items.length} in archive):${statusBadge}</div>
        </div>
        <div class="inst-rom-alias-chips" style="margin-bottom:6px;">${pills}${keepAllBtn}</div>
      `;
    }).join('');

    box.querySelectorAll('button[data-var-id]').forEach((btn) => {
      btn.addEventListener('click', () => {
        selectInstallVariant(btn.dataset.varGroup || '', btn.dataset.varId || '');
      });
    });
    box.querySelectorAll('button[data-var-keep-all]').forEach((btn) => {
      btn.addEventListener('click', () => {
        selectInstallKeepAllVariants(btn.dataset.varKeepAll || '');
      });
    });
  }

  async function selectInstallKeepAllVariants(groupKey) {
    if (!groupKey) return;
    const grp = groupInstallSingleSlotItems(instState.items || []).find((g) => g.key === groupKey);
    if (!grp) return;
    const changes = [];
    const changedSet = new Set();
    grp.items.forEach((it) => {
      if (!it.id) return;
      if (it.enabled === false || !it.keep_original_name) {
        changedSet.add(it.id);
        changes.push({ item_id: it.id, enabled: true, keep_original_name: true });
      }
    });
    if (!changes.length) return;
    instState.items = (instState.items || []).map((it) =>
      changedSet.has(it.id) ? Object.assign({}, it, { enabled: true, keep_original_name: true }) : it
    );
    renderInstallVpuBanner();
    renderInstallStagedTable();
    let lastRes = null;
    try {
      for (const ch of changes) {
        lastRes = await api('/api/install/session/update', {
          method: 'POST',
          body: JSON.stringify(ch),
        });
      }
      if (lastRes) applyInstallSessionData(lastRes);
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  async function selectInstallVariant(groupKey, chosenId) {
    if (!groupKey || !chosenId) return;
    const grp = groupInstallSingleSlotItems(instState.items || []).find((g) => g.key === groupKey);
    if (!grp) return;
    const changes = [];
    const changedMap = new Map();
    grp.items.forEach((it) => {
      const wantEnabled = it.id === chosenId;
      const curEnabled = it.enabled !== false;
      const curKeepOrig = Boolean(it.keep_original_name);
      if ((curEnabled !== wantEnabled || curKeepOrig) && it.id) {
        changedMap.set(it.id, wantEnabled);
        changes.push({ item_id: it.id, enabled: wantEnabled, keep_original_name: false });
      }
    });
    if (!changes.length) return;
    instState.items = (instState.items || []).map((it) =>
      changedMap.has(it.id)
        ? Object.assign({}, it, { enabled: changedMap.get(it.id), keep_original_name: false })
        : it
    );
    renderInstallVpuBanner();
    renderInstallStagedTable();
    let lastRes = null;
    try {
      for (const ch of changes) {
        lastRes = await api('/api/install/session/update', {
          method: 'POST',
          body: JSON.stringify(ch),
        });
      }
      if (lastRes) applyInstallSessionData(lastRes);
    } catch (_e) {}
  }

  function renderInstallStagedTable() {
    const tbody = document.getElementById('inst-staged-tbody');
    if (!tbody) return;
    const items = instState.items || [];
    const masterChk = document.getElementById('inst-staged-all');
    renderInstallVariantPicker();
    if (!items.length) {
      if (masterChk) {
        masterChk.checked = false;
        masterChk.indeterminate = false;
      }
      tbody.innerHTML = instState.last_completed
        ? '<tr><td colspan="7" class="muted" style="text-align:center; padding:16px;">Install / upgrade complete. Stage additional files or start another table to run another install.</td></tr>'
        : '<tr><td colspan="7" class="muted" style="text-align:center; padding:16px;">No files staged yet. Watch Downloads or click <strong>+ Add Local Files / Archives&hellip;</strong></td></tr>';
      syncInstallPreviewButton();
      return;
    }
    tbody.innerHTML = items.map((it) => {
      const id = it.id || '';
      const checked = it.enabled !== false ? 'checked' : '';
      const normKind = it.kind === 'b2s' ? 'directb2s' : it.kind;
      const kindOpts = INSTALL_KIND_OPTIONS.map(([k, lbl]) =>
        `<option value="${esc(k)}" ${normKind === k ? 'selected' : ''}>${esc(lbl)}</option>`
      ).join('');
      const showSlot = it.kind === 'media';
      const slotOpts = INSTALL_MEDIA_SLOTS.map(([k, lbl]) =>
        `<option value="${esc(k)}" ${(it.slot || '') === k ? 'selected' : ''}>${esc(lbl)}</option>`
      ).join('');
      const subpathHtml = it.archive_subpath
        ? `<span class="muted">${esc(it.archive_subpath)}/</span>`
        : '';
      return `
        <tr data-staged-id="${esc(id)}">
          <td class="chk-col"><input type="checkbox" class="inst-item-chk" data-item-id="${esc(id)}" ${checked}></td>
          <td>
            <div>${subpathHtml}<strong>${esc(it.display_name || '')}</strong></div>
            ${it.note ? `<div class="sub">${esc(it.note)}</div>` : ''}
          </td>
          <td><span class="muted" style="font-size:11.5px;">${esc(it.origin_archive || 'local')}</span></td>
          <td><select class="inst-item-kind" data-item-id="${esc(id)}">${kindOpts}</select></td>
          <td>${
            showSlot
              ? `<select class="inst-item-slot" data-item-id="${esc(id)}">${slotOpts}</select>`
              : (it.kind === 'nix_asset'
                  ? `<code style="font-size:11px;">./${esc(it.rel_dest || it.display_name || '')}</code>`
                  : '<span class="muted" style="font-size:11px;">—</span>')
          }</td>
          <td class="size-col"><span class="muted" style="font-size:11.5px;">${fmtBytes(it.size)}</span></td>
          <td><button type="button" class="btn-sm btn-inst-rm-item" data-item-id="${esc(id)}" title="Remove staged item">&times;</button></td>
        </tr>
      `;
    }).join('');

    if (masterChk) {
      const enCnt = items.filter((it) => it.enabled !== false).length;
      masterChk.checked = items.length > 0 && enCnt === items.length;
      masterChk.indeterminate = enCnt > 0 && enCnt < items.length;
    }

    tbody.querySelectorAll('.inst-item-chk').forEach((chk) => {
      chk.addEventListener('change', () => updateStagedItem(chk.dataset.itemId, { enabled: chk.checked }));
    });
    tbody.querySelectorAll('.inst-item-kind').forEach((sel) => {
      sel.addEventListener('change', () => updateStagedItem(sel.dataset.itemId, { kind: sel.value }));
    });
    tbody.querySelectorAll('.inst-item-slot').forEach((sel) => {
      sel.addEventListener('change', () => updateStagedItem(sel.dataset.itemId, { slot: sel.value }));
    });
    tbody.querySelectorAll('.btn-inst-rm-item').forEach((btn) => {
      btn.addEventListener('click', () => updateStagedItem(btn.dataset.itemId, { remove: true }));
    });
    syncInstallPreviewButton();
  }

  async function updateStagedItem(itemId, patch) {
    if (!itemId) return;
    if (patch.remove) {
      instState.items = instState.items.filter((it) => it.id !== itemId);
    } else {
      instState.items = instState.items.map((it) => (it.id === itemId ? Object.assign({}, it, patch) : it));
    }
    renderInstallVpuBanner();
    renderInstallStagedTable();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({ item_id: itemId, ...patch }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  }

  function renderInstallRomAliasControls() {
    const aliasInp = document.getElementById('inst-rom-alias-target');
    const clearBtn = document.getElementById('btn-inst-rom-alias-clear');
    const chipsWrap = document.getElementById('inst-rom-alias-chips');
    const listEl = document.getElementById('inst-rom-alias-list');
    const hintEl = document.getElementById('inst-rom-alias-hint');
    const cands = Array.isArray(instState.rom_variant_candidates) ? instState.rom_variant_candidates : [];
    const targetVal = (aliasInp && document.activeElement === aliasInp)
      ? aliasInp.value.trim()
      : (instState.rom_alias_target || '').trim();

    if (aliasInp && document.activeElement !== aliasInp) {
      aliasInp.value = instState.rom_alias_target || '';
    }
    if (clearBtn) {
      clearBtn.style.display = targetVal ? '' : 'none';
    }
    if (listEl) {
      listEl.innerHTML = cands.map((c) => `<option value="${esc(c)}"></option>`).join('');
    }
    if (chipsWrap) {
      chipsWrap.innerHTML = cands.map((c) => {
        const isAct = targetVal && c.toLowerCase() === targetVal.toLowerCase();
        return `<button type="button" class="inst-rom-alias-chip ${isAct ? 'active' : ''}" data-alias-cand="${esc(c)}">${esc(c)}</button>`;
      }).join('');
      chipsWrap.querySelectorAll('.inst-rom-alias-chip').forEach((btn) => {
        btn.addEventListener('click', () => {
          const cand = btn.dataset.aliasCand || '';
          commitInstallRomAlias(cand);
        });
      });
    }
    if (hintEl) {
      if (targetVal) {
        const lhs = instState.script_rom
          || (instState.rom_variant_offer && instState.rom_variant_offer.script_rom)
          || (instState.rom_plan && instState.rom_plan.rom)
          || '<script_rom>';
        hintEl.style.display = 'block';
        hintEl.innerHTML = `Will write <code>${esc(lhs)},${esc(targetVal)}</code> to <code>pinmame/alias.txt</code> (leaves <code>.vpx</code> unmodified).`;
      } else {
        hintEl.style.display = 'none';
        hintEl.textContent = '';
      }
    }
  }

  async function commitInstallRomAlias(val) {
    const clean = (val || '').trim();
    const aliasInp = document.getElementById('inst-rom-alias-target');
    if (aliasInp) aliasInp.value = clean;
    instState.rom_alias_target = clean;
    renderInstallRomAliasControls();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({ rom_alias_target: clean }),
      });
      applyInstallSessionData(res);
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  function renderInstallRomAndPlaylists() {
    const varBox = document.getElementById('inst-rom-variant-box');
    const varMsg = document.getElementById('inst-rom-variant-msg');
    const presChk = document.getElementById('inst-preserve-rom');
    const offer = instState.rom_variant_offer;
    if (varBox && varMsg) {
      if (offer && offer.existing_rom && offer.script_rom) {
        varBox.style.display = 'block';
        varMsg.textContent = offer.reason || `Existing table uses color/variant ROM '${offer.existing_rom}' while new .vpx requests '${offer.script_rom}'`;
        if (presChk && !instState.preserve_rom_touched) {
          presChk.checked = offer.active !== false;
        }
      } else {
        varBox.style.display = 'none';
        varMsg.textContent = '';
      }
    }

    const romBadge = document.getElementById('inst-rom-badge');
    const romDetail = document.getElementById('inst-rom-detail');
    const rp = instState.rom_plan;
    if (romBadge && romDetail) {
      if (!rp || !rp.rom) {
        romBadge.className = 'badge b-empty';
        romBadge.textContent = 'No ROM detected';
        romDetail.textContent = '';
      } else if (rp.missing && rp.missing.length) {
        romBadge.className = 'badge b-warn';
        romBadge.textContent = `Missing ROM: ${rp.missing.join(', ')}`;
        romDetail.textContent = `Required: ${(rp.required || []).join(', ')}`;
      } else if (rp.found_central && rp.found_central.length) {
        romBadge.className = 'badge b-ok';
        romBadge.textContent = `Found in Central ROMs: ${rp.found_central.map((c) => c.name).join(', ')}`;
        romDetail.textContent = rp.alias_entry ? `Alias: ${rp.alias_entry[0]} -> ${rp.alias_entry[1]}` : '';
      } else {
        romBadge.className = 'badge b-ok';
        romBadge.textContent = `Already present (${(rp.found_local || [rp.rom]).join(', ')})`;
        romDetail.textContent = '';
      }
    }
    renderInstallRomAliasControls();

    const plWrap = document.getElementById('inst-playlists-wrap');
    if (plWrap) {
      const list = instState.playlists || [];
      if (!list.length) {
        plWrap.innerHTML = '<span class="muted" style="font-size:11.5px;">No static playlists loaded (optional).</span>';
      } else {
        plWrap.innerHTML = list.map((pl) => {
          const pid = Number(pl.id ?? pl.PlayListID);
          const pname = pl.name || pl.PlayName || `Playlist #${pid}`;
          const chk = instState.selected_playlists.has(pid) ? 'checked' : '';
          return `<label class="inst-pl-chip"><input type="checkbox" class="inst-pl-chk" value="${pid}" ${chk}><span>${esc(pname)}</span></label>`;
        }).join('');
        plWrap.querySelectorAll('.inst-pl-chk').forEach((c) => {
          c.addEventListener('change', () => {
            const id = Number(c.value);
            if (c.checked) instState.selected_playlists.add(id);
            else instState.selected_playlists.delete(id);
          });
        });
      }
    }
  }

  async function addInstallFiles(paths) {
    if (!paths || !paths.length) return;
    hideBanner();
    try {
      const res = await api('/api/install/session/add-files', {
        method: 'POST',
        body: JSON.stringify({ paths }),
      });
      applyInstallSessionData(res);
      const warns = res.warnings || [];
      if (warns.length) showBanner(warns.join(' | '), 'info');
    } catch (err) {
      showBanner(err.message, 'err');
    }
  }

  async function setInstallBaseVpx(path) {
    instState.base_vpx_override = path || '';
    renderInstallVpuBanner();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({ base_vpx_override: instState.base_vpx_override }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  }

  function collectInstallSessionPayload() {
    const g = instState.vps_game;
    const rel = instState.selected_release;
    const romList = g && Array.isArray(g.roms) ? g.roms : [];
    const firstRom = romList[0] ? (romList[0].version || romList[0]) : '';
    const relMs = rel ? (rel.release_date ?? rel.updated_at ?? null) : null;
    const vpsMeta = g ? {
      vps_id: g.id || '',
      vps_file_id: instState.selected_file_id || '',
      title: g.name || '',
      manufacturer: g.manufacturer || '',
      year: g.year ?? null,
      ipdb_id: g.ipdb_id || '',
      rom: typeof firstRom === 'string' ? firstRom : '',
      authors: rel ? (rel.authors || []) : [],
      version: rel ? (rel.version || '') : '',
      release_date: relMs,
      updated_at: relMs,
    } : {};
    const cRom = getEffectiveCentralRomDir();
    return {
      dest_tables: getSettingPath('dest_tables'),
      downloads_dir: getEffectiveDownloadsDir(),
      central_rom_dirs: cRom ? [cRom] : [],
      popper_db: getSettingPath('source_popper_db'),
      popper_media: getSettingPath('source_popper_media'),
      mode: instState.mode,
      folder_name: (document.getElementById('inst-folder-name')?.value || '').trim(),
      existing_folder: instState.existing_folder || '',
      keep_original_vpx_name: Boolean(document.getElementById('inst-keep-vpx-name')?.checked),
      preserve_existing_rom: Boolean(document.getElementById('inst-preserve-rom')?.checked ?? true),
      rom_alias_target: (document.getElementById('inst-rom-alias-target')?.value ?? instState.rom_alias_target ?? '').trim(),
      title_sort_style: getTitleSortStyle(),
      library_sort_tables: Boolean(collectOptions().library_sort_tables),
      hardlink_media: Boolean(collectOptions().hardlink_media),
      base_vpx_override: instState.base_vpx_override || '',
      vps_meta: vpsMeta,
      update_popper: Boolean(document.getElementById('inst-update-popper')?.checked),
      sync_media_to_popper: Boolean(document.getElementById('inst-sync-popper-media')?.checked),
      popper_playlists: Array.from(instState.selected_playlists),
      imported_files_action: getInstallImportedAction(),
      import_archive_dir: getSettingPath('import_archive_dir'),
      items: instState.items.map((it) => ({
        id: it.id,
        enabled: it.enabled !== false,
        kind: it.kind,
        slot: it.slot || '',
      })),
    };
  }

  function renderInstallPreviewModal(plan) {
    const detEl = document.getElementById('install-preview-details');
    const subEl = document.getElementById('install-preview-sub');
    const goBtn = document.getElementById('btn-install-confirm-go');
    if (!detEl) return;

    const p = plan || {};
    if (subEl) {
      subEl.textContent = `${p.is_upgrade ? 'Upgrade' : 'Install'} into ${p.dest_dir || p.folder_name || ''}`;
    }
    const acts = Array.isArray(p.actions) ? p.actions : [];
    const warns = Array.isArray(p.warnings) ? p.warnings : [];
    const vpu = p.vpu_patch_info || null;
    const pop = p.popper_preview || null;
    const rp = p.rom_plan || null;
    if ('rom_variant_offer' in p) {
      instState.rom_variant_offer = p.rom_variant_offer || null;
    }
    if ('script_rom' in p) {
      instState.script_rom = p.script_rom || '';
    }
    if ('rom_alias_target' in p) {
      instState.rom_alias_target = p.rom_alias_target || '';
    }
    if (Array.isArray(p.rom_variant_candidates)) {
      instState.rom_variant_candidates = p.rom_variant_candidates;
    }
    if (rp) {
      instState.rom_plan = rp;
    }
    if ('folder_collision' in p) {
      instState.folder_collision = p.folder_collision || null;
      renderInstallCollisionBanner();
    }
    renderInstallRomAndPlaylists();
    if (vpu) {
      instState.vpu_patch_info = vpu;
      renderInstallVpuBanner();
    }

    const actClsMap = {
      COPY: 'act-copy',
      COPY_DIR: 'act-copy',
      ARCHIVE: 'act-archive',
      ARCHIVE_BASE: 'act-archive',
      VPU_PATCH: 'act-patch',
      PAC_CONVERT: 'act-patch',
      WRITE_ALIAS: 'act-create',
      WRITE_VPMU_NIX: 'act-create',
      WRITE_INFO: 'act-info',
    };
    const actsHtml = acts.length
      ? `<ul class="xfer-list">${acts.map((a) => {
          const cls = actClsMap[a.action] || 'act-copy';
          return `<li><span class="act ${cls}">${esc(a.action || '')}</span> <code>${esc(a.dest || '')}</code> <span class="muted">&mdash; ${esc(a.note || '')}</span></li>`;
        }).join('')}</ul>`
      : '<div class="muted">No file actions planned.</div>';

    const warnsHtml = warns.length
      ? `<div class="insp-alert" style="margin:8px 0;"><strong>Warnings:</strong><ul>${warns.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>`
      : '';

    const vpuHtml = vpu
      ? `<div style="margin-top:6px;"><strong>VPU Patch:</strong> <code>${esc(vpu.dif_name || '')}</code> + base <code>${esc(vpu.base_vpx || 'missing')}</code> (${vpu.size_fits ? 'size verified' : 'check base size'})</div>`
      : '';

    const popHtml = pop
      ? `<div style="margin-top:6px;"><strong>Popper DB:</strong> <code>${esc(pop.action || 'upsert')}</code> &mdash; ${esc(pop.game_name || p.folder_name || '')}</div>`
      : '';

    const romVarHtml = (p.rom_variant_offer && p.rom_variant_offer.existing_rom)
      ? `<div style="margin-top:6px;"><strong>ROM Variant Preservation:</strong> ${p.rom_variant_offer.active ? `Aliasing <code>${esc(p.rom_variant_offer.script_rom)}</code> &rarr; <code>${esc(p.rom_variant_offer.existing_rom)}</code> in <code>pinmame/alias.txt</code>` : `Disabled (using <code>${esc(p.rom || p.rom_variant_offer.script_rom)}</code>)`}</div>`
      : '';

    const fc = p.folder_collision || instState.folder_collision;
    const collisionHtml = p.blocked_by_collision
      ? `<div class="insp-alert" style="margin:0 0 8px 0;"><strong>Install Blocked &mdash; Folder Collision:</strong> ${
          fc
            ? `Folder <code>${esc(fc.existing_folder || p.folder_name || '')}</code> already exists (${esc(fc.existing_vpx || fc.existing_folder || '')}). Cancel this preview and choose <em>Install Side-by-Side as &ldquo;${esc(fc.suggested_variant_folder || '')}&rdquo;</em> or <em>Upgrade &ldquo;${esc(fc.existing_folder || '')}&rdquo; in Place</em>.`
            : `Target folder <code>${esc(p.folder_name || '')}</code> already exists. Cancel this preview and choose a side-by-side variant folder or switch to Upgrade mode.`
        }</div>`
      : '';

    const dupTargets = Array.isArray(p.duplicate_targets) ? p.duplicate_targets : [];
    const dupHtml = p.blocked_by_duplicate_targets && dupTargets.length
      ? `<div class="insp-alert" style="margin:0 0 8px 0;"><strong>Install Blocked &mdash; Multiple Variants Selected:</strong><ul>${dupTargets.map((dt) => {
          const srcs = Array.isArray(dt.sources) ? dt.sources : [];
          return `<li><code>${esc(dt.dest || '')}</code> &larr; ${srcs.map((s) => `<code>${esc(s)}</code>`).join(', ')}</li>`;
        }).join('')}</ul>Uncheck all but one variant per target before installing.</div>`
      : (p.blocked_by_duplicate_targets
          ? '<div class="insp-alert" style="margin:0 0 8px 0;"><strong>Install Blocked &mdash; Multiple Variants Selected:</strong> Uncheck duplicate variants targeting the same destination file before installing.</div>'
          : '');

    const cleanupActs = Array.isArray(p.import_cleanup_actions) ? p.import_cleanup_actions : [];
    const cleanupHtml = cleanupActs.length
      ? `<div style="margin-top:10px;"><strong>After Install &mdash; Imported Files Cleanup (${cleanupActs.length}):</strong></div>
         <div style="max-height:20vh; overflow-y:auto;">
           <ul class="xfer-list">${cleanupActs.map((ca) => {
             const act = String(ca.action || '').toUpperCase();
             const src = String(ca.source || '');
             const srcName = src.split(/[\\/]/).filter(Boolean).pop() || src;
             const noteHtml = ca.note ? ` <span class="muted">&mdash; ${esc(ca.note)}</span>` : '';
             if (act === 'DELETE_IMPORT') {
               return `<li><span class="act act-remove">DELETE</span> <code>${esc(src)}</code>${ca.is_dir ? ' <span class="muted">(folder)</span>' : ''}${noteHtml}</li>`;
             }
             return `<li><span class="act act-archive">ARCHIVE</span> <code title="${esc(src)}">${esc(srcName)}</code> &rarr; <code>${esc(ca.dest || '')}</code>${ca.is_dir ? ' <span class="muted">(folder)</span>' : ''}${noteHtml}</li>`;
           }).join('')}</ul>
         </div>`
      : '';

    detEl.innerHTML = `
      ${collisionHtml}
      ${dupHtml}
      <div><strong>Table Folder:</strong> <code>${esc(p.folder_name || '')}</code> &middot; <strong>VPX:</strong> <code>${esc(p.vpx_filename || '')}</code>${p.rom ? ` &middot; <strong>ROM:</strong> <code>${esc(p.rom)}</code>` : ''}</div>
      ${vpuHtml}
      ${romVarHtml}
      ${popHtml}
      ${warnsHtml}
      <div style="margin-top:8px;"><strong>Planned Operations (${acts.length}):</strong></div>
      <div style="max-height:36vh; overflow-y:auto;">${actsHtml}</div>
      ${cleanupHtml}
    `;
    if (goBtn) goBtn.disabled = Boolean(p.blocked_by_collision) || Boolean(p.blocked_by_duplicate_targets) || acts.length === 0;
  }

  async function openInstallPreviewModal() {
    hideBanner();
    const enCnt = (instState.items || []).filter((it) => it.enabled !== false).length;
    if (enCnt === 0) {
      showBanner('No files are staged. Add or enable at least one file before previewing an install or upgrade.', 'info');
      syncInstallPreviewButton();
      return;
    }
    const modal = document.getElementById('install-preview-modal');
    const detEl = document.getElementById('install-preview-details');
    const goBtn = document.getElementById('btn-install-confirm-go');
    if (detEl) detEl.innerHTML = '<div class="muted">Building dry-run install plan&hellip;</div>';
    if (goBtn) goBtn.disabled = true;
    modal.classList.add('open');
    try {
      const payload = collectInstallSessionPayload();
      const res = await api('/api/install/session/preview', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const plan = res.plan || res;
      instState.last_plan = plan;
      renderInstallPreviewModal(plan);
    } catch (err) {
      if (detEl) detEl.innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
    }
  }

  document.getElementById('btn-inst-vps-search')?.addEventListener('click', searchInstallVpsCatalog);
  document.getElementById('inst-vps-q')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); searchInstallVpsCatalog(); }
  });
  document.getElementById('inst-vps-fmt')?.addEventListener('change', searchInstallVpsCatalog);
  document.getElementById('inst-vps-sort')?.addEventListener('change', searchInstallVpsCatalog);
  document.getElementById('inst-preserve-rom')?.addEventListener('change', () => {
    instState.preserve_rom_touched = true;
  });
  document.getElementById('inst-rom-alias-target')?.addEventListener('input', () => {
    renderInstallRomAliasControls();
  });
  document.getElementById('inst-rom-alias-target')?.addEventListener('change', (ev) => {
    commitInstallRomAlias(ev.currentTarget.value);
  });
  document.getElementById('inst-rom-alias-target')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      commitInstallRomAlias(ev.currentTarget.value);
    }
  });
  document.getElementById('btn-inst-rom-alias-clear')?.addEventListener('click', () => {
    commitInstallRomAlias('');
  });
  document.getElementById('inst-folder-name')?.addEventListener('input', () => {
    instState.folder_touched = true;
    if (instFolderCheckTimer) {
      clearTimeout(instFolderCheckTimer);
      instFolderCheckTimer = null;
    }
    if (instState.mode !== 'upgrade') {
      instFolderCheckTimer = setTimeout(() => {
        instFolderCheckTimer = null;
        checkInstallFolderCollision();
      }, 350);
    }
  });
  document.getElementById('inst-folder-name')?.addEventListener('change', () => {
    instState.folder_touched = true;
    if (instFolderCheckTimer) {
      clearTimeout(instFolderCheckTimer);
      instFolderCheckTimer = null;
    }
    if (instState.mode !== 'upgrade') {
      checkInstallFolderCollision();
    }
  });
  document.getElementById('btn-inst-local-only')?.addEventListener('click', async () => {
    instState.vps_game = null;
    instState.selected_file_id = '';
    instState.selected_release = null;
    instState.last_completed = null;
    instState.mode = instState.existing_folder ? 'upgrade' : 'new';
    renderInstallCompleteCard(null);
    renderInstallVpsDetail();
    renderInstallVpsResults();
    renderInstallModeHeader();
    renderInstallVpuBanner();
    try {
      const res = await api('/api/install/session/start', {
        method: 'POST',
        body: JSON.stringify({
          mode: instState.mode,
          folder_name: (document.getElementById('inst-folder-name')?.value || '').trim(),
          existing_folder: instState.existing_folder || '',
          local_only: true,
          library_sort_tables: Boolean(collectOptions().library_sort_tables),
          title_sort_style: getTitleSortStyle(),
          imported_files_action: getInstallImportedAction(),
          import_archive_dir: getSettingPath('import_archive_dir'),
        }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  });
  document.getElementById('inst-imported-action')?.addEventListener('change', async (ev) => {
    instState.imported_action_override = true;
    const imported_files_action = normalizeImportedFilesAction(ev.currentTarget.value);
    updateInstallImportedActionHint();
    try {
      const res = await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({ imported_files_action }),
      });
      applyInstallSessionData(res);
    } catch (_e) {}
  });
  document.getElementById('btn-inst-mode-new-copy')?.addEventListener('click', () => switchInstallToNewCopy());
  document.getElementById('btn-inst-clear')?.addEventListener('click', () => resetInstallWorkspace(true));
  document.getElementById('btn-inst-watch-toggle')?.addEventListener('click', async () => {
    const nextWatch = !instState.watching;
    const dlDir = getEffectiveDownloadsDir();
    try {
      const res = await api('/api/install/session/watch', {
        method: 'POST',
        body: JSON.stringify({ watching: nextWatch, downloads_dir: dlDir }),
      });
      setInstallWatchPolling(res.watching !== undefined ? Boolean(res.watching) : nextWatch);
      applyInstallSessionData(res);
    } catch (err) {
      showBanner(err.message, 'err');
    }
  });
  document.getElementById('btn-inst-add-files')?.addEventListener('click', () => {
    openFsBrowser('install_add_file', 'file');
  });
  document.getElementById('inst-staged-all')?.addEventListener('change', async (ev) => {
    const en = Boolean(ev.target.checked);
    instState.items = instState.items.map((it) => Object.assign({}, it, { enabled: en }));
    renderInstallStagedTable();
    try {
      await api('/api/install/session/update', {
        method: 'POST',
        body: JSON.stringify({ enable_all: en }),
      });
    } catch (_e) {}
  });
  document.getElementById('btn-inst-preview')?.addEventListener('click', openInstallPreviewModal);
  document.getElementById('btn-install-preview-cancel')?.addEventListener('click', () => {
    document.getElementById('install-preview-modal').classList.remove('open');
  });
  document.getElementById('btn-install-confirm-go')?.addEventListener('click', async () => {
    const btn = document.getElementById('btn-install-confirm-go');
    btn.disabled = true;
    btn.textContent = 'Installing…';
    try {
      const payload = collectInstallSessionPayload();
      const res = await api('/api/install/session/execute', {
        method: 'POST',
        body: JSON.stringify({ ...payload, plan: instState.last_plan || undefined }),
      });
      document.getElementById('install-preview-modal').classList.remove('open');
      setInstallWatchPolling(false);
      const r = res.result || res;
      const warns = r.warnings || [];
      instState.last_completed = r;
      instState.items = [];
      instState.last_plan = null;
      instState.rom_variant_offer = null;
      instState.script_rom = '';
      instState.rom_alias_target = '';
      instState.rom_variant_candidates = [];
      instState.vpu_patch_info = null;
      instState.folder_collision = null;
      renderInstallCompleteCard(r);
      renderInstallModeHeader();
      renderInstallVpuBanner();
      renderInstallStagedTable();
      renderInstallCollisionBanner();
      renderInstallRomAndPlaylists();
      showBanner(
        `${r.is_upgrade ? 'Upgraded' : 'Installed'} "${r.folder_name || payload.folder_name}" (${(r.copied_files || []).length} file(s) written${r.popper_pending ? ', Popper DB update deferred' : ''}).${warns.length ? ' Note: ' + warns[0] : ''}`,
        warns.length ? 'info' : 'ok'
      );
      if (res.scan) {
        renderM109Table(res.scan);
      } else if (m109Tables.length > 0) {
        runM109Scan().catch(() => {});
      }
    } catch (err) {
      showBanner(err.message, 'err');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Confirm & Install';
    }
  });

  // ---- Two-Way Media Sync Modal ----
  let msyncCtx = {
    stems: [],
    plan: null,
    selectedIds: new Set(),
    stale: false,
    filter: 'all',
  };

  function msyncDirectionBadge(item) {
    const act = item.action || '';
    if (act === 'copy_to_109') return '<span class="badge b-popper">Popper &rarr; 10.9</span>';
    if (act === 'copy_to_popper') return '<span class="badge b-ok">10.9 &rarr; Popper</span>';
    if (act === 'hardlink_dedup') return '<span class="badge b-ok">Hardlink dedup</span>';
    if (act === 'in_sync') return '<span class="badge b-empty">In Sync</span>';
    if (act === 'update_info') return '<span class="badge b-popper">Popper &rarr; .info</span>';
    if (act === 'update_popper_db') return '<span class="badge b-ok">.info &rarr; Popper DB</span>';
    return `<span class="badge b-empty">${esc(act || 'skipped')}</span>`;
  }

  function msyncIsActionable(item) {
    return ['copy_to_109', 'copy_to_popper', 'update_info', 'update_popper_db', 'hardlink_dedup'].includes(item.action);
  }

  function msyncItemMatchesFilter(item, filterKey) {
    if (!filterKey || filterKey === 'all') return true;
    if (filterKey === 'to_109') return item.action === 'copy_to_109' || item.action === 'update_info';
    if (filterKey === 'to_popper') return item.action === 'copy_to_popper' || item.action === 'update_popper_db';
    if (filterKey === 'conflicts') return Boolean(item.is_conflict);
    if (filterKey === 'in_sync') return item.action === 'in_sync';
    if (filterKey === 'upgrades') return Boolean(item.superseded_paths && item.superseded_paths.length);
    if (filterKey === 'dedup') return item.action === 'hardlink_dedup';
    if (filterKey === 'skipped') return item.action === 'skipped' || item.action === 'conflict_skipped';
    return true;
  }

  function msyncFilteredItems() {
    const items = (msyncCtx.plan && msyncCtx.plan.items) || [];
    return items.filter((it) => msyncItemMatchesFilter(it, msyncCtx.filter));
  }

  function syncMsyncHardlinkControls() {
    const hlChk = document.getElementById('msync-hardlink-media');
    const dedupChk = document.getElementById('msync-dedup-hardlinks');
    const dedupWrap = document.getElementById('msync-dedup-hardlinks-wrap');
    const hl = Boolean(hlChk && hlChk.checked);
    if (dedupChk) dedupChk.disabled = !hl;
    if (dedupWrap) dedupWrap.style.display = hl ? '' : 'none';
  }

  function getMsyncHardlinkParams() {
    const hardlinkMedia = Boolean(document.getElementById('msync-hardlink-media')?.checked);
    const dedupHardlinks = hardlinkMedia && Boolean(document.getElementById('msync-dedup-hardlinks')?.checked);
    const verifyCrc = Boolean(document.getElementById('msync-verify-crc')?.checked);
    return {
      hardlink_media: hardlinkMedia,
      dedup_identical_hardlinks: dedupHardlinks,
      verify_same_size_crc: verifyCrc,
    };
  }

  function updateMediaSyncApplyButton() {
    const btn = document.getElementById('btn-msync-apply');
    if (!btn) return;
    const items = (msyncCtx.plan && msyncCtx.plan.items) || [];
    const cnt = items.filter((it) => msyncIsActionable(it) && msyncCtx.selectedIds.has(it.id)).length;
    btn.disabled = Boolean(msyncCtx.stale) || cnt === 0;
    btn.textContent = cnt > 0 ? `Apply Selected Sync (${cnt})` : 'Apply Selected Sync';
  }

  function syncMsyncMasterCheckbox() {
    const allChk = document.getElementById('msync-chk-all');
    if (!allChk) return;
    const visAct = msyncFilteredItems().filter(msyncIsActionable);
    const visChecked = visAct.filter((it) => msyncCtx.selectedIds.has(it.id)).length;
    allChk.checked = visAct.length > 0 && visChecked === visAct.length;
    allChk.indeterminate = visChecked > 0 && visChecked < visAct.length;
  }

  function markMsyncOptionsChanged() {
    if (!msyncCtx.plan) return;
    msyncCtx.stale = true;
    const staleEl = document.getElementById('msync-stale-hint');
    if (staleEl) staleEl.style.display = '';
    updateMediaSyncApplyButton();
  }

  function formatMsyncFileSize(bytes, showExact) {
    if (bytes == null) return '';
    const human = fmtBytes(bytes);
    const exact = `${Number(bytes).toLocaleString()} B`;
    if (showExact) {
      return ` <span title="${esc(exact)}">(${esc(human)} / ${esc(exact)})</span>`;
    }
    return ` <span title="${esc(exact)}">(${esc(human)})</span>`;
  }

  function renderMediaSyncSummaryPills() {
    const sumEl = document.getElementById('msync-summary');
    if (!sumEl || !msyncCtx.plan) return;
    const plan = msyncCtx.plan;
    const items = plan.items || [];
    const sum = plan.summary || {};
    const counts = plan.counts || sum;
    const to109Cnt = items.filter((it) => msyncItemMatchesFilter(it, 'to_109')).length;
    const toPopCnt = items.filter((it) => msyncItemMatchesFilter(it, 'to_popper')).length;
    const conflictCnt = items.filter((it) => msyncItemMatchesFilter(it, 'conflicts')).length;
    const inSyncCnt = items.filter((it) => msyncItemMatchesFilter(it, 'in_sync')).length;
    const upgCnt = items.filter((it) => msyncItemMatchesFilter(it, 'upgrades')).length;
    const dedupCnt = items.filter((it) => msyncItemMatchesFilter(it, 'dedup')).length;
    const skipCnt = items.filter((it) => msyncItemMatchesFilter(it, 'skipped')).length;
    const reclaimBytes = Number(counts.reclaimable_bytes || sum.reclaimable_bytes || 0);

    const pills = [
      ['all', `All (${items.length})`, ''],
      ['to_109', `\u2192 VPX 10.9 (${to109Cnt})`, 'is-popper'],
      ['to_popper', `\u2192 Popper (${toPopCnt})`, 'is-ok'],
      ['conflicts', `Conflicts (${conflictCnt})`, 'is-warn'],
      ['in_sync', `In Sync (${inSyncCnt})`, ''],
    ];
    if (upgCnt > 0) pills.push(['upgrades', `Upgrades (${upgCnt})`, 'is-popper']);
    if (dedupCnt > 0) {
      const dedupLabel = reclaimBytes > 0
        ? `Deduplicate (${dedupCnt} \u00b7 ${fmtBytes(reclaimBytes)})`
        : `Deduplicate (${dedupCnt})`;
      pills.push(['dedup', dedupLabel, 'is-ok']);
    }
    if (skipCnt > 0) pills.push(['skipped', `Skipped (${skipCnt})`, '']);

    const pillsHtml = pills.map(([key, label, tone]) => {
      const active = msyncCtx.filter === key ? 'active' : '';
      return `<button type="button" class="pill msync-filter-pill ${tone} ${active}" data-msync-filter="${esc(key)}">${esc(label)}</button>`;
    }).join('');
    sumEl.innerHTML = `${pillsHtml}<span class="muted" style="font-size:11.5px; margin-left:4px;">${Number(plan.tables_scanned || 0)} table(s) scanned</span>`;

    sumEl.querySelectorAll('.msync-filter-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.msyncFilter || 'all';
        msyncCtx.filter = (msyncCtx.filter === key && key !== 'all') ? 'all' : key;
        renderMediaSyncSummaryPills();
        renderMediaSyncRows();
      });
    });
  }

  function renderMediaSyncRows() {
    const tbody = document.getElementById('msync-tbody');
    if (!tbody) return;
    const allItems = (msyncCtx.plan && msyncCtx.plan.items) || [];
    const items = msyncFilteredItems();
    if (!allItems.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">No media or metadata differences found for the selected table(s).</td></tr>';
      syncMsyncMasterCheckbox();
      updateMediaSyncApplyButton();
      return;
    }
    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">No rows match the active filter. Click <strong>All</strong> above to see every item.</td></tr>';
      syncMsyncMasterCheckbox();
      updateMediaSyncApplyButton();
      return;
    }

    tbody.innerHTML = items.map((it) => {
      const actionable = msyncIsActionable(it);
      const chk = actionable && msyncCtx.selectedIds.has(it.id) ? 'checked' : '';
      const dis = actionable ? '' : 'disabled';
      const conflictTag = it.is_conflict ? ' <span class="badge b-warn">Conflict</span>' : '';
      const upgTag = (it.superseded_paths && it.superseded_paths.length) ? ' <span class="badge b-popper">Archive old</span>' : '';
      const popTime = formatEpochDateTime(it.popper_mtime);
      const vpxTime = formatEpochDateTime(it.vpx_mtime);
      const roundedSameDiffBytes = (
        it.popper_size != null && it.vpx_size != null
        && it.popper_size !== it.vpx_size
        && fmtBytes(it.popper_size) === fmtBytes(it.vpx_size)
      );
      const popInfo = it.popper_path
        ? `Popper: <code>${esc(it.popper_path)}</code>${formatMsyncFileSize(it.popper_size, roundedSameDiffBytes)}${popTime ? ` [${esc(popTime)}]` : ''}`
        : '';
      const vpxInfo = it.vpx_path
        ? `10.9: <code>${esc(it.vpx_path)}</code>${formatMsyncFileSize(it.vpx_size, roundedSameDiffBytes)}${vpxTime ? ` [${esc(vpxTime)}]` : ''}`
        : '';
      const destInfo = (!popInfo || !vpxInfo) && it.dest_path ? `Dest: <code>${esc(it.dest_path)}</code>` : '';
      const sizeNote = (it.action === 'hardlink_dedup' && it.size != null && it.popper_size == null && it.vpx_size == null)
        ? `<div>Size: ${esc(fmtBytes(it.size))}</div>`
        : '';
      return `
        <tr>
          <td class="chk-col"><input type="checkbox" class="msync-row-chk" data-id="${esc(it.id)}" ${chk} ${dis}></td>
          <td><strong>${esc(it.table_folder || it.table_stem || '')}</strong></td>
          <td><code>${esc(it.vpx_prefix || it.slot || '')}</code></td>
          <td>${msyncDirectionBadge(it)}${conflictTag}${upgTag}<div class="sub">${esc(it.reason || '')}</div></td>
          <td style="font-size:11.5px;">
            ${popInfo ? `<div>${popInfo}</div>` : ''}
            ${vpxInfo ? `<div>${vpxInfo}</div>` : ''}
            ${destInfo ? `<div>${destInfo}</div>` : ''}
            ${sizeNote}
          </td>
        </tr>
      `;
    }).join('');

    tbody.querySelectorAll('.msync-row-chk').forEach((chk) => {
      chk.addEventListener('change', () => {
        if (chk.checked) msyncCtx.selectedIds.add(chk.dataset.id);
        else msyncCtx.selectedIds.delete(chk.dataset.id);
        syncMsyncMasterCheckbox();
        updateMediaSyncApplyButton();
      });
    });
    syncMsyncMasterCheckbox();
    updateMediaSyncApplyButton();
  }

  function renderMediaSyncPreview(plan) {
    msyncCtx.plan = plan || null;
    msyncCtx.stale = false;
    msyncCtx.filter = 'all';
    const staleEl = document.getElementById('msync-stale-hint');
    if (staleEl) staleEl.style.display = 'none';
    const msWrap = document.getElementById('msync-progress-wrap');
    if (msWrap) msWrap.classList.remove('visible');
    const scanBtn = document.getElementById('btn-msync-scan');
    if (scanBtn) {
      scanBtn.disabled = false;
      scanBtn.textContent = 'Scan Media';
    }
    const items = (plan && plan.items) || [];
    const warnEl = document.getElementById('msync-warnings');

    msyncCtx.selectedIds = new Set(items.filter(msyncIsActionable).map((it) => it.id));

    renderMediaSyncSummaryPills();
    if (warnEl) {
      const warns = (plan && plan.warnings) || [];
      const fallbackNote = (plan && plan.hardlink_media && !plan.hardlink_active && plan.hardlink_fallback_reason)
        ? `<div class="msync-fallback-note">Hardlink media unavailable &mdash; falling back to Copy: ${esc(plan.hardlink_fallback_reason)}</div>`
        : '';
      const warnsHtml = warns.length
        ? `<div class="insp-alert">${warns.map((w) => `<div>${esc(w)}</div>`).join('')}</div>`
        : '';
      warnEl.innerHTML = fallbackNote + warnsHtml;
    }
    renderMediaSyncRows();
  }

  async function loadMediaSyncPreview() {
    const tbody = document.getElementById('msync-tbody');
    const sumEl = document.getElementById('msync-summary');
    const warnEl = document.getElementById('msync-warnings');
    const staleEl = document.getElementById('msync-stale-hint');
    const scanBtn = document.getElementById('btn-msync-scan');
    const applyBtn = document.getElementById('btn-msync-apply');
    const msWrap = document.getElementById('msync-progress-wrap');

    msyncCtx.plan = null;
    msyncCtx.selectedIds = new Set();
    msyncCtx.stale = false;
    if (staleEl) staleEl.style.display = 'none';
    if (warnEl) warnEl.innerHTML = '';
    if (sumEl) sumEl.innerHTML = '<span class="muted">Scanning Popper &amp; VPX 10.9 media&hellip;</span>';
    if (tbody) tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">Scanning Popper &harr; VPX 10.9 media&hellip;</td></tr>';
    if (scanBtn) {
      scanBtn.disabled = true;
      scanBtn.textContent = 'Scanning...';
    }
    if (applyBtn) {
      applyBtn.disabled = true;
      applyBtn.textContent = 'Apply Selected Sync';
    }

    try {
      const hlParams = getMsyncHardlinkParams();
      const res = await api('/api/manage109/media-sync/preview', {
        method: 'POST',
        body: JSON.stringify({
          stems: msyncCtx.stems,
          direction: document.getElementById('msync-direction').value,
          conflict_policy: document.getElementById('msync-policy').value,
          archive_superseded: Boolean(document.getElementById('msync-archive-superseded').checked),
          include_metadata: Boolean(document.getElementById('msync-include-meta').checked),
          title_sort_style: getTitleSortStyle(),
          ...hlParams,
          async: true,
        }),
      });
      if (res.job) {
        if (appState) appState.job = res.job;
        updateProgressUI(res.job);
        if (pollTimer) clearTimeout(pollTimer);
        pollJob();
      } else {
        if (msWrap) msWrap.classList.remove('visible');
        if (scanBtn) {
          scanBtn.disabled = false;
          scanBtn.textContent = 'Scan Media';
        }
        renderMediaSyncPreview(res.plan || res);
      }
    } catch (err) {
      if (msWrap) msWrap.classList.remove('visible');
      if (scanBtn) {
        scanBtn.disabled = false;
        scanBtn.textContent = 'Scan Media';
      }
      if (sumEl) sumEl.innerHTML = `<span style="color:var(--err);">${esc(err.message)}</span>`;
      if (tbody) tbody.innerHTML = `<tr><td colspan="5" style="color:var(--err); padding:14px;">${esc(err.message)}</td></tr>`;
      updateMediaSyncApplyButton();
    }
  }

  function openMediaSyncModal(stems) {
    msyncCtx = { stems: Array.isArray(stems) ? stems : [], plan: null, selectedIds: new Set(), stale: false, filter: 'all' };
    const sub = document.getElementById('media-sync-sub');
    if (sub) {
      sub.textContent = msyncCtx.stems.length === 1
        ? `Comparing POPMedia and VPX 10.9 medias/ for "${msyncCtx.stems[0]}".`
        : `Comparing POPMedia and VPX 10.9 medias/ across ${msyncCtx.stems.length} table(s).`;
    }
    const hlChk = document.getElementById('msync-hardlink-media');
    const dedupChk = document.getElementById('msync-dedup-hardlinks');
    if (hlChk) hlChk.checked = Boolean(appState && appState.options && appState.options.hardlink_media);
    if (dedupChk) dedupChk.checked = false;
    syncMsyncHardlinkControls();

    const msWrap = document.getElementById('msync-progress-wrap');
    const staleEl = document.getElementById('msync-stale-hint');
    const sumEl = document.getElementById('msync-summary');
    const warnEl = document.getElementById('msync-warnings');
    const tbody = document.getElementById('msync-tbody');
    const allChk = document.getElementById('msync-chk-all');
    const scanBtn = document.getElementById('btn-msync-scan');
    const cancelBtn = document.getElementById('btn-msync-cancel');

    if (msWrap) msWrap.classList.remove('visible');
    if (staleEl) staleEl.style.display = 'none';
    if (warnEl) warnEl.innerHTML = '';
    if (sumEl) {
      sumEl.innerHTML = '<span class="muted">Choose options above and click Scan Media to compare Popper POPMedia and VPX 10.9 medias/.</span>';
    }
    if (tbody) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">Choose options above and click Scan Media to compare media.</td></tr>';
    }
    if (allChk) {
      allChk.checked = false;
      allChk.indeterminate = false;
    }
    if (scanBtn) {
      scanBtn.disabled = false;
      scanBtn.textContent = 'Scan Media';
    }
    if (cancelBtn) {
      cancelBtn.style.display = 'none';
      cancelBtn.disabled = false;
    }
    updateMediaSyncApplyButton();
    document.getElementById('media-sync-modal').classList.add('open');
  }

  document.getElementById('btn-msync-scan')?.addEventListener('click', loadMediaSyncPreview);
  document.getElementById('btn-msync-cancel')?.addEventListener('click', async () => {
    const cancelBtn = document.getElementById('btn-msync-cancel');
    if (cancelBtn) cancelBtn.disabled = true;
    try { await api('/api/cancel', { method: 'POST', body: '{}' }); } catch (_e) {}
  });
  document.getElementById('msync-hardlink-media')?.addEventListener('change', () => {
    syncMsyncHardlinkControls();
    markMsyncOptionsChanged();
  });
  ['msync-direction', 'msync-policy', 'msync-archive-superseded', 'msync-include-meta', 'msync-dedup-hardlinks', 'msync-verify-crc'].forEach((id) => {
    document.getElementById(id)?.addEventListener('change', markMsyncOptionsChanged);
  });
  document.getElementById('msync-chk-all')?.addEventListener('change', (ev) => {
    const items = msyncFilteredItems();
    items.forEach((it) => {
      if (!msyncIsActionable(it)) return;
      if (ev.target.checked) msyncCtx.selectedIds.add(it.id);
      else msyncCtx.selectedIds.delete(it.id);
    });
    document.querySelectorAll('#msync-tbody .msync-row-chk:not(:disabled)').forEach((c) => {
      c.checked = ev.target.checked;
    });
    syncMsyncMasterCheckbox();
    updateMediaSyncApplyButton();
  });
  document.getElementById('btn-msync-close')?.addEventListener('click', () => {
    document.getElementById('media-sync-modal').classList.remove('open');
  });
  document.getElementById('btn-msync-apply')?.addEventListener('click', async () => {
    const btn = document.getElementById('btn-msync-apply');
    btn.disabled = true;
    btn.textContent = 'Syncing…';
    try {
      const hlParams = getMsyncHardlinkParams();
      const res = await api('/api/manage109/media-sync/execute', {
        method: 'POST',
        body: JSON.stringify({
          selected_ids: Array.from(msyncCtx.selectedIds),
          stems: msyncCtx.stems,
          direction: document.getElementById('msync-direction').value,
          conflict_policy: document.getElementById('msync-policy').value,
          archive_superseded: Boolean(document.getElementById('msync-archive-superseded').checked),
          include_metadata: Boolean(document.getElementById('msync-include-meta').checked),
          title_sort_style: getTitleSortStyle(),
          ...hlParams,
        }),
      });
      document.getElementById('media-sync-modal').classList.remove('open');
      const r = res.result || res;
      if (res.scan) renderM109Table(res.scan);
      else if (m109Tables.length > 0) runM109Scan().catch(() => {});
      const bannerParts = [
        `to 10.9: ${r.copied_to_109 || 0}`,
        `to Popper: ${r.copied_to_popper || 0}`,
      ];
      if ((r.hardlinked || 0) > 0) bannerParts.push(`hardlinked: ${r.hardlinked}`);
      if ((r.dedup_hardlinked || 0) > 0) bannerParts.push(`deduplicated: ${r.dedup_hardlinked}`);
      if ((r.bytes_reclaimed || 0) > 0) bannerParts.push(`reclaimed: ${fmtBytes(r.bytes_reclaimed)}`);
      bannerParts.push(`archived: ${r.archived_count || 0}`);
      bannerParts.push(`failed: ${r.failed_count || 0}`);
      showBanner(
        `Media sync complete (${bannerParts.join(', ')}).`,
        (r.failed_count || 0) ? 'warn' : 'ok'
      );
    } catch (err) {
      showBanner(err.message, 'err');
      updateMediaSyncApplyButton();
    }
  });

  // ---- Table Rename / Library Sort Modal ----
  function jsFormatTitleArticle(title, style) {
    const clean = String(title || '').trim();
    if (!clean) return '';
    const mode = String(style || 'preserve').trim().toLowerCase();
    if (mode !== 'library' && mode !== 'strict') return clean;
    const mSuffix = clean.match(/^(?!\s*(?:The|A|An)\s*(?:\(|\[))(.*?\S)\s*((?:\([^()]+\)|\[[^\[\]]+\]).*)$/i);
    let base = clean;
    let suffix = '';
    if (mSuffix) {
      base = mSuffix[1].trim();
      suffix = ' ' + mSuffix[2].trim().replace(/\s+/g, ' ');
    }
    if (mode === 'library') {
      if (/,\s*(?:The|A|An)$/i.test(base)) return `${base}${suffix}`;
      const mLead = base.match(/^(The|A|An)\s+(.+)$/i);
      if (mLead) {
        const article = mLead[1];
        const rest = mLead[2].trim();
        return `${rest}, ${article}${suffix}`;
      }
      return `${base}${suffix}`;
    }
    const mTrail = base.match(/^(.+?),\s*(The|A|An)$/i);
    if (mTrail) {
      const rest = mTrail[1].trim();
      const article = mTrail[2];
      if (/^(?:The|A|An)\s+/i.test(rest)) return `${rest}${suffix}`;
      return `${article} ${rest}${suffix}`;
    }
    return `${base}${suffix}`;
  }

  function jsFormatLibrary(title) {
    return jsFormatTitleArticle(title, 'library');
  }

  function jsFormatStrict(title) {
    return jsFormatTitleArticle(title, 'strict');
  }

  function jsSanitizeFolderName(raw) {
    return String(raw || '')
      .replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ')
      .replace(/\s+/g, ' ')
      .replace(/[. ]+$/g, '')
      .trim();
  }

  function jsBuildNormalizeFolderSuggestion(tbl, currentStem) {
    if (!tbl || typeof tbl !== 'object') return '';
    const vs = tbl.vps_status || {};
    const im = tbl.info_meta || {};
    const rawTitle = (vs.linked && vs.game_name)
      ? vs.game_name
      : (im.title || im.Title || '');
    const rawMfr = (vs.linked && (vs.manufacturer || vs.year))
      ? (vs.manufacturer || '')
      : (im.manufacturer || im.Manufacturer || '');
    const rawYr = (vs.linked && (vs.manufacturer || vs.year))
      ? (vs.year || '')
      : (im.year || im.Year || '');
    const title = String(rawTitle || '').trim();
    const mfr = String(rawMfr || '').trim();
    const yrStr = (rawYr != null && String(rawYr).trim() !== '' && Number(rawYr) !== 0)
      ? String(rawYr).trim()
      : '';
    if (!title || (!mfr && !yrStr)) return '';
    const useLib = Boolean(collectOptions().library_sort_tables);
    const fmtTitle = useLib ? jsFormatLibrary(title) : title;
    const paren = [mfr, yrStr].filter(Boolean).join(' ');
    const candidate = jsSanitizeFolderName(paren ? `${fmtTitle} (${paren})` : fmtTitle);
    if (!candidate || candidate === currentStem) return '';
    return candidate;
  }

  let renameModalCtx = {
    mode: 'single',
    oldFolder: '',
    vpxName: '',
    stems: [],
    singleStyle: 'preserve',
    lastPlan: null,
    previewSeq: 0,
    checkedOld: new Set(),
    editedTargets: {},
  };

  function inferSingleRenameTitleStyle(oldStem, newName) {
    const lib = jsFormatLibrary(oldStem);
    const strict = jsFormatStrict(oldStem);
    if (newName === lib && newName !== oldStem) return 'library';
    if (newName === strict && newName !== oldStem) return 'strict';
    return collectOptions().library_sort_tables ? 'library' : getTitleSortStyle();
  }

  function syncRenameNormalizeOpts() {
    const style = (document.getElementById('rename-bulk-style')?.value || 'library');
    const normOpts = document.getElementById('rename-normalize-opts');
    const bulkScope = document.getElementById('rename-bulk-scope');
    const isNorm = style === 'normalize';
    if (normOpts) normOpts.style.display = isNorm ? 'flex' : 'none';
    if (bulkScope && renameModalCtx.mode !== 'single') {
      const cnt = renameModalCtx.stems.length;
      bulkScope.textContent = isNorm
        ? `Scope: ${cnt} targeted table(s). Normalizes folders to "Title (Manufacturer Year)".`
        : `Scope: ${cnt} targeted table(s). Tables already matching the selected style will show as Unchanged.`;
    }
  }

  function buildRenamePayload() {
    const renameTableMedia = Boolean(document.getElementById('rename-opt-table-media')?.checked);
    const renamePopperMedia = Boolean(document.getElementById('rename-opt-popper')?.checked);
    const updateInfo = Boolean(document.getElementById('rename-opt-info')?.checked);
    if (renameModalCtx.mode === 'single') {
      const newFolder = (document.getElementById('rename-folder-input')?.value || '').trim();
      return {
        mode: 'single',
        old_folder: renameModalCtx.oldFolder,
        new_folder: newFolder,
        rename_table_media: renameTableMedia,
        rename_popper_media: renamePopperMedia,
        update_info: updateInfo,
        title_sort_style: renameModalCtx.singleStyle || 'preserve',
      };
    }
    const style = (document.getElementById('rename-bulk-style')?.value || 'library');
    if (style === 'normalize') {
      const librarySort = Boolean(document.getElementById('rename-opt-norm-library')?.checked);
      const vpsOnly = Boolean(document.getElementById('rename-opt-vps-only')?.checked);
      return {
        mode: 'normalize',
        library_sort: librarySort,
        vps_only: vpsOnly,
        stems: renameModalCtx.stems,
        rename_table_media: renameTableMedia,
        rename_popper_media: renamePopperMedia,
        update_info: updateInfo,
        title_sort_style: librarySort ? 'library' : 'strict',
      };
    }
    return {
      mode: 'bulk',
      style,
      stems: renameModalCtx.stems,
      rename_table_media: renameTableMedia,
      rename_popper_media: renamePopperMedia,
      update_info: updateInfo,
      title_sort_style: style === 'library' ? 'library' : 'strict',
    };
  }

  function updateRenameSelectionUi() {
    const applyBtn = document.getElementById('btn-rename-apply');
    if (renameModalCtx.mode === 'single') {
      const actionable = Number(renameModalCtx.lastPlan?.summary?.actionable || 0);
      if (applyBtn) {
        applyBtn.textContent = 'Apply Rename';
        applyBtn.disabled = actionable <= 0;
      }
      return;
    }
    const items = Array.isArray(renameModalCtx.lastPlan?.items) ? renameModalCtx.lastPlan.items : [];
    const readyItems = items.filter((it) => String(it.status || '') === 'ready' && it.old_folder);
    const checkedCount = readyItems.filter((it) => renameModalCtx.checkedOld.has(it.old_folder)).length;
    if (applyBtn) {
      applyBtn.textContent = `Apply Rename (${checkedCount})`;
      applyBtn.disabled = checkedCount === 0;
    }
    const cntEl = document.getElementById('rename-sel-count');
    if (cntEl) cntEl.textContent = `${checkedCount} of ${readyItems.length} ready selected`;
    const toggleBtn = document.getElementById('btn-rename-sel-toggle');
    if (toggleBtn) {
      const allChecked = readyItems.length > 0 && checkedCount === readyItems.length;
      toggleBtn.textContent = allChecked ? 'Select None' : 'Select All';
    }
  }

  function renderRenamePreview(plan) {
    const box = document.getElementById('rename-preview-box');
    if (!box) return;
    const p = plan || {};
    const sum = p.summary || {};
    const items = Array.isArray(p.items) ? p.items : [];
    const warns = Array.isArray(p.warnings) ? p.warnings : [];
    const conflicts = Number(sum.conflicts || 0);
    const isBulkLike = renameModalCtx.mode !== 'single';

    const badgesHtml = `
      <div class="row" style="gap:6px; flex-wrap:wrap; margin-bottom:8px;">
        <span class="badge ${sum.dir_renames ? 'b-popper' : 'b-empty'}">Dirs: ${Number(sum.dir_renames || 0)}</span>
        <span class="badge ${sum.table_media_renames ? 'b-popper' : 'b-empty'}">Table Media: ${Number(sum.table_media_renames || 0)}</span>
        <span class="badge ${sum.popper_media_renames ? 'b-popper' : 'b-empty'}">Popper Media: ${Number(sum.popper_media_renames || 0)}</span>
        <span class="badge ${sum.info_updates ? 'b-popper' : 'b-empty'}">.info: ${Number(sum.info_updates || 0)}</span>
        <span class="badge ${sum.popper_db_updates ? 'b-popper' : 'b-empty'}">Popper DB: ${Number(sum.popper_db_updates || 0)}</span>
        <span class="badge ${conflicts > 0 ? 'b-warn' : 'b-empty'}">Conflicts: ${conflicts}</span>
      </div>
    `;

    const warnsHtml = warns.length
      ? `<div class="insp-alert" style="margin-bottom:8px;"><strong>Warnings:</strong><ul>${warns.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>`
      : '';

    const rank = (st) => (st === 'conflict' ? 0 : (st === 'ready' ? 1 : 2));
    const ordered = [...items].sort((a, b) => rank(a.status) - rank(b.status));
    const readyItems = ordered.filter((it) => String(it.status || '') === 'ready' && it.old_folder);

    renameModalCtx.checkedOld = new Set();
    renameModalCtx.editedTargets = {};
    if (isBulkLike) {
      readyItems.forEach((it) => {
        renameModalCtx.checkedOld.add(it.old_folder);
        renameModalCtx.editedTargets[it.old_folder] = String(it.new_folder || '');
      });
    }

    const selBarHtml = (isBulkLike && readyItems.length > 1)
      ? `<div class="modal-asset-bar" style="margin:4px 0 6px;">
           <span id="rename-sel-count" class="muted" style="font-size:12px;">${readyItems.length} of ${readyItems.length} ready selected</span>
           <button id="btn-rename-sel-toggle" type="button" class="btn-sm">Select None</button>
         </div>`
      : '';

    const itemsHtml = ordered.length
      ? `<div class="modal-asset-list" style="max-height:none;">${ordered.map((it) => {
          const st = String(it.status || 'unchanged');
          const oldFolder = String(it.old_folder || '');
          const newFolder = String(it.new_folder || '');
          const stBadge = st === 'ready'
            ? '<span class="badge b-ok">Ready</span>'
            : (st === 'conflict' ? '<span class="badge b-warn">Conflict</span>' : '<span class="badge b-empty">Unchanged</span>');
          const src = String(it.source || '').toLowerCase();
          const srcBadge = src === 'vps'
            ? '<span class="badge b-ok">VPS-DB</span>'
            : (src === 'info'
              ? '<span class="badge b-empty">.info</span>'
              : (src === 'popper' ? '<span class="badge b-popper">Popper</span>' : ''));
          const variantBadge = it.auto_variant
            ? '<span class="badge b-warn">auto [Variant]</span>'
            : '';
          const badgeCluster = [stBadge, srcBadge, variantBadge].filter(Boolean).join(' ');
          const openAttr = (!isBulkLike || st === 'conflict' || (ordered.length <= 3 && st === 'ready')) ? ' open' : '';
          const titleChange = (Array.isArray(it.info_title_change) && it.info_title_change.length >= 2)
            ? `<li><span class="act act-update">INFO</span> Title: <code>${esc(it.info_title_change[0] || '')}</code> &rarr; <code>${esc(it.info_title_change[1] || '')}</code></li>`
            : '';
          const infoRename = (Array.isArray(it.info_rename) && it.info_rename.length >= 2)
            ? `<li><span class="act act-move">RENAME</span> <code>${esc(it.info_rename[0] || '')}</code> &rarr; <code>${esc(it.info_rename[1] || '')}</code></li>`
            : '';
          const dirLine = it.dir_rename
            ? `<li><span class="act act-move">DIR</span> <code>${esc(oldFolder)}</code> &rarr; <code>${esc(newFolder)}</code></li>`
            : '';
          const tmList = Array.isArray(it.table_media_renames) ? it.table_media_renames : [];
          const tmLines = tmList.map((pair) => {
            const o = Array.isArray(pair) ? pair[0] : (pair.old || '');
            const n = Array.isArray(pair) ? pair[1] : (pair.new || '');
            return `<li><span class="act act-move">MEDIA</span> <code>${esc(o)}</code> &rarr; <code>${esc(n)}</code></li>`;
          }).join('');
          const nixLines = (Array.isArray(it.nix_updates) ? it.nix_updates : []).map((nx) =>
            `<li><span class="act act-update">NIX</span> <code>${esc(typeof nx === 'string' ? nx : JSON.stringify(nx))}</code></li>`
          ).join('');
          const pmList = Array.isArray(it.popper_media_renames) ? it.popper_media_renames : [];
          const pmLines = pmList.map((pair) => {
            const o = Array.isArray(pair) ? pair[0] : (pair.old || '');
            const n = Array.isArray(pair) ? pair[1] : (pair.new || '');
            return `<li><span class="act act-move">POPMEDIA</span> <code>${esc(o)}</code> &rarr; <code>${esc(n)}</code></li>`;
          }).join('');
          const dbList = Array.isArray(it.popper_db_updates) ? it.popper_db_updates : [];
          const dbLines = dbList.map((dbu) =>
            `<li><span class="act act-update">POPDB</span> <code>${esc(typeof dbu === 'string' ? dbu : JSON.stringify(dbu))}</code></li>`
          ).join('');
          const warnLine = it.warning
            ? `<li style="color:var(--warn);"><strong>WARN:</strong> ${esc(it.warning)}</li>`
            : '';
          const vpxNote = it.vpx_name
            ? `<div class="muted" style="font-size:11.5px; margin:3px 0 2px;">Untouched <code>.vpx</code>: <code>${esc(it.vpx_name)}</code></div>`
            : '';

          if (isBulkLike && st === 'ready') {
            const mediaCnt = tmList.length + pmList.length;
            const detailParts = [];
            if (it.vpx_name) detailParts.push(`.vpx: ${esc(it.vpx_name)}`);
            if (mediaCnt > 0) detailParts.push(`${mediaCnt} media rename(s)`);
            if (Array.isArray(it.info_title_change) && it.info_title_change.length >= 2) detailParts.push('.info title');
            if (dbList.length > 0) detailParts.push(`${dbList.length} Popper DB`);
            const detailSummary = detailParts.length ? detailParts.join(' &middot; ') : 'Details';
            return `
              <div class="modal-asset-item">
                <div class="row" style="gap:6px; align-items:center; flex-wrap:wrap;">
                  <input type="checkbox" class="rename-row-chk" data-old="${esc(oldFolder)}" checked style="accent-color:var(--accent); cursor:pointer;">
                  ${badgeCluster}
                  <code>${esc(oldFolder)}</code> &rarr;
                  <input type="text" class="rename-row-target" data-old="${esc(oldFolder)}" value="${esc(newFolder)}" autocomplete="off" spellcheck="false" style="width:auto; min-width:210px; flex:1 1 230px; padding:3px 7px; font-size:12px;">
                </div>
                <details style="margin-top:4px;"${openAttr}>
                  <summary class="muted" style="font-size:11.5px; cursor:pointer; user-select:none;">${detailSummary}</summary>
                  ${vpxNote}
                  <ul class="xfer-list">${warnLine}${dirLine}${infoRename}${titleChange}${tmLines}${nixLines}${pmLines}${dbLines}</ul>
                </details>
              </div>
            `;
          }

          const headerTxt = newFolder && newFolder !== oldFolder
            ? `<strong>${esc(oldFolder)}</strong> &rarr; <strong>${esc(newFolder)}</strong>`
            : `<strong>${esc(oldFolder)}</strong>`;
          return `
            <details class="modal-asset-item"${openAttr}>
              <summary>${badgeCluster} ${headerTxt}${it.vpx_name ? ` <span class="muted" style="font-size:11.5px;">(.vpx: ${esc(it.vpx_name)})</span>` : ''}</summary>
              ${vpxNote}
              <ul class="xfer-list">${warnLine}${dirLine}${infoRename}${titleChange}${tmLines}${nixLines}${pmLines}${dbLines}</ul>
            </details>
          `;
        }).join('')}</div>`
      : '<div class="muted">No tables matched the rename criteria.</div>';

    box.innerHTML = `${badgesHtml}${warnsHtml}${selBarHtml}${itemsHtml}`;

    if (isBulkLike) {
      box.querySelectorAll('.rename-row-chk').forEach((chk) => {
        chk.addEventListener('change', () => {
          const oldF = chk.dataset.old || '';
          if (!oldF) return;
          if (chk.checked) renameModalCtx.checkedOld.add(oldF);
          else renameModalCtx.checkedOld.delete(oldF);
          updateRenameSelectionUi();
        });
      });
      box.querySelectorAll('.rename-row-target').forEach((inp) => {
        inp.addEventListener('input', () => {
          const oldF = inp.dataset.old || '';
          if (oldF) renameModalCtx.editedTargets[oldF] = inp.value;
        });
      });
      document.getElementById('btn-rename-sel-toggle')?.addEventListener('click', () => {
        const allChecked = readyItems.length > 0 && readyItems.every((it) => renameModalCtx.checkedOld.has(it.old_folder));
        if (allChecked) {
          renameModalCtx.checkedOld.clear();
        } else {
          readyItems.forEach((it) => renameModalCtx.checkedOld.add(it.old_folder));
        }
        box.querySelectorAll('.rename-row-chk').forEach((chk) => {
          chk.checked = !allChecked;
        });
        updateRenameSelectionUi();
      });
    }

    updateRenameSelectionUi();
  }

  async function previewTableRename() {
    const box = document.getElementById('rename-preview-box');
    const applyBtn = document.getElementById('btn-rename-apply');
    const payload = buildRenamePayload();
    renameModalCtx.lastPlan = null;
    renameModalCtx.checkedOld = new Set();
    renameModalCtx.editedTargets = {};
    if (applyBtn) applyBtn.disabled = true;
    if (payload.mode === 'single' && !payload.new_folder) {
      if (box) box.innerHTML = '<div style="color:var(--warn);">Enter a non-empty destination folder name.</div>';
      return;
    }
    const seq = ++renameModalCtx.previewSeq;
    if (box) box.innerHTML = '<div class="muted">Building dry-run rename preview&hellip;</div>';
    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/rename/preview', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (seq !== renameModalCtx.previewSeq) return;
      const plan = res.plan || res;
      renameModalCtx.lastPlan = plan;
      renderRenamePreview(plan);
    } catch (err) {
      if (seq !== renameModalCtx.previewSeq) return;
      if (box) box.innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
    }
  }

  function openTableRenameModal(mode, opts) {
    const o = opts || {};
    renameModalCtx.mode = mode === 'bulk' ? 'bulk' : 'single';
    renameModalCtx.lastPlan = null;
    renameModalCtx.previewSeq += 1;
    renameModalCtx.checkedOld = new Set();
    renameModalCtx.editedTargets = {};

    const modal = document.getElementById('table-rename-modal');
    const titleEl = document.getElementById('rename-modal-title');
    const subEl = document.getElementById('rename-modal-sub');
    const singleWrap = document.getElementById('rename-single-wrap');
    const bulkWrap = document.getElementById('rename-bulk-wrap');
    const folderInp = document.getElementById('rename-folder-input');
    const chipsWrap = document.getElementById('rename-suggest-chips');
    const bulkSel = document.getElementById('rename-bulk-style');
    const box = document.getElementById('rename-preview-box');
    const applyBtn = document.getElementById('btn-rename-apply');

    ['rename-opt-table-media', 'rename-opt-popper', 'rename-opt-info', 'rename-opt-vps-only'].forEach((id) => {
      const cb = document.getElementById(id);
      if (cb) cb.checked = true;
    });
    const normLibCb = document.getElementById('rename-opt-norm-library');
    if (normLibCb) normLibCb.checked = Boolean(collectOptions().library_sort_tables);
    if (applyBtn) {
      applyBtn.disabled = true;
      applyBtn.textContent = 'Apply Rename';
    }

    if (renameModalCtx.mode === 'single') {
      const tbl = o.tbl || {};
      const stem = tbl.folder_name || tbl.stem || '';
      const vpxName = tbl.vpx_name || (stem ? `${stem}.vpx` : '');
      renameModalCtx.oldFolder = stem;
      renameModalCtx.vpxName = vpxName;
      renameModalCtx.stems = stem ? [stem] : [];
      renameModalCtx.singleStyle = collectOptions().library_sort_tables ? 'library' : getTitleSortStyle();

      if (titleEl) titleEl.textContent = `Rename Folder \u2014 "${stem}"`;
      if (subEl) subEl.textContent = `Updates folder, table medias/, Popper POPMedia & DB paths, and .info Title. Original .vpx filename (${vpxName}) stays unchanged.`;
      if (singleWrap) singleWrap.style.display = '';
      if (bulkWrap) bulkWrap.style.display = 'none';
      if (folderInp) folderInp.value = stem;

      if (chipsWrap) {
        const libSug = jsFormatLibrary(stem);
        const strictSug = jsFormatStrict(stem);
        const normSug = jsBuildNormalizeFolderSuggestion(tbl, stem);
        const suggestions = [
          { label: `Library Sort: ${libSug}`, val: libSug, style: 'library' },
          { label: `Strict A-Z: ${strictSug}`, val: strictSug, style: 'strict' },
        ];
        if (normSug) {
          suggestions.push({
            label: `Normalize: ${normSug}`,
            val: normSug,
            style: collectOptions().library_sort_tables ? 'library' : 'strict',
          });
        }
        chipsWrap.innerHTML = '';
        suggestions.forEach((chip) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'inst-rom-alias-chip';
          btn.textContent = chip.label;
          btn.addEventListener('click', () => {
            if (folderInp) folderInp.value = chip.val;
            renameModalCtx.singleStyle = chip.style;
            previewTableRename();
          });
          chipsWrap.appendChild(btn);
        });
      }
      if (box) box.innerHTML = '<div class="muted">Enter a new folder name or click a suggestion chip above, then click <strong>Preview Changes</strong>.</div>';
      modal?.classList.add('open');
      if (folderInp) {
        folderInp.focus();
        folderInp.select();
      }
    } else {
      const stems = Array.isArray(o.stems) ? o.stems : [];
      const style = (o.style === 'strict' || o.style === 'normalize') ? o.style : 'library';
      renameModalCtx.oldFolder = '';
      renameModalCtx.vpxName = '';
      renameModalCtx.stems = stems;
      if (titleEl) titleEl.textContent = `Bulk Rename / Normalize Tables (${stems.length})`;
      if (subEl) subEl.textContent = 'Renames folders, table medias/, Popper POPMedia & DB paths, and .info titles. Original .vpx filenames stay unchanged.';
      if (singleWrap) singleWrap.style.display = 'none';
      if (bulkWrap) bulkWrap.style.display = '';
      if (bulkSel) bulkSel.value = style;
      syncRenameNormalizeOpts();
      modal?.classList.add('open');
      previewTableRename();
    }
  }

  document.getElementById('btn-rename-preview')?.addEventListener('click', previewTableRename);
  document.getElementById('btn-rename-cancel')?.addEventListener('click', () => {
    document.getElementById('table-rename-modal')?.classList.remove('open');
  });
  document.getElementById('table-rename-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'table-rename-modal') {
      ev.target.classList.remove('open');
    }
  });
  document.getElementById('rename-folder-input')?.addEventListener('input', (ev) => {
    renameModalCtx.lastPlan = null;
    renameModalCtx.singleStyle = inferSingleRenameTitleStyle(renameModalCtx.oldFolder, (ev.target.value || '').trim());
    const applyBtn = document.getElementById('btn-rename-apply');
    if (applyBtn) applyBtn.disabled = true;
  });
  document.getElementById('rename-folder-input')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      previewTableRename();
    }
  });
  ['rename-bulk-style', 'rename-opt-vps-only', 'rename-opt-norm-library', 'rename-opt-table-media', 'rename-opt-popper', 'rename-opt-info'].forEach((id) => {
    document.getElementById(id)?.addEventListener('change', () => {
      if (id === 'rename-bulk-style') syncRenameNormalizeOpts();
      if (renameModalCtx.mode === 'bulk' || renameModalCtx.lastPlan) {
        previewTableRename();
      }
    });
  });
  document.getElementById('btn-rename-apply')?.addEventListener('click', async () => {
    const applyBtn = document.getElementById('btn-rename-apply');
    if (!applyBtn) return;
    const payload = buildRenamePayload();
    if (renameModalCtx.mode !== 'single') {
      const items = Array.isArray(renameModalCtx.lastPlan?.items) ? renameModalCtx.lastPlan.items : [];
      const inputMap = {};
      document.querySelectorAll('#rename-preview-box .rename-row-target').forEach((inp) => {
        const k = inp.dataset.old || '';
        if (k) inputMap[k] = (inp.value || '').trim();
      });
      const renames = [];
      for (const it of items) {
        if (!it || String(it.status || '') !== 'ready' || !it.old_folder) continue;
        if (!renameModalCtx.checkedOld.has(it.old_folder)) continue;
        const target = (it.old_folder in inputMap)
          ? inputMap[it.old_folder]
          : String(renameModalCtx.editedTargets[it.old_folder] ?? it.new_folder ?? '').trim();
        if (!target) {
          showBanner(`Target folder name cannot be empty for "${it.old_folder}".`, 'warn');
          return;
        }
        renames.push({ old_folder: it.old_folder, new_folder: target });
      }
      if (!renames.length) {
        showBanner('Select at least one table to rename.', 'warn');
        return;
      }
      payload.renames = renames;
    }
    applyBtn.disabled = true;
    applyBtn.textContent = 'Renaming\u2026';
    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/rename/execute', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const r = res.result || res;
      if (renameModalCtx.mode === 'single' && payload.new_folder) {
        if (m109Selected.has(payload.old_folder)) {
          m109Selected.delete(payload.old_folder);
          m109Selected.add(payload.new_folder);
        }
        m109ActiveStem = payload.new_folder;
      }
      document.getElementById('table-rename-modal')?.classList.remove('open');
      if (res.scan) {
        renderM109Table(res.scan);
      } else if (m109Tables.length > 0) {
        runM109Scan().catch(() => {});
      }
      const failed = Number(r.failed_count || 0);
      const summaryMsg =
        `Rename complete: ${Number(r.renamed_dirs || 0)} folder(s), ` +
        `${Number(r.renamed_table_media || 0)} table media, ` +
        `${Number(r.renamed_popper_media || 0)} Popper media, ` +
        `${Number(r.updated_infos || 0)} .info, ` +
        `${Number(r.updated_popper_rows || 0)} Popper DB row(s)` +
        (failed > 0 ? ` (${failed} failed)` : '') +
        (r.backup_path ? ` · backup: ${r.backup_path}` : '') + '.';
      showBanner(summaryMsg, failed > 0 ? 'warn' : 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
      updateRenameSelectionUi();
    }
  });

  // ---- 10.9 Delete Table(s) Modal ----
  const delete109Ctx = {
    stems: [],
    reqSeq: 0,
    lastPreview: null,
    loading: false,
  };

  function getDel109Mode() {
    return document.getElementById('del109-mode-perm')?.checked ? 'permanent' : 'trash';
  }

  function syncDel109UiState() {
    const mode = getDel109Mode();
    const trashRadio = document.getElementById('del109-mode-trash');
    const permRadio = document.getElementById('del109-mode-perm');
    trashRadio?.closest('.mode-card')?.classList.toggle('active', mode === 'trash');
    permRadio?.closest('.mode-card')?.classList.toggle('active', mode === 'permanent');

    const permWrap = document.getElementById('del109-perm-confirm-wrap');
    if (permWrap) permWrap.style.display = mode === 'permanent' ? '' : 'none';

    const goBtn = document.getElementById('btn-del109-go');
    if (!goBtn) return;
    goBtn.textContent = mode === 'permanent' ? 'Permanently Delete' : 'Move to Trash & Remove';

    const pv = delete109Ctx.lastPreview;
    const removePopDb = Boolean(document.getElementById('del109-opt-popper-db')?.checked);
    const tableCount = Number(pv?.summary?.table_count || 0);
    const popRows = Number(pv?.summary?.popper_row_count || 0);
    const popRunning = Array.isArray(pv?.popper_running) ? pv.popper_running : [];
    const popperBlocked = removePopDb && popRunning.length > 0 && popRows > 0;
    const permConfirmed = mode !== 'permanent' || Boolean(document.getElementById('del109-confirm-perm')?.checked);

    goBtn.disabled = Boolean(
      delete109Ctx.loading || !pv || !pv.ok || tableCount === 0 || popperBlocked || !permConfirmed
    );
  }

  function renderDelete109Preview(pv) {
    const box = document.getElementById('del109-preview-box');
    if (!box) return;
    const d = pv || {};
    const sum = d.summary || {};
    const items = Array.isArray(d.items) ? d.items : [];
    const skipped = Array.isArray(d.skipped) ? d.skipped : [];
    const warns = Array.isArray(d.warnings) ? d.warnings : [];
    const popRunning = Array.isArray(d.popper_running) ? d.popper_running : [];
    const removePopDb = Boolean(d.remove_popper_db ?? document.getElementById('del109-opt-popper-db')?.checked);
    const removePopMedia = Boolean(d.remove_popper_media ?? document.getElementById('del109-opt-popper-media')?.checked);
    const popRows = Number(sum.popper_row_count || 0);

    const popperWarnHtml = (removePopDb && popRunning.length > 0 && popRows > 0)
      ? `<div class="del109-alert-err"><strong>PinUP Popper is currently running</strong> (<code>${esc(popRunning.join(', '))}</code>). Close Popper before deleting DB rows, or uncheck &ldquo;Remove from PinUP Popper DB&rdquo;.</div>`
      : '';

    const sharedCnt = Number(sum.shared_popmedia_tables || 0);
    const summaryHtml = `
      <div class="del109-summary-strip">
        <span class="badge b-popper">Tables: ${Number(sum.table_count || 0)}</span>
        <span class="badge b-empty">VPX 10.9 Size: ${esc(sum.total_table_human || fmtBytes(sum.total_table_bytes || 0))}</span>
        <span class="badge ${popRows > 0 ? 'b-warn' : 'b-empty'}">Popper DB Rows: ${popRows}</span>
        <span class="badge ${Number(sum.popmedia_file_count || 0) > 0 ? 'b-popper' : 'b-empty'}">POPMedia: ${Number(sum.popmedia_file_count || 0)} (${esc(sum.popmedia_human || fmtBytes(sum.popmedia_bytes || 0))})</span>
        ${sharedCnt > 0 ? `<span class="badge b-ok">Shared POPMedia Protected: ${sharedCnt}</span>` : ''}
        <span class="badge b-empty">Total: ${esc(sum.total_human || fmtBytes(sum.total_bytes || 0))}</span>
      </div>
    `;

    const warnsHtml = warns.length
      ? `<div class="insp-alert" style="margin-bottom:8px;"><strong>Warnings:</strong><ul>${warns.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>`
      : '';

    const skippedHtml = skipped.length
      ? `<div class="insp-alert" style="margin-bottom:8px;"><strong>Skipped (${skipped.length}):</strong><ul>${skipped.map((s) => `<li><code>${esc(s.stem || '')}</code> &mdash; ${esc(s.reason || 'Skipped')}</li>`).join('')}</ul></div>`
      : '';

    const itemsHtml = items.length
      ? `<div class="modal-asset-list" style="max-height:none;">${items.map((it) => {
          const rows = Array.isArray(it.popper_rows) ? it.popper_rows : [];
          const pmFiles = Array.isArray(it.popmedia_files) ? it.popmedia_files : [];
          const sharedWith = Array.isArray(it.popmedia_shared_with) ? it.popmedia_shared_with : [];
          const itWarns = Array.isArray(it.warnings) ? it.warnings : [];

          let popRowHtml = '<span class="muted">No matched Popper 10.9 DB row</span>';
          if (rows.length > 0) {
            const rowDesc = rows.map((r) => `GameID ${esc(String(r.game_id ?? ''))}: ${esc(r.game_display || r.game_name || r.game_filename || '')}`).join(' &middot; ');
            popRowHtml = removePopDb
              ? `<span class="badge b-warn">Popper DB (${rows.length})</span> <span class="muted">${rowDesc}</span>`
              : `<span class="badge b-empty">Popper DB kept (${rows.length})</span> <span class="muted">${rowDesc}</span>`;
          }

          let mediaHtml = '<span class="muted">No POPMedia files found</span>';
          if (sharedWith.length > 0) {
            mediaHtml = `<span class="badge b-ok del109-shared-badge">POPMedia kept &mdash; shared with ${esc(sharedWith.join(', '))}</span>`;
          } else if (pmFiles.length > 0) {
            const pmSz = it.popmedia_size_bytes ? fmtBytes(it.popmedia_size_bytes) : '0 B';
            const pmTag = removePopMedia
              ? `<span class="badge b-popper">${pmFiles.length} POPMedia (${esc(pmSz)})</span>`
              : `<span class="badge b-empty">POPMedia kept (${pmFiles.length})</span>`;
            const pmSample = pmFiles.slice(0, 12).map((f) => {
              const label = f.folder ? `${f.folder}/${f.name}` : (f.name || f.path || '');
              return `<li><code>${esc(label)}</code>${f.size_bytes ? ` <span class="muted">(${esc(fmtBytes(f.size_bytes))})</span>` : ''}</li>`;
            }).join('');
            const moreLine = pmFiles.length > 12 ? `<li class="muted">&hellip;and ${pmFiles.length - 12} more file(s)</li>` : '';
            mediaHtml = `
              <details style="margin-top:3px;">
                <summary style="cursor:pointer; font-size:11.5px;">${pmTag} <span class="muted">Click to inspect files</span></summary>
                <ul class="xfer-list">${pmSample}${moreLine}</ul>
              </details>
            `;
          }

          const warnList = itWarns.length
            ? `<div style="color:var(--warn); font-size:11.5px; margin-top:3px;">${itWarns.map((w) => `&bull; ${esc(w)}`).join('<br>')}</div>`
            : '';

          return `
            <div class="modal-asset-item">
              <div class="row" style="justify-content:space-between; gap:8px;">
                <span><strong>${esc(it.stem || '')}</strong>${it.vpx_name ? ` <code class="muted">${esc(it.vpx_name)}</code>` : ''}</span>
                <span class="muted" style="font-size:11.5px;">${esc(it.size_human || fmtBytes(it.size_bytes || 0))} &middot; ${Number(it.file_count || 0)} file(s)</span>
              </div>
              <div style="font-size:11.5px; margin-top:4px;">${popRowHtml}</div>
              <div style="font-size:11.5px; margin-top:3px;">${mediaHtml}</div>
              ${warnList}
            </div>
          `;
        }).join('')}</div>`
      : '<div class="muted">No matching 10.9 tables to delete.</div>';

    box.innerHTML = `${popperWarnHtml}${summaryHtml}${warnsHtml}${skippedHtml}${itemsHtml}`;
  }

  async function loadDelete109Preview() {
    const box = document.getElementById('del109-preview-box');
    const mode = getDel109Mode();
    const removePopperDb = Boolean(document.getElementById('del109-opt-popper-db')?.checked);
    const removePopperMedia = Boolean(document.getElementById('del109-opt-popper-media')?.checked);
    const seq = ++delete109Ctx.reqSeq;
    delete109Ctx.loading = true;
    delete109Ctx.lastPreview = null;
    syncDel109UiState();
    if (box) box.innerHTML = '<div class="muted">Computing dry-run preview&hellip;</div>';
    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/delete/preview', {
        method: 'POST',
        body: JSON.stringify({
          stems: delete109Ctx.stems,
          mode,
          remove_popper_db: removePopperDb,
          remove_popper_media: removePopperMedia,
        }),
      });
      if (seq !== delete109Ctx.reqSeq) return;
      delete109Ctx.lastPreview = res;
      delete109Ctx.loading = false;
      renderDelete109Preview(res);
      syncDel109UiState();
    } catch (err) {
      if (seq !== delete109Ctx.reqSeq) return;
      delete109Ctx.loading = false;
      if (box) box.innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
      syncDel109UiState();
    }
  }

  function openDelete109Modal(stems) {
    const list = Array.isArray(stems) ? stems.filter(Boolean) : [];
    if (!list.length) return;
    delete109Ctx.stems = list;
    delete109Ctx.lastPreview = null;

    const titleEl = document.getElementById('del109-title');
    const subEl = document.getElementById('del109-sub');
    if (titleEl) {
      titleEl.textContent = list.length === 1
        ? `Delete 10.9 Table \u2014 "${list[0]}"`
        : `Delete ${list.length} Selected 10.9 Tables`;
    }
    if (subEl) {
      subEl.textContent = list.length === 1
        ? `Removes "${list[0]}" from VPX 10.9 Tables and optionally cleans PinUP Popper DB and unshared POPMedia.`
        : `Targeted: ${list.length} table(s). Inspect the dry-run preview below before confirming.`;
    }

    const trashRadio = document.getElementById('del109-mode-trash');
    const permRadio = document.getElementById('del109-mode-perm');
    const popDbCb = document.getElementById('del109-opt-popper-db');
    const popMediaCb = document.getElementById('del109-opt-popper-media');
    const permConfCb = document.getElementById('del109-confirm-perm');
    if (trashRadio) trashRadio.checked = true;
    if (permRadio) permRadio.checked = false;
    if (popDbCb) popDbCb.checked = true;
    if (popMediaCb) popMediaCb.checked = true;
    if (permConfCb) permConfCb.checked = false;

    syncDel109UiState();
    document.getElementById('delete109-modal')?.classList.add('open');
    loadDelete109Preview();
  }

  ['del109-mode-trash', 'del109-mode-perm'].forEach((id) => {
    document.getElementById(id)?.addEventListener('change', () => {
      const permConf = document.getElementById('del109-confirm-perm');
      if (permConf) permConf.checked = false;
      syncDel109UiState();
      loadDelete109Preview();
    });
  });
  ['del109-opt-popper-db', 'del109-opt-popper-media'].forEach((id) => {
    document.getElementById(id)?.addEventListener('change', loadDelete109Preview);
  });
  document.getElementById('del109-confirm-perm')?.addEventListener('change', syncDel109UiState);
  document.getElementById('btn-del109-refresh')?.addEventListener('click', loadDelete109Preview);
  document.getElementById('btn-del109-cancel')?.addEventListener('click', () => {
    document.getElementById('delete109-modal')?.classList.remove('open');
  });
  document.getElementById('delete109-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'delete109-modal') {
      ev.target.classList.remove('open');
    }
  });
  document.getElementById('btn-del109-go')?.addEventListener('click', async () => {
    const goBtn = document.getElementById('btn-del109-go');
    const mode = getDel109Mode();
    const removePopperDb = Boolean(document.getElementById('del109-opt-popper-db')?.checked);
    const removePopperMedia = Boolean(document.getElementById('del109-opt-popper-media')?.checked);
    const confirmPerm = mode === 'permanent' && Boolean(document.getElementById('del109-confirm-perm')?.checked);
    if (goBtn) {
      goBtn.disabled = true;
      goBtn.textContent = mode === 'permanent' ? 'Deleting\u2026' : 'Moving to Trash\u2026';
    }
    try {
      const res = await api('/api/manage109/delete/execute', {
        method: 'POST',
        body: JSON.stringify({
          stems: delete109Ctx.stems,
          mode,
          remove_popper_db: removePopperDb,
          remove_popper_media: removePopperMedia,
          confirm_permanent: confirmPerm,
        }),
      });
      const deleted = Array.isArray(res.deleted_tables) ? res.deleted_tables : [];
      const failed = Array.isArray(res.failed_tables) ? res.failed_tables : [];
      const errs = Array.isArray(res.errors) ? res.errors : [];
      const warns = Array.isArray(res.warnings) ? res.warnings : [];

      if (deleted.length > 0) {
        const delSet = new Set(deleted);
        m109Tables = m109Tables.filter((t) => !delSet.has(t.stem));
        if (m109LastData && Array.isArray(m109LastData.tables)) {
          m109LastData.tables = m109LastData.tables.filter((t) => !delSet.has(t.stem));
        }
        delSet.forEach((s) => m109Selected.delete(s));
        if (delSet.has(m109ActiveStem)) {
          const vis = m109FilteredTables();
          m109ActiveStem = vis.length ? vis[0].stem : '';
        }
        renderM109FilterPills();
        renderM109Rows();
      }

      if (!res.ok && deleted.length === 0) {
        const msg = errs[0] || (failed[0] && `${failed[0].stem}: ${failed[0].error}`) || 'Delete failed.';
        showBanner(msg, 'err');
        syncDel109UiState();
        return;
      }

      document.getElementById('delete109-modal')?.classList.remove('open');
      const szText = res.total_human || fmtBytes(res.total_bytes || 0);
      const popDbNote = res.popper_rows_removed ? `, ${res.popper_rows_removed} Popper DB row(s) removed` : '';
      const popMediaNote = res.popmedia_removed ? `, ${res.popmedia_removed} POPMedia file(s) removed` : '';
      const backupNote = res.popper_db_backup ? ` · DB backup: ${res.popper_db_backup}` : '';
      const failNote = failed.length ? ` · Failed (${failed.length}): ${failed.map((f) => `${f.stem} (${f.error})`).join(', ')}` : '';
      const warnNote = warns.length ? ` · ${warns[0]}` : '';
      const errNote = errs.length ? ` · ${errs[0]}` : '';
      const baseMsg = mode === 'permanent'
        ? `Permanently deleted ${deleted.length} table(s) (${szText})${popDbNote}${popMediaNote}${backupNote}.`
        : `Moved ${deleted.length} table(s) (${szText}) to trash batch ${res.batch_id || ''}${res.batch_dir ? ` (${res.batch_dir})` : ''}${popDbNote}${popMediaNote}${backupNote}. You can restore deleted tables from Bulk Actions → Trash / Restore Deleted 10.9 Tables.`;
      const tone = (failed.length > 0 || errs.length > 0 || warns.length > 0) ? 'warn' : 'ok';
      showBanner(`${baseMsg}${failNote}${warnNote}${errNote}`, tone);
    } catch (err) {
      showBanner(err.message, 'err');
      syncDel109UiState();
    }
  });

  // ---- Trash / Restore Deleted 10.9 Tables Modal ----
  function renderTrash109List(data) {
    const rootEl = document.getElementById('trash109-root');
    const listEl = document.getElementById('trash109-list');
    if (rootEl && data && data.trash_root) {
      rootEl.textContent = data.trash_root;
    }
    if (!listEl) return;
    const batches = Array.isArray(data?.batches) ? data.batches : [];
    if (!batches.length) {
      listEl.innerHTML = '<div class="muted" style="padding:18px; text-align:center;">Trash is empty &mdash; no deleted 10.9 table batches found.</div>';
      return;
    }

    listEl.innerHTML = batches.map((b) => {
      const tbls = Array.isArray(b.tables) ? b.tables : [];
      const rowsHtml = tbls.map((t) => {
        const pmCount = Number(t.popmedia_count || 0);
        const popCount = Number(t.popper_row_count || 0);
        const metaParts = [
          esc(t.size_human || fmtBytes(t.size_bytes || 0)),
          `${pmCount} POPMedia`,
          `${popCount} Popper row(s)`,
        ];
        let actionHtml = '';
        if (t.restored) {
          actionHtml = '<span class="badge b-ok">Restored</span>';
        } else {
          const canRes = t.can_restore !== false;
          const disAttr = canRes ? '' : ' disabled title="Cannot restore (folder already exists in 10.9 Tables or missing files)"';
          actionHtml = `<button type="button" class="btn-ok btn-sm btn-trash109-restore" data-batch="${esc(b.batch_id || '')}" data-stem="${esc(t.stem || '')}"${disAttr}>Restore</button>`;
        }
        return `
          <div class="trash109-row">
            <div>
              <strong>${esc(t.stem || '')}</strong>
              <span class="muted" style="font-size:11.5px; margin-left:6px;">${metaParts.join(' &middot; ')}</span>
            </div>
            <div>${actionHtml}</div>
          </div>
        `;
      }).join('');

      return `
        <div class="trash109-batch" data-batch-id="${esc(b.batch_id || '')}">
          <div class="trash109-batch-head">
            <div>
              <strong>Batch <code>${esc(b.batch_id || '')}</code></strong>
              ${b.created_at ? `<span class="muted" style="font-size:11.5px; margin-left:6px;">${esc(b.created_at)}</span>` : ''}
            </div>
            <div class="row" style="gap:6px;">
              <button type="button" class="btn-sm btn-danger btn-trash109-purge" data-batch="${esc(b.batch_id || '')}">Empty Batch Permanently</button>
              <button type="button" class="btn-sm btn-trash109-purge-cancel" data-batch="${esc(b.batch_id || '')}" style="display:none;">Cancel</button>
            </div>
          </div>
          ${rowsHtml || '<div class="muted" style="font-size:12px;">Empty batch</div>'}
        </div>
      `;
    }).join('');

    listEl.querySelectorAll('.btn-trash109-restore').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const batchId = btn.dataset.batch || '';
        const stem = btn.dataset.stem || '';
        const restoreDb = Boolean(document.getElementById('trash109-opt-popper-db')?.checked);
        const restoreMedia = Boolean(document.getElementById('trash109-opt-popmedia')?.checked);
        btn.disabled = true;
        btn.textContent = 'Restoring\u2026';
        try {
          const res = await api('/api/manage109/deleted/restore', {
            method: 'POST',
            body: JSON.stringify({
              batch_id: batchId,
              stem,
              restore_popper_db: restoreDb,
              restore_popmedia: restoreMedia,
            }),
          });
          m109ActiveStem = res.stem || stem;
          await loadTrash109List();
          if (m109HasScanned || m109Tables.length > 0 || getSettingPath('dest_tables')) {
            runM109Scan().catch(() => {});
          }
          const warns = Array.isArray(res.warnings) ? res.warnings : [];
          const msg =
            `Restored "${res.stem || stem}" from batch ${res.batch_id || batchId}` +
            ` (${Number(res.popmedia_restored || 0)} POPMedia, ${Number(res.popper_rows_restored || 0)} Popper DB row(s))` +
            (res.popper_db_backup ? ` · DB backup: ${res.popper_db_backup}` : '') +
            (warns.length ? ` · Note: ${warns[0]}` : '') + '.';
          showBanner(msg, warns.length ? 'warn' : 'ok');
        } catch (err) {
          showBanner(err.message, 'err');
          btn.disabled = false;
          btn.textContent = 'Restore';
        }
      });
    });

    listEl.querySelectorAll('.btn-trash109-purge').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const batchId = btn.dataset.batch || '';
        const cancelBtn = btn.parentElement?.querySelector('.btn-trash109-purge-cancel');
        if (btn.dataset.armed !== '1') {
          btn.dataset.armed = '1';
          btn.textContent = 'Confirm Permanent Purge';
          if (cancelBtn) cancelBtn.style.display = '';
          return;
        }
        btn.disabled = true;
        btn.textContent = 'Purging\u2026';
        if (cancelBtn) cancelBtn.style.display = 'none';
        try {
          const res = await api('/api/manage109/deleted/purge', {
            method: 'POST',
            body: JSON.stringify({ batch_id: batchId }),
          });
          showBanner(`Permanently emptied trash batch ${res.batch_id || batchId} (freed ${res.freed_human || fmtBytes(res.freed_bytes || 0)}).`, 'ok');
          await loadTrash109List();
        } catch (err) {
          showBanner(err.message, 'err');
          btn.disabled = false;
          btn.dataset.armed = '0';
          btn.textContent = 'Empty Batch Permanently';
        }
      });
    });

    listEl.querySelectorAll('.btn-trash109-purge-cancel').forEach((cancelBtn) => {
      cancelBtn.addEventListener('click', () => {
        const purgeBtn = cancelBtn.parentElement?.querySelector('.btn-trash109-purge');
        if (purgeBtn) {
          purgeBtn.dataset.armed = '0';
          purgeBtn.textContent = 'Empty Batch Permanently';
        }
        cancelBtn.style.display = 'none';
      });
    });
  }

  async function loadTrash109List() {
    const listEl = document.getElementById('trash109-list');
    if (listEl) listEl.innerHTML = '<div class="muted">Loading deleted batches&hellip;</div>';
    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/deleted');
      renderTrash109List(res);
    } catch (err) {
      if (listEl) listEl.innerHTML = `<div style="color:var(--err);">${esc(err.message)}</div>`;
    }
  }

  function openTrash109Modal() {
    document.getElementById('trash109-modal')?.classList.add('open');
    loadTrash109List();
  }

  document.getElementById('btn-trash109-refresh')?.addEventListener('click', loadTrash109List);
  document.getElementById('btn-trash109-close')?.addEventListener('click', () => {
    document.getElementById('trash109-modal')?.classList.remove('open');
  });
  document.getElementById('trash109-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'trash109-modal') {
      ev.target.classList.remove('open');
    }
  });

  // ---- Basic .info & Popper DB Editor Modal ----
  const infoEditorCtx = {
    stem: '',
    inPopper109: false,
    popperRunning: [],
    loading: false,
    reqSeq: 0,
  };

  function syncInfoEditorSaveBtn() {
    const saveBtn = document.getElementById('btn-ie-save');
    const upPop = Boolean(document.getElementById('ie-update-popper')?.checked);
    const popBlocked = upPop && infoEditorCtx.inPopper109 && infoEditorCtx.popperRunning.length > 0;
    if (saveBtn) {
      saveBtn.disabled = Boolean(infoEditorCtx.loading || popBlocked);
      saveBtn.title = popBlocked
        ? 'Close PinUP Popper before saving to PUPDatabase.db, or uncheck "Also update PinUP Popper DB".'
        : '';
    }
  }

  function ieStrVal(v) {
    if (v === null || v === undefined) return '';
    if (Array.isArray(v)) return v.map((x) => String(x || '').trim()).filter(Boolean).join(', ');
    return String(v);
  }

  function ieNumStrVal(v) {
    if (v === null || v === undefined || v === '' || Number(v) === 0) return '';
    return String(v);
  }

  function populateInfoEditorForm(res) {
    const f = (res && res.fields) || {};
    const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
    setVal('ie-title', ieStrVal(f.title));
    setVal('ie-manufacturer', ieStrVal(f.manufacturer));
    setVal('ie-year', ieNumStrVal(f.year));
    setVal('ie-version', ieStrVal(f.version));
    setVal('ie-rom', ieStrVal(f.rom));
    setVal('ie-type', ieStrVal(f.table_type));
    setVal('ie-theme', ieStrVal(f.theme));
    setVal('ie-authors', ieStrVal(f.authors));
    setVal('ie-designer', ieStrVal(f.designer));
    setVal('ie-players', ieNumStrVal(f.players));
    setVal('ie-ipdb', ieStrVal(f.ipdb_id));
    setVal('ie-vps', ieStrVal(f.vps_id));
    setVal('ie-tags', ieStrVal(f.tags));
    setVal('ie-description', ieStrVal(f.description));

    const chipsWrap = document.getElementById('ie-title-chips');
    if (chipsWrap) {
      chipsWrap.innerHTML = '';
      const ts = (res && res.title_suggestions) || {};
      const opts = [];
      if (ts.library) opts.push({ label: `Library Sort: ${ts.library}`, val: ts.library });
      if (ts.strict) opts.push({ label: `Strict A\u2013Z: ${ts.strict}`, val: ts.strict });
      opts.forEach((chip) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'inst-rom-alias-chip';
        btn.textContent = chip.label;
        btn.addEventListener('click', () => {
          const inp = document.getElementById('ie-title');
          if (inp) inp.value = chip.val;
        });
        chipsWrap.appendChild(btn);
      });
    }

    const statusRow = document.getElementById('ie-status-row');
    if (statusRow) {
      const infoBadge = res.has_info
        ? '<span class="badge b-ok">.info exists (will update)</span>'
        : '<span class="badge b-warn">No .info yet (will create)</span>';
      const popBadge = res.in_popper_109
        ? `<span class="badge b-popper">In Popper 10.9 (GameID ${esc(String(res.popper_game_id ?? ''))}: ${esc(res.popper_game_name || '')})</span>`
        : '<span class="badge b-empty">Not in Popper 10.9</span>';
      const pathHtml = res.info_path ? `<code class="muted" style="font-size:11px;">${esc(res.info_path)}</code>` : '';
      statusRow.innerHTML = `${infoBadge}${popBadge}${pathHtml}`;
    }

    const popRunning = Array.isArray(res.popper_running) ? res.popper_running : [];
    infoEditorCtx.inPopper109 = Boolean(res.in_popper_109);
    infoEditorCtx.popperRunning = popRunning;

    const warnEl = document.getElementById('ie-popper-warn');
    if (warnEl) {
      if (popRunning.length > 0 && res.in_popper_109) {
        warnEl.style.display = '';
        warnEl.innerHTML = `<strong>PinUP Popper is currently running</strong> (<code>${esc(popRunning.join(', '))}</code>). Close Popper before writing to <code>PUPDatabase.db</code>, or uncheck &ldquo;Also update PinUP Popper DB&rdquo; to save <code>.info</code> only.`;
      } else {
        warnEl.style.display = 'none';
        warnEl.textContent = '';
      }
    }

    const upPopCb = document.getElementById('ie-update-popper');
    const upPopHint = document.getElementById('ie-update-popper-hint');
    if (upPopCb) {
      upPopCb.disabled = !res.in_popper_109;
      upPopCb.checked = Boolean(res.in_popper_109);
    }
    if (upPopHint) {
      upPopHint.textContent = res.in_popper_109
        ? `Syncs editable metadata to GameID ${res.popper_game_id ?? ''} (${res.popper_game_name || res.stem || ''}).`
        : 'Unavailable — this table is not registered in PinUP Popper 10.9.';
    }
    syncInfoEditorSaveBtn();
  }

  async function openInfoEditorModal(tbl) {
    if (!tbl || !(tbl.folder_name || tbl.stem)) return;
    const folderStem = tbl.folder_name || tbl.stem;
    infoEditorCtx.stem = folderStem;
    infoEditorCtx.loading = true;
    infoEditorCtx.inPopper109 = false;
    infoEditorCtx.popperRunning = [];
    const seq = ++infoEditorCtx.reqSeq;

    const titleEl = document.getElementById('ie-modal-title');
    const subEl = document.getElementById('ie-modal-sub');
    const statusRow = document.getElementById('ie-status-row');
    const warnEl = document.getElementById('ie-popper-warn');
    if (titleEl) titleEl.textContent = `Edit .info & Popper DB \u2014 "${folderStem}"`;
    if (subEl) subEl.textContent = `Folder: ${folderStem}${tbl.vpx_name ? ` · .vpx: ${tbl.vpx_name}` : ''}`;
    if (statusRow) statusRow.innerHTML = '<span class="muted">Loading .info &amp; Popper DB fields&hellip;</span>';
    if (warnEl) warnEl.style.display = 'none';

    const saveBtn = document.getElementById('btn-ie-save');
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = 'Save Changes';
    }
    document.getElementById('info-editor-modal')?.classList.add('open');

    try {
      if (settingsDirty) await syncSettingsToServer();
      const res = await api('/api/manage109/info/get', {
        method: 'POST',
        body: JSON.stringify({ stem: folderStem }),
      });
      if (seq !== infoEditorCtx.reqSeq) return;
      infoEditorCtx.loading = false;
      if (subEl && (res.folder_name || res.vpx_name)) {
        subEl.textContent = `Folder: ${res.folder_name || tbl.stem}${res.vpx_name ? ` · .vpx: ${res.vpx_name}` : ''}`;
      }
      populateInfoEditorForm(res);
      document.getElementById('ie-title')?.focus();
    } catch (err) {
      if (seq !== infoEditorCtx.reqSeq) return;
      infoEditorCtx.loading = false;
      if (statusRow) statusRow.innerHTML = `<span style="color:var(--err);">${esc(err.message)}</span>`;
      syncInfoEditorSaveBtn();
    }
  }

  document.getElementById('ie-update-popper')?.addEventListener('change', syncInfoEditorSaveBtn);
  document.getElementById('btn-ie-cancel')?.addEventListener('click', () => {
    document.getElementById('info-editor-modal')?.classList.remove('open');
  });
  document.getElementById('info-editor-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'info-editor-modal') {
      ev.target.classList.remove('open');
    }
  });
  document.getElementById('btn-ie-save')?.addEventListener('click', async () => {
    const saveBtn = document.getElementById('btn-ie-save');
    const getVal = (id) => (document.getElementById(id)?.value ?? '').trim();
    const yearRaw = getVal('ie-year');
    const playersRaw = getVal('ie-players');
    const fields = {
      title: getVal('ie-title'),
      manufacturer: getVal('ie-manufacturer'),
      year: yearRaw ? (Number.isFinite(Number(yearRaw)) ? parseInt(yearRaw, 10) : yearRaw) : '',
      table_type: getVal('ie-type'),
      theme: getVal('ie-theme'),
      authors: getVal('ie-authors'),
      designer: getVal('ie-designer'),
      players: playersRaw ? (Number.isFinite(Number(playersRaw)) ? parseInt(playersRaw, 10) : playersRaw) : '',
      version: getVal('ie-version'),
      rom: getVal('ie-rom'),
      ipdb_id: getVal('ie-ipdb'),
      vps_id: getVal('ie-vps'),
      tags: getVal('ie-tags'),
      description: (document.getElementById('ie-description')?.value ?? '').trim(),
    };
    const updatePopper = Boolean(
      infoEditorCtx.inPopper109 && document.getElementById('ie-update-popper')?.checked
    );
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = 'Saving\u2026';
    }
    try {
      const res = await api('/api/manage109/info/save', {
        method: 'POST',
        body: JSON.stringify({
          stem: infoEditorCtx.stem,
          fields,
          update_popper: updatePopper,
        }),
      });
      const savedFields = res.fields || fields;
      const targetStemCf = String(res.stem || infoEditorCtx.stem || '').toLowerCase();
      [m109Tables, m109LastData && m109LastData.tables].forEach((arr) => {
        if (!Array.isArray(arr)) return;
        const t = arr.find(
          (x) =>
            String(x.folder_name || '').toLowerCase() === targetStemCf ||
            String(x.stem || '').toLowerCase() === targetStemCf
        );
        if (t) {
          t.has_info = true;
          t.info_meta = Object.assign({}, t.info_meta || {}, savedFields);
        }
      });
      renderM109Rows();
      document.getElementById('info-editor-modal')?.classList.remove('open');

      const cols = Array.isArray(res.popper_columns_updated) ? res.popper_columns_updated : [];
      const warns = Array.isArray(res.warnings) ? res.warnings : [];
      const popNote = res.popper_updated
        ? ` Updated Popper DB GameID ${res.popper_game_id ?? ''} (${cols.length ? cols.join(', ') : 'no changed columns'})${res.popper_db_backup ? ` · backup: ${res.popper_db_backup}` : ''}.`
        : '';
      const warnNote = warns.length ? ` Note: ${warns[0]}` : '';
      showBanner(`Saved .info for "${res.stem || infoEditorCtx.stem}".${popNote}${warnNote}`, warns.length ? 'warn' : 'ok');
    } catch (err) {
      showBanner(err.message, 'err');
      if (saveBtn) saveBtn.textContent = 'Save Changes';
      syncInfoEditorSaveBtn();
    }
  });

  // ---- Built-in Software Auto-Updater ----
  function normAppVer(v) {
    return String(v || '').trim().replace(/^v/i, '');
  }

  function fmtAppVer(v) {
    const n = normAppVer(v);
    return n ? ('v' + n) : '';
  }

  function fmtUpdateTimestamp(isoStr) {
    const raw = String(isoStr || '').trim();
    if (!raw) return '';
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw;
    return d.toLocaleString();
  }

  function setUpdateModalStatus(msg, kind = 'info') {
    const el = document.getElementById('update-modal-status');
    if (!el) return;
    if (!msg) {
      el.style.display = 'none';
      el.className = 'update-status-box';
      el.textContent = '';
      return;
    }
    el.style.display = '';
    el.className = `update-status-box is-${kind}`;
    el.textContent = msg;
  }

  function renderUpdateModal(status) {
    const st = status || appUpdateStatus || {};
    const badgesEl = document.getElementById('update-modal-badges');
    const metaEl = document.getElementById('update-modal-meta');
    const relTitleEl = document.getElementById('update-modal-release-title');
    const linkEl = document.getElementById('update-modal-link');
    const notesEl = document.getElementById('update-modal-notes');
    const applyBtn = document.getElementById('btn-update-apply');
    const recheckBtn = document.getElementById('btn-update-recheck');
    const closeBtn = document.getElementById('btn-update-close');

    const curVer = fmtAppVer(st.current_version) || 'v?';
    const latestVer = fmtAppVer(st.latest_version);
    const hasUpdate = Boolean(st.update_available && latestVer);

    if (badgesEl) {
      const parts = [`<span class="badge b-empty">Current: ${esc(curVer)}</span>`];
      if (latestVer) {
        parts.push(`<span class="muted">&rarr;</span>`);
        parts.push(`<span class="badge ${hasUpdate ? 'b-ok' : 'b-empty'}">${hasUpdate ? 'Available' : 'Latest'}: ${esc(latestVer)}</span>`);
        parts.push(
          st.is_prerelease
            ? `<span class="badge b-warn">Release Candidate</span>`
            : `<span class="badge b-ok">Stable Release</span>`
        );
      }
      if (st.published_at) {
        parts.push(`<span class="muted" style="font-size:11.5px;">Published ${esc(fmtUpdateTimestamp(st.published_at))}</span>`);
      }
      badgesEl.innerHTML = parts.join('');
    }

    if (metaEl) {
      const lines = [];
      const asset = st.asset && typeof st.asset === 'object' ? st.asset : null;
      if (asset) {
        const sizeTxt = asset.size_human || (asset.size ? fmtBytes(asset.size) : '');
        lines.push(
          `<div><strong>Package:</strong> <code>${esc(asset.name || 'release.zip')}</code>${sizeTxt ? ` (${esc(sizeTxt)})` : ''}</div>`
        );
        if (asset.sha256) {
          lines.push(
            `<div><strong>SHA-256 verification:</strong> <code title="${esc(asset.sha256)}">${esc(String(asset.sha256).slice(0, 16))}&hellip;</code> <span class="badge b-ok">Verified before install</span></div>`
          );
        } else {
          lines.push(`<div><strong>SHA-256 verification:</strong> <span class="muted">Checksum not provided by release</span></div>`);
        }
      } else if (hasUpdate) {
        lines.push(`<div><strong>Package:</strong> <span class="muted">No downloadable scripts bundle ZIP found on this release.</span></div>`);
      } else if (st.checked) {
        lines.push(`<div><strong>Status:</strong> You are running the latest release for the selected channel.</div>`);
      } else {
        lines.push(`<div><strong>Status:</strong> Update status has not been checked yet.</div>`);
      }

      lines.push(
        `<div class="muted" style="margin-top:6px;">Your local <code>python/</code>, <code>tools/ffmpeg.exe</code>, <code>tools/7z.exe</code>, <code>migrate_vpx109.ini</code>, <code>migration_state.json</code>, and <code>vni.key</code> are preserved untouched. Previous scripts are backed up to <code>_update_backup/</code>.</div>`
      );

      if (st.is_git_checkout) {
        lines.push(
          `<div class="update-git-notice">Git repository checkout detected &mdash; run <code>git pull</code> to update instead of an in-place ZIP install.</div>`
        );
      } else if (hasUpdate && !st.can_self_update) {
        lines.push(
          `<div class="update-warn-notice">Automatic in-place ZIP install is unavailable for this release. Use the GitHub release link below to update manually.</div>`
        );
      }

      metaEl.innerHTML = lines.join('');
    }

    if (relTitleEl) {
      relTitleEl.textContent = st.release_name ? `Release Notes — ${st.release_name}` : 'Release Notes';
    }
    if (linkEl) {
      if (st.release_url) {
        linkEl.href = st.release_url;
        linkEl.style.display = '';
      } else {
        linkEl.href = '#';
        linkEl.style.display = 'none';
      }
    }
    if (notesEl) {
      const notes = String(st.release_notes || '').replace(/\r\n/g, '\n').trim();
      if (notes) {
        notesEl.innerHTML = esc(notes);
      } else {
        notesEl.innerHTML = `<span class="muted">${st.checked ? 'No release notes provided.' : 'Click Re-check to fetch the latest release notes from GitHub.'}</span>`;
      }
    }

    if (applyBtn) {
      applyBtn.disabled = updateModalBusy || !Boolean(st.can_self_update);
    }
    if (recheckBtn) recheckBtn.disabled = updateModalBusy;
    if (closeBtn) closeBtn.disabled = updateModalBusy;
  }

  function renderUpdateUI(status, opts = {}) {
    const st = status || appUpdateStatus || {};
    const silent = ('silent' in opts) ? Boolean(opts.silent) : lastUpdateCheckSilent;
    const isChecking = Boolean(opts.checking);

    const pillBtn = document.getElementById('btn-update-badge');
    const curBadge = document.getElementById('settings-update-current');
    const statusBadge = document.getElementById('settings-update-status');
    const openModalBtn = document.getElementById('btn-open-update-modal');
    const checkBtn = document.getElementById('btn-check-updates');
    const hintEl = document.getElementById('settings-update-hint');

    const curVer = fmtAppVer(st.current_version);
    const latestVer = fmtAppVer(st.latest_version);
    const hasUpdate = Boolean(st.update_available && latestVer);

    if (curBadge && curVer) {
      curBadge.textContent = curVer;
    }

    if (pillBtn) {
      if (hasUpdate) {
        pillBtn.style.display = '';
        pillBtn.textContent = `\u2191 Update: ${latestVer}`;
        pillBtn.title = `New version ${latestVer} available \u2014 click to review & install`;
      } else {
        pillBtn.style.display = 'none';
      }
    }

    if (openModalBtn) {
      openModalBtn.style.display = hasUpdate ? '' : 'none';
    }

    if (checkBtn) {
      checkBtn.disabled = isChecking || updateModalBusy;
      checkBtn.textContent = isChecking ? 'Checking\u2026' : 'Check for Updates';
    }

    if (statusBadge) {
      if (isChecking) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Checking\u2026';
      } else if (hasUpdate) {
        statusBadge.className = 'badge b-ok';
        statusBadge.textContent = `Update available: ${latestVer}`;
      } else if (st.error && !silent) {
        statusBadge.className = 'badge b-warn';
        statusBadge.textContent = 'Check failed';
      } else if (st.checked) {
        statusBadge.className = 'badge b-ok';
        statusBadge.textContent = st.is_git_checkout ? 'Up to date (Git)' : 'Up to date';
      } else if (st.is_git_checkout) {
        statusBadge.className = 'badge b-warn';
        statusBadge.textContent = 'Git checkout';
      } else {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Not checked';
      }
    }

    if (hintEl) {
      hintEl.classList.remove('is-err');
      if (isChecking) {
        hintEl.textContent = 'Checking GitHub Releases for updates\u2026';
      } else if (st.error && !silent) {
        hintEl.classList.add('is-err');
        hintEl.textContent = `Update check failed: ${st.error}`;
      } else {
        const parts = [];
        const includePre = ('include_prereleases' in st)
          ? Boolean(st.include_prereleases)
          : (('stable_only' in st)
              ? !Boolean(st.stable_only)
              : Boolean((document.getElementById('opt-update_include_prereleases') || {}).checked));
        parts.push(includePre ? 'Channel: Including Release Candidates' : 'Channel: Stable releases only');
        if (st.checked && latestVer) {
          parts.push(`Latest (${st.is_prerelease ? 'RC / pre-release' : 'stable'}): ${latestVer}`);
        }
        if (st.checked_at) {
          parts.push(`Last checked ${fmtUpdateTimestamp(st.checked_at)}`);
        }
        if (st.is_git_checkout) {
          parts.push("Git repository checkout detected \u2014 run 'git pull' to update.");
        }
        hintEl.textContent = parts.length
          ? parts.join(' \u00b7 ')
          : 'Checks GitHub Releases for lightweight script-only updates (preserves Python runtime, tools, config, and keys).';
      }
    }

    const modalEl = document.getElementById('update-modal');
    if (modalEl && modalEl.classList.contains('open') && !updateModalBusy) {
      renderUpdateModal(st);
    }
  }

  async function loadUpdateStatus(opts = {}) {
    const silent = opts.silent !== false;
    try {
      const st = await api('/api/updates/status');
      appUpdateStatus = st;
      const savedOpts = (appState && appState.options) || {};
      if (!('update_include_prereleases' in savedOpts)) {
        const el = document.getElementById('opt-update_include_prereleases');
        if (el) {
          if ('include_prereleases' in st) {
            el.checked = Boolean(st.include_prereleases);
          } else if ('stable_only' in st) {
            el.checked = !Boolean(st.stable_only);
          }
        }
      }
      if (!('check_updates_on_startup' in savedOpts) && 'check_updates_on_startup' in st) {
        const el = document.getElementById('opt-check_updates_on_startup');
        if (el) el.checked = Boolean(st.check_updates_on_startup);
      }
      renderUpdateUI(st, { silent });
      return st;
    } catch (_err) {
      if (!silent) {
        renderUpdateUI(appUpdateStatus, { silent: false });
      }
      return null;
    }
  }

  async function checkForAppUpdates(opts = {}) {
    const force = Boolean(opts.force);
    const silent = Boolean(opts.silent);
    const seq = ++updateCheckSeq;
    lastUpdateCheckSilent = silent;

    const includePreEl = document.getElementById('opt-update_include_prereleases');
    const includePrereleases = includePreEl ? Boolean(includePreEl.checked) : null;

    renderUpdateUI(appUpdateStatus, { checking: true, silent });
    const recheckBtn = document.getElementById('btn-update-recheck');
    if (recheckBtn) recheckBtn.disabled = true;
    const modalEl = document.getElementById('update-modal');
    const modalOpen = Boolean(modalEl && modalEl.classList.contains('open'));
    if (!silent && modalOpen && !updateModalBusy) {
      setUpdateModalStatus('Checking GitHub Releases for updates\u2026', 'info');
    }

    try {
      const res = await api('/api/updates/check', {
        method: 'POST',
        body: JSON.stringify({ include_prereleases: includePrereleases, force }),
      });
      if (seq !== updateCheckSeq) return res;
      appUpdateStatus = res;
      renderUpdateUI(res, { checking: false, silent });
      if (!silent) {
        if (res && res.ok === false && res.error) {
          if (modalOpen && !updateModalBusy) {
            setUpdateModalStatus(`Update check failed: ${res.error}`, 'err');
          }
          showBanner(`Update check failed: ${res.error}`, 'warn');
        } else if (modalOpen && !updateModalBusy) {
          if (res && res.update_available) {
            setUpdateModalStatus('', 'info');
          } else {
            setUpdateModalStatus('You are already running the latest version.', 'ok');
          }
        }
      }
      return res;
    } catch (err) {
      if (seq !== updateCheckSeq) return null;
      const prev = appUpdateStatus || {};
      const errStatus = Object.assign({}, prev, { ok: false, error: err.message });
      if (!silent) {
        appUpdateStatus = errStatus;
        renderUpdateUI(errStatus, { checking: false, silent: false });
        if (modalOpen && !updateModalBusy) {
          setUpdateModalStatus(`Update check failed: ${err.message}`, 'err');
        }
        showBanner(`Update check failed: ${err.message}`, 'err');
      } else {
        renderUpdateUI(prev, { checking: false, silent: true });
      }
      return null;
    } finally {
      if (seq === updateCheckSeq) {
        const reBtn = document.getElementById('btn-update-recheck');
        if (reBtn) reBtn.disabled = updateModalBusy;
      }
    }
  }

  function openUpdateModal() {
    const modal = document.getElementById('update-modal');
    if (!modal) return;
    if (!updateModalBusy) setUpdateModalStatus('', 'info');
    renderUpdateModal(appUpdateStatus);
    modal.classList.add('open');
    if (!appUpdateStatus) {
      loadUpdateStatus({ silent: true }).then((st) => {
        if (st && modal.classList.contains('open') && !updateModalBusy) {
          renderUpdateModal(st);
        }
      }).catch(() => {});
    }
  }

  function closeUpdateModal() {
    if (updateModalBusy) return;
    document.getElementById('update-modal')?.classList.remove('open');
  }

  async function pollForRestartedServer(oldVer, newVer) {
    const maxAttempts = 25; // ~30s at 1.2s interval
    let sawDisconnect = false;
    let okCount = 0;
    const normOld = normAppVer(oldVer);
    const normNew = normAppVer(newVer);

    for (let i = 0; i < maxAttempts; i++) {
      await new Promise(resolve => setTimeout(resolve, 1200));
      try {
        const resp = await fetch('/api/state', { cache: 'no-store' });
        if (resp.status === 401) {
          // Restarted LAN server requires fresh PIN login (preserves same URL/port/PIN).
          window.location.reload();
          return;
        }
        if (!resp.ok) {
          sawDisconnect = true;
          continue;
        }
        const st = await resp.json().catch(() => null);
        okCount += 1;
        const srvVer = normAppVer(st && (st.version || st.app_version || ''));
        if (srvVer) {
          if (srvVer === normNew && (normNew !== normOld || sawDisconnect)) {
            window.location.reload();
            return;
          }
        } else if (sawDisconnect || okCount >= 3) {
          window.location.reload();
          return;
        }
      } catch (_e) {
        sawDisconnect = true;
      }
    }

    updateModalBusy = false;
    const closeBtn = document.getElementById('btn-update-close');
    const recheckBtn = document.getElementById('btn-update-recheck');
    if (closeBtn) closeBtn.disabled = false;
    if (recheckBtn) recheckBtn.disabled = false;
    setUpdateModalStatus(
      `Updated to ${fmtAppVer(newVer)}, but automatic reconnect timed out. Please refresh the page or check run_migrator_ui.bat.`,
      'err'
    );
  }

  async function applyAppUpdate() {
    if (updateModalBusy) return;
    updateModalBusy = true;
    const applyBtn = document.getElementById('btn-update-apply');
    const recheckBtn = document.getElementById('btn-update-recheck');
    const closeBtn = document.getElementById('btn-update-close');
    if (applyBtn) applyBtn.disabled = true;
    if (recheckBtn) recheckBtn.disabled = true;
    if (closeBtn) closeBtn.disabled = true;

    setUpdateModalStatus('Downloading, verifying SHA-256, and installing update\u2026', 'info');

    const includePreEl = document.getElementById('opt-update_include_prereleases');
    const includePrereleases = includePreEl ? Boolean(includePreEl.checked) : null;

    try {
      const res = await api('/api/updates/apply', {
        method: 'POST',
        body: JSON.stringify({ include_prereleases: includePrereleases, restart: true }),
      });
      const newVer = fmtAppVer(res.new_version) || 'latest';
      if (res && res.restarting) {
        setUpdateModalStatus(
          `Updated to ${newVer}! Restarting server and reloading automatically\u2026`,
          'ok'
        );
        await pollForRestartedServer(res.old_version || '', res.new_version || '');
      } else {
        updateModalBusy = false;
        if (closeBtn) closeBtn.disabled = false;
        if (recheckBtn) recheckBtn.disabled = false;
        setUpdateModalStatus(
          `Updated to ${newVer}! Please restart run_migrator_ui.bat to load the new version.`,
          'ok'
        );
      }
    } catch (err) {
      updateModalBusy = false;
      if (closeBtn) closeBtn.disabled = false;
      if (recheckBtn) recheckBtn.disabled = false;
      if (applyBtn) applyBtn.disabled = !Boolean(appUpdateStatus && appUpdateStatus.can_self_update);
      setUpdateModalStatus(`Update failed: ${err.message}`, 'err');
    }
  }

  document.getElementById('btn-update-badge')?.addEventListener('click', openUpdateModal);
  document.getElementById('btn-open-update-modal')?.addEventListener('click', openUpdateModal);
  document.getElementById('btn-check-updates')?.addEventListener('click', () => {
    checkForAppUpdates({ force: true, silent: false });
  });
  document.getElementById('btn-update-recheck')?.addEventListener('click', () => {
    checkForAppUpdates({ force: true, silent: false });
  });
  document.getElementById('btn-update-close')?.addEventListener('click', closeUpdateModal);
  document.getElementById('btn-update-apply')?.addEventListener('click', applyAppUpdate);
  document.getElementById('update-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'update-modal' && !updateModalBusy) {
      closeUpdateModal();
    }
  });
  document.getElementById('opt-update_include_prereleases')?.addEventListener('change', () => {
    checkForAppUpdates({ force: true, silent: true }).catch(() => {});
  });

  // DirectOutput (DOF) Config Tool Updater
  let pendingDofTypedKey = '';

  function fmtDofVer(v) {
    const s = String(v == null ? '' : v).trim();
    if (!s) return '';
    return /^\d+$/.test(s) ? `v${s}` : s;
  }

  function closeDofConfirmModal() {
    pendingDofTypedKey = '';
    document.getElementById('dof-confirm-modal')?.classList.remove('open');
  }

  function getDofApiKey() {
    const el = document.getElementById('opt-dof_api_key');
    return el ? el.value.trim() : '';
  }

  function clearDofApiKeyInput() {
    const el = document.getElementById('opt-dof_api_key');
    if (el) el.value = '';
  }

  function fmtDofTimestamp(val) {
    if (val == null || val === '' || val === 0) return '';
    if (typeof val === 'number' || /^\d+(\.\d+)?$/.test(String(val).trim())) {
      const n = Number(val);
      if (!Number.isFinite(n) || n <= 0) return '';
      const ms = n < 1e12 ? n * 1000 : n;
      const d = new Date(ms);
      return Number.isNaN(d.getTime()) ? '' : d.toLocaleString();
    }
    const d = new Date(String(val).trim());
    return Number.isNaN(d.getTime()) ? String(val).trim() : d.toLocaleString();
  }

  function focusSettingsDofBox(opts = {}) {
    switchTab('settings');
    const box = document.getElementById('settings-dof-box');
    if (box) {
      box.scrollIntoView({ behavior: 'smooth', block: 'center' });
      box.classList.add('dof-box-highlight');
      setTimeout(() => box.classList.remove('dof-box-highlight'), 2000);
    }
    if (opts.bannerText) {
      showBanner(opts.bannerText, opts.bannerKind || 'info');
    }
    setTimeout(() => {
      if (opts.focusKey) {
        const keyInput = document.getElementById('opt-dof_api_key');
        const keyRow = document.getElementById('dof-key-input-row');
        if (keyInput && keyRow && keyRow.style.display !== 'none') {
          keyInput.focus();
          return;
        }
      }
    }, 220);
  }

  function renderDofUI(status, opts = {}) {
    const st = status || dofStatus || {};
    const isChecking = Boolean(opts.checking);
    const isSyncing = Boolean(opts.syncing);
    const isVerifying = Boolean(opts.verifying);
    const silent = ('silent' in opts) ? Boolean(opts.silent) : dofLastSilent;

    const pillBtn = document.getElementById('btn-dof-update-badge');
    const statusBadge = document.getElementById('settings-dof-status');
    const keyBadge = document.getElementById('dof-key-badge');
    const changeBtn = document.getElementById('btn-dof-key-change');
    const clearBtn = document.getElementById('btn-dof-key-clear');
    const inputRow = document.getElementById('dof-key-input-row');
    const applyBtn = document.getElementById('btn-dof-key-apply');
    const cancelBtn = document.getElementById('btn-dof-key-cancel');
    const hintEl = document.getElementById('settings-dof-hint');

    const hasKey = Boolean(st.has_dof_api_key);
    const showInput = !hasKey || dofEditingKey;

    if (pillBtn) {
      if (st.update_available) {
        pillBtn.style.display = '';
        const behind = (typeof st.revisions_behind === 'number') ? st.revisions_behind : null;
        const localLbl = fmtDofVer(st.local_version);
        const remoteLbl = fmtDofVer(st.last_remote_version);
        if (behind !== null && behind > 0) {
          pillBtn.textContent = `\u2B06 DOF (+${behind})`;
          const verRange = (localLbl && remoteLbl)
            ? ` (${localLbl} -> ${remoteLbl})`
            : (remoteLbl ? ` (${remoteLbl})` : '');
          pillBtn.title = `DOF Config Tool is ${behind} version(s) ahead${verRange} \u2014 click to update`;
        } else {
          pillBtn.textContent = '\u2B06 DOF Update';
          pillBtn.title = remoteLbl
            ? `New DOF Config Tool update (${remoteLbl}) available \u2014 click to update`
            : 'New DOF Config Tool update available \u2014 click to update';
        }
      } else {
        pillBtn.style.display = 'none';
      }
    }

    const m109DofBtn = document.getElementById('btn-m109-dof-sync');
    if (m109DofBtn) {
      const hasUpd = Boolean(st && st.update_available);
      const behind = (st && typeof st.revisions_behind === 'number') ? st.revisions_behind : null;
      const localLbl = fmtDofVer(st && st.local_version);
      const remoteLbl = fmtDofVer(st && st.last_remote_version);
      m109DofBtn.disabled = dofBusy || isChecking || isSyncing;
      m109DofBtn.classList.toggle('has-update', hasUpd && !isChecking && !isSyncing);
      if (isSyncing) {
        m109DofBtn.textContent = 'Updating DOF\u2026';
      } else if (isChecking) {
        m109DofBtn.textContent = 'Checking DOF\u2026';
      } else if (hasUpd && behind !== null && behind > 0) {
        m109DofBtn.textContent = `\u2B06 Update DOF (+${behind})`;
        const verRange = (localLbl && remoteLbl)
          ? ` (${localLbl} -> ${remoteLbl})`
          : (remoteLbl ? ` (${remoteLbl})` : '');
        m109DofBtn.title = `DOF Config Tool is ${behind} version${behind === 1 ? '' : 's'} ahead${verRange} \u2014 click to update`;
      } else if (hasUpd) {
        m109DofBtn.textContent = '\u2B06 Update DOF';
        m109DofBtn.title = remoteLbl
          ? `New DOF Config Tool update (${remoteLbl}) available \u2014 click to update`
          : 'New DOF Config Tool update available \u2014 click to update';
      } else {
        m109DofBtn.textContent = 'Update DOF';
        m109DofBtn.title = 'Check version & download latest DirectOutput (DOF) config from configtool.vpuniverse.com';
      }
    }

    if (inputRow) {
      inputRow.style.display = showInput ? '' : 'none';
    }
    if (keyBadge) {
      if (!showInput) {
        const src = String(st.dof_api_key_source || '').toLowerCase();
        const hasKeyErr = Boolean(st.dof_key_error);
        const verTag = st.dof_key_verified ? ' (verified)' : '';
        if (hasKeyErr) {
          keyBadge.className = 'badge b-warn';
          keyBadge.textContent = src === 'config'
            ? 'Saved API key failed verification'
            : (src === 'env' ? 'DOF_API_KEY env key failed verification' : 'API key failed verification');
        } else {
          keyBadge.className = 'badge b-ok';
          if (src === 'config') {
            keyBadge.textContent = `API key saved in migrate_vpx109.ini${verTag}`;
          } else if (src === 'env') {
            keyBadge.textContent = `API key from DOF_API_KEY env${verTag}`;
          } else {
            keyBadge.textContent = `API key set (session)${verTag}`;
          }
        }
        keyBadge.style.display = 'inline-block';
      } else {
        keyBadge.style.display = 'none';
      }
    }
    if (changeBtn) {
      changeBtn.style.display = (!showInput) ? '' : 'none';
      changeBtn.disabled = dofBusy;
    }
    if (clearBtn) {
      clearBtn.style.display = (!showInput) ? '' : 'none';
      clearBtn.disabled = dofBusy;
    }
    if (cancelBtn) {
      cancelBtn.style.display = (hasKey && dofEditingKey) ? '' : 'none';
      cancelBtn.disabled = dofBusy;
    }
    if (applyBtn) {
      applyBtn.disabled = dofBusy || isVerifying;
      applyBtn.textContent = isVerifying ? 'Verifying\u2026' : 'Set Key';
    }

    if (pillBtn) {
      pillBtn.disabled = dofBusy || isChecking || isSyncing;
    }

    if (statusBadge) {
      const behind = (typeof st.revisions_behind === 'number') ? st.revisions_behind : null;
      const remoteLbl = fmtDofVer(st.last_remote_version);
      const localLbl = fmtDofVer(st.local_version);
      if (isVerifying) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Verifying key\u2026';
      } else if (isSyncing) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Updating\u2026';
      } else if (isChecking) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Checking\u2026';
      } else if (st.dof_key_error) {
        statusBadge.className = 'badge b-warn';
        statusBadge.textContent = 'API key error';
      } else if (st.update_available) {
        statusBadge.className = 'badge b-ok';
        if (behind !== null && behind > 0) {
          statusBadge.textContent = `+${behind} update${behind === 1 ? '' : 's'}${remoteLbl ? ` (${remoteLbl})` : ''}`;
        } else {
          statusBadge.textContent = 'Update available';
        }
      } else if (st.error && !silent) {
        statusBadge.className = 'badge b-warn';
        statusBadge.textContent = 'Check failed';
      } else if (st.last_checked_at || st.last_synced_at) {
        statusBadge.className = 'badge b-ok';
        const knownVer = localLbl || remoteLbl;
        statusBadge.textContent = knownVer ? `Up to date (${knownVer})` : 'Up to date';
      } else if (!hasKey || !st.found) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Not configured';
      } else {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Not checked';
      }
    }

    if (hintEl) {
      hintEl.classList.remove('is-err');
      if (isVerifying) {
        hintEl.textContent = 'Verifying API key against configtool.vpuniverse.com\u2026';
      } else if (isSyncing) {
        hintEl.textContent = 'Downloading and installing DOF Config Tool files from configtool.vpuniverse.com\u2026';
      } else if (isChecking) {
        hintEl.textContent = 'Checking configtool.vpuniverse.com for DOF config updates\u2026';
      } else if (st.dof_key_error) {
        hintEl.classList.add('is-err');
        hintEl.textContent = `DOF API key error: ${st.dof_key_error}`;
      } else if (st.error && !silent) {
        hintEl.classList.add('is-err');
        hintEl.textContent = `DOF Config Tool error: ${st.error}`;
      } else {
        const parts = [];
        const primaryDir = String(st.primary_dir || '').trim();
        const secondaryDir = String(st.secondary_dir || '').trim();
        const syncSecEl = document.getElementById('opt-dof_sync_secondary');
        const syncSec = syncSecEl ? Boolean(syncSecEl.checked) : Boolean(st.dof_sync_secondary);
        if (primaryDir) {
          let targetHtml = `Target: <code>${esc(primaryDir)}</code>`;
          if (st.same_target && secondaryDir) {
            targetHtml += ' <span class="muted">(junction to Config)</span>';
          } else if (secondaryDir && syncSec) {
            targetHtml += ` + <code>${esc(secondaryDir)}</code>`;
          }
          parts.push(targetHtml);
          const cnt = Number(st.existing_count || 0);
          parts.push(`${cnt} .ini/.xml file${cnt === 1 ? '' : 's'}`);
        } else {
          parts.push('Target: <span class="muted">not detected (set DOF Config Folder Override above)</span>');
        }
        const localLbl = fmtDofVer(st.local_version);
        if (localLbl) {
          parts.push(`Local <code>${esc(localLbl)}</code>`);
        }
        const remoteLbl = fmtDofVer(st.last_remote_version);
        if (remoteLbl) {
          const behind = (typeof st.revisions_behind === 'number') ? st.revisions_behind : null;
          const aheadNote = (behind !== null && behind > 0) ? ` (+${behind} ahead)` : '';
          parts.push(`Online <code>${esc(remoteLbl)}</code>${esc(aheadNote)}`);
        }
        const syncedStr = fmtDofTimestamp(st.last_synced_at) || (st.last_updated ? String(st.last_updated) : '');
        if (syncedStr) {
          const verNote = st.last_synced_version ? ` (${esc(fmtDofVer(st.last_synced_version))})` : '';
          parts.push(`Last synced ${esc(syncedStr)}${verNote}`);
        }
        const checkedStr = fmtDofTimestamp(st.last_checked_at);
        if (checkedStr) {
          parts.push(`Last checked ${esc(checkedStr)}${st.throttled ? ' (cached)' : ''}`);
        }
        parts.push('Run <strong>Update DOF</strong> from the <strong>Manage 10.9</strong> tab (backups saved to <code>_dof_backup/</code>).');
        hintEl.innerHTML = parts.join(' &middot; ');
      }
    }
  }

  async function loadDofStatus(opts = {}) {
    const silent = opts.silent !== false;
    try {
      const st = await api('/api/dof/status');
      dofStatus = st;
      const savedOpts = (appState && appState.options) || {};
      if (!('save_dof_api_key' in savedOpts) && 'save_dof_api_key' in st) {
        const el = document.getElementById('opt-save_dof_api_key');
        if (el) el.checked = Boolean(st.save_dof_api_key);
      }
      if (!('check_dof_updates_on_startup' in savedOpts) && 'check_dof_updates_on_startup' in st) {
        const el = document.getElementById('opt-check_dof_updates_on_startup');
        if (el) el.checked = Boolean(st.check_dof_updates_on_startup);
      }
      if (!('dof_sync_secondary' in savedOpts) && 'dof_sync_secondary' in st) {
        const el = document.getElementById('opt-dof_sync_secondary');
        if (el) el.checked = Boolean(st.dof_sync_secondary);
      }
      renderDofUI(st, { silent });
      return st;
    } catch (_err) {
      if (!silent) {
        renderDofUI(dofStatus, { silent: false });
      }
      return null;
    }
  }

  async function applyDofKey() {
    if (dofBusy) return;
    const key = getDofApiKey();
    if (!key) {
      showBanner('Enter your DOF Config Tool API key first.', 'warn');
      document.getElementById('opt-dof_api_key')?.focus();
      return;
    }
    dofBusy = true;
    dofLastSilent = false;
    renderDofUI(dofStatus, { verifying: true, silent: false });
    const saveToConfig = Boolean((document.getElementById('opt-save_dof_api_key') || {}).checked);
    try {
      const res = await api('/api/dof/key', {
        method: 'POST',
        body: JSON.stringify({ api_key: key, clear: false, save_to_config: saveToConfig, verify: true }),
      });
      clearDofApiKeyInput();
      dofEditingKey = false;
      dofStatus = res;
      dofBusy = false;
      renderDofUI(res, { verifying: false, silent: false });
      if (res && res.dof_api_key_source === 'config') {
        showBanner('DOF Config Tool API key verified and saved to migrate_vpx109.ini.', 'ok');
      } else {
        showBanner('DOF Config Tool API key verified and set for this session.', 'ok');
      }
    } catch (err) {
      dofBusy = false;
      dofEditingKey = true;
      renderDofUI(Object.assign({}, dofStatus || {}, { dof_key_error: err.message, error: err.message }), { verifying: false, silent: false });
      showBanner(`DOF API key verification failed: ${err.message}`, 'err');
    }
  }

  async function clearDofKey() {
    if (dofBusy) return;
    clearDofApiKeyInput();
    dofEditingKey = false;
    dofBusy = true;
    dofLastSilent = false;
    renderDofUI(dofStatus, { silent: false });
    const saveToConfig = Boolean((document.getElementById('opt-save_dof_api_key') || {}).checked);
    try {
      const res = await api('/api/dof/key', {
        method: 'POST',
        body: JSON.stringify({ api_key: '', clear: true, save_to_config: saveToConfig }),
      });
      dofStatus = res;
      dofBusy = false;
      renderDofUI(res, { silent: false });
      showBanner('DOF Config Tool API key cleared.', 'info');
    } catch (err) {
      dofBusy = false;
      renderDofUI(Object.assign({}, dofStatus || {}, { error: err.message }), { silent: false });
      showBanner(`Failed to clear DOF API key: ${err.message}`, 'err');
    }
  }

  async function checkDofUpdates(opts = {}) {
    const auto = Boolean(opts.auto);
    const silent = ('silent' in opts) ? Boolean(opts.silent) : auto;
    dofLastSilent = silent;

    const typedKey = auto ? '' : getDofApiKey();
    if (typedKey) {
      clearDofApiKeyInput();
      dofEditingKey = false;
    }
    const cfgDir = getSettingPath('dof_config_dir') || null;
    if (!silent) {
      dofBusy = true;
      renderDofUI(dofStatus, { checking: true, silent });
    }
    try {
      const res = await api('/api/dof/check', {
        method: 'POST',
        body: JSON.stringify({
          api_key: typedKey || null,
          auto,
          dof_config_dir: cfgDir,
        }),
      });
      dofStatus = res;
      dofBusy = false;
      renderDofUI(res, { checking: false, silent });
      if (!silent) {
        if (res && res.error) {
          showBanner(`DOF update check failed: ${res.error}`, 'warn');
        } else if (res && res.update_available) {
          const behind = (typeof res.revisions_behind === 'number') ? res.revisions_behind : null;
          if (behind !== null && behind > 0) {
            const localLbl = fmtDofVer(res.local_version);
            const remoteLbl = fmtDofVer(res.last_remote_version);
            const verPart = (localLbl && remoteLbl)
              ? ` (local ${localLbl} -> online ${remoteLbl})`
              : (remoteLbl ? ` (${remoteLbl})` : '');
            showBanner(`DOF Config Tool is +${behind} version${behind === 1 ? '' : 's'} ahead${verPart}! Click "Update DOF Config Now" to download.`, 'ok');
          } else {
            showBanner('New DOF Config Tool update available! Click "Update DOF Config Now" to download.', 'ok');
          }
        } else if (res && typeof res.revisions_behind === 'number' && res.revisions_behind === 0) {
          const verLbl = fmtDofVer(res.local_version || res.last_remote_version);
          showBanner(`DOF Config Tool is up to date${verLbl ? ` (${verLbl})` : ''}.`, 'info');
        } else {
          showBanner('DOF Config Tool files are up to date.', 'info');
        }
      }
      return res;
    } catch (err) {
      dofBusy = false;
      if (!silent) {
        const errSt = Object.assign({}, dofStatus || {}, { ok: false, error: err.message });
        dofStatus = errSt;
        renderDofUI(errSt, { checking: false, silent: false });
        showBanner(`DOF update check failed: ${err.message}`, 'err');
      } else {
        renderDofUI(dofStatus, { checking: false, silent: true });
      }
      return null;
    }
  }

  async function promptDofConfigSync() {
    if (dofBusy) return;
    if (!dofStatus) {
      await loadDofStatus({ silent: true });
    }
    const st0 = dofStatus || {};
    const typedKey = getDofApiKey();
    const hasKey = Boolean(st0.has_dof_api_key);
    if (!hasKey && !typedKey) {
      focusSettingsDofBox({
        bannerText: 'Enter your DOF Config Tool API key in Settings to download updates.',
        bannerKind: 'info',
        focusKey: true,
      });
      return;
    }
    const cfgDir = getSettingPath('dof_config_dir') || null;
    const primaryDir = cfgDir || String(st0.primary_dir || '').trim();
    if (!primaryDir) {
      focusSettingsDofBox({
        bannerText: 'DOF config folder was not auto-detected. Set "DOF Config Folder Override" in Settings before updating.',
        bannerKind: 'warn',
      });
      return;
    }

    pendingDofTypedKey = typedKey;
    dofLastSilent = false;
    dofBusy = true;
    renderDofUI(dofStatus, { checking: true, silent: false });

    let checkRes = null;
    let checkErr = '';
    try {
      checkRes = await api('/api/dof/check', {
        method: 'POST',
        body: JSON.stringify({
          auto: false,
          dof_config_dir: cfgDir,
        }),
      });
      dofStatus = checkRes;
      if (checkRes && checkRes.error) {
        checkErr = String(checkRes.error);
      }
    } catch (err) {
      checkErr = (err && err.message) ? String(err.message) : 'Request failed';
    } finally {
      dofBusy = false;
    }

    const latestSt = checkRes || dofStatus || st0;
    renderDofUI(latestSt, { checking: false, silent: false });

    const modalEl = document.getElementById('dof-confirm-modal');
    const badgeEl = document.getElementById('dof-confirm-badge');
    const msgEl = document.getElementById('dof-confirm-msg');
    const metaEl = document.getElementById('dof-confirm-meta');
    if (!modalEl || !badgeEl || !msgEl || !metaEl) {
      const fallbackKey = pendingDofTypedKey;
      pendingDofTypedKey = '';
      runDofConfigSync({ apiKey: fallbackKey });
      return;
    }

    const localVer = String((latestSt && latestSt.local_version) || '').trim();
    const remoteVer = checkErr ? '' : String((latestSt && latestSt.last_remote_version) || '').trim();
    const revisionsBehind = (!checkErr && latestSt && typeof latestSt.revisions_behind === 'number')
      ? latestSt.revisions_behind
      : null;

    if (revisionsBehind !== null && revisionsBehind > 0) {
      badgeEl.className = 'badge b-ok';
      badgeEl.textContent = `+${revisionsBehind} version${revisionsBehind === 1 ? '' : 's'} ahead`;
      const localLbl = fmtDofVer(localVer);
      const remoteLbl = fmtDofVer(remoteVer);
      const verSpan = (localLbl && remoteLbl)
        ? ` (${localLbl} \u2192 ${remoteLbl})`
        : (remoteLbl ? ` (${remoteLbl})` : '');
      msgEl.textContent = `DOF Config Tool is ${revisionsBehind} version${revisionsBehind === 1 ? '' : 's'} ahead of your cabinet${verSpan}. Download and update your DOF config files now?`;
    } else if (revisionsBehind === 0) {
      badgeEl.className = 'badge b-empty';
      badgeEl.textContent = remoteVer ? `Up to date (${fmtDofVer(remoteVer)})` : 'Up to date';
      msgEl.textContent = `Your local DOF config is already at the latest public revision (${fmtDofVer(remoteVer)}). Download anyway? (Only needed if you changed your own cabinet port/toy settings on configtool.vpuniverse.com.)`;
    } else if (revisionsBehind !== null && revisionsBehind < 0) {
      badgeEl.className = 'badge b-warn';
      badgeEl.textContent = localVer ? `Local ahead (${fmtDofVer(localVer)})` : 'Local ahead';
      msgEl.textContent = `Your local DOF config (${fmtDofVer(localVer)}) is ahead of the online version (${fmtDofVer(remoteVer)}). Download and overwrite anyway?`;
    } else if (remoteVer) {
      badgeEl.className = 'badge b-popper';
      badgeEl.textContent = `Online ${fmtDofVer(remoteVer)}`;
      msgEl.textContent = `Online DOF Config Tool revision is ${fmtDofVer(remoteVer)}${localVer ? ` (local ${fmtDofVer(localVer)})` : ' (no local [version] header found)'}. Download and update now?`;
    } else {
      badgeEl.className = 'badge b-warn';
      badgeEl.textContent = 'Version check unavailable';
      msgEl.textContent = `Could not check the latest DOF version (${checkErr || 'unknown error'}). Do you want to download the full DOF config anyway?`;
    }

    const targetPrimary = cfgDir || String((latestSt && latestSt.primary_dir) || primaryDir).trim();
    const secondaryDir = String((latestSt && latestSt.secondary_dir) || '').trim();
    const syncSecEl = document.getElementById('opt-dof_sync_secondary');
    const syncSec = syncSecEl ? Boolean(syncSecEl.checked) : Boolean(latestSt && latestSt.dof_sync_secondary);
    let targetLine = `<div><strong>Target:</strong> <code>${esc(targetPrimary)}</code>`;
    if (latestSt && latestSt.same_target && secondaryDir) {
      targetLine += ' <span class="muted">(junction to Config)</span>';
    } else if (secondaryDir && syncSec) {
      targetLine += ` + <code>${esc(secondaryDir)}</code>`;
    }
    targetLine += '</div>';
    metaEl.innerHTML = [
      targetLine,
      '<div><strong>Backup:</strong> Existing configs backed up to <code>_dof_backup/</code> before overwriting.</div>',
      '<div>Note: Server compilation + download can take 15-60 seconds.</div>',
    ].join('');

    modalEl.classList.add('open');
  }

  async function runDofConfigSync(opts = {}) {
    if (dofBusy) return;
    dofLastSilent = false;
    const overrideKey = (opts && opts.apiKey) ? String(opts.apiKey).trim() : '';
    const typedKey = overrideKey || getDofApiKey();
    if (typedKey) {
      clearDofApiKeyInput();
      dofEditingKey = false;
    }
    const cfgDir = getSettingPath('dof_config_dir') || null;
    const saveApiKey = Boolean((document.getElementById('opt-save_dof_api_key') || {}).checked);
    const syncSecondary = Boolean((document.getElementById('opt-dof_sync_secondary') || {}).checked ?? true);

    dofBusy = true;
    renderDofUI(dofStatus, { syncing: true, silent: false });
    showBanner('Downloading & updating DirectOutput (DOF) config files from configtool.vpuniverse.com...', 'info');
    try {
      const res = await api('/api/dof/sync', {
        method: 'POST',
        body: JSON.stringify({
          api_key: typedKey || null,
          dof_config_dir: cfgDir,
          save_api_key: saveApiKey,
          sync_secondary: syncSecondary,
        }),
      });
      if (res && res.status) {
        dofStatus = res.status;
      }
      dofBusy = false;
      renderDofUI(dofStatus, { syncing: false, silent: false });
      const fileCount = Number((res && res.file_count) || 0);
      const verLbl = fmtDofVer(res && res.local_version);
      if (res && 'tables_changed_count' in res) {
        const changedCount = Number(res.tables_changed_count || 0);
        const installedCount = Number(res.installed_changed_count || 0);
        const installedList = Array.isArray(res.installed_changed_tables) ? res.installed_changed_tables : [];
        if (changedCount === 0) {
          showBanner(
            `Updated ${fileCount} DOF file${fileCount === 1 ? '' : 's'}${verLbl ? ` (${verLbl})` : ''} \u2014 no [Config DOF] table row changes detected.`,
            'ok'
          );
        } else {
          let installedNote = ' (0 installed on your cabinet)';
          if (installedCount > 0) {
            const shown = installedList.slice(0, 5);
            const more = installedCount - shown.length;
            const listStr = shown.join(', ') + (more > 0 ? `, +${more} more` : '');
            installedNote = ` (${installedCount} installed on your cabinet${listStr ? `: ${listStr}` : ''})`;
          }
          showBanner(
            `Updated ${fileCount} DOF file${fileCount === 1 ? '' : 's'}${verLbl ? ` to ${verLbl}` : ''} \u2014 ${changedCount} table config${changedCount === 1 ? '' : 's'} changed${installedNote}.`,
            'ok'
          );
        }
      } else {
        const sizeStr = (res && (res.zip_human || (res.zip_bytes ? fmtBytes(res.zip_bytes) : ''))) || '';
        const secNote = (res && res.synced_secondary && res.secondary_dir) ? ` + ${res.secondary_dir}` : '';
        const bakNote = (res && res.backup_dir) ? ` (backup: ${res.backup_dir})` : '';
        showBanner(
          `Updated ${fileCount} DOF config file${fileCount === 1 ? '' : 's'}${verLbl ? ` (${verLbl})` : ''}${sizeStr ? ` (${sizeStr})` : ''} in ${(res && res.primary_dir) || 'DOF config folder'}${secNote}${bakNote}.`,
          'ok'
        );
      }
      return res;
    } catch (err) {
      dofBusy = false;
      const refreshed = await loadDofStatus({ silent: true });
      const errSt = Object.assign({}, refreshed || dofStatus || {}, { ok: false, error: err.message });
      dofStatus = errSt;
      renderDofUI(errSt, { syncing: false, silent: false });
      showBanner(`DOF Config update failed: ${err.message}`, 'err');
      return null;
    }
  }

  document.getElementById('btn-dof-update-badge')?.addEventListener('click', () => {
    promptDofConfigSync();
  });
  document.getElementById('btn-dof-confirm-go')?.addEventListener('click', () => {
    const keyForSync = pendingDofTypedKey;
    pendingDofTypedKey = '';
    document.getElementById('dof-confirm-modal')?.classList.remove('open');
    runDofConfigSync({ apiKey: keyForSync });
  });
  document.getElementById('btn-dof-confirm-cancel')?.addEventListener('click', closeDofConfirmModal);
  document.getElementById('dof-confirm-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'dof-confirm-modal') {
      closeDofConfirmModal();
    }
  });
  document.getElementById('btn-dof-key-apply')?.addEventListener('click', applyDofKey);
  document.getElementById('opt-dof_api_key')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      applyDofKey();
    }
  });
  document.getElementById('btn-dof-key-change')?.addEventListener('click', () => {
    dofEditingKey = true;
    clearDofApiKeyInput();
    renderDofUI(dofStatus);
    document.getElementById('opt-dof_api_key')?.focus();
  });
  document.getElementById('btn-dof-key-cancel')?.addEventListener('click', () => {
    dofEditingKey = false;
    clearDofApiKeyInput();
    renderDofUI(dofStatus);
  });
  document.getElementById('btn-dof-key-clear')?.addEventListener('click', clearDofKey);

  // ---- VPinPlay Media (media.vpinplay.com) Settings, Per-Table Picker & Bulk Fill ----
  const VPXMEDIA_DEFAULT_STD_TYPES = [
    'Wheel', 'Logo', 'GameInfo', 'GameHelp',
    'Audio', 'AudioLaunch', 'Loading', 'Topper',
    'RealDMD', 'RealColorDMD', 'Other',
  ];
  const VPXMEDIA_DEFAULT_BULK_TYPES = [
    'Wheel', 'Logo', 'GameInfo', 'GameHelp',
    'Audio', 'AudioLaunch', 'Loading',
  ];

  function getVpxMediaApiKey() {
    const el = document.getElementById('opt-vpxmedia_api_key');
    return el ? el.value.trim() : '';
  }

  function clearVpxMediaApiKeyInput() {
    const el = document.getElementById('opt-vpxmedia_api_key');
    if (el) el.value = '';
  }

  function fmtVpxMediaUser(userVal) {
    if (!userVal) return '';
    let raw = '';
    if (typeof userVal === 'string') {
      raw = userVal.trim();
    } else if (typeof userVal === 'object') {
      raw = String(userVal.username || userVal.handle || userVal.name || userVal.user || '').trim();
    }
    if (!raw) return '';
    return raw.startsWith('@') ? raw : `@${raw}`;
  }

  function focusSettingsVpxMediaBox(opts = {}) {
    switchTab('settings');
    const box = document.getElementById('settings-vpxmedia-box');
    if (box) {
      box.scrollIntoView({ behavior: 'smooth', block: 'center' });
      box.classList.add('dof-box-highlight');
      setTimeout(() => box.classList.remove('dof-box-highlight'), 2000);
    }
    if (opts.bannerText) {
      showBanner(opts.bannerText, opts.bannerKind || 'info');
    }
    setTimeout(() => {
      if (opts.focusKey) {
        const keyInput = document.getElementById('opt-vpxmedia_api_key');
        const keyRow = document.getElementById('vpxmedia-key-input-row');
        if (keyInput && keyRow && keyRow.style.display !== 'none') {
          keyInput.focus();
        }
      }
    }, 220);
  }

  function renderVpxMediaUI(status, opts = {}) {
    const st = status || vpxMediaStatus || {};
    const isVerifying = Boolean(opts.verifying);
    const isClearing = Boolean(opts.clearing);
    const silent = ('silent' in opts) ? Boolean(opts.silent) : vpxMediaLastSilent;

    const statusBadge = document.getElementById('settings-vpxmedia-status');
    const keyBadge = document.getElementById('vpxmedia-key-badge');
    const changeBtn = document.getElementById('btn-vpxmedia-key-change');
    const clearBtn = document.getElementById('btn-vpxmedia-key-clear');
    const inputRow = document.getElementById('vpxmedia-key-input-row');
    const applyBtn = document.getElementById('btn-vpxmedia-key-apply');
    const cancelBtn = document.getElementById('btn-vpxmedia-key-cancel');
    const hintEl = document.getElementById('settings-vpxmedia-hint');

    const hasKey = Boolean(st.has_vpxmedia_api_key);
    const showInput = !hasKey || vpxMediaEditingKey;
    const userHandle = fmtVpxMediaUser(st.vpxmedia_user);

    if (inputRow) {
      inputRow.style.display = showInput ? '' : 'none';
    }
    if (keyBadge) {
      if (!showInput) {
        const src = String(st.vpxmedia_api_key_source || '').toLowerCase();
        const hasKeyErr = Boolean(st.vpxmedia_key_error);
        const userTag = userHandle ? ` (${userHandle})` : '';
        if (hasKeyErr) {
          keyBadge.className = 'badge b-warn';
          keyBadge.textContent = src === 'config'
            ? 'Saved API key failed verification'
            : (src === 'env' ? 'VPXMEDIA_API_KEY env key failed verification' : 'API key failed verification');
        } else {
          keyBadge.className = 'badge b-ok';
          if (src === 'config') {
            keyBadge.textContent = `API key saved in migrate_vpx109.ini${userTag}`;
          } else if (src === 'env') {
            keyBadge.textContent = `API key from VPXMEDIA_API_KEY env${userTag}`;
          } else {
            keyBadge.textContent = `API key set (session)${userTag}`;
          }
        }
        keyBadge.style.display = 'inline-block';
      } else {
        keyBadge.style.display = 'none';
      }
    }
    if (changeBtn) {
      changeBtn.style.display = (!showInput) ? '' : 'none';
      changeBtn.disabled = vpxMediaBusy;
    }
    if (clearBtn) {
      clearBtn.style.display = (!showInput) ? '' : 'none';
      clearBtn.disabled = vpxMediaBusy;
    }
    if (cancelBtn) {
      cancelBtn.style.display = (hasKey && vpxMediaEditingKey) ? '' : 'none';
      cancelBtn.disabled = vpxMediaBusy;
    }
    if (applyBtn) {
      applyBtn.disabled = vpxMediaBusy || isVerifying;
      applyBtn.textContent = isVerifying ? 'Verifying\u2026' : 'Set Key';
    }

    if (statusBadge) {
      if (isVerifying) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Verifying key\u2026';
      } else if (isClearing) {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Clearing\u2026';
      } else if (st.vpxmedia_key_error) {
        statusBadge.className = 'badge b-warn';
        statusBadge.textContent = 'Key error';
      } else if (hasKey && userHandle) {
        statusBadge.className = 'badge b-ok';
        statusBadge.textContent = `Verified (${userHandle})`;
      } else if (hasKey) {
        statusBadge.className = 'badge b-ok';
        statusBadge.textContent = 'Configured';
      } else {
        statusBadge.className = 'badge b-empty';
        statusBadge.textContent = 'Not configured';
      }
    }

    if (hintEl) {
      hintEl.classList.remove('is-err');
      if (isVerifying) {
        hintEl.textContent = 'Verifying API key against media.vpinplay.com\u2026';
      } else if (isClearing) {
        hintEl.textContent = 'Clearing VPinPlay Media API key\u2026';
      } else if (st.vpxmedia_key_error && (!silent || hasKey)) {
        hintEl.classList.add('is-err');
        hintEl.textContent = `VPinPlay Media API key error: ${st.vpxmedia_key_error}`;
      } else {
        const parts = [];
        if (st.has_popper_media && st.popper_media_dir) {
          parts.push(`Popper POPMedia: <code>${esc(st.popper_media_dir)}</code>`);
        } else if ('has_popper_media' in st && !st.has_popper_media) {
          parts.push('Popper POPMedia: <span class="muted">not configured</span>');
        }
        if ('has_ffmpeg' in st) {
          parts.push(st.has_ffmpeg ? 'FFmpeg: ready' : 'FFmpeg: <span class="muted">not found (.webp/.webm conversion unavailable)</span>');
        }
        const cacheTables = Number(st.library_cache_tables || 0);
        if (cacheTables > 0) {
          const fetchedStr = fmtDofTimestamp(st.library_cache_fetched_at);
          parts.push(`Cached library: ${cacheTables} table${cacheTables === 1 ? '' : 's'}${fetchedStr ? ` (${esc(fetchedStr)})` : ''}`);
        }
        parts.push('Use <strong>VPinPlay Media&hellip;</strong> in the table Inspector or <strong>More &#9662; &rarr; Fill Missing from VPinPlay&hellip;</strong> on the <strong>Manage 10.9</strong> tab.');
        hintEl.innerHTML = parts.join(' &middot; ');
      }
    }
  }

  async function loadVpxMediaStatus(opts = {}) {
    const silent = opts.silent !== false;
    try {
      const st = await api('/api/vpxmedia/status');
      vpxMediaStatus = st;
      const savedOpts = (appState && appState.options) || {};
      if (!('save_vpxmedia_api_key' in savedOpts) && 'save_vpxmedia_api_key' in st) {
        const el = document.getElementById('opt-save_vpxmedia_api_key');
        if (el) el.checked = Boolean(st.save_vpxmedia_api_key);
      }
      if (!('vpxmedia_mirror_popper' in savedOpts) && 'vpxmedia_mirror_popper' in st) {
        const el = document.getElementById('opt-vpxmedia_mirror_popper');
        if (el) el.checked = Boolean(st.vpxmedia_mirror_popper);
      }
      if (!('vpxmedia_convert_for_popper' in savedOpts) && 'vpxmedia_convert_for_popper' in st) {
        const el = document.getElementById('opt-vpxmedia_convert_for_popper');
        if (el) el.checked = Boolean(st.vpxmedia_convert_for_popper);
      }
      renderVpxMediaUI(st, { silent });
      return st;
    } catch (_err) {
      if (!silent) {
        renderVpxMediaUI(vpxMediaStatus, { silent: false });
      }
      return null;
    }
  }

  async function applyVpxMediaKey() {
    if (vpxMediaBusy) return;
    const key = getVpxMediaApiKey();
    if (!key) {
      showBanner('Enter your VPinPlay Media API key first.', 'warn');
      document.getElementById('opt-vpxmedia_api_key')?.focus();
      return;
    }
    vpxMediaBusy = true;
    vpxMediaLastSilent = false;
    renderVpxMediaUI(vpxMediaStatus, { verifying: true, silent: false });
    const saveToConfig = Boolean((document.getElementById('opt-save_vpxmedia_api_key') || {}).checked);
    try {
      const res = await api('/api/vpxmedia/api-key', {
        method: 'POST',
        body: JSON.stringify({ api_key: key, save_to_config: saveToConfig, clear: false }),
      });
      clearVpxMediaApiKeyInput();
      vpxMediaEditingKey = false;
      vpxMediaStatus = res;
      vpxMediaBusy = false;
      renderVpxMediaUI(res, { verifying: false, silent: false });
      const userHandle = fmtVpxMediaUser(res && res.vpxmedia_user);
      const userNote = userHandle ? ` (${userHandle})` : '';
      if (res && res.vpxmedia_api_key_source === 'config') {
        showBanner(`VPinPlay Media API key verified${userNote} and saved to migrate_vpx109.ini.`, 'ok');
      } else {
        showBanner(`VPinPlay Media API key verified${userNote} and set for this session.`, 'ok');
      }
    } catch (err) {
      vpxMediaBusy = false;
      vpxMediaEditingKey = true;
      renderVpxMediaUI(Object.assign({}, vpxMediaStatus || {}, { vpxmedia_key_error: err.message }), { verifying: false, silent: false });
      showBanner(`VPinPlay Media API key verification failed: ${err.message}`, 'err');
    }
  }

  async function clearVpxMediaKey() {
    if (vpxMediaBusy) return;
    clearVpxMediaApiKeyInput();
    vpxMediaEditingKey = false;
    vpxMediaBusy = true;
    vpxMediaLastSilent = false;
    renderVpxMediaUI(vpxMediaStatus, { clearing: true, silent: false });
    const saveToConfig = Boolean((document.getElementById('opt-save_vpxmedia_api_key') || {}).checked);
    try {
      const res = await api('/api/vpxmedia/api-key', {
        method: 'POST',
        body: JSON.stringify({ api_key: '', save_to_config: saveToConfig, clear: true }),
      });
      vpxMediaStatus = res;
      vpxMediaBusy = false;
      renderVpxMediaUI(res, { clearing: false, silent: false });
      showBanner('VPinPlay Media API key cleared.', 'info');
    } catch (err) {
      vpxMediaBusy = false;
      renderVpxMediaUI(Object.assign({}, vpxMediaStatus || {}, { vpxmedia_key_error: err.message }), { clearing: false, silent: false });
      showBanner(`Failed to clear VPinPlay Media API key: ${err.message}`, 'err');
    }
  }

  document.getElementById('btn-vpxmedia-key-apply')?.addEventListener('click', applyVpxMediaKey);
  document.getElementById('opt-vpxmedia_api_key')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      applyVpxMediaKey();
    }
  });
  document.getElementById('btn-vpxmedia-key-change')?.addEventListener('click', () => {
    vpxMediaEditingKey = true;
    clearVpxMediaApiKeyInput();
    renderVpxMediaUI(vpxMediaStatus);
    document.getElementById('opt-vpxmedia_api_key')?.focus();
  });
  document.getElementById('btn-vpxmedia-key-cancel')?.addEventListener('click', () => {
    vpxMediaEditingKey = false;
    clearVpxMediaApiKeyInput();
    renderVpxMediaUI(vpxMediaStatus);
  });
  document.getElementById('btn-vpxmedia-key-clear')?.addEventListener('click', clearVpxMediaKey);

  async function refreshM109ScanSilent() {
    const dest = getSettingPath('dest_tables');
    if (!dest) return;
    try {
      const res = await api('/api/manage109/scan', {
        method: 'POST',
        body: JSON.stringify({
          dest_tables: dest,
          popper_media: getSettingPath('source_popper_media'),
          popper_db: getSettingPath('source_popper_db'),
          dmd_origin: ((document.getElementById('opt-dmd_origin') || {}).value || '').trim(),
          cabinet_profile: getCabinetProfile(),
          force_full: false,
          async: false,
        }),
      });
      if (res && Array.isArray(res.tables)) {
        renderM109Table(res);
      }
    } catch (_err) {
      // Non-fatal background refresh
    }
  }

  // ---- Per-Table VPinPlay Media Picker Modal ----
  let vxmPickerCtx = {
    tbl: null,
    folderName: '',
    vpsId: '',
    tables: [],
    activeIdx: 0,
    more: false,
    localByType: {},
    hasFfmpeg: true,
    hasPopperMedia: true,
    loading: false,
    installing: false,
  };

  function setVxmStatusBanner(elId, msg, kind) {
    const el = document.getElementById(elId);
    if (!el) return;
    if (!msg) {
      el.style.display = 'none';
      el.textContent = '';
      el.className = 'vxm-status-banner';
      return;
    }
    el.className = `vxm-status-banner is-${kind || 'info'}`;
    el.textContent = msg;
    el.style.display = 'block';
  }

  function pauseVxmMediaPreviews() {
    const modal = document.getElementById('vpxmedia-picker-modal');
    if (!modal) return;
    modal.querySelectorAll('video, audio').forEach((m) => {
      try { m.pause(); } catch (_e) {}
    });
  }

  function closeVpxMediaPickerModal() {
    if (vxmPickerCtx.installing) return;
    pauseVxmMediaPreviews();
    document.getElementById('vpxmedia-picker-modal')?.classList.remove('open');
  }

  function vxmHasLocalSlot(localByType, mediaType) {
    if (!localByType || typeof localByType !== 'object') return false;
    const val = localByType[mediaType];
    if (Array.isArray(val)) return val.length > 0;
    if (typeof val === 'number') return val > 0;
    return Boolean(val);
  }

  function renderVpxMediaPickerBody() {
    const matchesEl = document.getElementById('vpxmedia-picker-matches');
    const bodyEl = document.getElementById('vpxmedia-picker-body');
    if (!bodyEl) return;

    pauseVxmMediaPreviews();

    const list = vxmPickerCtx.tables || [];
    if (!list.length) {
      if (matchesEl) {
        matchesEl.style.display = 'none';
        matchesEl.innerHTML = '';
      }
      bodyEl.innerHTML = '<div class="muted" style="padding:20px; text-align:center;">No matching VPinPlay Media tables found. Try a custom search above (e.g. table title or VPS ID).</div>';
      return;
    }

    if (vxmPickerCtx.activeIdx < 0 || vxmPickerCtx.activeIdx >= list.length) {
      vxmPickerCtx.activeIdx = 0;
    }

    if (matchesEl) {
      if (list.length > 1 || vxmPickerCtx.more) {
        const pillsHtml = list.map((t, idx) => {
          const mediaMap = (t && t.media) || {};
          const cnt = Object.values(mediaMap).reduce((acc, arr) => acc + (Array.isArray(arr) ? arr.length : 0), 0);
          const vpsPart = t.vps_id ? ` [${t.vps_id}]` : '';
          return `<button type="button" class="pill ${idx === vxmPickerCtx.activeIdx ? 'active' : ''}" data-vxm-match-idx="${idx}">${esc(t.name || t.folder || `Match ${idx + 1}`)}${esc(vpsPart)} (${cnt})</button>`;
        }).join('');
        const moreNote = vxmPickerCtx.more
          ? '<span class="muted" style="font-size:11.5px;">Showing top matches &mdash; refine search for more</span>'
          : '';
        matchesEl.innerHTML = pillsHtml + moreNote;
        matchesEl.style.display = 'flex';
        matchesEl.querySelectorAll('[data-vxm-match-idx]').forEach((btn) => {
          btn.addEventListener('click', () => {
            vxmPickerCtx.activeIdx = Number(btn.dataset.vxmMatchIdx) || 0;
            renderVpxMediaPickerBody();
          });
        });
      } else {
        matchesEl.style.display = 'none';
        matchesEl.innerHTML = '';
      }
    }

    const activeTbl = list[vxmPickerCtx.activeIdx];
    const mediaMap = (activeTbl && activeTbl.media && typeof activeTbl.media === 'object') ? activeTbl.media : {};
    const stdOrder = (vpxMediaStatus && Array.isArray(vpxMediaStatus.standard_types) && vpxMediaStatus.standard_types.length)
      ? vpxMediaStatus.standard_types
      : VPXMEDIA_DEFAULT_STD_TYPES;
    const orderedTypes = [];
    for (const st of stdOrder) {
      if (Array.isArray(mediaMap[st]) && mediaMap[st].length) orderedTypes.push(st);
    }
    for (const k of Object.keys(mediaMap)) {
      if (!orderedTypes.includes(k) && Array.isArray(mediaMap[k]) && mediaMap[k].length) {
        orderedTypes.push(k);
      }
    }

    if (!orderedTypes.length) {
      bodyEl.innerHTML = `<div class="muted" style="padding:20px; text-align:center;">Matched library entry <strong>${esc(activeTbl.name || activeTbl.folder || '')}</strong> has no media files listed.</div>`;
      return;
    }

    const matchHdr = `
      <div class="row" style="justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; padding:0 2px;">
        <div style="font-size:12.5px;">
          <strong>${esc(activeTbl.name || activeTbl.folder || '')}</strong>
          ${activeTbl.vps_id ? ` <span class="badge b-popper">VPS: ${esc(activeTbl.vps_id)}</span>` : ''}
          ${activeTbl.folder && activeTbl.folder !== activeTbl.name ? ` <span class="muted">(${esc(activeTbl.folder)})</span>` : ''}
        </div>
        <span class="muted" style="font-size:11.5px;">${orderedTypes.length} media type${orderedTypes.length === 1 ? '' : 's'}</span>
      </div>
    `;

    const sectionsHtml = orderedTypes.map((mType) => {
      const items = mediaMap[mType] || [];
      const hasLocal = vxmHasLocalSlot(vxmPickerCtx.localByType, mType);
      const hasInstalled = items.some((it) => Boolean(it && it.installed));
      const slotHasExisting = hasLocal || hasInstalled;
      const localBadge = hasLocal
        ? '<span class="badge b-empty">Local file present</span>'
        : '<span class="muted" style="font-size:11.5px;">Empty slot</span>';

      const cardsHtml = items.map((item, itemIdx) => {
        const kind = String(item.kind || '').toLowerCase();
        let previewHtml = '';
        if (kind === 'image') {
          previewHtml = `<div class="vxm-preview"><img src="${esc(item.url || '')}" alt="${esc(item.name || mType)}" loading="lazy"></div>`;
        } else if (kind === 'video') {
          previewHtml = `<div class="vxm-preview"><video src="${esc(item.url || '')}" muted loop playsinline controls preload="metadata"></video></div>`;
        } else if (kind === 'audio') {
          previewHtml = `<div class="vxm-preview is-audio"><audio src="${esc(item.url || '')}" controls preload="none"></audio></div>`;
        } else {
          previewHtml = `<div class="vxm-preview"><div class="vxm-preview-empty">${esc(item.kind || 'File')}</div></div>`;
        }

        const badges = [];
        if (item.main) {
          badges.push('<span class="badge b-popper">Main</span>');
        } else if (item.alt) {
          const altLbl = (typeof item.alt === 'number' || /^\d+$/.test(String(item.alt))) ? `ALT-${item.alt}` : 'ALT';
          badges.push(`<span class="badge b-empty">${esc(altLbl)}</span>`);
        }
        const tags = Array.isArray(item.tags) ? item.tags : [];
        if (tags.some((tg) => String(tg).toLowerCase() === 'animated')) {
          badges.push('<span class="badge b-warn">Animated</span>');
        }
        if (item.installed) {
          badges.push('<span class="badge b-ok">Installed</span>');
        }

        const btnLabel = item.installed
          ? 'Reinstall'
          : (slotHasExisting ? 'Replace' : 'Install');
        const btnCls = item.installed ? 'btn-sm' : 'btn-primary btn-sm';
        const sizeText = item.size ? fmtBytes(item.size) : '';

        return `
          <div class="vxm-card ${item.installed ? 'is-installed' : ''}">
            ${previewHtml}
            <div class="vxm-card-body">
              <div class="vxm-card-badges">${badges.join('')}</div>
              <div class="vxm-card-name" title="${esc(item.name || '')}">${esc(item.name || mType)}</div>
              <div class="vxm-card-foot">
                <span class="vxm-card-size">${esc(sizeText)}</span>
                <button type="button" class="${btnCls} vxm-install-btn" data-vxm-type="${esc(mType)}" data-vxm-idx="${itemIdx}" ${vxmPickerCtx.installing ? 'disabled' : ''}>${esc(btnLabel)}</button>
              </div>
            </div>
          </div>
        `;
      }).join('');

      return `
        <section class="vxm-type-section">
          <div class="vxm-type-hdr">
            <h4>${esc(mType)} <span class="muted" style="font-weight:400;">(${items.length})</span></h4>
            ${localBadge}
          </div>
          <div class="vxm-grid">${cardsHtml}</div>
        </section>
      `;
    }).join('');

    bodyEl.innerHTML = matchHdr + sectionsHtml;
    bodyEl.querySelectorAll('.vxm-install-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mType = btn.dataset.vxmType;
        const idx = Number(btn.dataset.vxmIdx);
        installVpxMediaPickerItem(mType, idx, btn);
      });
    });
  }

  async function installVpxMediaPickerItem(mediaType, itemIdx, btnEl) {
    if (vxmPickerCtx.installing) return;
    const list = vxmPickerCtx.tables || [];
    const activeTbl = list[vxmPickerCtx.activeIdx];
    const items = activeTbl && activeTbl.media && activeTbl.media[mediaType];
    const item = Array.isArray(items) ? items[itemIdx] : null;
    if (!item) return;

    const mirrorToPopper = Boolean(document.getElementById('vpxmedia-picker-mirror')?.checked);
    const convertForPopper = Boolean(document.getElementById('vpxmedia-picker-convert')?.checked);

    vxmPickerCtx.installing = true;
    const origText = btnEl ? btnEl.textContent : 'Install';
    document.querySelectorAll('#vpxmedia-picker-body .vxm-install-btn').forEach((b) => { b.disabled = true; });
    if (btnEl) btnEl.textContent = 'Installing\u2026';
    setVxmStatusBanner('vpxmedia-picker-status', `Downloading & installing ${mediaType} (${item.name || 'file'})\u2026`, 'info');

    try {
      const res = await api('/api/vpxmedia/install-item', {
        method: 'POST',
        body: JSON.stringify({
          folder_name: vxmPickerCtx.folderName,
          media_type: mediaType,
          url: item.url,
          size: item.size,
          sha1: item.sha1,
          source_name: item.name,
          mirror_to_popper: mirrorToPopper,
          convert_for_popper: convertForPopper,
        }),
      });
      const itRes = (res && res.item) || {};
      item.installed = true;
      if (!vxmHasLocalSlot(vxmPickerCtx.localByType, mediaType)) {
        vxmPickerCtx.localByType = Object.assign({}, vxmPickerCtx.localByType || {}, {
          [mediaType]: [itRes.dest_path || item.name || mediaType],
        });
      }
      const notes = [];
      if (itRes.converted && itRes.converted_from && itRes.final_ext) {
        notes.push(`converted ${itRes.converted_from} -> ${itRes.final_ext} for Popper`);
      } else if (itRes.converted) {
        notes.push('converted for Popper');
      }
      if (itRes.popper_path) notes.push('mirrored to POPMedia');
      if (itRes.backed_up) notes.push('previous file backed up');
      const noteStr = notes.length ? ` (${notes.join(', ')})` : '';
      setVxmStatusBanner('vpxmedia-picker-status', `Installed ${mediaType}: ${item.name || ''}${noteStr}.`, 'ok');
      vxmPickerCtx.installing = false;
      renderVpxMediaPickerBody();
      refreshM109ScanSilent();
    } catch (err) {
      vxmPickerCtx.installing = false;
      document.querySelectorAll('#vpxmedia-picker-body .vxm-install-btn').forEach((b) => { b.disabled = false; });
      if (btnEl) btnEl.textContent = origText;
      setVxmStatusBanner('vpxmedia-picker-status', `Install failed: ${err.message}`, 'err');
    }
  }

  async function runVpxMediaTableSearch(queryStr) {
    if (vxmPickerCtx.loading) return;
    const bodyEl = document.getElementById('vpxmedia-picker-body');
    const matchesEl = document.getElementById('vpxmedia-picker-matches');
    const searchBtn = document.getElementById('btn-vpxmedia-picker-search');
    const envNoteEl = document.getElementById('vpxmedia-picker-env-note');

    vxmPickerCtx.loading = true;
    if (searchBtn) { searchBtn.disabled = true; searchBtn.textContent = 'Searching\u2026'; }
    if (matchesEl) { matchesEl.style.display = 'none'; matchesEl.innerHTML = ''; }
    if (bodyEl) bodyEl.innerHTML = '<div class="muted" style="padding:20px; text-align:center;">Searching VPinPlay Media library&hellip;</div>';
    setVxmStatusBanner('vpxmedia-picker-status', '', 'info');

    try {
      const res = await api('/api/vpxmedia/table-search', {
        method: 'POST',
        body: JSON.stringify({
          folder_name: vxmPickerCtx.folderName,
          vps_id: vxmPickerCtx.vpsId,
          query: queryStr || '',
        }),
      });
      vxmPickerCtx.tables = Array.isArray(res.tables) ? res.tables : [];
      vxmPickerCtx.activeIdx = 0;
      vxmPickerCtx.more = Boolean(res.more);
      vxmPickerCtx.localByType = res.local_by_type || {};
      if ('has_ffmpeg' in res) vxmPickerCtx.hasFfmpeg = Boolean(res.has_ffmpeg);
      if ('has_popper_media' in res) vxmPickerCtx.hasPopperMedia = Boolean(res.has_popper_media);

      if (envNoteEl) {
        const notes = [];
        if (!vxmPickerCtx.hasPopperMedia) notes.push('Popper POPMedia not configured');
        if (!vxmPickerCtx.hasFfmpeg) notes.push('FFmpeg not found (conversion skipped)');
        envNoteEl.textContent = notes.join(' \u00B7 ');
      }
      renderVpxMediaPickerBody();
    } catch (err) {
      if (bodyEl) bodyEl.innerHTML = '';
      setVxmStatusBanner('vpxmedia-picker-status', `Search failed: ${err.message}`, 'err');
    } finally {
      vxmPickerCtx.loading = false;
      if (searchBtn) { searchBtn.disabled = false; searchBtn.textContent = 'Search'; }
    }
  }

  async function openVpxMediaPickerModal(tbl) {
    if (!tbl) return;
    if (!vpxMediaStatus) {
      await loadVpxMediaStatus({ silent: true });
    }
    const st = vpxMediaStatus || {};
    const folderName = tbl.folder_name || tbl.stem || '';
    const vs = tbl.vps_status || {};
    const vpsId = (vs.vps_id || '').trim();
    const dispName = m109DisplayName(tbl);

    vxmPickerCtx = {
      tbl,
      folderName,
      vpsId,
      tables: [],
      activeIdx: 0,
      more: false,
      localByType: {},
      hasFfmpeg: ('has_ffmpeg' in st) ? Boolean(st.has_ffmpeg) : true,
      hasPopperMedia: ('has_popper_media' in st) ? Boolean(st.has_popper_media) : true,
      loading: false,
      installing: false,
    };

    const subEl = document.getElementById('vpxmedia-picker-sub');
    const badgesEl = document.getElementById('vpxmedia-picker-badges');
    const nokeyEl = document.getElementById('vpxmedia-picker-nokey');
    const controlsEl = document.getElementById('vpxmedia-picker-controls');
    const matchesEl = document.getElementById('vpxmedia-picker-matches');
    const bodyEl = document.getElementById('vpxmedia-picker-body');
    const qEl = document.getElementById('vpxmedia-picker-query');
    const mirrorChk = document.getElementById('vpxmedia-picker-mirror');
    const convertChk = document.getElementById('vpxmedia-picker-convert');
    const envNoteEl = document.getElementById('vpxmedia-picker-env-note');

    if (subEl) subEl.textContent = `Table folder: ${folderName}`;
    if (badgesEl) {
      badgesEl.innerHTML = vpsId
        ? `<span class="badge b-popper">VPS: ${esc(vpsId)}</span>`
        : '<span class="badge b-warn">Unlinked (no VPS ID)</span>';
    }

    const optMirror = document.getElementById('opt-vpxmedia_mirror_popper');
    const optConvert = document.getElementById('opt-vpxmedia_convert_for_popper');
    if (mirrorChk) mirrorChk.checked = optMirror ? Boolean(optMirror.checked) : Boolean(st.vpxmedia_mirror_popper ?? true);
    if (convertChk) convertChk.checked = optConvert ? Boolean(optConvert.checked) : Boolean(st.vpxmedia_convert_for_popper ?? true);
    if (qEl) {
      qEl.value = '';
      qEl.placeholder = `Search VPinPlay Media library (e.g. ${vs.game_name || dispName || folderName})...`;
    }
    if (envNoteEl) {
      const notes = [];
      if (!vxmPickerCtx.hasPopperMedia) notes.push('Popper POPMedia not configured');
      if (!vxmPickerCtx.hasFfmpeg) notes.push('FFmpeg not found (conversion skipped)');
      envNoteEl.textContent = notes.join(' \u00B7 ');
    }

    setVxmStatusBanner('vpxmedia-picker-status', '', 'info');
    if (matchesEl) { matchesEl.style.display = 'none'; matchesEl.innerHTML = ''; }
    if (bodyEl) bodyEl.innerHTML = '';

    const hasKey = Boolean(st.has_vpxmedia_api_key);
    if (nokeyEl) nokeyEl.style.display = hasKey ? 'none' : 'flex';
    if (controlsEl) controlsEl.style.display = hasKey ? '' : 'none';

    document.getElementById('vpxmedia-picker-modal')?.classList.add('open');

    if (hasKey) {
      runVpxMediaTableSearch('');
    }
  }

  document.getElementById('btn-vpxmedia-picker-close')?.addEventListener('click', closeVpxMediaPickerModal);
  document.getElementById('vpxmedia-picker-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'vpxmedia-picker-modal') closeVpxMediaPickerModal();
  });
  document.getElementById('btn-vpxmedia-picker-goto-settings')?.addEventListener('click', () => {
    closeVpxMediaPickerModal();
    focusSettingsVpxMediaBox({ focusKey: true });
  });
  document.getElementById('btn-vpxmedia-picker-search')?.addEventListener('click', () => {
    const q = (document.getElementById('vpxmedia-picker-query')?.value || '').trim();
    runVpxMediaTableSearch(q);
  });
  document.getElementById('vpxmedia-picker-query')?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      const q = (ev.currentTarget.value || '').trim();
      runVpxMediaTableSearch(q);
    }
  });

  // ---- Bulk Fill Missing from VPinPlay Modal ----
  let vxmBulkCtx = {
    stems: [],
    plan: null,
    selectedIds: new Set(),
    planning: false,
    executing: false,
  };

  function closeVpxMediaBulkModal() {
    if (vxmBulkCtx.executing) return;
    document.getElementById('vpxmedia-bulk-modal')?.classList.remove('open');
  }

  function renderVpxMediaBulkTypeCheckboxes(checkedSet) {
    const container = document.getElementById('vpxmedia-bulk-types');
    if (!container) return;
    const st = vpxMediaStatus || {};
    const stdTypes = (Array.isArray(st.standard_types) && st.standard_types.length)
      ? st.standard_types
      : VPXMEDIA_DEFAULT_STD_TYPES;
    const defTypes = new Set(
      (Array.isArray(st.bulk_default_types) && st.bulk_default_types.length)
        ? st.bulk_default_types
        : VPXMEDIA_DEFAULT_BULK_TYPES
    );
    const activeSet = checkedSet || defTypes;
    container.innerHTML = stdTypes.map((t) => {
      const checked = activeSet.has(t) ? 'checked' : '';
      return `<label class="vxm-type-chk"><input type="checkbox" class="vxm-bulk-type-cb" value="${esc(t)}" ${checked}><span>${esc(t)}</span></label>`;
    }).join('');
  }

  function updateVpxMediaBulkExecButton() {
    const btn = document.getElementById('btn-vpxmedia-bulk-execute');
    const cntEl = document.getElementById('vpxmedia-bulk-sel-count');
    const chkAll = document.getElementById('vpxmedia-bulk-chk-all');
    const items = (vxmBulkCtx.plan && Array.isArray(vxmBulkCtx.plan.items)) ? vxmBulkCtx.plan.items : [];
    const selCount = items.filter((it) => vxmBulkCtx.selectedIds.has(it.id)).length;
    if (btn) {
      btn.disabled = vxmBulkCtx.executing || vxmBulkCtx.planning || selCount === 0;
      btn.textContent = vxmBulkCtx.executing
        ? 'Installing\u2026'
        : `Download & Install Selected (${selCount})`;
    }
    if (cntEl) {
      cntEl.textContent = items.length ? `${selCount} of ${items.length} selected` : '';
    }
    if (chkAll) {
      chkAll.checked = items.length > 0 && selCount === items.length;
      chkAll.indeterminate = selCount > 0 && selCount < items.length;
    }
  }

  function renderVpxMediaBulkPlan(plan) {
    vxmBulkCtx.plan = plan || null;
    const items = (plan && Array.isArray(plan.items)) ? plan.items : [];
    vxmBulkCtx.selectedIds = new Set(items.map((it) => it.id));

    const sumEl = document.getElementById('vpxmedia-bulk-summary');
    const libBadge = document.getElementById('vpxmedia-bulk-lib-badge');
    const listBar = document.getElementById('vpxmedia-bulk-list-bar');
    const tbody = document.getElementById('vpxmedia-bulk-tbody');

    const s = (plan && plan.summary) || {};
    if (libBadge && plan && plan.library_sync) {
      const ls = plan.library_sync;
      const cnt = Number(ls.tables_in_library || 0);
      libBadge.className = 'badge b-popper';
      libBadge.textContent = ls.not_modified
        ? `Library cached (${cnt} tables)`
        : `Library synced (${cnt} tables)`;
      libBadge.style.display = 'inline-block';
    }

    if (sumEl) {
      sumEl.innerHTML = [
        `<span class="badge b-empty">Matched: ${Number(s.tables_matched || 0)} / ${Number(s.tables_scanned || 0)}</span>`,
        `<span class="badge ${Number(s.tables_unlinked || 0) > 0 ? 'b-warn' : 'b-empty'}">Unlinked: ${Number(s.tables_unlinked || 0)}</span>`,
        `<span class="badge b-ok">Add: ${Number(s.add_count || 0)}</span>`,
        `<span class="badge b-popper">Update: ${Number(s.update_count || 0)}</span>`,
        `<span class="badge b-empty">Skipped existing: ${Number(s.skipped_existing || 0)}</span>`,
        `<span class="badge b-empty">Skipped custom: ${Number(s.skipped_custom || 0)}</span>`,
        `<span class="badge b-empty">Total: ${esc(fmtBytes(s.total_bytes || 0))}</span>`,
      ].join('');
    }

    if (listBar) listBar.style.display = items.length ? 'flex' : 'none';
    if (tbody) {
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">No missing or updatable media items found for the selected tables and types.</td></tr>';
      } else {
        tbody.innerHTML = items.map((it) => {
          const actLbl = String(it.action || 'add').toLowerCase() === 'update' ? 'Update' : 'Add';
          const actCls = actLbl === 'Update' ? 'b-popper' : 'b-ok';
          const flags = [];
          flags.push(`<span class="badge ${actCls}">${esc(actLbl)}</span>`);
          if (it.main) {
            flags.push('<span class="badge b-popper">Main</span>');
          } else if (it.alt) {
            const altLbl = (typeof it.alt === 'number' || /^\d+$/.test(String(it.alt))) ? `ALT-${it.alt}` : 'ALT';
            flags.push(`<span class="badge b-empty">${esc(altLbl)}</span>`);
          }
          const tags = Array.isArray(it.tags) ? it.tags : [];
          if (tags.some((tg) => String(tg).toLowerCase() === 'animated')) {
            flags.push('<span class="badge b-warn">Animated</span>');
          }
          if (it.will_convert) {
            flags.push('<span class="badge b-warn">Convert for Popper</span>');
          }
          if (it.will_mirror_popper) {
            flags.push('<span class="badge b-popper">Mirror Popper</span>');
          }
          return `
            <tr>
              <td class="chk-col"><input type="checkbox" class="vxm-bulk-row-chk" data-vxm-item-id="${esc(it.id)}" checked></td>
              <td>
                <div><strong>${esc(it.title || it.folder_name || '')}</strong></div>
                <div class="sub">${esc(it.folder_name || '')}${it.vps_id ? ` &middot; <code>${esc(it.vps_id)}</code>` : ''}</div>
              </td>
              <td><span class="badge b-empty">${esc(it.media_type || '')}</span></td>
              <td>
                <div class="row" style="gap:4px; flex-wrap:wrap; margin-bottom:3px;">${flags.join('')}</div>
                <div class="muted" style="font-size:11.5px;"><code>${esc(it.source_name || '')}</code></div>
              </td>
              <td class="size-col">${esc(fmtBytes(it.size || 0))}</td>
            </tr>
          `;
        }).join('');
        tbody.querySelectorAll('.vxm-bulk-row-chk').forEach((chk) => {
          chk.addEventListener('change', () => {
            const id = chk.dataset.vxmItemId;
            if (chk.checked) vxmBulkCtx.selectedIds.add(id);
            else vxmBulkCtx.selectedIds.delete(id);
            updateVpxMediaBulkExecButton();
          });
        });
      }
    }
    updateVpxMediaBulkExecButton();
  }

  async function runVpxMediaBulkPlan() {
    if (vxmBulkCtx.planning || vxmBulkCtx.executing) return;
    const mediaTypes = Array.from(document.querySelectorAll('#vpxmedia-bulk-types .vxm-bulk-type-cb:checked')).map((el) => el.value);
    if (!mediaTypes.length) {
      setVxmStatusBanner('vpxmedia-bulk-status', 'Select at least one media type to fill.', 'warn');
      return;
    }

    const animatedPolicy = document.getElementById('vpxmedia-bulk-animated')?.value || 'any';
    const mirrorToPopper = Boolean(document.getElementById('vpxmedia-bulk-mirror')?.checked);
    const convertForPopper = Boolean(document.getElementById('vpxmedia-bulk-convert')?.checked);
    const updateSynced = Boolean(document.getElementById('vpxmedia-bulk-update-synced')?.checked);
    const refreshLib = Boolean(document.getElementById('vpxmedia-bulk-refresh-lib')?.checked);

    const planBtn = document.getElementById('btn-vpxmedia-bulk-plan');
    const tbody = document.getElementById('vpxmedia-bulk-tbody');
    const sumEl = document.getElementById('vpxmedia-bulk-summary');
    const listBar = document.getElementById('vpxmedia-bulk-list-bar');

    vxmBulkCtx.planning = true;
    vxmBulkCtx.plan = null;
    vxmBulkCtx.selectedIds = new Set();
    if (planBtn) { planBtn.disabled = true; planBtn.textContent = 'Planning\u2026'; }
    if (listBar) listBar.style.display = 'none';
    if (sumEl) sumEl.innerHTML = '';
    if (tbody) tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">Scanning tables against VPinPlay Media library&hellip;</td></tr>';
    setVxmStatusBanner('vpxmedia-bulk-status', '', 'info');
    updateVpxMediaBulkExecButton();

    try {
      const res = await api('/api/vpxmedia/bulk-plan', {
        method: 'POST',
        body: JSON.stringify({
          stems: vxmBulkCtx.stems,
          media_types: mediaTypes,
          animated_policy: animatedPolicy,
          refresh_library: refreshLib,
          update_previously_synced: updateSynced,
          mirror_to_popper: mirrorToPopper,
          convert_for_popper: convertForPopper,
        }),
      });
      renderVpxMediaBulkPlan(res);
      if (res && res.has_ffmpeg === false && convertForPopper) {
        setVxmStatusBanner('vpxmedia-bulk-status', 'FFmpeg was not detected — .webp / .webm files will not be converted for Popper.', 'warn');
      }
    } catch (err) {
      if (tbody) tbody.innerHTML = `<tr><td colspan="5" style="color:var(--err); padding:14px;">${esc(err.message)}</td></tr>`;
      setVxmStatusBanner('vpxmedia-bulk-status', `Preview failed: ${err.message}`, 'err');
    } finally {
      vxmBulkCtx.planning = false;
      if (planBtn) { planBtn.disabled = false; planBtn.textContent = 'Preview Plan'; }
      updateVpxMediaBulkExecButton();
    }
  }

  async function executeVpxMediaBulk() {
    if (vxmBulkCtx.executing || vxmBulkCtx.planning) return;
    const allItems = (vxmBulkCtx.plan && Array.isArray(vxmBulkCtx.plan.items)) ? vxmBulkCtx.plan.items : [];
    const chosen = allItems.filter((it) => vxmBulkCtx.selectedIds.has(it.id));
    if (!chosen.length) return;

    const mirrorToPopper = Boolean(document.getElementById('vpxmedia-bulk-mirror')?.checked);
    const convertForPopper = Boolean(document.getElementById('vpxmedia-bulk-convert')?.checked);
    const planBtn = document.getElementById('btn-vpxmedia-bulk-plan');

    vxmBulkCtx.executing = true;
    if (planBtn) planBtn.disabled = true;
    updateVpxMediaBulkExecButton();
    setVxmStatusBanner('vpxmedia-bulk-status', `Downloading & installing ${chosen.length} media item(s)\u2026`, 'info');

    try {
      const res = await api('/api/vpxmedia/bulk-execute', {
        method: 'POST',
        body: JSON.stringify({
          items: chosen,
          mirror_to_popper: mirrorToPopper,
          convert_for_popper: convertForPopper,
        }),
      });
      const installed = Number(res.installed || 0);
      const converted = Number(res.converted || 0);
      const mirrored = Number(res.mirrored_popper || 0);
      const failed = Number(res.failed || 0);
      const summaryMsg = `VPinPlay Media complete — installed: ${installed}, converted: ${converted}, mirrored to Popper: ${mirrored}, failed: ${failed}.`;
      setVxmStatusBanner('vpxmedia-bulk-status', summaryMsg, failed > 0 ? 'warn' : 'ok');
      showBanner(summaryMsg, failed > 0 ? 'warn' : 'ok');
      vxmBulkCtx.selectedIds.clear();
      document.querySelectorAll('#vpxmedia-bulk-tbody .vxm-bulk-row-chk').forEach((c) => { c.checked = false; });
      refreshM109ScanSilent();
    } catch (err) {
      setVxmStatusBanner('vpxmedia-bulk-status', `Bulk install failed: ${err.message}`, 'err');
      showBanner(`VPinPlay Media bulk install failed: ${err.message}`, 'err');
    } finally {
      vxmBulkCtx.executing = false;
      if (planBtn) planBtn.disabled = false;
      updateVpxMediaBulkExecButton();
    }
  }

  async function openVpxMediaBulkModal(stems) {
    if (!vpxMediaStatus) {
      await loadVpxMediaStatus({ silent: true });
    }
    const st = vpxMediaStatus || {};
    vxmBulkCtx = {
      stems: Array.isArray(stems) ? stems : [],
      plan: null,
      selectedIds: new Set(),
      planning: false,
      executing: false,
    };

    const subEl = document.getElementById('vpxmedia-bulk-sub');
    const libBadge = document.getElementById('vpxmedia-bulk-lib-badge');
    const nokeyEl = document.getElementById('vpxmedia-bulk-nokey');
    const controlsEl = document.getElementById('vpxmedia-bulk-controls');
    const listBar = document.getElementById('vpxmedia-bulk-list-bar');
    const listWrap = document.getElementById('vpxmedia-bulk-list-wrap');
    const sumEl = document.getElementById('vpxmedia-bulk-summary');
    const tbody = document.getElementById('vpxmedia-bulk-tbody');
    const mirrorChk = document.getElementById('vpxmedia-bulk-mirror');
    const convertChk = document.getElementById('vpxmedia-bulk-convert');
    const updateSyncedChk = document.getElementById('vpxmedia-bulk-update-synced');
    const refreshLibChk = document.getElementById('vpxmedia-bulk-refresh-lib');

    if (subEl) {
      subEl.textContent = vxmBulkCtx.stems.length === 1
        ? `Target: "${vxmBulkCtx.stems[0]}"`
        : `Target: ${vxmBulkCtx.stems.length} selected/visible 10.9 table(s)`;
    }
    if (libBadge) {
      const cacheTables = Number(st.library_cache_tables || 0);
      if (cacheTables > 0) {
        libBadge.className = 'badge b-empty';
        libBadge.textContent = `Cached library: ${cacheTables} tables`;
        libBadge.style.display = 'inline-block';
      } else {
        libBadge.style.display = 'none';
      }
    }

    renderVpxMediaBulkTypeCheckboxes();
    const optMirror = document.getElementById('opt-vpxmedia_mirror_popper');
    const optConvert = document.getElementById('opt-vpxmedia_convert_for_popper');
    if (mirrorChk) mirrorChk.checked = optMirror ? Boolean(optMirror.checked) : Boolean(st.vpxmedia_mirror_popper ?? true);
    if (convertChk) convertChk.checked = optConvert ? Boolean(optConvert.checked) : Boolean(st.vpxmedia_convert_for_popper ?? true);
    if (updateSyncedChk) updateSyncedChk.checked = false;
    if (refreshLibChk) refreshLibChk.checked = false;

    setVxmStatusBanner('vpxmedia-bulk-status', '', 'info');
    if (sumEl) sumEl.innerHTML = '';
    if (listBar) listBar.style.display = 'none';
    if (tbody) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center; padding:18px;">Choose media types and options above, then click Preview Plan.</td></tr>';
    }

    const hasKey = Boolean(st.has_vpxmedia_api_key);
    if (nokeyEl) nokeyEl.style.display = hasKey ? 'none' : 'flex';
    if (controlsEl) controlsEl.style.display = hasKey ? '' : 'none';
    if (listWrap) listWrap.style.display = hasKey ? '' : 'none';
    updateVpxMediaBulkExecButton();

    document.getElementById('vpxmedia-bulk-modal')?.classList.add('open');
  }

  document.getElementById('btn-vpxmedia-bulk-close')?.addEventListener('click', closeVpxMediaBulkModal);
  document.getElementById('vpxmedia-bulk-modal')?.addEventListener('click', (ev) => {
    if (ev.target && ev.target.id === 'vpxmedia-bulk-modal') closeVpxMediaBulkModal();
  });
  document.getElementById('btn-vpxmedia-bulk-goto-settings')?.addEventListener('click', () => {
    closeVpxMediaBulkModal();
    focusSettingsVpxMediaBox({ focusKey: true });
  });
  document.getElementById('btn-vpxmedia-bulk-types-default')?.addEventListener('click', () => {
    renderVpxMediaBulkTypeCheckboxes();
  });
  document.getElementById('btn-vpxmedia-bulk-types-all')?.addEventListener('click', () => {
    document.querySelectorAll('#vpxmedia-bulk-types .vxm-bulk-type-cb').forEach((c) => { c.checked = true; });
  });
  document.getElementById('btn-vpxmedia-bulk-types-none')?.addEventListener('click', () => {
    document.querySelectorAll('#vpxmedia-bulk-types .vxm-bulk-type-cb').forEach((c) => { c.checked = false; });
  });
  document.getElementById('btn-vpxmedia-bulk-plan')?.addEventListener('click', runVpxMediaBulkPlan);
  document.getElementById('btn-vpxmedia-bulk-execute')?.addEventListener('click', executeVpxMediaBulk);
  document.getElementById('btn-vpxmedia-bulk-sel-all')?.addEventListener('click', () => {
    const items = (vxmBulkCtx.plan && Array.isArray(vxmBulkCtx.plan.items)) ? vxmBulkCtx.plan.items : [];
    items.forEach((it) => vxmBulkCtx.selectedIds.add(it.id));
    document.querySelectorAll('#vpxmedia-bulk-tbody .vxm-bulk-row-chk').forEach((c) => { c.checked = true; });
    updateVpxMediaBulkExecButton();
  });
  document.getElementById('btn-vpxmedia-bulk-sel-clear')?.addEventListener('click', () => {
    vxmBulkCtx.selectedIds.clear();
    document.querySelectorAll('#vpxmedia-bulk-tbody .vxm-bulk-row-chk').forEach((c) => { c.checked = false; });
    updateVpxMediaBulkExecButton();
  });
  document.getElementById('vpxmedia-bulk-chk-all')?.addEventListener('change', (ev) => {
    const checked = Boolean(ev.target.checked);
    const items = (vxmBulkCtx.plan && Array.isArray(vxmBulkCtx.plan.items)) ? vxmBulkCtx.plan.items : [];
    if (checked) items.forEach((it) => vxmBulkCtx.selectedIds.add(it.id));
    else vxmBulkCtx.selectedIds.clear();
    document.querySelectorAll('#vpxmedia-bulk-tbody .vxm-bulk-row-chk').forEach((c) => { c.checked = checked; });
    updateVpxMediaBulkExecButton();
  });

  document.getElementById('btn-quit').addEventListener('click', async () => {
    try {
      await api('/api/shutdown', { method: 'POST', body: '{}' });
      showBanner('Local server stopped. You can close this browser tab.', 'info');
      setBusy(true);
    } catch (_e) {
      showBanner('Server stopped.', 'info');
    }
  });

  init().catch(err => showBanner('Failed to initialize UI: ' + err.message, 'err'));
})();
