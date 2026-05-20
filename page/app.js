const conversation = document.getElementById('conversation');
const form = document.getElementById('composerForm');
const input = document.getElementById('promptInput');
const sendBtn = document.getElementById('sendBtn');
const settingsBtn = document.getElementById('settingsBtn');
const settingsModal = document.getElementById('settingsModal');
const settingsBackdrop = document.getElementById('settingsBackdrop');
const settingsCloseBtn = document.getElementById('settingsCloseBtn');
const settingsReloadBtn = document.getElementById('settingsReloadBtn');
const settingsSaveBtn = document.getElementById('settingsSaveBtn');
const settingsStatus = document.getElementById('settingsStatus');
const configEditor = document.getElementById('configEditor');

let isAssistantBusy = false;
const sessionId = (() => {
  const key = 'bupt_info_session_id';
  let id = window.localStorage.getItem(key);
  if (!id) {
    id = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    window.localStorage.setItem(key, id);
  }
  return id;
})();

function setSendState() {
  sendBtn.disabled = input.value.trim().length === 0 || isAssistantBusy;
}

function autoResize() {
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
}

function scrollToBottom() {
  conversation.scrollTop = conversation.scrollHeight;
}

function appendMessage(role, text) {
  const row = document.createElement('div');
  row.className = `message-row ${role}`;

  const bubble = document.createElement('div');
  bubble.className = 'message-bubble';
  bubble.textContent = text;

  row.appendChild(bubble);
  conversation.appendChild(row);
  scrollToBottom();
  return bubble;
}

function setSettingsStatus(text, type = '') {
  settingsStatus.textContent = text || '';
  settingsStatus.classList.toggle('is-error', type === 'error');
  settingsStatus.classList.toggle('is-ok', type === 'ok');
}

async function loadConfig() {
  setSettingsStatus('正在加载配置...');
  settingsReloadBtn.disabled = true;
  settingsSaveBtn.disabled = true;
  try {
    const response = await fetch('/api/config', { cache: 'no-store' });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    configEditor.value = payload.content || '';
    setSettingsStatus(`已加载 ${payload.path || 'tools/api.config'}`, 'ok');
  } catch (error) {
    setSettingsStatus(`加载失败：${error.message || error}`, 'error');
  } finally {
    settingsReloadBtn.disabled = false;
    settingsSaveBtn.disabled = false;
  }
}

function openSettings() {
  settingsModal.classList.add('is-open');
  settingsModal.setAttribute('aria-hidden', 'false');
  loadConfig().then(() => configEditor.focus());
}

function closeSettings() {
  settingsModal.classList.remove('is-open');
  settingsModal.setAttribute('aria-hidden', 'true');
  input.focus();
}

async function saveConfig() {
  setSettingsStatus('正在保存配置...');
  settingsReloadBtn.disabled = true;
  settingsSaveBtn.disabled = true;
  try {
    const response = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: configEditor.value })
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    setSettingsStatus('配置已保存，新问题会使用最新配置。', 'ok');
  } catch (error) {
    setSettingsStatus(`保存失败：${error.message || error}`, 'error');
  } finally {
    settingsReloadBtn.disabled = false;
    settingsSaveBtn.disabled = false;
  }
}

function appendAssistantCard() {
  const row = document.createElement('div');
  row.className = 'message-row assistant';

  const bubble = document.createElement('div');
  bubble.className = 'message-bubble';
  row.appendChild(bubble);
  conversation.appendChild(row);
  scrollToBottom();
  return bubble;
}

function appendThinkingDemo() {
  const row = document.createElement('div');
  row.className = 'message-row assistant thinking-row';

  const bubble = document.createElement('div');
  bubble.className = 'message-bubble thinking-bubble';

  const card = document.createElement('div');
  card.className = 'thinking-card';

  const head = document.createElement('div');
  head.className = 'thinking-head';

  const orb = document.createElement('span');
  orb.className = 'thinking-orb';
  orb.setAttribute('aria-hidden', 'true');

  const title = document.createElement('span');
  title.className = 'thinking-title thinking-dots';
  title.textContent = '正在思考';

  const list = document.createElement('ul');
  list.className = 'thinking-steps';
  const stepEls = [];

  function addStep(text) {
    const item = document.createElement('li');
    item.className = 'thinking-step is-visible is-active';

    const dot = document.createElement('span');
    dot.className = 'thinking-dot';
    dot.setAttribute('aria-hidden', 'true');

    const label = document.createElement('span');
    label.textContent = text;

    item.append(dot, label);
    list.appendChild(item);
    stepEls.forEach((oldItem) => {
      oldItem.classList.remove('is-active');
      oldItem.classList.add('is-done');
    });
    stepEls.push(item);
    scrollToBottom();
    return item;
  }

  head.append(orb, title);
  card.append(head, list);
  bubble.appendChild(card);
  row.appendChild(bubble);
  conversation.appendChild(row);
  scrollToBottom();

  return {
    element: row,
    addStep,
    setTitle(text) {
      title.textContent = text;
    },
    finish() {
      stepEls.forEach((item) => {
        item.classList.add('is-visible', 'is-done');
        item.classList.remove('is-active');
      });
      title.textContent = '思考完成';
      title.classList.remove('thinking-dots');
    },
    remove() {
      card.classList.add('is-leaving');
      window.setTimeout(() => row.remove(), 160);
    }
  };
}

function formatSeconds(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '-';
  return `${Number(value).toFixed(2)}s`;
}

function stringifyArgs(args) {
  try {
    return JSON.stringify(args || {}, null, 2);
  } catch (_) {
    return String(args || '');
  }
}

function escapeHtml(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderInlineMarkdown(text) {
  let html = escapeHtml(text);
  html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  html = html.replace(/(^|[\s(])((https?:\/\/[^\s<)]+))/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
  return html;
}

function renderMarkdown(text) {
  const lines = String(text || '').split(/\r?\n/);
  const html = [];
  let listType = null;

  function closeList() {
    if (listType) {
      html.push(`</${listType}>`);
      listType = null;
    }
  }

  lines.forEach((line) => {
    const trimmed = line.trim();
    if (!trimmed) {
      closeList();
      return;
    }
    const heading = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (heading) {
      closeList();
      html.push(`<h${heading[1].length}>${renderInlineMarkdown(heading[2])}</h${heading[1].length}>`);
      return;
    }
    const ordered = trimmed.match(/^\d+[.、]\s+(.+)$/);
    if (ordered) {
      if (listType !== 'ol') {
        closeList();
        listType = 'ol';
        html.push('<ol>');
      }
      html.push(`<li>${renderInlineMarkdown(ordered[1])}</li>`);
      return;
    }
    const unordered = trimmed.match(/^[-*]\s+(.+)$/);
    if (unordered) {
      if (listType !== 'ul') {
        closeList();
        listType = 'ul';
        html.push('<ul>');
      }
      html.push(`<li>${renderInlineMarkdown(unordered[1])}</li>`);
      return;
    }
    closeList();
    html.push(`<p>${renderInlineMarkdown(trimmed)}</p>`);
  });
  closeList();
  return html.join('');
}

function renderSteps(steps, trace, totalSeconds) {
  const wrapper = document.createElement('details');
  wrapper.className = 'process-panel';
  wrapper.open = false;

  const title = document.createElement('summary');
  title.className = 'process-title';
  title.textContent = `中间过程（${Array.isArray(steps) ? steps.length : 0} 步，点击展开）`;
  wrapper.appendChild(title);

  const safeSteps = Array.isArray(steps) ? steps : [];
  if (safeSteps.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'process-empty';
    empty.textContent = '没有调用外部工具，直接给出回答。';
    wrapper.appendChild(empty);
  }

  safeSteps.forEach((step) => {
    const card = document.createElement('div');
    card.className = `process-step${step.error ? ' is-error' : ''}`;

    const head = document.createElement('div');
    head.className = 'process-step-head';
    head.textContent = `第 ${step.step} 步 · ${step.skill || '未知工具'}`;

    const task = document.createElement('div');
    task.className = 'process-line';
    task.textContent = step.task ? `任务：${step.task}` : '任务：根据当前问题决定下一步';

    const reason = document.createElement('div');
    reason.className = 'process-line';
    reason.textContent = step.reason ? `选择原因：${step.reason}` : '选择原因：-';

    const args = document.createElement('pre');
    args.className = 'process-code';
    args.textContent = stringifyArgs(step.arguments);

    const result = document.createElement('div');
    result.className = 'process-result';
    result.textContent = step.error ? `错误：${step.error}` : `结果摘要：${step.result_summary || '-'}`;

    const timing = document.createElement('div');
    timing.className = 'process-time';
    const t = step.timing || {};
    timing.textContent = `选择 ${formatSeconds(t.choose_seconds)} · 工具 ${formatSeconds(t.skill_seconds)} · 分析 ${formatSeconds(t.analysis_seconds)} · 本步 ${formatSeconds(t.step_seconds)}`;

    card.append(head, task, reason, args, result, timing);
    wrapper.appendChild(card);
  });

  const traceNote = document.createElement('div');
  traceNote.className = 'process-time process-total';
  traceNote.textContent = `总耗时：${formatSeconds(totalSeconds)}，trace 步数：${Array.isArray(trace) ? trace.length : 0}`;
  wrapper.appendChild(traceNote);

  return wrapper;
}

function renderImageGallery(images) {
  const safeImages = Array.isArray(images) ? images : [];
  if (safeImages.length === 0) return null;
  const gallery = document.createElement('div');
  gallery.className = 'image-gallery';
  const title = document.createElement('div');
  title.className = 'image-gallery-title';
  title.textContent = '相关图片';
  gallery.appendChild(title);
  safeImages.forEach((image) => {
    const figure = document.createElement('figure');
    figure.className = 'image-card';
    const img = document.createElement('img');
    img.src = image.url;
    img.alt = image.title || '相关图片';
    img.loading = 'lazy';
    const caption = document.createElement('figcaption');
    caption.textContent = image.title || '';
    figure.append(img, caption);
    gallery.appendChild(figure);
  });
  return gallery;
}

function createAssistantReplyShell() {
  const bubble = appendAssistantCard();

  const answerTitle = document.createElement('div');
  answerTitle.className = 'answer-title';
  answerTitle.textContent = '最终回答';

  const answer = document.createElement('div');
  answer.className = 'answer-text';

  bubble.append(answerTitle, answer);
  scrollToBottom();
  return { bubble, answer };
}

function renderAssistantReply(payload, shell = null) {
  const target = shell || createAssistantReplyShell();
  target.bubble.innerHTML = '';
  const answerTitle = document.createElement('div');
  answerTitle.className = 'answer-title';
  answerTitle.textContent = '最终回答';
  const answer = document.createElement('div');
  answer.className = 'answer-text';
  answer.innerHTML = renderMarkdown(payload.answer || '没有生成回答。');
  target.bubble.append(renderSteps(payload.steps, payload.trace, payload.total_seconds), answerTitle, answer);
  const gallery = payload.show_images ? renderImageGallery(payload.images) : null;
  if (gallery) target.bubble.appendChild(gallery);
  scrollToBottom();
  return { bubble: target.bubble, answer };
}

function eventToThinkingText(event) {
  switch (event.type) {
    case 'started':
      return event.message || '收到问题，开始运行';
    case 'choose_started':
      return event.message || `第 ${event.step} 轮：正在选择下一步`;
    case 'decision':
      if (event.action === 'final') {
        return `第 ${event.step} 轮：判断信息已足够，准备生成最终回答`;
      }
      return `第 ${event.step} 轮：选择 ${event.skill || '工具'}${event.reason ? `，原因：${event.reason}` : ''}`;
    case 'skill_started':
      return event.message || `正在调用 ${event.skill || '工具'}`;
    case 'skill_result':
      return `${event.skill || '工具'} 返回：${event.result_summary || (event.error ? `错误：${event.error}` : '已完成')}`;
    case 'analysis_started':
      return event.message || '正在分析工具结果';
    case 'analysis':
      return event.need_more_skill
        ? `分析后还需要继续查询：${event.next_need || '需要更多信息'}`
        : '分析完成，信息已足够生成回答';
    case 'auto_download_started':
      return event.message || '正在自动下载资料';
    case 'auto_download_result':
      return `下载完成：${event.result_summary || '已保存到本地'}`;
    case 'polish_started':
      return event.message || '正在润色最终回答';
    case 'polish_result':
      return event.error
        ? `润色失败，使用原始回答：${event.error}`
        : `最终回答润色完成，用时 ${formatSeconds(event.polish_seconds)}`;
    case 'polish_chunk':
      return '';
    default:
      return '';
  }
}

async function readEventStream(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split('\n\n');
      buffer = parts.pop() || '';
      for (const part of parts) {
        const line = part.split('\n').find((item) => item.startsWith('data: '));
        if (!line) continue;
        const raw = line.slice(6);
        if (!raw.trim()) continue;
        const shouldContinue = onEvent(JSON.parse(raw));
        if (shouldContinue === false) {
          await reader.cancel();
          return;
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function typeErrorReply(message) {
  const reply = `接口调用失败：${message}`;
  const bubble = appendMessage('assistant', '');
  let i = 0;

  const timer = window.setInterval(() => {
    bubble.textContent = reply.slice(0, i);
    i += 2;
    scrollToBottom();
    if (i > reply.length) {
      window.clearInterval(timer);
      isAssistantBusy = false;
      setSendState();
      input.focus();
    }
  }, 12);
}

async function requestAssistantReply(userText) {
  setSendState();

  const thinking = appendThinkingDemo();
  let thinkingVisible = true;
  let streamingShell = null;
  let streamingAnswer = '';

  function finishThinking() {
    if (!thinkingVisible) return;
    thinking.finish();
    thinking.remove();
    thinkingVisible = false;
  }

  try {
    let finalPayload = null;
    const response = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: userText, max_steps: 20, session_id: sessionId })
    });
    if (!response.ok || !response.body) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error || `HTTP ${response.status}`);
    }
    await readEventStream(response, (event) => {
      if (event.type === 'final') {
        finalPayload = event.payload;
        return false;
      }
      if (event.type === 'error') {
        throw new Error(event.error || '流式接口返回错误');
      }
      if (event.type === 'polish_started') {
        const text = eventToThinkingText(event);
        if (text) thinking.addStep(text);
        finishThinking();
        streamingShell = createAssistantReplyShell();
        return true;
      }
      if (event.type === 'polish_chunk') {
        finishThinking();
        if (!streamingShell) streamingShell = createAssistantReplyShell();
        streamingAnswer += event.content || '';
        streamingShell.answer.innerHTML = renderMarkdown(streamingAnswer);
        scrollToBottom();
        return true;
      }
      const text = eventToThinkingText(event);
      if (text) thinking.addStep(text);
      return true;
    });
    finishThinking();
    if (!finalPayload) {
      throw new Error('没有收到最终回答');
    }
    window.setTimeout(() => {
      renderAssistantReply(finalPayload, streamingShell);
      isAssistantBusy = false;
      setSendState();
      input.focus();
    }, 180);
  } catch (error) {
    finishThinking();
    window.setTimeout(() => typeErrorReply(error.message || String(error)), 180);
  }
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text || isAssistantBusy) return;

  isAssistantBusy = true;
  appendMessage('user', text);
  input.value = '';
  autoResize();
  setSendState();

  window.setTimeout(() => requestAssistantReply(text), 180);
});

input.addEventListener('input', () => {
  autoResize();
  setSendState();
});

input.addEventListener('keydown', (event) => {
  if (event.isComposing) return;
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    form.requestSubmit();
  }
});

settingsBtn.addEventListener('click', openSettings);
settingsBackdrop.addEventListener('click', closeSettings);
settingsCloseBtn.addEventListener('click', closeSettings);
settingsReloadBtn.addEventListener('click', loadConfig);
settingsSaveBtn.addEventListener('click', saveConfig);

window.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && settingsModal.classList.contains('is-open')) {
    closeSettings();
  }
});

setSendState();
autoResize();
