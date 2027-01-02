import { Palette, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { readColorToken } from "@/lib/theme-tokens";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { FilamentSlot, SliceCatalog, SliceProfile } from "@/types/slicing";
import { maxFilaments } from "./part-options";
import { paletteSlot } from "./part-policy";
import type { PlateBook } from "./plate-book";
import { paletteFits, type BookEdit } from "./plate-edits";
import { SlotSupply } from "./slot-supply";
import type { SliceText } from "./text";
import type { PartTools } from "./use-part-tools";

interface PickerProps {
  text: SliceText;
  slots: FilamentSlot[];
  value: number;
  onChange: (value: number) => void;
  disabled?: boolean;
}

export function SlotPicker({ text, slots, value, onChange, disabled }: PickerProps) {
  return (
    <div role="group" aria-label={text("partFilaments")} className="flex flex-wrap gap-1">
      {slots.map(({ color }, i) => (
        <Button
          key={i}
          size="sm"
          variant="ghost"
          className={cn(
            "gap-1.5 px-2 tabular-nums",
            value === i + 1 && "bg-accent text-accent-foreground",
          )}
          aria-label={text("partUseSlot", { number: i + 1 })}
          aria-pressed={i + 1 === value}
          title={text("partUseSlot", { number: i + 1 }) + " · " + color}
          disabled={disabled && i > 0}
          onClick={() => {
            if (value !== i + 1) onChange(i + 1);
          }}
        >
          <span
            aria-hidden
            className="size-4 rounded-sm border border-outline"
            style={{ backgroundColor: color }}
          />
          {i + 1}
        </Button>
      ))}
    </div>
  );
}

interface Props {
  tools: PartTools;
  text: SliceText;
  profile: SliceProfile;
  catalog: SliceCatalog;
  printerId: number | null;
  book: PlateBook;
  edit: (action: BookEdit) => void;
}

function SlotRow({
  text,
  tools,
  profile,
  catalog,
  printerId,
  slot,
  number,
  change,
}: Pick<Props, "text" | "tools" | "profile" | "catalog" | "printerId"> & {
  slot: FilamentSlot;
  number: number;
  change: (slot: FilamentSlot) => void;
}) {
  const { choices, multicolor } = tools;
  const valid = choices.some((p) => p.id === slot.profile_id && p.sha256 === slot.profile_sha256);
  return (
    <div className="grid min-w-0 grid-cols-[7.5rem_minmax(0,1fr)] items-start gap-x-3 gap-y-1.5 py-2">
      <label className="flex h-8 items-center gap-1.5 rounded-md border border-field-edge bg-field-surface px-2">
        <span className="text-xs tabular-nums">{number}</span>
        <input
          type="color"
          aria-label={text("partSlotColor", { number })}
          value={slot.color}
          className="size-5 shrink-0"
          disabled={!multicolor}
          onChange={(event) => change({ ...slot, color: event.currentTarget.value.toUpperCase() })}
        />
        <span className="font-mono text-xs">{slot.color}</span>
      </label>
      {number === 1 ? (
        <span className="truncate py-1.5" title={profile.filament}>
          {profile.filament}
        </span>
      ) : (
        <div className="grid min-w-0 gap-1.5">
          <select
            aria-label={text("partSlotProfile", { number })}
            value={valid ? slot.profile_id : ""}
            aria-invalid={!valid}
            disabled={!multicolor}
            className={cn(inputClasses, "h-8 truncate px-2 py-1")}
            onChange={(event) => {
              const next = choices.find((p) => p.id === event.currentTarget.value);
              if (next) change(paletteSlot(next, slot.color));
            }}
          >
            {!valid && (
              <option disabled value="">
                {uiText("Unavailable")}
              </option>
            )}
            {choices.map((p) => (
              <option key={p.id} value={p.id}>
                {choices.some((o) => o.id !== p.id && o.filament === p.filament)
                  ? p.filament + " · " + p.id
                  : p.filament}
              </option>
            ))}
          </select>
          <SlotSupply
            slot={slot}
            catalog={catalog}
            printerId={printerId}
            text={text}
            onChange={change}
          />
        </div>
      )}
    </div>
  );
}

const swatches = [
  "--scene-build-object",
  "--scene-build-x",
  "--scene-build-y",
  "--chart-2",
] as const;

export function PaletteButton({ tools, text }: Pick<Props, "tools" | "text">) {
  const count = tools.slots.length;
  const label = count > 0 ? text("manageSlots", { count }) : text("manageFilaments");
  return (
    <Button
      size="sm"
      variant="outline"
      aria-label={label}
      title={label}
      className="shrink-0 gap-1 px-2"
      onClick={() => tools.setTab("partFilaments")}
    >
      {count ? (
        <span aria-hidden className="flex -space-x-1">
          {tools.slots.map(({ color }, i) => (
            <span
              key={i}
              style={{ backgroundColor: color }}
              className="size-3.5 rounded-full border border-outline"
            />
          ))}
        </span>
      ) : (
        <Palette className="size-4" aria-hidden />
      )}
    </Button>
  );
}

export function FilamentPalette(props: Props & { projectOnly?: boolean }) {
  const { tools, text, book, edit, profile } = props;
  const {
    slots,
    multicolor,
    piece: { pose },
  } = tools;
  const shown = slots.length ? slots : [paletteSlot(profile, readColorToken(swatches[0]))];
  const change = (filaments: FilamentSlot[]) => edit({ kind: "palette", filaments });
  const canRemove = paletteFits(book, shown.length - 1);
  const canReset = paletteFits(book, 0);
  return (
    <div className="space-y-3">
      {!props.projectOnly && shown.length > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-1">
          <span className="text-muted-foreground">{text("partObjectFilament")}</span>
          <SlotPicker
            text={text}
            slots={shown}
            value={pose.filament ?? 1}
            disabled={!multicolor}
            onChange={(filament) => edit({ kind: "object", changes: { filament } })}
          />
        </div>
      )}
      <div className="divide-y">
        {shown.map((slot, i) => (
          <SlotRow
            key={i}
            {...props}
            slot={slot}
            number={i + 1}
            change={(next) => change(shown.map((value, j) => (j === i ? next : value)))}
          />
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {multicolor && (
          <Button
            variant="outline"
            size="sm"
            disabled={shown.length >= maxFilaments}
            onClick={() =>
              change([...shown, paletteSlot(profile, readColorToken(swatches[shown.length]))])
            }
          >
            <Plus className="size-4" />
            {text("partAddFilament")}
          </Button>
        )}
        {shown.length > 1 && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={text("partRemoveFilament", { number: shown.length })}
            title={text("partRemoveFilament", { number: shown.length })}
            disabled={!canRemove}
            onClick={() => change(shown.slice(0, -1))}
          >
            <Trash2 className="size-4" />
          </Button>
        )}
        {slots.length > 0 && (
          <Button
            className="ms-auto"
            size="sm"
            variant="ghost"
            disabled={!canReset}
            onClick={() => change([])}
          >
            {text("partResetPalette")}
          </Button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        {text(!canRemove ? "partSlotUsed" : "partPaletteScope")}
      </p>
    </div>
  );
}
