import { showToast } from "../lib/harnessToast";
import { usePolling } from "../lib/usePolling";
import { IDLE_POLL_MS } from "../lib/appActivity";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, RefreshCw, ExternalLink } from "lucide-react";
import { api, type CodegraphStatus, type EnvironmentReadiness, type WikiGraphData, type WikiStatusData } from "../lib/api";
import { lastSelectedProjectRoot, panelOpacityClass, useProjectSwitching } from "../lib/panelTransition";
import {
  loadStatePaneVisibleCards,
  revealStatePaneCard,
  saveStatePaneVisibleCards,
  STATE_PANE_CARD_META,
  toggleStatePaneCardVisibility,
  type StatePaneCardId,
  type StatePaneVisibleCards,
} from "../lib/statePaneVisibility";
import { useStaleWhileRevalidate } from "../lib/useStaleWhileRevalidate";
import McpPane from "./McpPane";
import { usePanelNotice } from "../lib/useOperationalDiagnostic";

// Re-enable when a better presentation exists. Artifacts stay fully
// logged/stored on the backend; this flag is display-only.
const SHOW_ARTIFACTS = false;

/** Wiki status/graph are process-global (wiki.json) — not per-project. */
const WIKI_SWR_KEY = "__global__";

/** Top pages/entities by total link degree — compact strip, not a force graph. */
function topWikiNodesByLinkCount(
  nodes: WikiGraphData["nodes"],
  edges: WikiGraphData["edges"],
  limit = 5,
): { id: string; title: string; section?: string; links: number }[] {
  const degree = new Map<string, number>();
  for (const e of edges) {
    degree.set(e.source, (degree.get(e.source) ?? 0) + 1);
    degree.set(e.target, (degree.get(e.target) ?? 0) + 1);
  }
  const byId = new Map(nodes.map((n) => [n.id, n]));
  return [...degree.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, limit)
    .map(([id, links]) => {
      const node = byId.get(id);
      return { id, title: node?.title?.trim() || id, section: node?.section, links };
    });
}

export default function StatePane({ artifacts, networkEnabled = true }: {
  networkEnabled?: boolean;
  artifacts: { type: string; headline: string; confidence?: number; id?: string; created_by?: string; [key: string]: any }[];
  embedded?: boolean;
}) {
  // CodeGraph status state
  const [reindexing, setReindexing] = useState(false);
  const [applyingExcludes, setApplyingExcludes] = useState(false);
  // Seed from the last announced root: a pane instance that mounts AFTER the
  // harness-project-selected event (tab switch, second window) would otherwise
  // stay rootless forever and render "CODEGRAPH none / WIKI off" while its
  // sibling shows live data.
  const [projectRoot, setProjectRoot] = useState(lastSelectedProjectRoot);
  const projectSwitching = useProjectSwitching();

  const {
    data: cg,
    isValidating: cgValidating,
    isTransitioning: cgTransitioning,
    isShowingStale: cgStale,
    revalidate: revalidateCg,
  } = useStaleWhileRevalidate<CodegraphStatus>(
    `codegraph:${projectRoot || "__none__"}`,
    () => api.getCodegraph(),
    { enabled: networkEnabled && !!projectRoot },
  );

  // Wiki connection is process-global (wiki.json), not per-project — keep the
  // status fetch enabled even before a workspace root is selected so Connect
  // handoff can refresh the strip without a manual Refresh click.
  const {
    data: wiki,
    isValidating: wikiValidating,
    isTransitioning: wikiTransitioning,
    isShowingStale: wikiStale,
    revalidate: revalidateWiki,
  } = useStaleWhileRevalidate<WikiStatusData>(
    `wiki-status:${WIKI_SWR_KEY}`,
    () => api.getWikiStatus(),
    { enabled: networkEnabled },
  );

  // Which status cards are on-screen (distinct from per-card expand/collapse).
  const [visibleCards, setVisibleCards] = useState<StatePaneVisibleCards>(
    () => loadStatePaneVisibleCards(),
  );
  const revealCard = useCallback((id: StatePaneCardId) => {
    setVisibleCards((prev) => {
      const next = revealStatePaneCard(prev, id);
      if (next === prev) return prev;
      saveStatePaneVisibleCards(next);
      return next;
    });
  }, []);
  const toggleCardVisibility = useCallback((id: StatePaneCardId) => {
    setVisibleCards((prev) => {
      const next = toggleStatePaneCardVisibility(prev, id);
      if (next === prev) return prev;
      saveStatePaneVisibleCards(next);
      return next;
    });
  }, []);

  // Collapse prefs must be declared before graph lazy-fetch (enabled: wikiOpen).
  const [cgOpen, setCgOpen] = useState(() => localStorage.getItem("pmharness.statePane.cgOpen") === "1");
  const [wikiOpen, setWikiOpen] = useState(() => localStorage.getItem("pmharness.statePane.wikiOpen") === "1");

  const wikiOkForGraph = wiki?.status === "ok";

  // Full graph is owner/private only — lazy-fetch when the Wiki strip expands.
  const {
    data: wikiGraph,
    isValidating: wikiGraphValidating,
    revalidate: revalidateWikiGraph,
  } = useStaleWhileRevalidate<WikiGraphData>(
    `wiki-graph:${WIKI_SWR_KEY}`,
    () => api.getWikiGraph(),
    { enabled: networkEnabled && wikiOpen && wikiOkForGraph },
  );

  const wikiTopLinked = wikiGraph?.status === "ok" && wikiGraph.nodes?.length
    ? topWikiNodesByLinkCount(wikiGraph.nodes, wikiGraph.edges ?? [])
    : [];

  // Telemetry (CodeGraph / Wiki) is collapsed by default so it reads as a quiet
  // status line, not a wall of stats competing with the actual findings. The
  // full metrics are one click away. Preference persists per user.
  // MCP defaults open so it fills the State pane dead space under CodeGraph/Wiki.
  const [mcpOpen, setMcpOpen] = useState(() => localStorage.getItem("pmharness.statePane.mcpOpen") !== "0");
  const [mcpData, setMcpData] = useState<Awaited<ReturnType<typeof api.mcp>>>({ servers: [], tools: [] });
  const mcpFlight = useRef<Promise<void> | null>(null);
  const mcpRefreshQueued = useRef(false);
  const [mcpSummary, setMcpSummary] = useState({ total: 0, running: 0 });
  const [envOpen, setEnvOpen] = useState(() => localStorage.getItem("pmharness.statePane.envOpen") === "1");
  const [envReady, setEnvReady] = useState<EnvironmentReadiness | null>(null);
  const [envLoading, setEnvLoading] = useState(false);
  const [envFetchError, setEnvFetchError] = useState("");
  const envNotice = usePanelNotice(envFetchError || null);
  const toggleCg = () => setCgOpen((v) => { localStorage.setItem("pmharness.statePane.cgOpen", v ? "0" : "1"); return !v; });
  const toggleWiki = () => setWikiOpen((v) => { localStorage.setItem("pmharness.statePane.wikiOpen", v ? "0" : "1"); return !v; });
  const toggleMcp = () => setMcpOpen((v) => { localStorage.setItem("pmharness.statePane.mcpOpen", v ? "0" : "1"); return !v; });
  const toggleEnv = () => setEnvOpen((v) => { localStorage.setItem("pmharness.statePane.envOpen", v ? "0" : "1"); return !v; });

  const refreshEnvReady = useCallback((opts?: { refresh?: boolean }) => {
    if (!networkEnabled) return Promise.resolve(null);
    setEnvLoading(true);
    setEnvFetchError("");
    // Cached endpoint by default; only the explicit Refresh button passes refresh=true.
    return api.environmentReadiness(opts?.refresh ? { refresh: true } : undefined)
      .then((d) => {
        setEnvReady(d);
        setEnvFetchError("");
        return d;
      })
      .catch((e: unknown) => {
        const msg = e instanceof Error ? e.message : "Failed to load environment readiness";
        setEnvFetchError(msg || "Failed to load environment readiness");
        return null;
      })
      .finally(() => setEnvLoading(false));
  }, [networkEnabled]);

  useEffect(() => {
    const onProject = (e: Event) => {
      const path = (e as CustomEvent<string>).detail;
      if (typeof path === "string") setProjectRoot(path);
    };
    window.addEventListener("harness-project-selected", onProject);
    return () => window.removeEventListener("harness-project-selected", onProject);
  }, []);

  useEffect(() => {
    const onChange = () => {
      void revalidateCg();
      void revalidateWiki();
      if (wikiOpen && wikiOkForGraph) void revalidateWikiGraph();
      // Ordinary config/session events reuse the cached readiness payload.
      void refreshEnvReady();
    };
    window.addEventListener("harness-config-changed", onChange);
    window.addEventListener("harness-new-session", onChange);
    return () => {
      window.removeEventListener("harness-config-changed", onChange);
      window.removeEventListener("harness-new-session", onChange);
    };
  }, [revalidateCg, revalidateWiki, revalidateWikiGraph, wikiOpen, wikiOkForGraph, refreshEnvReady]);

  useEffect(() => {
    // Mount / project switch: cached probe (no refresh=true).
    void refreshEnvReady();
  }, [projectRoot, refreshEnvReady]);

  // Open the hosted wiki in the in-app Browser tab so a disconnected user has a
  // one-click path to create (or self-host) their portable LLM wiki. Mirrors the
  // markdown-link open flow: stash the URL, focus the tab, then dispatch the open.
  const openWikiSetup = async () => {
    // Prefer loopback handoff (?return=http://127.0.0.1:PORT/api/wiki/connect)
    // so Windows never routes marionette:// to the Microsoft Store.
    let url = "https://portablellm.wiki/connect/marionette?client=marionette";
    try {
      const handoff = await api.startWikiHandoff();
      if (handoff?.setup_url) url = handoff.setup_url;
    } catch { /* fall back to client=marionette only */ }
    const ipc = (window as any).harnessIPC;
    if (ipc && typeof ipc.popoutBrowser === "function") {
      try {
        ipc.popoutBrowser(url);
        return;
      } catch { /* fall through to in-app browser tab */ }
    }
    (window as any).__pmPendingBrowserUrl = url;
    window.dispatchEvent(new CustomEvent("harness-focus-tab", { detail: "browser" }));
    window.dispatchEvent(new CustomEvent("harness-open-url", { detail: { url } }));
  };

  const disconnectWiki = async () => {
    try {
      await api.disconnectWiki();
      window.dispatchEvent(new Event("harness-config-changed"));
      await revalidateWiki();
    } catch (err) {
      console.error(err);
      showToast("Could not disconnect the wiki. Try again.");
    }
  };

  useEffect(() => {
    const ipc = (window as any).harnessIPC;
    if (!ipc || typeof ipc.onWikiConnected !== "function") return;
    let cancelled = false;
    const unsub = ipc.onWikiConnected(() => {
      // Surface the Wiki strip immediately — users otherwise stay on Connect /
      // Browser and think nothing happened.
      setWikiOpen(true);
      try { localStorage.setItem("pmharness.statePane.wikiOpen", "1"); } catch { /* ignore */ }
      revealCard("wiki");
      window.dispatchEvent(new CustomEvent("harness-toast", { detail: "Wiki connected" }));
      window.dispatchEvent(new Event("harness-config-changed"));
      // Retry: loopback notify can race the status probe by a few hundred ms.
      void (async () => {
        const delays = [0, 350, 1000];
        for (const waitMs of delays) {
          if (cancelled) return;
          if (waitMs) await new Promise((r) => setTimeout(r, waitMs));
          if (cancelled) return;
          const data = await revalidateWiki();
          if (data && data.configured && data.status !== "not_configured") return;
        }
      })();
    });
    return () => {
      cancelled = true;
      try { unsub?.(); } catch { /* ignore */ }
    };
  }, [revalidateWiki, revealCard]);

  useEffect(() => {
    const onExpandMcp = () => {
      setMcpOpen(true);
      localStorage.setItem("pmharness.statePane.mcpOpen", "1");
      revealCard("mcp");
    };
    window.addEventListener("harness-expand-mcp", onExpandMcp);
    return () => window.removeEventListener("harness-expand-mcp", onExpandMcp);
  }, [revealCard]);

  const refreshMcp = useCallback((): Promise<void> => {
    if (!networkEnabled) return Promise.resolve();
    if (mcpFlight.current) {
      mcpRefreshQueued.current = true;
      return mcpFlight.current;
    }
    const request = (async () => {
      do {
        mcpRefreshQueued.current = false;
        try {
          const data = await api.mcp();
          setMcpData(data);
          const servers = Array.isArray(data?.servers) ? data.servers : [];
          setMcpSummary({ total: servers.length, running: servers.filter((server: { running?: boolean }) => !!server.running).length });
        } catch {
          // A later queued refresh still gets its own attempt.
        }
      } while (mcpRefreshQueued.current);
    })().finally(() => { mcpFlight.current = null; });
    mcpFlight.current = request;
    return request;
  }, [networkEnabled]);
  usePolling(refreshMcp, 4000, { enabled: networkEnabled, idleIntervalMs: IDLE_POLL_MS });

  // While indexing: single-flight, paused in hidden windows (a raw 2s
  // setInterval kept firing and could stack behind a slow index).
  usePolling(revalidateCg, 2000, { enabled: networkEnabled && cg?.status === "indexing" });

  const handleReindex = async () => {
    setReindexing(true);
    try {
      await api.reindexCodegraph();
      await revalidateCg();
    } catch (err) {
      console.error(err);
    } finally {
      setReindexing(false);
    }
  };

  const handleApplyExcludes = async () => {
    setApplyingExcludes(true);
    try {
      const excludes = cg?.suggested_action?.excludes
        || cg?.preflight?.suggested_excludes
        || [];
      await api.applyCodegraphExcludes(excludes);
      await revalidateCg();
    } catch (err) {
      console.error(err);
    } finally {
      setApplyingExcludes(false);
    }
  };

  const handleOpenSuggestedRoot = () => {
    const path = cg?.suggested_action?.path;
    if (!path) return;
    void api.openWorkspace(path).then(() => {
      window.dispatchEvent(new Event("harness-config-changed"));
      void revalidateCg();
    }).catch((err) => console.error(err));
  };

  // Group and Dedupe Logic. Signal groups (what the user asked the swarm for)
  // stay expanded and prominent; plumbing groups (internal telemetry the pilot
  // emits along the way) default collapsed and de-emphasized, matching the quiet
  // CodeGraph/Wiki strip above -- so the eye lands on findings, not machinery.
  const PLUMBING_GROUPS = new Set(["VERIFICATION", "ROUTING", "MCP"]);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});

  // Effective collapse: an explicit user toggle wins; otherwise plumbing starts
  // collapsed and signal starts open.
  const isGroupCollapsed = (groupName: string) =>
    collapsedGroups[groupName] !== undefined
      ? collapsedGroups[groupName]
      : PLUMBING_GROUPS.has(groupName);

  const toggleGroup = (groupName: string) => {
    setCollapsedGroups((prev) => ({
      ...prev,
      [groupName]: !isGroupCollapsed(groupName),
    }));
  };

  // The whole artifacts section collapses to a one-line header, like the
  // telemetry pills. Defaults CLOSED: raw findings/decisions/risks are an
  // auditable "hidden advantage" people rarely browse, so the State tab leads
  // cleanly with CodeGraph + Wiki status and Artifacts is opt-in expand.
  // Preference persists per user (once toggled, their choice sticks).
  const [artifactsOpen, setArtifactsOpen] = useState(
    () => localStorage.getItem("pmharness.statePane.artifactsOpen") === "1",
  );
  const toggleArtifacts = () =>
    setArtifactsOpen((v) => {
      localStorage.setItem("pmharness.statePane.artifactsOpen", v ? "0" : "1");
      return !v;
    });

  // Signal first, plumbing last.
  const GROUP_ORDER = ["FINDING", "DECISION", "RISK", "VERIFICATION", "ROUTING", "MCP"];
  const getGroupIndex = (type: string) => {
    const idx = GROUP_ORDER.indexOf(type.toUpperCase());
    return idx === -1 ? 999 : idx;
  };

  // 1. Deduplicate artifacts by type + normalized headline
  interface ProcessedArtifact {
    type: string;
    headline: string;
    confidence: number;
    count: number;
    originalCasingHeadline: string;
    hasHeadline: boolean;
  }

  const processed: ProcessedArtifact[] = [];
  const seenKeys = new Map<string, number>();

  for (const a of artifacts) {
    const typeUpper = (a.type || "").toUpperCase();
    const trimmedHeadline = (a.headline || "").trim();
    const hasHeadline = trimmedHeadline.length > 0;
    const key = `${typeUpper}:${trimmedHeadline.toLowerCase()}`;
    const confidenceVal = a.confidence ?? 0;

    if (seenKeys.has(key)) {
      const idx = seenKeys.get(key)!;
      processed[idx].count += 1;
      if (confidenceVal > processed[idx].confidence) {
        processed[idx].confidence = confidenceVal;
      }
    } else {
      seenKeys.set(key, processed.length);
      processed.push({
        type: typeUpper,
        headline: trimmedHeadline,
        confidence: confidenceVal,
        count: 1,
        originalCasingHeadline: a.headline || "",
        hasHeadline,
      });
    }
  }

  // 2. Group by type
  const groupsMap = new Map<string, ProcessedArtifact[]>();
  for (const item of processed) {
    const grp = item.type;
    if (!groupsMap.has(grp)) {
      groupsMap.set(grp, []);
    }
    groupsMap.get(grp)!.push(item);
  }

  // Sort items inside group by confidence DESC
  for (const items of groupsMap.values()) {
    items.sort((a, b) => b.confidence - a.confidence);
  }

  // Sort group names
  const sortedGroupNames = Array.from(groupsMap.keys()).sort((a, b) => {
    const idxA = getGroupIndex(a);
    const idxB = getGroupIndex(b);
    if (idxA !== idxB) {
      return idxA - idxB;
    }
    return a.localeCompare(b);
  });

  const cgReady = cg?.status === "ready";
  const cgIndexing = cg?.status === "indexing";
  const cgNeedsScope = cg?.status === "needs_scope";
  const cgDot = cgReady ? "bg-good" : (cgIndexing || cgNeedsScope) ? "bg-accent" : "bg-faint";
  const cgWord = cgIndexing
    ? "indexing"
    : cgReady
      ? "ready"
      : cgNeedsScope
        ? "needs scope"
        : cg?.status === "unsupported"
          ? "failed"
          : "none";
  // The backend does not index some folders (your home folder, Marionette Home) and says why.
  const cgRefused = cg?.status === "none" ? cg.reason || "" : "";
  const cgMetric = cgReady && cg?.nodes != null
    ? `${cg.nodes.toLocaleString()} nodes`
    : cgIndexing
      ? "working"
      : cgNeedsScope
        ? "scope tree"
        : cg?.status === "none"
          ? (cgRefused ? "not indexed" : "no workspace")
          : "";

  const wikiOk = wiki?.status === "ok";
  const wikiNeedsAuth = wiki?.status === "needs_auth";
  const wikiErr = wiki?.status === "error";
  const wikiStatusNotice = usePanelNotice(wikiErr ? (wiki?.error || "Failed to fetch wiki status") : null);
  const wikiGraphNotice = usePanelNotice(
    wikiGraph?.status === "error" ? (wikiGraph.error || "Could not load wiki graph") : null,
  );
  const wikiDot = wikiOk
    ? "bg-good"
    : wikiNeedsAuth
      ? "bg-accent"
      : wikiErr
        ? "bg-risk"
        : "bg-faint";
  const wikiWord = wikiOk
    ? "connected"
    : wikiNeedsAuth
      ? "public only"
      : wikiErr
        ? "error"
        : "off";
  const wikiMetric = (wikiOk || wikiNeedsAuth)
    ? `${wiki?.page_count ?? 0} pages`
    : "";

  const mcpDot = mcpSummary.running > 0 ? "bg-good" : mcpSummary.total > 0 ? "bg-accent" : "bg-faint";
  const mcpWord = mcpSummary.total === 0
    ? "none"
    : mcpSummary.running > 0
      ? "running"
      : "stopped";
  const mcpMetric = mcpSummary.total > 0
    ? `${mcpSummary.running}/${mcpSummary.total}`
    : "";

  const envReadyCount = envReady
    ? [envReady.browser, envReady.python_analyzer, envReady.typescript_analyzer]
        .filter((x) => x?.available).length
    : 0;
  const envDot = !envReady
    ? "bg-faint"
    : envReadyCount === 3
      ? "bg-good"
      : envReadyCount > 0
        ? "bg-accent"
        : "bg-faint";
  const envWord = !envReady ? "…" : `${envReadyCount}/3 ready`;
  const envMetric = envReady
    ? [
        envReady.browser?.available ? "browser" : null,
        envReady.python_analyzer?.available ? "py" : null,
        envReady.typescript_analyzer?.available ? "ts" : null,
      ].filter(Boolean).join(" · ")
    : "";

  const statusDimmed = projectSwitching || cgTransitioning || wikiTransitioning;

  // SHOW_ARTIFACTS is currently false; keep processing above intact and touch
  // the derived bindings so noUnusedLocals does not fire on the gated UI.
  if (!SHOW_ARTIFACTS) {
    void sortedGroupNames;
    void artifactsOpen;
    void toggleArtifacts;
    void toggleGroup;
    void isGroupCollapsed;
    void groupsMap;
    void PLUMBING_GROUPS;
  }

  return (
    <div className="flex flex-col h-full overflow-hidden">
      {/* Telemetry + MCP: CodeGraph/Wiki stay compact; MCP expands into the
          remaining State pane height so the rail is not mostly blank. */}
      <div className={`px-2 pt-2 pb-1.5 flex-1 min-h-0 flex flex-col gap-1 ${panelOpacityClass(statusDimmed, cgStale || wikiStale)}`}>
        {/* Compact view selector — which status cards are on-screen. */}
        <div
          role="toolbar"
          aria-label="Status card visibility"
          className="flex items-center gap-0.5 shrink-0 px-0.5"
        >
          <span className="text-ui-9 uppercase tracking-wider text-faint/80 mr-0.5 select-none" aria-hidden>
            View
          </span>
          {STATE_PANE_CARD_META.map(({ id, label, short }) => {
            const on = visibleCards[id];
            return (
              <button
                key={id}
                type="button"
                aria-pressed={on}
                aria-label={`${on ? "Hide" : "Show"} ${label}`}
                title={`${on ? "Hide" : "Show"} ${label}`}
                onClick={() => toggleCardVisibility(id)}
                className={`h-5 min-w-[1.65rem] px-1 rounded text-ui-9 font-medium border transition-colors focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent ${
                  on
                    ? "bg-panel2/50 text-muted border-edge/50"
                    : "bg-transparent text-faint/55 border-transparent hover:border-edge/35 hover:text-faint"
                }`}
              >
                {short}
              </button>
            );
          })}
        </div>

        {/* CodeGraph pill */}
        {visibleCards.codegraph && (
        <div className="rounded-md border border-edge/40 bg-panel/40 overflow-hidden shrink-0" data-testid="state-card-codegraph">
          <button
            onClick={toggleCg}
            className="w-full flex items-center gap-2 px-2.5 py-1.5 text-ui-10 hover:bg-panel2/30 transition-colors"
            title={cgOpen ? "Hide CodeGraph details" : "Show CodeGraph details"}
          >
            {cgOpen ? <ChevronDown className="w-3 h-3 text-faint shrink-0" /> : <ChevronRight className="w-3 h-3 text-faint shrink-0" />}
            <span className="uppercase tracking-wider font-semibold text-faint">CodeGraph</span>
            {cgValidating || cgIndexing
              ? <Loader2 className="w-2.5 h-2.5 animate-spin text-accent shrink-0" />
              : <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${cgDot}`} aria-hidden />}
            <span className="text-muted lowercase">{cgWord}</span>
            <span className="flex-1" />
            {cgMetric && <span className="text-faint tabular-nums truncate">{cgMetric}</span>}
          </button>

          {cgOpen && cgRefused && (
            <div className="px-2.5 pb-2 pt-1 border-t border-edge/30 text-ui-10 text-muted leading-snug">
              {cgRefused}
            </div>
          )}
          {cgOpen && cg?.status !== "none" && (
            <div className="px-2.5 pb-2 pt-1 border-t border-edge/30">
              {cgNeedsScope && (
                <div className="mb-2 space-y-1.5">
                  <div className="text-ui-10 text-warn leading-snug">
                    {cg.reason || "This workspace is too large or asset-heavy to index as a whole."}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {cg.suggested_action?.kind === "open_subdir" && cg.suggested_action.path && (
                      <button
                        type="button"
                        onClick={handleOpenSuggestedRoot}
                        className="text-ui-9 bg-accent/15 hover:bg-accent/25 text-accent px-1.5 py-0.5 rounded transition-colors font-medium border border-accent/30"
                      >
                        Open source subdir
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={handleApplyExcludes}
                      disabled={applyingExcludes || reindexing}
                      className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2"
                    >
                      {applyingExcludes ? "Applying..." : "Apply asset excludes"}
                    </button>
                    <button
                      type="button"
                      onClick={handleReindex}
                      disabled={reindexing || applyingExcludes}
                      className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2"
                    >
                      {reindexing ? "Indexing..." : "Retry index"}
                    </button>
                  </div>
                </div>
              )}

              <div className="grid grid-cols-3 gap-2 text-ui-11">
                <div>
                  <div className="text-faint text-ui-9 uppercase tracking-wide">Nodes</div>
                  <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                    {cg?.nodes != null ? cg.nodes.toLocaleString() : "-"}
                  </div>
                </div>
                <div>
                  <div className="text-faint text-ui-9 uppercase tracking-wide">Edges</div>
                  <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                    {cg?.edges != null ? cg.edges.toLocaleString() : "-"}
                  </div>
                </div>
                <div>
                  <div className="text-faint text-ui-9 uppercase tracking-wide">Files</div>
                  <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                    {cg?.files != null ? cg.files.toLocaleString() : "-"}
                  </div>
                </div>
              </div>

              {cg?.languages && cg.languages.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1">
                  {cg.languages.map((l) => (
                    <span key={l} className="bg-panel2 px-1 py-px rounded border border-edge/60 text-ui-9 text-faint">
                      {l}
                    </span>
                  ))}
                </div>
              )}

              <div className="mt-2 flex items-center justify-between gap-2">
                {cg?.last_indexed
                  ? <span className="text-ui-8 text-faint truncate">Indexed {new Date(cg.last_indexed).toLocaleString()}</span>
                  : <span />}
                {!cgNeedsScope && (
                  <button
                    onClick={handleReindex}
                    disabled={reindexing || cgIndexing}
                    className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2 shrink-0"
                  >
                    {reindexing || cgIndexing ? "Indexing..." : "Re-index"}
                  </button>
                )}
              </div>

              {(cgIndexing || cg?.status === "unsupported") && cg?.reason && (
                <div className="mt-1.5 text-ui-9 text-accent/80">{cg.reason}</div>
              )}
            </div>
          )}
        </div>
        )}

        {/* Wiki pill */}
        {visibleCards.wiki && (
        <div className="rounded-md border border-edge/40 bg-panel/40 overflow-hidden shrink-0" data-testid="state-card-wiki">
          <button
            onClick={toggleWiki}
            className="w-full flex items-center gap-2 px-2.5 py-1.5 text-ui-10 hover:bg-panel2/30 transition-colors"
            title={wikiOpen ? "Hide Wiki details" : "Show Wiki details"}
          >
            {wikiOpen ? <ChevronDown className="w-3 h-3 text-faint shrink-0" /> : <ChevronRight className="w-3 h-3 text-faint shrink-0" />}
            <span className="uppercase tracking-wider font-semibold text-faint">Wiki</span>
            {wikiValidating
              ? <Loader2 className="w-2.5 h-2.5 animate-spin text-faint shrink-0" />
              : <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${wikiDot}`} aria-hidden />}
            <span className="text-muted lowercase">{wikiWord}</span>
            <span className="flex-1" />
            {wikiMetric && <span className="text-faint tabular-nums truncate">{wikiMetric}</span>}
          </button>

          {wikiOpen && (
            <div className="px-2.5 pb-2 pt-1.5 border-t border-edge/30 text-ui-10">
              {wikiErr ? (
                <div className="flex flex-col gap-1.5">
                  <div className="text-risk italic">{wikiStatusNotice || wiki?.error || "Failed to fetch wiki status"}</div>
                  <div className="flex items-center justify-between gap-2">
                    {wiki?.base_url
                      ? <span className="text-ui-8 text-faint truncate">{wiki.base_url}</span>
                      : <span />}
                    <button
                      onClick={() => void revalidateWiki()}
                      disabled={wikiValidating}
                      className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2 flex items-center justify-center shrink-0"
                      title="Re-check wiki connection"
                    >
                      <RefreshCw className={`w-2.5 h-2.5 ${wikiValidating ? "animate-spin" : ""}`} />
                    </button>
                  </div>
                </div>
              ) : wikiNeedsAuth ? (
                <div className="flex flex-col gap-1.5">
                  <div className="text-warn leading-relaxed">
                    {wiki?.hint
                      || "Connected at public tier only. Paste your personal LLM URL or owner token in Settings → Wiki Graph."}
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-ui-11">
                    <div>
                      <div className="text-faint text-ui-9 uppercase tracking-wide">Pages</div>
                      <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                        {(wiki?.page_count ?? 0).toLocaleString()}
                      </div>
                    </div>
                    <div>
                      <div className="text-faint text-ui-9 uppercase tracking-wide">Links</div>
                      <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                        {(wiki?.link_count ?? 0).toLocaleString()}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <button
                      onClick={() => void openWikiSetup()}
                      className="text-ui-9 bg-accent/15 hover:bg-accent/25 text-accent px-2 py-0.5 rounded transition-colors font-medium border border-accent/30 flex items-center gap-1 shrink-0"
                      title="Open portablellm.wiki Owner console"
                    >
                      <ExternalLink className="w-2.5 h-2.5" /> Owner console
                    </button>
                    <button
                      onClick={() => void disconnectWiki()}
                      className="text-ui-9 bg-edge hover:bg-risk/20 text-muted hover:text-risk px-2 py-0.5 rounded transition-colors font-medium border border-edge2 shrink-0"
                      title="Clear wiki URL and token so you can reconnect"
                    >
                      Disconnect
                    </button>
                    <button
                      onClick={() => void revalidateWiki()}
                      disabled={wikiValidating}
                      className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2 flex items-center justify-center shrink-0"
                      title="Re-check wiki connection"
                    >
                      <RefreshCw className={`w-2.5 h-2.5 ${wikiValidating ? "animate-spin" : ""}`} />
                    </button>
                  </div>
                  {wiki?.base_url
                    ? <span className="text-ui-8 text-faint truncate">{wiki.base_url}</span>
                    : null}
                </div>
              ) : !wikiOk ? (
                <div className="flex flex-col gap-1.5">
                  <div className="text-faint leading-relaxed">
                    A portable LLM wiki is a personal, URL-addressable briefing about
                    you that any model can read. Click below to open portablellm.wiki
                    in a pop-out browser — sign up (or sign in), and Marionette links
                    automatically at owner tier. No token paste.
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      onClick={() => void openWikiSetup()}
                      className="text-ui-9 bg-accent/15 hover:bg-accent/25 text-accent px-2 py-0.5 rounded transition-colors font-medium border border-accent/30 flex items-center gap-1 shrink-0"
                      title="Open portablellm.wiki signup in a pop-out browser"
                    >
                      <ExternalLink className="w-2.5 h-2.5" /> Connect portablellm.wiki
                    </button>
                    <button
                      onClick={() => void revalidateWiki()}
                      disabled={wikiValidating}
                      className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2 flex items-center justify-center shrink-0"
                      title="Re-check wiki connection"
                    >
                      <RefreshCw className={`w-2.5 h-2.5 ${wikiValidating ? "animate-spin" : ""}`} />
                    </button>
                  </div>
                </div>
              ) : (
                <div className="flex flex-col gap-2">
                  <div className="grid grid-cols-2 gap-2 text-ui-11">
                    <div>
                      <div className="text-faint text-ui-9 uppercase tracking-wide">Pages</div>
                      <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                        {(wiki?.page_count ?? 0).toLocaleString()}
                      </div>
                    </div>
                    <div>
                      <div className="text-faint text-ui-9 uppercase tracking-wide">Links</div>
                      <div className="font-semibold text-muted text-ui-11 mt-0.5 tabular-nums">
                        {(wiki?.link_count ?? 0).toLocaleString()}
                      </div>
                    </div>
                  </div>

                  {wikiGraphValidating && !wikiGraph ? (
                    <div className="flex items-center gap-1.5 text-faint text-ui-9">
                      <Loader2 className="w-2.5 h-2.5 animate-spin shrink-0" />
                      Loading graph…
                    </div>
                  ) : wikiGraph?.status === "error" ? (
                    <div className="text-ui-9 text-risk/90 leading-snug">
                      {wikiGraphNotice || wikiGraph.error || "Could not load wiki graph"}
                    </div>
                  ) : wikiGraph?.status === "needs_auth" ? (
                    <div className="text-ui-9 text-warn leading-snug">
                      {wikiGraph.hint || "Owner token required for graph preview"}
                    </div>
                  ) : wikiTopLinked.length > 0 ? (
                    <div>
                      <div className="text-faint text-ui-9 uppercase tracking-wide mb-1">Top linked</div>
                      <ul className="space-y-0.5">
                        {wikiTopLinked.map((node) => (
                          <li
                            key={node.id}
                            className="flex items-baseline gap-1.5 text-ui-9 text-muted leading-snug"
                            title={node.id}
                          >
                            <span className="truncate flex-1 min-w-0">
                              {node.title}
                              {node.section ? <span className="text-faint"> · {node.section}</span> : null}
                            </span>
                            <span className="tabular-nums text-faint shrink-0">{node.links}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : wikiGraph?.status === "ok" && (wikiGraph.edges?.length ?? 0) === 0 ? (
                    <div className="text-ui-9 text-faint italic">No links in graph yet</div>
                  ) : null}

                  <div className="flex items-center justify-between gap-2">
                    {wiki?.base_url
                      ? <span className="text-ui-8 text-faint truncate">{wiki.base_url}</span>
                      : <span />}
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        onClick={() => void disconnectWiki()}
                        className="text-ui-9 bg-edge hover:bg-risk/20 text-muted hover:text-risk px-2 py-0.5 rounded transition-colors font-medium border border-edge2"
                        title="Clear wiki URL and token"
                      >
                        Disconnect
                      </button>
                      <button
                        onClick={() => {
                          void revalidateWiki();
                          void revalidateWikiGraph();
                        }}
                        disabled={wikiValidating || wikiGraphValidating}
                        className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2 flex items-center justify-center"
                        title="Refresh Wiki Stats"
                      >
                        <RefreshCw className={`w-2.5 h-2.5 ${wikiValidating || wikiGraphValidating ? "animate-spin" : ""}`} />
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
        )}

        {/* Optional env readiness — missing Chrome/analyzers are prerequisites, not failures. */}
        {visibleCards.environment && (
        <div className="rounded-md border border-edge/40 bg-panel/40 overflow-hidden shrink-0" data-testid="state-card-environment">
          <button
            onClick={toggleEnv}
            aria-expanded={envOpen}
            className="w-full flex items-center gap-2 px-2.5 py-1.5 text-ui-10 hover:bg-panel2/30 transition-colors"
            title={envOpen ? "Hide environment readiness" : "Show environment readiness"}
          >
            {envOpen ? <ChevronDown className="w-3 h-3 text-faint shrink-0" /> : <ChevronRight className="w-3 h-3 text-faint shrink-0" />}
            <span className="uppercase tracking-wider font-semibold text-faint">Environment</span>
            {envLoading
              ? <Loader2 className="w-2.5 h-2.5 animate-spin text-accent shrink-0" />
              : <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${envNotice ? "bg-risk" : envDot}`} aria-hidden />}
            <span className="text-muted lowercase">{envNotice ? "error" : envWord}</span>
            <span className="flex-1" />
            {envMetric && <span className="text-faint tabular-nums truncate">{envMetric}</span>}
          </button>
          {envOpen && (
            <div className="px-2.5 pb-2 pt-1 border-t border-edge/30 space-y-2">
              {envNotice && (
                <div
                  role="alert"
                  className="text-risk text-ui-10 leading-snug bg-risk/10 border border-risk/35 rounded px-2 py-1.5 break-words"
                >
                  {envNotice}
                </div>
              )}
              {!envReady && !envNotice && (
                <div role="status" className="text-ui-9 text-faint leading-snug">
                  {envLoading ? "Checking optional tools…" : "No readiness data yet."}
                </div>
              )}
              {envReady && (
                <>
                  <div className="text-ui-9 text-faint leading-snug">
                    Optional tools for the active workspace. Missing items are not product failures —
                    install locally when you need them. Browser tools stay hidden without standalone Chrome.
                  </div>
                  {([
                    ["Browser", envReady.browser, "Standalone Chrome/Chromium (not Electron)"],
                    ["Python", envReady.python_analyzer, "pyright on PATH or workspace .venv / node_modules"],
                    ["TypeScript", envReady.typescript_analyzer, "tsc on PATH or workspace node_modules/.bin"],
                  ] as const).map(([label, item, hint]) => (
                    <div key={label} className="space-y-0.5">
                      <div
                        className="flex items-center gap-1.5 text-ui-10"
                        role="status"
                        aria-label={`${label}: ${item?.available ? "available" : "unavailable"}`}
                      >
                        <span
                          className={`h-1.5 w-1.5 rounded-full shrink-0 ${item?.available ? "bg-good" : "bg-faint"}`}
                          aria-hidden
                        />
                        <span className="font-medium text-txt">{label}</span>
                        <span className="text-muted">{item?.available ? "available" : "unavailable"}</span>
                      </div>
                      {item?.available && item.path ? (
                        <div className="text-ui-9 text-faint font-mono truncate pl-3" title={item.path}>{item.path}</div>
                      ) : (
                        <div className="text-ui-9 text-muted leading-snug pl-3">
                          {item?.remedy || hint}
                        </div>
                      )}
                    </div>
                  ))}
                </>
              )}
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => void refreshEnvReady({ refresh: true })}
                  disabled={envLoading}
                  className="text-ui-9 bg-edge hover:bg-edge2 disabled:opacity-50 text-muted px-1.5 py-0.5 rounded transition-colors font-medium border border-edge2 flex items-center gap-1"
                  title="Re-probe Chrome and analyzers"
                >
                  <RefreshCw className={`w-2.5 h-2.5 ${envLoading ? "animate-spin" : ""}`} />
                  Refresh
                </button>
              </div>
            </div>
          )}
        </div>
        )}

        {/* MCP: fills remaining State pane height (was a separate right-rail tab). */}
        {visibleCards.mcp && (
        <div
          className={`rounded-md border border-edge/40 bg-panel/40 overflow-hidden flex flex-col ${mcpOpen ? "flex-1 min-h-0" : "shrink-0"}`}
          data-testid="state-card-mcp"
        >
          <button
            onClick={toggleMcp}
            className="w-full flex items-center gap-2 px-2.5 py-1.5 text-ui-10 hover:bg-panel2/30 transition-colors shrink-0"
            title={mcpOpen ? "Hide MCP servers" : "Show MCP servers"}
          >
            {mcpOpen ? <ChevronDown className="w-3 h-3 text-faint shrink-0" /> : <ChevronRight className="w-3 h-3 text-faint shrink-0" />}
            <span className="uppercase tracking-wider font-semibold text-faint">MCP</span>
            <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${mcpDot}`} aria-hidden />
            <span className="text-muted lowercase">{mcpWord}</span>
            <span className="flex-1" />
            {mcpMetric && <span className="text-faint tabular-nums truncate">{mcpMetric}</span>}
          </button>
          {mcpOpen && (
            <div className="flex-1 min-h-0 overflow-hidden border-t border-edge/30">
              <McpPane embedded networkEnabled={networkEnabled} statusSource={{ data: mcpData, refresh: refreshMcp }} />
            </div>
          )}
        </div>
        )}
      </div>

      {/* Artifacts: gated behind SHOW_ARTIFACTS. Processing above stays live so
          re-enabling the flag restores the UI without rewiring data flow. */}
      {SHOW_ARTIFACTS && (
        <>
          <button
            onClick={toggleArtifacts}
            className="text-ui-10 px-3 pt-1.5 pb-1 flex justify-between items-center shrink-0 border-t border-edge/30 hover:bg-panel2/20 transition-colors"
            title={artifactsOpen ? "Hide artifacts" : "Show artifacts"}
          >
            <span className="font-semibold uppercase tracking-wider text-muted flex items-center gap-1">
              {artifactsOpen ? <ChevronDown className="w-3 h-3 text-faint" /> : <ChevronRight className="w-3 h-3 text-faint" />}
              Artifacts <span className="text-faint">({artifacts.length})</span>
            </span>
          </button>

          {artifactsOpen && (
          <div className="flex-1 overflow-y-auto px-2 pb-2 flex flex-col gap-1.5">
            {artifacts.length === 0 && (
              <div className="text-ui-11 text-muted italic px-2 py-1">Findings appear here as the pilot investigates.</div>
            )}

            {sortedGroupNames.map((groupName) => {
              const items = groupsMap.get(groupName) || [];
              const isCollapsed = isGroupCollapsed(groupName);
              const isPlumbing = PLUMBING_GROUPS.has(groupName);
              const count = items.reduce((acc, it) => acc + it.count, 0);

              return (
                <div key={groupName} className="mb-1.5">
                  {/* Group Header. Plumbing groups read fainter than signal so the
                      eye stays on findings/decisions/risks. */}
                  <button
                    onClick={() => toggleGroup(groupName)}
                    className={`w-full flex items-center justify-between text-ui-10 font-semibold py-1 px-1.5 border rounded mb-1 select-none transition-colors ${
                      isPlumbing
                        ? "text-faint hover:text-muted bg-panel/20 border-edge/20"
                        : "text-muted hover:text-txt bg-panel/40 border-edge/30"
                    }`}
                  >
                    <span className="flex items-center gap-1">
                      {isCollapsed ? <ChevronRight className="w-3 h-3 text-faint" /> : <ChevronDown className="w-3 h-3 text-faint" />}
                      <span className="uppercase tracking-wider">{groupName}</span>
                      <span className="text-ui-9 text-faint px-1 bg-edge/40 rounded-full border border-edge font-normal ml-1">
                        {count}
                      </span>
                    </span>
                  </button>

                  {/* Group Content */}
                  {!isCollapsed && (
                    <div className="flex flex-col gap-1 px-0.5">
                      {items.map((item, idx) => {
                        const hasHeadline = item.hasHeadline;
                        const displayHeadline = hasHeadline
                          ? item.originalCasingHeadline
                          : `${item.type.toLowerCase()} decision`;

                        const hasConfidence = item.confidence > 0;
                        const borderHighlightClass = item.confidence >= 0.8
                          ? "border-accent/40 shadow-sm shadow-accent/5"
                          : "border-edge";

                        if (!hasHeadline) {
                          // Compact chip render
                          return (
                            <div
                              key={idx}
                              className={`flex items-center justify-between bg-panel border ${borderHighlightClass} rounded px-2 py-1 text-ui-11`}
                            >
                              <div className="flex items-center gap-1.5 truncate">
                                <span className="text-ui-8 uppercase tracking-wider text-accent bg-accent2 px-1 py-px rounded border border-accent/10 font-bold">
                                  {item.type}
                                </span>
                                <span className="text-muted italic truncate text-ui-11">{displayHeadline}</span>
                              </div>
                              <div className="flex items-center gap-1.5 shrink-0 ml-2">
                                {hasConfidence && (
                                  <span className="text-ui-9 font-mono text-faint">
                                    c:{item.confidence.toFixed(2)}
                                  </span>
                                )}
                                {item.count > 1 && (
                                  <span className="text-ui-9 font-bold text-accent px-1 py-px rounded-full bg-accent2 border border-accent/20">
                                    x{item.count}
                                  </span>
                                )}
                              </div>
                            </div>
                          );
                        }

                        // Normal card render
                        return (
                          <div
                            key={idx}
                            className={`bg-panel2 border ${borderHighlightClass} rounded-lg p-2.5 transition-colors`}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="text-ui-12 text-txt leading-relaxed break-words flex-1">
                                {displayHeadline}
                              </div>
                              <div className="flex items-center gap-1.5 shrink-0">
                                {hasConfidence && (
                                  <span className="text-ui-9 font-mono text-muted bg-edge px-1 rounded border border-edge2">
                                    {item.confidence.toFixed(2)}
                                  </span>
                                )}
                                {item.count > 1 && (
                                  <span className="text-ui-9 font-bold text-accent px-1.5 py-px rounded bg-accent2 border border-accent/20">
                                    x{item.count}
                                  </span>
                                )}
                              </div>
                            </div>

                            {hasConfidence && (
                              <div className="mt-1.5 w-full bg-edge h-0.5 rounded-full overflow-hidden">
                                <div
                                  className={`h-full ${item.confidence >= 0.8 ? "bg-good" : "bg-accent"}`}
                                  style={{ width: `${item.confidence * 100}%` }}
                                />
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
          )}
        </>
      )}
    </div>
  );
}
