(function(root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.TARS_CHAT_RESOURCE_SYNTAX = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function() {
  function positionSuffix(value) {
    var match = /#L([1-9]\d*)(?:C([1-9]\d*))?(?:-L?[1-9]\d*)?$/.exec(value) ||
      /:([1-9]\d*)(?::([1-9]\d*))?$/.exec(value);
    if (!match) return { path: value };
    var line = Number(match[1]);
    var column = match[2] ? Number(match[2]) : undefined;
    if (!Number.isSafeInteger(line) || (column && !Number.isSafeInteger(column))) {
      throw new Error('Invalid file position');
    }
    return { path: value.slice(0, match.index), line: line, column: column };
  }

  function decodePath(value) {
    // Literal percent signs are valid filenames; only defined URL escapes decode.
    return decodeURIComponent(value.replace(/%(?![0-9a-f]{2})/gi, '%25'));
  }

  function filePosition(pathname, hash) {
    var position = positionSuffix(pathname);
    var fragment = positionSuffix(hash || '');
    if (fragment.line && fragment.path === '') {
      position.line = fragment.line;
      position.column = fragment.column;
    }
    return position;
  }

  function parseResourceReference(input, literal) {
    if (typeof input !== 'string' || !input || input.indexOf('\0') !== -1) {
      throw new Error('Empty or invalid resource path');
    }
    var value = input;
    if (value.indexOf('//') === 0 || value.indexOf('\\\\') === 0) {
      throw new Error('Remote file hosts are not supported');
    }
    if (literal) return { kind: 'local', path: value };
    if (value.charAt(0) === '#') return { kind: 'anchor', href: value };
    var windowsPath = /^[a-z]:[\\/]/i.test(value);
    var schemeMatch = windowsPath ? null : /^([a-z][a-z\d+.-]*):/i.exec(value);
    var scheme = schemeMatch && schemeMatch[1].toLowerCase();
    if (scheme === 'http' || scheme === 'https' || scheme === 'mailto') {
      return { kind: 'external', href: new URL(value).href };
    }
    if (scheme === 'file') {
      var url = new URL(value);
      if (url.hostname && url.hostname !== 'localhost') throw new Error('Remote file hosts are not supported');
      if (decodeURIComponent(url.pathname).indexOf('\0') !== -1) throw new Error('Invalid resource path');
      var position = filePosition(url.pathname, url.hash);
      url.pathname = position.path;
      url.hash = '';
      url.search = '';
      return { kind: 'file', href: url.href, line: position.line, column: position.column };
    }
    var hashIndex = value.indexOf('#');
    var pathname = (hashIndex === -1 ? value : value.slice(0, hashIndex)).split('?')[0];
    var positioned = filePosition(pathname, hashIndex === -1 ? '' : value.slice(hashIndex));
    // A dotted filename followed by a line is a file reference, not a URI scheme.
    if (positioned.line && /^[^:/\\]+\.[^:/\\]+$/.test(positioned.path)) scheme = null;
    if (scheme) throw new Error('Unsupported resource scheme: ' + scheme);
    var decoded = decodePath(positioned.path);
    if (!decoded || decoded.indexOf('\0') !== -1) throw new Error('Empty or invalid resource path');
    if (decoded.indexOf('//') === 0 || decoded.indexOf('\\\\') === 0) {
      throw new Error('Remote file hosts are not supported');
    }
    return { kind: 'local', path: decoded, line: positioned.line, column: positioned.column };
  }

  return { parseResourceReference: parseResourceReference };
});
