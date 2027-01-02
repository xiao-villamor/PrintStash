import { useQuery } from "@tanstack/react-query";
import { filamentProfilesOptions } from "@/lib/queries/profiles";
import { Disclosure } from "@/components/ui/disclosure";
import { useId, useState, useMemo } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { uiText } from "@/lib/locale";
import { draftSpecifications, type Draft } from "./specifications";
import { TextField } from "./spool-form";
import { useInventory } from "./queries";
import { useInventoryText } from "./text";

export function SpecificationFields({
  draft = draftSpecifications(),
  onChange,
}: {
  draft?: Draft;
  onChange: (next: Draft) => void;
}) {
  const text = useInventoryText();
  const id = useId();
  const [open, setOpen] = useState(false);
  const update = (patch: Partial<Draft>) => onChange({ ...draft, ...patch });
  return (
    <Disclosure
      className="sm:col-span-2"
      label={text("details")}
      triggerClassName="text-sm font-medium"
      open={open}
      onOpenChange={setOpen}
    >
      <div className="mt-4 grid gap-4 sm:grid-cols-2" onInvalidCapture={() => setOpen(true)}>
        {(
          [
            ["diameter_mm", "diameter", 0.1, 10],
            ["density_g_cm3", "density", 0.01, 30],
            ["price", "price", 0, 1000000],
          ] as const
        ).map(([key, label, min, max]) => (
          <FormField key={key} label={text(label)} htmlFor={id + key} optional>
            <Input
              id={id + key}
              type="number"
              step="any"
              min={min}
              max={max}
              value={draft[key]}
              onChange={(event) => update({ [key]: event.target.value })}
            />
          </FormField>
        ))}
        <TextField
          label={text("lot")}
          optional
          maxLength={200}
          value={draft.lot}
          onChange={(lot) => update({ lot })}
        />
        {(
          [
            ["purchased_on", "purchased"],
            ["opened_on", "opened"],
          ] as const
        ).map(([key, label]) => (
          <FormField key={key} label={text(label)} htmlFor={id + key} optional>
            <Input
              id={id + key}
              type="date"
              value={draft[key]}
              onChange={(event) => update({ [key]: event.target.value })}
            />
          </FormField>
        ))}
        <div className="sm:col-span-2">
          <FormField label={text("notes")} htmlFor={id + "notes"} optional>
            <textarea
              id={id + "notes"}
              className="w-full rounded-md border border-field-edge bg-field-surface px-3 py-2 text-sm"
              maxLength={4000}
              value={draft.notes}
              onChange={(event) => update({ notes: event.target.value })}
            />
          </FormField>
        </div>
        <CustomFieldEditor extra={draft.extra} onChange={(extra) => update({ extra })} />
      </div>
    </Disclosure>
  );
}

const selectClass = "h-9 w-full rounded-md border border-field-edge bg-field-surface px-2 text-sm";
const kinds = ["text", "number", "date", "boolean"] as const;

export function FieldType({
  kind,
  onChange,
}: {
  kind: Draft["extra"][number]["kind"];
  onChange: (kind: Draft["extra"][number]["kind"]) => void;
}) {
  const id = useId();
  const text = useInventoryText();
  return (
    <FormField label={text("fieldType")} htmlFor={id}>
      <select
        id={id}
        className={selectClass}
        value={kind}
        onChange={(event) => {
          const next = kinds.find((option) => option === event.target.value);
          if (next) onChange(next);
        }}
      >
        {kinds.map((option) => (
          <option key={option} value={option}>
            {text(option)}
          </option>
        ))}
      </select>
    </FormField>
  );
}

function CustomValue({
  kind,
  value,
  onChange,
}: {
  kind: Draft["extra"][number]["kind"];
  value: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const text = useInventoryText();
  if (kind === "text")
    return <TextField label={text("value")} maxLength={200} value={value} onChange={onChange} />;
  return (
    <FormField label={text("value")} htmlFor={id}>
      {kind === "boolean" ? (
        <select
          className={selectClass}
          required
          id={id}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="" disabled>
            —
          </option>
          <option value="true">{text("yes")}</option>
          <option value="false">{text("no")}</option>
        </select>
      ) : (
        <Input
          required
          id={id}
          type={kind}
          step={kind === "number" ? "any" : undefined}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </FormField>
  );
}

type Extra = Draft["extra"];
type Definition = Pick<Extra[number], "name" | "kind">;

export function CustomFieldEditor({
  extra,
  onChange,
}: {
  extra: Extra;
  onChange: (fields: Extra) => void;
}) {
  const id = useId();
  const text = useInventoryText();
  const inventory = useInventory(false).data;
  const profiles = useQuery(filamentProfilesOptions()).data;
  const definitions = useMemo(() => {
    const saved = new Map<string, Definition>();
    for (const { name, kind } of inventory?.field_definitions ?? [])
      saved.set(kind + ":" + name, { name, kind });
    for (const source of [
      ...(inventory?.spools ?? []).map((row) => row.specifications),
      ...(inventory?.manufacturers ?? []).map((row) => row.custom_fields),
      ...(profiles ?? []).map((row) => row.custom_fields),
    ]) {
      if (!source) continue;
      const types = new Map(Object.entries(source.extra_types ?? {}));
      for (const name of Object.keys(source.extra)) {
        const kind = types.get(name) ?? "text";
        saved.set(kind + ":" + name, { name, kind });
      }
    }
    return [...saved.values()].sort(
      (a, b) => a.name.localeCompare(b.name) || a.kind.localeCompare(b.kind),
    );
  }, [inventory, profiles]);
  const available = definitions.filter(
    ({ name }) => !extra.some((field) => field.name.trim() === name),
  );
  const add = ({ name, kind }: Definition) =>
    onChange([...extra, { name, kind, value: "", id: (extra.at(-1)?.id ?? -1) + 1 }]);
  const changeField = (
    key: number,
    patch: Partial<Pick<Draft["extra"][number], "name" | "value" | "kind">>,
  ) => onChange(extra.map((field) => (field.id === key ? { ...field, ...patch } : field)));

  return (
    <>
      {extra.map(({ name, value, kind, id: key }, index) => {
        const repeated = extra.slice(0, index).some((field) => field.name.trim() === name.trim());
        return (
          <div key={key} className="grid gap-2 border-t pt-3 sm:col-span-2 sm:grid-cols-3">
            <FormField label={text("field")} htmlFor={id + key}>
              <Input
                id={id + key}
                required
                maxLength={200}
                ref={(input) => {
                  input?.setCustomValidity(
                    repeated
                      ? text("repeated")
                      : name && !name.trim()
                        ? uiText("This field is required.")
                        : "",
                  );
                }}
                value={name}
                onChange={(event) => changeField(key, { name: event.target.value })}
              />
            </FormField>
            <FieldType
              kind={kind}
              onChange={(next) => changeField(key, { kind: next, value: "" })}
            />
            <CustomValue
              kind={kind}
              value={value}
              onChange={(next) => changeField(key, { value: next })}
            />
            <Button
              className="justify-self-start"
              variant="ghost"
              size="xs"
              type="button"
              onClick={() => onChange(extra.filter((field) => field.id !== key))}
            >
              {text("remove")}
            </Button>
          </div>
        );
      })}

      <div className="flex flex-wrap items-center gap-2 sm:col-span-2">
        <Button
          variant="outline"
          type="button"
          size="sm"
          disabled={extra.length >= 32}
          onClick={() => add({ name: "", kind: "text" })}
        >
          {text("addField")}
        </Button>
        {available.length > 0 && (
          <select
            className="h-9 min-w-0 max-w-full rounded-md border border-field-edge bg-field-surface px-2 text-sm"
            aria-label={text("reuseField")}
            value=""
            disabled={extra.length >= 32}
            onChange={(event) => {
              const selected = available.find(
                ({ kind, name }) => kind + ":" + name === event.target.value,
              );
              if (selected) add(selected);
            }}
          >
            <option value="" disabled>
              {text("reuseField")}
            </option>
            {available.map(({ name, kind }) => (
              <option key={kind + ":" + name} value={kind + ":" + name}>
                {name} · {text(kind)}
              </option>
            ))}
          </select>
        )}
      </div>
    </>
  );
}
