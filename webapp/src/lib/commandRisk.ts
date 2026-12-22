import { asksRoot, run } from "./commandTitle/table";

/**
 * Risk of a one-click Run of a transcript command. "write" commands delete,
 * move, or change files, git state, packages, or processes, send a request,
 * or run with `sudo`. A Run of a "write" command needs a confirm, and so does
 * a command that the title table cannot read, such as `curl ... | sh`. A
 * script or a program that the table does not know counts as "read".
 */
export type CommandRisk = "read" | "write";

export function commandRisk(command: string): CommandRisk {
  const text = String(command || "");
  const steps = run(text, 0);
  const asks = steps.some((s) => s.raw || s.root || (s.writes && s.kind !== "script" && s.kind !== "build"));
  return asks || asksRoot(text) ? "write" : "read";
}
