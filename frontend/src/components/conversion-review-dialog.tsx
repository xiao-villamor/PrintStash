"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { TabBar } from "@/components/ui/tabs";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  SLICER_NAMES,
  type ConversionProperty,
  type ConversionReview,
  type SettingValue,
} from "@/lib/project-conversion";

type Status = ConversionProperty["status"];
type View = "changes" | "unchecked" | "kept";

/** Statuses each view lists, in reading order. */
const VIEW_STATUSES = {
  changes: ["lost", "refused", "translated"],
  unchecked: ["unverified"],
  kept: ["preserved"],
} as const satisfies Record<View, readonly Status[]>;

function statusHeading(status: Status, target: string) {
  switch (status) {
    case "lost":
      return uiText("Not carried into {value1}", { value1: target });
    case "refused":
      return uiText("Refused");
    case "translated":
      return uiText("Changed for {value1}", { value1: target });
    case "unverified":
      return uiText("Copied without a check");
    case "preserved":
      return uiText("Kept as saved");
  }
}

function propertyNote(note: ConversionProperty["note"]) {
  switch (note) {
    case "preset_resolution":
      return uiText("The target slicer may resolve this preset name differently.");
    case "source_baseline":
      return uiText("This list compares settings with the source slicer’s presets.");
    case "fork_specific":
      return uiText("This file is specific to the source slicer.");
    case "target_drops_setting":
      return uiText("The tested target version discarded this setting.");
    case undefined:
      return null;
  }
}

/** Join per-extruder values and keep structured preset data readable. */
function formatValue(value: SettingValue): string {
  if (Array.isArray(value) && value.length > 0) return value.map(formatValue).join(", ");
  if (value === "") return uiText("(empty)");
  return value instanceof Object ? JSON.stringify(value) : String(value);
}

function PropertyRow({ property }: { property: ConversionProperty }) {
  const note = propertyNote(property.note);
  const isFile = property.scope === "member";
  return (
    <li className="grid items-baseline gap-x-4 gap-y-0.5 py-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="min-w-0">
        <code className="break-all text-sm">{property.key}</code>
        {isFile && <div className="text-xs text-muted-foreground">{uiText("Project file")}</div>}
      </div>
      <div className="min-w-0 text-sm">
        {property.source_value !== undefined && (
          <div className="break-all tabular-nums">
            {property.target_value !== undefined ? (
              <>
                <span className="text-muted-foreground">{formatValue(property.source_value)}</span>
                <span aria-hidden className="px-1.5 text-muted-foreground">
                  →
                </span>
                <span className="sr-only">{uiText("becomes")}</span>
                <span>{formatValue(property.target_value)}</span>
              </>
            ) : (
              <span className="text-muted-foreground">{formatValue(property.source_value)}</span>
            )}
          </div>
        )}
        {note && <div className="text-muted-foreground">{note}</div>}
        {isFile && property.status === "translated" && (
          <div className="text-muted-foreground">
            {uiText("Rewritten with the changed settings above.")}
          </div>
        )}
      </div>
    </li>
  );
}

function StatusSection({
  status,
  properties,
  target,
}: {
  status: Status;
  properties: ConversionProperty[];
  target: string;
}) {
  const headingId = `conversion-${status}`;
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="text-sm font-semibold">
        {statusHeading(status, target)}{" "}
        <span className="font-normal text-muted-foreground tabular-nums">{properties.length}</span>
      </h3>
      <ul className="divide-y divide-border">
        {properties.map((property, occurrence) => (
          <PropertyRow key={occurrence} property={property} />
        ))}
      </ul>
    </section>
  );
}

/**
 * Hundreds of settings are copied without a check. Listing them as rows buries
 * the report, so they are a searchable compact list of names.
 */
function UncheckedSettings({
  properties,
  target,
}: {
  properties: ConversionProperty[];
  target: string;
}) {
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const shown = needle
    ? properties.filter((property) => property.key.toLowerCase().includes(needle))
    : properties;
  // A note or a saved value needs a full row; the rest read as a list of names.
  const detailed = (property: ConversionProperty) =>
    property.note !== undefined || property.source_value !== undefined;
  const noted = shown.filter(detailed);
  const plain = shown.filter((property) => !detailed(property));
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">
        {uiText(
          "{value1} settings are copied as saved. PrintStash cannot confirm that {value2} reads each one the same way.",
          { value1: properties.length, value2: target },
        )}
      </p>
      <Input
        type="search"
        value={query}
        onChange={(event) => setQuery(event.currentTarget.value)}
        placeholder={uiText("Search settings")}
        aria-label={uiText("Search settings")}
      />
      {noted.length > 0 && (
        <ul className="divide-y divide-border">
          {noted.map((property, occurrence) => (
            <PropertyRow key={occurrence} property={property} />
          ))}
        </ul>
      )}
      {plain.length > 0 ? (
        <ul className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
          {plain.map((property, occurrence) => (
            <li key={occurrence} className="min-w-0 break-all font-mono text-sm">
              {property.key}
            </li>
          ))}
        </ul>
      ) : (
        noted.length === 0 && (
          <p className="text-sm text-muted-foreground">{uiText("No settings match")}</p>
        )
      )}
    </div>
  );
}

export function ConversionReviewDialog({
  review,
  actionLabel,
  onConfirm,
  onClose,
}: {
  review: ConversionReview;
  actionLabel: string;
  onConfirm: () => void;
  onClose: () => void;
}) {
  useUiLocale();
  const target = SLICER_NAMES[review.target];
  const [acknowledged, setAcknowledged] = useState(false);
  const groups = new Map<Status, ConversionProperty[]>();
  for (const property of review.report.properties) {
    const group = groups.get(property.status);
    if (group) group.push(property);
    else groups.set(property.status, [property]);
  }
  const count = (status: Status) => groups.get(status)?.length ?? 0;
  const viewCount = (view: View) =>
    VIEW_STATUSES[view].reduce((total, status) => total + count(status), 0);
  const views = (["changes", "unchecked", "kept"] as const).filter((view) => viewCount(view) > 0);
  const [view, setView] = useState<View | null>(views[0] ?? null);
  const requiresAcknowledgement = count("lost") > 0 || count("unverified") > 0;
  const viewLabel = (key: View) =>
    ({
      changes: uiText("Changes"),
      unchecked: uiText("Not checked"),
      kept: uiText("Kept"),
    })[key];

  return (
    <Modal
      open
      onClose={onClose}
      title={uiText("Conversion report")}
      description={uiText("Review what the converted project carries into {value1}.", {
        value1: target,
      })}
      className="max-w-2xl"
      bodyClassName="min-h-[min(60vh,36rem)] space-y-4"
      footer={
        <div className="flex w-full flex-col gap-3">
          {requiresAcknowledgement && (
            <label className="flex items-start gap-2 text-sm">
              <Checkbox
                checked={acknowledged}
                onChange={setAcknowledged}
                ariaLabel={uiText(
                  "I understand some settings or project data may change in the target slicer.",
                )}
              />
              <span className="pt-0.5">
                {uiText(
                  "I understand some settings or project data may change in the target slicer.",
                )}
              </span>
            </label>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={onClose}>
              {uiText("Cancel")}
            </Button>
            <Button disabled={requiresAcknowledgement && !acknowledged} onClick={onConfirm}>
              {actionLabel}
            </Button>
          </div>
        </div>
      }
    >
      {views.length > 0 && view && (
        <>
          <TabBar
            variant="framed"
            tabs={views.map((key) => ({
              key,
              label: (
                <>
                  {viewLabel(key)}
                  <span className="tabular-nums text-muted-foreground">{viewCount(key)}</span>
                </>
              ),
            }))}
            active={view}
            onChange={setView}
            className="w-fit"
          />
          {views.map((key) => (
            <div
              key={key}
              hidden={view !== key}
              role="tabpanel"
              aria-label={viewLabel(key)}
              className="space-y-4"
            >
              {key === "unchecked" ? (
                <UncheckedSettings properties={groups.get("unverified") ?? []} target={target} />
              ) : (
                VIEW_STATUSES[key]
                  .filter((status) => count(status) > 0)
                  .map((status) => (
                    <StatusSection
                      key={status}
                      status={status}
                      properties={groups.get(status) ?? []}
                      target={target}
                    />
                  ))
              )}
            </div>
          ))}
        </>
      )}
    </Modal>
  );
}
