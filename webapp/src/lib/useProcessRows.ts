/** Polling hooks for the Processes pane and the composer chip. */
import { useEffect, useRef, useState } from "react";
import { listProcesses, type ProcessRow } from "./processes";

/** Poll fast while a command runs, slower to find new ones. */
const LIST_POLL_RUNNING_MS = 1000;
const LIST_POLL_IDLE_MS = 3000;

/**
 * Run `fn` now and each `ms` while `active`, but not while the window is hidden.
 * A change of `restartKey` (the chat) runs it at once again.
 */
export function useVisibleInterval(fn: () => void, ms: number, active: boolean, restartKey = ""): void {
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
  }, [ms, active, restartKey]);
}

export function useProcessRows(sessionId: string): { rows: ProcessRow[]; loaded: boolean; error: string } {
  const [state, setState] = useState<{ rows: ProcessRow[]; loaded: boolean; error: string; sid: string }>(
    { rows: [], loaded: false, error: "", sid: sessionId },
  );
  const current = state.sid === sessionId ? state : { rows: [], loaded: false, error: "", sid: sessionId };
  // Only the newest request of the open chat may set the state: a slow reply
  // of an older poll or of the chat before a switch arrives late.
  const latest = useRef({ seq: 0, sid: sessionId });
  latest.current.sid = sessionId;
  useVisibleInterval(() => {
    if (!sessionId) return;
    const seq = ++latest.current.seq;
    const fresh = () => latest.current.seq === seq && latest.current.sid === sessionId;
    listProcesses(sessionId).then(
      (reply) => {
        if (fresh()) setState({ rows: reply.processes ?? [], loaded: true, error: "", sid: sessionId });
      },
      (err: unknown) => {
        if (fresh()) {
          setState((prev) => ({
            rows: prev.sid === sessionId ? prev.rows : [],
            loaded: true,
            sid: sessionId,
            error: err instanceof Error ? err.message : "Could not read processes",
          }));
        }
      },
    );
  }, current.rows.some((r) => r.running) ? LIST_POLL_RUNNING_MS : LIST_POLL_IDLE_MS, Boolean(sessionId), sessionId);
  return current;
}

