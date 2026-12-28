const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const {EventEmitter} = require('node:events');
const {PassThrough} = require('node:stream');
const {startImageRequest, registerImageBridge, MAX_IMAGE_BYTES} = require('./image-bridge.cjs');
const identity = {'X-Harness-Protocol':'1','X-Harness-Endpoint':'endpoint','X-Harness-Boot':'boot','X-Harness-Token':'evil','X-Harness-Device-Token':'evil', Other:'evil'};
const backend = {port:7788, token:'main-secret'};
function fakeHTTP({status=200, headers={'content-type':'image/png'}, body=Buffer.from([1,2,3]), hang=false}={}) {
  let options, req, res;
  const request = (opts, callback) => {
    options=opts;
    req=new EventEmitter(); req.destroyed=false; req.destroy=()=>{req.destroyed=true;};
    req.end=()=>queueMicrotask(()=>{
      res=Object.assign(new PassThrough(), {statusCode:status, headers});
      callback(res);
      if (!hang && !res.destroyed) res.end(body);
    });
    return req;
  };
  return {request, get options(){return options;}, get req(){return req;}, get res(){return res;}};
}
for (const path of ['http://127.0.0.1:7788/api/image?path=x','http://evil/api/image?path=x','//evil/api/image?path=x','/api/other?path=x','/api/a/../image?path=x','/api/image?path=x&token=x','/api/image?path=x&path=y','/api/image?path=x&_r=1&_r=2','/api/image?path=','/api/image?path=%00','/api/image?path=x#x','/api/image?path=%ZZ']) {
}
function ipcFixture() {
  const handlers=new Map(); const ipc=new EventEmitter(); ipc.handle=(name,fn)=>handlers.set(name,fn);
  let current=backend;
  const fakes=[];
  registerImageBridge(ipc,{getBackend:()=>current,isAllowedSender:e=>e.allowed===true && !e.sender.isDestroyed(),start:opts=>{
    const fake=fakeHTTP({hang:true}); fakes.push(fake); return startImageRequest({...opts,request:fake.request});
  }});
  const sender=()=>Object.assign(new EventEmitter(), {isDestroyed(){return this.dead===true;}});
  return {ipc,handlers,sender,fakes,setBackend:value=>{current=value;}};
}
test('sender, port and duplicate ID validation happen before another HTTP request', async () => {
  const f=ipcFixture(),sender=f.sender(), request=f.handlers.get('harness:requestImage');
  assert.equal((await request({sender,allowed:false},'image-1','/api/image?path=x',identity,7788)).code,'request');
  assert.equal((await request({sender,allowed:true},'image-1','/api/image?path=x',identity,7799)).code,'stale');
  const pending=request({sender,allowed:true},'image-1','/api/image?path=x',identity,7788);
  assert.equal((await request({sender,allowed:true},'image-1','/api/image?path=x',identity,7788)).code,'request');
  assert.equal(f.fakes.length,1);
  f.setBackend({...backend,port:7799}); f.ipc.emit('harness:cancelImage',{sender,allowed:true},'image-1');
  assert.equal((await pending).code,'stale');
});

test('real loopback HTTP bytes, redirect refusal, timeout and socket abort', async t => {
  const http=require('node:http');
  let redirected=0, closed=0;
  const server=http.createServer((req,res)=>{
    const mode=new URL(req.url,'http://local').searchParams.get('path');
    assert.equal(req.headers['x-harness-token'],'main-secret');
    assert.equal(req.headers['x-harness-boot'],'boot');
    if(mode==='redirect') { res.writeHead(302,{Location:'/redirected'});res.end('private');return; }
    if(req.url==='/redirected') redirected++;
    if(mode==='hang') { req.on('close',()=>closed++); return; }
    res.writeHead(200,{'Content-Type':'image/png'}); res.end(Buffer.from([0,255,128,42]));
  });
  try {
    await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
  } catch(error) {
    if(error.code==='EPERM' || error.code==='EACCES') {t.skip(`Loopback bind denied: ${error.code}; parent must run unsandboxed`);return;}
    throw error;
  }
  t.after(()=>{server.closeAllConnections();server.close();});
  const options={identity,backend:{...backend,port:server.address().port}};
  const result=await startImageRequest({...options,path:'/api/image?path=bytes'}).promise;
  assert.deepEqual(result.bytes,new Uint8Array([0,255,128,42]));
  assert.equal((await startImageRequest({...options,path:'/api/image?path=redirect'}).promise).status,302);
  assert.equal(redirected,0);
  assert.equal((await startImageRequest({...options,path:'/api/image?path=hang',timeoutMs:30}).promise).code,'timeout');
  const pending=startImageRequest({...options,path:'/api/image?path=hang'});
  await new Promise(resolve=>setTimeout(resolve,20));pending.cancel();assert.equal((await pending.promise).code,'aborted');
  await new Promise(resolve=>setTimeout(resolve,20));assert.equal(closed,2);
});
