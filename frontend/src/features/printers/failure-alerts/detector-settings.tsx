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
  type FailureDetector,
  type FailureDetectorDraft,
  type FailureDetectorState,
} from "@/lib/api/failure-alerts";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { failureDetectorOptions, useFailureDetectorCommands } from "./queries";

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
      {query.data && (
        <>
          {query.data.detector && <DetectorHealth detector={query.data.detector} />}
          <DetectorForm key={query.data.detector?.url ?? ""} state={query.data} />
        </>
      )}
    </SettingsCard>
  );
}

function DetectorHealth({ detector: { problem, checked_at } }: { detector: FailureDetector }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-border py-3.5">
      <SettingsStatus
        tone={problem !== null ? "danger" : checked_at !== null ? "success" : "waiting"}
      >
        {problem !== null
          ? t(`failureAlerts.problem.${problem}`)
          : t(checked_at !== null ? "failureAlerts.working" : "failureAlerts.unused")}
      </SettingsStatus>
      {checked_at !== null && (
        <span className="text-xs text-muted-foreground">
          {t("failureAlerts.lastAnswer", { date: formatDateTime(checked_at) })}
        </span>
      )}
    </div>
  );
}

function DetectorForm({ state: { detector, public_url } }: { state: FailureDetectorState }) {
  const { t } = useI18n();
  const id = useId();
  const [url, setUrl] = useState(detector?.url ?? "");
  const [token, setToken] = useState("");
  const [photoUrl, setPhotoUrl] = useState(
    detector?.photo_base_url ?? public_url ?? window.location.origin,
  );
  const [removing, setRemoving] = useState(false);
  const { save, remove } = useFailureDetectorCommands();
  const test = useMutation({ mutationFn: testFailureDetector, gcTime: 0 });
  const busy = save.isPending || test.isPending || remove.isPending;
  const keepsToken = detector?.has_access_token === true && url.trim() === detector.url;
  const losesToken = detector?.has_access_token === true && !keepsToken && token === "";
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
      {[test.error, save.error, remove.error].map(
        (error, index) =>
          error && (
            <SettingsNotice key={index} role="alert" tone="danger" title={userMessage(error)} />
          ),
      )}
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
        {detector && (
          <Button
            type="button"
            size="sm"
            variant="danger"
            className="ml-auto"
            disabled={busy}
            onClick={() => setRemoving(true)}
          >
            {t("Remove")}
          </Button>
        )}
      </div>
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
