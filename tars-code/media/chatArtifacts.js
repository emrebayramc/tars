(function() {
  var records = new Map();
  var nextRequestId = 0;
  var scheduled = false;
  var parseResourceReference = window.TARS_CHAT_RESOURCE_SYNTAX.parseResourceReference;

  function escapeAttribute(value) {
    return String(value || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;')
      .replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function decodeEntities(value) {
    var decoder = document.createElement('textarea');
    decoder.innerHTML = String(value || '').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return decoder.value;
  }

  function reference(href) {
    try {
      return parseResourceReference(href);
    } catch (_) {
      return { kind: 'unsupported' };
    }
  }

  function isImageReference(resource) {
    return (resource.kind === 'local' || resource.kind === 'file') &&
      /\.(png|jpe?g|webp|gif)$/i.test(resource.path || decodeURIComponent(new URL(resource.href).pathname));
  }

  function imagePlaceholder(href, alt) {
    return '<span class="chat-image" data-tars-image="' + escapeAttribute(href) +
      '" data-image-alt="' + escapeAttribute(alt) + '">' +
      '<span class="chat-image-status">Loading image...</span></span>';
  }

  if (typeof marked !== 'undefined' && typeof marked.use === 'function') {
    marked.use({
      renderer: {
        html: function(token) {
          return escapeAttribute(token.text);
        },
        link: function(token) {
          var href = decodeEntities(token.href);
          var resource = reference(href);
          if (resource.kind === 'anchor') return false;
          var text = this.parser.parseInline(token.tokens);
          if (resource.kind === 'unsupported') return text;
          var preview = isImageReference(resource);
          return '<a href="#" data-tars-resource="' + escapeAttribute(href) + '"' +
            (preview ? ' data-tars-image-link="true"' : '') +
            (token.title ? ' title="' + escapeAttribute(token.title) + '"' : '') + '>' + text + '</a>';
        },
        image: function(token) {
          var href = decodeEntities(token.href);
          var resource = reference(href);
          if (resource.kind === 'local' || resource.kind === 'file') return imagePlaceholder(href, decodeEntities(token.text));
          if (resource.kind === 'external' && /^https?:\/\//i.test(href)) {
            // A live remote <img> would fetch on render and leak data in the URL.
            var label = decodeEntities(token.text) || href;
            return '<a href="#" data-tars-resource="' + escapeAttribute(href) + '" title="' +
              escapeAttribute(href) + '">' + escapeAttribute(label) + '</a>';
          }
          if (/^data:image\/(?:png|jpeg|gif|webp|svg\+xml);/i.test(href)) {
            return '<img class="chat-remote-image" src="' + escapeAttribute(href) +
              '" alt="' + escapeAttribute(decodeEntities(token.text)) + '">';
          }
          return escapeAttribute(token.text);
        }
      }
    });
  }

  function recordKey(sessionId, href) {
    return JSON.stringify([sessionId, href]);
  }

  function displayImage(element, record) {
    if (element.dataset.imageRequestId === record.requestId &&
        element.dataset.imageStatus === record.status) return;
    var previousStatus = element.dataset.imageStatus;
    var enclosingLink = element.closest('a');
    var controlsId = element.dataset.imageControlsId;
    if (controlsId) {
      var oldControls = document.getElementById(controlsId);
      if (oldControls) oldControls.remove();
    }
    element.dataset.imageRequestId = record.requestId;
    element.dataset.imageStatus = record.status;
    if (record.status === 'pending') {
      if (previousStatus !== 'ready') element.textContent = 'Loading image...';
      return;
    }
    element.replaceChildren();
    if (record.error) {
      var error = document.createElement('span');
      error.className = record.needsApproval ? 'chat-image-status' : 'chat-image-error';
      error.textContent = record.needsApproval ? 'External image' : 'Image unavailable: ' + record.error;
      element.appendChild(error);
      var controls = element;
      if (enclosingLink) {
        controls = document.createElement('span');
        controls.id = controlsId || 'image-controls-' + (++nextRequestId);
        element.dataset.imageControlsId = controls.id;
        enclosingLink.after(controls);
      }
      var retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'chat-image-retry';
      retry.dataset.retryImage = record.href;
      retry.dataset.approveImage = String(record.needsApproval === true);
      retry.title = record.needsApproval ? 'Allow this image preview' : 'Retry image preview';
      retry.setAttribute('aria-label', retry.title);
      retry.textContent = record.needsApproval ? '\u25b7' : '\u21bb';
      controls.appendChild(retry);
    }
    var link = enclosingLink ? document.createElement('span') : document.createElement('a');
    if (!enclosingLink) {
      link.href = '#';
      link.dataset.tarsResource = record.href;
      link.title = 'Open ' + record.href;
    }
    if (record.error) {
      if (!enclosingLink) link.textContent = 'Open file';
    } else {
      var image = document.createElement('img');
      image.alt = element.dataset.imageAlt || 'Image';
      image.src = record.dataUrl;
      link.appendChild(image);
    }
    element.appendChild(link);
    scrollToBottom();
  }

  function requestImage(href, approve) {
    var record = { href: href, sessionId: activeTabId, requestId: 'image-' + (++nextRequestId), status: 'pending' };
    records.set(recordKey(activeTabId, href), record);
    tarsApi.postMessage({
      type: approve ? 'approveChatImage' : 'resolveChatImage',
      sessionId: activeTabId, href: href, requestId: record.requestId,
    });
    return record;
  }

  function hydrate() {
    scheduled = false;
    if (!activeTabId) return;
    records.forEach(function(record, key) {
      if (record.sessionId !== activeTabId) records.delete(key);
    });
    // Preserve ordinary link text, adding a preview after its containing paragraph.
    log.querySelectorAll('a[data-tars-image-link]').forEach(function(link) {
      if (link.querySelector('img, [data-tars-image]')) return;
      var href = link.dataset.tarsResource;
      var block = link.closest('p, li') || link.parentElement;
      var exists = Array.from(block.querySelectorAll('[data-tars-image]')).some(function(image) {
        return image.dataset.tarsImage === href;
      });
      if (!exists) {
        var preview = document.createElement('span');
        preview.className = 'chat-image';
        preview.dataset.tarsImage = href;
        preview.dataset.imageAlt = link.textContent;
        preview.textContent = 'Loading image...';
        block.appendChild(preview);
      }
    });
    log.querySelectorAll('[data-tars-image]').forEach(function(element) {
      var href = element.dataset.tarsImage;
      var key = recordKey(activeTabId, href);
      element.dataset.imageSession = activeTabId;
      var record = records.get(key);
      if (!record) {
        record = requestImage(href, false);
      }
      displayImage(element, record);
    });
  }

  function scheduleHydration() {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(hydrate);
  }

  // Delegation survives cached DOM restoration and streaming replacement.
  log.addEventListener('click', function(event) {
    var retry = event.target.closest('[data-retry-image]');
    if (retry) {
      requestImage(retry.dataset.retryImage, retry.dataset.approveImage === 'true');
      scheduleHydration();
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    var link = event.target.closest('[data-tars-resource]');
    if (!link) return;
    event.preventDefault();
    event.stopPropagation();
    tarsApi.postMessage({
      type: 'openChatResource', sessionId: activeTabId, href: link.dataset.tarsResource,
      literal: link.dataset.tarsLiteral === 'true',
    });
  });
  log.addEventListener('keydown', function(event) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    var link = event.target.closest('code[data-tars-resource]');
    if (link) {
      event.preventDefault();
      link.click();
    }
  });
  log.addEventListener('load', function(event) {
    if (event.target.tagName === 'IMG') scrollToBottom();
  }, true);
  log.addEventListener('error', function(event) {
    var element = event.target.closest('[data-tars-image]');
    if (!element || event.target.tagName !== 'IMG') return;
    var record = records.get(recordKey(element.dataset.imageSession, element.dataset.tarsImage));
    if (record) {
      record.status = 'error';
      record.error = 'The file could not be decoded as an image';
      delete record.dataUrl;
      displayImage(element, record);
    }
  }, true);

  window.addEventListener('message', function(event) {
    var message = event.data || {};
    if (message.type === 'chatImageResolved') {
      var record = Array.from(records.values()).find(function(item) {
        return item.requestId === message.requestId && item.sessionId === message.sessionId;
      });
      if (!record) return;
      record.status = message.error ? 'error' : 'ready';
      record.error = message.error;
      record.needsApproval = message.needsApproval === true;
      record.dataUrl = message.dataUrl;
      scheduleHydration();
    } else if (message.type === 'chatResult' || (message.type === 'loadSession' && message.loading !== true)) {
      // A later turn can overwrite a previously displayed output file.
      records.forEach(function(record, key) {
        if (record.sessionId === message.sessionId) records.delete(key);
      });
      scheduleHydration();
    } else if (message.type === 'sessionDeleted') {
      records.forEach(function(record, key) {
        if (record.sessionId === message.sessionId) records.delete(key);
      });
    }
  });
  new MutationObserver(scheduleHydration).observe(log, { childList: true, subtree: true });
  scheduleHydration();
})();
