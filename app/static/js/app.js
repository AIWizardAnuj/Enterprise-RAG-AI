// Enterprise RAG AI frontend with Cognito Auth + collapsible sidebar
const $ = id => document.getElementById(id);

// Conversation identifier stored per browser tab session.
let conversationId = sessionStorage.getItem('Enterprise_RAG_conversation_id') || crypto.randomUUID();
sessionStorage.setItem('Enterprise_RAG_conversation_id', conversationId);

const syncChatLayout = () => {
  const chatView = $('chatView');
  const messagesEl = $('messages');
  if (chatView && messagesEl) {
    chatView.classList.toggle('has-messages', messagesEl.children.length > 0);
  }
};

$('newChat').onclick = () => {
  conversationId = crypto.randomUUID();
  sessionStorage.setItem('Enterprise_RAG_conversation_id', conversationId);
  $('messages').replaceChildren();
  syncChatLayout();
  toast('Started a new conversation');
};

const toast = msg => {
  const el = $('toast');
  el.textContent = msg;
  el.style.display = 'block';
  setTimeout(() => (el.style.display = 'none'), 4000);
};

const api = async (path, options = {}) => {
  const res = await authFetch(path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }
  });
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw Error(text ? text.slice(0, 200) : `Request failed (${res.status})`);
  }
  if (!res.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map(e => e.msg).join(', ')
      : data.detail;
    throw Error(detail || 'Request failed');
  }
  return data;
};

function view(name) {
  ['chat', 'docs', 'approval', 'admin'].forEach(x => {
    $(x + 'View').classList.toggle('hidden', x !== name);
    $(x + 'Tab').classList.toggle('active', x === name);
  });
  $('heading').textContent = {
    chat: "Ask your organization's knowledge",
    docs: 'Document management',
    approval: 'Approval requests',
    admin: 'Operational overview'
  }[name];
  if (name === 'docs') loadDocs();
  if (name === 'admin') loadMetrics();
  if (name === 'approval') loadApprovals();
}

$('chatTab').onclick = () => view('chat');
$('docsTab').onclick = () => view('docs');
$('adminTab').onclick = () => view('admin');
$('approvalTab').onclick = () => view('approval');
$('refreshApprovals').onclick = loadApprovals;

function appendSourcesAndFeedback(el, sources = []) {
  if (!sources.length) return;

  const wrap = document.createElement('div');
  wrap.className = 'sources';
  sources.forEach(s => {
    const d = document.createElement('details');
    const title = document.createElement('summary');
    const pagePart = s.page !== undefined ? ` — page ${s.page}` : '';
    title.textContent = `[${s.index}] ${s.title}${pagePart}`;
    const excerpt = document.createElement('p');
    excerpt.textContent = s.excerpt || '';
    d.append(title, excerpt);
    wrap.append(d);
  });
  el.append(wrap);

  const feedback = document.createElement('button');
  feedback.textContent = '👍 Helpful';
  feedback.onclick = async () => {
    try {
      await api('/api/feedback', { method: 'POST', body: JSON.stringify({ rating: 1 }) });
      toast('Feedback saved');
    } catch (e) {
      toast(e.message);
    }
  };
  el.append(feedback);
}

function addMessage(content, kind, sources = []) {
  const el = document.createElement('div');
  el.className = 'message ' + kind;
  el.textContent = content;

  appendSourcesAndFeedback(el, sources);

  const messagesEl = $('messages');
  messagesEl.append(el);
  syncChatLayout();
  messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: 'smooth' });
  return el;
}

/**
 * Streams a chat response from /api/chat/stream using Server-Sent Events (SSE).
 */
async function streamChat({
  question,
  conversationId: convId,
  onStatus,
  onMeta,
  onDelta,
  onReplace,
  onDone,
  onError
}) {
  const res = await authFetch('/api/chat/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      question,
      conversation_id: convId || null
    })
  });

  if (!res.ok) {
    const errText = await res.text();
    let message = `Request failed (${res.status})`;
    try {
      const parsed = JSON.parse(errText);
      message = Array.isArray(parsed.detail)
        ? parsed.detail.map(e => e.msg).join(', ')
        : (parsed.detail || message);
    } catch {
      if (errText) message = errText.slice(0, 200);
    }
    if (onError) onError(message);
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split('\n\n');
    buffer = frames.pop() || '';

    for (const frame of frames) {
      if (!frame.trim()) continue;
      let eventType = 'message';
      let dataLine = '';

      for (const line of frame.split('\n')) {
        if (line.startsWith('event:')) {
          eventType = line.slice(6).trim();
        } else if (line.startsWith('data:')) {
          dataLine += line.slice(5).trim();
        }
      }

      if (!dataLine) continue;
      let payload;
      try {
        payload = JSON.parse(dataLine);
      } catch {
        continue;
      }

      if (eventType === 'status' && onStatus) onStatus(payload.stage || '');
      else if (eventType === 'meta' && onMeta) onMeta(payload);
      else if (eventType === 'delta' && onDelta) onDelta(payload.text || '');
      else if (eventType === 'replace' && onReplace) onReplace(payload.text || '');
      else if (eventType === 'done' && onDone) onDone(payload);
      else if (eventType === 'error' && onError) onError(payload.message || 'Streaming error');
    }
  }
}

$('question').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    $('chatForm').requestSubmit();
  }
});

$('chatForm').onsubmit = async e => {
  e.preventDefault();
  const q = $('question').value.trim();
  if (!q) return;

  addMessage(q, 'user');
  $('question').value = '';

  const messagesEl = $('messages');
  const assistantEl = addMessage('Searching approved documents...', 'assistant');
  let hasStartedStreaming = false;

  try {
    await streamChat({
      question: q,
      conversationId,
      onStatus: stage => {
        if (!hasStartedStreaming) {
          assistantEl.textContent = stage;
        }
      },
      onMeta: meta => {
        if (meta.conversation_id) {
          conversationId = meta.conversation_id;
          sessionStorage.setItem('Enterprise_RAG_conversation_id', conversationId);
        }
      },
      onDelta: text => {
        if (!hasStartedStreaming) {
          assistantEl.textContent = '';
          hasStartedStreaming = true;
        }
        assistantEl.textContent += text;
        messagesEl.scrollTop = messagesEl.scrollHeight;
      },
      onReplace: text => {
        assistantEl.textContent = text;
        hasStartedStreaming = true;
      },
      onDone: done => {
        if (done.conversation_id) {
          conversationId = done.conversation_id;
          sessionStorage.setItem('Enterprise_RAG_conversation_id', conversationId);
        }
        appendSourcesAndFeedback(assistantEl, done.sources || []);

        if (done.status === 'pending_approval') {
          const btn = document.createElement('button');
          btn.textContent = 'Review approval request →';
          btn.onclick = () => view('approval');
          assistantEl.append(btn);
        }
        messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: 'smooth' });
      },
      onError: message => {
        assistantEl.textContent = message;
      }
    });
  } catch (err) {
    assistantEl.textContent = err.message;
  }
};

document.querySelectorAll('[data-q]').forEach(b => {
  b.onclick = () => {
    $('question').value = b.dataset.q;
    $('question').focus();
  };
});

async function loadDocs() {
  try {
    const r = await api('/api/documents');
    $('docs').replaceChildren(
      ...r.documents.map(d => {
        const row = document.createElement('div');
        row.textContent = `${d.title} — ${d.status} (v${d.current_version})`;
        return row;
      })
    );
  } catch (e) {
    $('docs').textContent = e.message;
  }
}

async function loadMetrics() {
  try {
    $('metrics').textContent = JSON.stringify(await api('/api/admin/metrics'), null, 2);
    $('guardrailMetrics').textContent = JSON.stringify(await api('/api/admin/guardrails'), null, 2);
  } catch (e) {
    $('metrics').textContent = e.message;
  }
}

$('uploadForm').onsubmit = async e => {
  e.preventDefault();
  const f = $('file').files[0];
  if (!f) return;
  if (f.size > 10485760) {
    toast('Maximum file size is 10 MB');
    return;
  }

  try {
    const r = await api('/api/documents/uploads', {
      method: 'POST',
      body: JSON.stringify({ filename: f.name })
    });
    const up = await fetch(r.upload_url, {
      method: 'PUT',
      headers: r.headers,
      body: f
    });
    if (!up.ok) throw Error('S3 upload failed');

    toast('Uploaded to S3. Processing document now...');
    await api('/api/documents/complete', {
      method: 'POST',
      body: JSON.stringify({ document_id: r.document_id })
    });
    toast('Document indexed in Pinecone!');
    loadDocs();
  } catch (err) {
    toast(err.message);
  }
};

// Admin approval workflow. DOM nodes use textContent (never untrusted innerHTML).
async function loadApprovals() {
  const root = $('approvalList');
  root.textContent = 'Loading approvals...';
  try {
    const response = await api('/api/approvals');
    if (!Array.isArray(response.approvals)) {
      throw Error('Unexpected API response: approvals list missing');
    }
    const approvals = response.approvals;
    const pending = approvals.filter(a => String(a.status).trim().toLowerCase() === 'pending').length;
    $('approvalSummary').textContent = `${pending} pending · ${approvals.length} total (most recent 100)`;
    root.replaceChildren();

    if (!approvals.length) {
      root.textContent = 'No approval requests yet. Try asking the chatbot to delete a document.';
      return;
    }

    for (const a of approvals) {
      const card = document.createElement('article');
      card.className = 'approval-card';

      const header = document.createElement('div');
      header.className = 'approval-header';

      const title = document.createElement('strong');
      title.textContent = a.question;

      const badge = document.createElement('span');
      badge.className = 'approval-status ' + a.status;
      badge.textContent = a.status;

      header.append(title, badge);
      card.append(header);

      const meta = document.createElement('p');
      meta.textContent = `Requested by ${a.requester} · ${new Date(a.created_at).toLocaleString()}`;
      card.append(meta);

      if (String(a.status).trim().toLowerCase() === 'pending') {
        const actions = document.createElement('div');
        actions.className = 'approval-actions';

        for (const [label, approve] of [['Approve', true], ['Reject', false]]) {
          const button = document.createElement('button');
          button.textContent = label;
          button.className = approve ? 'approve-button' : 'reject-button';
          button.onclick = async () => {
            const decision = approve ? 'approve' : 'reject';
            if (
              !confirm(
                `Are you sure you want to ${decision} this request? This records a decision only and does not execute the requested action.`
              )
            ) {
              return;
            }
            button.disabled = true;
            try {
              const r = await api(`/api/approvals/${encodeURIComponent(a.id)}/decision`, {
                method: 'POST',
                body: JSON.stringify({ approve })
              });
              toast(`Request ${r.status}. No action executed.`);
              await loadApprovals();
            } catch (e) {
              toast(e.message);
              button.disabled = false;
            }
          };
          actions.append(button);
        }
        card.append(actions);
      } else {
        const info = document.createElement('p');
        info.textContent = `Reviewed by ${a.reviewer || 'unknown'} · ${
          a.reviewed_at ? new Date(a.reviewed_at).toLocaleString() : ''
        } · No action executed`;
        card.append(info);
      }

      root.append(card);
    }
  } catch (e) {
    root.textContent = `Unable to load approvals: ${e.message}. Check /api/approvals and your Uvicorn terminal.`;
    console.error('Approvals loading failed:', e);
  }
}

// ChatGPT-style collapsible sidebar toggle
const appShell = $('appShell');
const sidebarOpenBtn = $('sidebarOpenBtn');
const sidebarCloseBtn = $('sidebarCloseBtn');

function setSidebarCollapsed(collapsed) {
  if (!appShell) return;
  appShell.classList.toggle('sidebar-collapsed', collapsed);
  localStorage.setItem('Enterprise_RAG_sidebar_collapsed', collapsed ? '1' : '0');
}

if (appShell) {
  // Default to collapsed ('1') until user clicks to open
  const savedState = localStorage.getItem('Enterprise_RAG_sidebar_collapsed');
  setSidebarCollapsed(savedState === null ? true : savedState === '1');
}

if (sidebarOpenBtn) {
  sidebarOpenBtn.onclick = () => setSidebarCollapsed(false);
}

if (sidebarCloseBtn) {
  sidebarCloseBtn.onclick = () => setSidebarCollapsed(true);
}