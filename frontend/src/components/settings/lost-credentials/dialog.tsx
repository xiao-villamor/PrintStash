import { useLostCredentialsText } from "@/components/settings/lost-credentials/text";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import type { LostCredential } from "@/lib/api/backup";

/** The credentials to enter again after a restore. */
export function LostCredentialsDialog({
  lost,
  onAcknowledge,
}: {
  lost: LostCredential[];
  onAcknowledge: () => void;
}) {
  const text = useLostCredentialsText();
  const filesUnreachable = lost.some(({ kind }) => kind === "storage");
  if (text === null) return null;
  return (
    <Modal
      open={lost.length > 0}
      onClose={onAcknowledge}
      title={text("title")}
      description={text(filesUnreachable ? "storageDescription" : "description")}
      className="settings-dialog sm:max-w-md"
      footer={<Button onClick={onAcknowledge}>{text("continue")}</Button>}
    >
      <ul className="grid gap-2 text-sm">
        {lost.map(({ kind, name }, index) => {
          const label = text(`kind.${kind}`);
          return (
            <li key={index} className="wrap-anywhere">
              {name === null ? label : text("named", { kind: label, name })}
            </li>
          );
        })}
      </ul>
    </Modal>
  );
}
