export const STARTUP_PAGE_CHANGED = "printstash:startup-page-changed";

export type StartupPage = "/" | "/home";

function readLocal(key: string) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeLocal(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

export function readStartupPage(userId: number): StartupPage {
  return readLocal(`printstash.startup-page.${userId}`) === "/home" ? "/home" : "/";
}

export function setStartupPage(userId: number, page: StartupPage) {
  const saved = writeLocal(`printstash.startup-page.${userId}`, page);
  if (saved) window.dispatchEvent(new Event(STARTUP_PAGE_CHANGED));
  return saved;
}

export function rememberCollectionId(userId: number, id: number) {
  writeLocal(`printstash.last-verified-collection.${userId}`, String(id));
}

export function positiveId(value: string | null): number | null {
  if (!value || !/^[1-9]\d*$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) ? id : null;
}

export function readLastCollectionId(userId: number) {
  return positiveId(readLocal(`printstash.last-verified-collection.${userId}`));
}

export function cleanLibraryEntry(
  href: string,
  type: PerformanceNavigationTiming["type"] | undefined,
) {
  return href === "/" && (type === undefined || type === "navigate");
}

let documentEntryKey: string | null = null;

export function captureDocumentEntry(href: string, key: string | undefined) {
  // SAFETY: The browser supplies PerformanceNavigationTiming entries for this entry type.
  const [navigation] = performance.getEntriesByType("navigation") as PerformanceNavigationTiming[];
  documentEntryKey = cleanLibraryEntry(href, navigation?.type) ? (key ?? null) : null;
}

export function isDocumentLibraryEntry(key: string | undefined) {
  return documentEntryKey !== null && documentEntryKey === key;
}

export function retireDocumentEntry() {
  documentEntryKey = null;
}
