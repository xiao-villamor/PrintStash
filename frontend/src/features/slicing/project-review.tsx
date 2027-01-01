import { useState } from "react";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { SliceProfile, SliceCatalog, SlicingEngine, ProjectSource } from "@/types/slicing";
import type { PlateBook } from "./plate-book";
import { noticeText } from "./notices";
import { chooseImportProfile, prepareProject } from "./project";
import type { LoadedProject } from "./sources";
import type { SliceText } from "./text";

export interface AcceptedProject {
  book: PlateBook;
  profile: SliceProfile;
  defaults: SliceProfile["defaults"];
  project: ProjectSource;
}

interface Props {
  initialProfile?: SliceProfile;
  text: SliceText;
  data: LoadedProject;
  catalog: SliceCatalog;
  engine: SlicingEngine;
  onAccept: (value: AcceptedProject) => void;
  back: () => void;
}

export function ProjectReview({
  text,
  data,
  catalog,
  engine,
  onAccept,
  back,
  initialProfile,
}: Props) {
  const { manifest } = data;
  const [picked, setPicked] = useState<string | null>(initialProfile?.id ?? null);
  const profile =
    catalog.profiles.find((row) => row.id === picked) ??
    chooseImportProfile(manifest, catalog.profiles);
  const prepared = prepareProject(data, profile, catalog, engine, "project");
  const isStep = manifest.format === "step";
  function open(geometry = false) {
    const { book } = geometry
      ? prepareProject(data, profile, catalog, engine, "geometry")
      : prepared;
    onAccept({
      book,
      profile,
      defaults: profile.defaults,
      project: { ...data.project, acknowledged: true },
    });
  }
  return (
    <Modal
      open
      onClose={back}
      title={text(isStep ? "reviewStep" : "review3mf")}
      description={text("projectSafe")}
      className="max-w-xl"
    >
      <div className="space-y-4 text-sm">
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
        <label className="block space-y-1">
          <span className="text-xs font-medium text-muted-foreground">{text("profile")}</span>
          <select
            className={cn(inputClasses, "h-9 w-full truncate")}
            value={profile.id}
            onChange={(event) => setPicked(event.target.value)}
          >
            {catalog.profiles.map((row) => (
              <option key={row.id} value={row.id}>
                {row.machine_model} · {row.nozzle_mm} mm · {row.material} · {row.process}
              </option>
            ))}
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
        {prepared.notices.length > 0 && (
          <ul className="list-disc space-y-1 ps-4 text-sm text-muted-foreground">
            {prepared.notices.map((item) => (
              <li key={item}>{noticeText(text, item)}</li>
            ))}
          </ul>
        )}
        {prepared.incompatible && (
          <p role="alert" className="text-sm font-medium">
            {text("reviewIncompatible")}
          </p>
        )}
        <div className="flex flex-wrap justify-end gap-2 pt-1">
          <Button size="sm" variant="ghost" onClick={back}>
            {uiText("Cancel")}
          </Button>
          {!isStep && (
            <Button
              size="sm"
              variant={prepared.incompatible ? "default" : "outline"}
              onClick={() => open(true)}
            >
              {text("openGeometry")}
            </Button>
          )}
          {!prepared.incompatible && (
            <Button size="sm" onClick={() => open()}>
              {text("openProject")}
            </Button>
          )}
        </div>
      </div>
    </Modal>
  );
}
