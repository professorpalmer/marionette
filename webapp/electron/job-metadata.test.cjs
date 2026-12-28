const {test} = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const {PassThrough} = require('node:stream');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const {MAX_JSON_BYTES, JSON_TIMEOUT_MS} = require('./json-request.cjs');

const routes = [
  ['GET', '/api/jobs/metadata', 64 * 1024],
  ['GET', '/api/jobs/metadata/detail', 16 * 1024 * 1024],
  ['GET', '/api/jobs/metadata/local', 32 * 1024],
  ['GET', '/api/jobs/metadata/local/detail', 32 * 1024],
  ['GET', '/api/jobs/metadata/view', 16 * 1024],
  ['POST', '/api/jobs/metadata/pins', 64 * 1024],
  ['POST', '/api/jobs/metadata/view/refresh', 16 * 1024],
];
function seam(http, overrides) {
  const handlers = new Map(), selected = [];
  const source = fs.readFileSync(path.join(__dirname, 'main.cjs'), 'utf8');
  const context = vm.createContext({http, Buffer, setTimeout, clearTimeout,
    backendPort:32123, harnessToken:'main-owned', startInFlight:null,
    tryRefreshBackendPortFromMarker() {throw new Error('metadata must not enter legacy retry wait');},
    require(name) {
      const mod = require(path.resolve(__dirname, name));
      if (name !== './json-request.cjs') return mod;
      return {...mod, requestJSONOnce(options, body, deps) {
        selected.push({...deps});
        return mod.requestJSONOnce(options, body, {...deps, ...overrides});
      }};
    },
    ipcMain:{handle:(name, fn) => handlers.set(name, fn), on(){}},
  });
  vm.runInContext(source.slice(source.indexOf('function authToken()'), source.indexOf('ipcMain.handle("secrets:save"')), context);
  return {context, selected, invoke(method, apiPath, body, options = {}) {
    const fn = handlers.get(`harness:${method === 'GET' ? 'getJSON' : 'postJSON'}`);
    return fn({}, apiPath, ...(method === 'GET' ? [{responseEnvelope:true, ...options}] : [body, {responseEnvelope:true, ...options}]));
  }};
}
function jsonBytes(size) {return Buffer.from('"' + 'é'.repeat((size - 2) / 2) + '"');}

for (const [method, apiPath, cap] of routes) {
  for (const declared of [true, false]) {
  }
}

for (const [method, apiPath, cap] of routes) {
}

for (const apiPath of ['/api/jobs/metadata/pins', '/api/jobs/metadata/view/refresh']) {
}

for (const apiPath of [
  '/api/jobs/metadata-extra', '/api/jobs/metadata/', '/api/jobs/metadata/detail/extra',
  '/api/jobs/%6detadata', '/api/other/../jobs/metadata', '/api/sessions/history?next=/api/jobs/metadata',
]) {
}

for (const method of ['GET', 'POST']) {
  for (const stage of ['headers', 'body', 'endless chunks']) {
  }
}

for (const method of ['GET', 'POST']) {
}

test('real loopback metadata bounds through actual main IPC', {timeout:10000}, async t => {
  const http = require('node:http');
  const received = [], sockets = new Set();
  const server = http.createServer((req, res) => {
    const call = {url:req.url, method:req.method, headers:req.headers, bytes:0};
    received.push(call);
    req.on('data', chunk => {call.bytes += chunk.length;});
    req.on('end', () => {
      const mode = req.headers['x-correlation-id'];
      const cap = Number(new URL(req.url, 'http://localhost').searchParams.get('cap'));
      if (mode === 'headers') return;
      if (mode === 'trickle') {
        res.writeHead(200, {'Content-Type':'application/json'});
        res.write('{');
        const interval = setInterval(() => res.write(' '), 5);
        res.on('close', () => clearInterval(interval));
        return;
      }
      if (mode === 'declared') {
        res.writeHead(200, {'Content-Length':String(cap + 1)});
        res.flushHeaders();
        return;
      }
      if (mode === 'chunked') {
        res.writeHead(200, {'Transfer-Encoding':'chunked'});
        res.write(Buffer.alloc(cap, 32));
        res.end('x');
        return;
      }
      const body = jsonBytes(cap);
      res.writeHead(200, {'Content-Length':body.length, 'X-Correlation-Id':'loopback-correlation'});
      res.write(body.subarray(0, 2));
      res.end(body.subarray(2));
    });
  });
  server.on('connection', socket => {sockets.add(socket); socket.on('close', () => sockets.delete(socket));});
  t.after(() => {for (const socket of sockets) socket.destroy(); return new Promise(resolve => server.close(resolve));});
  try {
    await new Promise((resolve, reject) => {server.once('error', reject); server.listen(0, '127.0.0.1', resolve);});
  } catch (error) {
    if (['EPERM', 'EACCES'].includes(error.code) && process.env.REQUIRE_LOCAL_HTTP !== '1') {
      t.skip(`Local HTTP bind unavailable (${error.code}); rerun REQUIRE_LOCAL_HTTP=1 node --test webapp/electron/job-metadata.test.cjs`);
      return;
    }
    throw error;
  }
  const actual = seam(http);
  actual.context.backendPort = server.address().port;
  for (const [method, apiPath, cap] of routes) {
    for (const mode of ['declared', 'chunked', 'exact']) {
      const count = received.length;
      const result = await actual.invoke(method, `${apiPath}?cap=${cap}`, method === 'POST' ? 'é'.repeat((64 * 1024 - 2) / 2) : undefined, {
        correlationId:mode,
        identityHeaders:{'X-Harness-Protocol':'1', 'X-Harness-Endpoint':'endpoint', 'X-Harness-Boot':'boot', 'X-Harness-Token':'forbidden'},
      });
      assert.equal(received.length, count + 1);
      if (mode === 'exact') {
        assert.equal(Buffer.byteLength(result.text), cap);
        assert.equal(result.correlationId, 'loopback-correlation');
        assert.equal(JSON.parse(result.text), 'é'.repeat((cap - 2) / 2));
      } else assert.equal(result.code, 'JSON_RESPONSE_TOO_LARGE');
      const call = received.at(-1);
      assert.equal(call.headers['x-harness-token'], 'main-owned');
      assert.equal(call.headers['x-harness-endpoint'], 'endpoint');
      assert.equal(call.headers['x-harness-boot'], 'boot');
      assert.equal(call.headers['x-harness-protocol'], '1');
      assert.equal(call.bytes, method === 'POST' ? 64 * 1024 : 0);
      assert.equal(actual.selected.at(-1).timeoutMs, 30000);
    }
  }
  const short = seam(http, {timeoutMs:80});
  short.context.backendPort = server.address().port;
  for (const mode of ['headers', 'trickle']) {
    const count = received.length;
    const result = await short.invoke('POST', '/api/jobs/metadata/view/refresh', {}, {correlationId:mode, retries:20});
    assert.equal(result.code, 'JSON_REQUEST_TIMEOUT');
    assert.match(result.message, /write may have completed/);
    assert.equal(short.selected.at(-1).timeoutMs, 30000);
    assert.equal(received.length, count + 1, 'refresh executed once');
  }
  const count = received.length;
  assert.equal((await actual.invoke('POST', '/api/jobs/metadata/view/refresh', 'é'.repeat(32 * 1024))).code, 'JSON_REQUEST_TOO_LARGE');
  assert.equal(received.length, count, 'oversized request never reaches loopback');
});

for (const [method, apiPath, cap] of routes) {
  for (const routedPath of [apiPath + ';ignored?scope=all', '/' + apiPath]) {
  }
}
