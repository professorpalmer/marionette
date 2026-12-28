const {test} = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const {PassThrough} = require('node:stream');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function client(serve) {
  const calls = [];
  return {calls, request(options, callback) {
    const req = new EventEmitter();
    req.destroyed = false;
    req.destroy = () => { req.destroyed = true; };
    req.write = data => { req.body = data; };
    req.end = () => queueMicrotask(() => serve(req, callback));
    calls.push({options, req});
    return req;
  }};
}
function response(callback, headers = {}, status = 200) {
  const res = Object.assign(new PassThrough(), {statusCode:status, headers});
  callback(res);
  return res;
}
function mainSeam(http, policy) {
  const source = fs.readFileSync(path.join(__dirname, 'main.cjs'), 'utf8');
  const handlers = new Map();
  const context = vm.createContext({http, Buffer, setTimeout, clearTimeout,
    backendPort:32123, harnessToken:'owner-secret', startInFlight:null,
    tryRefreshBackendPortFromMarker() { throw new Error('unexpected retry'); },
    require(name) {
      const mod = require(path.resolve(__dirname, name));
      return name === './json-request.cjs' && policy
        ? {...mod, requestJSONOnce:(options, body, deps) => mod.requestJSONOnce(options, body, {...deps, ...policy})}
        : mod;
    },
    ipcMain:{handle:(name, fn) => handlers.set(name, fn), on(){}},
  });
  vm.runInContext(source.slice(source.indexOf('function authToken()'), source.indexOf('ipcMain.handle("secrets:save"')), context);
  return {invoke:(method, body, options = {}) => handlers.get(`harness:${method === 'GET' ? 'getJSON' : 'postJSON'}`)({}, '/api/test', ...(method === 'GET' ? [options] : [body, options])), context};
}

const {requestJSONOnce, MAX_JSON_BYTES} = require('./json-request.cjs');
const options = {host:'127.0.0.1', port:1, path:'/api/private?secret=value', method:'POST', headers:{'X-Harness-Token':'secret'}};
for (const delta of [0, 1]) {
}
for (const [length, text, code] of [
  ['17', '', 'JSON_RESPONSE_TOO_LARGE'],
  ['1', ' '.repeat(17), 'JSON_RESPONSE_TOO_LARGE'],
  ['4', '{}', 'JSON_RESPONSE_LENGTH'],
  ['1', '{}', 'JSON_RESPONSE_LENGTH'],
  ['garbage', '', 'JSON_RESPONSE_LENGTH'],
]) {
}
test('5 MiB Offer and 9 MiB transcript remain usable through actual main', async () => {
  const body = {offer:'a'.repeat(5 * 1024 * 1024)};
  const text = JSON.stringify({history:['a'.repeat(9 * 1024 * 1024)], display:[]});
  const transport = client((_req, cb) => response(cb).end(text));
  const result = await mainSeam(transport).invoke('POST', body, {responseEnvelope:true});
  assert.equal(result.kind, 'response');
  assert.equal(result.text.length, text.length);
  assert.ok(MAX_JSON_BYTES > text.length);
});
for (const stage of ['headers', 'body', 'trickle']) {
}

test('real loopback HTTP through main IPC: boundaries, stalls, no write replay', {timeout:10000}, async t => {
  const http = require('node:http');
  const writes = new Map();
  const sockets = new Set();
  const server = http.createServer((req, res) => {
    const mode = req.headers['x-correlation-id'];
    writes.set(mode, (writes.get(mode) || 0) + 1);
    req.resume();
    if (mode === 'headers') return;
    if (mode === 'body' || mode === 'trickle') {
      res.writeHead(200, {'Content-Type':'application/json'});
      res.write('{');
      if (mode === 'trickle') {
        const interval = setInterval(() => res.write(' '), 20);
        res.once('close', () => clearInterval(interval));
      }
      return;
    }
    if (mode === 'declared-large') { res.writeHead(200, {'Content-Length':'17'}); res.flushHeaders(); return; }
    if (mode === 'declared-short-body') { res.writeHead(200, {'Content-Length':'10'}); res.end('{}'); return; }
    if (mode === 'over') { res.write(' '.repeat(16)); res.end('x'); return; }
    if (mode === 'exact') { res.end('"' + 'x'.repeat(14) + '"'); return; }
    if (mode === 'bad') { res.end('not JSON'); return; }
    if (mode === 'http-error') { res.writeHead(409, {'X-Correlation-Id':'server-corr'}); res.end('{"ok":false,"code":"outcome_unknown"}'); return; }
    res.end('{"ok":true}');
  });
  server.on('connection', socket => {sockets.add(socket); socket.once('close', () => sockets.delete(socket));});
  t.after(() => {for (const socket of sockets) socket.destroy(); return new Promise(resolve => server.close(resolve));});
  try {
    await new Promise((resolve, reject) => {server.once('error', reject); server.listen(0, '127.0.0.1', resolve);});
  } catch (error) {
    if (['EPERM', 'EACCES'].includes(error.code) && process.env.REQUIRE_LOCAL_HTTP !== '1') {
      t.skip(`Local HTTP bind unavailable (${error.code}); rerun REQUIRE_LOCAL_HTTP=1 node --test electron/json-request.test.cjs`);
      return;
    }
    throw error;
  }
  const seam = mainSeam(http, {maxBytes:16, timeoutMs:120});
  seam.context.backendPort = server.address().port;
  const invoke = mode => seam.invoke('POST', {}, {responseEnvelope:true, correlationId:mode, retries:5});
  for (const mode of ['headers', 'body', 'trickle', 'declared-short-body']) {
    const result = await invoke(mode);
    assert.equal(result.kind, 'connection-error', mode);
    assert.ok(['JSON_REQUEST_TIMEOUT', 'ECONNRESET'].includes(result.code), mode);
    assert.equal(writes.get(mode), 1);
  }
  for (const mode of ['declared-large', 'over']) assert.equal((await invoke(mode)).code, 'JSON_RESPONSE_TOO_LARGE');
  assert.equal((await invoke('exact')).text.length, 16);
  assert.equal(JSON.parse((await invoke('ok')).text).ok, true);
  await assert.rejects(seam.invoke('POST', {}, {correlationId:'bad'}), {code:'INVALID_JSON_RESPONSE'});
  const larger = mainSeam(http, {maxBytes:64, timeoutMs:120});
  larger.context.backendPort = server.address().port;
  const result = await larger.invoke('POST', {}, {responseEnvelope:true, correlationId:'http-error'});
  assert.equal(result.status, 409);
  assert.equal(result.correlationId, 'server-corr');
  assert.deepEqual(JSON.parse(result.text), {ok:false, code:'outcome_unknown'});
});
