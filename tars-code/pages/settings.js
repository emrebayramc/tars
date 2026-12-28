(function() {
  const api = acquireTarsApi();
  const $ = id => document.getElementById(id);
  const make = (tag, properties = {}, ...children) => {
    const element = Object.assign(document.createElement(tag), properties);
    element.append(...children);
    return element;
  };

  // `saved` names the flag that says a key exists; TARS never sends the key itself. `remove` clears it.
  const FIELDS = {
    connection: [
      { key: 'TARS_CLIENT_SERVER_URL', label: 'Address', placeholder: 'http://127.0.0.1:8787' },
      { key: 'TARS_CLIENT_API_KEY', label: 'Access key', help: 'Needed if the server requires one. With a key, tools run in this app instead of on the server.', secret: true, saved: '_apiKeyConfigured', remove: 'TARS_CLIENT_CLEAR_API_KEY' },
    ],
    models: [
      { key: 'TARS_AGENTIC_MODEL', label: 'Default model' },
      { key: 'TARS_ORCHESTRATOR_MODEL', label: 'Subagents', placeholder: 'Same as the default model' },
      { key: 'TARS_CODING_MODEL', label: 'Coding agent', placeholder: 'Same as the default model' },
      { key: 'TARS_MEMORY_MODEL', label: 'Memory' },
    ],
    azure: [
      { key: 'AZURE_OPENAI_ENDPOINT', label: 'Endpoint', placeholder: 'https://your-resource.openai.azure.com/' },
      { key: 'AZURE_OPENAI_API_KEY', label: 'API key', secret: true },
      { key: 'AZURE_OPENAI_API_VERSION', label: 'API version', placeholder: '2025-04-01-preview' },
    ],
    qwen: [
      { key: 'TARS_CLIENT_QWEN_API_BASE', label: 'Address', placeholder: 'https://token-plan.maas.qwencloudapi.com/compatible-mode/v1' },
      { key: 'TARS_CLIENT_QWEN_API_KEY', label: 'API key', help: 'Kept on this computer.', secret: true, saved: '_qwenKeyConfigured', remove: 'TARS_CLIENT_QWEN_CLEAR_KEY' },
    ],
    app: [
      { key: 'editorCommand', label: 'My editor', placeholder: 'code --goto {file}:{line}', help: 'The command that “Open in my editor” runs. Leave it empty to use the default text editor.' },
      { key: 'rootPath', label: 'TARS folder', help: 'Where the server on this computer keeps its settings (.env) and chats. Leave it empty to use the app’s own folder.' },
    ],
    search: [
      { key: 'webSearch.provider', label: 'Provider', placeholder: 'searxng', help: 'Leave it empty for a hosted search service.' },
      { key: 'webSearch.endpoint', label: 'Address', placeholder: 'https://search.example.com/?q={q}' },
      { key: 'webSearch.apiKey', label: 'API key', secret: true },
    ],
    browser: [
      { key: 'oauthBrowserApp', label: 'Browser', placeholder: 'Default browser', help: 'Such as Google Chrome.' },
      { key: 'oauthChromeProfileDirectory', label: 'Chrome profile', placeholder: 'Profile 2' },
    ],
  };

  for (const box of document.querySelectorAll('[data-fields]')) {
    for (const { key, label, help, placeholder, secret, saved, remove } of FIELDS[box.dataset.fields]) {
      const input = make('input', { name: key, type: secret ? 'password' : 'text', placeholder: placeholder ?? '', autocomplete: 'off', spellcheck: false });
      if (saved) Object.assign(input.dataset, { saved, placeholder: placeholder ?? '' });
      const field = make('label', { className: 'field' }, make('span', { textContent: label }), input);
      if (help) field.append(make('small', { textContent: help }));
      if (remove) field.append(make('span', { className: 'remove', hidden: true }, make('input', { type: 'checkbox', name: remove }), 'Remove the saved key'));
      box.append(field);
    }
  }

  const values = form => Object.fromEntries([...form.elements].filter(field => field.name)
    .map(field => [field.name, field.type === 'checkbox' ? (field.checked ? 'true' : '') : field.value]));

  function saving(form, text) {
    form.querySelector('footer button').disabled = true;
    say(form, text);
  }

  function say(form, text, problem = false) {
    Object.assign(form.querySelector('footer span'), { textContent: text, className: problem ? 'problem' : '' });
  }

  function saved(form, problem) {
    form.querySelector('footer button').disabled = false;
    say(form, problem || 'Saved', !!problem);
    if (!problem) setTimeout(() => { if (form.querySelector('footer span').textContent === 'Saved') say(form, ''); }, 2500);
  }

  /** What the server did not send. The page asks again when the server is back. */
  let failed = false;
  /** The next answer comes because the server is back, so what was typed meanwhile stays. */
  let keepTyped = false;
  let rulesFailed = false;
  let filled = {};

  function load() {
    // Until the rules arrive, saving would replace them.
    $('rulesText').disabled = $('rules').querySelector('button').disabled = true;
    for (const type of ['openSettings', 'loadUserRules', 'loadAllowedFolders', 'mcp.load']) api.postMessage({ type });
  }

  function fill(form, settings) {
    for (const field of form.elements) {
      if (!field.name) continue;
      if (field.type === 'checkbox') field.checked = false;
      else if (field.dataset.saved) {
        const exists = !!settings[field.dataset.saved];
        field.value = '';
        field.placeholder = exists ? 'Saved. Type to replace it.' : field.dataset.placeholder;
        field.closest('.field').querySelector('.remove').hidden = !exists;
      } else field.value = settings[field.name] ?? '';
    }
  }

  let appSettings = {};

  // Submitting

  $('tars').addEventListener('submit', event => {
    event.preventDefault();
    const { TARS_CLIENT_QWEN_API_KEY: key, TARS_CLIENT_QWEN_API_BASE: address } = $('tars').elements;
    if (key.value && !address.value) address.value = address.placeholder;
    saving($('tars'), 'Saving…');
    api.postMessage({ type: 'saveSettings', settings: values($('tars')) });
  });
  $('rules').addEventListener('submit', event => {
    event.preventDefault();
    saving($('rules'), 'Saving…');
    api.postMessage({ type: 'saveUserRules', text: $('rulesText').value });
  });
  $('app').addEventListener('submit', event => {
    event.preventDefault();
    saving($('app'), 'Saving…');
    // Only what was changed here, so that edits made in settings.json stay.
    const changed = Object.entries(values($('app'))).filter(([name, value]) => value !== (appSettings[name] ?? ''));
    api.postMessage({ type: 'app.save', settings: Object.fromEntries(changed) });
  });
  for (const button of document.querySelectorAll('[data-send]')) {
    button.addEventListener('click', () => api.postMessage({ type: button.dataset.send }));
  }

  // MCP servers

  const STATES = {
    connecting: 'Connecting…', 'sign-in': 'Sign in to use it', blocked: 'Not allowed to run. Connect to allow it', failed: 'Could not connect', unused: 'Connects when TARS first needs it',
  };

  function serverRow({ name, id, target, state, signedIn, tools, problem, cancellable, signsIn }) {
    const status = state === 'failed' && problem ? `Could not connect: ${problem}` : tools === undefined ? STATES[state] : `Ready with ${tools} ${tools === 1 ? 'tool' : 'tools'}`;
    const row = make('div', { className: `server ${tools === undefined ? state : 'connected'}` }, make('div', {},
      make('b', { textContent: name }), make('small', { textContent: [status, target].filter(Boolean).join(' · '), title: target })));
    const send = (type, label) => {
      const button = make('button', { textContent: label, ariaLabel: `${label} ${name}` });
      button.addEventListener('click', () => {
        $('mcpProblem').hidden = true;
        api.postMessage({ type, name, id });
        if (type === 'mcp.connect') wait(row, name, signsIn);
      });
      row.append(button);
    };
    if (cancellable) {
      wait(row, name, true);
      return row;
    }
    // A connection can stop working without closing, so a connected server can be connected again.
    if (tools !== undefined) send('mcp.connect', 'Reconnect');
    else if (state !== 'connecting') send('mcp.connect', state === 'sign-in' ? 'Sign in' : 'Connect');
    if (signedIn) send('mcp.signOut', 'Sign out');
    return row;
  }

  function wait(row, name, signsIn) {
    for (const button of row.querySelectorAll('button')) button.remove();
    if (!signsIn) {
      row.querySelector('small').textContent = STATES.connecting;
      return;
    }
    row.querySelector('small').textContent = 'Connecting. If a sign-in page opens, finish there.';
    const cancel = make('button', { textContent: 'Cancel', ariaLabel: `Cancel ${name}` });
    cancel.addEventListener('click', () => api.postMessage({ type: 'mcp.cancel' }));
    row.append(cancel);
  }

  function showServers({ servers, repository, usable }) {
    const list = servers.some(server => server.name === 'Slack') ? servers : [...servers, { name: 'Slack', target: 'Read public channels', state: 'none', signsIn: true }];
    $('mcpNote').textContent = [
      repository ? `${repository} sets its servers in .tars/mcp.json. You can also ask TARS to add one.` : 'Choose a repository to see its servers.',
      ...usable ? [] : ['TARS can use them only with the server that this app starts, or with an access key.'],
    ].join(' ');
    $('servers').replaceChildren(...list.map(server => {
      const row = serverRow(server);
      if (server.state === 'none') row.querySelector('small').textContent = server.target;
      return row;
    }));
  }

  function showFolders({ folders, error }) {
    Object.assign($('foldersProblem'), { textContent: error ?? '', hidden: !error });
    if (!folders) return;
    $('allowedFolders').replaceChildren(...folders.length ? folders.map(folder => {
      const remove = make('button', { textContent: 'Remove', ariaLabel: `Remove ${folder}` });
      remove.addEventListener('click', () => api.postMessage({ type: 'removeAllowedFolder', folder }));
      return make('div', { className: 'server folder' }, make('div', {}, make('b', { textContent: folder.split(/[\\/]/).pop() }), make('small', { textContent: folder, title: folder })), remove);
    }) : [make('small', { textContent: 'You have not allowed any folder.' })]);
  }

  window.addEventListener('message', ({ data }) => {
    if (data?.type === 'settingsData') {
      const typed = Object.entries(values($('tars'))).filter(([name, value]) => keepTyped && value !== (filled[name] ?? ''));
      fill($('tars'), data.settings);
      filled = values($('tars'));
      for (const [name, value] of typed) {
        const field = $('tars').elements[name];
        if (field.type === 'checkbox') field.checked = !!value;
        else field.value = value;
      }
      keepTyped = false;
      failed = !!data.settings._settingsError;
      Object.assign($('tarsProblem'), { textContent: data.settings._settingsError ?? '', hidden: !data.settings._settingsError });
    } else if (data?.type === 'settingsSaved') {
      saved($('tars'), data.error);
      if (!data.error) keepTyped = false;
      // The rules reload only with another server, because unsaved ones may be in the box.
      if (!data.error) for (const type of ['openSettings', 'mcp.load']) api.postMessage({ type });
    } else if (data?.type === 'backendChanged') load();
    else if (data?.type === 'backendOnline') {
      if (failed) {
        keepTyped = true;
        api.postMessage({ type: 'openSettings' });
      }
      if (rulesFailed) api.postMessage({ type: 'loadUserRules' });
      api.postMessage({ type: 'loadAllowedFolders' });
    }
    else if (data?.type === 'allowedFoldersData') showFolders(data);
    else if (data?.type === 'userRulesData') {
      // Saving rules that did not load would replace the real ones.
      $('rulesText').value = data.error ? '' : data.text;
      $('rulesText').disabled = $('rules').querySelector('button').disabled = !!data.error;
      say($('rules'), data.error ?? '', !!data.error);
      rulesFailed = !!data.error;
    } else if (data?.type === 'userRulesSaved') saved($('rules'), data.ok ? '' : 'TARS could not save your rules.');
    else if (data?.type === 'appSettings') {
      appSettings = data.settings;
      fill($('app'), data.settings);
      $('version').textContent = data.version;
    } else if (data?.type === 'appSaved') saved($('app'));
    else if (data?.type === 'mcpServers') showServers(data);
    else if (data?.type === 'mcpProblem') Object.assign($('mcpProblem'), { textContent: data.text, hidden: false });
  });
  api.postMessage({ type: 'app.load' });
  load();
})();
