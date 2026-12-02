(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var UNKNOWN = 'UNKNOWN';
  var state = {
    projects: [],
    current: '',
    home: null,
    draft: null,
    session: '',
    newSessionPending: false,
    messages: [],
    mode: 'balanced',
    tab: 'home',
    timer: null,
    runTimer: null,
    clients: [],
    catalogMode: '',
    advanced: false,
    settings: null
  };

  var REASON_HELP = {
    ARTIFACT_MISSING: { why: '步骤没有写出声明的产物，或路径与声明不一致。', next: '打开“产物与测试”核对路径；再次执行会重试该步骤。' },
    PROCESS_EXITED_NONZERO: { why: '本地执行进程以非零退出码结束：常见于代码报错、测试失败，或声明的产物根本没有写出。', next: '先看下方运行日志定位报错行；修正代码或删掉错误的产物声明，再点“恢复/再次执行”。' },
    TESTS_FAILED: { why: '本地真实测试退出码非 0，失败日志已记录。', next: '查看 test_stderr.log；修复实现后再次执行。' },
    IMPORT_CHECK_FAILED: { why: '产物无法导入或基本接口断言失败。', next: '检查实现文件能否 import，再重新执行。' },
    REVIEW_REJECTED: { why: '复核步骤对实际产物给出否决。', next: '查看 review.json 的具体缺陷，修改后再次执行。' },
    LAUNCH_BUDGET_EXHAUSTED: { why: '本项目启动次数预算已用完。', next: '在项目预算中显式增加授权，或改用 Local 步骤。' },
    BUDGET_EXCEEDED: { why: '预算/配额闸门拒绝本次启动。', next: '检查 quota_policy 与项目预算，不要绕过闸门。' },
    QUOTA_BLOCKED: { why: '客户端额度已耗尽，且明确禁止自动购买。', next: '更换可用客户端或等待额度恢复；不要自动重放。' },
    CLIENT_BLOCKED: { why: '客户端被闸门或能力快照阻断。', next: '到“客户端与资源”检查认证、安装与启用状态。' },
    NO_SESSION_CONTEXT: { why: '客户端没有可用的登录会话。', next: '先在客户端完成登录，再重试。' },
    MODEL_INVALID: { why: '所选模型不在当前模式允许清单内。', next: '改选允许的模型，或切换执行模式。' },
    FORBIDDEN_POLICY: { why: '策略禁止该客户端执行。', next: '改用允许的客户端；不要关闭策略。' },
    TIMEOUT: { why: '步骤超过超时时间仍未完成。', next: '检查日志与进程；必要时提高单步超时后重试。' },
    STOP_REQUESTED: { why: '用户或面板请求了取消，步骤被主动停止。', next: '确认代码未被半途改坏；需要时点“恢复”继续。' },
    CANCELLED: { why: '步骤被取消，未产生最终结果。', next: '查看产物是否完整；确认后再恢复或重跑。' },
    DEPENDENCY_NOT_SATISFIED: { why: '上游依赖没有成功，当前步骤无法开始。', next: '先修复依赖步骤，再恢复运行。' },
    CONTROLLER_RUN_LOST: { why: 'Controller 与执行进程失去联系，无法确认状态。', next: '先核对日志和产物，不要盲目重放。' },
    UNKNOWN_REQUIRES_RECONCILE: { why: '执行结果无法自动判定，需要人工核对。', next: '查看产物、日志与进程记录，确认后手动对账。' },
    PROCESS_NOT_STARTED: { why: '执行进程没有成功启动。', next: '检查客户端路径与权限，修复后再试。' },
    INPUT_INVALID: { why: '步骤输入不合法或缺少必要字段。', next: '回到计划草稿修正输入，再生成/执行。' },
    UNCERTAIN: { why: '启动结果无法确认（可能已执行但无回执）。', next: '先核对产物与日志，再决定是否重试；不要盲目重放。' },
    BLOCKED_BY_DEP: { why: '依赖步骤未成功，当前步骤被阻塞。', next: '先修复上游失败步骤。' }
  };

  var ROUTE_REASON_ZH = {
    'single objective; one worker is enough': '单一目标，一个执行者即可完成',
    'complex or constrained': '目标复杂或带约束，需要多步骤依赖与校验',
    'multiple objectives or review': '包含多个目标或需要独立审查，不能压成单步',
    'multiple artifact paths': '涉及多个产物路径，需要拆成多个步骤',
    'hold markers': '目标包含“先确认/再执行”等需要停顿的约束',
    'not build goal': '不是可直接构建的目标，需要完整规划'
  };
  function routeReasonText(code) {
    return ROUTE_REASON_ZH[code] || code || '';
  }

  function reasonHelp(code) {
    return REASON_HELP[String(code || '').toUpperCase()] || {
      why: '该原因码没有登记可读解释。', next: '查看步骤错误详情与运行日志，再决定下一步。'
    };
  }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }
  function unknown(v) { return (v === null || v === undefined || v === '') ? UNKNOWN : v; }
  function statusLabel(s) {
    return ({ PENDING: '待执行', RUNNING: '执行中', COMPLETED: '已完成', FAILED: '失败',
      BLOCKED: '阻塞', BLOCKED_BY_DEP: '依赖阻塞', CANCELLED: '已取消', UNCERTAIN: '结果不明',
      REVIEW_REQUIRED: '待审查', ACCEPTED: '审查通过', REJECTED: '审查否决',
      NOT_REQUIRED: '无需审查' })[s] || unknown(s);
  }
  function statusClass(s) { return String(s || '').toLowerCase().replace(/_/g, '-'); }
  function fmtTime(v) {
    if (!v) return UNKNOWN;
    try { return new Date(v).toLocaleString(); } catch (e) { return String(v); }
  }
  function toast(text, isErr) {
    var box = $('msgBox');
    box.hidden = false;
    box.className = 'msgbox' + (isErr ? ' err' : '');
    box.textContent = text;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { box.hidden = true; }, isErr ? 9000 : 5000);
  }
  function setConn(ok) {
    var b = $('connBadge');
    b.textContent = ok ? '本地面板已连接' : '面板连接失败';
    b.className = 'badge ' + (ok ? 'badge-ok' : 'badge-err');
  }

  async function api(path, opts) {
    opts = opts || {};
    var url = new URL(path, location.origin);
    if (opts.query) {
      Object.keys(opts.query).forEach(function (k) {
        if (opts.query[k] !== undefined && opts.query[k] !== null) url.searchParams.set(k, opts.query[k]);
      });
    }
    var init = { method: opts.method || 'GET', headers: { 'Accept': 'application/json' } };
    if (opts.body) {
      init.method = 'POST';
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    var res = await fetch(url.toString(), init);
    var payload;
    try { payload = await res.json(); } catch (e) { throw new Error('服务返回非 JSON 内容'); }
    if (payload && payload.ok === false) throw new Error(payload.error || '请求失败');
    if (!res.ok) throw new Error((payload && payload.error) || ('HTTP ' + res.status));
    return payload && Object.prototype.hasOwnProperty.call(payload, 'data') ? payload.data : payload;
  }
  function withProject(extra) {
    var body = Object.assign({}, extra || {});
    if (state.current) body.project = state.current;
    return body;
  }
  function makeDownloadUrl(path) {
    return '/api/artifact-download?project=' + encodeURIComponent(state.current || '') +
      '&path=' + encodeURIComponent(path || '');
  }

  // ------------------------------------------------------------------
  // 项目
  // ------------------------------------------------------------------
  async function loadProjects() {
    try {
      var data = await api('/api/projects');
      state.projects = data.projects || [];
      renderProjects();
      setConn(true);
    } catch (e) {
      setConn(false);
      $('projectList').innerHTML = '<p class="muted">读取项目失败：' + esc(e.message) + '</p>';
    }
  }

  function renderProjects() {
    var q = ($('projectSearch').value || '').trim().toLowerCase();
    var box = $('projectList');
    var list = state.projects.filter(function (p) {
      if (!q) return true;
      return (p.display_name + ' ' + p.path + ' ' + (p.goal || '')).toLowerCase().indexOf(q) >= 0;
    });
    if (!list.length) {
      box.innerHTML = '<p class="muted">没有匹配项目。可以在对话区直接描述目标，或点“新建/导入”。</p>';
      return;
    }
    box.innerHTML = list.map(function (p) {
      var c = p.counts || {};
      var active = p.path === state.current ? ' active' : '';
      var bits = [];
      if (c.running) bits.push('执行中 ' + c.running);
      if (c.failed) bits.push('失败 ' + c.failed);
      if (p.mode_label) bits.push(p.mode_label);
      return '<button class="project-item' + active + '" data-project="' + esc(p.path) + '">' +
        '<div class="pi-top"><span class="pi-name">' + esc(p.display_name || p.path) + '</span>' +
        '<span class="pi-count">' + (c.completed || 0) + '/' + (c.total || 0) + '</span></div>' +
        '<div class="pi-goal">' + esc((p.goal || '未填写目标').slice(0, 90)) + '</div>' +
        '<div class="pi-meta">' + esc(bits.join(' · ') || '自定义 DAG') + '</div></button>';
    }).join('');
    Array.prototype.forEach.call(box.querySelectorAll('[data-project]'), function (btn) {
      btn.addEventListener('click', function () { selectProject(btn.getAttribute('data-project')); });
    });
  }

  async function selectProject(path) {
    state.current = path || '';
    state.messages = [];
    state.draft = null;
    state.session = '';
    state.newSessionPending = false;
    renderProjects();
    if (!state.current) { renderEmpty(); return; }
    await refreshAll();
    await loadSessionMessages();
    toast('已切换项目：' + state.current);
  }

  async function loadParallel() {
    try {
      var data = await api('/api/v14/parallel');
      $('parallelBox').innerHTML =
        '<div class="mini-row"><span>正在运行</span><strong>' + data.running_count + ' / ' +
        data.max_concurrent_projects + '</strong></div>' +
        (data.running || []).map(function (r) {
          return '<div class="mini-row"><span class="mono">' + esc(r.project) + '</span>' +
            '<span class="mini-chip">' + esc(r.mode_label) + '</span></div>';
        }).join('') +
        '<div class="mini-row"><span>上限</span><span class="mini-chip">' +
        (data.can_start_more ? '可再启动' : '已满') + '</span></div>';
    } catch (e) {
      $('parallelBox').innerHTML = '<p class="muted small">读取失败：' + esc(e.message) + '</p>';
    }
  }

  async function loadAdapters() {
    try {
      var doc = await api('/api/v14/adapters');
      var rows = ['planner', 'memory', 'adaptive'].map(function (key) {
        var item = doc[key] || {};
        var cls = item.status === 'UPSTREAM_IN_USE' ? 'ok'
          : (item.status === 'UPSTREAM_PENDING' ? 'warn' : '');
        return '<div class="mini-row"><span>' + esc(item.task || key) + '</span>' +
          '<span class="mini-chip ' + cls + '">' + esc(item.status || 'UNKNOWN') + '</span></div>';
      }).join('');
      $('adapterBox').innerHTML = rows + '<div class="muted small">未回传的上游一律标记 PENDING</div>';
    } catch (e) {
      $('adapterBox').innerHTML = '<p class="muted small">读取失败：' + esc(e.message) + '</p>';
    }
  }

  // ------------------------------------------------------------------
  // 客户端目录
  // ------------------------------------------------------------------
  async function loadClients(force) {
    if (!force && state.clients.length && state.catalogMode === state.mode) return;
    try {
      var data = await api('/api/clients', { query: { mode: state.mode } });
      state.clients = data.clients || [];
      state.catalogMode = state.mode;
      renderTuneOptions();
      renderClients();
    } catch (e) {
      $('resourceClients').innerHTML = '<p class="muted">读取客户端失败：' + esc(e.message) + '</p>';
    }
  }

  function renderClients() {
    var rows = state.clients || [];
    if (!rows.length) {
      $('resourceClients').innerHTML = '<p class="muted">未返回客户端信息。</p>';
      return;
    }
    $('resourceClients').innerHTML = '<table class="data-table"><thead><tr>' +
      '<th>客户端</th><th>安装/版本</th><th>认证</th><th>在线验证</th><th>可调度</th>' +
      '<th>模型 / 推理档</th><th>计费来源</th><th>说明</th></tr></thead><tbody>' +
      rows.map(function (c) {
        var models = (c.models || []).filter(function (m) { return m.allowed; }).map(function (m) {
          return m.label || m.id;
        });
        var efforts = (c.reasoning_efforts || []).map(function (m) { return m.id; });
        var modelText = (models.join(' / ') || '无') + (efforts.length ? (' · effort: ' + efforts.join('/')) : '');
        var sched = c.selectable ? '<span class="mini-chip ok">可调度</span>'
          : '<span class="mini-chip warn">不可调度 · ' + esc(c.block_reason || '原因 UNKNOWN') + '</span>';
        var ver = c.verification || {};
        var verCell = (ver.online
          ? '<span class="mini-chip ok">' + esc(ver.label || '已验证') + '</span>'
          : '<span class="mini-chip warn">' + esc(ver.label || '未在线验证') + '</span>') +
          '<br><span class="muted small">' + esc(ver.evidence || '') + '</span>';
        return '<tr><td><b>' + esc(c.label || c.agent) + '</b>' +
          (c.fixture ? '<br><span class="mini-chip warn">FIXTURE</span>' : '') +
          '<br><span class="muted small mono">' + esc(c.agent) + '</span></td>' +
          '<td>' + esc(c.status) + '<br><span class="muted small">' + esc(c.version || 'UNKNOWN') + '</span></td>' +
          '<td>' + esc((c.auth || {}).label || UNKNOWN) + '<br><span class="muted small">' +
          esc((c.auth || {}).state || '') + '</span></td>' +
          '<td>' + verCell + '</td>' +
          '<td>' + sched + '</td>' +
          '<td>' + esc(modelText) + '</td>' +
          '<td>' + esc((c.billing || {}).source || UNKNOWN) + '<br><span class="muted small">' +
          esc((c.billing || {}).price || 'UNKNOWN') + '</span></td>' +
          '<td class="small">' + esc((c.billing || {}).detail || '') +
          (c.budget ? '<br>预算：' + esc(c.budget.label) : '') +
          '<br><button class="btn btn-ghost btn-sm" data-client-detail="' + esc(c.agent) + '">配置</button></td></tr>';
      }).join('') + '</tbody></table>' +
      '<div class="muted small">认证状态来自能力快照，不代表此刻可直接调用；历史登录快照不等于在线验证。面板不读取凭据文件。</div>';
    Array.prototype.forEach.call($('resourceClients').querySelectorAll('[data-client-detail]'), function (btn) {
      btn.addEventListener('click', function () { showClientDetail(btn.getAttribute('data-client-detail')); });
    });
  }

  function showClientDetail(agent) {
    var c = (state.clients || []).filter(function (x) { return x.agent === agent; })[0];
    if (!c) return;
    var ver = c.verification || {};
    var rows = [
      ['客户端', c.label + '（' + c.agent + '）'],
      ['安装状态', c.status + ' / 版本 ' + (c.version || 'UNKNOWN')],
      ['认证', ((c.auth || {}).label || UNKNOWN) + '（' + ((c.auth || {}).evidence || '') + '）'],
      ['在线验证', (ver.online ? '已验证' : '未验证') + '：' + (ver.evidence || '')],
      ['可调度', c.selectable ? '当前模式可调度' : ('不可调度：' + (c.block_reason || '原因 UNKNOWN'))],
      ['预算', (c.budget || {}).label || UNKNOWN],
      ['计费来源', (c.billing || {}).source || UNKNOWN],
      ['配置方式', c.agent === 'local'
        ? '无需登录；项目创建后可直接执行。'
        : '先在客户端完成登录，再在“设置 → 客户端授权”显式增加本项目执行预算；未在线验证前不能算已接入。']
    ];
    $('detailTitle').textContent = '客户端配置 · ' + (c.label || c.agent);
    $('detailBody').innerHTML = '<div class="kv-list">' + rows.map(function (r) {
      return '<div><b>' + esc(r[0]) + '</b>：' + esc(r[1]) + '</div>';
    }).join('') + '</div>';
    $('modalDetail').hidden = false;
  }

  function renderTuneOptions() {
    var sel = $('tuneAgent');
    var current = sel.value;
    var rows = (state.clients || []).filter(function (c) {
      return c.agent !== 'opencode' && c.agent !== 'workbuddy' && c.agent !== 'codex';
    });
    sel.innerHTML = '<option value="">保持原计划</option>' + rows.map(function (c) {
      var label = (c.label || c.agent) + (c.selectable ? '' : '（不可用）');
      return '<option value="' + esc(c.agent) + '"' + (c.selectable ? '' : ' disabled') + '>' +
        esc(label) + '</option>';
    }).join('');
    if (current) sel.value = current;
    updateTuneFields();
  }

  function selectedClient() {
    var id = $('tuneAgent').value;
    return (state.clients || []).filter(function (c) { return c.agent === id; })[0] || null;
  }

  function updateTuneFields() {
    var c = selectedClient();
    var msel = $('tuneModel');
    var esel = $('tuneEffort');
    if (!c) {
      msel.innerHTML = '<option value="">客户端默认</option>';
      esel.innerHTML = '<option value="">客户端默认</option>';
      msel.disabled = true; esel.disabled = true;
      $('tuneHint').textContent = '选择客户端后才会显示可用模型；不可用客户端不能应用。';
      return;
    }
    msel.disabled = false; esel.disabled = false;
    var models = (c.models || []).filter(function (m) { return m.allowed; });
    msel.innerHTML = '<option value="">客户端默认</option>' + models.map(function (m) {
      return '<option value="' + esc(m.id) + '">' + esc(m.label || m.id || '客户端默认') + '</option>';
    }).join('');
    var efforts = c.reasoning_efforts || [];
    esel.innerHTML = '<option value="">客户端默认</option>' + efforts.map(function (m) {
      return '<option value="' + esc(m.id) + '">' + esc(m.label || m.id) + '</option>';
    }).join('');
    var bits = [];
    bits.push(c.selectable ? '可调度' : ('不可调度：' + (c.block_reason || '见客户端页')));
    bits.push('认证：' + ((c.auth || {}).label || UNKNOWN));
    bits.push('计费：' + ((c.billing || {}).source || UNKNOWN));
    $('tuneHint').textContent = bits.join(' · ');
  }

  // ------------------------------------------------------------------
  // 首页
  // ------------------------------------------------------------------
  function renderEmpty() {
    $('projectName').textContent = '未选择项目';
    $('projectPath').textContent = '在首页描述目标即可创建项目，或从左侧选择已有项目。';
    var empty = $('homeEmpty');
    if (empty) empty.hidden = false;
    $('projectBadges').innerHTML = '';
    $('homeStats').innerHTML = '';
    $('homeGoal').textContent = '尚未选择项目。';
    $('homeNext').innerHTML = '<p class="muted">暂无。</p>';
    $('homeRunning').textContent = '没有正在运行的步骤。';
    $('homeDivision').innerHTML = '';
    $('homeErrors').innerHTML = '<p class="muted">没有待处理错误。</p>';
    $('homeArtifacts').innerHTML = '<p class="muted">暂无产物。</p>';
    $('homeStatsQuota').innerHTML = '';
    $('planRoute').textContent = '还没有计划草稿。';
    $('planMeta').textContent = '还没有计划草稿。';
    $('planTable').innerHTML = '';
    $('failureBox').innerHTML = '<p class="muted">没有失败步骤。</p>';
    $('sessionHint').textContent = '当前：未选择';
  }

  async function loadHome() {
    if (!state.current) { renderEmpty(); return; }
    try {
      var data = await api('/api/v14/home', { query: { project: state.current } });
      state.home = data;
      renderHome(data);
    } catch (e) {
      toast('读取工作台失败：' + e.message, true);
    }
  }

  function renderHome(h) {
    var empty = $('homeEmpty');
    if (empty) empty.hidden = true;
    $('projectName').textContent = h.display_name || h.project;
    $('projectPath').textContent = h.project;
    var badges = [];
    badges.push('<span class="badge badge-' + statusClass(h.mode.id) + '">' +
      esc(h.mode.label) + '模式</span>');
    badges.push('<span class="badge badge-run">进度 ' + h.progress.percent + '%</span>');
    if (h.counts.FAILED) badges.push('<span class="badge badge-failed">失败 ' + h.counts.FAILED + '</span>');
    if (h.running.active) badges.push('<span class="badge badge-running">执行中</span>');
    if (h.plan.exists && !h.plan.applied) badges.push('<span class="badge badge-cancelled">计划待应用</span>');
    $('projectBadges').innerHTML = badges.join('');

    $('homeStats').innerHTML = [
      statCard('完成步骤', (h.counts.COMPLETED || 0) + ' / ' + h.counts.total, '按 state.json 统计'),
      statCard('运行中', (h.counts.RUNNING || 0), h.running.process && h.running.process.running ? '面板进程存活' : '无面板进程'),
      statCard('待处理错误', (h.errors || []).length, '可自动修复 ' + (h.errors || []).filter(function (e) { return e.repairable; }).length + ' 个'),
      statCard('产物', h.artifacts.verified + ' / ' + h.artifacts.count, '已绑定 SHA-256')
    ].join('');

    $('homeGoal').className = 'goal-box';
    $('homeGoal').textContent = h.goal || '（未填写目标）';

    $('homeNext').innerHTML = (h.next || []).map(function (a) {
      var cls = a.kind === 'DONE' || a.kind === 'DELIVER' ? 'go'
        : (a.kind === 'MANUAL_FIX' ? 'err' : (a.kind === 'AUTO_REPAIR' ? 'warn' : ''));
      return '<div class="next-item"><span class="tag ' + cls + '">' + esc(a.label) + '</span>' +
        '<div class="body"><b>' + esc(a.label) + '</b><span>' + esc(a.detail) + '</span></div></div>';
    }).join('') || '<p class="muted">暂无。</p>';

    if (h.running.steps.length || (h.running.process && h.running.process.running)) {
      var rows = h.running.steps.map(function (s) {
        return '<div class="mini-row"><span>' + esc(s.step_id) + ' ' + esc(s.title) + '</span>' +
          '<span>' + esc(s.agent) + ' · 第 ' + s.attempt + ' 次</span></div>';
      }).join('');
      var proc = h.running.process || {};
      $('homeRunning').className = 'inline-info';
      $('homeRunning').innerHTML = (rows || '<div class="muted small">进程运行中，但 state 暂未标记 RUNNING。</div>') +
        '<div class="muted small">进程 PID ' + esc(proc.pid || '—') + ' · 日志 ' + esc(proc.log || '—') + '</div>';
    } else {
      $('homeRunning').className = 'inline-info muted';
      $('homeRunning').textContent = '没有正在运行的步骤。';
    }

    $('homeDivision').innerHTML = '<table class="data-table"><thead><tr>' +
      '<th>步骤</th><th>角色</th><th>Agent</th><th>模型</th><th>状态</th></tr></thead><tbody>' +
      (h.division || []).map(function (d) {
        return '<tr><td class="mono">' + esc(d.step_id) + '<br><span class="muted small">' + esc(d.title) + '</span></td>' +
          '<td>' + esc(d.role || '') + '</td>' +
          '<td><span class="pill agent-' + esc(d.agent) + '">' + esc(d.agent) + '</span></td>' +
          '<td class="mono">' + esc(d.model) + '</td>' +
          '<td><span class="badge badge-' + statusClass(d.status) + '">' + statusLabel(d.status) + '</span></td></tr>';
      }).join('') + '</tbody></table>';

    $('homeErrors').innerHTML = (h.errors || []).length ? h.errors.map(function (e) {
      var help = reasonHelp(e.reason_code);
      return '<div class="error-item' + (e.repairable ? '' : ' warn') + '">' +
        '<b>' + esc(e.step_id) + ' · ' + esc(e.title) + '</b>' +
        '<div><code>' + esc(e.status) + '</code> <code>' + esc(e.reason_code || 'UNKNOWN') + '</code> · ' +
        (e.repairable ? '可自动修复' : '需要人工处理') + '</div>' +
        '<div class="muted small">' + esc(e.error || help.why) + '</div>' +
        '<div class="suggestion"><b>为什么：</b>' + esc(help.why) + '<br><b>下一步：</b>' + esc(help.next) + '</div></div>';
    }).join('') : '<p class="muted">没有待处理错误。</p>';

    $('homeArtifacts').innerHTML = (h.artifacts.items || []).length ? (h.artifacts.items || []).map(function (a) {
      return '<div class="artifact-item"><span class="mono">' + esc(a.path) + '</span>' +
        '<span class="' + (a.verified ? 'ok' : 'bad') + '">' +
        (a.verified ? '已校验' : (a.exists ? '哈希不一致' : '缺失')) + '</span></div>';
    }).join('') + '<div class="muted small">测试：' + esc(h.artifacts.tests.status) + ' ' +
      esc(h.artifacts.tests.ran_line || '') + '</div>'
      : '<p class="muted">暂无产物。</p>';

    var q = h.quota || {};
    $('homeStatsQuota').innerHTML =
      '<div class="mini-row"><span>本项目预算（启动次数）</span><strong>' +
      esc((q.budget.used || 0) + ' / ' + (q.budget.max || UNKNOWN)) + '</strong></div>' +
      '<div class="mini-row"><span>模型请求 / 本地启动</span><strong>' +
      esc(unknown(q.telemetry.model_requests)) + ' / ' + esc(unknown(q.telemetry.local_launches)) + '</strong></div>' +
      '<div class="mini-row"><span>剩余额度</span><span class="mini-chip warn">' + esc(q.quota) + '</span></div>' +
      '<div class="mini-row"><span>价格</span><span class="mini-chip warn">' + esc(q.price) + '</span></div>' +
      '<div class="mini-row"><span>自动购买</span><span class="mini-chip">' +
      (q.paid_overage_enabled ? '开启' : '关闭') + '</span></div>' +
      '<div class="mini-row"><span>修复轮次 / 执行次数</span><strong>' +
      esc(h.stats.repairs) + ' / ' + esc(h.stats.execution_runs) + '</strong></div>' +
      '<div class="muted small">' + esc(q.note) + '</div>';

    $('sideQuota').textContent = '额度 ' + q.quota + ' · 预算 ' + (q.budget.used || 0) + '/' + (q.budget.max || '?');
    if (h.sessions && h.sessions.session && !state.session && !state.newSessionPending) {
      state.session = h.sessions.session.id;
    }
    if (h.mode && h.mode.id) {
      $('modeSelect').value = h.mode.id; $('homeMode').value = h.mode.id;
      if (state.mode !== h.mode.id) { state.mode = h.mode.id; loadClients(true); }
    }
  }

  function statCard(label, value, hint) {
    return '<div class="stat"><span>' + esc(label) + '</span><strong>' + esc(value) +
      '</strong><small>' + esc(hint) + '</small></div>';
  }

  // ------------------------------------------------------------------
  // 对话与计划
  // ------------------------------------------------------------------
  function pushMessage(role, text, kind) {
    state.messages.push({ role: role, text: text, kind: kind || 'chat', at: new Date().toISOString() });
    renderChat();
  }
  function renderChat() {
    var box = $('chatLog');
    if (!state.messages.length) {
      box.innerHTML = '<p class="muted small">还没有对话。在下面描述你要做什么。</p>';
      return;
    }
    box.innerHTML = state.messages.map(function (m) {
      var who = m.role === 'user' ? '你' : (m.role === 'system' ? '系统' : 'AgentHub');
      return '<div class="chat-msg ' + esc(m.role) + '"><span class="who">' + esc(who) + ' · ' +
        esc(m.kind || 'chat') + '</span><div class="bubble">' + esc(m.text) + '</div></div>';
    }).join('');
    box.scrollTop = box.scrollHeight;
  }

  async function loadSessionMessages() {
    if (!state.current) return;
    try {
      var resume = await api('/api/v14/resume', { query: { project: state.current } });
      var session = resume.session;
      state.session = session ? session.id : '';
      state.newSessionPending = false;
      state.messages = (session && session.messages) ? session.messages.map(function (m) {
        return { role: m.role === 'system' ? 'system' : (m.role === 'user' ? 'user' : 'agent'),
          text: m.text, kind: m.kind, at: m.at };
      }) : [];
      renderChat();
      renderResume(resume);
    } catch (e) { /* 没有会话时忽略 */ }
  }

  function renderResume(resume) {
    if (!resume) { $('resumeBox').textContent = '尚未读取。'; return; }
    var s = resume.state || {};
    var d = resume.draft;
    $('resumeBox').className = 'inline-info';
    $('resumeBox').innerHTML =
      '<div class="mini-row"><span>任务进度</span><strong>' + (s.completed || 0) + '/' + (s.steps || 0) + '</strong></div>' +
      '<div class="mini-row"><span>失败 / 运行中</span><strong>' + (s.failed || 0) + ' / ' + (s.running || 0) + '</strong></div>' +
      '<div class="mini-row"><span>未应用草稿</span><strong>' +
      (d && !d.applied ? (d.step_count + ' 步 · ' + d.mode) : '无') + '</strong></div>' +
      '<div class="mini-row"><span>最近更新</span><strong>' + fmtTime(s.updated_at) + '</strong></div>' +
      '<div class="muted small">' + esc(resume.note) + '</div>';
    $('sessionHint').textContent = '当前：' + (state.session || '未选择（下一条消息开启新会话）');
  }

  async function loadDraft() {
    if (!state.current) return;
    try {
      state.draft = await api('/api/v14/draft', { query: { project: state.current } });
      renderPlan();
    } catch (e) {
      state.draft = null;
      $('planRoute').textContent = '还没有计划草稿。';
      $('planMeta').textContent = '还没有计划草稿。';
      $('planTable').innerHTML = '';
    }
  }

  function renderPlanRoute(d) {
    if (!d || !d.route) {
      $('planRoute').className = 'plan-route muted';
      $('planRoute').textContent = '还没有计划草稿。';
      return;
    }
    var fast = d.route === 'fastpath';
    var stats = d.dag_stats || {};
    var bits = [];
    if (fast) {
      bits.push('单步完成，不需要跨步骤依赖');
    } else {
      bits.push(stats.step_count + ' 个步骤');
      if (stats.depth) bits.push('依赖深度 ' + stats.depth);
      if (stats.max_width) bits.push('同层最多 ' + stats.max_width + ' 个步骤');
    }
    var cls = fast ? 'ok' : (d.complexity === 'complex' ? 'warn' : '');
    $('planRoute').className = 'plan-route';
    $('planRoute').innerHTML =
      '<span class="mini-chip ' + cls + '">' + esc(d.route_label || (fast ? '快速单步' : '完整 DAG')) + '</span> ' +
      '<b>' + esc(bits.join(' · ')) + '</b>' +
      '<div class="muted small">' + esc(routeReasonText(d.route_reason)) + '</div>' +
      (!fast && d.fastpath_blocked_reason ?
        '<div class="muted small">未走快速单步：' + esc(routeReasonText(d.fastpath_blocked_reason)) + '</div>' : '') +
      (!fast ? '<div class="muted small">高级 DAG 默认隐藏；此处只展示自然语言结构，不需要手工编辑依赖。</div>' : '');
  }

  function renderPlan() {
    var d = state.draft;
    if (!d) {
      renderPlanRoute(null);
      $('planMeta').textContent = '还没有计划草稿。';
      $('planTable').innerHTML = '';
      return;
    }
    renderPlanRoute(d);
    var limits = d.limits || {};
    $('planMeta').className = 'inline-info';
    $('planMeta').innerHTML =
      '<div class="mini-row"><span>草稿</span><strong>' + esc(d.id) + ' · 第 ' +
      ((d.revision || 0) + 1) + ' 版</strong></div>' +
      '<div class="mini-row"><span>来源 / 模式</span><strong>' + esc(d.source) + ' / ' + esc(d.mode) + '</strong></div>' +
      '<div class="mini-row"><span>约束</span><strong>' + esc((d.constraints || []).join('；') || '无') + '</strong></div>' +
      '<div class="mini-row"><span>模式上限</span><strong>预算 ' + esc(limits.budget) + ' · 并行 ' +
      esc(limits.max_parallel) + ' · 修复 ' + esc(limits.max_repair_rounds) + '</strong></div>' +
      '<div class="mini-row"><span>是否已应用</span><span class="mini-chip ' +
      (d.applied ? 'ok' : 'warn') + '">' + (d.applied ? '已应用' : '未应用') + '</span></div>' +
      (d.applied_at ? '<div class="muted small">应用时间 ' + fmtTime(d.applied_at) + '</div>' : '');

    $('planTable').className = 'table-box plan-table';
    $('planTable').innerHTML = '<table><thead><tr><th>步骤</th><th>标题</th><th>角色</th><th>客户端</th>' +
      '<th>模型 / reasoning</th><th>依赖</th><th>产物</th></tr></thead><tbody>' +
      (d.steps || []).map(function (s) {
        var model = (s.model || '默认') + (s.reasoning_effort ? (' / ' + s.reasoning_effort) : '');
        return '<tr><td class="mono">' + esc(s.step_id) + '</td><td>' + esc(s.title) + '</td>' +
          '<td class="mono">' + esc(s.role || '') + '</td>' +
          '<td><span class="pill agent-' + esc(s.agent) + '">' + esc(s.agent) + '</span></td>' +
          '<td class="mono">' + esc(model) + '</td>' +
          '<td class="mono">' + esc((s.depends_on || []).join(', ') || '—') + '</td>' +
          '<td class="mono">' + esc((s.expected_artifacts || []).join(', ')) + '</td></tr>';
      }).join('') + '</tbody></table>' +
      ((d.notes || []).length ? '<div class="muted small">' + (d.notes || []).map(esc).join('<br>') + '</div>' : '') +
      ((d.questions || []).length ? '<div class="error-item warn">' + (d.questions || []).map(esc).join('<br>') + '</div>' : '');
  }

  async function sendChat() {
    var text = ($('chatText').value || '').trim();
    if (!text) { toast('请先描述你要做什么', true); return; }
    var attach = ($('chatAttach').value || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    var cons = ($('chatConstraint').value || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    pushMessage('user', text, 'chat');
    $('chatHint').textContent = '正在生成计划…';
    try {
      var body = {
        action: 'chat', text: text, mode: state.mode, attachments: attach, constraints: cons,
        name: ($('chatName').value || '').trim(),
        preferred_agent: $('tuneAgent').value || '',
        preferred_model: $('tuneModel').value || '',
        reasoning_effort: $('tuneEffort').value || ''
      };
      if (state.current) body.project = state.current;
      if (state.session) body.session = state.session;
      var data = await api('/api/v14', { body: body });
      state.current = data.project;
      state.session = data.session_id;
      state.newSessionPending = false;
      state.draft = null;
      pushMessage('agent', data.reply, 'plan');
      $('chatHint').textContent = data.created ? '已新建项目' : (data.imported ? '已导入工程' : '已生成计划');
      $('chatText').value = '';
      await loadProjects();
      await loadHome();
      await loadDraft();
      await loadSessions();
      switchTab('chat');
    } catch (e) {
      pushMessage('system', '出错了：' + e.message, 'error');
      toast('生成计划失败：' + e.message, true);
      $('chatHint').textContent = '';
    }
  }

  async function applyPlan() {
    if (!state.current) { toast('先选择一个项目', true); return; }
    try {
      var data = await api('/api/v14', { body: {
        action: 'apply', project: state.current, session: state.session, mode: state.mode
      } });
      pushMessage('system', '计划已应用：' + data.steps.join(', ') + '（' + data.mode + ' 模式）', 'decision');
      toast('计划已写入任务 DAG');
      await loadDraft();
      await loadHome();
    } catch (e) { toast('应用失败：' + e.message, true); }
  }

  async function tunePlan() {
    if (!state.current) { toast('先选择一个项目', true); return; }
    if (!state.draft) { toast('先生成计划草稿', true); return; }
    var agent = $('tuneAgent').value;
    var model = $('tuneModel').value;
    var effort = $('tuneEffort').value;
    if (!agent && !model && !effort) { toast('请至少选择一项要调整的内容', true); return; }
    try {
      var data = await api('/api/v14', { body: {
        action: 'tune', project: state.current, agent: agent, model: model,
        effort: effort, scope: $('tuneScope').value
      } });
      toast(data.changes.length ? ('已更新草稿：' + data.changes.length + ' 处') : '没有变化');
      pushMessage('system', '已调整草稿：' + (data.changes.join('；') || '无变化'), 'decision');
      await loadDraft();
      await loadHome();
    } catch (e) { toast('调整失败：' + e.message, true); }
  }

  async function planLocalOnly() {
    if (!state.current) { toast('先选择一个项目', true); return; }
    if (!state.draft) { toast('先生成计划草稿', true); return; }
    try {
      await api('/api/v14', { body: {
        action: 'tune', project: state.current, agent: 'local',
        model: '', effort: '', scope: 'all'
      } });
      var hasIndependent = (state.draft.steps || []).some(function (s) {
        return (s.step_id || '').slice(-1) === 'B' ||
          /独立审查/.test(s.title || '') || /independent_review/.test((s.artifacts || []).join(''));
      });
      if (hasIndependent) {
        await api('/api/v14', { body: {
          action: 'revise', project: state.current, instruction: '去掉独立审查'
        } });
      }
      pushMessage('system', '已改为纯 Local 方案' + (hasIndependent ? '并去掉独立审查' : '') +
        '；Local 仅支持确定性任务，不支持的步骤可能被拒绝。', 'decision');
      toast('已改为纯 Local 方案');
      await loadDraft();
      await loadHome();
    } catch (e) { toast('改为 Local 失败：' + e.message, true); }
  }

  async function revisePlan() {
    var text = ($('reviseText').value || '').trim();
    if (!text) { toast('请说明要怎么改', true); return; }
    try {
      var data = await api('/api/v14', { body: {
        action: 'revise', project: state.current, instruction: text, session: state.session
      } });
      pushMessage('user', text, 'revise');
      pushMessage('agent', '已修改计划：' + data.changes.join('；'), 'plan');
      $('reviseText').value = '';
      await loadDraft();
      await loadHome();
    } catch (e) { toast('修改失败：' + e.message, true); }
  }

  async function discardPlan() {
    try {
      await api('/api/v14', { body: { action: 'discard', project: state.current } });
      toast('草稿已丢弃');
      await loadDraft();
      await loadHome();
    } catch (e) { toast('丢弃失败：' + e.message, true); }
  }

  // ------------------------------------------------------------------
  // 运行
  // ------------------------------------------------------------------
  async function startRun() {
    if (!state.current) { toast('先选择一个项目', true); return; }
    try {
      var data = await api('/api/v14', { body: {
        action: 'execute', project: state.current, mode: state.mode, session: state.session
      } });
      toast('已启动运行 PID ' + data.pid + '（' + data.mode + ' 模式）');
      switchTab('run');
      await loadHome();
      await refreshRun();
    } catch (e) { toast('启动失败：' + e.message, true); }
  }

  async function controlRun(action) {
    if (!state.current) { toast('先选择一个项目', true); return; }
    try {
      await api('/api/control', { body: withProject({ action: action }) });
      var labels = { pause: '已请求暂停：当前步骤结束后暂停', resume: '已请求恢复；若进程已退出，会为剩余步骤重新启动', stop: '已请求取消：当前步骤结束后停止（Local 进程按检查点协作式停止）' };
      toast(labels[action] || ('已提交 ' + action));
      await refreshRun();
      await loadHome();
    } catch (e) { toast('操作失败：' + e.message, true); }
  }

  function syncHeaderFromSteps(steps) {
    if (!steps.length) return;
    var counts = { COMPLETED: 0, RUNNING: 0, FAILED: 0, PENDING: 0, UNCERTAIN: 0 };
    steps.forEach(function (s) {
      if (counts.hasOwnProperty(s.status)) counts[s.status] += 1;
    });
    var percent = Math.round(counts.COMPLETED / steps.length * 100);
    var activeItem = document.querySelector('#projectList .project-item.active .pi-count');
    if (activeItem) activeItem.textContent = counts.COMPLETED + '/' + steps.length;
    var badge = $('projectBadges');
    var progress = badge.querySelector('.badge-run');
    if (progress) progress.textContent = '进度 ' + percent + '%';
    var failed = badge.querySelector('.badge-failed');
    if (counts.FAILED) {
      if (!failed) {
        failed = document.createElement('span');
        failed.className = 'badge badge-failed';
        badge.appendChild(failed);
      }
      failed.textContent = '失败 ' + counts.FAILED;
    } else if (failed) {
      failed.remove();
    }
    var active = badge.querySelector('.badge-running');
    if (counts.RUNNING) {
      if (!active) {
        active = document.createElement('span');
        active.className = 'badge badge-running';
        active.textContent = '执行中';
        badge.appendChild(active);
      }
    } else if (active) {
      active.remove();
    }
  }

  async function refreshRun() {
    if (!state.current) return;
    try {
      var view = await api('/api/project', { query: { project: state.current } });
      renderKanban(view.steps || []);
      renderTaskTable(view.steps || []);
      renderFailures(view.steps || []);
      syncHeaderFromSteps(view.steps || []);
      var run = await api('/api/run/status', { query: { project: state.current } });
      $('runStatus').textContent = run.running ? ('运行中 PID ' + run.pid) : '未运行';
      $('runStatus').className = 'badge ' + (run.running ? 'badge-run' : 'badge-muted');
      $('processBox').innerHTML = '<div class="mini-row"><span>进程</span><strong>' +
        esc(run.running ? ('PID ' + run.pid) : '无') + '</strong></div>' +
        '<div class="mini-row"><span>run_id</span><strong>' + esc(run.run_id || '—') + '</strong></div>' +
        '<div class="mini-row"><span>日志</span><strong class="mono">' + esc(run.log || '—') + '</strong></div>';
      var log = await api('/api/run/log', { query: { project: state.current } });
      $('runLog').textContent = (log.log || '暂无日志。').slice(-6000);
      var ev = await api('/api/events', { query: { project: state.current, limit: 40 } });
      $('eventLog').textContent = (ev.events || []).map(function (e) {
        return JSON.stringify(e);
      }).join('\n') || '暂无事件。';
      var exec = await api('/api/v14/execution', { query: { project: state.current } });
      renderExecution(exec);
    } catch (e) { /* 运行中偶尔读不到状态时忽略 */ }
  }

  function renderExecution(exec) {
    if (!exec || !exec.exists) {
      $('execLog').textContent = '暂无执行记录。';
      return;
    }
    var lines = ['模式：' + unknown(exec.mode) + ' · 状态：' + unknown(exec.status) +
      ' · 修复轮次：' + unknown(exec.repairs_total) + ' / ' + unknown(exec.max_repair_rounds),
      '开始：' + fmtTime(exec.started_at) + ' · 结束：' + fmtTime(exec.finished_at),
      '步骤统计：' + JSON.stringify(exec.step_counts || {})];
    if (exec.review_binding) lines.push('审查绑定：' + JSON.stringify(exec.review_binding));
    (exec.rounds || []).forEach(function (r) {
      if (r.kind === 'DISPATCH') {
        lines.push('— 第 0 轮：dispatch → ' + unknown((r.outcome || {}).status));
      } else {
        lines.push('— 第 ' + r.round + ' 轮修复（' + unknown(r.source) + '）：' +
          (r.repairs || []).map(function (x) {
            return x.step_id + '(' + unknown(x.reason_code) + ')';
          }).join(', '));
        lines.push('  dispatch → ' + unknown((r.outcome || {}).status));
      }
    });
    if ((exec.pending_failures || []).length) {
      lines.push('仍失败：' + exec.pending_failures.map(function (p) {
        return p.step_id + '/' + p.reason_code;
      }).join(', '));
    }
    $('execLog').textContent = lines.join('\n');
  }

  function renderKanban(steps) {
    var groups = {
      '进行中': ['RUNNING'], '待执行': ['PENDING'], '完成': ['COMPLETED'],
      '异常': ['FAILED', 'BLOCKED', 'BLOCKED_BY_DEP', 'UNCERTAIN', 'CANCELLED']
    };
    $('kanban').innerHTML = Object.keys(groups).map(function (name) {
      var items = steps.filter(function (s) { return groups[name].indexOf(s.status) >= 0; });
      return '<div class="kcol"><h4>' + esc(name) + ' · ' + items.length + '</h4>' +
        (items.map(function (s) {
          return '<div class="kcard"><b>' + esc(s.step_id) + '</b><b>' + esc(s.title || '') +
            '</b><span>' + esc(s.agent || '') + ' · ' + statusLabel(s.status) + '</span></div>';
        }).join('') || '<p class="muted small">空</p>') + '</div>';
    }).join('');
    var counts = {};
    Object.keys(groups).forEach(function (name) {
      counts[name] = steps.filter(function (s) { return groups[name].indexOf(s.status) >= 0; }).length;
    });
    var done = counts['完成'] || 0;
    var total = steps.length;
    var pct = total ? Math.round(done * 100 / total) : 0;
    var tries = steps.reduce(function (a, s) { return a + (Number(s.attempt || s.attempts) || 0); }, 0);
    $('runStats').innerHTML =
      '<div class="stat-card"><div class="lbl">进度</div><div class="val">' + pct + '%</div>' +
      '<div class="note">' + done + ' / ' + total + ' 已完成</div></div>' +
      '<div class="stat-card"><div class="lbl">进行中</div><div class="val">' + (counts['进行中'] || 0) + '</div>' +
      '<div class="note">RUNNING</div></div>' +
      '<div class="stat-card"><div class="lbl">待执行</div><div class="val">' + (counts['待执行'] || 0) + '</div>' +
      '<div class="note">PENDING</div></div>' +
      '<div class="stat-card"><div class="lbl">异常</div><div class="val ' + ((counts['异常'] || 0) ? 'bad' : '') + '">' +
      (counts['异常'] || 0) + '</div><div class="note">失败 / 阻塞 / 未确认</div></div>' +
      '<div class="stat-card"><div class="lbl">尝试次数</div><div class="val">' + tries + '</div>' +
      '<div class="note">来自 state.steps</div></div>';
  }

  function renderTaskTable(steps) {
    $('taskTable').innerHTML = '<table class="data-table"><thead><tr><th>步骤</th><th>标题</th>' +
      '<th>Agent</th><th>模型 / reasoning</th><th>状态</th><th>尝试</th><th>耗时</th><th>原因</th></tr></thead><tbody>' +
      steps.map(function (s) {
        var model = s.model || s.model_observed || '';
        if (!model || model === 'UNKNOWN') {
          model = s.agent === 'local' ? 'Local 确定性'
            : (s.agent === 'doubao' ? '豆包客户端默认' : 'UNKNOWN');
        }
        if (s.reasoning_effort) model += ' / ' + s.reasoning_effort;
        return '<tr><td class="mono">' + esc(s.step_id) + '</td><td>' + esc(s.title || '') + '</td>' +
          '<td><span class="pill agent-' + esc(s.agent) + '">' + esc(s.agent) + '</span></td>' +
          '<td class="mono">' + esc(model) + '</td>' +
          '<td><span class="badge badge-' + statusClass(s.status) + '">' + statusLabel(s.status) + '</span></td>' +
          '<td>' + esc(s.attempt) + '</td>' +
          '<td class="mono">' + esc((s.metrics && s.metrics.duration_seconds) || '—') + '</td>' +
          '<td class="mono">' + esc(s.reason_code || '') + '<br><span class="muted small">' +
          esc((s.error || '').slice(0, 120)) + '</span></td></tr>';
      }).join('') + '</tbody></table>';
  }

  function renderFailures(steps) {
    var bad = steps.filter(function (s) {
      return ['FAILED', 'BLOCKED', 'BLOCKED_BY_DEP', 'UNCERTAIN', 'CANCELLED'].indexOf(s.status) >= 0;
    });
    $('failureBox').innerHTML = bad.length ? bad.map(function (s) {
      var help = reasonHelp(s.reason_code);
      return '<div class="next-item"><span class="tag err">' + esc(s.step_id) + '</span>' +
        '<div class="body"><b>' + esc(s.title || s.step_id) + ' · ' + statusLabel(s.status) + '</b>' +
        '<span>原因码：' + esc(s.reason_code || 'UNKNOWN') + '</span>' +
        '<span>为什么：' + esc(s.error || help.why) + '</span>' +
        '<span>下一步：' + esc(help.next) + '</span></div></div>';
    }).join('') : '<p class="muted">没有失败步骤。</p>';
  }

  // ------------------------------------------------------------------
  // 产物
  // ------------------------------------------------------------------
  async function loadArtifacts() {
    if (!state.current) return;
    try {
      var tests = await api('/api/test-results', { query: { project: state.current } });
      $('testResultBox').innerHTML = '<div class="mini-row"><span>状态 / 退出码</span><strong>' +
        esc(tests.status) + ' / ' + esc(tests.exit_code) + '</strong></div>' +
        '<div class="mini-row"><span>Ran</span><strong>' + esc(tests.ran_line || '无') + '</strong></div>' +
        '<pre class="pre log-pre">' + esc((tests.stdout_tail || '') + '\n' + (tests.stderr_tail || '')) + '</pre>';
      var view = await api('/api/project', { query: { project: state.current } });
      var arts = (view.artifacts && view.artifacts.items) || [];
      $('artifactList').innerHTML = arts.length ? arts.map(function (a) {
        var cls = a.verified ? 'ok' : 'bad';
        var stateText = a.verified ? '已校验' : (a.missing ? '缺失' : '未校验');
        return '<div class="artifact-item"><span class="mono">' + esc(a.step_id) + ' · ' +
          esc(a.path) + '</span><span class="' + cls + '">' + stateText + '</span>' +
          '<span class="artifact-actions">' +
          '<button class="btn btn-sm" data-preview="' + esc(a.path) + '">预览</button>' +
          (a.missing ? '<span class="muted small">无文件</span>' :
            '<a class="btn btn-sm" href="' + makeDownloadUrl(a.path) + '" download>下载</a>') +
          '</span></div>';
      }).join('') : '<p class="muted">暂无产物。</p>';
      Array.prototype.forEach.call($('artifactList').querySelectorAll('[data-preview]'), function (btn) {
        btn.addEventListener('click', function () {
          $('artifactPath').value = btn.getAttribute('data-preview');
          previewArtifact();
        });
      });
    } catch (e) { toast('读取产物失败：' + e.message, true); }
  }

  async function previewArtifact() {
    var path = ($('artifactPath').value || '').trim();
    if (!path) { toast('请输入产物相对路径', true); return; }
    try {
      var data = await api('/api/artifact-preview', { query: { project: state.current, path: path } });
      $('artifactPreview').textContent = data.binary
        ? ('二进制产物：' + data.bytes + ' bytes · SHA-256 ' + (data.sha256 || 'UNKNOWN'))
        : data.preview;
    } catch (e) { toast('预览失败：' + e.message, true); }
  }

  function downloadArtifact() {
    var path = ($('artifactPath').value || '').trim();
    if (!path) { toast('请先选择或输入产物路径', true); return; }
    var a = document.createElement('a');
    a.href = makeDownloadUrl(path);
    a.download = '';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }

  // ------------------------------------------------------------------
  // 记忆与会话
  // ------------------------------------------------------------------
  async function loadMemory(query) {
    if (!state.current) return;
    try {
      var data = await api('/api/v14/memory', {
        query: { project: state.current, q: query || '', limit: 30 }
      });
      $('memoryList').innerHTML = (data.records || []).length ? data.records.map(function (r) {
        return '<div class="memory-item"><div class="meta"><span class="pill">' + esc(r.kind) +
          '</span><span>' + fmtTime(r.at) + '</span><span>hits ' + esc(r.hits || 1) + '</span></div>' +
          '<div class="text">' + esc(r.text) + '</div></div>';
      }).join('') + '<div class="muted small">共 ' + data.count + ' 条 · 上游 ' +
        esc((data.upstream || {}).status || UNKNOWN) + '</div>'
        : '<p class="muted">暂无记忆。</p>';
    } catch (e) { toast('读取记忆失败：' + e.message, true); }
  }

  async function loadSessions() {
    if (!state.current) return;
    try {
      var data = await api('/api/v14/sessions', { query: { project: state.current } });
      $('sessionList').innerHTML = (data.sessions || []).length ? data.sessions.map(function (s) {
        var current = s.id === state.session;
        return '<div class="session-item' + (current ? ' current' : '') + '" data-session="' + esc(s.id) + '">' +
          '<div class="s-main"><div class="s-title">' + (current ? '● ' : '') + esc(s.title || '未命名会话') +
          (current ? ' <span class="mini-chip ok">当前</span>' : '') + '</div>' +
          '<div class="s-sub">' + esc(s.id) + ' · ' + esc(s.mode) + ' · ' + s.message_count +
          ' 条 · ' + fmtTime(s.updated_at) + '</div>' +
          '<div class="s-sub">' + esc(s.last_text || '') + '</div></div>' +
          '<span class="mini-chip">' + esc(s.status) + '</span></div>';
      }).join('') : '<p class="muted">暂无会话。</p>';
      Array.prototype.forEach.call($('sessionList').querySelectorAll('[data-session]'), function (el) {
        el.addEventListener('click', function () { openSession(el.getAttribute('data-session')); });
      });
      $('sessionHint').textContent = '当前：' + (state.session || '未选择（下一条消息开启新会话）');
    } catch (e) { /* ignore */ }
  }

  async function openSession(id) {
    try {
      var doc = await api('/api/v14/session', { query: { project: state.current, id: id } });
      state.session = id;
      state.newSessionPending = false;
      state.messages = (doc.messages || []).map(function (m) {
        return { role: m.role === 'system' ? 'system' : (m.role === 'user' ? 'user' : 'agent'),
          text: m.text, kind: m.kind, at: m.at };
      });
      renderChat();
      loadSessions();
      switchTab('chat');
      toast('已恢复会话 ' + id);
    } catch (e) { toast('恢复会话失败：' + e.message, true); }
  }

  function newSession() {
    state.session = '';
    state.newSessionPending = true;
    state.messages = [];
    renderChat();
    loadSessions();
    $('sessionHint').textContent = '当前：未选择（下一条消息开启新会话）';
    toast('下一条消息将开启新会话');
  }

  // ------------------------------------------------------------------
  // 工具
  // ------------------------------------------------------------------
  async function loadTools() {
    try {
      var data = await api('/api/v14/tools', { query: { project: state.current } });
      $('toolGrid').innerHTML = (data.tools || []).map(function (t) {
        return '<div class="tool-card"><div class="t-head"><b>' + esc(t.label) + '</b>' +
          '<span class="mini-chip ' + (t.status === 'READY' || t.status === 'CONFIGURED' ? 'ok' : 'warn') +
          '">' + esc(t.status) + '</span></div><div class="t-detail">' + esc(t.detail) + '</div>' +
          '<div class="t-detail">写入：' + esc(t.writes) + '</div></div>';
      }).join('');
      $('templateGrid').innerHTML = (data.workflows || []).map(function (w) {
        return '<div class="tool-card"><div class="t-head"><b>' + esc(w.title) + '</b>' +
          '<span class="mini-chip">' + w.step_count + ' 步</span></div>' +
          '<div class="t-detail">' + esc(w.summary) + '</div>' +
          '<div class="actions"><button class="btn btn-sm" data-template="' +
          esc(w.template_id) + '">载入模板</button></div></div>';
      }).join('');
      Array.prototype.forEach.call($('templateGrid').querySelectorAll('[data-template]'), function (btn) {
        btn.addEventListener('click', function () { applyTemplate(btn.getAttribute('data-template')); });
      });
    } catch (e) { toast('读取工具失败：' + e.message, true); }
  }

  async function invokeTool(tool) {
    if (!state.current) { toast('先选择一个项目', true); return; }
    $('toolOutput').textContent = '正在调用 ' + tool + ' …';
    try {
      var data = await api('/api/v14', {
        body: { action: 'tool', project: state.current, tool: tool, payload: {} }
      });
      $('toolOutput').textContent = JSON.stringify(data, null, 2);
    } catch (e) {
      $('toolOutput').textContent = '调用失败：' + e.message;
    }
  }

  async function applyTemplate(id) {
    if (!state.current) { toast('先选择一个项目', true); return; }
    try {
      await api('/api/templates', { body: withProject({ action: 'apply', template_id: id }) });
      toast('模板已载入任务 DAG');
      await loadHome();
      await refreshRun();
    } catch (e) { toast('载入模板失败：' + e.message, true); }
  }

  // ------------------------------------------------------------------
  // 高级 DAG
  // ------------------------------------------------------------------
  async function loadDag() {
    if (!state.current) { toast('先选择一个项目', true); return; }
    try {
      var view = await api('/api/project', { query: { project: state.current } });
      var specs = (view.steps || []).map(function (s) {
        return {
          step_id: s.step_id, title: s.title, role: s.role, agent: s.agent,
          task_type: s.task_type || undefined, model: s.model || undefined,
          reasoning_effort: s.reasoning_effort || undefined,
          routing_profile: s.routing_profile || undefined,
          depends_on: s.depends_on || [], expected_artifacts: (s.expected_artifacts || []),
          prompt: s.custom_prompt || undefined
        };
      });
      $('dagJson').value = JSON.stringify(specs, null, 2);
      $('dagBox').innerHTML = specs.map(function (s) {
        return '<div class="dag-node"><b>' + esc(s.step_id) + '</b> ' + esc(s.title) +
          ' <span class="muted small">← ' + esc((s.depends_on || []).join(', ') || '无依赖') + '</span></div>';
      }).join('');
    } catch (e) { toast('载入 DAG 失败：' + e.message, true); }
  }

  async function saveDag() {
    var specs;
    try { specs = JSON.parse($('dagJson').value || ''); } catch (e) {
      toast('JSON 解析失败：' + e.message, true); return;
    }
    try {
      var data = await api('/api/plan', { body: withProject({ specs: specs }) });
      toast('DAG 已保存：' + (data.steps || []).join(', '));
      await loadHome();
      await loadDag();
    } catch (e) { toast('保存 DAG 失败：' + e.message, true); }
  }

  async function routingAdvice() {
    try {
      var data = await api('/api/routing/recommend', { query: { task_type: $('routingType').value } });
      $('routingResult').textContent = JSON.stringify(data, null, 2);
    } catch (e) { toast('获取建议失败：' + e.message, true); }
  }

  // ------------------------------------------------------------------
  // 创建 / 导入 / 自检
  // ------------------------------------------------------------------
  async function createProject() {
    var name = ($('newProjectName').value || '').trim();
    var goal = ($('newProjectGoal').value || '').trim();
    if (!name || !goal) { toast('项目名称和目标都要填', true); return; }
    try {
      var data = await api('/api/projects', { body: {
        action: 'create', display_name: name, goal: goal,
        template_id: $('newProjectTemplate').value || null
      } });
      $('modalProject').hidden = true;
      toast('项目已创建：' + data.path);
      await loadProjects();
      await selectProject(data.path);
    } catch (e) { toast('创建失败：' + e.message, true); }
  }

  async function doImport() {
    var source = ($('importSource').value || '').trim();
    if (!source) { toast('请填写工程目录', true); return; }
    try {
      var data = await api('/api/v14', { body: {
        action: 'import', source: source, name: ($('importName').value || '').trim(),
        goal: ($('importGoal').value || '').trim() || null, mode: $('importMode').value
      } });
      $('modalImport').hidden = true;
      toast('已导入：' + data.path + '（' + data.scan.files + ' 个文件）');
      await loadProjects();
      await selectProject(data.path);
    } catch (e) { toast('导入失败：' + e.message, true); }
  }

  async function doctor() {
    try {
      var data = await api('/api/doctor');
      toast('自检 personal_ready=' + data.personal_ready + '，检查项 ' + (data.checks || []).length + ' 个');
    } catch (e) { toast('自检失败：' + e.message, true); }
  }

  // ------------------------------------------------------------------
  // 刷新与事件
  // ------------------------------------------------------------------
  async function refreshAll() {
    await loadHome();
    await refreshRun();
    await loadArtifacts();
    await loadMemory('');
    await loadParallel();
    await loadAdapters();
    await loadTools();
    await loadDraft();
    await loadSessions();
  }

  var VIEWS = {
    home: { tabs: ['home'], defaultTab: 'home' },
    clients: { tabs: ['clients'], defaultTab: 'clients' },
    projects: { tabs: ['chat', 'run', 'artifacts', 'memory'], defaultTab: 'chat' },
    settings: { tabs: ['settings'], defaultTab: 'settings' }
  };

  function viewOfTab(name) {
    var found = 'home';
    Object.keys(VIEWS).forEach(function (v) {
      if (VIEWS[v].tabs.indexOf(name) >= 0) found = v;
    });
    return found;
  }

  function switchView(view) {
    var cfg = VIEWS[view] || VIEWS.home;
    switchTab(cfg.defaultTab);
  }

  function switchTab(name) {
    var view = viewOfTab(name);
    state.tab = name;
    Array.prototype.forEach.call(document.querySelectorAll('.pnav'), function (t) {
      t.classList.toggle('active', t.getAttribute('data-view') === view);
    });
    var sub = $('projectSubnav');
    if (sub) sub.hidden = view !== 'projects';
    Array.prototype.forEach.call(document.querySelectorAll('.subnav'), function (b) {
      b.classList.toggle('active', b.getAttribute('data-tab') === name);
    });
    Array.prototype.forEach.call(document.querySelectorAll('.tab-panel'), function (p) {
      p.classList.toggle('active', p.id === 'tab-' + name);
    });
    if (name === 'dag' && state.current && !($('dagJson').value || '').trim()) loadDag();
    if (name === 'clients') loadResources();
    if (name === 'settings') loadSettings();
    if (name === 'run' && state.current) refreshRun();
    if (name === 'artifacts' && state.current) loadArtifacts();
    if (name === 'memory' && state.current) { loadSessions(); loadMemory(); }
  }

  function showAdvanced() {
    state.advanced = true;
    var detail = $('advDag');
    if (detail) {
      detail.open = true;
      detail.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
    toast('高级 DAG 只用于开发者排障；普通任务不需要编辑');
  }

  async function loadResources() {
    try {
      var modes = await api('/api/v14/modes');
      var cards = (modes.modes || []).map(function (m) {
        return '<div class="res-card"><h4>' + esc(m.label || m.mode) + (m.mode === modes.default_mode ? ' · 默认' : '') + '</h4>' +
          '<div class="kv"><span>步骤预算</span><b>' + esc(m.budget) + '</b></div>' +
          '<div class="kv"><span>最大并行</span><b>' + esc(m.max_parallel) + '</b></div>' +
          '<div class="kv"><span>最大修复轮</span><b>' + esc(m.max_repair_rounds) + '</b></div>' +
          '<div class="kv"><span>单步超时</span><b>' + esc(m.timeout_seconds) + 's</b></div>' +
          '<div class="kv"><span>复核策略</span><b>' + esc(m.review_policy_label || m.review_policy) + '</b></div>' +
          '<div class="kv multi"><span>允许模型</span><b>' + esc((m.allowed_models || []).join(' / ') || 'UNKNOWN') + '</b></div></div>';
      });
      $('resourceModes').innerHTML = cards.join('') || '<p class="muted">未返回模式定义。</p>';
    } catch (e) {
      $('resourceModes').innerHTML = '<p class="muted">读取失败：' + esc(e.message) + '</p>';
    }
    await loadClients(true);
    try {
      var ad = await api('/api/v14/adapters');
      $('resourceAdapters').innerHTML = ['planner', 'memory', 'adaptive'].map(function (k) {
        var item = ad[k] || {};
        return '<div class="mini-row"><span>' + esc(item.task || k) + '</span><strong>' +
          esc(item.status || 'UNKNOWN') + '</strong><small class="muted"> ' +
          esc(item.source || item.detail || '') + '</small></div>';
      }).join('') || '<p class="muted">未返回上游状态。</p>';
    } catch (e) {
      $('resourceAdapters').innerHTML = '<p class="muted">读取失败：' + esc(e.message) + '</p>';
    }
    try {
      var q = await api('/api/quota');
      $('resourceQuota').innerHTML =
        '<div class="mini-row"><span>额度</span><strong>' + esc(unknown(q.quota)) + '</strong></div>' +
        '<div class="mini-row"><span>预算使用</span><strong>' + esc((q.budget || {}).used || 0) + ' / ' +
        esc((q.budget || {}).max || '?') + '</strong></div>' +
        '<div class="mini-row"><span>价格 / 自动购买</span><strong>' + esc(unknown(q.price)) + ' / ' +
        (q.paid_overage_enabled ? '开启' : '关闭') + '</strong></div>' +
        '<div class="muted small">额度未知时保持 UNKNOWN，不自动购买。</div>';
    } catch (e) {
      $('resourceQuota').innerHTML = '<p class="muted">读取失败：' + esc(e.message) + '</p>';
    }
  }

  async function loadSettings() {
    var target = state.current || '';
    try {
      var data = await api('/api/settings', { query: { project: target } });
      state.settings = data;
      renderSettings(data);
    } catch (e) {
      $('settingsStatus').textContent = '读取设置失败：' + e.message;
      $('settingsAuth').innerHTML = '';
      $('settingsBudget').innerHTML = '';
    }
  }

  function renderSettings(d) {
    var b = d.build || {};
    var p = d.project || {};
    $('settingsStatus').innerHTML =
      '<div class="mini-row"><span>版本</span><strong>' + esc(d.version || UNKNOWN) + '</strong></div>' +
      '<div class="mini-row"><span>运行区</span><strong class="mono">' + esc(b.data_root || UNKNOWN) + '</strong></div>' +
      '<div class="mini-row"><span>只读发行树</span><strong>' + (b.frozen ? '是' : '否（开发态）') + '</strong></div>' +
      '<div class="mini-row"><span>当前项目</span><strong class="mono">' + esc(p.path || '未选择') + '</strong></div>' +
      '<div class="mini-row"><span>项目策略来源</span><strong>' + esc(p.worker_policy_source || '未配置') + '</strong></div>' +
      '<div class="muted small">' + esc((d.authorization || {}).note || '') + '</div>';

    var a = d.authorization || {};
    var origin = a.origin_forbid_clients || {};
    var block = p.worker_policy || {};
    var enabled = Object.keys(block).filter(function (k) {
      return block[k] && typeof block[k] === 'object' && 'enabled' in block[k];
    }).map(function (k) { return k + '=' + (block[k].enabled ? '启用' : '关闭'); });
    $('settingsAuth').innerHTML = '<table class="data-table"><thead><tr>' +
      '<th>策略项</th><th>结果</th></tr></thead><tbody>' +
      '<tr><td>拒绝未知客户端</td><td>' + (a.deny_unknown_clients ? '是' : '否') + '</td></tr>' +
      '<tr><td>拒绝未知模型</td><td>' + (a.deny_unknown_models ? '是' : '否') + '</td></tr>' +
      '<tr><td>全局禁止客户端</td><td>' + esc((a.global_forbid_clients || []).join(' / ') || '无') + '</td></tr>' +
      '<tr><td>入口来源禁令</td><td>' + esc(Object.keys(origin).map(function (k) {
        return k + ': ' + (origin[k] || []).join('/');
      }).join('；') || '无') + '</td></tr>' +
      '<tr><td>当前项目客户端启用</td><td>' + esc(enabled.join('；') || '未记录（不等于已授权）') + '</td></tr>' +
      '</tbody></table>';

    var rows = (d.clients || []).map(function (c) {
      var led = c.ledger || null;
      var ledgerText = led ? (esc(led.limit) + ' 次 / 已用 ' + esc(led.spent) + ' / 预留 ' +
        esc(led.reserved) + ' / 剩余 ' + esc(led.remaining === null ? '不限' : led.remaining))
        : '未初始化（0 次）';
      var ver = c.verification || {};
      return '<tr><td><b>' + esc(c.label || c.agent) + '</b><br><span class="muted small mono">' +
        esc(c.agent) + '</span></td>' +
        '<td>' + (c.project_enabled === null || c.project_enabled === undefined
          ? '<span class="mini-chip">未记录</span>'
          : (c.project_enabled ? '<span class="mini-chip ok">项目启用</span>'
            : '<span class="mini-chip warn">项目未启用</span>')) + '</td>' +
        '<td>' + (ver.online ? '<span class="mini-chip ok">已验证</span>'
          : '<span class="mini-chip warn">未在线验证</span>') + '</td>' +
        '<td>策略 ' + ((c.policy || {}).execute === -1 ? '不限（确定性）'
          : esc((c.policy || {}).execute) + ' 次') + '</td>' +
        '<td>账本 ' + ledgerText + '</td>' +
        '<td>' + (c.selectable ? '<span class="mini-chip ok">可调度</span>'
          : '<span class="mini-chip warn">' + esc(c.block_reason || '不可调度') + '</span>') + '</td></tr>';
    }).join('');
    $('settingsBudget').innerHTML = '<table class="data-table"><thead><tr>' +
      '<th>客户端</th><th>项目启用</th><th>在线验证</th><th>全局执行预算</th>' +
      '<th>当前项目账本</th><th>可调度</th></tr></thead><tbody>' + rows + '</tbody></table>';

    $('settingsAbout').innerHTML =
      '<div><b>产品</b>：AgentHub ' + esc(d.version || '') + '（预览版）</div>' +
      '<div><b>已包含</b>：统一 AI 工具入口、MCP/CLI、项目管理、Local 确定性任务、基础调度、基础 Panel。</div>' +
      '<div><b>实验性</b>：Token-Saver、工具模板、并行适配器；不承诺实际 Token 节省百分比。</div>' +
      '<div><b>不承诺</b>：未完成真实在线验证的外部客户端执行能力。</div>' +
      '<div><b>已知限制</b>：' + esc((d.limitations || []).join(' ')) + '</div>';
  }

  async function grantBudget() {
    if (!state.current) { toast('请先选择项目', true); return; }
    var client = $('grantClient').value;
    var amount = parseInt($('grantAmount').value, 10);
    if (!(amount >= 1 && amount <= 5)) { toast('授权次数需在 1–5 之间', true); return; }
    try {
      var data = await api('/api/settings', { body: {
        action: 'grant', project: state.current, client: client,
        role: 'execute', amount: amount
      } });
      $('grantResult').className = 'inline-info';
      $('grantResult').textContent = '已授权 ' + client + ' 执行 ' + amount +
        ' 次：' + (data.note || '') + '（项目账本已更新）';
      toast('已显式授权 ' + client + ' +' + amount + ' 次');
      await loadSettings();
      await loadClients(true);
    } catch (e) {
      $('grantResult').className = 'inline-info err-text';
      $('grantResult').textContent = '授权失败：' + e.message;
      toast('授权失败：' + e.message, true);
    }
  }

  function applyTheme(theme) {
    if (theme === 'dark' || theme === 'light') document.documentElement.setAttribute('data-theme', theme);
    else document.documentElement.removeAttribute('data-theme');
    try { localStorage.setItem('ah_theme', theme); } catch (e) { /* private mode */ }
    var btn = $('themeToggle');
    if (btn) {
      var dark = theme === 'dark' || (!theme && window.matchMedia &&
        window.matchMedia('(prefers-color-scheme: dark)').matches);
      btn.textContent = dark ? '☀ 切换到浅色' : '☾ 切换到深色';
    }
  }

  function initTheme() {
    var saved = '';
    try { saved = localStorage.getItem('ah_theme') || ''; } catch (e) { saved = ''; }
    var qs = new URLSearchParams(location.search);
    var forced = qs.get('theme');
    if (forced) { applyTheme(forced); return; }
    if (saved) applyTheme(saved);
    else applyTheme('');
  }

  function startTimers() {
    clearInterval(state.timer);
    clearInterval(state.runTimer);
    if (!$('autoRefresh').checked) return;
    state.timer = setInterval(function () {
      if (state.current && state.tab === 'home') loadHome();
    }, 4000);
    state.runTimer = setInterval(function () {
      if (state.current && state.tab === 'run') refreshRun();
    }, 2500);
  }

  function bind() {
    $('btnRefreshProjects').addEventListener('click', loadProjects);
    $('projectSearch').addEventListener('input', renderProjects);
    Array.prototype.forEach.call(document.querySelectorAll('.pnav'), function (t) {
      t.addEventListener('click', function () { switchView(t.getAttribute('data-view')); });
    });
    Array.prototype.forEach.call(document.querySelectorAll('.subnav'), function (t) {
      t.addEventListener('click', function () { switchTab(t.getAttribute('data-tab')); });
    });
    $('modeSelect').addEventListener('change', function () {
      state.mode = $('modeSelect').value;
      $('homeMode').value = state.mode;
      loadClients(true);
      toast('执行模式：' + state.mode);
    });
    $('btnDoctor').addEventListener('click', doctor);
    $('btnNewProject').addEventListener('click', function () { $('modalProject').hidden = false; });
    $('btnImport').addEventListener('click', function () { $('modalImport').hidden = false; });
    $('btnCreateProject').addEventListener('click', createProject);
    $('btnDoImport').addEventListener('click', doImport);
    $('btnGrant').addEventListener('click', grantBudget);
    $('btnRefreshSettings').addEventListener('click', loadSettings);
    Array.prototype.forEach.call(document.querySelectorAll('[data-close]'), function (btn) {
      btn.addEventListener('click', function () { $(btn.getAttribute('data-close')).hidden = true; });
    });
    $('btnChatSend').addEventListener('click', sendChat);
    $('btnChatClear').addEventListener('click', function () { state.messages = []; renderChat(); });
    $('btnApplyPlan').addEventListener('click', applyPlan);
    $('btnPlanLocal').addEventListener('click', planLocalOnly);
    $('btnTuneApply').addEventListener('click', tunePlan);
    $('tuneAgent').addEventListener('change', updateTuneFields);
    $('btnRevise').addEventListener('click', revisePlan);
    $('btnDiscardPlan').addEventListener('click', discardPlan);
    $('btnStart').addEventListener('click', startRun);
    $('btnPause').addEventListener('click', function () { controlRun('pause'); });
    $('btnResume').addEventListener('click', function () { controlRun('resume'); });
    $('btnStop').addEventListener('click', function () { controlRun('stop'); });
    $('btnRefreshRun').addEventListener('click', refreshRun);
    $('btnPreview').addEventListener('click', previewArtifact);
    $('btnDownload').addEventListener('click', downloadArtifact);
    $('btnMemorySearch').addEventListener('click', function () { loadMemory($('memoryQuery').value); });
    $('btnMemoryReset').addEventListener('click', function () {
      $('memoryQuery').value = ''; loadMemory('');
    });
    $('btnNewSession').addEventListener('click', newSession);
    Array.prototype.forEach.call(document.querySelectorAll('[data-tool]'), function (btn) {
      btn.addEventListener('click', function () { invokeTool(btn.getAttribute('data-tool')); });
    });
    $('btnLoadDag').addEventListener('click', loadDag);
    $('btnSaveDag').addEventListener('click', saveDag);
    $('btnRouting').addEventListener('click', routingAdvice);
    $('autoRefresh').addEventListener('change', startTimers);
    $('btnHomePlan').addEventListener('click', function () {
      var text = ($('homeGoalText').value || '').trim();
      if (!text) { toast('请先描述目标', true); return; }
      // 允许一句里带“；约束：A，B”，按约束发送，避免被误判成单步 Fastpath。
      var constraints = [];
      var m = text.match(/[；;，,]?\s*(?:约束|限制)[：:]\s*(.+)$/);
      if (m) {
        text = text.slice(0, m.index).replace(/[；;，,]\s*$/, '').trim();
        constraints = m[1].split(/[，,、;；]/).map(function (s) { return s.trim(); })
          .filter(function (s) { return s; });
      }
      $('chatConstraint').value = constraints.join(',');
      state.mode = $('homeMode').value;
      $('modeSelect').value = state.mode;
      $('chatText').value = text;
      switchTab('chat');
      sendChat();
    });
    $('btnHomePick').addEventListener('click', function () {
      switchTab('chat');
      $('chatAttach').focus();
      toast('可导入工程：右上角“导入工程”，或在对话区填写附件路径');
    });
    $('btnHomeAttach').addEventListener('click', function () {
      switchTab('chat');
      $('chatAttach').focus();
    });
    $('homeMode').addEventListener('change', function () {
      state.mode = $('homeMode').value;
      $('modeSelect').value = state.mode;
      loadClients(true);
    });
    $('themeToggle').addEventListener('click', function () {
      var current = document.documentElement.getAttribute('data-theme');
      applyTheme(current === 'dark' ? 'light' : 'dark');
    });
    $('sideToggle').addEventListener('click', function () {
      document.querySelector('.layout').classList.toggle('side-open');
    });
    $('btnShowAdvanced').addEventListener('click', showAdvanced);
    document.addEventListener('click', function (e) {
      var layout = document.querySelector('.layout');
      if (!layout.classList.contains('side-open')) return;
      if (e.target.closest('.sidebar') || e.target.closest('#sideToggle')) return;
      layout.classList.remove('side-open');
    });
    $('projectList').addEventListener('click', function (e) {
      if (e.target.closest('.project-item')) document.querySelector('.layout').classList.remove('side-open');
    });
  }

  async function init() {
    bind();
    initTheme();
    var routing = null;
    try { routing = await api('/api/routing'); } catch (e) { routing = null; }
    if (routing && routing.task_kinds) {
      var kinds = Array.isArray(routing.task_kinds) ? routing.task_kinds
        : Object.keys(routing.task_kinds);
      $('routingType').innerHTML = kinds.map(function (k) {
        return '<option value="' + esc(k) + '">' + esc(k) + '</option>';
      }).join('');
    }
    $('routingRole').innerHTML = ['implement', 'tests', 'verify', 'review', 'summarize']
      .map(function (r) { return '<option>' + r + '</option>'; }).join('');
    state.mode = $('modeSelect').value;
    var tpls = null;
    try { tpls = await api('/api/templates'); } catch (e) { tpls = null; }
    if (tpls && tpls.templates) {
      $('newProjectTemplate').innerHTML = '<option value="">空白 DAG</option>' +
        tpls.templates.map(function (t) {
          return '<option value="' + esc(t.template_id) + '">' + esc(t.title) + '</option>';
        }).join('');
    }
    await loadClients(true);
    await loadProjects();
    await loadAdapters();
    await loadParallel();
    var qs = new URLSearchParams(location.search);
    if (qs.get('advanced') === '1') showAdvanced();
    var wanted = qs.get('project');
    var first = (wanted && state.projects.filter(function (p) { return p.path === wanted; })[0])
      || state.projects[0];
    if (first) await selectProject(first.path);
    else renderEmpty();
    var tab = qs.get('tab');
    if (tab) {
      var tabMap = { resources: 'clients', tools: 'settings', dag: 'settings' };
      var target = tabMap[tab] || tab;
      if (tab === 'dag' || tab === 'tools') {
        var detail = $(tab === 'dag' ? 'advDag' : 'advTools');
        if (detail) detail.open = true;
      }
      switchTab(target);
    }
    startTimers();
  }

  init();
})();
