import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Modal } from "@/components/ui/modal";
import { parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { Manufacturer } from "@/types/inventory";
import { readWeight } from "./balance";
import { useInventory, useManufacturerWrite } from "./queries";
import { CustomFieldEditor } from "./specification-fields";
import { draftFields, serializeFields } from "./specifications";
import { SpoolForm, TextField, WeightField } from "./spool-form";
import { useInventoryText } from "./text";

export function ManufacturerPicker({
  base,
  onApply,
}: {
  base?: Manufacturer | null;
  onApply: (row: Manufacturer) => void;
}) {
  const text = useInventoryText();
  const id = useId();
  const rows = useInventory(false).data?.manufacturers;
  if (!rows?.length) return null;
  return (
    <FormField label={text("savedManufacturer")} htmlFor={id} optional>
      <select
        id={id}
        className="h-9 w-full rounded-md border border-field-edge bg-field-surface px-2 text-sm"
        value={base?.id ?? ""}
        onChange={(event) => {
          const row = rows.find((item) => item.id === event.target.value);
          if (row) onApply(row);
        }}
      >
        <option disabled value="">
          {text("chooseManufacturer")}
        </option>
        {rows.map((row) => (
          <option key={row.id} value={row.id}>
            {row.name}
          </option>
        ))}
      </select>
    </FormField>
  );
}

export function ManufacturersDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const text = useInventoryText();
  const write = useManufacturerWrite();
  const [base, setBase] = useState<Manufacturer | null>(null);
  const [name, setName] = useState("");
  const [tare, setTare] = useState("");
  const [notes, setNotes] = useState("");
  const [fields, setFields] = useState(() => draftFields());
  const [confirm, setConfirm] = useState(false);
  const id = useId();
  function select(row: Manufacturer | null) {
    write.reset();
    setBase(row);
    setName(row?.name ?? "");
    setTare(String(row?.tare_g ?? ""));
    setNotes(row?.notes ?? "");
    setFields(draftFields(row?.custom_fields));
  }
  const problem = write.error
    ? parseApiError(write.error).status === 409
      ? text("manufacturerConflict")
      : userMessage(write.error)
    : null;
  if (confirm && base)
    return (
      <Modal
        title={text("deleteManufacturer")}
        open={open}
        onClose={() => setConfirm(false)}
        dismissible={!write.isPending}
        footer={
          <>
            <Button variant="outline" disabled={write.isPending} onClick={() => setConfirm(false)}>
              {uiText("Cancel")}
            </Button>
            <Button
              variant="destructive"
              loading={write.isPending}
              onClick={() => write.mutate({ kind: "delete", base }, { onSuccess: onClose })}
            >
              {uiText("Delete")}
            </Button>
          </>
        }
      >
        <p>{base.name}</p>
        <p className="text-sm text-muted-foreground">{text("futureOnly")}</p>
        {problem && <p role="alert">{problem}</p>}
      </Modal>
    );
  return (
    <SpoolForm
      title={text("manufacturers")}
      open={open}
      onClose={onClose}
      saving={write.isPending}
      problem={problem ? { kind: "refused", message: problem } : null}
      useLatestLabel={text("loadLatest")}
      onUseLatest={onClose}
      onSubmit={() => {
        const mass = readWeight(tare);
        if (tare.trim() && "problem" in mass) return;
        write.mutate(
          {
            kind: "save",
            base,
            details: {
              name: name.trim(),
              tare_g: "grams" in mass ? mass.grams : null,
              notes: notes.trim() || null,
              custom_fields: fields.length ? serializeFields(fields) : null,
            },
          },
          { onSuccess: onClose },
        );
      }}
    >
      <p className="text-sm text-muted-foreground">{text("futureOnly")}</p>
      <ManufacturerPicker base={base} onApply={select} />
      {base && (
        <div className="flex justify-between">
          <Button size="sm" variant="outline" type="button" onClick={() => select(null)}>
            {text("newManufacturer")}
          </Button>
          <Button size="sm" variant="ghost" type="button" onClick={() => setConfirm(true)}>
            {uiText("Delete")}
          </Button>
        </div>
      )}
      <TextField label={uiText("Name")} value={name} onChange={setName} maxLength={200} />
      <WeightField
        label={text("tare")}
        value={tare}
        onChange={setTare}
        optional
        check={(grams) => (grams < 0 ? uiText("Enter zero or a positive number.") : null)}
      />
      <FormField htmlFor={id} label={text("notes")} optional>
        <textarea
          id={id}
          className="w-full rounded-md border border-field-edge bg-field-surface px-3 py-2 text-sm"
          maxLength={4000}
          value={notes}
          onChange={(event) => setNotes(event.target.value)}
        />
      </FormField>
      <CustomFieldEditor extra={fields} onChange={setFields} />
    </SpoolForm>
  );
}
