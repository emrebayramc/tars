(function() {
  const api = acquireTarsApi();
  const $ = id => document.getElementById(id);
  const make = (tag, properties = {}, ...children) => {
    const element = Object.assign(document.createElement(tag), properties);
    element.append(...children);
    return element;
  };
  const STEPS = ['provider', 'account', 'model', 'project'];

  // `clear` empties settings that would send the key to another address.
  const PROVIDERS = {
    openai: {
      title: 'Your OpenAI key', clear: ['OPENAI_BASE_URL'],
      fields: [{ key: 'OPENAI_API_KEY', label: 'API key', secret: true, help: 'Create one at platform.openai.com, under API keys.' }],
    },
    anthropic: {
      title: 'Your Anthropic key', clear: ['ANTHROPIC_BASE_URL'],
      fields: [{ key: 'ANTHROPIC_API_KEY', label: 'API key', secret: true, help: 'Create one at platform.claude.com, under API keys.' }],
    },
    azure: {
      title: 'Your Azure OpenAI resource', clear: [],
      fields: [
        { key: 'AZURE_OPENAI_ENDPOINT', label: 'Endpoint', placeholder: 'https://your-resource.openai.azure.com/' },
        { key: 'AZURE_OPENAI_API_KEY', label: 'API key', secret: true },
        { key: 'AZURE_OPENAI_API_VERSION', label: 'API version', value: '2025-04-01-preview' },
      ],
    },
    local: {
      title: 'Your local model server', clear: [],
      fields: [{ key: 'TARS_LOCAL_BASE_URL', label: 'Address', value: 'http://localhost:11434/v1', help: 'This is Ollama’s address. LM Studio uses http://localhost:1234/v1.' }],
    },
  };

  let provider = 'openai';
  let models = [];

  function show(step) {
    for (const name of STEPS) $(name).hidden = name !== step;
    $('progress').textContent = `Step ${STEPS.indexOf(step) + 1} of ${STEPS.length}`;
    $(step).querySelector('input:not([type=radio])')?.focus();
  }
  const current = () => $(STEPS.find(name => !$(name).hidden));

  function busy(text) {
    const form = current();
    for (const button of form.querySelectorAll('button')) button.disabled = !!text;
    form.querySelector('footer span').textContent = text;
    if (text) form.querySelector('.problem').hidden = true;
  }

  function fail(text) {
    Object.assign(current().querySelector('.problem'), { textContent: text, hidden: false });
  }

  function explain({ status, error }) {
    if (status === 401 || status === 403) return 'The provider refused this key. Check that you copied all of it.';
    if (status === 404) return provider === 'azure' ? 'Azure found no deployment with this name in your resource.' : 'The provider does not offer this model to your account.';
    return error;
  }

  function settings() {
    const { clear, fields } = PROVIDERS[provider];
    return Object.fromEntries([...clear.map(key => [key, '']), ...fields.map(({ key }) => [key, $('account').elements[key].value.trim()])]);
  }

  function ask(type, message, text) {
    busy(text);
    api.postMessage({ type, ...message });
  }

  function drawModels() {
    const query = $('modelName').value.trim().toLowerCase();
    const matches = models.includes($('modelName').value) ? models : models.filter(name => name.toLowerCase().includes(query));
    $('modelList').hidden = !models.length;
    $('modelList').replaceChildren(...matches.map(name => make('option', { value: name, textContent: name, selected: name === $('modelName').value })));
  }

  $('provider').addEventListener('submit', event => {
    event.preventDefault();
    const chosen = $('provider').elements.provider.value;
    const { title, fields } = PROVIDERS[chosen];
    if (chosen !== provider || !$('fields').childElementCount) {
      $('fields').replaceChildren(...fields.map(({ key, label, help, placeholder, value, secret }) => {
        const field = make('label', { className: 'field' }, make('span', { textContent: label }), make('input', {
          name: key, type: secret ? 'password' : 'text', placeholder: placeholder ?? '', value: value ?? '', required: true, autocomplete: 'off', spellcheck: false,
        }));
        if (help) field.append(make('small', { textContent: help }));
        return field;
      }));
      $('modelName').value = '';
    }
    provider = chosen;
    $('account').querySelector('h2').textContent = title;
    $('account').querySelector('p').hidden = provider === 'local';
    show('account');
  });
  $('account').addEventListener('submit', event => {
    event.preventDefault();
    ask('setup.models', { provider, settings: settings() }, 'Checking…');
  });
  $('model').addEventListener('submit', event => {
    event.preventDefault();
    const model = `${provider}/${$('modelName').value.trim()}`;
    ask('setup.save', { settings: { ...settings(), TARS_AGENTIC_MODEL: model } }, 'Testing the model and starting TARS…');
  });
  $('project').addEventListener('submit', event => {
    event.preventDefault();
    api.postMessage({ type: 'setup.finish' });
  });
  $('modelName').addEventListener('input', drawModels);
  $('modelList').addEventListener('change', () => { $('modelName').value = $('modelList').value; });
  $('modelList').addEventListener('dblclick', () => $('model').requestSubmit());
  for (const button of document.querySelectorAll('[data-back]')) button.addEventListener('click', () => show(button.dataset.back));
  for (const button of document.querySelectorAll('[data-send]')) {
    button.addEventListener('click', () => ask(button.dataset.send, {}, button.dataset.send === 'setup.existing' ? 'Starting TARS…' : ' '));
  }

  window.addEventListener('message', ({ data }) => {
    if (!data?.type?.startsWith('setup.')) return;
    busy('');
    if (data.cancelled) return;
    if (!data.ok) {
      fail(explain(data));
      return;
    }
    if (data.type === 'setup.models') {
      ({ models } = data);
      $('modelHelp').textContent = models.length ? 'Choose one from the list. TARS needs a model that can use tools.' : 'Enter the name of your deployment, as Azure shows it.';
      drawModels();
      show('model');
    } else if (data.type === 'setup.project') $('projectName').textContent = data.project ?? '';
    else show('project');
  });
  show('provider');
})();
