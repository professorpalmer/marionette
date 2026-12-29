/**
 * What the row of a tool says.
 *
 * A command shows the note that the model wrote with it ("Run the login tests"), as in Claude Code.
 * The app does not work out what a command does. With no note, the row shows the start of the
 * command. The full command is one click away.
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

/** How many characters of a command with no note show. */
const SHORT = 60;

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
export const LEADING_CD = /^(?:cd\s+(?:"[^"]*"|'[^']*'|(?:\\.|(?!&&)[^\s\\;])+)\s*(?:&&|;)\s*)+/;

/** The start of a command, without a leading `cd <dir> &&`. */
function shortCommand(command: string): string {
  const all = command.trim().replace(/\s+/g, " ");
  if (!all) return "a command";
  // The goal of `run_command_batch`.
  const batch = /^command batch \((.+)\)$/.exec(all);
  if (batch) return batch[1];
  return cutText(all.replace(LEADING_CD, "") || all, SHORT);
}

const LETTERS = new Intl.Segmenter("en", { granularity: "grapheme" });

/** The start of `text`, at most `max` letters with the ellipsis. An emoji is one letter. */
export function cutText(text: string, max: number): string {
  if (text.length <= max) return text;
  const letters: string[] = [];
  for (const { segment } of LETTERS.segment(text)) {
    letters.push(segment);
    if (letters.length > max) return `${letters.slice(0, max - 1).join("").trimEnd()}…`;
  }
  return text;
}
