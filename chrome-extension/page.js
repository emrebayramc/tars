// Serialized by chrome.scripting; everything it uses must live inside this function.
export function pageCommand(request) {
  function execute() {
  const fail = text => { throw new Error(text); };
  const origin = location.origin;
  if (!['http:', 'https:'].includes(location.protocol) || origin !== request.origin || window !== top) {
    fail('The shared page origin changed.');
  }
  // Bare card is own metadata, not a sensitive ancestor wrapper.
  const privateClassWords = /(?:^|[^a-z0-9])(?:pass(?:word|code)?|secret|token|api.?key|credential|private|sensitive|confidential|payment|billing|iban|cvv|cvc|otp|totp|mfa|2fa|pin|code|cc|one.?time|verification|security.?code|social.?security|ssn|birth|medical|email|phone|(?:credit|debit|payment)[-_ ]?card|card[-_ ]?(?:number|num|holder)|(?:street|billing|shipping|home|mailing)[-_ ]?address|bank[-_ ]?account|account[-_ ]?(?:number|num|id|no))(?=$|[^a-z0-9])/i;
  const privateAncestorWords = new RegExp(`${privateClassWords.source}|(?:^|[^a-z0-9])address(?=$|[^a-z0-9])`, 'i');
  const privateWords = new RegExp(`${privateAncestorWords.source}|(?:^|[^a-z0-9])card(?=$|[^a-z0-9])`, 'i');
  const stateKey = '__tarsChromeApproval';
  const clean = text => String(text || '').replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim();
  const normalizedMetadata = text => clean(text)
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2');
  const hasPrivateWord = (text, pattern = privateWords) => pattern.test(normalizedMetadata(text));
  // These constants are the only categories allowed out of the page; never return a DOM match.
  const privateCategories = [
    ['password', /pass(?:word|code)?/i], ['secret', /secret/i], ['token', /token/i],
    ['api-key', /api.?key/i], ['credential', /credential/i], ['private', /private/i],
    ['sensitive', /sensitive/i], ['confidential', /confidential/i], ['card', /card/i],
    ['address', /address/i], ['payment', /payment/i], ['billing', /billing/i],
    ['iban', /iban/i], ['cvv', /cvv|cvc/i], ['otp', /otp|totp|one.?time/i],
    ['pin', /pin/i], ['code', /code/i], ['cc', /cc/i],
    ['verification', /verification|mfa|2fa/i], ['ssn', /ssn|social.?security/i],
    ['birth', /birth/i], ['medical', /medical/i], ['email', /email/i],
    ['phone', /phone/i], ['account', /account/i], ['other', /./],
  ];
  const metadataReason = (rule, text, pattern) => {
    const match = normalizedMetadata(text).match(pattern);
    if (!match) return null;
    const category = privateCategories.find(([, words]) => words.test(match[0]))?.[0] || 'other';
    return `${rule}[${category}]`;
  };
  const redact = text => clean(text)
    .replace(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi, '[email omitted]')
    .replace(/\b(?:eyJ[A-Za-z0-9_-]+\.)[A-Za-z0-9_.-]+/g, '[token omitted]')
    .replace(/\b[a-f0-9]{24,}\b/gi, '[identifier omitted]')
    .replace(/\b[A-Za-z0-9_+/=-]{32,}\b/g, '[identifier omitted]')
    .replace(/(?:\+?\d[\d ().-]*){7,}/g, '[number omitted]')
    .replace(/\b\d{4,8}\b/g, '[number omitted]')
    .replace(/https?:\/\/\S+/gi, '[URL omitted]');
  const parentOf = element => element.parentElement || element.getRootNode().host || null;
  const visible = element => {
    if (!(element instanceof Element) || !element.isConnected) return false;
    for (let parent = element; parent; parent = parentOf(parent)) {
      if (parent.matches('[hidden], [inert], [aria-hidden="true"]')) return false;
      const style = getComputedStyle(parent);
      if (style.display === 'none' || style.visibility !== 'visible' || Number(style.opacity) === 0) return false;
    }
    const rect = element.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.right > 0 && rect.top < innerHeight && rect.left < innerWidth;
  };
  const attributes = element => ['id', 'name', 'type', 'autocomplete', 'aria-label', 'placeholder', 'class', 'data-private', 'data-sensitive'].map(key => element.getAttribute(key) || '').join(' ');
  // Report only the first blocking rule and a fixed safe category, never matched metadata.
  const privateReason = element => {
    for (let parent = element; parent; parent = parentOf(parent)) {
      const metadata = ['id', 'name', 'type', 'autocomplete', 'aria-label', 'placeholder']
        .map(key => parent.getAttribute(key) || '').join(' ');
      if (parent.hasAttribute('data-private') || parent.hasAttribute('data-sensitive')) return 'data-attr';
      const own = parent === element;
      const metaReason = metadataReason(own ? 'own-meta' : 'ancestor-meta', metadata,
        own ? privateWords : privateAncestorWords);
      if (metaReason) return metaReason;
      const classReason = metadataReason(own ? 'own-class' : 'ancestor-class', parent.getAttribute('class'),
        own ? privateWords : privateClassWords);
      if (classReason) return classReason;
    }
    if (element.matches('input[type="password"], input[type="file"], input[type="hidden"]')) return 'input-type';
    if (element.matches('input, textarea, select, [contenteditable]')) {
      const autocomplete = (element.getAttribute('autocomplete') || '').toLowerCase();
      if (autocomplete && !['on', 'off'].includes(autocomplete)) return 'autocomplete';
      if (element.labels && [...element.labels].some(item => hasPrivateWord(item.textContent))) return 'label';
    }
    return null;
  };
  const isPrivate = element => privateReason(element) !== null;
  const safeText = element => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    let text = '';
    let node;
    let count = 0;
    while ((node = walker.nextNode()) && count++ < 1000 && text.length < 400) {
      const parent = node.parentElement;
      if (parent && !parent.closest('input, textarea, select, [contenteditable], script, style, code, pre') &&
          visible(parent) && !isPrivate(parent)) text += ' ' + node.textContent;
    }
    return clean(text);
  };
  const label = element => {
    const labels = element.labels ? [...element.labels].map(safeText).join(' ') : '';
    return clean(element.getAttribute('aria-label') || labels || element.getAttribute('placeholder') ||
      (element.matches('input, textarea, select, [contenteditable]') ? '' : safeText(element))).slice(0, 180);
  };
  const safeControl = element => !isPrivate(element) && !hasPrivateWord(label(element));
  const selectorFor = element => {
    if (element.getRootNode() !== document) return '';
    const parts = [];
    for (let node = element; node; node = node.parentElement) {
      const tag = node.localName;
      if (!/^[a-z][a-z0-9-]*$/.test(tag)) return '';
      const id = node.id;
      if (/^[A-Za-z_][A-Za-z0-9_-]{0,80}$/.test(id) && !hasPrivateWord(id) && redact(id) === id &&
          document.querySelectorAll('#' + CSS.escape(id)).length === 1) {
        parts.unshift('#' + CSS.escape(id));
        break;
      }
      if (node === document.documentElement) { parts.unshift(tag); break; }
      const siblings = [...node.parentElement.children].filter(sibling => sibling.localName === tag);
      parts.unshift(`${tag}:nth-of-type(${siblings.indexOf(node) + 1})`);
    }
    const selector = parts.join(' > ');
    if (!selector || selector.length > 1000) return '';
    const matches = document.querySelectorAll(selector);
    return matches.length === 1 && matches[0] === element ? selector : '';
  };
  const selectorTarget = selector => {
    if (typeof selector !== 'string' || !selector || selector.length > 1000) fail('Invalid selector.');
    let matches;
    try { matches = [...document.querySelectorAll(selector)]; }
    catch { fail('Invalid selector.'); }
    if (matches.length !== 1 || !visible(matches[0])) fail('Selector must identify exactly one visible element.');
    return matches[0];
  };
  const resolveTarget = args => {
    if (args.selector) return selectorTarget(args.selector);
    const query = clean(args.text || args.label);
    const candidates = [...document.querySelectorAll(request.name === 'browser_type' ? 'input, textarea' : 'button, a, [role="button"], input[type="button"], input[type="submit"]')]
      .filter(element => visible(element) && label(element) === query);
    if (candidates.length !== 1) fail('Text or label must identify exactly one visible control.');
    return candidates[0];
  };
  const checkedUrl = value => {
    let url;
    try { url = new URL(value, location.href); } catch { fail('Invalid navigation URL.'); }
    if (!['http:', 'https:'].includes(url.protocol) || url.origin !== origin || url.username || url.password) {
      fail('Only credential-free URLs on the shared origin are allowed.');
    }
    return url.href;
  };
  const targetChecks = (element, name) => {
    if (!visible(element) || !safeControl(element) || element.matches(':disabled, [aria-disabled="true"]')) fail('Control is hidden, private or disabled.');
    const rect = element.getBoundingClientRect();
    const x = Math.max(0, rect.left) + (Math.min(innerWidth, rect.right) - Math.max(0, rect.left)) / 2;
    const y = Math.max(0, rect.top) + (Math.min(innerHeight, rect.bottom) - Math.max(0, rect.top)) / 2;
    const hit = document.elementFromPoint(x, y);
    if (!hit) fail('Control is covered by another element.');
    if (hit !== element && !element.contains(hit)) {
      const covering = hit.closest('header, nav, dialog, [role="dialog"], aside') || hit;
      const tag = covering.localName;
      const hint = !isPrivate(hit) && /^[a-z][a-z0-9-]*$/.test(tag) ? ` (<${tag}>)` : '';
      fail(`Control is covered by another element${hint}.`);
    }
    if (name === 'browser_type') {
      if (!element.matches('input, textarea') || element.readOnly ||
          (element instanceof HTMLInputElement && !['text', 'search', 'url'].includes(element.type))) {
        fail('Only non-private text, search, URL inputs or textareas can be typed into.');
      }
      const autocomplete = (element.getAttribute('autocomplete') || '').toLowerCase();
      if (autocomplete && !['on', 'off'].includes(autocomplete)) fail('Personal or specialized autocomplete fields are not supported.');
    }
    const link = element.closest('a[href]');
    if (link) {
      checkedUrl(link.href);
      if (link.hasAttribute('download') || (link.target && link.target !== '_self')) fail('Downloads and new-window links are not allowed.');
    }
    const form = element.form || element.closest('form');
    if (form) {
      checkedUrl(form.action || location.href);
      if (form.target && form.target !== '_self') fail('New-window forms are not allowed.');
      if (element.hasAttribute('formaction')) checkedUrl(element.formAction);
      if (element.hasAttribute('formtarget') && element.formTarget !== '_self') fail('New-window forms are not allowed.');
      if (name === 'browser_click' && [...form.elements].some(field =>
          !safeControl(field) || field.matches('input[type="password"], input[type="file"], input[type="hidden"]'))) {
        fail('Actions on forms containing private or hidden fields are not allowed.');
      }
    }
    const fields = [element, ...element.querySelectorAll('input, textarea, select')];
    if (element instanceof HTMLLabelElement && element.control) fields.push(element.control);
    for (const field of fields) {
      if (!safeControl(field) || field.matches('input[type="file"], input[type="password"], input[type="hidden"]')) {
        fail('Private fields are not allowed.');
      }
    }
  };
  const signature = element => element ? JSON.stringify({
    tag: element.tagName, attributes: attributes(element), label: label(element),
    rect: [...['x', 'y', 'width', 'height'].map(key => element.getBoundingClientRect()[key])],
    href: element.closest('a[href]')?.href || '', form: element.form?.action || '',
    // Compare locally only; never include existing field values in results.
    value: element.matches('input, textarea') ? element.value : null,
  }) : '';
  const clearPlan = () => {
    const plan = globalThis[stateKey];
    if (plan) { plan.observer.disconnect(); clearTimeout(plan.timer); }
    delete globalThis[stateKey];
  };

  if (request.phase === 'cancel') { clearPlan(); return { text: 'Approval cleared.' }; }
  if (request.name === 'browser_snapshot') {
    const lines = [`Site: ${origin}`, 'Visible page text (values and sensitive patterns omitted):'];
    let length = lines.join('\n').length;
    const limit = 12000;
    const add = (text, budget = limit) => {
      if (!text || length + text.length + 1 > budget) return false;
      lines.push(text);
      length += text.length + 1;
      return true;
    };
    const modalSelector = '[role="dialog"], dialog[open], [aria-modal="true"]';
    const modals = [...document.querySelectorAll(modalSelector)];
    const controlSelector = 'a, button, input, textarea, select, [role="button"]';
    // Bound diagnostic discovery; action selectors remain document-level.
    const hasShadowControls = () => {
      const work = [document.createTreeWalker(document, NodeFilter.SHOW_ELEMENT)];
      const seen = new Set();
      let scanned = 0;
      while (work.length && scanned < 10000) {
        const walker = work[work.length - 1];
        const element = walker.nextNode();
        if (!element) { work.pop(); continue; }
        scanned++;
        if (walker.root !== document && element.matches(`${modalSelector}, ${controlSelector}`) && visible(element)) return true;
        const root = element.shadowRoot;
        if (root && seen.size < 64 && !seen.has(root)) {
          seen.add(root);
          work.push(document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT));
        }
      }
      return false;
    };
    const shadowOmitted = hasShadowControls();
    if (shadowOmitted) add('(open shadow DOM controls are not yet targetable)');
    const scopes = [
      ...modals,
      ...document.querySelectorAll('main, [role="main"]'),
      document.body || document.documentElement,
    ];
    // Nested landmarks and the document fallback must not repeat nodes.
    const prioritized = function* (nodesFor) {
      const seen = new Set();
      for (const scope of scopes) {
        for (const node of nodesFor(scope)) {
          if (seen.has(node)) continue;
          seen.add(node);
          yield node;
        }
      }
    };
    const textNodes = function* (scope) {
      const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) yield node;
    };
    const excluded = 'script, style, noscript, input, textarea, select, option, [contenteditable], pre, code';
    let visited = 0;
    for (const node of prioritized(textNodes)) {
      if (visited++ >= 20000 || length >= 7799) break;
      const parent = node.parentElement;
      if (!parent || parent.closest(excluded) || !visible(parent) || isPrivate(parent)) continue;
      const text = clean(node.textContent);
      if (!text || hasPrivateWord(text)) continue;
      add(redact(text).slice(0, Math.min(500, 7800 - length - 1)), 7800);
    }
    add('\nVisible controls (CSS selectors; no field values):');
    let omitted = 0;
    const controls = scope => scope.querySelectorAll(controlSelector);
    const filtered = new Map();
    for (const element of prioritized(controls)) {
      const reason = !visible(element) ? 'hidden' :
        privateReason(element) || (hasPrivateWord(label(element)) ? 'label' : null);
      if (reason || element.matches('input[type="password"], input[type="file"], input[type="hidden"]')) {
        filtered.set(element, reason || 'input-type');
        continue;
      }
      const selector = selectorFor(element);
      if (!selector || selector.length > 1000) continue;
      const text = `${element.localName}${element instanceof HTMLInputElement ? ':' + element.type : ''} | ${redact(label(element)) || '(unlabelled)'} | selector: ${selector}`;
      // Keep selectors whole; reserve the full rule list and budget-omission footer.
      if (!add(text, limit - 320)) omitted++;
    }
    const modalReasons = new Set();
    for (const modal of modals) {
      if (!visible(modal)) continue;
      const elements = [...controls(modal)];
      for (const element of elements) {
        if (filtered.has(element)) modalReasons.add(filtered.get(element));
      }
    }
    // Emit at most one fixed category per metadata rule; mixed categories become other.
    // Together with bare rules and the footer, this fits the reserved 320 characters.
    const reasons = ['data-attr', 'ancestor-meta', 'own-meta', 'ancestor-class', 'own-class',
      'input-type', 'autocomplete', 'label', 'hidden'].flatMap(rule => {
      if (!['ancestor-meta', 'own-meta', 'ancestor-class', 'own-class'].includes(rule)) {
        return modalReasons.has(rule) ? [rule] : [];
      }
      const categories = privateCategories.map(([category]) => category)
        .filter(category => modalReasons.has(`${rule}[${category}]`));
      return categories.length ? [`${rule}[${categories.length === 1 ? categories[0] : 'other'}]`] : [];
    }).sort();
    if (reasons.length) add(`(modal contains omitted private/hidden controls: ${reasons.join(', ')})`);
    if (omitted) add(`... (${omitted} more controls omitted)`);
    return { text: lines.join('\n').slice(0, limit) };
  }
  if (request.name === 'browser_scroll') {
    window.scrollBy({ top: request.args.delta_y, left: 0, behavior: 'instant' });
    return { text: `Scrolled by ${request.args.delta_y} CSS pixels.` };
  }
  if (request.phase === 'prepare') {
    clearPlan();
    const element = request.name === 'browser_navigate' ? null : resolveTarget(request.args);
    if (element) targetChecks(element, request.name);
    const url = request.name === 'browser_navigate' ? checkedUrl(request.args.url) : null;
    const plan = {
      nonce: request.nonce, name: request.name, element, url, href: location.href,
      signature: signature(element), viewport: [scrollX, scrollY, innerWidth, innerHeight].join(','),
      changed: false, expires: Date.now() + 25000,
      observer: new MutationObserver(() => { plan.changed = true; }),
    };
    plan.observer.observe(document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true });
    globalThis[stateKey] = plan;
    plan.timer = setTimeout(clearPlan, 25000);
    return { text: 'Prepared.', expires: plan.expires, origin,
      target: (element ? redact(label(element)) || element.localName : url).slice(0, 80) };
  }
  if (request.phase === 'execute') {
    const plan = globalThis[stateKey];
    if (!plan || plan.nonce !== request.nonce || plan.name !== request.name) fail('Prepared action is no longer available.');
    const changed = plan.changed || plan.observer.takeRecords().length > 0;
    clearPlan();
    if (Date.now() >= plan.expires || changed || location.href !== plan.href ||
        [scrollX, scrollY, innerWidth, innerHeight].join(',') !== plan.viewport || signature(plan.element) !== plan.signature) {
      fail('Page or target changed, or approval expired. Request a fresh action.');
    }
    if (request.name === 'browser_navigate') {
      if (checkedUrl(request.args.url) !== plan.url) fail('Navigation target changed.');
      // Navigate in this document after the final origin and approval checks.
      location.assign(plan.url);
      return { text: 'Same-origin navigation requested.' };
    }
    targetChecks(plan.element, request.name);
    if (request.name === 'browser_click') {
      plan.element.click();
      return { text: 'Click dispatched once; page outcome is not confirmed.' };
    }
    if (request.name === 'browser_type') {
      const element = plan.element;
      const prototype = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      element.focus();
      Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, request.args.value);
      element.dispatchEvent(new Event('input', { bubbles: true }));
      element.dispatchEvent(new Event('change', { bubbles: true }));
      if (request.args.press_enter) {
        // Synthetic Enter is untrusted. Do not turn it into an implicit form submit.
        element.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true }));
        element.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', bubbles: true }));
      }
      return { text: request.args.press_enter ? 'Text set once; synthetic Enter dispatched. Native submission is not guaranteed.' : 'Text set once; input and change events dispatched.' };
    }
  }
  fail('Action is not implemented in the page bridge.');
  }
  try { return execute(); }
  catch (error) { return { error: error.message || 'Page action failed.' }; }
}
