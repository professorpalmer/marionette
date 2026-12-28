import { describe, expect, it } from "vitest";
import { decodeTerminalStreamEvent } from "../components/terminalStreamPolicy";

describe('terminal observation evidence', () => {
  it('does not turn stream errors into process exits', () => {
    expect(decodeTerminalStreamEvent({kind: 'exit', reason: 'stream_error'}).kind).toBe('stream_error');
    expect(decodeTerminalStreamEvent({kind: 'exit', reason: 'missing_session'}).kind).toBe('missing_session');
  });
});
