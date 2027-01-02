import { getUser } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import type { SlicingEngine, UnavailableSliceEngine } from "@/types/slicing";

export const SLICING_GUIDE =
  "https://github.com/xiao-villamor/PrintStash/blob/main/docs/slicers.md#slice-in-printstash";

const engineId = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/;

type NamedEngine =
  | Pick<UnavailableSliceEngine, "id" | "label">
  | Pick<SlicingEngine, "id" | "label" | "name">;

function visibleName(engine: NamedEngine) {
  const raw = "name" in engine ? (engine.label ?? engine.name) : engine.label;
  return raw.normalize().trim().replace(/\s+/g, " ");
}

export function engineDisplayLabel(engines: readonly NamedEngine[], engine: NamedEngine) {
  const label = visibleName(engine);
  const duplicate = engines.some(
    (other) => other.id !== engine.id && visibleName(other).toLowerCase() === label.toLowerCase(),
  );
  return duplicate ? `${label} (${engine.id})` : label;
}

export function installedEngine(engines: SlicingEngine[], selected: SlicingEngine) {
  return engines.find(
    (row) =>
      row.id === selected.id &&
      row.binary_sha256 === selected.binary_sha256 &&
      row.provider_sha256 === selected.provider_sha256,
  );
}

function scope() {
  const user = getUser();
  if (!user) return null;
  const installation = encodeURIComponent(location.origin + import.meta.env.BASE_URL);
  return `printstash.slicing.engine.v1.${installation}.${user.id}.${encodeURIComponent(user.username)}`;
}

export function readPreferredEngine(): string | null {
  try {
    const key = scope();
    const id = key && localStorage.getItem(key);
    return id && engineId.test(id) ? id : null;
  } catch {
    return null;
  }
}

export function writePreferredEngine(session: number, id: string | null) {
  try {
    const key = scope();
    if (!key || getSessionVersion() !== session || (id !== null && !engineId.test(id)))
      return false;
    if (id === null) localStorage.removeItem(key);
    else localStorage.setItem(key, id);
    return true;
  } catch {
    return false;
  }
}
