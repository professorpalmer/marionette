import { afterEach, describe, expect, it, vi } from "vitest";
import {
  addComposerQuote,
  clearComposerDraftCache,
  dropComposerDraft,
  flushComposerQuoteStore,
  forgetComposerDraftMemory,
  noteSessionSeals,
  peekComposerDraft,
  peekComposerQuotes,
  setComposerQuoteReply,
  takeSealedDrafts,
  writeComposerDraft,
} from "../components/conversation/composerDraftCache";
import { api } from "../lib/api";
import { withEndpointDiscovery } from "./endpointFixture";

const STORE_KEY = "marionette.composerDrafts.v1";
const stored = () => localStorage.getItem(STORE_KEY) || "";

afterEach(() => {
  clearComposerDraftCache();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("composer draft store", () => {
  it("gives a draft back after a reload", () => {
    noteSessionSeals([{ id: "plain" }]);
    writeComposerDraft("plain", "half a thought");
    forgetComposerDraftMemory();
    expect(peekComposerDraft("plain")).toBe("half a thought");
  });

  it("keeps the draft of an encrypted session out of localStorage", () => {
    noteSessionSeals([{ id: "secret", sealed: true }]);
    writeComposerDraft("secret", "private words");
    expect(peekComposerDraft("secret")).toBe("private words");
    expect(stored()).not.toContain("private words");
    forgetComposerDraftMemory();
    expect(peekComposerDraft("secret")).toBeUndefined();
  });

  it("sends the draft of an encrypted session to the backend, and only when it changed", () => {
    const save = vi.fn();
    noteSessionSeals([{ id: "s", sealed: true }]);
    writeComposerDraft("s", "");
    takeSealedDrafts({ s: { text: "kept words", quotes: [{ quote: "q", reply: "r" }] }, t: { text: "old" } }, save);
    expect(save).not.toHaveBeenCalled();
    expect(peekComposerDraft("s")).toBe("kept words");
    expect(peekComposerQuotes("s")).toMatchObject([{ quote: "q", reply: "r" }]);
    writeComposerDraft("s", "kept words");
    expect(save).not.toHaveBeenCalled();
    writeComposerDraft("s", "new words");
    expect(save).toHaveBeenLastCalledWith("s", { text: "new words", quotes: [{ quote: "q", reply: "r" }] });
    writeComposerDraft("t", "");
    expect(save).toHaveBeenLastCalledWith("t", null);
    expect(stored()).toBe("");
  });

  it("saves a quote reply that waits while the session list comes again", () => {
    vi.useFakeTimers();
    const save = vi.fn();
    noteSessionSeals([{ id: "s", sealed: true }]);
    takeSealedDrafts({}, save);
    addComposerQuote("s", "quote", "");
    setComposerQuoteReply("s", peekComposerQuotes("s")[0].id, "typed reply");
    noteSessionSeals([{ id: "s", sealed: true }]);
    vi.advanceTimersByTime(400);
    expect(save).toHaveBeenLastCalledWith("s", { text: "", quotes: [{ quote: "quote", reply: "typed reply" }] });
  });

  it("removes the plain copy of a session that has an encrypted draft", () => {
    noteSessionSeals([{ id: "s" }]);
    writeComposerDraft("s", "plain words");
    expect(stored()).toContain("plain words");
    takeSealedDrafts({ s: { text: "sealed words" } }, vi.fn());
    expect(stored()).toBe("");
  });

  it("keeps words that were typed before the kept drafts came", () => {
    const save = vi.fn();
    noteSessionSeals([{ id: "s", sealed: true }]);
    writeComposerDraft("s", "typed first");
    takeSealedDrafts({ s: { text: "old" } }, save);
    expect(peekComposerDraft("s")).toBe("typed first");
    expect(save).toHaveBeenCalledWith("s", { text: "typed first", quotes: [] });
  });

  it("keeps a draft in memory until a session list says the session is not encrypted", () => {
    writeComposerDraft("new", "typed before the list came");
    expect(stored()).toBe("");
    noteSessionSeals([{ id: "new" }]);
    expect(stored()).toContain("typed before the list came");
  });

  it("keeps a draft that holds a key out of localStorage", () => {
    noteSessionSeals([{ id: "k" }]);
    writeComposerDraft("k", "plain words");
    expect(stored()).toContain("plain words");
    writeComposerDraft("k", "use sk-ant-api03-AAAAAAAAAAAAAAAA for it");
    expect(peekComposerDraft("k")).toBe("use sk-ant-api03-AAAAAAAAAAAAAAAA for it");
    expect(stored()).toBe("");
    writeComposerDraft("k", "OPENROUTER key sk-or-v1-0123456789abcdef");
    expect(stored()).toBe("");
    for (const slack of ["xox" + "b-1234567890-abcdef0123456", "xox" + "d-AbC%2Fd3f%2BGh1jK9%3D"]) {
      writeComposerDraft("k", `slack ${slack}`);
      expect(stored()).toBe("");
    }
    writeComposerDraft("k", "the key is gone now");
    expect(stored()).toContain("the key is gone now");
  });

  it("stores ordinary words that look like part of a key", () => {
    noteSessionSeals([{ id: "w" }]);
    const text =
      "pip install flask-sqlalchemy, add a task-scheduler, ask-anything about task-12345678, " +
      "risk-assessment, the bearer token expires, Authorization: required, api_key = os.environ";
    writeComposerDraft("w", text);
    expect(stored()).toContain("task-scheduler");
  });

  it("keeps a key in a quote or a reply out of localStorage", () => {
    noteSessionSeals([{ id: "q" }]);
    writeComposerDraft("q", "plain words");
    addComposerQuote("q", "some quote", "use sk-ant-api03-AAAA1111BBBB2222");
    flushComposerQuoteStore();
    expect(stored()).not.toContain("sk-ant");
    expect(stored()).not.toContain("plain words");
  });

  it("removes a stored draft when the session turns out to be encrypted", () => {
    noteSessionSeals([{ id: "s" }]);
    writeComposerDraft("s", "words");
    noteSessionSeals([{ id: "s", sealed: true }]);
    expect(stored()).toBe("");
    writeComposerDraft("s", "more words");
    expect(stored()).toBe("");
  });

  it("removes the stored draft when the composer is empty or the session is deleted", () => {
    noteSessionSeals([{ id: "a" }, { id: "b" }]);
    writeComposerDraft("a", "sent soon");
    writeComposerDraft("b", "deleted soon");
    writeComposerDraft("a", "");
    dropComposerDraft("b");
    expect(stored()).toBe("");
    expect(peekComposerDraft("a")).toBe("");
    expect(peekComposerDraft("b")).toBeUndefined();
  });

  it("stores the 100 newest drafts", () => {
    vi.useFakeTimers();
    for (let n = 0; n < 105; n += 1) {
      vi.setSystemTime(1_000_000 + n);
      noteSessionSeals([{ id: `s${n}` }]);
      writeComposerDraft(`s${n}`, `draft ${n}`);
    }
    const ids = Object.keys(JSON.parse(stored()));
    expect(ids).toHaveLength(100);
    expect(ids).not.toContain("s4");
    expect(ids).toContain("s5");
  });

  it("reads a damaged store as empty", () => {
    localStorage.setItem(STORE_KEY, "{not json");
    expect(peekComposerDraft("x")).toBeUndefined();
    localStorage.setItem(STORE_KEY, JSON.stringify({ x: { text: 7 }, y: "text" }));
    expect(peekComposerDraft("x")).toBeUndefined();
    expect(peekComposerDraft("y")).toBeUndefined();
  });
});

describe("session rows from the server", () => {
  function serve(rows: unknown) {
    vi.stubGlobal("fetch", withEndpointDiscovery(async (input) => {
      const path = String(input).split("?")[0];
      return Response.json(path === "/api/sessions/delete" ? { ok: true, active: null } : rows);
    }));
  }

  it("a session list decides which drafts go to localStorage", async () => {
    serve([{ id: "plain", title: "t", created: 1 }, { id: "secret", title: "t", created: 1, sealed: true }]);
    await api.sessions();
    writeComposerDraft("plain", "plain words");
    writeComposerDraft("secret", "private words");
    expect(stored()).toContain("plain words");
    expect(stored()).not.toContain("private words");
  });

  it("the session bank does the same", async () => {
    serve([{ id: "banked", title: "t", created: 1 }]);
    await api.sessionsBank({ archivedOnly: true });
    writeComposerDraft("banked", "bank words");
    expect(stored()).toContain("bank words");
  });

  it("the transcript of the open session decides for a session that no list named", async () => {
    serve({ history: [], display: [], sealed: false });
    await api.sessionTranscript("open");
    writeComposerDraft("open", "open words");
    expect(stored()).toContain("open words");
    serve({ history: [], display: [], sealed: true });
    await api.sessionTranscript("secret");
    writeComposerDraft("secret", "private words");
    expect(stored()).not.toContain("private words");
  });

  it("a transcript from a server that does not say stays in memory", async () => {
    serve({ history: [], display: [] });
    await api.sessionTranscript("old-server");
    writeComposerDraft("old-server", "words");
    expect(stored()).toBe("");
  });

  it("a session delete removes its stored draft", async () => {
    serve([]);
    noteSessionSeals([{ id: "gone" }]);
    writeComposerDraft("gone", "old words");
    expect(stored()).toContain("old words");
    await api.deleteSession("gone");
    expect(stored()).toBe("");
  });
});
