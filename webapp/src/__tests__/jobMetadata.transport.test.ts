// @vitest-environment node
import { createServer } from 'node:http';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { JobMetadataClient } from '../lib/jobMetadata';
import { JobMetadataStore } from '../lib/useJobMetadata';
import { context, detail, handshake, initial, list, selection, stream, view } from './jobMetadata.fixtures';

const realFetch = globalThis.fetch;
const calls: { path: string; method: string; endpoint: string | string[] | undefined; boot: string | string[] | undefined; body: string }[] = [];
let handler: (req: IncomingMessage, res: ServerResponse) => void;
let base = '';
function json(res: ServerResponse, value: unknown, status = 200) { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); }
const server = createServer((req, res) => {
  res.setHeader('Connection', 'close');
  const call = { path: req.url ?? '', method: req.method ?? '', endpoint: req.headers['x-harness-endpoint'], boot: req.headers['x-harness-boot'], body: '' };
  calls.push(call);
  req.on('data', (chunk: Buffer) => { call.body += chunk.toString(); });
  req.on('end', () => req.url === '/api/endpoint' ? json(res, handshake) : handler(req, res));
});
beforeEach(() => {
  calls.length = 0;
  vi.stubGlobal('window', Object.assign(new EventTarget(), { location: { origin: base } }));
  vi.stubGlobal('fetch', (path: string, init?: RequestInit) => realFetch(new URL(path, base), init));
  handler = (_req, res) => json(res, view());
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });
async function connected(timeout = 1000) { const client = new JobMetadataClient(timeout); await client.connect(); return client; }

describe.skipIf(process.env.METADATA_TEST_NO_LISTEN === '1')('real HTTP', () => {
beforeEach(async () => {
  await new Promise<void>((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('No HTTP fixture address');
  base = `http://127.0.0.1:${address.port}`;
  vi.stubGlobal('window', Object.assign(new EventTarget(), { location: { origin: base } }));
});
afterEach(async () => { server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())); });
it('real HTTP pins endpoint/boot on every metadata route and no v1 fallback', async () => {
  const client = await connected();
  await client.view(context);
  handler = (_req, res) => json(res, list()); await client.list(context, stream, initial);
  handler = (_req, res) => json(res, detail()); await client.detail(context, selection(), { task_cursor: null, artifact_cursor: null });
  handler = (_req, res) => json(res, { version: 1, context, results: [{ selection: selection(), result: { kind: 'unavailable', reason: 'missing' } }] }); await client.pins(context, [selection()]);
  expect(calls).toHaveLength(5);
  for (const call of calls.slice(1)) { expect(call.endpoint).toBe('endpoint-1'); expect(call.boot).toBe('boot-1'); expect(call.path).toMatch(/^\/api\/jobs\/metadata/); }
  expect(JSON.parse(calls[4].body).selections).toHaveLength(1);
});
it('real HTTP ambiguous POST blocks store refresh until explicit view GET', async () => {
  const client = await connected(100), store = new JobMetadataStore(client);
  store.setTarget(context); expect(await store.readView()).toBe('applied');
  handler = (_req, res) => { res.writeHead(200); res.write('{'); };
  expect(await store.refreshView()).toBe('failed');
  const count = calls.length;
  expect(await store.refreshView()).toBe('skipped'); expect(await store.advance()).toBe('skipped'); expect(calls).toHaveLength(count);
  handler = (_req, res) => json(res, view('generation-3'));
  await store.readView(); expect(calls).toHaveLength(count + 1); expect(calls.at(-1)?.method).toBe('GET'); store.dispose();
});
});
