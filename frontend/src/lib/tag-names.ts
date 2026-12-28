/** What two spellings of one tag share. The server resolves tag names the same way. */
export function tagKey(name: string): string {
  return name
    .normalize("NFC")
    .toLowerCase()
    .replace(/[\s,_-]+/g, "-")
    .replace(/^-|-$/g, "");
}

/** Tag names as one form value. A comma inside a name would split it in two. */
export function tagFormValue(names: readonly string[]): string | undefined {
  return names.length ? names.map((name) => name.replaceAll(",", " ")).join(",") : undefined;
}
