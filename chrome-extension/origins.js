export const ALL_HTTPS_PATTERNS = ['https://*/*'];
export const MANAGED_SCOPE = 'all-https';

export function scopedUrl(value) {
  if (typeof value !== 'string' || !value.startsWith('https://') || /[\s\x00-\x1f\x7f\\]/.test(value)) {
    throw new Error('Use an absolute HTTPS URL without whitespace, controls or backslashes.');
  }
  // Inspect the authority before URL parsing can erase ports or normalize hosts.
  const authority = value.slice('https://'.length).split(/[/?#]/, 1)[0];
  if (/[%*@]|[^\x00-\x7f]/.test(authority)) {
    throw new Error('Use a canonical HTTPS host without credentials or encoded characters.');
  }
  let url;
  try { url = new URL(value); } catch { throw new Error('Use an absolute HTTPS URL.'); }
  // hostname retains IPv6 brackets but no port, including an explicit :443.
  if (url.protocol !== 'https:' || url.port || url.username || url.password || authority !== url.hostname) {
    throw new Error('Use a canonical, credential-free HTTPS URL at the default port 443.');
  }
  const lastLabel = url.hostname.replace(/\.+$/, '').split('.').at(-1);
  if (!url.hostname.startsWith('[') && /^(?:[0-9]+|0x[0-9a-f]+)$/.test(lastLabel) &&
      !/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/.test(url.hostname)) {
    throw new Error('Use a canonical HTTPS host or IP address.');
  }
  return url;
}
