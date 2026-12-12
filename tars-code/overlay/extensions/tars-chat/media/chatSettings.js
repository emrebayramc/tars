function flashRulesToast(id, text) {
  var t = document.getElementById(id);
  if (!t) return;
  t.textContent = text;
  t.classList.add('show');
  setTimeout(function() { t.classList.remove('show'); }, 2500);
}

var SETTINGS_SCHEMA = [
  {
    section: 'TARS Connection',
    fields: [
      { key: 'TARS_CLIENT_SERVER_URL', label: 'Server URL', placeholder: 'https://tars-backend.example.com or http://127.0.0.1:8787' },
      { key: 'TARS_CLIENT_API_KEY', label: 'API Key', secret: true, saved: '_apiKeyConfigured', clearKey: 'TARS_CLIENT_CLEAR_API_KEY', placeholder: 'Your TARS API key' }
    ]
  },
  {
    section: 'QwenCloud (this IDE)',
    fields: [
      { key: 'TARS_CLIENT_QWEN_API_BASE', label: 'Base URL', placeholder: 'https://token-plan.maas.qwencloudapi.com/compatible-mode/v1' },
      { key: 'TARS_CLIENT_QWEN_API_KEY', label: 'API Key', secret: true, saved: '_qwenKeyConfigured', clearKey: 'TARS_CLIENT_QWEN_CLEAR_KEY', placeholder: 'Your QwenCloud API key' }
    ]
  },
  {
    section: 'Azure OpenAI',
    fields: [
      { key: 'AZURE_OPENAI_ENDPOINT', label: 'Endpoint', placeholder: 'https://your-resource.openai.azure.com/' },
      { key: 'AZURE_OPENAI_API_KEY', label: 'API Key', secret: true, placeholder: 'Your Azure API key' },
      { key: 'AZURE_OPENAI_API_VERSION', label: 'API Version', placeholder: '2025-04-01-preview' }
    ]
  },
  {
    section: 'Models',
    fields: [
      { key: 'TARS_AGENTIC_MODEL', label: 'Default Model (required)', placeholder: 'azure/<deployment> or openai/<model>' },
      { key: 'TARS_ORCHESTRATOR_MODEL', label: 'Subagents', placeholder: 'defaults to Default Model' },
      { key: 'TARS_CODING_MODEL', label: 'Coding Agent', placeholder: 'defaults to Default Model' },
      { key: 'TARS_MEMORY_MODEL', label: 'Memory', placeholder: 'azure/<deployment> or openai/<model>' }
    ]
  },
  {
    section: 'Timeouts',
    fields: [
      { key: 'TARS_TURN_TIMEOUT', label: 'Chat Turn (seconds)', placeholder: '300' }
    ]
  }
];

function toggleSettings() {
  settingsOpen = !settingsOpen;
  if (settingsOpen) {
    log.classList.add('hidden');
    settingsPanel.classList.add('visible');
    vsc.postMessage({ type: 'openSettings' });
  } else {
    settingsPanel.classList.remove('visible');
    log.classList.remove('hidden');
  }
}

function renderSettings(data) {
  settingsPanel.innerHTML = '';

  var header = document.createElement('div');
  header.className = 'settings-header';
  var h2 = document.createElement('h2');
  h2.textContent = 'Settings';
  var closeBtn = document.createElement('button');
  closeBtn.className = 'settings-close';
  closeBtn.textContent = '\u00d7';
  closeBtn.addEventListener('click', toggleSettings);
  header.appendChild(h2);
  header.appendChild(closeBtn);
  settingsPanel.appendChild(header);

  if (data._settingsError) {
    var err = document.createElement('div');
    err.className = 'settings-error';
    err.textContent = data._settingsError;
    settingsPanel.appendChild(err);
  }

  var inputs = {};
  var clearChecks = [];

  for (var si = 0; si < SETTINGS_SCHEMA.length; si++) {
    var group = SETTINGS_SCHEMA[si];
    var section = document.createElement('div');
    section.className = 'settings-section';
    var h3 = document.createElement('h3');
    h3.textContent = group.section;
    section.appendChild(h3);

    for (var fi = 0; fi < group.fields.length; fi++) {
      var f = group.fields[fi];
      var field = document.createElement('div');
      field.className = 'settings-field';

      var lbl = document.createElement('label');
      lbl.textContent = f.label;
      field.appendChild(lbl);

      if (f.secret) {
        var wrap = document.createElement('div');
        wrap.className = 'pw-wrap';
        var secretInput = document.createElement('input');
        secretInput.type = 'password';
        secretInput.value = f.saved ? '' : (data[f.key] || '');
        secretInput.placeholder = f.saved && data[f.saved]
          ? 'Key saved (leave blank to keep)' : (f.placeholder || '');
        secretInput.dataset.key = f.key;
        inputs[f.key] = secretInput;
        var tog = document.createElement('button');
        tog.className = 'pw-toggle';
        tog.textContent = 'show';
        tog.type = 'button';
        (function(si2, tog2) {
          tog2.addEventListener('click', function() {
            if (si2.type === 'password') { si2.type = 'text'; tog2.textContent = 'hide'; }
            else { si2.type = 'password'; tog2.textContent = 'show'; }
          });
        })(secretInput, tog);
        wrap.appendChild(secretInput);
        wrap.appendChild(tog);
        field.appendChild(wrap);
      } else {
        var input = document.createElement('input');
        input.type = 'text';
        input.value = data[f.key] || '';
        input.placeholder = f.placeholder || '';
        input.dataset.key = f.key;
        inputs[f.key] = input;
        field.appendChild(input);
      }

      section.appendChild(field);
      if (f.clearKey) {
        var clearCheck = document.createElement('input');
        clearCheck.type = 'checkbox';
        clearCheck.dataset.key = f.clearKey;
        clearChecks.push(clearCheck);
        var clearLabel = document.createElement('label');
        clearLabel.appendChild(clearCheck);
        clearLabel.appendChild(document.createTextNode(' Remove saved key'));
        section.appendChild(clearLabel);
      }
    }
    settingsPanel.appendChild(section);
  }

  var actions = document.createElement('div');
  actions.className = 'settings-actions';
  var saveBtn = document.createElement('button');
  saveBtn.id = 'settingsSave';
  saveBtn.textContent = 'Save';
  saveBtn.addEventListener('click', function() {
    var vals = {};
    for (var k in inputs) {
      vals[k] = inputs[k].value;
    }
    for (var ci = 0; ci < clearChecks.length; ci++) {
      vals[clearChecks[ci].dataset.key] = clearChecks[ci].checked ? 'true' : '';
    }
    saveBtn.disabled = true;
    saveBtn.textContent = 'Saving\u2026';
    vsc.postMessage({ type: 'saveSettings', settings: vals });
  });
  actions.appendChild(saveBtn);

  var toast = document.createElement('span');
  toast.id = 'settingsToast';
  toast.className = 'settings-toast';
  actions.appendChild(toast);

  settingsPanel.appendChild(actions);

  settingsPanel.appendChild(buildUserRulesSection());

  vsc.postMessage({ type: 'loadUserRules' });
}

function buildUserRulesSection() {
  var section = document.createElement('div');
  section.className = 'settings-section';

  var h3 = document.createElement('h3');
  h3.textContent = 'User Rules (global)';
  section.appendChild(h3);

  var help = document.createElement('p');
  help.className = 'rules-help';
  help.textContent =
    'Free-form preferences inlined into every turn. The backend stores the canonical copy. After a successful save, TARS also writes ~/.tars/user_rules.md on this machine so you can open or sync it locally.';
  section.appendChild(help);

  var ta = document.createElement('textarea');
  ta.id = 'userRulesText';
  ta.className = 'rules-textarea';
  ta.placeholder = '- Imports always at top of files.\n- Never use fallbacks.\n- Modularity first.';
  section.appendChild(ta);

  var row = document.createElement('div');
  row.className = 'rules-row';

  var saveBtn = document.createElement('button');
  saveBtn.id = 'userRulesSave';
  saveBtn.className = 'rules-btn primary';
  saveBtn.textContent = 'Save user rules';
  saveBtn.addEventListener('click', function() {
    var text = (document.getElementById('userRulesText') || {}).value || '';
    saveBtn.disabled = true;
    saveBtn.textContent = 'Saving\u2026';
    vsc.postMessage({ type: 'saveUserRules', text: text });
  });
  row.appendChild(saveBtn);

  var toast = document.createElement('span');
  toast.id = 'userRulesToast';
  toast.className = 'rules-toast';
  row.appendChild(toast);

  section.appendChild(row);
  return section;
}

settingsBtn.addEventListener('click', toggleSettings);
