import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SchedulesPane from '../components/SchedulesPane';
import { api, type ScheduleInfo } from '../lib/api';

vi.mock('../lib/api', () => ({ api: {
  getSchedules: vi.fn(), addSchedule: vi.fn(), updateSchedule: vi.fn(),
  enableSchedule: vi.fn(), disableSchedule: vi.fn(), runScheduleNow: vi.fn(), getScheduleHistory: vi.fn(),
} }));
const schedule: ScheduleInfo = { id: 'a', name: 'Daily', objective: 'Inspect', cron: '0 9 * * *', repo: '/project', enabled: true, timezone: 'UTC', revision: 0 };
beforeEach(() => { vi.resetAllMocks(); vi.mocked(api.getSchedules).mockResolvedValue({ schedules: [schedule] }); });

describe('SchedulesPane workflow', () => {
  it('creates an explicitly scoped schedule and blocks duplicate submits', async () => {
    let finish: (value: ScheduleInfo) => void = () => {};
    vi.mocked(api.addSchedule).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    render(<SchedulesPane />);
    fireEvent.click(await screen.findByRole('button', { name: 'Create schedule' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New' } });
    fireEvent.change(screen.getByLabelText('Objective'), { target: { value: 'Check' } });
    fireEvent.change(screen.getByLabelText('Project path'), { target: { value: '/explicit' } });
    fireEvent.change(screen.getByLabelText('Driver'), { target: { value: 'openai/gpt-5-nano' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
    fireEvent.click(screen.getByRole('button', { name: 'Saving schedule…' }));
    expect(api.addSchedule).toHaveBeenCalledTimes(1);
    expect(api.addSchedule).toHaveBeenCalledWith(expect.objectContaining({ repo: '/explicit', name: 'New' }));
    await act(async () => finish({ ...schedule, name: 'New' }));
    expect(await screen.findByText('Schedule created')).toBeTruthy();
  });
  it('reports terminal run failures rather than saying started', async () => {
    vi.mocked(api.runScheduleNow).mockResolvedValue({ ok: false, run: { id: 'r', status: 'refused', halt_reason: 'Workspace missing' } });
    render(<SchedulesPane />);
    fireEvent.click(await screen.findByRole('button', { name: 'Run Daily now' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Workspace missing');
    expect(screen.queryByText('Run started')).toBeNull();
  });
  it('keeps the row while pause is pending and refreshes after success', async () => {
    vi.mocked(api.disableSchedule).mockResolvedValue({ ...schedule, enabled: false, revision: 1 });
    render(<SchedulesPane />);
    fireEvent.click(await screen.findByRole('button', { name: 'Pause Daily' }));
    await waitFor(() => expect(api.disableSchedule).toHaveBeenCalledWith('a', 0));
    expect(await screen.findByText('Schedule paused')).toBeTruthy();
  });
});

it('shows a load failure with a working refresh path, without claiming an empty list', async () => {
  vi.mocked(api.getSchedules).mockRejectedValueOnce(new Error('Offline'));
  render(<SchedulesPane />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Offline');
  expect(screen.queryByText(/No schedules configured/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Refresh schedules' }));
  expect(await screen.findByRole('heading', { name: 'Daily' })).toBeTruthy();
});

it('reloads the saved revision explicitly after an edit conflict', async () => {
  vi.mocked(api.getSchedules).mockResolvedValueOnce({ schedules: [schedule] });
  vi.mocked(api.getSchedules).mockResolvedValue({ schedules: [{ ...schedule, name: 'Latest', revision: 1 }] });
  vi.mocked(api.updateSchedule).mockRejectedValueOnce({ error: 'Schedule changed; reload' });
  vi.mocked(api.updateSchedule).mockResolvedValue({ ...schedule, name: 'Latest', revision: 2 });
  render(<SchedulesPane />);
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Daily' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
  await screen.findByRole('heading', { name: 'Latest' });
  fireEvent.click(screen.getByRole('button', { name: 'Reload saved values' }));
  expect(screen.getByLabelText('Name')).toHaveValue('Latest');
  fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
  await screen.findByText('Schedule updated');
  expect(api.updateSchedule).toHaveBeenLastCalledWith('a', expect.objectContaining({ revision: 1 }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Create schedule' })).toHaveFocus());
});

it('reuses the create request key after an uncertain response', async () => {
  vi.mocked(api.addSchedule).mockRejectedValueOnce(new Error('Connection lost'));
  vi.mocked(api.addSchedule).mockResolvedValue(schedule);
  render(<SchedulesPane />);
  fireEvent.click(screen.getByRole('button', { name: 'Create schedule' }));
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New' } });
  fireEvent.change(screen.getByLabelText('Objective'), { target: { value: 'Check' } });
  fireEvent.change(screen.getByLabelText('Project path'), { target: { value: '/explicit' } });
  fireEvent.change(screen.getByLabelText('Driver'), { target: { value: 'openai/gpt-5-nano' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
  await screen.findByRole('alert');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Save schedule' })).not.toBeDisabled());
  fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
  await screen.findByText('Schedule created');
  const calls = vi.mocked(api.addSchedule).mock.calls;
  expect(calls[0][0].request_id).toBeTruthy();
  expect(calls[1][0].request_id).toBe(calls[0][0].request_id);
});

it.each([true, false])('can cancel an active manual run when recurrence enabled=%s', async enabled => {
  vi.mocked(api.getSchedules).mockResolvedValue({ schedules: [{ ...schedule, enabled }] });
  let finish: (value: Awaited<ReturnType<typeof api.runScheduleNow>>) => void = () => {};
  vi.mocked(api.runScheduleNow).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  vi.mocked(api.disableSchedule).mockResolvedValue({ ...schedule, enabled: false, revision: 1 });
  render(<SchedulesPane />);
  fireEvent.click(await screen.findByRole('button', { name: 'Run Daily now' }));
  const pause = screen.getByRole('button', { name: enabled ? 'Pause Daily' : 'Cancel run for Daily' });
  expect(pause).not.toBeDisabled();
  fireEvent.click(pause);
  expect(await screen.findByText('Schedule paused; cancellation requested')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Run Daily now' })).toBeDisabled();
  await act(async () => finish({ ok: false, run: { id: 'r', status: 'cancelled', halt_reason: 'cancelled' } }));
  expect(await screen.findByRole('alert')).toHaveTextContent('cancelled');
});
