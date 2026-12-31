import { createPinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const LOCAL = 'hanaikada:token';
const SESSION = 'hanaikada:embedded-token';

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  sessionStorage.clear();
  history.replaceState(null, '', '/');
  document.cookie = 'hanaikada_token=; path=/; max-age=0';
});

afterEach(() => vi.restoreAllMocks());

describe('embedded access credentials', () => {
  it('consumes before navigation, preserves scope, and never overwrites a standalone login', async () => {
    localStorage.setItem(LOCAL, 'standalone');
    history.replaceState(null, '', '/?scope=A#/search?token=a%2Bb%25&mode=grid');
    const { bootstrapAccessToken, useAuthStore } = await import('@/stores/auth');
    bootstrapAccessToken();
    const auth = useAuthStore(createPinia());
    expect(location.search).toBe('?scope=A');
    expect(location.hash).toBe('#/search?mode=grid');
    expect(auth.token).toBe('a+b%');
    expect(localStorage.getItem(LOCAL)).toBe('standalone');
    expect(sessionStorage.getItem(SESSION)).toBe('a+b%');
    expect(document.cookie).toContain('hanaikada_token=a%2Bb%25');
    // Real reloads reconstruct the store and use the per-view credential.
    vi.resetModules();
    const reloaded = (await import('@/stores/auth')).useAuthStore(createPinia());
    expect(reloaded.token).toBe('a+b%');
    reloaded.setToken('retry');
    expect(sessionStorage.getItem(SESSION)).toBe('retry');
    expect(localStorage.getItem(LOCAL)).toBe('standalone');
    reloaded.setToken(null);
    expect(sessionStorage.getItem(SESSION)).toBe('');
    expect(localStorage.getItem(LOCAL)).toBe('standalone');
    vi.resetModules();
    expect((await import('@/stores/auth')).useAuthStore(createPinia()).token).toBeNull();
    // Closing a view must not clear the cookie another view uses for its images.
    expect(document.cookie).toContain('hanaikada_token=retry');
  });

  it('a fresh launch replaces a stale session token with the new service token', async () => {
    localStorage.setItem(LOCAL, 'standalone');
    sessionStorage.setItem(SESSION, 'old');
    history.replaceState(null, '', '/#/browse?root=*&token=new');
    const { bootstrapAccessToken, useAuthStore } = await import('@/stores/auth');
    bootstrapAccessToken();
    const auth = useAuthStore(createPinia());
    expect(auth.token).toBe('new');
    expect(location.hash).toBe('#/browse?root=*');
    expect(sessionStorage.getItem(SESSION)).toBe('new');
    expect(localStorage.getItem(LOCAL)).toBe('standalone');
  });

  it('keeps the launch credential in memory if session storage is denied', async () => {
    localStorage.setItem(LOCAL, 'standalone');
    history.replaceState(null, '', '/#/search?token=launch');
    // Override the instance method rather than Storage.prototype: local storage should be intact.
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => { throw new Error('denied'); });
    const { bootstrapAccessToken, useAuthStore } = await import('@/stores/auth');
    bootstrapAccessToken();
    const auth = useAuthStore(createPinia());
    expect(auth.token).toBe('launch');
    auth.setToken('fresh');
    expect(auth.token).toBe('fresh');
    expect(localStorage.getItem(LOCAL)).toBe('standalone');
  });

  it('retains standalone persistent manual sign-in behavior', async () => {
    localStorage.setItem(LOCAL, 'remembered');
    const { bootstrapAccessToken, useAuthStore } = await import('@/stores/auth');
    bootstrapAccessToken();
    const auth = useAuthStore(createPinia());
    expect(auth.token).toBe('remembered');
    auth.setToken('new-manual');
    expect(localStorage.getItem(LOCAL)).toBe('new-manual');
    expect(sessionStorage.getItem(SESSION)).toBeNull();
    auth.setToken(null);
    expect(localStorage.getItem(LOCAL)).toBeNull();
    expect(document.cookie).not.toContain('hanaikada_token=new-manual');
  });
});
