/** Text shapes of keys and tokens: vendor key prefixes, bearer and JWT forms, key assignments. */
const SECRET_SOURCE =
  String.raw`(?:bearer\s+[a-z0-9._\-+=\/]+|sk-[a-z0-9_-]{8,}|api[_-]?key\s*[:=]\s*\S+|x-harness-token\s*[:=]\s*\S+|authorization\s*[:=]\s*\S+|AIza[0-9A-Za-z_\-]{10,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)`;

/** For replace(): every match. */
export const SECRET_LIKE = new RegExp(SECRET_SOURCE, "gi");

const SECRET_TEST = new RegExp(SECRET_SOURCE, "i");

export function hasSecretShape(text: string): boolean {
  return SECRET_TEST.test(text);
}
