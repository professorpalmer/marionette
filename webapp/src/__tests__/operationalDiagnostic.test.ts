import { afterEach, describe, expect, it } from "vitest";
import { AUTH_FAILURE, BACKEND_NOT_READY, MALFORMED_DIAGNOSTIC_WIRE, authFailureDiagnostic, fromBackendDiagnostic, malformedBackendDiagnostic, parseBackendDiagnostic, DESKTOP_BRIDGE_MISSING, TRANSPORT_HTTP, belongsToActiveScope, classifyFailure, createOperationalDiagnostic, desktopBridgeMissingDiagnostic, fromTransportFailure, isOperationalDiagnostic, resolveRepaired, sameRoot, sanitizeDiagnosticText } from "../lib/operationalDiagnostic";
import {
  clearDiagnostic,
  getActiveDiagnostic,
  publishDiagnostic,
  resetDiagnosticBus,
} from "../lib/operationalDiagnosticBus";

describe("classifyFailure", () => {

  it("treats readiness and transport failures as operational", () => {
    expect(classifyFailure({ kind: "operational", scope: "prompt_queue" })).toBe("operational");
    expect(classifyFailure({ scope: "desktop_bridge" })).toBe("operational");
  });
});

describe("sanitizeDiagnosticText", () => {
  it("redacts bearer and api-key material", () => {
    expect(sanitizeDiagnosticText("Authorization: Bearer sk-abc123456789")).toContain("[redacted]");
    expect(sanitizeDiagnosticText("api_key=secret-value")).toContain("[redacted]");
    expect(sanitizeDiagnosticText("Authorization: Bearer sk-abc123456789")).not.toMatch(/sk-abc/);
    expect(sanitizeDiagnosticText("key sk-ant-api03-AAAA1111BBBB2222 failed")).not.toMatch(/AAAA1111/);
    expect(sanitizeDiagnosticText("key sk-or-v1-0123456789abcdef0123 failed")).not.toMatch(/0123456789/);
    expect(sanitizeDiagnosticText("worker task-in-progress-7 failed")).toBe("worker task-in-progress-7 failed");
  });

  it("redacts AIza, GitHub token, and JWT shapes", () => {
    const google = "AIzaSyD-abcdefghijklmnopqrstuvwxyz012345";
    const ghp = "ghp_" + "A".repeat(36);
    const pat = "github_pat_" + "B".repeat(36);
    const jwt =
      "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjw46_OwfmRMV94B7vjYTbxqgVwOKCsAXEzXkOfBk";
    expect(sanitizeDiagnosticText(`key ${google}`)).toContain("[redacted]");
    expect(sanitizeDiagnosticText(`key ${google}`)).not.toContain(google);
    expect(sanitizeDiagnosticText(`key ${google}`)).not.toMatch(/AIza/);
    expect(sanitizeDiagnosticText(`tok ${ghp}`)).toContain("[redacted]");
    expect(sanitizeDiagnosticText(`tok ${ghp}`)).not.toContain(ghp);
    expect(sanitizeDiagnosticText(`tok ${pat}`)).toContain("[redacted]");
    expect(sanitizeDiagnosticText(`tok ${pat}`)).not.toContain(pat);
    expect(sanitizeDiagnosticText(`jwt ${jwt}`)).toContain("[redacted]");
    expect(sanitizeDiagnosticText(`jwt ${jwt}`)).not.toContain(jwt);
    expect(sanitizeDiagnosticText(`jwt ${jwt}`)).not.toMatch(/eyJ/);
  });
});

describe("desktopBridgeMissingDiagnostic", () => {
  it("is one scoped root cause with a real recovery and known-safe data", () => {
    const diag = desktopBridgeMissingDiagnostic({ operation: "startup" });
    expect(isOperationalDiagnostic(diag)).toBe(true);
    expect(diag.scope).toBe("desktop_bridge");
    expect(diag.code).toBe(DESKTOP_BRIDGE_MISSING);
    expect(diag.summary).toBe("Desktop bridge is missing");
    expect(diag.dataSafe).toBe(true);
    expect(diag.retryable).toBe(false);
    expect(diag.recovery).toEqual({ kind: "relaunch", label: "Relaunch Marionette" });
    expect(diag.summary.toLowerCase()).not.toBe("error");
  });
});

describe("fromTransportFailure", () => {

  it("preserves backend code and HTTP status on chat/input transport failures", () => {
    const err = Object.assign(new Error("Open a workspace or pick a project session"), {
      status: 409,
      code: "queue_session_unbound",
    });
    const diag = fromTransportFailure({
      operation: "stream",
      path: "/api/chat",
      err,
      userAgent: "Chrome",
      hasBridge: false,
    });
    expect(diag.code).toBe("queue_session_unbound");
    expect(diag.detail).toContain("HTTP 409");
    expect(diag.detail).not.toMatch(/device or query/i);
  });
});

describe("scope and retry rules", () => {
  it("does not attach a session-scoped diagnostic after a session switch", () => {
    const diag = createOperationalDiagnostic({
      scope: "conversation",
      operation: "send",
      summary: "Turn failed",
      severity: "error",
      retryable: true,
      sessionId: "sess-a",
    });
    expect(belongsToActiveScope(diag, { sessionId: "sess-a" })).toBe(true);
    expect(belongsToActiveScope(diag, { sessionId: "sess-b" })).toBe(false);
  });

  it("clears only the diagnostic a successful retry repaired", () => {
    const queue = createOperationalDiagnostic({
      scope: "prompt_queue",
      operation: "refresh",
      code: TRANSPORT_HTTP,
      summary: "Could not refresh prompt queue",
      severity: "error",
      retryable: true,
    });
    const other = desktopBridgeMissingDiagnostic();
    expect(resolveRepaired(queue, queue)).toBeNull();
    expect(resolveRepaired(other, queue)).toBe(other);
    expect(sameRoot(queue, { id: "other", code: TRANSPORT_HTTP, scope: "prompt_queue", operation: "refresh" })).toBe(true);
  });
});

describe("diagnostic bus", () => {
  it("keeps one desktop-bridge root when later uncertain transport arrives", () => {
    resetDiagnosticBus();
    publishDiagnostic(desktopBridgeMissingDiagnostic());
    const flap = fromTransportFailure({
      operation: "getJSON",
      isTransient: true,
      userAgent: "Chrome",
      hasBridge: false,
    });
    publishDiagnostic(flap);
    expect(getActiveDiagnostic()?.code).toBe(DESKTOP_BRIDGE_MISSING);
    resetDiagnosticBus();
  });
});

describe("backend diagnostic wire and recovery", () => {
  afterEach(() => {
    clearDiagnostic();
  });

  describe("fromBackendDiagnostic", () => {
    it("parses GET /api/diagnostics wire payloads", () => {
      const diag = fromBackendDiagnostic({
        scope: "backend",
        operation: "doctor",
        code: BACKEND_NOT_READY,
        summary: "durable state failed",
        detail: "store error",
        severity: "error",
        retryable: true,
        recovery: { kind: "retry", label: "Retry" },
        createdAt: 1,
        correlation_id: "diag-wire-1",
      });
      expect(diag?.scope).toBe("backend");
      expect(diag?.recovery).toEqual({ kind: "retry", label: "Retry" });
      expect(diag?.correlationId).toBe("diag-wire-1");
    });
  });

  describe("parseBackendDiagnostic", () => {

    it("rejects invalid recovery and non-boolean retryable", () => {
      expect(parseBackendDiagnostic({
        scope: "backend",
        operation: "doctor",
        summary: "x",
        severity: "error",
        retryable: "maybe",
      }).status).toBe("invalid");
      expect(parseBackendDiagnostic({
        scope: "backend",
        operation: "doctor",
        summary: "x",
        severity: "error",
        retryable: true,
        recovery: { kind: "retry" },
      }).status).toBe("invalid");
      expect(parseBackendDiagnostic({
        scope: "backend",
        operation: "doctor",
        summary: "x",
        severity: "error",
        retryable: true,
        recovery: { kind: "warp", label: "Nope" },
      }).status).toBe("invalid");
    });

    it("absent clears chrome while invalid publishes a malformed diagnostic (not healthy)", () => {
      publishDiagnostic(authFailureDiagnostic("prior"));
      expect(getActiveDiagnostic()?.code).toBe(AUTH_FAILURE);

      const absent = parseBackendDiagnostic(null);
      expect(absent.status).toBe("absent");
      clearDiagnostic();
      expect(getActiveDiagnostic()).toBeNull();

      const invalid = parseBackendDiagnostic({ summary: "only summary" });
      expect(invalid.status).toBe("invalid");
      if (invalid.status === "invalid") {
        const observed = malformedBackendDiagnostic(invalid.reason);
        publishDiagnostic(observed);
        const active = getActiveDiagnostic();
        expect(active?.code).toBe(MALFORMED_DIAGNOSTIC_WIRE);
        expect(active?.summary).toMatch(/malformed/i);
        expect(active?.detail).toBeTruthy();
        // Must not masquerade as a healthy clear / successful backend diagnostic.
        expect(active?.severity).toBe("warning");
        expect(fromBackendDiagnostic({ summary: "only summary" })).toBeNull();
      }
    });
  });
});
