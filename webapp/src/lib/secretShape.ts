/**
 * Text shapes of keys and tokens.
 *
 * KEY_TOKEN needs a token-like value: a boundary before it, a digit in it and
 * a minimum length. Ordinary words such as "task-scheduler" or "bearer token"
 * do not match it. Diagnostics also redact the looser older forms.
 */
const KEY_TOKEN = [
  String.raw`(?<![a-z0-9])sk-(?=[a-z0-9_-]*\d)[a-z0-9_-]{16,}`,
  String.raw`(?<![a-z0-9])AIza[0-9A-Za-z_\-]{30,}`,
  String.raw`(?<![a-z0-9])ghp_[A-Za-z0-9]{20,}`,
  String.raw`(?<![a-z0-9])github_pat_[A-Za-z0-9_]{20,}`,
  String.raw`(?<![a-z0-9])(?:xoxe\.)?xox[a-z]-(?=[a-z0-9%+\/=_-]*\d)[a-z0-9%+\/=_-]{16,}`,
  String.raw`(?<![a-z0-9])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}`,
  String.raw`bearer\s+(?=[a-z0-9._\-+=\/]*\d)[a-z0-9._\-+=\/]{20,}`,
  String.raw`(?:api[_-]?key|x-harness-token|authorization)\s*[:=]\s*["']?(?=[^\s"']*\d)[^\s"']{16,}`,
].join("|");

const DIAGNOSTIC_LOOSE =
  String.raw`bearer\s+[a-z0-9._\-+=\/]+|sk-[a-z0-9]{8,}|api[_-]?key\s*[:=]\s*\S+|x-harness-token\s*[:=]\s*\S+|authorization\s*[:=]\s*\S+|AIza[0-9A-Za-z_\-]{10,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+`;

/** For replace() in diagnostics: every match, strict forms first. */
export const SECRET_LIKE = new RegExp(`(?:${KEY_TOKEN}|${DIAGNOSTIC_LOOSE})`, "gi");

const KEY_TOKEN_TEST = new RegExp(`(?:${KEY_TOKEN})`, "i");

/** True when the text holds something shaped like a real key or token. */
export function hasSecretShape(text: string): boolean {
  return KEY_TOKEN_TEST.test(text);
}
