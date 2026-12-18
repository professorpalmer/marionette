import {
  closeSealedTurns,
  groupAgentActivity,
  type GroupedItem,
  type Item,
} from "../../components/TranscriptList";

/** The rows a user sees, top to bottom, as short words. */
export function transcriptShape(items: Item[], liveTurnOpen: boolean): string[] {
  return closeSealedTurns(groupAgentActivity(items), liveTurnOpen).map(rowWord);
}

function rowWord(row: GroupedItem): string {
  if (row.kind === "msg") return row.msg.role === "user" ? "user" : "message";
  if (row.kind !== "activity_group") return row.kind;
  const members = row.items.map((item) => {
    if (item.kind === "card") return item.card.kind;
    if (item.kind === "msg") return "worker_message";
    return item.kind;
  });
  return `group(${members.join(" ")})`;
}
