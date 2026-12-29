import { useId, type ReactNode } from "react";

import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { useFieldError } from "@/lib/form-validation";
import { useUiLocale } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import type { PrinterSettingsSectionId } from "./printer-settings-draft";
import "./printer-settings.css";

/** A group of settings: a card on the printer's page, a plain block inside a dialog. */
export function PrinterSettingsSection({
  compact,
  columns,
  id,
  label,
  title,
  description,
  action,
  children,
}: {
  compact: boolean;
  columns?: boolean;
  id: PrinterSettingsSectionId;
  label?: string;
  title: string;
  description?: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  if (!compact) {
    return (
      <section id={`printer-settings-${id}`} aria-label={label} className="printer-settings-card">
        <header>
          <div className="min-w-0">
            <h2 className="text-base font-semibold">{title}</h2>
            {description && <p className="mt-1 text-sm text-muted-foreground">{description}</p>}
          </div>
          {action}
        </header>
        <div className="printer-settings-fields">{children}</div>
      </section>
    );
  }
  return (
    <section className="space-y-3 py-4 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">{title}</h2>
        {action ||
          (description && <span className="text-xs text-muted-foreground">{description}</span>)}
      </div>
      <div className={cn("grid gap-x-4 gap-y-3", columns && "sm:grid-cols-2")}>{children}</div>
    </section>
  );
}

interface SettingToggleProps {
  title: string;
  description?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}

function SwitchToggle({ title, description, checked, onChange, disabled }: SettingToggleProps) {
  const descriptionId = useId();
  return (
    <div
      className={cn(
        "flex gap-3 border-t border-border pt-4 first:border-t-0 first:pt-0",
        description ? "items-start" : "items-center",
      )}
    >
      <Switch
        checked={checked}
        onChange={onChange}
        label={title}
        descriptionId={description && descriptionId}
        stateLabels={null}
        disabled={disabled}
        className={description && "mt-0.5"}
      />
      <div className="min-w-0">
        <div className="text-sm font-medium text-foreground">{title}</div>
        {description && (
          <p id={descriptionId} className="mt-0.5 max-w-prose text-xs text-muted-foreground">
            {description}
          </p>
        )}
      </div>
    </div>
  );
}

function CheckboxToggle({ title, description, checked, onChange, disabled }: SettingToggleProps) {
  return (
    <label className="flex items-start gap-3">
      <Checkbox
        checked={checked}
        onChange={onChange}
        disabled={disabled}
        className="mt-0.5 shrink-0"
      />
      <span>
        <span className="block text-field font-medium text-foreground">{title}</span>
        <span className="mt-1 block text-xs text-muted-foreground">{description}</span>
      </span>
    </label>
  );
}

/** A setting that is on or off: a switch on the page, a checkbox inside a dialog. */
export function PrinterSettingToggle({
  compact,
  ...props
}: SettingToggleProps & { compact: boolean }) {
  return compact ? <CheckboxToggle {...props} /> : <SwitchToggle {...props} />;
}

interface SettingFieldProps {
  label: string;
  hint?: string;
  hintId?: string;
  htmlFor?: string;
  children: ReactNode;
}

function PageField({ label, hint, htmlFor, children }: SettingFieldProps) {
  useUiLocale();
  const error = useFieldError(htmlFor);
  return (
    <label className="printer-settings-field block space-y-1.5" htmlFor={htmlFor}>
      <span className="flex items-center justify-between gap-3 text-xs font-medium text-foreground">
        {label}
        {hint && <span className="font-normal text-muted-foreground">{hint}</span>}
      </span>
      {children}
      {error && (
        <span role="alert" className="block text-xs font-normal text-destructive">
          {error}
        </span>
      )}
    </label>
  );
}

/**
 * One setting with its label. On the page the hint is part of the label. Inside a dialog it
 * stands apart, so its control names it through `hintId`.
 */
export function PrinterSettingField({
  compact,
  ...props
}: SettingFieldProps & { compact: boolean }) {
  return compact ? <FormField {...props} /> : <PageField {...props} />;
}
