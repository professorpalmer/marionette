import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { JobMetadataClient } from '../lib/jobMetadata';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { context, handshake, list, response, token, view } from './jobMetadata.fixtures';

let store: JobMetadataStore;
let request: ReturnType<typeof vi.fn<(path: string, init?: RequestInit) => Promise<Response>>>;

async function open() {
  store.setTarget(context);
  expect(await store.readView()).toBe('applied');
}

function partialPage(cursor: string) {
  return { outcome: 'partial' as const, revision: 20, checkpoint: 0, scanned: 51, next_cursor: cursor };
}

beforeEach(() => {
  Reflect.deleteProperty(window, 'harnessIPC');
  request = vi.fn(async (path: string) => path === '/api/endpoint' ? response(handshake) : path.endsWith('/view') ? response(view()) : response(list()));
  vi.stubGlobal('fetch', request);
  store = new JobMetadataStore(new JobMetadataClient(1000));
});
afterEach(() => { store.dispose(); vi.useRealTimers(); vi.unstubAllGlobals(); });

it('changed metadata view_generation after view_changed rebuilds traversal from page 1', async () => {
  await open();
  const cursor = token(14);
  request.mockResolvedValue(response({ ...list([]), page: partialPage(cursor) }));
  await store.advance();
  expect(store.getSnapshot().streams[0]).toMatchObject({ state: 'partial', traversal: { cursor } });

  request.mockResolvedValue(response({ code: 'view_changed' }, 409));
  expect(await store.advance()).toBe('failed');
  expect(store.getSnapshot().view).toMatchObject({ kind: 'target', reason: 'view_changed' });

  request.mockResolvedValue(response(view('generation-2')));
  expect(await store.readView()).toBe('applied');
  expect(store.getSnapshot().streams[0]).toMatchObject({
    state: 'ready',
    traversal: { mode: 'snapshot', after_revision: 0, cursor: null },
  });
});
