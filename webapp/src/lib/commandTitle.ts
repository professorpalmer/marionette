/**
 * A short human title for a shell command: `rg -n foo src | head` is "Searched src for “foo”".
 *
 * The title comes from the command only, with a fixed table of programs. No model writes it, so it
 * is there at once and says the same thing each time. The app keeps the full command one step away.
 *
 * The rules:
 *
 * - A step that changes something (delete, push, stop, install, write) always shows in the title.
 *   A step that only reads can go into "+2 steps".
 * - Helpers say nothing: `cd`, `echo`, `date`, `head`, `sort`, `2>/dev/null`. `sleep` shows only
 *   when the command does nothing else.
 * - A program that the table does not know gives "Ran <program>". The title never guesses.
 * - `commandTitle/options.json` lists the options of each program. A step with an option that it
 *   does not list shows as it is: "Ran sort --what x". It counts as a step that changes something.
 * - A command with rare shell syntax (`case`, `[[`, arrays) shows as it is too.
 *
 * The native client has the same rules, and the same two files: `options.json` and
 * `commandTitle.vectors.json`, which holds the examples. Change the rules and the files in both.
 */
import { trim, type CommandKind, type Step } from "./commandTitle/steps";
import { onlyHelpers, run } from "./commandTitle/table";

export type { CommandKind } from "./commandTitle/steps";

export type CommandTitle = {
  /** What the first step does, for an icon. */
  kind: CommandKind;
  /** The first word or words: "Searched", or "Searching" while it runs. */
  verb: string;
  /** The rest: "src for “foo”, read lib.rs +2 steps". It can be empty. */
  rest: string;
};

export type ToolTitle = { past: string; now: string; object: string };

/** How many steps a title names, when no more of them change something. */
const SHOWN = 2;
/** A longer text (in UTF-8 bytes) has no title: a script of this size needs more than one line. */
const LONGEST = 50_000;

/** The whole title on one line. */
export function commandTitleText(title: CommandTitle): string {
  return title.rest ? `${title.verb} ${title.rest}` : title.verb;
}

/** How a tool other than a command reads. Null for a tool that the app names by its own words. */
export function toolTitle(name: string): ToolTitle | null {
  const t = (past: string, now: string, object: string): ToolTitle => ({ past, now, object });
  switch (name) {
    case "query_wiki": case "search_wiki": case "wiki": return t("Asked", "Asking", "the wiki");
    case "search_tools": return t("Looked for", "Looking for", "a tool");
    case "run_ipython": return t("Ran", "Running", "some Python");
    case "view_image": return t("Looked at", "Looking at", "an image");
    case "wait": return t("Waited", "Waiting", "for work to finish");
    case "read_output": case "read_tool_output": return t("Read", "Reading", "the output");
    case "browser": case "browser_use": return t("Used", "Using", "the browser");
    case "computer": case "computer_use": return t("Used", "Using", "the computer");
    case "manage_mcp": return t("Changed", "Changing", "MCP servers");
    case "call_mcp": return t("Used", "Using", "an MCP tool");
    case "get_mcp_tools": return t("Listed", "Listing", "the MCP tools");
    case "list_mcp_resources": return t("Listed", "Listing", "the MCP resources");
    case "read_mcp_resource": return t("Read", "Reading", "an MCP resource");
    case "mcp_auth": return t("Signed in to", "Signing in to", "an MCP server");
    case "relocate_session": return t("Moved", "Moving", "the session");
    case "memory": return t("Used", "Using", "memory");
    case "codegraph_search": case "codegraph_context": case "codegraph_affected": case "codegraph":
    case "search_codegraph":
      return t("Searched", "Searching", "the code graph");
    case "open_project": return t("Opened", "Opening", "a project");
    case "todo": case "todowrite": case "todo_write": return t("Updated", "Updating", "the plan");
    case "run_swarm": return t("Ran", "Running", "a swarm");
    case "run_parallel": return t("Ran", "Running", "workers");
    case "run_implement": return t("Ran", "Running", "a build worker");
    case "run_flow": case "flow_control": return t("Ran", "Running", "a flow");
    default: return null;
  }
}

/**
 * The title of `command`. `running` picks "Searching" over "Searched". Null when the command has
 * no words.
 */
export function commandTitle(command: string, running: boolean): CommandTitle | null {
  // The goal of `run_command_batch`: "command batch (4 commands)".
  const whole = trim(command);
  const batch = "command batch (";
  if (whole.startsWith(batch) && whole.endsWith(")")) {
    return { kind: "script", verb: running ? "Running" : "Ran", rest: whole.slice(batch.length, -1) };
  }
  if (command.length > LONGEST || new TextEncoder().encode(command).length > LONGEST) return null;
  const found: Step[] = [];
  const seen = new Set<string>();
  for (const step of run(command, 0)) {
    const key = JSON.stringify([step.kind, step.past, step.object, step.writes]);
    if (seen.has(key)) continue;
    seen.add(key);
    found.push(step);
  }
  // A pause says nothing beside real work.
  const work = found.filter((s) => s.kind !== "wait");
  const steps = work.length ? work : found;
  if (!steps.length) {
    const helper = onlyHelpers(command);
    if (!helper) return null;
    steps.push(helper);
  }
  // Each step that writes shows. The first reads fill the places that are left.
  let room = Math.max(0, SHOWN - steps.filter((s) => s.writes).length);
  const shown = steps.filter((s) => {
    if (s.writes) return true;
    if (room === 0) return false;
    room -= 1;
    return true;
  });
  const first = shown[0];
  if (!first) return null;
  const word = (s: Step) => (running ? s.now : s.past);
  let rest = first.object;
  for (let i = 1; i < shown.length; i++) {
    const before = shown[i - 1];
    const s = shown[i];
    rest += ", ";
    // "Read a.rs, b.rs": the same verb shows once.
    const again = before.past === s.past && before.object !== "" && s.object !== "";
    if (!again) rest += lowerFirst(word(s)) + (s.object ? " " : "");
    rest += s.object;
  }
  const hidden = steps.length - shown.length;
  if (hidden === 1) rest += " +1 step";
  else if (hidden > 1) rest += ` +${hidden} steps`;
  // "Pushed, checked git status": the first step has no object.
  const bare = rest.startsWith(", ");
  return { kind: first.kind, verb: bare ? `${word(first)},` : word(first), rest: trim(bare ? rest.slice(2) : rest) };
}

function lowerFirst(s: string): string {
  return s.slice(0, 1).toLowerCase() + s.slice(1);
}
