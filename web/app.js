(() => {
  'use strict';
  const token = document.querySelector('meta[name="local-app-token"]')?.content || '';
  const $ = (id) => document.getElementById(id);

  // The local server is leased by every open app tab. Normal tab/window close
  // releases immediately; periodic heartbeat is the fallback for a browser crash.
  const CLIENT_KEY = 'ppa-media-studio-client-id';
  let clientId = '';
  // Stable per tab across reloads; each loaded document gets a distinct pageId.
  // This prevents a delayed pagehide from the old document disconnecting its refresh.
  const pageId = (globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`).replace(/[^A-Za-z0-9_-]/g, '_');
  try { clientId = sessionStorage.getItem(CLIENT_KEY) || ''; } catch {}
  if (!/^[A-Za-z0-9_-]{12,128}$/.test(clientId)) {
    clientId = (globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`).replace(/[^A-Za-z0-9_-]/g, '_');
    try { sessionStorage.setItem(CLIENT_KEY, clientId); } catch {}
  }
  const clientHeaders = { 'Content-Type': 'application/json', 'X-Local-App-Token': token };
  let disconnectSent = false;
  function sendClientHeartbeat() {
    if (disconnectSent) return;
    fetch('/api/client/heartbeat', {
      method: 'POST', headers: clientHeaders, body: JSON.stringify({ client_id: clientId, page_id: pageId }),
      cache: 'no-store', credentials: 'same-origin'
    }).catch(() => {});
  }
  function sendClientDisconnect() {
    if (disconnectSent) return;
    disconnectSent = true;
    const payload = JSON.stringify({ client_id: clientId, page_id: pageId });
    // sendBeacon is designed for page-unload delivery and is more reliable than
    // a keepalive fetch when the user closes the whole browser window. The
    // one-time app token is accepted in the query string for this endpoint only.
    const beaconUrl = `/api/client/disconnect?token=${encodeURIComponent(token)}&client_id=${encodeURIComponent(clientId)}&page_id=${encodeURIComponent(pageId)}`;
    try {
      if (navigator.sendBeacon && navigator.sendBeacon(beaconUrl, new Blob([payload], { type: 'text/plain;charset=UTF-8' }))) return;
    } catch {}
    fetch('/api/client/disconnect', {
      method: 'POST', headers: clientHeaders, body: payload,
      cache: 'no-store', credentials: 'same-origin', keepalive: true
    }).catch(() => {});
  }
  sendClientHeartbeat();
  const clientHeartbeatTimer = setInterval(sendClientHeartbeat, 5000);
  window.addEventListener('pagehide', sendClientDisconnect, { capture: true });
  // Some Chromium shutdown paths dispatch beforeunload but omit pagehide; the
  // one-shot guard and document-specific page_id make both events safe.
  window.addEventListener('beforeunload', sendClientDisconnect, { capture: true });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') sendClientHeartbeat();
  });
  const state = {
    settings: {}, sourceInfo: null, b2Session: null, b2Previewed: false,
    activeJob: null, lastOutput: '', pollTimers: new Map(), homeJobs: new Map(), jobLogs: new Map(), jobLogCursors: new Map(), dependencyRows: [],
    externalAudioTracks: [], externalSubtitleTracks: [], sourceInfoPath: '',
    pressplay: { connected: false, apiUrl: '', privateBucket: '', storageReady: false, series: [], episodes: [], pairTimer: null },
    selectedEpisode: null, selectedDestination: '', pendingPublish: null, pendingSubtitleEpisodeId: '', pendingSubtitleFilename: '', subtitleLanguageEpisodeId: ''
  };
  const settingKeys = { ffmpeg: 'ffmpeg_path', ffprobe: 'ffprobe_path', shaka: 'shaka_path', b2: 'b2_path' };
  const pageTitles = { home: 'Overview', encoder: 'HLS/DASH Encoder', backblaze: 'Backblaze Upload', settings: 'Settings' };

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function toast(message, error = false) {
    const el = document.createElement('div');
    el.className = `toast${error ? ' error' : ''}`;
    el.textContent = message;
    $('toastRegion').appendChild(el);
    setTimeout(() => el.remove(), 5000);
  }
  function readableApiError(value) {
    if (typeof value === 'string' && value.trim()) return value;
    if (Array.isArray(value)) {
      const messages = value.map(item => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          const location = Array.isArray(item.loc) ? item.loc.filter(part => part !== 'body').join(' → ') : '';
          const message = typeof item.msg === 'string' ? item.msg : '';
          return [location, message].filter(Boolean).join(': ');
        }
        return '';
      }).filter(Boolean);
      if (messages.length) return messages.join('; ');
    }
    if (value && typeof value === 'object') {
      if (typeof value.message === 'string' && value.message.trim()) return value.message;
      if (typeof value.msg === 'string' && value.msg.trim()) return value.msg;
    }
    return '';
  }
  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set('X-Local-App-Token', token);
    if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
    const response = await fetch(path, { ...options, headers, cache: 'no-store' });
    let data;
    try { data = await response.json(); } catch { data = {}; }
    if (!response.ok) {
      const detail = readableApiError(data?.detail) || readableApiError(data?.message);
      const error = new Error(detail || `Request failed (${response.status})`);
      error.status = response.status;
      throw error;
    }
    return data;
  }
  let shutdownSequenceStarted = false;
  let shutdownExitAccepted = false;
  let shutdownPollTimer = null;
  const shutdownDelay = (ms) => new Promise(resolve => setTimeout(resolve, ms));

  async function notifyNativeHostShutdownComplete() {
    const bridge = window.pywebview?.api?.shutdown_complete;
    if (typeof bridge === 'function') {
      try { await bridge(); return true; } catch (error) { console.warn('Native shutdown notification failed:', error); }
    }
    $('shutdownTitle').textContent = 'Shutdown complete';
    $('shutdownMessage').textContent = 'All application-managed processes have stopped. You may now close this window.';
    $('shutdownPhase').textContent = 'All processes stopped';
    $('shutdownCount').textContent = '0 running';
    $('shutdownProgress').style.width = '100%';
    return false;
  }

  async function pollShutdownStatus() {
    const startedAt = Date.now();
    let serverWasReachable = false;
    let failuresAfterExit = 0;
    while (Date.now() - startedAt < 120000) {
      try {
        const statusController = new AbortController();
        const statusTimeout = setTimeout(() => statusController.abort(), 3500);
        let status;
        try {
          status = await api('/api/shutdown/status', { signal: statusController.signal });
        } finally {
          clearTimeout(statusTimeout);
        }
        serverWasReachable = true;
        failuresAfterExit = 0;
        const phase = status.phase || 'stopping_processes';
        const pct = phase === 'requested' ? 18 : phase === 'stopping_processes' ? 46 : phase === 'releasing_resources' ? 82 : phase === 'complete' ? 100 : 28;
        $('shutdownProgress').style.width = `${pct}%`;
        $('shutdownPhase').textContent = status.detail || 'Stopping application processes…';
        const count = Number(status.active_processes || 0);
        $('shutdownCount').textContent = `${count} running`;
        if (phase === 'complete' && count === 0) {
          $('shutdownTitle').textContent = 'Everything is safely closed';
          $('shutdownMessage').textContent = 'All application-managed processes have stopped and temporary resources have been released.';
          await shutdownDelay(700);
          await notifyNativeHostShutdownComplete();
          return;
        }
      } catch (error) {
        failuresAfterExit += 1;
        // A successful /api/exit followed by an unavailable local API means
        // Uvicorn has stopped. The Go launcher is waiting for this host close.
        if (shutdownExitAccepted && (serverWasReachable || failuresAfterExit >= 2)) {
          $('shutdownTitle').textContent = 'Everything is safely closed';
          $('shutdownMessage').textContent = 'The local server has stopped. The launcher is completing the final process check.';
          $('shutdownPhase').textContent = 'Local server stopped';
          $('shutdownCount').textContent = '0 server processes';
          $('shutdownProgress').style.width = '100%';
          await shutdownDelay(900);
          await notifyNativeHostShutdownComplete();
          return;
        }
      }
      await shutdownDelay(450);
    }
    $('shutdownTitle').textContent = 'Shutdown is taking longer than expected';
    $('shutdownMessage').textContent = 'The application is still waiting for a process to stop. Keep this window open; the launcher will not start the update until cleanup finishes.';
    $('shutdownPhase').textContent = 'Still waiting for processes';
    $('shutdownCount').textContent = 'Check application-startup.log';
  }

  function beginApplicationShutdown(reason = 'user') {
    if (shutdownSequenceStarted) return;
    shutdownSequenceStarted = true;
    disconnectSent = true;
    clearInterval(clientHeartbeatTimer);
    const overlay = $('shutdownOverlay');
    overlay.classList.add('active');
    overlay.setAttribute('aria-hidden', 'false');
    document.body.setAttribute('data-shutting-down', 'true');
    $('shutdownPhase').textContent = reason === 'window-close' ? 'Closing window safely…' : 'Preparing to close…';
    $('shutdownMessage').textContent = 'Stopping encoder, packager, uploader, and background tasks before closing the application.';
    $('shutdownProgress').style.width = '12%';
    $('shutdownCount').textContent = 'Checking processes';
    (async () => {
      // Give WebView2 two paint opportunities so the shutdown page is visible
      // before any network request or backend process cleanup begins.
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const exitController = new AbortController();
      const exitTimeout = setTimeout(() => exitController.abort(), 5000);
      try {
        await api('/api/exit', {
          method: 'POST', body: JSON.stringify({ reason }), signal: exitController.signal
        });
        shutdownExitAccepted = true;
      } catch (error) {
        // If server is already stopping, the subsequent health/status checks
        // below will confirm that it is no longer accepting requests.
        console.warn('Shutdown request did not receive a response:', error);
        // A client-side timeout does not prove the backend accepted shutdown.
        // Keep the overlay visible and let the status endpoint confirm progress.
        shutdownExitAccepted = error?.name !== 'AbortError';
        if (!shutdownExitAccepted) {
          $('shutdownPhase').textContent = 'Waiting for the local shutdown service…';
          $('shutdownMessage').textContent = 'The shutdown request timed out. The window will stay open while the app checks whether cleanup started.';
        }
      } finally {
        clearTimeout(exitTimeout);
      }
      await pollShutdownStatus();
    })();
  }

  // The native host calls this when the user clicks the title-bar X. Returning
  // False from its close event keeps the WebView open until this sequence ends.
  window.PPA_BEGIN_SHUTDOWN = beginApplicationShutdown;

  function showPage(name) {
    document.querySelectorAll('.page').forEach(el => el.classList.toggle('active', el.id === `page-${name}`));
    document.querySelectorAll('.nav-item[data-page]').forEach(el => el.classList.toggle('active', el.dataset.page === name));
    $('pageTitle').textContent = pageTitles[name] || 'PressPlayAnime Media Studio';
    if (name === 'settings') refreshDependencies().catch(err => toast(err.message, true));
    if (name === 'home') updateHomeDependencySummary();
  }
  document.querySelectorAll('[data-page]').forEach(el => el.addEventListener('click', () => showPage(el.dataset.page)));
  document.querySelectorAll('[data-goto]').forEach(el => el.addEventListener('click', () => showPage(el.dataset.goto)));

  async function pickerApi(path) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 310000);
    try {
      return await api(path, { signal: controller.signal });
    } catch (error) {
      if (error?.name === 'AbortError') throw new Error('The Windows selection window took too long to respond. It was cancelled; click Browse again to retry.');
      throw error;
    } finally { clearTimeout(timer); }
  }
  function pickerQuery(kind, initialPath = '') {
    const params = new URLSearchParams({ kind });
    if (typeof initialPath === 'string' && initialPath.trim()) params.set('initial_path', initialPath.trim());
    return params.toString();
  }
  async function browse(kind, initialPath = '') {
    const result = await pickerApi(`/api/browse?${pickerQuery(kind, initialPath)}`);
    if (typeof result?.path !== 'string') throw new Error('The Windows picker returned an invalid folder/file path. Please try Browse again.');
    return result.path;
  }
  async function browseTrackFiles(kind, initialPath = '') {
    const result = await pickerApi(`/api/browse/tracks?${pickerQuery(kind, initialPath)}`);
    if (!Array.isArray(result?.paths)) throw new Error('The Windows file picker returned an invalid selection. Please try Browse again.');
    return result.paths.filter(path => typeof path === 'string' && path.trim());
  }
  function fileStem(path) {
    const leaf = String(path || '').split(/[\\/]/).pop() || 'External track';
    return leaf.replace(/\.[^.]+$/, '') || leaf;
  }
  // Native Windows pickers are modal. Keep a single app-wide guard so even
  // rapid clicks or multiple tabs cannot open overlapping picker windows.
  let nativePickerBusy = false;
  async function withNativePicker(button, action) {
    if (nativePickerBusy) {
      toast('A file or folder selection window is already opening. Finish or cancel that window before trying another Browse button.', true);
      return;
    }
    nativePickerBusy = true;
    const wasDisabled = button?.disabled ?? false;
    const oldText = button?.textContent;
    if (button) { button.disabled = true; button.setAttribute('aria-busy', 'true'); button.textContent = 'Opening…'; }
    try { return await action(); }
    catch (error) {
      if (error?.status === 409) throw new Error('Another PressPlayAnime selection window is already open. Finish or cancel it, then try again.');
      throw error;
    }
    finally {
      nativePickerBusy = false;
      if (button?.isConnected) {
        button.disabled = wasDisabled;
        button.removeAttribute('aria-busy');
        button.textContent = oldText ?? 'Browse';
      }
    }
  }
  function normalizedSourceKey(path) {
    return String(path || '').trim().replace(/\\/g, '/').toLowerCase();
  }
  function updateInputSource(path) {
    const next = normalizedSourceKey(path);
    if (state.sourceInfoPath && next && next !== state.sourceInfoPath) {
      state.externalAudioTracks = [];
      state.externalSubtitleTracks = [];
      state.sourceInfo = null;
      $('trackPanel').classList.add('hidden');
      $('encodeJobPanel').classList.add('hidden');
      renderExternalTracks();
      toast('External audio and subtitle additions were cleared because the source video changed.');
    }
    if (next) state.sourceInfoPath = next;
  }
  $('inputFile').addEventListener('change', () => updateInputSource($('inputFile').value));
  $('inputFile').addEventListener('input', () => updateInputSource($('inputFile').value));

  function bindBrowse(buttonId, kind, targetId, afterSelect = null, initialPathProvider = null) {
    const button = $(buttonId);
    button.addEventListener('click', async () => {
      try {
        await withNativePicker(button, async () => {
          const initialPath = initialPathProvider ? initialPathProvider() : $(targetId).value.trim();
          const path = await browse(kind, initialPath);
          if (path) {
            $(targetId).value = path;
            if (afterSelect) afterSelect(path);
          }
        });
      } catch (err) { toast(err.message, true); }
    });
  }
  let desktopUpdatePollTimer = null;
  function renderDesktopUpdateStatus(snapshot) {
    if (!snapshot || typeof snapshot !== 'object') return;
    const status = String(snapshot.status || 'idle');
    const progress = Math.max(0, Math.min(100, Number(snapshot.progress) || 0));
    const detail = String(snapshot.detail || 'The app checks for updates before opening.');
    const version = String(snapshot.current_version || 'local build');
    $('desktopUpdateVersion').textContent = `Installed version ${version}${snapshot.available_version ? ` · latest ${snapshot.available_version}` : ''}`;
    $('desktopUpdateMessage').textContent = status === 'ready'
      ? `Version ${snapshot.available_version || 'new'} is ready to install. Close the app to finish.`
      : status === 'current'
        ? `You're up to date${snapshot.available_version ? ` · latest ${snapshot.available_version}` : ''}.`
        : status === 'failed'
          ? `Update check failed. ${snapshot.error || detail}`
          : status === 'disabled'
            ? 'Automatic updates are not configured for this build.'
            : status === 'unavailable'
              ? 'Update controls are available in the packaged Windows desktop app.'
              : detail;
    $('desktopUpdateDetail').textContent = detail;
    $('desktopUpdateProgressBar').style.width = `${progress}%`;
    $('desktopUpdateProgressText').textContent = `${progress}%`;
    $('desktopUpdateProgressTrack').setAttribute('aria-valuenow', String(progress));
    $('desktopUpdateDot').className = `update-status-dot ${status}`;
    $('checkDesktopUpdates').disabled = ['checking', 'downloading', 'verifying', 'ready', 'disabled', 'unavailable'].includes(status);
    $('checkDesktopUpdates').textContent = status === 'ready' ? 'Update ready' : (['checking', 'downloading', 'verifying'].includes(status) ? 'Checking…' : 'Check for updates');
  }
  async function refreshDesktopUpdateStatus(continuePolling = true) {
    try {
      const snapshot = await api('/api/desktop-update');
      renderDesktopUpdateStatus(snapshot);
      if (continuePolling && ['checking', 'downloading', 'verifying'].includes(snapshot.status)) {
        clearTimeout(desktopUpdatePollTimer);
        desktopUpdatePollTimer = setTimeout(() => refreshDesktopUpdateStatus(true), 650);
      } else {
        clearTimeout(desktopUpdatePollTimer);
        desktopUpdatePollTimer = null;
      }
      return snapshot;
    } catch (error) {
      $('desktopUpdateMessage').textContent = error.message;
      $('desktopUpdateDot').className = 'update-status-dot failed';
      $('checkDesktopUpdates').disabled = false;
      return null;
    }
  }
  $('checkDesktopUpdates').addEventListener('click', async () => {
    const button = $('checkDesktopUpdates');
    button.disabled = true;
    button.textContent = 'Checking…';
    try {
      await api('/api/desktop-update/check', { method: 'POST', body: '{}' });
      await refreshDesktopUpdateStatus(true);
    } catch (error) {
      toast(error.message, true);
      button.disabled = false;
      button.textContent = 'Check for updates';
      await refreshDesktopUpdateStatus(false);
    }
  });

  async function loadSettings() {
    state.settings = await api('/api/settings');
    $('workRoot').value = state.settings.work_root || '';
    $('outputRoot').value = state.settings.output_root || '';
    $('installRoot').value = state.settings.tools_install_root || '';
    $('settingsWorkRoot').value = state.settings.work_root || '';
    $('settingsOutputRoot').value = state.settings.output_root || '';
    return state.settings;
  }
  function currentSettingsFromForm() {
    const values = { ...state.settings };
    values.work_root = $('settingsWorkRoot').value.trim() || $('workRoot').value.trim();
    values.output_root = $('settingsOutputRoot').value.trim() || $('outputRoot').value.trim();
    values.tools_install_root = $('installRoot').value.trim();
    for (const [id, key] of Object.entries(settingKeys)) {
      const field = $(`dep-path-${id}`);
      if (field) values[key] = field.value.trim();
    }
    return values;
  }
  async function saveSettings(showMessage = true) {
    const values = currentSettingsFromForm();
    const saved = await api('/api/settings', { method: 'PUT', body: JSON.stringify(values) });
    state.settings = saved.settings;
    $('workRoot').value = state.settings.work_root || '';
    $('outputRoot').value = state.settings.output_root || '';
    $('settingsWorkRoot').value = state.settings.work_root || '';
    $('settingsOutputRoot').value = state.settings.output_root || '';
    if (showMessage) toast('Settings saved locally.');
    return saved.settings;
  }
  $('saveSettings').addEventListener('click', async () => {
    try { await saveSettings(); await refreshDependencies(); }
    catch (err) { toast(err.message, true); }
  });
  $('saveFolders').addEventListener('click', async () => {
    try { await saveSettings(); }
    catch (err) { toast(err.message, true); }
  });
  $('browseInstallRoot').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    try { await withNativePicker(button, async () => { const path = await browse('folder', $('installRoot').value.trim()); if (path) $('installRoot').value = path; }); }
    catch (err) { toast(err.message, true); }
  });
  bindBrowse('browseInput', 'video', 'inputFile', (path) => updateInputSource(path));
  bindBrowse('browseWork', 'folder', 'workRoot');
  bindBrowse('browseOutput', 'folder', 'outputRoot');
  bindBrowse('browseSettingsWork', 'folder', 'settingsWorkRoot');
  bindBrowse('browseSettingsOutput', 'folder', 'settingsOutputRoot');
  bindBrowse('browseB2Source', 'folder', 'b2Source', () => invalidateB2Preview(), () => $('b2Source').value.trim() || $('outputRoot').value.trim() || $('inputFile').value.trim());

  async function refreshDependencies() {
    $('dependencyList').innerHTML = '<div class="loading-row">Checking configured executable paths…</div>';
    const data = await api('/api/dependencies');
    if (!$('installRoot').value) $('installRoot').value = data.install_root || '';
    state.dependencyRows = data.dependencies || [];
    renderDependencies(state.dependencyRows);
    updateHomeDependencySummary();
  }
  function renderDependencies(rows) {
    const container = $('dependencyList');
    container.innerHTML = '';
    rows.forEach(dep => {
      const key = dep.id;
      const isFfprobe = key === 'ffprobe';
      const card = document.createElement('div');
      card.className = 'dependency-card';
      const stateText = dep.test_ok ? 'READY · TEST PASSED' : (dep.exists ? 'CHECK REQUIRED' : 'NOT INSTALLED');
      card.innerHTML = `
        <div class="dependency-head"><div class="dependency-label">${escapeHtml(dep.label)}</div><span class="dep-state ${dep.test_ok ? 'ready' : ''}">${stateText}</span></div>
        <div class="dep-path">${escapeHtml(dep.path || 'No executable path configured')}</div>
        ${dep.version ? `<div class="dep-version">${escapeHtml(dep.version)}</div>` : ''}
        <div class="dep-actions">
          <button class="btn btn-secondary" data-dep-browse="${key}">Browse executable</button>
          <button class="btn btn-secondary" data-dep-test="${key}">Test</button>
          ${isFfprobe ? '<button class="btn btn-secondary" data-dep-install="ffmpeg">Install FFmpeg + FFprobe bundle</button>' : `<button class="btn btn-primary" data-dep-install="${escapeHtml(dep.install_id)}">${dep.exists ? 'Reinstall / update' : 'Download & install'}</button>`}
        </div>
        ${isFfprobe ? '<div class="dep-test">FFprobe is supplied in the same Windows package as FFmpeg.</div>' : ''}
        <div class="dep-test" id="dep-result-${key}">${dep.test_ok ? 'Executable found and responded to its version/help check.' : 'Choose a path manually or use automatic installation.'}</div>`;
      container.appendChild(card);
    });
    container.querySelectorAll('[data-dep-browse]').forEach(button => button.addEventListener('click', async () => {
      try {
        await withNativePicker(button, async () => {
          const path = await browse('executable', currentSettingsFromForm()[settingKeys[button.dataset.depBrowse]] || '');
          if (path) {
            const dep = button.dataset.depBrowse;
            const values = currentSettingsFromForm();
            values[settingKeys[dep]] = path;
            await api('/api/settings', { method: 'PUT', body: JSON.stringify(values) });
            state.settings = values;
            await refreshDependencies();
          }
        });
      } catch (err) { toast(err.message, true); }
    }));
    container.querySelectorAll('[data-dep-test]').forEach(button => button.addEventListener('click', async () => {
      const dep = button.dataset.depTest;
      try {
        await saveSettings(false);
        const result = await api('/api/settings/test', { method: 'POST', body: JSON.stringify({ dependency: dep }) });
        $(`dep-result-${dep}`).textContent = result.ok ? `Test passed: ${result.output.split('\n')[0]}` : `Test failed (exit ${result.exit_code}): ${result.output}`;
        toast(result.ok ? `${dep} test passed.` : `${dep} test failed.`, !result.ok);
        await refreshDependencies();
      } catch (err) { toast(err.message, true); }
    }));
    container.querySelectorAll('[data-dep-install]').forEach(button => button.addEventListener('click', async () => {
      const dep = button.dataset.depInstall;
      try {
        await saveSettings(false);
        const result = await api('/api/dependencies/install', { method: 'POST', body: JSON.stringify({ dependency: dep, install_root: $('installRoot').value.trim() }) });
        toast(`Installing ${dep === 'ffmpeg' ? 'FFmpeg + FFprobe' : dep === 'shaka' ? 'Shaka Packager' : 'Backblaze B2 CLI'}…`);
        await pollJob(result.job_id, 'dependency');
        await refreshDependencies();
      } catch (err) { toast(err.message, true); }
    }));
  }
  async function updateHomeDependencySummary() {
    try {
      if (!state.dependencyRows.length) {
        const d = await api('/api/dependencies');
        state.dependencyRows = d.dependencies || [];
      }
      const ready = state.dependencyRows.filter(x => x.test_ok).length;
      $('dependencySummary').textContent = `${ready} of 4 dependencies ready`;
    } catch { $('dependencySummary').textContent = 'Dependency status unavailable'; }
  }
  $('refreshDependencies').addEventListener('click', () => refreshDependencies().then(() => toast('Dependency status refreshed.')).catch(err => toast(err.message, true)));

  function renderSourceSummary(info) {
    const v = info.video || {};
    $('sourceSummary').innerHTML = `<div class="source-stats"><div class="eyebrow">SOURCE DETECTED</div><div class="source-file">${escapeHtml(info.file_name)}</div><div class="stats-grid"><div class="stat"><span>Resolution</span><strong>${escapeHtml(v.width)} × ${escapeHtml(v.height)}</strong></div><div class="stat"><span>Video codec</span><strong>${escapeHtml(v.codec)}</strong></div><div class="stat"><span>Duration</span><strong>${escapeHtml(v.duration)}</strong></div><div class="stat"><span>Frame rate</span><strong>${escapeHtml(v.fps || 'Unknown')}</strong></div></div><div class="eyebrow">SOURCE-LIMITED RENDITIONS</div><div>${(info.rungs || '').split(' + ').map(x => `<span class="rung-pill">${escapeHtml(x)}</span>`).join('') || '<span class="muted small">No standard rung available.</span>'}</div><div class="help">${info.audio_count} audio track(s) · ${info.subtitle_count} subtitle track(s)</div></div>`;
  }
  function renderExternalTracks() {
    const audioHost = $('externalAudioTracks');
    const subtitleHost = $('externalSubtitleTracks');
    audioHost.innerHTML = state.externalAudioTracks.length ? state.externalAudioTracks.map((track, index) => `
      <div class="track-row external-track-row">
        <div class="track-top"><span class="track-name">External audio · ${escapeHtml(track.name || fileStem(track.path))}</span><button class="btn btn-secondary btn-small" type="button" data-remove-ext-audio="${index}">Remove</button></div>
        <div class="track-file-path">${escapeHtml(track.path)}</div>
        <div class="track-fields track-fields-labelled"><label class="track-field"><span>Display name</span><input data-ext-audio-index="${index}" data-field="name" value="${escapeHtml(track.name)}" aria-label="External audio display name"></label><label class="track-field"><span>Language code</span><input data-ext-audio-index="${index}" data-field="language" value="${escapeHtml(track.language)}" list="trackLanguageCodes" maxlength="3" placeholder="eng" aria-label="External audio language code"></label></div>
        <div class="track-help">Set the language of this audio track. Its timeline is assumed to start with the video.</div>
      </div>`).join('') : '<div class="muted small">No external audio added. All audio tracks embedded in the source video will be used.</div>';
    subtitleHost.innerHTML = state.externalSubtitleTracks.length ? state.externalSubtitleTracks.map((track, index) => `
      <div class="track-row external-track-row">
        <div class="track-top"><span class="track-name">External subtitle · ${escapeHtml(track.name || fileStem(track.path))}</span><button class="btn btn-secondary btn-small" type="button" data-remove-ext-subtitle="${index}">Remove</button></div>
        <div class="track-file-path">${escapeHtml(track.path)}</div>
        <div class="track-fields track-fields-labelled"><label class="track-field"><span>Display name</span><input data-ext-subtitle-index="${index}" data-field="name" value="${escapeHtml(track.name)}" aria-label="External subtitle display name"></label><label class="track-field"><span>Language code</span><input data-ext-subtitle-index="${index}" data-field="language" value="${escapeHtml(track.language)}" list="trackLanguageCodes" maxlength="3" placeholder="eng" aria-label="External subtitle language code"></label></div>
        <div class="track-help">Language describes the subtitle text. The file's timestamps are preserved.</div>
      </div>`).join('') : '<div class="muted small">No external subtitles added. Embedded subtitles will be used when available.</div>';
    audioHost.querySelectorAll('[data-remove-ext-audio]').forEach(button => button.addEventListener('click', () => {
      state.externalAudioTracks.splice(Number(button.dataset.removeExtAudio), 1); renderExternalTracks(); updateTrackCount();
    }));
    subtitleHost.querySelectorAll('[data-remove-ext-subtitle]').forEach(button => button.addEventListener('click', () => {
      state.externalSubtitleTracks.splice(Number(button.dataset.removeExtSubtitle), 1); renderExternalTracks(); updateTrackCount();
    }));
    updateTrackCount();
  }
  function updateTrackCount() {
    if (!$('trackCount')) return;
    const embeddedAudio = state.sourceInfo?.audio_tracks?.length || 0;
    const embeddedSubs = state.sourceInfo?.subtitle_tracks?.length || 0;
    $('trackCount').textContent = `${embeddedAudio + state.externalAudioTracks.length} audio · ${embeddedSubs + state.externalSubtitleTracks.length} subtitles (${state.externalAudioTracks.length + state.externalSubtitleTracks.length} external)`;
  }
  $('addExternalAudio').addEventListener('click', async (event) => {
    try { await withNativePicker(event.currentTarget, async () => {
      const paths = (await browseTrackFiles('audio', $('b2Source').value.trim() || $('outputRoot').value.trim() || $('inputFile').value.trim())).filter(path => typeof path === 'string' && path.trim());
      const known = new Set(state.externalAudioTracks.map(x => x.path.toLowerCase()));
      for (const path of paths) if (!known.has(path.toLowerCase())) {
        state.externalAudioTracks.push({ path, name: fileStem(path), language: '' }); known.add(path.toLowerCase());
      }
      renderExternalTracks();
      if (paths.length) toast(`${paths.length} external audio file(s) added. Set each language before encoding.`);
    }); } catch (err) { toast(err.message, true); }
  });
  $('addExternalSubtitles').addEventListener('click', async (event) => {
    try { await withNativePicker(event.currentTarget, async () => {
      const paths = (await browseTrackFiles('subtitle', $('b2Source').value.trim() || $('outputRoot').value.trim() || $('inputFile').value.trim())).filter(path => typeof path === 'string' && path.trim());
      const known = new Set(state.externalSubtitleTracks.map(x => x.path.toLowerCase()));
      for (const path of paths) if (!known.has(path.toLowerCase())) {
        state.externalSubtitleTracks.push({ path, name: fileStem(path), language: '' }); known.add(path.toLowerCase());
      }
      renderExternalTracks();
      if (paths.length) toast(`${paths.length} external subtitle file(s) added. Set each language before encoding.`);
    }); } catch (err) { toast(err.message, true); }
  });

  function renderTracks(info) {
    $('trackPanel').classList.remove('hidden');
    updateTrackCount();
    $('audioTracks').innerHTML = info.audio_tracks.length ? info.audio_tracks.map(track => `
      <div class="track-row"><div class="track-top"><span class="track-name">Audio ${track.index + 1} · ${escapeHtml(track.codec || 'unknown')}</span><span class="track-index">Stream ${escapeHtml(track.stream_index)}</span></div><div class="track-fields track-fields-labelled"><label class="track-field"><span>Display name</span><input data-audio-index="${track.index}" data-field="name" aria-label="Audio track display name" placeholder="e.g. English Main Audio" value="${escapeHtml(track.name)}"></label><label class="track-field"><span>Language code</span><input data-audio-index="${track.index}" data-field="language" aria-label="Audio language code" list="trackLanguageCodes" placeholder="eng" maxlength="3" value="${escapeHtml(track.language)}"></label></div><div class="track-help">Use a three-letter ISO 639-2 code such as eng, jpn, spa, fra, or deu.</div></div>`).join('') : '<div class="muted small">No audio streams detected.</div>';
    $('subtitleTracks').innerHTML = info.subtitle_tracks.length ? info.subtitle_tracks.map(track => `
      <div class="track-row"><div class="track-top"><span class="track-name">Subtitle ${track.index + 1} · ${escapeHtml(track.format_name || track.codec || 'unknown')}</span><span class="track-index">Stream ${escapeHtml(track.stream_index)} · ${escapeHtml(track.codec_type || 'subtitle')}</span></div><div class="track-fields track-fields-labelled"><label class="track-field"><span>Display name</span><input data-sub-index="${track.index}" data-field="name" aria-label="Subtitle track display name" placeholder="e.g. English Full Subtitles" value="${escapeHtml(track.name)}"></label><label class="track-field"><span>Language code</span><input data-sub-index="${track.index}" data-field="language" aria-label="Subtitle language code" list="trackLanguageCodes" placeholder="eng" maxlength="3" value="${escapeHtml(track.language)}"></label></div><div class="track-help">Language describes the subtitle text. Use a three-letter ISO 639-2 code such as eng, jpn, spa, fra, or deu.</div><div class="track-detection">${escapeHtml(track.detection_method || 'FFprobe subtitle stream')}${track.codec_tag ? ` · tag ${escapeHtml(track.codec_tag)}` : ''}</div>${track.supported ? '<div class="track-conversion">On encode: normalized to WebVTT · HLS .vtt + DASH wvtt · selected name and language are written to both manifests</div>' : ''}${track.warning ? `<div class="track-warning">${escapeHtml(track.warning)}</div>` : ''}</div>`).join('') : '<div class="muted small">No embedded subtitle streams were reported by FFprobe.</div>';
    const unknownData = info.unclassified_data_streams || [];
    const diagnostics = $('subtitleDiagnostics');
    if (unknownData.length) {
      diagnostics.innerHTML = `<div class="subtitle-diagnostic"><strong>Unclassified data stream${unknownData.length === 1 ? '' : 's'} found</strong><span>These were not automatically treated as subtitles. Check their codec tags and handler names:</span>${unknownData.map(stream => `<div class="diagnostic-line">Stream ${escapeHtml(stream.stream_index)} · ${escapeHtml(stream.codec_type)} · ${escapeHtml(stream.codec)}${stream.codec_tag ? ` · tag ${escapeHtml(stream.codec_tag)}` : ''}${stream.handler ? ` · ${escapeHtml(stream.handler)}` : ''}</div>`).join('')}</div>`;
    } else if (!info.subtitle_tracks.length) {
      diagnostics.innerHTML = '<div class="subtitle-diagnostic"><strong>No subtitle track found</strong><span>FFprobe did not report an embedded subtitle stream in this file. If the MP4 is expected to contain SRT subtitles, check the file with FFprobe or upload a short sample so its stream metadata can be inspected.</span></div>';
    } else { diagnostics.innerHTML = ''; }
    renderExternalTracks();
  }
  $('inspectSource').addEventListener('click', async () => {
    const input = $('inputFile').value.trim();
    if (!input) return toast('Choose an input video first.', true);
    updateInputSource(input);
    try {
      $('inspectSource').disabled = true;
      $('inspectSource').textContent = 'Inspecting…';
      const info = await api('/api/probe', { method: 'POST', body: JSON.stringify({ input_file: input }) });
      state.sourceInfo = info;
      renderSourceSummary(info);
      renderTracks(info);
      toast('Source inspection completed.');
    } catch (err) { toast(err.message, true); }
    finally { $('inspectSource').disabled = false; $('inspectSource').innerHTML = 'Inspect source <span>→</span>'; }
  });
  function getTrackPayload() {
    const audio = (state.sourceInfo?.audio_tracks || []).map(track => {
      const name = document.querySelector(`[data-audio-index="${track.index}"][data-field="name"]`);
      const language = document.querySelector(`[data-audio-index="${track.index}"][data-field="language"]`);
      return { ...track, name: name?.value.trim() || track.name, language: language?.value.trim() || track.language };
    });
    const subtitles = (state.sourceInfo?.subtitle_tracks || []).map(track => {
      const name = document.querySelector(`[data-sub-index="${track.index}"][data-field="name"]`);
      const language = document.querySelector(`[data-sub-index="${track.index}"][data-field="language"]`);
      return { ...track, name: name?.value.trim() || track.name, language: language?.value.trim() || track.language };
    });
    const externalAudio = state.externalAudioTracks.filter(track => typeof track?.path === 'string' && track.path.trim()).map((track, index) => {
      const name = document.querySelector(`[data-ext-audio-index="${index}"][data-field="name"]`);
      const language = document.querySelector(`[data-ext-audio-index="${index}"][data-field="language"]`);
      return { ...track, name: name?.value.trim() || track.name, language: language?.value.trim() || '' };
    });
    const externalSubtitles = state.externalSubtitleTracks.filter(track => typeof track?.path === 'string' && track.path.trim()).map((track, index) => {
      const name = document.querySelector(`[data-ext-subtitle-index="${index}"][data-field="name"]`);
      const language = document.querySelector(`[data-ext-subtitle-index="${index}"][data-field="language"]`);
      return { ...track, name: name?.value.trim() || track.name, language: language?.value.trim() || '' };
    });
    return { audio, subtitles, externalAudio, externalSubtitles };
  }
  $('startEncode').addEventListener('click', async () => {
    if (!state.sourceInfo) return toast('Inspect the source before encoding.', true);
    const work = $('workRoot').value.trim(), output = $('outputRoot').value.trim();
    if (!work || !output) return toast('Choose both a working directory and an output directory.', true);
    try {
      $('startEncode').disabled = true;
      $('settingsWorkRoot').value = work;
      $('settingsOutputRoot').value = output;
      await saveSettings(false);
      const tracks = getTrackPayload();
      const allTracks = [...tracks.audio, ...tracks.subtitles.filter(track => track.supported || track.codec_type === 'subtitle'), ...tracks.externalAudio, ...tracks.externalSubtitles];
      const missingLanguage = allTracks.find(track => {
        const code = String(track.language || '').trim().toLowerCase();
        return !/^[a-z]{2,3}$/.test(code) || ['und', 'unknown', 'n/a'].includes(code);
      });
      if (missingLanguage) throw new Error(`Set a real 2- or 3-letter language code for every included audio/subtitle track. 'und' is not accepted. Track: ${missingLanguage.name || missingLanguage.path || 'Unnamed track'}. Example: eng or jpn.`);
      const unnamedSubtitle = tracks.subtitles.find(track => track.supported && !String(track.name || '').trim());
      if (unnamedSubtitle) throw new Error('Enter a display name for every supported subtitle track.');
      const result = await api('/api/encode', { method: 'POST', body: JSON.stringify({ input_file: $('inputFile').value.trim(), work_root: work, output_root: output, duration_seconds: Number(state.sourceInfo?.video?.duration_seconds || 0), audio_tracks: tracks.audio, subtitle_tracks: tracks.subtitles, external_audio_tracks: tracks.externalAudio, external_subtitle_tracks: tracks.externalSubtitles }) });
      $('encodeJobPanel').classList.remove('hidden');
      showJobInPanel('encodeJobMount', 'encodeStatus', { status:'queued', stage:'Queued', progress:0, logs:[] });
      showPage('encoder');
      await pollJob(result.job_id, 'encode');
    } catch (err) { $('startEncode').disabled = false; toast(err.message, true); }
  });

  function showJobInPanel(mountId, statusId, job) {
    const mount = typeof mountId === 'string' ? $(mountId) : mountId;
    if (!mount) return;
    const statusNode = statusId ? $(statusId) : null;
    if (statusNode) statusNode.textContent = (job.status || 'queued').toUpperCase();
    const logs = (job.logs || []).slice(-120);
    const percent = Math.max(0, Math.min(100, Number(job.progress || 0)));
    const isActive = ['queued', 'running'].includes(job.status);
    mount.innerHTML = `<div class="job-progress"><div class="job-progress-top"><span>${escapeHtml(job.description || job.kind || 'Task')}</span><strong>${Math.round(percent)}%</strong></div><div class="progress-track${isActive ? ' is-active' : ''}" role="progressbar" aria-label="${escapeHtml(job.description || 'Task')} progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(percent)}"><div class="progress-fill" style="width:${percent}%"></div></div><div class="job-stage">${escapeHtml(job.stage || 'Working…')}${job.stage_progress ? ' · ' + escapeHtml(job.stage_progress) : ''}</div></div><div class="job-logs">${logs.map(item => `<div class="job-log-line"><span class="job-log-time">${escapeHtml(item.time)}</span>${escapeHtml(item.text)}</div>`).join('') || '<div class="job-log-line">Waiting for process output…</div>'}</div>${job.output_path ? `<div class="output-link">Output folder: ${escapeHtml(job.output_path)}</div><button class="btn btn-secondary" data-use-output="${escapeHtml(job.output_path)}">Use this folder for B2 upload</button>` : ''}`;
    const useBtn = mount.querySelector('[data-use-output]');
    useBtn?.addEventListener('click', () => {
      // The encoder's selected Output directory is the authoritative source for
      // the uploader. Invalidate any previous preview because its source changed.
      $('b2Source').value = job.output_path;
      invalidateB2Preview();
      showPage('backblaze');
      toast('Encoder output folder selected as the Backblaze source.');
    });
    const logArea = mount.querySelector('.job-logs');
    if (logArea) logArea.scrollTop = logArea.scrollHeight;
  }
  function updateHomeActivity(job) {
    if (!job?.id) return;
    if (Array.isArray(job.logs)) state.jobLogs.set(job.id, job.logs.slice(-300));
    if (Number.isFinite(Number(job.log_cursor))) state.jobLogCursors.set(job.id, Number(job.log_cursor));
    state.homeJobs.set(job.id, job);
    const active = [...state.homeJobs.values()].filter(item => ['queued', 'running'].includes(item.status));
    const visible = active.length ? active : [job];
    const home = $('homeJob');
    if (!home) return;
    home.innerHTML = visible.map(item => `<div class="home-activity-entry" data-home-activity="${escapeHtml(item.id)}"></div>`).join('');
    for (const item of visible) {
      const mount = [...home.querySelectorAll('[data-home-activity]')].find(node => node.dataset.homeActivity === item.id);
      if (mount) showJobInPanel(mount, null, item);
    }
  }
  function mergeJobLogDelta(jobId, responseJob) {
    const hadCursor = state.jobLogCursors.has(jobId);
    const previousCursor = hadCursor ? Number(state.jobLogCursors.get(jobId)) : null;
    const incoming = Array.isArray(responseJob.logs) ? responseJob.logs : [];
    let merged;
    if (!hadCursor || responseJob.logs_reset) {
      merged = incoming.slice(-300);
    } else {
      const previous = state.jobLogs.get(jobId) || [];
      const seen = new Set(previous.map(item => item.seq).filter(Number.isFinite));
      merged = [...previous, ...incoming.filter(item => !Number.isFinite(item.seq) || !seen.has(item.seq))].slice(-300);
    }
    state.jobLogs.set(jobId, merged);
    const nextCursor = Number(responseJob.log_cursor);
    if (Number.isFinite(nextCursor)) state.jobLogCursors.set(jobId, Math.max(previousCursor ?? 0, nextCursor));
    return { ...responseJob, logs: merged };
  }

  async function pollJob(jobId, kind) {
    let consecutiveErrors = 0;
    const tick = async () => {
      let requestTimer = null;
      const controller = new AbortController();
      try {
        // Local job status must stay responsive through long media operations.
        // Older builds aborted every poll after 15 seconds. The backend now
        // returns incremental log deltas, so normal responses stay compact.
        requestTimer = setTimeout(() => controller.abort(), 60000);
        const cursor = state.jobLogCursors.get(jobId);
        const suffix = Number.isFinite(Number(cursor)) ? `?after=${encodeURIComponent(cursor)}` : '';
        const responseJob = await api(`/api/jobs/${encodeURIComponent(jobId)}${suffix}`, { signal: controller.signal });
        const job = mergeJobLogDelta(jobId, responseJob);
        updateHomeActivity(job);
        if (requestTimer !== null) { clearTimeout(requestTimer); requestTimer = null; }
        if (consecutiveErrors > 0) {
          toast('Connection restored. Task progress updates have resumed.');
          consecutiveErrors = 0;
        }
        if (kind === 'encode') {
          $('encodeJobPanel').classList.remove('hidden');
          showJobInPanel('encodeJobMount', 'encodeStatus', job);
        } else if (kind === 'b2-preview' || kind === 'b2-upload') {
          $('b2JobPanel').classList.remove('hidden');
          showJobInPanel('b2JobMount', 'b2Status', job);
        } else if (kind === 'dependency') {
          $('dependencyJobPanel').classList.remove('hidden');
          showJobInPanel('dependencyJobMount', 'dependencyJobStatus', job);
        }
        if (job.status === 'succeeded' || job.status === 'failed' || job.status === 'cancelled') {
          if (job.status === 'succeeded') toast(job.description + ' completed.');
          else toast(job.stage === 'Cancelled' ? 'Task cancelled.' : `${job.description || 'Task'} failed. Review the log.`, true);
          if (kind === 'encode' && job.status === 'succeeded' && job.output_path) {
            state.lastOutput = job.output_path;
            $('b2Source').value = job.output_path;
            $('b2Destination').value = $('b2Destination').value || job.output_path.split(/[\\/]/).filter(Boolean).pop();
            state.b2Previewed = false;
            $('uploadB2').disabled = true;
            toast('Completed output is ready in the Backblaze uploader.');
          }
          if (kind === 'b2-preview') {
            state.b2Previewed = job.status === 'succeeded';
            $('previewState').textContent = state.b2Previewed ? 'Preview succeeded. Review the log above, then confirm the upload.' : 'Preview failed. Correct the issue and run preview again.';
            updateB2ActionAvailability();
          }
          if (kind === 'b2-upload') {
            const publishTarget = state.pendingPublish;
            state.b2Previewed = false;
            state.b2Session = null;
            $('uploadB2').disabled = true; $('previewB2').disabled = true; $('endB2Session').disabled = true;
            $('b2Bucket').disabled = true;
            $('b2AuthStatus').textContent = 'Upload session ended. Authorize again before the next upload.';
            $('previewState').textContent = 'A successful preview is required before the upload button becomes available.';
            if (publishTarget && job.status === 'succeeded') {
              $('previewState').textContent = 'Backblaze upload succeeded. Verifying manifests and registering the episode on your website…';
              try {
                const registration = await api('/api/pressplay/publish', { method: 'POST', body: JSON.stringify(publishTarget) });
                $('previewState').textContent = 'Upload complete and episode registered successfully on PressPlayAnime.';
                state.pendingPublish = null;
                $('pressRetryRegister').classList.add('hidden');
                toast('Episode media uploaded and registered on PressPlayAnime.');
                await loadPressPlayCatalog();
              } catch (error) {
                $('previewState').textContent = `Backblaze upload succeeded, but episode registration failed: ${error.message}. Your files are uploaded; retry registration after checking the bucket and manifests.`;
                $('pressRetryRegister').classList.remove('hidden');
                toast(`Upload succeeded; episode registration needs attention: ${error.message}`, true);
              }
            } else if (publishTarget && job.status !== 'succeeded') {
              state.pendingPublish = null;
              toast('Backblaze upload did not complete. The episode was not registered.', true);
            }
            applyPressPlayBucketRule();
          }
          if (kind === 'dependency') {
            await refreshDependencies();
            $('dependencyMessage').textContent = job.status === 'succeeded' ? 'Dependency installed and executable paths saved.' : 'Installation did not complete. Review the log for details.';
          }
          if (kind === 'encode') $('startEncode').disabled = false;
          state.pollTimers.delete(jobId);
          return;
        }
        state.pollTimers.set(jobId, setTimeout(tick, 1000));
      } catch (err) {
        consecutiveErrors += 1;
        const retryDelay = Math.min(15000, 1000 * (2 ** Math.min(consecutiveErrors - 1, 4)));
        if (consecutiveErrors === 1) {
          let cause;
          if (err?.name === 'AbortError') cause = 'The local job-status request exceeded 60 seconds.';
          else if (err?.status) cause = `The local server returned HTTP ${err.status}: ${err.message}`;
          else cause = `The local server connection failed: ${err?.message || 'unknown network error'}`;
          toast(`${cause} The encode is not being cancelled; progress checks will retry automatically.`, true);
        } else if (consecutiveErrors % 10 === 0) {
          toast(`Still reconnecting to the task monitor (${err?.message || 'connection unavailable'}). The background task will continue independently.`, true);
        }
        state.pollTimers.set(jobId, setTimeout(tick, retryDelay));
      } finally {
        if (requestTimer !== null) clearTimeout(requestTimer);
      }
    };
    await tick();
  }

  function invalidateB2Preview() {
    if (!state.b2Previewed) return;
    state.b2Previewed = false;
    $('uploadB2').disabled = true;
    $('previewState').textContent = 'The source or destination changed. Run a new preview before uploading.';
  }

  function slugifyMediaSegment(value, fallback) {
    // Keep folder generation byte-for-byte consistent with server/lib/slugs.ts.
    const cleaned = String(value ?? '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').trim().toLowerCase()
      .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 72).replace(/-+$/g, '');
    return cleaned || fallback || 'untitled';
  }
  function selectedPressSeries() {
    return state.pressplay.series.find(item => String(item.id) === String($('pressSeries').value)) || null;
  }
  function selectedPressEpisode() {
    return state.pressplay.episodes.find(item => String(item.id) === String($('pressEpisode').value)) || null;
  }
  function destinationForEpisode(episode) {
    const series = state.pressplay.series.find(item => String(item.id) === String(episode?.seriesId));
    if (!series) return '';
    const season = Math.max(1, Math.floor(Number(episode.seasonNumber) || 1));
    const number = Math.max(0, Math.floor(Number(episode.episodeNumber) || 0));
    if (number < 1) return '';
    const slug = slugifyMediaSegment(series.slug || series.title, String(series.id));
    return `episodes/${slug}/s${String(season).padStart(2, '0')}e${String(number).padStart(2, '0')}`;
  }
  function updatePressSubtitleState() {
    const episode = state.selectedEpisode;
    const connected = state.pressplay.connected;
    const storageReady = state.pressplay.storageReady;
    const filePath = $('pressAssFile').value.trim();
    const subtitleUrl = String(episode?.subtitleUrl || '');
    const hasSubtitle = Boolean(subtitleUrl);
    const episodeId = episode ? String(episode.id) : '';
    // Initialize the language only when the selected episode changes. Do not
    // reset the user's new selection when the language control fires change.
    if (episodeId !== state.subtitleLanguageEpisodeId) {
      state.subtitleLanguageEpisodeId = episodeId;
      const storedLanguage = String(episode?.subtitleLanguage || 'eng').toLowerCase();
      const allowedLanguages = ['eng', 'jpn', 'spa', 'fre', 'ger', 'por', 'ita', 'kor', 'chi'];
      $('pressAssLanguage').value = allowedLanguages.includes(storedLanguage) ? storedLanguage : 'eng';
    }
    $('pressSubtitleBadge').textContent = hasSubtitle ? 'ASS / SSA attached' : 'No subtitle';
    $('pressSubtitleBadge').classList.toggle('status-good', hasSubtitle);
    if (!connected) {
      $('pressAssStatus').textContent = 'Connect to PressPlayAnime and select an episode to upload its ASS/SSA subtitle.';
    } else if (!episode) {
      $('pressAssStatus').textContent = 'Select a series, season, and episode above. The subtitle will attach directly to that episode.';
    } else if (!storageReady) {
      $('pressAssStatus').textContent = 'The website private Backblaze bucket is not configured. Subtitle upload requires the same private bucket used for episode playback.';
    } else if (hasSubtitle) {
      const language = String(episode.subtitleLanguage || 'eng').toUpperCase();
      const extension = /\.(ass|ssa)(?:[?#].*)?$/i.exec(subtitleUrl)?.[1]?.toUpperCase() || 'ASS/SSA';
      $('pressAssStatus').textContent = `This episode already has an ${extension} subtitle attached (${language}). Uploading another file replaces the episode's current subtitle track.`;
    } else {
      $('pressAssStatus').textContent = 'No separate ASS/SSA subtitle is attached yet. Uploading will populate Admin → Series & Episodes → Timed ASS / SSA subtitle file (.ass / .ssa) with the private B2 HTTPS URL (episodes.subtitleUrl), and save the selected language.';
    }
    const pendingForEpisode = Boolean(state.pendingSubtitleEpisodeId && episode && String(state.pendingSubtitleEpisodeId) === String(episode.id));
    const pendingForOtherEpisode = Boolean(state.pendingSubtitleEpisodeId && episode && !pendingForEpisode);
    const pendingEpisode = state.pressplay.episodes.find(item => String(item.id) === String(state.pendingSubtitleEpisodeId));
    const pendingLabel = pendingEpisode
      ? `Episode ${pendingEpisode.episodeNumber || '?'} — ${pendingEpisode.title || 'Untitled'}`
      : `episode ID ${state.pendingSubtitleEpisodeId}`;
    $('pressRetryAss').classList.toggle('hidden', !pendingForEpisode);
    $('pressRetryAss').disabled = !pendingForEpisode || !connected;
    if (state.pendingSubtitleEpisodeId && (!episode || pendingForOtherEpisode)) {
      $('pressAssStatus').textContent = `An uploaded subtitle (${state.pendingSubtitleFilename || 'ASS/SSA file'}) is waiting to be attached to ${pendingLabel}. Select that episode and use Retry attachment before starting another upload.`;
    }
    const validFile = /\.(ass|ssa)$/i.test(filePath);
    $('pressUploadAss').disabled = !connected || !episode || !storageReady || !validFile || pendingForOtherEpisode;
  }
  function updatePressTarget() {
    const previousDestination = state.selectedDestination;
    const episode = selectedPressEpisode();
    state.selectedEpisode = episode;
    state.selectedDestination = episode ? destinationForEpisode(episode) : '';
    $('pressTargetPath').textContent = state.selectedDestination || (episode ? 'Set a valid episode number in Admin → Series & Episodes' : 'Choose an episode to generate its folder');
    $('b2Destination').readOnly = Boolean(state.selectedDestination);
    if (state.selectedDestination) {
      $('b2Destination').value = state.selectedDestination;
      invalidateB2Preview();
    } else {
      $('b2Destination').readOnly = false;
      if (previousDestination) { $('b2Destination').value = ''; invalidateB2Preview(); }
    }
    applyPressPlayBucketRule();
    updatePressSubtitleState();
  }
  function renderPressPlayEpisodes(preferredSeason = null, preferredEpisodeId = '') {
    const series = selectedPressSeries();
    const seasonSelect = $('pressSeason');
    const episodeSelect = $('pressEpisode');
    const episodes = series ? state.pressplay.episodes.filter(item => String(item.seriesId) === String(series.id)) : [];
    const seasons = [...new Set(episodes.map(item => Math.max(1, Math.floor(Number(item.seasonNumber) || 1))))].sort((a, b) => a - b);
    seasonSelect.innerHTML = seasons.length ? seasons.map(season => `<option value="${season}">Season ${season}</option>`).join('') : '<option value="">No seasons found</option>';
    seasonSelect.disabled = !seasons.length;
    if (!seasons.length) {
      episodeSelect.innerHTML = '<option value="">No episodes found</option>';
      episodeSelect.disabled = true;
      updatePressTarget();
      updatePressAddEpisodeState();
      return;
    }
    if (preferredSeason !== null && seasons.includes(Number(preferredSeason))) seasonSelect.value = String(preferredSeason);
    renderPressPlayEpisodeChoices(preferredEpisodeId);
  }
  function renderPressPlayEpisodeChoices(preferredEpisodeId = '') {
    const series = selectedPressSeries();
    const season = Number($('pressSeason').value || 1);
    const episodeSelect = $('pressEpisode');
    const episodes = state.pressplay.episodes.filter(item => String(item.seriesId) === String(series?.id) && Math.max(1, Math.floor(Number(item.seasonNumber) || 1)) === season);
    episodeSelect.innerHTML = episodes.length ? '<option value="">Select an episode…</option>' + episodes.map(item => {
      const number = Number(item.episodeNumber) || 0;
      const title = item.title ? ` — ${escapeHtml(item.title)}` : '';
      return `<option value="${escapeHtml(item.id)}">Episode ${number}${title}</option>`;
    }).join('') : '<option value="">No episodes in this season</option>';
    episodeSelect.disabled = !episodes.length;
    if (preferredEpisodeId && episodes.some(item => String(item.id) === String(preferredEpisodeId))) episodeSelect.value = String(preferredEpisodeId);
    updatePressTarget();
  }
  function updatePressAddEpisodeState() {
    $('pressAddEpisode').disabled = !state.pressplay.connected || !selectedPressSeries();
  }
  function closeNewEpisodePanel() {
    $('pressNewEpisodePanel').classList.add('hidden');
    $('pressCreateEpisode').disabled = false;
    $('pressCreateEpisode').textContent = 'Create episode and select it →';
  }
  function openNewEpisodePanel() {
    const series = selectedPressSeries();
    if (!state.pressplay.connected || !series) return toast('Connect to PressPlayAnime and select a series first.', true);
    const selectedSeason = Number($('pressSeason').value || 0);
    const seasons = state.pressplay.episodes.filter(item => String(item.seriesId) === String(series.id)).map(item => Math.max(1, Math.floor(Number(item.seasonNumber) || 1)));
    const season = selectedSeason || (seasons.length ? Math.max(...seasons) : 1);
    const episodeNumbers = state.pressplay.episodes.filter(item => String(item.seriesId) === String(series.id) && Math.max(1, Math.floor(Number(item.seasonNumber) || 1)) === season).map(item => Number(item.episodeNumber) || 0);
    const nextNumber = Math.max(0, ...episodeNumbers) + 1;
    $('pressNewEpisodeSeries').textContent = `Adding an episode to ${series.title}. It will be saved to your website catalog and selected for this upload.`;
    $('pressNewSeason').value = String(season);
    $('pressNewEpisodeNumber').value = String(nextNumber);
    $('pressNewEpisodeTitle').value = `Episode ${nextNumber}`;
    $('pressCreateEpisodeStatus').textContent = 'The new episode is saved to your streaming site database. This does not upload or publish video by itself.';
    $('pressNewEpisodePanel').classList.remove('hidden');
    $('pressNewEpisodeTitle').focus();
  }
  async function createPressPlayEpisode() {
    const series = selectedPressSeries();
    const seasonNumber = Number($('pressNewSeason').value);
    const episodeNumber = Number($('pressNewEpisodeNumber').value);
    const title = $('pressNewEpisodeTitle').value.trim();
    if (!series) return toast('Select a series first.', true);
    if (!Number.isInteger(seasonNumber) || seasonNumber < 1 || seasonNumber > 999) return toast('Enter a season number between 1 and 999.', true);
    if (!Number.isInteger(episodeNumber) || episodeNumber < 1 || episodeNumber > 100000) return toast('Enter an episode number between 1 and 100000.', true);
    if (!title || title.length > 180) return toast('Enter an episode title (up to 180 characters).', true);
    try {
      $('pressCreateEpisode').disabled = true;
      $('pressCreateEpisodeStatus').textContent = 'Creating the episode in your PressPlayAnime catalog…';
      const result = await api('/api/pressplay/episodes/create', { method: 'POST', body: JSON.stringify({ series_id: series.id, title, season_number: seasonNumber, episode_number: episodeNumber }) });
      const episode = result.episode;
      if (!episode?.id) throw new Error('The website did not return the new episode record. Refresh the catalog and check the Series & Episodes manager.');
      state.pressplay.episodes = state.pressplay.episodes.filter(item => String(item.id) !== String(episode.id));
      state.pressplay.episodes.push(episode);
      renderPressPlayEpisodes(episode.seasonNumber, episode.id);
      closeNewEpisodePanel();
      toast(`Created ${episode.title} in ${series.title} and selected it for upload.`);
      $('pressConnectionStatus').textContent = `Connected. Loaded ${state.pressplay.series.length} series and ${state.pressplay.episodes.length} episodes from your website.`;
    } catch (error) {
      $('pressCreateEpisodeStatus').textContent = error.message;
      $('pressCreateEpisode').disabled = false;
      if (error?.status === 403 && /episode:create|re-pair|reconnect|permission/i.test(error.message)) {
        $('pressCreateEpisodeStatus').textContent = `${error.message} Disconnect and reconnect Media Studio to approve the new episode-creation permission.`;
      }
      toast(error.message, true);
    }
  }
  function applyPressPlayBucketRule() {
    const linked = state.pressplay.connected && state.selectedEpisode;
    const bucket = $('b2Bucket');
    if (!state.b2Session) return;
    if (linked) {
      const available = [...bucket.options].some(option => option.value === state.pressplay.privateBucket);
      if (state.pressplay.storageReady && state.pressplay.privateBucket && available) {
        bucket.value = state.pressplay.privateBucket;
        bucket.disabled = true;
        $('pressBucketNotice').textContent = `Linked publishing is locked to the website's private video bucket: ${state.pressplay.privateBucket}.`;
      } else {
        bucket.disabled = true;
        $('pressBucketNotice').textContent = state.pressplay.storageReady
          ? `The website requires ${state.pressplay.privateBucket || 'its private video bucket'}, but this Backblaze key does not have access to it. Authorize with a key that can write to that bucket.`
          : 'The website private video bucket is not configured or ready. Standalone uploads are still available, but linked episode publishing is disabled.';
      }
    } else {
      const hasSingleBucket = bucket.options.length === 2;
      bucket.disabled = hasSingleBucket || Boolean(state.pressplay.connected && state.selectedEpisode);
      $('pressBucketNotice').textContent = state.pressplay.connected
        ? 'Choose an episode to lock publishing to the website private video bucket. Without an episode selected, uploads remain standalone.'
        : 'The website private video bucket will be required for linked publishing. Existing standalone Backblaze uploads remain available.';
    }
    updateB2ActionAvailability();
  }
  function updateB2ActionAvailability() {
    const canUseLinkedTarget = !state.pressplay.connected || !state.selectedEpisode || (Boolean(state.selectedDestination) && state.pressplay.storageReady && state.pressplay.privateBucket && $('b2Bucket').value === state.pressplay.privateBucket);
    $('previewB2').disabled = !state.b2Session || !canUseLinkedTarget;
    $('uploadB2').disabled = !state.b2Previewed || !state.b2Session || !canUseLinkedTarget;
  }
  async function uploadPressPlayAssSubtitle() {
    const episode = state.selectedEpisode;
    const filePath = $('pressAssFile').value.trim();
    const language = $('pressAssLanguage').value;
    if (!state.pressplay.connected || !episode) return toast('Connect to PressPlayAnime and select an episode first.', true);
    if (!/\.(ass|ssa)$/i.test(filePath)) return toast('Choose an original .ass or .ssa file.', true);
    if (!state.pressplay.storageReady) return toast('The website private Backblaze bucket is not ready for subtitle uploads.', true);
    const button = $('pressUploadAss');
    button.disabled = true;
    button.textContent = 'Uploading original subtitle…';
    $('pressAssStatus').textContent = `Uploading ${fileStem(filePath)} directly to the private episode folder…`;
    try {
      const result = await api('/api/pressplay/subtitles/upload', {
        method: 'POST',
        body: JSON.stringify({ episode_id: episode.id, file_path: filePath, language })
      });
      if (result.attached) {
        episode.subtitleUrl = result.subtitle_url || result.key || 'attached';
        episode.subtitleLanguage = result.subtitle_language || language;
        state.pendingSubtitleEpisodeId = '';
        state.pendingSubtitleFilename = '';
        $('pressAssStatus').textContent = `Uploaded and attached ${result.filename || fileStem(filePath)} to ${episode.title || `Episode ${episode.episodeNumber}`}. Its private B2 HTTPS URL is saved in the episode's Timed ASS / SSA subtitle file field. The original ASS/SSA content was not converted.`;
        toast('ASS/SSA subtitle uploaded and attached to the selected episode.');
      } else {
        state.pendingSubtitleEpisodeId = String(episode.id);
        state.pendingSubtitleFilename = String(result.filename || fileStem(filePath));
        $('pressAssStatus').textContent = `The subtitle file uploaded successfully, but episode attachment needs a retry: ${result.message || 'The website did not confirm the record update.'}`;
        toast('Subtitle uploaded; attachment needs a retry.', true);
      }
    } catch (error) {
      $('pressAssStatus').textContent = error.message;
      toast(error.message, true);
    } finally {
      button.textContent = 'Upload & attach subtitle ↑';
      updatePressSubtitleState();
    }
  }
  async function retryPressPlayAssAttach() {
    const episode = state.selectedEpisode;
    if (!episode || !state.pendingSubtitleEpisodeId || String(episode.id) !== String(state.pendingSubtitleEpisodeId)) {
      return toast('Select the episode with the pending uploaded subtitle to retry its attachment.', true);
    }
    const button = $('pressRetryAss');
    button.disabled = true;
    button.textContent = 'Retrying…';
    try {
      const result = await api('/api/pressplay/subtitles/attach', {
        method: 'POST', body: JSON.stringify({ episode_id: episode.id })
      });
      episode.subtitleUrl = result.subtitle_url || episode.subtitleUrl || 'attached';
      episode.subtitleLanguage = result.subtitle_language || episode.subtitleLanguage || $('pressAssLanguage').value;
      state.pendingSubtitleEpisodeId = '';
      state.pendingSubtitleFilename = '';
      $('pressAssStatus').textContent = `The uploaded subtitle is now attached to ${episode.title || `Episode ${episode.episodeNumber}`}.`;
      toast('Episode subtitle attachment completed.');
    } catch (error) {
      $('pressAssStatus').textContent = error.message;
      toast(error.message, true);
    } finally {
      button.textContent = 'Retry attachment';
      updatePressSubtitleState();
    }
  }
  async function loadPendingPressSubtitle() {
    try {
      const pending = await api('/api/pressplay/subtitles/pending');
      state.pendingSubtitleEpisodeId = pending?.pending ? String(pending.episode_id || '') : '';
      state.pendingSubtitleFilename = pending?.pending ? String(pending.filename || '') : '';
    } catch {}
    updatePressSubtitleState();
  }
  async function loadPressPlayCatalog() {
    const catalog = await api('/api/pressplay/catalog');
    state.pressplay.series = Array.isArray(catalog.series) ? catalog.series : [];
    state.pressplay.episodes = Array.isArray(catalog.episodes) ? catalog.episodes : [];
    const select = $('pressSeries');
    select.innerHTML = state.pressplay.series.length ? '<option value="">Select a series…</option>' + state.pressplay.series.map(item => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.title)}</option>`).join('') : '<option value="">No series found</option>';
    select.disabled = !state.pressplay.series.length;
    updatePressAddEpisodeState();
    $('pressSeason').innerHTML = '<option value="">Select a series first</option>';
    $('pressEpisode').innerHTML = '<option value="">Select a season first</option>';
    $('pressSeason').disabled = true; $('pressEpisode').disabled = true;
    updatePressTarget();
    $('pressConnectionStatus').textContent = `Connected. Loaded ${state.pressplay.series.length} series and ${state.pressplay.episodes.length} episodes from your website.`;
    await loadPendingPressSubtitle();
  }
  async function refreshPressPlayStatus() {
    try {
      const status = await api('/api/pressplay/status');
      state.pressplay.connected = Boolean(status.connected);
      state.pressplay.apiUrl = status.api_url || '';
      state.pressplay.privateBucket = status.private_bucket || '';
      state.pressplay.storageReady = Boolean(status.storage_ready);
      $('pressApiUrl').value = state.pressplay.apiUrl || $('pressApiUrl').value || '';
      $('pressConnectionBadge').textContent = state.pressplay.connected ? 'Connected' : 'Not connected';
      $('pressConnectionBadge').classList.toggle('status-good', state.pressplay.connected);
      $('pressConnect').disabled = state.pressplay.connected;
      $('pressDisconnect').disabled = !state.pressplay.connected;
      $('pressRefreshCatalog').disabled = !state.pressplay.connected;
      if (state.pressplay.connected) {
        $('pressPairNotice').classList.add('hidden');
        $('pressConnectionStatus').textContent = `Connected to ${state.pressplay.apiUrl}. ${state.pressplay.storageReady ? `Private bucket: ${state.pressplay.privateBucket}.` : 'The website private video bucket is not configured.'}`;
        await loadPressPlayCatalog();
      } else {
        $('pressConnectionStatus').textContent = 'Not connected. You can still use Backblaze uploads without linking an episode.';
        state.pressplay.series = []; state.pressplay.episodes = [];
        $('pressSeries').innerHTML = '<option value="">Connect to load series</option>'; $('pressSeries').disabled = true;
        updatePressAddEpisodeState(); closeNewEpisodePanel();
        $('pressSeason').innerHTML = '<option value="">Select a series first</option>'; $('pressSeason').disabled = true;
        $('pressEpisode').innerHTML = '<option value="">Select a season first</option>'; $('pressEpisode').disabled = true;
        updatePressTarget();
        state.pendingSubtitleEpisodeId = '';
        state.pendingSubtitleFilename = '';
        updatePressSubtitleState();
      }
      applyPressPlayBucketRule();
    } catch (error) {
      if (state.pressplay.connected && error.status === 401) {
        try { await api('/api/pressplay/disconnect', { method: 'POST', body: '{}' }); } catch {}
        state.pressplay.connected = false;
        state.pressplay.privateBucket = ''; state.pressplay.storageReady = false;
        state.pressplay.series = []; state.pressplay.episodes = [];
        state.selectedEpisode = null; state.selectedDestination = '';
        $('pressConnectionBadge').textContent = 'Reauthorization needed';
        $('pressConnectionBadge').classList.remove('status-good');
        $('pressConnect').disabled = false; $('pressDisconnect').disabled = true; $('pressRefreshCatalog').disabled = true;
        $('pressSeries').innerHTML = '<option value="">Reconnect to load series</option>'; $('pressSeries').disabled = true;
        updatePressAddEpisodeState(); closeNewEpisodePanel();
        $('pressSeason').innerHTML = '<option value="">Select a series first</option>'; $('pressSeason').disabled = true;
        $('pressEpisode').innerHTML = '<option value="">Select a season first</option>'; $('pressEpisode').disabled = true;
        $('b2Destination').readOnly = false; $('b2Destination').value = '';
        $('pressConnectionStatus').textContent = 'This desktop authorization expired or was revoked. Connect again to continue publishing.';
      } else {
        $('pressConnectionStatus').textContent = `Could not check the saved website connection: ${error.message}`;
      }
    }
  }
  function startPressPairPolling() {
    if (state.pressplay.pairTimer) clearInterval(state.pressplay.pairTimer);
    state.pressplay.pairTimer = setInterval(async () => {
      try {
        const status = await api('/api/pressplay/pair/status');
        if (status.status === 'connected') {
          clearInterval(state.pressplay.pairTimer); state.pressplay.pairTimer = null;
          await refreshPressPlayStatus();
          toast('PressPlayAnime connected successfully.');
        } else if (status.status === 'expired') {
          clearInterval(state.pressplay.pairTimer); state.pressplay.pairTimer = null;
          $('pressConnectionStatus').textContent = status.message || 'The pairing code expired. Start a new connection.';
          $('pressConnect').disabled = false;
        } else if (status.status === 'pending') {
          $('pressConnectionStatus').textContent = 'Waiting for you to approve this device in your website account…';
        }
      } catch (error) { $('pressConnectionStatus').textContent = `Waiting for website approval. ${error.message}`; }
    }, 3000);
  }
  $('pressConnect').addEventListener('click', async () => {
    const apiUrl = $('pressApiUrl').value.trim();
    if (!apiUrl) return toast('Enter your PressPlayAnime website URL first.', true);
    try {
      $('pressConnect').disabled = true;
      $('pressConnectionStatus').textContent = 'Starting secure device pairing…';
      const result = await api('/api/pressplay/pair/start', { method: 'POST', body: JSON.stringify({ api_url: apiUrl }) });
      $('pressPairCode').textContent = result.user_code || '';
      $('pressPairLink').href = result.verification_url || '#';
      $('pressPairNotice').classList.remove('hidden');
      $('pressConnectionStatus').textContent = 'Open the approval page, sign in, and approve PressPlayAnime Media Studio. This code expires in 10 minutes.';
      startPressPairPolling();
      toast('Pairing code created. Approve it on your PressPlayAnime website.');
    } catch (error) { $('pressConnect').disabled = false; $('pressConnectionStatus').textContent = error.message; toast(error.message, true); }
  });
  $('pressDisconnect').addEventListener('click', async () => {
    try {
      await api('/api/pressplay/disconnect', { method: 'POST', body: '{}' });
      if (state.pressplay.pairTimer) clearInterval(state.pressplay.pairTimer);
      state.pressplay.pairTimer = null; state.pressplay.connected = false; state.pressplay.privateBucket = ''; state.pressplay.storageReady = false;
      state.selectedEpisode = null; state.selectedDestination = '';
      $('b2Destination').readOnly = false; $('b2Destination').value = '';
      await refreshPressPlayStatus(); toast('PressPlayAnime disconnected. Its desktop authorization was revoked.');
    } catch (error) { toast(error.message, true); }
  });
  $('pressRefreshCatalog').addEventListener('click', async () => {
    try { await loadPressPlayCatalog(); toast('Series and episode catalog refreshed.'); }
    catch (error) { toast(error.message, true); }
  });
  $('pressSeries').addEventListener('change', () => { closeNewEpisodePanel(); renderPressPlayEpisodes(); updatePressAddEpisodeState(); });
  $('pressSeason').addEventListener('change', () => renderPressPlayEpisodeChoices());
  $('pressEpisode').addEventListener('change', updatePressTarget);
  $('pressAssFile').addEventListener('input', updatePressSubtitleState);
  $('pressAssFile').addEventListener('change', updatePressSubtitleState);
  $('pressAssLanguage').addEventListener('change', updatePressSubtitleState);
  $('pressBrowseAss').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    try {
      await withNativePicker(button, async () => {
        const path = await browse('ass-subtitle', $('pressAssFile').value.trim() || $('b2Source').value.trim());
        if (path) $('pressAssFile').value = path;
      });
      updatePressSubtitleState();
    } catch (error) { toast(error.message, true); }
  });
  $('pressUploadAss').addEventListener('click', uploadPressPlayAssSubtitle);
  $('pressRetryAss').addEventListener('click', retryPressPlayAssAttach);
  $('pressAddEpisode').addEventListener('click', openNewEpisodePanel);
  $('pressCancelNewEpisode').addEventListener('click', closeNewEpisodePanel);
  $('pressCreateEpisode').addEventListener('click', createPressPlayEpisode);
  ['b2Source', 'b2Destination', 'b2Bucket'].forEach(id => {
    $(id).addEventListener('input', invalidateB2Preview);
    $(id).addEventListener('change', invalidateB2Preview);
  });
  $('authorizeB2').addEventListener('click', async () => {
    const keyId = $('b2KeyId').value.trim();
    const applicationKey = $('b2ApplicationKey').value;
    if (!keyId || !applicationKey) return toast('Enter both Backblaze key fields.', true);
    try {
      $('authorizeB2').disabled = true;
      $('b2AuthStatus').textContent = 'Authorizing and retrieving permitted buckets…';
      const result = await api('/api/b2/authorize', { method: 'POST', body: JSON.stringify({ key_id: keyId, application_key: applicationKey }) });
      state.b2Session = result.session_id;
      state.b2Previewed = false;
      $('b2KeyId').value = ''; $('b2ApplicationKey').value = '';
      const bucket = $('b2Bucket');
      const buckets = result.buckets || [];
      bucket.innerHTML = '<option value="">Select a bucket…</option>' + buckets.map(b => `<option value="${escapeHtml(b.name)}">${escapeHtml(b.name)}${b.type ? ' · ' + escapeHtml(b.type) : ''}</option>`).join('');
      const hasSingleBucket = buckets.length === 1;
      if (hasSingleBucket) bucket.value = buckets[0].name;
      if (state.pressplay.connected && state.selectedEpisode && state.pressplay.privateBucket) {
        const canAccessPrivate = buckets.some(item => item.name === state.pressplay.privateBucket);
        if (canAccessPrivate) bucket.value = state.pressplay.privateBucket;
      }
      // A single returned bucket is the only bucket this key can use (either
      // because it is explicitly restricted or because it only has one visible).
      // Select it automatically; preserve the chooser when multiple are listed.
      bucket.disabled = hasSingleBucket || Boolean(state.pressplay.connected && state.selectedEpisode);
      $('previewB2').disabled = false;
      $('uploadB2').disabled = true;
      $('endB2Session').disabled = false;
      const bucketNotice = result.restricted_bucket
        ? `The key is restricted to ${buckets[0].name}; that bucket was selected automatically.`
        : hasSingleBucket
          ? `${buckets[0].name} was selected automatically.`
          : `${buckets.length} buckets are available; choose the destination bucket.`;
      $('b2AuthStatus').textContent = `Authorized for this session. ${bucketNotice} Credentials cleared from the form.`;
      $('previewState').textContent = 'Run a dry-run preview before confirming the upload.';
      applyPressPlayBucketRule();
      toast('Backblaze authorization successful.');
    } catch (err) {
      $('b2AuthStatus').textContent = err.message;
      toast(err.message, true);
    } finally { $('authorizeB2').disabled = false; }
  });
  $('endB2Session').addEventListener('click', async () => {
    if (state.b2Session) {
      try { await api(`/api/b2/session/${encodeURIComponent(state.b2Session)}`, { method: 'DELETE' }); } catch {}
    }
    state.b2Session = null; state.b2Previewed = false;
    $('b2Bucket').innerHTML = '<option value="">Authorize first to load buckets</option>';
    $('b2Bucket').disabled = true; $('previewB2').disabled = true; $('uploadB2').disabled = true; $('endB2Session').disabled = true;
    $('b2AuthStatus').textContent = 'Session ended. Credentials were not saved.';
    $('previewState').textContent = 'A successful preview is required before the upload button becomes available.';
    toast('Backblaze session ended.');
  });
  function b2Payload() {
    const source_folder = $('b2Source').value.trim();
    const bucket = $('b2Bucket').value;
    const destination_folder = $('b2Destination').value.trim();
    if (!state.b2Session) throw new Error('Authorize with Backblaze first.');
    if (!source_folder || !bucket || !destination_folder) throw new Error('Choose the source folder, bucket, and destination folder name.');
    if (state.pressplay.connected && state.selectedEpisode) {
      if (!state.selectedDestination) throw new Error('Set a valid episode number in Admin → Series & Episodes before publishing.');
      if (!state.pressplay.storageReady || !state.pressplay.privateBucket) throw new Error('The website private video bucket is not configured.');
      if (bucket !== state.pressplay.privateBucket) throw new Error(`Linked episode publishing must use ${state.pressplay.privateBucket}.`);
      if (destination_folder !== state.selectedDestination) throw new Error('The destination no longer matches the selected series and episode. Refresh the episode selection.');
    }
    return { session_id: state.b2Session, source_folder, bucket, destination_folder };
  }
  $('previewB2').addEventListener('click', async () => {
    try {
      const payload = b2Payload();
      state.b2Previewed = false; $('uploadB2').disabled = true;
      $('previewB2').disabled = true;
      const result = await api('/api/b2/preview', { method: 'POST', body: JSON.stringify(payload) });
      $('b2JobPanel').classList.remove('hidden');
      await pollJob(result.job_id, 'b2-preview');
    } catch (err) { toast(err.message, true); }
    finally { updateB2ActionAvailability(); }
  });
  $('uploadB2').addEventListener('click', () => {
    if (!state.b2Previewed || !state.b2Session) return;
    const bucket = $('b2Bucket').value;
    const destination = $('b2Destination').value.trim();
    const source = $('b2Source').value.trim();
    $('confirmText').textContent = `Upload the contents of “${source}” to b2://${bucket}/${destination}? The B2 sync is configured not to delete destination-only files.`;
    $('confirmDialog').showModal();
  });
  $('confirmUpload').addEventListener('click', async (event) => {
    event.preventDefault();
    $('confirmDialog').close('confirm');
    try {
      const transfer = b2Payload();
      state.pendingPublish = state.pressplay.connected && state.selectedEpisode ? {
        episode_id: state.selectedEpisode.id, bucket: transfer.bucket,
        destination_folder: transfer.destination_folder, source_folder: transfer.source_folder
      } : null;
      const payload = { ...transfer, confirm: true };
      $('uploadB2').disabled = true; $('previewB2').disabled = true;
      const result = await api('/api/b2/upload', { method: 'POST', body: JSON.stringify(payload) });
      await pollJob(result.job_id, 'b2-upload');
    } catch (err) { state.pendingPublish = null; toast(err.message, true); updateB2ActionAvailability(); }
  });

  $('pressRetryRegister').addEventListener('click', async () => {
    if (!state.pendingPublish) return;
    try {
      $('pressRetryRegister').disabled = true;
      $('previewState').textContent = 'Retrying episode registration…';
      await api('/api/pressplay/publish', { method: 'POST', body: JSON.stringify(state.pendingPublish) });
      state.pendingPublish = null;
      $('pressRetryRegister').classList.add('hidden');
      $('previewState').textContent = 'Episode registration succeeded. The website dashboard now has the uploaded media paths.';
      toast('Episode registration completed successfully.');
      await loadPressPlayCatalog();
    } catch (error) {
      $('previewState').textContent = `Registration still failed: ${error.message}. The uploaded files remain in Backblaze; check the website private bucket and retry.`;
      toast(error.message, true);
    } finally { $('pressRetryRegister').disabled = false; }
  });
  $('refreshAll').addEventListener('click', async () => {
    try { await loadSettings(); await refreshDependencies(); toast('Application status refreshed.'); }
    catch (err) { toast(err.message, true); }
  });
  $('exitApp').addEventListener('click', () => {
    if (!confirm('Close PressPlayAnime Media Studio? Any running task will be interrupted. The app will show its shutdown status before closing.')) return;
    // Start the visible shutdown page immediately. Backend shutdown cleanup
    // invalidates temporary B2 sessions; never await a separate network call
    // before displaying the page.
    beginApplicationShutdown('exit-button');
  });

  (async function init() {
    try {
      await loadSettings();
      await refreshDesktopUpdateStatus(true);
      await refreshDependencies();
      if (state.settings.work_root) $('settingsWorkRoot').value = state.settings.work_root;
      if (state.settings.output_root) $('settingsOutputRoot').value = state.settings.output_root;
      const current = await api('/api/jobs/current');
      const jobs = Array.isArray(current.jobs) && current.jobs.length ? current.jobs : (current.job ? [current.job] : []);
      if (jobs.length) {
        jobs.forEach(updateHomeActivity);
        for (const job of jobs) {
          if (['queued', 'running'].includes(job.status)) pollJob(job.id, job.kind);
        }
      }
      await refreshPressPlayStatus();
    } catch (err) { toast(err.message, true); }
  })();
})();
