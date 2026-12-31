import { describe, expect, it } from 'vitest';
import { consumeLaunchToken, rootGroup } from '@/host/scope';

describe('embedded view scope and launch authentication', () => {
  it('keeps an opaque group independent of hash navigation', () => {
    expect(rootGroup('http://127.0.0.1:1234/?scope=id%3Aone#/browse?root=*')).toBe('id:one');
    expect(rootGroup('http://127.0.0.1:1234/?scope=id%3Aone#/search')).toBe('id:one');
    expect(rootGroup('http://127.0.0.1:1234/#/browse?scope=not-a-group')).toBeUndefined();
    expect(rootGroup('http://127.0.0.1:1234/?scope=#/browse')).toBe('');
  });

  it('consumes an encoded token without removing scope or other route arguments', () => {
    const { token, cleanUrl } = consumeLaunchToken('http://127.0.0.1:1234/?scope=one#/browse?root=*&token=x%2By%2Fz');
    expect(token).toBe('x+y/z');
    expect(cleanUrl).toBe('http://127.0.0.1:1234/?scope=one#/browse?root=*');
    expect(consumeLaunchToken(cleanUrl)).toEqual({ token: null, cleanUrl });
  });

  it('removes just the bootstrap fragment argument', () => {
    expect(consumeLaunchToken('http://127.0.0.1:1234/#/browse?token=abc')).toEqual({
      token: 'abc',
      cleanUrl: 'http://127.0.0.1:1234/#/browse',
    });
  });
});
