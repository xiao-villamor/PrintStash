const NAMED: { [entity: string]: string } = {
  amp: "&",
  apos: "'",
  gt: ">",
  lt: "<",
  nbsp: " ",
  quot: '"',
};

function character(entity: string, name: string): string {
  if (!name.startsWith("#")) return NAMED[name.toLowerCase()] ?? entity;
  const code = /^#x/i.test(name) ? parseInt(name.slice(2), 16) : Number(name.slice(1));
  return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : entity;
}

/** The text a provider's HTML shows, one line per block; undefined when empty or over the limit. */
export function htmlText(value: unknown, maximum: number): string | undefined {
  if (typeof value !== "string" || !value) return undefined;
  const plain = value
    .replace(/<\s*(script|style)[^>]*>[\s\S]*?(?:<\s*\/\s*\1\s*>|$)/gi, "")
    .replace(/<\s*br\s*\/?>/gi, "\n")
    .replace(/<\s*\/\s*(p|div|li|tr|figure|h[1-6])\s*>/gi, "\n")
    .replace(/<\s*\/\s*t[dh]\s*>/gi, " ")
    .replace(/<[^>]*>/g, "")
    .replace(/&(#x[0-9a-f]{1,6}|#\d{1,7}|[a-z]+);/gi, character)
    .normalize("NFC")
    .replace(/\r\n?/g, "\n")
    .replace(/[ \t\u00A0]+/g, " ")
    .replace(/ ?\n ?/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return plain &&
    plain.length <= maximum &&
    // oxlint-disable-next-line no-control-regex -- reject control bytes from provider HTML, retaining line breaks.
    !/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/.test(plain)
    ? plain
    : undefined;
}
