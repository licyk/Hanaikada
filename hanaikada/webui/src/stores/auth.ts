import { defineStore } from 'pinia';
import { ref } from 'vue';
import { consumeLaunchToken } from '@/host/scope';

const KEY = 'hanaikada:token';
const EMBEDDED_KEY = 'hanaikada:embedded-token';
export const TOKEN_COOKIE = 'hanaikada_token';

// undefined is a standalone visit; null is an embedded visit without a usable credential.
let bootstrapped: string | null | undefined;

/** Consume the embedding credential before Vue Router captures the first history entry. */
export function bootstrapAccessToken() {
  const { token, cleanUrl } = consumeLaunchToken(window.location.href);
  if (token === null) return;
  bootstrapped = token || null;
  try {
    sessionStorage.setItem(EMBEDDED_KEY, token);
  } catch {
    // The current view still owns the token in memory.
  }
  window.history.replaceState(window.history.state, '', cleanUrl);
}

function readToken(): { value: string | null; embedded: boolean } {
  if (bootstrapped !== undefined) return { value: bootstrapped, embedded: true };
  try {
    const token = sessionStorage.getItem(EMBEDDED_KEY);
    if (token !== null) return { value: token || null, embedded: true };
  } catch {
    /* session storage unavailable */
  }
  try {
    return { value: localStorage.getItem(KEY), embedded: false };
  } catch {
    return { value: null, embedded: false };
  }
}

function writeCookie(token: string | null) {
  // The cookie lets <img> previews carry the token; the API and sockets also accept the header.
  document.cookie = token
    ? `${TOKEN_COOKIE}=${encodeURIComponent(token)}; path=/; SameSite=Strict`
    : `${TOKEN_COOKIE}=; path=/; max-age=0; SameSite=Strict`;
}

/** Access token for servers that require one (non-loopback hosts and token-protected embeds). */
export const useAuthStore = defineStore('auth', () => {
  const initial = readToken();
  const token = ref<string | null>(initial.value);
  const needed = ref(false);
  if (token.value) writeCookie(token.value);

  function setToken(value: string | null) {
    token.value = value;
    try {
      if (initial.embedded) {
        // Keep even a cleared credential scoped to this view: do not fall back to a
        // standalone login on reload or overwrite the user's persistent credentials.
        bootstrapped = value;
        sessionStorage.setItem(EMBEDDED_KEY, value ?? '');
      } else if (value) localStorage.setItem(KEY, value);
      else localStorage.removeItem(KEY);
    } catch {
      /* private mode: keep it in memory */
    }
    // Never clear a shared cookie just because a single embedded view loses authorization.
    // Its peers may still depend on it for thumbnails and file downloads.
    if (!initial.embedded || value) writeCookie(value);
    needed.value = false;
  }
  return { token, needed, setToken };
});
