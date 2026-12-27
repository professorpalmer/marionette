/**
 * The messages that the running turn did not read yet, under its work. "Send now"
 * ends the running step, and the turn reads them at once.
 */
import { SteerNote } from "../TranscriptList";
import type { InputReceipt, ServerQueueItem } from "../../lib/api";
import { steerRow } from "./transcriptItems";

export default function WaitingSteers({
  steers,
  receipts,
  sending,
  onSendNow,
  onImageClick,
}: {
  steers: ServerQueueItem[];
  /** The original of each message: its quote layout and its file names. */
  receipts: InputReceipt[];
  /** A press on "Send now" that the turn did not answer yet. */
  sending: boolean;
  onSendNow: (id: string) => void;
  onImageClick?: (url: string) => void;
}) {
  const last = steers[steers.length - 1];
  if (!last) return null;
  return (
    <div data-testid="waiting-steers">
      {steers.map((steer) => {
        const receipt = receipts.find((r) => r.id === steer.id);
        return (
          <SteerNote
            key={steer.id}
            onImageClick={onImageClick}
            item={steerRow({
              input_id: steer.id, text: steer.text,
              literal: receipt?.original_text, attachments: receipt?.attachments,
            })}
          >
            {/* One press sends all of them. */}
            {steer.id === last.id ? (
              <button
                type="button"
                disabled={sending}
                onClick={() => onSendNow(steer.id)}
                title="Do not wait for the running step. A running command goes on in the background."
                className="mt-0.5 px-2 min-h-6 rounded-md border border-edge/60 bg-panel text-ui-10 font-medium text-muted hover:text-txt hover:border-edge2 disabled:opacity-50 focus-visible:outline focus-visible:outline-accent transition-colors select-none"
              >
                Send now
              </button>
            ) : null}
          </SteerNote>
        );
      })}
    </div>
  );
}
