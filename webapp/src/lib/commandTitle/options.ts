/**
 * The options of each program, from `options.json`. The native client reads the same file.
 *
 * A title is right only when each word has its right meaning, so an option that the file does not
 * list makes the reading unsure. The caller then shows the raw text of the step.
 */
import file from "./options.json";
import { device, digits } from "./steps";

type Spec = {
  on?: string;
  val?: string;
  maybe?: string;
  num?: string;
  digits?: boolean;
  first?: boolean;
  long?: string[];
  longVal?: string[];
  two?: string[];
  last?: string[];
  out?: string[];
  /** Long options that need no value at the end: `git branch --merged`. */
  end?: string[];
};

type Option = { name: string; value: string | null };

const SPECS = new Map<string, Spec>();
{
  const all = file as Record<string, Spec | string>;
  for (const [name, entry] of Object.entries(all)) {
    if (!name) continue;
    const spec = typeof entry === "string" ? all[entry] : entry;
    if (typeof spec !== "string") SPECS.set(name, spec);
  }
}

/** The arguments of one command, sorted by what they are. */
export class Args {
  /** Each option by its name (`-n`, `--lines`) and its value. */
  readonly opts: Option[] = [];
  /** The words that are not options. */
  words: string[] = [];
  /**
   * The arguments from the first plain word on, for a program whose options end there. For an
   * option such as `python -c`: the arguments after it.
   */
  rest: string[] = [];
  /** The files that options such as `sort -o` name. */
  outs: string[] = [];
  /** Each option is in the file. */
  sure = true;

  has(...names: string[]): boolean {
    return this.opts.some((o) => names.includes(o.name));
  }

  values(...names: string[]): string[] {
    return this.opts.flatMap((o) => (names.includes(o.name) && o.value !== null ? [o.value] : []));
  }

  /** The last of `names`: a later option wins. */
  last(...names: string[]): Option | undefined {
    return this.opts.filter((o) => names.includes(o.name)).pop();
  }

  /** The value that counts: a later option wins. */
  value(...names: string[]): string | undefined {
    return this.last(...names)?.value ?? undefined;
  }
}

/** Is `name` in the file? */
export function known(name: string): boolean {
  return SPECS.has(name);
}

/** Reads `args` with the options of `name`. A program that is not in the file has no options. */
export function parse(name: string, args: readonly string[]): Args {
  const spec = SPECS.get(name) ?? {};
  const a = new Args();
  let i = 0;
  while (i < args.length) {
    const w = args[i];
    i += 1;
    if (w === "--") {
      a.rest = args.slice(i);
      for (const word of a.rest) a.words.push(word);
      break;
    }
    if (w === "-" || !w.startsWith("-")) {
      if (spec.first) {
        a.rest = args.slice(i - 1);
        a.words = a.rest;
        break;
      }
      a.words.push(w);
      continue;
    }
    // Options such as `node --eval` and `node -pe` have their whole name in the file.
    if (spec.last?.includes(w)) {
      a.opts.push({ name: w, value: null });
      a.rest = args.slice(i);
      break;
    }
    // `--eval=code`
    const eq = w.indexOf("=");
    if (eq > 0 && spec.last?.includes(w.slice(0, eq))) {
      a.opts.push({ name: w.slice(0, eq), value: w.slice(eq + 1) });
      a.rest = args.slice(i);
      break;
    }
    i = w.startsWith("--") ? long(spec, a, w, args, i) : letters(spec, a, w, args, i);
  }
  a.outs = a.values(...(spec.out ?? [])).filter((v) => v !== "-" && !device(v));
  return a;
}

/** Reads `--name`, `--name=value` or `--name value`. Gives the index of the next argument. */
function long(spec: Spec, a: Args, w: string, args: readonly string[], next: number): number {
  const eq = w.indexOf("=");
  const name = eq < 0 ? w : w.slice(0, eq);
  const key = name.slice(2);
  const given = eq < 0 ? null : w.slice(eq + 1);
  if (spec.longVal?.includes(key)) {
    const value = given ?? args[next] ?? null;
    if (value === null && !spec.end?.includes(key)) a.sure = false;
    a.opts.push({ name, value });
    return given === null ? next + 1 : next;
  }
  if (spec.two?.includes(name)) {
    if (next + 1 >= args.length) a.sure = false;
    a.opts.push({ name, value: null });
    return next + 2;
  }
  if (!spec.long?.includes(key)) a.sure = false;
  a.opts.push({ name, value: given });
  return next;
}

/** Reads `-abc`, `-n5` or `-n 5`. Gives the index of the next argument. */
function letters(spec: Spec, a: Args, w: string, args: readonly string[], next: number): number {
  const chars = Array.from(w).slice(1);
  for (let at = 0; at < chars.length; at++) {
    const c = chars[at];
    const name = `-${c}`;
    const attached = chars.slice(at + 1).join("") || null;
    if (spec.last?.includes(name)) {
      a.opts.push({ name, value: attached });
      a.rest = args.slice(next);
      return args.length;
    }
    if (spec.val?.includes(c)) {
      const value = attached ?? args[next] ?? null;
      if (value === null) a.sure = false;
      a.opts.push({ name, value });
      return attached === null ? next + 1 : next;
    }
    if (spec.maybe?.includes(c)) {
      a.opts.push({ name, value: attached });
      return next;
    }
    if (spec.num?.includes(c)) {
      if (attached !== null) {
        if (!digits(attached)) a.sure = false;
        a.opts.push({ name, value: attached });
        return next;
      }
      const number = next < args.length && digits(args[next]);
      a.opts.push({ name, value: number ? args[next] : null });
      return number ? next + 1 : next;
    }
    const isDigit = spec.digits === true && (digits(c) || c === "$");
    if (!spec.on?.includes(c) && !isDigit) a.sure = false;
    a.opts.push({ name, value: null });
    // `head -$N`
    if (c === "$") return next;
  }
  return next;
}
