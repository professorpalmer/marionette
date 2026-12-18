/** Polling hooks for the Processes pane and the composer chip. */
import { useEffect, useRef, useState } from "react";
import { listProcesses, type ProcessRow } from "./processes";

/** Poll fast while a command runs, slower to find new ones. */
const LIST_POLL_RUNNING_MS = 1000;
const LIST_POLL_IDLE_MS = 3000;

/** Run `fn` now and each `ms` while `active`, but not while the window is hidden. */
export function useVisibleInterval(fn: () => void, ms: number, active: boolean): void {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    const tick = () => {
      if (!document.hidden) ref.current();
    };
    tick();
    const id = window.setInterval(tick, ms);
    return () => window.clearInterval(id);
  }, [ms, active]);
}

export function useProcessRows(sessionId: string): { rows: ProcessRow[]; loaded: boolean; error: string } {
  const [state, setState] = useState<{ rows: ProcessRow[]; loaded: boolean; error: string; sid: string }>(
    { rows: [], loaded: false, error: "", sid: sessionId },
  );
  const current = state.sid === sessionId ? state : { rows: [], loaded: false, error: "", sid: sessionId };
  useVisibleInterval(() => {
    if (!sessionId) return;
    listProcesses(sessionId).then(
      (reply) => setState({ rows: reply.processes ?? [], loaded: true, error: "", sid: sessionId }),
      (err: unknown) => setState((prev) => ({ ...prev, loaded: true, sid: sessionId, error: err instanceof Error ? err.message : "Could not read processes" })),
    );
  }, current.rows.some((r) => r.running) ? LIST_POLL_RUNNING_MS : LIST_POLL_IDLE_MS, Boolean(sessionId));
  return current;
}

