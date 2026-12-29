import { uiText } from "@/lib/locale";
import type { ApiKeyAccess } from "@/types";

/** What a key may do, narrowest first. */
export const API_KEY_ACCESS = [
  "library_read",
  "library_upload",
  "library_edit",
  "library_write",
  "slicer_print",
  "account",
] as const satisfies readonly ApiKeyAccess[];

export function apiKeyAccessLabel(access: ApiKeyAccess): string {
  switch (access) {
    case "account":
      return uiText("Full account");
    case "library_read":
      return uiText("Read library");
    case "library_upload":
      return uiText("Read and upload");
    case "library_edit":
      return uiText("Read and edit");
    case "library_write":
      return uiText("Read, upload and edit");
    case "slicer_print":
      return uiText("Slicer printing");
  }
}

export function apiKeyAccessDetail(access: ApiKeyAccess): string {
  switch (access) {
    case "account":
      return uiText("Everything you can do, including printers and settings");
    case "library_read":
      return uiText("Search and download");
    case "library_upload":
      return uiText("Also add files, for a slicer or a script");
    case "library_edit":
      return uiText("Also change Models, without adding files");
    case "library_write":
      return uiText("All library work");
    case "slicer_print":
      return uiText("Read, upload, and queue prints from a slicer");
  }
}

const DAY = 24 * 60 * 60 * 1000;
const LIFETIMES = { "30": 30, "90": 90, "365": 365, never: null } as const;
type Lifetime = keyof typeof LIFETIMES;

/** A key being prepared, kept while the dialog or the section is closed. */
export interface KeyDraft {
  name: string;
  access: ApiKeyAccess;
  lifetime: Lifetime;
}

export const NEW_KEY: KeyDraft = { name: "", access: "library_read", lifetime: "90" };

export function keyExpiry(lifetime: Lifetime): string | null {
  const days = LIFETIMES[lifetime];
  return days === null ? null : new Date(Date.now() + days * DAY).toISOString();
}
