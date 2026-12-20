export * from "@printstash/domain/metadata-preferences";
import {
  METADATA_FIELDS as fields,
  DEFAULT_METADATA_PREFERENCES,
  METADATA_PREFERENCE_STORAGE_KEY,
  parseMetadataPreferences,
  type MetadataPreferences,
} from "@printstash/domain/metadata-preferences";
import { knownUiText } from "./locale";

export const METADATA_FIELDS = fields.map((field) => ({
  ...field,
  get label() {
    return knownUiText(field.label);
  },
}));

// Preferences are browser-local; failed persistence retains this document's choice.
let documentChoice: { value: MetadataPreferences; pending: boolean } | null = null;

export function readMetadataPreferences(): MetadataPreferences {
  if (!("localStorage" in globalThis)) return { ...DEFAULT_METADATA_PREFERENCES };
  if (documentChoice?.pending) return { ...documentChoice.value };
  let raw: string | null;
  try {
    raw = globalThis.localStorage.getItem(METADATA_PREFERENCE_STORAGE_KEY);
  } catch {
    return { ...(documentChoice?.value ?? DEFAULT_METADATA_PREFERENCES) };
  }
  const value = parseMetadataPreferences(raw);
  documentChoice = { value, pending: false };
  return { ...value };
}

export function writeMetadataPreferences(preferences: MetadataPreferences): void {
  if (!("window" in globalThis)) return;
  const raw = JSON.stringify(preferences);
  documentChoice = { value: { ...preferences }, pending: true };
  try {
    window.localStorage.setItem(METADATA_PREFERENCE_STORAGE_KEY, raw);
    documentChoice.pending = false;
  } catch {
    // Optional storage must not discard the user's current display choice.
  }
}
