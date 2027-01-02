import { useQuery } from "@tanstack/react-query";
import { filamentProfilesOptions } from "@/lib/queries/profiles";
import type { FilamentProfileRead } from "@/types";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { DEFAULT_FILAMENT_HEX } from "@/features/printers/spool-display";
import { uiText } from "@/lib/locale";
import { requestKey } from "@/lib/request-key";
import { toast } from "@/lib/toast";
import type { Spool, SpoolDetails, SpoolOpening } from "@/types/inventory";

import { NfcBinding } from "./nfc-scan";
import { ManufacturerPicker } from "./manufacturers";
import { SpecificationFields } from "./specification-fields";
import { draftSpecifications, serializeSpecifications } from "./specifications";
import { readWeight } from "./balance";
import { SpoolForm, TextField, WeightField } from "./spool-form";
import { useInventoryText } from "./text";
import { useSpoolSave } from "./use-spool-save";

interface DetailsDraft {
  name: string;
  material: string;
  color: string | null;
  vendor: string;
  location: string;
  specs?: ReturnType<typeof draftSpecifications>;
  tare: string;
  suggestedTare?: boolean;
}

const EMPTY: DetailsDraft = {
  name: "",
  material: "",
  color: null,
  vendor: "",
  location: "",
  tare: "",
};

function draftOf(spool: SpoolOpening, duplicate = false): DetailsDraft {
  return {
    specs: spool.specifications ? draftSpecifications(spool.specifications, duplicate) : undefined,
    name: spool.name,
    material: spool.material,
    color: spool.color_hex,
    vendor: spool.vendor ?? "",
    location: spool.location ?? "",
    tare: spool.tare_g === null ? "" : String(spool.tare_g),
  };
}

function grams(value: string): number {
  const read = readWeight(value);
  if ("problem" in read) throw new Error(`spool_weight_unchecked: ${read.problem}`);
  return read.grams;
}

function detailsOf(draft: DetailsDraft): SpoolDetails {
  return {
    specifications: draft.specs ? serializeSpecifications(draft.specs) : undefined,
    name: draft.name.trim(),
    material: draft.material.trim(),
    color_hex: draft.color,
    vendor: draft.vendor.trim() || null,
    location: draft.location.trim() || null,
    tare_g: draft.tare.trim() ? grams(draft.tare) : null,
  };
}

function notNegative(value: number): string | null {
  return value < 0 ? uiText("Enter zero or a positive number.") : null;
}

function ColorField({
  value,
  onChange,
}: {
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  const text = useInventoryText();
  const id = useId();
  return (
    <FormField label={uiText("Color")} htmlFor={id} optional>
      <div className="flex h-9 items-center gap-3 rounded-md border border-field-edge bg-field-surface px-3">
        <input
          id={id}
          type="color"
          value={value === null ? DEFAULT_FILAMENT_HEX : `#${value}`}
          onChange={(event) => onChange(event.target.value.slice(1).toUpperCase())}
        />
        {value === null ? (
          <span className="text-sm text-muted-foreground">{uiText("Not set")}</span>
        ) : (
          <>
            <span className="font-mono text-xs">#{value}</span>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              className="-me-2 ms-auto"
              onClick={() => onChange(null)}
            >
              {text("clearColor")}
            </Button>
          </>
        )}
      </div>
    </FormField>
  );
}

function DetailsFields({
  draft,
  onChange,
}: {
  draft: DetailsDraft;
  onChange: (change: Partial<DetailsDraft>) => void;
}) {
  const text = useInventoryText();
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <div className="sm:col-span-2">
        <TextField
          label={uiText("Name")}
          value={draft.name}
          maxLength={200}
          autoFocus
          onChange={(name) => onChange({ name })}
        />
      </div>
      <TextField
        label={uiText("Material")}
        value={draft.material}
        maxLength={64}
        onChange={(material) => onChange({ material })}
      />
      <ColorField value={draft.color} onChange={(color) => onChange({ color })} />
      <TextField
        label={uiText("Manufacturer")}
        value={draft.vendor}
        maxLength={200}
        optional
        onChange={(vendor) => onChange({ vendor })}
      />
      <TextField
        label={uiText("materials.storageLocation")}
        value={draft.location}
        maxLength={200}
        optional
        onChange={(location) => onChange({ location })}
      />
      <div className="sm:col-span-2">
        <WeightField
          label={text("tare")}
          hint={text("tareHelp")}
          value={draft.tare}
          optional
          check={notNegative}
          onChange={(tare) => onChange({ tare, suggestedTare: false })}
        />
      </div>
    </div>
  );
}

function FilamentTemplate({ onApply }: { onApply: (profile: FilamentProfileRead) => void }) {
  const profiles = useQuery(filamentProfilesOptions());
  const text = useInventoryText();
  const id = useId();
  if (!profiles.data?.length) return null;
  return (
    <FormField label={text("preset")} htmlFor={id} optional>
      <select
        id={id}
        className="h-9 w-full rounded-md border border-field-edge bg-field-surface px-2 text-sm"
        value=""
        onChange={(event) => {
          const selected = profiles.data.find((row) => String(row.id) === event.target.value);
          if (selected) onApply(selected);
        }}
      >
        <option value="">{text("copyPreset")}</option>
        {profiles.data.map((profile) => (
          <option key={profile.id} value={profile.id}>
            {profile.name}
          </option>
        ))}
      </select>
    </FormField>
  );
}

function rollPrice(rate: number | null, weight: string) {
  const mass = readWeight(weight);
  if (rate === null || !("grams" in mass) || mass.grams <= 0) return "";
  return String(Math.round(rate * mass.grams * 10) / 10000);
}

export function AddSpoolDialog({
  open,
  onClose,
  template,
}: {
  open: boolean;
  onClose: () => void;
  template?: SpoolOpening;
}) {
  const text = useInventoryText();
  const [draft, setDraft] = useState(() => (template ? draftOf(template, true) : EMPTY));
  const [initial, setInitial] = useState(template ? String(template.initial_g) : "");
  const [rate, setRate] = useState<number | null>(null);
  const [remaining, setRemaining] = useState<string | null>(null);
  const [operationId] = useState(requestKey);
  const { save, saving, problem } = useSpoolSave(text, () => {
    toast.success(text("added"));
    onClose();
  });
  const left = remaining ?? initial;
  const start = readWeight(initial);
  return (
    <SpoolForm
      open={open}
      onClose={onClose}
      title={text("add")}
      saving={saving}
      problem={problem}
      useLatestLabel={text("loadLatest")}
      onUseLatest={onClose}
      onSubmit={() => {
        const spool = {
          ...detailsOf(draft),
          initial_g: grams(initial),
          remaining_g: grams(left),
        };
        void save({ kind: "create", spool, operationId });
      }}
    >
      <ManufacturerPicker
        onApply={(row) =>
          setDraft((current) => ({
            ...current,
            vendor: row.name,
            tare:
              current.tare.trim() && !current.suggestedTare
                ? current.tare
                : String(row.tare_g ?? ""),
            suggestedTare: !current.tare.trim() || current.suggestedTare === true,
          }))
        }
      />
      {!template && (
        <FilamentTemplate
          onApply={(profile) => {
            setRate(profile.cost_per_kg);
            setDraft((current) => ({
              ...current,
              name: profile.name,
              material: profile.material_type ?? "",
              vendor: profile.material_brand ?? "",
              tare: current.suggestedTare ? "" : current.tare,
              specs: {
                ...(current.specs ?? draftSpecifications()),
                diameter_mm: String(profile.diameter_mm ?? ""),
                density_g_cm3: String(profile.density_g_cm3 ?? ""),
                price: rollPrice(profile.cost_per_kg, initial),
              },
            }));
          }}
        />
      )}
      <DetailsFields
        draft={draft}
        onChange={(change) => setDraft((current) => ({ ...current, ...change }))}
      />
      <div className="grid gap-4 sm:grid-cols-2">
        <WeightField
          label={text("initial")}
          hint={uiText("Exclude the empty spool.")}
          value={initial}
          check={(value) => (value <= 0 ? text("error.start") : null)}
          onChange={(weight) => {
            setInitial(weight);
            if (rate !== null)
              setDraft((current) => ({
                ...current,
                specs: {
                  ...(current.specs ?? draftSpecifications()),
                  price: rollPrice(rate, weight),
                },
              }));
          }}
        />
        <WeightField
          label={text("remaining")}
          hint={text("remainingHelp")}
          value={left}
          check={(value) => {
            if ("grams" in start && value > start.grams) return text("error.overStart");
            return notNegative(value);
          }}
          onChange={setRemaining}
        />
      </div>
      <SpecificationFields
        draft={draft.specs}
        onChange={(specs) => {
          if (specs.price !== draft.specs?.price) setRate(null);
          setDraft((current) => ({ ...current, specs }));
        }}
      />
    </SpoolForm>
  );
}

export function EditSpoolDialog({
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
  const [tagChange, setTagChange] = useState<string | null>();
  const [draft, setDraft] = useState(() => draftOf(spool));
  const { save, saving, problem, dismissProblem } = useSpoolSave(text, () => {
    toast.success(uiText("Saved."));
    onClose();
  });
  return (
    <SpoolForm
      open={open}
      onClose={onClose}
      title={text("edit")}
      saving={saving}
      problem={problem}
      useLatestLabel={text("loadLatest")}
      onUseLatest={(latest) => {
        setBase(latest);
        setTagChange(undefined);
        setDraft(draftOf(latest));
        dismissProblem();
      }}
      onSubmit={() =>
        void save({
          kind: "edit",
          id: base.id,
          revision: base.revision,
          details: {
            ...detailsOf(draft),
            nfc_uid: tagChange,
          },
        })
      }
    >
      <DetailsFields
        draft={draft}
        onChange={(change) => setDraft((current) => ({ ...current, ...change }))}
      />
      <NfcBinding
        uid={tagChange === undefined ? (base.nfc_uid ?? null) : tagChange}
        pending={base.pending_nfc_uid}
        onChange={setTagChange}
        discarded={tagChange === null}
      />
      <SpecificationFields
        draft={draft.specs}
        onChange={(specs) => setDraft((current) => ({ ...current, specs }))}
      />
    </SpoolForm>
  );
}
