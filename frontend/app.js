/* MiniWorkBuddy 前端骨架
 *
 * 契约来源：docs/contract.md（A 实现）
 *   POST /api/tasks                {"task": str, "session_id": str|null} -> 202 {"session_id","status"}
 *   GET  /api/stream/{session_id}  text/event-stream，每行 data: 为单行 JSON
 *   POST /api/confirm/{session_id}/{step_id}  {"approved": bool, "message"?: str}
 *
 * 红线：
 *   1. 只用原生 EventSource 消费真实 SSE 事件
 *   2. 不出现任何硬编码/伪造的事件数据
 *   3. 不引入任何 Agent 编排框架
 */

(function () {
  'use strict';

  var els = {
    baseUrl: document.getElementById('baseUrl'),
    task: document.getElementById('task'),
    sessionId: document.getElementById('sessionId'),
    newSessionBtn: document.getElementById('newSessionBtn'),
    runBtn: document.getElementById('runBtn'),
    stopBtn: document.getElementById('stopBtn'),
    stream: document.getElementById('stream'),
    counter: document.getElementById('counter'),
    conn: document.getElementById('conn'),
    connText: document.getElementById('connText'),
    sessionHint: document.getElementById('sessionHint'),
    executionProgress: document.getElementById('executionProgress'),
    executionToggleBtn: document.getElementById('executionToggleBtn'),
    executionProcess: document.getElementById('execution-process-container'),
    resultDashboard: document.getElementById('result-dashboard'),
    settingsBtn: document.getElementById('settingsBtn'),
    settingsModal: document.getElementById('settingsModal'),
    closeSettingsBtn: document.getElementById('closeSettingsBtn'),
    cancelSettingsBtn: document.getElementById('cancelSettingsBtn'),
    saveSettingsBtn: document.getElementById('saveSettingsBtn'),
    providerSelect: document.getElementById('providerSelect'),
    apiKeyInput: document.getElementById('apiKeyInput'),
    providerBaseUrl: document.getElementById('providerBaseUrl'),
    modelNameInput: document.getElementById('modelNameInput'),
    modelPill: document.getElementById('modelPill'),
    confirm: document.getElementById('confirm'),
    confirmTitle: document.getElementById('confirmTitle'),
    confirmBody: document.getElementById('confirmBody'),
    approveBtn: document.getElementById('approveBtn'),
    rejectBtn: document.getElementById('rejectBtn'),
    appShell: document.getElementById('appShell'),
    newSessionBtn: document.getElementById('newSessionBtn'),
    sessionList: document.getElementById('sessionList'),
    topbarTitle: document.getElementById('topbarTitle'),
    heroWorkspaceName: document.getElementById('heroWorkspaceName'),
    heroModeName: document.getElementById('heroModeName'),
    scopeName: document.getElementById('scopeName'),
    modelChipBtn: document.getElementById('modelChipBtn'),
    pluginsBtn: document.getElementById('pluginsBtn'),
    workspaceList: document.getElementById('workspaceList'),
    heroWorkspaceBtn: document.getElementById('heroWorkspaceBtn'),
    heroModeBtn: document.getElementById('heroModeBtn'),
    scopeBtn: document.getElementById('scopeBtn'),
    attachBtn: document.getElementById('attachBtn'),
    versionBtn: document.getElementById('versionBtn'),
    workspaceSearchBtn: document.getElementById('workspaceSearchBtn'),
    workspaceSortBtn: document.getElementById('workspaceSortBtn'),
    workspaceAddBtn: document.getElementById('workspaceAddBtn'),
    contentScroll: document.getElementById('contentScroll')
  };

  var source = null;
  var count = 0;
  var seen = Object.create(null);
  var TERMINAL = { final: true, error: true, done: true };
  var MODEL_SETTINGS_KEY = 'mwb.modelSettings.v1';
  var MODEL_API_KEY_KEY = 'mwb.modelApiKey';
  var MODEL_PROVIDERS = {
    deepseek: { shortLabel: 'DeepSeek', baseUrl: 'https://api.deepseek.com/v1', modelName: 'deepseek-chat' },
    moonshot: { shortLabel: 'Moonshot', baseUrl: 'https://api.moonshot.cn/v1', modelName: 'moonshot-v1-8k' },
    zhipu: { shortLabel: 'Zhipu', baseUrl: 'https://open.bigmodel.cn/api/paas/v4/', modelName: 'glm-4' },
    aliyun: { shortLabel: 'Aliyun', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', modelName: 'qwen-max' },
    baichuan: { shortLabel: 'Baichuan', baseUrl: 'https://api.baichuan-ai.com/v1', modelName: 'Baichuan4' },
    siliconflow: { shortLabel: 'SiliconFlow', baseUrl: 'https://api.siliconflow.cn/v1', modelName: 'Qwen/Qwen2.5-7B-Instruct' },
    ollama: { shortLabel: 'Ollama', baseUrl: 'http://localhost:11434/v1', modelName: 'qwen2.5' },
    openai: { shortLabel: 'OpenAI', baseUrl: 'https://api.openai.com/v1', modelName: 'gpt-4o-mini' }
  };
  var modelSettings = { provider: 'deepseek', baseUrl: '', modelName: '' };
  var executionStepCount = 0;
  var completedStepCount = 0;
  var plannedStepCount = 0;
  var executionProcessExpanded = false;
  var resultDashboardToken = 0;

  /* ---------- 工具函数 ---------- */

  function loadModelSettings() {
    var fallback = { provider: 'deepseek', baseUrl: '', modelName: '' };
    try {
      var saved = JSON.parse(window.localStorage.getItem(MODEL_SETTINGS_KEY) || 'null');
      if (saved && MODEL_PROVIDERS[saved.provider]) {
        return {
          provider: saved.provider,
          baseUrl: typeof saved.baseUrl === 'string' ? saved.baseUrl : '',
          modelName: typeof saved.modelName === 'string' ? saved.modelName : ''
        };
      }
    } catch (e) {
      /* ignore malformed settings */
    }
    return fallback;
  }

  function saveModelSettings(settings) {
    modelSettings = settings;
    try {
      window.localStorage.setItem(MODEL_SETTINGS_KEY, JSON.stringify(settings));
    } catch (e) {
      /* ignored */
    }
  }

  function loadApiKey() {
    try { return window.sessionStorage.getItem(MODEL_API_KEY_KEY) || ''; }
    catch (e) { return ''; }
  }

  function saveApiKey(value) {
    try {
      if (value) window.sessionStorage.setItem(MODEL_API_KEY_KEY, value);
      else window.sessionStorage.removeItem(MODEL_API_KEY_KEY);
    } catch (e) {
      /* ignored */
    }
  }

  function providerConfig(provider) {
    return MODEL_PROVIDERS[provider] || MODEL_PROVIDERS.deepseek;
  }

  function refreshProviderPlaceholders() {
    var config = providerConfig(els.providerSelect.value);
    els.providerBaseUrl.placeholder = config.baseUrl;
    els.modelNameInput.placeholder = config.modelName;
    els.apiKeyInput.placeholder = els.providerSelect.value === 'ollama'
      ? 'Ollama 通常无需填写 API Key'
      : '输入该提供商的 API Key';
  }

  function updateModelPill() {
    var config = providerConfig(modelSettings.provider);
    var selectedModel = modelSettings.modelName || config.modelName;
    els.modelPill.textContent = config.shortLabel + ' · ' + selectedModel;
  }

  function openSettingsModal() {
    els.providerSelect.value = modelSettings.provider;
    els.providerBaseUrl.value = modelSettings.baseUrl;
    els.modelNameInput.value = modelSettings.modelName;
    els.apiKeyInput.value = loadApiKey();
    refreshProviderPlaceholders();
    els.settingsModal.hidden = false;
    els.providerSelect.focus();
  }

  function closeSettingsModal() {
    els.settingsModal.hidden = true;
  }

  function normalizeBase(raw) {
    var s = (raw || '').trim().replace(/\/+$/, '');
    if (!s) return '';
    if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
    return s;
  }

  function isWebViewEnvironment() {
    if (location.protocol === 'file:') return true;
    if (window.pywebview) return true;
    if (window.__MINIWORKBUDDY_DESKTOP__ === true) return true;
    try {
      if (new URLSearchParams(location.search).get('desktop') === '1') return true;
    } catch (e) {
      /* Ignore URLSearchParams failures in older runtimes. */
    }
    return false;
  }

  function applyRuntimeClass() {
    try {
      var desktop = isWebViewEnvironment();
      document.documentElement.classList.toggle('desktop-app', desktop);
      document.documentElement.classList.toggle('web-app', !desktop);
      if (desktop) {
        document.addEventListener('contextmenu', function (event) {
          event.preventDefault();
        }, true);
      }
    } catch (e) {
      /* Runtime classification must never block the app. */
    }
  }

  function resizeTaskInput() {
    try {
      if (!els.task) return;
      var compact = window.matchMedia &&
        window.matchMedia('(min-width: 900px) and (max-height: 900px)').matches;
      var minHeight = compact ? 46 : 54;
      var maxHeight = compact ? 104 : 140;
      els.task.style.height = 'auto';
      var nextHeight = Math.max(minHeight, Math.min(els.task.scrollHeight, maxHeight));
      els.task.style.height = nextHeight + 'px';
    } catch (e) {
      /* Textarea auto-sizing is progressive enhancement only. */
    }
  }

  // Web 版保持同源；桌面版始终连接随程序启动的本地 FastAPI。
  function defaultBase() {
    if (isWebViewEnvironment()) {
      return 'http://127.0.0.1:8000';
    }
    if (location.protocol === 'http:' || location.protocol === 'https:') {
      return location.origin;
    }
    return 'http://127.0.0.1:8000';
  }

  function encodeArtifactPath(path) {
    return String(path).split('/').map(encodeURIComponent).join('/');
  }

  function loadBase() {
    if (isWebViewEnvironment()) return defaultBase();
    try {
      var saved = window.localStorage.getItem('mwb.baseUrl');
      if (saved) return saved;
    } catch (e) {
      /* localStorage 不可用时忽略 */
    }
    return defaultBase();
  }

  function saveBase(value) {
    try {
      window.localStorage.setItem('mwb.baseUrl', value);
    } catch (e) {
      /* 忽略 */
    }
  }

  /* ---------- Harness 视图状态与会话列表 ---------- */

  var RECENT_SESSIONS_KEY = 'mwb.recentSessions.v1';
  var activeWorkspace = '默认工作区';
  var activeMode = '标准模式';
  var activeScope = '工作区内修改';

  function setActiveState(active) {
    if (!els.appShell) return;
    els.appShell.classList.toggle('is-active', !!active);
  }

  function isActiveState() {
    return !!(els.appShell && els.appShell.classList.contains('is-active'));
  }

  function updateTopbarTitle(text) {
    if (els.topbarTitle) els.topbarTitle.textContent = text || '新会话';
  }

  function loadRecentSessions() {
    try {
      var raw = JSON.parse(window.localStorage.getItem(RECENT_SESSIONS_KEY) || '[]');
      return Array.isArray(raw)
        ? raw.filter(function (x) { return x && x.id; }).slice(0, 8)
        : [];
    } catch (e) {
      return [];
    }
  }

  function saveRecentSession(id) {
    if (!id) return;
    var list = loadRecentSessions().filter(function (x) { return x.id !== id; });
    list.unshift({ id: id, label: id, time: Date.now() });
    try {
      window.localStorage.setItem(RECENT_SESSIONS_KEY, JSON.stringify(list.slice(0, 8)));
    } catch (e) {
      /* ignored */
    }
    renderSessionList(id);
  }

  function renderSessionList(activeId) {
    if (!els.sessionList) return;
    var list = loadRecentSessions();
    if (!list.length) {
      els.sessionList.innerHTML = '<div class="session-empty">暂无历史会话</div>';
      return;
    }
    els.sessionList.innerHTML = list.map(function (item) {
      return '<button class="session-item' + (item.id === activeId ? ' active' : '') +
        '" type="button" data-session="' + escapeHtml(item.id) + '">' +
        '<span class="session-dot" aria-hidden="true"></span>' +
        '<span class="session-label">' + escapeHtml(item.label || item.id) + '</span></button>';
    }).join('');
  }

  function setConn(state, text) {
    els.conn.className = 'conn conn-' + state;
    els.connText.textContent = text;
  }

  function clearPlaceholder() {
    var first = els.stream.querySelector('.empty');
    if (first) first.remove();
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function shortJson(obj) {
    try {
      var text = JSON.stringify(obj, null, 2);
      return text.length > 4000 ? text.slice(0, 4000) + '\n… (已截断)' : text;
    } catch (e) {
      return String(obj);
    }
  }

  function fmtTime(ts) {
    if (!ts) return '';
    try {
      var d = new Date(ts);
      if (isNaN(d.getTime())) return String(ts);
      return d.toLocaleTimeString('zh-CN', { hour12: false });
    } catch (e) {
      return String(ts);
    }
  }

  /* ---------- 渲染 ---------- */

  function toolData(artifact) {
    return artifact && typeof artifact === 'object' ? (artifact.data || artifact) : {};
  }

  function extractDeliverable(data) {
    if (!data || typeof data !== 'object') return null;
    var item = data.artifact && typeof data.artifact === 'object' ? data.artifact : null;
    var path = item ? (item.path || '') : '';
    path = path || data.output_path || data.report_path || data.chart_path ||
      data.file_path || data.zip_path || data.bundle_zip || data.bundle_path || data.download_path || '';
    var name = item ? (item.name || '') : '';
    if (!name && path) name = String(path).replace(/^output\//, '');
    if (!name && !path) return null;
    return {
      name: name,
      path: path,
      mime: (item && item.mime) || data.mime || '',
      title: (item && item.title) || data.title || ''
    };
  }

  function collectFinalDeliverables(artifact) {
    var entries = artifact && Array.isArray(artifact.artifacts) ? artifact.artifacts : [];
    var items = [];
    var seen = {};
    entries.forEach(function (entry) {
      if (!entry) return;
      var data = entry.data || entry;
      var item = extractDeliverable(data);
      if (!item || seen[item.name]) return;
      seen[item.name] = true;
      items.push(item);
    });

    if (!items.length && artifact) {
      var direct = extractDeliverable(artifact.data || artifact);
      if (direct) items.push(direct);
    }
    return items;
  }

  function isHtmlFile(item) {
    return /\.html?$/i.test(item.name || item.path || '') || /text\/html/i.test(item.mime || '');
  }

  function isImageFile(item) {
    return /^image\//i.test(item.mime || '') || /\.(svg|png|jpe?g|gif|webp)$/i.test(item.name || item.path || '');
  }

  function isTextFile(item) {
    return /\.(md|markdown|txt)$/i.test(item.name || item.path || '') ||
      /text\/(markdown|plain)/i.test(item.mime || '');
  }

  function artifactUrl(ev, item, download) {
    var action = download ? 'download' : 'artifacts';
    return normalizeBase(els.baseUrl.value) + '/api/' + action + '/' +
      encodeURIComponent(ev.session_id) + '/' + encodeArtifactPath(item.name);
  }

  function desktopDownloadHint() {
    if (!isWebViewEnvironment()) return '';
    return '<div class="desktop-download-hint">' +
      '<strong>保存位置</strong>' +
      '<span>点击下载后会弹出系统保存窗口，请选择保存目录；默认通常为 Windows「下载」文件夹。</span>' +
      '</div>';
  }

  function renderRawDetails(artifact, label) {
    return '<details class="ev-raw"><summary>' + escapeHtml(label || '查看原始日志') +
      '</summary><pre>' + escapeHtml(shortJson(artifact)) + '</pre></details>';
  }

  function summarizeToolResult(ev) {
    var artifact = ev.artifact;
    if (artifact && artifact.ok === false && artifact.error) {
      return artifact.error.message || '工具执行失败';
    }
    var data = toolData(artifact);
    var item = extractDeliverable(data);
    var tool = ev.tool || '';

    if (tool === 'read_csv') {
      var rows = data.row_count != null ? data.row_count : data.rows;
      return rows != null ? '成功读取 ' + rows + ' 行数据' : 'CSV 读取成功';
    }
    if (tool === 'list_files') {
      var totalFiles = data.total_count != null ? data.total_count : (data.count != null ? data.count : 0);
      var shownFiles = data.count != null ? data.count : totalFiles;
      var omittedFiles = data.omitted_count != null ? data.omitted_count : 0;
      return '成功发现 ' + totalFiles + ' 个文件' +
        (omittedFiles ? ' · 展示最新/匹配的 ' + shownFiles + ' 个，其余 ' + omittedFiles + ' 个已省略' : '');
    }
    if (tool === 'read_text') return '文本读取成功' + (data.chars != null ? ' · ' + data.chars + ' 字符' : '');
    if (tool === 'clean_data') {
      var cleanRows = data.rows_after != null ? data.rows_after : data.row_count;
      return '数据清洗完成' + (cleanRows != null ? ' · ' + cleanRows + ' 行' : '');
    }
    if (tool === 'compute_stats') return '数据统计完成' + (item ? ' · ' + item.name : '');
    if (tool === 'make_chart') return '成功生成图表' + (item ? ' · ' + item.name : '');
    if (tool === 'render_report') return '成功生成报告' + (item ? ' · ' + item.name : '');
    if (tool === 'export_zip') return '成功打包 ' + (data.file_count != null ? data.file_count : '') + ' 个文件';
    if (tool === 'write_file') return '文件写入成功' + (item ? ' · ' + item.name : '');
    return ev.message || (item ? '生成文件：' + item.name : '执行完成');
  }

  function toolInvocationLabel(ev) {
    var args = ev.args || {};
    var bits = [];
    ['path', 'input_path', 'output_path', 'group_by', 'chart_type', 'format'].forEach(function (key) {
      var value = args[key];
      if (typeof value === 'string' && value) bits.push(value);
    });
    return (ev.tool || 'tool') + (bits.length ? ' · ' + bits.join(' · ') : '');
  }

  function getFinalNarration(ev) {
    var artifact = ev.artifact;
    var candidates = [];

    if (artifact && typeof artifact === 'object') {
      candidates.push(artifact.conclusion, artifact.summary, artifact.narrative);
      if (artifact.report && typeof artifact.report === 'object') {
        candidates.push(artifact.report.conclusion, artifact.report.summary);
      }
      if (artifact.data && typeof artifact.data === 'object') {
        candidates.push(artifact.data.conclusion, artifact.data.summary);
      }
    }

    for (var i = 0; i < candidates.length; i += 1) {
      if (typeof candidates[i] === 'string' && candidates[i].trim()) return candidates[i];
    }

    var goal = artifact && typeof artifact.goal === 'string' ? artifact.goal : '';
    if (/攻略/.test(goal)) return '攻略已生成，请在上方查看您的专属方案。';
    if (/文案/.test(goal)) return '文案已生成，请在上方查看您的专属方案。';

    var items = collectFinalDeliverables(artifact);
    var hasZip = items.some(function (item) { return /\.zip$/i.test(item.name); });
    var hasHtml = items.some(isHtmlFile);
    var hasText = items.some(isTextFile);
    var hasImage = items.some(isImageFile);
    if (hasZip) return '任务已完成，成品已生成，请在上方查看并下载。';
    if (hasHtml || hasText) return '成品已生成，请在上方查看并下载。';
    if (hasImage) return '图表已生成，请在上方查看并下载。';
    if (items.length) return '任务已完成，交付物已生成，请在上方查看并下载。';

    return ev.message || '任务已完成';
  }

  function tokenizeTypewriterHtml(text) {
    var source = String(text || '');
    var tokens = [];
    var index = 0;

    while (index < source.length) {
      if (source.charAt(index) === '<') {
        var tagEnd = -1;

        if (source.slice(index, index + 4) === '<!--') {
          var commentEnd = source.indexOf('-->', index + 4);
          if (commentEnd !== -1) tagEnd = commentEnd + 2;
        } else {
          var quote = null;
          for (var cursor = index + 1; cursor < source.length; cursor += 1) {
            var char = source.charAt(cursor);
            if (quote) {
              if (char === quote && source.charAt(cursor - 1) !== '\\') quote = null;
            } else if (char === '"' || char === "'") {
              quote = char;
            } else if (char === '>') {
              tagEnd = cursor;
              break;
            }
          }
        }

        if (tagEnd !== -1) {
          tokens.push({ type: 'html', value: source.slice(index, tagEnd + 1) });
          index = tagEnd + 1;
          continue;
        }
      }

      if (source.charAt(index) === '&') {
        var entity = source.slice(index).match(/^&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);/);
        if (entity) {
          tokens.push({ type: 'html', value: entity[0] });
          index += entity[0].length;
          continue;
        }
      }

      tokens.push({ type: 'text', value: source.charAt(index) });
      index += 1;
    }

    return tokens;
  }

  function typewriterEffect(element, text, speed, onComplete) {
    if (!element) return null;

    if (element.__typewriterTimer) {
      window.clearInterval(element.__typewriterTimer);
    }

    var tokens = tokenizeTypewriterHtml(text);
    var index = 0;
    var rendered = '';
    var delay = Math.max(1, Number(speed) || 30);

    element.innerHTML = '';
    element.classList.add('is-typing');
    element.setAttribute('aria-live', 'polite');

    if (!tokens.length) {
      element.classList.remove('is-typing');
      if (typeof onComplete === 'function') onComplete();
      return null;
    }

    var timer = window.setInterval(function () {
      // HTML tags are appended atomically with the next visible character.
      while (index < tokens.length && tokens[index].type === 'html') {
        rendered += tokens[index].value;
        index += 1;
      }

      if (index < tokens.length) {
        rendered += tokens[index].value;
        index += 1;
      }

      element.innerHTML = rendered;

      if (index >= tokens.length) {
        window.clearInterval(timer);
        element.__typewriterTimer = null;
        element.classList.remove('is-typing');
        if (typeof onComplete === 'function') onComplete();
      }
    }, delay);

    element.__typewriterTimer = timer;
    return timer;
  }

  function getChatReply(ev) {
    if (!ev || ev.type !== 'final') return null;

    var artifact = ev.artifact && typeof ev.artifact === 'object' ? ev.artifact : null;
    var explicitReply = ev.reply || ev.reply_content ||
      (artifact && (artifact.reply_content || artifact.reply));
    var hasTaskResult = artifact && (
      Array.isArray(artifact.artifacts) || Array.isArray(artifact.completed_steps)
    );

    if (artifact && artifact.is_chat === true) {
      return explicitReply || ev.message || '你好，我是 MiniWorkBuddy。';
    }
    if (explicitReply) return explicitReply;
    if (!hasTaskResult && typeof ev.message === 'string' && ev.message.trim()) {
      return ev.message;
    }
    return null;
  }

  function renderChatReply(reply, ev, extraHtml, extraClass) {
    var main = document.querySelector('.main-shell');
    if (!main) return;

    var layer = document.getElementById('chat-response-layer');
    if (!layer) {
      layer = document.createElement('div');
      layer.id = 'chat-response-layer';
      layer.className = 'chat-response-layer';
      var streamWrap = main.querySelector('.stream-wrap');
      main.insertBefore(layer, streamWrap || null);
    }

    var row = document.createElement('div');
    row.className = 'chat-message-row chat-agent-row' + (extraClass ? ' ' + extraClass : '');
    row.innerHTML =
      '<div class="chat-avatar" aria-hidden="true">AI</div>' +
      '<div class="chat-bubble-wrap">' +
      '<div class="chat-author">MiniWorkBuddy' +
      (ev.timestamp ? ' <span>· ' + escapeHtml(fmtTime(ev.timestamp)) + '</span>' : '') +
      '</div>' +
      '<div class="chat-bubble"><div class="chat-bubble-text" aria-live="polite"></div>' +
      (extraHtml ? '<div class="chat-bubble-extra" hidden></div>' : '') +
      '</div>' +
      '</div>';

    layer.appendChild(row);
    var text = row.querySelector('.chat-bubble-text');
    var extra = row.querySelector('.chat-bubble-extra');
    var safeReply = escapeHtml(String(reply)).replace(/\r?\n/g, '<br>');
    typewriterEffect(text, safeReply, 30, function () {
      if (extra && extraHtml) {
        extra.innerHTML = extraHtml;
        extra.hidden = false;
        row.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
    });
    row.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }

  function setExecutionProgress(text, state) {
    if (!els.executionProgress) return;
    els.executionProgress.textContent = text;
    els.executionProgress.classList.remove('is-active', 'is-done', 'is-error');
    if (state) els.executionProgress.classList.add(state);
  }

  function resetExecutionProgress() {
    executionStepCount = 0;
    completedStepCount = 0;
    plannedStepCount = 0;
    setExecutionProgress('等待 Agent 执行...', '');
  }

  function updateExecutionProgress(ev) {
    var type = ev.type || 'message';
    var status = ev.status || '';

    if (type === 'plan') {
      if (ev.args && Array.isArray(ev.args.steps)) {
        plannedStepCount = ev.args.steps.length;
      }
      setExecutionProgress(
        plannedStepCount ? '计划已生成 · 共 ' + plannedStepCount + ' 步' : '计划已生成',
        'is-active'
      );
      return;
    }

    if (type === 'step_start') {
      executionStepCount += 1;
      setExecutionProgress('已执行 ' + executionStepCount + ' 步...', 'is-active');
      return;
    }

    if (type === 'tool_result') {
      if (status === 'success') completedStepCount += 1;
      var total = Math.max(plannedStepCount, executionStepCount, completedStepCount);
      if (status === 'error') {
        setExecutionProgress('步骤失败 · 已完成 ' + completedStepCount + ' / ' + total + ' 步', 'is-error');
      } else {
        setExecutionProgress('已完成 ' + completedStepCount + ' / ' + total + ' 步...', 'is-active');
      }
      return;
    }

    if (type === 'need_confirm') {
      setExecutionProgress('等待确认 · 已执行 ' + executionStepCount + ' 步...', 'is-active');
      return;
    }

    if (type === 'replan') {
      var repairAttempt = ev.artifact && ev.artifact.attempt;
      var repairMax = ev.artifact && ev.artifact.max_attempts;
      var repairText = '🔄 执行失败，正在自我修复中...';
      if (repairAttempt && repairMax) {
        repairText += '（第 ' + repairAttempt + '/' + repairMax + ' 次）';
      }
      setExecutionProgress(repairText, 'is-active');
      return;
    }

    if (type === 'final') {
      if (ev.artifact && ev.artifact.is_chat) {
        setExecutionProgress('MiniWorkBuddy 已回复', 'is-done');
      } else {
        setExecutionProgress('执行完成 · 共 ' + Math.max(completedStepCount, executionStepCount) + ' 步', 'is-done');
      }
      return;
    }

    if (type === 'error') {
      setExecutionProgress('执行异常 · 已执行 ' + executionStepCount + ' 步', 'is-error');
      return;
    }

    if (type === 'done') setExecutionProgress('执行结束', 'is-done');
  }

  function setExecutionProcessExpanded(expanded) {
    executionProcessExpanded = !!expanded;
    if (els.executionProcess) {
      els.executionProcess.classList.toggle('is-open', executionProcessExpanded);
    }
    if (els.executionToggleBtn) {
      els.executionToggleBtn.classList.toggle('is-open', executionProcessExpanded);
      els.executionToggleBtn.setAttribute('aria-expanded', executionProcessExpanded ? 'true' : 'false');
    }
  }

  function renderHtmlPreview(ev, item) {
    var previewUrl = artifactUrl(ev, item, false);
    return '<div class="ev-frame-wrap report-window">' +
      '<iframe class="ev-frame report-iframe" style="height:500px" src="' +
      escapeHtml(previewUrl) + '" sandbox="allow-scripts allow-forms allow-popups allow-downloads" ' +
      'loading="lazy" title="HTML 报告预览：' + escapeHtml(item.name) + '"></iframe>' +
      '</div>';
  }

  function renderImagePreview(ev, item) {
    var previewUrl = artifactUrl(ev, item, false);
    return '<div class="ev-preview"><img src="' + escapeHtml(previewUrl) + '" alt="' +
      escapeHtml(item.name) + '" loading="lazy"/></div>';
  }

  function renderToolResultDetails(ev, artifact) {
    if (!artifact) return '';
    var data = toolData(artifact);
    var item = extractDeliverable(data);
    var preview = '';

    if (item && artifact.ok !== false) {
      if (isImageFile(item)) preview = renderImagePreview(ev, item);
      else if (isHtmlFile(item)) preview = renderHtmlPreview(ev, item);
    }

    return preview + renderRawDetails(artifact, '查看原始日志');
  }

  function renderFinalDeliverables(ev, artifact) {
    var items = collectFinalDeliverables(artifact);
    if (!items.length) return '';

    var previews = '';
    var rows = [];
    var primary = null;

    items.forEach(function (item) {
      var previewUrl = artifactUrl(ev, item, false);
      var downloadUrl = artifactUrl(ev, item, true);

      rows.push(
        '<li>' +
        '<a class="ev-link" href="' + escapeHtml(previewUrl) + '" target="_blank" rel="noopener">预览</a>' +
        '<a class="ev-link" href="' + escapeHtml(downloadUrl) + '" download>下载</a>' +
        '<code>' + escapeHtml(item.name) + '</code>' +
        '</li>'
      );

      if (isImageFile(item)) previews += renderImagePreview(ev, item);
      if (isHtmlFile(item)) previews += renderHtmlPreview(ev, item);

    });

    items.some(function (item) {
      if (/\.zip$/i.test(item.name)) { primary = item; return true; }
      return false;
    });
    if (!primary) {
      items.some(function (item) {
        if (isHtmlFile(item)) { primary = item; return true; }
        return false;
      });
    }
    if (!primary) primary = items[0];
    var primaryUrl = artifactUrl(ev, primary, true);
    var primaryButton =
      '<a class="download-primary" href="' + escapeHtml(primaryUrl) + '" download>' +
      '📥 下载完整数据/报告</a>';

    return '<div class="final-deliverables">' + previews +
      '<div class="ev-files"><div class="ev-files-title">交付文件</div><ul>' +
      rows.join('') + '</ul></div>' + primaryButton + desktopDownloadHint() + '</div>';
  }

  function clearResultDashboard() {
    resultDashboardToken += 1;
    if (!els.resultDashboard) return;
    els.resultDashboard.innerHTML = '';
    els.resultDashboard.style.display = 'none';
  }

  function getDashboardTitle(ev, item) {
    var goal = ev.artifact && typeof ev.artifact.goal === 'string' ? ev.artifact.goal : '';
    var cityGuide = goal.match(/(北京|上海|广州|深圳|成都|杭州|西安|重庆|南京|武汉|苏州|天津|长沙|青岛|厦门|昆明|三亚|拉萨|香港|澳门|台北)(旅游攻略|旅行攻略|攻略)/);
    if (cityGuide) return '✅ 您的' + cityGuide[0] + '已生成';
    if (/攻略/.test(goal)) return '✅ 您的旅游攻略已生成';
    if (/文案/.test(goal)) return '✅ 您的文案已生成';
    if (item && item.title) return '✅ ' + item.title + ' 已生成';
    return '✅ 您的成品已生成';
  }

  function renderResultDashboard(ev, artifact) {
    if (!els.resultDashboard) return;
    var items = collectFinalDeliverables(artifact);
    if (!items.length) {
      clearResultDashboard();
      return;
    }

    var htmlItem = null;
    var textItem = null;
    var imageItem = null;
    var zipItem = null;
    items.forEach(function (item) {
      if (!htmlItem && isHtmlFile(item)) htmlItem = item;
      if (!textItem && isTextFile(item)) textItem = item;
      if (!imageItem && isImageFile(item)) imageItem = item;
      if (!zipItem && /\.zip$/i.test(item.name)) zipItem = item;
    });

    var previewItem = htmlItem || textItem || imageItem;
    var downloadItem = zipItem || htmlItem || textItem || imageItem || items[0];
    var title = getDashboardTitle(ev, previewItem || items[0]);
    var subtitle = artifact && typeof artifact.goal === 'string' ? artifact.goal : '生成结果已准备就绪';
    var downloadUrl = artifactUrl(ev, downloadItem, true);
    var previewUrl = previewItem ? artifactUrl(ev, previewItem, false) : '';
    var body = '';

    if (htmlItem) {
      body = '<div class="dashboard-preview-window">' +
        '<div class="dashboard-window-bar"><span></span><span></span><span></span><em>LIVE RESULT</em></div>' +
        '<iframe class="result-dashboard-iframe" src="' + escapeHtml(artifactUrl(ev, htmlItem, false)) + '" ' +
        'sandbox="allow-scripts allow-forms allow-popups allow-downloads" loading="eager" ' +
        'title="成品预览"></iframe></div>';
    } else if (textItem) {
      body = '<div class="dashboard-text-card"><div class="dashboard-text-head">' +
        '<span>文本成品</span><code>' + escapeHtml(textItem.name) + '</code></div>' +
        '<pre class="dashboard-text-content">正在加载成品内容...</pre></div>';
    } else if (imageItem) {
      body = '<div class="dashboard-image-card"><img src="' + escapeHtml(previewUrl) + '" alt="' +
        escapeHtml(imageItem.name) + '"/></div>';
    } else {
      body = '<div class="dashboard-file-card"><span>成品文件</span><code>' +
        escapeHtml(downloadItem.name) + '</code></div>';
    }

    var token = ++resultDashboardToken;
    els.resultDashboard.innerHTML =
      '<div class="result-dashboard-card">' +
      '<div class="result-dashboard-head"><div><span class="dashboard-eyebrow">FINAL DELIVERABLE</span>' +
      '<h2>' + escapeHtml(title) + '</h2><p>' + escapeHtml(subtitle) + '</p></div>' +
      '<a class="dashboard-download" href="' + escapeHtml(downloadUrl) + '" download>📥 下载成品</a></div>' +
      desktopDownloadHint() + body + '</div>';
    els.resultDashboard.style.display = 'block';
    els.resultDashboard.scrollIntoView({ behavior: 'smooth', block: 'start' });

    if (textItem) {
      fetch(artifactUrl(ev, textItem, false), { cache: 'no-store' })
        .then(function (response) {
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return response.text();
        })
        .then(function (text) {
          if (token !== resultDashboardToken) return;
          var target = els.resultDashboard.querySelector('.dashboard-text-content');
          if (target) target.textContent = text;
        })
        .catch(function (error) {
          if (token !== resultDashboardToken) return;
          var target = els.resultDashboard.querySelector('.dashboard-text-content');
          if (target) target.textContent = '无法加载文本成品：' + error.message;
        });
    }
  }

  function renderEvent(ev) {
    clearPlaceholder();
    count += 1;
    els.counter.textContent = count + ' 条';
    updateExecutionProgress(ev);

    var chatReply = getChatReply(ev);
    if (chatReply !== null) {
      renderChatReply(chatReply, ev);
      return;
    }

    var li = document.createElement('li');

    var type = ev.type || 'message';
    var status = ev.status || '';
    var cls = 'ev ev-t-' + String(type).replace(/[^a-z_]/gi, '');

    if (status === 'error' || type === 'error' || type === 'step_error') {
      cls += ' ev-error';
    } else if (status === 'success' || type === 'final') {
      cls += ' ev-success';
    } else if (status === 'skipped') {
      cls += ' ev-skipped';
    } else if (status === 'running') {
      cls += ' ev-running';
    }
    li.className = cls;

    var title = ev.title || ev.tool || type;
    var msg = type === 'tool_result' ? summarizeToolResult(ev) : (ev.message || '');
    var tool = ev.tool || '';
    var artifact = ev.artifact;

    var html = '';
    html += '<div class="ev-top">';
    html += '<span class="ev-type">' + escapeHtml(type) + '</span>';
    html += '<span class="ev-title">' + escapeHtml(title) + '</span>';
    if (status) {
      html += '<span class="ev-status">' + escapeHtml(status) + '</span>';
    }
    if (ev.step_id != null) {
      html += '<span class="ev-step">#' + escapeHtml(ev.step_id) + '</span>';
    }
    if (ev.timestamp) {
      html += '<span class="ev-time">' + escapeHtml(fmtTime(ev.timestamp)) + '</span>';
    }
    html += '</div>';

    if (msg) {
      html += '<div class="ev-msg">' + escapeHtml(msg) + '</div>';
    }

    if (tool) {
      html += '<div class="ev-tool">' + escapeHtml(toolInvocationLabel(ev)) + '</div>';
    }

    if (artifact !== null && artifact !== undefined) {
      if (type === 'tool_result') {
        html += renderToolResultDetails(ev, artifact);
      } else if (type !== 'final') {
        html += renderRawDetails(artifact, '查看事件详情');
      }
    }

    li.innerHTML = html;
    els.stream.appendChild(li);

    if (type === 'final') {
      renderResultDashboard(ev, artifact);
      var finalAttachments = renderFinalDeliverables(ev, artifact);
      renderChatReply(
        getFinalNarration(ev),
        ev,
        finalAttachments,
        'chat-task-result'
      );
    }

    li.scrollIntoView({ block: 'nearest' });
  }

  function renderNotice(text, kind) {
    if (!isActiveState()) setActiveState(true);
    clearPlaceholder();
    var li = document.createElement('li');
    li.className = 'ev ' + (kind === 'error' ? 'ev-error' : 'ev-running');
    li.innerHTML = '<div class="ev-msg">' + escapeHtml(text) + '</div>';
    els.stream.appendChild(li);
  }

  /* ---------- 去重 ---------- */

  function isDuplicate(ev) {
    // 断线重连时服务端会从头重放，前端按契约要求自行去重
    var key = [ev.session_id, ev.type, ev.step_id, ev.timestamp].join('|');
    if (seen[key]) return true;
    seen[key] = true;
    return false;
  }

  /* ---------- 危险操作确认 ---------- */

  function showConfirm(ev) {
    els.confirmTitle.textContent = ev.title || '需要确认危险操作';
    var lines = [];
    if (ev.tool) lines.push('工具：' + ev.tool);
    if (ev.args) lines.push('参数：' + JSON.stringify(ev.args, null, 2));
    if (ev.message) lines.push('说明：' + ev.message);
    els.confirmBody.textContent = lines.join('\n');
    els.confirm.hidden = false;

    els.approveBtn.onclick = function () {
      sendConfirm(ev, true);
    };
    els.rejectBtn.onclick = function () {
      sendConfirm(ev, false);
    };
  }

  function hideConfirm() {
    els.confirm.hidden = true;
    els.approveBtn.onclick = null;
    els.rejectBtn.onclick = null;
  }

  function sendConfirm(ev, approved) {
    var base = normalizeBase(els.baseUrl.value);
    var url = base + '/api/confirm/' + encodeURIComponent(ev.session_id) +
      '/' + encodeURIComponent(ev.step_id);

    els.approveBtn.disabled = true;
    els.rejectBtn.disabled = true;

    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved: approved, message: approved ? '用户已批准' : '用户已拒绝' })
    })
      .then(function (resp) {
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return resp.json();
      })
      .then(function () {
        renderNotice(approved ? '已批准，继续执行…' : '已拒绝，该步骤跳过');
      })
      .catch(function (err) {
        renderNotice('确认请求失败：' + err.message + '（Agent 主循环可能仍在挂起）', 'error');
      })
      .then(function () {
        hideConfirm();
        els.approveBtn.disabled = false;
        els.rejectBtn.disabled = false;
      });
  }

  /* ---------- SSE 连接 ---------- */

  function startStream(sessionId) {
    var base = normalizeBase(els.baseUrl.value);
    if (!base) {
      renderNotice('请先填写后端地址', 'error');
      return;
    }

    var url = base + '/api/stream/' + encodeURIComponent(sessionId);

    els.sessionHint.textContent = 'session: ' + sessionId;
    renderNotice('连接 ' + url);
    setConn('live', '连接中');

    source = new EventSource(url);

    source.onopen = function () {
      setConn('live', '已连接');
    };

    source.onmessage = function (e) {
      var payload;
      try {
        payload = JSON.parse(e.data);
      } catch (err) {
        renderNotice('无法解析事件数据：' + e.data, 'error');
        return;
      }

      if (isDuplicate(payload)) return;

      renderEvent(payload);

      if (payload.type === 'need_confirm') {
        showConfirm(payload);
      }

      if (TERMINAL[payload.type]) {
        setConn('idle', payload.type === 'final' ? '执行完成' : '已结束');
        stopStream();
        hideConfirm();
      }
    };

    source.onerror = function () {
      if (source && source.readyState === EventSource.CLOSED) {
        setConn('idle', '连接已关闭');
      } else {
        setConn('error', '连接中断');
        renderNotice('SSE 连接中断，已停止重连。请确认后端服务在运行，且后端已开启 CORS。', 'error');
      }
      stopStream();
    };
  }

  function stopStream() {
    if (source) {
      source.close();
      source = null;
    }
    els.runBtn.disabled = false;
    els.stopBtn.disabled = true;
  }

  /* ---------- 会话创建 ---------- */

  function createSession(task) {
    var base = normalizeBase(els.baseUrl.value);
    var currentSessionId = (els.sessionId.value || '').trim();
    var apiKey = loadApiKey().trim();
    // BYOK configuration is applied per task; blank values let the backend use provider defaults.
    return fetch(base + '/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        task: task,
        session_id: currentSessionId || null,
        provider: modelSettings.provider || null,
        api_key: apiKey || null,
        base_url: modelSettings.baseUrl || null,
        model_name: modelSettings.modelName || null
      })
    })
      .then(function (resp) {
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return resp.json();
      })
      .then(function (data) {
        els.sessionId.value = data.session_id;
        saveRecentSession(data.session_id);
        return data.session_id;
      });
  }

  /* ---------- 事件绑定 ---------- */

  els.runBtn.addEventListener('click', function () {
    var task = (els.task.value || '').trim();
    if (!task) {
      renderNotice('请先输入任务描述', 'error');
      els.task.focus();
      return;
    }

    setActiveState(true);
    updateTopbarTitle(task.length > 26 ? task.slice(0, 26) + '…' : task);
    clearResultDashboard();
    els.runBtn.disabled = true;
    els.stopBtn.disabled = false;
    seen = Object.create(null);
    count = 0;
    els.counter.textContent = '0 条';
    resetExecutionProgress();

    createSession(task)
      .then(function (sessionId) {
        startStream(sessionId);
      })
      .catch(function (err) {
        renderNotice('创建任务失败：' + err.message, 'error');
        els.runBtn.disabled = false;
        els.stopBtn.disabled = true;
      });
  });

  if (els.executionToggleBtn) {
    els.executionToggleBtn.addEventListener('click', function () {
      setExecutionProcessExpanded(!executionProcessExpanded);
    });
  }

  els.stopBtn.addEventListener('click', function () {
    stopStream();
    hideConfirm();
    setConn('idle', '已手动停止');
    renderNotice('已手动断开 SSE 连接');
  });

  document.addEventListener('click', function (event) {
    try {
      var target = event.target;
      var downloadLink = target && target.closest ? target.closest('a[download]') : null;
      if (downloadLink && isWebViewEnvironment()) {
        renderNotice('已打开系统保存窗口，请选择文件保存位置。');
      }
    } catch (e) {
      /* Download guidance must not block the native download. */
    }
  }, true);

  els.task.addEventListener('input', function () {
    resizeTaskInput();
    if (els.resultDashboard && els.resultDashboard.style.display !== 'none') {
      clearResultDashboard();
    }
  });
  window.addEventListener('resize', resizeTaskInput);

  els.task.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      els.runBtn.click();
    }
  });

  if (els.settingsBtn) {
    els.settingsBtn.addEventListener('click', openSettingsModal);
  }
  if (els.closeSettingsBtn) els.closeSettingsBtn.addEventListener('click', closeSettingsModal);
  if (els.cancelSettingsBtn) els.cancelSettingsBtn.addEventListener('click', closeSettingsModal);
  if (els.providerSelect) {
    els.providerSelect.addEventListener('change', refreshProviderPlaceholders);
  }
  if (els.saveSettingsBtn) {
    els.saveSettingsBtn.addEventListener('click', function () {
      saveModelSettings({
        provider: els.providerSelect.value,
        baseUrl: (els.providerBaseUrl.value || '').trim(),
        modelName: (els.modelNameInput.value || '').trim()
      });
      saveApiKey((els.apiKeyInput.value || '').trim());
      updateModelPill();
      closeSettingsModal();
      renderNotice('模型设置已保存');
    });
  }
  if (els.settingsModal) {
    els.settingsModal.addEventListener('click', function (e) {
      if (e.target === els.settingsModal) closeSettingsModal();
    });
  }

  /* ---------- Harness 侧边栏与视图切换 ---------- */

  function startNewSession() {
    stopStream();
    hideConfirm();
    clearResultDashboard();
    els.task.value = '';
    els.sessionId.value = '';
    seen = Object.create(null);
    count = 0;
    els.counter.textContent = '0 条';
    resetExecutionProgress();
    setConn('idle', '系统就绪');
    if (els.stream) {
      els.stream.innerHTML =
        '<li class="empty">' +
        '<span class="empty-icon" aria-hidden="true">✦</span>' +
        '<strong>等待任务</strong>' +
        '<span>输入任务后点击发送，Agent 的每一步都会显示在这里。</span>' +
        '</li>';
    }
    var chatLayer = document.getElementById('chat-response-layer');
    if (chatLayer) chatLayer.remove();
    renderSessionList('');
    setActiveState(false);
    updateTopbarTitle('新会话');
    resizeTaskInput();
    els.task.focus();
  }

  if (els.newSessionBtn) {
    els.newSessionBtn.addEventListener('click', startNewSession);
  }

  if (els.modelChipBtn) {
    els.modelChipBtn.addEventListener('click', openSettingsModal);
  }

  if (els.sessionList) {
    els.sessionList.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('.session-item') : null;
      if (!btn) return;
      els.sessionId.value = btn.getAttribute('data-session') || '';
      updateTopbarTitle('会话 ' + els.sessionId.value);
      renderSessionList(els.sessionId.value);
      renderNotice('已切换会话，输入任务后可继续多轮');
    });
  }

  if (els.workspaceList) {
    els.workspaceList.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('.ws-item') : null;
      if (!btn) return;
      var items = els.workspaceList.querySelectorAll('.ws-item');
      for (var i = 0; i < items.length; i += 1) items[i].classList.remove('active');
      btn.classList.add('active');
      activeWorkspace = btn.getAttribute('data-workspace') || '默认工作区';
      if (els.heroWorkspaceName) els.heroWorkspaceName.textContent = activeWorkspace;
      if (!isActiveState()) updateTopbarTitle(activeWorkspace);
    });
  }

  if (els.heroWorkspaceBtn) {
    els.heroWorkspaceBtn.addEventListener('click', function () {
      renderNotice('当前工作区：' + activeWorkspace + '（可在左侧列表中切换）');
    });
  }

  var MODES = ['标准模式', '深度思考', '极速模式'];
  if (els.heroModeBtn) {
    els.heroModeBtn.addEventListener('click', function () {
      activeMode = MODES[(MODES.indexOf(activeMode) + 1) % MODES.length];
      if (els.heroModeName) els.heroModeName.textContent = activeMode;
      renderNotice('已切换到：' + activeMode);
    });
  }

  var SCOPES = ['工作区内修改', '仅当前文件', '整个项目'];
  if (els.scopeBtn) {
    els.scopeBtn.addEventListener('click', function () {
      activeScope = SCOPES[(SCOPES.indexOf(activeScope) + 1) % SCOPES.length];
      if (els.scopeName) els.scopeName.textContent = activeScope;
      renderNotice('作用范围：' + activeScope);
    });
  }

  if (els.attachBtn) {
    els.attachBtn.addEventListener('click', function () { els.task.focus(); });
  }
  if (els.pluginsBtn) {
    els.pluginsBtn.addEventListener('click', function () { renderNotice('插件中心即将上线，敬请期待'); });
  }
  if (els.versionBtn) {
    els.versionBtn.addEventListener('click', function () { renderNotice('当前已是最新版本'); });
  }
  if (els.workspaceSearchBtn) {
    els.workspaceSearchBtn.addEventListener('click', function () { renderNotice('在下方输入任务即可检索工作区内容'); });
  }
  if (els.workspaceSortBtn) {
    els.workspaceSortBtn.addEventListener('click', function () { renderNotice('工作区已按最近使用排序'); });
  }
  if (els.workspaceAddBtn) {
    els.workspaceAddBtn.addEventListener('click', function () { renderNotice('新建工作区功能即将上线'); });
  }

  els.baseUrl.addEventListener('change', function () {
    saveBase(normalizeBase(els.baseUrl.value));
  });

  /* ---------- 初始化 ---------- */

  applyRuntimeClass();
  els.baseUrl.value = loadBase();
  modelSettings = loadModelSettings();
  els.providerSelect.value = modelSettings.provider;
  refreshProviderPlaceholders();
  updateModelPill();
  els.sessionHint.textContent = '待创建会话';
  renderSessionList((els.sessionId.value || '').trim());
  resizeTaskInput();

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && els.settingsModal && !els.settingsModal.hidden) {
      closeSettingsModal();
    }
  });
})();
