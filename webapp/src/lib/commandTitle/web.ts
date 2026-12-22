/** What a request does. */
import { parse, type Args } from "./options";
import { device, any, clip, LONG, names, plain, raw, read, write, type Step } from "./steps";

/** The host of an address, in words. */
export function host(url: string): string {
  const address = url.replace(/^[A-Za-z0-9+.-]+:\/\//, "").split(/[/?#]/, 1)[0];
  const full = address.slice(address.lastIndexOf("@") + 1).toLowerCase();
  // `[::1]:8080` has its colons in brackets.
  const plain = (full.startsWith("[") ? full.slice(1).split("]", 1)[0] : full.split(":", 1)[0].replace(/\.+$/, ""))
    // `::ffff:127.0.0.1` and `::ffff:7f00:1`
    .replace(/^::ffff:(?=.*\.)/, "").replace(/^::ffff:7f..:.*$/, "::1").replace(/^::ffff:(?=[0:]*:[0:]*$)/, "::");
  if (!plain || /[$`{]/.test(full)) return "a web page";
  const local = ["localhost", "0.0.0.0"].includes(plain) || /^(?=.*:)[0:]*1?$/.test(plain) || /^127\.[0-9.]*$/.test(plain) || plain.endsWith(".localhost");
  if (local) return "a local server";
  return clip(plain.replace(/^www\.(?=.*\.)/, ""), LONG);
}

const CURL_BODY = ["-d", "--data", "--data-ascii", "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form", "--form-string", "--json"];

export function curl(args: readonly string[], a: Args): Step[] {
  // A file with options, or commands to the server, can do anything.
  if (a.has("-K", "--config", "-Q", "--quote")) return [raw("curl", args)];
  const to = host(a.value("--url") ?? a.words[0] ?? "");
  const method = a.values("-X", "--request").pop();
  const body = a.has(...CURL_BODY) && !a.has("-G", "--get");
  // A body goes out also with `-X GET`.
  const sends = body || a.has("-T", "--upload-file") || (method !== undefined && !["GET", "HEAD", "OPTIONS"].includes(method.toUpperCase()));
  const files = a.values("-o", "--output").filter((o) => o !== "-" && !device(o));
  const saves = files.length > 0 || a.has("-O", "--remote-name", "--remote-name-all");
  if (sends) {
    const sent = write("web", "Sent a request to", "Sending a request to", to);
    return saves ? [sent, write("edit", "Wrote", "Writing", names(files, "a file"))] : [sent];
  }
  return [saves ? write("web", "Downloaded from", "Downloading from", to) : read("web", "Fetched", "Fetching", to)];
}

export function wget(args: readonly string[], a: Args): Step {
  const to = host(a.words[0] ?? "");
  const reads = ["GET", "HEAD", "OPTIONS"].includes(a.values("--method").pop()?.toUpperCase() ?? "GET");
  if (!reads || a.has("--post-data", "--post-file", "--body-data", "--body-file")) {
    return write("web", "Sent a request to", "Sending a request to", to);
  }
  if (a.has("-i", "--input-file", "-e")) return raw("wget", args);
  const out = a.values("-O", "--output-document").pop();
  const shows = a.has("--spider") || out === "-" || (out !== undefined && device(out));
  return shows ? read("web", "Fetched", "Fetching", to) : write("web", "Downloaded from", "Downloading from", to);
}

/** One of them, and many of them. */
const GITHUB: Record<string, [string, string]> = {
  pr: ["a pull request", "pull requests"],
  issue: ["an issue", "issues"],
  run: ["CI", "CI"],
  workflow: ["CI", "CI"],
  release: ["a release", "releases"],
  repo: ["a repo", "repos"],
  gist: ["a gist", "gists"],
  secret: ["repo settings", "repo settings"],
  variable: ["repo settings", "repo settings"],
  auth: ["the GitHub sign-in", "the GitHub sign-in"],
};

/** The words for `gh <noun> <verb>`. `*` is any noun. */
const GITHUB_WRITES: Record<string, [string, string]> = {
  "pr create": ["Opened", "Opening"],
  "issue create": ["Opened", "Opening"],
  "release create": ["Made", "Making"],
  "repo create": ["Made", "Making"],
  "gist create": ["Made", "Making"],
  "* comment": ["Commented on", "Commenting on"],
  "pr review": ["Reviewed", "Reviewing"],
  "pr checkout": ["Checked out", "Checking out"],
  "issue close": ["Closed", "Closing"],
  "pr reopen": ["Reopened", "Reopening"],
  "issue reopen": ["Reopened", "Reopening"],
  "repo clone": ["Cloned", "Cloning"],
  "workflow run": ["Started", "Starting"],
  "run rerun": ["Started", "Starting"],
  "run cancel": ["Stopped", "Stopping"],
  "run download": ["Downloaded from", "Downloading from"],
  "release download": ["Downloaded from", "Downloading from"],
};

const GITHUB_CHANGES = [
  "edit", "ready", "lock", "unlock", "pin", "unpin", "set", "sync", "fork", "rename", "archive", "upload", "enable",
  "disable", "update-branch",
];

export function gh(args: readonly string[], a: Args): Step[] {
  const noun = a.words[0] ?? "";
  const verb = a.words[1] ?? "";
  if (noun === "api") return [githubApi(args, a.rest.slice(1))];
  if (noun === "search" || noun === "status") return [read("web", "Checked", "Checking", "GitHub")];
  if (!Object.hasOwn(GITHUB, noun)) return [raw("gh", args)];
  const [one, many] = GITHUB[noun];
  if (verb === "list") return [read("web", "Checked", "Checking", many)];
  if (["view", "status", "diff", "checks", "verify", "token"].includes(verb)) return [read("web", "Checked", "Checking", one)];
  if (verb === "watch") return [read("web", "Watched", "Watching", one)];
  if (verb === "merge" && any(a.rest.slice(2), ["--auto", "--disable-auto"])) return [raw("gh", args)];
  if (noun === "pr" && (verb === "merge" || verb === "close")) {
    const merged = verb === "merge" ? write("web", "Merged", "Merging", one) : write("web", "Closed", "Closing", one);
    const b = parse(`gh pr ${verb}`, a.rest.slice(2));
    if (!b.sure) return [raw("gh", args)];
    const drop = b.last("-d", "--delete-branch");
    const drops = drop !== undefined && !/^(false|f|0)$/i.test(drop.value ?? "");
    return drops ? [merged, write("delete", "Deleted", "Deleting", "its branch")] : [merged];
  }
  for (const key of [`${noun} ${verb}`, `* ${verb}`]) {
    if (Object.hasOwn(GITHUB_WRITES, key)) return [write("web", ...GITHUB_WRITES[key], one)];
  }
  if (verb === "delete" || verb === "delete-asset") return [write("delete", "Deleted", "Deleting", one)];
  if (GITHUB_CHANGES.includes(verb)) return [write("web", "Changed", "Changing", one)];
  return [raw("gh", args)];
}

/** Can a GraphQL text change something? A yes can be wrong, a no cannot. */
function mutates(given: string): boolean {
  const query = plain(given);
  if (query.includes('"""')) return true;
  const code = query.split("$mutation").join("$").replace(/"(?:\\[^]|[^"\\])*("|$)|#[^\n\r]*/g, "  ");
  return /(^|[^\p{Alphabetic}\p{N}_])mutation(?![\p{Alphabetic}\p{N}_])/u.test(code);
}

function githubApi(all: readonly string[], args: readonly string[]): Step {
  const a = parse("gh api", args);
  if (!a.sure) return raw("gh", all);
  const fields = a.values("-f", "-F", "--field", "--raw-field");
  const input = a.has("--input");
  const method = a.values("-X", "--method").pop()?.toUpperCase();
  let changes = method !== undefined || fields.length > 0 || input;
  if (["GET", "HEAD", "OPTIONS"].includes(method ?? "")) {
    changes = false;
  } else if (a.words[0] === "graphql") {
    // A query in words, not `query=@file`.
    const queries = fields.filter((f) => f.startsWith("query="));
    changes = input || !queries.length
      || queries.some((f) => mutates(f) || f.startsWith("query=@") || f.startsWith("query=$"));
  }
  return changes ? write("web", "Changed", "Changing", "GitHub") : read("web", "Asked", "Asking", "GitHub");
}
