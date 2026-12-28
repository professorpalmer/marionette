// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import Conversation from '../components/Conversation';
import { api } from '../lib/api';
import { clearTranscriptCache } from '../components/conversation/transcriptCache';
import { clearComposerDraftCache } from '../components/conversation/composerDraftCache';
import { withEndpointDiscovery } from './endpointFixture';
import { getActiveDiagnostic, resetDiagnosticBus } from '../lib/operationalDiagnosticBus';

vi.mock('../components/PilotPicker', () => ({ default: () => null }));
vi.mock('../components/conversation/WorkspaceChip', () => ({ default: () => null }));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  clearTranscriptCache();
  clearComposerDraftCache();
  resetDiagnosticBus();
});

const jobId = 'local-command-lifecycle';
function receipt(status: 'running' | 'completed', id = jobId) {
  return {
    kind: 'action_result',
    data: {
      id: `action-${id}`, kind: 'run_command', job_id: id, status,
      command: 'echo lifecycle',
      ...(status === 'completed' ? { exit_code: 0, output: 'command finished', terminal_receipt: true } : {}),
    },
  };
}

async function mount(display: unknown[] = [{ type: 'message', role: 'user', text: 'prior turn' }]) {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
  let event: Parameters<typeof api.chat>[1] = () => { throw new Error('chat not started'); };
  let finishPoll: (result: Awaited<ReturnType<typeof api.getSwarmResults>>) => void = () => { throw new Error('poll not started'); };
  const poll = vi.spyOn(api, 'getSwarmResults').mockImplementation(() => new Promise(resolve => { finishPoll = resolve; }));
  const chat = vi.spyOn(api, 'chat').mockImplementation((_message, onEvent) => {
    event = onEvent;
    return () => {};
  });
  let activeSession = 'pending-A';
  vi.spyOn(api, 'readEventsSince').mockImplementation(async () => ({ session_id: activeSession, cursor: 0, events: [] }));
  vi.stubGlobal('fetch', withEndpointDiscovery(async input => {
    const path = String(input).split('?')[0];
    const payload = path === '/api/session/queue' ? { ok: true, session_id: activeSession, items: [], recovery: [] }
      : path === '/api/sessions/transcript' ? { history: [{ role: 'user', content: 'prior turn' }], display }
      : path === '/api/session/state' ? { state: 'idle', runners: {}, pending_swarms: false }
      : path === '/api/context/usage' ? { available: true, session_id: activeSession, total: 0, limit: 10000, categories: [] }
      : path === '/api/commands' ? { commands: [] }
      : path === '/api/swarm/live' ? []
      : path === '/api/workspace/files' ? { files: [], folders: [] } : {};
    return Response.json(payload);
  }));
  const props = { config: null, onArtifacts: () => {}, onJobChange: () => {} };
  const view = render(<Conversation {...props} activeSessionId={activeSession} />);
  await act(async () => { await Promise.resolve(); });
  const send = async () => {
    fireEvent.change(screen.getByPlaceholderText('Message the pilot...'), { target: { value: 'run lifecycle command' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send', exact: true })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Send', exact: true }));
  };
  await send();
  return {
    emit: async (...events: Parameters<typeof event>[0][]) => {
      await act(async () => { events.forEach(e => event(e)); });
      expect(getActiveDiagnostic()).toBeNull();
    },
    drain: async (...results: Awaited<ReturnType<typeof api.getSwarmResults>>['results']) => {
      await waitFor(() => expect(poll).toHaveBeenCalled());
      await act(async () => finishPoll({ results }));
    },
    switchTo: async (id: string) => {
      activeSession = id;
      view.rerender(<Conversation {...props} activeSessionId={id} />);
      await act(async () => { await Promise.resolve(); });
    },
    staleEvent: () => event,
    pendingDrain: async () => {
      await waitFor(() => expect(poll).toHaveBeenCalled());
      return finishPoll;
    },
    send,
    chat,
  };
}

const finalAnswer = { kind: 'message', data: { text: 'The lifecycle command finished successfully.' } };
const naturalDone = { kind: 'assistant_done', data: { stop_cause: 'natural' } };

function expectDone() {
  expect(screen.queryAllByText('Still working…')).toHaveLength(0);
  expect(screen.getByTestId('conversation-header')).toHaveAttribute('data-turn-status', 'done');
  expect(screen.queryByRole('button', { name: 'Stop', exact: true })).toBeNull();
  expect(screen.getByText(finalAnswer.data.text)).toBeTruthy();
}

it('reconciles a polled terminal command and rejects its delayed running receipt', async () => {
  const stream = await mount();
  await stream.emit(receipt('running'));
  await stream.emit(finalAnswer, naturalDone);
  await stream.drain(receipt('completed'));
  expectDone();
  await stream.emit(receipt('running'));
  expectDone();
});

it('keeps a different running command pending when its sibling completes in the terminal batch', async () => {
  const stream = await mount();
  await stream.emit(receipt('running'), receipt('running', 'local-command-sibling'));
  await stream.emit(receipt('completed'), finalAnswer, naturalDone);
  expect(screen.getAllByText('Still working…').length).toBeGreaterThan(0);
  await stream.drain(receipt('completed', 'local-command-sibling'));
  expectDone();
});
