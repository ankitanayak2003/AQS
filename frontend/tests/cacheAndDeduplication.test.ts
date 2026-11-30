import test from 'node:test';
import assert from 'node:assert/strict';
import {
  apiRequest,
  clearClientCache,
  getClientCacheStats,
  invalidateClientCache,
  setInMemoryAuthToken,
  setActiveRole,
} from '../src/services/api.ts';

test('Frontend Cache & Request Deduplication Suite', async (t) => {
  // Store original global fetch
  const originalFetch = globalThis.fetch;

  t.beforeEach(() => {
    clearClientCache();
    setInMemoryAuthToken('test-mock-token');
    setActiveRole('DEPARTMENT_COORDINATOR');
  });

  t.afterEach(() => {
    globalThis.fetch = originalFetch;
    clearClientCache();
  });

  await t.test('1. Deduplicates concurrent in-flight GET requests to a single network call', async () => {
    let fetchCallCount = 0;

    globalThis.fetch = (async (url: any) => {
      fetchCallCount++;
      // Simulate 20ms network latency
      await new Promise((r) => setTimeout(r, 20));
      return {
        ok: true,
        status: 200,
        json: async () => [{ id: 'dept_cse', name: 'Computer Science' }],
      } as any;
    }) as any;

    // Dispatch 3 concurrent requests for the same resource
    const [res1, res2, res3] = await Promise.all([
      apiRequest<any[]>('/departments'),
      apiRequest<any[]>('/departments'),
      apiRequest<any[]>('/departments'),
    ]);

    assert.equal(fetchCallCount, 1, 'Only exactly 1 network call must be made for 3 concurrent GETs');
    assert.deepEqual(res1, res2);
    assert.deepEqual(res2, res3);

    const stats = getClientCacheStats();
    assert.equal(stats.deduplications, 2, 'Two duplicate calls must attach to in-flight request');
  });

  await t.test('2. Caches idempotent GET responses and avoids redundant network calls within TTL', async () => {
    let fetchCallCount = 0;

    globalThis.fetch = (async (url: any) => {
      fetchCallCount++;
      return {
        ok: true,
        status: 200,
        json: async () => [{ id: 'fac_1', name: 'Dr. Turing' }],
      } as any;
    }) as any;

    // First call: cache miss, triggers network
    const data1 = await apiRequest<any[]>('/faculty');
    assert.equal(fetchCallCount, 1);
    assert.equal(data1[0].name, 'Dr. Turing');

    // Second call: cache hit, zero network call
    const data2 = await apiRequest<any[]>('/faculty');
    assert.equal(fetchCallCount, 1, 'Cache hit must not increment network call count');
    assert.deepEqual(data1, data2);

    const stats = getClientCacheStats();
    assert.equal(stats.hits, 1, 'Must register exactly 1 cache hit');
    assert.equal(stats.activeEntries, 1);
  });

  await t.test('3. bypassCache: true forces fresh fetch even if cache is warm', async () => {
    let fetchCallCount = 0;

    globalThis.fetch = (async (url: any) => {
      fetchCallCount++;
      return {
        ok: true,
        status: 200,
        json: async () => [{ id: 'rooms', count: fetchCallCount }],
      } as any;
    }) as any;

    await apiRequest<any[]>('/rooms');
    assert.equal(fetchCallCount, 1);

    // Bypass cache
    const fresh = await apiRequest<any[]>('/rooms', { bypassCache: true });
    assert.equal(fetchCallCount, 2, 'Bypassing cache must issue a fresh network request');
    assert.equal(fresh[0].count, 2);
  });

  await t.test('4. Mutation requests automatically invalidate affected resource caches', async () => {
    let fetchCallCount = 0;

    globalThis.fetch = (async (url: any, options: any) => {
      fetchCallCount++;
      if (options?.method === 'POST') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ id: 'fac_new', name: 'New Faculty' }),
        } as any;
      }
      return {
        ok: true,
        status: 200,
        json: async () => [{ id: 'fac_1', name: 'Dr. Turing' }],
      } as any;
    }) as any;

    // Warm faculty cache
    await apiRequest<any[]>('/faculty');
    assert.equal(fetchCallCount, 1);

    // Cache hit
    await apiRequest<any[]>('/faculty');
    assert.equal(fetchCallCount, 1);

    // Mutation: POST /faculty/ -> should purge /faculty cache
    await apiRequest<any>('/faculty/', {
      method: 'POST',
      body: JSON.stringify({ name: 'New Faculty' }),
    });
    assert.equal(fetchCallCount, 2);

    // Next GET must be a cache miss and fetch fresh data
    await apiRequest<any[]>('/faculty');
    assert.equal(fetchCallCount, 3, 'After mutation, subsequent GET must fetch fresh data');
  });

  await t.test('5. Domain-scoped pattern invalidation purges targeted keys', async () => {
    let fetchCount = 0;
    globalThis.fetch = (async () => {
      fetchCount++;
      return {
        ok: true,
        status: 200,
        json: async () => [],
      } as any;
    }) as any;

    await apiRequest('/faculty');
    await apiRequest('/subjects');
    await apiRequest('/rooms');
    assert.equal(fetchCount, 3);

    // Invalidate only subjects
    invalidateClientCache('/subjects');

    // Faculty and rooms remain cached
    await apiRequest('/faculty');
    await apiRequest('/rooms');
    assert.equal(fetchCount, 3, 'Faculty and rooms must remain cached');

    // Subjects was purged, so re-fetches
    await apiRequest('/subjects');
    assert.equal(fetchCount, 4, 'Purged subjects must re-fetch');
  });

  await t.test('6. Transparently refreshes expired token and retries protected request once on 401', async () => {
    let callCount = 0;
    let tokenRefreshed = false;

    const { registerAuthTokenGetter } = await import('../src/services/api.ts');
    registerAuthTokenGetter(async (forceRefresh = false) => {
      if (forceRefresh) {
        tokenRefreshed = true;
        return 'fresh-refreshed-token';
      }
      return 'initial-token';
    });

    globalThis.fetch = (async (url: any, options: any) => {
      callCount++;
      const authHeader = options?.headers?.get?.('Authorization') || options?.headers?.Authorization;
      // First attempt with initial-token returns 401
      if (authHeader === 'Bearer initial-token') {
        return {
          ok: false,
          status: 401,
          statusText: 'Unauthorized',
          json: async () => ({ detail: 'Invalid or expired Firebase Authentication token.' }),
        } as any;
      }
      // Retry attempt with fresh token succeeds
      if (authHeader === 'Bearer fresh-refreshed-token') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ status: 'success_after_refresh' }),
        } as any;
      }
      return { ok: false, status: 500 } as any;
    }) as any;

    const res = await apiRequest<any>('/faculty');
    assert.equal(tokenRefreshed, true, 'Token getter must be called with forceRefresh=true on 401');
    assert.equal(callCount, 2, 'Request must be retried exactly once with refreshed token');
    assert.equal(res.status, 'success_after_refresh');
  });
});
