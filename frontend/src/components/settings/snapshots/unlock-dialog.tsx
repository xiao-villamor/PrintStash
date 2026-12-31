import { useId, useState } from "react";
import { SavedPasswordField } from "@/components/settings/snapshots/password-field";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { Snapshots } from "@/components/settings/snapshots/use-snapshots";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import { uiText } from "@/lib/locale";

export function SnapshotUnlockDialog({
  repository,
  problem,
  snapshots,
  text,
}: {
  repository: SnapshotRepository;
  problem: string | null;
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const id = useId();
  const { edits } = snapshots;
  const [password, setPassword] = useState("");
  return (
    <Modal
      open
      onClose={edits.close}
      dismissible={!edits.busy}
      title={text("unlock.title", { name: repository.name })}
      description={text("unlock.intro")}
      className="settings-dialog sm:max-w-120"
      footer={
        <>
          <Button variant="outline" onClick={edits.close} disabled={edits.busy}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="submit"
            form={`${id}-form`}
            loading={edits.busy}
            disabled={password.trim() === ""}
          >
            {text("open.submit")}
          </Button>
        </>
      }
    >
      <form
        id={`${id}-form`}
        noValidate
        className="grid gap-5"
        onSubmit={(event) => {
          event.preventDefault();
          if (password.trim() !== "" && !edits.busy) void edits.unlock(repository, password);
        }}
      >
        <div>
          <p className="text-field text-muted-foreground">{text("fact.repositoryId")}</p>
          <code className="mt-1 block text-field break-all">{repository.rustic_id}</code>
        </div>
        <SavedPasswordField
          id={`${id}-password`}
          value={password}
          onChange={setPassword}
          disabled={edits.busy}
          text={text}
        />
        {problem && <ErrorState message={problem} />}
      </form>
    </Modal>
  );
}
