import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import EncryptedSessions from '../components/EncryptedSessions';

let bridge: unknown;
let backend: Record<string, boolean> = { configured: false, enabled: false, unlocked: false };
vi.mock('../lib/transport', () => ({
  getHarnessIpc: () => bridge,
  getJSON: async () => backend,
}));

// Fixture only, not a real recovery code.
const fixtureCode = 'AAAA-BBBB-CCCC-DDDD-EEEE-FFFF';
let keys: Record<string, unknown> = { configured: false, enabled: false, protection: 'os', keyAvailable: false };
const seal = {
  status: vi.fn(async () => ({ ok: true, ...keys })),
  enable: vi.fn(async () => {
    keys = { ...keys, configured: true, enabled: true, keyAvailable: true };
    backend = { configured: true, enabled: true, unlocked: true };
    return { ok: true, recoveryCode: fixtureCode };
  }),
  disable: vi.fn(async () => { keys = { ...keys, enabled: false }; return { ok: true }; }),
  setStrict: vi.fn(async (strict: boolean) => { keys = { ...keys, strict }; return { ok: true }; }),
  recover: vi.fn(async () => ({ ok: false, code: 'SEAL_RECOVERY_REJECTED', error: 'The recovery code is not correct.' })),
};

beforeEach(() => {
  keys = { configured: false, enabled: false, protection: 'os', keyAvailable: false };
  backend = { configured: false, enabled: false, unlocked: false };
  bridge = { seal };
  Object.values(seal).forEach((fn) => fn.mockClear());
});

async function mount() {
  await act(async () => { render(<EncryptedSessions />); });
}

describe('Encrypted sessions', () => {
  it('needs the desktop bridge', async () => {
    bridge = {};
    await mount();
    expect(screen.getByText(/need the desktop app/)).toBeInTheDocument();
  });

  it('offers no switch without an OS key store', async () => {
    keys = { ...keys, protection: 'none' };
    await mount();
    expect(screen.getByText(/no OS key store/)).toBeInTheDocument();
    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  });

  it('shows the recovery code once after the first enable', async () => {
    await mount();
    await act(async () => { fireEvent.click(screen.getByRole('switch', { name: 'Encrypt new sessions' })); });
    expect(seal.enable).toHaveBeenCalledTimes(1);
    expect(screen.getByText(fixtureCode)).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Encrypt new sessions' })).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'I saved the code' }));
    expect(screen.queryByText(fixtureCode)).not.toBeInTheDocument();
  });

  it('offers unlock with the recovery code when the backend is locked', async () => {
    keys = { configured: true, enabled: true, protection: 'os', keyAvailable: false };
    backend = { configured: true, enabled: true, unlocked: false };
    await mount();
    expect(screen.getByText(/locked/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Recovery code'), { target: { value: 'wrong' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Unlock' })); });
    expect(seal.recover).toHaveBeenCalledWith('wrong');
    expect(screen.getByRole('alert')).toHaveTextContent('not correct');
  });

  it.each([
    [{}, 'Not encrypted'],
    [{ credentials_sealed: true }, 'Encrypted'],
    [{ credentials_sealed: true, credentials_locked: true }, 'Locked'],
  ])('says how the saved API keys are kept (%o)', async (extra, state) => {
    backend = { configured: true, enabled: false, unlocked: true, ...extra };
    await mount();
    expect(screen.getByText('Saved API keys')).toBeInTheDocument();
    expect(screen.getByText(state)).toBeInTheDocument();
  });

  it('makes a recovery code for the key that the app made by itself', async () => {
    keys = { configured: true, enabled: true, protection: 'os', keyAvailable: true, recoverable: false, strict: false };
    backend = { configured: true, enabled: true, unlocked: true };
    await mount();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Make a code' })); });
    expect(screen.getByText(fixtureCode)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Make a code' })).not.toBeInTheDocument();
  });

  it('shows and changes the strict switch while encryption is on', async () => {
    await mount();
    expect(screen.queryByRole('switch', { name: 'Strict encryption' })).not.toBeInTheDocument();
    keys = { configured: true, enabled: true, protection: 'os', keyAvailable: true, recoverable: true, strict: false };
    backend = { configured: true, enabled: true, unlocked: true };
    await mount();
    await act(async () => { fireEvent.click(screen.getByRole('switch', { name: 'Strict encryption' })); });
    expect(seal.setStrict).toHaveBeenCalledWith(true);
    expect(screen.getByRole('switch', { name: 'Strict encryption' })).toHaveAttribute('aria-checked', 'true');
  });

  it('asks for a recovery code only when one was made', async () => {
    keys = { ...keys, configured: true, recoverable: false };
    backend = { configured: true, enabled: false, unlocked: false, credentials_locked: true };
    await mount();
    expect(screen.queryByLabelText('Recovery code')).not.toBeInTheDocument();
    expect(screen.getByText(/enter your API keys again/)).toBeInTheDocument();
  });
});
