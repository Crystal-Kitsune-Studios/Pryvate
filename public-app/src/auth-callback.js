const implicitFields = [
  'access_token', 'refresh_token', 'provider_token', 'provider_refresh_token',
  'token_type', 'expires_in', 'expires_at', 'type', 'error', 'error_code', 'error_description',
];

export function rejectImplicitCallback(href) {
  const url = new URL(href);
  const fragment = new URLSearchParams(url.hash.slice(1));
  const queryHasTokens = ['access_token', 'refresh_token'].some(key => url.searchParams.has(key));
  const fragmentHasTokens = ['access_token', 'refresh_token'].some(key => fragment.has(key));
  if (!queryHasTokens && !fragmentHasTokens) {
    return null;
  }
  for (const key of implicitFields) {
    url.searchParams.delete(key);
    if (fragmentHasTokens) fragment.delete(key);
  }
  if (fragmentHasTokens) url.hash = fragment.toString();
  return url.pathname + url.search + url.hash;
}
