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
    confirm: document.getElementById('confirm'),
    confirmTitle: document.getElementById('confirmTitle'),
    confirmBody: document.getElementById('confirmBody'),
    approveBtn: document.getElementById('approveBtn'),
    rejectBtn: document.getElementById('rejectBtn')
  };

  var source = null;
  var count = 0;
  var seen = Object.create(null);
  var TERMINAL = { final: true, error: true, done: true };

  /* ---------- 工具函数 ---------- */

  function normalizeBase(raw) {
    var s = (raw || '').trim().replace(/\/+$/, '');
    if (!s) return '';
    if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
    return s;
  }

  // 页面由后端同源托管时直接用 location.origin，省掉 CORS；
  // 以 file:// 打开时回落到默认内核地址。
  function defaultBase() {
    if (location.protocol === 'http:' || location.protocol === 'https:') {
      return location.origin;
    }
    return 'http://127.0.0.1:8000';
  }

  function encodeArtifactPath(path) {
    return String(path).split('/').map(encodeURIComponent).join('/');
  }

  function loadBase() {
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

  function renderEvent(ev) {
    clearPlaceholder();
    count += 1;
    els.counter.textContent = count + ' 条';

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
    var msg = ev.message || '';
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
      var argsText = ev.args ? ' ' + JSON.stringify(ev.args) : '';
      html += '<div class="ev-tool">' + escapeHtml(tool) + escapeHtml(argsText) + '</div>';
    }

    if (artifact !== null && artifact !== undefined) {
      if (typeof artifact === 'string') {
        // 兼容契约摘要里的 string 形态（artifact 路径）
        html += '<div class="ev-art">' + escapeHtml(artifact) + '</div>';
      } else if (artifact.ok === false && artifact.error) {
        html += '<div class="ev-art">[error] ' +
          escapeHtml(artifact.error.code || 'UNKNOWN') + '\n' +
          escapeHtml(artifact.error.message || '') + '</div>';
      } else {
        if (type === 'final') {
          html += renderDeliverables(ev, artifact);
        } else {
          html += artifactPreview(ev, artifact);
        }
        html += '<div class="ev-art">' + escapeHtml(shortJson(artifact)) + '</div>';
      }
    }

    li.innerHTML = html;
    els.stream.appendChild(li);
    li.scrollIntoView({ block: 'nearest' });
  }

  // 任务结束时，把各步骤产出的文件列成可预览 / 可下载的清单
  function renderDeliverables(ev, artifact) {
    var list = artifact && Array.isArray(artifact.artifacts) ? artifact.artifacts : null;
    if (!list || !list.length) return '';

    var base = normalizeBase(els.baseUrl.value);
    var sid = ev.session_id;
    var seen = {};
    var rows = [];

    list.forEach(function (entry) {
      if (!entry) return;
      var data = entry.data || entry;
      var item = data.artifact || null;
      var outPath = item ? item.path : (data.output_path || '');
      if (!outPath) return;

      var name = item ? item.name : String(outPath).replace(/^output\//, '');
      if (!name || seen[name]) return;
      seen[name] = true;

      var encodedName = encodeArtifactPath(name);
      var previewUrl = base + '/api/artifacts/' + encodeURIComponent(sid) + '/' + encodedName;
      var downloadUrl = base + '/api/download/' + encodeURIComponent(sid) + '/' + encodedName;

      rows.push(
        '<li>' +
        '<a class="ev-link" href="' + escapeHtml(previewUrl) + '" target="_blank" rel="noopener">预览</a>' +
        '<a class="ev-link" href="' + escapeHtml(downloadUrl) + '">下载</a>' +
        '<code>' + escapeHtml(name) + '</code>' +
        '</li>'
      );

      if (/\.html?$/i.test(name)) {
        rows.push(
          '<li class="ev-frame-wrap">' +
          '<iframe class="ev-frame" src="' + escapeHtml(previewUrl) + '" ' +
          'sandbox="allow-scripts allow-forms allow-popups allow-downloads" ' +
          'loading="lazy" title="HTML 报告预览：' + escapeHtml(name) + '"></iframe>' +
          '</li>'
        );
      }
    });

    if (!rows.length) return '';
    return '<div class="ev-files"><div class="ev-files-title">交付物</div><ul>' +
      rows.join('') + '</ul></div>';
  }

  // 从工具返回值里找出可直接预览的产物（图片 / CSV 表格）
  function artifactPreview(ev, artifact) {
    var data = artifact && artifact.data ? artifact.data : artifact;
    if (!data || typeof data !== 'object') return '';

    var base = normalizeBase(els.baseUrl.value);
    var sid = ev.session_id;
    var candidates = [];

    if (data.artifact && data.artifact.name) candidates.push(data.artifact);
    if (typeof data.output_path === 'string' && data.output_path) {
      candidates.push({
        name: data.output_path.replace(/^output\//, ''),
        mime: data.mime || ''
      });
    }

    var out = '';
    var seen = {};
    for (var i = 0; i < candidates.length; i++) {
      var item = candidates[i];
      var isImage = /^image\//.test(item.mime || '');
      if (!isImage) continue;
      if (seen[item.name]) continue;
      seen[item.name] = true;

      var previewUrl = base + '/api/artifacts/' + encodeURIComponent(sid) +
        '/' + encodeArtifactPath(item.name);
      out += '<div class="ev-preview">' +
        '<img src="' + escapeHtml(previewUrl) + '" alt="' +
        escapeHtml(item.name) + '" loading="lazy"/>' +
        '</div>';
    }
    return out;
  }

  function renderNotice(text, kind) {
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
    // A 的契约：POST /api/tasks {task, session_id} -> 202 {session_id, status}
    return fetch(base + '/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task: task, session_id: null })
    })
      .then(function (resp) {
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return resp.json();
      })
      .then(function (data) {
        els.sessionId.value = data.session_id;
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

    els.runBtn.disabled = true;
    els.stopBtn.disabled = false;
    seen = Object.create(null);
    count = 0;
    els.counter.textContent = '0 条';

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

  els.stopBtn.addEventListener('click', function () {
    stopStream();
    hideConfirm();
    setConn('idle', '已手动停止');
    renderNotice('已手动断开 SSE 连接');
  });

  els.task.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      els.runBtn.click();
    }
  });

  els.baseUrl.addEventListener('change', function () {
    saveBase(normalizeBase(els.baseUrl.value));
  });

  /* ---------- 初始化 ---------- */

  els.baseUrl.value = loadBase();
  els.sessionHint.textContent = '待创建会话';
})();
