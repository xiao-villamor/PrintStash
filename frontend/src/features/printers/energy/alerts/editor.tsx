import { useId, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import type { AlertRule, AlertSettings, CostReference } from "@/lib/api/energy-alerts";
import { useFormValidation } from "@/lib/form-validation";
import { alertText as t } from "./text";

type DraftReference = CostReference & { id: number };

export function AlertEditor({
  rule,
  pending,
  requiresReload,
  error,
  save,
  cancel,
  reload,
}: {
  rule: AlertRule;
  pending: boolean;
  requiresReload: boolean;
  error: string | null;
  save: (rule: AlertRule) => void;
  cancel: () => void;
  reload: () => void;
}) {
  const settings = rule.settings;
  const [enabled, setEnabled] = useState(settings.enabled);
  const initialReferences = settings.kind === "cost_deviation" ? settings.references : [];
  const [references, setReferences] = useState<DraftReference[]>(() =>
    initialReferences.map((row, id) => ({ ...row, id })),
  );
  const referenceId = useRef(initialReferences.length);
  const [referenceError, setReferenceError] = useState<string | null>(null);
  const id = useId();
  const validation = useFormValidation();

  function changeReference(reference: DraftReference) {
    setReferenceError(null);
    setReferences((rows) => rows.map((row) => (row.id === reference.id ? reference : row)));
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || requiresReload || !validation.validate(event.currentTarget)) return;
    const values = new FormData(event.currentTarget);
    const common = { enabled, window_minutes: Number(values.get("window")) };
    const measured = {
      ...common,
      min_coverage_percent: Number(values.get("coverage")),
      threshold: Number(values.get("threshold")),
    };
    let next: AlertSettings;
    const kind = settings.kind;
    if (kind === "cost_deviation") {
      const expected = references.map(({ currency, amount_per_hour }) => ({
        currency: currency.toUpperCase(),
        amount_per_hour,
      }));
      if (enabled && !expected.length) {
        setReferenceError(t("missingReference"));
        return;
      }
      if (new Set(expected.map((row) => row.currency)).size !== expected.length) {
        setReferenceError(t("duplicateReference"));
        return;
      }
      next = { ...measured, kind, references: expected };
    } else {
      next = kind === "high_idle" ? { ...measured, kind } : { ...common, kind };
    }
    save({ version: rule.version, settings: next });
  }

  const windowLabel =
    settings.kind === "credential"
      ? "credentialWindow"
      : settings.kind === "missing_data"
        ? "missingWindow"
        : "window";

  return (
    <form className="space-y-3 pb-2" {...validation.formProps} onSubmit={submit}>
      <FieldErrors errors={validation.errors}>
        <fieldset className="space-y-3" disabled={pending || requiresReload}>
          <div className="flex items-center gap-2">
            <span className="text-sm">{t("enabled")}</span>
            <Switch
              label={t("enabled")}
              checked={enabled}
              onChange={(value) => {
                setEnabled(value);
                setReferenceError(null);
              }}
              stateLabels={{ on: t("on"), off: t("off") }}
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <FormField label={t(windowLabel)} htmlFor={`${id}-window`}>
              <Input
                id={`${id}-window`}
                name="window"
                type="number"
                min={5}
                max={1440}
                defaultValue={settings.window_minutes}
                required
              />
            </FormField>
            {"threshold" in settings && (
              <>
                <FormField label={t("coverage")} htmlFor={`${id}-coverage`}>
                  <Input
                    id={`${id}-coverage`}
                    name="coverage"
                    type="number"
                    min={1}
                    max={100}
                    defaultValue={settings.min_coverage_percent}
                    required
                  />
                </FormField>
                <FormField
                  label={t(settings.kind === "high_idle" ? "idleThreshold" : "costThreshold")}
                  htmlFor={`${id}-threshold`}
                >
                  <Input
                    id={`${id}-threshold`}
                    name="threshold"
                    type="number"
                    min={1}
                    max={settings.kind === "high_idle" ? 100_000 : 10_000}
                    defaultValue={settings.threshold}
                    required
                  />
                </FormField>
              </>
            )}
          </div>
          {settings.kind === "high_idle" && (
            <p className="text-sm text-muted-foreground">{t("idleHelp")}</p>
          )}
          {settings.kind === "cost_deviation" && (
            <fieldset className="space-y-2">
              <legend className="text-field font-medium">{t("reference")}</legend>
              <p className="text-sm text-muted-foreground">{t("referenceHelp")}</p>
              {references.map((row, index) => (
                <div className="flex flex-wrap items-end gap-2" key={row.id}>
                  <FormField label={t("currency")} htmlFor={`${id}-currency-${row.id}`}>
                    <Input
                      id={`${id}-currency-${row.id}`}
                      maxLength={3}
                      pattern="[A-Za-z]{3}"
                      required
                      value={row.currency}
                      onChange={(event) =>
                        changeReference({ ...row, currency: event.target.value })
                      }
                    />
                  </FormField>
                  <FormField label={t("amount")} htmlFor={`${id}-amount-${row.id}`}>
                    <Input
                      id={`${id}-amount-${row.id}`}
                      type="number"
                      min="0.000001"
                      step="0.000001"
                      required
                      value={row.amount_per_hour}
                      onChange={(event) =>
                        changeReference({ ...row, amount_per_hour: event.target.value })
                      }
                    />
                  </FormField>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setReferenceError(null);
                      setReferences((rows) => rows.filter((item) => item.id !== row.id));
                    }}
                  >
                    {t("remove", { number: index + 1 })}
                  </Button>
                </div>
              ))}
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={references.length >= 12}
                onClick={() => {
                  const draft = { id: referenceId.current++, currency: "", amount_per_hour: "" };
                  setReferenceError(null);
                  setReferences((rows) => [...rows, draft]);
                }}
              >
                {t("add")}
              </Button>
            </fieldset>
          )}
        </fieldset>
      </FieldErrors>
      {(error || referenceError) && (
        <p role="alert" className="text-sm text-destructive">
          {error || referenceError}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {requiresReload ? (
          <Button size="sm" variant="outline" type="button" disabled={pending} onClick={reload}>
            {t("reload")}
          </Button>
        ) : (
          <Button size="sm" type="submit" disabled={pending}>
            {t(pending ? "saving" : "save")}
          </Button>
        )}
        <Button size="sm" variant="ghost" type="button" disabled={pending} onClick={cancel}>
          {t("cancel")}
        </Button>
      </div>
    </form>
  );
}
