import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ReadFailure } from "@/components/read-failure";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { SliceProfile, SliceCatalog, SlicingEngine, ProjectSource } from "@/types/slicing";
import type { PlateBook } from "./plate-book";
import { noticeText } from "./notices";
import { catalogFailure, catalogOptions, type CatalogFailure } from "./queries";
import { installedEngine } from "./engine-preference";
import { EnginePicker, EngineRefreshFailure } from "./engine-picker";
import { chooseImportProfile, prepareProject } from "./project";
import type { LoadedProject } from "./sources";
import type { SliceText } from "./text";

export interface AcceptedProject {
  engine: SlicingEngine;
  book: PlateBook;
  profile: SliceProfile;
  project: ProjectSource;
}

interface Props {
  discoveryFailure: CatalogFailure | null;
  initialProfile?: SliceProfile;
  text: SliceText;
  data: LoadedProject;
  engines: SlicingEngine[];
  engine: SlicingEngine;
  onAccept: (value: AcceptedProject) => void;
  back: () => void;
}

function ProjectContents({ data: { manifest }, text }: Pick<Props, "data" | "text">) {
  return (
    <ul className="max-h-44 divide-y overflow-y-auto">
      {manifest.plates.map((plate) => (
        <li key={plate.number} className="flex items-start justify-between gap-5 py-2">
          <span className="max-w-40 truncate font-medium">
            {plate.name ?? text("plateNumber", { number: plate.number })}
          </span>
          <div className="min-w-0 flex-1 text-right">
            {plate.objects.map(({ source }, index) => {
              const part = manifest.parts[source];
              return (
                <div key={index} className="flex justify-end gap-3">
                  <span className="truncate">{part.name}</span>
                  <span className="shrink-0 text-muted-foreground tabular-nums">
                    {text("dimensions", {
                      x: formatNumber(part.width),
                      y: formatNumber(part.depth),
                      z: formatNumber(part.height),
                    })}
                  </span>
                </div>
              );
            })}
          </div>
        </li>
      ))}
    </ul>
  );
}

function profileOptions(catalog: SliceCatalog, text: SliceText) {
  const labels = catalog.profiles.map((profile) =>
    [
      profile.machine_model,
      text("millimeters", { value: formatNumber(profile.nozzle_mm) }),
      profile.material,
      profile.process,
    ].join(" · "),
  );
  const counts = new Map<string, number>();
  for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1);
  return catalog.profiles.map(({ id }, index) => {
    const label = labels[index];
    return (
      <option key={id} value={id}>
        {counts.get(label) === 1 ? label : [label, id].join(" · ")}
      </option>
    );
  });
}

function ReviewSettings({
  text,
  data,
  engine,
  initialProfile,
  catalog,
  onAccept,
  back,
  blocked,
}: Omit<Props, "engines" | "discoveryFailure"> & { catalog: SliceCatalog; blocked: boolean }) {
  const { manifest } = data;
  const [picked, setPicked] = useState(
    () => initialProfile ?? chooseImportProfile(manifest, catalog.profiles),
  );
  const profile = catalog.profiles.find(
    (row) => row.id === picked.id && row.sha256 === picked.sha256,
  );
  const prepared = useMemo(
    () => (profile ? prepareProject(data, profile, catalog, engine, "project") : null),
    [data, profile, catalog, engine],
  );
  const [assigned, setAssigned] = useState(false);
  const unknown = manifest.filaments.filter((slot) => slot.material === null);
  const assignment =
    profile && !prepared?.incompatible && unknown.length
      ? text("reviewAssignMaterial", {
          filament: profile.filament,
          material: profile.material,
          slots: unknown.map(({ slot }) => slot).join(", "),
        })
      : null;
  const canOpen = !blocked && prepared && !prepared.incompatible && (!unknown.length || assigned);
  const isStep = manifest.format === "step";
  function open(geometry = false) {
    if (blocked || !profile || !prepared || (!geometry && !canOpen)) return;
    const { book } = geometry
      ? prepareProject(data, profile, catalog, engine, "geometry")
      : prepared;
    onAccept({
      engine,
      book,
      profile,
      project: { ...data.project, acknowledged: true },
    });
  }
  return (
    <>
      <label className="field-label block space-y-1">
        <span className="text-xs font-medium text-muted-foreground">{text("profile")}</span>
        <select
          aria-label={text("profile")}
          className={cn(inputClasses, "h-9 w-full truncate")}
          value={profile?.id ?? ""}
          onChange={(event) => {
            const next = catalog.profiles.find((row) => row.id === event.currentTarget.value);
            if (next) {
              setPicked(next);
              setAssigned(false);
            }
          }}
        >
          {!profile && (
            <option value="" disabled>
              {uiText("Unavailable")}
            </option>
          )}
          {profileOptions(catalog, text)}
        </select>
      </label>
      {manifest.filaments.length > 0 && (
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {manifest.filaments.map((slot) => (
            <span key={slot.slot} className="inline-flex items-center gap-1.5">
              {slot.color && (
                <span
                  className="size-3 rounded-sm border"
                  style={{ backgroundColor: slot.color }}
                />
              )}
              {slot.slot} · {slot.name ?? slot.material ?? text("filament")}
            </span>
          ))}
        </div>
      )}
      {assignment && (
        <label className="flex items-center gap-2 text-sm">
          <Checkbox
            className="shrink-0"
            checked={assigned}
            onChange={setAssigned}
            ariaLabel={assignment}
          />
          <span className="text-pretty">{assignment}</span>
        </label>
      )}
      {prepared && prepared.notices.length > 0 && (
        <ul className="list-disc space-y-1 ps-4 text-sm text-muted-foreground">
          {prepared.notices.map((item) => (
            <li key={item}>{noticeText(text, item)}</li>
          ))}
        </ul>
      )}
      {prepared?.incompatible && (
        <p role="alert" className="text-sm font-medium">
          {text("reviewIncompatible")}
        </p>
      )}
      {!profile && <p role="alert">{text("engineMissing")}</p>}
      <div className="flex flex-wrap justify-end gap-2 pt-1">
        <Button size="sm" variant="ghost" onClick={back}>
          {uiText("Cancel")}
        </Button>
        {!isStep && prepared && (
          <Button size="sm" variant="outline" disabled={blocked} onClick={() => open(true)}>
            {text("openGeometry")}
          </Button>
        )}
        {prepared && !prepared.incompatible && (
          <Button size="sm" disabled={!canOpen} onClick={() => open()}>
            {text("openProject")}
          </Button>
        )}
      </div>
    </>
  );
}

export function ProjectReview(props: Props) {
  const { text, data, engines, engine: initial, back, initialProfile } = props;
  const [selected, setSelected] = useState(initial);
  const current = installedEngine(engines, selected);
  const catalog = useQuery({ ...catalogOptions(current?.id ?? null), retryOnMount: false });
  const ready = current && catalog.data?.profiles.length ? catalog.data : null;
  const failure = props.discoveryFailure ?? catalogFailure(catalog);
  return (
    <Modal
      open
      onClose={back}
      title={text(data.manifest.format === "step" ? "reviewStep" : "review3mf")}
      description={text("projectSafe")}
      className="max-w-xl"
    >
      <div className="space-y-4 text-sm">
        <ProjectContents data={data} text={text} />
        <EnginePicker text={text} current={current} engines={engines} onSelect={setSelected} />
        {failure &&
          (ready ? (
            <EngineRefreshFailure text={text} failure={failure} />
          ) : (
            <ReadFailure title={text("unavailable")} {...failure} />
          ))}
        {current && ready ? (
          <ReviewSettings
            {...props}
            key={current.id}
            engine={current}
            initialProfile={current.id === initial.id ? initialProfile : undefined}
            catalog={ready}
            blocked={Boolean(failure)}
          />
        ) : (
          <>
            {failure ? null : current && catalog.isPending ? (
              <p role="status">{uiText("Loading…")}</p>
            ) : (
              <p role="alert">{text("engineMissing")}</p>
            )}
            <div className="flex justify-end">
              <Button size="sm" variant="ghost" onClick={back}>
                {uiText("Cancel")}
              </Button>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
