import { useEffect, useState } from "react";
import { captureEditingBase } from "@/lib/api/editing";
import { onAuthChange } from "@/lib/auth-store";
import type { VaultConfigRead } from "@/types";
import type { EditingBase } from "@/types/editing";

export type RetentionDraft = ReturnType<typeof useRetentionDraft>;

/** One unsaved retention window, bound to the configuration version it started from. */
export function useRetentionDraft(
  config: VaultConfigRead | undefined,
  saved: number | undefined,
  parse: (text: string) => number | null,
) {
  const [draft, setDraft] = useState<{ text: string; base: EditingBase } | null>(null);
  useEffect(() => onAuthChange(() => setDraft(null)), []);
  const text = draft?.text ?? String(saved ?? 30);
  return {
    text,
    days: parse(text),
    edited: draft !== null,
    base: draft?.base,
    edit(next: string) {
      if (config)
        setDraft((previous) => ({
          text: next,
          base: previous?.base ?? captureEditingBase(config),
        }));
    },
    discard: () => setDraft(null),
    settle(sent: string, receipt: VaultConfigRead) {
      setDraft((current) =>
        !current || current.text === sent
          ? null
          : { ...current, base: captureEditingBase(receipt) },
      );
    },
  };
}
