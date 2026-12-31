import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { SetupFrame } from "@/components/setup-frame";
import {
  TelemetrySamplingFields,
  TelemetryUnavailableNotice,
} from "@/components/telemetry-sampling";
import { Button } from "@/components/ui/button";
import type { TelemetrySamplingChoice } from "@/lib/api/analytics";
import { useAuth } from "@/lib/auth-context";
import { userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { useRouter } from "@/lib/navigation";
import {
  telemetrySamplingOptions,
  useSaveTelemetrySampling,
} from "@/lib/queries/settings-telemetry-sampling";

export default function SetupTelemetryPage() {
  const { t } = useI18n();
  const { user, loading } = useAuth();
  const router = useRouter();
  const sampling = useQuery({
    ...telemetrySamplingOptions(),
    enabled: user?.is_superuser === true,
  });
  const save = useSaveTelemetrySampling();
  const [draft, setDraft] = useState<TelemetrySamplingChoice | null>(null);

  useEffect(() => {
    if (!loading && !user?.is_superuser) router.replace(user ? "/" : "/login");
  }, [loading, router, user]);

  if (!user?.is_superuser) return null;

  const current = sampling.data;
  const value = draft ?? (current && { enabled: current.enabled, interval: current.interval });

  async function finish() {
    try {
      if (draft) await save.mutateAsync(draft);
      router.replace("/getting-started");
    } catch {
      // Leave the step available so the administrator can retry the choice.
    }
  }

  return (
    <SetupFrame
      actions={
        <>
          <Button
            variant="outline"
            disabled={save.isPending}
            onClick={() => router.replace("/getting-started")}
          >
            {t("setup.back")}
          </Button>
          <Button disabled={!current} loading={save.isPending} onClick={() => void finish()}>
            {t("setup.saveTelemetry")}
          </Button>
        </>
      }
    >
      <h1 className="text-xl font-semibold tracking-tight text-foreground">
        {t("setup.telemetry")}
      </h1>
      <p className="mb-4 mt-2 text-sm text-muted-foreground">{t("setup.telemetryHelp")}</p>
      {sampling.isPending && <p role="status">{t("Loading…")}</p>}
      {sampling.isError && (
        <div role="alert" className="flex items-center gap-2 text-sm">
          <p>{t("telemetrySampling.loadFailed")}</p>
          <Button variant="outline" size="sm" onClick={() => void sampling.refetch()}>
            {t("Retry")}
          </Button>
        </div>
      )}
      {current && value && (
        <div className="space-y-3">
          <TelemetryUnavailableNotice sampling={current} />
          <TelemetrySamplingFields value={value} onChange={setDraft} disabled={save.isPending} />
          <p className="text-xs text-muted-foreground">
            {t("You can change this any time in Settings")}
          </p>
        </div>
      )}
      {save.isError && (
        <p role="alert" className="mt-4 text-sm text-destructive">
          {userMessage(save.error)}
        </p>
      )}
    </SetupFrame>
  );
}
