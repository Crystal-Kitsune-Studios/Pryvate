export function safeUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return null;
    url.search = '';
    url.hash = '';
    return url.href;
  } catch {
    return null;
  }
}

export function spokeoListingUrl(value) {
  const cleaned = safeUrl(value);
  if (!cleaned) return null;
  const url = new URL(cleaned);
  if (!['spokeo.com', 'www.spokeo.com'].includes(url.hostname)
      || !/^\/[^/]+\/[^/]+\/[^/]+\/p?[0-9]+\/?$/.test(url.pathname)) return null;
  return cleaned;
}
