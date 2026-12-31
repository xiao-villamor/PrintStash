import { snapshotLabel } from "@/components/settings/snapshots/format";
import { useId, useState } from "react";
import {
  localTimeZoneName,
  localToUtcTime,
  utcToLocalTime,
} from "@/components/settings/backup-time";
import { LostCredentialsDialog } from "@/components/settings/lost-credentials/dialog";
import { SnapshotEnrollDialog } from "@/components/settings/snapshots/enroll-dialog";
import { SnapshotUnlockDialog } from "@/components/settings/snapshots/unlock-dialog";
import type { SnapshotText } from "@/components/settings/snapshots/text";
import type { EditedRepository, Snapshots } from "@/components/settings/snapshots/use-snapshots";
import { SettingsNotice, SettingsSwitch } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

function AllowDialog({
  repository,
  snapshots,
  text,
}: {
  repository: SnapshotRepository;
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const { edits } = snapshots;
  const [confirmed, setConfirmed] = useState(false);
  return (
    <ConfirmModal
      open
      variant="default"
      onClose={edits.close}
      onConfirm={() => void edits.save(repository, { enabled: true })}
      busy={edits.busy}
      confirmDisabled={!confirmed || repository.rustic_id === null}
      title={text("allow.title", { name: repository.name })}
      description={text("allow.detail")}
      confirmLabel={text(repository.primary_id === null ? "action.allow" : "action.allowCopies")}
    >
      <p className="text-field text-muted-foreground">{text("fact.repositoryId")}</p>
      <code className="mt-1 block text-field break-all">
        {repository.rustic_id ?? text("fact.noRepositoryId")}
      </code>
      <label className="mt-4 flex cursor-action items-start gap-3 text-sm">
        <Checkbox
          checked={confirmed}
          onChange={setConfirmed}
          ariaLabel={text("allow.confirm")}
          disabled={edits.busy}
          className="shrink-0"
        />
        <span aria-hidden>{text("allow.confirm")}</span>
      </label>
    </ConfirmModal>
  );
}

function ScheduleDialog({
  repository,
  problem,
  snapshots,
  text,
  dailyArchives,
}: {
  repository: SnapshotRepository;
  problem: string | null;
  snapshots: Snapshots;
  text: SnapshotText;
  dailyArchives: boolean;
}) {
  const id = useId();
  const { t } = useI18n();
  const { edits } = snapshots;
  const [automatic, setAutomatic] = useState(repository.automatic);
  const [time, setTime] = useState(repository.time_utc);
  return (
    <Modal
      open
      onClose={edits.close}
      dismissible={!edits.busy}
      title={text("schedule.title", { name: repository.name })}
      className="settings-dialog sm:max-w-120"
      footer={
        <>
          <Button variant="outline" onClick={edits.close} disabled={edits.busy}>
            {uiText("Cancel")}
          </Button>
          <Button
            loading={edits.busy}
            disabled={time === ""}
            onClick={() => void edits.save(repository, { automatic, time_utc: time })}
          >
            {uiText("Save")}
          </Button>
        </>
      }
    >
      <div className="grid gap-5">
        <div className="flex items-center justify-between gap-4 text-sm font-medium">
          <span>{text("schedule.switch")}</span>
          <SettingsSwitch
            checked={automatic}
            onChange={setAutomatic}
            label={text("schedule.switch")}
            disabled={edits.busy}
          />
        </div>
        <FormField
          htmlFor={`${id}-time`}
          label={uiText("Time")}
          hint={
            time === ""
              ? uiText("Enter a time.")
              : t("backup.localTime", { place: localTimeZoneName(), time })
          }
          hintId={`${id}-time-hint`}
        >
          <Input
            id={`${id}-time`}
            type="time"
            value={utcToLocalTime(time)}
            onChange={(event) => setTime(localToUtcTime(event.target.value))}
            aria-describedby={`${id}-time-hint`}
            disabled={!automatic || edits.busy}
            className="w-32.5 font-mono"
          />
        </FormField>
        {automatic && dailyArchives && (
          <p className="text-field text-muted-foreground">{text("schedule.both")}</p>
        )}
        {problem && <ErrorState message={problem} />}
      </div>
    </Modal>
  );
}

function DisconnectDialog({
  repository,
  snapshots,
  text,
}: {
  repository: SnapshotRepository;
  snapshots: Snapshots;
  text: SnapshotText;
}) {
  const { edits, reads } = snapshots;
  const primary = reads.repositories.find(({ id }) => id === repository.primary_id);
  const instead =
    repository.state === "locked"
      ? text("disconnect.unlockInstead")
      : repository.enabled
        ? text("disconnect.readOnlyInstead")
        : null;
  return (
    <ConfirmModal
      open
      onClose={edits.close}
      onConfirm={() => void edits.disconnect(repository)}
      busy={edits.busy}
      title={text("disconnect.title", { name: repository.name })}
      description={text("disconnect.detail")}
      confirmLabel={text("action.disconnect")}
    >
      {repository.rustic_id !== null && (
        <SettingsNotice tone="warning" title={text("disconnect.lost")}>
          {primary && <p>{text("disconnect.copyOf", { name: primary.name })}</p>}
          {instead && <p>{instead}</p>}
        </SettingsNotice>
      )}
    </ConfirmModal>
  );
}

function EditDialog({
  edited,
  snapshots,
  text,
  dailyArchives,
}: {
  edited: EditedRepository;
  snapshots: Snapshots;
  text: SnapshotText;
  dailyArchives: boolean;
}) {
  const { repository } = edited;
  if (edited.kind === "allow")
    return <AllowDialog repository={repository} snapshots={snapshots} text={text} />;
  if (edited.kind === "schedule")
    return (
      <ScheduleDialog
        repository={repository}
        problem={edited.problem}
        snapshots={snapshots}
        text={text}
        dailyArchives={dailyArchives}
      />
    );
  if (edited.kind === "unlock")
    return (
      <SnapshotUnlockDialog
        repository={repository}
        problem={edited.problem}
        snapshots={snapshots}
        text={text}
      />
    );
  return <DisconnectDialog repository={repository} snapshots={snapshots} text={text} />;
}

export function SnapshotDialogs({
  active,
  snapshots,
  text,
  dailyArchives,
  onAddStorage,
}: {
  active: boolean;
  snapshots: Snapshots;
  text: SnapshotText;
  dailyArchives: boolean;
  onAddStorage: () => void;
}) {
  const { work, enrollment, edits } = snapshots;
  const { restoring } = work;
  const { target } = restoring;
  return (
    <>
      <LostCredentialsDialog lost={work.lost} onAcknowledge={work.acknowledge} />
      {active && enrollment.draft && (
        <SnapshotEnrollDialog
          draft={enrollment.draft}
          snapshots={snapshots}
          text={text}
          onAddStorage={onAddStorage}
        />
      )}
      {active && edits.edited && (
        <EditDialog
          edited={edits.edited}
          snapshots={snapshots}
          text={text}
          dailyArchives={dailyArchives}
        />
      )}
      <ConfirmModal
        open={active && restoring.open}
        onClose={restoring.close}
        onConfirm={() => void restoring.confirm()}
        busy={restoring.busy}
        title={text(target?.interrupted ? "interrupted.question" : "restore.title")}
        description={target ? text("restore.detail", { date: snapshotLabel(target) }) : ""}
        confirmLabel={target?.interrupted ? text("interrupted.action") : uiText("Restore")}
      >
        {target !== null && target.repository_name !== null && (
          <p className="text-sm break-words text-muted-foreground">
            {text("restore.source", { name: target.repository_name })}
          </p>
        )}
        {restoring.problem && <ErrorState message={restoring.problem} />}
      </ConfirmModal>
    </>
  );
}
