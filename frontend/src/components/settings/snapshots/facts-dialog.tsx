import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";

export type SnapshotFact = readonly [label: string, value: string];

export interface SnapshotFacts {
  title: string;
  facts: SnapshotFact[];
}

export function SnapshotFactsDialog({
  title,
  facts,
  onClose,
}: SnapshotFacts & { onClose: () => void }) {
  return (
    <Modal
      open
      onClose={onClose}
      title={title}
      className="settings-dialog sm:max-w-130"
      footer={
        <Button variant="outline" onClick={onClose}>
          {uiText("Close")}
        </Button>
      }
    >
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
        {facts.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
    </Modal>
  );
}
