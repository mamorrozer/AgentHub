/* S05 workspace page. Vanilla JS, no CDN, textContent only. */
(() => {
  const $ = (id) => document.getElementById(id);
  const frameEl = $('frame');
  const frameEmpty = $('frame-empty');
  const pausedVeil = $('paused-veil');

  let state = null;
  let currentWs = null;
  let lastEtag = null;
  let lastHash = null;
  let lastDomHash = null;
  let lastAxHash = null;
  let lastSeq = 0;
  let lastFrameAt = null;
  let payloadRaw = null;
  let payloadOffset = 0;
  let frameTimer = null;

  // ---------------------------------------------------------------- helpers
  function toast(text, bad) {
    const el = $('toast');
    el.textContent = String(text).slice(0, 300);
    el.className = 'toast' + (bad ? ' bad' : '');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add('hidden'), bad ? 5200 : 2400);
  }

  async function get(path) {
    const res = await fetch(path, { cache: 'no-store' });
    if (res.status === 401) throw new Error('面板未授权：请从 var/run/pair.token 配对');
    return res.json();
  }

  async function act(op, extra) {
    const res = await fetch('/api/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-S05-Panel': '1' },
      body: JSON.stringify(Object.assign({ op, wsId: currentWs }, extra || {})),
    });
    const json = await res.json();
    if (!json.ok) {
      const err = json.error || {};
      toast((err.code || 'ERROR') + ' · ' + (err.message || ''), true);
      throw new Error(err.code || 'ERROR');
    }
    return json.result;
  }

  function isLive(ws) {
    return ['running', 'paused', 'starting'].indexOf(ws) >= 0;
  }

  // ------------------------------------------------------------- workspaces
  function renderWorkspaces(list) {
    const box = $('ws-list');
    box.textContent = '';
    const rows = list.slice();
    rows.sort((a, b) => (isLive(b.state) ? 1 : 0) - (isLive(a.state) ? 1 : 0) || String(b.createdAt).localeCompare(String(a.createdAt)));
    $('ws-count').textContent = rows.length;
    for (const ws of rows) {
      const card = document.createElement('div');
      card.className = 'ws' + (ws.wsId === currentWs ? ' active' : '');
      card.title = ws.wsId;
      const l1 = document.createElement('div');
      l1.className = 'line1';
      const proj = document.createElement('span');
      proj.className = 'proj';
      proj.textContent = ws.project || '-';
      const badge = document.createElement('span');
      badge.className = 'badge ' + (ws.state || '');
      badge.textContent = ws.state || '-';
      l1.appendChild(proj); l1.appendChild(badge);
      const id = document.createElement('div');
      id.className = 'id';
      id.textContent = ws.taskId || ws.wsId;
      const l2 = document.createElement('div');
      l2.className = 'line2';
      l2.textContent = (ws.mode || '-') + ' · tab ' + (ws.tabCount || 0) + ' · ' +
        ((ws.display && ws.display.placement && ws.display.placement.mode) || 'n/a');
      card.appendChild(l1); card.appendChild(id); card.appendChild(l2);
      card.addEventListener('click', () => selectWs(ws.wsId));
      box.appendChild(card);
    }
  }

  function selectWs(wsId) {
    if (wsId === currentWs) return;
    currentWs = wsId;
    lastEtag = null; lastHash = null; lastSeq = 0; lastFrameAt = null;
    $('ops').textContent = '';
    $('payload').textContent = 'DOM / Accessibility Tree 只在点击时抓取，同一内容不会重复传输（返回 unchanged + rawId）。';
    $('payload-kind').textContent = '未请求';
    $('payload-meta').textContent = '';
    payloadRaw = null;
    $('payload-more').disabled = true;
    restartStream();
    refreshState();
    refreshFrame(true);
    refreshPolicy();
    refreshArtifacts();
  }

  // ----------------------------------------------------------------- header
  function renderHeader(data) {
    $('chip-net').textContent = 'net: ' + ((data.config && data.config.policy && data.config.policy.networkPolicy) || '-');
    $('chip-active').textContent = 'active: ' + (data.activeCount || 0);
    const monitor = data.panel && data.panel.display;
    $('chip-display').textContent = 'display: ' + (monitor && monitor.device ?
      (monitor.device + (monitor.primary ? ' (主)' : ' (副)')) : '-');
    const chipLive = $('chip-live');
    chipLive.textContent = '已连接';
    chipLive.className = 'chip ok';
    $('dot').className = 'dot ok';
  }

  function renderMonitorSelects(data) {
    const monitors = (data.monitors && data.monitors.monitors) || [];
    const openSel = $('nd');
    const placeSel = $('place-target');
    const signature = monitors.map((m) => m.device).join('|');
    if (openSel.dataset.sig !== signature) {
      openSel.textContent = '';
      const auto = document.createElement('option');
      auto.value = ''; auto.textContent = '自动（副屏优先）';
      openSel.appendChild(auto);
      monitors.forEach((m) => {
        const opt = document.createElement('option');
        opt.value = String(m.index);
        opt.textContent = m.device + (m.primary ? ' · 主屏' : ' · 副屏') + ' ' + m.bounds.width + '×' + m.bounds.height;
        openSel.appendChild(opt);
      });
      placeSel.textContent = '';
      monitors.forEach((m) => {
        const opt = document.createElement('option');
        opt.value = String(m.index);
        opt.textContent = m.device + (m.primary ? ' · 主屏' : ' · 副屏');
        placeSel.appendChild(opt);
      });
      openSel.dataset.sig = signature;
    }
  }

  // ------------------------------------------------------------- current ws
  function findWs(data, wsId) {
    return (data.workspaces || []).find((w) => w.wsId === wsId) || null;
  }

  function renderCurrent(ws) {
    if (!ws) {
      $('m-task').textContent = '-';
      $('m-state').textContent = '-';
      $('m-mode').textContent = '-';
      $('m-profile').textContent = '-';
      $('m-display').textContent = '-';
      $('m-counters').textContent = '-';
      $('tabs').textContent = '';
      $('tabs-count').textContent = '0';
      frameEmpty.style.display = 'block';
      frameEmpty.textContent = '尚未选择活动工作空间';
      frameEl.style.display = 'none';
      pausedVeil.classList.remove('show');
      return;
    }
    $('m-task').textContent = ws.wsId;
    $('m-task').title = ws.wsId;
    $('m-state').textContent = ws.state + (ws.paused ? ' · paused' : '');
    $('m-mode').textContent = ws.mode;
    const profile = ws.profile || {};
    $('m-profile').textContent = profile.name || '-';
    $('m-profile').title = profile.dir || '';
    const placement = (ws.display && ws.display.placement) || null;
    $('m-display').textContent = placement ? (placement.mode || '-') : (ws.headless ? 'headless' : '-');
    $('m-display').title = placement && placement.placedOn ? placement.placedOn : '';
    const counters = ws.counters || {};
    $('m-counters').textContent = 'op ' + (counters.ops || 0) + ' · shot ' + (counters.screenshots || 0) +
      ' · dl ' + (counters.downloads || 0) + ' · up ' + (counters.uploads || 0);
    $('tabs-count').textContent = String((ws.tabs || []).length);

    $('frame-tag').textContent = ws.headless ? 'AI 当前页面（headless）' : 'AI 当前页面（有界面）';
    $('frame-url').textContent = ws.url || '-';
    frameEmpty.textContent = isLive(ws.state) ? '等待第一帧…' : '工作空间已结束 · 归档中保留最后画面';
    pausedVeil.classList.toggle('show', Boolean(ws.paused));

    const tabs = $('tabs');
    tabs.textContent = '';
    (ws.tabs || []).forEach((tab) => {
      const el = document.createElement('div');
      el.className = 'tab' + (tab.active ? ' active' : '');
      const t = document.createElement('span'); t.className = 't'; t.textContent = tab.title || '(无标题)';
      const u = document.createElement('span'); u.className = 'u'; u.textContent = tab.url;
      el.appendChild(t); el.appendChild(u);
      el.title = tab.url;
      el.addEventListener('click', () => act('tabSwitch', { index: tab.index }).then(refreshState).catch(() => {}));
      tabs.appendChild(el);
    });
    if (!(ws.tabs || []).length) {
      const empty = document.createElement('div');
      empty.className = 'empty-line';
      empty.textContent = isLive(ws.state) ? '没有可读出标签页' : '工作空间已结束';
      tabs.appendChild(empty);
    }
  }

  function showFrameImage() {
    frameEl.style.display = 'block';
    frameEmpty.style.display = 'none';
  }

  frameEl.addEventListener('error', () => {
    frameEl.style.display = 'none';
    frameEmpty.style.display = 'block';
    frameEmpty.textContent = '画面加载失败（帧可能已过期）';
  });

  // -------------------------------------------------------------- frame
  async function refreshFrame(force) {
    if (!currentWs) return;
    const ws = state ? findWs(state, currentWs) : null;
    if (!ws) return;
    const url = '/api/frame?ws=' + encodeURIComponent(currentWs) +
      (force || !lastHash ? '' : '&since=' + encodeURIComponent(lastHash));
    const headers = {};
    if (!force && lastEtag) headers['If-None-Match'] = lastEtag;
    let res;
    try {
      res = await fetch(url, { cache: 'no-store', headers });
    } catch (err) {
      return;
    }
    if (res.status === 304) return;
    const type = res.headers.get('Content-Type') || '';
    if (!type.includes('image')) {
      const json = await res.json().catch(() => ({}));
      const frame = json.frame || {};
      if (!frame.available) {
        frameEl.style.display = 'none';
        frameEmpty.style.display = 'block';
        frameEmpty.textContent = '当前没有可用画面（' + (frame.reason || frame.note || 'headless 无窗口') + '）';
      }
      return;
    }
    const blob = await res.blob();
    const previous = frameEl.dataset.blob;
    frameEl.src = URL.createObjectURL(blob);
    frameEl.dataset.blob = frameEl.src;
    if (previous) URL.revokeObjectURL(previous);
    lastEtag = res.headers.get('ETag');
    lastHash = res.headers.get('X-Frame-Hash');
    lastFrameAt = res.headers.get('X-Frame-At');
    showFrameImage();
    $('frame-at').textContent = lastFrameAt ? ('帧 ' + lastFrameAt.slice(11, 19)) : '-';
  }

  function scheduleFrame() {
    if (frameTimer) clearInterval(frameTimer);
    frameTimer = setInterval(() => { refreshFrame(false); }, 2000);
  }

  // ---------------------------------------------------------------- state
  async function refreshState() {
    try {
      const data = await get('/api/state');
      state = data;
      renderHeader(data);
      renderMonitorSelects(data);
      renderWorkspaces(data.workspaces || []);
      if (!currentWs) {
        const live = (data.workspaces || []).find((w) => isLive(w.state));
        if (live) {
          currentWs = live.wsId;
          restartStream();
        }
      }
      renderCurrent(findWs(data, currentWs));
      if (currentWs) {
        const ws = findWs(data, currentWs);
        if (ws && ws.state === 'closed' && ws.archiveRun) refreshArtifacts();
      }
    } catch (err) {
      $('chip-live').textContent = '面板失联';
      $('chip-live').className = 'chip bad';
      $('dot').className = 'dot';
    }
  }

  // ----------------------------------------------------------------- ops
  function appendOps(entries) {
    const box = $('ops');
    let added = false;
    for (const entry of entries) {
      if (entry.wsId !== currentWs) continue;
      if (entry.seq <= lastSeq) continue;
      lastSeq = entry.seq;
      const line = document.createElement('div');
      line.className = 'op ' + (entry.level || 'info');
      const t = document.createElement('span');
      t.className = 't';
      t.textContent = String(entry.at || '').slice(11, 19);
      const txt = document.createElement('span');
      txt.className = 'txt';
      txt.textContent = entry.text;
      txt.title = JSON.stringify(entry.detail || {});
      line.appendChild(t); line.appendChild(txt);
      box.appendChild(line);
      added = true;
    }
    while (box.childElementCount > 260) box.removeChild(box.firstChild);
    if (added) box.scrollTop = box.scrollHeight;
  }

  let stream = null;
  function restartStream() {
    if (stream) { stream.close(); stream = null; }
    if (!currentWs) return;
    try {
      stream = new EventSource('/api/events?ws=' + encodeURIComponent(currentWs));
      stream.addEventListener('op', (event) => {
        $('live').classList.remove('off');
        try { appendOps([JSON.parse(event.data)]); } catch (e) { /* ignore */ }
      });
      stream.onerror = () => $('live').classList.add('off');
    } catch (err) {
      $('live').classList.add('off');
    }
  }

  // -------------------------------------------------------------- policy
  async function refreshPolicy() {
    if (!currentWs) return;
    let policy;
    try { policy = await get('/api/policy?ws=' + encodeURIComponent(currentWs)); } catch (err) { return; }
    const checks = $('checks');
    checks.textContent = '';
    (policy.checks || []).forEach((check) => {
      const row = document.createElement('div');
      row.className = 'check';
      const flag = document.createElement('span');
      flag.className = 'flag' + (check.ok ? '' : ' bad');
      const name = document.createElement('span');
      name.textContent = check.name;
      const detail = document.createElement('span');
      detail.className = 'd';
      detail.textContent = String(check.detail || '').slice(0, 34);
      row.appendChild(flag); row.appendChild(name); row.appendChild(detail);
      checks.appendChild(row);
    });

    const net = policy.network || {};
    const kv = $('policy-kv');
    kv.textContent = '';
    const rows = [
      ['策略', net.policy || '-'],
      ['回环端口', (net.loopbackPorts || []).join(',') || '不限'],
      ['私网', net.allowPrivateNetwork ? '允许' : '拒绝'],
      ['域名白名单', (net.allowedHosts || []).join(',') || '无'],
      ['上传根', String((policy.upload && policy.upload.roots || []).length)],
      ['下载根', (policy.download && policy.download.root) || '-'],
    ];
    rows.forEach(([k, v]) => {
      const b = document.createElement('b'); b.textContent = k;
      const s = document.createElement('span'); s.textContent = String(v); s.title = String(v);
      kv.appendChild(b); kv.appendChild(s);
    });

    const domains = $('domains');
    domains.textContent = '';
    const visited = (policy.domains && policy.domains.visited) || [];
    if (!visited.length) {
      const e = document.createElement('span'); e.className = 'empty-line'; e.textContent = '尚未访问任何域';
      domains.appendChild(e);
    }
    visited.forEach((host) => {
      const pill = document.createElement('span');
      pill.className = 'pill'; pill.textContent = host;
      domains.appendChild(pill);
    });

    const blocks = $('blocks');
    blocks.textContent = '';
    const blocked = (policy.domains && policy.domains.blocked) || [];
    if (!blocked.length) {
      const e = document.createElement('div'); e.className = 'empty-line'; e.textContent = '没有被拦截的请求';
      blocks.appendChild(e);
    }
    blocked.slice(-6).reverse().forEach((block) => {
      const line = document.createElement('div');
      line.className = 'block';
      line.textContent = String(block.at || '').slice(11, 19) + ' ' + (block.kind || '') + ' ' + (block.host || '') +
        ' · ' + String(block.reason || '').slice(0, 60);
      blocks.appendChild(line);
    });

    const roots = $('upload-roots');
    roots.textContent = '';
    ((policy.upload && policy.upload.roots) || []).forEach((root) => {
      const b = document.createElement('b'); b.textContent = '根';
      const s = document.createElement('span'); s.textContent = root; s.title = root;
      roots.appendChild(b); roots.appendChild(s);
    });
    const accepted = (policy.upload && policy.upload.acceptedCount) || 0;
    const b2 = document.createElement('b'); b2.textContent = '已接受';
    const s2 = document.createElement('span'); s2.textContent = String(accepted);
    roots.appendChild(b2); roots.appendChild(s2);
  }

  // ------------------------------------------------------------- artifacts
  async function refreshArtifacts() {
    if (!currentWs) return;
    let data;
    try { data = await get('/api/artifacts?ws=' + encodeURIComponent(currentWs)); } catch (err) { return; }
    const runs = $('runs');
    runs.textContent = '';
    if (!(data.runs || []).length) {
      const e = document.createElement('div'); e.className = 'empty-line';
      e.textContent = '关闭或点击“立即归档”后生成统一归档';
      runs.appendChild(e);
    }
    (data.runs || []).slice(0, 3).forEach((run) => {
      const el = document.createElement('div');
      el.className = 'run';
      const r1 = document.createElement('div'); r1.className = 'r1';
      const name = document.createElement('span'); name.textContent = run.runId;
      const outcome = document.createElement('span'); outcome.textContent = run.outcome || '-';
      r1.appendChild(name); r1.appendChild(outcome);
      const counts = run.counts || {};
      const r2 = document.createElement('div'); r2.className = 'r2';
      r2.textContent = '截图 ' + (counts.screenshots || 0) + ' · 下载 ' + (counts.downloads || 0) +
        ' · 日志 ' + (counts.logs || 0) + ' · 结果 ' + (counts.results || 0) +
        ' · ' + Math.round((run.bytes || 0) / 1024) + ' KB';
      el.appendChild(r1); el.appendChild(r2);
      runs.appendChild(el);
    });

    const files = $('files');
    files.textContent = '';
    (data.files || []).slice(0, 40).forEach((file) => {
      const row = document.createElement('div');
      row.className = 'file';
      const link = document.createElement('a');
      link.textContent = file.rel;
      link.title = file.rel;
      const run = (data.runs && data.runs[0] && data.runs[0].runId) || '';
      link.href = '/api/artifact?ws=' + encodeURIComponent(currentWs) + '&run=' + encodeURIComponent(run) +
        '&rel=' + encodeURIComponent(file.rel);
      link.target = '_blank';
      const size = document.createElement('span');
      size.textContent = Math.max(1, Math.round(file.bytes / 1024)) + 'K';
      row.appendChild(link); row.appendChild(size);
      files.appendChild(row);
    });
  }

  // ---------------------------------------------------------------- payload
  function renderPayload(kind, result) {
    $('payload-kind').textContent = kind + (result.unchanged ? ' · unchanged' : '');
    const lines = [];
    if (result.unchanged) {
      lines.push('内容未变化，未重复传输。');
      lines.push('hash: ' + result.hash);
      lines.push('rawId: ' + result.rawId);
    } else {
      lines.push(JSON.stringify(result.summary || {}, null, 2));
      if (result.preview) lines.push('\npreview:\n' + JSON.stringify(result.preview, null, 2).slice(0, 2400));
      lines.push('\nhash: ' + result.hash + '  bytes: ' + result.bytes);
      lines.push('rawId: ' + result.rawId + '（完整内容保存在本地，可按需分页读取）');
    }
    $('payload').textContent = lines.join('\n');
    $('payload-meta').textContent = (result.bytes || 0) + ' B';
    payloadRaw = result.rawId || null;
    payloadOffset = 0;
    $('payload-more').disabled = !payloadRaw || Boolean(result.unchanged);
  }

  async function fetchRawMore() {
    if (!payloadRaw || !currentWs) return;
    const data = await get('/api/raw?ws=' + encodeURIComponent(currentWs) + '&rawId=' +
      encodeURIComponent(payloadRaw) + '&offset=' + payloadOffset + '&limit=4000');
    $('payload').textContent = data.text || '';
    payloadOffset = (data.offset || 0) + String(data.text || '').length;
    $('payload-meta').textContent = payloadOffset + ' / ' + (data.totalChars || 0) + ' 字符';
    $('payload-more').disabled = !data.truncated;
  }

  // --------------------------------------------------------------- actions
  function bind(id, handler) {
    const el = $(id);
    if (el) el.addEventListener('click', handler);
  }

  bind('open', async () => {
    const project = ($('np').value || 's05-demo').trim();
    const mode = $('nm').value;
    const monitorIndex = $('nd').value === '' ? null : Number($('nd').value);
    const url = ($('nu').value || '').trim();
    const btn = $('open');
    btn.disabled = true;
    try {
      const result = await act('open', { project, mode, monitorIndex, url, wsId: null });
      currentWs = result.wsId;
      lastEtag = null; lastHash = null;
      toast('已打开 ' + result.wsId);
      restartStream();
      await refreshState();
      refreshFrame(true);
      refreshPolicy();
      refreshArtifacts();
    } catch (err) { /* toast already shown */ } finally { btn.disabled = false; }
  });

  bind('pause', () => act('pause').then(() => { refreshState(); refreshFrame(true); }));
  bind('resume', () => act('resume').then(() => { refreshState(); refreshFrame(true); }));
  bind('cancel', () => act('cancel').then((r) => { toast('已取消并归档'); refreshState(); refreshFrame(true); refreshArtifacts(); }));
  bind('close', () => act('close').then((r) => {
    toast('已关闭，浏览器进程释放，归档 ' + ((r.archive && r.archive.runId) || ''));
    refreshState(); refreshFrame(true); refreshArtifacts();
  }));
  bind('place', () => act('place', { monitorIndex: Number($('place-target').value || 0) })
    .then((p) => { toast('已放置到 ' + p.device + ' · ' + ((p.placement || {}).mode || '')); refreshState(); refreshFrame(true); }));
  bind('frame-refresh', () => refreshFrame(true));
  bind('shot', () => act('screenshot', { label: 'manual' })
    .then((s) => { toast('已截图 ' + (s.path || '')); refreshArtifacts(); }));
  bind('archive', () => act('archive').then((a) => { toast('已归档 ' + a.runId); refreshArtifacts(); }));
  bind('tab-new', () => act('tabNew', { url: ($('frame-url').textContent || '').replace(/#.*$/, '') })
    .then(() => refreshState()).catch(() => {}));
  bind('tab-close', () => {
    const ws = state ? findWs(state, currentWs) : null;
    const index = ws && ws.activeIndex !== undefined ? ws.activeIndex : 0;
    act('tabClose', { index }).then(() => refreshState()).catch(() => {});
  });
  bind('probe', async () => {
    const url = ($('probe-url').value || '').trim();
    if (!url) return;
    try {
      const result = await act('probeHost', { url, wsId: currentWs });
      $('probe-out').textContent = (result.allowed ? '允许' : '拒绝') + ' · ' + (result.reason || '') +
        ' · ' + (result.host || '');
      refreshPolicy();
    } catch (e) { /* ignore */ }
  });
  bind('payload-more', fetchRawMore);

  bind('dom', async () => {
    try {
      const result = await act('dom', { maxNodes: 300, sinceHash: lastDomHash });
      lastDomHash = result.hash;
      renderPayload('DOM', result);
      refreshState();
    } catch (e) { /* ignore */ }
  });
  bind('ax', async () => {
    try {
      const result = await act('ax', { maxNodes: 300, sinceHash: lastAxHash });
      lastAxHash = result.hash;
      renderPayload('A11y', result);
      refreshState();
    } catch (e) { /* ignore */ }
  });

  // ----------------------------------------------------------------- boot
  async function boot() {
    try {
      const health = await get('/api/health');
      if (health && health.url) { /* cookie is valid */ }
    } catch (err) {
      toast('无法访问面板 API：' + err.message, true);
    }
    await refreshState();
    if (!currentWs && state && state.config && state.config.site) {
      $('nu').value = 'http://' + state.config.site + '/index.html';
    }
    if (!currentWs) {
      const live = (state.workspaces || []).find((w) => isLive(w.state));
      if (live) currentWs = live.wsId;
    }
    if (currentWs) {
      restartStream();
      refreshFrame(true);
      refreshPolicy();
      refreshArtifacts();
    }
    scheduleFrame();
    setInterval(refreshState, 1500);
    setInterval(() => { if (currentWs) { refreshPolicy(); } }, 6000);
    setInterval(() => { if (currentWs) { refreshArtifacts(); } }, 8000);
  }

  boot();
})();
