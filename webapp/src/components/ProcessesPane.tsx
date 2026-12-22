import { useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { ArrowDownToLine, CheckCircle2, ChevronLeft, ChevronRight, Loader2, Square, TerminalSquare, XCircle } from "lucide-react";
import {
  formatElapsed,
  getProcessSelectionVersion,
  joinOutput,
  matchProcess,
  moveProcessToBackground,
  plainOutput,
  processFailed,
  processSelectionFor,
  processStatus,
  readProcessOutput,
  selectProcess,
  stopProcess,
  subscribeProcessSelection,
  type ProcessRow,
  type ProcessTarget,
} from "../lib/processes";
import { commandTitle, commandTitleText } from "../lib/commandTitle";
import { lookupAgentCommandSessionById } from "../lib/agentCommandIndex";
import { useProcessRows, useVisibleInterval } from "../lib/useProcessRows";

const OUTPUT_POLL_MS = 500;

const FOCUS = "focus:outline-none focus-visible:outline focus-visible:outline-1 focus-visible:outline-offset-1 focus-visible:outline-accent";
const ACTION =
  `inline-flex items-center gap-1 h-6 px-2 rounded-md border border-edge bg-panel2/60 text-ui-10.5 font-medium text-muted transition-colors hover:text-txt hover:border-edge2 disabled:opacity-40 disabled:cursor-default ${FOCUS}`;

function StatusIcon({ row }: { row: Pick<ProcessRow, "state" | "exit_code" | "mode"> }) {
  const { tone } = processStatus(row);
  if (tone === "running") return <Loader2 size={12} className="shrink-0 animate-spin text-accent" aria-hidden />;
  if (tone === "good") return <CheckCircle2 size={12} className="shrink-0 text-good" aria-hidden />;
  return <XCircle size={12} className="shrink-0 text-risk" aria-hidden />;
}

/** Wall-clock elapsed for a running row, so it ticks between polls. */
function rowElapsed(row: ProcessRow, nowMs: number): number {
  if (!row.running) return row.elapsed_s;
  return Math.max(row.elapsed_s, nowMs / 1000 - row.started_at);
}

/** "Searched src for “foo”". A command with no title shows as it is. */
function useCommandLabel(command: string, running: boolean): string {
  return useMemo(() => {
    const title = commandTitle(command, running);
    return title ? commandTitleText(title) : command;
  }, [command, running]);
}

function ProcessListRow({ row, nowMs, onOpen }: { row: ProcessRow; nowMs: number; onOpen: (row: ProcessRow) => void }) {
  const status = processStatus(row);
  const label = useCommandLabel(row.command, row.running);
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(row)}
        className={`group flex w-full items-center gap-2 px-3 py-2 text-left border-b border-edge/60 transition-colors hover:bg-panel2/50 ${FOCUS}`}
        aria-label={`${label} · ${status.label}`}
        title={row.command}
        data-testid="process-row"
      >
        <StatusIcon row={row} />
        <span className="min-w-0 flex-1">
          <span className="block truncate font-sans text-ui-12 text-txt">{label}</span>
          <span className="block text-ui-10 text-faint">
            {status.label}
            <span className="tabular-nums"> · {formatElapsed(rowElapsed(row, nowMs))}</span>
          </span>
        </span>
        <ChevronRight size={12} className="shrink-0 text-faint group-hover:text-muted" aria-hidden />
      </button>
    </li>
  );
}

type ProcessRowsProps = { rows: ProcessRow[]; nowMs: number; onOpen: (row: ProcessRow) => void };

function ProcessRows({ label, rows, nowMs, onOpen }: ProcessRowsProps & { label: string }) {
  return (
    <ul className="flex flex-col" aria-label={label}>
      {rows.map((row) => <ProcessListRow key={row.job_id} row={row} nowMs={nowMs} onOpen={onOpen} />)}
    </ul>
  );
}

/** Running commands on top. All others are one collapsed row. */
function ProcessList({ rows, nowMs, onOpen, finishedOpen, onToggleFinished }: ProcessRowsProps & {
  finishedOpen: boolean;
  onToggleFinished: () => void;
}) {
  const running = rows.filter((r) => r.running);
  const finished = rows.filter((r) => !r.running);
  const failed = finished.filter((r) => processFailed(r.state)).length;
  return (
    <>
      {running.length ? <ProcessRows label="Running processes" rows={running} nowMs={nowMs} onOpen={onOpen} /> : null}
      {finished.length ? (
        <button
          type="button"
          onClick={onToggleFinished}
          aria-expanded={finishedOpen}
          className={`group flex w-full items-center gap-2 px-3 py-2 text-left text-ui-11 text-muted border-b border-edge/60 transition-colors hover:bg-panel2/50 hover:text-txt ${FOCUS}`}
          data-testid="process-finished"
        >
          <ChevronRight size={12} className={`shrink-0 text-faint transition-transform ${finishedOpen ? "rotate-90" : ""}`} aria-hidden />
          <span className="flex-1 tabular-nums">Finished {finished.length}</span>
          {failed ? <span className="text-ui-10 text-risk tabular-nums">{failed} failed</span> : null}
        </button>
      ) : null}
      {finished.length && finishedOpen ? (
        <ProcessRows label="Finished processes" rows={finished} nowMs={nowMs} onOpen={onOpen} />
      ) : null}
    </>
  );
}

/** Output that keeps the view at the bottom while the user has not scrolled up. */
function OutputView({ text, running }: { text: string; running: boolean }) {
  const ref = useRef<HTMLPreElement>(null);
  const pinned = useRef(true);
  useLayoutEffect(() => {
    const el = ref.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [text]);
  const shown = plainOutput(text);
  return (
    <pre
      ref={ref}
      onScroll={(e) => {
        const el = e.currentTarget;
        pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
      }}
      className="flex-1 min-h-0 overflow-auto m-0 px-3 py-2 bg-bg font-mono text-ui-11 leading-relaxed text-txt whitespace-pre-wrap break-words"
      data-testid="process-output"
      tabIndex={0}
      aria-label="Command output"
    >
      {shown || <span className="text-faint">{running ? "Waiting for output..." : "No output."}</span>}
    </pre>
  );
}

type Detail = {
  facts: ProcessRow | null;
  text: string;
  next: number;
  /** No live record: the view shows the transcript snapshot. */
  snapshot: boolean;
};

function ProcessDetail({
  target,
  row,
  listLoaded,
  nowMs,
  onBack,
}: {
  target: ProcessTarget;
  row: ProcessRow | null;
  listLoaded: boolean;
  nowMs: number;
  onBack: () => void;
}) {
  const jobId = row?.job_id ?? "";
  const [detail, setDetail] = useState<Detail>({ facts: null, text: "", next: 0, snapshot: false });
  const [pending, setPending] = useState<"" | "background" | "stop">("");
  const [notice, setNotice] = useState("");
  const inFlight = useRef(false);
  const detailRef = useRef(detail);
  detailRef.current = detail;

  const read = () => {
    if (!jobId || inFlight.current) return;
    inFlight.current = true;
    const since = detailRef.current.next;
    readProcessOutput(jobId, since).then((reply) => {
      if (!reply) {
        setDetail((d) => ({ ...d, snapshot: true }));
        return;
      }
      const { text: _t, offset: _o, next, gap: _g, ...facts } = reply;
      setDetail((d) => ({ facts, text: joinOutput(d.text, reply), next, snapshot: false }));
    }).catch(() => {
      /* the next poll tries again */
    }).finally(() => {
      inFlight.current = false;
    });
  };
  const running = (detail.facts ?? row)?.running ?? false;
  // Poll while it runs; one more read picks up the last chunk and exit code.
  useVisibleInterval(read, OUTPUT_POLL_MS, Boolean(jobId) && (running || !detail.facts?.finished_at));

  const facts = detail.facts ?? row;
  const noRecord = listLoaded && !row;
  const snapshotText = target.output || lookupAgentCommandSessionById(target.id)?.output || "";
  const text = facts && !detail.snapshot ? detail.text : snapshotText;
  const command = facts?.command || target.command;
  const status = facts ? processStatus(facts) : null;
  const label = useCommandLabel(command, Boolean(facts?.running));
  const [wholeCommand, setWholeCommand] = useState(false);

  const act = (kind: "background" | "stop") => {
    if (!jobId || pending) return;
    setPending(kind);
    setNotice("");
    const call = kind === "background" ? moveProcessToBackground(jobId) : stopProcess(jobId);
    call.then(
      (reply) => {
        if (!reply.ok) setNotice(kind === "background" ? "The command is no longer a running foreground command." : "The command is not running.");
        read();
      },
      (err: unknown) => setNotice(err instanceof Error ? err.message : "Request failed"),
    ).finally(() => setPending(""));
  };

  return (
    <div className="flex flex-col h-full min-h-0" data-testid="process-detail">
      <div className="flex items-center gap-1 px-2 py-1.5 border-b border-edge">
        <button type="button" onClick={onBack} className={`inline-flex items-center gap-0.5 h-6 px-1.5 rounded-md text-ui-10.5 text-faint hover:text-txt ${FOCUS}`}>
          <ChevronLeft size={12} aria-hidden /> All processes
        </button>
      </div>
      <div className="px-3 py-2 border-b border-edge flex flex-col gap-1.5">
        <span className="font-sans text-ui-12 text-txt break-words line-clamp-3" title={command} data-testid="process-title">{label}</span>
        <button
          type="button"
          onClick={() => setWholeCommand((v) => !v)}
          aria-expanded={wholeCommand}
          title={wholeCommand ? "Show one line" : command}
          className={`block w-full min-w-0 shrink-0 bg-transparent border-0 p-0 text-left font-mono text-ui-10 text-faint cursor-pointer transition-colors hover:text-muted ${
            wholeCommand ? "max-h-48 overflow-y-auto whitespace-pre-wrap break-all select-text" : "truncate"
          } ${FOCUS}`}
          data-testid="process-command"
        >
          {command}
        </button>
        {facts?.cwd ? <span className="font-mono text-ui-10 text-faint truncate" title={facts.cwd}>{facts.cwd}</span> : null}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-ui-10.5 text-muted" data-testid="process-facts">
          {facts && status ? (
            <>
              <span className="inline-flex items-center gap-1" data-testid="process-status">
                <StatusIcon row={facts} />
                {status.label}
              </span>
              <span className="tabular-nums" data-testid="process-elapsed">{formatElapsed(rowElapsed(facts, nowMs))}</span>
            </>
          ) : noRecord ? (
            <span className="text-faint">No live record. This shows the output that the transcript holds.</span>
          ) : (
            <span className="text-faint">Loading...</span>
          )}
        </div>
        {facts?.can_background || facts?.can_stop ? (
          <div className="flex items-center gap-1.5">
            {facts.can_background ? (
              <button type="button" className={ACTION} disabled={Boolean(pending)} onClick={() => act("background")} title="Keep the command running and let the pilot continue">
                <ArrowDownToLine size={11} aria-hidden /> {pending === "background" ? "Moving..." : "Run in background"}
              </button>
            ) : null}
            {facts.can_stop ? (
              <button type="button" className={ACTION} disabled={Boolean(pending)} onClick={() => act("stop")}>
                <Square size={10} aria-hidden /> {pending === "stop" ? "Stopping..." : "Stop"}
              </button>
            ) : null}
          </div>
        ) : null}
        {notice ? <p role="alert" className="m-0 text-ui-10.5 text-risk">{notice}</p> : null}
      </div>
      <OutputView text={text} running={Boolean(facts?.running)} />
    </div>
  );
}

export default function ProcessesPane({ sessionId }: { sessionId: string }) {
  useSyncExternalStore(subscribeProcessSelection, getProcessSelectionVersion, getProcessSelectionVersion);
  const target = processSelectionFor(sessionId);
  const { rows, loaded, error } = useProcessRows(sessionId);
  const [nowMs, setNowMs] = useState(() => Date.now());
  // The chat whose finished commands show. Another chat starts closed.
  const [finishedOpenFor, setFinishedOpenFor] = useState<string | null>(null);
  const finishedOpen = finishedOpenFor === sessionId;
  const anyRunning = rows.some((r) => r.running);
  useVisibleInterval(() => setNowMs(Date.now()), 1000, anyRunning);

  if (target) {
    return (
      <ProcessDetail
        key={`${sessionId}\u0000${target.id}`}
        target={target}
        row={matchProcess(rows, target.id)}
        listLoaded={loaded}
        nowMs={nowMs}
        onBack={() => selectProcess(null)}
      />
    );
  }

  const running = rows.filter((r) => r.running).length;
  return (
    <div className="flex flex-col h-full min-h-0 text-ui-12" data-testid="process-list">
      <div className="flex items-center justify-between px-3 py-2 border-b border-edge">
        <span className="uppercase tracking-wider text-ui-10 text-faint font-medium flex items-center gap-1.5">
          <TerminalSquare size={11} className="text-accent" aria-hidden /> Processes
        </span>
        <span className="text-ui-10 text-faint tabular-nums">{running ? `${running} running` : ""}</span>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto">
        {error ? <p role="alert" className="m-0 px-3 py-2 text-ui-10.5 text-risk">{error}</p> : null}
        {rows.length ? (
          <ProcessList
            rows={rows}
            nowMs={nowMs}
            onOpen={(row) => selectProcess({ id: row.job_id, command: row.command })}
            finishedOpen={finishedOpen}
            onToggleFinished={() => setFinishedOpenFor(finishedOpen ? null : sessionId)}
          />
        ) : loaded ? (
          <p className="m-0 px-3 py-6 text-center text-ui-11 text-faint">No commands in this chat yet.</p>
        ) : null}
      </div>
    </div>
  );
}
