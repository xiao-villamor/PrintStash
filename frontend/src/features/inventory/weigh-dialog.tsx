import { useState } from "react";

import { Segmented } from "@/components/ui/segmented";
import { uiText } from "@/lib/locale";
import { createRequestKeys } from "@/lib/request-key";
import { toast } from "@/lib/toast";
import type { Spool, SpoolReadingKind } from "@/types/inventory";

import { balanceAfter, gramsText, readWeight, weightChange } from "./balance";
import { SpoolForm, TextField, WeightField } from "./spool-form";
import { useInventoryText } from "./text";
import { useSpoolSave } from "./use-spool-save";

export function WeighSpoolDialog({
  open,
  onClose,
  spool,
}: {
  open: boolean;
  onClose: () => void;
  spool: Spool;
}) {
  const text = useInventoryText();
  const [base, setBase] = useState(spool);
  const [kind, setKind] = useState<SpoolReadingKind>(spool.tare_g === null ? "net" : "gross");
  const [weight, setWeight] = useState("");
  const [reason, setReason] = useState("");
  const [requests] = useState(createRequestKeys);
  const { save, saving, problem, dismissProblem } = useSpoolSave(text, () => {
    toast.success(text("weighed"));
    onClose();
  });
  const { tare_g: tare } = base;

  function check(grams: number): string | null {
    if (kind === "adjust" && grams === 0) return text("error.noChange");
    if (balanceAfter(base, kind, grams) >= 0) return null;
    if (kind === "gross" && tare !== null)
      return text("error.belowTare", { weight: gramsText(tare) });
    if (kind === "adjust") return text("error.negative", { weight: gramsText(base.remaining_g) });
    return uiText("Enter zero or a positive number.");
  }

  const read = readWeight(weight);
  const grams = "grams" in read && check(read.grams) === null ? read.grams : null;
  const after = grams === null ? null : balanceAfter(base, kind, grams);

  return (
    <SpoolForm
      open={open}
      onClose={onClose}
      title={text("weighTitle", { name: base.name })}
      saving={saving}
      problem={problem}
      useLatestLabel={text("useLatest")}
      onUseLatest={(latest) => {
        setBase(latest);
        if (kind === "gross" && latest.tare_g === null) {
          setKind("net");
          setWeight("");
        }
        dismissProblem();
      }}
      onSubmit={() => {
        if (grams === null) return;
        const change = {
          id: base.id,
          revision: base.revision,
          reading: { kind, grams, reason: reason.trim() },
        };
        void save({
          kind: "weigh",
          ...change,
          operationId: requests.keyFor(JSON.stringify(change)),
        });
      }}
    >
      <div>
        <Segmented<SpoolReadingKind>
          label={text("how")}
          value={kind}
          options={[
            ...(tare === null ? [] : [{ value: "gross" as const, label: text("kind.gross") }]),
            { value: "net", label: text("kind.net") },
            { value: "adjust", label: text("kind.adjust") },
          ]}
          onChange={setKind}
        />
        {tare === null && (
          <p className="mt-2 text-xs text-muted-foreground">{text("tareMissing")}</p>
        )}
      </div>
      <WeightField
        key={kind}
        label={text(`field.${kind}`)}
        hint={
          kind === "gross" && tare !== null
            ? text("grossHelp", { weight: gramsText(tare) })
            : kind === "adjust"
              ? text("adjustHelp")
              : uiText("Exclude the empty spool.")
        }
        value={weight}
        autoFocus
        check={check}
        onChange={setWeight}
      />
      <TextField label={uiText("Reason")} value={reason} maxLength={200} onChange={setReason} />
      <dl className="grid grid-cols-2 gap-4 rounded-md border border-border px-4 py-3">
        <div>
          <dt className="text-sm text-muted-foreground">{text("now")}</dt>
          <dd className="mt-0.5 font-semibold tabular-nums">{gramsText(base.remaining_g)}</dd>
        </div>
        <div aria-live="polite">
          <dt className="text-sm text-muted-foreground">{text("after")}</dt>
          <dd className="mt-0.5 font-semibold tabular-nums">
            {after === null ? (
              <span className="text-sm font-normal text-muted-foreground">
                {text("afterMissing")}
              </span>
            ) : (
              <>
                {gramsText(after)}{" "}
                <span className="text-sm font-normal text-muted-foreground">
                  {gramsText(weightChange(base.remaining_g, after), { signed: true })}
                </span>
              </>
            )}
          </dd>
        </div>
      </dl>
    </SpoolForm>
  );
}
