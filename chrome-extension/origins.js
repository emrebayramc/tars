// Chrome grants host patterns; the connection separately enforces exact origins.
export function managedOrigins(value) {
  const origins = value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (origins.length < 1 || origins.length > 8 || new Set(origins).size !== origins.length) {
    throw new Error('Enter 1–8 different exact HTTPS origins, one per line.');
  }
  for (const origin of origins) {
    let url;
    try { url = new URL(origin); } catch { throw new Error('Invalid HTTPS origin.'); }
    if (url.protocol !== 'https:' || url.port || url.username || url.password ||
        origin.includes('*') || url.origin !== origin) {
      throw new Error('Use canonical HTTPS origins only, without paths, wildcards, credentials or explicit ports.');
    }
  }
  return origins;
}

export const hostPatterns = origins => origins.map(origin => `${origin}/*`);

export function scopedUrl(value, origins) {
  let url;
  try { url = new URL(value); } catch { throw new Error('Use an absolute approved HTTPS URL.'); }
  if (url.protocol !== 'https:' || url.port || url.username || url.password || !origins.includes(url.origin)) {
    throw new Error('URL must remain within the exact approved HTTPS origins, without credentials.');
  }
  return url;
}
