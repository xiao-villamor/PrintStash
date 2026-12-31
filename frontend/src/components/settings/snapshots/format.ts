import { formatDateTime } from "@/components/settings/settings-format";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import type { StorageConnection } from "@/types";

const LOCATION = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;

export function isRepositoryLocation(value: string): boolean {
  return LOCATION.test(value);
}

export function receivesSnapshots({ kind, purpose, enabled }: StorageConnection): boolean {
  return kind === "s3" && purpose !== "library" && enabled;
}

export function repositoryPlace(
  { connection_id, location }: Pick<SnapshotRepository, "connection_id" | "location">,
  root: string,
  connections: readonly StorageConnection[],
  text: SnapshotText,
): string {
  if (connection_id === null) return `${root.replace(/\/$/, "")}/${location}`;
  const connection = connections.find(({ id }) => id === connection_id);
  return text("place.remote", {
    connection: connection?.name ?? text("place.unknown"),
    folder: location,
  });
}

export function snapshotLabel(snapshot: { created_at: string; snapshot_id: string }): string {
  return `${formatDateTime(snapshot.created_at)} · ${snapshot.snapshot_id.slice(0, 10)}`;
}
