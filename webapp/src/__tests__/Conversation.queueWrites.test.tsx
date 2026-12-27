// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import Conversation from '../components/Conversation';
import { api } from '../lib/api';
import { withEndpointDiscovery } from './endpointFixture';

vi.mock('../components/PilotPicker', () => ({ default: () => null }));
vi.mock('../components/conversation/WorkspaceChip', () => ({ default: () => null }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

type Row = { id: string; text: string; model?: string };

async function mount(items: Row[] = [], waiting: { steers?: Row[]; held_items?: Row[] } = {}) {
  vi.stubGlobal('fetch', withEndpointDiscovery(async (input) => {
    const path = String(input).split('?')[0];
    const payload = path === '/api/session/queue' ? { ok: true, session_id: 'queue-ui', items, ...waiting, recovery: [] }
      : path === '/api/sessions/transcript' ? { history: [{ role: 'user', content: 'saved prior turn' }], display: [{ type: 'message', role: 'user', text: 'saved prior turn' }] }
      : path === '/api/session/state' ? { state: 'idle', runners: [], pending_swarms: false }
      : path === '/api/commands' ? { commands: [] }
      : path === '/api/swarm/live' ? []
      : path === '/api/workspace/files' ? { files: [], folders: [] } : {};
    return Response.json(payload);
  }));
  render(<Conversation config={null} activeSessionId="queue-ui" onArtifacts={() => {}} onJobChange={() => {}} />);
  await act(async () => { await Promise.resolve(); });
  return screen.getByPlaceholderText('Message the pilot...');
}

it('retains draft during pending and rejected save, blocking duplicate clicks', async () => {
  let rejectSave: (error: Error) => void = () => { throw new Error('no pending save'); };
  const save = vi.spyOn(api, 'queueAdd').mockImplementation(() => new Promise((_resolve, reject) => { rejectSave = reject; }));
  const input = await mount();
  fireEvent.change(input, { target: { value: 'keep my draft' } });
  fireEvent.click(screen.getByRole('button', { name: 'Queue', exact: true }));
  expect(input).toHaveValue('keep my draft');
  fireEvent.click(screen.getByRole('button', { name: 'Queue', exact: true }));
  expect(save).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledWith('keep my draft', [], 'queue-ui', { original_text: 'keep my draft', documents: [], retry_key: expect.any(String) });
  await act(async () => rejectSave(new Error('Prompt queue was not saved.')));
  expect(input).toHaveValue('keep my draft');
  expect(screen.getByText('Prompt queue was not saved.')).toBeTruthy();
});

it('keeps queued rows visible after clear or removal fails', async () => {
  vi.spyOn(api, 'queueClear').mockRejectedValue(new Error('Clear was not saved.'));
  vi.spyOn(api, 'queueRemove').mockRejectedValue(new Error('Removal was not saved.'));
  await mount([{ id: 'a', text: 'keep first' }, { id: 'b', text: 'keep second' }]);
  await screen.findByText('keep first');
  fireEvent.click(screen.getByRole('button', { name: 'Clear all' }));
  await screen.findByText('Clear was not saved.');
  expect(screen.getByText('keep first')).toBeTruthy();
  expect(screen.getByText('keep second')).toBeTruthy();
  fireEvent.click(screen.getAllByTitle('Remove')[0]);
  await screen.findByText('Removal was not saved.');
  expect(screen.getByText('keep first')).toBeTruthy();
});

it('preserves text typed during a successful save', async () => {
  let complete: () => void = () => { throw new Error('no pending save'); };
  vi.spyOn(api, 'queueAdd').mockImplementation((text) => new Promise(resolve => {
    complete = () => resolve({ ok: true, item: { id: 'saved', text } });
  }));
  const input = await mount();
  fireEvent.change(input, { target: { value: 'first draft' } });
  fireEvent.click(screen.getByRole('button', { name: 'Queue', exact: true }));
  fireEvent.change(input, { target: { value: 'new draft while saving' } });
  await act(async () => complete());
  expect(input).toHaveValue('new draft while saving');
});

it('does not start the next turn when queue handoff fails', async () => {
  let finish: () => void = () => { throw new Error('no current stream'); };
  const chat = vi.spyOn(api, 'chat').mockImplementation((_message, onEvent, onDone) => {
    finish = () => { onEvent({ kind: 'assistant_done', data: {} }); onDone?.(); };
    return () => {};
  });
  const remove = vi.spyOn(api, 'queueHandoff').mockRejectedValue(new Error('Queue handoff failed.'));
  const swap = vi.spyOn(api, 'swapPilot').mockResolvedValue({ ok: true, deferred: false });
  const input = await mount([{ id: 'later', text: 'must stay queued', model: 'stub-oracle' }]);
  await screen.findByText('must stay queued');
  fireEvent.change(input, { target: { value: 'start current turn' } });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Send', exact: true })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Send', exact: true }));
  expect(chat).toHaveBeenCalledTimes(1);
  await act(async () => finish());
  await screen.findByText('Queue handoff failed.');
  expect(remove).toHaveBeenCalledWith('later', 'queue-ui');
  expect(swap).toHaveBeenCalledWith('stub-oracle', 'queue-ui');
  expect(chat).toHaveBeenCalledTimes(1);
  expect(screen.getByText('must stay queued')).toBeTruthy();
});


it('keyboard reorders the owned queue and retains rows when persistence fails', async () => {
  const reorder = vi.spyOn(api, 'queueReorder').mockRejectedValue(new Error('Queue reorder was not saved.'));
  await mount([{ id: 'a', text: 'first' }, { id: 'b', text: 'second' }]);
  const second = await screen.findByRole('button', { name: 'Edit waiting message: second' });
  second.focus();
  expect(second).toHaveFocus();
  fireEvent.keyDown(second, { key: 'ArrowUp', altKey: true });
  await waitFor(() => expect(reorder).toHaveBeenCalledWith(['b', 'a'], 'queue-ui'));
  await screen.findByText('Queue reorder was not saved.');
  expect(screen.getByRole('button', { name: 'Edit waiting message: first' })).toBeTruthy();
  expect(second).toHaveFocus();
});

it('clears deleted history and stops queue reads when the active session is explicitly cleared', async () => {
  vi.stubGlobal('fetch', withEndpointDiscovery(async (input) => {
    const path = String(input).split('?')[0];
    return Response.json(path === '/api/sessions/transcript'
      ? { history: [{ role: 'user', content: 'deleted session history' }], display: [{ type: 'message', role: 'user', text: 'deleted session history' }] }
      : path === '/api/session/state' ? { state: 'idle', runners: {}, pending_swarms: false }
      : path === '/api/swarm/live' ? [] : {});
  }));
  const list = vi.spyOn(api, 'queueList').mockResolvedValue({ ok: true, items: [], recovery: [], session_id: 'removed' });
  const props = { config: null, onArtifacts: () => {}, onJobChange: () => {} };
  const view = render(<Conversation {...props} activeSessionId="removed" />);
  await screen.findByText('deleted session history');
  const reads = list.mock.calls.length;
  view.rerender(<Conversation {...props} activeSessionId={null} />);
  await waitFor(() => expect(screen.queryByText('deleted session history')).toBeNull());
  expect(list).toHaveBeenCalledTimes(reads);
  expect(screen.queryByText('Active session changed. Queue refresh is pending.')).toBeNull();
});

it('does not paint a hop error when queueList returns another session id', async () => {
  vi.spyOn(api, 'queueList').mockResolvedValue({
    ok: true, items: [{ id: 'foreign', text: 'other session row' }], recovery: [], session_id: 'someone-else',
  });
  await mount();
  expect(screen.queryByText('Active session changed. Queue refresh is pending.')).toBeNull();
  expect(screen.queryByText('other session row')).toBeNull();
});

it('keeps the composer intact and refreshes a loading queue on the runner-ready event', async () => {
  let resolveRunnerReady: (value: Awaited<ReturnType<typeof api.readEventsSince>>) => void = () => {};
  let runnerReady = false;
  const queueRead = vi.spyOn(api, 'queueList').mockImplementation(async () => (
    runnerReady ? {
      ok: true,
      state: 'ready',
      available: true,
      session_id: 'queue-ui',
      items: [{ id: 'ready', text: 'ready without poll delay' }],
      recovery: [],
    } : { ok: true, state: 'loading', available: false, session_id: 'queue-ui' }
  ));
  vi.spyOn(api, 'readEventsSince').mockImplementationOnce(() => new Promise(resolve => {
    resolveRunnerReady = resolve;
  })).mockResolvedValue({ session_id: 'queue-ui', cursor: 1, events: [] });
  vi.spyOn(api, 'uploadImage').mockResolvedValue({ path: '/uploads/keep.png', name: 'keep.png' });
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:keep.png');

  const input = await mount([{ id: 'stale', text: 'must not be cleared by loading' }]);
  fireEvent.change(input, { target: { value: 'draft survives readiness' } });
  fireEvent.paste(input, {
    clipboardData: {
      items: [{ type: 'image/png', getAsFile: () => new File(['image'], 'keep.png', { type: 'image/png' }) }],
    },
  });
  await screen.findByTitle('Remove image');
  // Both thumbnail controls are reachable by keyboard and named for the file.
  expect(screen.getByRole('button', { name: 'Remove keep.png' })).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Preview keep.png' })).toBeTruthy();
  await waitFor(() => expect(queueRead).toHaveBeenCalledWith('queue-ui'));
  expect(screen.queryByText('No project session is ready yet. Open a workspace or pick a project session.')).toBeNull();

  runnerReady = true;
  await act(async () => resolveRunnerReady({
    session_id: 'queue-ui',
    cursor: 1,
    events: [{
      id: 1,
      kind: 'runners',
      session_id: 'queue-ui',
      data: { state: 'idle', runners: { 'queue-ui': 'idle' }, active_view_id: 'queue-ui' },
    }],
  }));

  await screen.findByText('ready without poll delay');
  expect(queueRead.mock.calls.length).toBeGreaterThanOrEqual(2);
  expect(input).toHaveValue('draft survives readiness');
  expect(screen.getByTitle('Remove image')).toBeTruthy();
  expect(screen.queryByText('No project session is ready yet. Open a workspace or pick a project session.')).toBeNull();
});

it('serializes queue discovery and pauses periodic reads while hidden', async () => {
  vi.useFakeTimers();
  let finish: (value: Awaited<ReturnType<typeof api.queueList>>) => void = () => {};
  const read = vi.spyOn(api, 'queueList').mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValue({ ok: true, session_id: 'queue-ui', items: [{ id: 'external', text: 'externally queued' }], recovery: [] });
  let hidden = false;
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden);
  try {
    await mount();
    await act(() => vi.advanceTimersByTimeAsync(12000));
    expect(read).toHaveBeenCalledTimes(1);
    await act(async () => finish({ ok: true, session_id: 'queue-ui', items: [], recovery: [] }));
    hidden = true;
    await act(() => vi.advanceTimersByTimeAsync(12000));
    expect(read).toHaveBeenCalledTimes(1);
    hidden = false;
    await act(async () => document.dispatchEvent(new Event('visibilitychange')));
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.getByText('externally queued')).toBeTruthy();
  } finally { cleanup(); vi.useRealTimers(); }
});

it('sends a message that a Stop kept, on one press', async () => {
  const chat = vi.spyOn(api, 'chat').mockImplementation(() => () => {});
  const item = { id: 'h1', input_id: 'h1', text: 'wrong room' };
  const sendNow = vi.spyOn(api, 'queueSendNow').mockResolvedValue({ ok: true, interrupted: false, item });
  const handoff = vi.spyOn(api, 'queueHandoff').mockResolvedValue({ ok: true, item: { ...item, handoff_token: 't' } });
  const input = await mount([], { held_items: [item, { id: 'h2', text: 'go back up' }] });
  await screen.findByText('2 not sent');
  fireEvent.change(input, { target: { value: 'my draft' } });
  // Nothing goes by itself.
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 100)); });
  expect(handoff).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Send: wrong room' }));
  await waitFor(() => expect(chat).toHaveBeenCalledTimes(1));
  expect(sendNow).toHaveBeenCalledWith('h1', 'queue-ui');
  expect(handoff).toHaveBeenCalledWith('h1', 'queue-ui');
  expect(chat.mock.calls[0][0]).toBe('wrong room');
  expect(input).toHaveValue('my draft');
});

it('sends a queued message in a running turn: the turn ends, then only this message starts', async () => {
  const finish: (() => void)[] = [];
  const chat = vi.spyOn(api, 'chat').mockImplementation((_message, onEvent, onDone) => {
    finish.push(() => { onEvent({ kind: 'assistant_done', data: { stop_cause: 'cancelled' } }); onDone?.(); });
    return () => {};
  });
  const item = { id: 's1', input_id: 's1', text: 'wrong room' };
  let reply: () => void = () => { throw new Error('no press'); };
  vi.spyOn(api, 'queueSendNow').mockImplementation(() => new Promise(resolve => {
    reply = () => resolve({ ok: true, interrupted: true, item });
  }));
  const handoff = vi.spyOn(api, 'queueHandoff').mockResolvedValue({ ok: true, item: { ...item, handoff_token: 't' } });
  const input = await mount([{ id: 'q1', text: 'later' }, item]);
  await screen.findByText('2 queued to send');
  fireEvent.change(input, { target: { value: 'play' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(chat).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: 'Send: wrong room' }));
  // The stream ends before the reply of the press.
  await act(async () => { finish[0](); await new Promise(resolve => setTimeout(resolve, 100)); });
  expect(handoff).not.toHaveBeenCalled();
  await act(async () => reply());
  await waitFor(() => expect(chat).toHaveBeenCalledTimes(2));
  expect(handoff.mock.calls[0][0]).toBe('s1');
});

it('shows a steer under the running work, and one press puts it into the turn', async () => {
  let onEvent: (ev: { kind: string; data?: unknown }) => void = () => {};
  vi.spyOn(api, 'chat').mockImplementation((_message, on) => { onEvent = on as typeof onEvent; return () => {}; });
  const steer = vi.spyOn(api, 'steerSession').mockResolvedValue({ ok: true, action: 'enqueue_steer', input_id: 's1' });
  const sendNow = vi.spyOn(api, 'queueSendNow').mockResolvedValue({ ok: true, interrupted: false, steer: true } as never);
  const waiting = { steers: [] as Row[] };
  const input = await mount([], waiting);
  fireEvent.change(input, { target: { value: 'play' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(api.chat).toHaveBeenCalledTimes(1));
  waiting.steers = [{ id: 's1', text: 'wrong room' }];
  fireEvent.change(input, { target: { value: 'wrong room' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(steer).toHaveBeenCalledTimes(1));
  const box = await screen.findByTestId('waiting-steers');
  expect(box).toHaveTextContent('wrong room');
  expect(screen.queryByTestId('steer-tag')).toBeNull();
  expect(input).toHaveValue('');
  expect(screen.queryByText(/queued to send/)).toBeNull();
  const button = screen.getByRole('button', { name: 'Send now' });
  fireEvent.click(button);
  expect(sendNow).toHaveBeenCalledWith('s1', 'queue-ui');
  expect(button).toBeDisabled();
  // The queue read still names it: the row of the stream is the only one.
  await act(async () => onEvent({ kind: 'steer', data: { text: 'wrong room', input_id: 's1' } }));
  expect(screen.queryByTestId('waiting-steers')).toBeNull();
  expect(screen.getAllByTestId('steer-note')).toHaveLength(1);
});

it('says nothing when a message is gone before the press', async () => {
  vi.spyOn(api, 'queueRemove').mockResolvedValue({ ok: false, id: 'a' });
  await mount([{ id: 'a', text: 'taken' }]);
  await screen.findByText('taken');
  fireEvent.click(screen.getByTitle('Remove'));
  await act(async () => { await Promise.resolve(); });
  expect(screen.queryByText(/not removed/)).toBeNull();
});
