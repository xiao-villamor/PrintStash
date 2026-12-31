import type { DocumentFields, DraftBase } from "./draft";

const PREFIX = "printstash.document-draft";
const LIFETIME_MS = 30 * 24 * 60 * 60 * 1000;

/** The account and the Document a draft belongs to. */
export type DraftOwner = { userId: number; document: string };
export type DraftContent = { base: DraftBase; fields: DocumentFields };
export type StoredDraft = DraftContent & { key: string; savedAt: string };

export function ownerPrefix({ userId, document }: DraftOwner): string {
  return `${PREFIX}.${userId}.${document}.`;
}

// oxlint-disable anti-slop/no-runtime-typeof -- Persisted drafts are foreign input; accept only the documented shape.
function isFields(value: Partial<DocumentFields> | null | undefined): value is DocumentFields {
  return (
    typeof value?.name === "string" &&
    typeof value.body === "string" &&
    (value.model_visibility === null ||
      value.model_visibility === "collection" ||
      value.model_visibility === "direct" ||
      value.model_visibility === "subtree")
  );
}

function isBase(value: Partial<DraftBase> | null | undefined): value is DraftBase {
  if (!isFields(value)) return false;
  const { edit_epoch: epoch, edit_version: version }: Partial<DraftBase> = value;
  return (
    (epoch === null && version === null) ||
    (typeof epoch === "string" && Number.isSafeInteger(version))
  );
}

function parseDraft(key: string, raw: string | null): StoredDraft | null {
  if (raw === null) return null;
  try {
    const value: Partial<StoredDraft> | null = JSON.parse(raw);
    if (!value || typeof value.savedAt !== "string") return null;
    if (Number.isNaN(Date.parse(value.savedAt))) return null;
    if (!isBase(value.base) || !isFields(value.fields)) return null;
    return { key, savedAt: value.savedAt, base: value.base, fields: value.fields };
  } catch {
    return null;
  }
}
// oxlint-enable anti-slop/no-runtime-typeof

function readDrafts(prefix: string): StoredDraft[] {
  return Object.keys(localStorage)
    .filter((key) => key.startsWith(prefix))
    .flatMap((key) => parseDraft(key, localStorage.getItem(key)) ?? []);
}

function hasExpired({ savedAt }: StoredDraft): boolean {
  return Date.now() - Date.parse(savedAt) > LIFETIME_MS;
}

/** Drafts that this account left unsaved in this browser, newest first. */
export function storedDrafts(owner: DraftOwner, exceptKey: string | null): StoredDraft[] {
  try {
    return readDrafts(ownerPrefix(owner))
      .filter((draft) => draft.key !== exceptKey && !hasExpired(draft))
      .sort((a, b) => b.savedAt.localeCompare(a.savedAt));
  } catch {
    return [];
  }
}

/** Forgets the drafts, of any guide, that nobody has touched for their whole lifetime. */
export function dropExpiredDrafts(): void {
  try {
    for (const draft of readDrafts(`${PREFIX}.`).filter(hasExpired)) {
      localStorage.removeItem(draft.key);
    }
  } catch {}
}

export function isDraftStored(key: string): boolean {
  try {
    return localStorage.getItem(key) !== null;
  } catch {
    return false;
  }
}

export function removeStoredDraft(key: string): void {
  try {
    localStorage.removeItem(key);
  } catch {}
}

export function writeDraft(key: string, { base, fields }: DraftContent): boolean {
  try {
    localStorage.setItem(key, JSON.stringify({ savedAt: new Date().toISOString(), base, fields }));
    return true;
  } catch {
    return false;
  }
}
