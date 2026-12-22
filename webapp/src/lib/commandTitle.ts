/**
 * What the row of a tool says.
 *
 * A command shows the note that the model wrote with it ("Run the login tests"), as in Claude Code.
 * The app does not work out what a command does. With no note, the row names the program and the
 * last path: "Ran sed … send_loop.py". The full command is one click away.
 *
 * The note is a label only. No check reads it: `commandRisk` reads the command.
 *
 * The native client has the same rules in `crates/command-title`.
 */

export type RowTitle = {
  /** The bright first word: "Run", "Ran" or "Running". */
  verb: string;
  /** The rest: "the login tests". It can be empty. */
  rest: string;
};

export type ToolTitle = { past: string; now: string; object: string };

/** A longer command shows its program and its last file. */
const SHORT = 48;

/** The whole title on one line. */
export function titleText(title: RowTitle): string {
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

/** The title of a command. `running` picks "Running" over "Ran" when there is no note. */
export function commandTitle(command: string, note: string | undefined, running: boolean): RowTitle {
  const words = (note || "").trim().split(/\s+/).filter(Boolean);
  if (words.length) return { verb: words[0], rest: words.slice(1).join(" ") };
  return { verb: running ? "Running" : "Ran", rest: shortCommand(command) };
}

/** One or more `cd <dir> &&` (or `;`) at the start of a command. */
export const LEADING_CD = /^(?:cd\s+(?:"[^"]*"|'[^']*'|\S+)\s*(?:&&|;)\s*)+/;

/** `cd ~/app && sed -n 1,5p a.py | head -90 && sed -n 3p src/b.py` is "sed … b.py". */
function shortCommand(command: string): string {
  const all = command.trim().replace(/\s+/g, " ");
  if (!all) return "a command";
  // The goal of `run_command_batch`.
  const batch = /^command batch \((.+)\)$/.exec(all);
  if (batch) return batch[1];
  const text = all.replace(LEADING_CD, "") || all;
  if (text.length <= SHORT) return text;
  // A quoted name can have a space.
  const words = text.match(/(?:"[^"]*"|'[^']*'|[^\s"'])+|\S+/g) ?? [text];
  const at = Math.max(0, words.findIndex((w) => !/^\w+=/.test(w)));
  const program = words[at];
  const file = words.slice(at + 1).reverse().filter(isPath).map(lastPart)[0];
  return `${cut(lastPart(program))} …${file ? ` ${cut(file)}` : ""}`;
}

/** A word with a dot or a slash that is no option, number, address, device or shell mark. */
function isPath(word: string): boolean {
  const w = bare(word);
  return /[./]/.test(w) && !/^-|^\/dev\/|:\/\/|[|<>&;$`*{}()\\=]|^[\d.,:]+$|^[./]+$/.test(w);
}

function bare(word: string): string {
  return word.replace(/^["'(]+|["');,]+$/g, "");
}

function lastPart(word: string): string {
  return bare(word).split("/").filter(Boolean).pop() || word;
}

function cut(word: string): string {
  return word.length > 40 ? `${word.slice(0, 39)}…` : word;
}
