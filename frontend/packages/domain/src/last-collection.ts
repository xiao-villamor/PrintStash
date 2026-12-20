export const LAST_COLLECTION_STORAGE_KEY = "printstash.last.collection";
export const LAST_VIEW_STORAGE_KEY = "printstash.last.view";

/** Which tab of the vault the user last had open. */
export type LastView = "models" | "docs";

/** Only legacy callers omit the account. A scoped read never inherits global values. */
export function vaultLocationKeys(userId?: number) {
  const suffix = userId === undefined ? "" : `.${userId}`;
  return {
    collection: LAST_COLLECTION_STORAGE_KEY + suffix,
    view: LAST_VIEW_STORAGE_KEY + suffix,
  };
}

export function parseLastCollection(raw: string | null): string | null {
  // A lone UTF-16 surrogate cannot be encoded in a route. Unicode mode keeps valid pairs intact.
  return raw && !/[\uD800-\uDFFF]/u.test(raw) ? raw : null;
}

/** Unknown values, including the retired multipart tab, open the model grid. */
export function parseLastView(raw: string | null): LastView {
  return raw === "docs" ? "docs" : "models";
}

export function vaultHref(rawPath: string | null, rawView: string | null): string {
  const path = parseLastCollection(rawPath);
  const view = parseLastView(rawView);
  const parts: string[] = [];
  if (path) parts.push(`c=${encodeURIComponent(path)}`);
  if (view !== "models") parts.push(`v=${view}`);
  return parts.length ? `/?${parts.join("&")}` : "/";
}
