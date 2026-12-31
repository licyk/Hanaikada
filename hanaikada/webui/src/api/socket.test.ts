import { QueryClient } from '@tanstack/vue-query';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, expect, it, vi } from 'vitest';

const { listeners, fetchIndexStatus } = vi.hoisted(() => ({
  listeners: new Map<string, (...args: any[]) => void>(),
  fetchIndexStatus: vi.fn(async () => ({ roots: [], running: false })),
}));

vi.mock('socket.io-client', () => ({
  io: () => ({ on: (name: string, handler: (...args: any[]) => void) => listeners.set(name, handler), disconnect: vi.fn() }),
}));
vi.mock('@/api/queries/index', () => ({ fetchIndexStatus }));

import { connectSocket, disconnectSocket } from '@/api/socket';

afterEach(() => {
  disconnectSocket();
  listeners.clear();
  vi.useRealTimers();
});

it('refreshes searches on the first socket connection, closing the cold-index event gap', async () => {
  vi.useFakeTimers();
  setActivePinia(createPinia());
  const queryClient = new QueryClient();
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
  connectSocket(queryClient);
  // A scoped search returned empty, but the scan finished before the socket handshake.
  listeners.get('connect')?.();
  await vi.advanceTimersByTimeAsync(400);
  expect(fetchIndexStatus).toHaveBeenCalledTimes(1);
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['search'] });
});
