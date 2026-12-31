import { useId, type ComponentProps, type ReactNode } from "react";
import { Minus, Plus } from "lucide-react";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { copyCount } from "@/components/print-dialog";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ChoiceField } from "@/components/ui/choice-field";
import { Chip } from "@/components/ui/chip";
import { Input } from "@/components/ui/input";
import { OptionPicker } from "@/components/ui/option-picker";
import { RadioOption } from "@/components/ui/radio-option";
import { timeAgo } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { useNow } from "@/lib/use-now";
import { providerLabel } from "@/lib/printer-providers";
import type { JobPriority, PrinterRead, RoutingStrategy } from "@/types";
import "./fleet-queue-workspace.css";

const priorityLabels = { low: "Low", normal: "Normal", rush: "Rush" } as const;

/** What is printed beside where it goes. */
export function PrintDialogColumns({
  what,
  whereTitle,
  where,
  error,
}: {
  what: ReactNode;
  whereTitle: string;
  where: ReactNode;
  error: string | null;
}) {
  const heading = "text-sm font-semibold";
  return (
    <div className="px-6 py-5">
      <div className="grid gap-6 min-[900px]:grid-cols-2">
        <section className="min-w-0 space-y-4">
          <h3 className={heading}>{uiText("What to print")}</h3>
          {what}
        </section>
        <section className="min-w-0 space-y-4 border-border min-[900px]:border-l min-[900px]:pl-6">
          <h3 className={heading}>{whereTitle}</h3>
          {where}
        </section>
      </div>
      {error && (
        <div
          role="alert"
          className="mt-6 rounded-md border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive"
        >
          {error}
        </div>
      )}
    </div>
  );
}

/** The command of the dialog with, right beside it, what it will do or what it still needs. */
export function PrintDialogFooter({
  blocked,
  summary,
  busy,
  onClose,
  command,
  children,
}: {
  blocked: string | null;
  summary: string;
  busy: boolean;
  onClose: () => void;
  command: Pick<ComponentProps<typeof Button>, "form" | "onClick" | "type">;
  children: ReactNode;
}) {
  const noteId = useId();
  return (
    <>
      <p
        id={noteId}
        aria-live="polite"
        className="min-w-0 text-end text-sm text-muted-foreground wrap-anywhere"
      >
        {blocked ?? summary}
      </p>
      <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onClose}>
        {uiText("Cancel")}
      </Button>
      <Button
        type="button"
        {...command}
        size="sm"
        aria-describedby={noteId}
        loading={busy}
        disabled={blocked !== null}
      >
        {children}
      </Button>
    </>
  );
}

function QueuePrinterState({ printer }: { printer: PrinterRead }) {
  return printer.drain_mode ? (
    <Chip tone="warning" className="shrink-0">
      {uiText("printers.hold.noNewJobs")}
    </Chip>
  ) : (
    <PrinterStatusBadge status={printer.status} />
  );
}

/** The printer a print is bound to, where there is no other to choose. */
export function QueueFixedPrinter({ printer }: { printer: PrinterRead }) {
  useNow(30_000);
  return (
    <div className="space-y-1.5">
      <p className="text-field font-medium">{uiText("Printer")}</p>
      <div className="flex min-w-0 items-center justify-between gap-3 rounded-md border border-border px-3 py-2 text-sm">
        <span className="min-w-0 font-medium wrap-anywhere">{printer.name}</span>
        <QueuePrinterState printer={printer} />
      </div>
      {printer.last_seen_at && (
        <p className="text-xs text-muted-foreground">
          {uiText("Last reading {value1}", { value1: timeAgo(printer.last_seen_at) })}
        </p>
      )}
    </div>
  );
}

/** Where a queued print goes. Only administrators can leave the printer to the queue. */
export function QueueDestinationField({
  administrator,
  strategy,
  onStrategyChange,
  printers,
  printer,
  onPrinterChange,
  groups,
  group,
  onGroupChange,
  disabled,
  children,
}: {
  administrator: boolean;
  strategy: RoutingStrategy;
  onStrategyChange: (strategy: RoutingStrategy) => void;
  printers: readonly PrinterRead[];
  printer: PrinterRead | undefined;
  onPrinterChange: (id: number) => void;
  groups: readonly string[];
  group: string;
  onGroupChange: (group: string) => void;
  disabled?: boolean;
  children?: ReactNode;
}) {
  return (
    <>
      {administrator && (
        <ChoiceField<RoutingStrategy>
          label={uiText("Destination")}
          value={strategy}
          options={[
            { value: "manual", label: uiText("One printer") },
            { value: "least_busy", label: uiText("Group") },
            { value: "default", label: uiText("Default printer") },
          ]}
          inline
          disabled={disabled}
          onChange={onStrategyChange}
        />
      )}
      {children}
      {strategy === "manual" && (
        <OptionPicker
          label={uiText("Printer")}
          searchPlaceholder={uiText("Search printers")}
          placeholder={uiText(printers.length ? "Choose printer" : "No compatible printers")}
          value={printer?.id ?? null}
          options={printers.map((option) => ({
            value: option.id,
            label: option.name,
            description: providerLabel(option),
            badge: <QueuePrinterState printer={option} />,
          }))}
          onChange={onPrinterChange}
          disabled={disabled}
        />
      )}
      {strategy === "least_busy" && (
        <OptionPicker
          label={uiText("Target group")}
          value={group || null}
          options={groups.map((name) => ({ value: name, label: name }))}
          other={{
            label: uiText("Any group"),
            selected: group === "",
            onSelect: () => onGroupChange(""),
          }}
          selectedDescription={uiText("queue.groupHint")}
          onChange={onGroupChange}
          disabled={disabled}
        />
      )}
    </>
  );
}

export function QueueCopiesField({
  value,
  onChange,
  disabled,
}: {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const id = useId();
  const count = copyCount(value);
  return (
    <div className="min-w-0 space-y-1.5">
      <label htmlFor={id} className="block text-field font-medium">
        {uiText("Copies")}
      </label>
      <div className="flex items-center gap-1">
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          aria-label={uiText("Fewer copies")}
          disabled={disabled || !(Number(value) > 1)}
          onClick={() => onChange(String(Math.max(1, Math.floor(Number(value)) - 1)))}
        >
          <Minus className="size-4" aria-hidden />
        </Button>
        <Input
          id={id}
          type="number"
          min={1}
          step={1}
          value={value}
          disabled={disabled}
          className="w-16 text-center"
          aria-invalid={count === null}
          aria-describedby={count === null ? `${id}-error` : undefined}
          onChange={(event) => onChange(event.target.value)}
        />
        <Button
          type="button"
          variant="outline"
          size="icon-sm"
          aria-label={uiText("More copies")}
          disabled={disabled || count === null}
          onClick={() => onChange(String((count ?? 0) + 1))}
        >
          <Plus className="size-4" aria-hidden />
        </Button>
      </div>
      {count === null && (
        <span id={`${id}-error`} className="block text-xs text-destructive">
          {uiText("Enter a whole number of copies, at least 1.")}
        </span>
      )}
    </div>
  );
}

export function QueuePriorityField({
  value,
  onChange,
  disabled,
}: {
  value: JobPriority;
  onChange: (value: JobPriority) => void;
  disabled?: boolean;
}) {
  const name = useId();
  return (
    <fieldset className="queue-compose-group" disabled={disabled}>
      <legend>{uiText("Priority")}</legend>
      <div className="queue-options">
        {(["low", "normal", "rush"] as const).map((priority) => (
          <RadioOption
            key={priority}
            name={name}
            checked={value === priority}
            onChange={() => onChange(priority)}
          >
            {uiText(priorityLabels[priority])}
          </RadioOption>
        ))}
      </div>
    </fieldset>
  );
}

export function QueueCompatibilityField({
  checked,
  onChange,
  disabled,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <PrintConfirmationField
      checked={checked}
      onChange={onChange}
      disabled={disabled}
      label={uiText("Allow material or nozzle mismatch")}
    />
  );
}

export function PrintConfirmationField({
  checked,
  onChange,
  disabled,
  label,
  ariaLabel,
  children,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  label: string;
  ariaLabel?: string;
  children?: ReactNode;
}) {
  return (
    <label className="flex min-h-9 cursor-action select-none items-start gap-3 self-start border-t border-border px-2.5 py-3 text-sm font-medium hover:bg-muted has-[:disabled]:pointer-events-none has-[:disabled]:text-muted-foreground">
      <Checkbox
        className="shrink-0"
        checked={checked}
        onChange={onChange}
        disabled={disabled}
        ariaLabel={ariaLabel}
      />
      <span className="min-w-0 space-y-1.5">
        <span className="block">{label}</span>
        {children}
      </span>
    </label>
  );
}
