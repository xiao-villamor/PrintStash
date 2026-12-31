export const LAST_COLLECTION_STORAGE_KEY = "printstash.last.collection";
export const LAST_VIEW_STORAGE_KEY = "printstash.last.view";

export type LastView = "models" | "docs";

export function vaultLocationKeys(userId?: number) {
  const suffix = userId === undefined ? "" : `.${userId}`;
  return {
    collection: LAST_COLLECTION_STORAGE_KEY + suffix,
    view: LAST_VIEW_STORAGE_KEY + suffix,
  };
}

export function parseLastCollection(raw: string | null): string | null {
  return raw && !/[\uD800-\uDFFF]/u.test(raw) ? raw : null;
}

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
