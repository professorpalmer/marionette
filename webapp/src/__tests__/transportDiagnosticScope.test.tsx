import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ConversationHeader from '../components/conversation/ConversationHeader';
import { postJSON } from '../lib/transport';
import { getActiveDiagnostic, resetDiagnosticBus } from '../lib/operationalDiagnosticBus';
import { useOperationalDiagnostic } from '../lib/useOperationalDiagnostic';

const handshake = JSON.stringify({ok:true,protocol_version:1,endpoint_id:"test-endpoint",boot_id:"test-boot",capabilities:["endpoint_fence_v1"]});

function Header({ sessionId, repo }: { sessionId?: string; repo?: string }) {
  const diag = useOperationalDiagnostic({ sessionId, repo });
  return <ConversationHeader pillStatus={diag?.severity === 'error' ? 'error' : 'idle'}
    detail={diag?.summary} correlationId={diag?.correlationId}
    recoveryAction={diag && diag.recovery.kind !== 'none' ? { label: diag.recovery.label, onClick() {} } : undefined} />;
}
afterEach(() => { cleanup(); resetDiagnosticBus(); vi.unstubAllGlobals(); Reflect.deleteProperty(window, 'harnessIPC'); });

for (const mode of ['web', 'desktop']) {
  describe(mode, () => {
    function respond(status: number, text: string) {
      if (mode === 'web') vi.stubGlobal('fetch', vi.fn(async path => path === '/api/endpoint' ? new Response(handshake,{status:200}) : new Response(text, {status, headers: {'X-Correlation-Id': 'request-A'}})));
      else Object.defineProperty(window, 'harnessIPC', {configurable: true, value: {endpointHeaders:true,requestJSON: async (_method: string, path: string) => path === '/api/endpoint' ? {kind:'response',status:200,text:handshake,correlationId:''} : ({kind: 'response', status, text, correlationId: 'request-A'})}});
    }
    it.each([400, 409, 422])('keeps a known action %i beside its control without poisoning the header', async status => {
      respond(status, JSON.stringify({error: 'Worktree has uncommitted changes'}));
      const view = render(<Header sessionId="B" repo="/B" />);
      await act(async () => {
        await expect(postJSON('/api/worktrees/remove', {repo: '/A'})).rejects.toMatchObject({status, message: 'Worktree has uncommitted changes'});
      });
      expect(getActiveDiagnostic()).toBeNull();
      expect(screen.queryByText('Error')).toBeNull();
      expect(screen.queryByText('Retry')).toBeNull();
      view.rerender(<Header sessionId="A" repo="/A" />);
      expect(screen.queryByText('Error')).toBeNull();
    });
    it.each([401, 429, 503])('retains operational status %i', async status => {
      respond(status, '{"error":"request refused"}');
      render(<Header sessionId="A" repo="/A" />);
      await act(async () => { await expect(postJSON('/api/worktrees/max', {repo: '/A'})).rejects.toMatchObject({status}); });
      expect(getActiveDiagnostic()?.severity).toBe('error');
      expect(screen.getByText('Error')).toBeTruthy();
      expect(screen.getByText('Retry')).toBeTruthy();
    });
    it('filters a late scoped failure on the actual bus and header', async () => {
      let release: () => void = () => {};
      const held = new Promise<void>(resolve => { release = resolve; });
      const envelope = {kind: 'response', status:500, text:'{"error":"server failed"}', correlationId:'request-A'};
      if (mode === 'web') vi.stubGlobal('fetch', async path => { if (path === '/api/endpoint') return new Response(handshake,{status:200}); await held; return new Response(envelope.text, {status:500, headers:{'X-Correlation-Id':'request-A'}}); });
      else Object.defineProperty(window, 'harnessIPC', {configurable:true, value:{endpointHeaders:true,requestJSON:async (_method: string, path: string) => { if (path === "/api/endpoint") return {kind:"response",status:200,text:handshake,correlationId:""}; await held; return envelope; }}});
      const view = render(<Header sessionId="A" repo="/A" />);
      const pending = postJSON('/api/worktrees/max?session=A', {repo:'/A'});
      view.rerender(<Header sessionId="B" repo="/B" />);
      await act(async () => { release(); await expect(pending).rejects.toMatchObject({status:500}); });
      expect(getActiveDiagnostic()).toMatchObject({sessionId:'A', repo:'/A', correlationId:'request-A'});
      expect(screen.queryByText('Error')).toBeNull();
      expect(screen.queryByText('Retry')).toBeNull();
      view.rerender(<Header sessionId="A" repo="/A" />);
      expect(screen.getByText('Error')).toBeTruthy();
      view.rerender(<Header />);
      expect(screen.queryByText('Error')).toBeNull();
    });
  });
}
