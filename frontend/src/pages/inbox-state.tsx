import { ArrowUpRight } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Chip, type ChipProps } from "@/components/ui/chip";
import { CHROME_EXTENSION_URL } from "@/lib/browser-extension-setup";
import { useI18n } from "@/lib/i18n";
import { knownUiText, uiText, type MessageKey } from "@/lib/locale";
import type { InboxItem } from "@/types";

const STATE_CHIP = new Map<InboxItem["state"], { tone: ChipProps["tone"]; label: MessageKey }>([
  ["captured", { tone: "neutral", label: "inbox.state.captured" }],
  ["resolving", { tone: "neutral", label: "inbox.state.resolving" }],
  ["review", { tone: "warning", label: "inbox.needsReview" }],
  ["importing", { tone: "neutral", label: "inbox.state.importing" }],
  ["completed", { tone: "success", label: "inbox.completed" }],
  ["failed", { tone: "destructive", label: "inbox.state.failed" }],
]);

/** Where a Pending Import stands. A state from a newer server is shown as it arrived. */
export function ImportStateChip({ item }: { item: InboxItem }) {
  const { t } = useI18n();
  const known = STATE_CHIP.get(item.state);
  const label = item.completion === "partial" ? "inbox.partial" : known?.label;
  return <Chip tone={known?.tone}>{label ? t(label) : knownUiText(item.state)}</Chip>;
}

/** The way forward when only the browser extension can capture the page. */
export function GetExtensionAction() {
  return (
    <Button size="xs" variant="outline" asChild>
      <a href={CHROME_EXTENSION_URL} target="_blank" rel="noopener noreferrer">
        {uiText("Get the extension")}
        <ArrowUpRight className="size-4 text-muted-foreground" aria-hidden />
      </a>
    </Button>
  );
}
