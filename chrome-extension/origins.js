export const ALL_HTTPS_PATTERNS = ['https://*/*'];
export const MANAGED_SCOPE = 'all-https';

export function scopedUrl(value) {
  let url;
  try { url = new URL(value); } catch { throw new Error('Use an absolute HTTPS URL.'); }
  if (url.protocol !== 'https:' || url.port || url.username || url.password) {
    throw new Error('Use a credential-free HTTPS URL at the default port 443.');
  }
  return url;
}
