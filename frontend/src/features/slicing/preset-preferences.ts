import { useMemo, useState } from "react";
import type { StoredUser } from "@/lib/auth-store";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { SliceProfile } from "@/types/slicing";
import type { Captured } from "./captured";
import { customPreset, storedPreset, type StoredPreset } from "./preset-process";
import { PresetError, type PresetFailure, type PresetValue } from "./preset-source";

const maxPresets = 64;
const maxStoreBytes = 256 * 1024;
type StorageRead = { source: string | null; session: number } | { problem: "presetStorage" };

export function preferenceKey(user: StoredUser) {
  const installation = encodeURIComponent(location.origin + import.meta.env.BASE_URL);
  return `printstash.slicing.presets.v1.${installation}.${user.id}.${encodeURIComponent(user.username)}`;
}

function read(scope: string): StorageRead {
  try {
    return { source: localStorage.getItem(scope), session: getSessionVersion() };
  } catch {
    return { problem: "presetStorage" };
  }
}

const folded = (name: string) => name.toLowerCase().normalize("NFC");

interface PresetShelf {
  entries: StoredPreset[];
  failure: PresetFailure | null;
}

function decode(source: StorageRead, profiles: SliceProfile[]): PresetShelf {
  if ("problem" in source) return { entries: [], failure: source.problem };
  if (source.source === null) return { entries: [], failure: null };
  try {
    if (source.source.length > maxStoreBytes) throw new PresetError("presetDamaged");
    const values: PresetValue = JSON.parse(source.source);
    if (!Array.isArray(values) || values.length > maxPresets)
      throw new PresetError("presetDamaged");
    // oxlint-disable-next-line anti-slop/no-runtime-typeof -- The browser preference contains serialized JSON documents from an untrusted store.
    const documents = values.every((value) => typeof value === "string");
    if (!documents) throw new PresetError("presetDamaged");
    const entries = values.map((value) => storedPreset(value, profiles));
    if (new Set(entries.map((row) => folded(row.name))).size !== entries.length)
      throw new PresetError("presetDamaged");
    return { entries, failure: null };
  } catch {
    return { entries: [], failure: "presetDamaged" };
  }
}

function persist(scope: string, previous: StorageRead, entries: StoredPreset[]) {
  if ("problem" in previous) throw new PresetError(previous.problem);
  if (new Set(entries.map((row) => folded(row.name))).size !== entries.length)
    throw new PresetError("presetDuplicate");
  const source = JSON.stringify(entries.map((row) => row.json));
  if (entries.length > maxPresets || new TextEncoder().encode(source).length > maxStoreBytes)
    throw new PresetError("presetFull");
  requireSessionVersion(previous.session);
  if (localStorage.getItem(scope) !== previous.source) throw new PresetError("presetConflict");
  localStorage.setItem(scope, source);
  return { source, session: previous.session };
}

export function usePresetPreferences(scope: string, profiles: SliceProfile[]) {
  const [storage, setStorage] = useState(() => read(scope));
  const { entries, failure } = useMemo(() => decode(storage, profiles), [storage, profiles]);
  const [problem, setProblem] = useState<PresetFailure | null>(null);
  function reload() {
    setProblem(null);
    setStorage(read(scope));
  }
  function change(capture: Captured | null, prior?: StoredPreset) {
    if (failure) return null;
    try {
      const preset = capture ? customPreset(capture) : null;
      if (
        preset &&
        !profiles.some(
          (row) => row.id === preset.profileId && row.sha256 === preset.capture.profile.sha256,
        )
      )
        throw new PresetError("presetParent");
      const next = entries.filter((item) => item !== prior);
      if (preset) next.unshift(preset);
      setStorage(persist(scope, storage, next));
      setProblem(null);
      return { preset };
    } catch (error) {
      setProblem(error instanceof PresetError ? error.code : "presetStorage");
      return null;
    }
  }
  return { entries, failure, problem, reload, change, clear: () => setProblem(null) };
}
export type PresetPreferences = ReturnType<typeof usePresetPreferences>;
