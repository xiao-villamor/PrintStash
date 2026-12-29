import { useId, useState, type FormEvent } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";

import {
  SettingsCard,
  SettingsEmptyRow,
  SettingsNotice,
  SettingsStatus,
} from "@/components/settings-card";
import { formatDateTime } from "@/components/settings/settings-format";
import { Button, buttonVariants } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { PasswordToggle } from "@/components/ui/password-toggle";
import {
  testFailureDetector,
  type DetectorServer,
  type FailureDetector,
  type FailureDetectorDraft,
  type FailureDetectorState,
} from "@/lib/api/failure-alerts";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { FailureModelSettings } from "./model-settings";
import { failureDetectorOptions, useFailureDetectorCommands } from "./queries";
import { useFailureModelText, type FailureModelText } from "./text";

const GUIDE = "https://github.com/xiao-villamor/PrintStash/blob/main/docs/failure-alerts.md";

/** Where the vault's own detector runs. Each printer turns alerts on in its settings. */
export function FailureDetectorSettings() {
  const { t } = useI18n();
  const query = useQuery(failureDetectorOptions());
  return (
    <SettingsCard
      id="failure-alerts"
      title={t("failureAlerts.detector")}
      description={t("failureAlerts.detectorHelp")}
      action={
        <a
          href={GUIDE}
          target="_blank"
          rel="noreferrer"
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          {t("failureAlerts.guide")}
        </a>
      }
    >
      {query.isPending && (
        <p role="status" className="py-3.5 text-sm text-muted-foreground">
          {t("Loading…")}
        </p>
      )}
      {query.isError && !query.data && (
        <SettingsEmptyRow
          action={
            <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
              {t("Retry")}
            </Button>
          }
        >
          <span role="alert">{userMessage(query.error)}</span>
        </SettingsEmptyRow>
      )}
      {query.data && <Detector state={query.data} />}
    </SettingsCard>
  );
}

function Detector({ state }: { state: FailureDetectorState }) {
  const { t } = useI18n();
  const text = useFailureModelText();
  const [wantsServer, setWantsServer] = useState(false);
  const [removing, setRemoving] = useState(false);
  const { remove } = useFailureDetectorCommands();
  const { detector, model, public_url } = state;
  const server = detector?.kind === "server" ? detector : null;
  const installed = detector?.kind === "model";

  if (!text) {
    return (
      <p role="status" className="py-3.5 text-sm text-muted-foreground">
        {t("Loading…")}
      </p>
    );
  }
  const form = (
    <DetectorForm
      key={server?.url ?? ""}
      server={server}
      publicUrl={public_url}
      note={installed ? text("replacesModel") : undefined}
      onSaved={() => setWantsServer(false)}
      onCancel={model && !server ? () => setWantsServer(false) : undefined}
      onRemove={() => setRemoving(true)}
    />
  );
  return (
    <div className="divide-y divide-border">
      {detector && <DetectorHealth detector={detector} text={text} />}
      {server && form}
      {model && (
        <FailureModelSettings
          model={model}
          text={text}
          installed={installed}
          replacesServer={server !== null}
          onRemove={() => setRemoving(true)}
        />
      )}
      {!server && (wantsServer || !model) && form}
      {model && !server && !wantsServer && (
        <SettingsEmptyRow
          action={
            <Button size="sm" variant="outline" onClick={() => setWantsServer(true)}>
              {text("useServer")}
            </Button>
          }
        >
          {text("ownServer")}
        </SettingsEmptyRow>
      )}
      {remove.error && (
        <SettingsNotice role="alert" tone="danger" title={userMessage(remove.error)} />
      )}
      {removing && (
        <ConfirmModal
          open
          title={t("failureAlerts.removeTitle")}
          description={t("failureAlerts.removeHelp")}
          confirmLabel={t("Remove")}
          busy={remove.isPending}
          onClose={() => setRemoving(false)}
          onConfirm={() => remove.mutate(undefined, { onSettled: () => setRemoving(false) })}
        />
      )}
    </div>
  );
}

function problemText(
  detector: FailureDetector,
  t: ReturnType<typeof useI18n>["t"],
  text: FailureModelText,
) {
  if (detector.problem === null) return null;
  return detector.kind === "server"
    ? t(`failureAlerts.problem.${detector.problem}`)
    : text(`problem.${detector.problem}`);
}

function DetectorHealth({ detector, text }: { detector: FailureDetector; text: FailureModelText }) {
  const { t } = useI18n();
  const { checked_at } = detector;
  const problem = problemText(detector, t, text);
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-3.5">
      <SettingsStatus
        tone={problem !== null ? "danger" : checked_at !== null ? "success" : "waiting"}
      >
        {problem ?? t(checked_at !== null ? "failureAlerts.working" : "failureAlerts.unused")}
      </SettingsStatus>
      {checked_at !== null && (
        <span className="text-xs text-muted-foreground">
          {t("failureAlerts.lastAnswer", { date: formatDateTime(checked_at) })}
        </span>
      )}
    </div>
  );
}

function DetectorForm({
  server,
  publicUrl,
  note,
  onSaved,
  onCancel,
  onRemove,
}: {
  server: DetectorServer | null;
  publicUrl: string | null;
  note: string | undefined;
  onSaved: () => void;
  /** Absent while the form is the only thing to fill in. */
  onCancel: (() => void) | undefined;
  onRemove: () => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const [url, setUrl] = useState(server?.url ?? "");
  const [token, setToken] = useState("");
  const [photoUrl, setPhotoUrl] = useState(
    server?.photo_base_url ?? publicUrl ?? window.location.origin,
  );
  const { save } = useFailureDetectorCommands();
  const test = useMutation({ mutationFn: testFailureDetector, gcTime: 0 });
  const busy = save.isPending || test.isPending;
  const keepsToken = server?.has_access_token === true && url.trim() === server.url;
  const losesToken = server?.has_access_token === true && !keepsToken && token === "";
  const complete = url.trim() !== "" && photoUrl.trim() !== "";

  const draft: FailureDetectorDraft = { url: url.trim(), photo_base_url: photoUrl.trim() };
  if (token !== "") draft.access_token = token;

  function change(update: () => void) {
    update();
    test.reset();
    save.reset();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !complete) return;
    test.reset();
    save.mutate(draft, {
      onSuccess: () => {
        setToken("");
        save.reset();
        onSaved();
      },
    });
  }

  return (
    <form className="grid gap-4 py-4" onSubmit={submit} autoComplete="off">
      <FormField label={t("failureAlerts.url")} htmlFor={`${id}-url`}>
        <Input
          id={`${id}-url`}
          type="url"
          required
          maxLength={512}
          placeholder="http://obico-ml:3333"
          value={url}
          disabled={busy}
          onChange={(event) => change(() => setUrl(event.target.value))}
        />
      </FormField>
      <TokenField
        id={`${id}-token`}
        value={token}
        placeholder={keepsToken ? t("failureAlerts.tokenSaved") : undefined}
        hint={losesToken ? t("failureAlerts.tokenAgain") : undefined}
        disabled={busy}
        onChange={(next) => change(() => setToken(next))}
      />
      <FormField
        label={t("failureAlerts.photoUrl")}
        htmlFor={`${id}-photo-url`}
        hint={t("failureAlerts.photoUrlHint")}
      >
        <Input
          id={`${id}-photo-url`}
          type="url"
          required
          maxLength={512}
          value={photoUrl}
          disabled={busy}
          onChange={(event) => change(() => setPhotoUrl(event.target.value))}
        />
      </FormField>
      {test.data && (
        <SettingsNotice
          role="status"
          tone={test.data.problem === null ? "success" : "danger"}
          title={t(
            test.data.problem === null
              ? "failureAlerts.testPassed"
              : `failureAlerts.problem.${test.data.problem}`,
          )}
        />
      )}
      {[test.error, save.error].map(
        (error, index) =>
          error && (
            <SettingsNotice key={index} role="alert" tone="danger" title={userMessage(error)} />
          ),
      )}
      {note && <p className="text-xs text-muted-foreground">{note}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" size="sm" loading={save.isPending} disabled={busy || !complete}>
          {t("Save")}
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          loading={test.isPending}
          disabled={busy || !complete}
          onClick={() => test.mutate(draft)}
        >
          {t("failureAlerts.test")}
        </Button>
        {onCancel && (
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={onCancel}>
            {t("Cancel")}
          </Button>
        )}
        {server && (
          <Button
            type="button"
            size="sm"
            variant="danger"
            className="ml-auto"
            disabled={busy}
            onClick={onRemove}
          >
            {t("Remove")}
          </Button>
        )}
      </div>
    </form>
  );
}

function TokenField({
  id,
  value,
  placeholder,
  hint,
  disabled,
  onChange,
}: {
  id: string;
  value: string;
  placeholder: string | undefined;
  hint: string | undefined;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const { t } = useI18n();
  const [visible, setVisible] = useState(false);
  return (
    <FormField label={t("failureAlerts.token")} htmlFor={id} optional hint={hint}>
      <div className="relative">
        <Input
          id={id}
          type={visible ? "text" : "password"}
          maxLength={512}
          autoComplete="off"
          className="pr-10"
          placeholder={placeholder}
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        />
        <PasswordToggle
          visible={visible}
          onToggle={() => setVisible((shown) => !shown)}
          label={t(visible ? "failureAlerts.hideToken" : "failureAlerts.showToken")}
          controls={id}
        />
      </div>
    </FormField>
  );
}
