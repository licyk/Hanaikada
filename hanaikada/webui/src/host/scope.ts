/** The embedding application's opaque root group, fixed for the lifetime of a browser view. */
export function rootGroup(url: string): string | undefined {
  const value = new URL(url).searchParams.get('scope');
  return value === null ? undefined : value;
}

export const group = typeof window === 'undefined' ? undefined : rootGroup(window.location.href);

/** Accept an access token in the URL fragment, not in an HTTP request or Referer.
 * Strip it before the router sees the address. */
export function consumeLaunchToken(url: string): { token: string | null; cleanUrl: string } {
  const parsed = new URL(url);
  const i = parsed.hash.indexOf('?');
  if (i < 0) return { token: null, cleanUrl: url };
  const query = new URLSearchParams(parsed.hash.slice(i + 1));
  const token = query.get('token');
  if (token === null) return { token: null, cleanUrl: url };
  query.delete('token');
  parsed.hash = parsed.hash.slice(0, i) + (query.toString() ? '?' + query.toString() : '');
  return { token, cleanUrl: parsed.href };
}
