"use client";

import { Archive, CircleCheck, CircleX, FlaskConical } from "lucide-react";
import type { FileRevisionStatus } from "@/types";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { Chip } from "@/components/ui/chip";

function statusWord(status: FileRevisionStatus) {
  switch (status) {
    case "known_good":
      return uiText("revision.ready");
    case "needs_test":
      return uiText("Needs test");
    case "failed":
      return uiText("revision.failed");
    case "archived":
      return uiText("Archived");
  }
}

function statusTone(status: FileRevisionStatus) {
  switch (status) {
    case "known_good":
      return "success";
    case "needs_test":
      return "warning";
    case "failed":
      return "destructive";
    case "archived":
      return "neutral";
  }
}

function statusIcon(status: FileRevisionStatus) {
  switch (status) {
    case "known_good":
      return <CircleCheck />;
    case "needs_test":
      return <FlaskConical />;
    case "failed":
      return <CircleX />;
    case "archived":
      return <Archive />;
  }
}

/** The revision's status as one badge, shared by library cards and the inspector. */
export function RevisionStatusBadge({
  status,
  label,
}: {
  status: FileRevisionStatus;
  /** The revision's own label, spoken after the status. */
  label?: string | null;
}) {
  useUiLocale();
  const word = statusWord(status);
  const accessibleLabel = label
    ? uiText("Revision status: {status}; label: {label}", { status: word, label })
    : uiText("Revision status: {status}", { status: word });
  return (
    <Chip
      data-revision-status={status}
      aria-label={accessibleLabel}
      title={accessibleLabel}
      tone={statusTone(status)}
      icon={statusIcon(status)}
    >
      {word}
    </Chip>
  );
}
