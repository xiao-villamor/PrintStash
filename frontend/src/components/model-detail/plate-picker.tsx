"use client";

import { useId, useLayoutEffect, useRef } from "react";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { Check, Layers, LayoutGrid } from "lucide-react";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { Localized } from "@/components/ui/localized";
import { Button } from "@/components/ui/button";
import { LibraryPreviewPlaceholder } from "@/components/library-card-placeholder";
import type { PlatePlacementIssue } from "@/types";
import "./plate-picker.css";

/**
 * Choose which plate of a multi-plate 3MF the viewer shows, or all of them.
 * ``selected`` is the shown plate's number; ``null`` shows the whole build.
 */
export interface PlateChoice {
  number: number;
  name: string | null;
  object_count: number | null;
  image_url: string | null;
}

export function PlatePicker({
  plates,
  selected,
  onSelect,
  allowAll = true,
  groupLabel,
  notice,
}: {
  plates: PlateChoice[];
  selected: number | null;
  onSelect: (plate: number | null) => void;
  allowAll?: boolean;
  groupLabel?: string;
  notice?: string;
}) {
  useUiLocale();
  const choices = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const list = choices.current;
    const active = list?.querySelector('[aria-pressed="true"]');
    if (!list || !active) return;
    const viewport = list.getBoundingClientRect();
    const button = active.getBoundingClientRect();
    if (button.top < viewport.top) list.scrollTop += button.top - viewport.top;
    if (button.bottom > viewport.bottom) list.scrollTop += button.bottom - viewport.bottom;
  }, [selected, plates.length]);
  return (
    <Localized>
      <div role="group" aria-label={groupLabel ?? uiText("Plates")} className="model-plate-picker">
        <div className="model-plate-heading">
          <span>
            {uiText("Plates")} <span className="model-plate-count">{plates.length}</span>
          </span>
          {allowAll && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-pressed={selected === null}
              onClick={() => onSelect(null)}
              className="model-plate-all"
            >
              <LayoutGrid className="h-4 w-4" aria-hidden />
              {uiText("All plates")}
              <Check className="model-plate-check h-4 w-4" aria-hidden />
            </Button>
          )}
        </div>
        {notice && <p className="mb-2 text-xs text-muted-foreground">{notice}</p>}
        <div ref={choices} className="model-plate-options">
          {plates.map((plate) => (
            <Button
              key={plate.number}
              type="button"
              variant="outline"
              aria-pressed={selected === plate.number}
              disabled={plate.object_count === 0}
              onClick={() => onSelect(plate.number)}
              title={
                plate.name ??
                uiText("Plate {value1}", { value1: String(plate.number).padStart(2, "0") })
              }
              className="model-plate-choice"
            >
              <PlateSummary plate={plate} />
              <Check className="model-plate-check h-4 w-4 shrink-0" aria-hidden />
            </Button>
          ))}
        </div>
      </div>
    </Localized>
  );
}

function PlateSummary({ plate }: { plate: PlateChoice }) {
  return (
    <>
      <ProtectedThumbnail
        path={plate.image_url}
        alt=""
        fade
        className="model-plate-thumbnail"
        imageClassName="h-full w-full object-contain"
        loadingPlaceholder={<LibraryPreviewPlaceholder />}
        placeholder={<Layers className="h-5 w-5 text-muted-foreground" aria-hidden />}
      />
      <span className="model-plate-copy">
        <span className="model-plate-meta">
          <span>{uiText("Plate {value1}", { value1: String(plate.number).padStart(2, "0") })}</span>
          {plate.object_count !== null && plate.object_count > 0 && (
            <span>{uiText("Objects: {value1}", { value1: String(plate.object_count) })}</span>
          )}
        </span>
        {plate.name && <span className="model-plate-name">{plate.name}</span>}
      </span>
    </>
  );
}

function placementIssueMessage(issue: PlatePlacementIssue): string {
  switch (issue) {
    case "plate_layout_mismatch":
      return uiText(
        "PrintStash couldn't confirm which objects belong to each plate, so it can't show one plate at a time in 3D. Check the arrangement in your slicer, then upload a corrected copy.",
      );
    case "plate_bed_unknown":
      return uiText(
        "This project has no readable bed size, so PrintStash can't show one plate at a time in 3D. Save it again from your slicer with a printer selected, then upload the new copy.",
      );
  }
}

/** The plates a slicer saved, when the build does not confirm what is on them. */
export function UnplacedPlates({
  plates,
  issue,
}: {
  plates: PlateChoice[];
  issue: PlatePlacementIssue;
}) {
  useUiLocale();
  const heading = useId();
  return (
    <Localized>
      <section aria-labelledby={heading} className="model-plate-picker">
        <div className="model-plate-heading">
          <h2 id={heading}>
            {uiText("Slicer previews, not verified")}{" "}
            <span className="model-plate-count">{plates.length}</span>
          </h2>
        </div>
        <p className="mb-3 max-w-prose text-sm text-muted-foreground">
          {placementIssueMessage(issue)}
        </p>
        <ul className="model-plate-options" data-previews-only>
          {plates.map((plate) => (
            <li key={plate.number} className="model-plate-preview">
              <PlateSummary plate={plate} />
            </li>
          ))}
        </ul>
      </section>
    </Localized>
  );
}
