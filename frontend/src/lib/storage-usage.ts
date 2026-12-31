import type { StorageInventory } from "@/lib/api/storage-inventory";

/** What a stored byte is for, as Settings and Home both show it. */
export type StorageUse = "library" | "generated" | "trash" | "backups" | "other";

export interface StorageUseBytes {
  use: StorageUse;
  bytes: number;
}

/**
 * The vault's owned bytes split by use, largest first, leaving out empty uses.
 * Files a library source reads in place count nowhere: the vault does not own them.
 */
export function storageUses(inventory: StorageInventory): StorageUseBytes[] {
  const owned = (lifecycle: string) =>
    inventory.buckets.reduce(
      (total, bucket) =>
        total +
        (bucket.lifecycle === lifecycle
          ? Math.max(0, bucket.logical_bytes - bucket.external_bytes)
          : 0),
      0,
    );
  const uses: StorageUseBytes[] = [
    { use: "library", bytes: owned("live") },
    { use: "generated", bytes: owned("owned") },
    { use: "trash", bytes: owned("trash") },
    { use: "backups", bytes: inventory.backup_bytes },
  ];
  const known = uses.reduce((total, entry) => total + entry.bytes, 0);
  uses.push({ use: "other", bytes: Math.max(0, inventory.unique_owned_bytes - known) });
  return uses.filter((entry) => entry.bytes > 0);
}

/** Recorded bytes of the library's live files, those read in place included. */
export function libraryBytes(inventory: StorageInventory): number {
  return inventory.buckets
    .filter((bucket) => bucket.lifecycle === "live")
    .reduce((total, bucket) => total + bucket.logical_bytes, 0);
}

export interface MeasuredSpace {
  used: number;
  total: number | null;
}

/** Whether capacity was read from the disk itself or told by a remote provider. */
export function capacityOrigin(inventory: StorageInventory): "disk" | "provider" | null {
  if (freeBytes(inventory) === null) return null;
  if (inventory.provider_capacity.available_bytes === null) return "disk";
  return inventory.provider_capacity.method === "filesystem_statvfs" ? "disk" : "provider";
}

/** Space in use where the vault lives, or null when no measurement names it. */
export function measuredSpace(inventory: StorageInventory): MeasuredSpace | null {
  const { used_bytes: used } = inventory.provider_capacity;
  const total = totalBytes(inventory);
  if (used !== null) return { used, total };
  const free = freeBytes(inventory);
  return total === null || free === null ? null : { used: Math.max(0, total - free), total };
}

export type CapacityState = "available" | "blocked" | "unknown";

/** Whether new files fit: blocked when any volume refuses allocations. */
export function capacityState(inventory: StorageInventory): CapacityState {
  if (inventory.volumes.some((volume) => volume.status === "blocked")) return "blocked";
  return inventory.volumes.length &&
    inventory.volumes.every((volume) => volume.status === "available")
    ? "available"
    : "unknown";
}

/** Free bytes on the vault's disk, or null when no measurement names them. */
export function freeBytes(inventory: StorageInventory): number | null {
  return (
    inventory.provider_capacity.available_bytes ??
    (inventory.volumes.length === 1 ? inventory.volumes[0].free_bytes : null)
  );
}

/** Total bytes of the vault's disk, or null when no measurement names them. */
export function totalBytes(inventory: StorageInventory): number | null {
  return (
    inventory.provider_capacity.total_bytes ??
    (inventory.volumes.length === 1 ? inventory.volumes[0].total_bytes : null)
  );
}
