import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { endpointDescriptor } from './endpointFixture';

beforeEach(() => { vi.resetModules(); Reflect.set(window, '__HARNESS_TOKEN__', 'browser-test-token'); });
afterEach(() => { vi.unstubAllGlobals(); Reflect.deleteProperty(window, '__HARNESS_TOKEN__'); Reflect.deleteProperty(window, 'harnessIPC'); Reflect.deleteProperty(window, '__HARNESS_PORT__'); });
const imageResponse = () => new Response('pixels', {headers: {'Content-Type': 'image/png'}});

it('authenticates same-origin images with the current credential and all endpoint headers, ignoring a browser port global', async () => {
  Reflect.set(window, '__HARNESS_PORT__', 9999);
  const fetchMock = vi.fn<typeof fetch>(async (path, init) => {
    if (path === '/api/endpoint') return Response.json(endpointDescriptor);
    expect(path).toBe('/api/image?path=input%3As%3Asha');
    expect(init).toMatchObject({cache: 'no-store', credentials: 'omit', redirect: 'error'});
    expect(init?.headers).toMatchObject({'X-Harness-Token': 'browser-test-token', 'X-Harness-Protocol': '1', 'X-Harness-Endpoint': 'fixture-endpoint', 'X-Harness-Boot': 'fixture-boot'});
    return imageResponse();
  });
  vi.stubGlobal('fetch', fetchMock);
  const {fetchImage} = await import('../lib/transport');
  const result = await fetchImage('/api/image?path=input%3As%3Asha', new AbortController().signal);
  expect(result.blob.type).toBe('image/png');
  expect(result.blob.size).toBe(6);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  Reflect.set(window, '__HARNESS_TOKEN__', 'changed');
  expect(result.assertCurrent).toThrow(/connection changed/);
});

it.each(['https://evil.example/api/image?path=x', '//evil.example/api/image?path=x', 'file:///api/image?path=x', '/api/other?path=x', '/api/image?path=x&token=secret', '/api/image?path=x&path=y'])('refuses %s before any credentialed network call', async source => {
  vi.stubGlobal('fetch', vi.fn());
  const {fetchImage} = await import('../lib/transport');
  await expect(fetchImage(source, new AbortController().signal)).rejects.toThrow(/Refusing/);
  expect(fetch).not.toHaveBeenCalled();
});

function nativeBridge(requestImage: (path: string, identity: Record<string, string>, port: number, done: (value: unknown) => void) => () => void) {
  Reflect.set(window, '__HARNESS_PORT__', 7788);
  Reflect.set(window, 'harnessIPC', {endpointHeaders:true, requestImage, requestJSON:vi.fn(async () => ({kind:'response', status:200, text:JSON.stringify(endpointDescriptor), correlationId:''}))});
  vi.stubGlobal('fetch', vi.fn());
}
const nativeResponse = (bytes: unknown = new Uint8Array([1,2,3])) => ({kind:'image-response', status:200, mime:'image/png', bytes, port:7788});

it.each([new Uint8Array([1,2,3]), new Uint8Array([1,2,3]).buffer])('uses native binary bridge with pin and port, converting bytes to a Blob', async bytes => {
  nativeBridge((path, identity, port, done) => {
    expect(path).toBe('/api/image?path=x');
    expect(port).toBe(7788);
    expect(identity).toEqual({'X-Harness-Protocol':'1', 'X-Harness-Endpoint':'fixture-endpoint', 'X-Harness-Boot':'fixture-boot'});
    done(nativeResponse(bytes)); return () => {};
  });
  const {fetchImage} = await import('../lib/transport');
  const result = await fetchImage('/api/image?path=x', new AbortController().signal);
  expect(result.blob.size).toBe(3);
  expect(result.blob.type).toBe('image/png');
  expect(fetch).not.toHaveBeenCalled();
  Reflect.set(window, '__HARNESS_PORT__', 7799);
  expect(result.assertCurrent).toThrow();
  await expect(fetchImage('http://127.0.0.1:7788/api/image?path=x', new AbortController().signal)).rejects.toThrow(/Refusing/);
});

it.each([
  {...nativeResponse(), status:403}, {...nativeResponse(), mime:'text/html'},
  nativeResponse([]), nativeResponse(new Uint8Array(0)), nativeResponse(new Uint8Array(33*1024*1024)),
  {...nativeResponse(), port:7799}, {...nativeResponse(), status:NaN},
])('rejects invalid native responses', async response => {
  nativeBridge((_path, _identity, _port, done) => {done(response); return () => {};});
  const {fetchImage} = await import('../lib/transport');
  await expect(fetchImage('/api/image?path=x', new AbortController().signal)).rejects.toThrow();
});

it('native abort cancels pending IPC and discards a late result', async () => {
  let deliver: ((value: unknown) => void) | undefined;
  const cancel = vi.fn();
  nativeBridge((_path, _identity, _port, done) => {deliver=done; return cancel;});
  const {fetchImage} = await import('../lib/transport');
  const controller = new AbortController();
  const pending = fetchImage('/api/image?path=x', controller.signal);
  await vi.waitFor(() => expect(deliver).toBeDefined());
  controller.abort();
  await expect(pending).rejects.toThrow(/abort/i);
  deliver?.(nativeResponse());
  expect(cancel).toHaveBeenCalledOnce();
});

it('one native image socket failure keeps the pin when the backend still answers with the same boot', async () => {
  let slow: ((value: unknown) => void) | undefined;
  nativeBridge((path, _identity, _port, done) => {
    if (path.includes('slow')) slow = done;
    else done({kind:'image-error', code:'connection'});
    return () => {};
  });
  const {fetchImage} = await import('../lib/transport');
  const pending = fetchImage('/api/image?path=slow', new AbortController().signal);
  await vi.waitFor(() => expect(slow).toBeDefined());
  await expect(fetchImage('/api/image?path=broken', new AbortController().signal)).rejects.toThrow(/Native image request failed/);
  slow?.(nativeResponse());
  const result = await pending;
  expect(() => result.assertCurrent()).not.toThrow();
});
