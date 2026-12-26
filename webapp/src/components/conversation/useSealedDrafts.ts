/** The kept drafts of the encrypted sessions, one time at the start of the app. */
import { useEffect, type Dispatch, type RefObject, type SetStateAction } from "react";
import { getJSON, postJSON } from "../../lib/transport";
import { peekComposerDraft, takeSealedDrafts } from "./composerDraftCache";

function saveDraft(session: string, draft: unknown) {
  // A draft that does not reach the backend stays in memory.
  postJSON("/api/session/draft", { session, draft }).catch(() => undefined);
}

export function useSealedDrafts(activeSessionIdRef: RefObject<string | null>, setInput: Dispatch<SetStateAction<string>>) {
  useEffect(() => {
    let mounted = true;
    void (async () => {
      const reply = await getJSON<{ drafts?: Record<string, unknown>; locked?: boolean }>("/api/session/drafts");
      if (!mounted || !reply?.drafts || reply.locked) return;
      takeSealedDrafts(reply.drafts, saveDraft);
      const active = activeSessionIdRef.current;
      const kept = active ? peekComposerDraft(active) : "";
      if (kept) setInput((typed) => typed || kept);
    })().catch(() => undefined);
    return () => { mounted = false; };
  }, [activeSessionIdRef, setInput]);
}
