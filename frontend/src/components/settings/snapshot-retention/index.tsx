import { RetentionDialog } from "@/components/settings/snapshot-retention/dialog";
import { useRetentionText } from "@/components/settings/snapshot-retention/text";
import { useRetention } from "@/components/settings/snapshot-retention/use-retention";
import { Button } from "@/components/ui/button";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import { useAuth } from "@/lib/auth-context";
import { repositoryIsBusy } from "@/lib/queries/settings-snapshots";

/** Removes old snapshots of one repository, only what an administrator reviewed and confirmed. */
export function SnapshotRetention({ repository }: { repository: SnapshotRepository }) {
  const { user } = useAuth();
  const text = useRetentionText();
  const retention = useRetention(repository, text);
  if (text === null || !user?.is_superuser) return null;
  const waiting = retention.pending === null && repositoryIsBusy(repository);
  return (
    <>
      <div className="settings-list-row">
        <div>
          <p className="text-sm font-medium">{text("row")}</p>
          <p className="text-field text-muted-foreground">
            {text(waiting ? "row.waiting" : "row.detail")}
          </p>
        </div>
        <div>
          <Button variant="outline" size="sm" disabled={waiting} onClick={retention.show}>
            {text("row.action")}
          </Button>
        </div>
      </div>
      <RetentionDialog name={repository.name} retention={retention} text={text} />
    </>
  );
}
