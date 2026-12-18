import { TerminalSquare } from "lucide-react";
import { openProcessList } from "../../lib/processes";
import { useProcessRows } from "../../lib/useProcessRows";

/**
 * Composer way into the Processes pane. Hidden until this chat ran a
 * command. The label counts running commands; the icon alone means none run.
 */
export default function ProcessesChip({ sessionId }: { sessionId: string }) {
  const { rows } = useProcessRows(sessionId);
  if (!rows.length) return null;
  const running = rows.filter((r) => r.running).length;
  const label = running ? `${running} running` : "";
  return (
    <button
      type="button"
      onClick={openProcessList}
      title={running ? `${running} command${running === 1 ? "" : "s"} running. Show processes.` : "Show processes"}
      aria-label={running ? `Processes: ${running} running` : "Processes"}
      data-testid="composer-processes-chip"
      className={`composer-control px-1.5 rounded-md text-ui-10.5 tabular-nums flex items-center gap-1 shrink-0 border transition-colors
        ${running ? "text-accent bg-accent/10 border-accent/20 hover:bg-accent/15" : "text-faint hover:text-muted bg-panel2/40 border-edge/30 hover:bg-panel2/80"}`}
    >
      <TerminalSquare size={12} aria-hidden />
      {label ? <span>{label}</span> : null}
    </button>
  );
}
