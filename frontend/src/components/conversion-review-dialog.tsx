"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import {
  SLICER_NAMES,
  type ConversionProperty,
  type ConversionReview,
} from "@/lib/project-conversion";

function statusLabel(status: ConversionProperty["status"]) {
  switch (status) {
    case "preserved":
      return uiText("Preserved");
    case "translated":
      return uiText("Translated");
    case "lost":
      return uiText("Lost");
    case "refused":
      return uiText("Refused");
    case "unverified":
      return uiText("Unverified");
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
  }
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
  const [acknowledged, setAcknowledged] = useState(false);
  const groups = new Map<ConversionProperty["status"], ConversionProperty[]>();
  for (const property of review.report.properties) {
    const group = groups.get(property.status);
    if (group) group.push(property);
    else groups.set(property.status, [property]);
  }
  const requiresAcknowledgement = groups.has("lost") || groups.has("unverified");

  return (
    <Modal
      open
      onClose={onClose}
      title={uiText("Conversion report")}
      description={uiText("Review what the converted project carries into {value1}.", {
        value1: SLICER_NAMES[review.target],
      })}
      className="max-w-2xl"
      bodyClassName="space-y-3"
      footer={
        <div className="flex w-full flex-col gap-3">
          {requiresAcknowledgement && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={acknowledged}
                onChange={(event) => setAcknowledged(event.currentTarget.checked)}
              />
              {uiText(
                "I understand some settings or project data may change in the target slicer.",
              )}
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
      {(["lost", "unverified", "refused", "translated", "preserved"] as const).map((status) => {
        const properties = groups.get(status);
        if (!properties?.length) return null;
        return (
          <details key={status} className="rounded border border-border p-3">
            <summary className="cursor-pointer text-sm font-medium">
              {statusLabel(status)} ({properties.length})
            </summary>
            <ul className="mt-2 space-y-2 text-sm">
              {properties.map((property, index) => (
                <li key={index} className="break-all">
                  <code>{property.key}</code>
                  {property.note && (
                    <div className="text-muted-foreground">{propertyNote(property.note)}</div>
                  )}
                  {property.source_value !== undefined && (
                    <div className="text-muted-foreground">
                      {JSON.stringify(property.source_value)}
                      {property.target_value !== undefined &&
                        ` → ${JSON.stringify(property.target_value)}`}
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </details>
        );
      })}
    </Modal>
  );
}
