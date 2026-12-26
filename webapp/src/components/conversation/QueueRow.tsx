/**
 * One message that the agent did not read yet, above the composer: a message
 * for the running turn, a queued prompt, or one that a Stop kept. A press on the
 * text moves it to the draft.
 */
import type { HTMLAttributes } from "react";
import { GripVertical, Image as ImageIcon, X } from "lucide-react";
import type { ServerQueueItem } from "../../lib/api";

export default function QueueRow({
  item,
  tag,
  tagTitle,
  quietTag = false,
  onEdit,
  onRemove,
  onSendNow,
  onMove,
  drag,
  dragging = false,
  dragOver = false,
}: {
  item: ServerQueueItem;
  tag?: string;
  tagTitle?: string;
  quietTag?: boolean;
  onEdit: (item: ServerQueueItem) => void;
  onRemove: (id: string) => void;
  onSendNow: (id: string) => void;
  /** Only a queued prompt has a place in the order. */
  onMove?: (by: -1 | 1) => void;
  drag?: HTMLAttributes<HTMLDivElement>;
  dragging?: boolean;
  dragOver?: boolean;
}) {
  return (
    <div
      data-testid="queue-row"
      {...drag}
      className={`flex items-center gap-2 bg-panel2/60 border rounded-lg px-2.5 py-1 text-ui-11 text-muted transition-colors select-none
        ${dragging ? "opacity-40" : ""}
        ${dragOver ? "border-accent/40 bg-accent/5" : "border-edge/60 hover:border-edge2"}`}
    >
      {drag && (
        <div className="text-faint hover:text-muted cursor-grab active:cursor-grabbing flex items-center justify-center shrink-0">
          <GripVertical size={11} />
        </div>
      )}
      {tag && (
        <span
          title={tagTitle}
          className={`shrink-0 text-ui-9 uppercase font-bold px-1 py-0.5 rounded ${quietTag ? "bg-edge/60 text-muted" : "bg-accent/15 text-accent"}`}
        >
          {tag}
        </span>
      )}
      <button
        type="button"
        onClick={() => onEdit(item)}
        onKeyDown={onMove && ((event) => {
          if (event.altKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
            event.preventDefault();
            onMove(event.key === "ArrowUp" ? -1 : 1);
          }
        })}
        aria-label={`Edit waiting message: ${item.text}`}
        aria-keyshortcuts={onMove && "Alt+ArrowUp Alt+ArrowDown"}
        title={`${item.text}\nEdit${onMove ? "; Alt+Up or Alt+Down to reorder" : ""}`}
        className="truncate flex-1 min-w-0 min-h-6 text-left rounded cursor-pointer hover:text-txt hover:underline focus-visible:outline focus-visible:outline-accent transition-colors"
      >
        {item.text}
      </button>
      {item.images && item.images.length > 0 && (
        <span
          title={`${item.images.length} image attachment(s)`}
          className="shrink-0 flex items-center gap-0.5 text-ui-9 font-semibold px-1 py-0.5 bg-panel border border-edge/60 text-faint rounded"
        >
          <ImageIcon size={9} />{item.images.length}
        </span>
      )}
      <button
        type="button"
        onClick={() => onSendNow(item.id)}
        title="Send now. A running turn stops first."
        aria-label={`Send now: ${item.text}`}
        className="shrink-0 min-h-6 px-2 rounded border border-edge/60 bg-panel text-ui-10 font-semibold text-muted hover:text-txt hover:border-edge2 focus-visible:outline focus-visible:outline-accent transition-colors"
      >
        Send now
      </button>
      <button
        type="button"
        onClick={() => onRemove(item.id)}
        title="Remove"
        aria-label={`Remove message: ${item.text}`}
        className="min-w-6 min-h-6 flex items-center justify-center rounded text-faint hover:text-risk hover:bg-risk/10 focus-visible:outline focus-visible:outline-accent border border-transparent hover:border-risk/20 transition-colors shrink-0"
      >
        <X size={11} />
      </button>
    </div>
  );
}
