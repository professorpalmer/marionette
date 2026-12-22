import { run } from "./commandTitle/table";

/**
 * Risk of a one-click Run of a transcript command. "write" commands delete,
 * move, or change files, git state, packages, or processes, or send a
 * request. A Run of a "write" command needs a confirm, and so does a command
 * that the title table cannot read. A script or a program that the table does
 * not know counts as "read".
 */
export type CommandRisk = "read" | "write";

/** `sudo` and `doas` can change the machine. `curl ... | sh` runs downloaded code. */
const ALWAYS = /(?:^|[\s;&|(])(?:sudo|doas)\s|\|\s*(?:ba|z)?sh\b/;

export function commandRisk(command: string): CommandRisk {
  const text = String(command || "");
  const changes = run(text, 0).some((s) => s.writes && (s.raw || (s.kind !== "script" && s.kind !== "build")));
  return changes || ALWAYS.test(text) ? "write" : "read";
}
