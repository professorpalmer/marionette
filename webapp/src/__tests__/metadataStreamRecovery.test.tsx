import { afterEach, expect, it, vi } from 'vitest';
import wire from './metadataActive.backend.json';
import { JobMetadataClient } from '../lib/jobMetadata';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { context, handshake, list, response, summary, token, view } from './jobMetadata.fixtures';

const stores: JobMetadataStore[] = [];
afterEach(() => { stores.forEach(s => s.dispose()); stores.length = 0; vi.unstubAllGlobals(); vi.useRealTimers(); });
function fixture(native = false) {
  Reflect.deleteProperty(window, 'harnessIPC');
  const paths: URL[] = [];
  let pm: (url: URL) => unknown = url => ({ ...list([]), mode: url.searchParams.get('mode') });
  let local: (url: URL) => unknown = url => url.searchParams.get('lane') === 'active' ? wire.active : { ...wire.history, rows: [] };
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    const url = new URL(path, 'http://test'); paths.push(url);
    if (url.pathname === '/api/endpoint') return response(handshake);
    if (url.pathname.endsWith('/view')) return response({ ...view(), ...(native ? { local: wire.descriptor } : {}) });
    return response(url.pathname.endsWith('/local') ? await local(url) : await pm(url));
  }));
  const store = new JobMetadataStore(new JobMetadataClient(1000)); stores.push(store);
  return { store, paths, pm: (fn: typeof pm) => { pm = fn; }, local: (fn: typeof local) => { local = fn; } };
}
async function open(f: ReturnType<typeof fixture>) { f.store.setTarget(context); await f.store.readView(); }
async function until(f: ReturnType<typeof fixture>, predicate: () => boolean) {
  for (let i = 0; i < 80; i++) { await f.store.advance(); if (predicate()) return; }
  throw Error('stream did not progress in 80 turns');
}
function nativeRow(f: ReturnType<typeof fixture>) { return f.store.getSnapshot().local.observations.find(o => o.row.local_ref.job_id === 'local-z-zero'); }

it.each(['PM', 'native'])('%s transport exceptions retain observations stale', async source => {
  const f = fixture(source === 'native');
  f.pm(url => ({ ...list(url.searchParams.get('status') === 'running' ? [summary()] : []), mode: url.searchParams.get('mode') }));
  await open(f); await until(f, () => source === 'native' ? !!nativeRow(f) : f.store.getSnapshot().observations.length > 0);
  if (source === 'native') f.local(() => { throw Error('offline'); }); else f.pm(() => { throw Error('offline'); });
  await until(f, () => source === 'native' ? f.store.getSnapshot().localActive.state === 'unavailable' : f.store.getSnapshot().streams.some(s => s.stream.status === 'running' && s.state === 'unavailable'));
  expect(source === 'native' ? nativeRow(f)?.freshness : f.store.getSnapshot().observations[0]?.freshness).toBe('stale');
});

it.each(['explicit', 'expired'])('native %s snapshot absence fences old history without inventing deletion', async restart => {
  const f = fixture(true); await open(f); await f.store.advance();
  const old = nativeRow(f); expect(old).toBeDefined();
  if (restart === 'explicit') f.store.restartTraversal();
  else {
    f.local(url => url.searchParams.get('lane') === 'active' ? { ...wire.active, rows: [], page: { outcome: 'expired', revision: 0, checkpoint: wire.active.page.checkpoint, scanned: 0, next_cursor: null } } : { ...wire.history, rows: [] });
    await until(f, () => f.store.getSnapshot().localActive.state === 'expired');
  }
  f.local(url => url.searchParams.get('lane') === 'active'
    ? { ...wire.active, rows: [] }
    : { ...wire.history, rows: [old?.row], page: { outcome: 'partial', revision: 10000, checkpoint: 0, scanned: 1, next_cursor: token(f.paths.length) } });
  await until(f, () => f.store.getSnapshot().localActive.state === 'complete');
  for (let i = 0; i < 16; i++) await f.store.advance();
  expect(nativeRow(f)?.freshness).toBe('stale');
  expect(nativeRow(f)?.row.lifecycle).toBe(old?.row.lifecycle);
  expect(f.store.getSnapshot().localActive.keys).toHaveLength(0);
});

it('context invalidation discards a held recovery response and overlap does not send', async () => {
  const f = fixture(true); await open(f); await f.store.advance(); f.store.restartTraversal();
  let release: (value: unknown) => void = () => {};
  // Advance to the next native active request.
  let held: Promise<unknown> | undefined;
  while (f.store.getSnapshot().advanceNumber % 8 !== 4) await f.store.advance();
  f.local(() => new Promise(resolve => { release = resolve; }));
  held = f.store.advance(); await Promise.resolve();
  const calls = f.paths.length;
  expect(await f.store.advance()).toBe('skipped'); expect(f.paths).toHaveLength(calls);
  f.store.invalidate(); release(wire.active);
  expect(await held).toBe('discarded'); expect(f.store.getSnapshot().local.observations).toHaveLength(0);
});
