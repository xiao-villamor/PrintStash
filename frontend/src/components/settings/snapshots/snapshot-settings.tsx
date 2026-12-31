import { SnapshotEntriesCard } from "@/components/settings/snapshots/entries-card";
import { PreparedSnapshotsCard } from "@/components/settings/snapshots/prepared-snapshots";
import { SnapshotRepositoriesCard } from "@/components/settings/snapshots/repositories-card";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { Snapshots } from "@/components/settings/snapshots/use-snapshots";

export function SnapshotSettings({
  snapshots,
  text,
}: {
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const { overview, selected } = snapshots.reads;
  return (
    <>
      <SnapshotRepositoriesCard snapshots={snapshots} text={text} />
      <PreparedSnapshotsCard snapshots={snapshots} text={text} />
      {!overview.isError && selected?.rustic_id && (
        <SnapshotEntriesCard repository={selected} snapshots={snapshots} text={text} />
      )}
    </>
  );
}
