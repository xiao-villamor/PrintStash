import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  publishTariffRevision,
  type TariffRevision,
  type TariffWrite,
} from "@/lib/api/energy-tariffs";
import { accessDenied, writeProblem } from "./errors";
import { useFormValidation } from "@/lib/form-validation";
import { CalendarFields } from "./calendar-fields";
import {
  calendarFor,
  createDraft,
  dayName,
  effectiveInputValue,
  writeInstant,
  type DaySelection,
} from "./draft";
import { RevisionCaption, RevisionDetails } from "./revision";
import { tariffText as t } from "./text";

export interface EditIntent {
  kind: "calendar" | "disabled";
  source: TariffRevision | null;
  base: number | null;
  effectiveAt: string | null;
}

export interface ReviewSchedule {
  version: number | null;
  latest: TariffRevision | null;
  busy: boolean;
  more: (() => void) | null;
  reload: () => Promise<number | null | undefined>;
}

export function TariffEditor({
  printerId,
  intent,
  schedule,
  locale,
  close,
  saved,
  denied,
}: {
  printerId: number;
  intent: EditIntent;
  schedule: ReviewSchedule | null;
  locale: string;
  close: () => void;
  saved: (revision: TariffRevision) => void;
  denied: () => void;
}) {
  const id = useId();
  const validation = useFormValidation();
  const [base, setBase] = useState(intent.base);
  const [draft, setDraft] = useState(() => createDraft(intent.source));
  const [selection, selectDay] = useState<DaySelection>("week:0");
  const [effective, setEffective] = useState(() => effectiveInputValue(intent.effectiveAt));
  const [validationMessage, setValidationMessage] = useState<string | null>(null);
  const validationAlert = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (validationMessage) validationAlert.current?.focus();
  }, [validationMessage]);
  const [reviewed, setReviewed] = useState<number | null>();
  const mutation = useMutation({
    mutationFn: (command: TariffWrite) => publishTariffRevision(printerId, command),
    retry: false,
    gcTime: 0,
  });

  // Preserve the draft during temporary read failures without displaying
  // any protected fields until the schedule is available again.
  if (!schedule) return null;

  const problem = mutation.error && writeProblem(mutation.error);
  const recovery = problem === "unknown" || problem === "conflict" || base !== schedule.version;
  const reviewedCurrent = reviewed === schedule.version;
  const canAcceptReview = reviewedCurrent && (schedule.latest || schedule.version === null);
  const needsReload = !reviewedCurrent || (!canAcceptReview && !schedule.more);
  const disable = intent.kind === "disabled";

  function change() {
    setValidationMessage(null);
    if (!recovery && mutation.isError) mutation.reset();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (recovery || mutation.isPending) return;
    void validation.handle(event, () => {
      if (effective && !Number.isFinite(Date.parse(`${effective}Z`))) {
        setValidationMessage(t("invalidEffective"));
        return;
      }
      const revision = {
        previous_version: base,
        effective_at: writeInstant(effective, intent.effectiveAt),
      };
      let command: TariffWrite = { kind: "disabled", ...revision };
      if (!disable) {
        const result = calendarFor(draft);
        if (result.kind !== "calendar") {
          selectDay(result.selection);
          setValidationMessage(t(result.kind, { day: dayName(draft, result.selection, locale) }));
          return;
        }
        command = { kind: "calendar", ...result.calendar, ...revision };
      }
      setValidationMessage(null);
      setReviewed(undefined);
      mutation.mutate(command, {
        onSuccess: saved,
        onError: (error) => {
          if (accessDenied(error)) denied();
        },
      });
    });
  }

  return (
    <Modal
      open
      onClose={close}
      dismissible={!mutation.isPending}
      title={t(disable ? "disable" : intent.source ? "editCalendar" : "newCalendar")}
      description={t(disable ? "disableHelp" : "editHelp")}
      footer={
        <>
          <Button type="button" variant="outline" disabled={mutation.isPending} onClick={close}>
            {t("cancel")}
          </Button>
          <Button
            type="submit"
            form={id}
            variant={disable ? "destructive" : "default"}
            disabled={mutation.isPending || recovery}
          >
            {t(
              mutation.isPending
                ? "saving"
                : disable
                  ? effective
                    ? "scheduleDisable"
                    : "disable"
                  : "save",
            )}
          </Button>
        </>
      }
    >
      {recovery && (
        <div className="mb-4 space-y-3 rounded-md border border-border p-3">
          <p role="alert" className="text-sm">
            {t(problem === "unknown" ? "unknown" : "conflict")}
          </p>
          {needsReload && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={schedule.busy}
              onClick={() => void schedule.reload().then(setReviewed)}
            >
              {t("review")}
            </Button>
          )}
          {reviewedCurrent && (
            <>
              {schedule.latest && (
                <div className="space-y-2">
                  <h3 className="text-sm font-semibold">{t("latest")}</h3>
                  <RevisionCaption revision={schedule.latest} locale={locale} />
                  <RevisionDetails revision={schedule.latest} />
                </div>
              )}
              {canAcceptReview ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={schedule.busy}
                  onClick={() => {
                    setBase(schedule.version);
                    setReviewed(undefined);
                    mutation.reset();
                  }}
                >
                  {schedule.version === null
                    ? t("resume")
                    : t("reviewed", { version: schedule.version })}
                </Button>
              ) : schedule.more ? (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={schedule.more}
                  disabled={schedule.busy}
                >
                  {t("more")}
                </Button>
              ) : (
                <p className="text-sm text-muted-foreground">{t("reviewUnavailable")}</p>
              )}
            </>
          )}
        </div>
      )}
      <form {...validation.formProps} id={id} onSubmit={submit} className="space-y-4">
        {problem && !recovery && (
          <p role="alert" className="text-sm text-destructive">
            {t(problem)}
          </p>
        )}
        {validationMessage && (
          <p ref={validationAlert} tabIndex={-1} role="alert" className="text-sm text-destructive">
            {validationMessage}
          </p>
        )}
        <FieldErrors errors={validation.errors}>
          <fieldset disabled={mutation.isPending || recovery} className="space-y-4">
            <FormField
              label={t("effectiveInput")}
              htmlFor={`${id}-effective`}
              optional
              hint={t("effectiveHint")}
              hintId={`${id}-effective-hint`}
            >
              <Input
                id={`${id}-effective`}
                aria-describedby={`${id}-effective-hint`}
                type="datetime-local"
                step={1}
                value={effective}
                onChange={(event) => {
                  setEffective(event.target.value);
                  change();
                }}
              />
            </FormField>
            {!disable && (
              <CalendarFields
                draft={draft}
                onChange={(next) => {
                  setDraft(next);
                  change();
                }}
                selection={selection}
                select={selectDay}
                locale={locale}
              />
            )}
          </fieldset>
        </FieldErrors>
      </form>
    </Modal>
  );
}
