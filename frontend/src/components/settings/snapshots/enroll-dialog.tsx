import { useId, useState } from "react";
import { StackedCopyField } from "@/components/settings/copy-field";
import {
  isRepositoryLocation,
  receivesSnapshots,
  repositoryPlace,
} from "@/components/settings/snapshots/format";
import { SavedPasswordField } from "@/components/settings/snapshots/password-field";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { EnrollmentDraft, Snapshots } from "@/components/settings/snapshots/use-snapshots";
import { SETTINGS_FIELD } from "@/components/settings-controls";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorState } from "@/components/ui/error-state";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";

const LOCAL = "local";

function GeneratedPassword({
  draft,
  snapshots,
  text,
  confirmed,
  onConfirm,
}: {
  draft: EnrollmentDraft;
  snapshots: Snapshots;
  text: SnapshotText;
  confirmed: boolean;
  onConfirm: (confirmed: boolean) => void;
}) {
  const { enrollment } = snapshots;
  if (draft.password === "")
    return enrollment.generating ? (
      <p role="status" className="text-sm text-muted-foreground">
        {text("password.generating")}
      </p>
    ) : (
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="justify-self-start"
        onClick={() => void enrollment.generatePassword()}
      >
        {text("password.generate")}
      </Button>
    );
  return (
    <>
      <StackedCopyField
        label={text("password.label")}
        detail={text("password.detail")}
        value={draft.password}
        copyLabel={text("password.copy")}
        failed={text("password.copyFailed")}
      />
      <label className="flex cursor-action items-start gap-3 text-sm">
        <Checkbox
          checked={confirmed}
          onChange={onConfirm}
          ariaLabel={text("password.saved")}
          disabled={enrollment.busy}
          className="shrink-0"
        />
        <span aria-hidden>{text("password.saved")}</span>
      </label>
    </>
  );
}

function Destination({
  snapshots,
  text,
  target,
  onTarget,
  location,
  onLocation,
  onAddStorage,
}: {
  snapshots: Snapshots;
  text: SnapshotText;
  target: string;
  onTarget: (value: string) => void;
  location: string;
  onLocation: (value: string) => void;
  onAddStorage: () => void;
}) {
  const id = useId();
  const { reads, enrollment } = snapshots;
  const targets = reads.connections.filter(receivesSnapshots);
  const connection = targets.find((row) => String(row.id) === target);
  const root = reads.overview.data?.root ?? "";
  const located = isRepositoryLocation(location);
  return (
    <>
      <FormField htmlFor={`${id}-target`} label={text("target.label")}>
        <select
          id={`${id}-target`}
          value={target}
          onChange={(event) => onTarget(event.target.value)}
          disabled={enrollment.busy}
          className={SETTINGS_FIELD}
        >
          {target !== LOCAL && !connection && (
            <option disabled value={target}>
              {text("target.noRemote")}
            </option>
          )}
          <option value={LOCAL}>{text("target.local")}</option>
          {targets.map((row) => (
            <option key={row.id} value={row.id}>
              {row.name}
            </option>
          ))}
        </select>
      </FormField>
      {targets.length === 0 && (
        <div className="-mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <span className="min-w-0 flex-1 basis-60">{text("target.noRemote")}</span>
          <Button
            type="button"
            variant="ghost"
            size="xs"
            disabled={enrollment.busy}
            onClick={() => {
              enrollment.close();
              onAddStorage();
            }}
          >
            {uiText("Add remote storage")}
          </Button>
        </div>
      )}
      <FormField
        htmlFor={`${id}-location`}
        label={text("location.label")}
        hint={
          located
            ? repositoryPlace(
                { connection_id: connection?.id ?? null, location },
                root,
                reads.connections,
                text,
              )
            : undefined
        }
        hintId={`${id}-location-hint`}
        error={located ? undefined : text("location.invalid")}
      >
        <Input
          id={`${id}-location`}
          value={location}
          onChange={(event) => onLocation(event.target.value)}
          maxLength={64}
          autoComplete="off"
          spellCheck={false}
          aria-describedby={located ? `${id}-location-hint` : undefined}
          disabled={enrollment.busy}
          className="font-mono"
        />
      </FormField>
    </>
  );
}

export function SnapshotEnrollDialog({
  draft,
  snapshots,
  text,
  onAddStorage,
}: {
  draft: EnrollmentDraft;
  snapshots: Snapshots;
  text: SnapshotText;
  onAddStorage: () => void;
}) {
  const id = useId();
  const { reads, enrollment } = snapshots;
  const { mode, primary } = draft;
  const creating = mode === "create";
  const [name, setName] = useState(
    primary ? text("replica.name", { name: primary.name }) : text("name.default"),
  );
  const [location, setLocation] = useState(primary ? "printstash-copy" : "printstash");
  const [target, setTarget] = useState(LOCAL);
  const [password, setPassword] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const targets = reads.connections.filter(receivesSnapshots);
  const connection = targets.find((row) => String(row.id) === target) ?? null;
  const located = isRepositoryLocation(location);
  const secret = creating ? draft.password : password;
  const complete =
    (target === LOCAL || connection !== null) &&
    name.trim() !== "" &&
    located &&
    secret !== "" &&
    (!creating || confirmed) &&
    !enrollment.busy;

  function submit() {
    if (!complete) return;
    void enrollment.submit({
      mode,
      name: name.trim(),
      location,
      connection_id: connection?.id ?? null,
      primary_id: primary?.id ?? null,
      password: secret,
      confirmed: true,
    });
  }

  return (
    <Modal
      open
      onClose={enrollment.close}
      dismissible={!enrollment.busy}
      title={
        primary
          ? text("replica.title", { name: primary.name })
          : text(creating ? "create.title" : "open.title")
      }
      description={text(primary ? "replica.intro" : creating ? "create.intro" : "open.intro")}
      className="settings-dialog sm:max-w-130"
      footer={
        <>
          <Button variant="outline" onClick={enrollment.close} disabled={enrollment.busy}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={`${id}-form`} loading={enrollment.busy} disabled={!complete}>
            {text(creating ? "create.submit" : "open.submit")}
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
          submit();
        }}
      >
        <FormField htmlFor={`${id}-name`} label={uiText("Name")}>
          <Input
            id={`${id}-name`}
            value={name}
            onChange={(event) => setName(event.target.value)}
            maxLength={100}
            autoComplete="off"
            disabled={enrollment.busy}
          />
        </FormField>
        <Destination
          snapshots={snapshots}
          text={text}
          target={target}
          onTarget={setTarget}
          location={location}
          onLocation={setLocation}
          onAddStorage={onAddStorage}
        />
        {creating ? (
          <GeneratedPassword
            draft={draft}
            snapshots={snapshots}
            text={text}
            confirmed={confirmed}
            onConfirm={setConfirmed}
          />
        ) : (
          <SavedPasswordField
            id={`${id}-password`}
            value={password}
            onChange={setPassword}
            disabled={enrollment.busy}
            text={text}
          />
        )}
        {draft.problem && <ErrorState message={draft.problem} />}
      </form>
    </Modal>
  );
}
