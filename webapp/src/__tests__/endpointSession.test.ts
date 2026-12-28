import { describe, it, expect } from 'vitest';
import { EndpointSessionClient } from '../lib/endpointSession';
const identity = (boot = 'a') => ({ok:true, protocol_version:1, endpoint_id:'endpoint', boot_id:boot, capabilities:['endpoint_fence_v1','session_replay_fence_v1']});
const reply = (status: number, body: unknown) => ({kind:'response' as const, status, text:JSON.stringify(body), correlationId:''});
describe('endpoint session identity', () => {
  it('scopes opaque stream cursors to endpoint boot and explicit session', async () => {
    const client = new EndpointSessionClient();
    const a = await client.connect(async()=>reply(200,identity()));
    const first = client.prepare('/api/session/events?session=s&since=99&generation=5',a);
    expect(first.path).not.toContain('generation'); expect(first.path).toContain('since=0');
    client.accept(first,{session_id:'s',stream_id:'opaque',cursor:4,events:[]});
    expect(client.prepare('/api/session/events?session=s&since=4',a).path).toContain('stream_id=opaque');
    expect(client.prepare('/api/session/events?session=other&since=4',a).path).toContain('since=0');
    expect(()=>client.prepare('/api/session/events',a)).toThrow(/session/i);
    client.invalidate(a);
    const b = await client.connect(async()=>reply(200,identity('b')));
    expect(client.prepare('/api/session/events?session=s&since=4',b).path).toContain('since=0');
    expect(()=>client.accept(first,{session_id:'s',stream_id:'old'})).toThrow();
  });
});
