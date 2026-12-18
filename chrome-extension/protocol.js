export function parsePairing(value) {
  const match = /^([0-9]{1,5})\.([0-9a-f]{32})$/.exec(value);
  if (!match || match[0] !== value || Number(match[1]) < 1 || Number(match[1]) > 65535) {
    throw new Error('Enter the full pairing code from your TARS session.');
  }
  return { endpoint: `http://127.0.0.1:${Number(match[1])}`, code: match[2] };
}

export function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export async function post(endpoint, path, body, signal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal.addEventListener('abort', abort, { once: true });
  if (signal.aborted) controller.abort();
  // Leave time to receive the response to a 12-second idle poll.
  const timeout = setTimeout(abort, path === '/next' ? 18000 : 12000);
  try {
    const response = await fetch(endpoint + path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body), credentials: 'omit', redirect: 'error',
      cache: 'no-store', signal: controller.signal,
    });
    if (!response.ok) throw new Error('Local server rejected the request.');
    // Bound protocol responses without including response contents in errors.
    const reader = response.body?.getReader();
    if (!reader) throw new Error('Empty server response.');
    const decoder = new TextDecoder();
    let text = '';
    let size = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 65536) {
        await reader.cancel();
        throw new Error('Server response exceeded the size limit.');
      }
      text += decoder.decode(value, { stream: true });
    }
    text += decoder.decode();
    let result;
    try { result = JSON.parse(text); }
    catch { throw new Error('Invalid server JSON.'); }
    if (!isObject(result)) throw new Error('Invalid server response.');
    return result;
  } catch (error) {
    if (controller.signal.aborted) throw new Error('Request stopped or timed out.');
    if (error instanceof TypeError) throw new Error('Cannot reach the local server.');
    throw error;
  } finally {
    clearTimeout(timeout);
    signal.removeEventListener('abort', abort);
  }
}

export function commandFrom(body) {
  if (!Object.keys(body).length) return null;
  if (typeof body.id !== 'string' || !body.id || body.id.length > 256 ||
      typeof body.name !== 'string' || !body.name || body.name.length > 128 ||
      !isObject(body.args) || Object.keys(body).some(key => !['id', 'name', 'args'].includes(key))) {
    throw new Error('Invalid action from the local server.');
  }
  return body;
}

export function requireEmpty(body) {
  if (Object.keys(body).length) throw new Error('Expected an empty server response.');
}
