// Reads a file chosen, pasted, or dropped into a message box. Rejects with a message for the user.
(function() {
  var TEXT_LIMIT = 10 * 1024 * 1024;

  async function isText(file) {
    var bytes = new Uint8Array(await file.arrayBuffer());
    var encoding = bytes[0] === 0xff && bytes[1] === 0xfe ? 'utf-16le'
      : bytes[0] === 0xfe && bytes[1] === 0xff ? 'utf-16be' : 'utf-8';
    try {
      return !new TextDecoder(encoding, { fatal: true }).decode(bytes).includes('\0');
    } catch (error) {
      if (error instanceof TypeError) return false;
      throw error;
    }
  }

  /** Browsers report no type, or a wrong one, for many of these: a .ts file counts as video. */
  async function mimeType(file) {
    var name = file.name.toLowerCase();
    if (name.endsWith('.pdf') || file.type === 'application/pdf') return 'application/pdf';
    if (file.type.startsWith('image/')) return file.type;
    if (file.size > TEXT_LIMIT) throw new Error(file.name + ' is over the 10 MB limit for CSV and text files.');
    if (!await isText(file)) throw new Error('TARS can\u2019t attach ' + file.name + '. Use an image, PDF, CSV, or text file.');
    return name.endsWith('.csv') || file.type === 'text/csv' ? 'text/csv' : 'text/plain';
  }

  window.TARS_READ_ATTACHMENT = async function(file) {
    var mime = await mimeType(file);
    var url = await new Promise(function(resolve, reject) {
      var reader = new FileReader();
      reader.onload = function() { resolve(reader.result); };
      reader.onerror = function() { reject(reader.error); };
      reader.readAsDataURL(file);
    });
    return { name: file.name, mime: mime, data: url.split(',')[1] };
  };
})();
