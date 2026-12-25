export const requestInspectorJsonTreeScript = String.raw`
(function() {
  window.createRequestJsonTree = function(container, onExpansionChange) {
    let generation = 0;
    let parsedRoot = null;
    let expanding = false;
    const branches = new WeakMap();
    const pageSize = 100;

    function element(tag, className, text) {
      const result = document.createElement(tag);
      result.className = className || '';
      if (text !== undefined) result.textContent = text;
      return result;
    }

    function parse(text) {
      return JSON.parse(text, function(_key, value, context) {
        if (value !== null && typeof value === 'object') {
          return {
            kind: Array.isArray(value) ? 'array' : 'object',
            entries: Object.keys(value).map(key => [key, value[key]]),
          };
        }
        if (typeof value === 'number' && (!context || typeof context.source !== 'string')) {
          throw new Error('This editor runtime cannot preserve JSON number literals. The exact payload is available in Raw.');
        }
        return {
          kind: value === null ? 'null' : typeof value,
          value: value,
          literal: context && typeof context.source === 'string' ? context.source : JSON.stringify(value),
        };
      });
    }

    function addLabel(row, key, arrayItem) {
      if (key === null) return;
      if (arrayItem) row.appendChild(element('span', 'json-index', '[' + key + '] '));
      else row.appendChild(element('span', 'json-key', JSON.stringify(key) + ': '));
    }

    function branch(summary, content, populate) {
      const details = element('details', 'json-branch');
      details.append(summary, content);
      const state = { populate: populate };
      branches.set(details, state);
      details.addEventListener('toggle', function() {
        if (details.open && container.contains(details)) state.populate(false);
      });
      return details;
    }

    function render(node, key, arrayItem, comma) {
      const suffix = comma ? ',' : '';
      const isContainer = node.kind === 'object' || node.kind === 'array';
      const stringStart = node.kind === 'string' ? node.value.trimStart()[0] : '';
      const expandableString = node.kind === 'string' && (
        node.value.length > 100 || node.value.includes('\n') || stringStart === '{' || stringStart === '['
      );
      if (!isContainer && !expandableString) {
        const row = element('div', 'json-row');
        addLabel(row, key, arrayItem);
        row.appendChild(element('span', 'json-' + node.kind, node.literal));
        if (suffix) row.appendChild(element('span', 'json-punctuation', suffix));
        return row;
      }

      const summary = element('summary', 'json-row');
      addLabel(summary, key, arrayItem);
      const children = element('div', 'json-children');
      if (isContainer) {
        const opening = node.kind === 'array' ? '[' : '{';
        const closing = node.kind === 'array' ? ']' : '}';
        summary.appendChild(element('span', 'json-punctuation', opening));
        const preview = element('span', 'json-preview', ' ' + node.entries.length + (node.kind === 'array' ? ' items ' : ' properties '));
        preview.appendChild(element('span', 'json-punctuation', closing + suffix));
        summary.appendChild(preview);
        const rows = element('div', 'json-items');
        const more = element('button', 'json-more');
        more.type = 'button';
        let count = 0;
        function populate(nextPage) {
          if (count && !nextPage) return;
          const stop = Math.min(node.entries.length, count + pageSize);
          const fragment = document.createDocumentFragment();
          for (; count < stop; count++) {
            const entry = node.entries[count];
            fragment.appendChild(render(entry[1], entry[0], node.kind === 'array', count < node.entries.length - 1));
          }
          rows.appendChild(fragment);
          more.hidden = count === node.entries.length;
          more.textContent = 'Show more (' + (node.entries.length - count) + ' remaining)';
        }
        more.addEventListener('click', function() { populate(true); });
        children.append(rows, more);
        const details = branch(summary, children, populate);
        details.appendChild(element('div', 'json-closing', closing + suffix));
        branches.get(details).hasMore = function() { return count < node.entries.length; };
        return details;
      }

      summary.appendChild(element('span', 'json-string json-string-preview',
        JSON.stringify(node.value.slice(0, 100)) + (node.value.length > 100 ? '...' : '')));
      summary.appendChild(element('span', 'json-type', ' string | ' + node.value.length + ' chars' + suffix));
      let populated = false;
      function populate() {
        if (populated) return;
        populated = true;
        let decoded = null;
        try {
          const candidate = parse(node.value);
          if (candidate.kind === 'object' || candidate.kind === 'array') decoded = candidate;
        } catch (error) {
          if (!(error instanceof SyntaxError)) {
            children.appendChild(element('div', 'json-error', String(error)));
          }
        }
        if (decoded) {
          children.appendChild(element('div', 'json-type', 'Decoded JSON (string value)'));
          const decodedTree = render(decoded, null, false, false);
          children.appendChild(decodedTree);
          openBranch(decodedTree);
          const original = element('details', 'json-original');
          original.appendChild(element('summary', 'json-row', 'String value'));
          original.appendChild(element('pre', 'json-text', node.value));
          children.appendChild(original);
        } else {
          children.appendChild(element('pre', 'json-text json-string', node.value));
        }
      }
      return branch(summary, children, populate);
    }

    function openBranch(details) {
      const state = branches.get(details);
      if (!state) return;
      state.populate(false);
      details.open = true;
    }

    function stopExpansion() {
      generation++;
      expanding = false;
      onExpansionChange(false);
    }

    function clear() {
      stopExpansion();
      parsedRoot = null;
      container.replaceChildren();
      container.scrollTop = 0;
    }

    function load(text) {
      clear();
      parsedRoot = parse(text);
      const root = render(parsedRoot, null, false, false);
      container.appendChild(root);
      openBranch(root);
    }

    function collapseAll() {
      stopExpansion();
      for (const details of container.querySelectorAll('details')) details.open = false;
      container.scrollTop = 0;
    }

    async function expandAll() {
      if (!parsedRoot || expanding) return;
      const currentGeneration = ++generation;
      expanding = true;
      onExpansionChange(true);
      const queue = Array.from(container.children);
      let index = 0;
      try {
        while (index < queue.length && currentGeneration === generation) {
          const stop = Math.min(index + 50, queue.length);
          for (; index < stop; index++) {
            const item = queue[index];
            const state = branches.get(item);
            if (state) {
              openBranch(item);
              if (state.hasMore && state.hasMore()) {
                state.populate(true);
                break;
              }
            }
            // Decoded strings retain their original text in a separate disclosure.
            if (item.classList.contains('json-original')) continue;
            for (const child of item.children) queue.push(child);
          }
          if (index < queue.length) await new Promise(resolve => requestAnimationFrame(resolve));
        }
      } finally {
        if (currentGeneration === generation) {
          expanding = false;
          onExpansionChange(false);
        }
      }
    }

    return { load: load, clear: clear, expandAll: expandAll, collapseAll: collapseAll, stopExpansion: stopExpansion };
  };
})();
`;
