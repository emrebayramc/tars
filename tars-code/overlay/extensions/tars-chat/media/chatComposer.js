function doSend() {
  var text = inp.value.trim();
  var files = pendingFiles.slice();
  var references = pendingReferences.slice();
  if (busy && !text && !files.length && !references.length) return requestCancel();
  if (!text && !files.length && !references.length) return;
  if (busy) {
    if (activeTabId && files.every(function(file) { return file.mime.startsWith('image/'); })
        && window.TARS_TURN_INJECTION && window.TARS_TURN_INJECTION.submit(text, files, references)) {
      return;
    }
    queueMessage(text, files, references);
    inp.value = '';
    inp.style.height = '';
    pendingFiles = [];
    pendingReferences = [];
    renderThumbs();
    renderReferences();
    updateSendButton();
    return;
  }
  inp.value = '';
  inp.style.height = '';
  pendingFiles = [];
  renderThumbs();
  sendMessage(text, files);
}

snd.addEventListener('click', doSend);
document.getElementById('queueForLater').addEventListener('click', function() {
  if (window.TARS_TURN_INJECTION && window.TARS_TURN_INJECTION.queueBlocked()) return;
  var text = inp.value.trim();
  if (!text && !pendingFiles.length && !pendingReferences.length) return;
  queueMessage(text, pendingFiles.slice(), pendingReferences.slice());
  inp.value = '';
  inp.style.height = '';
  pendingFiles = [];
  pendingReferences = [];
  renderThumbs();
  renderReferences();
  updateSendButton();
});

/**
 * VS Code/Electron often delivers Cmd/Ctrl+Z (and redo chords) to the workbench before the
 * webview textarea sees them. Mirror the Cmd+A fix: capture, stop propagation, and run the
 * native editing command while the chat input is focused.
 */
function handleChatInputEditingShortcuts(e) {
  if (document.activeElement !== inp) return false;
  if (!(e.metaKey || e.ctrlKey)) return false;
  var k = e.key;
  if (k === 'z' || k === 'Z') {
    e.preventDefault();
    e.stopPropagation();
    if (e.shiftKey) {
      document.execCommand('redo');
    } else {
      document.execCommand('undo');
    }
    return true;
  }
  if ((k === 'y' || k === 'Y') && e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    e.stopPropagation();
    document.execCommand('redo');
    return true;
  }
  if (k === 'x' || k === 'X') {
    e.preventDefault();
    e.stopPropagation();
    document.execCommand('cut');
    return true;
  }
  return false;
}

document.addEventListener('keydown', function(e) {
  if (handleChatInputEditingShortcuts(e)) return;
  if (!(e.metaKey || e.ctrlKey)) return;
  var k = e.key;
  if (k === 'a' || k === 'A') {
    if (document.activeElement === inp) {
      e.preventDefault();
      inp.select();
      return;
    }
    if (log) {
      e.preventDefault();
      e.stopPropagation();
      var sel = window.getSelection();
      var range = document.createRange();
      range.selectNodeContents(log);
      sel.removeAllRanges();
      sel.addRange(range);
    }
    return;
  }
  if (k === 'c' || k === 'C') {
    var sel2 = window.getSelection();
    var text = sel2 ? sel2.toString() : '';
    if (text && log && sel2.anchorNode && log.contains(sel2.anchorNode)) {
      e.preventDefault();
      e.stopPropagation();
      vsc.postMessage({ type: 'copyText', text: text });
    }
  }
}, true);

if (log) {
  log.addEventListener('mousedown', function() {
    log.focus();
  });
}

inp.addEventListener('keydown', function(e) {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); doSend(); }
});
var charCounter = document.createElement('span');
charCounter.className = 'char-counter';
charCounter.style.display = 'none';
inp.parentNode.insertBefore(charCounter, inp.nextSibling);

function updateCharCounter() {
  var len = inp.value.length;
  if (len > MESSAGE_CHAR_LIMIT * 0.75) {
    charCounter.style.display = '';
    charCounter.textContent = len + ' / ' + MESSAGE_CHAR_LIMIT;
    charCounter.classList.toggle('over-limit', len > MESSAGE_CHAR_LIMIT);
  } else {
    charCounter.style.display = 'none';
  }
}

inp.addEventListener('input', function() {
  if (inp.value.length > MESSAGE_CHAR_LIMIT) {
    inp.value = inp.value.slice(0, MESSAGE_CHAR_LIMIT);
  }
  inp.style.height = '';
  inp.style.height = Math.min(inp.scrollHeight, MESSAGE_INPUT_MAX_HEIGHT) + 'px';
  updateCharCounter();
  updateSendButton();
});
inp.addEventListener('paste', async function(e) {
  const items = e.clipboardData && e.clipboardData.items;
  if (!items) return;
  var files = Array.from(items).filter(function(i) { return i.kind === 'file'; })
    .map(function(i) { return i.getAsFile(); }).filter(isSupportedAttachment);
  if (files.length > 0) {
    e.preventDefault();
    await addFiles(files);
    return;
  }
  var pastedText = e.clipboardData.getData('text/plain');
  if (!pastedText || pastedText.trim().length === 0) return;
  e.preventDefault();
  vsc.postMessage({ type: 'checkPasteContext', text: pastedText });
  var ctx = await new Promise(function(resolve) {
    pasteResolve = resolve;
    setTimeout(function() { if (pasteResolve === resolve) { pasteResolve = null; resolve(null); } }, 500);
  });
  if (ctx) {
    pendingReferences.push(ctx);
    renderReferences();
  } else {
    var start = inp.selectionStart;
    var end = inp.selectionEnd;
    var remaining = MESSAGE_CHAR_LIMIT - (inp.value.length - (end - start));
    var clipped = remaining > 0 ? pastedText.slice(0, remaining) : '';
    inp.value = inp.value.slice(0, start) + clipped + inp.value.slice(end);
    inp.selectionStart = inp.selectionEnd = start + clipped.length;
    inp.dispatchEvent(new Event('input'));
  }
});
document.getElementById('attach').addEventListener('click', function() { fileInput.click(); });
fileInput.addEventListener('change', async function() { await addFiles(fileInput.files); fileInput.value = ''; });
document.getElementById('bar').addEventListener('dragover', function(e) {
  if (e.dataTransfer.types.includes('Files')) e.preventDefault();
});
document.getElementById('bar').addEventListener('drop', async function(e) {
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  await addFiles(Array.from(e.dataTransfer.files));
});
document.getElementById('btnStart').addEventListener('click', function() {
  vsc.postMessage({ type: 'startBackend' });
  banner.style.display = 'none';
  addMsg('progress-block', 'Starting backend\u2026');
});
document.getElementById('btnRetry').addEventListener('click', function() {
  vsc.postMessage({ type: 'checkHealth' });
});
