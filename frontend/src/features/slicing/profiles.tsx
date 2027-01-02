import type { ReactNode } from "react";
import { Printer } from "lucide-react";
import { engineDisplayLabel } from "./engine-preference";
import {
  InspectorSection,
  PropertyList,
  PropertyRow,
} from "@/components/model-detail/inspector-section";
import { inputClasses } from "@/components/ui/input";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { SliceCatalog, SliceProfile, SliceTarget, SlicingEngine } from "@/types/slicing";
import { materialOptions, preferredProfile, printerChoices } from "./materials";
import type { SliceText } from "./text";

interface Props {
  text: SliceText;
  catalog: SliceCatalog;
  engines: SlicingEngine[];
  engine: SlicingEngine;
  profile: SliceProfile;
  target: SliceTarget;
  spoolId: number | null;
  imported: string | null;
  restore: ReactNode;
  palette?: ReactNode;
  onEngine: (id: string) => void;
  onProfile: (profile: SliceProfile) => void;
  onTarget: (target: SliceTarget) => void;
}

const selectClass = cn(inputClasses, "h-8 truncate px-2 py-1");

function processOptions(profiles: SliceProfile[]) {
  const counts = new Map<string, number>();
  for (const { process } of profiles) counts.set(process, (counts.get(process) ?? 0) + 1);
  return new Map(
    profiles.map(({ id, process }) => [
      id,
      counts.get(process) === 1 ? process : `${process} · ${id}`,
    ]),
  );
}

function Options({
  label,
  value,
  options,
  change,
  compact = false,
}: {
  label: string;
  value: string | null;
  options: Map<string, string>;
  change: (value: string) => void;
  compact?: boolean;
}) {
  return (
    <select
      aria-label={label}
      value={value ?? "unavailable"}
      title={value === null ? uiText("Unavailable") : options.get(value)}
      className={cn(selectClass, compact ? "w-22 shrink-0" : "min-w-0")}
      onChange={(event) => change(event.target.value)}
    >
      {value === null && (
        <option value="unavailable" disabled>
          {uiText("Unavailable")}
        </option>
      )}
      {Array.from(options, ([id, caption]) => (
        <option key={id} value={id}>
          {caption}
        </option>
      ))}
    </select>
  );
}

function NozzleRow({
  text,
  profile,
  models,
  onChange,
}: Pick<Props, "text" | "profile"> & {
  models: SliceProfile[];
  onChange: (size: string) => void;
}) {
  const { width, depth, height } = profile.bed;
  return (
    <PropertyRow label={text("nozzle")}>
      <Options
        compact
        label={text("nozzle")}
        value={String(profile.nozzle_mm)}
        options={
          new Map(
            models.map((item) => [
              String(item.nozzle_mm),
              text("millimeters", { value: formatNumber(item.nozzle_mm) }),
            ]),
          )
        }
        change={onChange}
      />
      <span className="ms-auto text-xs text-muted-foreground tabular-nums" title={text("bed")}>
        <span className="sr-only">{text("bed")} </span>
        {text("dimensions", {
          x: formatNumber(width),
          y: formatNumber(depth),
          z: formatNumber(height),
        })}
      </span>
    </PropertyRow>
  );
}

function MaterialAssignment({
  text,
  profile,
  target,
  options,
  onTarget,
}: Pick<Props, "text" | "profile" | "target" | "onTarget"> & {
  options: ReturnType<typeof materialOptions>;
}) {
  const { printer, feeds, materials } = options;
  return (
    <>
      {printer && (
        <PropertyRow label={text("loaded")}>
          {feeds.length ? (
            <Options
              label={text("loaded")}
              value={options.staleFeed ? null : (target.feed_id ?? "")}
              options={
                new Map([
                  ["", text("manual")],
                  ...feeds.map(
                    (item) =>
                      [item.id, `${item.label} · ${item.spool_name ?? item.material}`] as const,
                  ),
                ])
              }
              change={(id) =>
                onTarget({ ...target, feed_id: id || null, filament_profile_id: null })
              }
            />
          ) : (
            <p className="text-xs text-muted-foreground">
              {text("noFeeds", { material: profile.material })}
            </p>
          )}
        </PropertyRow>
      )}
      {target.feed_id === null && (materials.length > 0 || target.filament_profile_id !== null) && (
        <PropertyRow label={text("inventory")}>
          <Options
            label={text("inventory")}
            value={String(target.filament_profile_id ?? "")}
            options={
              new Map([
                ["", text("presetOnly")],
                ...materials.map((item) => [String(item.id), item.name] as const),
              ])
            }
            change={(id) => onTarget({ ...target, filament_profile_id: id ? Number(id) : null })}
          />
        </PropertyRow>
      )}
    </>
  );
}

export function Profiles({
  text,
  catalog,
  engines,
  engine,
  profile,
  target,
  spoolId,
  imported,
  restore,
  palette,
  onEngine,
  onProfile,
  onTarget,
}: Props) {
  const { saved, generic } = printerChoices(catalog);
  const options = materialOptions(catalog, profile, target, spoolId);
  const selected =
    target.printer_id === null
      ? generic.find((group) => group.name === profile.machine_model)
      : saved.find((group) => group.printerId === options.printer?.id);
  const models = selected?.profiles ?? [profile];
  const nozzles = models.filter((item) => item.nozzle_mm === profile.nozzle_mm);
  const filaments = nozzles.filter((item) => item.filament === profile.filament);
  const online = engines.some((item) => item.id === engine.id);
  const switchable = engines.length > (online ? 1 : 0);
  const engineName = (item: SlicingEngine) =>
    item.label && item.execution
      ? `${engineDisplayLabel(engines, item)} · ${text(item.execution)}`
      : `${engineDisplayLabel(engines, item)} ${item.version}`;

  function choosePrinter(value: string) {
    const choice = [...saved, ...generic].find((item) => item.value === value);
    if (!choice || choice === selected) return;
    const next = preferredProfile(choice.profiles, profile);
    if (!next) return;
    const assignment = materialOptions(catalog, next, {
      printer_id: choice.printerId,
      feed_id: null,
      filament_profile_id: target.filament_profile_id,
    });
    if (next.id !== profile.id) onProfile(next);
    onTarget(assignment.selected);
  }

  function select(rows: SliceProfile[], match: (item: SliceProfile) => boolean) {
    const next = preferredProfile(rows.filter(match), profile);
    if (next && next.id !== profile.id) onProfile(next);
  }

  return (
    <InspectorSection
      title={text("profile")}
      actions={
        !switchable ? (
          <span className="text-xs text-muted-foreground">{engineName(engine)}</span>
        ) : undefined
      }
    >
      <div className="[&>dl]:divide-y-0 [&>dl>div]:px-1 [&>dl>div]:py-1">
        <PropertyList>
          {switchable && (
            <PropertyRow label={text("engine")}>
              <Options
                label={text("engine")}
                value={online ? engine.id : null}
                options={new Map(engines.map((item) => [item.id, engineName(item)]))}
                change={onEngine}
              />
            </PropertyRow>
          )}
          <PropertyRow label={text("machine")} icon={<Printer />}>
            <select
              aria-label={text("machine")}
              title={selected?.name}
              className={selectClass}
              value={selected?.value ?? ""}
              onChange={(event) => choosePrinter(event.currentTarget.value)}
            >
              {!selected && (
                <option value="" disabled>
                  {text("unavailablePrinter")}
                </option>
              )}
              {saved.length > 0 && (
                <optgroup label={text("savedPrinters")}>
                  {saved.map(({ value, name }) => (
                    <option key={value} value={value}>
                      {name}
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label={text("printerProfiles")}>
                {generic.map(({ value, name }) => (
                  <option key={value} value={value}>
                    {name}
                  </option>
                ))}
              </optgroup>
            </select>
          </PropertyRow>
          <NozzleRow
            text={text}
            profile={profile}
            models={models}
            onChange={(size) => select(models, (item) => item.nozzle_mm === Number(size))}
          />
          <PropertyRow label={text("filament")}>
            <div className="flex w-full min-w-0 items-center gap-1.5">
              <Options
                label={text("filament")}
                value={profile.filament}
                options={new Map(nozzles.map((item) => [item.filament, item.filament]))}
                change={(name) => select(nozzles, (item) => item.filament === name)}
              />
              {palette}
            </div>
          </PropertyRow>
          <MaterialAssignment
            text={text}
            profile={profile}
            target={target}
            options={options}
            onTarget={onTarget}
          />
          <PropertyRow label={text("process")}>
            <Options
              label={text("process")}
              value={profile.id}
              options={processOptions(filaments)}
              change={(id) => select(filaments, (item) => item.id === id)}
            />
          </PropertyRow>
        </PropertyList>
        <div className="mt-1 flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1 px-1 text-xs text-muted-foreground">
          <p className="truncate" title={imported ?? undefined}>
            {imported
              ? text("capturedSource", { name: imported })
              : text("presetOrigin", {
                  material: profile.material,
                  diameter: formatNumber(profile.filament_diameter_mm),
                })}
          </p>
          {restore}
        </div>
      </div>
    </InspectorSection>
  );
}
