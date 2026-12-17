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
