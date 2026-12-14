import { Disclosure } from "../disclosure";
import { useRef, useState, type FormEvent } from "react";
import { formatEnergy, kwhFromMilliwattHours } from "@/lib/electricity";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input, inputClasses } from "@/components/ui/input";
import {
  ATTEMPT_EXPENSE_LIMIT,
  writeAttemptReceipt,
  type AttemptReceipt,
  type ExpenseLine,
  type ManualAmounts,
  type ReceiptCommand,
  type ReceiptInput,
} from "@/lib/api/attempt-receipts";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { ReceiptDetails } from "./details";
import { DecimalField } from "../expense-lines/decimal-field";
import { ExpenseLines } from "../expense-lines";
import { expenseText as text } from "../expense-lines/text";

type Outcome = "provisional" | "closed" | "incomplete";

const outcomes = {
  provisional: "Save reconciliation",
  closed: "Close receipt",
  incomplete: "Archive as incomplete",
} as const satisfies Record<Outcome, string>;

const manualFields = [
  ["material", "Material override"],
  ["machine", "Machine override (excluding electricity)"],
  ["electricity", "Electricity cost override"],
] as const;

function commandError(status: number, code: string) {
  switch (code) {
    case "proposal_changed":
    case "energy_field_changed":
    case "attempt_cost_changed":
    case "closed_receipt_requires_correction":
    case "correction_requires_current_receipt":
    case "idempotency_key_conflict":
      return text("The receipt changed. Review the latest receipt before saving again.");
    case "attempt_cost_incomplete":
      return text("Resolve the missing items before closing the receipt.");
    case "accept_estimates_required":
      return text("Accept estimated amounts before closing the receipt.");
    case "currency_mismatch":
      return text("The currency must match the recorded costs or tariff.");
    case "combined_machine_requires_replacement":
      return text(
        "Enter a machine cost excluding electricity before adding a separate electricity cost.",
      );
    default:
      if (status === 401 || status === 403) return text("Access to this print record was denied.");
      if (status === 400 || status === 422)
        return text("Check the entered amounts and expense lines.");
      return text("Could not save the receipt.");
  }
}

export function ReceiptEditor({
  receipt,
  proposal,
  onReload,
  onSaved,
  onBusy,
  onCancel,
}: {
  receipt: AttemptReceipt;
  proposal: AttemptReceipt | null;
  onReload: () => Promise<boolean>;
  onSaved: (receipt: AttemptReceipt) => void;
  onBusy: (busy: boolean) => void;
  onCancel: () => void;
}) {
  const [lines, setLines] = useState<ExpenseLine[] | null>(null);
  const [manual, setManual] = useState<Partial<ManualAmounts>>({});
  const [field, setField] = useState("");
  const [reviewed, setReviewed] = useState<string | null>(null);
  const accepted = Boolean(proposal && reviewed === proposal.preview_hash);
  const fields = (accepted ? proposal : receipt)?.energy_fields ?? [];
  const [energy, setEnergy] = useState("");
  const [reason, setReason] = useState("");
  const [targetOutcome, setTargetOutcome] = useState<Outcome>("provisional");
  const [acceptEstimates, setAcceptEstimates] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [uncertain, setUncertain] = useState<ReceiptCommand | null>(null);
  const active = useRef(false);
  const write = useMutation({ mutationFn: writeAttemptReceipt, retry: false, gcTime: 0 });
  const correction = receipt.state !== "provisional" ? receipt.receipt_id : null;
  const outcome = receipt.state === "closed" ? "closed" : targetOutcome;
  const requiresReason =
    correction !== null ||
    outcome === "incomplete" ||
    Boolean(field || energy || Object.values(manual).some(Boolean));
  const expenses = lines ?? receipt.lines;
  const tooManyLines = expenses.length > ATTEMPT_EXPENSE_LIMIT;

  async function send(command: ReceiptCommand) {
    if (active.current) return;
    active.current = true;
    onBusy(true);
    setError(null);
    try {
      const result = await write.mutateAsync(command);
      setUncertain(null);
      onSaved(result);
    } catch (failure) {
      const { status, code } = parseApiError(failure);
      const reviewLatest =
        code === "proposal_changed" ||
        code === "energy_field_changed" ||
        code === "attempt_cost_changed" ||
        code === "closed_receipt_requires_correction" ||
        code === "correction_requires_current_receipt" ||
        code === "idempotency_key_conflict";
      setStale(reviewLatest);
      // A transport or upstream failure may arrive after the write committed.
      // Retry the same endpoint, body and key before allowing another command.
      const canReplay = status === 0 || status >= 500 || status === 408 || status === 429;
      setUncertain(canReplay ? command : null);
      setError(
        canReplay
          ? text("The save result is unknown. Retry the same request.")
          : commandError(status, code),
      );
    } finally {
      active.current = false;
      onBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (uncertain || stale || tooManyLines) return;
    if (requiresReason && !reason.trim()) {
      setError(text("Enter a reason for this change."));
      return;
    }
    const overrides = Object.fromEntries(Object.entries(manual).filter(([, value]) => value));
    const body: ReceiptInput = {
      version: receipt.version,
      preview_hash: receipt.preview_hash,
      close: outcome === "closed",
      archive: outcome === "incomplete",
      accept_estimates: outcome === "closed" && acceptEstimates,
    };
    if (lines !== null) body.lines = lines;
    if (Object.keys(overrides).length) body.manual = overrides;
    if (field) body.energy_field = field;
    else if (energy) body.energy_kwh = energy;
    if (accepted && proposal) body.proposal_hash = proposal.preview_hash;
    if (reason.trim()) body.reason = reason.trim();
    void send({
      // getRandomValues is available on self-hosted HTTP origins.
      key: Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join(""),
      target: correction === null ? { attemptId: receipt.attempt_id } : { receiptId: correction },
      body,
    });
  }

  async function reviewLatest() {
    if (active.current) return;
    active.current = true;
    onBusy(true);
    try {
      if (await onReload()) {
        setReviewed(null);
        setField("");
        setStale(false);
        setError(null);
        setAcceptEstimates(false);
      } else {
        setError(text("Could not load this print record."));
      }
    } finally {
      active.current = false;
      onBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-3 rounded-md border border-border p-4">
      <h3 className="text-sm font-semibold">
        {correction !== null ? text("Correct receipt") : text("Reconcile attempt")}
      </h3>
      <fieldset
        disabled={write.isPending || stale || uncertain !== null}
        className="grid min-w-0 gap-4"
      >
        {proposal && (
          <Disclosure
            triggerClassName="cursor-pointer text-sm font-medium"
            label={<> {uiText("costs.reviewProposal")} </>}
          >
            <ReceiptDetails receipt={proposal} />
            <label className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={accepted}
                ariaLabel={uiText("costs.acceptProposal")}
                onChange={(v) => {
                  setReviewed(v ? proposal.preview_hash : null);
                  setField("");
                  setAcceptEstimates(false);
                }}
              />
              {uiText("costs.acceptProposal")}
            </label>
          </Disclosure>
        )}
        {fields.length > 0 && (
          <label className="grid gap-1 text-sm">
            {uiText("costs.chooseField")}
            <select
              className={inputClasses}
              value={field}
              onChange={(event) => {
                setField(event.target.value);
                setEnergy("");
              }}
            >
              <option value="">{uiText("costs.autoField")}</option>
              {fields.map((item) => (
                <option key={item.key} value={item.key}>
                  {item.provider} · {item.name} ·{" "}
                  {formatEnergy(kwhFromMilliwattHours(item.energy_mwh))}
                </option>
              ))}
            </select>
          </label>
        )}
        <fieldset className="grid min-w-0 grid-cols-2 gap-3">
          <legend className="mb-2 text-sm font-medium">{text("Manual overrides")}</legend>
          {!receipt.currency && (
            <label className="grid gap-1 text-sm">
              {text("Currency")}
              <Input
                value={manual.currency ?? ""}
                placeholder={uiText("costs.currencyExample")}
                maxLength={3}
                pattern="[A-Z]{3}"
                onChange={(event) =>
                  setManual({ ...manual, currency: event.target.value.toUpperCase() })
                }
              />
            </label>
          )}
          {!field && (
            <DecimalField
              label={text("Manual energy (kWh)")}
              value={energy}
              onChange={setEnergy}
              required={false}
            />
          )}
          {manualFields.map(([field, label]) => (
            <DecimalField
              key={field}
              label={text(label)}
              value={manual[field] ?? ""}
              onChange={(value) => setManual({ ...manual, [field]: value })}
              required={false}
              placeholder={receipt.manual[field] ?? undefined}
            />
          ))}
        </fieldset>
        <ExpenseLines
          value={expenses}
          onChange={setLines}
          currency={receipt.currency ?? manual.currency ?? ""}
          scope="attempt"
        />
        {receipt.state !== "closed" && (
          <label className="grid gap-1 text-sm">
            {text("Receipt action")}
            <select
              className={inputClasses}
              value={outcome}
              onChange={(event) => {
                const selected = event.target.value;
                if (
                  selected === "provisional" ||
                  selected === "closed" ||
                  selected === "incomplete"
                ) {
                  setTargetOutcome(selected);
                  setAcceptEstimates(false);
                }
              }}
            >
              <option value="provisional">{text(outcomes.provisional)}</option>
              <option value="closed">{text(outcomes.closed)}</option>
              <option value="incomplete">{text(outcomes.incomplete)}</option>
            </select>
          </label>
        )}
        {outcome === "closed" && (
          <label className="flex items-start gap-2 text-sm">
            <Checkbox
              className="shrink-0"
              checked={acceptEstimates}
              onChange={setAcceptEstimates}
              ariaLabel={text("Accept estimated amounts if present")}
            />
            {text("Accept estimated amounts if present")}
          </label>
        )}
        <label className="grid gap-1 text-sm">
          {requiresReason ? text("Reason (required)") : text("Reason")}
          <textarea
            className={`${inputClasses} min-h-16 py-2`}
            value={reason}
            required={requiresReason}
            maxLength={512}
            onChange={(event) => setReason(event.target.value)}
          />
        </label>
      </fieldset>
      {tooManyLines && (
        <p role="alert" className="text-sm text-destructive">
          {text("A receipt can contain up to {value1} expense lines.", {
            value1: ATTEMPT_EXPENSE_LIMIT,
          })}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {write.isPending && (
        <p role="status" className="text-sm">
          {text("Saving receipt…")}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {stale ? (
          <Button type="button" onClick={() => void reviewLatest()}>
            {text("Review latest receipt")}
          </Button>
        ) : uncertain ? (
          <Button type="button" disabled={write.isPending} onClick={() => void send(uncertain)}>
            {text("Retry save")}
          </Button>
        ) : (
          <Button type="submit" disabled={write.isPending || tooManyLines}>
            {text(
              correction !== null && outcome === "closed"
                ? "Save corrected receipt"
                : outcomes[outcome],
            )}
          </Button>
        )}
        <Button type="button" variant="outline" disabled={write.isPending} onClick={onCancel}>
          {uiText("Cancel")}
        </Button>
      </div>
    </form>
  );
}
