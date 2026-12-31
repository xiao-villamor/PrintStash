"use client";

import { Archive, CircleCheck, CircleDashed, CircleX, FlaskConical } from "lucide-react";
import type { FileRevisionStatus } from "@/types";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { Chip } from "@/components/ui/chip";

function statusWord(status: FileRevisionStatus | null) {
  switch (status) {
    case "known_good":
      return uiText("revision.ready");
    case "needs_test":
      return uiText("Needs test");
    case "failed":
      return uiText("revision.failed");
    case "archived":
      return uiText("Archived");
    case null:
      return uiText("Unmarked");
  }
}

function statusTone(status: FileRevisionStatus | null) {
  switch (status) {
    case "known_good":
      return "success";
    case "needs_test":
      return "warning";
    case "failed":
      return "destructive";
    case "archived":
    case null:
      return "neutral";
  }
}

function statusIcon(status: FileRevisionStatus | null) {
  switch (status) {
    case "known_good":
      return <CircleCheck />;
    case "needs_test":
      return <FlaskConical />;
    case "failed":
      return <CircleX />;
    case "archived":
      return <Archive />;
    case null:
      return <CircleDashed />;
  }
}

/** The revision's status as one badge, shared by library cards and the inspector. */
export function RevisionStatusBadge({
  status,
  label,
}: {
  status: FileRevisionStatus | null;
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
      data-revision-status={status ?? "unmarked"}
      aria-label={accessibleLabel}
      title={accessibleLabel}
      tone={statusTone(status)}
      icon={statusIcon(status)}
    >
      {word}
    </Chip>
  );
}
