export class PanelChannel {
  constructor(onDisconnect) {
    this.port = chrome.runtime.connect({ name: 'tars-panel' });
    this.pending = new Map();
    this.sequence = 0;
    this.closed = false;
    this.port.onMessage.addListener(message => {
      const request = this.pending.get(message.id);
      if (!request) return;
      this.pending.delete(message.id);
      clearTimeout(request.timer);
      if (message.ok) request.resolve();
      else request.reject(new Error(message.text || 'Sharing lease failed.'));
    });
    // Chrome 114+ keeps a messaging worker alive when the port sends messages.
    this.heartbeat = setInterval(() => {
      this.request('ping').catch(() => { this.port.disconnect(); });
    }, 20000);
    this.port.onDisconnect.addListener(() => {
      clearInterval(this.heartbeat);
      this.closed = true;
      for (const request of this.pending.values()) {
        clearTimeout(request.timer);
        request.reject(new Error('Extension connection closed.'));
      }
      this.pending.clear();
      onDisconnect();
    });
  }

  request(type, details = {}) {
    if (this.closed) return Promise.reject(new Error('Extension connection closed.'));
    const id = ++this.sequence;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error('Extension connection timed out.'));
      }, 15000);
      this.pending.set(id, { resolve, reject, timer });
      try { this.port.postMessage({ id, type, ...details }); }
      catch {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(new Error('Extension connection closed.'));
      }
    });
  }
}
