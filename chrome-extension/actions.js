import { pageCommand } from './page.js';

export class ActionRunner {
  constructor(session, approve) {
    this.session = session;
    this.approve = approve;
  }

  async page(command, phase, nonce) {
    await this.session.assertBound();
    const tabId = this.session.tabId;
    const origin = this.session.origin;
    // Approval may have been open when the caller cancelled or switched sources.
    if (phase === 'execute' && nonce) await this.session.authorize(command.id);
    if (this.session.controller.signal.aborted) throw new Error('Sharing stopped.');
    await this.session.assertBound();
    if (this.session.controller.signal.aborted || tabId !== this.session.tabId || origin !== this.session.origin) {
      throw new Error('Sharing stopped or selected page changed.');
    }
    let results;
    try {
      results = await chrome.scripting.executeScript({
        target: { tabId, frameIds: [0] },
        world: 'ISOLATED', func: pageCommand,
        args: [{ origin, name: command.name, args: command.args, phase, nonce }],
      });
    } catch {
      throw new Error('Page execution failed; permission may be lost or the page changed.');
    }
    if (results.length !== 1 || results[0].error || !results[0].result) {
      throw new Error('Page action failed; no action will be retried.');
    }
    if (results[0].result.error) throw new Error(results[0].result.error);
    await this.session.assertBound();
    return results[0].result;
  }

  validate(command) {
    const { name, args } = command;
    const fields = {
      browser_tabs: [], browser_select_tab: ['tab_id'], browser_snapshot: [],
      browser_scroll: ['delta_y'], browser_navigate: this.session.managed ? ['url', 'tab_id'] : ['url'],
      browser_click: ['selector', 'text', 'snapshot'], browser_type: ['selector', 'text', 'value', 'press_enter', 'snapshot'],
    };
    if (!Object.hasOwn(fields, name)) throw new Error(`Not implemented: ${name}`);
    if (Object.keys(args).some(key => !fields[name].includes(key))) throw new Error('Unsupported action arguments.');
    if (!this.session.managed && name === 'browser_select_tab' && args.tab_id !== this.session.handle) {
      throw new Error('Only the shared tab handle can be selected.');
    }
    if (name === 'browser_scroll' && (!Number.isFinite(args.delta_y) || Math.abs(args.delta_y) > 10000)) {
      throw new Error('delta_y must be a finite number between -10000 and 10000.');
    }
    if (name === 'browser_navigate') {
      if (typeof args.url !== 'string' || !args.url || args.url.length > 4096) throw new Error('Invalid URL.');
      let url;
      try { url = new URL(args.url); } catch { throw new Error('Use an absolute HTTP(S) URL.'); }
      if (this.session.managed) {
        this.session.navigationUrl(args);
      } else if (!['http:', 'https:'].includes(url.protocol) || url.origin !== this.session.origin || url.username || url.password) {
        throw new Error('Navigation must stay on the shared origin, without credentials.');
      }
    }
    if (name === 'browser_click' || name === 'browser_type') {
      if ('snapshot' in args && typeof args.snapshot !== 'boolean') throw new Error('Invalid snapshot option.');
      const supplied = ['selector', 'text']
        .filter(key => Object.hasOwn(args, key));
      if (supplied.length !== 1 || typeof args[supplied[0]] !== 'string' ||
          !args[supplied[0]].trim() || args[supplied[0]].length > 1000) {
        throw new Error('Provide exactly one selector or exact text (label text for typing).');
      }
    }
    if (name === 'browser_type' && (typeof args.value !== 'string' || args.value.length > 4000 ||
        (Object.hasOwn(args, 'press_enter') && typeof args.press_enter !== 'boolean'))) {
      throw new Error('Typing requires a value up to 4000 characters and an optional boolean press_enter.');
    }
  }

  async run(command) {
    try { return await this.execute(command); }
    catch (error) { return { ok: false, text: error.message || 'Action failed; nothing will be retried.' }; }
  }

  async execute(command) {
    this.validate(command);
    await this.session.assertBound();
    if (command.name === 'browser_tabs') {
      return { ok: true, text: JSON.stringify([{ tab_id: this.session.handle, origin: this.session.origin, active: true }]) };
    }
    if (command.name === 'browser_select_tab') {
      return { ok: true, text: `Shared tab ${this.session.handle} is already active; no other tabs are accessible.` };
    }
    if (['browser_snapshot', 'browser_scroll'].includes(command.name)) {
      const result = await this.page(command, 'execute');
      return { ok: true, text: result.text };
    }
    const nonce = crypto.randomUUID();
    const prepared = await this.page(command, 'prepare', nonce);
    const routineFill = this.session.managed && this.session.allowFills &&
      command.name === 'browser_type' && !command.args.press_enter && prepared.routineFill === true;
    const approved = routineFill || await this.approve(command, prepared, this.session.controller.signal);
    if (!approved) {
      await this.page(command, 'cancel', nonce);
      return { ok: false, text: 'Action declined or approval expired; nothing executed.' };
    }
    const result = await this.page(command, 'execute', nonce);
    if (command.args.snapshot) {
      try {
        const snapshot = await this.page({ name: 'browser_snapshot', args: {} }, 'execute');
        return { ok: true, text: `${result.text}\n${snapshot.text}` };
      } catch {
        return { ok: true, text: `${result.text} Snapshot unavailable. Do not repeat the action.` };
      }
    }
    return { ok: true, text: result.text };
  }
}
