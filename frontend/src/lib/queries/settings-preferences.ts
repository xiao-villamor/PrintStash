/** Scalar Settings configuration edits own one pending intent and explicit conflict review. */
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { captureEditingBase } from "@/lib/api/editing";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiError } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { useVaultConfigCommand, vaultConfigOptions } from "./settings-config";
import { settingsTrashKeys } from "./settings-trash";
import type { EditingBase } from "@/types/editing";
import type { PreviewMode, ThumbnailSupersample } from "@/types/config";
import type { VaultConfigRead, VaultConfigUpdate } from "@/types";
import type { PricingRates } from "@/types/production-costing";

export function previewMode(
  config:
    | Pick<VaultConfigRead, "derivatives_previews_enabled" | "derivatives_previews_include_poles">
    | undefined,
): PreviewMode {
  return !config?.derivatives_previews_enabled
    ? "single"
    : config.derivatives_previews_include_poles
      ? "oblique-poles"
      : "oblique";
}
export type PreferenceIntent =
  | { kind: "multi-angle"; value: PreviewMode }
  | { kind: "recreate-embedded-covers" | "auto-mark"; value: boolean }
  | { kind: "currency"; value: string }
  | { kind: "pricing"; value: PricingRates }
  | { kind: "backup-retention" | "trash-retention"; value: number; draft: string }
  | { kind: "thumbnail-width"; value: NonNullable<VaultConfigUpdate["model_thumbnail_width"]> }
  | { kind: "thumbnail-supersample"; value: ThumbnailSupersample };
type PendingPreference = { intent: PreferenceIntent; base: EditingBase };
type PreferenceReview =
  | { phase: "idle" }
  | ({ phase: "saving" } & PendingPreference)
  | ({ phase: "required" | "loading"; problem: "conflict" | "unconfirmed" } & PendingPreference)
  | ({
      phase: "ready";
      problem: "conflict" | "unconfirmed";
      snapshot: VaultConfigRead;
    } & PendingPreference);

function payload(intent: PreferenceIntent): VaultConfigUpdate {
  switch (intent.kind) {
    case "multi-angle":
      return {
        derivatives_previews_enabled: intent.value !== "single",
        derivatives_previews_include_poles: intent.value === "oblique-poles",
      };
    case "recreate-embedded-covers":
      return { prefer_rendered_3mf_preview: intent.value };
    case "auto-mark":
      return { auto_mark_known_good: intent.value };
    case "currency":
      return { currency: intent.value };
    case "pricing":
      return { pricing_defaults: intent.value };
    case "backup-retention":
      return { backup_retention_days: intent.value };
    case "trash-retention":
      return { trash_retention_days: intent.value };
    case "thumbnail-width":
      return { model_thumbnail_width: intent.value };
    case "thumbnail-supersample":
      return { model_thumbnail_supersample: intent.value };
  }
}
export function savedPreference(snapshot: VaultConfigRead, intent: PreferenceIntent) {
  switch (intent.kind) {
    case "multi-angle":
      return previewMode(snapshot);
    case "recreate-embedded-covers":
      return snapshot.prefer_rendered_3mf_preview;
    case "auto-mark":
      return snapshot.auto_mark_known_good;
    case "currency":
      return snapshot.currency;
    case "pricing": {
      const percent = (rate: number) =>
        formatNumber(rate / 100, { style: "percent", maximumFractionDigits: 2 });
      return uiText("Margin {value1} · Tax {value2}", {
        value1: percent(snapshot.pricing_defaults.margin_percent),
        value2: percent(snapshot.pricing_defaults.tax_percent),
      });
    }
    case "backup-retention":
      return snapshot.backup_retention_days;
    case "trash-retention":
      return snapshot.trash_retention_days;
    case "thumbnail-width":
      return snapshot.model_thumbnail_width;
    case "thumbnail-supersample":
      return snapshot.model_thumbnail_supersample;
  }
}
export function useSettingsPreferenceCommand() {
  const client = useQueryClient();
  const command = useVaultConfigCommand();
  const [session] = useState(getSessionVersion);
  const [state, setState] = useState<PreferenceReview>({ phase: "idle" });
  const live = useRef(true);
  const current = () => live.current && session === getSessionVersion();
  function assertCurrent() {
    requireSessionVersion(session);
    if (!live.current) throw new DOMException("Preference view was disposed", "AbortError");
  }
  useEffect(() => {
    live.current = true;
    const release = onAuthChange(() => setState({ phase: "idle" }));
    return () => {
      live.current = false;
      release();
    };
  }, []);
  async function submit(intent: PreferenceIntent, base: EditingBase) {
    assertCurrent();
    if (command.isPending) throw new Error("A preference command is already pending");
    const captured = captureEditingBase(base);
    setState({ phase: "saving", intent, base: captured });
    try {
      const receipt = await command.mutateAsync({
        session,
        payload: payload(intent),
        base: captured,
      });
      assertCurrent();
      if (intent.kind === "trash-retention") {
        await client.invalidateQueries({ queryKey: settingsTrashKeys.rows, exact: true });
        assertCurrent();
      }
      if (intent.kind === "pricing") {
        await client.invalidateQueries({
          predicate: ({ meta }) => meta?.usesVaultPricingDefaults === true,
        });
        assertCurrent();
      }
      setState({ phase: "idle" });
      return receipt;
    } catch (error) {
      if (current()) {
        const status = parseApiError(error).status;
        if (status === 412 || status === 428 || status === 0 || status >= 500)
          setState({
            phase: "required",
            intent,
            base: captured,
            problem: status === 412 || status === 428 ? "conflict" : "unconfirmed",
          });
        else setState({ phase: "idle" });
      }
      throw error;
    }
  }
  async function review() {
    assertCurrent();
    if (state.phase !== "required" && state.phase !== "ready") return;
    const pending = { intent: state.intent, base: state.base, problem: state.problem };
    setState({ phase: "loading", ...pending });
    try {
      await client.cancelQueries({ queryKey: queryKeys.vaultConfig, exact: true });
      assertCurrent();
      const snapshot = await client.fetchQuery({
        ...vaultConfigOptions(),
        staleTime: 0,
        retry: false,
      });
      assertCurrent();
      setState({ phase: "ready", ...pending, snapshot });
    } catch (error) {
      if (current()) setState({ phase: "required", ...pending });
      throw error;
    }
  }
  return {
    state,
    intent: state.phase === "idle" ? null : state.intent,
    blocked: state.phase !== "idle",
    async run(intent: PreferenceIntent, base: EditingBase) {
      if (state.phase !== "idle") throw new Error("Review the pending preference first");
      return submit(intent, base);
    },
    review,
    async retry(revised: PreferenceIntent | undefined = undefined) {
      if (state.phase !== "ready") throw new Error("Preference review is required");
      if (revised && revised.kind !== state.intent.kind)
        throw new Error("Reviewed preference changed kind");
      return submit(revised ?? state.intent, state.snapshot);
    },
    adopt() {
      assertCurrent();
      if (state.phase === "ready") setState({ phase: "idle" });
    },
  };
}
