import { useLayoutEffect, useRef, useState } from "react";
import { getHarnessIpc } from "../lib/transport";
import { useTitlebarLeftPad } from "../lib/titlebarSafe";

interface ComputerState {
  sessionId: string;
  apps: { app_id: string; name: string }[];
  pending: boolean;
}
interface ComputerBridge {
  setComputerSession?: (sessionId: string) => Promise<void>;
  releaseComputerSession?: (sessionId: string) => Promise<void>;
  revokeComputerAccess?: () => Promise<void>;
  onComputerState?: (callback: (state: ComputerState) => void) => () => void;
  onOpenBrowser?: (callback: (sessionId: string) => void) => () => void;
}

export default function ComputerAccess({
  sessionId,
  onOpenBrowser,
  onStealSession,
}: {
  sessionId: string;
  onOpenBrowser: () => void;
  onStealSession?: (sessionId: string) => void;
}) {
  const [state, setState] = useState<ComputerState | null>(null);
  const ipc: ComputerBridge | undefined = getHarnessIpc();
  useLayoutEffect(() => {
    const off = ipc?.onComputerState?.(setState);
    void ipc?.setComputerSession?.(sessionId);
    return () => {
      off?.();
      void ipc?.releaseComputerSession?.(sessionId);
    };
  }, [ipc, sessionId]);
  useLayoutEffect(() => ipc?.onOpenBrowser?.(requestedSession => {
    if (requestedSession === sessionId) onOpenBrowser();
    else if (requestedSession && onStealSession) onStealSession(requestedSession);
  }), [ipc, sessionId, onOpenBrowser, onStealSession]);
  const shown = !!state && state.sessionId === sessionId && (state.pending || state.apps.length > 0);
  // The strip can be the first row of the window: its text starts past the macOS traffic lights.
  const stripRef = useRef<HTMLDivElement>(null);
  const leftPad = useTitlebarLeftPad(stripRef, shown);
  if (!shown || !state) return null;
  return <div ref={stripRef} role="status" style={{ paddingLeft: leftPad }} className="flex items-center justify-between gap-3 pr-4 py-2 text-sm bg-[var(--shell-chrome)] text-[var(--text-primary)] border-b border-[var(--shell-panel-border)]">
    <span>{state.pending ? "Computer access awaiting approval" : `Computer access: ${state.apps.map(app => app.name).join(", ")}`}</span>
    <button type="button" className="underline focus-visible:outline" onClick={() => { void ipc?.revokeComputerAccess?.(); }}>Stop computer control</button>
  </div>;
}
