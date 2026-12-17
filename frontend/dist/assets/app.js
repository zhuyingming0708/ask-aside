/* ask-aside 独立“问答”页面（原生 JS，无构建、无外部资源、不访问宿主 DOM/localStorage）。 */
(function () {
  'use strict';

  // ── 文案（中文默认；浏览器语言为英文时切换） ─────────────────────
  var STRINGS = {
    zh: {
      title: '问答', newConversation: '新对话', sourceLabel: '来源会话', noSource: '不使用来源会话',
      strategyQuote: '仅引文', strategyInherit: '承接上下文', quoteLabel: '引文（手动粘贴，可选）',
      quoteCounter: '{n}/2000', quoteTooLong: '引文超过 2000 字，请删减后再发送',
      quoteHintQuote: '引文由你手动粘贴，助手只会看到这段文字和你当前的问题。',
      quoteHintInherit: '将基于来源会话的上下文继续回答，不会影响来源会话本身。',
      inheritNeedsSource: '请先选择来源会话', locked: '会话已建立，策略与来源会话已锁定',
      placeholderFirst: '输入问题', placeholderFollow: '继续追问', placeholderNeedSource: '请先选择来源会话',
      send: '发送', me: '我', assistant: '助手', connecting: '正在连接插件服务…', connected: '已连接',
      disconnected: '与插件服务断开，正在重连…', serviceUnavailable: '插件服务不可用',
      unavailable: '当前旁支会话不可用，请新建对话', archived: '当前对话已归档',
      stall: '回答长时间无更新，可能已中断', empty: '选择来源会话或粘贴引文后，在这里提问。',
      sessionsFailed: '无法加载会话列表', untitled: '未命名会话', interruptHint: 'Enter 发送，Shift+Enter 换行',
      questionTooLong: '问题超过 8000 字', unknownError: '发生未知错误'
    },
    en: {
      title: 'Ask Aside', newConversation: 'New chat', sourceLabel: 'Source session', noSource: 'Do not use a source session',
      strategyQuote: 'Quote only', strategyInherit: 'Inherit context', quoteLabel: 'Quote (paste manually, optional)',
      quoteCounter: '{n}/2000', quoteTooLong: 'Quote exceeds 2000 characters, please trim it',
      quoteHintQuote: 'The quote is pasted by you; the assistant only sees this text and your current question.',
      quoteHintInherit: 'Answers continue from the source session context without affecting that session.',
      inheritNeedsSource: 'Select a source session first', locked: 'Conversation started; strategy and source are locked',
      placeholderFirst: 'Type a question', placeholderFollow: 'Ask a follow-up', placeholderNeedSource: 'Select a source session first',
      send: 'Send', me: 'Me', assistant: 'Assistant', connecting: 'Connecting to plugin service…', connected: 'Connected',
      disconnected: 'Disconnected from plugin service, reconnecting…', serviceUnavailable: 'Plugin service unavailable',
      unavailable: 'The side session is unavailable. Start a new chat.', archived: 'This conversation has been archived',
      stall: 'No updates for a long time; the answer may have been interrupted', empty: 'Select a source session or paste a quote, then ask here.',
      sessionsFailed: 'Failed to load sessions', untitled: 'Untitled session', interruptHint: 'Enter to send, Shift+Enter for newline',
      questionTooLong: 'Question exceeds 8000 characters', unknownError: 'Unknown error'
    }
  };
  var LANG = (navigator.language || '').toLowerCase().indexOf('en') === 0 ? 'en' : 'zh';
  function t(key) { return (STRINGS[LANG] && STRINGS[LANG][key]) || STRINGS.zh[key] || key; }

  var QUOTE_MAX = 2000, QUESTION_MAX = 8000, RPC_TIMEOUT_MS = 5000, STALL_MS = 30000;

  // ── DOM ──────────────────────────────────────────────────────────
  function $(id) { return document.getElementById(id); }
  var el = {
    title: $('title'), badge: $('strategyBadge'), newBtn: $('newBtn'),
    sourceRow: $('sourceRow'), sourceSelect: $('sourceSelect'),
    strategySeg: $('strategySeg'), quoteBtn: $('quoteBtn'), inheritBtn: $('inheritBtn'),
    quoteWrap: $('quoteWrap'), quoteInput: $('quoteInput'), quoteCount: $('quoteCount'), quoteError: $('quoteError'),
    hint: $('hint'), banner: $('banner'), chat: $('chat'), empty: $('empty'),
    input: $('input'), sendBtn: $('sendBtn'), connStatus: $('connStatus'), inputError: $('inputError')
  };

  // ── 状态 ─────────────────────────────────────────────────────────
  var state = {
    conversation: null,      // 后端快照（含 messages / generating / status）
    sessions: [],            // [{session_id,title,updated_at}]
    strategy: 'quote',
    sourceSessionId: '',
    pendingQuote: '',        // 发送失败时保留的引文
    streamingMessageId: null,
    stallTimer: null,
    sending: false
  };

  // ── WebSocket 客户端 ─────────────────────────────────────────────
  var ws = null, connected = false, reconnectDelay = 1000, manualClose = false;
  var pending = {}, reqSeq = 0, listeners = {};

  function wsUrl() {
    var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    var marker = '/api/application-plugins/';
    var idx = location.pathname.indexOf(marker);
    var prefix = idx > 0 ? location.pathname.slice(0, idx) : '';
    return proto + '//' + location.host + prefix + '/ws/plugins/ask-aside';
  }

  function on(event, fn) { (listeners[event] = listeners[event] || []).push(fn); }
  function emit(event, payload) { (listeners[event] || []).forEach(function (fn) { try { fn(payload); } catch (e) { console.error(e); } }); }

  function connect() {
    manualClose = false;
    setConn(t('connecting'));
    try { ws = new WebSocket(wsUrl()); } catch (e) { scheduleReconnect(); return; }
    ws.onopen = function () {
      connected = true; reconnectDelay = 1000;
      setConn(t('connected'));
      resubscribe();
      emit('open');
    };
    ws.onmessage = function (evt) {
      var frame;
      try { frame = JSON.parse(evt.data); } catch (e) { return; }
      if (!frame || typeof frame !== 'object') return;
      if (frame.type === 'res') {
        var p = pending[frame.id];
        if (p) { delete pending[frame.id]; clearTimeout(p.timer); frame.ok ? p.resolve(frame.payload) : p.reject(frame); }
      } else if (frame.type === 'event') {
        emit(frame.event, frame.payload);
      } else if (frame.type === 'pong') {
        // 心跳应答
      }
    };
    ws.onclose = function () {
      connected = false;
      Object.keys(pending).forEach(function (id) { var p = pending[id]; delete pending[id]; clearTimeout(p.timer); p.reject({ ok: false, error: t('serviceUnavailable'), code: 'disconnected' }); });
      if (!manualClose) { setConn(t('disconnected')); scheduleReconnect(); }
    };
    ws.onerror = function () { /* onclose 会跟进 */ };
  }

  function scheduleReconnect() {
    setTimeout(function () { if (!manualClose) connect(); }, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 30000);
  }

  function resubscribe() {
    if (!ws || ws.readyState !== 1) return;
    var cid = state.conversation && state.conversation.conversation_id ? state.conversation.conversation_id : null;
    ws.send(JSON.stringify({ type: 'subscribe', conversation_id: cid }));
    loadSessions();
  }

  function request(method, params) {
    return new Promise(function (resolve, reject) {
      if (!ws || ws.readyState !== 1) { reject({ ok: false, error: t('serviceUnavailable'), code: 'disconnected' }); return; }
      var id = 'req_' + Date.now().toString(36) + '_' + (++reqSeq);
      var timer = setTimeout(function () { delete pending[id]; reject({ ok: false, error: t('serviceUnavailable'), code: 'timeout' }); }, RPC_TIMEOUT_MS);
      pending[id] = { resolve: resolve, reject: reject, timer: timer };
      ws.send(JSON.stringify({ type: 'req', id: id, method: method, params: params || {} }));
    });
  }

  function setConn(text) { el.connStatus.textContent = text; }

  // ── Markdown 子集渲染（先转义，再转换） ─────────────────────────
  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function inline(text) {
    return text
      .replace(/`([^`]+)`/g, function (m, code) { return '<code>' + code + '</code>'; })
      .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  }
  function renderMarkdown(text) {
    if (!text) return '';
    var escaped = escapeHtml(text);
    var out = [], paragraph = [];
    function flushPara() { if (paragraph.length) { out.push('<p>' + paragraph.join('<br>') + '</p>'); paragraph = []; } }
    var parts = escaped.split(/```/);
    for (var i = 0; i < parts.length; i++) {
      if (i % 2 === 1) { // 代码块
        flushPara();
        var body = parts[i].replace(/^[a-zA-Z0-9_+-]*\n/, '');
        out.push('<pre><code>' + body.replace(/\n$/, '') + '</code></pre>');
        continue;
      }
      var lines = parts[i].split('\n');
      var listType = null;
      var items = [];
      function flushList() { if (listType) { out.push('<' + listType + '>' + items.join('') + '</' + listType + '>'); listType = null; items = []; } }
      for (var j = 0; j < lines.length; j++) {
        var line = lines[j];
        var h = /^(#{1,6})\s+(.*)$/.exec(line);
        if (h) { flushPara(); flushList(); out.push('<h' + h[1].length + '>' + inline(h[2]) + '</h' + h[1].length + '>'); continue; }
        var ul = /^\s*[-*]\s+(.*)$/.exec(line);
        var ol = /^\s*\d+[.)]\s+(.*)$/.exec(line);
        if (ul || ol) {
          flushPara();
          var type = ul ? 'ul' : 'ol';
          if (listType && listType !== type) flushList();
          listType = type; items.push('<li>' + inline((ul || ol)[1]) + '</li>'); continue;
        }
        flushList();
        if (line.trim() === '') { flushPara(); continue; }
        paragraph.push(inline(line));
      }
      flushList(); flushPara();
    }
    return out.join('');
  }

  // ── 渲染 ─────────────────────────────────────────────────────────
  function nearBottom() { return el.chat.scrollHeight - el.chat.scrollTop - el.chat.clientHeight < 80; }
  function scrollBottom(force) { if (force || nearBottom()) el.chat.scrollTop = el.chat.scrollHeight; }

  function renderConversation() {
    var conv = state.conversation;
    el.chat.innerHTML = '';
    el.empty.style.display = conv && conv.messages && conv.messages.length ? 'none' : '';
    if (!conv || !conv.messages) return;
    conv.messages.forEach(function (m) { el.chat.appendChild(renderMessage(m)); });
    scrollBottom(false);
  }

  function renderMessage(m) {
    var wrap = document.createElement('div');
    wrap.className = 'msg ' + (m.role === 'user' ? 'user' : 'assistant');
    wrap.setAttribute('data-message-id', m.id);
    var role = document.createElement('div'); role.className = 'role'; role.textContent = m.role === 'user' ? t('me') : t('assistant');
    var bubble = document.createElement('div'); bubble.className = 'bubble';
    if (m.role === 'user') { bubble.textContent = m.content || ''; }
    else {
      bubble.innerHTML = m.status === 'streaming' && !m.content ? '<span class="cursor"></span>' : renderMarkdown(m.content) + (m.status === 'streaming' ? '<span class="cursor"></span>' : '');
    }
    wrap.appendChild(role); wrap.appendChild(bubble);
    if (m.status === 'streaming') { var stall = document.createElement('div'); stall.className = 'stall'; stall.setAttribute('data-stall', m.id); wrap.appendChild(stall); }
    if (m.error) { var err = document.createElement('div'); err.className = 'error'; err.textContent = m.error; wrap.appendChild(err); }
    return wrap;
  }

  function updateMessage(messageId, mutator) {
    var conv = state.conversation; if (!conv) return false;
    var msg = null;
    for (var i = 0; i < conv.messages.length; i++) if (conv.messages[i].id === messageId) { msg = conv.messages[i]; break; }
    if (!msg) return false;
    mutator(msg);
    var node = el.chat.querySelector('[data-message-id="' + messageId + '"]');
    var stick = node ? (node.nextElementSibling === null || nearBottom()) : nearBottom();
    if (node) { var fresh = renderMessage(msg); node.parentNode.replaceChild(fresh, node); }
    if (stick) scrollBottom(true);
    return true;
  }

  function mergeSnapshot(snapshot) {
    var prev = state.conversation;
    if (prev && snapshot && prev.conversation_id === snapshot.conversation_id && prev.messages && snapshot.messages) {
      // 保留正在流式输出的内容，避免状态快照落后于增量导致闪回
      snapshot.messages.forEach(function (m) {
        if (m.status !== 'streaming') return;
        prev.messages.forEach(function (pm) {
          if (pm.id === m.id && pm.status === 'streaming' && (pm.content || '').length > (m.content || '').length) m.content = pm.content;
        });
      });
    }
    state.conversation = snapshot;
    if (snapshot && snapshot.generating) state.streamingMessageId = lastAssistantId(snapshot); else state.streamingMessageId = null;
    renderConversation();
    syncControls();
  }

  function lastAssistantId(conv) {
    for (var i = conv.messages.length - 1; i >= 0; i--) if (conv.messages[i].role === 'assistant') return conv.messages[i].id;
    return null;
  }

  function showBanner(text, isError) {
    el.banner.textContent = text || '';
    el.banner.className = 'banner' + (isError ? ' error' : '');
  }

  // ── 控件状态 ─────────────────────────────────────────────────────
  function locked() { return !!(state.conversation && state.conversation.conversation_id); }

  function syncControls() {
    var conv = state.conversation;
    var generating = !!(conv && conv.generating);
    var quoteTooLong = el.quoteInput.value.trim().length > QUOTE_MAX;
    var inheritWithoutSource = state.strategy === 'inherit' && !state.sourceSessionId;
    var questionEmpty = el.input.value.trim().length === 0;
    var questionTooLong = el.input.value.trim().length > QUESTION_MAX;
    var statusBlocked = conv && conv.status && conv.status !== 'active';

    el.quoteWrap.style.display = state.strategy === 'quote' ? '' : 'none';
    el.quoteBtn.classList.toggle('on', state.strategy === 'quote');
    el.inheritBtn.classList.toggle('on', state.strategy === 'inherit');
    el.quoteBtn.disabled = locked(); el.inheritBtn.disabled = locked();
    el.sourceSelect.disabled = locked();
    el.quoteInput.disabled = generating || !!statusBlocked || state.strategy !== 'quote';
    el.input.disabled = generating || !!statusBlocked;
    el.sendBtn.disabled = generating || !!statusBlocked || questionEmpty || quoteTooLong || inheritWithoutSource || questionTooLong || !connected;

    el.quoteCount.textContent = t('quoteCounter').replace('{n}', el.quoteInput.value.trim().length);
    el.quoteError.textContent = quoteTooLong ? t('quoteTooLong') : '';
    el.quoteInput.classList.toggle('invalid', quoteTooLong);

    // 横幅只反映旁支会话状态；一次性错误显示在输入区状态行
    if (statusBlocked) showBanner(t('unavailable'), true);
    else showBanner('', false);

    el.badge.textContent = conv ? (conv.strategy === 'inherit' ? t('strategyInherit') : t('strategyQuote')) : '—';
    el.badge.className = 'badge' + (conv ? '' : ' off');

    el.hint.textContent = locked()
      ? t('locked')
      : (state.strategy === 'inherit' ? t('quoteHintInherit') : t('quoteHintQuote'));

    el.input.placeholder = statusBlocked ? t('unavailable')
      : inheritWithoutSource ? t('placeholderNeedSource')
      : (conv && conv.messages && conv.messages.length) ? t('placeholderFollow') : t('placeholderFirst');
    if (questionTooLong) el.inputError.textContent = t('questionTooLong');
  }

  function syncStrategyFromConversation() {
    var conv = state.conversation;
    if (conv) {
      state.strategy = conv.strategy || 'quote';
      state.sourceSessionId = conv.source_session_id || '';
      el.quoteBtn.classList.toggle('on', state.strategy === 'quote');
      el.inheritBtn.classList.toggle('on', state.strategy === 'inherit');
      if (state.sourceSessionId) el.sourceSelect.value = state.sourceSessionId;
    }
  }

  // ── 会话列表 ─────────────────────────────────────────────────────
  function loadSessions() {
    request('plugin.ask_aside.sessions.list', {}).then(function (payload) {
      state.sessions = payload.sessions || [];
      renderSessions();
    }).catch(function (err) {
      if (err && err.code === 'timeout') el.inputError.textContent = t('sessionsFailed');
    });
  }

  function renderSessions() {
    var current = el.sourceSelect.value;
    var sideId = state.conversation ? state.conversation.source_session_id : '';
    el.sourceSelect.innerHTML = '';
    var none = document.createElement('option'); none.value = ''; none.textContent = t('noSource'); el.sourceSelect.appendChild(none);
    state.sessions.forEach(function (s) {
      if (state.conversation && state.conversation.conversation_id && s.session_id === sideId) return;
      var opt = document.createElement('option'); opt.value = s.session_id; opt.textContent = s.title || t('untitled'); el.sourceSelect.appendChild(opt);
    });
    if (state.sourceSessionId) el.sourceSelect.value = state.sourceSessionId; else if (current) el.sourceSelect.value = current;
    if (el.sourceSelect.selectedIndex < 0) el.sourceSelect.selectedIndex = 0;
  }

  // ── 事件处理 ─────────────────────────────────────────────────────
  function resetStallTimer(messageId) {
    if (state.stallTimer) { clearTimeout(state.stallTimer); state.stallTimer = null; }
    if (!messageId) return;
    state.stallTimer = setTimeout(function () {
      var node = el.chat.querySelector('[data-stall="' + messageId + '"]');
      if (node) node.textContent = t('stall');
    }, STALL_MS);
  }

  function onDelta(payload) {
    if (!state.conversation || payload.conversation_id !== state.conversation.conversation_id) return;
    var ok = updateMessage(payload.message_id, function (m) {
      if (m.status !== 'streaming') m.status = 'streaming';
      m.content = (m.content || '') + (payload.content || '');
    });
    if (!ok) {
      // 快照尚未到达：先占位
      state.conversation.messages.push({ id: payload.message_id, role: 'assistant', content: payload.content || '', status: 'streaming', error: null });
      renderConversation();
    }
    resetStallTimer(payload.message_id);
  }

  function onMessageEnd(payload) {
    if (state.stallTimer) { clearTimeout(state.stallTimer); state.stallTimer = null; }
    if (!state.conversation || payload.conversation_id !== state.conversation.conversation_id) return;
    updateMessage(payload.message_id, function (m) {
      m.status = payload.status || 'done';
      if (payload.content) m.content = payload.content;
      m.error = payload.error || null;
    });
    state.conversation.generating = false;
    state.streamingMessageId = null;
    syncControls();
  }

  function onState(payload) {
    var wasLocked = locked();
    var snapshot = payload && payload.conversation ? payload.conversation : null;
    mergeSnapshot(snapshot);
    syncStrategyFromConversation();
    renderSessions();
    if (!wasLocked && locked()) renderSessions();
  }

  function onError(err) {
    var text = err && (err.error || err.message) ? (err.error || err.message) : t('unknownError');
    if (err && err.code === 'timeout') text = t('serviceUnavailable');
    if (err && err.code === 'conversation-not-found') { state.conversation = null; renderConversation(); syncControls(); }
    el.inputError.textContent = text;
  }

  on('conversation.state', onState);
  on('message.started', function (p) {
    if (!state.conversation || p.conversation_id !== state.conversation.conversation_id) return;
    resetStallTimer(p.message_id);
    state.conversation.generating = true;
    state.streamingMessageId = p.message_id;
    updateMessage(p.message_id, function (m) { m.status = 'streaming'; });
    syncControls();
  });
  on('message.delta', onDelta);
  on('message.completed', onMessageEnd);
  on('message.failed', onMessageEnd);
  on('conversation.archived', function (p) {
    if (state.conversation && p.conversation_id === state.conversation.conversation_id) { state.conversation = null; renderConversation(); syncControls(); }
  });

  // ── 发送 ─────────────────────────────────────────────────────────
  function send() {
    if (el.sendBtn.disabled || state.sending) return;
    var question = el.input.value.trim();
    var quote = state.strategy === 'quote' ? el.quoteInput.value.trim() : '';
    state.sending = true;
    el.sendBtn.disabled = true;
    syncControls();
    request('plugin.ask_aside.message.send', {
      conversation_id: state.conversation ? state.conversation.conversation_id : null,
      question: question,
      quote: quote || null,
      strategy: state.conversation ? undefined : state.strategy,
      source_session_id: state.conversation ? undefined : (state.sourceSessionId || null)
    }).then(function (payload) {
      state.sending = false;
      el.input.value = '';
      el.quoteInput.value = '';
      state.pendingQuote = '';
      if (payload.state) mergeSnapshot(payload.state);
      syncControls();
      renderSessions();
    }).then(null, function (err) {
      state.sending = false;
      state.pendingQuote = quote;
      onError(err);
      syncControls();
    });
    el.input.focus();
  }

  // ── 新对话 ───────────────────────────────────────────────────────
  function newConversation() {
    request('plugin.ask_aside.conversation.new', {}).then(function (payload) {
      state.conversation = payload.conversation;
      state.streamingMessageId = null;
      renderConversation();
      syncControls();
    }).catch(onError);
  }

  // ── 绑定事件 ─────────────────────────────────────────────────────
  el.sendBtn.addEventListener('click', send);
  el.input.addEventListener('input', function () { autoGrow(el.input); el.inputError.textContent = ''; syncControls(); });
  el.input.addEventListener('keydown', function (e) {
    // Enter 发送；Shift+Enter 换行；输入法组合中不发送
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); }
  });
  el.quoteInput.addEventListener('input', function () { autoGrow(el.quoteInput); syncControls(); });
  el.newBtn.addEventListener('click', newConversation);
  el.sourceSelect.addEventListener('change', function () {
    state.sourceSessionId = el.sourceSelect.value;
    syncControls();
  });
  el.quoteBtn.addEventListener('click', function () { if (!locked()) { state.strategy = 'quote'; syncControls(); } });
  el.inheritBtn.addEventListener('click', function () { if (!locked()) { state.strategy = 'inherit'; syncControls(); } });

  function autoGrow(area) {
    area.style.height = 'auto';
    area.style.height = Math.min(area.scrollHeight, 160) + 'px';
  }

  // ── 启动：注入文案并连接 ─────────────────────────────────────────
  function applyStaticText() {
    document.title = t('title');
    el.title.textContent = t('title');
    el.newBtn.textContent = t('newConversation');
    el.sourceRow.querySelector('label').textContent = t('sourceLabel');
    el.quoteBtn.textContent = t('strategyQuote');
    el.inheritBtn.textContent = t('strategyInherit');
    el.quoteWrap.querySelector('label').textContent = t('quoteLabel');
    el.empty.textContent = t('empty');
    el.sendBtn.textContent = t('send');
    $('shortcutHint').textContent = t('interruptHint');
  }
  applyStaticText();
  syncControls();
  connect();
  setInterval(function () { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: 'ping' })); }, 25000);
})();
