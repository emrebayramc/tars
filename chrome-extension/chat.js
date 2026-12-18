const DEFAULT_BACKEND = 'http://127.0.0.1:8787';
const BACKEND_KEY = 'miniTarsBackendUrl';

export function backendURL(value) {
  const match = /^http:\/\/127\.0\.0\.1:([0-9]{1,5})$/.exec(value);
  if (!match || Number(match[1]) < 1 || Number(match[1]) > 65535) {
    throw new Error('Use http://127.0.0.1:PORT (1–65535), with no path.');
  }
  return value;
}

// Chat transport is independent of the worker-owned Chrome connection.
export class ChatClient {
  constructor(view) {
    this.view = view;
    this.base = DEFAULT_BACKEND;
    this.sessionId = '';
    this.workspace = '';
    this.turnUID = '';
    this.busy = false;
  }

  async load() {
    const saved = await chrome.storage.local.get(BACKEND_KEY);
    this.base = backendURL(saved[BACKEND_KEY] || DEFAULT_BACKEND);
    this.view.backend(this.base);
    await this.refresh();
  }

  async request(path, options = {}) {
    const response = await fetch(this.base + path, { credentials: 'omit', ...options });
    if (!response.ok) {
      const body = await response.text();
      let detail = body;
      try {
        const parsed = JSON.parse(body);
        detail = parsed.assistant_text || parsed.message || parsed.error || parsed.detail || body;
      } catch { /* Non-JSON HTTP error body is still displayed. */ }
      throw new Error(`HTTP ${response.status}: ${String(detail).slice(0, 500)}`);
    }
    return response;
  }

  async json(path, body) {
    const options = body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    return (await this.request(path, options)).json();
  }

  async saveBackend(value) {
    if (this.busy) throw new Error('Wait for this turn before changing backend.');
    const base = backendURL(value);
    await chrome.storage.local.set({ [BACKEND_KEY]: base });
    this.base = base;
    this.sessionId = '';
    this.workspace = '';
    this.view.backend(base);
    await this.refresh();
  }

  async refresh() {
    try {
      await this.request('/api/health', { signal: AbortSignal.timeout(5000) });
      this.view.online(true);
      const models = await this.json('/api/session-models');
      this.view.models(models.models || []);
      await this.state();
    } catch (error) {
      this.view.online(false);
      throw error;
    }
  }

  async state() {
    const query = new URLSearchParams();
    if (this.sessionId) query.set('session_id', this.sessionId);
    if (this.workspace) query.set('workspace_dir', this.workspace);
    const state = await this.json(`/api/state?${query}`);
    this.sessionId = state.session_id;
    this.workspace = state.working_dir || '';
    this.view.state(state);
  }

  async select(sessionId, workspace) {
    if (this.busy) throw new Error('Wait for the current turn.');
    const state = await this.json('/api/sessions/select', {
      session_id: sessionId, workspace_dir: workspace || '',
    });
    if (state.session_id !== sessionId) throw new Error('Backend did not confirm that session.');
    this.sessionId = sessionId;
    this.workspace = state.working_dir || workspace || '';
    this.view.state(state);
  }

  async newSession(model) {
    if (this.busy) throw new Error('Wait for the current turn.');
    const result = await this.json('/api/sessions/new', { workspace_dir: this.workspace, model });
    if (result.ok !== true || result.model !== model || !result.session_id) {
      throw new Error('Backend did not confirm the new model session. No turn was sent.');
    }
    this.sessionId = result.session_id;
    await this.state();
  }

  async changeModel(model) {
    if (this.busy) throw new Error('Wait for the current turn.');
    if (!this.sessionId) return this.newSession(model);
    const result = await this.json(`/api/sessions/${encodeURIComponent(this.sessionId)}/model`, { model });
    if (result.ok !== true) throw new Error(result.error || 'Model change not confirmed.');
    await this.state();
  }

  async send(message, mode) {
    if (this.busy) return;
    this.busy = true;
    this.turnUID = '';
    this.view.busy(true);
    this.view.message('user', message);
    let terminal = false;
    let admitted = false;
    const form = new FormData();
    form.set('message', message);
    form.set('workspace_dir', this.workspace);
    form.set('session_id', this.sessionId);
    form.set('mode', mode);
    try {
      const response = await this.request('/api/chat/stream', { method: 'POST', body: form });
      if (!response.body) throw new Error('No stream returned.');
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let event = 'message';
      let data = [];
      const dispatch = () => {
        if (!data.length) { event = 'message'; return; }
        const payload = JSON.parse(data.join('\n'));
        data = [];
        if (!payload || typeof payload !== 'object') throw new Error('Invalid SSE payload.');
        if (payload.session_id) this.sessionId = payload.session_id;
        if (event === 'admission_progress' || event === 'progress') {
          admitted = true;
          this.view.progress(payload.text || '');
        } else if (event === 'turn_accepted') {
          admitted = true;
          this.turnUID = payload.turn_uid || '';
        } else if (event === 'commentary') {
          admitted = true;
          this.view.commentary(payload.id || '', payload.delta || '');
        } else if (event === 'error') {
          terminal = true;
          this.view.error(payload.text || 'Turn failed.');
        } else if (event === 'done') {
          terminal = true;
          if (payload.ok === false || payload.error || payload.rejected_queued_message_id) {
            this.view.error(payload.text || payload.assistant_text || payload.error || 'Turn failed.');
          } else if (payload.assistant_text) {
            this.view.message('assistant', payload.assistant_text);
          }
        }
        event = 'message';
      };
      while (true) {
        const chunk = await reader.read();
        buffer += decoder.decode(chunk.value || new Uint8Array(), { stream: !chunk.done });
        // Handle LF, CRLF and CR, including a CRLF split across chunks.
        let match;
        while ((match = /\r\n|\r|\n/.exec(buffer))) {
          if (!chunk.done && match[0] === '\r' && match.index === buffer.length - 1) break;
          const line = buffer.slice(0, match.index);
          buffer = buffer.slice(match.index + match[0].length);
          if (!line) dispatch();
          else if (line.startsWith('event:')) event = line.slice(6).trim() || 'message';
          else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
        }
        if (chunk.done) break;
      }
      if (!terminal) throw new Error('Stream ended early. Check History before resubmitting.');
    } catch (error) {
      this.view.error(`${error.message}${admitted && !terminal ? ' Check History before resubmitting; the turn may still be running.' : ''}`);
    } finally {
      this.busy = false;
      this.view.busy(false);
      this.view.progress('');
    }
  }

  async cancel() {
    if (!this.sessionId || !this.turnUID) {
      throw new Error('No accepted turn identity yet. Cancellation unconfirmed; check History before resubmitting.');
    }
    const result = await (await this.request(`/api/sessions/${encodeURIComponent(this.sessionId)}/cancel`, {
      method: 'POST', headers: { 'X-TARS-Turn-UID': this.turnUID },
    })).json();
    if (result.cancellation_requested !== true) throw new Error('Turn was not running; cancellation unconfirmed.');
    this.view.progress('Cancellation requested. External actions may have completed.');
  }
}
