import { run } from "./commandTitle/table";

/**
 * Risk of a one-click Run of a transcript command. "write" commands delete,
 * move, or change files, git state, packages, or processes, or send a request.
 * A Run of a "write" command needs a confirm, and so does a command that the
 * title table cannot read, such as `curl ... | sh`, and each text with the
 * word `sudo` or `doas`, also when it is only a search for that word. A script
 * or a program that the table does not know counts as "read".
 */
export type CommandRisk = "read" | "write";

export function commandRisk(command: string): CommandRisk {
  const text = String(command || "");
  const changes = run(text, 0).some((s) => s.raw || (s.writes && s.kind !== "script" && s.kind !== "build"));
  return changes || /\b(sudo|doas)\b/.test(text) ? "write" : "read";
}
