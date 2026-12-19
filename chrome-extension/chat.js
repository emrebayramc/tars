const BACKEND_KEY = 'miniTarsBackendUrl';

export function backendURL(value) {
  const match = /^http:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})$/.exec(value);
  if (!match || match[0] !== value || Number(match[1]) < 1 || Number(match[1]) > 65535) {
    throw new Error('Use http://127.0.0.1:PORT (1–65535), with no path.');
  }
  return value;
}

// Chat transport is independent of the worker-owned Chrome connection.
export class ChatClient {
  constructor(view) {
    this.view = view;
    this.base = '';
    this.manualOverride = false;
    this.discoveredBase = '';
    this.apiKey = ''; // Panel memory only; never persisted or sent to the worker.
    this.sessionId = '';
    this.workspace = '';
    this.turnUID = '';
    this.busy = false;
    this.epoch = 0;
    this.controller = null;
  }

  reset() {
    this.epoch++;
    this.controller?.abort();
    this.controller = null;
    this.busy = false;
    this.turnUID = '';
    this.sessionId = '';
    this.workspace = '';
    this.view.busy(false);
    this.view.progress('');
    this.view.state({ history: [] });
    this.view.sessions([]);
  }

  async load() {
    const saved = await chrome.storage.local.get(BACKEND_KEY);
    this.manualOverride = Boolean(saved[BACKEND_KEY]);
    this.base = this.manualOverride ? backendURL(saved[BACKEND_KEY]) : this.discoveredBase;
    this.view.backend(this.base);
    this.blank();
  }

  discover(value) {
    this.discoveredBase = value ? backendURL(value) : '';
    if (this.manualOverride || this.busy || this.base === this.discoveredBase) return false;
    this.base = this.discoveredBase;
    this.view.sessions([]);
    this.view.backend(this.base);
    this.blank();
    return true;
  }

  blank() {
    if (this.busy) throw new Error('Wait for the current turn.');
    this.epoch++;
    this.sessionId = '';
    this.workspace = '';
    this.view.state({ history: [] });
  }

  async request(path, options = {}) {
    if (!this.base) throw new Error('No running local TARS backend found. Start tars serve first.');
    const headers = new Headers(options.headers);
    if (this.apiKey) headers.set('Authorization', `Bearer ${this.apiKey}`);
    const response = await fetch(this.base + path, {
      credentials: 'omit', redirect: 'error', cache: 'no-store', ...options, headers,
    });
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

  async json(path, body, epoch = this.epoch) {
    const options = body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    try {
      return await (await this.request(path, options)).json();
    } catch (error) {
      if (epoch === this.epoch) throw error;
    }
  }

  async saveBackend(value) {
    if (this.busy) throw new Error('Wait for this turn before changing backend.');
    const base = value ? backendURL(value) : this.discoveredBase;
    if (value) await chrome.storage.local.set({ [BACKEND_KEY]: base });
    else await chrome.storage.local.remove(BACKEND_KEY);
    this.manualOverride = Boolean(value);
    if (this.base !== base) this.view.sessions([]);
    this.base = base;
    this.sessionId = '';
    this.workspace = '';
    this.view.backend(base);
    this.blank();
    await this.refresh();
  }

  async checkHealth() {
    await this.request('/api/health', { signal: AbortSignal.timeout(5000) });
  }

  async listModels() {
    const epoch = this.epoch;
    const models = await this.json('/api/session-models');
    if (epoch !== this.epoch) return [];
    return models.models || [];
  }

  async refresh() {
    if (this.busy) throw new Error('Wait for this turn before refreshing the backend.');
    const epoch = this.epoch;
    try {
      await this.checkHealth();
      if (epoch !== this.epoch) return;
      this.view.online(true);
      const models = await this.listModels();
      if (epoch !== this.epoch) return;
      this.view.models(models);
      // Opening or logging in must never fetch the backend's last active session.
    } catch (error) {
      if (epoch !== this.epoch) return;
      this.view.online(false);
      throw error;
    }
  }

  async loadState() {
    const epoch = this.epoch;
    if (!this.sessionId) return;
    const query = new URLSearchParams();
    query.set('session_id', this.sessionId);
    if (this.workspace) query.set('workspace_dir', this.workspace);
    const state = await this.json(`/api/state?${query}`);
    if (epoch !== this.epoch) return;
    this.sessionId = state.session_id;
    this.workspace = state.working_dir || '';
    this.view.state(state);
  }

  async listHistory() {
    const epoch = this.epoch;
    const state = await this.json('/api/state');
    if (epoch !== this.epoch) return;
    this.view.sessions(state.sessions || []);
  }

  async select(sessionId, workspace) {
    const epoch = this.epoch;
    if (this.busy) throw new Error('Wait for the current turn.');
    const state = await this.json('/api/sessions/select', {
      session_id: sessionId, workspace_dir: workspace || '',
    });
    if (epoch !== this.epoch) return;
    if (state.session_id !== sessionId) throw new Error('Backend did not confirm that session.');
    this.sessionId = sessionId;
    this.workspace = state.working_dir || workspace || '';
    this.view.state(state);
  }

  async newSession(model) {
    const epoch = this.epoch;
    if (this.busy) throw new Error('Wait for the current turn.');
    if (!model) { this.blank(); return; }
    await this.#createModelSession(model, epoch);
    if (epoch !== this.epoch) return;
    await this.loadState();
  }

  async #createModelSession(model, epoch) {
    const result = await this.json('/api/sessions/new', { workspace_dir: this.workspace, model }, epoch);
    if (epoch !== this.epoch) return;
    if (result.ok !== true || result.model !== model || !result.session_id) {
      throw new Error('Backend did not confirm the new model session. No turn was sent.');
    }
    this.sessionId = result.session_id;
  }

  async changeModel(model) {
    const epoch = this.epoch;
    if (this.busy) throw new Error('Wait for the current turn.');
    if (!this.sessionId) return this.newSession(model);
    const result = await this.json(`/api/sessions/${encodeURIComponent(this.sessionId)}/model`, { model });
    if (epoch !== this.epoch) return;
    if (result.ok !== true) throw new Error(result.error || 'Model change not confirmed.');
    await this.loadState();
  }

  async sendTurn(message, model = '') {
    if (this.busy) return;
    const epoch = this.epoch;
    const controller = new AbortController();
    this.controller = controller;
    this.busy = true;
    this.turnUID = '';
    this.view.busy(true);
    this.view.message('user', message);
    let terminal = false;
    let admitted = false;
    try {
      // Reserve busy before session creation; the helper has no public busy guard.
      if (!this.sessionId && model) await this.#createModelSession(model, epoch);
      if (epoch !== this.epoch) return;
      const form = new FormData();
      form.set('message', message);
      form.set('workspace_dir', this.workspace);
      form.set('session_id', this.sessionId);
      // Browser Auto/Ask consent is independent of the agent's execution mode.
      form.set('mode', 'auto');
      const response = await this.request('/api/chat/stream', {
        method: 'POST', body: form, signal: controller.signal,
      });
      if (epoch !== this.epoch) return;
      if (!response.body) throw new Error('No stream returned.');
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let event = 'message';
      let data = [];
      const dispatch = () => {
        if (epoch !== this.epoch) return;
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
          } else {
            const answer = payload.text || payload.assistant_text || '';
            if (answer) this.view.message('assistant', answer);
          }
        }
        event = 'message';
      };
      const processLine = line => {
        if (!line) dispatch();
        else if (line.startsWith('event:')) event = line.slice(6).trim() || 'message';
        else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
      };
      while (true) {
        const chunk = await reader.read();
        if (epoch !== this.epoch) return;
        buffer += decoder.decode(chunk.value || new Uint8Array(), { stream: !chunk.done });
        // Handle LF, CRLF and CR, including a CRLF split across chunks.
        let match;
        while ((match = /\r\n|\r|\n/.exec(buffer))) {
          if (!chunk.done && match[0] === '\r' && match.index === buffer.length - 1) break;
          const line = buffer.slice(0, match.index);
          buffer = buffer.slice(match.index + match[0].length);
          processLine(line);
        }
        if (chunk.done) {
          if (buffer) processLine(buffer);
          if (data.length) dispatch();
          break;
        }
      }
      if (!terminal) throw new Error('Stream ended early. Check History before resubmitting.');
    } catch (error) {
      if (epoch !== this.epoch) return;
      this.view.error(`${error.message}${admitted && !terminal ? ' Check History before resubmitting; the turn may still be running.' : ''}`);
    } finally {
      if (epoch === this.epoch) {
        this.controller = null;
        this.busy = false;
        this.view.busy(false);
        this.view.progress('');
      }
    }
  }

  async cancelTurn() {
    const epoch = this.epoch;
    if (!this.sessionId || !this.turnUID) {
      throw new Error('No accepted turn identity yet. Cancellation unconfirmed; check History before resubmitting.');
    }
    let result;
    try {
      result = await (await this.request(`/api/sessions/${encodeURIComponent(this.sessionId)}/cancel`, {
        method: 'POST', headers: { 'X-TARS-Turn-UID': this.turnUID },
      })).json();
    } catch (error) {
      if (epoch === this.epoch) throw error;
    }
    if (epoch !== this.epoch) return;
    if (result.cancellation_requested !== true) throw new Error('Turn was not running; cancellation unconfirmed.');
    this.view.progress('Cancellation requested. External actions may have completed.');
  }
}
